"""G1-03 fund-practice core services (spec sumaiboard-g1-03 V1.0).

Batch B1 scope: shared foundations (multi-period lock protocol, audit
detail convention, blockers error format, derived account balances),
section 2 fund accounts (list/detail/register/change/default/reveal/
close), section 2.5 manual transfers with instruction/occurrence
separation, the cross-nature conversion engine (carryover item 1 from
G1-02), and section 2.4 account reconciliations (revision + watermark).

Frozen-model invariants honoured here: INV-03-04 (every fund write takes
the shared period locks first, months ascending, then entity locks),
INV-03-05 (amounts are BIGINT integer yen), G1-02 section 5 (account
identity immutability, dual defaults, derived balances never stored).
"""

import hashlib
import json
import re
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pymysql.err import IntegrityError, OperationalError

from backend.deployment_context import deployment_tenant_id

TENANT_ID = deployment_tenant_id()
router = APIRouter(prefix="/api/rental/g103")

NORMALIZED_ROLES = {
    "executive": "executive", "administrator": "executive",
    "hq_staff": "hq_finance", "finance": "hq_finance",
    "store_manager": "manager", "advisor": "advisor", "hr": "hr",
    "owner": "owner",
}

BANK_CODE_RE = re.compile(r"[0-9]{4}")
BRANCH_CODE_RE = re.compile(r"[0-9]{3}")
ACCOUNT_NUMBER_RE = re.compile(r"[0-9]{1,7}")
REMITTER_CODE_RE = re.compile(r"[0-9]{1,10}")
BANK_ACCOUNT_TYPES = {"ORDINARY", "CURRENT"}
FUND_ACCOUNT_TYPES = {"OWNER_FUNDS", "COMPANY_FUNDS"}
CAPABILITIES = {"CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"}
FUND_CATEGORY_BY_TYPE = {"OWNER_FUNDS": "UNALLOCATED",
                         "COMPANY_FUNDS": "COMPANY_FUNDS"}
FACT_REF_RE = re.compile(r"(SETTLEMENT|DEDUCTION):([0-9]+)")


def invalid(message):
    raise HTTPException(422, message)


def conflict(message):
    raise HTTPException(409, message)


def blocked(blockers):
    """Section 1.4: validation failures return the full blockers list,
    never a bare failure."""
    raise HTTPException(422, {"blockers": list(blockers)})


def execution_gate_or_409(db, obligation_id):
    """G1-05 PATCH-03-02 / section 3.5 execution gate (M-2 wiring):
    while a remittance obligation carries any ACTIVE execution_blocks
    row, no new execution may be authorised for it. Following the
    layer-1 precedent (g105_version_blocked), a hit refuses with 409
    and names the spec clause. Result registration does NOT call
    this: an already-occurred bank result is recorded as a fact
    (PATCH-03-08) and only disclosed in the import response."""
    from backend.rental import g105_active_execution_blocks
    rows = g105_active_execution_blocks(db, obligation_id)
    if rows:
        reasons = ", ".join(str(r["reason"]) for r in rows)
        raise HTTPException(
            409, f"義務 {obligation_id} には ACTIVE な実行阻断"
                 f"（{reasons}）があるため実行できません"
                 "（G1-05 PATCH-03-02／§3.5）")


def settlement_block_gate_or_409(db, obligation_ids):
    """G1-05 PATCH-03-08 (B3 wiring): at every remittance submission
    point the block_registry guard rows for the obligations'
    settlements and their contracts are locked (SELECT FOR UPDATE via
    the shared rental helper) and the block state is re-validated
    under the lock before submission. This is the same serialisation
    point the correction-intake side locks when it sets a hold, so no
    window exists between check and commit. Result registration does
    NOT call this (an already-occurred bank result is a fact)."""
    from backend.rental import g105_blocked_targets
    targets = set()
    for oid in obligation_ids:
        obl = db.execute(
            """SELECT settlement_id FROM remittance_obligations
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, int(oid))).fetchone()
        if obl is None:
            continue
        targets.add(("SETTLEMENT", int(obl["settlement_id"])))
        st = db.execute(
            """SELECT management_contract_id FROM owner_settlements
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, int(obl["settlement_id"]))).fetchone()
        if st is not None:
            targets.add(("CONTRACT", int(st["management_contract_id"])))
    blocked_rows = g105_blocked_targets(db, targets)
    if blocked_rows:
        names = ", ".join(
            f"{r['target_type']}:{r['target_id']} "
            f"({r['block_reason']})" for r in blocked_rows)
        raise HTTPException(
            409, f"阻断中の対象が含まれます（{names}）。"
                 "提交点で guard 行ロックの下で再校験しました"
                 "（G1-05 PATCH-03-08／§6.5）")


def settlement_guard_gate_or_409(db, settlement_id):
    """G1-05 PATCH-03-08 (B3 wiring, settlement-direct variant): the
    g103 settlement-determination entrances (submit / approve /
    finalize / generate-obligation) re-validate the SETTLEMENT and
    CONTRACT guard rows under their locks at the submission point --
    a correction hold (CORRECTION_PENDING) freezes determination and
    obligation issuance for the held settlement (spec 6.5 wiring
    list: settlement determination / obligation issuance)."""
    from backend.rental import g105_blocked_targets
    st = db.execute(
        """SELECT management_contract_id FROM owner_settlements
           WHERE tenant_id=? AND id=?""",
        (TENANT_ID, int(settlement_id))).fetchone()
    targets = {("SETTLEMENT", int(settlement_id))}
    if st is not None and st["management_contract_id"]:
        targets.add(("CONTRACT", int(st["management_contract_id"])))
    blocked_rows = g105_blocked_targets(db, targets)
    if blocked_rows:
        names = ", ".join(
            f"{r['target_type']}:{r['target_id']} "
            f"({r['block_reason']})" for r in blocked_rows)
        raise HTTPException(
            409, f"阻断中の対象が含まれます（{names}）。"
                 "提交点で guard 行ロックの下で再校験しました"
                 "（G1-05 PATCH-03-08／§6.5）")


def period_locked(message):
    raise HTTPException(423, message)


def _is_int(value):
    return type(value) is int


def _check_str(value, field, max_len, *, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        invalid(f"{field} が正しくありません")
    return value


def _check_date(value, field):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        invalid(f"{field} の日付が正しくありません")


def _check_month(value, field):
    parsed = _check_date(value, field)
    return parsed.replace(day=1)


def register_g103_routes(app, connect, require_actor, audit,
                         normalize_role=None, step_up_check=None, *,
                         verify_audit_chain):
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

    executive = require_roles("executive")
    finance = require_roles("hq_finance", "executive")
    account_read = require_roles("executive", "hq_finance", "manager")

    def g106_first_month_gate_blocks(db, operation):
        # G1-06 B5 section 10.4 additive gate check (activation-scoped: only
        # while an onboarding plan is in flight). Full 9-condition evaluation
        # lives in domain_g106 d_evaluate_gate and is authoritative via the gate endpoints.
        plans = db.execute(
            """SELECT * FROM onboarding_plans WHERE tenant_id=?
               AND status IN ('IN_PROGRESS','READY_FOR_FIRST_MONTH','SUSPENDED')
               ORDER BY id""", (TENANT_ID,)).fetchall()
        if not plans:
            return False
        if any(plan["status"] == "SUSPENDED" for plan in plans):
            return True
        plan = plans[0]
        if plan["status"] != "READY_FOR_FIRST_MONTH" or plan["approved_by"] is None:
            return True
        if db.execute(
                """SELECT 1 FROM execution_blocks WHERE tenant_id=? AND status='ACTIVE'
                   AND reason='REMITTANCE_UNKNOWN_UNVERIFIED' LIMIT 1""", (TENANT_ID,)).fetchone():
            return True
        if db.execute(
                """SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()
                   AND TABLE_NAME='operation_cases'""").fetchone():
            status_column = db.execute(
                """SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()
                   AND TABLE_NAME='operation_cases' AND COLUMN_NAME='status'""").fetchone()
            status = " AND status NOT IN ('CLOSED','RESOLVED')" if status_column else ""
            if db.execute(
                    """SELECT 1 FROM operation_cases WHERE tenant_id=?
                       AND go_live_impact='BLOCKING'""" + status + " LIMIT 1",
                    (TENANT_ID,)).fetchone():
                return True
        if any(cutover_state(db, domain) != "ACTIVATED"
               for domain in ("management_fee", "expenses", "remittance")):
            return True
        return db.execute(
            """SELECT 1 FROM onboarding_import_jobs WHERE tenant_id=? AND plan_id=?
               AND track='OPENING' AND status='RECONCILED' LIMIT 1""",
            (TENANT_ID, plan["id"])).fetchone() is None

    def g106_domain_linkage_blocks(db, domain):
        # B6 module C (frozen spec 11.1, M-078): while an onboarding
        # plan is in flight, the qualification tied to a cutover domain
        # stays fail-closed until that domain is ACTIVATED. The AND
        # with the section 10.4 gate is realised by
        # g106_first_month_gate_blocks above (its condition set already
        # includes all three domains). A refused operation never
        # consumes the underlying facts -- obligations stay OPEN and
        # accumulate.
        plans = db.execute(
            """SELECT 1 FROM onboarding_plans WHERE tenant_id=?
               AND status IN ('IN_PROGRESS','READY_FOR_FIRST_MONTH',
               'SUSPENDED') LIMIT 1""", (TENANT_ID,)).fetchone()
        if plans is None:
            return False
        return cutover_state(db, domain) != "ACTIVATED"

    def get(db, table, row_id, *, lock=False):
        suffix = " FOR UPDATE" if lock else ""
        row = db.execute(
            f"SELECT * FROM {table} WHERE tenant_id=? AND id=?{suffix}",
            (TENANT_ID, row_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "指定されたデータが見つかりません")
        return row

    # -- G1-06 B5 road 3b (spec 9.5): registration-revocation eligibility.
    # Mirror of the g106 entity_revoked helper / E-REVOKED-ENTITY form:
    # an entity whose registration was revoked (registration_revoked_at
    # IS NOT NULL) has lost ordinary business eligibility -- coverage
    # calculation, occupancy derivation, fund calculation and payment
    # authorisation in this domain must refuse it with an error, never
    # silently pass it through (frozen spec 9.5, M-061).
    REVOKED_TABLES103 = ("buildings", "units", "parties",
                         "management_contracts", "leases")

    def entity_revoked103(db, table, entity_id):
        if table not in REVOKED_TABLES103 or entity_id is None:
            return False
        row = db.execute(
            f"""SELECT registration_revoked_at FROM {table}
                WHERE tenant_id=? AND id=?""",
            (TENANT_ID, int(entity_id))).fetchone()
        return row is not None and row["registration_revoked_at"] is not None

    def assert_not_revoked103(db, table, entity_id):
        if entity_revoked103(db, table, entity_id):
            conflict(f"E-REVOKED-ENTITY: {table} {entity_id} "
                     "（登記撤銷済み対象は業務資格を喪失しています"
                     "・冻结规格 §9.5）")

    def insert(db, actor, table, values):
        values = dict(values, tenant_id=TENANT_ID,
                      created_by=actor.user_id if actor else None,
                      updated_by=actor.user_id if actor else None)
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
            (*values.values(), actor.user_id if actor else None,
             TENANT_ID, row["id"], row["version"]),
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

    # ------------------------------------------------------------------
    # Section 1.1: multi-period lock protocol. The full set of accounting
    # months a transaction writes is fixed BEFORE the transaction body
    # runs; period_locks rows are taken in ascending month order, the
    # period status is re-checked while holding the locks, and only then
    # may entity rows be locked (period locks always precede entity locks).
    # ------------------------------------------------------------------
    def _reopen_scope_tokens(row):
        """Structured reopen scope identities held by ONE approval
        record: the origin_scope_ref entries (comma/semicolon/space
        separated; an entry may carry the 'scope:' prefix). Returns
        the exact token set in both prefixed and bare forms."""
        tokens = set()
        raw = (row or {}).get("origin_scope_ref")
        if raw:
            for part in re.split(r"[,;\s]+", str(raw)):
                part = part.strip()
                if not part:
                    continue
                tokens.add(part)
                if part.startswith("scope:"):
                    tokens.add(part[len("scope:"):])
        return tokens

    def lock_periods(db, months, *, scope=None):
        """Take period locks for `months` (iterable of date, day=1) in
        ascending order and re-check each month's status under the lock.
        PREPARED/CLOSED/REOPEN_REQUESTED reject with 423. REOPENED
        months only accept writes whose scope token EXACTLY matches a
        structured scope identity on the CURRENT approval record (the
        latest snapshot_version row, M-18 / INV-03-04): free-text
        reopen reasons are never an authorization source, historical
        or superseded records are never inherited, and substring
        matching is not a match."""
        ordered = sorted({month.replace(day=1) for month in months})
        statuses = {}
        wanted = scope
        if isinstance(wanted, str) and wanted.startswith("scope:"):
            wanted = wanted[len("scope:"):]
        for month in ordered:
            period = month.strftime("%Y-%m")
            db.execute(
                "INSERT INTO month_close_period_locks(period) VALUES (?) "
                "ON DUPLICATE KEY UPDATE period=period", (period,))
            db.execute(
                "SELECT period FROM month_close_period_locks "
                "WHERE period=? FOR UPDATE", (period,))
            rows = db.execute(
                """SELECT status, origin_scope_ref
                   FROM month_closes WHERE period=?
                   ORDER BY snapshot_version DESC""", (period,),
            ).fetchall()
            current = rows[0] if rows else None
            status = current["status"] if current else "OPEN"
            statuses[period] = status
            if status in ("PREPARED", "CLOSED", "REOPEN_REQUESTED"):
                period_locked(
                    f"{period} は {status} のため書き込みできません"
                    "（更正は開放月に origin を対象月として記帳してください）")
            if status == "REOPENED":
                if not wanted or wanted not in _reopen_scope_tokens(current):
                    period_locked(
                        f"{period} は REOPENED ですが、本書込は再開承認の"
                        "事項清単に含まれていません")
        return statuses

    def audit103(db, actor, action, target_type, target_id, *,
                 result="SUCCEEDED", ref=None, approval_ref=None,
                 idempotency_key=None, note=None):
        """Section 1.2 audit convention on top of the shared audit_events
        writer: the detail carries result / original-fact reference /
        approval reference / related idempotency key. Full bank account
        numbers are NEVER written here (field names only)."""
        detail = {"result": result}
        if ref is not None:
            detail["ref"] = ref
        if approval_ref is not None:
            detail["approval_ref"] = approval_ref
        if idempotency_key is not None:
            detail["idempotency_key"] = idempotency_key
        if note is not None:
            detail["note"] = note
        return audit(db, actor.user_id if actor else None, action,
                     target_type, target_id,
                     json.dumps(detail, ensure_ascii=False, default=str))

    def manual_fact_confirmations(db):
        """Read manual confirmations only after verifying their audit chain."""
        rows = verify_audit_chain(
            db, action="g103.transfers.manual_fact_confirmed")
        return [
            (row["object_id"], json.loads(json.loads(row["reason"])["note"]))
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Section 2.3: derived balances (never stored as a writable field).
    # ------------------------------------------------------------------
    def ledger_entries_upto(db, account_id, upto_month=None):
        clause = ""
        params = [TENANT_ID, account_id]
        if upto_month is not None:
            clause = " AND accounting_month<=?"
            params.append(upto_month)
        return db.execute(
            f"""SELECT * FROM fund_ledger_entries
                WHERE tenant_id=? AND fund_account_id=?{clause}
                ORDER BY id""", params).fetchall()

    def derived_balance(db, account_id, upto_month=None):
        entries = ledger_entries_upto(db, account_id, upto_month)
        total = 0
        by_contract = {}
        by_category = {}
        for entry in entries:
            signed = int(entry["amount"]) if entry["direction"] == "IN" \
                else -int(entry["amount"])
            total += signed
            key = entry["management_contract_id"]
            by_contract[key] = by_contract.get(key, 0) + signed
            category = entry["fund_category"]
            by_category[category] = by_category.get(category, 0) + signed
        return {
            "ledger_balance": total,
            "by_contract": [
                {"management_contract_id": key, "balance": value}
                for key, value in sorted(
                    by_contract.items(),
                    key=lambda item: (item[0] is None, item[0] or 0))],
            "by_category": [
                {"fund_category": key, "balance": value}
                for key, value in sorted(by_category.items())],
            "watermark": {
                "max_entry_id": max((int(e["id"]) for e in entries),
                                    default=0),
                "entry_count": len(entries),
                "total_in": sum(int(e["amount"]) for e in entries
                                if e["direction"] == "IN"),
                "total_out": sum(int(e["amount"]) for e in entries
                                 if e["direction"] == "OUT"),
            },
        }

    def unreconciled_count(db, account_id):
        row = db.execute(
            """SELECT COUNT(*) AS n FROM bank_transactions
               WHERE tenant_id=? AND fund_account_id=?
                 AND status IN ('IMPORTED','HELD')""",
            (TENANT_ID, account_id)).fetchone()
        return int(row["n"])

    def identity_key_of(values):
        number = (values.get("bank_account_number") or "").zfill(7)
        return ":".join([values.get("bank_code") or "",
                         values.get("branch_code") or "",
                         values.get("bank_account_type") or "", number])

    def identity_rows(db, account):
        if not account.get("bank_code"):
            return []
        return db.execute(
            """SELECT id, status FROM fund_accounts WHERE tenant_id=?
               AND bank_code=? AND branch_code=? AND bank_account_type=?
               AND bank_account_number=? AND id<>?""",
            (TENANT_ID, account["bank_code"], account["branch_code"],
             account["bank_account_type"], account["bank_account_number"],
             account["id"])).fetchall()

    def identity_duplicated(db, account):
        return len(identity_rows(db, account)) > 0

    def mask_account(row, *, name_only=False):
        row = dict(row)
        if name_only:
            return {key: row.get(key) for key in
                    ("id", "account_code", "account_name", "account_type",
                     "status")}
        number = row.get("bank_account_number")
        if number:
            # Section 2.1: general reads expose only the last two digits.
            row["bank_account_number"] = "*****" + number[-2:]
        row.pop("bank_identity_key", None)
        row.pop("default_collect_key", None)
        row.pop("default_payout_key", None)
        if isinstance(row.get("capabilities"), (str, bytes)):
            row["capabilities"] = json.loads(row["capabilities"])
        for key in ("is_simulated", "is_default_collect",
                    "is_default_payout"):
            if key in row:
                row[key] = bool(row[key])
        return row

    def account_view(db, row, *, name_only=False):
        view = mask_account(row, name_only=name_only)
        if name_only:
            return view
        derived = derived_balance(db, row["id"])
        view["ledger_balance"] = derived["ledger_balance"]
        view["balance_by_contract"] = derived["by_contract"]
        view["balance_by_category"] = derived["by_category"]
        view["unreconciled_count"] = unreconciled_count(db, row["id"])
        view["identity_duplicate_warning"] = identity_duplicated(db, row)
        return view

    def parse_capabilities(raw):
        if isinstance(raw, (str, bytes)):
            raw = json.loads(raw)
        return list(raw or [])

    def validate_bank_fields(values):
        if not BANK_CODE_RE.fullmatch(values.get("bank_code") or ""):
            invalid("bank_code は4桁の数字で指定してください")
        if not BRANCH_CODE_RE.fullmatch(values.get("branch_code") or ""):
            invalid("branch_code は3桁の数字で指定してください")
        if values.get("bank_account_type") not in BANK_ACCOUNT_TYPES:
            invalid("bank_account_type は ORDINARY / CURRENT のいずれかです")
        number = values.get("bank_account_number")
        if not isinstance(number, str) or not ACCOUNT_NUMBER_RE.fullmatch(number):
            invalid("bank_account_number は7桁以内の数字で指定してください")
        values["bank_account_number"] = number.zfill(7)
        _check_str(values.get("bank_account_holder"), "bank_account_holder", 200)

    def validate_capabilities(values):
        capabilities = values.get("capabilities", [])
        if not isinstance(capabilities, list) or \
                any(cap not in CAPABILITIES for cap in capabilities):
            invalid("capabilities が正しくありません")
        return capabilities

    def check_default_eligible(row_like, capabilities):
        if row_like.get("status") not in (None, "ACTIVE"):
            invalid("有効（ACTIVE）でない口座はデフォルトに指定できません")
        if row_like.get("is_default_collect") and \
                "CAN_COLLECT" not in capabilities:
            invalid("収納デフォルトには CAN_COLLECT 能力が必要です")
        if row_like.get("is_default_payout") and \
                "CAN_PAYOUT" not in capabilities:
            invalid("送金デフォルトには CAN_PAYOUT 能力が必要です")

    def swap_default(db, actor, account, purpose):
        """Section 2.1: default assignment is atomic -- the previous
        default of the same (tenant, account_type, purpose) is revoked
        and the new one set inside the caller's transaction, with an
        audit event for both sides, so no intermediate zero/dual
        default state can be observed."""
        flag = "is_default_collect" if purpose == "COLLECT" \
            else "is_default_payout"
        others = db.execute(
            f"""SELECT * FROM fund_accounts WHERE tenant_id=?
                AND account_type=? AND {flag}=1 AND id<>? FOR UPDATE""",
            (TENANT_ID, account["account_type"], account["id"])).fetchall()
        for other in others:
            update(db, actor, "fund_accounts", other, {flag: 0})
            audit103(db, actor, "g103.fund_accounts.default_revoked",
                     "fund_accounts", other["id"],
                     ref=f"purpose:{purpose}",
                     note="default transferred to "
                          f"fund_account:{account['id']}")
        fresh = get(db, "fund_accounts", account["id"], lock=True)
        if not fresh[flag]:
            update(db, actor, "fund_accounts", fresh, {flag: 1})
        audit103(db, actor, "g103.fund_accounts.default_assigned",
                 "fund_accounts", account["id"], ref=f"purpose:{purpose}")

    def guard_new_reference(db, account):
        """Identity-duplicate accounts may not be referenced by new
        business (section 2.1); the executive-approved limited
        correction path is handled by the conversion engine only."""
        if identity_duplicated(db, account):
            blocked([f"口座 {account['id']} は銀行口座の重複衝突が未解消のため、"
                     "新規業務に引用できません"])

    # ------------------------------------------------------------------
    # Period status (read-only; drives the section 1.4 UI discipline).
    # ------------------------------------------------------------------
    @router.get("/period-status", dependencies=[Depends(account_read)])
    def period_status(month: str):
        parsed = _check_month(month + "-01" if len(month) == 7 else month,
                              "month")
        with connect() as db:
            rows = db.execute(
                """SELECT status FROM month_closes WHERE period=?
                   ORDER BY snapshot_version DESC""",
                (parsed.strftime("%Y-%m"),)).fetchall()
            status = rows[0]["status"] if rows else "OPEN"
            return {"period": parsed.strftime("%Y-%m"), "status": status,
                    "writable": status in ("OPEN", "REOPENED")}

    # ------------------------------------------------------------------
    # Section 2: fund accounts.
    # ------------------------------------------------------------------
    @router.get("/fund-accounts")
    def list_accounts(actor=Depends(require_actor)):
        role = role_of(actor)
        if role not in ("executive", "hq_finance", "manager"):
            raise HTTPException(403, "この操作を行う権限がありません")
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM fund_accounts WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,)).fetchall()
            return [account_view(db, row, name_only=(role == "manager"))
                    for row in rows]

    @router.get("/fund-accounts/{row_id}")
    def get_account(row_id: int, actor=Depends(require_actor)):
        role = role_of(actor)
        if role not in ("executive", "hq_finance", "manager"):
            raise HTTPException(403, "この操作を行う権限がありません")
        with connect() as db:
            row = get(db, "fund_accounts", row_id)
            view = account_view(db, row, name_only=(role == "manager"))
            if role != "manager":
                view["reconciliations"] = db.execute(
                    """SELECT id, period_month, revision, status,
                              statement_balance, ledger_balance,
                              difference_amount, confirmed_by, confirmed_at
                       FROM fund_account_reconciliations
                       WHERE tenant_id=? AND fund_account_id=?
                       ORDER BY period_month DESC, revision DESC""",
                    (TENANT_ID, row_id)).fetchall()
            return view

    @router.post("/fund-accounts", status_code=201)
    def create_account(payload: dict, actor=Depends(executive)):
        values = body_of(payload, (
            "account_code", "account_name", "account_type", "currency",
            "is_simulated", "capabilities", "is_default_collect",
            "is_default_payout", "bank_code", "branch_code",
            "bank_account_type", "bank_account_number",
            "bank_account_holder", "remitter_code",
            "identity_disposition_ref"),
            required=("account_code", "account_name", "account_type",
                      "is_simulated"))
        _check_str(values["account_code"], "account_code", 40)
        _check_str(values["account_name"], "account_name", 120)
        if values["account_type"] not in FUND_ACCOUNT_TYPES:
            invalid("account_type が正しくありません")
        if type(values["is_simulated"]) is not bool:
            invalid("is_simulated は真偽値で指定してください")
        capabilities = validate_capabilities(values)
        for flag in ("is_default_collect", "is_default_payout"):
            if flag in values and type(values[flag]) is not bool:
                invalid(f"{flag} は真偽値で指定してください")
        disposition_ref = values.pop("identity_disposition_ref", None)
        if values["is_simulated"]:
            if any(values.get(key) for key in
                   ("bank_code", "branch_code", "bank_account_type",
                    "bank_account_number", "bank_account_holder")):
                invalid("模擬口座に銀行情報は登録できません")
            for key in ("bank_code", "branch_code", "bank_account_type",
                        "bank_account_number", "bank_account_holder"):
                values[key] = None
        else:
            validate_bank_fields(values)
        if values.get("remitter_code") is not None and not \
                REMITTER_CODE_RE.fullmatch(values["remitter_code"]):
            invalid("remitter_code は10桁以内の数字で指定してください")
        check_default_eligible(values, capabilities)

        def operation(db):
            if not values["is_simulated"]:
                same = db.execute(
                    """SELECT id, status FROM fund_accounts
                       WHERE tenant_id=? AND bank_code=? AND branch_code=?
                         AND bank_account_type=? AND bank_account_number=?
                       FOR UPDATE""",
                    (TENANT_ID, values["bank_code"], values["branch_code"],
                     values["bank_account_type"],
                     values["bank_account_number"])).fetchall()
                for other in same:
                    if other["status"] == "ACTIVE":
                        blocked(["同じ銀行口座（身份鍵）が有効な口座 "
                                 f"{other['id']} に既に登録されています"])
                    if other["status"] != "CLOSED":
                        blocked(["同じ銀行口座（身份鍵）が口座 "
                                 f"{other['id']}（{other['status']}）に"
                                 "登録されています"])
                    if not disposition_ref:
                        blocked(["同じ銀行口座（身份鍵）が閉鎖済み口座 "
                                 f"{other['id']} に残っています。"
                                 "重複衝突の処置完了（証拠付き）が登録の前提です"
                                 "（identity_disposition_ref が必要です）"])
            row_id = insert(db, actor, "fund_accounts", dict(
                values, status="ACTIVE",
                capabilities=json.dumps(capabilities),
                is_default_collect=1 if values.get("is_default_collect") else 0,
                is_default_payout=1 if values.get("is_default_payout") else 0))
            row = get(db, "fund_accounts", row_id, lock=True)
            audit103(db, actor, "g103.fund_accounts.create", "fund_accounts",
                     row_id, ref=disposition_ref)
            for purpose, flag in (("COLLECT", "is_default_collect"),
                                  ("PAYOUT", "is_default_payout")):
                if values.get(flag):
                    swap_default(db, actor, row, purpose)
            return account_view(db, get(db, "fund_accounts", row_id))

        return write(operation)

    @router.patch("/fund-accounts/{row_id}")
    def update_account(row_id: int, payload: dict, actor=Depends(executive)):
        payload = dict(payload)

        def operation(db):
            row = get(db, "fund_accounts", row_id, lock=True)
            check_version(payload, row)
            values = body_of(payload, (
                "account_name", "bank_account_holder", "remitter_code",
                "capabilities", "bank_code", "branch_code",
                "bank_account_type", "bank_account_number"))
            if row["status"] == "CLOSED":
                invalid("閉鎖済み口座は変更できません")
            identity_fields = ("bank_code", "branch_code",
                               "bank_account_type", "bank_account_number")
            changed_identity = [
                key for key in identity_fields
                if key in values and values[key] != row[key]]
            if changed_identity:
                fact_count = db.execute(
                    """SELECT COUNT(*) AS n FROM fund_ledger_entries
                       WHERE tenant_id=? AND fund_account_id=?""",
                    (TENANT_ID, row_id)).fetchone()["n"]
                if fact_count:
                    blocked([f"資金事実のある口座の銀行身份は変更できません"
                             f"（{', '.join(changed_identity)}）。"
                             "換口座は新規登録＋旧口座閉鎖で承接してください"])
                candidate = dict(row)
                candidate.update(values)
                if not candidate["is_simulated"]:
                    validate_bank_fields(candidate)
                    values["bank_account_number"] = \
                        candidate["bank_account_number"]
                for other in db.execute(
                        """SELECT id, status FROM fund_accounts
                           WHERE tenant_id=? AND bank_code=? AND branch_code=?
                             AND bank_account_type=?
                             AND bank_account_number=? AND id<>?""",
                        (TENANT_ID, candidate["bank_code"],
                         candidate["branch_code"],
                         candidate["bank_account_type"],
                         candidate["bank_account_number"],
                         row_id)).fetchall():
                    if other["status"] == "ACTIVE":
                        blocked(["同じ銀行口座（身份鍵）が有効な口座 "
                                 f"{other['id']} に既に登録されています"])
            if "account_name" in values:
                _check_str(values["account_name"], "account_name", 120)
            if "bank_account_holder" in values:
                _check_str(values["bank_account_holder"],
                           "bank_account_holder", 200)
            if values.get("remitter_code") is not None and not \
                    REMITTER_CODE_RE.fullmatch(values["remitter_code"]):
                invalid("remitter_code は10桁以内の数字で指定してください")
            if "capabilities" in values:
                capabilities = validate_capabilities(values)
                merged = dict(row)
                merged.update(values)
                check_default_eligible(
                    merged, capabilities)
                values["capabilities"] = json.dumps(capabilities)
            update(db, actor, "fund_accounts", row, values)
            audit103(db, actor, "g103.fund_accounts.update", "fund_accounts",
                     row_id,
                     note="fields:" + ",".join(sorted(values.keys())))
            return account_view(db, get(db, "fund_accounts", row_id))

        return write(operation)

    @router.post("/fund-accounts/{row_id}/set-default")
    def set_default(row_id: int, payload: dict, actor=Depends(executive)):
        values = body_of(payload, ("purpose",), required=("purpose",))
        if values["purpose"] not in ("COLLECT", "PAYOUT"):
            invalid("purpose は COLLECT / PAYOUT のいずれかです")

        def operation(db):
            row = get(db, "fund_accounts", row_id, lock=True)
            if row["status"] != "ACTIVE":
                blocked(["有効（ACTIVE）でない口座はデフォルトに指定できません"])
            capabilities = parse_capabilities(row["capabilities"])
            needed = "CAN_COLLECT" if values["purpose"] == "COLLECT" \
                else "CAN_PAYOUT"
            if needed not in capabilities:
                blocked([f"デフォルト指定には {needed} 能力が必要です"])
            if identity_duplicated(db, row):
                blocked(["銀行口座の重複衝突が未解消の口座は"
                         "デフォルトに指定できません"])
            swap_default(db, actor, row, values["purpose"])
            return account_view(db, get(db, "fund_accounts", row_id))

        return write(operation)

    @router.get("/fund-accounts/{row_id}/reveal")
    def reveal_account(row_id: int, request: Request,
                       actor=Depends(require_actor)):
        # Section 2.1: full number only for executive / hq_finance, only
        # with a step-up that is consumed by THIS request, and every
        # reveal is independently audited with field name + account id
        # only (never the number itself).
        if role_of(actor) not in ("executive", "hq_finance"):
            raise HTTPException(403, "この操作を行う権限がありません")
        if step_up_check is None or not step_up_check(request):
            raise HTTPException(
                403, "口座番号の表示にはステップアップ認証が必要です")
        with connect() as db:
            row = get(db, "fund_accounts", row_id)
            audit103(db, actor, "g103.fund_accounts.reveal",
                     "fund_accounts", row_id,
                     note="field:bank_account_number")
            return {"id": row_id,
                    "bank_account_number": row["bank_account_number"]}

    def close_blockers(db, row):
        """Section 2.1 close preconditions, itemised. The caller holds
        the fund_accounts row lock; every new-reference path in this
        module takes the same row lock first, so the verdict and new
        references are mutually exclusive."""
        blockers = []
        derived = derived_balance(db, row["id"])
        for group in derived["by_contract"]:
            if group["balance"] != 0:
                blockers.append(
                    f"残高が0ではありません（契約 "
                    f"{group['management_contract_id']}／"
                    f"{group['balance']}円）")
        for group in derived["by_category"]:
            if group["balance"] != 0:
                blockers.append(
                    f"残高が0ではありません（区分 "
                    f"{group['fund_category']}／{group['balance']}円）")
        if derived["ledger_balance"] != 0:
            blockers.append(
                f"台帳残高が0ではありません（{derived['ledger_balance']}円）")
        if row["is_default_collect"] or row["is_default_payout"]:
            blockers.append("デフォルト指定が残っています"
                            "（先に移転または撤销してください）")
        instructions = db.execute(
            """SELECT COUNT(*) AS n FROM expense_payment_instructions
               WHERE tenant_id=? AND fund_account_id=?
                 AND status IN ('DRAFT','SUBMITTED','APPROVED')""",
            (TENANT_ID, row["id"])).fetchone()["n"]
        if instructions:
            blockers.append(
                f"未実行の付款指示が {instructions} 件あります")
        # B4 (F): per-account via the section 7/8 account links --
        # obligation -> settlement snapshot account (fund_account_id),
        # batch -> target account. Other accounts' open items no longer
        # block this account's closure.
        open_obligations = db.execute(
            """SELECT COUNT(*) AS n FROM remittance_obligations
               WHERE tenant_id=? AND fund_account_id=?
                 AND status NOT IN ('CONFIRMED','CANCELLED')""",
            (TENANT_ID, row["id"])).fetchone()["n"]
        if open_obligations:
            blockers.append(
                f"未完の送金義務が {open_obligations} 件あります"
                "（当該口座にリンクする義務のみで判定）")
        open_batches = db.execute(
            """SELECT COUNT(*) AS n FROM remittance_batches b
               WHERE b.tenant_id=? AND b.fund_account_id=?
                 AND (b.batch_status IS NULL OR b.batch_status NOT IN
                      ('RESULT_RECORDED','CANCELLED'))""",
            (TENANT_ID, row["id"])).fetchone()["n"]
        if open_batches:
            blockers.append(
                f"未結果の送金批次が {open_batches} 件あります"
                "（当該口座を対象とする批次のみで判定）")
        unprocessed = db.execute(
            """SELECT COUNT(*) AS n FROM bank_transactions
               WHERE tenant_id=? AND fund_account_id=?
                 AND status IN ('IMPORTED','HELD')""",
            (TENANT_ID, row["id"])).fetchone()["n"]
        if unprocessed:
            blockers.append(f"未処理の銀行明細行が {unprocessed} 件あります")
        open_files = db.execute(
            """SELECT COUNT(*) AS n FROM bank_statement_files
               WHERE tenant_id=? AND fund_account_id=?
                 AND status IN ('UPLOADED','PRECHECKED')""",
            (TENANT_ID, row["id"])).fetchone()["n"]
        if open_files:
            blockers.append(f"未確定の取込ファイルが {open_files} 件あります")
        in_transit = db.execute(
            """SELECT COUNT(*) AS n FROM fund_transfer_instructions
               WHERE tenant_id=? AND status='IN_TRANSIT'
                 AND (from_account_id=? OR to_account_id=?)""",
            (TENANT_ID, row["id"], row["id"])).fetchone()["n"]
        if in_transit:
            blockers.append(f"在途振替（片腿未着）が {in_transit} 件あります")
        draft_recon = db.execute(
            """SELECT COUNT(*) AS n FROM fund_account_reconciliations
               WHERE tenant_id=? AND fund_account_id=? AND status='DRAFT'""",
            (TENANT_ID, row["id"])).fetchone()["n"]
        if draft_recon:
            blockers.append(f"未確定の照合が {draft_recon} 件あります")
        unallocated = db.execute(
            """SELECT COUNT(*) AS n FROM payments WHERE tenant_id=?
               AND fund_account_id=? AND status='UNALLOCATED'""",
            (TENANT_ID, row["id"])).fetchone()["n"]
        if unallocated:
            blockers.append(f"未消込の入金が {unallocated} 件あります")
        return blockers

    @router.post("/fund-accounts/{row_id}/close")
    def close_account(row_id: int, payload: dict, actor=Depends(executive)):
        payload = dict(payload)

        def operation(db):
            row = get(db, "fund_accounts", row_id, lock=True)
            check_version(payload, row)
            if row["status"] == "CLOSED":
                conflict("既に閉鎖されています")
            blockers = close_blockers(db, row)
            if blockers:
                # Section 1.2: the blocked attempt itself is audited
                # (committed on a separate connection before raising).
                with connect() as audit_db:
                    audit103(audit_db, actor, "g103.fund_accounts.close",
                             "fund_accounts", row_id, result="REJECTED",
                             note="blockers:" + "／".join(blockers))
                    audit_db.commit()
                blocked(blockers)
            update(db, actor, "fund_accounts", row,
                   {"status": "CLOSED", "is_default_collect": 0,
                    "is_default_payout": 0})
            audit103(db, actor, "g103.fund_accounts.close", "fund_accounts",
                     row_id, note="blockers: none")
            return account_view(db, get(db, "fund_accounts", row_id))

        return write(operation)

    # ------------------------------------------------------------------
    # Section 2.5: manual transfers -- instruction / occurrence split.
    # An instruction creates NO ledger entries. Each leg is registered
    # separately, on its own actual funds date, against evidence (a
    # bank transaction row or an evidence file), paired by
    # transaction_group_id; one leg only = IN_TRANSIT.
    # Cross-nature conversions (carryover item 1) must reference an
    # effective business fact and are confirmed by an executive other
    # than the registrant before any leg may be registered.
    # ------------------------------------------------------------------
    def fact_resolution(db, ref):
        """Resolve (and LOCK) the business fact for a cross-nature
        conversion. Returns (contract_id, fact_amount). ACCRUAL facts
        prove a receivable, not recovered funds, and are rejected."""
        match = FACT_REF_RE.fullmatch(ref or "")
        if not match:
            invalid("業務事実の参照（business_ref）は SETTLEMENT:<id> / "
                    "DEDUCTION:<id> 形式で指定してください")
        ftype, fid = match.group(1), int(match.group(2))
        if ftype == "SETTLEMENT":
            fact = get(db, "owner_settlements", fid, lock=True)
            if fact["status"] != "FINALIZED":
                invalid("確定済み（FINALIZED）精算のみ業務事実にできます")
            return fact["management_contract_id"], int(fact["management_fee"])
        fact = get(db, "management_fee_deductions", fid, lock=True)
        if fact["effective_status"] != "EFFECTIVE":
            invalid("有効（EFFECTIVE）な管理費控除のみ業務事実にできます")
        # RW-8 (M-02): the COMMON PARENT lock -- every alias of one
        # economic fact serialises on its settlement row, whichever
        # ref type names it. The SETTLEMENT branch above already
        # locks exactly this row first; the DEDUCTION branch now
        # takes the same parent lock before the root accrual lock,
        # so pool revalidation can never race across aliases.
        get(db, "owner_settlements", int(fact["settlement_id"]),
            lock=True)
        root = get(db, "management_fee_accruals",
                   fact["root_accrual_id"], lock=True)
        # M-01 (RW-3): the conversion limit is the EFFECTIVELY RECOVERED
        # amount of this deduction line -- the net EFFECTIVE deductions
        # on the same (root, settlement_line) -- never the accrual
        # family's gross accrued total. An accrual proves a receivable,
        # not recovered funds.
        recovered = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS a
               FROM management_fee_deductions WHERE tenant_id=?
                 AND root_accrual_id=? AND settlement_line_id=?
                 AND effective_status='EFFECTIVE'""",
            (TENANT_ID, root["id"],
             fact["settlement_line_id"])).fetchone()
        return root["management_contract_id"], int(recovered["a"])

    def conversion_used(db, ref):
        """Cumulative amount already converted against this fact's
        economic pool. SETTLEMENT and DEDUCTION refs that name the same
        economic fact (a deduction belonging to the settlement) share
        ONE pool: consumption recorded under either ref counts against
        both, so the same recovered money can never be converted twice
        by switching the ref type (M-01/M-02, carryover item 1)."""
        match = FACT_REF_RE.fullmatch(ref or "")
        ftype, fid = match.group(1), int(match.group(2))
        refs = {(ftype, fid)}
        if ftype == "SETTLEMENT":
            for row in db.execute(
                    """SELECT id FROM management_fee_deductions
                       WHERE tenant_id=? AND settlement_id=?""",
                    (TENANT_ID, fid)).fetchall():
                refs.add(("DEDUCTION", int(row["id"])))
        else:
            row = db.execute(
                """SELECT settlement_id FROM management_fee_deductions
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, fid)).fetchone()
            if row is not None:
                # RW-7 (M-02-R2): symmetric normalisation -- a DEDUCTION
                # ref names the same economic pool as its settlement
                # and EVERY sibling deduction of that settlement, not
                # only itself. Consumption recorded under any alias
                # counts against all aliases.
                refs.add(("SETTLEMENT", int(row["settlement_id"])))
                for sib in db.execute(
                        """SELECT id FROM management_fee_deductions
                           WHERE tenant_id=? AND settlement_id=?""",
                        (TENANT_ID, int(row["settlement_id"]))).fetchall():
                    refs.add(("DEDUCTION", int(sib["id"])))
        total = 0
        for rtype, rid in refs:
            row = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS used
                   FROM fund_ledger_entries WHERE tenant_id=?
                     AND direction='OUT'
                     AND source_type=? AND source_id=?""",
                (TENANT_ID, f"business_fact:{rtype}", rid)).fetchone()
            total += int(row["used"])
        # RW-8 (M-02): an instruction whose FIRST leg already
        # occurred holds a unique occupation on the pool even when
        # that leg is the IN leg (IN-first arrival is lawful and
        # books real cash). Occupation is counted per instruction
        # (any leg present), never per leg, so the paired second
        # leg matches the same occupation instead of consuming the
        # pool twice; max() keeps the OUT-entry sum authoritative
        # whenever it is the larger measure of the same events.
        ref_strings = [f"{rtype}:{rid}" for rtype, rid in refs]
        marks = ",".join("?" * len(ref_strings))
        occ = db.execute(
            f"""SELECT COALESCE(SUM(amount),0) AS used
                FROM fund_transfer_instructions WHERE tenant_id=?
                  AND business_ref IN ({marks})
                  AND (out_entry_id IS NOT NULL
                       OR in_entry_id IS NOT NULL)""",
            (TENANT_ID, *ref_strings)).fetchone()
        return max(total, int(occ["used"]))

    def transfer_view(db, row):
        view = dict(row)
        for key in ("cross_nature",):
            view[key] = bool(view[key])
        view["state"] = row["status"]
        return view

    @router.get("/transfers", dependencies=[Depends(finance)])
    def list_transfers():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM fund_transfer_instructions
                   WHERE tenant_id=? ORDER BY id DESC""",
                (TENANT_ID,)).fetchall()
            return [transfer_view(db, row) for row in rows]

    @router.post("/transfers/fact-sources", status_code=201)
    def register_fact_source(payload: dict, actor=Depends(finance)):
        fields = ("account_id", "direction", "amount", "funds_date",
                  "fact_ref", "evidence_file_id")
        values = body_of(payload, fields, required=fields)
        for field in ("account_id", "evidence_file_id", "amount"):
            if not _is_int(values[field]):
                invalid(f"{field} が正しくありません")
        if values["direction"] not in ("OUT", "IN"):
            invalid("direction が正しくありません")
        if values["amount"] <= 0:
            invalid("amount は正の整数で指定してください")
        _check_str(values["fact_ref"], "fact_ref", 200)
        values["funds_date"] = _check_date(values["funds_date"], "funds_date")

        def operation(db):
            account = get(db, "fund_accounts", values["account_id"], lock=True)
            if account["status"] != "ACTIVE":
                blocked(["口座が有効（ACTIVE）ではありません"])
            evidence = get(db, "stored_files", values["evidence_file_id"],
                           lock=True)
            if evidence["status"] != "ACTIVE":
                blocked(["証拠ファイルが有効（ACTIVE）ではありません"])
            # RW-14 (M-02-R2 residual A): duplicate registration
            # guard. Source identity = (account_id, direction,
            # amount, funds_date, fact_ref, evidence_file_id). Six
            # fields identical -> refuse as an exact duplicate; the
            # first five identical with a different evidence file ->
            # route to manual review (same fact or a different fact
            # must be determined by a person).
            duplicates = db.execute(
                """SELECT * FROM manual_fact_sources
                   WHERE tenant_id=? AND account_id=? AND direction=?
                     AND amount=? AND fact_ref=?""",
                (TENANT_ID, values["account_id"], values["direction"],
                 values["amount"], values["fact_ref"])).fetchall()
            duplicates = [row for row in duplicates
                          if str(row["funds_date"])
                          == str(values["funds_date"])]
            for row in duplicates:
                if row["evidence_file_id"] == values["evidence_file_id"]:
                    blocked(["同一の資金事実の来源は既に登記されて"
                             "います"
                             f"（既存の来源 ID: {row['id']}）"])
            if duplicates:
                row = duplicates[0]
                blocked(["同一の資金事実の可能性がある来源が既に登記"
                         "されています"
                         f"（既存の来源 ID: {row['id']}）。"
                         "同一事実か相異事実かを人工核查で確定し、"
                         "相異事実であれば fact_ref を変えて登記して"
                         "ください"])
            source_id = insert(
                db, actor, "manual_fact_sources",
                dict(values, registered_by=actor.user_id, status="PENDING"))
            audit103(db, actor, "g103.transfers.fact_source_registered",
                     "manual_fact_sources", source_id,
                     ref=f"stored_file:{values['evidence_file_id']}")
            return dict(get(db, "manual_fact_sources", source_id))

        return write(operation)

    @router.post("/transfers/fact-sources/{source_id}/verify")
    def verify_fact_source(source_id: int, actor=Depends(finance)):
        def operation(db):
            source = get(db, "manual_fact_sources", source_id, lock=True)
            # RW-14 (M-02-R2 residual A): a six-field-identical twin
            # that is already VERIFIED or CONSUMED means a duplicate
            # registration slipped past the registration guard (e.g.
            # concurrent registration); route this verification to
            # manual review instead of creating a second live source.
            twins = db.execute(
                """SELECT * FROM manual_fact_sources
                   WHERE tenant_id=? AND id<>? AND account_id=?
                     AND direction=? AND amount=? AND fact_ref=?
                     AND evidence_file_id=?
                     AND status IN ('VERIFIED', 'CONSUMED')""",
                (TENANT_ID, source_id, source["account_id"],
                 source["direction"], source["amount"],
                 source["fact_ref"],
                 source["evidence_file_id"])).fetchall()
            twins = [row for row in twins
                     if str(row["funds_date"])
                     == str(source["funds_date"])]
            if twins:
                blocked(["同一の資金事実の来源が既に検証済みで登記"
                         "されています"
                         f"（既存の来源 ID: {twins[0]['id']}）。"
                         "同一事実か相異事実かを人工核查で確定して"
                         "ください"])
            if source["status"] != "PENDING":
                conflict("待検証（PENDING）の事実来源のみ核查できます")
            if source["registered_by"] == actor.user_id:
                blocked(["事実来源の核查は登记者本人ではできません"
                         "（権限者による別人の確認が必要です）"])
            update(db, actor, "manual_fact_sources", source,
                   {"verified_by": actor.user_id,
                    "verified_at": datetime.utcnow(), "status": "VERIFIED"})
            audit103(db, actor, "g103.transfers.fact_source_verified",
                     "manual_fact_sources", source_id)
            return dict(get(db, "manual_fact_sources", source_id))

        return write(operation)

    @router.get("/transfers/fact-sources", dependencies=[Depends(account_read)])
    def list_fact_sources(status: str = None):
        query = "SELECT * FROM manual_fact_sources WHERE tenant_id=?"
        params = (TENANT_ID,)
        if status is not None:
            query += " AND status=?"
            params += (status,)
        with connect() as db:
            rows = db.execute(query + " ORDER BY id DESC", params).fetchall()
            return [dict(row) for row in rows]

    @router.get("/transfers/{row_id}", dependencies=[Depends(finance)])
    def get_transfer(row_id: int):
        with connect() as db:
            return transfer_view(db, get(db, "fund_transfer_instructions",
                                         row_id))

    @router.post("/transfers", status_code=201)
    def create_transfer(payload: dict, actor=Depends(finance)):
        values = body_of(payload, (
            "from_account_id", "to_account_id", "amount", "fund_category",
            "management_contract_id", "reason", "business_ref",
            "idempotency_key"),
            required=("from_account_id", "to_account_id", "amount",
                      "reason", "idempotency_key"))
        if not _is_int(values["from_account_id"]) or \
                not _is_int(values["to_account_id"]):
            invalid("口座を指定してください")
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("金額は正の整数で指定してください")
        _check_str(values["reason"], "reason", 500)
        _check_str(values["idempotency_key"], "idempotency_key", 120)
        if values["from_account_id"] == values["to_account_id"]:
            invalid("振替元と振替先が同じです")

        def operation(db):
            first, second = sorted((values["from_account_id"],
                                    values["to_account_id"]))
            rows = {row["id"]: row for row in (
                get(db, "fund_accounts", first, lock=True),
                get(db, "fund_accounts", second, lock=True))}
            source, target = rows[values["from_account_id"]], \
                rows[values["to_account_id"]]
            for account in (source, target):
                if account["status"] != "ACTIVE":
                    blocked([f"口座 {account['id']} は有効ではありません"])
                if "CAN_INTERNAL" not in parse_capabilities(
                        account["capabilities"]):
                    blocked(["内部振替には両口座の CAN_INTERNAL 能力が必要です"])
                guard_new_reference(db, account)
            if bool(source["is_simulated"]) != bool(target["is_simulated"]):
                blocked(["模擬口座と実口座の間の振替はできません"])
            existing = db.execute(
                """SELECT * FROM fund_transfer_instructions
                   WHERE tenant_id=? AND idempotency_key=?""",
                (TENANT_ID, values["idempotency_key"])).fetchone()
            if existing:
                same = (
                    existing["from_account_id"] == source["id"]
                    and existing["to_account_id"] == target["id"]
                    and int(existing["amount"]) == values["amount"]
                    and existing["reason"] == values["reason"]
                    and existing["business_ref"] == values.get("business_ref")
                    and existing["management_contract_id"]
                    == values.get("management_contract_id"))
                if not same:
                    conflict("冪等キーが異なる内容で再使用されました")
                return transfer_view(db, existing)
            cross = source["account_type"] != target["account_type"]
            if cross:
                if not values.get("business_ref"):
                    blocked(["跨性质转换には業務事実の参照（business_ref）が"
                             "必須です"])
                if not FACT_REF_RE.fullmatch(values["business_ref"]):
                    invalid("業務事実の参照（business_ref）は "
                            "SETTLEMENT:<id> / DEDUCTION:<id> 形式で"
                            "指定してください")
            elif not _is_int(values.get("management_contract_id")):
                blocked(["同性質の振替では契約帰属（management_contract_id）が"
                         "必要です"])
            if _is_int(values.get("management_contract_id")):
                get(db, "management_contracts",
                    values["management_contract_id"])
            group_id = "TG-" + hashlib.sha256(
                values["idempotency_key"].encode()).hexdigest()[:32]
            row_id = insert(db, actor, "fund_transfer_instructions", dict(
                instruction_code="TRI-" + group_id[3:19],
                from_account_id=source["id"], to_account_id=target["id"],
                amount=values["amount"],
                fund_category=values.get("fund_category"),
                management_contract_id=values.get("management_contract_id"),
                reason=values["reason"],
                business_ref=values.get("business_ref"),
                cross_nature=1 if cross else 0, status="INSTRUCTED",
                transaction_group_id=group_id,
                idempotency_key=values["idempotency_key"]))
            audit103(db, actor, "g103.transfers.instruct",
                     "fund_transfer_instructions", row_id,
                     ref=values.get("business_ref"),
                     idempotency_key=values["idempotency_key"])
            return transfer_view(db, get(db, "fund_transfer_instructions",
                                         row_id))

        return write(operation)

    @router.post("/transfers/{row_id}/confirm")
    def confirm_transfer(row_id: int, payload: dict,
                         actor=Depends(executive)):
        """Cross-nature conversion confirmation (executive, not the
        registrant): the business fact is resolved and locked, the
        amount must fit the fact's still-unused effective amount, and
        the source attribution must actually hold the funds -- all
        inside the unified lock set (period locks for the expected
        occurrence month are taken by the leg registration; here the
        fact root + both account rows are locked)."""
        def operation(db):
            instruction = get(db, "fund_transfer_instructions", row_id,
                              lock=True)
            if not instruction["cross_nature"]:
                invalid("同性質の振替に確認は不要です")
            if instruction["status"] != "INSTRUCTED":
                conflict(f"状態 {instruction['status']} では確認できません")
            if instruction["created_by"] == actor.user_id:
                blocked(["跨性质转换の確認は登記者以外の executive が"
                         "行ってください"])
            first, second = sorted((instruction["from_account_id"],
                                    instruction["to_account_id"]))
            rows = {row["id"]: row for row in (
                get(db, "fund_accounts", first, lock=True),
                get(db, "fund_accounts", second, lock=True))}
            source = rows[instruction["from_account_id"]]
            contract_id, fact_amount = fact_resolution(
                db, instruction["business_ref"])
            used = conversion_used(db, instruction["business_ref"])
            if used + int(instruction["amount"]) > fact_amount:
                blocked([f"業務事実の有効額度を超えています"
                         f"（事実金額 {fact_amount} 円・既変換 {used} 円・"
                         f"本件 {int(instruction['amount'])} 円）"])
            category = instruction["fund_category"] or \
                FUND_CATEGORY_BY_TYPE[source["account_type"]]
            balance_rows = db.execute(
                """SELECT direction, amount FROM fund_ledger_entries
                   WHERE tenant_id=? AND fund_account_id=?
                     AND management_contract_id <=> ? AND fund_category=?
                   FOR UPDATE""",
                (TENANT_ID, source["id"], contract_id, category)).fetchall()
            balance = sum(int(r["amount"]) if r["direction"] == "IN"
                          else -int(r["amount"]) for r in balance_rows)
            if balance < int(instruction["amount"]):
                blocked(["振替元の資金（契約・区分帰属）が不足しています"])
            update(db, actor, "fund_transfer_instructions", instruction,
                   {"status": "CONFIRMED", "confirmed_by": actor.user_id,
                    "confirmed_at": datetime.utcnow(),
                    "management_contract_id": contract_id})
            audit103(db, actor, "g103.transfers.confirm_conversion",
                     "fund_transfer_instructions", row_id,
                     ref=instruction["business_ref"],
                     approval_ref=f"executive:{actor.user_id}",
                     idempotency_key=instruction["idempotency_key"])
            return transfer_view(db, get(db, "fund_transfer_instructions",
                                         row_id))

        return write(operation)

    @router.post("/transfers/{row_id}/legs", status_code=201)
    def register_leg(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, (
            "leg", "funds_date", "bank_transaction_id", "evidence_file_id",
            "fact_confirmation"),
            required=("leg", "funds_date"))
        if values["leg"] not in ("OUT", "IN"):
            invalid("leg は OUT / IN のいずれかです")
        funds_date = _check_date(values["funds_date"], "funds_date")
        if not _is_int(values.get("bank_transaction_id")) and \
                not _is_int(values.get("evidence_file_id")):
            blocked(["発生登記には証拠（銀行取引行の關聯または証拠ファイル）が"
                     "必須です"])

        def operation(db):
            # M-09 unified lock order: period locks FIRST, then the
            # instruction / account / evidence entity locks.
            lock_periods(db, [funds_date.replace(day=1)],
                         scope="transfer")
            instruction = get(db, "fund_transfer_instructions", row_id,
                              lock=True)
            if instruction["status"] not in (
                    "INSTRUCTED", "CONFIRMED", "IN_TRANSIT"):
                conflict(f"状態 {instruction['status']} では発生登記できません")
            if instruction["cross_nature"] and \
                    instruction["status"] == "INSTRUCTED":
                blocked(["跨性质转换は executive の確認後に発生登記できます"])
            leg = values["leg"]
            entry_field = "out_entry_id" if leg == "OUT" else "in_entry_id"
            if instruction[entry_field] is not None:
                conflict(f"{leg} 腿は既に登記されています")
            account_id = instruction["from_account_id"] if leg == "OUT" \
                else instruction["to_account_id"]
            # Period locks were taken at the top of this operation
            # (M-09 unified order); entity locks follow here.
            account = get(db, "fund_accounts", account_id, lock=True)
            if account["status"] != "ACTIVE":
                blocked([f"口座 {account_id} は有効ではありません"])
            bank_txn = None
            if _is_int(values.get("bank_transaction_id")):
                bank_txn = get(db, "bank_transactions",
                               values["bank_transaction_id"], lock=True)
                if bank_txn["fund_account_id"] != account_id:
                    blocked(["銀行取引行が振替腿の口座と一致しません"])
                expected_direction = "OUT" if leg == "OUT" else "IN"
                if bank_txn["direction"] != expected_direction:
                    blocked(["銀行取引行の方向が振替腿と一致しません"])
                if int(bank_txn["amount"]) != int(instruction["amount"]):
                    blocked(["銀行取引行の金額が振替金額と一致しません"])
                if bank_txn["transaction_date"] != funds_date:
                    blocked(["銀行取引行の日付が振替腿の資金日"
                             "（funds_date）と一致しません"])
                clash = db.execute(
                    """SELECT id FROM fund_transfer_instructions
                       WHERE tenant_id=? AND id<>?
                         AND (out_bank_transaction_id=?
                              OR in_bank_transaction_id=?)""",
                    (TENANT_ID, row_id, bank_txn["id"],
                     bank_txn["id"])).fetchone()
                if clash:
                    blocked(["同一銀行取引行は一つの振替腿にのみ關聯できます"])
                if bank_txn["nature_kind"] not in (
                        None, "INTERNAL_TRANSFER"):
                    blocked(["銀行取引行は既に別の資金事実に分類されています"])
                # RW-8 (M-40): the shared canonical consumption
                # claim -- a bank fact already consumed by an
                # expense payment / instruction line / fee
                # repayment may not fund a transfer leg either
                # (the reverse order, expense first and transfer
                # second, was the unguarded direction).
                if bank_evidence_consumed(
                        db, f"banktxn:{bank_txn['id']}"):
                    blocked(["銀行取引行は既に別の現金事実に消費されて"
                             "います（規範化した銀行事実の唯一主張）"])
                # RW-10 (M-02, OPTION_C): a bank fact that matches a
                # leg already booked on qualified business evidence
                # (the in-transit leg registered before the bank fact
                # arrived, its confirmation declaring the expected
                # bank reference) must be MATCHED to that booking,
                # never booked a second time through this entrance.
                if bank_txn["bank_transaction_ref"]:
                    for _, note in manual_fact_confirmations(db):
                        if (note.get("expected_bank_ref") == bank_txn["bank_transaction_ref"]
                                and note["account_id"] == account_id):
                            blocked(["銀行事実は既に人工確認済みの在途腿"
                                     "として記帳されています（銀行事実"
                                     "の到達は突合であり、再記帳は"
                                     "できません）"])
                # M-21 sweep (RW-3) + RW-8 tri-state: a pre-cutoff
                # bank row may not be used to (re)create transfer
                # cash facts either -- the cutoff guard covers every
                # first-cash entrance, not only convert/isolate.
                # RW-8: the entrance consumes the full tri-state --
                # HELD (unverified historical) AND MATCHED (already
                # booked as a verified opening fact) both refuse the
                # leg: a matched historical transfer lives in the
                # opening balances, so booking its leg here would
                # mint the same cash a second time. Only NORMAL rows
                # may carry a transfer leg.
                if _cutoff_state(db, bank_txn) != "NORMAL":
                    blocked(["期初 cutoff 以前の銀行取引行は期初事実と"
                             "突合できないため、振替発生の現金事実を"
                             "作れません"])
            manual_confirmation = None
            fact_source_row = None
            if _is_int(values.get("evidence_file_id")):
                _ev_file = get(db, "stored_files",
                               values["evidence_file_id"], lock=True)
                if _ev_file.get("status") in ("DELETED", "PURGED"):
                    blocked(["証拠ファイルは削除済みで証拠資格が"
                             "ありません"])
                if _ev_file.get("status") != "ACTIVE":
                    blocked(["証拠ファイルが有効（ACTIVE）では"
                             "ありません"])
                if bank_txn is not None and not statement_contains_fact(
                        db, int(_ev_file["id"]), int(bank_txn["id"])):
                    blocked(["証拠ファイルがこの振替腿の銀行事実と一致しません"])
                if bank_txn is None:
                    # RW-10 (M-02, OPTION_C -- GPT R2-RW9 ruling):
                    # The authenticated finance principal submits the
                    # structured confirmation of the instruction created
                    # by the registrant. The audit event carries both
                    # identities and binds the confirmation to this leg
                    # and its evidence file.
                    conf = values.get("fact_confirmation")
                    if not isinstance(conf, dict):
                        blocked(["人工ファイル証拠による発生登記には、"
                                 "権限者による構造化した事実確認"
                                 "（fact_confirmation）が必須です"])
                    confirmer_id = actor.user_id
                    if "confirmer_user_id" in conf and (
                            not _is_int(conf["confirmer_user_id"])
                            or conf["confirmer_user_id"] != confirmer_id):
                        blocked(["事実確認者が認証済みの利用者と一致しません"])
                    if "confirmer_role" in conf and (
                            conf["confirmer_role"] != role_of(actor)):
                        blocked(["事実確認者の役職が認証済みの役職と一致しません"])
                    if confirmer_id == instruction["created_by"]:
                        blocked(["事実確認は登記者本人ではできません"
                                 "（権限者による別人の確認が必要です）"])
                    fact_ref = conf.get("fact_ref")
                    if not isinstance(fact_ref, str) or \
                            not fact_ref.strip() or len(fact_ref) > 200:
                        blocked(["事実確認には資金事実の参照"
                                 "（fact_ref）が必要です"])
                    if conf.get("account_id") != account_id or \
                            conf.get("direction") != leg or \
                            not _is_int(conf.get("amount")) or \
                            int(conf["amount"]) != \
                            int(instruction["amount"]) or \
                            conf.get("funds_date") != str(funds_date) or \
                            conf.get("evidence_file_id") != \
                            values["evidence_file_id"]:
                        blocked(["構造化した事実確認の内容が登記する腿の"
                                 "事実（口座・方向・金額・資金日・証拠"
                                 "ファイル）と一致しません"])
                    expected_bank_ref = conf.get("expected_bank_ref")
                    if expected_bank_ref is not None:
                        if not isinstance(expected_bank_ref, str) or \
                                not expected_bank_ref.strip() or \
                                len(expected_bank_ref) > 200:
                            blocked(["expected_bank_ref が正しく"
                                     "ありません"])
                        expected_bank_ref = expected_bank_ref.strip()
                    declared_source_id = conf.get("source_instruction_id")
                    for confirmed_id, note in manual_fact_confirmations(db):
                        same_instruction_leg = (
                            _is_int(declared_source_id)
                            and confirmed_id == declared_source_id
                            and note["leg"] == leg)
                        same_bank_fact = (
                            expected_bank_ref is not None
                            and note.get("expected_bank_ref") == expected_bank_ref
                            and note["account_id"] == account_id)
                        if same_instruction_leg or same_bank_fact:
                            blocked(["同一の資金事実は既に記帳されています"])
                    if "source_instruction_id" in conf and not _is_int(
                            declared_source_id):
                        blocked(["source_instruction_id が正しくありません"])
                    if "fact_source_id" in conf:
                        fact_source_id = conf["fact_source_id"]
                        if not _is_int(fact_source_id):
                            blocked(["fact_source_id が正しくありません"])
                        fact_source_row = db.execute(
                            """SELECT * FROM manual_fact_sources
                               WHERE tenant_id=? AND id=? FOR UPDATE""",
                            (TENANT_ID, fact_source_id)).fetchone()
                        if fact_source_row is None:
                            blocked(["指定された事実来源が見つかりません"])
                        if fact_source_row["status"] == "CONSUMED":
                            blocked(["同一の資金事実は既に記帳されています"])
                        if fact_source_row["status"] != "VERIFIED":
                            blocked(["事実来源は未検証です。先に核查を"
                                     "行ってください"])
                        if (fact_source_row["account_id"] != account_id
                                or fact_source_row["direction"] != leg
                                or fact_source_row["amount"] !=
                                instruction["amount"]
                                or str(fact_source_row["funds_date"]) !=
                                str(funds_date)
                                or fact_source_row["fact_ref"] != fact_ref
                                or fact_source_row["evidence_file_id"] !=
                                values["evidence_file_id"]):
                            blocked(["事実来源の口座・方向・金額・資金日・"
                                     "事実参照・証拠ファイルが振替腿と"
                                     "一致しません"])
                    if expected_bank_ref is not None:
                        _prior = db.execute(
                            """SELECT * FROM bank_transactions
                               WHERE tenant_id=? AND fund_account_id=?
                                 AND bank_transaction_ref=?""",
                            (TENANT_ID, account_id,
                             expected_bank_ref)).fetchone()
                        if _prior is not None and (
                                _prior["nature_kind"] is not None
                                or bank_evidence_consumed(
                                    db, f"banktxn:{_prior['id']}")):
                            blocked(["宣言された銀行事実は既に別の現金"
                                     "事実に消費されています"])
                    if fact_source_row is None and \
                            expected_bank_ref is None:
                        blocked(["人工事実の出所身份（元の振替指示の"
                                 "指定または銀行参照）が宣言されていない"
                                 "ため直接記帳できません。出所身份を"
                                 "人工核查で確定してから再提出して"
                                 "ください"])
                    if "source_instruction_id" in conf and \
                            declared_source_id != row_id:
                        blocked(["事実確認は資金事実の元の振替指示に登記してください"])
                    manual_confirmation = dict(
                        instruction_id=row_id, leg=leg,
                        counterparty_account_id=(instruction["to_account_id"]
                                                 if leg == "OUT" else
                                                 instruction["from_account_id"]),
                        account_id=account_id, direction=leg,
                        amount=int(instruction["amount"]),
                        funds_date=str(funds_date), fact_ref=fact_ref,
                        fact_identity=f"transfer:{row_id}:{leg}",
                        evidence_file_id=values["evidence_file_id"],
                        confirmer_user_id=confirmer_id,
                        registered_by=instruction["created_by"],
                        confirmer_role=role_of(actor),
                        expected_bank_ref=expected_bank_ref)
                    if fact_source_row is not None:
                        manual_confirmation.update(
                            fact_source_id=fact_source_id,
                            fact_identity=f"manual_fact:{fact_source_id}")
            amount = int(instruction["amount"])
            contract_id = instruction["management_contract_id"]
            if instruction["cross_nature"]:
                # M-02 (RW-3) + RW-8 occupation semantics: re-validate
                # the cumulative conversion limit HERE, at actual
                # occurrence time, inside the unified lock set
                # (period locks and the instruction / account locks
                # are already held; fact_resolution takes the common
                # parent settlement lock). IN-first arrival is LAWFUL
                # (frozen ruling): whichever leg occurs FIRST
                # establishes this instruction's unique occupation on
                # the pool -- checked against the pool net of every
                # other occupation. The SECOND leg matches the
                # occupation its pair already established and is not
                # charged again. Confirmation alone must not let two
                # confirmed instructions jointly over-consume one
                # fact.
                _fact_contract, fact_amount = fact_resolution(
                    db, instruction["business_ref"])
                _paired_entry = instruction["in_entry_id"] \
                    if leg == "OUT" else instruction["out_entry_id"]
                if _paired_entry is None:
                    used = conversion_used(
                        db, instruction["business_ref"])
                    if used + amount > fact_amount:
                        blocked([f"業務事実の有効額度を超えています"
                                 f"（事実金額 {fact_amount} 円・既変換 {used} 円・"
                                 f"本件 {amount} 円）"])
            if leg == "OUT":
                source_type, source_id = "fund_transfer", row_id
                if instruction["cross_nature"]:
                    match = FACT_REF_RE.fullmatch(
                        instruction["business_ref"])
                    source_type = f"business_fact:{match.group(1)}"
                    source_id = int(match.group(2))
                category = instruction["fund_category"] or \
                    FUND_CATEGORY_BY_TYPE[account["account_type"]]
                balance_rows = db.execute(
                    """SELECT direction, amount FROM fund_ledger_entries
                       WHERE tenant_id=? AND fund_account_id=?
                         AND management_contract_id <=> ?
                         AND fund_category=? FOR UPDATE""",
                    (TENANT_ID, account_id, contract_id,
                     category)).fetchall()
                balance = sum(int(r["amount"]) if r["direction"] == "IN"
                              else -int(r["amount"]) for r in balance_rows)
                if balance < amount:
                    blocked(["振替元の資金（契約・区分帰属）が不足しています"])
            else:
                source_type, source_id = "fund_transfer", row_id
                if instruction["fund_category"]:
                    category = instruction["fund_category"]
                elif instruction["cross_nature"]:
                    category = FUND_CATEGORY_BY_TYPE[account["account_type"]]
                else:
                    category = instruction["fund_category"] or \
                        FUND_CATEGORY_BY_TYPE[account["account_type"]]
            entry_id = insert(db, actor, "fund_ledger_entries", dict(
                entry_code="LE-" + hashlib.sha256(
                    f"{instruction['transaction_group_id']}:{leg}".encode()
                ).hexdigest()[:24],
                transaction_group_id=instruction["transaction_group_id"],
                fund_account_id=account_id,
                management_contract_id=contract_id,
                fund_category=category, entry_type="MANUAL_TRANSFER",
                direction=leg, amount=amount, posting_date=funds_date,
                accounting_month=funds_date.replace(day=1),
                source_type=source_type, source_id=source_id,
                reason=instruction["reason"]))
            changes = {entry_field: entry_id,
                       f"{leg.lower()}_funds_date": funds_date}
            if bank_txn is not None:
                changes[f"{leg.lower()}_bank_transaction_id"] = bank_txn["id"]
            if _is_int(values.get("evidence_file_id")):
                changes[f"{leg.lower()}_evidence_file_id"] = \
                    values["evidence_file_id"]
            other_entry = instruction["in_entry_id"] if leg == "OUT" \
                else instruction["out_entry_id"]
            changes["status"] = "COMPLETED" if other_entry is not None \
                else "IN_TRANSIT"
            update(db, actor, "fund_transfer_instructions", instruction,
                   changes)
            if bank_txn is not None:
                update(db, actor, "bank_transactions", bank_txn,
                       {"nature_kind": "INTERNAL_TRANSFER",
                        "nature_fact_ref":
                            f"transfer:{row_id}:{leg}"})
            audit103(db, actor, "g103.transfers.leg_registered",
                     "fund_transfer_instructions", row_id,
                     ref=f"bank_transaction:{bank_txn['id']}"
                     if bank_txn else
                     f"stored_file:{values.get('evidence_file_id')}",
                     idempotency_key=instruction["idempotency_key"],
                     note=f"leg:{leg}")
            if manual_confirmation is not None:
                # Append the authenticated confirmation to the audit
                # chain in the same transaction as the posting.
                manual_confirmation["confirmed_at"] = \
                    datetime.utcnow().isoformat()
                audit103(db, actor,
                         "g103.transfers.manual_fact_confirmed",
                         "fund_transfer_instructions", row_id,
                         ref=f"stored_file:"
                             f"{manual_confirmation['evidence_file_id']}",
                         idempotency_key=instruction["idempotency_key"],
                         note=json.dumps(manual_confirmation,
                                         ensure_ascii=False))
            if fact_source_row is not None:
                update(db, actor, "manual_fact_sources", fact_source_row,
                       {"status": "CONSUMED", "consumed_instruction_id": row_id,
                        "consumed_leg": leg})
            invalidate_reconciliations(db, actor, account_id,
                                       funds_date.replace(day=1))
            return {"instruction_id": row_id, "leg": leg,
                    "entry_id": entry_id,
                    "status": changes["status"],
                    "transaction_group_id":
                        instruction["transaction_group_id"]}

        return write(operation)

    # ------------------------------------------------------------------
    # Section 2.4: account reconciliations (revision + watermark).
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # RW-4 shared gates (M-07 / M-19 / M-20 / M-24 / M-25 / M-26 /
    # M-37 / M-40). One qualification source for every consumer; no
    # parallel re-implementations.
    # ------------------------------------------------------------------
    def expense_formally_confirmed(item):
        """M-24 unified formal-confirmation qualification (spec 6.1 /
        6.2 / 7.1): an expense item is formally confirmed ONLY when
        status='CONFIRMED' AND confirmed_at is set. The B3-11 composite
        (status='CONFIRMED' + confirmed_at=NULL) is a DRAFT and must
        never satisfy a payment, settlement, reservation, recovery or
        any other expense consumer."""
        return item["status"] == "CONFIRMED" \
            and item["confirmed_at"] is not None

    def bank_txn_id_of_ref(ref):
        """M-40 bank fact identity: 'banktxn:{id}' (the BANK_TXN:
        spelling is accepted for the same numeric identity)."""
        if not isinstance(ref, str):
            return None
        match = re.match(r"(?i)^bank_?txn:(\d+)$", ref.strip())
        return int(match.group(1)) if match else None

    def bank_fact_for_ref(db, ref, *, direction, account_id, amount,
                          on_date=None):
        """M-40: resolve a bank evidence reference to a REAL
        bank_transactions fact and verify amount / direction / account
        / date / non-duplicate status. Returns the row; 422 otherwise.
        Approval is authorization only -- it is never bank evidence."""
        txn_id = bank_txn_id_of_ref(ref)
        if txn_id is None:
            invalid("bank_evidence_ref は実在する銀行取引への参照"
                    "（banktxn:{id}）で指定してください")
        txn = db.execute(
            "SELECT * FROM bank_transactions WHERE tenant_id=? AND id=?"
            " FOR UPDATE",
            (TENANT_ID, txn_id)).fetchone()
        if txn is None:
            invalid("bank_evidence_ref の銀行取引が存在しません")
        if int(txn["fund_account_id"]) != int(account_id):
            invalid("銀行証拠の口座が支払口座と一致しません")
        if txn["direction"] != direction:
            invalid("銀行証拠の方向が資金の方向と一致しません")
        if int(txn["amount"]) != int(amount):
            invalid("銀行証拠の金額が実行金額と一致しません")
        if txn["dedup_status"] == "CONFIRMED_DUPLICATE" \
                or txn["status"] == "EXCLUDED":
            invalid("銀行証拠の取引は重複・除外済みで証拠資格がありません")
        if on_date is not None and txn["transaction_date"] != on_date:
            invalid("銀行証拠の日付が支払日と一致しません")
        return txn

    def bank_evidence_consumed(db, ref, *, exclude_line_id=None,
                               exclude_repayment_id=None,
                               continuation=False):
        """M-40 fact-identity anti-replay: one real bank fact funds at
        most one cash fact. RW-7 (M-40-R2): consumption is judged by
        the CANONICAL bank transaction identity -- every stored ref is
        normalised through bank_txn_id_of_ref, so spelling variants
        ('banktxn:7' vs 'BANK_TXN:7' vs surrounding spaces) cannot
        replay the same fact. Coverage: instruction-line executions,
        fee credit repayments, expense payments and transfer legs
        (which consume bank_transactions rows directly)."""
        target_id = bank_txn_id_of_ref(ref)

        def _same(stored_ref):
            if target_id is not None:
                return bank_txn_id_of_ref(stored_ref) == target_id
            return stored_ref == ref

        for row in db.execute(
                """SELECT id, bank_evidence_ref
                   FROM expense_payment_instruction_lines
                   WHERE tenant_id=? AND executed_amount>0""",
                (TENANT_ID,)).fetchall():
            if not _same(row["bank_evidence_ref"]):
                continue
            if exclude_line_id is None or int(row["id"]) != exclude_line_id:
                return True
        for row in db.execute(
                """SELECT id, evidence_ref FROM management_fee_repayments
                   WHERE tenant_id=? AND status='CONFIRMED'""",
                (TENANT_ID,)).fetchall():
            if not _same(row["evidence_ref"]):
                continue
            if exclude_repayment_id is None \
                    or int(row["id"]) != exclude_repayment_id:
                return True
        for row in db.execute(
                """SELECT id, bank_evidence_ref FROM expense_payments
                   WHERE tenant_id=?""", (TENANT_ID,)).fetchall():
            if _same(row["bank_evidence_ref"]):
                return True
        if target_id is not None and db.execute(
                """SELECT id FROM fund_transfer_instructions
                   WHERE tenant_id=? AND (out_bank_transaction_id=?
                     OR in_bank_transaction_id=?) LIMIT 1""",
                (TENANT_ID, target_id, target_id)).fetchone() is not None:
            return True
        if target_id is not None:
            # RW-9 (M-40): the claim is a PUBLIC fact of the bank
            # transaction, not a per-entrance scan list. Every frozen
            # cash entrance leaves its claim in one of these fact
            # carriers, and every entrance consults the same union:
            #   * tenant refunds EXECUTED against the fact
            #     (tenant_refund_records.evidence_ref);
            #   * bank-arrival cash entries booked from the fact
            #     (fund_ledger_entries source BANK_TXN: isolate and
            #     convert entrances);
            #   * payments minted from the fact (convert entrance,
            #     idempotency_key banktxn:{id}[:c{n}]);
            #   * the fact's own nature claim (classify / transfer
            #     leg / tenant-refund matching writes
            #     nature_fact_ref for a specific consumer).
            for row in db.execute(
                    """SELECT id, evidence_ref FROM tenant_refund_records
                       WHERE tenant_id=? AND status='EXECUTED'""",
                    (TENANT_ID,)).fetchall():
                if _same(row["evidence_ref"]):
                    return True
            if not continuation and db.execute(
                    """SELECT id FROM fund_ledger_entries e
                       WHERE e.tenant_id=? AND e.source_type='BANK_TXN'
                         AND e.source_id=? AND e.reversal_of_id IS NULL
                         AND NOT EXISTS (SELECT 1 FROM
                             fund_ledger_entries r
                             WHERE r.tenant_id=e.tenant_id
                               AND r.reversal_of_id=e.id)
                       LIMIT 1""",
                    (TENANT_ID, target_id)).fetchone() is not None:
                # A BANK_TXN cash entry is the fact's OWN first-cash
                # booking (isolate / convert are two stages of one
                # lifecycle). For every OTHER entrance it is a
                # foreign consumption and blocks; the convert
                # entrance itself continues from it (continuation=
                # True) and books no second cash.
                return True
            for row in db.execute(
                    """SELECT reason FROM fund_ledger_entries
                       WHERE tenant_id=? AND reason LIKE 'banktxn:%%'
                         AND reversal_of_id IS NULL""",
                    (TENANT_ID,)).fetchall():
                if _same(row["reason"]):
                    return True
            for row in db.execute(
                    """SELECT idempotency_key FROM payments
                       WHERE tenant_id=? AND status<>'REVERSED'
                         AND idempotency_key LIKE 'banktxn:%%'""",
                    (TENANT_ID,)).fetchall():
                key = row["idempotency_key"] or ""
                head = key.split(":", 2)
                if len(head) >= 2 and head[1].isdigit() \
                        and int(head[1]) == target_id:
                    return True
        return False

    def bank_fact_identity(db, txn):
        """RW-9 (M-05/M-40): the STABLE fund identity of a bank
        fact, in the account namespace. A bank-supplied reference is
        unique per (tenant, account) by the bank_transactions
        UNIQUE(tenant_id, fund_account_id, bank_transaction_ref)
        claim; a fact WITHOUT a reference is identified by its own
        row identity inside its account namespace -- never by its
        amount, so two equal-amount unreferenced debits are two
        different fund facts and can never be merged by a later
        referenced evidence line."""
        if txn["bank_transaction_ref"]:
            return (f"bank:{int(txn['fund_account_id'])}"
                    f":ref:{txn['bank_transaction_ref']}")
        return (f"bank:{int(txn['fund_account_id'])}"
                f":row:{int(txn['id'])}")

    def claim_bank_fact(db, ref, *, consumer):
        """RW-9 (M-40): the common-transaction claim on a bank
        fact. The bank_transactions row is locked FOR UPDATE (the
        shared transaction lock every cash entrance serialises on),
        and the unified public claim (bank_evidence_consumed) must
        be free. Returns the locked fact row; raises otherwise.
        `consumer` names the claiming entrance for the audit
        trail."""
        txn_id = bank_txn_id_of_ref(ref)
        if txn_id is None:
            invalid("銀行事実の参照（banktxn:{id}）が必要です")
        txn = db.execute(
            "SELECT * FROM bank_transactions WHERE tenant_id=? AND id=?"
            " FOR UPDATE", (TENANT_ID, txn_id)).fetchone()
        if txn is None:
            invalid("銀行事実が存在しません")
        if bank_evidence_consumed(db, ref):
            invalid("同一の銀行資金事実は既に別の現金事実に消費されて"
                    "います（統一資金身份主張・M-40）")
        return txn

    def statement_contains_fact(db, file_id, txn_id):
        return txn_id is not None and db.execute(
            """SELECT f.id FROM bank_statement_files f
               JOIN bank_statement_lines l
                 ON l.tenant_id=f.tenant_id AND l.statement_file_id=f.id
               JOIN bank_transaction_sources s
                 ON s.tenant_id=l.tenant_id AND s.statement_line_id=l.id
               WHERE f.tenant_id=? AND f.file_id=?
                 AND f.status='CONFIRMED' AND s.bank_transaction_id=?
               LIMIT 1""",
            (TENANT_ID, file_id, txn_id)).fetchone() is not None


    def ledger_source_binding(db, fact):
        """B7 S-01 (DEFERRED_SPECIAL_BATCH S-01): resolve a
        fund_ledger_entries row's DIRECTLY REGISTERED source-fact
        correspondence from its (source_type, source_id) registration.
        Returns (bank_txn_ids, file_ids). Per-class rules:
          BANK_TXN / BANK_TXN_RECLASS / BANK_TXN_REVERSAL --
              source_id IS the bank_transactions id itself.
          fund_transfer / business_fact:* --
              the transfer instruction (located via the entry's
              transaction_group_id, falling back to source_id for
              fund_transfer): its legs' bank transactions and its
              legs' registered evidence files.
          payment -- the bank transaction(s) converted into the
              payment (bank_transactions.payment_id).
          payment_allocation / payment_allocation_g103 /
          payment_attribution -- via the row's payment_id, then as
              payment.
          every other source type (OPENING*, deposit, MANUAL*,
          settlement / remittance / fee classes, raw fixtures, ...) --
              no bank correspondence is registered for the source
              fact, so both sets are empty and a banktxn evidence can
              never bind to the entry."""
        source_type = str(fact["source_type"] or "")
        source_id = fact["source_id"]
        bank_ids, file_ids = set(), set()
        if source_id is None:
            return bank_ids, file_ids
        source_id = int(source_id)
        if source_type in ("BANK_TXN", "BANK_TXN_RECLASS",
                           "BANK_TXN_REVERSAL"):
            bank_ids.add(source_id)
        elif source_type == "fund_transfer" or \
                source_type.startswith("business_fact:"):
            instruction = None
            if fact["transaction_group_id"]:
                instruction = db.execute(
                    """SELECT * FROM fund_transfer_instructions
                       WHERE tenant_id=? AND transaction_group_id=?
                       LIMIT 1""",
                    (TENANT_ID, fact["transaction_group_id"])).fetchone()
            if instruction is None and source_type == "fund_transfer":
                instruction = db.execute(
                    """SELECT * FROM fund_transfer_instructions
                       WHERE tenant_id=? AND id=? LIMIT 1""",
                    (TENANT_ID, source_id)).fetchone()
            if instruction is not None:
                for side in ("out", "in"):
                    if instruction[f"{side}_bank_transaction_id"]:
                        bank_ids.add(
                            int(instruction[f"{side}_bank_transaction_id"]))
                    if instruction[f"{side}_evidence_file_id"]:
                        file_ids.add(
                            int(instruction[f"{side}_evidence_file_id"]))
        elif source_type in ("payment", "payment_allocation",
                             "payment_allocation_g103",
                             "payment_attribution"):
            payment_id = source_id
            if source_type in ("payment_allocation",
                               "payment_allocation_g103"):
                alloc = db.execute(
                    "SELECT payment_id FROM payment_allocations "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, source_id)).fetchone()
                payment_id = int(alloc["payment_id"]) if alloc else None
            elif source_type == "payment_attribution":
                attr = db.execute(
                    "SELECT payment_id FROM payment_attributions "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, source_id)).fetchone()
                payment_id = int(attr["payment_id"]) if attr else None
            if payment_id is not None:
                for txn in db.execute(
                        """SELECT id FROM bank_transactions
                           WHERE tenant_id=? AND payment_id=?""",
                        (TENANT_ID, payment_id)).fetchall():
                    bank_ids.add(int(txn["id"]))
        return bank_ids, file_ids

    def bridge_fact_signed(db, account, row, item):
        """M-20 (spec 2.4 / R3-01): re-derive a bridge item's signed
        amount from the REAL fact -- account ownership, amount cap,
        direction consistency, timing (fact date not after the period
        month-end), evidence qualification and single consumption
        within the currently valid reconciliations. Returns
        (signed_amount, blocker_or_None). The requested amount is
        never trusted on its own."""
        fact_type = item.get("fact_ref_type")
        table = {"LEDGER_ENTRY": "fund_ledger_entries",
                 "BANK_TRANSACTION": "bank_transactions",
                 "TRANSFER": "fund_transfer_instructions"}.get(fact_type)
        if table is None:
            return 0, "橋接項目の事実種別が正しくありません"
        fact = db.execute(
            f"SELECT * FROM {table} WHERE tenant_id=? AND id=?",
            (TENANT_ID, item["fact_ref_id"])).fetchone()
        if fact is None:
            return 0, (f"橋接項目の事実 {fact_type}:"
                       f"{item['fact_ref_id']} が存在しません")
        amount = int(item["amount"])
        month_end = _month_end(row["period_month"])
        evidence = str(item.get("evidence_ref") or "")
        stored = re.match(r"^stored_file:(\d+)$", evidence)
        if stored:
            if db.execute(
                    "SELECT id FROM stored_files WHERE tenant_id=? "
                    "AND id=? AND status='ACTIVE'",
                    (TENANT_ID, int(stored.group(1)))
                    ).fetchone() is None:
                return 0, "橋接項目の証拠ファイルが存在しません"
        elif bank_txn_id_of_ref(evidence) is None:
            return 0, ("橋接項目には実在する証拠参照（stored_file:{id} "
                       "または banktxn:{id}）が必要です")
        else:
            # RW-7 (M-20-R2): a banktxn evidence ref must resolve to a
            # REAL bank transaction of THIS account with evidence
            # qualification -- format alone proves nothing.
            _ev_txn = db.execute(
                "SELECT * FROM bank_transactions WHERE tenant_id=? "
                "AND id=?", (TENANT_ID, bank_txn_id_of_ref(evidence))
                ).fetchone()
            if _ev_txn is None:
                return 0, "橋接項目の証拠銀行取引が存在しません"
            if int(_ev_txn["fund_account_id"]) != int(account["id"]):
                return 0, "橋接項目の証拠銀行取引が対象口座に属していません"
            if _ev_txn["status"] == "EXCLUDED" \
                    or _ev_txn["dedup_status"] == "CONFIRMED_DUPLICATE":
                return 0, "橋接項目の証拠銀行取引に証拠資格がありません"
        for other in db.execute(
                """SELECT bridge_items FROM fund_account_reconciliations
                   WHERE tenant_id=? AND fund_account_id=?
                     AND status='CONFIRMED' AND id<>?""",
                (TENANT_ID, account["id"], row["id"])).fetchall():
            for used in (_json_of(other["bridge_items"], []) or []):
                if isinstance(used, dict) \
                        and used.get("fact_ref_type") == fact_type \
                        and used.get("fact_ref_id") == item["fact_ref_id"]:
                    return 0, ("橋接項目の事実は既に別の有効照合で"
                               "消費されています")
        if fact_type == "BANK_TRANSACTION":
            # RW-9 (M-20): a banktxn evidence ref for a bank-fact
            # bridge item must be THAT fact itself -- a different
            # real transaction of the same account proves a
            # different fund fact, not this one.
            if stored and not statement_contains_fact(
                    db, int(stored.group(1)), fact["id"]):
                return 0, "橋接項目の証拠ファイルが銀行事実と一致しません"
            _ev_id = bank_txn_id_of_ref(evidence)
            if _ev_id is not None and _ev_id != int(fact["id"]):
                return 0, ("橋接項目の証拠銀行取引が橋接事実本人と"
                           "一致しません")
        if fact_type == "LEDGER_ENTRY":
            if int(fact["fund_account_id"]) != int(account["id"]):
                return 0, "橋接項目の事実が対象口座に属していません"
            # B7 S-01: the evidence must bind to THIS entry's
            # registered source fact -- the same fact-itself
            # discipline as the RW-9 BANK_TRANSACTION branch and the
            # TRANSFER leg binding. A banktxn evidence must BE the
            # source bank fact (or its direct registered counterpart
            # via the payment / transfer registration); a stored_file
            # evidence must contain the source bank fact
            # (statement_contains_fact), be the source fact's own
            # registered evidence file (transfer legs), or be THIS
            # reconciliation's registered statement evidence file
            # (balance_basis file_id). Evidence with no possible
            # binding is refused with the reason stated.
            _src_bank, _src_files = ledger_source_binding(db, fact)
            _ev_bank = bank_txn_id_of_ref(evidence)
            if _ev_bank is not None:
                if not _src_bank:
                    return 0, ("橋接項目の台帳分録の来源事実には銀行事実の"
                               "登記対応がないため、banktxn 証拠は分録本人に"
                               "結び付けられません")
                if _ev_bank not in _src_bank:
                    return 0, ("橋接項目の証拠銀行取引が台帳分録の来源事実"
                               "本人と一致しません")
            elif stored:
                _fid = int(stored.group(1))
                _basis = _json_of(row["balance_basis"], {}) or {}
                _stmt_file = _basis.get("file_id") \
                    if isinstance(_basis, dict) else None
                if _fid not in _src_files and not any(
                        statement_contains_fact(db, _fid, _txn_id)
                        for _txn_id in _src_bank) and \
                        _fid != _stmt_file:
                    return 0, ("橋接項目の証拠ファイルが台帳分録の来源事実"
                               "にも本照合の明細証拠にも対応しません"
                               "（来源绑定なし）")
            if amount > int(fact["amount"]):
                return 0, "橋接項目の金額が事実額を超えています"
            if fact["posting_date"] > month_end:
                return 0, "橋接項目の事実日が対象月末より後です"
            if item["direction"] != "LEDGER_ONLY":
                return 0, "橋接項目の方向が台帳事実と一致しません"
            return (-amount if fact["direction"] == "IN" else amount), None
        if fact_type == "BANK_TRANSACTION":
            if int(fact["fund_account_id"]) != int(account["id"]):
                return 0, "橋接項目の事実が対象口座に属していません"
            if amount > int(fact["amount"]):
                return 0, "橋接項目の金額が事実額を超えています"
            if fact["transaction_date"] > month_end:
                return 0, "橋接項目の事実日が対象月末より後です"
            if fact["status"] == "EXCLUDED" \
                    or fact["dedup_status"] == "CONFIRMED_DUPLICATE":
                return 0, "橋接項目の銀行取引に証拠資格がありません"
            if item["direction"] != "BANK_ONLY":
                return 0, "橋接項目の方向が銀行事実と一致しません"
            return (amount if fact["direction"] == "IN" else -amount), None
        # TRANSFER: only an in-transit leg is a timing difference.
        if int(fact["from_account_id"]) != int(account["id"]) \
                and int(fact["to_account_id"]) != int(account["id"]):
            return 0, "橋接項目の振替が対象口座に関係していません"
        if amount > int(fact["amount"]):
            return 0, "橋接項目の金額が事実額を超えています"
        # RW-9 (M-20): the transfer state is REBUILT as of the
        # target month-end from the legs' actual funds dates -- the
        # CURRENT status is never consulted. A transfer completed
        # in a later month was still in transit at this month-end
        # and bridges; a transfer whose legs both occurred by this
        # month-end was not in transit then, whatever it did later.
        _out_by_eom = fact["out_entry_id"] is not None \
            and fact["out_funds_date"] is not None \
            and fact["out_funds_date"] <= month_end
        _in_by_eom = fact["in_entry_id"] is not None \
            and fact["in_funds_date"] is not None \
            and fact["in_funds_date"] <= month_end
        if not _out_by_eom and not _in_by_eom:
            return 0, ("橋接項目の振替は対象月末時点でどちらの腿も"
                       "発生していません")
        side = "out" if int(fact["from_account_id"]) == int(account["id"]) \
            else "in"
        leg_bank_id = fact[f"{side}_bank_transaction_id"]
        evidence_bank_id = bank_txn_id_of_ref(evidence)
        if evidence_bank_id is not None and evidence_bank_id != leg_bank_id:
            return 0, ("橋接項目の証拠銀行取引がこの振替腿の"
                       "実際の資金事実と一致しません")

        bank_date = None
        if leg_bank_id is not None:
            bank_row = db.execute(
                "SELECT transaction_date FROM bank_transactions "
                "WHERE tenant_id=? AND id=?", (TENANT_ID, leg_bank_id)
            ).fetchone()
            if bank_row:
                bank_date = bank_row["transaction_date"]

        # Classify the month-end timing gap before checking file provenance.
        leg_by_eom = _out_by_eom if side == "out" else _in_by_eom
        bank_by_eom = bank_date is not None and bank_date <= month_end
        if side == "out" and not leg_by_eom:
            return 0, ("橋接項目の OUT 腿は未発生です（実際の腿に"
                       "基づかない橋接はできません）")
        if leg_by_eom and bank_by_eom:
            return 0, (f"橋接項目の {side.upper()} 腿は月末時点で銀行側も"
                       "確定しており、時期差異がありません")
        if not leg_by_eom and not bank_by_eom:
            if bank_date is None:
                return 0, ("橋接項目の IN 腿には銀行側の到着事実が"
                           "ありません（在途の銀行側証拠なし）")
            return 0, "橋接項目の事実日が対象月末より後です"
        if item["direction"] != ("LEDGER_ONLY" if leg_by_eom else "BANK_ONLY"):
            return 0, "橋接項目の方向が実際の振替腿と一致しません"
        if stored:
            file_id = int(stored.group(1))
            own_file_id = fact[f"{side}_evidence_file_id"]
            other_side = "in" if side == "out" else "out"
            # The leg's own file can be its structured business confirmation.
            # A separate file must prove the leg's bank fact.
            if file_id != own_file_id and (
                    file_id == fact[f"{other_side}_evidence_file_id"]
                    or not statement_contains_fact(db, file_id, leg_bank_id)):
                return 0, "橋接項目の証拠ファイルがこの振替腿と一致しません"
        return (amount if side == "out" else -amount), None

    def validate_bridge_items(db, account, row, items):
        """Shared M-20 bridge validation for approve + confirm:
        required fields, positive integer amounts, per-revision fact
        uniqueness, and the real-fact re-derivation of every signed
        amount. Returns (bridge_signed, blockers)."""
        blockers = []
        seen_facts = set()
        bridge_signed = 0
        for item in items:
            if not isinstance(item, dict):
                invalid("bridge_items の形式が正しくありません")
            for key in ("direction", "amount", "fact_ref_type",
                        "fact_ref_id", "evidence_ref",
                        "expected_resolution"):
                if item.get(key) is None:
                    blockers.append(
                        f"橋接項目に必須項目 {key} がありません")
            if item.get("direction") not in ("LEDGER_ONLY", "BANK_ONLY"):
                blockers.append("橋接項目の方向が正しくありません")
                continue
            if not _is_int(item.get("amount")) or item["amount"] <= 0:
                blockers.append("橋接項目の金額は正の整数です")
                continue
            fact_key = (item.get("fact_ref_type"),
                        item.get("fact_ref_id"))
            if fact_key in seen_facts:
                blockers.append(
                    "同一の資金事実が複数の橋接項目から参照されています")
            seen_facts.add(fact_key)
            signed, blocker = bridge_fact_signed(db, account, row, item)
            if blocker is not None:
                blockers.append(blocker)
            else:
                bridge_signed += signed
        return bridge_signed, blockers

    def reconciliation_approval_blockers(db, row, actor, bridge_items,
                                         derived):
        """M-19 (spec 2.4 / 13.2 / INV-08): a bridge-bearing
        confirmation requires a REAL executive approval fact recorded
        by the approve endpoint -- never a requester-supplied user id.
        The approval binds revision, watermark, statement balance and
        the exact bridge item set; any substantive change after
        approval invalidates it."""
        blockers = []
        if row["approved_by"] is None or not row["approval_snapshot"]:
            blockers.append("橋接を含む確定には executive の承認事実が"
                            "必要です（承認端点での実操作が必要です）")
            return blockers
        snapshot = _json_of(row["approval_snapshot"], {}) or {}
        if int(snapshot.get("revision") or -1) != int(row["revision"]):
            blockers.append("承認後に照合 revision が変化しています"
                            "（承認は失効しました）")
        if snapshot.get("ledger_watermark") != watermark_of(derived):
            blockers.append("承認後に台帳の水位標記が変化しています"
                            "（承認は失効しました）")
        if snapshot.get("statement_balance") != row["statement_balance"]:
            blockers.append("承認後に月末銀行残高が変化しています"
                            "（承認は失効しました）")
        approved_bridge = snapshot.get("bridge_items") or []
        if json.dumps(approved_bridge, sort_keys=True, default=str) \
                != json.dumps(bridge_items, sort_keys=True, default=str):
            blockers.append("承認後に橋接明細が変化しています"
                            "（承認は失効しました）")
        if int(row["approved_by"]) == actor.user_id:
            blockers.append("橋接を含む確定の承認者は確定者と別人で"
                            "なければなりません（executive 承認）")
        approver = db.execute("SELECT role FROM users WHERE id=?",
                              (int(row["approved_by"]),)).fetchone()
        if approver is None or NORMALIZED_ROLES.get(
                approver["role"], approver["role"]) != "executive":
            blockers.append("橋接を含む確定の承認者は executive で"
                            "なければなりません")
        return blockers

    def current_reconciliation(db, account_id, month):
        return db.execute(
            """SELECT * FROM fund_account_reconciliations
               WHERE tenant_id=? AND fund_account_id=? AND period_month=?
                 AND status<>'INVALIDATED'
               ORDER BY revision DESC LIMIT 1""",
            (TENANT_ID, account_id, month)).fetchone()

    def watermark_of(derived):
        return derived["watermark"]

    def invalidate_reconciliations(db, actor, account_id, changed_month):
        """A CONFIRMED reconciliation whose target month is affected by
        a newer ledger fact is automatically INVALIDATED (watermark
        comparison, section 2.4). Called from every g103 path that
        creates ledger entries."""
        rows = db.execute(
            """SELECT * FROM fund_account_reconciliations
               WHERE tenant_id=? AND fund_account_id=?
                 AND status='CONFIRMED' AND period_month>=? FOR UPDATE""",
            (TENANT_ID, account_id, changed_month)).fetchall()
        for row in rows:
            current = derived_balance(db, account_id, row["period_month"])
            stored = row["ledger_watermark"]
            if isinstance(stored, (str, bytes)):
                stored = json.loads(stored)
            if watermark_of(current) != stored:
                update(db, actor, "fund_account_reconciliations", row,
                       {"status": "INVALIDATED"})
                audit103(db, actor, "g103.reconciliations.invalidated",
                         "fund_account_reconciliations", row["id"],
                         note="watermark changed by new ledger fact")

    def reconciliation_close_gate(db, account_id, month):
        """Precondition check for the section 10 close of later
        batches: the current revision must be CONFIRMED and its
        watermark must still match the live ledger."""
        blockers = []
        row = current_reconciliation(db, account_id, month)
        if row is None:
            blockers.append(
                f"口座 {account_id} の {month} 照合が確定していません")
            return blockers
        if row["status"] != "CONFIRMED":
            blockers.append(
                f"口座 {account_id} の照合が未確定です（{row['status']}）")
            return blockers
        current = derived_balance(db, account_id, month)
        stored = row["ledger_watermark"]
        if isinstance(stored, (str, bytes)):
            stored = json.loads(stored)
        if watermark_of(current) != stored:
            blockers.append(
                f"口座 {account_id} の照合の水位標記が現在の台帳と"
                "一致しません（再確定が必要です）")
        if int(row["difference_amount"]) != 0:
            blockers.append(
                f"口座 {account_id} の照合に未解消差額 "
                f"{int(row['difference_amount'])} 円があります")
        return blockers

    @router.get("/reconciliations/close-gate",
                dependencies=[Depends(finance)])
    def close_gate(account_id: int, period_month: str):
        month = _check_month(period_month, "period_month")
        with connect() as db:
            get(db, "fund_accounts", account_id)
            blockers = reconciliation_close_gate(db, account_id, month)
            return {"fund_account_id": account_id,
                    "period_month": str(month), "blockers": blockers,
                    "ok": not blockers}

    def _month_end(month):
        from calendar import monthrange
        return month.replace(day=monthrange(month.year, month.month)[1])

    def derive_statement_balance(db, account, month):
        """Month-end bank balance decision rules (section 2.4):
        1) a statement file whose balance_as_of_date IS the month-end
           day supplies closing_balance directly;
        2) otherwise the latest determined balance before month-end
           plus the normative bank transactions up to month-end, only
           with a continuous-coverage proof recorded as the basis;
        3) otherwise the balance cannot be determined (None)."""
        end = _month_end(month)
        files = db.execute(
            """SELECT * FROM bank_statement_files
               WHERE tenant_id=? AND fund_account_id=? AND status='CONFIRMED'
               ORDER BY balance_as_of_date""",
            (TENANT_ID, account["id"])).fetchall()
        for stored in files:
            if stored["balance_as_of_date"] == end and \
                    stored["closing_balance"] is not None:
                return int(stored["closing_balance"]), "RULE1_FILE_CLOSING", {
                    "file_id": stored["id"],
                    "balance_as_of_date": str(end)}
        # Rule 2 base: previous month's confirmed reconciliation, or a
        # file closing balance dated before the month.
        base_amount, base_date, base_ref = None, None, None
        previous = db.execute(
            """SELECT * FROM fund_account_reconciliations
               WHERE tenant_id=? AND fund_account_id=?
                 AND status='CONFIRMED' AND period_month<?
               ORDER BY period_month DESC, revision DESC LIMIT 1""",
            (TENANT_ID, account["id"], month)).fetchone()
        if previous is not None and previous["statement_balance"] is not None:
            base_amount = int(previous["statement_balance"])
            base_date = _month_end(previous["period_month"])
            base_ref = f"reconciliation:{previous['id']}"
        for stored in files:
            if stored["balance_as_of_date"] is not None and \
                    stored["balance_as_of_date"] < month and \
                    stored["closing_balance"] is not None and \
                    (base_date is None
                     or stored["balance_as_of_date"] > base_date):
                base_amount = int(stored["closing_balance"])
                base_date = stored["balance_as_of_date"]
                base_ref = f"statement_file:{stored['id']}"
        if base_amount is None:
            return None, None, None
        # Continuity proof: confirmed files must cover (base_date, end]
        # without a gap (coverage period, falling back to the
        # transaction period of each file).
        covered_until = base_date
        spans = []
        for stored in files:
            start = stored["coverage_from"] or stored["period_from"]
            finish = stored["coverage_to"] or stored["period_to"]
            if finish is not None and finish > base_date and \
                    start is not None and start <= end:
                spans.append((start, finish, stored["id"]))
        spans.sort()
        for start, finish, file_id in spans:
            from datetime import timedelta
            if start > covered_until + timedelta(days=1):
                return None, None, None
            covered_until = max(covered_until, finish)
        if covered_until < end:
            return None, None, None
        txns = db.execute(
            """SELECT direction, amount FROM bank_transactions
               WHERE tenant_id=? AND fund_account_id=?
                 AND dedup_status<>'CONFIRMED_DUPLICATE'
                 AND status<>'EXCLUDED'
                 AND transaction_date>? AND transaction_date<=?""",
            (TENANT_ID, account["id"], base_date, end)).fetchall()
        # Batch B2 section 2.4 hardening: when statement parses carry
        # balance_after values, the balance chain from the base balance
        # must be continuous; a break defeats the completeness proof
        # and the derived balance may not be used.
        chain = db.execute(
            """SELECT t.direction, t.amount, p.balance_after
               FROM bank_transactions t
               JOIN bank_transaction_sources s
                 ON s.tenant_id=t.tenant_id AND s.bank_transaction_id=t.id
               JOIN bank_statement_line_parses p
                 ON p.tenant_id=s.tenant_id AND p.id=s.parse_id
               WHERE t.tenant_id=? AND t.fund_account_id=?
                 AND t.dedup_status<>'CONFIRMED_DUPLICATE'
                 AND t.status<>'EXCLUDED'
                 AND t.transaction_date>? AND t.transaction_date<=?
                 AND p.balance_after IS NOT NULL
               ORDER BY t.transaction_date, t.id""",
            (TENANT_ID, account["id"], base_date, end)).fetchall()
        if chain:
            running = base_amount
            for link in chain:
                running += int(link["amount"]) if \
                    link["direction"] == "IN" else -int(link["amount"])
                if running != int(link["balance_after"]):
                    return None, None, {
                        "continuity": "BROKEN",
                        "base_ref": base_ref,
                        "expected_balance": running,
                        "statement_balance_after":
                            int(link["balance_after"])}
            continuity_proof = "BALANCE_CHAIN_CONTINUOUS"
        else:
            continuity_proof = "COVERAGE_ONLY_NO_BALANCE_CHAIN"
        derived = base_amount + sum(
            int(t["amount"]) if t["direction"] == "IN"
            else -int(t["amount"]) for t in txns)
        return derived, "RULE2_DERIVED", {
            "base_ref": base_ref, "base_date": str(base_date),
            "base_amount": base_amount,
            "accumulated_rows": len(txns),
            "coverage_files": [file_id for _s, _f, file_id in spans],
            "continuity_proof": continuity_proof}

    def reconciliation_view(db, row):
        view = dict(row)
        for key in ("ledger_watermark", "bridge_items", "balance_basis",
                    "approval_snapshot"):
            if isinstance(view.get(key), (str, bytes)):
                view[key] = json.loads(view[key])
        derived = derived_balance(db, row["fund_account_id"],
                                  row["period_month"])
        view["unprocessed_items"] = db.execute(
            """SELECT id, transaction_date, direction, amount, status,
                      nature_kind FROM bank_transactions
               WHERE tenant_id=? AND fund_account_id=?
                 AND status IN ('IMPORTED','HELD')
                 AND transaction_date<=? ORDER BY id""",
            (TENANT_ID, row["fund_account_id"],
             _month_end(row["period_month"]))).fetchall()
        view["bridge_candidates"] = [
            {"fact_ref_type": "TRANSFER", "fact_ref_id": t["id"],
             "amount": int(t["amount"]),
             "direction": "LEDGER_ONLY"}
            for t in db.execute(
                """SELECT * FROM fund_transfer_instructions
                   WHERE tenant_id=? AND status='IN_TRANSIT'
                     AND (from_account_id=? OR to_account_id=?)""",
                (TENANT_ID, row["fund_account_id"],
                 row["fund_account_id"])).fetchall()]
        view["current_watermark"] = watermark_of(derived)
        return view

    @router.get("/reconciliations", dependencies=[Depends(finance)])
    def list_reconciliations(account_id: int = None):
        with connect() as db:
            clause = " AND fund_account_id=?" if account_id else ""
            params = (TENANT_ID, account_id) if account_id else (TENANT_ID,)
            rows = db.execute(
                f"""SELECT * FROM fund_account_reconciliations
                    WHERE tenant_id=?{clause}
                    ORDER BY period_month DESC, revision DESC""",
                params).fetchall()
            return [reconciliation_view(db, row) for row in rows]

    @router.post("/reconciliations/generate", status_code=201)
    def generate_reconciliation(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("fund_account_id", "period_month",
                                   "statement_balance",
                                   "statement_evidence_file_id"),
                         required=("fund_account_id", "period_month"))
        month = _check_month(values["period_month"], "period_month")

        def operation(db):
            # M-09: period lock before the account entity lock.
            lock_periods(db, [month], scope="reconciliation")
            account = get(db, "fund_accounts",
                          values["fund_account_id"], lock=True)
            if account["is_simulated"]:
                blocked(["模擬口座は照合対象外です"])
            current = current_reconciliation(db, account["id"], month)
            derived = derived_balance(db, account["id"], month)
            if current is not None and current["status"] == "CONFIRMED":
                stored = current["ledger_watermark"]
                if isinstance(stored, (str, bytes)):
                    stored = json.loads(stored)
                if watermark_of(derived) == stored:
                    return reconciliation_view(db, current)
            if values.get("statement_balance") is not None:
                if not _is_int(values["statement_balance"]):
                    invalid("statement_balance は整数で指定してください")
                if not _is_int(values.get("statement_evidence_file_id")):
                    blocked(["人工登記する月末銀行残高には証拠ファイルが"
                             "必須です"])
                get(db, "stored_files",
                    values["statement_evidence_file_id"])
                statement, method, basis = (
                    values["statement_balance"], "MANUAL_EVIDENCE",
                    {"file_id": values["statement_evidence_file_id"]})
            else:
                statement, method, basis = derive_statement_balance(
                    db, account, month)
            revision_row = db.execute(
                """SELECT COALESCE(MAX(revision),0) AS n
                   FROM fund_account_reconciliations
                   WHERE tenant_id=? AND fund_account_id=?
                     AND period_month=?""",
                (TENANT_ID, account["id"], month)).fetchone()
            if current is not None and current["status"] == "DRAFT":
                update(db, actor, "fund_account_reconciliations", current,
                       {"statement_balance": statement,
                        "balance_method": method,
                        "balance_basis": json.dumps(basis, default=str)
                        if basis is not None else None,
                        "ledger_balance": derived["ledger_balance"],
                        "ledger_watermark": json.dumps(
                            watermark_of(derived)),
                        "bridge_items": json.dumps(
                            current["bridge_items"]
                            if isinstance(current["bridge_items"], list)
                            else json.loads(current["bridge_items"] or "[]")),
                        "difference_amount":
                            (statement - derived["ledger_balance"])
                            if statement is not None else 0,
                        # M-19: regeneration is a substantive change;
                        # any earlier executive approval is void.
                        "approved_by": None, "approved_at": None,
                        "approval_snapshot": None})
                row_id = current["id"]
            else:
                row_id = insert(db, actor, "fund_account_reconciliations",
                                dict(
                                    fund_account_id=account["id"],
                                    period_month=month,
                                    revision=int(revision_row["n"]) + 1,
                                    statement_balance=statement,
                                    balance_method=method,
                                    balance_basis=json.dumps(
                                        basis, default=str)
                                    if basis is not None else None,
                                    ledger_balance=derived["ledger_balance"],
                                    ledger_watermark=json.dumps(
                                        watermark_of(derived)),
                                    bridge_items=json.dumps([]),
                                    difference_amount=(
                                        statement
                                        - derived["ledger_balance"])
                                    if statement is not None else 0,
                                    status="DRAFT"))
            audit103(db, actor, "g103.reconciliations.generate",
                     "fund_account_reconciliations", row_id,
                     note=f"method:{method}")
            return reconciliation_view(
                db, get(db, "fund_account_reconciliations", row_id))

        return write(operation)

    @router.post("/reconciliations/{row_id}/approve")
    def approve_reconciliation(row_id: int, payload: dict,
                               actor=Depends(executive)):
        """M-19: the executive approval FACT for a bridge-bearing
        reconciliation. Only a real executive call creates it; it binds
        revision, watermark, statement balance and the exact bridge
        items. The confirmer (hq_finance) can never create it by
        naming an executive in the confirm payload."""
        values = body_of(payload, ("bridge_items",),
                         required=("bridge_items",))
        bridge_items = values.get("bridge_items") or []

        def operation(db):
            peek = get(db, "fund_account_reconciliations", row_id)
            lock_periods(db, [peek["period_month"]],
                         scope="reconciliation")
            row = get(db, "fund_account_reconciliations", row_id,
                      lock=True)
            if row["status"] != "DRAFT":
                conflict(f"状態 {row['status']} では承認できません")
            account = get(db, "fund_accounts", row["fund_account_id"],
                          lock=True)
            derived = derived_balance(db, account["id"],
                                      row["period_month"])
            stored = row["ledger_watermark"]
            if isinstance(stored, (str, bytes)):
                stored = json.loads(stored)
            blockers = []
            if watermark_of(derived) != stored:
                blockers.append("台帳の水位標記が生成時から変化しています"
                                "（再生成が必要です）")
            if row["statement_balance"] is None:
                blockers.append("月末銀行残高が決定規則①②のいずれでも"
                                "確定できません")
            if not isinstance(bridge_items, list) or not bridge_items:
                invalid("bridge_items を 1 件以上指定してください")
            bridge_signed, item_blockers =                 validate_bridge_items(db, account, row, bridge_items)
            blockers.extend(item_blockers)
            if row["statement_balance"] is not None and not item_blockers:
                difference = int(row["statement_balance"]) \
                    - derived["ledger_balance"] - bridge_signed
                if difference != 0:
                    blockers.append(
                        f"未説明残差が {difference} 円あります"
                        "（残差≠0では承認できません）")
            if blockers:
                blocked(blockers)
            snapshot = {
                "revision": int(row["revision"]),
                "ledger_watermark": watermark_of(derived),
                "statement_balance": row["statement_balance"],
                "bridge_items": bridge_items,
                "bridge_signed": bridge_signed,
                "approved_by": actor.user_id}
            update(db, actor, "fund_account_reconciliations", row,
                   {"approved_by": actor.user_id,
                    "approved_at": datetime.utcnow(),
                    "approval_snapshot": json.dumps(
                        snapshot, ensure_ascii=False),
                    "bridge_items": json.dumps(bridge_items,
                                               ensure_ascii=False)})
            audit103(db, actor, "g103.reconciliations.approve",
                     "fund_account_reconciliations", row_id,
                     approval_ref=f"executive:{actor.user_id}",
                     note="照合承認事実（revision・水位・橋接明細・金額に"
                          "結合。承認後の実質変更で失効）")
            return reconciliation_view(
                db, get(db, "fund_account_reconciliations", row_id))

        return write(operation)

    @router.post("/reconciliations/{row_id}/confirm")
    def confirm_reconciliation(row_id: int, payload: dict,
                               actor=Depends(finance)):
        # M-19: executive_confirmed_by is NOT an accepted field any
        # more -- body_of rejects it as an unknown field (422). A
        # requester can no longer deputize an executive by naming one.
        values = body_of(payload, ("bridge_items",))
        bridge_items = values.get("bridge_items")

        def operation(db):
            # M-09: period lock on the reconciliation's period month
            # BEFORE the reconciliation / account entity locks.
            peek = get(db, "fund_account_reconciliations", row_id)
            lock_periods(db, [peek["period_month"]],
                         scope="reconciliation")
            row = get(db, "fund_account_reconciliations", row_id,
                      lock=True)
            if row["status"] != "DRAFT":
                conflict(f"状態 {row['status']} では確定できません")
            account = get(db, "fund_accounts", row["fund_account_id"],
                          lock=True)
            blockers = []
            derived = derived_balance(db, account["id"],
                                      row["period_month"])
            stored = row["ledger_watermark"]
            if isinstance(stored, (str, bytes)):
                stored = json.loads(stored)
            if watermark_of(derived) != stored:
                blockers.append("台帳の水位標記が生成時から変化しています"
                                "（再生成が必要です）")
            if row["statement_balance"] is None:
                blockers.append("月末銀行残高が決定規則①②のいずれでも"
                                "確定できません")
            items = bridge_items
            if items is None:
                items = _json_of(row["bridge_items"], []) or []
            if not isinstance(items, list):
                invalid("bridge_items は配列で指定してください")
            bridge_signed, item_blockers =                 validate_bridge_items(db, account, row, items)
            blockers.extend(item_blockers)
            # M-20: unidentified / unqualified anomalies are INDEPENDENT
            # blockers; they can never be netted away by bridge amounts.
            anomalies = db.execute(
                """SELECT COUNT(*) AS n FROM bank_transactions
                   WHERE tenant_id=? AND fund_account_id=?
                     AND status IN ('IMPORTED','HELD')
                     AND (nature_kind IS NULL
                          OR nature_kind='UNCLASSIFIED')""",
                (TENANT_ID, account["id"])).fetchone()["n"]
            if anomalies:
                blockers.append(
                    f"性質未明の未処理銀行取引が {anomalies} 件あります"
                    "（橋接では説明できず、独立の阻断事由です）")
            bridged_bank_ids = {int(i["fact_ref_id"]) for i in items
                                if isinstance(i, dict)
                                and i.get("fact_ref_type")
                                == "BANK_TRANSACTION"}
            # An unmatched OUT is an UNIDENTIFIED one: classified
            # transfer legs (nature INTERNAL_TRANSFER, linked from
            # fund_transfer_instructions) are timing items, not
            # anomalies, and are excluded here.
            unmatched_out = db.execute(
                """SELECT id FROM bank_transactions
                   WHERE tenant_id=? AND fund_account_id=?
                     AND direction='OUT' AND status IN ('IMPORTED','HELD')
                     AND (nature_kind IS NULL
                          OR nature_kind IN ('UNCLASSIFIED',
                                             'UNIDENTIFIED'))
                     AND id NOT IN (
                         SELECT out_bank_transaction_id
                         FROM fund_transfer_instructions
                         WHERE tenant_id=?
                           AND out_bank_transaction_id IS NOT NULL)
                     AND id NOT IN (
                         SELECT in_bank_transaction_id
                         FROM fund_transfer_instructions
                         WHERE tenant_id=?
                           AND in_bank_transaction_id IS NOT NULL)
                     AND transaction_date>=? AND transaction_date<=?""",
                (TENANT_ID, account["id"], TENANT_ID, TENANT_ID,
                 row["period_month"],
                 _month_end(row["period_month"]))).fetchall()
            unmatched_out = [t for t in unmatched_out
                             if int(t["id"]) not in bridged_bank_ids]
            if unmatched_out:
                blockers.append(
                    f"未突合 OUT が {len(unmatched_out)} 件あります"
                    "（橋接で相殺できず、独立の阻断事由です）")
            difference = None
            # Match approval: a rejected bridge set has no valid net amount
            # from which to report an unexplained residual.
            if row["statement_balance"] is not None and not item_blockers:
                difference = int(row["statement_balance"]) \
                    - derived["ledger_balance"] - bridge_signed
                if difference != 0:
                    blockers.append(
                        f"未説明残差が {difference} 円あります"
                        "（残差≠0では確定できません）")
            if items:
                blockers.extend(reconciliation_approval_blockers(
                    db, row, actor, items, derived))
            if blockers:
                with connect() as audit_db:
                    audit103(audit_db, actor,
                             "g103.reconciliations.confirm",
                             "fund_account_reconciliations", row_id,
                             result="REJECTED",
                             note="blockers:" + "／".join(blockers))
                    audit_db.commit()
                blocked(blockers)
            update(db, actor, "fund_account_reconciliations", row,
                   {"status": "CONFIRMED", "confirmed_by": actor.user_id,
                    "confirmed_at": datetime.utcnow(),
                    "bridge_items": json.dumps(items,
                                               ensure_ascii=False),
                    "difference_amount": difference})
            audit103(db, actor, "g103.reconciliations.confirm",
                     "fund_account_reconciliations", row_id,
                     approval_ref=f"executive:{row['approved_by']}"
                     if items else None)
            return reconciliation_view(
                db, get(db, "fund_account_reconciliations", row_id))

        return write(operation)

    # ==================================================================
    # Batch B2: sections 3 (bank statement import), 4 (attribution,
    # allocation, correction, tenant refunds). All money is BIGINT
    # integer yen; every write follows section 1.1 lock order (period
    # locks ascending, then entity locks) and section 1.2 auditing.
    # ==================================================================
    import csv as _csv
    import io as _io
    import uuid as _uuid
    from datetime import timedelta as _timedelta

    NATURE_KINDS = {"RENT_COLLECTION", "DEPOSIT_RECEIPT",
                    "INTERNAL_TRANSFER", "REFUND", "REMITTANCE_RETURN",
                    "GUARANTOR_PAYMENT", "OTHER", "UNCLASSIFIED"}
    PAYMENT_WHITELIST = {"RENT_COLLECTION", "DEPOSIT_RECEIPT",
                         "GUARANTOR_PAYMENT"}
    ALLOC_SIGN = ("CASE WHEN reversal_of_id IS NULL THEN amount "
                  "ELSE -ABS(amount) END")
    IMPORT_MAX_ROWS = 50000
    IMPORT_MAX_BYTES = 10 * 1024 * 1024

    def _today_jst():
        return (datetime.utcnow() + _timedelta(hours=9)).date()

    def _month_of(day):
        return day.replace(day=1)

    def ledger103(db, actor, *, account_id, contract_id, category,
                  entry_type, direction, amount, posting, source_type,
                  source_id, group, reversal_of_id=None, reason=None,
                  accounting_month=None):
        return insert(db, actor, "fund_ledger_entries", dict(
            entry_code=f"L-{_uuid.uuid4().hex}",
            transaction_group_id=group,
            fund_account_id=account_id, management_contract_id=contract_id,
            fund_category=category, entry_type=entry_type,
            direction=direction, amount=amount, posting_date=posting,
            accounting_month=accounting_month or _month_of(posting),
            source_type=source_type, source_id=source_id,
            reversal_of_id=reversal_of_id, reason=reason))

    def reclass_pair(db, actor, *, account_id, amount, from_contract,
                     from_category, to_contract, to_category, posting,
                     source_type, source_id, group, entry_type="RECLASSIFICATION",
                     accounting_month=None):
        """Section 4.1 reclassification: paired OUT/IN entries in one
        transaction group; account cash total and balance unchanged."""
        out_id = ledger103(
            db, actor, account_id=account_id, contract_id=from_contract,
            category=from_category, entry_type=entry_type, direction="OUT",
            amount=amount, posting=posting, source_type=source_type,
            source_id=source_id, group=group,
            accounting_month=accounting_month)
        in_id = ledger103(
            db, actor, account_id=account_id, contract_id=to_contract,
            category=to_category, entry_type=entry_type, direction="IN",
            amount=amount, posting=posting, source_type=source_type,
            source_id=source_id, group=group,
            accounting_month=accounting_month)
        return out_id, in_id

    def alloc_net(db, key, row_id):
        return int(db.execute(
            f"""SELECT COALESCE(SUM({ALLOC_SIGN}),0) AS total
                FROM payment_allocations
                WHERE tenant_id=? AND {key}=?""",
            (TENANT_ID, row_id)).fetchone()["total"])

    def charge_in_finalized_settlement(db, charge):
        """RW-8 (M-11): a charge whose contract x service month is
        already covered by a FINALIZED settlement is part of a
        settled historical fact; directly cancelling it would
        rewrite that history. Such charges may only move through
        the correction / compensation path."""
        return db.execute(
            """SELECT id FROM owner_settlements WHERE tenant_id=?
                 AND management_contract_id=? AND settlement_month=?
                 AND status='FINALIZED' LIMIT 1""",
            (TENANT_ID, int(charge["management_contract_id"]),
             charge["service_month"])).fetchone() is not None

    def refund_occupation(db, payment_id):
        """M-23/M-33 (RW-3) unified disposition gate: tenant refunds in
        APPROVED (occupation is taken at the approval action) or
        EXECUTED status consume the SAME payment remainder as
        allocations. Allocations, refund approval and refund execution
        all measure the remainder through this one occupation figure,
        so the two sides can no longer each spend the full remainder.
        RW-4 (M-07/M-40) reuses this helper for further disposition
        kinds."""
        row = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS total
               FROM tenant_refund_records WHERE tenant_id=?
                 AND source_payment_id=? AND status IN
                   ('APPROVED','EXECUTED')""",
            (TENANT_ID, payment_id)).fetchone()
        return int(row["total"])

    def _verified_opening_fact(db, txn):
        """M-21 (RW-3): a historical (<= cutoff) transaction counts as
        evidence for an already-booked opening fact ONLY when its
        nature_fact_ref resolves to a real opening fact whose amount
        AND account agree with the transaction. A string prefix such
        as 'OPENING...' proves nothing by itself. Accepted identities:
        OPENING_BALANCE:<entry_id> / LEDGER:<entry_id> pointing at an
        OPENING_BALANCE ledger entry, and OPENING_PAYMENT:<payment_id>
        pointing at an OPENING payment."""
        ref = (txn["nature_fact_ref"] or "") \
            if "nature_fact_ref" in txn.keys() else ""
        match = re.fullmatch(r"(?:OPENING_BALANCE|LEDGER):([0-9]+)", ref)
        if match:
            entry = db.execute(
                """SELECT * FROM fund_ledger_entries WHERE tenant_id=?
                   AND id=? AND source_type='OPENING_BALANCE'
                   AND direction='IN'""",
                (TENANT_ID, int(match.group(1)))).fetchone()
            if entry is not None and \
                    int(entry["amount"]) == int(txn["amount"]) and \
                    entry["fund_account_id"] == txn["fund_account_id"]:
                return entry
            return None
        # RW-7 (M-21-R2): an import row that a POSTED migration
        # batch itself carries as MATCHED is, by that posting, tied
        # to the batch's verified opening facts (the row IS the
        # matched historical record; see bank_fact_for_ref).
        if "batch_id" in txn.keys() and \
                txn["status"] in ("MATCHED", "CONVERTED"):
            posted = db.execute(
                """SELECT id FROM bank_transaction_import_batches
                   WHERE tenant_id=? AND id=? AND status='POSTED'""",
                (TENANT_ID, txn["batch_id"])).fetchone()
            if posted is not None:
                return txn
        match = re.fullmatch(r"OPENING_PAYMENT:([0-9]+)", ref)
        if match:
            payment = db.execute(
                """SELECT * FROM payments WHERE tenant_id=? AND id=?
                   AND source_type='OPENING'""",
                (TENANT_ID, int(match.group(1)))).fetchone()
            if payment is not None and \
                    int(payment["amount"]) == int(txn["amount"]) and \
                    payment["fund_account_id"] == txn["fund_account_id"]:
                return payment
            return None
        return None

    def _cutoff_boundary_for_account(db, account_id):
        """RW-9 (M-21): the cutoff boundary BINDING one account.
        Every POSTED migration batch declares its migration scope
        through its items: batches whose items carry fund_account_id
        values (OPENING_BALANCE / OPENING_PAYMENT items) apply ONLY
        to those accounts; a batch with no account-bearing item is
        an unscoped (tenant-wide) batch. The boundary for an
        account is the latest cutoff among the batches whose scope
        covers it -- a tenant-wide MAX across differently-scoped
        batches is never applied to an account a batch does not
        cover, so account A's genuine November receipt cannot be
        frozen as 'historical' by account B's later cutoff."""
        rows = db.execute(
            """SELECT id, cutoff_date FROM migration_batches
               WHERE tenant_id=? AND status='POSTED'
               ORDER BY cutoff_date""", (TENANT_ID,)).fetchall()
        boundary = None
        # G1-06 B4 additive connection (spec 7.2 / INV-A, coordinator
        # pre-ruling 10): the per-account cutoff fixed on the fund
        # account itself by the G1-06 OPENING posting (fund_accounts
        # .migration_cutoff_date) binds this account in exactly the
        # same way as a batch-scope boundary. Accounts whose column
        # is NULL are completely unaffected; the batch-derived
        # boundary above is unchanged.
        account_row = db.execute(
            """SELECT migration_cutoff_date FROM fund_accounts
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, int(account_id))).fetchone()
        if account_row is not None and \
                account_row["migration_cutoff_date"] is not None:
            boundary = account_row["migration_cutoff_date"]
        for batch in rows:
            scope = set()
            for item in db.execute(
                    """SELECT source_payload FROM migration_batch_items
                       WHERE tenant_id=? AND batch_id=?""",
                    (TENANT_ID, int(batch["id"]))).fetchall():
                payload = _json_of(item["source_payload"], None)
                if isinstance(payload, dict) and \
                        payload.get("fund_account_id") is not None:
                    try:
                        scope.add(int(payload["fund_account_id"]))
                    except (TypeError, ValueError):
                        pass
            if scope and int(account_id) not in scope:
                continue
            if boundary is None or batch["cutoff_date"] > boundary:
                boundary = batch["cutoff_date"]
        return boundary

    def _cutoff_state(db, txn):
        """RW-7 (M-21-R2 / decision ④) + RW-9 (M-21): three-way
        cutoff classification for a first-cash entrance.
          NORMAL  -- not historical for THIS account's bound
                     migration scope: book as new cash.
          HELD    -- historical with NO verified opening fact:
                     never book new cash.
          MATCHED -- historical with a VERIFIED opening fact: the
                     cash already exists as an opening fact, so the
                     entrance is evidence-only and must NOT book a
                     second cash fact.
        RW-9: the boundary is the account-bound migration scope
        (_cutoff_boundary_for_account), not a tenant MAX shared by
        assumption across differently-scoped migrations."""
        if txn["direction"] != "IN":
            return "NORMAL"
        boundary = _cutoff_boundary_for_account(
            db, int(txn["fund_account_id"]))
        if boundary is None:
            return "NORMAL"
        if txn["transaction_date"] <= boundary:
            if _verified_opening_fact(db, txn) is not None:
                return "MATCHED"
            return "HELD"
        return "NORMAL"

    def _cutoff_guard(db, txn):
        """M-21 (RW-3) shared cutoff guard: True only for the HELD
        state of _cutoff_state (kept for existing callers)."""
        return _cutoff_state(db, txn) == "HELD"

    def effective_attribution(db, payment_id):
        return db.execute(
            """SELECT * FROM payment_attributions
               WHERE tenant_id=? AND payment_id=? AND status='EFFECTIVE'""",
            (TENANT_ID, payment_id)).fetchone()

    def payment_components(db, payment, eval_month):
        rows = db.execute(
            f"""SELECT a.id, a.amount, a.reversal_of_id, c.service_month
                FROM payment_allocations a
                JOIN rent_charges c ON c.tenant_id=a.tenant_id
                    AND c.id=a.charge_id
                WHERE a.tenant_id=? AND a.payment_id=?""",
            (TENANT_ID, payment["id"])).fetchall()
        current = advance = 0
        for row in rows:
            signed = int(row["amount"]) if row["reversal_of_id"] is None \
                else -abs(int(row["amount"]))
            if row["service_month"] <= eval_month:
                current += signed
            else:
                advance += signed
        total = current + advance
        return {"current_amount": current, "advance_amount": advance,
                "allocated_amount": total,
                "unallocated_amount": int(payment["amount"]) - total}

    def payment_state(db, payment, eval_month=None):
        eval_month = eval_month or _month_of(_today_jst())
        comp = payment_components(db, payment, eval_month)
        if effective_attribution(db, payment["id"]) is None and \
                payment["management_contract_id"] is None:
            state = "UNIDENTIFIED"
        elif comp["allocated_amount"] == int(payment["amount"]) and \
                comp["advance_amount"] == 0 and comp["allocated_amount"] > 0:
            state = "FULLY_ALLOCATED"
        elif comp["allocated_amount"] == int(payment["amount"]) and \
                comp["advance_amount"] > 0:
            state = "ADVANCE"
        elif 0 < comp["allocated_amount"] < int(payment["amount"]):
            state = "PARTIALLY_ALLOCATED"
        else:
            state = "IDENTIFIED_UNALLOCATED"
        return dict(comp, state=state, evaluation_month=str(eval_month))

    def sync_payment_cache(db, actor, payment):
        comp = payment_components(db, payment, _month_of(_today_jst()))
        if comp["allocated_amount"] == int(payment["amount"]) and \
                comp["allocated_amount"] > 0:
            status = "ALLOCATED"
        elif comp["allocated_amount"] > 0:
            status = "PARTIALLY_ALLOCATED"
        else:
            status = "UNALLOCATED"
        if payment["status"] != status and payment["status"] != "REVERSED":
            update(db, actor, "payments", payment, {"status": status})
            payment = get(db, "payments", payment["id"])
        return payment

    def sync_charge_cache(db, actor, charge):
        collected = alloc_net(db, "charge_id", charge["id"])
        if charge["status"] == "CANCELLED":
            return charge
        status = "PAID" if collected == int(charge["amount"]) else \
            "PARTIALLY_PAID" if collected > 0 else "UNPAID"
        if charge["status"] != status:
            update(db, actor, "rent_charges", charge, {"status": status})
            charge = get(db, "rent_charges", charge["id"])
        return charge

    def charge_category_of(db, charge):
        snapshot = charge.get("beneficiary_snapshot")
        if isinstance(snapshot, (str, bytes)):
            snapshot = json.loads(snapshot or "{}")
        snapshot = snapshot or {}
        if snapshot.get("beneficiary_type") == "COMPANY":
            return "COMPANY_FUNDS"
        ctype = db.execute(
            "SELECT charge_code FROM charge_types WHERE tenant_id=? AND id=?",
            (TENANT_ID, charge["charge_type_id"])).fetchone()
        code = ctype["charge_code"] if ctype else ""
        return "OWNER_RENT" if code == "RENT" else "OWNER_OTHER"

    def migration_cutoffs(db):
        """RW-8 (M-21): sorted distinct cutoff dates of the
        tenant's POSTED migration batches only. The RW-7 widening
        to every registered batch let an unapproved DRAFT batch
        silently extend the historical boundary and freeze
        unrelated accounts' genuine new receipts as HELD; an
        unapproved batch delimits nothing."""
        rows = db.execute(
            """SELECT DISTINCT cutoff_date FROM migration_batches
               WHERE tenant_id=? AND status='POSTED'
               ORDER BY cutoff_date""",
            (TENANT_ID,)).fetchall()
        return [r["cutoff_date"] for r in rows]

    def migration_cutoff(db):
        cutoffs = migration_cutoffs(db)
        return cutoffs[-1] if cutoffs else None

    # ------------------------------------------------------------------
    # Section 3.1: CSV profiles (version rows are immutable; a change
    # is a new version) and the CSV / fixed-length parser pipeline.
    # ------------------------------------------------------------------
    def profile_view(row):
        view = dict(row)
        if isinstance(view.get("column_mapping"), (str, bytes)):
            view["column_mapping"] = json.loads(view["column_mapping"])
        return view

    @router.get("/bank-csv-profiles", dependencies=[Depends(finance)])
    def list_profiles():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM bank_csv_profiles WHERE tenant_id=?
                   ORDER BY bank_code, profile_name, profile_version""",
                (TENANT_ID,)).fetchall()
            return [profile_view(row) for row in rows]

    @router.post("/bank-csv-profiles", status_code=201)
    def create_profile(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("bank_code", "profile_name", "encoding",
                                   "header_row_index", "column_mapping",
                                   "date_format", "amount_sign_rule"),
                         required=("bank_code", "profile_name", "encoding",
                                   "column_mapping", "date_format",
                                   "amount_sign_rule"))
        # Section 3.1 (B5): the parser kind lives ON the profile. A
        # fixed-length (zengin) profile is marked either by
        # amount_sign_rule="ZENGIN_FIXED" or by column_mapping.format;
        # anything else is CSV (the default -- never guessed from the
        # file content at upload time).
        _mapping_in = values["column_mapping"]
        _is_fixed = isinstance(_mapping_in, dict) and (
            _mapping_in.get("format") == "ZENGIN_FIXED"
            or values.get("amount_sign_rule") == "ZENGIN_FIXED")
        if not isinstance(_mapping_in, dict) or (
                not _is_fixed and "transaction_date" not in _mapping_in):
            invalid("column_mapping には transaction_date が必要です")
        if _is_fixed:
            values["column_mapping"] = dict(
                _mapping_in, format="ZENGIN_FIXED")
            values["amount_sign_rule"] = "ZENGIN_FIXED"
            values["encoding"] = "Shift_JIS"
            values["date_format"] = values.get("date_format") or "%Y%m%d"
        if values["encoding"] not in ("Shift_JIS", "UTF-8"):
            invalid("encoding は Shift_JIS / UTF-8 のいずれかです")
        if values["amount_sign_rule"] not in (
                "IN_OUT_COLUMNS", "SIGNED_AMOUNT", "AMOUNT_WITH_DIRECTION",
                "ZENGIN_FIXED"):
            invalid("amount_sign_rule が正しくありません")

        def operation(db):
            row = db.execute(
                """SELECT COALESCE(MAX(profile_version),0) AS n
                   FROM bank_csv_profiles
                   WHERE tenant_id=? AND bank_code=? AND profile_name=?""",
                (TENANT_ID, values["bank_code"],
                 values["profile_name"])).fetchone()
            version = int(row["n"]) + 1
            mapping_json = json.dumps(values["column_mapping"],
                                      ensure_ascii=False, sort_keys=True)
            row_id = insert(db, actor, "bank_csv_profiles", dict(
                values, profile_version=version,
                header_row_index=values.get("header_row_index", 0),
                column_mapping=mapping_json, status="ACTIVE"))
            audit103(db, actor, "g103.bank_csv_profiles.create",
                     "bank_csv_profiles", row_id,
                     note=f"version:{version}")
            return profile_view(get(db, "bank_csv_profiles", row_id))

        return write(operation)

    def _parse_amount(raw):
        """Returns int yen or raises ValueError. Thousands separators are
        normalisable; a decimal point is a precision error (section 3.1
        file-level block, handled by the caller)."""
        text = str(raw).strip().replace(",", "").replace("¥", "") \
            .replace("円", "")
        if text in ("", "-"):
            return 0
        if "." in text:
            raise ValueError("PRECISION")
        return int(text)

    def _profile_format(profile):
        """Parser dispatch key (section 3.1, B5): the profile decides
        the format -- CSV by default, ZENGIN_FIXED only when the
        profile itself says so. Upload never sniffs the file."""
        mapping = profile["column_mapping"]
        if isinstance(mapping, (str, bytes)):
            mapping = json.loads(mapping)
        fmt = (mapping or {}).get("format")
        if fmt:
            return fmt
        return "ZENGIN_FIXED" if \
            profile["amount_sign_rule"] == "ZENGIN_FIXED" else "CSV"

    def _profile_mapping_hash(profile):
        mapping = profile["column_mapping"]
        if isinstance(mapping, (str, bytes)):
            mapping = json.loads(mapping)
        return hashlib.sha256(json.dumps(
            {"mapping": mapping, "date_format": profile["date_format"],
             "amount_sign_rule": profile["amount_sign_rule"],
             "encoding": profile["encoding"],
             "format": _profile_format(profile)},
            ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def _decode_rows(profile, raw_bytes):
        encoding = "shift_jis" if profile["encoding"] == "Shift_JIS" \
            else "utf-8"
        text = raw_bytes.decode(encoding)  # UnicodeDecodeError = blocker
        reader = list(_csv.reader(_io.StringIO(text)))
        header_index = int(profile["header_row_index"] or 0)
        if len(reader) <= header_index:
            raise ValueError("HEADER")
        header = reader[header_index]
        mapping = profile["column_mapping"]
        if isinstance(mapping, (str, bytes)):
            mapping = json.loads(mapping)

        def column_of(field):
            spec = mapping.get(field)
            if spec is None:
                return None
            if isinstance(spec, int):
                return spec
            try:
                return header.index(spec)
            except ValueError:
                raise ValueError("HEADER")

        columns = {}
        for field in ("transaction_date", "amount_in", "amount_out",
                      "amount", "direction", "balance_after",
                      "counterparty_name", "description",
                      "bank_transaction_ref", "account_number"):
            idx = column_of(field)
            if idx is not None:
                columns[field] = idx
        if "transaction_date" not in columns:
            raise ValueError("HEADER")
        if profile["amount_sign_rule"] == "IN_OUT_COLUMNS" and not (
                "amount_in" in columns or "amount_out" in columns):
            raise ValueError("HEADER")
        if profile["amount_sign_rule"] != "IN_OUT_COLUMNS" and \
                "amount" not in columns:
            raise ValueError("HEADER")
        return header, reader[header_index + 1:], columns

    def _parse_data_row(profile, columns, cells):
        """Returns (fields dict, format_error bool). A decimal amount is
        a file-level precision failure and raises ValueError."""
        def cell(field):
            idx = columns.get(field)
            if idx is None or idx >= len(cells):
                return None
            value = cells[idx]
            return value.strip() if isinstance(value, str) else value

        try:
            parsed_date = datetime.strptime(
                str(cell("transaction_date")), profile["date_format"]).date()
        except (TypeError, ValueError):
            return None, True
        rule = profile["amount_sign_rule"]
        try:
            if rule == "IN_OUT_COLUMNS":
                amount_in = _parse_amount(cell("amount_in") or "0")
                amount_out = _parse_amount(cell("amount_out") or "0")
                if amount_in and amount_out:
                    return None, True
                if amount_in:
                    direction, amount = "IN", amount_in
                elif amount_out:
                    direction, amount = "OUT", amount_out
                else:
                    return None, True
            elif rule == "SIGNED_AMOUNT":
                signed = _parse_amount(cell("amount") or "0")
                if signed == 0:
                    return None, True
                direction = "IN" if signed > 0 else "OUT"
                amount = abs(signed)
            else:
                amount = _parse_amount(cell("amount") or "0")
                raw_dir = str(cell("direction") or "")
                if amount == 0:
                    return None, True
                direction = "IN" if raw_dir in (
                    "IN", "入金", "入", "CREDIT") else "OUT" if raw_dir in (
                    "OUT", "出金", "出", "DEBIT") else None
                if direction is None:
                    return None, True
        except ValueError as error:
            if str(error) == "PRECISION":
                raise
            return None, True
        balance_after = None
        if cell("balance_after") not in (None, ""):
            try:
                balance_after = _parse_amount(cell("balance_after"))
            except ValueError as error:
                if str(error) == "PRECISION":
                    raise
                return None, True
        fields = {
            "transaction_date": parsed_date,
            "value_date": parsed_date,
            "direction": direction, "amount": amount,
            "counterparty_name": cell("counterparty_name"),
            "description": cell("description"),
            "bank_transaction_ref": cell("bank_transaction_ref") or None,
            "balance_after": balance_after,
            "account_number": cell("account_number"),
        }
        fields["row_hash"] = hashlib.sha256("|".join([
            str(parsed_date), direction, str(amount),
            fields["counterparty_name"] or "",
            fields["bank_transaction_ref"] or ""]).encode()).hexdigest()
        return fields, False

    # ------------------------------------------------------------------
    # Section 3.2: statement file registration (file-level idempotency)
    # ------------------------------------------------------------------
    def statement_file_view(db, row):
        view = dict(row)
        counts = db.execute(
            """SELECT p.classification, COUNT(*) AS n
               FROM bank_statement_line_parses p
               JOIN bank_statement_lines l
                 ON l.tenant_id=p.tenant_id AND l.id=p.statement_line_id
               WHERE p.tenant_id=? AND l.statement_file_id=?
                 AND p.is_current=1
               GROUP BY p.classification""",
            (TENANT_ID, row["id"])).fetchall()
        view["classification_counts"] = {
            (c["classification"] or "UNCLASSIFIED"): int(c["n"])
            for c in counts}
        view["continuity_warning"] = continuity_breaks(db, row["id"]) > 0
        return view

    @router.post("/bank-imports", status_code=201)
    def upload_statement(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("fund_account_id", "profile_id",
                                   "filename", "content_base64",
                                   "coverage_from", "coverage_to",
                                   "balance_as_of_date", "closing_balance",
                                   "file_account_number"),
                         required=("fund_account_id", "profile_id",
                                   "filename", "content_base64"))
        import base64 as _base64
        try:
            raw_bytes = _base64.b64decode(values["content_base64"],
                                          validate=True)
        except Exception:
            invalid("content_base64 が正しくありません")
        if len(raw_bytes) > IMPORT_MAX_BYTES:
            blocked([f"ファイルサイズが上限 {IMPORT_MAX_BYTES} バイトを"
                     "超えています（取込前に拒否）"])
        file_hash = hashlib.sha256(raw_bytes).hexdigest()

        def operation(db):
            account = get(db, "fund_accounts", values["fund_account_id"],
                          lock=True)
            if account["is_simulated"]:
                blocked(["模擬口座へは明細を取り込めません"])
            existing = db.execute(
                """SELECT * FROM bank_statement_files
                   WHERE tenant_id=? AND fund_account_id=? AND file_hash=?""",
                (TENANT_ID, account["id"], file_hash)).fetchone()
            if existing is not None:
                return {"duplicate": True,
                        "file": statement_file_view(db, existing)}
            profile = get(db, "bank_csv_profiles", values["profile_id"])
            mapping_hash = _profile_mapping_hash(profile)
            is_fixed = _profile_format(profile) == "ZENGIN_FIXED"
            stored_row = db.execute(
                """SELECT id FROM stored_files WHERE tenant_id=?
                   AND storage_key=?""",
                (TENANT_ID, f"bank-statements/{file_hash}")).fetchone()
            if stored_row is not None:
                stored_id = stored_row["id"]
            else:
                stored_id = insert(db, actor, "stored_files", dict(
                    storage_key=f"bank-statements/{file_hash}",
                    original_name=values["filename"],
                    mime_type="text/plain" if is_fixed else "text/csv",
                    size_bytes=len(raw_bytes), sha256=file_hash,
                    uploaded_by=actor.user_id, status="ACTIVE"))
            parse_error = None
            header, data_rows, columns = None, [], {}
            zheader = None
            parsed_rows = []
            if is_fixed:
                # Section 3.1 (B5): fixed-length dispatch -- the SAME
                # three-layer pipeline below consumes the parsed rows;
                # only the parser differs. Raw evidence lines keep the
                # original 120-byte record strings verbatim.
                try:
                    zheader, _zdata = parse_zengin_records(raw_bytes)
                    fixed_fields = zengin_statement_rows(
                        raw_bytes, direction="IN")
                    raw_records = zengin_raw_records(raw_bytes)
                except UnicodeDecodeError:
                    parse_error = "DECODE_FAILED"
                    fixed_fields, raw_records = [], []
                except ValueError:
                    parse_error = "HEADER_MISMATCH"
                    fixed_fields, raw_records = [], []
                if parse_error is None:
                    if len(fixed_fields) > IMPORT_MAX_ROWS:
                        blocked([f"行数が上限 {IMPORT_MAX_ROWS} 行を"
                                 "超えています（取込前に拒否）"])
                    data_records = [r for r in raw_records
                                    if r.startswith("2")]
                    if len(data_records) != len(fixed_fields):
                        parse_error = "HEADER_MISMATCH"
                    else:
                        header = [raw_records[0]] if raw_records and \
                            raw_records[0].startswith("1") else None
                        parsed_rows = [([rec], fields, False) for rec, fields
                                       in zip(data_records, fixed_fields)]
            else:
                try:
                    header, data_rows, columns = _decode_rows(profile, raw_bytes)
                except UnicodeDecodeError:
                    parse_error = "DECODE_FAILED"
                except ValueError:
                    parse_error = "HEADER_MISMATCH"
                data_rows = [r for r in data_rows
                             if any(str(c).strip() for c in r)]
                if parse_error is None and len(data_rows) > IMPORT_MAX_ROWS:
                    blocked([f"行数が上限 {IMPORT_MAX_ROWS} 行を超えています"
                             "（取込前に拒否）"])
                if parse_error is None:
                    for cells in data_rows:
                        try:
                            fields, is_error = _parse_data_row(
                                profile, columns, cells)
                        except ValueError:
                            parse_error = "PRECISION_INVALID"
                            parsed_rows = []
                            break
                        parsed_rows.append((cells, fields, is_error))
            dates = [f["transaction_date"] for _c, f, e in parsed_rows
                     if f is not None]
            fallback = values.get("coverage_from") or _today_jst()
            period_from = min(dates) if dates else _check_date(
                fallback, "coverage_from") if isinstance(
                fallback, str) else fallback
            period_to = max(dates) if dates else period_from
            total_in = sum(f["amount"] for _c, f, e in parsed_rows
                           if f and f["direction"] == "IN")
            total_out = sum(f["amount"] for _c, f, e in parsed_rows
                            if f and f["direction"] == "OUT")
            status = "REJECTED" if parse_error else "UPLOADED"
            file_id = insert(db, actor, "bank_statement_files", dict(
                fund_account_id=account["id"], profile_id=profile["id"],
                profile_version=profile["profile_version"],
                mapping_hash=mapping_hash, file_id=stored_id,
                file_hash=file_hash, period_from=period_from,
                period_to=period_to,
                coverage_from=values.get("coverage_from"),
                coverage_to=values.get("coverage_to"),
                balance_as_of_date=values.get("balance_as_of_date"),
                row_count=len(parsed_rows), total_in_amount=total_in,
                total_out_amount=total_out,
                closing_balance=values.get("closing_balance"),
                status=status,
                idempotency_key=f"stmtfile:{account['id']}:{file_hash}"))
            insert(db, actor, "file_links", dict(
                file_id=stored_id, entity_type="BANK_STATEMENT",
                entity_id=file_id, link_role="EVIDENCE",
                visibility_class="INTERNAL", linked_by=actor.user_id))
            if header is not None:
                raw_header = ",".join(str(c) for c in header)
                insert(db, actor, "bank_statement_lines", dict(
                    statement_file_id=file_id, row_seq=0,
                    raw_content=raw_header,
                    raw_hash=hashlib.sha256(
                        raw_header.encode()).hexdigest()))
            identity_mismatch = False
            if values.get("file_account_number") and \
                    account.get("bank_account_number"):
                identity_mismatch = str(
                    values["file_account_number"]).zfill(7) != str(
                    account["bank_account_number"]).zfill(7)
            if is_fixed and zheader and zheader.get("account_number") \
                    and account.get("bank_account_number"):
                if str(zheader["account_number"]).zfill(7) != str(
                        account["bank_account_number"]).zfill(7):
                    identity_mismatch = True
            for seq, (cells, fields, is_error) in enumerate(
                    parsed_rows, start=1):
                raw_content = ",".join(str(c) for c in cells)
                line_id = insert(db, actor, "bank_statement_lines", dict(
                    statement_file_id=file_id, row_seq=seq,
                    raw_content=raw_content,
                    raw_hash=hashlib.sha256(
                        raw_content.encode()).hexdigest()))
                if identity_mismatch:
                    is_error = True
                if fields is None:
                    fields = {"transaction_date": period_from,
                              "value_date": None, "direction": "IN",
                              "amount": 0, "counterparty_name": None,
                              "description": None,
                              "bank_transaction_ref": None,
                              "balance_after": None,
                              "row_hash": hashlib.sha256(
                                  raw_content.encode()).hexdigest()}
                insert(db, actor, "bank_statement_line_parses", dict(
                    statement_line_id=line_id, parse_revision=1,
                    profile_id=profile["id"],
                    profile_version=profile["profile_version"],
                    mapping_hash=mapping_hash,
                    bank_transaction_ref=fields["bank_transaction_ref"],
                    transaction_date=fields["transaction_date"],
                    value_date=fields["value_date"],
                    direction=fields["direction"],
                    amount=fields["amount"],
                    counterparty_name=fields["counterparty_name"],
                    description=fields["description"],
                    balance_after=fields["balance_after"],
                    row_hash=fields["row_hash"],
                    parse_status="FORMAT_ERROR" if is_error else "OK",
                    classification="FORMAT_ERROR" if is_error else None,
                    is_current=1))
            audit103(db, actor, "g103.bank_imports.upload",
                     "bank_statement_files", file_id,
                     result="REJECTED" if parse_error else "SUCCEEDED",
                     idempotency_key=f"stmtfile:{account['id']}:{file_hash}",
                     note=parse_error)
            row = get(db, "bank_statement_files", file_id)
            view = statement_file_view(db, row)
            view["parse_error"] = parse_error
            view["identity_mismatch"] = identity_mismatch
            return {"duplicate": False, "file": view}

        return write(operation)

    @router.get("/bank-imports", dependencies=[Depends(finance)])
    def list_statements():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM bank_statement_files WHERE tenant_id=?
                   ORDER BY id DESC""", (TENANT_ID,)).fetchall()
            return {"generated_at": datetime.utcnow().isoformat(),
                    "items": [statement_file_view(db, r) for r in rows]}

    @router.get("/bank-imports/{row_id}", dependencies=[Depends(finance)])
    def get_statement(row_id: int):
        with connect() as db:
            row = get(db, "bank_statement_files", row_id)
            view = statement_file_view(db, row)
            view["lines"] = db.execute(
                """SELECT l.id AS line_id, l.row_seq, l.raw_content,
                          p.id AS parse_id, p.parse_revision,
                          p.transaction_date, p.direction, p.amount,
                          p.counterparty_name, p.description,
                          p.bank_transaction_ref, p.balance_after,
                          p.parse_status, p.classification, p.judged_by,
                          p.judge_note
                   FROM bank_statement_lines l
                   LEFT JOIN bank_statement_line_parses p
                     ON p.tenant_id=l.tenant_id
                       AND p.statement_line_id=l.id AND p.is_current=1
                   WHERE l.tenant_id=? AND l.statement_file_id=?
                     AND l.row_seq>0 ORDER BY l.row_seq""",
                (TENANT_ID, row_id)).fetchall()
            return view

    def continuity_breaks(db, file_id):
        parses = db.execute(
            """SELECT p.* FROM bank_statement_line_parses p
               JOIN bank_statement_lines l
                 ON l.tenant_id=p.tenant_id AND l.id=p.statement_line_id
               WHERE p.tenant_id=? AND l.statement_file_id=?
                 AND p.is_current=1 AND p.parse_status='OK'
                 AND p.balance_after IS NOT NULL
               ORDER BY p.transaction_date, l.row_seq""",
            (TENANT_ID, file_id)).fetchall()
        breaks = 0
        previous = None
        for parse in parses:
            if previous is not None:
                expected = int(previous["balance_after"]) + (
                    int(parse["amount"]) if parse["direction"] == "IN"
                    else -int(parse["amount"]))
                if expected != int(parse["balance_after"]):
                    breaks += 1
            previous = parse
        return breaks

    # ------------------------------------------------------------------
    # Section 3.4: precheck four-way classification + section 3.5 state
    # machine. Judgements live on the parse revision and are never
    # overwritten by a re-precheck (a new revision starts unjudged).
    # ------------------------------------------------------------------
    def _create_txn(db, actor, account_id, parse, relation="PRIMARY"):
        txn_id = insert(db, actor, "bank_transactions", dict(
            fund_account_id=account_id,
            bank_transaction_ref=parse["bank_transaction_ref"],
            transaction_date=parse["transaction_date"],
            value_date=parse["value_date"], direction=parse["direction"],
            amount=parse["amount"],
            counterparty_name=parse["counterparty_name"],
            description=parse["description"], dedup_status="CLEAN",
            status="IMPORTED"))
        insert(db, actor, "bank_transaction_sources", dict(
            bank_transaction_id=txn_id,
            statement_line_id=parse["statement_line_id"],
            parse_id=parse["id"], relation=relation))
        return txn_id

    def _link_source(db, actor, txn_id, parse, relation, judge=None):
        existing = db.execute(
            """SELECT id FROM bank_transaction_sources
               WHERE tenant_id=? AND statement_line_id=?""",
            (TENANT_ID, parse["statement_line_id"])).fetchone()
        if existing:
            return existing["id"]
        values = dict(bank_transaction_id=txn_id,
                      statement_line_id=parse["statement_line_id"],
                      parse_id=parse["id"], relation=relation)
        if judge:
            values.update(judged_by=judge.user_id,
                          judged_at=datetime.utcnow(),
                          judge_note=judge_note_of(judge))
        return insert(db, actor, "bank_transaction_sources", values)

    def judge_note_of(actor):
        return getattr(actor, "_judge_note", None)

    @router.post("/bank-imports/{row_id}/precheck")
    def precheck_statement(row_id: int, actor=Depends(finance)):
        def operation(db):
            file_row = get(db, "bank_statement_files", row_id, lock=True)
            if file_row["status"] in ("CONFIRMED", "REJECTED"):
                conflict(f"状態 {file_row['status']} では再预检できません")
            account = get(db, "fund_accounts", file_row["fund_account_id"])
            parses = db.execute(
                """SELECT p.*, l.statement_file_id FROM bank_statement_line_parses p
                   JOIN bank_statement_lines l
                     ON l.tenant_id=p.tenant_id AND l.id=p.statement_line_id
                   WHERE p.tenant_id=? AND l.statement_file_id=?
                     AND p.is_current=1 ORDER BY l.row_seq""",
                (TENANT_ID, row_id)).fetchall()
            break_rows = set()
            ok_rows = [p for p in parses if p["parse_status"] == "OK"
                       and p["balance_after"] is not None]
            ok_rows.sort(key=lambda p: (p["transaction_date"], p["id"]))
            previous = None
            for parse in ok_rows:
                if previous is not None:
                    expected = int(previous["balance_after"]) + (
                        int(parse["amount"]) if parse["direction"] == "IN"
                        else -int(parse["amount"]))
                    if expected != int(parse["balance_after"]):
                        break_rows.add(parse["id"])
                previous = parse
            confirmed_ranges = db.execute(
                """SELECT period_from, period_to FROM bank_statement_files
                   WHERE tenant_id=? AND fund_account_id=? AND status='CONFIRMED'
                     AND id<>?""",
                (TENANT_ID, account["id"], row_id)).fetchall()
            for parse in parses:
                if parse["parse_status"] != "OK":
                    continue
                if parse["judged_by"] is not None:
                    continue  # human judgement is never overwritten
                existing_source = db.execute(
                    """SELECT s.*, t.dedup_status FROM bank_transaction_sources s
                       JOIN bank_transactions t
                         ON t.tenant_id=s.tenant_id
                           AND t.id=s.bank_transaction_id
                       WHERE s.tenant_id=? AND s.statement_line_id=?""",
                    (TENANT_ID, parse["statement_line_id"])).fetchone()
                if existing_source is not None:
                    classification = {
                        "PRIMARY": "NORMAL",
                        "DUPLICATE_EVIDENCE": "REF_MATCH",
                        "CONFLICT_EVIDENCE": "REF_CONFLICT",
                    }[existing_source["relation"]]
                    if parse["classification"] != classification:
                        update(db, actor, "bank_statement_line_parses",
                               parse, {"classification": classification})
                    continue
                classification = None
                ref = parse["bank_transaction_ref"]
                if ref:
                    twin = db.execute(
                        """SELECT * FROM bank_transactions
                           WHERE tenant_id=? AND fund_account_id=?
                             AND bank_transaction_ref=?""",
                        (TENANT_ID, account["id"], ref)).fetchone()
                    if twin is not None:
                        if int(twin["amount"]) == int(parse["amount"]) and \
                                twin["transaction_date"] == parse["transaction_date"] and \
                                twin["direction"] == parse["direction"]:
                            _link_source(db, actor, twin["id"], parse,
                                         "DUPLICATE_EVIDENCE")
                            classification = "REF_MATCH"
                        else:
                            classification = "REF_CONFLICT"
                    else:
                        _create_txn(db, actor, account["id"], parse)
                        if parse["direction"] == "OUT" or \
                                parse["id"] in break_rows or any(
                                    r["period_from"] <= parse["transaction_date"] <= r["period_to"]
                                    for r in confirmed_ranges):
                            classification = "NEEDS_CONFIRM"
                        else:
                            classification = "NORMAL"
                else:
                    similar = db.execute(
                        """SELECT t.id FROM bank_transactions t
                           WHERE t.tenant_id=? AND t.fund_account_id=?
                             AND t.transaction_date=? AND t.amount=?
                             AND t.counterparty_name=? AND t.status<>'EXCLUDED'
                           LIMIT 1""",
                        (TENANT_ID, account["id"], parse["transaction_date"],
                         parse["amount"],
                         parse["counterparty_name"])).fetchone()
                    if similar is not None:
                        classification = "SUSPECT_DUP"
                    else:
                        _create_txn(db, actor, account["id"], parse)
                        if parse["direction"] == "OUT" or \
                                parse["id"] in break_rows or any(
                                    r["period_from"] <= parse["transaction_date"] <= r["period_to"]
                                    for r in confirmed_ranges):
                            classification = "NEEDS_CONFIRM"
                        else:
                            classification = "NORMAL"
                if parse["classification"] != classification:
                    update(db, actor, "bank_statement_line_parses", parse,
                           {"classification": classification})
            if file_row["status"] == "UPLOADED":
                update(db, actor, "bank_statement_files", file_row,
                       {"status": "PRECHECKED"})
            audit103(db, actor, "g103.bank_imports.precheck",
                     "bank_statement_files", row_id)
            return statement_file_view(
                db, get(db, "bank_statement_files", row_id))

        return write(operation)

    @router.post("/bank-imports/parses/{parse_id}/judge")
    def judge_parse(parse_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("decision", "note"),
                         required=("decision",))
        decision = values["decision"]
        if decision not in ("REAL_TRANSACTION", "CONFIRMED_DUPLICATE",
                            "CONFIRM_NEEDS", "CONCLUDE_LINK"):
            invalid("decision が正しくありません")

        def operation(db):
            parse = get(db, "bank_statement_line_parses", parse_id,
                        lock=True)
            line = get(db, "bank_statement_lines",
                       parse["statement_line_id"])
            file_row = get(db, "bank_statement_files",
                           line["statement_file_id"], lock=True)
            account_id = file_row["fund_account_id"]
            actor._judge_note = values.get("note")
            if decision == "REAL_TRANSACTION":
                if parse["classification"] != "SUSPECT_DUP":
                    invalid("疑似重複行のみ別取引として判定できます")
                if not values.get("note"):
                    invalid("別取引の判定には根拠メモが必須です")
                _create_txn(db, actor, account_id, parse)
            elif decision == "CONFIRMED_DUPLICATE":
                if not values.get("note"):
                    invalid("重複の判定には根拠メモが必須です")
                twin = db.execute(
                    """SELECT t.id FROM bank_transactions t
                       JOIN bank_transaction_sources s
                         ON s.tenant_id=t.tenant_id
                           AND s.bank_transaction_id=t.id
                       WHERE t.tenant_id=? AND t.fund_account_id=?
                         AND t.transaction_date=? AND t.amount=?
                         AND t.counterparty_name=? LIMIT 1""",
                    (TENANT_ID, account_id, parse["transaction_date"],
                     parse["amount"],
                     parse["counterparty_name"])).fetchone()
                if twin is not None:
                    _link_source(db, actor, twin["id"], parse,
                                 "DUPLICATE_EVIDENCE", judge=actor)
            elif decision == "CONCLUDE_LINK":
                if parse["classification"] != "REF_CONFLICT":
                    invalid("身份衝突行のみ調査結論を記録できます")
                if not values.get("note"):
                    invalid("調査結論には根拠メモが必須です")
                twin = db.execute(
                    """SELECT * FROM bank_transactions
                       WHERE tenant_id=? AND fund_account_id=?
                         AND bank_transaction_ref=?""",
                    (TENANT_ID, account_id,
                     parse["bank_transaction_ref"])).fetchone()
                if twin is None:
                    invalid("關聯先の規範取引が見つかりません")
                _link_source(db, actor, twin["id"], parse,
                             "CONFLICT_EVIDENCE", judge=actor)
                update(db, actor, "bank_transactions", twin,
                       {"dedup_status": "CONFLICT_HELD"})
            elif decision == "CONFIRM_NEEDS":
                if parse["classification"] != "NEEDS_CONFIRM":
                    invalid("要確認行のみ確認できます")
            update(db, actor, "bank_statement_line_parses", parse,
                   {"judged_by": actor.user_id,
                    "judged_at": datetime.utcnow(),
                    "judge_note": values.get("note")})
            audit103(db, actor, "g103.bank_imports.judge",
                     "bank_statement_line_parses", parse_id,
                     note=f"{decision}:{values.get('note') or ''}")
            return get(db, "bank_statement_line_parses", parse_id)

        return write(operation)

    def _file_terminal_blockers(db, file_id):
        parses = db.execute(
            """SELECT p.* FROM bank_statement_line_parses p
               JOIN bank_statement_lines l
                 ON l.tenant_id=p.tenant_id AND l.id=p.statement_line_id
               WHERE p.tenant_id=? AND l.statement_file_id=?
                 AND p.is_current=1""",
            (TENANT_ID, file_id)).fetchall()
        blockers = []
        for parse in parses:
            if parse["parse_status"] != "OK":
                blockers.append(
                    f"行 {parse['statement_line_id']} は形式エラーのため"
                    "ファイル全体を差し戻してください")
            elif parse["classification"] in ("SUSPECT_DUP", "REF_CONFLICT") \
                    and parse["judged_by"] is None:
                blockers.append(
                    f"行 {parse['statement_line_id']} に未解決の HELD "
                    f"（{parse['classification']}）が残っています")
            elif parse["classification"] == "NEEDS_CONFIRM" and \
                    parse["judged_by"] is None:
                blockers.append(
                    f"行 {parse['statement_line_id']} は要確認のままです")
            elif parse["classification"] is None:
                blockers.append(
                    f"行 {parse['statement_line_id']} は未预检です")
        return blockers

    @router.post("/bank-imports/{row_id}/confirm")
    def confirm_statement(row_id: int, actor=Depends(finance)):
        def operation(db):
            file_row = get(db, "bank_statement_files", row_id, lock=True)
            if file_row["status"] not in ("UPLOADED", "PRECHECKED"):
                conflict(f"状態 {file_row['status']} では確定できません")
            blockers = _file_terminal_blockers(db, row_id)
            if blockers:
                blocked(blockers)
            update(db, actor, "bank_statement_files", file_row,
                   {"status": "CONFIRMED"})
            audit103(db, actor, "g103.bank_imports.confirm",
                     "bank_statement_files", row_id)
            return statement_file_view(
                db, get(db, "bank_statement_files", row_id))

        return write(operation)

    @router.post("/bank-imports/{row_id}/cancel")
    def cancel_statement(row_id: int, payload: dict,
                         actor=Depends(finance)):
        values = body_of(payload, ("reason",), required=("reason",))

        def operation(db):
            file_row = get(db, "bank_statement_files", row_id, lock=True)
            converted = db.execute(
                """SELECT COUNT(*) AS n FROM bank_transactions t
                   JOIN bank_transaction_sources s
                     ON s.tenant_id=t.tenant_id
                       AND s.bank_transaction_id=t.id
                   JOIN bank_statement_lines l
                     ON l.tenant_id=s.tenant_id
                       AND l.id=s.statement_line_id
                   WHERE t.tenant_id=? AND l.statement_file_id=?
                     AND t.status='CONVERTED'""",
                (TENANT_ID, row_id)).fetchone()["n"]
            if file_row["status"] == "CONFIRMED" and converted:
                blocked(["入金化済のファイルは取消できません"
                         "（行単位の更正フローで処理してください）"])
            if file_row["status"] in ("CANCELLED", "REJECTED"):
                conflict(f"状態 {file_row['status']} です")
            update(db, actor, "bank_statement_files", file_row,
                   {"status": "CANCELLED"})
            audit103(db, actor, "g103.bank_imports.cancel",
                     "bank_statement_files", row_id,
                     note=values["reason"])
            return statement_file_view(
                db, get(db, "bank_statement_files", row_id))

        return write(operation)

    @router.post("/bank-imports/{row_id}/reprecheck")
    def reprecheck_statement(row_id: int, payload: dict,
                             actor=Depends(finance)):
        values = body_of(payload, ("profile_id",),
                         required=("profile_id",))

        def operation(db):
            file_row = get(db, "bank_statement_files", row_id, lock=True)
            if file_row["status"] == "CONFIRMED":
                conflict("確定済ファイルは再预检できません")
            profile = get(db, "bank_csv_profiles", values["profile_id"])
            mapping_hash = _profile_mapping_hash(profile)
            lines = db.execute(
                """SELECT * FROM bank_statement_lines
                   WHERE tenant_id=? AND statement_file_id=? AND row_seq>0
                   ORDER BY row_seq""", (TENANT_ID, row_id)).fetchall()
            header_line = db.execute(
                """SELECT raw_content FROM bank_statement_lines
                   WHERE tenant_id=? AND statement_file_id=? AND row_seq=0""",
                (TENANT_ID, row_id)).fetchone()
            header = header_line["raw_content"].split(",") \
                if header_line else []
            # B5: re-precheck with a fixed-length profile re-parses the
            # stored raw records with the zengin parser (same dispatch
            # as upload; judgements are NOT carried to the new revision).
            repre_fixed = _profile_format(profile) == "ZENGIN_FIXED"
            fixed_fields = None
            if repre_fixed:
                records = ([header_line["raw_content"]] if header_line
                           else []) + [l["raw_content"] for l in lines]
                try:
                    fixed_fields = zengin_statement_rows(
                        "\n".join(records).encode("shift_jis"),
                        direction="IN")
                except ValueError:
                    blocked(["固定長レコードとして再预检できません"])
                if len(fixed_fields) != len(lines):
                    blocked(["固定長レコードとして再预检できません"])
            mapping = profile["column_mapping"]
            if isinstance(mapping, (str, bytes)):
                mapping = json.loads(mapping)
            columns = {}
            for field, spec in mapping.items():
                if isinstance(spec, int):
                    columns[field] = spec
                elif spec in header:
                    columns[field] = header.index(spec)
            for line_index, line in enumerate(lines):
                if repre_fixed:
                    fields, is_error = fixed_fields[line_index], False
                else:
                    cells = next(_csv.reader(
                        _io.StringIO(line["raw_content"])))
                    try:
                        fields, is_error = _parse_data_row(
                            profile, columns, cells)
                    except ValueError:
                        blocked(["金額の精度不正のため再预检できません"])
                db.execute(
                    """UPDATE bank_statement_line_parses SET is_current=0
                       WHERE tenant_id=? AND statement_line_id=?""",
                    (TENANT_ID, line["id"]))
                revision = db.execute(
                    """SELECT COALESCE(MAX(parse_revision),0) AS n
                       FROM bank_statement_line_parses
                       WHERE tenant_id=? AND statement_line_id=?""",
                    (TENANT_ID, line["id"])).fetchone()["n"]
                if fields is None:
                    fields = {"transaction_date": file_row["period_from"],
                              "value_date": None, "direction": "IN",
                              "amount": 0, "counterparty_name": None,
                              "description": None,
                              "bank_transaction_ref": None,
                              "balance_after": None,
                              "row_hash": line["raw_hash"]}
                insert(db, actor, "bank_statement_line_parses", dict(
                    statement_line_id=line["id"],
                    parse_revision=int(revision) + 1,
                    profile_id=profile["id"],
                    profile_version=profile["profile_version"],
                    mapping_hash=mapping_hash,
                    bank_transaction_ref=fields["bank_transaction_ref"],
                    transaction_date=fields["transaction_date"],
                    value_date=fields["value_date"],
                    direction=fields["direction"],
                    amount=fields["amount"],
                    counterparty_name=fields["counterparty_name"],
                    description=fields["description"],
                    balance_after=fields["balance_after"],
                    row_hash=fields["row_hash"],
                    parse_status="FORMAT_ERROR" if is_error else "OK",
                    classification="FORMAT_ERROR" if is_error else None,
                    is_current=1))
            update(db, actor, "bank_statement_files", file_row,
                   {"status": "UPLOADED", "profile_id": profile["id"],
                    "profile_version": profile["profile_version"],
                    "mapping_hash": mapping_hash})
            audit103(db, actor, "g103.bank_imports.reprecheck",
                     "bank_statement_files", row_id,
                     note=f"profile_version:{profile['profile_version']}")
            return statement_file_view(
                db, get(db, "bank_statement_files", row_id))

        return write(operation)

    # ------------------------------------------------------------------
    # Section 3.6: nature classification, isolation booking, conversion
    # to payments (cash booked exactly once), conversion cancellation
    # and the superseding re-conversion chain.
    # ------------------------------------------------------------------
    def txn_view(db, row):
        view = dict(row)
        view["isolated"] = db.execute(
            """SELECT COUNT(*) AS n FROM fund_ledger_entries
               WHERE tenant_id=? AND source_type='BANK_TXN' AND source_id=?
                 AND reversal_of_id IS NULL""",
            (TENANT_ID, row["id"])).fetchone()["n"] > 0
        return view

    @router.get("/bank-transactions", dependencies=[Depends(finance)])
    def list_txns(status: str = None, direction: str = None):
        with connect() as db:
            clause, params = "", [TENANT_ID]
            if status:
                clause += " AND status=?"
                params.append(status)
            if direction:
                clause += " AND direction=?"
                params.append(direction)
            rows = db.execute(
                f"""SELECT * FROM bank_transactions WHERE tenant_id=?{clause}
                    ORDER BY id DESC""", params).fetchall()
            return {"generated_at": datetime.utcnow().isoformat(),
                    "items": [txn_view(db, r) for r in rows]}

    @router.get("/bank-transactions/out-unmatched",
                dependencies=[Depends(finance)])
    def list_unmatched_out():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM bank_transactions
                   WHERE tenant_id=? AND direction='OUT'
                     AND (nature_fact_ref IS NULL
                          OR nature_kind<>'OUT_MATCHED')
                   ORDER BY id""", (TENANT_ID,)).fetchall()
            return {"generated_at": datetime.utcnow().isoformat(),
                    "queue": "RECONCILIATION_ANOMALY",
                    "items": [txn_view(db, r) for r in rows]}

    def _txn_file_status(db, txn_id):
        row = db.execute(
            """SELECT f.status FROM bank_statement_files f
               JOIN bank_statement_lines l
                 ON l.tenant_id=f.tenant_id AND l.statement_file_id=f.id
               JOIN bank_transaction_sources s
                 ON s.tenant_id=l.tenant_id AND s.statement_line_id=l.id
               WHERE s.tenant_id=? AND s.bank_transaction_id=? LIMIT 1""",
            (TENANT_ID, txn_id)).fetchone()
        return row["status"] if row else None

    @router.post("/bank-transactions/{row_id}/classify")
    def classify_txn(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("nature_kind", "nature_fact_ref"),
                         required=("nature_kind",))
        if values["nature_kind"] not in NATURE_KINDS:
            invalid("nature_kind が正しくありません")

        def operation(db):
            # M-09: period lock on the transaction month first
            # (preview read -> period lock -> locked re-read, the
            # same protocol as isolate/convert).
            preview = get(db, "bank_transactions", row_id)
            lock_periods(db, [_month_of(preview["transaction_date"])],
                         scope="bank_transaction")
            txn = get(db, "bank_transactions", row_id, lock=True)
            status = txn["status"]
            if values["nature_kind"] == "UNCLASSIFIED":
                status = "HELD"
            elif status == "HELD":
                status = "IMPORTED"
            update(db, actor, "bank_transactions", txn,
                   {"nature_kind": values["nature_kind"],
                    "nature_fact_ref": values.get("nature_fact_ref"),
                    "status": status})
            audit103(db, actor, "g103.bank_transactions.classify",
                     "bank_transactions", row_id,
                     note=values["nature_kind"])
            return txn_view(db, get(db, "bank_transactions", row_id))

        return write(operation)

    def _cash_entry_for_txn(db, txn_id):
        # An IN entry that has itself been reversed (conversion
        # cancellation) no longer represents live cash: a later
        # re-conversion must book fresh cash instead of treating the
        # reversed entry as an existing cash fact.
        return db.execute(
            """SELECT e.* FROM fund_ledger_entries e
               WHERE e.tenant_id=? AND e.source_type='BANK_TXN'
                 AND e.source_id=? AND e.reversal_of_id IS NULL
                 AND NOT EXISTS (SELECT 1 FROM fund_ledger_entries r
                     WHERE r.tenant_id=e.tenant_id
                       AND r.reversal_of_id=e.id)
               ORDER BY e.id LIMIT 1""",
            (TENANT_ID, txn_id)).fetchone()

    @router.post("/bank-transactions/{row_id}/isolate")
    def isolate_txn(row_id: int, actor=Depends(finance)):
        """Unidentified actual arrival: booked exactly once into the
        UNIDENTIFIED isolation category (counted in the account balance,
        excluded from settlement eligibility and remittance funds)."""
        def operation(db):
            preview = get(db, "bank_transactions", row_id)
            month = _month_of(preview["transaction_date"])
            lock_periods(db, [month])
            txn = get(db, "bank_transactions", row_id, lock=True)
            if txn["direction"] != "IN":
                invalid("IN 行のみ隔離入账できます")
            if _cash_entry_for_txn(db, row_id) is not None:
                return txn_view(db, txn)
            # RW-9 (M-40): isolation is a cash entrance under the
            # public claim -- a fact consumed by another entrance
            # (refund / repayment / execution) may not be booked
            # again as isolated cash.
            if bank_evidence_consumed(db, f"banktxn:{row_id}"):
                blocked(["銀行取引は既に別の現金事実に消費されて"
                         "います（統一資金身份主張・M-40）"])
            # M-21 (RW-3): isolation booking is a first-cash entrance
            # and shares the account cutoff guard with convert. The
            # qualification is re-checked on the LOCKED row (B2-7: no
            # stale pre-read may drive the HELD write); the HELD
            # marking is committed by returning the sentinel through
            # write() instead of raising inside the transaction.
            if _cutoff_guard(db, txn):
                update(db, actor, "bank_transactions", txn,
                       {"status": "HELD"})
                audit103(db, actor, "g103.bank_transactions.isolate",
                         "bank_transactions", row_id,
                         result="HELD_CUTOFF")
                return {"__held_cutoff__": row_id}
            if _cutoff_state(db, txn) == "MATCHED":
                # RW-7 (M-21-R2): the arrival is already booked as a
                # verified opening fact. Isolation is evidence-only:
                # mark the row, book NO new cash (the old code fell
                # through to ledger103 and duplicated the opening
                # cash whenever a fact was verified).
                update(db, actor, "bank_transactions", txn,
                       {"nature_kind": txn["nature_kind"]
                        or "UNCLASSIFIED", "status": "HELD"})
                audit103(db, actor, "g103.bank_transactions.isolate",
                         "bank_transactions", row_id,
                         result="MATCHED_OPENING_EVIDENCE_ONLY")
                return txn_view(db, get(db, "bank_transactions", row_id))
            ledger103(db, actor, account_id=txn["fund_account_id"],
                      contract_id=None, category="UNIDENTIFIED",
                      entry_type="RECEIPT", direction="IN",
                      amount=int(txn["amount"]),
                      posting=txn["transaction_date"],
                      source_type="BANK_TXN", source_id=row_id,
                      group=f"banktxn:{row_id}",
                      accounting_month=month)
            update(db, actor, "bank_transactions", txn,
                   {"nature_kind": txn["nature_kind"] or "UNCLASSIFIED",
                    "status": "HELD"})
            invalidate_reconciliations(db, actor, txn["fund_account_id"],
                                       month)
            audit103(db, actor, "g103.bank_transactions.isolate",
                     "bank_transactions", row_id)
            return txn_view(db, get(db, "bank_transactions", row_id))

        result = write(operation)
        if isinstance(result, dict) and result.get("__held_cutoff__"):
            blocked(["期初 cutoff 以前の取引で期初事実と突合できない"
                     "ため、隔離入账でも新規現金を作らず HELD とします"])
        return result

    def _payments_of_txn(db, txn_id):
        return db.execute(
            """SELECT * FROM payments WHERE tenant_id=?
               AND (idempotency_key=? OR idempotency_key LIKE ?)
               ORDER BY id""",
            (TENANT_ID, f"banktxn:{txn_id}", f"banktxn:{txn_id}:%")
            ).fetchall()

    @router.post("/bank-transactions/{row_id}/convert")
    def convert_txn(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("accounting_month",))

        def operation(db):
            preview = get(db, "bank_transactions", row_id)
            accounting = _check_month(values["accounting_month"],
                                      "accounting_month") \
                if values.get("accounting_month") else \
                _month_of(preview["transaction_date"])
            lock_periods(db, [accounting])
            # RW-9 (M-21): the evidence-only historical check uses
            # the SAME account-bound boundary as _cutoff_state.
            cutoff = _cutoff_boundary_for_account(
                db, int(preview["fund_account_id"]))
            txn = get(db, "bank_transactions", row_id, lock=True)
            existing = [p for p in _payments_of_txn(db, row_id)
                        if p["status"] != "REVERSED"]
            if existing:
                return {"payment": existing[-1], "idempotent": True}
            if txn["direction"] != "IN":
                invalid("IN 行のみ入金化できます")
            # M-21 (RW-3) + B2-7: the cutoff qualification is decided
            # on the LOCKED row's latest facts, never on the pre-lock
            # preview. A historical transaction without a verified
            # opening fact is marked HELD in THIS transaction and the
            # rejection is raised only after write() commits the
            # marking (sentinel return, the g102 post pattern).
            if _cutoff_guard(db, txn):
                update(db, actor, "bank_transactions", txn,
                       {"status": "HELD"})
                audit103(db, actor, "g103.bank_transactions.convert",
                         "bank_transactions", row_id,
                         result="HELD_CUTOFF")
                return {"__held_cutoff__": row_id}
            if _txn_file_status(db, row_id) != "CONFIRMED":
                blocked(["ファイルが CONFIRMED でないため入金化できません"])
            if txn["nature_kind"] not in PAYMENT_WHITELIST:
                blocked([f"性質 {txn['nature_kind']} は payments 化の"
                         "白名单外です（証拠關聯のみ）"])
            if txn["dedup_status"] not in ("CLEAN",):
                blocked([f"重複判定が終態ではありません"
                         f"（{txn['dedup_status']}）"])
            account = get(db, "fund_accounts", txn["fund_account_id"],
                          lock=True)
            existing = [p for p in _payments_of_txn(db, row_id)
                        if p["status"] != "REVERSED"]
            if existing:
                return {"payment": existing[-1], "idempotent": True}
            # RW-9 (M-40): conversion into a payment is a cash
            # entrance under the public claim -- with continuation:
            # a prior ISOLATION booking of this very fact is its
            # own first stage, not a foreign consumption (I30:
            # conversion after isolation creates the payment
            # without new cash). Every foreign claim (transfer
            # leg, refund, repayment, another fact's nature claim)
            # still blocks.
            if bank_evidence_consumed(db, f"banktxn:{row_id}",
                                      continuation=True):
                blocked(["銀行取引は既に別の現金事実に消費されて"
                         "います（統一資金身份主張・M-40）"])
            # B6 module B (spec 11.3, M-074): a bank fact already
            # absorbed by an incremental takeover is evidence-only on
            # the normal import side -- it must never regenerate a
            # cash fact. The canonical bank-fact identity is the
            # single shared function in domain_g106 (same function,
            # same normalisation rules as the takeover side). The
            # check is additive and fail-open only when the takeover
            # table does not exist yet (pre-B6 schema).
            absorbed_evidence_only = False
            try:
                from backend import domain_g106 as _g106_b6
                _fact_key = _g106_b6.canonical_bank_fact_key(
                    account.get("bank_account_number"),
                    txn["transaction_date"], int(txn["amount"]),
                    txn["counterparty_name"],
                    txn["bank_transaction_ref"])
                if _fact_key is not None:
                    _hit = db.execute(
                        """SELECT 1 FROM takeover_absorbed_identities
                           WHERE tenant_id=?
                             AND identity_kind='BANK_FACT'
                             AND identity_key=? AND status='ACTIVE'
                           LIMIT 1""",
                        (TENANT_ID, _fact_key)).fetchone()
                    absorbed_evidence_only = _hit is not None
            except Exception:  # noqa: BLE001 - pre-B6 schema / no key
                absorbed_evidence_only = False
            evidence_only = absorbed_evidence_only
            if cutoff is not None and txn["transaction_date"] <= cutoff:
                # M-21 (RW-3): evidence-only treatment requires a
                # VERIFIED opening fact (real identity: amount and
                # account agree) -- the old 'OPENING' string-prefix
                # test let any labelled row mint a payment against
                # unbooked historical cash.
                if _verified_opening_fact(db, txn) is not None:
                    evidence_only = True
            fact_ref = txn["nature_fact_ref"] or ""
            if fact_ref.startswith("LEDGER:"):
                entry = get(db, "fund_ledger_entries",
                            int(fact_ref.split(":", 1)[1]))
                if entry["direction"] == "IN" and \
                        int(entry["amount"]) == int(txn["amount"]) and \
                        entry["fund_account_id"] == txn["fund_account_id"]:
                    evidence_only = True
            prior = _payments_of_txn(db, row_id)
            seq = len(prior)
            key = f"banktxn:{row_id}" if seq == 0 else \
                f"banktxn:{row_id}:c{seq}"
            code = f"BP{row_id}" if seq == 0 else f"BP{row_id}C{seq}"
            party = db.execute(
                """SELECT id FROM parties WHERE tenant_id=?
                   AND display_name=? LIMIT 1""",
                (TENANT_ID, txn["counterparty_name"])).fetchone() \
                if txn["counterparty_name"] else None
            notes = {"origin_date": str(txn["transaction_date"]),
                     "accounting_month": str(accounting)}
            if seq:
                notes["supersedes_payment_id"] = int(prior[-1]["id"])
            payment_id = insert(db, actor, "payments", dict(
                payment_code=code, received_date=txn["transaction_date"],
                amount=int(txn["amount"]),
                payer_name=txn["counterparty_name"] or "",
                payer_party_id=party["id"] if party else None,
                payment_source="BANK_TRANSFER",
                fund_account_id=txn["fund_account_id"],
                management_contract_id=None,
                external_reference=txn["bank_transaction_ref"],
                idempotency_key=key, status="UNALLOCATED",
                notes=json.dumps(notes, ensure_ascii=False)))
            cash_entry = _cash_entry_for_txn(db, row_id)
            if not evidence_only and cash_entry is None:
                category = "DEPOSIT" if \
                    txn["nature_kind"] == "DEPOSIT_RECEIPT" \
                    else "UNIDENTIFIED"
                ledger103(db, actor, account_id=txn["fund_account_id"],
                          contract_id=None, category=category,
                          entry_type="RECEIPT", direction="IN",
                          amount=int(txn["amount"]),
                          posting=txn["transaction_date"],
                          source_type="BANK_TXN", source_id=row_id,
                          group=f"banktxn:{row_id}",
                          accounting_month=accounting)
            elif not evidence_only and cash_entry is not None and \
                    txn["nature_kind"] == "DEPOSIT_RECEIPT" and \
                    cash_entry["fund_category"] == "UNIDENTIFIED":
                reclass_pair(db, actor, account_id=txn["fund_account_id"],
                             amount=int(txn["amount"]), from_contract=None,
                             from_category="UNIDENTIFIED",
                             to_contract=None, to_category="DEPOSIT",
                             posting=txn["transaction_date"],
                             source_type="BANK_TXN_RECLASS",
                             source_id=row_id, group=f"banktxn:{row_id}")
            update(db, actor, "bank_transactions", txn,
                   {"payment_id": payment_id, "status": "CONVERTED"})
            invalidate_reconciliations(db, actor, txn["fund_account_id"],
                                       accounting)
            audit103(db, actor, "g103.bank_transactions.convert",
                     "bank_transactions", row_id,
                     idempotency_key=key,
                     note="evidence_only" if evidence_only else "cash")
            return {"payment": get(db, "payments", payment_id),
                    "idempotent": False}

        result = write(operation)
        if isinstance(result, dict) and result.get("__held_cutoff__"):
            blocked(["期初 cutoff 以前の取引で期初事実と突合"
                     "できないため、新規現金を作らず HELD とします"])
        return result

    @router.post("/bank-transactions/{row_id}/cancel-conversion")
    def cancel_conversion(row_id: int, payload: dict,
                          actor=Depends(finance)):
        values = body_of(payload, ("reason",), required=("reason",))

        def operation(db):
            month = _month_of(_today_jst())
            lock_periods(db, [month])
            txn = get(db, "bank_transactions", row_id, lock=True)
            payment = get(db, "payments", txn["payment_id"], lock=True) \
                if txn["payment_id"] else None
            if payment is None:
                invalid("入金化済の payments がありません")
            if alloc_net(db, "payment_id", payment["id"]) > 0:
                blocked(["有効消込があるため入金取消できません"
                         "（先に消込取消を行ってください）"])
            entries = db.execute(
                """SELECT * FROM fund_ledger_entries WHERE tenant_id=?
                   AND source_type IN ('BANK_TXN','BANK_TXN_RECLASS')
                   AND source_id=? AND reversal_of_id IS NULL""",
                (TENANT_ID, row_id)).fetchall()
            for entry in entries:
                ledger103(db, actor, account_id=entry["fund_account_id"],
                          contract_id=entry["management_contract_id"],
                          category=entry["fund_category"],
                          entry_type="REVERSAL",
                          direction="OUT" if entry["direction"] == "IN"
                          else "IN",
                          amount=int(entry["amount"]),
                          posting=_today_jst(),
                          source_type="BANK_TXN_REVERSAL",
                          source_id=row_id,
                          group=f"banktxn:{row_id}",
                          reversal_of_id=entry["id"],
                          reason=values["reason"], accounting_month=month)
            update(db, actor, "payments", payment, {"status": "REVERSED"})
            update(db, actor, "bank_transactions", txn,
                   {"payment_id": None, "status": "IMPORTED"})
            # Section 10.3 (B5): the cancellation is a fact that can
            # void the month -- invalidate the attributed contract's
            # SKIPPED in THIS transaction (same shared hook).
            _attr = effective_attribution(db, payment["id"])
            _cid = (_attr["management_contract_id"] if _attr else None) \
                or payment["management_contract_id"]
            if _cid:
                # M-08: the payment returns to the contract-wide
                # unallocated pool -- evidence for EVERY month.
                invalidate_skipped103(db, actor, int(_cid), month,
                                      scope="contract")
            audit103(db, actor, "g103.bank_transactions.cancel_conversion",
                     "bank_transactions", row_id, note=values["reason"])
            return {"payment_id": payment["id"], "reversed": True}

        return write(operation)

    # ------------------------------------------------------------------
    # Section 3.7: OUT matching (unique association, anomaly queue).
    # ------------------------------------------------------------------
    @router.get("/bank-transactions/{row_id}/out-candidates",
                dependencies=[Depends(finance)])
    def out_candidates(row_id: int):
        with connect() as db:
            txn = get(db, "bank_transactions", row_id)
            candidates = []
            for row in db.execute(
                    """SELECT id, paid_amount, paid_date, fund_account_id
                       FROM expense_payments WHERE tenant_id=?
                         AND paid_amount=? AND paid_date=?
                         AND fund_account_id=?""",
                    (TENANT_ID, txn["amount"], txn["transaction_date"],
                     txn["fund_account_id"])).fetchall():
                candidates.append({"fact_type": "EXPENSE_PAYMENT",
                                   "fact_id": row["id"],
                                   "amount": int(row["paid_amount"]),
                                   "date": str(row["paid_date"])})
            for row in db.execute(
                    """SELECT id, amount, out_funds_date FROM
                       fund_transfer_instructions WHERE tenant_id=?
                         AND amount=? AND from_account_id=?
                         AND out_bank_transaction_id=?""",
                    (TENANT_ID, txn["amount"], txn["fund_account_id"],
                     row_id)).fetchall():
                candidates.append({"fact_type": "TRANSFER",
                                   "fact_id": row["id"],
                                   "amount": int(row["amount"]),
                                   "date": str(row["out_funds_date"]),
                                   "same_transaction_ref": True})
            return {"bank_transaction_id": row_id,
                    "candidates": candidates}

    @router.post("/bank-transactions/{row_id}/match-out")
    def match_out(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("fact_type", "fact_id"),
                         required=("fact_type", "fact_id"))
        if values["fact_type"] not in ("EXPENSE_PAYMENT", "TRANSFER",
                                       "REMITTANCE", "FEE",
                                       "TENANT_REFUND"):
            invalid("fact_type が正しくありません")

        def operation(db):
            # M-09: period lock on the transaction month first.
            preview = get(db, "bank_transactions", row_id)
            lock_periods(db, [_month_of(preview["transaction_date"])],
                         scope="bank_transaction")
            txn = get(db, "bank_transactions", row_id, lock=True)
            if txn["direction"] != "OUT":
                invalid("OUT 行のみ突合できます")
            fact_ref = f"{values['fact_type']}:{values['fact_id']}"
            used = db.execute(
                """SELECT id FROM bank_transactions WHERE tenant_id=?
                   AND nature_fact_ref=? AND id<>?""",
                (TENANT_ID, fact_ref, row_id)).fetchone()
            if used is not None:
                blocked(["この出金事実は既に別の OUT 行に關聯済です"])
            fact = None
            if values["fact_type"] == "EXPENSE_PAYMENT":
                fact = get(db, "expense_payments", values["fact_id"])
                ok = int(fact["paid_amount"]) == int(txn["amount"]) and \
                    fact["paid_date"] == txn["transaction_date"] and \
                    fact["fund_account_id"] == txn["fund_account_id"]
            elif values["fact_type"] == "TRANSFER":
                fact = get(db, "fund_transfer_instructions",
                           values["fact_id"])
                ok = int(fact["amount"]) == int(txn["amount"]) and \
                    fact["from_account_id"] == txn["fund_account_id"]
            elif values["fact_type"] == "TENANT_REFUND":
                fact = get(db, "tenant_refund_records", values["fact_id"])
                ok = int(fact["amount"]) == int(txn["amount"])
            else:
                fact = get(db, "expense_payments", values["fact_id"])
                ok = int(fact["paid_amount"]) == int(txn["amount"])
            if not ok:
                blocked(["金額・日付・口座が一致しません"])
            update(db, actor, "bank_transactions", txn,
                   {"nature_kind": "OUT_MATCHED",
                    "nature_fact_ref": fact_ref})
            audit103(db, actor, "g103.bank_transactions.match_out",
                     "bank_transactions", row_id, ref=fact_ref)
            return txn_view(db, get(db, "bank_transactions", row_id))

        return write(operation)

    # ------------------------------------------------------------------
    # Section 4.1: attribution facts. payments.management_contract_id
    # is a derived cache synced in the same transaction under the
    # payment row lock; the attribution rows are the truth.
    # ------------------------------------------------------------------
    def _pool_entries_for_payment(db, payment):
        entries = db.execute(
            """SELECT * FROM fund_ledger_entries WHERE tenant_id=?
               AND source_type='payment' AND source_id=?""",
            (TENANT_ID, payment["id"])).fetchall()
        txn = db.execute(
            """SELECT id FROM bank_transactions
               WHERE tenant_id=? AND payment_id=?""",
            (TENANT_ID, payment["id"])).fetchone()
        if txn is not None:
            entries += db.execute(
                """SELECT * FROM fund_ledger_entries WHERE tenant_id=?
                   AND source_type IN ('BANK_TXN','BANK_TXN_RECLASS')
                   AND source_id=?""", (TENANT_ID, txn["id"])).fetchall()
        return entries

    def _pool_position(db, payment):
        """Net pool (UNIDENTIFIED / UNALLOCATED) amount attributable to
        this payment, from its own cash/reclassification entries."""
        total = 0
        for entry in _pool_entries_for_payment(db, payment):
            if entry["fund_category"] in ("UNIDENTIFIED", "UNALLOCATED"):
                total += int(entry["amount"]) if \
                    entry["direction"] == "IN" else -int(entry["amount"])
        return total

    def _apply_attribution(db, actor, payment, new_contract, basis_kind,
                           basis_detail, accounting, attributed_by=None):
        old = effective_attribution(db, payment["id"])
        seq_row = db.execute(
            """SELECT COALESCE(MAX(attribution_seq),0) AS n
               FROM payment_attributions WHERE tenant_id=? AND payment_id=?""",
            (TENANT_ID, payment["id"])).fetchone()
        if old is not None:
            update(db, actor, "payment_attributions", old,
                   {"status": "SUPERSEDED"})
        cleared = new_contract is None
        attr_id = insert(db, actor, "payment_attributions", dict(
            payment_id=payment["id"],
            attribution_seq=int(seq_row["n"]) + 1,
            management_contract_id=new_contract if not cleared else
            (old["management_contract_id"] if old else
             payment["management_contract_id"]),
            attributed_by=attributed_by or actor.user_id,
            basis_kind=basis_kind,
            basis_detail=json.dumps(basis_detail, ensure_ascii=False),
            accounting_month=accounting, occurred_at=datetime.utcnow(),
            status="CLEARED" if cleared else "EFFECTIVE",
            supersedes_id=old["id"] if old else None,
            idempotency_key=f"attr:{payment['id']}:{int(seq_row['n']) + 1}"))
        if cleared:
            # A CLEARED row is not EFFECTIVE, so current_key stays free;
            # record it as the latest fact by superseding the old row
            # (done above) and clearing the derived cache.
            pass
        update(db, actor, "payments", payment,
               {"management_contract_id": new_contract})
        pool = _pool_position(db, payment)
        if pool > 0:
            old_contract = old["management_contract_id"] if old else None
            from_cat = "UNALLOCATED" if old_contract is not None \
                else "UNIDENTIFIED"
            to_cat = "UNALLOCATED" if new_contract is not None \
                else "UNIDENTIFIED"
            if (old_contract, from_cat) != (new_contract, to_cat):
                reclass_pair(
                    db, actor, account_id=payment["fund_account_id"],
                    amount=pool, from_contract=old_contract,
                    from_category=from_cat, to_contract=new_contract,
                    to_category=to_cat, posting=_today_jst(),
                    source_type="payment_attribution", source_id=attr_id,
                    group=f"attr:{attr_id}", accounting_month=accounting)
        # M-08 (RW-5 sweep): an attribution changes the contract-wide
        # unallocated-payment evidence (disposition_evidence counts a
        # contract's UNALLOCATED payments across all months), so both
        # the old and the new contract's CONFIRMED SKIPPED rows are
        # invalidated in this transaction, over the whole contract.
        for _cid in {old["management_contract_id"] if old else None,
                     new_contract}:
            if _cid:
                invalidate_skipped103(db, actor, int(_cid), accounting,
                                      scope="contract")
        return attr_id

    def _normalize_name(name):
        return "".join(str(name or "").split()).upper()

    @router.post("/payments/{row_id}/attributions", status_code=201)
    def create_attribution(row_id: int, payload: dict,
                           actor=Depends(finance)):
        values = body_of(payload, ("management_contract_id", "basis_kind",
                                   "basis_detail", "accounting_month"),
                         required=("management_contract_id", "basis_kind"))
        if values["basis_kind"] not in ("AUTO_NAME_MATCH", "MANUAL",
                                        "OPENING", "CORRECTION"):
            invalid("basis_kind が正しくありません")

        def operation(db):
            accounting = _check_month(values["accounting_month"],
                                      "accounting_month") \
                if values.get("accounting_month") else \
                _month_of(_today_jst())
            lock_periods(db, [accounting])
            payment = get(db, "payments", row_id, lock=True)
            if alloc_net(db, "payment_id", row_id) > 0:
                blocked(["有効消込がある間は帰属を変更できません"
                         "（先に §4.5 の消込取消を行ってください）"])
            contract = get(db, "management_contracts",
                           values["management_contract_id"])
            assert_not_revoked103(db, "management_contracts", contract["id"])
            detail = values.get("basis_detail") or {}
            if values["basis_kind"] == "AUTO_NAME_MATCH":
                blockers = []
                leases = db.execute(
                    """SELECT mcu.management_contract_id, p.display_name
                       FROM leases l
                       JOIN management_contract_units mcu
                         ON mcu.tenant_id=l.tenant_id
                           AND mcu.unit_id=l.unit_id
                       JOIN lease_parties lp
                         ON lp.tenant_id=l.tenant_id AND lp.lease_id=l.id
                           AND lp.party_role='LESSEE' AND lp.is_primary=1
                       JOIN parties p ON p.tenant_id=lp.tenant_id
                           AND p.id=lp.party_id
                       WHERE l.tenant_id=? AND l.status IN
                           ('SIGNED','OCCUPIED','TERMINATION_PENDING')
                         AND l.registration_revoked_at IS NULL
                         AND p.registration_revoked_at IS NULL""",
                    (TENANT_ID,)).fetchall()
                matches = [l for l in leases
                           if _normalize_name(l["display_name"]) ==
                           _normalize_name(payment["payer_name"])]
                contracts = {l["management_contract_id"] for l in matches}
                if len(contracts) != 1:
                    blockers.append(
                        "自動帰属の候補契约が一意に定まりません")
                elif contracts != {values["management_contract_id"]}:
                    blockers.append(
                        "自動帰属の候補契约と指定契约が一致しません")
                same_name_parties = db.execute(
                    """SELECT COUNT(DISTINCT id) AS n FROM parties
                       WHERE tenant_id=? AND display_name=?""",
                    (TENANT_ID, payment["payer_name"])).fetchone()["n"]
                if int(same_name_parties) != 1:
                    blockers.append("同名義の party が複数存在します")
                if blockers:
                    blocked(blockers)
                detail = dict(detail, gate="AUTO_NAME_MATCH_4CONDITIONS",
                              matched_contracts=sorted(contracts))
            attr_id = _apply_attribution(
                db, actor, payment, values["management_contract_id"],
                values["basis_kind"], detail, accounting)
            audit103(db, actor, "g103.attributions.create",
                     "payment_attributions", attr_id,
                     ref=f"payment:{row_id}")
            return get(db, "payment_attributions", attr_id)

        return write(operation)

    @router.post("/payments/{row_id}/attributions/clear")
    def clear_attribution(row_id: int, payload: dict,
                          actor=Depends(finance)):
        values = body_of(payload, ("reason", "accounting_month"),
                         required=("reason",))

        def operation(db):
            accounting = _check_month(values["accounting_month"],
                                      "accounting_month") \
                if values.get("accounting_month") else \
                _month_of(_today_jst())
            lock_periods(db, [accounting])
            payment = get(db, "payments", row_id, lock=True)
            if alloc_net(db, "payment_id", row_id) > 0:
                blocked(["有効消込がある間は帰属を取消できません"])
            if effective_attribution(db, row_id) is None:
                invalid("有効な帰属がありません")
            attr_id = _apply_attribution(
                db, actor, payment, None, "CORRECTION",
                {"reason": values["reason"], "cleared": True}, accounting)
            audit103(db, actor, "g103.attributions.clear",
                     "payment_attributions", attr_id,
                     note=values["reason"])
            return get(db, "payment_attributions", attr_id)

        return write(operation)

    @router.get("/payments/{row_id}/attributions",
                dependencies=[Depends(finance)])
    def list_attributions(row_id: int):
        with connect() as db:
            get(db, "payments", row_id)
            return db.execute(
                """SELECT * FROM payment_attributions
                   WHERE tenant_id=? AND payment_id=?
                   ORDER BY attribution_seq""",
                (TENANT_ID, row_id)).fetchall()

    @router.post("/attributions/sync-opening")
    def sync_opening_attributions(actor=Depends(finance)):
        """Service-layer migration for existing payments (spec 4.1 /
        13.3C): one OPENING attribution row per payment that already
        carries a management_contract_id cache but no attribution fact.
        Idempotent: payments with any attribution row are skipped."""
        def operation(db):
            # M-22 (RW-3): the candidate scan only NOMINATES payments.
            # Every payment is then locked individually and its
            # migration eligibility, current attribution state and
            # cache are re-verified under the payment row lock -- the
            # unique key alone cannot prove the cache the migration
            # relied on is still the effective attribution. Boundary:
            # payments whose received month is already PREPARED /
            # CLOSED / REOPEN_REQUESTED are closed historical facts
            # and are never rewritten through this endpoint.
            ids = [row["id"] for row in db.execute(
                """SELECT p.id FROM payments p WHERE p.tenant_id=?
                   AND p.management_contract_id IS NOT NULL
                   AND NOT EXISTS (SELECT 1 FROM payment_attributions a
                       WHERE a.tenant_id=p.tenant_id
                         AND a.payment_id=p.id)""",
                (TENANT_ID,)).fetchall()]
            # RW-7 (M-09-R2): every candidate payment's received
            # month is period-locked (ascending, the unified order)
            # BEFORE any payment row lock is taken, so a month close
            # cannot race the attribution writes below.
            _months = sorted({_month_of(r["received_date"]) for r in
                              db.execute(
                                  """SELECT received_date FROM payments
                                     WHERE tenant_id=? AND id IN (%s)"""
                                  % ",".join("?" * len(ids)),
                                  (TENANT_ID, *ids)).fetchall()}) \
                if ids else []
            # Months already PREPARED / CLOSED / REOPEN_REQUESTED
            # are skipped by the loop below without any write, so
            # they are excluded from the lock set (locking a closed
            # month would 423 the whole sync, defeating the skip).
            _months = [m for m in _months if not (
                lambda period: period is not None and period["status"]
                in ("PREPARED", "CLOSED", "REOPEN_REQUESTED"))(
                    db.execute(
                        """SELECT status FROM month_closes
                           WHERE period=? ORDER BY snapshot_version
                           DESC""", (m.strftime("%Y-%m"),)).fetchone())]
            if _months:
                lock_periods(db, _months, scope="attribution")
            # RW-8 (M-09): the write set is EXACTLY the locked month
            # set. A month excluded at pre-read (then PREPARED /
            # CLOSED) that is lawfully REOPENED while this operation
            # runs must not slip into the write path through the
            # loop's status re-read -- it was never period-locked.
            # The loop below writes only for months in this set and
            # skips everything else, without consulting mutable
            # status again.
            _locked_months = {m.strftime("%Y-%m") for m in _months}
            created = skipped = 0
            for payment_id in ids:
                payment = get(db, "payments", payment_id, lock=True)
                if payment["management_contract_id"] is None or \
                        payment["status"] == "REVERSED":
                    skipped += 1
                    continue
                if db.execute(
                        """SELECT 1 FROM payment_attributions
                           WHERE tenant_id=? AND payment_id=? LIMIT 1""",
                        (TENANT_ID, payment_id)).fetchone():
                    skipped += 1
                    continue
                month = _month_of(payment["received_date"])
                if month.strftime("%Y-%m") not in _locked_months:
                    skipped += 1
                    continue
                seq = db.execute(
                    """SELECT COALESCE(MAX(attribution_seq),0) AS n
                       FROM payment_attributions
                       WHERE tenant_id=? AND payment_id=?""",
                    (TENANT_ID, payment_id)).fetchone()["n"]
                insert(db, actor, "payment_attributions", dict(
                    payment_id=payment["id"],
                    attribution_seq=int(seq) + 1,
                    management_contract_id=payment["management_contract_id"],
                    attributed_by=actor.user_id, basis_kind="OPENING",
                    basis_detail=json.dumps(
                        {"migration": "service-layer",
                         "source": "payments.management_contract_id"}),
                    accounting_month=month,
                    occurred_at=datetime.utcnow(), status="EFFECTIVE",
                    supersedes_id=None,
                    idempotency_key=f"attr:{payment['id']}:{int(seq) + 1}"))
                created += 1
            audit103(db, actor, "g103.attributions.sync_opening",
                     "payment_attributions", None,
                     note=f"created:{created} skipped:{skipped}")
            return {"created": created, "skipped": skipped}

        return write(operation)

    @router.get("/unidentified-payments", dependencies=[Depends(finance)])
    def unidentified_pool():
        with connect() as db:
            rows = db.execute(
                """SELECT p.* FROM payments p WHERE p.tenant_id=?
                   AND p.status<>'REVERSED'
                   AND p.management_contract_id IS NULL
                   AND NOT EXISTS (SELECT 1 FROM payment_attributions a
                       WHERE a.tenant_id=p.tenant_id AND a.payment_id=p.id
                         AND a.status='EFFECTIVE')
                   ORDER BY p.id""", (TENANT_ID,)).fetchall()
            items = []
            for row in rows:
                view = dict(row)
                view["state"] = payment_state(db, row)
                items.append(view)
            return {"generated_at": datetime.utcnow().isoformat(),
                    "items": items}

    @router.get("/payments/{row_id}/state", dependencies=[Depends(finance)])
    def get_payment_state(row_id: int, evaluation_month: str = None):
        with connect() as db:
            payment = get(db, "payments", row_id)
            eval_month = _check_month(evaluation_month,
                                      "evaluation_month") \
                if evaluation_month else None
            state = payment_state(db, payment, eval_month)
            state["payment_id"] = row_id
            state["attribution"] = effective_attribution(db, row_id)
            return state

    # ------------------------------------------------------------------
    # Sections 4.3/4.4: one verification entry for every allocation
    # (M-21). Auto execution, candidate approval and manual allocation
    # all pass through allocate_core under period + stable entity locks
    # with INV-11 recomputed on both sides inside the transaction.
    # ------------------------------------------------------------------
    def allocate_core(db, actor, payment_id, charge_id, amount, *,
                      basis, allocated_by=None, request_key=None):
        today = _today_jst()
        lock_periods(db, [_month_of(today)])
        payment = get(db, "payments", payment_id, lock=True)
        charge = get(db, "rent_charges", charge_id, lock=True)
        if request_key:
            # M-23 (RW-3): request-level idempotency. A network retry
            # of the SAME request (same key, same payment/charge/
            # amount) returns the original allocation instead of
            # minting a second allocation fact; the same key with a
            # different body is a conflict. Legitimate follow-up
            # allocations simply carry a new request key. The seq key
            # below remains only as the internal serial identity for
            # keyless internal callers (auto-run / candidate approve,
            # whose own basis checks are re-verified before calling).
            existing = db.execute(
                """SELECT * FROM payment_allocations WHERE tenant_id=?
                   AND idempotency_key=?""",
                (TENANT_ID, f"req:{request_key}")).fetchone()
            if existing is not None:
                if existing["payment_id"] == payment_id and \
                        existing["charge_id"] == charge_id and \
                        int(existing["amount"]) == amount and \
                        existing["reversal_of_id"] is None:
                    return existing
                conflict("冪等キーが異なる消込内容で再使用されました")
        if payment["status"] == "REVERSED":
            invalid("取消済みの入金は消込できません")
        if charge["status"] == "CANCELLED":
            invalid("取消済みの請款は消込できません")
        attribution = effective_attribution(db, payment_id)
        contract_id = attribution["management_contract_id"] \
            if attribution else payment["management_contract_id"]
        if contract_id is None:
            blocked(["未識別の入金は消込できません（先に帰属を確定して"
                     "ください）"])
        assert_not_revoked103(db, "management_contracts", contract_id)
        if charge.get("lease_id"):
            assert_not_revoked103(db, "leases", charge["lease_id"])
        if contract_id != charge["management_contract_id"]:
            blocked(["帰属先契约と請款の契约が一致しません"])
        if not _is_int(amount) or amount <= 0:
            invalid("amount は正の整数で指定してください")
        # M-23 (RW-3) unified gate: allocations and tenant-refund
        # occupations (APPROVED/EXECUTED) draw on ONE payment
        # remainder, measured here under the payment row lock.
        occupied = refund_occupation(db, payment_id)
        paid = alloc_net(db, "payment_id", payment_id) + occupied + amount
        if paid > int(payment["amount"]):
            blocked([f"消込・返還の統一累計 {paid} が入金額 "
                     f"{payment['amount']} を超えます（INV-11）"])
        collected = alloc_net(db, "charge_id", charge_id) + amount
        if collected > int(charge["amount"]):
            blocked([f"消込累計 {collected} が請款額 {charge['amount']} を"
                     "超えます（INV-11）"])
        if request_key:
            key = f"req:{request_key}"
        else:
            seq = db.execute(
                "SELECT COUNT(*) AS n FROM payment_allocations "
                "WHERE tenant_id=? AND payment_id=? AND charge_id=? "
                "AND reversal_of_id IS NULL",
                (TENANT_ID, payment_id, charge_id)).fetchone()["n"]
            key = f"g103alloc:{payment_id}:{charge_id}:{seq}:{amount}"
        allocation_id = insert(db, actor, "payment_allocations", dict(
            payment_id=payment_id, charge_id=charge_id,
            allocation_date=today, amount=amount,
            allocated_by=allocated_by or actor.user_id,
            idempotency_key=key, reversal_of_id=None, reason=basis))
        eval_month = _month_of(today)
        category = charge_category_of(db, charge)
        if charge["service_month"] > eval_month:
            category = "ADVANCE"
        reclass_pair(db, actor, account_id=payment["fund_account_id"],
                     amount=amount, from_contract=contract_id,
                     from_category="UNALLOCATED",
                     to_contract=contract_id, to_category=category,
                     posting=today, source_type="payment_allocation_g103",
                     source_id=allocation_id,
                     group=f"alloc:{allocation_id}")
        payment = get(db, "payments", payment_id)
        charge = get(db, "rent_charges", charge_id)
        sync_payment_cache(db, actor, payment)
        sync_charge_cache(db, actor, charge)
        audit103(db, actor, "g103.allocations.create",
                 "payment_allocations", allocation_id,
                 idempotency_key=key, note=basis)
        invalidate_skipped103(db, actor, contract_id,
                              charge["service_month"])
        return get(db, "payment_allocations", allocation_id)

    @router.post("/payments/{row_id}/allocations", status_code=201)
    def manual_allocate(row_id: int, payload: dict,
                        actor=Depends(finance)):
        values = body_of(payload, ("charge_id", "amount",
                                   "idempotency_key"),
                         required=("charge_id", "amount"))
        if values.get("idempotency_key") is not None:
            _check_str(values["idempotency_key"], "idempotency_key", 100)

        def operation(db):
            if g106_first_month_gate_blocks(db, "payment_allocation"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for payment_allocation")
            return allocate_core(db, actor, row_id, values["charge_id"],
                                 values["amount"], basis="MANUAL",
                                 request_key=values.get("idempotency_key"))

        return write(operation)

    def _candidate_for(db, payment, charge):
        remaining_payment = int(payment["amount"]) - \
            alloc_net(db, "payment_id", payment["id"])
        remaining_charge = int(charge["amount"]) - \
            alloc_net(db, "charge_id", charge["id"])
        txn_ref = payment["external_reference"]
        basis = None
        strength = "WEAK"
        if txn_ref and (txn_ref == charge["source_reference"] or
                        txn_ref == charge["charge_code"]):
            basis, strength = "BANK_REFERENCE", "STRONG"
        else:
            lease = db.execute(
                """SELECT p.display_name FROM leases l
                   JOIN parties p ON p.tenant_id=l.tenant_id
                       AND p.id=l.tenant_party_id
                   WHERE l.tenant_id=? AND l.id=?""",
                (TENANT_ID, charge["lease_id"])).fetchone()
            same_amount = db.execute(
                f"""SELECT COUNT(*) AS n FROM rent_charges c
                    WHERE c.tenant_id=? AND c.management_contract_id=?
                      AND c.status IN ('UNPAID','PARTIALLY_PAID')
                      AND c.amount - COALESCE((SELECT SUM({ALLOC_SIGN})
                          FROM payment_allocations a
                          WHERE a.tenant_id=c.tenant_id
                            AND a.charge_id=c.id),0) = ?""",
                (TENANT_ID, charge["management_contract_id"],
                 remaining_payment)).fetchone()["n"]
            if lease and _normalize_name(lease["display_name"]) == \
                    _normalize_name(payment["payer_name"]) and \
                    remaining_charge == remaining_payment and \
                    int(same_amount) == 1:
                basis, strength = "NAME_AMOUNT_UNIQUE", "STRONG"
            elif remaining_charge > 0:
                basis = "APPROXIMATE"
        if basis is None:
            return None
        amount = min(remaining_payment, remaining_charge)
        fingerprint = hashlib.sha256("|".join([
            str(payment["id"]), str(charge["id"]), basis,
            str(amount), str(remaining_charge),
            payment["payer_name"] or ""]).encode()).hexdigest()
        return {"payment_id": payment["id"], "charge_id": charge["id"],
                "basis_kind": basis, "strength": strength,
                "amount": amount,
                "amount_diff": abs(remaining_payment - remaining_charge),
                "payment_remaining": remaining_payment,
                "charge_remaining": remaining_charge,
                "fingerprint": fingerprint}

    def _rejected_fingerprints(db):
        rows = db.execute(
            """SELECT reason FROM audit_events
               WHERE action='g103.allocations.candidate_rejected'""",
            ()).fetchall()
        rejected = set()
        for row in rows:
            try:
                detail = json.loads(row["reason"] or "{}")
            except (TypeError, ValueError):
                continue
            if detail.get("idempotency_key"):
                rejected.add(detail["idempotency_key"])
        return rejected

    @router.get("/payments/{row_id}/allocation-candidates",
                dependencies=[Depends(finance)])
    def allocation_candidates(row_id: int):
        with connect() as db:
            payment = get(db, "payments", row_id)
            attribution = effective_attribution(db, row_id)
            contract_id = attribution["management_contract_id"] \
                if attribution else payment["management_contract_id"]
            if contract_id is None:
                return {"generated_at": datetime.utcnow().isoformat(),
                        "candidates": []}
            charges = db.execute(
                """SELECT * FROM rent_charges WHERE tenant_id=?
                   AND management_contract_id=?
                   AND status IN ('UNPAID','PARTIALLY_PAID')
                   ORDER BY service_month, id""",
                (TENANT_ID, contract_id)).fetchall()
            rejected = _rejected_fingerprints(db)
            candidates = []
            for charge in charges:
                candidate = _candidate_for(db, payment, charge)
                if candidate and candidate["fingerprint"] not in rejected:
                    candidates.append(candidate)
            candidates.sort(key=lambda c: (c["amount_diff"],
                                           0 if c["strength"] == "STRONG"
                                           else 1))
            return {"generated_at": datetime.utcnow().isoformat(),
                    "candidates": candidates}

    @router.post("/allocation-candidates/approve", status_code=201)
    def approve_candidate(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("payment_id", "charge_id",
                                   "fingerprint"),
                         required=("payment_id", "charge_id",
                                   "fingerprint"))

        def operation(db):
            payment = get(db, "payments", values["payment_id"])
            charge = get(db, "rent_charges", values["charge_id"])
            current = _candidate_for(db, payment, charge)
            if current is None or \
                    current["fingerprint"] != values["fingerprint"]:
                conflict("候補の根拠が変化したため失効しました（EXPIRED）")
            if current["amount"] != int(charge["amount"]) - \
                    alloc_net(db, "charge_id", charge["id"]) or \
                    current["amount"] != int(payment["amount"]) - \
                    alloc_net(db, "payment_id", payment["id"]):
                conflict("候補の根拠が変化したため失効しました（EXPIRED）")
            return allocate_core(db, actor, values["payment_id"],
                                 values["charge_id"], current["amount"],
                                 basis=f"CANDIDATE:{current['basis_kind']}")

        return write(operation)

    @router.post("/allocation-candidates/reject")
    def reject_candidate(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("payment_id", "charge_id",
                                   "fingerprint", "reason"),
                         required=("payment_id", "charge_id",
                                   "fingerprint", "reason"))

        def operation(db):
            audit103(db, actor, "g103.allocations.candidate_rejected",
                     "payment_allocations", None,
                     idempotency_key=values["fingerprint"],
                     note=values["reason"])
            return {"rejected": True,
                    "fingerprint": values["fingerprint"]}

        return write(operation)

    @router.post("/payments/{row_id}/allocations/auto-run")
    def auto_allocate(row_id: int, actor=Depends(finance)):
        """Strong-basis only, single charge, full amount (section 4.3).
        The strong basis and candidate uniqueness are re-verified
        immediately before execution inside allocate_core's locks."""
        def operation(db):
            payment = get(db, "payments", row_id)
            attribution = effective_attribution(db, row_id)
            contract_id = attribution["management_contract_id"] \
                if attribution else payment["management_contract_id"]
            if contract_id is None:
                return {"executed": False, "reason": "UNIDENTIFIED"}
            charges = db.execute(
                """SELECT * FROM rent_charges WHERE tenant_id=?
                   AND management_contract_id=?
                   AND status IN ('UNPAID','PARTIALLY_PAID')""",
                (TENANT_ID, contract_id)).fetchall()
            strong = []
            for charge in charges:
                candidate = _candidate_for(db, payment, charge)
                if candidate and candidate["strength"] == "STRONG" and \
                        candidate["amount"] == \
                        candidate["charge_remaining"] == \
                        candidate["payment_remaining"]:
                    strong.append(candidate)
            if len(strong) != 1:
                return {"executed": False,
                        "reason": "NO_UNIQUE_STRONG_CANDIDATE",
                        "candidates": len(strong)}
            candidate = strong[0]
            allocation = allocate_core(
                db, actor, row_id, candidate["charge_id"],
                candidate["amount"],
                basis=f"AUTO:{candidate['basis_kind']}")
            return {"executed": True, "allocation": allocation}

        return write(operation)

    # ------------------------------------------------------------------
    # Section 4.5: allocation correction (reversal + re-allocation),
    # advance maturity reclassification, FINALIZED compensation path.
    # ------------------------------------------------------------------
    @router.post("/allocations/{row_id}/reverse")
    def reverse_allocation_g103(row_id: int, payload: dict,
                                actor=Depends(finance)):
        values = body_of(payload, ("reason",), required=("reason",))

        def operation(db):
            today = _today_jst()
            lock_periods(db, [_month_of(today)])
            original = get(db, "payment_allocations", row_id, lock=True)
            if original["reversal_of_id"] is not None:
                conflict("取消記録自体は取消できません")
            if db.execute(
                    """SELECT 1 FROM payment_allocations
                       WHERE tenant_id=? AND reversal_of_id=? LIMIT 1""",
                    (TENANT_ID, row_id)).fetchone():
                conflict("この消込は取消済みです")
            payment = get(db, "payments", original["payment_id"],
                          lock=True)
            charge = get(db, "rent_charges", original["charge_id"],
                         lock=True)
            finalized = db.execute(
                """SELECT s.id FROM settlement_lines l
                   JOIN owner_settlements s
                     ON s.tenant_id=l.tenant_id AND s.id=l.settlement_id
                   WHERE l.tenant_id=? AND l.source_type='payment_allocation'
                     AND l.source_id=? AND s.status='FINALIZED' LIMIT 1""",
                (TENANT_ID, row_id)).fetchone()
            reversal_id = insert(db, actor, "payment_allocations", dict(
                payment_id=payment["id"], charge_id=charge["id"],
                allocation_date=today, amount=int(original["amount"]),
                allocated_by=actor.user_id,
                idempotency_key=f"g103allocrev:{row_id}",
                reversal_of_id=row_id, reason=values["reason"]))
            legs = db.execute(
                """SELECT * FROM fund_ledger_entries WHERE tenant_id=?
                   AND source_type='payment_allocation_g103'
                   AND source_id=? AND reversal_of_id IS NULL""",
                (TENANT_ID, row_id)).fetchall()
            for leg in legs:
                ledger103(db, actor, account_id=leg["fund_account_id"],
                          contract_id=leg["management_contract_id"],
                          category=leg["fund_category"],
                          entry_type="ALLOCATION_REVERSAL",
                          direction="OUT" if leg["direction"] == "IN"
                          else "IN",
                          amount=int(leg["amount"]), posting=today,
                          source_type="payment_allocation_g103",
                          source_id=reversal_id,
                          group=f"alloc:{row_id}",
                          reversal_of_id=leg["id"],
                          reason=values["reason"])
            sync_payment_cache(db, actor, get(db, "payments",
                                             payment["id"]))
            sync_charge_cache(db, actor, get(db, "rent_charges",
                                            charge["id"]))
            # Section 4.5 linked reversals whose engines live in later
            # batches: the CASH_COLLECTED management-fee difference
            # recalculation (section 5) and the TENANT_PAYMENT_ALLOCATED
            # matched/pending + W_t reversal (section 6) are driven from
            # these recorded hook facts.
            audit103(db, actor, "g103.allocations.mgmtfee_recalc_requested",
                     "payment_allocations", row_id,
                     ref=f"reversal:{reversal_id}",
                     note="CASH_COLLECTED difference recalculation required")
            audit103(db, actor,
                     "g103.allocations.fulfillment_reversal_requested",
                     "payment_allocations", row_id,
                     ref=f"reversal:{reversal_id}",
                     note="TENANT_PAYMENT_ALLOCATED matched/pending and "
                          "W_t transfer reversal required (section 6)")
            # B3 (section 4.5 linkage, receiving side): the reversal now
            # drives both engines in THIS transaction.
            _contract_id = charge["management_contract_id"]
            _roots = db.execute(
                """SELECT * FROM management_fee_accruals WHERE tenant_id=?
                   AND management_contract_id=? AND accrual_kind='ORIGINAL'
                   AND basis_type='CASH_COLLECTED' AND period_month=?
                   FOR UPDATE""",
                (TENANT_ID, _contract_id, charge["service_month"])).fetchall()
            for _root in _roots:
                run_fee_generation(db, actor, int(_contract_id),
                                   charge["service_month"],
                                   posted_month=_month_of(today))
            _tenant_rows = db.execute(
                """SELECT * FROM liability_fulfillments WHERE tenant_id=?
                   AND fulfillment_type='TENANT_PAYMENT_ALLOCATED'
                   AND source_kind='ALLOCATION' AND source_id=?
                   FOR UPDATE""",
                (TENANT_ID, row_id)).fetchall()
            for _trow in _tenant_rows:
                _already = db.execute(
                    """SELECT COUNT(*) AS n FROM liability_fulfillments
                       WHERE tenant_id=? AND fulfillment_type='REVERSAL'
                         AND reversal_of_id=?""",
                    (TENANT_ID, _trow["id"])).fetchone()
                if int(_already["n"]):
                    continue
                insert(db, actor, "liability_fulfillments", dict(
                    liability_id=_trow["liability_id"],
                    fulfillment_type="REVERSAL",
                    amount=-int(_trow["amount"]),
                    matched_amount=(-int(_trow["matched_amount"])
                                    if _trow["matched_amount"] is not None else None),
                    pending_amount=(-int(_trow["pending_amount"])
                                    if _trow["pending_amount"] is not None else None),
                    payment_id=None, source_kind="ALLOCATION",
                    source_id=row_id, reversal_of_id=_trow["id"],
                    accounting_month=_month_of(today),
                    idempotency_key=f"tenantpayrev:{_trow['id']}:{reversal_id}"))
                _transfers = db.execute(
                    """SELECT * FROM liability_fulfillments WHERE tenant_id=?
                       AND fulfillment_type='ADVANCE_RECOVERY'
                       AND source_kind='ALLOCATION' AND source_id=?
                       FOR UPDATE""",
                    (TENANT_ID, _trow["id"])).fetchall()
                for _transfer in _transfers:
                    _t_rev = db.execute(
                        """SELECT COUNT(*) AS n FROM liability_fulfillments
                           WHERE tenant_id=? AND fulfillment_type='REVERSAL'
                             AND reversal_of_id=?""",
                        (TENANT_ID, _transfer["id"])).fetchone()
                    if int(_t_rev["n"]):
                        continue
                    insert(db, actor, "liability_fulfillments", dict(
                        liability_id=_transfer["liability_id"],
                        fulfillment_type="REVERSAL",
                        amount=-int(_transfer["amount"]),
                        matched_amount=None, pending_amount=None,
                        payment_id=_transfer["payment_id"],
                        source_kind="ALLOCATION", source_id=row_id,
                        reversal_of_id=_transfer["id"],
                        accounting_month=_month_of(today),
                        idempotency_key=f"wttransferrev:{_transfer['id']}:{reversal_id}"))
            # Section 10.3 (B5): the reversal fact voids the charge
            # month's SKIPPED in THIS transaction (same shared hook).
            invalidate_skipped103(db, actor,
                                  int(charge["management_contract_id"]),
                                  charge["service_month"])
            audit103(db, actor, "g103.allocations.reversed",
                     "payment_allocations", reversal_id,
                     ref=f"original:{row_id}", note=values["reason"])
            return {"reversal": get(db, "payment_allocations", reversal_id),
                    "compensation": finalized is not None,
                    "finalized_settlement_id":
                        finalized["id"] if finalized else None}

        return write(operation)

    @router.post("/allocations/advance-maturity")
    def advance_maturity(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("evaluation_month",),
                         required=("evaluation_month",))
        eval_month = _check_month(values["evaluation_month"],
                                  "evaluation_month")

        def operation(db):
            lock_periods(db, [eval_month])
            rows = db.execute(
                f"""SELECT a.id, a.payment_id, c.service_month,
                           c.id AS charge_id FROM payment_allocations a
                    JOIN rent_charges c ON c.tenant_id=a.tenant_id
                        AND c.id=a.charge_id
                    WHERE a.tenant_id=? AND a.reversal_of_id IS NULL
                      AND c.service_month=?
                      AND NOT EXISTS (SELECT 1 FROM payment_allocations r
                          WHERE r.tenant_id=a.tenant_id
                            AND r.reversal_of_id=a.id)""",
                (TENANT_ID, eval_month)).fetchall()
            matured = 0
            for row in rows:
                done = db.execute(
                    """SELECT 1 FROM fund_ledger_entries WHERE tenant_id=?
                       AND source_type='ADVANCE_MATURITY' AND source_id=?
                       LIMIT 1""", (TENANT_ID, row["id"])).fetchone()
                if done:
                    continue
                legs = db.execute(
                    """SELECT * FROM fund_ledger_entries WHERE tenant_id=?
                       AND source_type='payment_allocation_g103'
                       AND source_id=? AND fund_category='ADVANCE'
                       AND direction='IN'""",
                    (TENANT_ID, row["id"])).fetchall()
                if not legs:
                    continue
                payment = get(db, "payments", row["payment_id"])
                charge = get(db, "rent_charges", row["charge_id"])
                category = charge_category_of(db, charge)
                for leg in legs:
                    reclass_pair(
                        db, actor, account_id=payment["fund_account_id"],
                        amount=int(leg["amount"]),
                        from_contract=leg["management_contract_id"],
                        from_category="ADVANCE",
                        to_contract=leg["management_contract_id"],
                        to_category=category, posting=_today_jst(),
                        source_type="ADVANCE_MATURITY",
                        source_id=row["id"], group=f"maturity:{row['id']}",
                        entry_type="ADVANCE_MATURITY")
                    matured += 1
            audit103(db, actor, "g103.allocations.advance_maturity",
                     "payment_allocations", None,
                     note=f"evaluation_month:{eval_month} matured:{matured}")
            return {"matured": matured, "evaluation_month": str(eval_month)}

        return write(operation)

    # ------------------------------------------------------------------
    # Section 4.6: ended-contract unallocated / advance liabilities and
    # the dedicated tenant refund register (tenant_refund_records).
    # ------------------------------------------------------------------
    def refund_remainder(db, payment, exclude_refund_id=None):
        if exclude_refund_id is None:
            refunds = refund_occupation(db, payment["id"])
        else:
            refunds = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS total
                   FROM tenant_refund_records WHERE tenant_id=?
                     AND source_payment_id=? AND status IN
                       ('APPROVED','EXECUTED') AND id<>?""",
                (TENANT_ID, payment["id"],
                 exclude_refund_id)).fetchone()["total"]
        return int(payment["amount"]) - \
            alloc_net(db, "payment_id", payment["id"]) - int(refunds)

    @router.get("/tenant-refunds/liabilities",
                dependencies=[Depends(finance)])
    def refund_liabilities():
        with connect() as db:
            rows = db.execute(
                """SELECT p.*, mc.status AS contract_status
                   FROM payments p
                   JOIN management_contracts mc
                     ON mc.tenant_id=p.tenant_id
                       AND mc.id=p.management_contract_id
                   WHERE p.tenant_id=? AND mc.status='ENDED'
                     AND p.status<>'REVERSED' ORDER BY p.id""",
                (TENANT_ID,)).fetchall()
            items = []
            for row in rows:
                view = dict(row)
                view["refundable_remainder"] = refund_remainder(db, row)
                view["state"] = payment_state(db, row)
                if view["refundable_remainder"] > 0:
                    items.append(view)
            return {"generated_at": datetime.utcnow().isoformat(),
                    "items": items}

    @router.get("/tenant-refunds", dependencies=[Depends(finance)])
    def list_refunds():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM tenant_refund_records WHERE tenant_id=?
                   ORDER BY id DESC""", (TENANT_ID,)).fetchall()
            return {"generated_at": datetime.utcnow().isoformat(),
                    "items": rows}

    @router.post("/tenant-refunds", status_code=201)
    def create_refund(payload: dict, actor=Depends(finance)):
        # M-33 (RW-3): creation is a DRAFT by the drafter ONLY. There
        # is no approved_by input any more (the field is rejected as
        # unknown): approval is a separate, real executive action on
        # /tenant-refunds/{id}/approve that binds the payment source,
        # the amount, the full pre-refund snapshot and the drafter.
        values = body_of(payload, ("source_payment_id", "amount",
                                   "payee_snapshot", "idempotency_key"),
                         required=("source_payment_id", "amount",
                                   "payee_snapshot"))
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("amount は正の整数で指定してください")
        if not isinstance(values["payee_snapshot"], dict):
            invalid("payee_snapshot はオブジェクトで指定してください")
        if values.get("idempotency_key") is not None:
            _check_str(values["idempotency_key"], "idempotency_key", 100)

        def operation(db):
            payment = get(db, "payments", values["source_payment_id"],
                          lock=True)
            if values.get("idempotency_key"):
                existing = db.execute(
                    """SELECT * FROM tenant_refund_records
                       WHERE tenant_id=? AND idempotency_key=?""",
                    (TENANT_ID,
                     f"req:{values['idempotency_key']}")).fetchone()
                if existing is not None:
                    same = (
                        existing["source_payment_id"] == payment["id"]
                        and int(existing["amount"]) == values["amount"]
                        and existing["payee_snapshot"]
                        == json.dumps(values["payee_snapshot"],
                                      ensure_ascii=False))
                    if not same:
                        conflict("冪等キーが異なる返還内容で"
                                 "再使用されました")
                    return existing
            if payment.get("management_contract_id"):
                assert_not_revoked103(
                    db, "management_contracts",
                    payment["management_contract_id"])
            remainder = refund_remainder(db, payment)
            if values["amount"] > remainder:
                blocked([f"有効返還累計が未消込・前受残額 {remainder} 円を"
                         "超えます"])
            if values.get("idempotency_key"):
                key = f"req:{values['idempotency_key']}"
            else:
                count = db.execute(
                    """SELECT COUNT(*) AS n FROM tenant_refund_records
                       WHERE tenant_id=? AND source_payment_id=?""",
                    (TENANT_ID, payment["id"])).fetchone()["n"]
                key = f"trefund:{payment['id']}:{int(count) + 1}:" \
                      f"{values['amount']}"
            row_id = insert(db, actor, "tenant_refund_records", dict(
                source_payment_id=payment["id"], amount=values["amount"],
                payee_snapshot=json.dumps(values["payee_snapshot"],
                                          ensure_ascii=False),
                approved_by=None, evidence_ref=None,
                ledger_entry_id=None, status="DRAFT",
                idempotency_key=key))
            audit103(db, actor, "g103.tenant_refunds.create",
                     "tenant_refund_records", row_id,
                     idempotency_key=key)
            return get(db, "tenant_refund_records", row_id)

        return write(operation)

    @router.post("/tenant-refunds/{row_id}/approve")
    def approve_refund(row_id: int, payload: dict,
                       actor=Depends(executive)):
        """M-33 (RW-3): the REAL executive approval action. The
        approver is the authenticated actor performing this call --
        never a user id supplied by the drafter. Approval binds the
        payment source, the amount, the complete pre-refund snapshot
        (payee snapshot + payment amount + allocated net + refundable
        remainder at approval time) and the drafter, and takes the
        occupation in the unified M-23 gate."""
        body_of(payload, ())

        def operation(db):
            record = get(db, "tenant_refund_records", row_id, lock=True)
            if record["status"] != "DRAFT":
                conflict(f"状態 {record['status']} では承認できません")
            if record["created_by"] == actor.user_id:
                blocked(["返還の承認は起票者以外の executive が"
                         "行ってください"])
            payment = get(db, "payments", record["source_payment_id"],
                          lock=True)
            remainder = refund_remainder(db, payment,
                                         exclude_refund_id=row_id)
            if int(record["amount"]) > remainder:
                blocked([f"承認時点の未消込・前受残額 {remainder} 円を"
                         "超える返還は承認できません（統一額度）"])
            payee = record["payee_snapshot"]
            if isinstance(payee, (str, bytes)):
                payee = json.loads(payee or "{}")
            snapshot = {
                "source_payment_id": int(record["source_payment_id"]),
                "amount": int(record["amount"]),
                "payee_snapshot": payee,
                "drafter": record["created_by"],
                "payment_amount": int(payment["amount"]),
                "allocated_net": alloc_net(db, "payment_id",
                                           payment["id"]),
                "refundable_remainder_before": remainder,
            }
            update(db, actor, "tenant_refund_records", record,
                   {"status": "APPROVED", "approved_by": actor.user_id,
                    "approved_at": datetime.utcnow(),
                    "approval_snapshot": json.dumps(
                        snapshot, ensure_ascii=False)})
            audit103(db, actor, "g103.tenant_refunds.approve",
                     "tenant_refund_records", row_id,
                     approval_ref=f"executive:{actor.user_id}",
                     idempotency_key=record["idempotency_key"])
            return get(db, "tenant_refund_records", row_id)

        return write(operation)

    @router.post("/tenant-refunds/{row_id}/execute")
    def execute_refund(row_id: int, payload: dict,
                       actor=Depends(finance)):
        values = body_of(payload, ("evidence_bank_transaction_id",),
                         required=("evidence_bank_transaction_id",))

        def operation(db):
            if g106_first_month_gate_blocks(db, "refund_execute"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for refund_execute")
            month = _month_of(_today_jst())
            lock_periods(db, [month])
            record = get(db, "tenant_refund_records", row_id, lock=True)
            if record["status"] != "APPROVED":
                conflict(f"状態 {record['status']} では実行できません")
            # M-33 (RW-3): execution requires the real approval fact
            # bound at approve time (approver + snapshot agreeing with
            # this record's payment source and amount).
            snapshot = record["approval_snapshot"]
            if isinstance(snapshot, (str, bytes)):
                snapshot = json.loads(snapshot or "null")
            if record["approved_by"] is None or not isinstance(
                    snapshot, dict) or \
                    snapshot.get("source_payment_id") != \
                    record["source_payment_id"] or \
                    snapshot.get("amount") != int(record["amount"]):
                blocked(["承認事実（承認者・承認時スナップショット）が"
                         "確認できないため実行できません"])
            payment = get(db, "payments", record["source_payment_id"],
                          lock=True)
            evidence = get(db, "bank_transactions",
                           values["evidence_bank_transaction_id"],
                           lock=True)
            # RW-9 (M-40): the tenant-refund entrance consults the
            # same public fund-fact claim as every other cash
            # entrance -- a fact already consumed elsewhere cannot
            # fund this refund either.
            if bank_evidence_consumed(
                    db, f"banktxn:{int(evidence['id'])}"):
                blocked(["銀行証拠は既に別の現金事実に消費されて"
                         "います（統一資金身份主張・M-40）"])
            if evidence["direction"] != "OUT" or \
                    int(evidence["amount"]) != int(record["amount"]) or \
                    evidence["fund_account_id"] != \
                    payment["fund_account_id"] or \
                    evidence["nature_fact_ref"] != \
                    f"TENANT_REFUND:{row_id}":
                blocked(["銀行証拠（§3.7 突合済の OUT 行）が確認できません"])
            if refund_remainder(db, payment, exclude_refund_id=row_id) \
                    < int(record["amount"]):
                blocked(["未消込・前受残額が不足しています"])
            attribution = effective_attribution(db, payment["id"])
            contract_id = attribution["management_contract_id"] \
                if attribution else payment["management_contract_id"]
            category = "UNALLOCATED" if contract_id is not None \
                else "UNIDENTIFIED"
            entry_id = ledger103(
                db, actor, account_id=payment["fund_account_id"],
                contract_id=contract_id, category=category,
                entry_type="TENANT_REFUND", direction="OUT",
                amount=int(record["amount"]), posting=_today_jst(),
                source_type="TENANT_REFUND", source_id=row_id,
                group=f"trefund:{row_id}", accounting_month=month)
            update(db, actor, "tenant_refund_records", record,
                   {"status": "EXECUTED",
                    "evidence_ref": f"BANK_TXN:{evidence['id']}",
                    "ledger_entry_id": entry_id})
            invalidate_reconciliations(db, actor,
                                       payment["fund_account_id"], month)
            audit103(db, actor, "g103.tenant_refunds.execute",
                     "tenant_refund_records", row_id,
                     ref=f"BANK_TXN:{evidence['id']}")
            return get(db, "tenant_refund_records", row_id)

        return write(operation)

    @router.post("/tenant-refunds/{row_id}/cancel")
    def cancel_refund(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("reason",), required=("reason",))

        def operation(db):
            record = get(db, "tenant_refund_records", row_id, lock=True)
            if record["status"] not in ("DRAFT", "APPROVED"):
                conflict(f"状態 {record['status']} では取消できません")
            update(db, actor, "tenant_refund_records", record,
                   {"status": "CANCELLED"})
            audit103(db, actor, "g103.tenant_refunds.cancel",
                     "tenant_refund_records", row_id,
                     note=values["reason"])
            return get(db, "tenant_refund_records", row_id)

        return write(operation)


    # ==================================================================
    # B3: sections 5 (management-fee engine), 6 (expenses / payment
    # instructions / refunds), 7 (settlement execution) + carryover
    # items 3/4. Frozen semantics live in G1-02 sections 6/7/9; this
    # batch only builds the execution layer on top of them.
    # ==================================================================
    from fractions import Fraction as _Fraction
    import calendar as _calendar103

    manager_role = require_roles("manager", "hq_finance", "executive")

    def _month_end103(month):
        return month.replace(day=_calendar103.monthrange(month.year, month.month)[1])

    def _json_of(value, default=None):
        if value is None:
            return default
        if isinstance(value, (str, bytes)):
            try:
                return json.loads(value or "null") or default
            except json.JSONDecodeError:
                return default
        return value

    def _month_status(db, month):
        rows = db.execute(
            """SELECT status FROM month_closes WHERE period=?
               ORDER BY snapshot_version DESC""",
            (month.strftime("%Y-%m"),)).fetchall()
        return rows[0]["status"] if rows else "OPEN"

    def _next_open_month(db, month):
        candidate = month
        for _ in range(24):
            if _month_status(db, candidate) not in ("PREPARED", "CLOSED"):
                return candidate
            candidate = (candidate.replace(day=28) + _timedelta(days=4)).replace(day=1)
        invalid("開放月が見つかりません")

    # ------------------------------------------------------------------
    # Section 5 helpers: fee family recomputation (frozen 6.2: B=A-R-W+L)
    # ------------------------------------------------------------------
    def fee_family(db, root):
        """Recompute one accrual family's A/R/W/L/B from facts.

        System rows and APPROVED manual corrections / dispositions count;
        a manual correction or disposition still awaiting executive
        approval (approved_by NULL on a row created through the g103
        manual endpoints, idempotency prefix 'manual:'/'disp:') is not
        yet an effective fact."""
        family = db.execute(
            """SELECT * FROM management_fee_accruals WHERE tenant_id=?
               AND (id=? OR original_accrual_id=?) ORDER BY id""",
            (TENANT_ID, root["id"], root["id"])).fetchall()
        a_total = 0
        for row in family:
            if row["accrual_kind"] != "ORIGINAL" \
                    and row["approved_by"] is None \
                    and str(row["idempotency_key"]).startswith("manual:"):
                continue
            a_total += int(row["accrued_amount"])
        ded = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS s FROM management_fee_deductions
               WHERE tenant_id=? AND root_accrual_id=? AND effective_status='EFFECTIVE'""",
            (TENANT_ID, root["id"])).fetchone()
        dispositions = db.execute(
            """SELECT * FROM management_fee_dispositions
               WHERE tenant_id=? AND root_accrual_id=?""",
            (TENANT_ID, root["id"])).fetchall()
        ext = write_off = 0
        for disp in dispositions:
            if disp["approved_by"] is None:
                continue
            if disp["disposition_type"] == "EXTERNAL_RECOVERY":
                ext += int(disp["amount"])
            elif disp["disposition_type"] == "WRITE_OFF":
                write_off += int(disp["amount"])
        credits = db.execute(
            """SELECT * FROM management_fee_credits WHERE tenant_id=?
               AND root_accrual_id=? ORDER BY id""",
            (TENANT_ID, root["id"])).fetchall()
        settled_net = 0
        open_l = 0
        credit_views = []
        for credit in credits:
            view = credit_view(db, credit)
            credit_views.append(view)
            settled_net += view["settled_net"]
            open_l += view["open_amount"]
        r_total = int(ded["s"]) + ext - settled_net
        return {"A": a_total, "R": r_total, "W": write_off, "L": open_l,
                "B": a_total - r_total - write_off + open_l,
                "deductions_effective": int(ded["s"]),
                "external_recovery": ext, "credits": credit_views,
                "family_rows": family}

    def credit_view(db, credit):
        movements = db.execute(
            """SELECT * FROM management_fee_credit_movements
               WHERE tenant_id=? AND credit_id=? ORDER BY id""",
            (TENANT_ID, credit["id"])).fetchall()
        settled = sum(int(m["amount"]) for m in movements
                      if m["movement_type"] in ("OFFSET", "REPAYMENT"))
        settled += sum(int(m["amount"]) for m in movements
                       if m["movement_type"] == "REVERSAL"
                       and m["source_kind"] == "MOVEMENT")
        reduction = -sum(int(m["amount"]) for m in movements
                         if m["movement_type"] == "REVERSAL"
                         and m["source_kind"] == "ACCRUAL_CORRECTION")
        effective = int(credit["amount"]) - reduction
        open_amount = effective - settled
        if open_amount == 0 and settled > 0:
            status = "SETTLED"
        elif open_amount == 0:
            status = "REVERSED"
        elif settled > 0:
            status = "PARTIALLY_SETTLED"
        else:
            status = "OPEN"
        return {"credit": credit, "settled_net": settled,
                "reduction": reduction, "effective_amount": effective,
                "open_amount": open_amount, "status": status,
                "movements": movements}

    def sync_credit_cache(db, actor, credit):
        view = credit_view(db, credit)
        update(db, actor, "management_fee_credits", credit,
               {"settled_amount": view["settled_net"], "status": view["status"]})
        return view

    def source_fact_amount(db, source_kind, source_id):
        if source_kind == "SETTLEMENT_LINE":
            row = db.execute(
                "SELECT amount FROM settlement_lines WHERE tenant_id=? AND id=?",
                (TENANT_ID, source_id)).fetchone()
        elif source_kind == "FUND_ENTRY":
            row = db.execute(
                "SELECT amount FROM fund_ledger_entries WHERE tenant_id=? AND id=?",
                (TENANT_ID, source_id)).fetchone()
        else:
            return None
        return int(row["amount"]) if row else None

    def source_usage_net(db, source_kind, source_id):
        """Cross-credit cumulative usage of one settlement fact (frozen
        6.4 (4), plan B): net of OFFSET/REPAYMENT movements minus the
        MOVEMENT reversals that point at them, across ALL credits."""
        movements = db.execute(
            """SELECT * FROM management_fee_credit_movements
               WHERE tenant_id=? AND source_kind=? AND source_id=?
                 AND movement_type IN ('OFFSET','REPAYMENT')""",
            (TENANT_ID, source_kind, source_id)).fetchall()
        total = 0
        for movement in movements:
            reversals = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS s
                   FROM management_fee_credit_movements WHERE tenant_id=?
                     AND movement_type='REVERSAL' AND source_kind='MOVEMENT'
                     AND reversal_of_id=?""",
                (TENANT_ID, movement["id"])).fetchone()
            total += int(movement["amount"]) + int(reversals["s"])
        return total

    def check_source_cap(db, source_kind, source_id, additional):
        fact_amount = source_fact_amount(db, source_kind, source_id)
        if fact_amount is None:
            invalid("清償の来源事実が見つかりません")
        if source_usage_net(db, source_kind, source_id) + additional > fact_amount:
            invalid("来源事実の有効額を超える清償は登記できません"
                    "（跨 credit 累計上限・方案 B）")

    def adjust_credits(db, actor, root, accounting_month, approval_ref):
        """Credit generation by the difference method (frozen 6.4):
        L_target = max(0, -(A-R-W)) per root; create the shortfall or
        reduce the excess across credits, newest first."""
        family = fee_family(db, root)
        l_target = max(0, -(family["A"] - family["R"] - family["W"]))
        current_l = family["L"]
        delta = l_target - current_l
        created = []
        if delta > 0:
            origin_settlement_id = origin_deduction_id = None
            origin_disposition_id = None
            ded = db.execute(
                """SELECT * FROM management_fee_deductions WHERE tenant_id=?
                   AND root_accrual_id=? AND effective_status='EFFECTIVE'
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, root["id"])).fetchone()
            if ded is not None:
                origin_settlement_id = ded["settlement_id"]
                origin_deduction_id = ded["id"]
            else:
                disp = db.execute(
                    """SELECT * FROM management_fee_dispositions
                       WHERE tenant_id=? AND root_accrual_id=?
                         AND disposition_type='EXTERNAL_RECOVERY'
                         AND approved_by IS NOT NULL ORDER BY id DESC LIMIT 1""",
                    (TENANT_ID, root["id"])).fetchone()
                if disp is not None:
                    origin_disposition_id = disp["id"]
            seq = db.execute(
                """SELECT COUNT(*) AS n FROM management_fee_credits
                   WHERE tenant_id=? AND root_accrual_id=?""",
                (TENANT_ID, root["id"])).fetchone()["n"]
            credit_id = insert(db, actor, "management_fee_credits", dict(
                root_accrual_id=root["id"], amount=delta,
                occurred_accounting_month=accounting_month,
                origin_settlement_id=origin_settlement_id,
                origin_deduction_id=origin_deduction_id,
                origin_disposition_id=origin_disposition_id,
                status="OPEN", settled_amount=0,
                idempotency_key=f"credit:{root['id']}:{int(seq) + 1}"))
            created.append(credit_id)
        elif delta < 0:
            remaining = -delta
            credits = db.execute(
                """SELECT * FROM management_fee_credits WHERE tenant_id=?
                   AND root_accrual_id=? ORDER BY id DESC""",
                (TENANT_ID, root["id"])).fetchall()
            for credit in credits:
                if remaining <= 0:
                    break
                view = credit_view(db, credit)
                take = min(remaining, view["open_amount"])
                if take <= 0:
                    continue
                insert(db, actor, "management_fee_credit_movements", dict(
                    credit_id=credit["id"], movement_type="REVERSAL",
                    amount=-take, source_kind="ACCRUAL_CORRECTION",
                    source_id=root["id"], reversal_of_id=root["id"],
                    accounting_month=accounting_month,
                    idempotency_key=f"creditred:{credit['id']}:{root['id']}:{take}:{remaining}",
                    approval_ref=approval_ref))
                sync_credit_cache(db, actor, get(db, "management_fee_credits", credit["id"]))
                remaining -= take
            if remaining > 0:
                invalid("credits の消減が目標に届きません")
        family = fee_family(db, root)
        if family["B"] > 0 and family["L"] > 0:
            invalid("債権族の不変条件違反です（B>0 と L>0 の併存）")
        return {"L_target": l_target, "created_credit_ids": created,
                "family": {k: family[k] for k in ("A", "R", "W", "L", "B")}}

    # ------------------------------------------------------------------
    # Section 5.2: function F -- segmented whole-month recomputation.
    # Segments are the intersections of (contract terms version x
    # fee_plan version) half-open intervals within the month -- the
    # same segmentation convention as the rent-charge generator
    # (carryover 5). Grouping: rate x plan version, floor once per
    # group; monthly rules (minimum / vacancy / tax) come from the
    # LAST segment's plan version, applied once (frozen 6.2 R4-02).
    # ------------------------------------------------------------------
    def fee_segments(db, contract_id, month):
        """M-27 (RW-5): segments are the contract terms versions'
        half-open intervals clipped to the month, and each segment's
        fee plan truth is the FROZEN one -- the plan snapshot embedded
        in that terms version's snapshot, or (when no embedded
        snapshot exists) the exact fee_plans version row the snapshot
        references by id. The plan is NEVER re-resolved by searching
        ACTIVE versions of a plan_code: a later activation must not
        rewrite the price of an already-frozen segment. The tiling is
        validated to be complete and non-overlapping."""
        next_month = (month.replace(day=28) + _timedelta(days=4)).replace(day=1)
        # G1-05 spec 3.4 layer-1: a terms version under
        # VERSION_UNDER_REVIEW must not feed fee calculation
        # (consumption block at the 02/03 calculation entries).
        from backend.rental import g105_version_blocked
        for _seg_version in db.execute(
                """SELECT id FROM contract_terms_versions
                   WHERE tenant_id=? AND contract_id=?
                     AND version_status<>'SUPERSEDED'
                     AND effective_from < ? AND (effective_to IS NULL OR effective_to > ?)""",
                (TENANT_ID, contract_id, next_month, month)).fetchall():
            if g105_version_blocked(db, _seg_version["id"]) is not None:
                raise HTTPException(
                    409, "VERSION_UNDER_REVIEW の条項版本は管理費計算に"
                         "消費できません（G1-05 §3.4 層1）")
        versions = db.execute(
            """SELECT * FROM contract_terms_versions WHERE tenant_id=?
               AND contract_id=? AND version_status<>'SUPERSEDED'
               AND effective_from<? AND (effective_to IS NULL OR effective_to>?)
               ORDER BY effective_from, terms_version""",
            (TENANT_ID, contract_id, next_month, month)).fetchall()
        if not versions:
            return None, "条項バージョン V1 が欠落しています（計算不可）"
        segments = []
        for version in versions:
            seg_from = max(month, version["effective_from"])
            seg_to = min(next_month, version["effective_to"] or next_month)
            if seg_from >= seg_to:
                continue
            snap = _json_of(version["terms_snapshot"], {}) or {}
            plan_id = snap.get("fee_plan_id")
            if plan_id is None:
                return None, "条項スナップショットに fee_plan_id がありません"
            embedded = snap.get("fee_plan_snapshot")
            if isinstance(embedded, dict) and embedded.get("rate") is not None:
                plan = {
                    "id": int(plan_id),
                    "plan_code": embedded.get("plan_code"),
                    "plan_version": int(embedded.get("plan_version")
                                        or snap.get("fee_plan_version") or 0),
                    "rate": str(embedded["rate"]),
                    "calculation_basis": embedded.get("calculation_basis")
                    or "CONTRACT_RENT",
                    "included_charge_types":
                        embedded.get("included_charge_types") or [],
                    "tax_inclusive": bool(embedded.get("tax_inclusive")),
                    "tax_rate": str(embedded.get("tax_rate") or "0"),
                    "vacancy_exempt": bool(embedded.get("vacancy_exempt")),
                    "rounding_rule": embedded.get("rounding_rule") or "FLOOR",
                    "minimum_fee": int(embedded.get("minimum_fee") or 0),
                    "source": "TERMS_SNAPSHOT"}
            else:
                row = db.execute(
                    "SELECT * FROM fee_plans WHERE tenant_id=? AND id=?",
                    (TENANT_ID, plan_id)).fetchone()
                if row is None:
                    return None, "条項スナップショットの fee_plan が存在しません"
                plan = {
                    "id": int(row["id"]), "plan_code": row["plan_code"],
                    "plan_version": int(row["plan_version"]),
                    "rate": str(row["rate"]),
                    "calculation_basis": row["calculation_basis"],
                    "included_charge_types":
                        _json_of(row["included_charge_types"], []) or [],
                    "tax_inclusive": bool(row["tax_inclusive"]),
                    "tax_rate": str(row["tax_rate"]),
                    "vacancy_exempt": bool(row["vacancy_exempt"]),
                    "rounding_rule": row["rounding_rule"],
                    "minimum_fee": int(row["minimum_fee"]),
                    "source": "FROZEN_PLAN_ROW"}
            segments.append({
                "from": seg_from, "to": seg_to,
                "days": (seg_to - seg_from).days,
                "terms_version": int(version["terms_version"]),
                "terms_row": version, "plan": plan})
        segments.sort(key=lambda seg: (seg["from"], seg["terms_version"]))
        if not segments:
            return None, "有効な管理費プランが対象月に存在しません"
        cursor = month
        for seg in segments:
            if seg["from"] != cursor:
                return None, ("条項バージョンの分段が対象月を完全かつ"
                              "重複なく覆っていません")
            cursor = seg["to"]
        if cursor != next_month:
            return None, "条項バージョンが対象月の一部しか覆っていません"
        return segments, None

    def compute_fee_f(db, contract_id, month):
        """Whole-month F. Returns (result, error) -- result carries the
        fee/tax plus the full basis_detail for reproducibility."""
        segments, error = fee_segments(db, contract_id, month)
        if error:
            return None, error
        days_in_month = _calendar103.monthrange(month.year, month.month)[1]
        charges = db.execute(
            """SELECT c.*, t.charge_code AS type_charge_code FROM rent_charges c
               JOIN charge_types t ON t.tenant_id=c.tenant_id AND t.id=c.charge_type_id
               WHERE c.tenant_id=? AND c.management_contract_id=?
                 AND c.service_month=? AND c.status<>'CANCELLED'
               ORDER BY c.id""",
            (TENANT_ID, contract_id, month)).fetchall()
        allocations = db.execute(
            f"""SELECT a.*, c.service_month FROM payment_allocations a
                JOIN rent_charges c ON c.tenant_id=a.tenant_id AND c.id=a.charge_id
                WHERE a.tenant_id=? AND c.management_contract_id=?
                  AND c.service_month=? ORDER BY a.id""",
            (TENANT_ID, contract_id, month)).fetchall()
        alloc_net_by_charge = {}
        for alloc in allocations:
            signed = int(alloc["amount"]) if alloc["reversal_of_id"] is None \
                else -abs(int(alloc["amount"]))
            alloc_net_by_charge[alloc["charge_id"]] = \
                alloc_net_by_charge.get(alloc["charge_id"], 0) + signed
        def _round_by_rule(frac, rule):
            n, d = frac.numerator, frac.denominator
            if rule == "CEIL":
                return -((-n) // d)
            if rule == "ROUND":
                if n >= 0:
                    return (2 * n + d) // (2 * d)
                return -((2 * (-n) + d) // (2 * d))
            return n // d

        month_end = _month_end103(month)
        seg_details = []
        groups = {}
        fee_base_total = _Fraction(0)
        for seg in segments:
            plan = seg["plan"]
            included = plan["included_charge_types"] or []
            # M-27: basis_type is taken PER SEGMENT from that
            # segment's frozen plan -- never inherited from segment 1.
            seg_basis_type = plan["calculation_basis"]
            seg_base = _Fraction(0)
            charge_ids, alloc_ids, lease_ids = [], [], []
            for charge in charges:
                if charge["type_charge_code"] not in included:
                    continue
                # M-27: the segment base uses each source fact's REAL
                # applicable interval -- the overlap of the charge's
                # own service interval with this segment, over the
                # charge's full service length. A whole-month charge
                # reduces to days/days_in_month exactly as before;
                # a part-month charge is never smeared across the
                # whole month by day-count比例 of the monthly total.
                svc_from = charge["service_from"] or month
                svc_to = charge["service_to"] or month_end
                if svc_to < month or svc_from > month_end:
                    svc_from, svc_to = month, month_end
                svc_days = (svc_to - svc_from).days + 1
                if svc_days <= 0:
                    continue
                ov_from = max(svc_from, seg["from"])
                ov_to = min(svc_to + _timedelta(days=1), seg["to"])
                ov_days = (ov_to - ov_from).days
                if ov_days <= 0:
                    continue
                if seg_basis_type == "CONTRACT_RENT":
                    base = _Fraction(int(charge["amount"]) * ov_days,
                                     svc_days)
                else:
                    total_alloc = alloc_net_by_charge.get(charge["id"], 0)
                    base = _Fraction(total_alloc * ov_days, svc_days)
                    alloc_ids.extend(
                        a["id"] for a in allocations
                        if a["charge_id"] == charge["id"])
                seg_base += base
                charge_ids.append(charge["id"])
                # FIX-L WS-A (F-R5-09): parking charges carry a NULL
                # lease_id (migration 37 nullable FK); they stay in the
                # segment scan and contribute to seg_base exactly as
                # before, but are excluded from the lease_ids
                # attribution record (non-NULL lease ids only).
                if charge["lease_id"] is not None:
                    lease_ids.append(charge["lease_id"])
            # M-27: grouping carries the segment's own basis_type and
            # rounding_rule; each group is rounded by ITS frozen rule.
            key = (seg_basis_type, str(plan["rate"]),
                   int(plan["plan_version"]), plan["rounding_rule"])
            group = groups.setdefault(key, {
                "basis_type": seg_basis_type, "rate": str(plan["rate"]),
                "fee_plan_version": int(plan["plan_version"]),
                "rounding_rule": plan["rounding_rule"], "base": _Fraction(0)})
            group["base"] += seg_base
            fee_base_total += seg_base
            seg_details.append({
                "from": seg["from"].isoformat(), "to": seg["to"].isoformat(),
                "days": seg["days"], "terms_version": seg["terms_version"],
                "fee_plan_id": int(plan["id"]),
                "fee_plan_version": int(plan["plan_version"]),
                "plan_source": plan["source"],
                "basis_type": seg_basis_type,
                "rate": str(plan["rate"]), "base": int(seg_base),
                "base_exact": f"{seg_base.numerator}/{seg_base.denominator}",
                "lease_ids": sorted(set(lease_ids)),
                "charge_ids": sorted(set(charge_ids)),
                "allocation_ids": sorted(set(alloc_ids))})
        fee_base = int(fee_base_total)
        basis_type = segments[0]["plan"]["calculation_basis"]
        rounded_fee = 0
        group_details = []
        for key in sorted(groups):
            group = groups[key]
            rate = _Fraction(group["rate"])
            seg_fee = _round_by_rule(group["base"] * rate,
                                     group["rounding_rule"])
            rounded_fee += seg_fee
            group_details.append({
                "basis_type": group["basis_type"], "rate": group["rate"],
                "fee_plan_version": group["fee_plan_version"],
                "rounding_rule": group["rounding_rule"],
                "base": int(group["base"]),
                "base_exact": f"{group['base'].numerator}/{group['base'].denominator}",
                "group_fee": seg_fee})
        last_plan = segments[-1]["plan"]
        minimum_fee = int(last_plan["minimum_fee"])
        if bool(last_plan["vacancy_exempt"]) and fee_base == 0:
            plan_fee, minimum_applied = 0, False
        elif fee_base != 0 and rounded_fee < minimum_fee:
            plan_fee, minimum_applied = minimum_fee, True
        else:
            plan_fee, minimum_applied = rounded_fee, False
        tax_rate = _Fraction(str(last_plan["tax_rate"]))
        if bool(last_plan["tax_inclusive"]):
            tax = (plan_fee * tax_rate.numerator) // (tax_rate.denominator + tax_rate.numerator)
            fee = plan_fee
        else:
            tax = (plan_fee * tax_rate.numerator) // tax_rate.denominator
            fee = plan_fee + tax
        basis_detail = {
            "basis_type": basis_type,
            "basis_types_by_segment": [d["basis_type"] for d in seg_details],
            "segments": seg_details,
            "groups": group_details, "fee_base": fee_base,
            "rounded_fee": rounded_fee, "minimum_applied": minimum_applied,
            "monthly_rule_fee_plan_version": int(last_plan["plan_version"]),
            "cutoff": datetime.utcnow().isoformat() + "Z"}
        first_plan = segments[0]["plan"]
        return {"fee": fee, "tax_amount": tax, "fee_base": fee_base,
                "basis_type": basis_type, "basis_detail": basis_detail,
                "plan": first_plan, "last_plan": last_plan,
                "terms_version": segments[0]["terms_version"]}, None

    def run_fee_generation(db, actor, contract_id, month, *, posted_month=None):
        """Generate (or deterministically difference) one contract-month
        accrual family. Returns the batch-result row for the contract."""
        posted_month = posted_month or month
        contract = get(db, "management_contracts", contract_id)
        result, error = compute_fee_f(db, contract_id, month)
        if error:
            return {"management_contract_id": contract_id,
                    "status": "FAILED", "reason": error}
        key = f"mgmtfee:{contract_id}:{month.isoformat()}:MANAGEMENT_FEE"
        root = db.execute(
            """SELECT * FROM management_fee_accruals WHERE tenant_id=?
               AND idempotency_key=?""", (TENANT_ID, key)).fetchone()
        plan = result["plan"]
        if root is None:
            root_id = insert(db, actor, "management_fee_accruals", dict(
                management_contract_id=contract_id, period_month=month,
                posted_month=posted_month, fee_item="MANAGEMENT_FEE",
                accrual_kind="ORIGINAL", original_accrual_id=None,
                basis_type=result["basis_type"],
                basis_amount=result["fee_base"],
                basis_detail=json.dumps(result["basis_detail"], ensure_ascii=False),
                contract_terms_version=result["terms_version"],
                fee_plan_id=int(plan["id"]), fee_plan_version=int(plan["plan_version"]),
                rate_snapshot=str(plan["rate"]),
                tax_rate_snapshot=str(plan["tax_rate"]),
                tax_inclusive_snapshot=bool(plan["tax_inclusive"]),
                included_charge_types_snapshot=json.dumps(
                    _json_of(plan["included_charge_types"], [])),
                rounding_snapshot=plan["rounding_rule"],
                minimum_fee_snapshot=int(plan["minimum_fee"]),
                accrued_amount=result["fee"], tax_amount=result["tax_amount"],
                idempotency_key=key, approved_by=None, status="ACCRUED",
                notes=None, migration_batch_id=None))
            root = get(db, "management_fee_accruals", root_id)
            adjust_credits(db, actor, root, posted_month,
                           f"settlement:fee-generation:{root_id}")
            return {"management_contract_id": contract_id,
                    "status": "GENERATED", "accrual_id": root_id,
                    "amount": result["fee"]}
        # Existing root: whole-month difference method.
        root = get(db, "management_fee_accruals", root["id"], lock=True)
        family = fee_family(db, root)
        delta = result["fee"] - family["A"]
        tax_delta = result["tax_amount"] - sum(
            int(r["tax_amount"]) for r in family["family_rows"]
            if r["accrual_kind"] == "ORIGINAL" or r["approved_by"] is not None
            or not str(r["idempotency_key"]).startswith("manual:"))
        if delta == 0 and tax_delta == 0:
            return {"management_contract_id": contract_id,
                    "status": "NO_DIFFERENCE", "accrual_id": root["id"],
                    "amount": family["A"]}
        fingerprint = hashlib.sha256(json.dumps(
            result["basis_detail"], sort_keys=True, default=str).encode()
        ).hexdigest()[:24]
        diff_key = f"mgmtfee-diff:{root['id']}:{fingerprint}"
        existing = db.execute(
            """SELECT * FROM management_fee_accruals WHERE tenant_id=?
               AND idempotency_key=?""", (TENANT_ID, diff_key)).fetchone()
        if existing is not None:
            return {"management_contract_id": contract_id,
                    "status": "NO_DIFFERENCE", "accrual_id": root["id"],
                    "amount": family["A"]}
        insert(db, actor, "management_fee_accruals", dict(
            management_contract_id=contract_id, period_month=month,
            posted_month=posted_month, fee_item="MANAGEMENT_FEE",
            accrual_kind="DIFFERENCE", original_accrual_id=root["id"],
            basis_type=result["basis_type"], basis_amount=0,
            basis_detail=json.dumps(result["basis_detail"], ensure_ascii=False),
            contract_terms_version=result["terms_version"],
            fee_plan_id=int(plan["id"]), fee_plan_version=int(plan["plan_version"]),
            rate_snapshot=str(plan["rate"]),
            tax_rate_snapshot=str(plan["tax_rate"]),
            tax_inclusive_snapshot=bool(plan["tax_inclusive"]),
            included_charge_types_snapshot=json.dumps(
                _json_of(plan["included_charge_types"], [])),
            rounding_snapshot=plan["rounding_rule"],
            minimum_fee_snapshot=int(plan["minimum_fee"]),
            accrued_amount=delta, tax_amount=tax_delta,
            idempotency_key=diff_key, approved_by=None, status="ACCRUED",
            notes="決定的再計算による差額（来源事実の版は basis_detail）",
            migration_batch_id=None))
        adjust_credits(db, actor, root, posted_month,
                       f"settlement:fee-difference:{root['id']}")
        return {"management_contract_id": contract_id,
                "status": "GENERATED", "accrual_id": root["id"],
                "amount": result["fee"], "difference": delta}

    # ------------------------------------------------------------------
    # Section 5.1: fee_plans version management
    # ------------------------------------------------------------------
    FEE_PLAN_AMOUNT_FIELDS = ("rate", "calculation_basis",
                              "included_charge_types", "tax_inclusive",
                              "tax_rate", "vacancy_exempt", "rounding_rule",
                              "minimum_fee")

    @router.get("/fee-plans", dependencies=[Depends(account_read)])
    def list_fee_plans():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM fee_plans WHERE tenant_id=?
                   ORDER BY plan_code, plan_version""", (TENANT_ID,)).fetchall()
            return {"items": rows, "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.post("/fee-plans/{row_id}/activate")
    def activate_fee_plan(row_id: int, actor=Depends(executive)):
        def operation(db):
            plan = get(db, "fee_plans", row_id, lock=True)
            overlap = db.execute(
                """SELECT * FROM fee_plans WHERE tenant_id=? AND plan_code=?
                   AND id<>? AND status='ACTIVE'
                   AND effective_from<? AND (effective_to IS NULL OR effective_to>?)""",
                (TENANT_ID, plan["plan_code"], row_id,
                 plan["effective_to"] or date(9999, 12, 31),
                 plan["effective_from"])).fetchall()
            if overlap:
                blocked([f"同一 plan_code の有効期間が版 {row['plan_version']} と重複します"
                         for row in overlap])
            update(db, actor, "fee_plans", plan, {"status": "ACTIVE"})
            audit103(db, actor, "g103.fee_plans.activate", "fee_plans", row_id)
            return get(db, "fee_plans", row_id)
        return write(operation)

    @router.patch("/fee-plans/{row_id}")
    def update_fee_plan(row_id: int, payload: dict, actor=Depends(executive)):
        values = body_of(payload, FEE_PLAN_AMOUNT_FIELDS + ("plan_name", "status", "version"),
                         required=("version",))
        def operation(db):
            plan = get(db, "fee_plans", row_id, lock=True)
            check_version(values, plan)
            referenced = db.execute(
                """SELECT COUNT(*) AS n FROM management_fee_accruals
                   WHERE tenant_id=? AND fee_plan_id=?""",
                (TENANT_ID, row_id)).fetchone()["n"]
            changed_amounts = [key for key in FEE_PLAN_AMOUNT_FIELDS
                               if key in values
                               and str(values[key]) != str(plan[key])]
            if referenced and changed_amounts:
                blocked(["参照済みの版行の金額関連列は変更できません"
                         f"（{', '.join(changed_amounts)}）。"
                         "変更は新版＋新 effective 期間で行ってください"])
            if "included_charge_types" in values:
                values["included_charge_types"] = json.dumps(values["included_charge_types"])
            update(db, actor, "fee_plans", plan, values)
            audit103(db, actor, "g103.fee_plans.update", "fee_plans", row_id)
            return get(db, "fee_plans", row_id)
        return write(operation)

    # ------------------------------------------------------------------
    # Section 5.2: monthly generation batch + views + manual corrections
    # ------------------------------------------------------------------
    @router.post("/management-fees/generate")
    def generate_management_fees(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("period_month", "management_contract_id"),
                         required=("period_month",))
        month = _check_month(values["period_month"], "period_month")
        def operation(db):
            if values.get("management_contract_id"):
                assert_not_revoked103(
                    db, "management_contracts",
                    int(values["management_contract_id"]))
                contract_ids = [int(values["management_contract_id"])]
            else:
                contract_ids = [row["id"] for row in db.execute(
                    """SELECT id FROM management_contracts WHERE tenant_id=?
                       AND status='ACTIVE'
                       AND registration_revoked_at IS NULL
                       ORDER BY id""", (TENANT_ID,)).fetchall()]
            # FIX-F (F-04): gate coverage symmetric with
            # settlements/generate -- the revoked-entity pre-check
            # above runs first (same order as settlements/generate),
            # then, while the first-month gate is closed, this
            # operation is refused in the same form.
            if g106_first_month_gate_blocks(db, "management_fee_generate"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for management_fee_generate")
            status = _month_status(db, month)
            if status in ("PREPARED", "CLOSED"):
                return {"period_month": month, "results": [
                    {"management_contract_id": cid, "status": "FAILED",
                     "reason": f"対象月が {status} のため発生できません"
                               "（更正行は翌開放月に origin＝対象月で記帳）"}
                    for cid in contract_ids]}
            lock_periods(db, [month])
            results = []
            for cid in contract_ids:
                contract = get(db, "management_contracts", cid)
                if contract["status"] != "ACTIVE":
                    results.append({"management_contract_id": cid,
                                    "status": "OUT_OF_SCOPE",
                                    "reason": "有効な契约ではありません"})
                    continue
                results.append(run_fee_generation(db, actor, cid, month))
            for _cid in contract_ids:
                invalidate_skipped103(db, actor, _cid, month)
            audit103(db, actor, "g103.management_fees.generate",
                     "management_fee_accruals", None,
                     note=f"period={month} contracts={len(results)}")
            return {"period_month": month, "results": results}
        return write(operation)

    @router.get("/management-fees", dependencies=[Depends(account_read)])
    def list_management_fees(management_contract_id: int = None):
        with connect() as db:
            clause = " AND management_contract_id=?" if management_contract_id else ""
            params = (TENANT_ID, management_contract_id) if management_contract_id else (TENANT_ID,)
            roots = db.execute(
                f"""SELECT * FROM management_fee_accruals WHERE tenant_id=?
                    AND accrual_kind='ORIGINAL'{clause} ORDER BY id""", params).fetchall()
            items = []
            for root in roots:
                family = fee_family(db, root)
                items.append({**root, "A": family["A"], "R": family["R"],
                              "W": family["W"], "L": family["L"],
                              "B": family["B"]})
            return {"items": items, "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.get("/management-fees/{root_id}", dependencies=[Depends(account_read)])
    def get_management_fee(root_id: int):
        with connect() as db:
            root = get(db, "management_fee_accruals", root_id)
            family = fee_family(db, root)
            return {**root, **{k: family[k] for k in ("A", "R", "W", "L", "B")},
                    "basis_detail": _json_of(root["basis_detail"]),
                    "credits": [{**v["credit"], "open_amount": v["open_amount"],
                                 "settled_net": v["settled_net"],
                                 "derived_status": v["status"]}
                                for v in family["credits"]]}

    @router.post("/management-fees/{root_id}/recalculate")
    def recalculate_management_fee(root_id: int, actor=Depends(finance)):
        def operation(db):
            root = get(db, "management_fee_accruals", root_id, lock=True)
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            result = run_fee_generation(
                db, actor, int(root["management_contract_id"]),
                root["period_month"], posted_month=today_month)
            audit103(db, actor, "g103.management_fees.recalculate",
                     "management_fee_accruals", root_id,
                     note="CASH_COLLECTED 差額再計算（決定的再計算）")
            return result
        return write(operation)

    @router.post("/management-fee-corrections", status_code=201)
    def create_fee_correction(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("root_accrual_id", "accrual_kind", "amount",
                                   "tax_amount", "reason", "idempotency_key"),
                         required=("root_accrual_id", "accrual_kind", "amount",
                                   "idempotency_key"))
        if values["accrual_kind"] not in ("DIFFERENCE", "REVERSAL"):
            invalid("手工更正は DIFFERENCE / REVERSAL のみです")
        if not _is_int(values["amount"]):
            invalid("amount は整数で入力してください")
        def operation(db):
            root = get(db, "management_fee_accruals",
                       int(values["root_accrual_id"]), lock=True)
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            row_id = insert(db, actor, "management_fee_accruals", dict(
                management_contract_id=root["management_contract_id"],
                period_month=root["period_month"], posted_month=today_month,
                fee_item=root["fee_item"], accrual_kind=values["accrual_kind"],
                original_accrual_id=root["id"], basis_type=root["basis_type"],
                basis_amount=0,
                basis_detail=json.dumps({"manual_correction": True,
                                         "reason": values.get("reason")}),
                contract_terms_version=root["contract_terms_version"],
                fee_plan_id=root["fee_plan_id"],
                fee_plan_version=root["fee_plan_version"],
                rate_snapshot=root["rate_snapshot"],
                tax_rate_snapshot=root["tax_rate_snapshot"],
                tax_inclusive_snapshot=root["tax_inclusive_snapshot"],
                included_charge_types_snapshot=root["included_charge_types_snapshot"],
                rounding_snapshot=root["rounding_snapshot"],
                minimum_fee_snapshot=root["minimum_fee_snapshot"],
                accrued_amount=int(values["amount"]),
                tax_amount=int(values.get("tax_amount") or 0),
                idempotency_key="manual:" + values["idempotency_key"],
                approved_by=None, status="ACCRUED",
                notes=values.get("reason"), migration_batch_id=None))
            audit103(db, actor, "g103.management_fees.correction_created",
                     "management_fee_accruals", row_id,
                     note="executive 承認待ち（未承認の間は族淨額に算入しない）")
            return get(db, "management_fee_accruals", row_id)
        return write(operation)

    @router.post("/management-fee-corrections/{row_id}/approve")
    def approve_fee_correction(row_id: int, actor=Depends(executive)):
        def operation(db):
            row = get(db, "management_fee_accruals", row_id, lock=True)
            if row["approved_by"] is not None:
                conflict("承認済みの更正です")
            if int(row["created_by"] or 0) == actor.user_id:
                invalid("更正の発起人と承認者は同一人物ではいけません")
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            update(db, actor, "management_fee_accruals", row,
                   {"approved_by": actor.user_id})
            root = get(db, "management_fee_accruals",
                       int(row["original_accrual_id"]), lock=True)
            adjust_credits(db, actor, root, today_month,
                           f"approval:correction:{row_id}")
            audit103(db, actor, "g103.management_fees.correction_approved",
                     "management_fee_accruals", row_id)
            return get(db, "management_fee_accruals", row_id)
        return write(operation)

    # ------------------------------------------------------------------
    # Section 5.4: credits -- repayment workflow and movement reversal
    # ------------------------------------------------------------------
    @router.get("/management-fee-credits", dependencies=[Depends(account_read)])
    def list_fee_credits(management_contract_id: int = None):
        with connect() as db:
            clause = ""
            params = [TENANT_ID]
            if management_contract_id:
                clause = " AND a.management_contract_id=?"
                params.append(management_contract_id)
            rows = db.execute(
                f"""SELECT c.* FROM management_fee_credits c
                    JOIN management_fee_accruals a
                      ON a.tenant_id=c.tenant_id AND a.id=c.root_accrual_id
                    WHERE c.tenant_id=?{clause} ORDER BY c.id""", params).fetchall()
            items = []
            for credit in rows:
                view = credit_view(db, credit)
                items.append({**credit, "open_amount": view["open_amount"],
                              "settled_net": view["settled_net"],
                              "derived_status": view["status"]})
            return {"items": items, "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.post("/management-fee-credits/{credit_id}/repay", status_code=201)
    def initiate_credit_repayment(credit_id: int, payload: dict,
                                  actor=Depends(finance)):
        values = body_of(payload, ("amount", "fund_account_id", "idempotency_key"),
                         required=("amount", "fund_account_id", "idempotency_key"))
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("amount は正の整数で入力してください")
        def operation(db):
            credit = get(db, "management_fee_credits", credit_id, lock=True)
            view = credit_view(db, credit)
            if values["amount"] > view["open_amount"]:
                invalid("未清償義務額を超える返還は登記できません")
            get(db, "fund_accounts", int(values["fund_account_id"]))
            row_id = insert(db, actor, "management_fee_repayments", dict(
                credit_id=credit_id, amount=int(values["amount"]),
                fund_account_id=int(values["fund_account_id"]),
                status="INITIATED", initiated_by=actor.user_id,
                idempotency_key=values["idempotency_key"]))
            audit103(db, actor, "g103.fee_credits.repayment_initiated",
                     "management_fee_repayments", row_id,
                     note="承認は授権であり清償事実ではない")
            return get(db, "management_fee_repayments", row_id)
        return write(operation)

    @router.post("/management-fee-repayments/{row_id}/approve")
    def approve_credit_repayment(row_id: int, actor=Depends(executive)):
        def operation(db):
            row = get(db, "management_fee_repayments", row_id, lock=True)
            if row["status"] != "INITIATED":
                conflict(f"状態 {row['status']} では承認できません")
            if int(row["initiated_by"]) == actor.user_id:
                invalid("返還の発起人と承認者は同一人物ではいけません")
            update(db, actor, "management_fee_repayments", row,
                   {"status": "APPROVED", "approved_by": actor.user_id})
            audit103(db, actor, "g103.fee_credits.repayment_approved",
                     "management_fee_repayments", row_id,
                     note="承認時点では L を減らさない")
            return get(db, "management_fee_repayments", row_id)
        return write(operation)

    @router.post("/management-fee-repayments/{row_id}/confirm")
    def confirm_credit_repayment(row_id: int, payload: dict,
                                 actor=Depends(finance)):
        values = body_of(payload, ("evidence_ref",), required=("evidence_ref",))
        def operation(db):
            row = get(db, "management_fee_repayments", row_id, lock=True)
            if row["status"] != "APPROVED":
                conflict("承認済みの返還のみ実績確認できます"
                         "（承認は授権であり清償事実ではありません）")
            credit = get(db, "management_fee_credits",
                         int(row["credit_id"]), lock=True)
            view = credit_view(db, credit)
            if int(row["amount"]) > view["open_amount"]:
                invalid("未清償義務額を超える返還確認はできません")
            root = get(db, "management_fee_accruals",
                       int(credit["root_accrual_id"]))
            account = get(db, "fund_accounts", int(row["fund_account_id"]))
            # M-40: cash repayment confirmation binds a REAL bank OUT
            # fact (account + amount); approval alone moves no money.
            bank_fact_for_ref(
                db, values["evidence_ref"], direction="OUT",
                account_id=int(row["fund_account_id"]),
                amount=int(row["amount"]))
            if bank_evidence_consumed(db, values["evidence_ref"],
                                       exclude_repayment_id=row_id):
                invalid("同一の銀行資金事実は既に別の現金事実に消費されて"
                        "います（M-40）")
            today = _today_jst()
            today_month = _month_of(today)
            lock_periods(db, [today_month])
            entry_id = ledger103(
                db, actor, account_id=account["id"],
                contract_id=int(root["management_contract_id"]),
                category="OWNER_OTHER", entry_type="FEE_CREDIT_REPAYMENT",
                direction="OUT", amount=int(row["amount"]), posting=today,
                source_type="FEE_CREDIT_REPAYMENT", source_id=row_id,
                group=f"feerepay:{row_id}", reason=values["evidence_ref"])
            movement_id = insert(db, actor, "management_fee_credit_movements", dict(
                credit_id=credit["id"], movement_type="REPAYMENT",
                amount=int(row["amount"]), source_kind="FUND_ENTRY",
                source_id=entry_id, reversal_of_id=None,
                accounting_month=today_month,
                idempotency_key=f"repay:{row_id}",
                approval_ref=f"repayment-approval:{row_id}"))
            update(db, actor, "management_fee_repayments", row,
                   {"status": "CONFIRMED", "evidence_ref": values["evidence_ref"],
                    "fund_ledger_entry_id": entry_id, "movement_id": movement_id})
            sync_credit_cache(db, actor, get(db, "management_fee_credits", credit["id"]))
            audit103(db, actor, "g103.fee_credits.repayment_confirmed",
                     "management_fee_repayments", row_id,
                     ref=f"FUND_ENTRY:{entry_id}",
                     note="資金分录と movement を同一事務で登記")
            return get(db, "management_fee_repayments", row_id)
        return write(operation)

    @router.post("/management-fee-credits/{credit_id}/reverse-movement")
    def reverse_credit_movement(credit_id: int, payload: dict,
                                actor=Depends(executive)):
        values = body_of(payload, ("movement_id", "amount", "reason"),
                         required=("movement_id", "amount"))
        def operation(db):
            credit = get(db, "management_fee_credits", credit_id, lock=True)
            movement = get(db, "management_fee_credit_movements",
                           int(values["movement_id"]), lock=True)
            if int(movement["credit_id"]) != credit_id:
                invalid("movement が対象 credit に属していません")
            if movement["movement_type"] == "REVERSAL":
                invalid("冲销行自体は冲销できません")
            amount = int(values["amount"])
            already = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS s
                   FROM management_fee_credit_movements WHERE tenant_id=?
                     AND movement_type='REVERSAL' AND source_kind='MOVEMENT'
                     AND reversal_of_id=?""",
                (TENANT_ID, movement["id"])).fetchone()
            if amount <= 0 or abs(int(already["s"])) + amount > int(movement["amount"]):
                invalid("冲销累計が原 movement の金額を超えています")
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            row_id = insert(db, actor, "management_fee_credit_movements", dict(
                credit_id=credit_id, movement_type="REVERSAL", amount=-amount,
                source_kind="MOVEMENT", source_id=int(movement["id"]),
                reversal_of_id=int(movement["id"]),
                accounting_month=today_month,
                idempotency_key=f"creditmovrev:{movement['id']}:{abs(int(already['s'])) + amount}",
                approval_ref=f"executive:{actor.user_id}"))
            sync_credit_cache(db, actor, get(db, "management_fee_credits", credit_id))
            audit103(db, actor, "g103.fee_credits.movement_reversed",
                     "management_fee_credit_movements", row_id,
                     note=values.get("reason"))
            return get(db, "management_fee_credit_movements", row_id)
        return write(operation)

    # ------------------------------------------------------------------
    # Section 5.5: dispositions
    # ------------------------------------------------------------------
    def disposition_fact_amount(db, evidence_ref):
        """Validate an EXTERNAL_RECOVERY fact reference and return its
        effective amount. References: PAYMENT:{id} / BANK_TXN:{id}.
        B7 S-02 (downgrade, frozen spec 5.5 M-28/R2-10): a FILE:{id}
        reference names a stored evidence file, which carries NO
        registered amount anywhere in the frozen schema, so it can
        never satisfy the source-fact side verification (usable only
        within its effective amount, once). FILE references therefore
        resolve to 0 here and are refused for EXTERNAL_RECOVERY in
        create_disposition; a FILE remains valid as the approval
        evidence of a WRITE_OFF."""
        if not evidence_ref:
            return None
        match = re.match(r"(PAYMENT|BANK_TXN|FILE):(\d+)$", str(evidence_ref))
        if not match:
            return None
        kind, fact_id = match.group(1), int(match.group(2))
        if kind == "PAYMENT":
            row = db.execute(
                "SELECT amount FROM payments WHERE tenant_id=? AND id=?",
                (TENANT_ID, fact_id)).fetchone()
            return int(row["amount"]) if row else None
        if kind == "BANK_TXN":
            row = db.execute(
                """SELECT amount FROM bank_transactions WHERE tenant_id=?
                   AND id=? AND direction='IN'""",
                (TENANT_ID, fact_id)).fetchone()
            return int(row["amount"]) if row else None
        row = db.execute(
            "SELECT id FROM stored_files WHERE tenant_id=? AND id=?",
            (TENANT_ID, fact_id)).fetchone()
        return 0 if row else None

    @router.post("/management-fee-dispositions", status_code=201)
    def create_disposition(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("root_accrual_id", "disposition_type",
                                   "amount", "evidence_ref", "reason",
                                   "idempotency_key"),
                         required=("root_accrual_id", "disposition_type",
                                   "amount", "reason", "idempotency_key"))
        if values["disposition_type"] not in ("EXTERNAL_RECOVERY", "WRITE_OFF"):
            invalid("disposition_type が正しくありません")
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("amount は正の整数で入力してください")
        def operation(db):
            root = get(db, "management_fee_accruals",
                       int(values["root_accrual_id"]), lock=True)
            if values["disposition_type"] == "EXTERNAL_RECOVERY":
                fact_amount = disposition_fact_amount(db, values.get("evidence_ref"))
                if fact_amount is None:
                    blocked(["EXTERNAL_RECOVERY には有効な実回収事実への参照"
                             "（PAYMENT:{id} / BANK_TXN:{id}）が必須です"])
                if re.match(r"FILE:\d+$", str(values.get("evidence_ref") or "")):
                    # B7 S-02 downgrade: a stored file has no
                    # registered amount, so it cannot be the recovery
                    # fact of an EXTERNAL_RECOVERY (frozen 5.5: the
                    # source fact is usable only within its effective
                    # amount). It stays valid as WRITE_OFF approval
                    # evidence.
                    blocked(["FILE:{id} の証拠ファイルは登記金額を持たないため"
                             "EXTERNAL_RECOVERY の回収事実には使えません"
                             "（WRITE_OFF の承認証拠としてのみ利用できます）"])
                if fact_amount:
                    used = db.execute(
                        """SELECT COALESCE(SUM(amount),0) AS s
                           FROM management_fee_dispositions WHERE tenant_id=?
                             AND evidence_ref=? AND approved_by IS NOT NULL""",
                        (TENANT_ID, values["evidence_ref"])).fetchone()
                    if int(used["s"]) + int(values["amount"]) > fact_amount:
                        blocked(["同一回収事実はその有効金額の範囲で一度だけ"
                                 "処置に使えます（来源事実側の一回性）"])
            elif not values.get("evidence_ref"):
                blocked(["WRITE_OFF には承認証拠（evidence_ref）が必須です"])
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            row_id = insert(db, actor, "management_fee_dispositions", dict(
                root_accrual_id=root["id"],
                disposition_type=values["disposition_type"],
                amount=int(values["amount"]), accounting_month=today_month,
                evidence_ref=values.get("evidence_ref"),
                submitted_by=actor.user_id, approved_by=None,
                reason=values["reason"], reversal_of_id=None,
                idempotency_key="disp:" + values["idempotency_key"]))
            audit103(db, actor, "g103.fee_dispositions.submitted",
                     "management_fee_dispositions", row_id,
                     note="disposition 側では現金分录を作らない")
            return get(db, "management_fee_dispositions", row_id)
        return write(operation)

    @router.post("/management-fee-dispositions/{row_id}/approve")
    def approve_disposition(row_id: int, actor=Depends(executive)):
        def operation(db):
            row = get(db, "management_fee_dispositions", row_id, lock=True)
            if row["approved_by"] is not None:
                conflict("承認済みの処置です")
            if int(row["submitted_by"]) == actor.user_id:
                invalid("処置の提出者と承認者は同一人物ではいけません")
            root = get(db, "management_fee_accruals",
                       int(row["root_accrual_id"]), lock=True)
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            update(db, actor, "management_fee_dispositions", row,
                   {"approved_by": actor.user_id})
            adjust_credits(db, actor, root, today_month,
                           f"approval:disposition:{row_id}")
            family = fee_family(db, root)
            if family["B"] == 0 and family["L"] == 0:
                update(db, actor, "management_fee_accruals", root,
                       {"status": "SETTLED_FINAL"})
            audit103(db, actor, "g103.fee_dispositions.approved",
                     "management_fee_dispositions", row_id)
            return get(db, "management_fee_dispositions", row_id)
        return write(operation)

    @router.post("/management-fee-dispositions/{row_id}/reverse", status_code=201)
    def reverse_disposition(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("amount", "reason", "idempotency_key"),
                         required=("amount", "reason", "idempotency_key"))
        def operation(db):
            original = get(db, "management_fee_dispositions", row_id, lock=True)
            if original["reversal_of_id"] is not None:
                conflict("冲销行自体は冲销できません")
            already = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS s
                   FROM management_fee_dispositions WHERE tenant_id=?
                     AND reversal_of_id=? AND approved_by IS NOT NULL""",
                (TENANT_ID, row_id)).fetchone()
            if int(values["amount"]) <= 0 or \
                    abs(int(already["s"])) + int(values["amount"]) > int(original["amount"]):
                invalid("冲销累計が原処置の金額を超えています")
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            new_id = insert(db, actor, "management_fee_dispositions", dict(
                root_accrual_id=original["root_accrual_id"],
                disposition_type=original["disposition_type"],
                amount=-int(values["amount"]), accounting_month=today_month,
                evidence_ref=original["evidence_ref"],
                submitted_by=actor.user_id, approved_by=None,
                reason=values["reason"], reversal_of_id=row_id,
                idempotency_key="disp:" + values["idempotency_key"]))
            audit103(db, actor, "g103.fee_dispositions.reversal_submitted",
                     "management_fee_dispositions", new_id,
                     note="負額行＋executive 承認で冲销")
            return get(db, "management_fee_dispositions", new_id)
        return write(operation)

    @router.get("/management-fee-dispositions", dependencies=[Depends(account_read)])
    def list_dispositions(management_contract_id: int = None):
        with connect() as db:
            clause = " AND a.management_contract_id=?" if management_contract_id else ""
            params = (TENANT_ID, management_contract_id) if management_contract_id else (TENANT_ID,)
            rows = db.execute(
                f"""SELECT d.* FROM management_fee_dispositions d
                    JOIN management_fee_accruals a
                      ON a.tenant_id=d.tenant_id AND a.id=d.root_accrual_id
                    WHERE d.tenant_id=?{clause} ORDER BY d.id""", params).fetchall()
            return {"items": rows, "generated_at": datetime.utcnow().isoformat() + "Z"}

    # ------------------------------------------------------------------
    # Section 6 helpers: per-liability quantities from the FULL fact
    # chain (carryover 4: the effective expense amount is sourced ONLY
    # from refund-netted payment facts and FINALIZED settlements --
    # no proportional estimation anywhere). The basis (source fact id
    # groups) is returned with every computation.
    # ------------------------------------------------------------------
    def obligation_settled103(db, obligation, exclude_settlement_id=None):
        row = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS s FROM fund_ledger_entries
               WHERE tenant_id=? AND source_type='ADVANCE_REFUND_OBLIGATION'
                 AND source_id=?""",
            (TENANT_ID, obligation["id"])).fetchone()
        lines = db.execute(
            """SELECT COALESCE(SUM(l.amount),0) AS s FROM settlement_lines l
               JOIN owner_settlements s ON s.tenant_id=l.tenant_id
                 AND s.id=l.settlement_id
               WHERE l.tenant_id=? AND l.line_type='ADJUSTMENT'
                 AND l.source_type='ADVANCE_REFUND_OBLIGATION'
                 AND l.source_id=?
                 AND s.status='FINALIZED'
                 AND (? IS NULL OR s.id<>?)""",
            (TENANT_ID, obligation["id"], exclude_settlement_id,
             exclude_settlement_id)).fetchone()
        # RW-8 (M-37): settled means SETTLED -- only FINALIZED
        # settlements constitute a settled fact. The RW-7 inclusion of
        # APPROVED settlements was a spec regression (an approval is
        # an occupation, not a settlement) and it also leaked into
        # L_target / expense-net / month-close derivations through
        # this shared function. The in-flight consumption of the
        # settlement currently being finalized is measured
        # separately by obligation_inflight103 and charged by the
        # finalize caller only. The liability_fulfillments mirror
        # rows are NOT summed here -- they duplicate the same lines
        # and would double-count.
        return int(row["s"]) + int(lines["s"])

    def obligation_inflight103(db, obligation, settlement_id,
                               exclude_line_id=None):
        """RW-8 (M-37): the APPROVED occupation of ONE settlement --
        its own ADVANCE_REFUND_OBLIGATION lines, excluding one line
        -- charged only inside that settlement's finalize
        transaction so its lines cannot jointly over-consume the
        obligation. Never part of the settled fact."""
        row = db.execute(
            """SELECT COALESCE(SUM(l.amount),0) AS s
               FROM settlement_lines l
               JOIN owner_settlements s ON s.tenant_id=l.tenant_id
                 AND s.id=l.settlement_id
               WHERE l.tenant_id=? AND l.line_type='ADJUSTMENT'
                 AND l.source_type='ADVANCE_REFUND_OBLIGATION'
                 AND l.source_id=? AND s.id=?
                 AND (? IS NULL OR l.id<>?)""",
            (TENANT_ID, obligation["id"], settlement_id,
             exclude_line_id, exclude_line_id)).fetchone()
        return int(row["s"])

    def obligation_approved_occupation103(db, obligation):
        """RW-8 (M-37): the APPROVED occupation of an advance-refund
        obligation -- ADVANCE_REFUND_OBLIGATION lines of settlements
        currently APPROVED. An approval is an occupation on the
        obligation, never a settled fact: quantity derivations
        that measure OPEN amounts charge it explicitly through
        this helper, while obligation_settled103 remains the
        FINALIZED-only settlement fact."""
        row = db.execute(
            """SELECT COALESCE(SUM(l.amount),0) AS s
               FROM settlement_lines l
               JOIN owner_settlements s ON s.tenant_id=l.tenant_id
                 AND s.id=l.settlement_id
               WHERE l.tenant_id=? AND l.line_type='ADJUSTMENT'
                 AND l.source_type='ADVANCE_REFUND_OBLIGATION'
                 AND l.source_id=? AND s.status='APPROVED'""",
            (TENANT_ID, obligation["id"])).fetchone()
        return int(row["s"])

    def obligation_reduction103(db, obligation):
        row = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS s
               FROM advance_obligation_reductions
               WHERE tenant_id=? AND obligation_id=?""",
            (TENANT_ID, obligation["id"])).fetchone()
        return int(row["s"])

    def expense_quantities103(db, liability):
        payments = db.execute(
            """SELECT * FROM expense_payments WHERE tenant_id=?
               AND liability_id=? ORDER BY id""",
            (TENANT_ID, liability["id"])).fetchall()

        def payment_net(row):
            if row["entry_kind"] == "OPENING_TAKEN_OVER":
                base = int(row["historical_paid_amount"] or 0)
            else:
                base = int(row["paid_amount"])
            return -base if row["reversal_of_id"] is not None else base

        live_payments = [p for p in payments
                         if p["payment_group_id"] != "ABNORMAL"]
        fulfilled = sum(payment_net(p) for p in live_payments)
        principal = sum(payment_net(p) for p in live_payments
                        if p["payer_fund_source"] == "COMPANY_FUNDS"
                        and p["entry_kind"] == "ACTUAL")
        principal += sum(int(p["opening_receivable_amount"] or 0)
                         for p in payments
                         if p["entry_kind"] == "OPENING_TAKEN_OVER")
        fulfillments = db.execute(
            """SELECT * FROM liability_fulfillments WHERE tenant_id=?
               AND liability_id=? ORDER BY id""",
            (TENANT_ID, liability["id"])).fetchall()
        reversal_by_original = {}
        for f in fulfillments:
            if f["fulfillment_type"] == "REVERSAL" and f["reversal_of_id"]:
                reversal_by_original.setdefault(f["reversal_of_id"], []).append(f)

        def net_amount(f):
            return int(f["amount"]) + sum(
                int(r["amount"]) for r in reversal_by_original.get(f["id"], ()))

        def net_split(f, key):
            base = int(f[key] or 0)
            for r in reversal_by_original.get(f["id"], ()):
                if r[key] is not None:
                    base += int(r[key])
            return base

        live = [f for f in fulfillments if f["fulfillment_type"] != "REVERSAL"]
        # M-25 split anomaly: a TENANT_PAYMENT_ALLOCATED fact whose
        # matched/pending split is missing (or whose reversal dropped
        # the split) makes the whole quantity set NOT_CONSUMABLE --
        # NULL split fields are never silently ignored.
        split_anomaly = False
        for f in live:
            if f["fulfillment_type"] == "TENANT_PAYMENT_ALLOCATED" \
                    and (f["matched_amount"] is None
                         or f["pending_amount"] is None):
                split_anomaly = True
            for r in reversal_by_original.get(f["id"], ()):
                if f["fulfillment_type"] == "TENANT_PAYMENT_ALLOCATED" \
                        and r["matched_amount"] is None \
                        and r["pending_amount"] is None:
                    split_anomaly = True

        def _settlement_finalized(f):
            fact_row = db.execute(
                """SELECT s.status FROM settlement_lines l
                   JOIN owner_settlements s
                     ON s.tenant_id=l.tenant_id AND s.id=l.settlement_id
                   WHERE l.tenant_id=? AND l.id=?""",
                (TENANT_ID, f["source_id"])).fetchone()
            return fact_row is not None \
                and fact_row["status"] == "FINALIZED"

        # M-25: ADVANCE_RECOVERY is driven by the FINALIZED settlement
        # fact set; finalized_settlement_ids is a filter input, not an
        # output label. Unfiltered fulfillment aggregation is gone.
        recovered = sum(net_amount(f) for f in live
                        if f["fulfillment_type"] == "ADVANCE_RECOVERY"
                        and f["source_kind"] != "ALLOCATION"
                        and (f["source_kind"] != "SETTLEMENT_LINE"
                             or _settlement_finalized(f)))
        transfers_in = sum(net_amount(f) for f in live
                           if f["fulfillment_type"] == "ADVANCE_RECOVERY"
                           and f["source_kind"] == "ALLOCATION")
        matched = sum(net_split(f, "matched_amount") for f in live
                      if f["fulfillment_type"] == "TENANT_PAYMENT_ALLOCATED")
        pending_wt = sum(net_split(f, "pending_amount") for f in live
                         if f["fulfillment_type"] == "TENANT_PAYMENT_ALLOCATED")
        recovered += matched + transfers_in
        wt = pending_wt - transfers_in
        reservations = db.execute(
            """SELECT * FROM expense_reservations WHERE tenant_id=?
               AND liability_id=?""", (TENANT_ID, liability["id"])).fetchall()
        reserved_q = 0
        for reservation in reservations:
            movements = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS m
                   FROM expense_reservation_movements WHERE tenant_id=?
                     AND reservation_id=?""",
                (TENANT_ID, reservation["id"])).fetchone()
            reserved_q += int(reservation["reserved_amount"]) - int(movements["m"])
        t_balance = 0
        for row in live_payments:
            if row["t_quota_amount"] is not None:
                consumed = sum(int(r["t_consumed_amount"] or 0)
                               for r in live_payments
                               if r["withdrawal_refund_id"] == row["id"])
                t_balance += int(row["t_quota_amount"]) - consumed
        obligations = db.execute(
            """SELECT * FROM advance_refund_obligations WHERE tenant_id=?
               AND liability_id=? ORDER BY id""",
            (TENANT_ID, liability["id"])).fetchall()
        advance_open = 0
        settled_total = 0
        approved_occupation_total = 0
        executable_open = 0
        for obligation in obligations:
            # RW-9 (M-37, disclosure 2 PARTIALLY_ACCEPTED): three
            # values are kept SEPARATE at every derivation step.
            #   L (legal unpaid)      = amount - FINALIZED settled
            #                           - formal reductions;
            #   APPROVED occupation   = authorised-but-unexecuted
            #                           offsets of APPROVED
            #                           settlements;
            #   executable balance    = L - APPROVED occupation.
            # The APPROVED occupation may only gate EXECUTION
            # eligibility; it must never reduce the legal debt L,
            # the recovered-advance business fact, or L_target.
            settled_fact = obligation_settled103(db, obligation)
            occupation = obligation_approved_occupation103(db, obligation)
            legal_open = int(obligation["amount"]) - settled_fact \
                - obligation_reduction103(db, obligation)
            settled_total += settled_fact
            approved_occupation_total += occupation
            advance_open += legal_open
            executable_open += max(0, legal_open - occupation)
        recovered -= settled_total
        confirmed_c = int(liability["amount"])
        unfulfilled = confirmed_c - fulfilled
        n_value = unfulfilled - reserved_q
        n_new_raw = n_value - wt - t_balance
        finalized_ids = sorted({int(r["settlement_id"]) for r in db.execute(
            """SELECT l.settlement_id FROM settlement_lines l
               JOIN owner_settlements s ON s.tenant_id=l.tenant_id
                 AND s.id=l.settlement_id
               WHERE l.tenant_id=? AND s.status='FINALIZED'
                 AND ((l.source_type='liability_fulfillment_candidate'
                       AND l.source_id=?)
                      OR (l.line_type='ADJUSTMENT'
                          AND l.source_type='ADVANCE_REFUND_OBLIGATION'
                          AND l.source_id IN (SELECT id FROM advance_refund_obligations
                                              WHERE tenant_id=? AND liability_id=?)))""",
            (TENANT_ID, liability["id"], TENANT_ID, liability["id"])).fetchall()})
        return {
            "C_confirmed": confirmed_c, "F_fulfilled": fulfilled,
            "U_unfulfilled": unfulfilled, "Q_reserved": reserved_q,
            "N_remaining": n_value, "Wt_pending": wt, "T_balance": t_balance,
            "N_new": 0 if split_anomaly else max(0, n_new_raw),
            "N_new_raw": n_new_raw,
            "P_principal": principal, "R_recovered_advance": recovered,
            "L_advance_open": advance_open,
            "L_advance_legal_open": advance_open,
            "Approved_occupation": approved_occupation_total,
            "L_executable_open": executable_open,
            "D_advance": principal - recovered + advance_open + t_balance,
            "L_target": max(0, recovered - principal - t_balance),
            "Split_anomaly": split_anomaly,
            "NOT_CONSUMABLE": split_anomaly,
            "basis_fact_ids": {
                "payment_ids": [int(p["id"]) for p in live_payments],
                "refund_reversal_payment_ids": [
                    int(p["id"]) for p in live_payments
                    if p["reversal_of_id"] is not None],
                "fulfillment_ids": [int(f["id"]) for f in live],
                "obligation_ids": [int(o["id"]) for o in obligations],
                "finalized_settlement_ids": finalized_ids,
                "split_anomaly": split_anomaly,
                "netting_sources": ["REFUND_NETTED_PAYMENTS",
                                    "FINALIZED_SETTLEMENTS_ONLY"]}}

    def adjust_obligations103(db, actor, liability, accounting_month,
                              origin_payment_id=None):
        """L_target difference engine (frozen 7.4 (1), carryover 3):
        generate the shortfall as a new obligation, or record non-cash
        reduction FACTS (advance_obligation_reductions, newest first)
        for the excess. Fund ledger entries are never the source."""
        quantities = expense_quantities103(db, liability)
        if quantities["NOT_CONSUMABLE"]:
            # M-26: anomalous facts never drive a formal reduction;
            # NOT_CONSUMABLE is the legitimate defence for REAL
            # anomalies, never a DEFERRED excuse for normal business.
            invalid("split 異常のある費用は L_target 調整できません"
                    "（NOT_CONSUMABLE：異常事実は正式減額を駆動しません）")
        l_target = quantities["L_target"]
        current_l = quantities["L_advance_open"]
        if current_l < l_target:
            if origin_payment_id is None:
                invalid("返還義務の生成には origin_payment_id が必要です")
            seq = db.execute(
                """SELECT COUNT(*) AS n FROM advance_refund_obligations
                   WHERE tenant_id=? AND liability_id=?""",
                (TENANT_ID, liability["id"])).fetchone()["n"]
            insert(db, actor, "advance_refund_obligations", dict(
                liability_id=liability["id"],
                origin_payment_id=origin_payment_id,
                amount=l_target - current_l,
                occurred_accounting_month=accounting_month,
                settled_amount=0, status="OPEN",
                idempotency_key=f"advobl:{liability['id']}:{int(seq) + 1}"))
        elif current_l > l_target:
            excess = current_l - l_target
            obligations = db.execute(
                """SELECT * FROM advance_refund_obligations WHERE tenant_id=?
                   AND liability_id=? ORDER BY id DESC""",
                (TENANT_ID, liability["id"])).fetchall()
            for obligation in obligations:
                if excess <= 0:
                    break
                # RW-9 (M-37): reduction facts are driven by the
                # LEGAL open amount; the APPROVED occupation is an
                # execution gate, not a business fact, and must not
                # shrink the reducible legal remainder.
                open_amount = int(obligation["amount"]) \
                    - obligation_settled103(db, obligation) \
                    - obligation_reduction103(db, obligation)
                take = min(open_amount, excess)
                if take <= 0:
                    continue
                existing = obligation_reduction103(db, obligation)
                insert(db, actor, "advance_obligation_reductions", dict(
                    obligation_id=obligation["id"], amount=take,
                    accounting_month=accounting_month,
                    source_kind="L_TARGET_ADJUSTMENT",
                    source_id=liability["id"],
                    reason=("L_target 差額法による非現金義務減額"
                            "（独立事実鎖）"
                            f" 会計期間 {accounting_month}・駆動事実 "
                            f"payments={quantities['basis_fact_ids']['payment_ids']} "
                            f"fulfillments={quantities['basis_fact_ids']['fulfillment_ids']} "
                            f"settlements={quantities['basis_fact_ids']['finalized_settlement_ids']}"),
                    idempotency_key=f"advred:{obligation['id']}:{existing + take}"))
                excess -= take
            if excess > 0:
                invalid("義務減額が目標に届きません")
        return expense_quantities103(db, liability)

    def contract_available103(db, contract_id, month):
        """Frozen 9.2 Available for one contract at a month (pre-deduction
        basis for the settlement being computed)."""
        allocations = db.execute(
            """SELECT MIN(a.id) AS id, a.payment_id, a.charge_id,
                       COALESCE(SUM(CASE WHEN a.reversal_of_id IS NULL
                           THEN a.amount ELSE -ABS(a.amount) END),0) AS net
                FROM payment_allocations a
                JOIN rent_charges c ON c.tenant_id=a.tenant_id AND c.id=a.charge_id
                WHERE a.tenant_id=? AND c.management_contract_id=?
                GROUP BY a.payment_id, a.charge_id""",
            (TENANT_ID, contract_id)).fetchall()
        consumed = {}
        for row in db.execute(
                """SELECT l.source_id, COALESCE(SUM(l.amount),0) AS s
                   FROM settlement_lines l
                   JOIN owner_settlements s ON s.tenant_id=l.tenant_id
                     AND s.id=l.settlement_id
                   WHERE l.tenant_id=? AND l.source_type='payment_allocation'
                     AND s.status='FINALIZED'
                     AND s.management_contract_id=?
                   GROUP BY l.source_id""",
                (TENANT_ID, contract_id)).fetchall():
            consumed[int(row["source_id"])] = int(row["s"])
        opening = collected = 0
        total_eligible_net = 0
        eligible_ids = []
        eligible_allocations = []
        for alloc in allocations:
            charge = get(db, "rent_charges", int(alloc["charge_id"]))
            if charge["status"] == "CANCELLED":
                continue
            snapshot = _json_of(charge["beneficiary_snapshot"], {}) or {}
            if snapshot.get("beneficiary_type") != "OWNER":
                continue
            if not snapshot.get("settlement_eligible", True):
                continue
            detail = db.execute(
                """SELECT p.received_date AS received_date
                   FROM payment_allocations a
                   JOIN payments p ON p.tenant_id=a.tenant_id
                     AND p.id=a.payment_id
                   WHERE a.tenant_id=? AND a.id=?""",
                (TENANT_ID, alloc["id"])).fetchone()
            # FIX-K WS-2 (F-R5-05, ruling K-3 form (a)): the eligible
            # month is a business-date attribution -- the month of the
            # payment's received_date -- never the execution timestamp
            # (allocation_date). allocation_date itself is NOT rewritten
            # (history untouched); posting dates stay execution dates.
            eligible_month = max(_month_of(detail["received_date"]),
                                 charge["service_month"])
            if eligible_month > month:
                continue
            total_eligible_net += int(alloc["net"])
            remaining = int(alloc["net"]) - consumed.get(int(alloc["id"]), 0)
            if remaining <= 0:
                continue
            eligible_ids.append(int(alloc["id"]))
            eligible_allocations.append({
                "allocation_id": int(alloc["id"]), "remaining": remaining,
                "eligible_month": eligible_month})
            if eligible_month < month:
                opening += remaining
            else:
                collected += remaining
        expense_holds = 0
        for liability in db.execute(
                """SELECT li.* FROM expense_liabilities li
                   JOIN expense_items ei ON ei.tenant_id=li.tenant_id
                     AND ei.id=li.expense_item_id
                   WHERE li.tenant_id=? AND ei.management_contract_id=?
                     AND ei.status='CONFIRMED'
                     AND ei.confirmed_at IS NOT NULL""",
                (TENANT_ID, contract_id)).fetchall():
            expense_holds += expense_quantities103(db, liability)["Q_reserved"]
        remittance_holds = db.execute(
            """SELECT COALESCE(SUM(o.amount),0) AS s FROM remittance_obligations o
               JOIN owner_settlements s ON s.tenant_id=o.tenant_id
                 AND s.id=o.settlement_id
               WHERE o.tenant_id=? AND s.management_contract_id=?
                 AND o.status IN ('OPEN','INSTRUCTED')""",
            (TENANT_ID, contract_id)).fetchone()
        unverifiable = db.execute(
            """SELECT COUNT(*) AS n FROM remittance_obligations o
               JOIN owner_settlements s ON s.tenant_id=o.tenant_id
                 AND s.id=o.settlement_id
               WHERE o.tenant_id=? AND s.management_contract_id=?
                 AND o.status='UNKNOWN'
                 AND o.debit_evidence_status='UNVERIFIABLE'""",
            (TENANT_ID, contract_id)).fetchone()
        eligible_balance = opening + collected
        # Frozen 9.2 Available is a money pool: everything eligible that
        # has not yet LEFT via a FINALIZED settlement's payable, minus
        # holds. (Income-side capture by a settlement is input
        # ownership, not consumption of the pool.)
        finalized_payables = db.execute(
            """SELECT COALESCE(SUM(payable_amount),0) AS s
                FROM owner_settlements WHERE tenant_id=?
                  AND management_contract_id=? AND status='FINALIZED'
                  AND COALESCE(accounting_month, settlement_month)<=?""",
            (TENANT_ID, contract_id, month)).fetchone()["s"]
        available = (total_eligible_net - int(finalized_payables)
                     - expense_holds - int(remittance_holds["s"]))
        return {"eligible_balance": eligible_balance,
                "opening_available": opening, "collected": collected,
                "expense_holds": expense_holds,
                "remittance_holds": int(remittance_holds["s"]),
                "available": available,
                "unverifiable_freeze": int(unverifiable["n"]) > 0,
                "eligible_allocation_ids": eligible_ids,
                "eligible_allocations": eligible_allocations}

    # ------------------------------------------------------------------
    # Section 6.1: expense items, liabilities, confirmation, cancel
    # ------------------------------------------------------------------
    @router.post("/expenses", status_code=201)
    def create_expense(payload: dict, actor=Depends(manager_role)):
        values = body_of(payload, ("management_contract_id", "source_type",
                                   "source_reference", "work_order_id",
                                   "unit_id", "description", "amount",
                                   "tax_amount"),
                         required=("management_contract_id", "source_type",
                                   "description", "amount", "tax_amount"))
        if values["source_type"] not in ("WORK_ORDER", "MANUAL"):
            invalid("source_type が正しくありません")
        if values["source_type"] == "MANUAL" and not values.get("source_reference"):
            invalid("MANUAL 費用には source_reference が必須です")
        if not _is_int(values["amount"]) or values["amount"] < 0 \
                or not _is_int(values["tax_amount"]) or values["tax_amount"] < 0:
            invalid("金額は 0 以上の整数で入力してください")
        def operation(db):
            # M-09: period lock (incurred month = current month)
            # before any entity write; SKIPPED invalidation below
            # runs inside the same locked transaction.
            lock_periods(db, [_month_of(_today_jst())], scope="expense")
            get(db, "management_contracts", int(values["management_contract_id"]))
            assert_not_revoked103(
                db, "management_contracts",
                int(values["management_contract_id"]))
            row_id = insert(db, actor, "expense_items", dict(
                work_order_id=values.get("work_order_id"),
                source_type=values["source_type"],
                source_reference=values.get("source_reference"),
                management_contract_id=int(values["management_contract_id"]),
                unit_id=values.get("unit_id"),
                description=values["description"],
                amount=int(values["amount"]),
                tax_amount=int(values["tax_amount"]),
                incurred_month=_month_of(_today_jst()),
                incurred_date=_today_jst(),
                confirmed_at=None, confirmed_by=None,
                branch_terms_version_id=None, status="CONFIRMED",
                cancellation_reason=None, migration_batch_id=None))
            audit103(db, actor, "g103.expenses.create", "expense_items", row_id)
            # M-08: expense quantities in disposition_evidence are
            # computed contract-wide (all confirmed liabilities), so
            # the invalidation range is the whole contract.
            invalidate_skipped103(
                db, actor, int(values["management_contract_id"]),
                _month_of(_today_jst()), scope="contract")
            return get(db, "expense_items", row_id)
        return write(operation)

    @router.post("/expenses/{item_id}/liabilities", status_code=201)
    def set_expense_liabilities(item_id: int, payload: dict,
                                actor=Depends(manager_role)):
        rows_in = payload.get("liabilities") if isinstance(payload, dict) else None
        if not isinstance(rows_in, list) or not rows_in:
            invalid("liabilities を 1 件以上指定してください")
        def operation(db):
            # M-09: period lock on the item's incurred month BEFORE
            # the item entity lock.
            peek = get(db, "expense_items", item_id)
            lock_periods(db, [peek["incurred_month"]
                              or _month_of(_today_jst())], scope="expense")
            item = get(db, "expense_items", item_id, lock=True)
            if item["status"] not in ("DRAFT", "CONFIRMED"):
                conflict(f"状態 {item['status']} では責任分配を変更できません")
            if db.execute(
                    """SELECT COUNT(*) AS n FROM expense_payments
                       WHERE tenant_id=? AND expense_item_id=?""",
                    (TENANT_ID, item_id)).fetchone()["n"]:
                conflict("付款事実のある費用の責任分配は変更できません")
            if expense_formally_confirmed(item):
                # M-24: after formal confirmation the liability split
                # may not be deleted/rebuilt directly; corrections go
                # through the frozen correction + impact-check path.
                blocked(["正式確定済みの費用の責任分配は直接削除・再構築"
                         "できません。凍結更正＋影響検査の経路で処理して"
                         "ください（M-24）"])
            db.execute(
                "DELETE FROM expense_liabilities WHERE tenant_id=? AND expense_item_id=?",
                (TENANT_ID, item_id))
            created = []
            for row in rows_in:
                if row.get("cost_bearer_type") not in ("OWNER", "COMPANY", "TENANT", "GUARANTOR"):
                    invalid("cost_bearer_type が正しくありません")
                if row["cost_bearer_type"] in ("TENANT", "GUARANTOR") \
                        and not row.get("cost_bearer_party_id"):
                    invalid("TENANT/GUARANTOR の責任には party が必須です")
                if not _is_int(row.get("amount")) or not _is_int(row.get("tax_amount")):
                    invalid("責任金額は整数で入力してください")
                created.append(insert(db, actor, "expense_liabilities", dict(
                    expense_item_id=item_id,
                    cost_bearer_type=row["cost_bearer_type"],
                    cost_bearer_party_id=row.get("cost_bearer_party_id"),
                    amount=int(row["amount"]),
                    tax_amount=int(row["tax_amount"]))))
            audit103(db, actor, "g103.expenses.liabilities", "expense_items",
                     item_id, note=f"{len(created)} 件")
            return {"liability_ids": created}
        return write(operation)

    def expense_view(db, item):
        liabilities = db.execute(
            """SELECT * FROM expense_liabilities WHERE tenant_id=?
               AND expense_item_id=? ORDER BY id""",
            (TENANT_ID, item["id"])).fetchall()
        return {**item, "liabilities": [
            {**liability, "quantities": expense_quantities103(db, liability)}
            for liability in liabilities]}

    @router.get("/expenses/{item_id}", dependencies=[Depends(account_read)])
    def get_expense(item_id: int):
        with connect() as db:
            return expense_view(db, get(db, "expense_items", item_id))

    @router.get("/expenses", dependencies=[Depends(account_read)])
    def list_expenses(management_contract_id: int = None):
        with connect() as db:
            clause = " AND management_contract_id=?" if management_contract_id else ""
            params = (TENANT_ID, management_contract_id) if management_contract_id else (TENANT_ID,)
            rows = db.execute(
                f"""SELECT * FROM expense_items WHERE tenant_id=?{clause}
                    ORDER BY id""", params).fetchall()
            return {"items": [expense_view(db, row) for row in rows],
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.post("/expenses/{item_id}/confirm")
    def confirm_expense(item_id: int, actor=Depends(manager_role)):
        def operation(db):
            # M-09: period lock on the item's incurred month BEFORE
            # the item entity lock.
            peek = get(db, "expense_items", item_id)
            # B6 module C (frozen spec 11.1): a settlement that
            # includes expense confirmation is fail-closed while the
            # expenses cutover domain is not ACTIVATED and a plan is
            # in flight.
            if g106_domain_linkage_blocks(db, "expenses"):
                blocked(["切替領域 expenses が ACTIVATED では"
                         "ありません（§11.1 連動：費用確定を含む"
                         "精算は fail-closed）"])
            lock_periods(db, [peek["incurred_month"]
                              or _month_of(_today_jst())], scope="expense")
            item = get(db, "expense_items", item_id, lock=True)
            if item["status"] not in ("DRAFT", "CONFIRMED"):
                conflict(f"状態 {item['status']} では確定できません")
            liabilities = db.execute(
                """SELECT * FROM expense_liabilities WHERE tenant_id=?
                   AND expense_item_id=?""", (TENANT_ID, item_id)).fetchall()
            blockers = []
            if not liabilities:
                blockers.append("責任分配が未登記です")
            if sum(int(l["amount"]) for l in liabilities) != int(item["amount"]):
                blockers.append("責任分配の金額合計が費用額と一致しません"
                                "（Σamount＝item.amount が正式確定の条件）")
            if sum(int(l["tax_amount"]) for l in liabilities) != int(item["tax_amount"]):
                blockers.append("責任分配の税額合計が費用税額と一致しません"
                                "（Σtax＝item.tax_amount が正式確定の条件）")
            if blockers:
                blocked(blockers)
            terms = db.execute(
                """SELECT * FROM contract_terms_versions WHERE tenant_id=?
                   AND contract_id=? AND version_status<>'SUPERSEDED'
                   AND effective_from<=? AND (effective_to IS NULL OR effective_to>?)
                   ORDER BY effective_from DESC, terms_version DESC LIMIT 1""",
                (TENANT_ID, item["management_contract_id"],
                 _today_jst(), _today_jst())).fetchone()
            update(db, actor, "expense_items", item, {
                "status": "CONFIRMED", "confirmed_at": datetime.utcnow(),
                "confirmed_by": actor.user_id,
                "branch_terms_version_id": terms["id"] if terms else None})
            audit103(db, actor, "g103.expenses.confirm", "expense_items",
                     item_id, note="branch_terms_version_id を確定時に固定")
            return expense_view(db, get(db, "expense_items", item_id))
        return write(operation)

    def expense_cancel_impacts(db, item):
        impacts = []
        lines = db.execute(
            """SELECT l.* FROM expense_payment_instruction_lines l
               JOIN expense_liabilities li ON li.tenant_id=l.tenant_id
                 AND li.id=l.liability_id
               WHERE l.tenant_id=? AND li.expense_item_id=?
                 AND l.status IN ('PENDING','PARTIALLY_EXECUTED',
                                  'SUBMITTED_TO_BANK','UNKNOWN')""",
            (TENANT_ID, item["id"])).fetchall()
        if lines:
            impacts.append({"kind": "OPEN_INSTRUCTION_LINES",
                            "ids": [int(l["id"]) for l in lines]})
        reservations = db.execute(
            """SELECT r.* FROM expense_reservations r
               JOIN expense_liabilities li ON li.tenant_id=r.tenant_id
                 AND li.id=r.liability_id
               WHERE r.tenant_id=? AND li.expense_item_id=? AND r.status='ACTIVE'""",
            (TENANT_ID, item["id"])).fetchall()
        if reservations:
            impacts.append({"kind": "ACTIVE_RESERVATIONS",
                            "ids": [int(r["id"]) for r in reservations]})
        fulfillments = db.execute(
            """SELECT f.* FROM liability_fulfillments f
               JOIN expense_liabilities li ON li.tenant_id=f.tenant_id
                 AND li.id=f.liability_id
               WHERE f.tenant_id=? AND li.expense_item_id=?
                 AND f.fulfillment_type='TENANT_CHARGE_ISSUED'""",
            (TENANT_ID, item["id"])).fetchall()
        if fulfillments:
            impacts.append({"kind": "TENANT_CHARGES_ISSUED",
                            "ids": [int(f["id"]) for f in fulfillments]})
        payments = db.execute(
            """SELECT COUNT(*) AS n FROM expense_payments WHERE tenant_id=?
               AND expense_item_id=? AND COALESCE(payment_group_id,'')<>'ABNORMAL'""",
            (TENANT_ID, item["id"])).fetchone()
        if int(payments["n"]):
            impacts.append({"kind": "PAYMENTS_EXIST",
                            "ids": [], "route": "§6.4 退款/更正経路へ"})
        return impacts

    @router.post("/expenses/{item_id}/cancel")
    def cancel_expense(item_id: int, payload: dict, actor=Depends(manager_role)):
        values = body_of(payload, ("reason", "process_linked"),
                         required=("reason",))
        def operation(db):
            item = get(db, "expense_items", item_id, lock=True)
            if item["status"] == "CANCELLED":
                conflict("取消済みの費用です")
            impacts = expense_cancel_impacts(db, item)
            hard = [i for i in impacts if i["kind"] == "PAYMENTS_EXIST"]
            if hard:
                blocked(["既払・既回收のある費用は取消できません。"
                         "§6.4 の退款/更正経路へ進んでください"])
            if impacts and not values.get("process_linked"):
                blocked([f"影響があります（{i['kind']}: {i['ids']}）。"
                         "同一事務で連動処理する場合のみ取消できます"
                         "（部分的に取消された状態は作りません）"
                         for i in impacts])
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            for impact in impacts:
                if impact["kind"] == "OPEN_INSTRUCTION_LINES":
                    for line_id in impact["ids"]:
                        line = get(db, "expense_payment_instruction_lines",
                                   line_id, lock=True)
                        if line["status"] == "SUBMITTED_TO_BANK":
                            blocked(["銀行提出済みの指示行があるため取消できません"])
                        update(db, actor, "expense_payment_instruction_lines",
                               line, {"status": "CANCELLED"})
                elif impact["kind"] == "ACTIVE_RESERVATIONS":
                    for reservation_id in impact["ids"]:
                        reservation = get(db, "expense_reservations",
                                          reservation_id, lock=True)
                        movements = db.execute(
                            """SELECT COALESCE(SUM(amount),0) AS m
                               FROM expense_reservation_movements
                               WHERE tenant_id=? AND reservation_id=?""",
                            (TENANT_ID, reservation_id)).fetchone()
                        remainder = int(reservation["reserved_amount"]) - int(movements["m"])
                        if remainder > 0:
                            insert(db, actor, "expense_reservation_movements", dict(
                                reservation_id=reservation_id,
                                movement_type="RELEASE", amount=remainder,
                                payment_id=None,
                                release_basis_kind="LIABILITY_ADJUSTMENT",
                                release_basis_id=item_id, reversal_of_id=None,
                                accounting_month=today_month,
                                idempotency_key=f"resrel-cancel:{reservation_id}"))
                        update(db, actor, "expense_reservations", reservation,
                               {"status": "RELEASED"})
                elif impact["kind"] == "TENANT_CHARGES_ISSUED":
                    for fulfillment_id in impact["ids"]:
                        original = get(db, "liability_fulfillments",
                                       fulfillment_id, lock=True)
                        insert(db, actor, "liability_fulfillments", dict(
                            liability_id=original["liability_id"],
                            fulfillment_type="REVERSAL",
                            amount=-int(original["amount"]),
                            matched_amount=None, pending_amount=None,
                            payment_id=None, source_kind="EXPENSE_ITEM",
                            source_id=item_id, reversal_of_id=fulfillment_id,
                            accounting_month=today_month,
                            idempotency_key=f"fulrev-cancel:{fulfillment_id}"))
            update(db, actor, "expense_items", item,
                   {"status": "CANCELLED",
                    "cancellation_reason": values["reason"]})
            audit103(db, actor, "g103.expenses.cancel", "expense_items",
                     item_id, note=values["reason"])
            return expense_view(db, get(db, "expense_items", item_id))
        return write(operation)

    @router.post("/expenses/liabilities/{liability_id}/adjust-ltarget")
    def adjust_liability_ltarget(liability_id: int, actor=Depends(finance)):
        def operation(db):
            liability = get(db, "expense_liabilities", liability_id, lock=True)
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            payment = db.execute(
                """SELECT id FROM expense_payments WHERE tenant_id=?
                   AND liability_id=? AND payer_fund_source='COMPANY_FUNDS'
                   AND entry_kind='ACTUAL' AND reversal_of_id IS NULL
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, liability_id)).fetchone()
            result = adjust_obligations103(
                db, actor, liability, today_month,
                origin_payment_id=payment["id"] if payment else None)
            audit103(db, actor, "g103.expenses.adjust_ltarget",
                     "expense_liabilities", liability_id,
                     note="L_target は台帳分录でなく独立の非現金義務減額事実鎖で計算")
            return {"liability_id": liability_id, **result}
        return write(operation)

    @router.post("/expenses/liabilities/{liability_id}/tenant-charge", status_code=201)
    def issue_tenant_charge(liability_id: int, payload: dict,
                            actor=Depends(finance)):
        values = body_of(payload, ("charge_id",), required=("charge_id",))
        def operation(db):
            # M-09: period lock before entity locks.
            lock_periods(db, [_month_of(_today_jst())], scope="expense")
            liability = get(db, "expense_liabilities", liability_id, lock=True)
            charge = get(db, "rent_charges", int(values["charge_id"]))
            row_id = insert(db, actor, "liability_fulfillments", dict(
                liability_id=liability_id, fulfillment_type="TENANT_CHARGE_ISSUED",
                amount=int(liability["amount"]), matched_amount=None,
                pending_amount=None, payment_id=None, source_kind="CHARGE",
                source_id=charge["id"], reversal_of_id=None,
                accounting_month=_month_of(_today_jst()),
                idempotency_key=f"tenantcharge:{liability_id}:{charge['id']}"))
            audit103(db, actor, "g103.expenses.tenant_charge",
                     "liability_fulfillments", row_id,
                     note="請求発行自体は残高を動かさない")
            return get(db, "liability_fulfillments", row_id)
        return write(operation)

    @router.post("/expenses/liabilities/{liability_id}/tenant-payment", status_code=201)
    def register_tenant_payment(liability_id: int, payload: dict,
                                actor=Depends(finance)):
        values = body_of(payload, ("allocation_id", "amount"),
                         required=("allocation_id", "amount"))
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("amount は正の整数で入力してください")
        def operation(db):
            # M-09: period lock before entity locks.
            lock_periods(db, [_month_of(_today_jst())], scope="expense")
            liability = get(db, "expense_liabilities", liability_id, lock=True)
            get(db, "payment_allocations", int(values["allocation_id"]))
            quantities = expense_quantities103(db, liability)
            amount = int(values["amount"])
            matched = min(amount, max(0, quantities["D_advance"]))
            pending = amount - matched
            if pending > quantities["N_new"]:
                invalid("未匹配の待支払資金（W_t）が N_new を超えています"
                        "（pending は新規筹措側の上限で検証）")
            row_id = insert(db, actor, "liability_fulfillments", dict(
                liability_id=liability_id,
                fulfillment_type="TENANT_PAYMENT_ALLOCATED",
                amount=amount, matched_amount=matched, pending_amount=pending,
                payment_id=None, source_kind="ALLOCATION",
                source_id=int(values["allocation_id"]), reversal_of_id=None,
                accounting_month=_month_of(_today_jst()),
                idempotency_key=f"tenantpay:{liability_id}:{values['allocation_id']}:{amount}"))
            audit103(db, actor, "g103.expenses.tenant_payment",
                     "liability_fulfillments", row_id,
                     note=f"matched={matched} pending={pending} を行に固化")
            return {**get(db, "liability_fulfillments", row_id),
                    "quantities": expense_quantities103(db, liability)}
        return write(operation)

    # ------------------------------------------------------------------
    # Section 6.2: payment instructions (authorization flow)
    # ------------------------------------------------------------------
    OPEN_LINE_STATUSES = ("PENDING", "PARTIALLY_EXECUTED",
                          "SUBMITTED_TO_BANK", "UNKNOWN")

    def instruction_occupation(db, *, liability_id=None, reservation_id=None,
                               allocation_fulfillment_id=None,
                               refund_row_id=None, exclude_instruction_id=None):
        clause = ""
        params = [TENANT_ID]
        if liability_id is not None:
            clause += " AND l.liability_id=?"
            params.append(liability_id)
        if reservation_id is not None:
            clause += " AND l.reservation_id=?"
            params.append(reservation_id)
        if allocation_fulfillment_id is not None:
            clause += " AND l.source_allocation_id=?"
            params.append(allocation_fulfillment_id)
        if refund_row_id is not None:
            clause += " AND l.source_refund_id=?"
            params.append(refund_row_id)
        if exclude_instruction_id is not None:
            clause += " AND l.instruction_id<>?"
            params.append(exclude_instruction_id)
        row = db.execute(
            f"""SELECT COALESCE(SUM(l.amount - l.executed_amount),0) AS s
                FROM expense_payment_instruction_lines l
                JOIN expense_payment_instructions i
                  ON i.tenant_id=l.tenant_id AND i.id=l.instruction_id
                WHERE l.tenant_id=? AND i.status NOT IN ('REJECTED','CANCELLED')
                  AND l.status IN ('PENDING','PARTIALLY_EXECUTED',
                                   'SUBMITTED_TO_BANK','UNKNOWN'){clause}""",
            params).fetchone()
        return int(row["s"])

    def reservation_q_remainder(db, reservation_id):
        reservation = get(db, "expense_reservations", reservation_id)
        movements = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS m
               FROM expense_reservation_movements WHERE tenant_id=?
                 AND reservation_id=?""",
            (TENANT_ID, reservation_id)).fetchone()
        return int(reservation["reserved_amount"]) - int(movements["m"])

    def t_row_remainder(db, refund_row_id):
        row = get(db, "expense_payments", refund_row_id)
        if row["t_quota_amount"] is None:
            return 0
        consumed = db.execute(
            """SELECT COALESCE(SUM(t_consumed_amount),0) AS s
               FROM expense_payments WHERE tenant_id=?
                 AND withdrawal_refund_id=? AND COALESCE(payment_group_id,'')<>'ABNORMAL'""",
            (TENANT_ID, refund_row_id)).fetchone()
        return int(row["t_quota_amount"]) - int(consumed["s"])

    def wt_pending_remainder(db, fulfillment_id):
        fulfillment = get(db, "liability_fulfillments", fulfillment_id)
        transferred = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS s FROM liability_fulfillments
               WHERE tenant_id=? AND fulfillment_type='ADVANCE_RECOVERY'
                 AND source_kind='ALLOCATION' AND source_id=?""",
            (TENANT_ID, fulfillment_id)).fetchone()
        return int(fulfillment["pending_amount"] or 0) - int(transferred["s"])

    def instruction_hash(db, instruction, lines):
        canonical = {
            "total_amount": int(instruction["total_amount"]),
            "payer_fund_source": instruction["payer_fund_source"],
            "fund_account_id": instruction["fund_account_id"],
            "payee_party_id": int(instruction["payee_party_id"]),
            "payee_snapshot": _json_of(instruction["payee_snapshot"]),
            "lines": [{"liability_id": int(l["liability_id"]),
                       "amount": int(l["amount"]),
                       "fund_source_kind": l["fund_source_kind"],
                       "reservation_id": l["reservation_id"],
                       "source_allocation_id": l["source_allocation_id"],
                       "source_refund_id": l["source_refund_id"]}
                      for l in lines]}
        return hashlib.sha256(json.dumps(
            canonical, sort_keys=True, default=str).encode()).hexdigest()

    def instruction_view(db, instruction):
        lines = db.execute(
            """SELECT * FROM expense_payment_instruction_lines
               WHERE tenant_id=? AND instruction_id=? ORDER BY id""",
            (TENANT_ID, instruction["id"])).fetchall()
        return {**instruction, "lines": lines,
                "computed_version_hash": instruction_hash(db, instruction, lines)}

    def validate_instruction_line(db, line, *, exclude_instruction_id=None,
                                  own_other_amount=0, own_source_amount=0,
                                  payer_source=None):
        """Authorization-path checks for one line (drafting / approval /
        execution all funnel here). Occupation of OTHER instructions is
        netted out; the caller passes the same-instruction same-liability
        total separately. Returns the liability row."""
        liability = get(db, "expense_liabilities", int(line["liability_id"]))
        item = get(db, "expense_items", int(liability["expense_item_id"]))
        if item.get("management_contract_id"):
            assert_not_revoked103(
                db, "management_contracts", item["management_contract_id"])
        if not expense_formally_confirmed(item):
            # M-24: DRAFT (CONFIRMED + confirmed_at NULL) is not a
            # formal confirmation and satisfies no consumer.
            invalid("確定済み費用の責任のみ指示できます"
                    "（正式確定＝CONFIRMED＋confirmed_at 必須：M-24）")
        quantities = expense_quantities103(db, liability)
        if quantities["NOT_CONSUMABLE"]:
            invalid("費用数量に split 異常があり消費できません"
                    "（Split_anomaly / NOT_CONSUMABLE：M-25）")
        if quantities["N_new_raw"] < 0:
            invalid("費用数量に異常があります（N_new が負）")
        occupation = instruction_occupation(
            db, liability_id=liability["id"],
            exclude_instruction_id=exclude_instruction_id)
        instructable = quantities["U_unfulfilled"] - occupation - own_other_amount
        if int(line["amount"]) > instructable:
            invalid(f"指示可能額を超えています（指示可能額 {instructable} 円）")
        kind = line["fund_source_kind"]
        if kind == "RESERVATION_Q":
            if not line.get("reservation_id"):
                invalid("RESERVATION_Q 行には reservation_id が必須です")
            # M-07: the Q source must BELONG to this liability -- a
            # sufficient balance on another liability's reservation is
            # not authorization.
            reservation = get(db, "expense_reservations",
                              int(line["reservation_id"]))
            if int(reservation["liability_id"]) != int(liability["id"]):
                invalid("保留 Q の来源が対象責任に属していません（M-07）")
            remainder = reservation_q_remainder(db, int(line["reservation_id"])) \
                - instruction_occupation(db, reservation_id=int(line["reservation_id"]),
                                         exclude_instruction_id=exclude_instruction_id) \
                - own_source_amount
            if int(line["amount"]) > remainder:
                invalid(f"保留残額 Q を超えています（残額 {remainder} 円）")
        elif kind == "WT_PENDING":
            if not line.get("source_allocation_id"):
                invalid("WT_PENDING 行には source_allocation_id が必須です")
            # M-07: the Wt source must be THIS liability's own
            # TENANT_PAYMENT_ALLOCATED pending fact.
            source_fulfillment = get(db, "liability_fulfillments",
                                     int(line["source_allocation_id"]))
            if int(source_fulfillment["liability_id"]) != int(liability["id"]) \
                    or source_fulfillment["fulfillment_type"] \
                    != "TENANT_PAYMENT_ALLOCATED" \
                    or source_fulfillment["pending_amount"] is None:
                invalid("W_t の来源が対象責任の pending 事実ではありません"
                        "（M-07）")
            remainder = wt_pending_remainder(db, int(line["source_allocation_id"])) \
                - instruction_occupation(
                    db, allocation_fulfillment_id=int(line["source_allocation_id"]),
                    exclude_instruction_id=exclude_instruction_id) \
                - own_source_amount
            if int(line["amount"]) > remainder:
                invalid(f"W_t の有効 pending 残額を超えています（残額 {remainder} 円）")
        elif kind == "T_QUOTA":
            if not line.get("source_refund_id"):
                invalid("T_QUOTA 行には source_refund_id が必須です")
            # M-07: the T source row must be THIS liability's own
            # refund row carrying a t_quota.
            source_row = get(db, "expense_payments",
                             int(line["source_refund_id"]))
            if int(source_row["liability_id"] or 0) != int(liability["id"]) \
                    or source_row["t_quota_amount"] is None:
                invalid("T の来源が対象責任の退款行ではありません（M-07）")
            remainder = t_row_remainder(db, int(line["source_refund_id"])) \
                - instruction_occupation(db, refund_row_id=int(line["source_refund_id"]),
                                         exclude_instruction_id=exclude_instruction_id) \
                - own_source_amount
            if int(line["amount"]) > remainder:
                invalid(f"t_quota 残額を超えています（残額 {remainder} 円・原始額度基準）")
        elif kind == "FRESH_FUNDS":
            # Owner money is capped by the contract Available; company
            # funds are capped by the account balance on the
            # authorization path instead (spec 6.2 source separation).
            if payer_source == "OWNER_DEPOSIT":
                available = contract_available103(
                    db, int(item["management_contract_id"]),
                    _month_of(_today_jst()))["available"]
                if int(line["amount"]) > max(0, available):
                    invalid(f"契约 Available を超えています（Available {available} 円）")
        else:
            invalid("fund_source_kind が正しくありません")
        return liability

    @router.post("/payment-instructions", status_code=201)
    def create_instruction(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("instruction_code", "payee_party_id",
                                   "payer_fund_source", "fund_account_id",
                                   "scheduled_date", "payee_snapshot",
                                   "idempotency_key", "lines"),
                         required=("instruction_code", "payee_party_id",
                                   "payer_fund_source", "scheduled_date",
                                   "idempotency_key", "lines"))
        if values["payer_fund_source"] not in ("COMPANY_FUNDS", "OWNER_DEPOSIT"):
            invalid("payer_fund_source が正しくありません"
                    "（DIRECT_PARTY は指示対象外・§6.3 の事実登記のみ）")
        if not values.get("fund_account_id"):
            invalid("fund_account_id が必須です")
        lines_in = values["lines"]
        if not isinstance(lines_in, list) or not lines_in:
            invalid("lines を 1 件以上指定してください")
        def operation(db):
            if g106_first_month_gate_blocks(db, "remittance_instruction"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for remittance_instruction")
            account = get(db, "fund_accounts", int(values["fund_account_id"]))
            expected_type = "COMPANY_FUNDS" if values["payer_fund_source"] == "COMPANY_FUNDS" else "OWNER_FUNDS"
            if account["account_type"] != expected_type:
                invalid("資金源と口座の性質が一致しません")
            payee = get(db, "parties", int(values["payee_party_id"]))
            assert_not_revoked103(db, "parties", payee["id"])
            snapshot = values.get("payee_snapshot") or {
                "party_id": int(payee["id"]),
                "display_name": payee["display_name"]}
            total = sum(int(l["amount"]) for l in lines_in)
            instruction_id = insert(db, actor, "expense_payment_instructions", dict(
                instruction_code=values["instruction_code"],
                payee_party_id=int(values["payee_party_id"]),
                payer_fund_source=values["payer_fund_source"],
                fund_account_id=int(values["fund_account_id"]),
                scheduled_date=_check_date(values["scheduled_date"], "scheduled_date"),
                total_amount=total, status="DRAFT",
                payee_snapshot=json.dumps(snapshot, ensure_ascii=False),
                version_hash="0" * 64, payment_group_id=None,
                idempotency_key=values["idempotency_key"]))
            for line in lines_in:
                if line.get("fund_source_kind") not in (
                        "RESERVATION_Q", "WT_PENDING", "T_QUOTA", "FRESH_FUNDS"):
                    invalid("fund_source_kind が正しくありません")
                if not _is_int(line.get("amount")) or line["amount"] <= 0:
                    invalid("行額は正の整数で入力してください")
                own_other = sum(int(other["amount"]) for other in lines_in
                                if other is not line
                                and other.get("liability_id") == line.get("liability_id"))
                # M-07: lines of THIS instruction sharing one source
                # consume it cumulatively, not once per line.
                own_source = sum(
                    int(other["amount"]) for other in lines_in
                    if other is not line
                    and (other.get("fund_source_kind"),
                         other.get("reservation_id"),
                         other.get("source_allocation_id"),
                         other.get("source_refund_id"))
                    == (line.get("fund_source_kind"),
                        line.get("reservation_id"),
                        line.get("source_allocation_id"),
                        line.get("source_refund_id")))
                validate_instruction_line(db, line, own_other_amount=own_other,
                                          own_source_amount=own_source,
                                          payer_source=values["payer_fund_source"])
            line_ids = []
            for line in lines_in:
                if line.get("fund_source_kind") not in (
                        "RESERVATION_Q", "WT_PENDING", "T_QUOTA", "FRESH_FUNDS"):
                    invalid("fund_source_kind が正しくありません")
                if not _is_int(line.get("amount")) or line["amount"] <= 0:
                    invalid("行額は正の整数で入力してください")
                line_ids.append(insert(db, actor, "expense_payment_instruction_lines", dict(
                    instruction_id=instruction_id,
                    liability_id=int(line["liability_id"]),
                    amount=int(line["amount"]),
                    fund_source_kind=line["fund_source_kind"],
                    reservation_id=line.get("reservation_id"),
                    status="PENDING", executed_amount=0,
                    source_allocation_id=line.get("source_allocation_id"),
                    source_refund_id=line.get("source_refund_id"),
                    bank_evidence_ref=None, executed_at=None)))
            instruction = get(db, "expense_payment_instructions", instruction_id)
            lines = [get(db, "expense_payment_instruction_lines", lid) for lid in line_ids]
            update(db, actor, "expense_payment_instructions", instruction,
                   {"version_hash": instruction_hash(db, instruction, lines)})
            audit103(db, actor, "g103.payment_instructions.create",
                     "expense_payment_instructions", instruction_id)
            return instruction_view(db, get(db, "expense_payment_instructions", instruction_id))
        return write(operation)

    @router.get("/payment-instructions/{row_id}", dependencies=[Depends(account_read)])
    def get_instruction(row_id: int):
        with connect() as db:
            return instruction_view(db, get(db, "expense_payment_instructions", row_id))

    @router.get("/payment-instructions", dependencies=[Depends(account_read)])
    def list_instructions():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM expense_payment_instructions
                   WHERE tenant_id=? ORDER BY id""", (TENANT_ID,)).fetchall()
            return {"items": [instruction_view(db, row) for row in rows],
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    def check_account_balance_for(db, instruction, lines_total=None):
        account_id = instruction["fund_account_id"]
        if account_id is None:
            return
        balance = derived_balance(db, int(account_id))["ledger_balance"]
        others = db.execute(
            """SELECT COALESCE(SUM(l.amount - l.executed_amount),0) AS s
               FROM expense_payment_instruction_lines l
               JOIN expense_payment_instructions i
                 ON i.tenant_id=l.tenant_id AND i.id=l.instruction_id
               WHERE l.tenant_id=? AND i.fund_account_id=?
                 AND i.id<>? AND i.status IN ('SUBMITTED','APPROVED')
                 AND l.status IN ('PENDING','PARTIALLY_EXECUTED',
                                  'SUBMITTED_TO_BANK','UNKNOWN')""",
            (TENANT_ID, account_id, instruction["id"])).fetchone()
        needed = int(instruction["total_amount"]) if lines_total is None else lines_total
        if balance - int(others["s"]) < needed:
            blocked([f"支出元口座の台帳残高が不足しています"
                     f"（残高 {balance} 円・他指示占有 {int(others['s'])} 円・"
                     f"本指示 {needed} 円）。授権経路では進めません"])

    @router.post("/payment-instructions/{row_id}/submit")
    def submit_instruction(row_id: int, actor=Depends(finance)):
        def operation(db):
            instruction = get(db, "expense_payment_instructions", row_id, lock=True)
            if instruction["status"] != "DRAFT":
                conflict(f"状態 {instruction['status']} では提出できません")
            lines = db.execute(
                """SELECT * FROM expense_payment_instruction_lines
                   WHERE tenant_id=? AND instruction_id=?""",
                (TENANT_ID, row_id)).fetchall()
            for line in lines:
                own_source = sum(
                    int(o["amount"]) - int(o["executed_amount"])
                    for o in lines
                    if int(o["id"]) != int(line["id"])
                    and (o["fund_source_kind"], o["reservation_id"],
                         o["source_allocation_id"], o["source_refund_id"])
                    == (line["fund_source_kind"], line["reservation_id"],
                        line["source_allocation_id"],
                        line["source_refund_id"]))
                validate_instruction_line(db, line, exclude_instruction_id=row_id,
                                          own_source_amount=own_source,
                                          payer_source=instruction["payer_fund_source"])
            if instruction_hash(db, instruction, lines) != instruction["version_hash"]:
                update(db, actor, "expense_payment_instructions", instruction,
                       {"version_hash": instruction_hash(db, instruction, lines)})
                instruction = get(db, "expense_payment_instructions", row_id)
            check_account_balance_for(db, instruction)
            update(db, actor, "expense_payment_instructions", instruction,
                   {"status": "SUBMITTED", "submitted_by": actor.user_id,
                    "submitted_at": datetime.utcnow()})
            audit103(db, actor, "g103.payment_instructions.submit",
                     "expense_payment_instructions", row_id)
            return instruction_view(db, get(db, "expense_payment_instructions", row_id))
        return write(operation)

    @router.post("/payment-instructions/{row_id}/approve")
    def approve_instruction(row_id: int, actor=Depends(executive)):
        def operation(db):
            instruction = get(db, "expense_payment_instructions", row_id, lock=True)
            if instruction["status"] != "SUBMITTED":
                conflict(f"状態 {instruction['status']} では承認できません")
            if int(instruction["submitted_by"] or 0) == actor.user_id:
                invalid("指示の提出者と承認者は同一人物ではいけません")
            lines = db.execute(
                """SELECT * FROM expense_payment_instruction_lines
                   WHERE tenant_id=? AND instruction_id=?""",
                (TENANT_ID, row_id)).fetchall()
            if instruction_hash(db, instruction, lines) != instruction["version_hash"]:
                update(db, actor, "expense_payment_instructions", instruction,
                       {"status": "DRAFT", "submitted_by": None,
                        "submitted_at": None})
                blocked(["承認対象の内容が提出後に変更されています。"
                         "承認は失効し DRAFT に戻しました（再提出・再承認必須）"])
            for line in lines:
                own_source = sum(
                    int(o["amount"]) - int(o["executed_amount"])
                    for o in lines
                    if int(o["id"]) != int(line["id"])
                    and (o["fund_source_kind"], o["reservation_id"],
                         o["source_allocation_id"], o["source_refund_id"])
                    == (line["fund_source_kind"], line["reservation_id"],
                        line["source_allocation_id"],
                        line["source_refund_id"]))
                validate_instruction_line(db, line, exclude_instruction_id=row_id,
                                          own_source_amount=own_source,
                                          payer_source=instruction["payer_fund_source"])
            check_account_balance_for(db, instruction)
            update(db, actor, "expense_payment_instructions", instruction,
                   {"status": "APPROVED", "approved_by": actor.user_id,
                    "approved_at": datetime.utcnow()})
            audit103(db, actor, "g103.payment_instructions.approve",
                     "expense_payment_instructions", row_id,
                     approval_ref=f"hash:{instruction['version_hash'][:16]}")
            return instruction_view(db, get(db, "expense_payment_instructions", row_id))
        return write(operation)

    @router.post("/payment-instructions/{row_id}/reject")
    def reject_instruction(row_id: int, payload: dict, actor=Depends(executive)):
        values = body_of(payload, ("reason",), required=("reason",))
        def operation(db):
            instruction = get(db, "expense_payment_instructions", row_id, lock=True)
            if instruction["status"] != "SUBMITTED":
                conflict(f"状態 {instruction['status']} では差戻しできません")
            update(db, actor, "expense_payment_instructions", instruction,
                   {"status": "REJECTED", "rejected_reason": values["reason"]})
            audit103(db, actor, "g103.payment_instructions.reject",
                     "expense_payment_instructions", row_id, note=values["reason"])
            return instruction_view(db, get(db, "expense_payment_instructions", row_id))
        return write(operation)

    @router.post("/payment-instructions/{row_id}/cancel")
    def cancel_instruction(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("reason",), required=("reason",))
        def operation(db):
            instruction = get(db, "expense_payment_instructions", row_id, lock=True)
            if instruction["status"] in ("EXECUTED", "REJECTED", "CANCELLED"):
                conflict(f"状態 {instruction['status']} では取消できません")
            lines = db.execute(
                """SELECT * FROM expense_payment_instruction_lines
                   WHERE tenant_id=? AND instruction_id=?""",
                (TENANT_ID, row_id)).fetchall()
            if any(l["status"] in ("SUBMITTED_TO_BANK", "UNKNOWN",
                                   "EXECUTED", "PARTIALLY_EXECUTED")
                   for l in lines):
                blocked(["銀行提出後・実行開始後の行は取消できません"])
            for line in lines:
                update(db, actor, "expense_payment_instruction_lines", line,
                       {"status": "CANCELLED"})
            update(db, actor, "expense_payment_instructions", instruction,
                   {"status": "CANCELLED", "cancelled_by": actor.user_id,
                    "cancelled_reason": values["reason"]})
            audit103(db, actor, "g103.payment_instructions.cancel",
                     "expense_payment_instructions", row_id, note=values["reason"])
            return instruction_view(db, get(db, "expense_payment_instructions", row_id))
        return write(operation)

    @router.post("/payment-instructions/{row_id}/lines/{line_id}/submit-to-bank")
    def submit_line_to_bank(row_id: int, line_id: int, actor=Depends(finance)):
        def operation(db):
            if g106_first_month_gate_blocks(db, "payment_submit_to_bank"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for payment_submit_to_bank")
            instruction = get(db, "expense_payment_instructions", row_id, lock=True)
            if instruction["status"] != "APPROVED":
                conflict("承認済みの指示のみ銀行提出できます")
            line = get(db, "expense_payment_instruction_lines", line_id, lock=True)
            if line["status"] != "PENDING":
                conflict(f"行状態 {line['status']} では銀行提出できません")
            validate_instruction_line(db, line, exclude_instruction_id=row_id,
                                      payer_source=instruction["payer_fund_source"])
            check_account_balance_for(db, instruction)
            update(db, actor, "expense_payment_instruction_lines", line,
                   {"status": "SUBMITTED_TO_BANK"})
            audit103(db, actor, "g103.payment_instructions.submit_to_bank",
                     "expense_payment_instruction_lines", line_id)
            return instruction_view(db, get(db, "expense_payment_instructions", row_id))
        return write(operation)

    @router.post("/payment-instructions/{row_id}/lines/{line_id}/execute", status_code=201)
    def execute_instruction_line(row_id: int, line_id: int, payload: dict,
                                 actor=Depends(finance)):
        values = body_of(payload, ("amount", "paid_date", "bank_evidence_ref"),
                         required=("amount", "paid_date",
                                   "bank_evidence_ref"))
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("amount は正の整数で入力してください")
        def operation(db):
            if g106_first_month_gate_blocks(db, "payment_execute"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for payment_execute")
            # M-09 unified lock order: the paid month's period lock
            # precedes every entity lock in this operation.
            lock_periods(db, [_month_of(_check_date(
                values["paid_date"], "paid_date"))])
            instruction = get(db, "expense_payment_instructions", row_id, lock=True)
            line = get(db, "expense_payment_instruction_lines", line_id, lock=True)
            if int(line["instruction_id"]) != row_id:
                invalid("行が対象の指示に属していません")
            if line["bank_evidence_ref"] == values["bank_evidence_ref"] \
                    and line["status"] == "EXECUTED" \
                    and int(line["executed_amount"]) == int(values["amount"]):
                # M-40 idempotency: repeating the SAME bank fact for
                # the SAME completed execution returns the existing
                # cash fact; it never creates a second one, however
                # the cumulative executed amount is presented.
                existing = db.execute(
                    """SELECT * FROM expense_payments WHERE tenant_id=?
                         AND idempotency_key=?""",
                    (TENANT_ID,
                     f"instrpay:{line_id}:{int(line['executed_amount'])}")
                    ).fetchone()
                if existing is not None:
                    liability0 = get(db, "expense_liabilities",
                                     int(line["liability_id"]))
                    return {"payment_id": existing["id"],
                            "ledger_entry_id":
                                existing["fund_ledger_entry_id"],
                            "line_status": "EXECUTED",
                            "idempotent": True,
                            "quantities": expense_quantities103(
                                db, liability0)}
            if instruction["status"] not in ("APPROVED", "PARTIALLY_EXECUTED"):
                blocked(["承認済みの指示のみ実行できます"
                         "（承認前の実行ボタンは存在しません：EX-12）"])
            if line["status"] not in ("PENDING", "SUBMITTED_TO_BANK",
                                      "PARTIALLY_EXECUTED"):
                conflict(f"行状態 {line['status']} では実行できません")
            amount = int(values["amount"])
            remainder = int(line["amount"]) - int(line["executed_amount"])
            if amount > remainder:
                blocked([f"未執行授権残額（{remainder} 円）を超える実行は"
                         "授権経路では拒否します。実際に銀行で支払われた場合は"
                         "異常実績入口で事実登記してください（EX-16）"])
            # M-40: a normal cash execution MUST bind a real bank
            # payment fact (amount / direction / account / date /
            # instruction account / unique fact identity). Approval is
            # authorization only and is never itself evidence.
            bank_fact_for_ref(
                db, values["bank_evidence_ref"], direction="OUT",
                account_id=int(instruction["fund_account_id"]),
                amount=amount,
                on_date=_check_date(values["paid_date"], "paid_date"))
            if bank_evidence_consumed(db, values["bank_evidence_ref"],
                                       exclude_line_id=line_id):
                invalid("同一の銀行資金事実は既に別の現金事実に消費されて"
                        "います（M-40）")
            liability = get(db, "expense_liabilities",
                            int(line["liability_id"]), lock=True)
            item = get(db, "expense_items", int(liability["expense_item_id"]))
            validate_instruction_line(db, {**line, "amount": amount},
                                      payer_source=instruction["payer_fund_source"],
                                      exclude_instruction_id=row_id)
            quantities = expense_quantities103(db, liability)
            if quantities["F_fulfilled"] + amount > quantities["C_confirmed"]:
                invalid("F≤C を満たしません（INV-11：F は expense_payments の"
                        "有効額のみで数えます）")
            paid_date = _check_date(values["paid_date"], "paid_date")
            paid_month = _month_of(paid_date)
            # (period lock for paid_month taken at operation top, M-09)
            group_id = instruction["payment_group_id"] or \
                f"PG-{instruction['instruction_code']}"
            if instruction["payment_group_id"] is None:
                update(db, actor, "expense_payment_instructions", instruction,
                       {"payment_group_id": group_id})
            account = get(db, "fund_accounts", int(instruction["fund_account_id"]))
            category = "COMPANY_FUNDS" if instruction["payer_fund_source"] == "COMPANY_FUNDS" else "OWNER_OTHER"
            entry_id = ledger103(
                db, actor, account_id=account["id"],
                contract_id=int(item["management_contract_id"]),
                category=category, entry_type="EXPENSE_PAYMENT",
                direction="OUT", amount=amount, posting=paid_date,
                source_type="EXPENSE_PAYMENT", source_id=line_id,
                group=group_id, accounting_month=paid_month)
            t_consumed = None
            withdrawal_ref = None
            if line["fund_source_kind"] == "T_QUOTA":
                t_consumed = min(amount, t_row_remainder(db, int(line["source_refund_id"])))
                withdrawal_ref = int(line["source_refund_id"])
            payment_id = insert(db, actor, "expense_payments", dict(
                expense_item_id=item["id"], liability_id=liability["id"],
                paid_date=paid_date, paid_amount=amount,
                payer_fund_source=instruction["payer_fund_source"],
                fund_account_id=account["id"],
                payee_party_id=int(instruction["payee_party_id"]),
                fund_ledger_entry_id=entry_id, entry_kind="ACTUAL",
                payment_group_id=group_id, historical_paid_amount=None,
                opening_receivable_amount=None, refund_kind=None,
                reversal_of_id=None, withdrawal_refund_id=withdrawal_ref,
                t_quota_amount=None, t_consumed_amount=t_consumed,
                accounting_month=paid_month,
                bank_evidence_ref=values["bank_evidence_ref"],
                idempotency_key=f"instrpay:{line_id}:{int(line['executed_amount']) + amount}",
                migration_batch_id=None))
            fulfillment_type = "SETTLEMENT_PAYMENT" if \
                instruction["payer_fund_source"] == "OWNER_DEPOSIT" else "DIRECT_PAYMENT"
            insert(db, actor, "liability_fulfillments", dict(
                liability_id=liability["id"], fulfillment_type=fulfillment_type,
                amount=amount, matched_amount=None, pending_amount=None,
                payment_id=payment_id, source_kind="PAYMENT",
                source_id=payment_id, reversal_of_id=None,
                accounting_month=paid_month,
                idempotency_key=f"fulpay:{payment_id}"))
            if line["fund_source_kind"] == "RESERVATION_Q":
                remainder_q = reservation_q_remainder(db, int(line["reservation_id"]))
                if amount > remainder_q:
                    invalid("保留消費が Q 残額を超えています")
                insert(db, actor, "expense_reservation_movements", dict(
                    reservation_id=int(line["reservation_id"]),
                    movement_type="CONSUME", amount=amount,
                    payment_id=payment_id, release_basis_kind=None,
                    release_basis_id=None, reversal_of_id=None,
                    accounting_month=paid_month,
                    idempotency_key=f"resconsume:{payment_id}"))
            if line["fund_source_kind"] == "WT_PENDING":
                transfer = min(amount, wt_pending_remainder(
                    db, int(line["source_allocation_id"])))
                if transfer > 0:
                    insert(db, actor, "liability_fulfillments", dict(
                        liability_id=liability["id"],
                        fulfillment_type="ADVANCE_RECOVERY", amount=transfer,
                        matched_amount=None, pending_amount=None,
                        payment_id=payment_id, source_kind="ALLOCATION",
                        source_id=int(line["source_allocation_id"]),
                        reversal_of_id=None, accounting_month=paid_month,
                        idempotency_key=f"wttransfer:{payment_id}"))
            new_executed = int(line["executed_amount"]) + amount
            new_status = "EXECUTED" if new_executed == int(line["amount"]) \
                else "PARTIALLY_EXECUTED"
            update(db, actor, "expense_payment_instruction_lines", line,
                   {"executed_amount": new_executed, "status": new_status,
                    "bank_evidence_ref": values.get("bank_evidence_ref"),
                    "executed_at": datetime.utcnow()})
            lines = db.execute(
                """SELECT * FROM expense_payment_instruction_lines
                   WHERE tenant_id=? AND instruction_id=?""",
                (TENANT_ID, row_id)).fetchall()
            if all(l["status"] == "EXECUTED" for l in lines):
                parent_status = "EXECUTED"
            elif any(int(l["executed_amount"]) > 0 for l in lines):
                parent_status = "PARTIALLY_EXECUTED"
            else:
                parent_status = "APPROVED"
            fresh_instruction = get(db, "expense_payment_instructions", row_id)
            update(db, actor, "expense_payment_instructions", fresh_instruction,
                   {"status": parent_status})
            after = expense_quantities103(db, liability)
            audit103(db, actor, "g103.payment_instructions.execute",
                     "expense_payment_instruction_lines", line_id,
                     ref=f"PAYMENT:{payment_id}",
                     note=f"実行後 R/L_target/D/N_new 再計算: D={after['D_advance']} "
                          f"L_target={after['L_target']} N_new={after['N_new']}")
            return {"payment_id": payment_id, "ledger_entry_id": entry_id,
                    "line_status": new_status, "quantities": after}
        return write(operation)

    @router.post("/payment-instructions/{row_id}/lines/{line_id}/bank-result")
    def record_line_bank_result(row_id: int, line_id: int, payload: dict,
                                actor=Depends(finance)):
        values = body_of(payload, ("result", "evidence_ref"),
                         required=("result",))
        if values["result"] not in ("FAILED_CONFIRMED", "UNKNOWN"):
            invalid("result は FAILED_CONFIRMED / UNKNOWN のみです")
        def operation(db):
            line = get(db, "expense_payment_instruction_lines", line_id, lock=True)
            if line["status"] != "SUBMITTED_TO_BANK":
                conflict(f"行状態 {line['status']} では結果を登記できません")
            update(db, actor, "expense_payment_instruction_lines", line,
                   {"status": values["result"],
                    "bank_evidence_ref": values.get("evidence_ref")})
            audit103(db, actor, "g103.payment_instructions.bank_result",
                     "expense_payment_instruction_lines", line_id,
                     note=("FAILED_CONFIRMED は全額解放、UNKNOWN は占有保持・再実行不可"
                           if values["result"] == "UNKNOWN" else "全額解放"))
            return instruction_view(db, get(db, "expense_payment_instructions", row_id))
        return write(operation)

    # ------------------------------------------------------------------
    # Sections 6.2/6.3: abnormal actuals (separate fact entrance) and
    # direct-party payment registration
    # ------------------------------------------------------------------
    @router.post("/payment-executions/abnormal", status_code=201)
    def register_abnormal_execution(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("liability_id", "amount", "paid_date",
                                   "fund_account_id", "payee_party_id",
                                   "evidence_ref"),
                         required=("liability_id", "amount", "paid_date",
                                   "fund_account_id", "payee_party_id",
                                   "evidence_ref"))
        def operation(db):
            # M-09 unified lock order: period lock first.
            lock_periods(db, [_month_of(_check_date(
                values["paid_date"], "paid_date"))])
            liability = get(db, "expense_liabilities",
                            int(values["liability_id"]), lock=True)
            item = get(db, "expense_items", int(liability["expense_item_id"]))
            account = get(db, "fund_accounts", int(values["fund_account_id"]))
            paid_date = _check_date(values["paid_date"], "paid_date")
            paid_month = _month_of(paid_date)
            # (period lock for paid_month taken at operation top, M-09)
            # M-40: the abnormal channel also binds a REAL bank fact;
            # a free-text reference is not a bank fact identity.
            bank_fact_for_ref(
                db, values["evidence_ref"], direction="OUT",
                account_id=int(values["fund_account_id"]),
                amount=int(values["amount"]), on_date=paid_date)
            if bank_evidence_consumed(db, values["evidence_ref"]):
                conflict("同一の銀行資金事実は既に別の現金事実に消費されて"
                         "います（M-40）")
            # M-25: split the abnormal actual into its legal part
            # (within the unfulfilled liability) and the isolated
            # excess; the whole amount is recorded as cash truth, but
            # the two parts are never merged into one F figure.
            _quantities_ab = expense_quantities103(db, liability)
            legal_amount = min(int(values["amount"]),
                               max(0, _quantities_ab["U_unfulfilled"]))
            excess_amount = int(values["amount"]) - legal_amount
            entry_id = ledger103(
                db, actor, account_id=account["id"],
                contract_id=int(item["management_contract_id"]),
                category="COMPANY_FUNDS" if account["account_type"] == "COMPANY_FUNDS" else "OWNER_OTHER",
                entry_type="EXPENSE_PAYMENT_ABNORMAL", direction="OUT",
                amount=int(values["amount"]), posting=paid_date,
                source_type="EXPENSE_PAYMENT_ABNORMAL", source_id=liability["id"],
                group=f"abnormal:{liability['id']}:{values['amount']}",
                reason=values["evidence_ref"], accounting_month=paid_month)
            payment_id = insert(db, actor, "expense_payments", dict(
                expense_item_id=item["id"], liability_id=liability["id"],
                paid_date=paid_date, paid_amount=int(values["amount"]),
                payer_fund_source="COMPANY_FUNDS"
                if account["account_type"] == "COMPANY_FUNDS" else "OWNER_DEPOSIT",
                fund_account_id=account["id"],
                payee_party_id=int(values["payee_party_id"]),
                fund_ledger_entry_id=entry_id, entry_kind="ACTUAL",
                payment_group_id="ABNORMAL",
                historical_paid_amount=None,
                opening_receivable_amount=None, refund_kind=None,
                reversal_of_id=None, withdrawal_refund_id=None,
                t_quota_amount=None, t_consumed_amount=None,
                accounting_month=paid_month,
                bank_evidence_ref=values["evidence_ref"],
                idempotency_key=f"abnormal:{entry_id}",
                migration_batch_id=None))
            audit103(db, actor, "g103.payment_executions.abnormal",
                     "expense_payments", payment_id,
                     ref=f"LEDGER:{entry_id}",
                     note="異常実績：有効 F に算入せず異常資金事実として隔離、"
                          "照合異常キュー（§3.7）で処置"
                          f"（M-25 分離：合法部分 {legal_amount} 円／"
                          f"超額隔離 {excess_amount} 円）")
            return {"payment_id": payment_id, "ledger_entry_id": entry_id,
                    "abnormal": True, "isolated_from_F": True,
                    "legal_amount": legal_amount,
                    "excess_amount": excess_amount,
                    "queue": "OUT_UNMATCHED_RECONCILIATION"}
        return write(operation)

    @router.get("/payment-executions/abnormal", dependencies=[Depends(account_read)])
    def list_abnormal_executions():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM expense_payments WHERE tenant_id=?
                   AND payment_group_id='ABNORMAL' ORDER BY id""",
                (TENANT_ID,)).fetchall()
            return {"items": rows, "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.post("/expenses/direct-payments", status_code=201)
    def register_direct_payment(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("liability_id", "amount", "paid_date",
                                   "payee_party_id", "evidence_ref",
                                   "idempotency_key"),
                         required=("liability_id", "amount", "paid_date",
                                   "payee_party_id", "evidence_ref",
                                   "idempotency_key"))
        def operation(db):
            if g106_first_month_gate_blocks(db, "expense_payment"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for expense_payment")
            # M-09: period lock on the paid month BEFORE entity locks.
            lock_periods(db, [_month_of(_check_date(
                values["paid_date"], "paid_date"))], scope="expense_payment")
            liability = get(db, "expense_liabilities",
                            int(values["liability_id"]), lock=True)
            item = get(db, "expense_items", int(liability["expense_item_id"]))
            quantities = expense_quantities103(db, liability)
            if quantities["F_fulfilled"] + int(values["amount"]) > quantities["C_confirmed"]:
                invalid("F≤C を満たしません（INV-11）")
            # M-40: a direct-party payment creates no bank cash of
            # ours, but its evidence identity is single-use -- the same
            # evidence may not fund a second payment fact.
            if db.execute(
                    """SELECT id FROM expense_payments WHERE tenant_id=?
                         AND bank_evidence_ref=?""",
                    (TENANT_ID, values["evidence_ref"])).fetchone():
                conflict("同一の証拠参照は既に別の直接付款事実に消費されて"
                         "います（M-40）")
            paid_date = _check_date(values["paid_date"], "paid_date")
            payment_id = insert(db, actor, "expense_payments", dict(
                expense_item_id=item["id"], liability_id=liability["id"],
                paid_date=paid_date, paid_amount=int(values["amount"]),
                payer_fund_source="DIRECT_PARTY", fund_account_id=None,
                payee_party_id=int(values["payee_party_id"]),
                fund_ledger_entry_id=None, entry_kind="ACTUAL",
                payment_group_id=None, historical_paid_amount=None,
                opening_receivable_amount=None, refund_kind=None,
                reversal_of_id=None, withdrawal_refund_id=None,
                t_quota_amount=None, t_consumed_amount=None,
                accounting_month=_month_of(paid_date),
                bank_evidence_ref=values["evidence_ref"],
                idempotency_key=values["idempotency_key"],
                migration_batch_id=None))
            insert(db, actor, "liability_fulfillments", dict(
                liability_id=liability["id"], fulfillment_type="DIRECT_PAYMENT",
                amount=int(values["amount"]), matched_amount=None,
                pending_amount=None, payment_id=payment_id,
                source_kind="PAYMENT", source_id=payment_id,
                reversal_of_id=None, accounting_month=_month_of(paid_date),
                idempotency_key=f"fuldirect:{payment_id}"))
            audit103(db, actor, "g103.expenses.direct_payment",
                     "expense_payments", payment_id,
                     note="DIRECT_PARTY：台帳分录なし。U の変動は F からのみ")
            return {"payment_id": payment_id,
                    "quantities": expense_quantities103(db, liability)}
        return write(operation)

    # ------------------------------------------------------------------
    # Section 6.4: vendor refunds (both kinds) and obligation settlement
    # ------------------------------------------------------------------
    @router.post("/expense-refunds", status_code=201)
    def register_expense_refund(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("payment_id", "amount", "refund_kind",
                                   "accounting_month", "bank_txn_id",
                                   "evidence_ref", "idempotency_key"),
                         required=("payment_id", "amount", "idempotency_key"))
        if not values.get("refund_kind"):
            blocked(["refund_kind の判定が必須です（性質未判明のまま登記不可）"])
        if values["refund_kind"] not in ("COST_REDUCTION", "PAYMENT_WITHDRAWAL"):
            invalid("refund_kind が正しくありません")
        if not _is_int(values["amount"]) or values["amount"] <= 0:
            invalid("amount は正の整数で入力してください")
        def operation(db):
            original = get(db, "expense_payments", int(values["payment_id"]),
                           lock=True)
            if original["reversal_of_id"] is not None:
                invalid("冲销行自体への退款は登記できません")
            liability = get(db, "expense_liabilities",
                            int(original["liability_id"]), lock=True)
            item = get(db, "expense_items", int(original["expense_item_id"]),
                       lock=True)
            reversed_total = db.execute(
                """SELECT COALESCE(SUM(paid_amount),0) AS s FROM expense_payments
                   WHERE tenant_id=? AND reversal_of_id=? AND entry_kind='ACTUAL'""",
                (TENANT_ID, original["id"])).fetchone()
            effective = int(original["paid_amount"]) - int(reversed_total["s"])
            if int(values["amount"]) > effective:
                invalid("退款額が原付款の有効額を超えています")
            requested_month = _check_month(values["accounting_month"], "accounting_month") \
                if values.get("accounting_month") else _month_of(_today_jst())
            accounting_month = _next_open_month(db, requested_month)
            lock_periods(db, [accounting_month])
            # M-40: when this endpoint books the refund cash itself
            # (non-DIRECT_PARTY original with a fund account), the
            # refund must bind a real bank IN fact for the original
            # account and amount; the fact identity is single-use.
            if original["payer_fund_source"] != "DIRECT_PARTY" \
                    and original["fund_account_id"]:
                if not values.get("bank_txn_id"):
                    blocked(["費用退款の現金事実には実在する銀行入金証拠"
                             "（bank_txn_id）が必須です（M-40）"])
                bank_fact_for_ref(
                    db, f"banktxn:{int(values['bank_txn_id'])}",
                    direction="IN",
                    account_id=int(original["fund_account_id"]),
                    amount=int(values["amount"]))
                if db.execute(
                        """SELECT id FROM expense_payments
                           WHERE tenant_id=? AND bank_evidence_ref=?""",
                        (TENANT_ID,
                         f"banktxn:{int(values['bank_txn_id'])}")
                        ).fetchone():
                    conflict("同一の銀行資金事実は既に別の現金事実に"
                             "消費されています（M-40）")
            quantities_before = expense_quantities103(db, liability)
            t_quota = None
            if values["refund_kind"] == "PAYMENT_WITHDRAWAL" \
                    and original["payer_fund_source"] == "COMPANY_FUNDS":
                p_after = quantities_before["P_principal"] - int(values["amount"])
                t_quota = min(int(values["amount"]),
                              max(0, quantities_before["R_recovered_advance"] - p_after))
            reversal_id = insert(db, actor, "expense_payments", dict(
                expense_item_id=item["id"], liability_id=liability["id"],
                paid_date=_today_jst(), paid_amount=int(values["amount"]),
                payer_fund_source=original["payer_fund_source"],
                fund_account_id=original["fund_account_id"],
                payee_party_id=original["payee_party_id"],
                fund_ledger_entry_id=None, entry_kind="ACTUAL",
                payment_group_id=original["payment_group_id"],
                historical_paid_amount=None, opening_receivable_amount=None,
                refund_kind=values["refund_kind"],
                reversal_of_id=original["id"], withdrawal_refund_id=None,
                t_quota_amount=t_quota, t_consumed_amount=None,
                accounting_month=accounting_month,
                bank_evidence_ref=(
                    f"banktxn:{int(values['bank_txn_id'])}"
                    if values.get("bank_txn_id")
                    else values.get("evidence_ref")),
                idempotency_key=values["idempotency_key"],
                migration_batch_id=None))
            entry_id = None
            if values.get("bank_txn_id"):
                # FIX-K WS-4 (F-R5-08, ruling K-6 form (i)): the refund
                # books its EXPENSE_REFUND ledger entry in THIS
                # transaction and binds it, exactly like the no-bank-txn
                # branch below. The entry carries the bank fact identity
                # in its reason (banktxn:{id}) -- the form the
                # bank_evidence_consumed claim union reads -- so
                # isolate_txn / convert_txn can never book the same bank
                # fact a second time (section 3.6 single-count rule).
                get(db, "bank_transactions", int(values["bank_txn_id"]))
                if original["payer_fund_source"] != "DIRECT_PARTY" \
                        and original["fund_account_id"]:
                    account = get(db, "fund_accounts",
                                  int(original["fund_account_id"]))
                    entry_id = ledger103(
                        db, actor, account_id=account["id"],
                        contract_id=int(item["management_contract_id"]),
                        category="COMPANY_FUNDS" if account["account_type"] == "COMPANY_FUNDS" else "OWNER_OTHER",
                        entry_type="EXPENSE_REFUND", direction="IN",
                        amount=int(values["amount"]), posting=_today_jst(),
                        source_type="EXPENSE_REFUND", source_id=reversal_id,
                        group=f"refund:{reversal_id}",
                        reason=f"banktxn:{int(values['bank_txn_id'])}",
                        accounting_month=accounting_month)
                    db.execute(
                        """UPDATE expense_payments SET fund_ledger_entry_id=?
                           WHERE tenant_id=? AND id=?""",
                        (entry_id, TENANT_ID, reversal_id))
            elif original["payer_fund_source"] != "DIRECT_PARTY" \
                    and original["fund_account_id"]:
                account = get(db, "fund_accounts", int(original["fund_account_id"]))
                entry_id = ledger103(
                    db, actor, account_id=account["id"],
                    contract_id=int(item["management_contract_id"]),
                    category="COMPANY_FUNDS" if account["account_type"] == "COMPANY_FUNDS" else "OWNER_OTHER",
                    entry_type="EXPENSE_REFUND", direction="IN",
                    amount=int(values["amount"]), posting=_today_jst(),
                    source_type="EXPENSE_REFUND", source_id=reversal_id,
                    group=f"refund:{reversal_id}",
                    reason=values.get("evidence_ref"),
                    accounting_month=accounting_month)
                db.execute(
                    """UPDATE expense_payments SET fund_ledger_entry_id=?
                       WHERE tenant_id=? AND id=?""",
                    (entry_id, TENANT_ID, reversal_id))
            if values["refund_kind"] == "COST_REDUCTION":
                amount = int(values["amount"])
                if amount > int(liability["amount"]):
                    invalid("費用減額が責任額を超えています")
                tax_cut = int(liability["tax_amount"]) * amount // int(liability["amount"]) \
                    if int(liability["amount"]) else 0
                update(db, actor, "expense_liabilities", liability,
                       {"amount": int(liability["amount"]) - amount,
                        "tax_amount": int(liability["tax_amount"]) - tax_cut})
                fresh_item = get(db, "expense_items", item["id"])
                update(db, actor, "expense_items", fresh_item,
                       {"amount": int(fresh_item["amount"]) - amount,
                        "tax_amount": int(fresh_item["tax_amount"]) - tax_cut})
            quantities = adjust_obligations103(
                db, actor, get(db, "expense_liabilities", liability["id"]),
                accounting_month, origin_payment_id=original["id"])
            audit103(db, actor, "g103.expense_refunds.register",
                     "expense_payments", reversal_id,
                     ref=f"ORIGINAL:{original['id']}",
                     note=f"refund_kind={values['refund_kind']} "
                          f"accounting={accounting_month} origin保持")
            return {"refund_payment_id": reversal_id,
                    "ledger_entry_id": entry_id, "t_quota_amount": t_quota,
                    "accounting_month": accounting_month,
                    "quantities": quantities}
        return write(operation)

    @router.post("/advance-obligations/{row_id}/repay", status_code=201)
    def repay_advance_obligation(row_id: int, payload: dict,
                                 actor=Depends(executive)):
        values = body_of(payload, ("amount", "fund_account_id", "initiated_by",
                                   "bank_evidence_ref"),
                         required=("amount", "fund_account_id", "initiated_by",
                                   "bank_evidence_ref"))
        if int(values["initiated_by"]) == actor.user_id:
            invalid("返還義務の発起人と承認者は同一人物ではいけません")
        def operation(db):
            obligation = get(db, "advance_refund_obligations", row_id, lock=True)
            liability = get(db, "expense_liabilities",
                            int(obligation["liability_id"]))
            item = get(db, "expense_items", int(liability["expense_item_id"]))
            open_amount = int(obligation["amount"]) \
                - obligation_settled103(db, obligation) \
                - obligation_approved_occupation103(db, obligation) \
                - obligation_reduction103(db, obligation)
            if int(values["amount"]) > open_amount:
                invalid("未清償の返還義務額を超える返還はできません")
            account = get(db, "fund_accounts", int(values["fund_account_id"]))
            # M-40: advance repayment is a cash fact and binds a real
            # bank OUT fact for the repayment account and amount.
            bank_fact_for_ref(
                db, values["bank_evidence_ref"], direction="OUT",
                account_id=int(values["fund_account_id"]),
                amount=int(values["amount"]))
            if bank_evidence_consumed(db, values["bank_evidence_ref"]):
                invalid("同一の銀行資金事実は既に別の現金事実に消費されて"
                        "います（M-40）")
            today = _today_jst()
            today_month = _month_of(today)
            lock_periods(db, [today_month])
            entry_id = ledger103(
                db, actor, account_id=account["id"],
                contract_id=int(item["management_contract_id"]),
                category="OWNER_OTHER", entry_type="ADVANCE_OBLIGATION_REPAYMENT",
                direction="OUT", amount=int(values["amount"]), posting=today,
                source_type="ADVANCE_REFUND_OBLIGATION", source_id=row_id,
                group=f"advrepay:{row_id}", accounting_month=today_month,
                reason=values["bank_evidence_ref"])
            audit103(db, actor, "g103.advance_obligations.repay",
                     "advance_refund_obligations", row_id,
                     ref=f"FUND_ENTRY:{entry_id}")
            return {"ledger_entry_id": entry_id,
                    "quantities": expense_quantities103(db, liability)}
        return write(operation)

    # ------------------------------------------------------------------
    # Section 6.5: reservations list and grounded release
    # ------------------------------------------------------------------
    @router.get("/expense-reservations", dependencies=[Depends(account_read)])
    def list_reservations(management_contract_id: int = None):
        with connect() as db:
            clause = " AND ei.management_contract_id=?" if management_contract_id else ""
            params = (TENANT_ID, management_contract_id) if management_contract_id else (TENANT_ID,)
            rows = db.execute(
                f"""SELECT r.* FROM expense_reservations r
                    JOIN expense_liabilities li ON li.tenant_id=r.tenant_id
                      AND li.id=r.liability_id
                    JOIN expense_items ei ON ei.tenant_id=li.tenant_id
                      AND ei.id=li.expense_item_id
                    WHERE r.tenant_id=?{clause} ORDER BY r.id""", params).fetchall()
            items = []
            for reservation in rows:
                movements = db.execute(
                    """SELECT * FROM expense_reservation_movements
                       WHERE tenant_id=? AND reservation_id=? ORDER BY id""",
                    (TENANT_ID, reservation["id"])).fetchall()
                items.append({**reservation,
                              "q_remainder": reservation_q_remainder(db, reservation["id"]),
                              "movements": movements})
            return {"items": items, "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.post("/expense-reservations/{row_id}/release")
    def release_reservation(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("amount", "release_basis_kind",
                                   "release_basis_id"),
                         required=("amount", "release_basis_kind",
                                   "release_basis_id"))
        if values["release_basis_kind"] not in (
                "SETTLEMENT_DEDUCTION_REVERSAL", "LIABILITY_ADJUSTMENT"):
            invalid("RELEASE の根拠は二種のみです"
                    "（精算控除冲销／責任調整事実）")
        def operation(db):
            reservation = get(db, "expense_reservations", row_id, lock=True)
            remainder = reservation_q_remainder(db, row_id)
            if int(values["amount"]) > remainder:
                invalid("保留残額を超える RELEASE はできません")
            today_month = _month_of(_today_jst())
            lock_periods(db, [today_month])
            movement_id = insert(db, actor, "expense_reservation_movements", dict(
                reservation_id=row_id, movement_type="RELEASE",
                amount=int(values["amount"]), payment_id=None,
                release_basis_kind=values["release_basis_kind"],
                release_basis_id=int(values["release_basis_id"]),
                reversal_of_id=None, accounting_month=today_month,
                idempotency_key=f"resrelease:{row_id}:{remainder}"))
            if reservation_q_remainder(db, row_id) == 0:
                fresh = get(db, "expense_reservations", row_id)
                update(db, actor, "expense_reservations", fresh,
                       {"status": "RELEASED"})
            audit103(db, actor, "g103.expense_reservations.release",
                     "expense_reservation_movements", movement_id)
            return {"movement_id": movement_id,
                    "q_remainder": reservation_q_remainder(db, row_id)}
        return write(operation)

    # ------------------------------------------------------------------
    # Section 7: settlement execution on the frozen model
    # ------------------------------------------------------------------
    def settlement_content_hash(settlement, lines):
        # M-37: the approval hash binds the FULL frozen source-fact
        # set (inputs, adjustment sources, choices), not only payable
        # and line shapes.
        _snapshot = _json_of(settlement["calculation_snapshot"], {}) or {}
        canonical = {
            "inputs": _snapshot.get("inputs") or {},
            "adjustment_inputs": _snapshot.get("adjustment_inputs") or [],
            "expense_choices": _snapshot.get("expense_choices") or {},
            "fee_choices": _snapshot.get("fee_choices") or {},
            "payable": int(settlement["payable_amount"]),
            "lines": [{"line_type": l["line_type"],
                       "source_type": l["source_type"],
                       "source_id": int(l["source_id"]),
                       "amount": int(l["amount"]),
                       "rule_snapshot": _json_of(l.get("rule_snapshot"),
                                                 None)} for l in lines]}
        return hashlib.sha256(json.dumps(
            canonical, sort_keys=True, default=str).encode()).hexdigest()


    def fee_backing_exclusion103(db, root, backed_charge_ids):
        """FIX-N (F-R5-13 component A): per-charge fee exclusion for
        charges NOT backed by the settlement basis.

        The operative predicate is membership in the settlement basis:
        a charge counts as backed only when an allocation belonging to
        contract_available103's eligible_allocations (for THIS
        settlement month) points at it. Sub-cases of "not backed":
        (i) no allocation exists yet (unreceived -- L-102 type);
        (ii) an allocation exists but is not part of the eligible set
        for this month (attribution deferred / eligible month later --
        L-104 type).

        basis_detail persists charge_ids and SEGMENT-level bases only
        (not per-charge bases), so each charge's base is recomputed
        deterministically from the charge row facts (amount x service
        overlap) with the same apportionment logic as compute_fee_f,
        and verified against the recorded segment base_exact. Returns
        (excluded_fee, detail); excluded_fee is None when the
        recomputation cannot be performed (fail-closed: the caller
        deducts nothing for this root and records the reason)."""
        detail = {"root_id": int(root["id"]), "charges": []}
        basis = _json_of(root["basis_detail"], None)
        if not isinstance(basis, dict):
            detail["fail_closed"] = "NO_BASIS_DETAIL"
            return None, detail
        if basis.get("minimum_applied"):
            detail["fail_closed"] = "MINIMUM_APPLIED"
            return None, detail
        segments = basis.get("segments") or []
        groups = basis.get("groups") or []
        if not segments or not groups:
            detail["fail_closed"] = "NO_SEGMENTS_OR_GROUPS"
            return None, detail
        month_raw = root["period_month"]
        month = _check_month(month_raw, "period_month")             if isinstance(month_raw, str) else month_raw.replace(day=1)
        month_end = _month_end103(month)
        charges = {int(c["id"]): c for c in db.execute(
            """SELECT c.* FROM rent_charges c WHERE c.tenant_id=?
                 AND c.management_contract_id=? AND c.service_month=?""",
            (TENANT_ID, int(root["management_contract_id"]),
             month)).fetchall()}
        alloc_net = {}
        for alloc in db.execute(
                """SELECT a.* FROM payment_allocations a
                   JOIN rent_charges c ON c.tenant_id=a.tenant_id
                     AND c.id=a.charge_id
                   WHERE a.tenant_id=? AND c.management_contract_id=?
                     AND c.service_month=?""",
                (TENANT_ID, int(root["management_contract_id"]),
                 month)).fetchall():
            signed = int(alloc["amount"])                 if alloc["reversal_of_id"] is None                 else -abs(int(alloc["amount"]))
            alloc_net[int(alloc["charge_id"])] =                 alloc_net.get(int(alloc["charge_id"]), 0) + signed

        def _round_by_rule(frac, rule):
            n, d = frac.numerator, frac.denominator
            if rule == "CEIL":
                return -((-n) // d)
            if rule == "ROUND":
                if n >= 0:
                    return (2 * n + d) // (2 * d)
                return -((2 * (-n) + d) // (2 * d))
            return n // d

        group_by_key = {}
        for g in groups:
            group_by_key[(g["basis_type"], str(g["rate"]),
                          int(g["fee_plan_version"]))] = g
        unbacked_base, backed_base = {}, {}
        per_charge = {}
        for seg in segments:
            key = (seg["basis_type"], str(seg["rate"]),
                   int(seg["fee_plan_version"]))
            if key not in group_by_key:
                detail["fail_closed"] = "GROUP_NOT_FOUND"
                return None, detail
            seg_from = date.fromisoformat(seg["from"])
            seg_to = date.fromisoformat(seg["to"])
            seg_total = _Fraction(0)
            for cid_raw in seg["charge_ids"]:
                cid = int(cid_raw)
                charge = charges.get(cid)
                if charge is None:
                    detail["fail_closed"] = "CHARGE_MISSING"
                    return None, detail
                svc_from = charge["service_from"] or month
                svc_to = charge["service_to"] or month_end
                if svc_to < month or svc_from > month_end:
                    svc_from, svc_to = month, month_end
                svc_days = (svc_to - svc_from).days + 1
                if svc_days <= 0:
                    contribution = _Fraction(0)
                else:
                    ov_from = max(svc_from, seg_from)
                    ov_to = min(svc_to + _timedelta(days=1), seg_to)
                    ov_days = (ov_to - ov_from).days
                    if ov_days <= 0:
                        contribution = _Fraction(0)
                    elif seg["basis_type"] == "CONTRACT_RENT":
                        contribution = _Fraction(
                            int(charge["amount"]) * ov_days, svc_days)
                    else:
                        contribution = _Fraction(
                            alloc_net.get(cid, 0) * ov_days, svc_days)
                seg_total += contribution
                backed = cid in backed_charge_ids
                target = backed_base if backed else unbacked_base
                target[key] = target.get(key, _Fraction(0)) + contribution
                entry = per_charge.setdefault(cid, {
                    "charge_id": cid, "backed": backed,
                    "base": _Fraction(0)})
                entry["base"] += contribution
            if seg_total != _Fraction(seg["base_exact"]):
                detail["fail_closed"] = "SEGMENT_BASE_MISMATCH"
                detail["segment_base_recorded"] = seg["base_exact"]
                detail["segment_base_recomputed"] =                     f"{seg_total.numerator}/{seg_total.denominator}"
                return None, detail
        excluded = backed_fee = 0
        for key, g in group_by_key.items():
            rate = _Fraction(g["rate"])
            excluded += _round_by_rule(
                unbacked_base.get(key, _Fraction(0)) * rate,
                g["rounding_rule"])
            backed_fee += _round_by_rule(
                backed_base.get(key, _Fraction(0)) * rate,
                g["rounding_rule"])
        detail["charges"] = [
            {"charge_id": e["charge_id"], "backed": e["backed"],
             "base_exact": f"{e['base'].numerator}/{e['base'].denominator}"}
            for e in (per_charge[c] for c in sorted(per_charge))]
        detail["excluded_fee"] = excluded
        detail["backed_fee_derived"] = backed_fee
        detail["rounded_fee_recorded"] = basis.get("rounded_fee")
        return excluded, detail

    def compute_settlement103(db, contract_id, month, *,
                              adjustment_inputs=(), expense_choices=None,
                              fee_choices=None, exclude_settlement_id=None):
        """Frozen-model settlement computation. Returns a dict with the
        draft lines, totals and the calculation snapshot (input fact id
        sets + cutoff). Gate anomalies are reported, not hidden."""
        avail = contract_available103(db, contract_id, month)
        lines = []
        if avail["opening_available"]:
            lines.append(dict(line_type="OPENING", source_type="available_snapshot",
                              source_id=contract_id,
                              description="期初 available（期間開始時点スナップショット）",
                              amount=avail["opening_available"], tax_amount=0,
                              source_month=month, rule_snapshot=None))
        for alloc in avail["eligible_allocations"]:
            if alloc["eligible_month"] == month:
                lines.append(dict(line_type="INCOME", source_type="payment_allocation",
                                  source_id=alloc["allocation_id"],
                                  description="本期収納（帰属・消込済の精算資格額）",
                                  amount=alloc["remaining"], tax_amount=0,
                                  source_month=month, rule_snapshot=None))
            else:
                for line in lines:
                    if line["line_type"] == "OPENING":
                        line.setdefault("rule_snapshot", None)
                lines.append(dict(line_type="INCOME", source_type="payment_allocation",
                                  source_id=alloc["allocation_id"],
                                  description="期初 available 内訳（前期帰属・消込済）",
                                  amount=alloc["remaining"], tax_amount=0,
                                  source_month=alloc["eligible_month"],
                                  rule_snapshot={"opening_component": True}))
        fee_total = 0
        fee_candidates = []
        roots = db.execute(
            """SELECT * FROM management_fee_accruals WHERE tenant_id=?
               AND management_contract_id=? AND accrual_kind='ORIGINAL'
               AND period_month<=? ORDER BY id""",
            (TENANT_ID, contract_id, month)).fetchall()
        fee_choices = fee_choices or {}
        # FIX-N (F-R5-13 component A): a charge counts as backed only
        # when an allocation of THIS settlement's eligible basis
        # (contract_available103 eligible_allocations) points at it.
        # Backing is judged against the settlement basis as a whole:
        # a charge is backed when an allocation group (payment x
        # charge, net of reversals) exists whose eligible month --
        # max(received month, service month), the FIX-K WS-2 business
        # attribution -- is not later than the settlement month.
        # Remaining/consumption is NOT part of the predicate: an
        # allocation already captured by an earlier settlement still
        # backs its charge (its fee portion was deductible then, and
        # the still-undeducted remainder of the root must not be
        # excluded a second time). This mirrors the eligibility half
        # of contract_available103 exactly.
        backed_charge_ids = set()
        for _grp in db.execute(
                """SELECT a.charge_id,
                       COALESCE(SUM(CASE WHEN a.reversal_of_id IS NULL
                           THEN a.amount ELSE -ABS(a.amount)
                           END), 0) AS net,
                       (SELECT p.received_date FROM payment_allocations a2
                          JOIN payments p ON p.tenant_id=a2.tenant_id
                            AND p.id=a2.payment_id
                         WHERE a2.tenant_id=a.tenant_id
                           AND a2.id=MIN(a.id)) AS received_date
                   FROM payment_allocations a
                   JOIN rent_charges c ON c.tenant_id=a.tenant_id
                     AND c.id=a.charge_id
                   WHERE a.tenant_id=? AND c.management_contract_id=?
                   GROUP BY a.payment_id, a.charge_id""",
                (TENANT_ID, contract_id)).fetchall():
            if int(_grp["net"]) <= 0:
                continue
            _charge = get(db, "rent_charges", int(_grp["charge_id"]))
            if _charge["status"] == "CANCELLED":
                continue
            _snap = _json_of(_charge["beneficiary_snapshot"], {}) or {}
            if _snap.get("beneficiary_type") != "OWNER":
                continue
            if not _snap.get("settlement_eligible", True):
                continue
            _eligible_month = max(_month_of(_grp["received_date"]),
                                  _charge["service_month"])
            if _eligible_month <= month:
                backed_charge_ids.add(int(_grp["charge_id"]))
        fee_backing_details = []
        for root in roots:
            family = fee_family(db, root)
            if family["B"] > 0:
                # The deductible is B minus the fee attributable to
                # unbacked charges (identically: backed-charge fee
                # derivation minus R already EFFECTIVE-deducted, in
                # the plain no-correction/no-W/no-L case). Unbacked
                # portions create no deduction line and stay in the
                # root (carry-over); the cap applies AFTER the
                # exclusion, in the original min() order, and never
                # resurrects an excluded portion. Fail-closed
                # (exclusion not recomputable): deduct nothing.
                excluded, bdetail = fee_backing_exclusion103(
                    db, root, backed_charge_ids)
                bdetail["B"] = family["B"]
                if excluded is None:
                    deductible = 0
                else:
                    deductible = max(0, family["B"] - excluded)
                bdetail["deductible_before_cap"] = deductible
                fee_backing_details.append(bdetail)
                cap = fee_choices.get(str(root["id"])) or fee_choices.get(root["id"])
                amount = min(deductible, int(cap)) if cap is not None else deductible
                if amount <= 0:
                    continue
                fee_candidates.append({"root_id": int(root["id"]),
                                       "amount": amount})
                fee_total += amount
                lines.append(dict(line_type="MANAGEMENT_FEE",
                                  source_type="management_fee_accrual",
                                  source_id=int(root["id"]),
                                  description="管理費控除候補（債権族 B の範囲内）",
                                  amount=amount, tax_amount=0,
                                  source_month=root["period_month"],
                                  rule_snapshot=None))
        expense_total = 0
        expense_lines = []
        liabilities = db.execute(
            """SELECT li.* FROM expense_liabilities li
               JOIN expense_items ei ON ei.tenant_id=li.tenant_id
                 AND ei.id=li.expense_item_id
               WHERE li.tenant_id=? AND ei.management_contract_id=?
                 AND ei.status='CONFIRMED' AND ei.confirmed_at IS NOT NULL
               ORDER BY li.id""",
            (TENANT_ID, contract_id)).fetchall()
        choices = expense_choices or {}
        for liability in liabilities:
            quantities = expense_quantities103(db, liability)
            if quantities["NOT_CONSUMABLE"]:
                # M-25/M-26: anomalous quantity sets are never consumed
                # by a settlement draft.
                continue
            choice = choices.get(str(liability["id"])) or choices.get(liability["id"])
            if choice:
                kind = choice.get("kind") or choice.get("classification")
                amount = int(choice["amount"])
            elif quantities["D_advance"] > 0:
                kind, amount = "ADVANCE_RECOVERY", quantities["D_advance"]
            elif quantities["N_new"] > 0:
                kind, amount = "EXPENSE_RESERVATION", quantities["N_new"]
            else:
                continue
            if amount <= 0:
                continue
            if kind not in ("ADVANCE_RECOVERY", "EXPENSE_RESERVATION"):
                # M-37: expense classification is a closed enum.
                invalid("費用 classification は ADVANCE_RECOVERY / "
                        "EXPENSE_RESERVATION のみです（M-37）")
            if kind == "ADVANCE_RECOVERY" and amount > quantities["D_advance"]:
                invalid("ADVANCE_RECOVERY は D を上限とします")
            if kind == "EXPENSE_RESERVATION" and amount > quantities["N_new"]:
                invalid("EXPENSE_RESERVATION は N_new を上限とします")
            expense_total += amount
            line = dict(line_type="EXPENSE",
                        source_type="liability_fulfillment_candidate",
                        source_id=int(liability["id"]),
                        description=f"費用控除候補（{kind}）",
                        amount=amount, tax_amount=0, source_month=month,
                        rule_snapshot={"classification": kind,
                                       "system_classification": True})
            lines.append(line)
            expense_lines.append(line)
        adjustment_total = 0
        adjustment_lines = []
        credit_ids, obligation_ids = [], []
        adjustment_cumulative = {}
        for adj in adjustment_inputs:
            source_kind = adj["source_kind"]
            source_id = int(adj["source_id"])
            amount = int(adj["amount"])
            # M-37: repeated references to one source consume it
            # CUMULATIVELY at draft time, not once per adjustment line.
            key = (source_kind, source_id)
            adjustment_cumulative[key] = \
                adjustment_cumulative.get(key, 0) + amount
            cumulative = adjustment_cumulative[key]
            if source_kind == "MANAGEMENT_FEE_CREDIT":
                credit = get(db, "management_fee_credits", source_id, lock=True)
                # M-37: the source must belong to THIS settlement's
                # contract (via its root accrual).
                credit_root = get(db, "management_fee_accruals",
                                  int(credit["root_accrual_id"]))
                if int(credit_root["management_contract_id"]) != contract_id:
                    invalid("管理費 credit の来源が対象精算契约に属して"
                            "いません（M-37）")
                view = credit_view(db, credit)
                if cumulative > view["open_amount"]:
                    invalid("credits の未清償額を超える抵扣はできません")
                credit_ids.append(source_id)
            elif source_kind == "ADVANCE_REFUND_OBLIGATION":
                obligation = get(db, "advance_refund_obligations", source_id)
                # M-37: the obligation must belong to THIS settlement's
                # contract (via its liability's expense item).
                obligation_liability = get(
                    db, "expense_liabilities",
                    int(obligation["liability_id"]))
                obligation_item = get(
                    db, "expense_items",
                    int(obligation_liability["expense_item_id"]))
                if int(obligation_item["management_contract_id"]) \
                        != contract_id:
                    invalid("返還義務の来源が対象精算契约に属していません"
                            "（M-37）")
                open_amount = int(obligation["amount"]) \
                    - obligation_settled103(
                        db, obligation,
                        exclude_settlement_id=exclude_settlement_id) \
                    - obligation_reduction103(db, obligation)
                if cumulative > open_amount:
                    invalid("返還義務の未清償額を超える抵扣はできません")
                obligation_ids.append(source_id)
            elif source_kind != "PRIOR_CORRECTION":
                invalid("ADJUSTMENT の source_kind が正しくありません")
            adjustment_total += amount
            line = dict(line_type="ADJUSTMENT", source_type=source_kind,
                        source_id=source_id,
                        description=f"調整（{source_kind}）",
                        amount=amount, tax_amount=0, source_month=month,
                        rule_snapshot={"source_amount": amount})
            lines.append(line)
            adjustment_lines.append(line)
        raw = avail["opening_available"] + avail["collected"] \
            - fee_total - expense_total + adjustment_total
        payable = min(max(raw, 0), max(avail["available"], 0))
        snapshot = {
            "inputs": {
                "allocation_ids": avail["eligible_allocation_ids"],
                "accrual_root_ids": [c["root_id"] for c in fee_candidates],
                "liability_ids": [int(l["id"]) for l in liabilities],
                "credit_ids": credit_ids, "obligation_ids": obligation_ids},
            "cutoff": datetime.utcnow().isoformat() + "Z",
            "components": {
                "opening_available": avail["opening_available"],
                "collected": avail["collected"],
                "management_fee": fee_total, "expenses": expense_total,
                "adjustments": adjustment_total,
                "eligible_balance": avail["eligible_balance"],
                "expense_holds": avail["expense_holds"],
                "remittance_holds": avail["remittance_holds"],
                "available_end": avail["available"], "raw_payable": raw},
            "fee_backing": fee_backing_details,
            "gate": {"unverifiable_freeze": avail["unverifiable_freeze"]},
            "expense_choices": {str(k): v for k, v in choices.items()},
            "fee_choices": {str(k): v for k, v in fee_choices.items()},
            "adjustment_inputs": [
                {"source_kind": a["source_kind"], "source_id": int(a["source_id"]),
                 "amount": int(a["amount"])} for a in adjustment_inputs]}
        totals = dict(opening_available_balance=avail["opening_available"],
                      collected_income=avail["collected"],
                      management_fee=fee_total, approved_expenses=expense_total,
                      adjustment_amount=adjustment_total, payable_amount=payable,
                      closing_available_balance=payable,
                      outstanding_expense_balance=max(0, -raw) if raw < 0 else 0)
        return {"lines": lines, "totals": totals, "snapshot": snapshot,
                "available": avail}

    def settlement_lines_of(db, settlement_id):
        return db.execute(
            """SELECT * FROM settlement_lines WHERE tenant_id=?
               AND settlement_id=? ORDER BY id""",
            (TENANT_ID, settlement_id)).fetchall()

    def check_allocation_exclusivity(db, contract_id, allocation_ids,
                                     exclude_settlement_id=None):
        """One-time attribution facts (allocations actually consumed)
        belong to exactly one settlement; the charge itself is not
        exclusive (frozen 7.1 R3-05)."""
        for other in db.execute(
                """SELECT * FROM owner_settlements WHERE tenant_id=?
                   AND management_contract_id=? AND status IN
                   ('SUBMITTED','APPROVED','FINALIZED')""",
                (TENANT_ID, contract_id)).fetchall():
            if exclude_settlement_id and int(other["id"]) == exclude_settlement_id:
                continue
            other_snapshot = _json_of(other["calculation_snapshot"], {}) or {}
            other_ids = set((other_snapshot.get("inputs") or {}).get("allocation_ids") or [])
            overlap = other_ids & set(allocation_ids)
            if overlap:
                conflict(f"消込事実 {sorted(overlap)} は精算 {other['id']} に"
                         "取込済みです（一回性帰属事実の排他）")

    def persist_settlement_draft(db, actor, contract, month, kind, computed,
                                 *, existing=None, extra_columns=None):
        totals = computed["totals"]
        if existing is not None:
            settlement_id = int(existing["id"])
            # FIX-L WS-B (F-R5-10): child rows first -- CANDIDATE
            # deductions reference settlement_lines via FK, so deleting
            # the lines first violates FK 1451. Predicate stays limited
            # to CANDIDATE rows of THIS settlement only.
            db.execute(
                """DELETE FROM management_fee_deductions WHERE tenant_id=?
                   AND settlement_id=? AND effective_status='CANDIDATE'""",
                (TENANT_ID, settlement_id))
            db.execute(
                """DELETE FROM settlement_lines WHERE tenant_id=?
                   AND settlement_id=?""", (TENANT_ID, settlement_id))
            fresh = get(db, "owner_settlements", settlement_id)
            update(db, actor, "owner_settlements", fresh, {
                **totals,
                "calculation_snapshot": json.dumps(computed["snapshot"],
                                                   ensure_ascii=False)})
        else:
            values = dict(
                settlement_code=(f"STG-{contract['id']}-{month.strftime('%Y%m')}-{kind}"
                                 + (f"-S{extra_columns['supplementary_seq']}"
                                    if extra_columns and extra_columns.get("supplementary_seq")
                                    else "")),
                management_contract_id=int(contract["id"]),
                settlement_month=month, cutoff_date=_month_end103(month),
                **totals,
                calculation_snapshot=json.dumps(computed["snapshot"],
                                                ensure_ascii=False),
                status="DRAFT", submitted_by=None, approved_by=None,
                approved_at=None, settlement_kind=kind,
                branch_id_snapshot=contract.get("branch_id"),
                branch_terms_version_id=None, migration_batch_id=None)
            if extra_columns:
                values.update(extra_columns)
            settlement_id = insert(db, actor, "owner_settlements", values)
        for line in computed["lines"]:
            line_id = insert(db, actor, "settlement_lines", dict(
                settlement_id=settlement_id, line_type=line["line_type"],
                unit_id=None, source_type=line["source_type"],
                source_id=line["source_id"], description=line["description"],
                amount=line["amount"], tax_amount=line["tax_amount"],
                source_month=line["source_month"],
                rule_snapshot=json.dumps(line["rule_snapshot"], ensure_ascii=False)
                if line["rule_snapshot"] is not None else None,
                adjustment_of_id=None))
            if line["line_type"] == "MANAGEMENT_FEE":
                insert(db, actor, "management_fee_deductions", dict(
                    root_accrual_id=line["source_id"],
                    settlement_id=settlement_id, settlement_line_id=line_id,
                    amount=line["amount"], reversal_of_id=None,
                    idempotency_key=f"ded:{settlement_id}:{line['source_id']}",
                    effective_status="CANDIDATE"))
        return get(db, "owner_settlements", settlement_id)

    def settlement_view(db, settlement):
        lines = settlement_lines_of(db, settlement["id"])
        snapshot = _json_of(settlement["calculation_snapshot"], {}) or {}
        roots = (snapshot.get("inputs") or {}).get("accrual_root_ids") or []
        candidates = []
        for root_id in roots:
            root = db.execute(
                "SELECT * FROM management_fee_accruals WHERE tenant_id=? AND id=?",
                (TENANT_ID, root_id)).fetchone()
            if root:
                family = fee_family(db, root)
                candidates.append({"root_accrual_id": root_id,
                                   "B": family["B"], "A": family["A"]})
        return {**settlement, "lines": lines,
                "calculation_snapshot": snapshot,
                "fee_deduction_candidates": candidates,
                "remittance_obligation_pending": bool(
                    snapshot.get("remittance_obligation_pending")),
                "content_hash": settlement_content_hash(settlement, lines)}

    @router.post("/settlements/generate", status_code=201)
    def generate_settlement103(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("management_contract_id", "period_month",
                                   "adjustments", "expense_choices",
                                   "fee_choices"),
                         required=("management_contract_id", "period_month"))
        month = _check_month(values["period_month"], "period_month")
        def operation(db):
            # Road 3b: entity eligibility of the referenced contract is
            # a pre-check (plain read, no lock taken -- the period-lock
            # then entity-lock order below is unchanged): a revoked
            # contract is not a valid reference at all, so it is refused
            # before the first-month gate is evaluated.
            _pre = db.execute(
                """SELECT * FROM management_contracts
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, int(values["management_contract_id"]))).fetchone()
            if _pre is not None:
                assert_not_revoked103(db, "management_contracts", _pre["id"])
                for _rp in ("owner_party_id", "principal_party_id",
                            "payee_party_id"):
                    if _pre.get(_rp):
                        assert_not_revoked103(db, "parties", _pre[_rp])
            if g106_first_month_gate_blocks(db, "first_settlement_generate"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for first_settlement_generate")
            lock_periods(db, [month])
            contract = get(db, "management_contracts",
                           int(values["management_contract_id"]), lock=True)
            existing = db.execute(
                """SELECT * FROM owner_settlements WHERE tenant_id=?
                   AND management_contract_id=? AND settlement_month=?
                   AND settlement_kind IN ('REGULAR','FINAL')
                   AND status NOT IN ('CANCELLED') ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, contract["id"], month)).fetchone()
            if existing is not None and existing["status"] != "DRAFT":
                conflict("提出済みの精算は再生成できません（差戻し後のみ）")
            kind = "REGULAR"
            if contract.get("end_date") and _month_of(contract["end_date"]) == month:
                kind = "FINAL"
            if existing is not None:
                kind = existing["settlement_kind"]
            computed = compute_settlement103(
                db, int(contract["id"]), month,
                adjustment_inputs=values.get("adjustments") or (),
                expense_choices=values.get("expense_choices"),
                fee_choices=values.get("fee_choices"))
            check_allocation_exclusivity(
                db, int(contract["id"]),
                computed["snapshot"]["inputs"]["allocation_ids"],
                exclude_settlement_id=existing["id"] if existing else None)
            settlement = persist_settlement_draft(
                db, actor, contract, month, kind, computed, existing=existing)
            audit103(db, actor, "g103.settlements.generate",
                     "owner_settlements", settlement["id"],
                     note="診断ドラフトはゲート異常時も生成可（計算不能表示）"
                     if computed["snapshot"]["gate"]["unverifiable_freeze"] else None)
            return settlement_view(db, settlement)
        return write(operation)

    @router.get("/settlements/{row_id}", dependencies=[Depends(account_read)])
    def get_settlement103(row_id: int):
        with connect() as db:
            return settlement_view(db, get(db, "owner_settlements", row_id))

    @router.get("/settlements", dependencies=[Depends(account_read)])
    def list_settlements103(management_contract_id: int = None):
        with connect() as db:
            clause = " AND management_contract_id=?" if management_contract_id else ""
            params = (TENANT_ID, management_contract_id) if management_contract_id else (TENANT_ID,)
            rows = db.execute(
                f"""SELECT * FROM owner_settlements WHERE tenant_id=?{clause}
                    ORDER BY id""", params).fetchall()
            return {"items": [settlement_view(db, row) for row in rows],
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.get("/settlements-obligations-pending", dependencies=[Depends(account_read)])
    def list_obligation_pending():
        """Batch-4 handoff surface (section 7.2 write set item 4): the
        remittance-obligation generator itself lands in batch 4, so
        FINALIZED settlements whose obligation is not yet generated are
        listed explicitly instead of blocking finalization."""
        with connect() as db:
            rows = db.execute(
                """SELECT s.* FROM owner_settlements s WHERE s.tenant_id=?
                   AND s.status='FINALIZED'
                   AND NOT EXISTS (SELECT 1 FROM remittance_obligations o
                                   WHERE o.tenant_id=s.tenant_id
                                     AND o.settlement_id=s.id)
                   ORDER BY s.id""", (TENANT_ID,)).fetchall()
            return {"items": rows,
                    "note": "診断用一覧（B5 以降）：送金義務は FINALIZED "
                            "と同一事務で生成され、生成条件が不足する確定は"
                            "回滚されるため、本変更以降に確定した精算は"
                            "ここに残りません。残っているのは B5 以前の"
                            "暫定口径で確定した精算のみで、条件を整えて "
                            "POST /settlements/{id}/generate-obligation で"
                            "解消できます",
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.post("/settlements/{row_id}/submit")
    def submit_settlement103(row_id: int, actor=Depends(finance)):
        def operation(db):
            # M-09: period lock on the settlement's accounting month
            # BEFORE the settlement entity lock (settlement progression
            # is a section 1.1 period write).
            peek = get(db, "owner_settlements", row_id)
            lock_periods(db, [peek["accounting_month"]
                              or peek["settlement_month"]],
                         scope="settlement")
            settlement = get(db, "owner_settlements", row_id, lock=True)
            if settlement["status"] != "DRAFT":
                conflict(f"状態 {settlement['status']} では提出できません")
            settlement_guard_gate_or_409(db, row_id)
            snapshot = _json_of(settlement["calculation_snapshot"], {}) or {}
            if snapshot.get("gate", {}).get("unverifiable_freeze"):
                blocked(["UNVERIFIABLE のため正式計算・提出はできません"
                         "（証拠の補完で凍結解除）"])
            lines = settlement_lines_of(db, row_id)
            snapshot["submitted_hash"] = settlement_content_hash(settlement, lines)
            update(db, actor, "owner_settlements", settlement,
                   {"status": "SUBMITTED", "submitted_by": actor.user_id,
                    "calculation_snapshot": json.dumps(snapshot, ensure_ascii=False)})
            audit103(db, actor, "g103.settlements.submit",
                     "owner_settlements", row_id)
            return settlement_view(db, get(db, "owner_settlements", row_id))
        return write(operation)

    @router.post("/settlements/{row_id}/approve")
    def approve_settlement103(row_id: int, actor=Depends(require_roles("executive", "manager"))):
        def operation(db):
            # M-09: period lock before the settlement entity lock.
            peek = get(db, "owner_settlements", row_id)
            lock_periods(db, [peek["accounting_month"]
                              or peek["settlement_month"]],
                         scope="settlement")
            settlement = get(db, "owner_settlements", row_id, lock=True)
            if settlement["status"] != "SUBMITTED":
                conflict(f"状態 {settlement['status']} では承認できません")
            settlement_guard_gate_or_409(db, row_id)
            if int(settlement["submitted_by"] or 0) == actor.user_id:
                invalid("精算の提出者と承認者は同一人物ではいけません")
            snapshot = _json_of(settlement["calculation_snapshot"], {}) or {}
            lines = settlement_lines_of(db, row_id)
            current_hash = settlement_content_hash(settlement, lines)
            if snapshot.get("submitted_hash") != current_hash:
                blocked(["提出後に精算内容が変化しています。再提出してください"])
            snapshot["approved_hash"] = current_hash
            update(db, actor, "owner_settlements", settlement,
                   {"status": "APPROVED", "approved_by": actor.user_id,
                    "approved_at": datetime.utcnow(),
                    "calculation_snapshot": json.dumps(snapshot, ensure_ascii=False)})
            audit103(db, actor, "g103.settlements.approve",
                     "owner_settlements", row_id,
                     approval_ref=f"hash:{current_hash[:16]}")
            return settlement_view(db, get(db, "owner_settlements", row_id))
        return write(operation)

    def cutover_state(db, domain):
        row = db.execute(
            """SELECT value_json FROM system_configs WHERE config_key=?""",
            (f"cutover_state:{domain}",)).fetchone()
        if row is None:
            return "NOT_STARTED"
        value = _json_of(row["value_json"])
        return value if isinstance(value, str) else "NOT_STARTED"

    # RW-12 (M-10-R1): the pending-verification set recorded when a
    # fee/expense domain is activated ahead of settlement generation.
    # Persisted per domain as {month: [contract_id, ...]} so the
    # settlement and remittance stages can enforce it later instead
    # of silently skipping those contracts.
    def cutover_pending_map(db, domain):
        row = db.execute(
            """SELECT value_json FROM system_configs WHERE config_key=?""",
            (f"cutover_pending:{domain}",)).fetchone()
        if row is None:
            return {}
        value = _json_of(row["value_json"])
        return value if isinstance(value, dict) else {}

    def cutover_pending_ids(db, domain, month):
        entries = cutover_pending_map(db, domain).get(str(month)[:10]) or []
        return {int(v) for v in entries if _is_int(v)}

    def record_cutover_pending(db, domain, month, contract_ids):
        if not contract_ids:
            return
        mapping = cutover_pending_map(db, domain)
        key = str(month)[:10]
        mapping[key] = sorted(set(mapping.get(key) or [])
                              | {int(v) for v in contract_ids})
        db.execute(
            """INSERT INTO system_configs (config_key, value_json, updated_at)
               VALUES (?, ?, UTC_TIMESTAMP())
               ON DUPLICATE KEY UPDATE value_json=VALUES(value_json)""",
            (f"cutover_pending:{domain}", json.dumps(mapping)))

    def clear_cutover_pending(db, domain, month, contract_id):
        mapping = cutover_pending_map(db, domain)
        key = str(month)[:10]
        current = mapping.get(key) or []
        kept = [v for v in current if int(v) != int(contract_id)]
        if len(kept) == len(current):
            return False
        if kept:
            mapping[key] = kept
        else:
            mapping.pop(key, None)
        db.execute(
            """INSERT INTO system_configs (config_key, value_json, updated_at)
               VALUES (?, ?, UTC_TIMESTAMP())
               ON DUPLICATE KEY UPDATE value_json=VALUES(value_json)""",
            (f"cutover_pending:{domain}", json.dumps(mapping)))
        return True

    @router.post("/settlements/{row_id}/finalize")
    def finalize_settlement103(row_id: int, actor=Depends(finance)):
        def operation(db):
            if g106_first_month_gate_blocks(db, "settlement_finalize"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for settlement_finalize")

            # RW-7 (M-09-R2): unified lock order -- preview read, then
            # the period lock, THEN the settlement / contract entity
            # locks (the RW-1 pattern this entrance had missed).
            _peek = get(db, "owner_settlements", row_id)
            lock_periods(db, [_peek.get("accounting_month")
                              or _peek["settlement_month"]])
            settlement = get(db, "owner_settlements", row_id, lock=True)
            if settlement["status"] != "APPROVED":
                conflict(f"状態 {settlement['status']} では確定できません")
            settlement_guard_gate_or_409(db, row_id)
            contract = get(db, "management_contracts",
                           int(settlement["management_contract_id"]), lock=True)
            month = settlement["settlement_month"]
            missing_domains = [d for d in ("management_fee", "expenses")
                               if cutover_state(db, d) != "ACTIVATED"]
            if missing_domains:
                blocked([f"切替領域 {d} が ACTIVATED ではありません"
                         "（精算確定は management_fee＋expenses 双方の"
                         "ACTIVATED が必要：互換矩陣）" for d in missing_domains])
            # RW-12 (M-10-R1): was this contract recorded as pending
            # verification when a domain was activated ahead of its
            # settlement? Its discharge below then applies at this
            # settlement stage.
            pending_domains = [d for d in ("management_fee", "expenses")
                               if int(contract["id"]) in
                               cutover_pending_ids(db, d, month)]
            snapshot = _json_of(settlement["calculation_snapshot"], {}) or {}
            # Re-verify against CURRENT facts: any material change since
            # approval voids the approval (EX-20).
            recomputed = compute_settlement103(
                db, int(contract["id"]), month,
                adjustment_inputs=snapshot.get("adjustment_inputs") or (),
                expense_choices=snapshot.get("expense_choices"),
                fee_choices=snapshot.get("fee_choices"),
                exclude_settlement_id=row_id)
            old_lines = settlement_lines_of(db, row_id)
            old_shape = sorted((l["line_type"], l["source_type"],
                                int(l["source_id"]), int(l["amount"]))
                               for l in old_lines)
            new_shape = sorted((l["line_type"], l["source_type"],
                                int(l["source_id"]), int(l["amount"]))
                               for l in recomputed["lines"])
            _recomputed_hash = settlement_content_hash(
                {"calculation_snapshot": json.dumps(
                    recomputed["snapshot"], ensure_ascii=False),
                 "payable_amount":
                     recomputed["totals"]["payable_amount"]},
                recomputed["lines"])
            if snapshot.get("approved_hash") is None or \
                    new_shape != old_shape or \
                    recomputed["totals"]["payable_amount"] != int(settlement["payable_amount"]) or \
                    recomputed["snapshot"]["inputs"] != (snapshot.get("inputs") or {}) or \
                    (snapshot.get("approved_hash") is not None
                     and _recomputed_hash != snapshot["approved_hash"]) or \
                    (snapshot.get("approved_hash") is not None
                        and settlement_content_hash(
                            settlement, old_lines)
                        != snapshot["approved_hash"]):
                snapshot["approval_invalidated"] = {
                    "reason": "承認後に来源事実が変化しました",
                    "at": datetime.utcnow().isoformat() + "Z"}
                update(db, actor, "owner_settlements", settlement,
                       {"status": "DRAFT", "approved_by": None,
                        "approved_at": None,
                        "calculation_snapshot": json.dumps(snapshot, ensure_ascii=False)})
                audit103(db, actor, "g103.settlements.approval_invalidated",
                         "owner_settlements", row_id,
                         note="再計算・再提出・再承認へ")
                # The invalidation itself must COMMIT (spec 7.2): return
                # a sentinel and raise the 422 after write() commits.
                return {"__approval_invalidated__": True}
            if recomputed["snapshot"]["gate"]["unverifiable_freeze"]:
                blocked(["UNVERIFIABLE のため確定できません"])
            check_allocation_exclusivity(
                db, int(contract["id"]),
                snapshot["inputs"]["allocation_ids"],
                exclude_settlement_id=row_id)
            # ---- FINALIZED write set (all-or-nothing, one transaction)
            for line in old_lines:
                if line["line_type"] == "MANAGEMENT_FEE":
                    ded = db.execute(
                        """SELECT * FROM management_fee_deductions
                           WHERE tenant_id=? AND settlement_id=?
                             AND settlement_line_id=? FOR UPDATE""",
                        (TENANT_ID, row_id, line["id"])).fetchone()
                    if ded is None or ded["effective_status"] != "CANDIDATE":
                        conflict("控除候補の状態が不正です")
                    family = fee_family(db, get(db, "management_fee_accruals",
                                                int(line["source_id"]), lock=True))
                    if int(line["amount"]) > family["B"]:
                        invalid("控除累計が債権族 B を超えています")
                    update(db, actor, "management_fee_deductions", ded,
                           {"effective_status": "EFFECTIVE"})
                elif line["line_type"] == "EXPENSE":
                    rule = _json_of(line["rule_snapshot"], {}) or {}
                    kind = rule.get("classification")
                    liability = get(db, "expense_liabilities",
                                    int(line["source_id"]), lock=True)
                    quantities = expense_quantities103(db, liability)
                    if kind == "ADVANCE_RECOVERY" \
                            and int(line["amount"]) > quantities["D_advance"]:
                        invalid("費用控除が D を超えています")
                    if kind == "EXPENSE_RESERVATION" \
                            and int(line["amount"]) > quantities["N_new"]:
                        invalid("費用控除が N_new を超えています")
                    insert(db, actor, "liability_fulfillments", dict(
                        liability_id=int(line["source_id"]),
                        fulfillment_type=kind, amount=int(line["amount"]),
                        matched_amount=None, pending_amount=None,
                        payment_id=None, source_kind="SETTLEMENT_LINE",
                        source_id=int(line["id"]), reversal_of_id=None,
                        accounting_month=month,
                        idempotency_key=f"fulsettle:{line['id']}"))
                    if kind == "EXPENSE_RESERVATION":
                        insert(db, actor, "expense_reservations", dict(
                            liability_id=int(line["source_id"]),
                            settlement_id=row_id, settlement_line_id=int(line["id"]),
                            migration_item_id=None,
                            reserved_amount=int(line["amount"]),
                            status="ACTIVE"))
                elif line["line_type"] == "ADJUSTMENT":
                    if line["source_type"] == "MANAGEMENT_FEE_CREDIT":
                        credit = get(db, "management_fee_credits",
                                     int(line["source_id"]), lock=True)
                        view = credit_view(db, credit)
                        if int(line["amount"]) > view["open_amount"]:
                            invalid("credits 抵扣が未清償額を超えています")
                        check_source_cap(db, "SETTLEMENT_LINE",
                                         int(line["id"]), int(line["amount"]))
                        insert(db, actor, "management_fee_credit_movements", dict(
                            credit_id=credit["id"], movement_type="OFFSET",
                            amount=int(line["amount"]),
                            source_kind="SETTLEMENT_LINE",
                            source_id=int(line["id"]), reversal_of_id=None,
                            accounting_month=month,
                            idempotency_key=f"creditoffset:{line['id']}",
                            approval_ref=f"settlement-approval:{row_id}"))
                        sync_credit_cache(db, actor, get(
                            db, "management_fee_credits", credit["id"]))
                        _root = get(db, "management_fee_accruals",
                                    int(credit["root_accrual_id"]), lock=True)
                        _family = fee_family(db, _root)
                        if _family["B"] == 0 and _family["L"] == 0:
                            update(db, actor, "management_fee_accruals",
                                   _root, {"status": "SETTLED_FINAL"})
                    elif line["source_type"] == "ADVANCE_REFUND_OBLIGATION":
                        # M-37: complete fact-write branch for the
                        # obligation offset -- lock the obligation,
                        # re-verify the open amount in-transaction and
                        # write the explicit offset fulfillment fact.
                        # (The settled amount itself is sourced from
                        # the FINALIZED settlement line in
                        # obligation_settled103, so nothing is double
                        # counted.)
                        obligation = get(db, "advance_refund_obligations",
                                         int(line["source_id"]), lock=True)
                        open_amount = int(obligation["amount"]) \
                            - obligation_settled103(
                                db, obligation,
                                exclude_settlement_id=row_id) \
                            - obligation_inflight103(
                                db, obligation, row_id,
                                exclude_line_id=int(line["id"])) \
                            - obligation_reduction103(db, obligation)
                        if int(line["amount"]) > open_amount:
                            invalid("返還義務抵扣が未清償額を超えています")
                        insert(db, actor, "liability_fulfillments", dict(
                            liability_id=int(obligation["liability_id"]),
                            fulfillment_type="OBLIGATION_SETTLEMENT_OFFSET",
                            amount=int(line["amount"]),
                            matched_amount=None, pending_amount=None,
                            payment_id=None, source_kind="SETTLEMENT_LINE",
                            source_id=int(line["id"]), reversal_of_id=None,
                            accounting_month=month,
                            idempotency_key=f"oblsettle:{line['id']}"))
            obligation_result = create_remittance_obligation103(
                db, actor, settlement, contract)
            if obligation_result["pending"]:
                # Section 7.2 (B5 strict, supersedes the B3/B4 pending
                # handoff): raising here rolls back EVERY write of this
                # finalize transaction (deductions, fulfillments,
                # movements, reservations) -- no partial FINALIZED
                # state, the settlement stays APPROVED.
                blocked(obligation_result["blockers"])
            snapshot["remittance_obligation_pending"] = \
                obligation_result["pending"]
            snapshot["obligation_idempotency_key"] = f"remit-obligation:{row_id}"
            if obligation_result.get("obligation_id"):
                snapshot["remittance_obligation_id"] = \
                    obligation_result["obligation_id"]
            if obligation_result.get("note"):
                snapshot["remittance_obligation_note"] = \
                    obligation_result["note"]
            update(db, actor, "owner_settlements", settlement,
                   {"status": "FINALIZED",
                    "calculation_snapshot": json.dumps(snapshot, ensure_ascii=False)})
            audit103(db, actor, "g103.settlements.finalize",
                     "owner_settlements", row_id,
                     note="送金義務は同一事務で生成（§8.1/§7.2）。"
                          "生成条件が不足する場合は確定事務全体を"
                          "回滚し blockers を返します（B5 厳格口径）")
            if pending_domains:
                # Finalization succeeded, so the pending record is
                # discharged in the same transaction and the
                # discharge itself is audited. A failed or
                # invalidated finalization leaves the record in
                # place -- it is never silently dropped.
                for _pending_domain in pending_domains:
                    clear_cutover_pending(db, _pending_domain, month,
                                          int(contract["id"]))
                audit103(db, actor, "g103.cutover.pending_verified",
                         "system_configs", None,
                         note=f"contract {int(contract['id'])} "
                              f"month={str(month)[:10]} domains="
                              f"{','.join(pending_domains)}: finalization "
                              "passed the EX-20 re-verification on the "
                              "current source facts; pending "
                              "verification discharged")
            return settlement_view(db, get(db, "owner_settlements", row_id))
        result = write(operation)
        if isinstance(result, dict) and result.get("__approval_invalidated__"):
            blocked(["承認後に来源事実（消込取消等）が変化したため承認は"
                     "失効しました。再計算・再提出・再承認が必要です（EX-20）"])
        return result

    @router.post("/settlements/supplementary", status_code=201)
    def create_supplementary(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("original_settlement_id", "accounting_month",
                                   "adjustments", "expense_choices",
                                   "fee_choices"),
                         required=("original_settlement_id", "accounting_month"))
        accounting_month = _check_month(values["accounting_month"], "accounting_month")
        def operation(db):
            original = get(db, "owner_settlements",
                           int(values["original_settlement_id"]), lock=True)
            if original["settlement_kind"] != "FINAL" \
                    or original["status"] != "FINALIZED":
                invalid("SUPPLEMENTARY は FINALIZED 済み FINAL 精算に対してのみ生成できます")
            lock_periods(db, [accounting_month])
            seq = db.execute(
                """SELECT COALESCE(MAX(supplementary_seq),0) AS m
                   FROM owner_settlements WHERE tenant_id=?
                     AND original_settlement_id=?""",
                (TENANT_ID, original["id"])).fetchone()
            contract = get(db, "management_contracts",
                           int(original["management_contract_id"]))
            computed = compute_settlement103(
                db, int(contract["id"]), accounting_month,
                adjustment_inputs=values.get("adjustments") or (),
                expense_choices=values.get("expense_choices"),
                fee_choices=values.get("fee_choices"))
            settlement = persist_settlement_draft(
                db, actor, contract, accounting_month, "SUPPLEMENTARY",
                computed, extra_columns={
                    "original_settlement_id": int(original["id"]),
                    "supplementary_seq": int(seq["m"]) + 1,
                    "origin_period": original["settlement_month"],
                    "accounting_month": accounting_month})
            # settlement_month of a supplementary is its accounting month
            audit103(db, actor, "g103.settlements.supplementary",
                     "owner_settlements", settlement["id"],
                     ref=f"ORIGINAL:{original['id']}",
                     note=f"origin_period={original['settlement_month']} を保持")
            return settlement_view(db, settlement)
        return write(operation)

    # ------------------------------------------------------------------
    # Section 7.4: dual-calculation comparison (new model vs legacy F03)
    # ------------------------------------------------------------------
    def legacy_f03_payable(db, contract_id, month):
        contract = get(db, "management_contracts", contract_id)
        avail = contract_available103(db, contract_id, month)
        next_month = (month.replace(day=28) + _timedelta(days=4)).replace(day=1)
        versions = db.execute(
            """SELECT * FROM contract_terms_versions WHERE tenant_id=?
               AND contract_id=? AND version_status<>'SUPERSEDED'
               AND effective_from<? AND (effective_to IS NULL OR effective_to>?)
               ORDER BY effective_from, terms_version""",
            (TENANT_ID, contract_id, next_month, month)).fetchall()
        if len(versions) != 1:
            return None, "現行直算は単一バージョン月のみ対象です"
        snap = _json_of(versions[0]["terms_snapshot"], {}) or {}
        plan = snap.get("fee_plan_snapshot") or {}
        included = plan.get("included_charge_types") or []
        fee_base = 0
        for alloc in avail["eligible_allocations"]:
            charge = get(db, "rent_charges",
                         int(db.execute(
                             """SELECT charge_id FROM payment_allocations
                                WHERE tenant_id=? AND id=?""",
                             (TENANT_ID, alloc["allocation_id"])).fetchone()["charge_id"]))
            ctype = db.execute(
                "SELECT charge_code FROM charge_types WHERE tenant_id=? AND id=?",
                (TENANT_ID, charge["charge_type_id"])).fetchone()
            if ctype and ctype["charge_code"] in included:
                fee_base += alloc["remaining"]
        rate = _Fraction(str(plan.get("rate", "0")))
        rounded = (fee_base * rate.numerator) // rate.denominator
        minimum = int(plan.get("minimum_fee") or 0)
        if plan.get("vacancy_exempt") and fee_base == 0:
            plan_fee = 0
        elif fee_base and rounded < minimum:
            plan_fee = minimum
        else:
            plan_fee = rounded
        tax_rate = _Fraction(str(plan.get("tax_rate", "0")))
        if plan.get("tax_inclusive"):
            tax = (plan_fee * tax_rate.numerator) // (tax_rate.denominator + tax_rate.numerator)
            fee = plan_fee
        else:
            tax = (plan_fee * tax_rate.numerator) // tax_rate.denominator
            fee = plan_fee + tax
        used_repairs = {}
        for row in db.execute(
                """SELECT l.source_id, COALESCE(SUM(l.amount),0) AS s
                   FROM settlement_lines l
                   JOIN owner_settlements s ON s.tenant_id=l.tenant_id
                     AND s.id=l.settlement_id
                   WHERE l.tenant_id=? AND l.source_type='work_order'
                     AND s.status='FINALIZED' AND s.management_contract_id=?
                   GROUP BY l.source_id""",
                (TENANT_ID, contract_id)).fetchall():
            used_repairs[int(row["source_id"])] = int(row["s"])
        repairs_total = 0
        for repair in db.execute(
                """SELECT w.* FROM work_orders w WHERE w.tenant_id=?
                   AND w.management_contract_id=?
                   AND w.status IN ('COST_CONFIRMED','CLOSED')
                   AND w.cost_bearer='OWNER' AND w.actual_amount IS NOT NULL
                   AND w.cost_confirmed_at IS NOT NULL AND EXISTS (
                     SELECT 1 FROM inspections i WHERE i.tenant_id=w.tenant_id
                       AND i.work_order_id=w.id)""",
                (TENANT_ID, contract_id)).fetchall():
            confirmed_month = _month_of(repair["cost_confirmed_at"].date())
            amount = int(repair["actual_amount"]) - used_repairs.get(int(repair["id"]), 0)
            if confirmed_month <= month and amount > 0:
                repairs_total += amount
        payable = avail["opening_available"] + avail["collected"] - fee - repairs_total
        return {"payable": max(0, payable), "fee": fee, "fee_base": fee_base,
                "repairs": repairs_total,
                "collected": avail["collected"],
                "opening": avail["opening_available"]}, None

    @router.get("/settlements-dual-check", dependencies=[Depends(account_read)])
    def dual_check(management_contract_id: int, period_month: str):
        month = _check_month(period_month, "period_month")
        with connect() as db:
            contract = get(db, "management_contracts", management_contract_id)
            computed = compute_settlement103(db, management_contract_id, month)
            legacy, legacy_error = legacy_f03_payable(db, management_contract_id, month)
            new_payable = computed["totals"]["payable_amount"]
            return {
                "management_contract_id": management_contract_id,
                "period_month": month,
                "new_model": {"payable": new_payable,
                              "components": computed["snapshot"]["components"]},
                "legacy_f03": legacy, "legacy_error": legacy_error,
                "difference": (new_payable - legacy["payable"])
                if legacy else None,
                "match": bool(legacy) and new_payable == legacy["payable"],
                "note": "差異解消まで当該契约の新経路は有効化しません",
                "generated_at": datetime.utcnow().isoformat() + "Z"}

    # ==================================================================
    # B4: section 8 remittance practice, section 9 reports, section 10
    # month-close execution, section 11 metering, section 12 cutover /
    # opening import, and the F carryovers (per-account close blockers,
    # limited identity correction). E-02 three-dimension model is the
    # single source for fulfilment derivation.
    # ==================================================================
    import os as _os
    import unicodedata as _unicodedata
    import uuid as _uuid_b4

    # ---- halfwidth kana normalisation (zengin) -------------------------
    def _kana_map():
        mapping = {}
        for cp in range(0xFF66, 0xFFA0):
            half = chr(cp)
            full = _unicodedata.normalize("NFKC", half)
            if full and full != half:
                mapping.setdefault(full, half)
        # voiced pairs: NFKC of halfwidth voiced kana is a single full
        # char; map it to base half + dakuten mark.
        for base in "ｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾊﾋﾌﾍﾎ":
            full = _unicodedata.normalize("NFKC", base + "ﾞ")
            if len(full) == 1:
                mapping[full] = base + "ﾞ"
        for base in "ﾊﾋﾌﾍﾎ":
            full = _unicodedata.normalize("NFKC", base + "ﾟ")
            if len(full) == 1:
                mapping[full] = base + "ﾟ"
        mapping["ヴ"] = "ｳﾞ"
        return mapping

    _KANA_MAP = _kana_map()

    def normalize_kana(text):
        """Fullwidth katakana/alphanumerics -> halfwidth. Returns None
        when an unconvertible character remains (kanji etc.): zengin
        generation must refuse, never silently substitute (R2-21)."""
        if text is None:
            return None
        out = []
        for ch in str(text):
            if "Ａ" <= ch <= "Ｚ" or "ａ" <= ch <= "ｚ" or "０" <= ch <= "９":
                out.append(chr(ord(ch) - 0xFEE0))
            elif ch in _KANA_MAP:
                out.append(_KANA_MAP[ch])
            elif ch == "ー":
                out.append("ｰ")
            elif ch == "・":
                out.append("･")
            elif ch == "　":
                out.append(" ")
            else:
                out.append(ch)
        result = "".join(out)
        try:
            result.encode("shift_jis")
        except UnicodeEncodeError:
            return None
        allowed_extra = set(" ｰ･ﾞﾟ()/-.,")
        for ch in result:
            if ch.isascii() and (ch.isalnum() or ch in " ()/-.,"):
                continue
            if 0xFF66 <= ord(ch) <= 0xFF9D:
                continue
            if ch in allowed_extra:
                continue
            return None
        return result

    def _sjis_len(text):
        return len(text.encode("shift_jis"))

    def _z_field(text, width, *, zero=False):
        raw = (text or "")
        if zero:
            raw = raw.rjust(width, "0")
            encoded = raw.encode("shift_jis")
            if len(encoded) != width:
                raise ValueError("FIELD_WIDTH")
            return encoded
        encoded = raw.encode("shift_jis")
        if len(encoded) > width:
            raise ValueError("FIELD_WIDTH")
        return encoded + b" " * (width - len(encoded))

    # ---- section 8.1: obligation generation (real connection) ---------
    def payout_account103(db, lock=False):
        rows = db.execute(
            """SELECT * FROM fund_accounts WHERE tenant_id=? AND status='ACTIVE'
               AND account_type='OWNER_FUNDS' ORDER BY is_default_payout DESC, id""",
            (TENANT_ID,)).fetchall()
        for row in rows:
            caps = row.get("capabilities")
            if isinstance(caps, (str, bytes)):
                caps = json.loads(caps)
            if caps and "CAN_PAYOUT" in caps:
                if not lock:
                    return row
                # M-38: re-read the chosen account under its row lock
                # (the same lock the account-close path takes) and
                # re-verify status / nature / payout capability on the
                # locked row, so obligation generation cannot race a
                # closure or a capability change.
                fresh = get(db, "fund_accounts", int(row["id"]), lock=True)
                if fresh["status"] != "ACTIVE" or \
                        fresh["account_type"] != "OWNER_FUNDS":
                    return None
                fcaps = fresh.get("capabilities")
                if isinstance(fcaps, (str, bytes)):
                    fcaps = json.loads(fcaps)
                if not fcaps or "CAN_PAYOUT" not in fcaps:
                    return None
                return fresh
        return None

    def create_remittance_obligation103(db, actor, settlement, contract):
        """Section 8.1: one obligation per FINALIZED settlement, inside
        the finalize transaction. Snapshot is frozen at generation;
        later destination changes never rewrite it. When the gate
        facts (ACTIVE destination / payout account) are missing the
        result carries blockers and the finalize caller rolls the
        whole transaction back (B5 strict section 7.2 semantics)."""
        # G1-05 spec 3.4 layer-1: the terms version applicable to the
        # settlement month must not be under VERSION_UNDER_REVIEW when
        # a remittance obligation is derived from the settlement.
        assert_not_revoked103(db, "management_contracts", contract["id"])
        from backend.rental import g105_version_blocked
        _obl_month = settlement["settlement_month"]
        if isinstance(_obl_month, str):
            _obl_month = _check_month(_obl_month, "settlement_month")
        _obl_version = db.execute(
            """SELECT * FROM contract_terms_versions WHERE tenant_id=?
               AND contract_id=? AND version_status<>'SUPERSEDED'
               AND effective_from<=? AND (effective_to IS NULL OR effective_to>?)
               ORDER BY effective_from DESC, terms_version DESC LIMIT 1""",
            (TENANT_ID, contract["id"], _obl_month, _obl_month)).fetchone()
        if _obl_version is not None and g105_version_blocked(
                db, _obl_version["id"]) is not None:
            raise HTTPException(
                409, "VERSION_UNDER_REVIEW の条項版本から送金義務は"
                     "派生できません（G1-05 §3.4 層1）")
        payable = int(settlement["payable_amount"])
        key = f"remit-obligation:{settlement['id']}"
        existing = db.execute(
            """SELECT * FROM remittance_obligations WHERE tenant_id=?
               AND settlement_id=?""", (TENANT_ID, settlement["id"])).fetchone()
        if existing is not None:
            return {"pending": False, "obligation_id": int(existing["id"])}
        if payable == 0:
            return {"pending": False,
                    "note": "payable=0 のため送金義務は生成しません（送金なし）"}
        # M-38 (sections 8.1/8.2, EX-08): the payee is determined by
        # the contract terms version applicable to the settlement
        # month (a DESTINATION amendment records the new payee in the
        # terms snapshot); the destination is THAT payee's ACTIVE
        # version effective on the settlement month's last day --
        # never simply the newest ACTIVE version, so a future-dated
        # version cannot leak into an earlier month's obligation and
        # a historical regeneration keeps its period's version.
        raw_month = settlement["settlement_month"]
        if isinstance(raw_month, str):
            settle_month = _check_month(raw_month, "settlement_month")
        else:
            settle_month = raw_month.replace(day=1)
        month_end = _month_end(settle_month)
        payee_id = None
        _version_found = False
        versions = db.execute(
            """SELECT * FROM contract_terms_versions WHERE tenant_id=?
               AND contract_id=? AND version_status<>'SUPERSEDED'
               AND effective_from<=?
               ORDER BY effective_from DESC, terms_version DESC""",
            (TENANT_ID, contract["id"], month_end)).fetchall()
        for version in versions:
            if version["effective_to"] is None or \
                    version["effective_to"] > month_end:
                snap_terms = _json_of(version["terms_snapshot"], {}) or {}
                _version_found = True
                if snap_terms.get("payee_party_id"):
                    payee_id = int(snap_terms["payee_party_id"])
                break
        # RW-8 (M-38): the payee must come from the period's frozen
        # terms, or from a source PROVEN equivalent to them. A
        # snapshot payee recorded by a DESTINATION amendment wins;
        # an earlier amendment still in force (a later fee-terms
        # version without its own payee) supplies it next. The
        # contract mirror is used ONLY when no terms version in the
        # contract's ENTIRE history names a payee: payee changes are
        # legally possible solely through DESTINATION amendments
        # (domain_g102 gate), each of which records the new payee
        # in a version snapshot, so a history without any snapshot
        # payee proves the mirror was never amended and still
        # equals the creation-time agreed payee. If a LATER
        # amendment moved the mirror, the historical payee is not
        # provable from the mirror -- fail closed instead of paying
        # the wrong party on a regenerated historical obligation.
        if _version_found and payee_id is None:
            for version in versions:
                snap_terms = _json_of(version["terms_snapshot"], {}) \
                    or {}
                if snap_terms.get("payee_party_id"):
                    payee_id = int(snap_terms["payee_party_id"])
                    break
        if _version_found and payee_id is None:
            _any_payee_version = db.execute(
                """SELECT id FROM contract_terms_versions
                   WHERE tenant_id=? AND contract_id=?
                     AND version_status<>'SUPERSEDED'
                     AND terms_snapshot LIKE '%%payee_party_id%%'
                   LIMIT 1""",
                (TENANT_ID, contract["id"])).fetchone()
            if _any_payee_version is None:
                payee_id = int(contract["payee_party_id"])
        # Same party-row lock destination create/confirm take: the
        # selection below cannot race a destination change.
        if payee_id is not None:
            db.execute(
                "SELECT id FROM parties WHERE tenant_id=? AND id=?"
                " FOR UPDATE", (TENANT_ID, payee_id))
        dest = db.execute(
            """SELECT * FROM remittance_destinations WHERE tenant_id=?
               AND payee_party_id=? AND status='ACTIVE'
               AND effective_from<=?
               ORDER BY effective_from DESC, destination_version DESC
               LIMIT 1""",
            (TENANT_ID, payee_id, month_end)).fetchone() \
            if payee_id is not None else None
        account = payout_account103(db, lock=True)
        missing = []
        if payee_id is None:
            missing.append("適用条項に payee が定められていません"
                           "（契約ミラーへの回退はしません・§8.1）")
        if dest is None:
            missing.append("送金先（適用条項の payee に対する決算月に"
                           "有効な ACTIVE な目的地バージョン）がありません")
        if account is None:
            missing.append("送金元口座（CAN_PAYOUT）がありません")
        if account is not None and identity_duplicated(db, account):
            missing.append("送金元口座に銀行口座の重複衝突が未解消です")
        if account is not None and dest is not None:
            # M-38 funds re-verification, in-transaction: the
            # contract's section 9.2 eligible pool is recomputed NOW
            # (it already nets finalized payables, expense holds and
            # other obligations' occupancy). An UNVERIFIABLE
            # obligation freezes new obligation generation (section
            # 7.1 gate table), and a pool driven negative by holds
            # created after generation cannot fund this payable.
            avail = contract_available103(db, int(contract["id"]),
                                          settle_month)
            if avail["unverifiable_freeze"]:
                missing.append(
                    "当該契約に UNVERIFIABLE な送金義務があるため"
                    "新規義務を生成できません（§7.1）")
            elif avail["available"] < 0:
                missing.append(
                    f"当該契約の資格資金が不足しています"
                    f"（Available {avail['available']} 円・§9.2）")
            # RW-7 (M-38-R2, revised after live-run evidence): the
            # chosen account's derived balance is RECORDED on the
            # obligation snapshot for audit. It is NOT a generation
            # blocker: in the frozen flow, collections land in
            # collect accounts and the payout account is funded by
            # transfer before execution, so at generation time the
            # payout account legitimately holds less than the
            # payable (canonical EX flow: balance 60000 < payable
            # 85000 at finalize). The binding sufficiency proof at
            # generation is the contract pool above; account-level
            # sufficiency is disclosed to R2 as a decision point
            # (generation vs execution binding).
            _acct_balance = derived_balance(db, int(account["id"]))[
                "ledger_balance"]
        if missing:
            # B5 (section 7.2 strict): missing gate facts are BLOCKERS.
            # The finalize caller rolls the whole transaction back; the
            # pending stamp survives only on pre-B5 FINALIZED rows and
            # in the diagnostic pending list.
            return {"pending": True, "note": "／".join(missing),
                    "blockers": [
                        "送金義務の生成条件が不足しています："
                        + "／".join(missing)
                        + "（§7.2：FINALIZED 書込集合は全か無かのため"
                          "確定事務全体を回滚します）"]}
        snapshot = {
            "payee_party_id": int(dest["payee_party_id"]),
            "destination_version": int(dest["destination_version"]),
            "bank_code": dest["bank_code"], "branch_code": dest["branch_code"],
            "bank_account_type": dest["bank_account_type"],
            "bank_account_number": dest["bank_account_number"],
            "bank_account_holder": dest["bank_account_holder"],
            "bank_name_kana": dest.get("bank_name_kana"),
            "branch_name_kana": dest.get("branch_name_kana"),
            "fund_account_id": int(account["id"]),
            "fund_account_code": account["account_code"],
            "fund_account_balance_at_generation": int(_acct_balance),
        }
        oid = insert(db, actor, "remittance_obligations", dict(
            settlement_id=int(settlement["id"]),
            payee_destination_id=int(dest["id"]),
            destination_snapshot=json.dumps(snapshot, ensure_ascii=False),
            amount=payable, status="OPEN",
            fund_account_id=int(account["id"]), idempotency_key=key))
        audit103(db, actor, "g103.remittance_obligations.generate",
                 "remittance_obligations", oid, idempotency_key=key,
                 note=f"settlement:{settlement['id']} payable:{payable}")
        return {"pending": False, "obligation_id": oid}

    @router.post("/settlements/{row_id}/generate-obligation", status_code=201)
    def generate_obligation103(row_id: int, actor=Depends(finance)):
        """Resolve a B3-era pending stamp: re-run section 8.1 generation
        for an already-FINALIZED settlement (idempotent)."""
        def operation(db):
            # M-09: period lock before the settlement entity lock.
            peek = get(db, "owner_settlements", row_id)
            lock_periods(db, [peek["accounting_month"]
                              or peek["settlement_month"]],
                         scope="remittance")
            settlement = get(db, "owner_settlements", row_id, lock=True)
            if settlement["status"] != "FINALIZED":
                conflict("FINALIZED 精算のみ義務生成できます")
            settlement_guard_gate_or_409(db, row_id)
            contract = get(db, "management_contracts",
                           int(settlement["management_contract_id"]), lock=True)
            result = create_remittance_obligation103(
                db, actor, settlement, contract)
            if result["pending"]:
                blocked(result["blockers"])
            # M-38: a diagnostic regeneration for a settlement whose
            # period is already CLOSED must not rewrite the closed
            # settlement's calculation snapshot; the obligation fact
            # itself is the record. Open periods keep the stamp.
            period_key = str(settlement["settlement_month"])[:7]
            close_row = db.execute(
                """SELECT status FROM month_closes WHERE period=?
                   ORDER BY snapshot_version DESC LIMIT 1""",
                (period_key,)).fetchone()
            if close_row is None or close_row["status"] != "CLOSED":
                snapshot = _json_of(settlement["calculation_snapshot"],
                                    {}) or {}
                snapshot["remittance_obligation_pending"] = result["pending"]
                if result.get("obligation_id"):
                    snapshot["remittance_obligation_id"] = \
                        result["obligation_id"]
                if result.get("note"):
                    snapshot["remittance_obligation_note"] = result["note"]
                update(db, actor, "owner_settlements", settlement,
                       {"calculation_snapshot": json.dumps(
                           snapshot, ensure_ascii=False)})
            return {"settlement_id": row_id, **result}
        return write(operation)

    # ---- section 8.3/8.5: three-dimension derivation (E-02) -----------
    def obligation_dimensions(db, obligation):
        """Derive A/R/F/H/D/P_d purely from evidence lines + difference
        facts + ledger cash facts. Dimensions never mix (E-02)."""
        oid = int(obligation["id"])
        total = int(obligation["amount"])
        attempts = db.execute(
            """SELECT * FROM remittance_attempts WHERE tenant_id=?
               AND obligation_id=? ORDER BY attempt_seq""",
            (TENANT_ID, oid)).fetchall()
        lines = db.execute(
            """SELECT l.* FROM bank_evidence_lines l
               JOIN remittance_attempts a ON a.tenant_id=l.tenant_id
                 AND a.id=l.attempt_id
               WHERE l.tenant_id=? AND a.obligation_id=? ORDER BY l.id""",
            (TENANT_ID, oid)).fetchall()
        by_attempt = {}
        for line in lines:
            by_attempt.setdefault(int(line["attempt_id"]), []).append(line)
        cash_out = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS s FROM fund_ledger_entries
               WHERE tenant_id=? AND source_type='remittance_attempt'
                 AND direction='OUT' AND source_id IN (
                   SELECT id FROM remittance_attempts WHERE tenant_id=?
                     AND obligation_id=?)""",
            (TENANT_ID, TENANT_ID, oid)).fetchone()["s"]
        cash_back = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS s FROM fund_ledger_entries
               WHERE tenant_id=? AND source_type='remittance_return'
                 AND direction='IN' AND source_id IN (
                   SELECT id FROM remittance_attempts WHERE tenant_id=?
                     AND obligation_id=?)""",
            (TENANT_ID, TENANT_ID, oid)).fetchone()["s"]
        # M-06: P_d is formed ONLY by differences whose resolution is
        # backed by an actual disposition fact (a row in
        # remittance_difference_dispositions). A RESOLVED row without
        # one is not P_d; it is reported separately as an anomaly and
        # the conservation gate refuses to treat the obligation as
        # settled.
        resolved_diffs = db.execute(
            """SELECT COALESCE(SUM(d.amount),0) AS s
               FROM remittance_differences d
               WHERE d.tenant_id=? AND d.obligation_id=?
                 AND d.status='RESOLVED'
                 AND EXISTS (SELECT 1 FROM
                     remittance_difference_dispositions x
                     WHERE x.tenant_id=d.tenant_id
                       AND x.difference_id=d.id)""",
            (TENANT_ID, oid)).fetchone()["s"]
        unbacked_resolved = db.execute(
            """SELECT COALESCE(SUM(d.amount),0) AS s
               FROM remittance_differences d
               WHERE d.tenant_id=? AND d.obligation_id=?
                 AND d.status='RESOLVED'
                 AND NOT EXISTS (SELECT 1 FROM
                     remittance_difference_dispositions x
                     WHERE x.tenant_id=d.tenant_id
                       AND x.difference_id=d.id)""",
            (TENANT_ID, oid)).fetchone()["s"]
        open_diffs = db.execute(
            """SELECT COALESCE(SUM(amount),0) AS s FROM remittance_differences
               WHERE tenant_id=? AND obligation_id=? AND status='OPEN'""",
            (TENANT_ID, oid)).fetchone()["s"]
        # RW-9 (M-05, disclosure 3 REJECTED_AS_GENERAL_RULE): an
        # ARRIVAL_SHORTFALL's cash attribute is decided by the REAL
        # debit / arrival facts of its attempt, never by the kind
        # label. The cash-backed portion of a shortfall is the part
        # of it that actually left the account (net ledger debit of
        # the attempt) without arriving (distinct SUCCEEDED arrival
        # facts): debit 68,750 / arrival 60,000 leaves 8,750 of real
        # cash unresolved; debit == arrival leaves none.
        _attempt_net_debit = {}
        for crow in db.execute(
                """SELECT source_id,
                          SUM(CASE WHEN direction='OUT' THEN amount
                              ELSE -amount END) AS net
                   FROM fund_ledger_entries WHERE tenant_id=?
                     AND source_type IN ('remittance_attempt',
                                         'remittance_return')
                     AND source_id IN (SELECT id FROM remittance_attempts
                                       WHERE tenant_id=? AND obligation_id=?)
                   GROUP BY source_id""",
                (TENANT_ID, TENANT_ID, oid)).fetchall():
            _attempt_net_debit[int(crow["source_id"])] = int(crow["net"])
        _attempt_arrived = {}
        for line in lines:
            if line["result"] != "SUCCEEDED":
                continue
            key = (int(line["attempt_id"]),
                   line["bank_fund_fact_ref"] or f"line:{line['id']}")
            _attempt_arrived[key] = max(
                _attempt_arrived.get(key, 0), int(line["actual_amount"]))
        _arrived_by_attempt = {}
        for (aid, _k), amt in _attempt_arrived.items():
            _arrived_by_attempt[aid] = _arrived_by_attempt.get(aid, 0) + amt

        def _shortfall_cash(diff_rows):
            cash = 0
            for d in diff_rows:
                aid = int(d["attempt_id"] or 0)
                debited = _attempt_net_debit.get(aid, 0)
                arrived = _arrived_by_attempt.get(aid, 0)
                cash += min(int(d["amount"]),
                            max(0, debited - arrived))
            return cash

        _sf_open_rows = db.execute(
            """SELECT amount, attempt_id FROM remittance_differences
               WHERE tenant_id=? AND obligation_id=? AND status='OPEN'
                 AND kind='ARRIVAL_SHORTFALL'""",
            (TENANT_ID, oid)).fetchall()
        _sf_res_rows = db.execute(
            """SELECT d.amount, d.attempt_id FROM remittance_differences d
               WHERE d.tenant_id=? AND d.obligation_id=?
                 AND d.status='RESOLVED' AND d.kind='ARRIVAL_SHORTFALL'
                 AND EXISTS (SELECT 1 FROM
                     remittance_difference_dispositions x
                     WHERE x.tenant_id=d.tenant_id
                       AND x.difference_id=d.id)""",
            (TENANT_ID, oid)).fetchall()
        # shortfall_* keep their RW-8 meaning as the NON-CASH part:
        # total shortfall minus the fact-derived cash-backed part.
        shortfall_open = sum(int(d["amount"]) for d in _sf_open_rows) \
            - _shortfall_cash(_sf_open_rows)
        shortfall_resolved = sum(int(d["amount"]) for d in _sf_res_rows) \
            - _shortfall_cash(_sf_res_rows)
        fulfilled = held = 0
        fulfilment_excess = 0
        anomalies = []
        unresolved_unknown = 0
        for attempt in attempts:
            amount = int(attempt["attempt_amount"] or 0)
            alines = by_attempt.get(int(attempt["id"]), [])
            current = attempt["result"]
            if current == "RETURNED":
                # Partial return cancels the attempt's success in full;
                # the unreturned shortfall lives in dimension D via
                # remittance_differences (created at return handling).
                continue
            if current == "SUCCEEDED":
                # RW-9 (M-06): fulfilment F is built ONLY from
                # qualified actual fulfilment facts -- the DISTINCT
                # bank fund facts (by fund identity) that arrived,
                # capped at the attempt's authorised amount. A
                # duplicated evidence line for one fact counts once;
                # a second, excess real debit is real cash (booked
                # in the ledger and frozen by the overrun gate) but
                # is recorded SEPARATELY as excess actuals and never
                # inflates lawful fulfilment via max().
                by_fact = {}
                for l in alines:
                    if l["result"] != "SUCCEEDED":
                        continue
                    key = l["bank_fund_fact_ref"] or f"line:{l['id']}"
                    by_fact[key] = max(by_fact.get(key, 0),
                                       int(l["actual_amount"]))
                if by_fact:
                    raw_arrived = sum(by_fact.values())
                    fulfilled += min(amount, raw_arrived)
                    fulfilment_excess += max(0, raw_arrived - amount)
                else:
                    anomalies.append({
                        "code": "SUCCEEDED_WITHOUT_ARRIVAL_FACT",
                        "attempt_id": int(attempt["id"]),
                    })
            elif current == "UNKNOWN":
                # RW-7 (M-06-R2): H is the amount actually held in
                # cash -- the debited UNKNOWN evidence. An UNKNOWN
                # with no confirmed debit holds nothing.
                _unk = [int(l["actual_amount"]) for l in alines
                        if l["result"] == "UNKNOWN"]
                _held_attempt = max(_unk) if _unk else 0
                held += _held_attempt
                # RW-8 (M-06): the EXECUTION-UNRESOLVED occupation
                # is expressed independently of cash H. An UNKNOWN
                # attempt occupies its authorised amount until its
                # outcome is qualified -- even when the confirmed
                # debit is zero -- so the obligation can never fall
                # back to OPEN and silently release the occupation
                # (and a resend can never overlap an unresolved
                # execution).
                unresolved_unknown += max(amount - _held_attempt, 0)
        # Section 8.7 attempt-level duplicate detection: one attempt's
        # net cash out must never exceed its authorized amount, even
        # when the obligation total is not exceeded.
        attempt_amounts = {int(a["id"]): int(a["attempt_amount"] or 0)
                           for a in attempts}
        attempt_overrun = False
        for crow in db.execute(
                """SELECT source_id,
                          SUM(CASE WHEN direction='OUT' THEN amount
                              ELSE 0 END) AS out_s,
                          SUM(CASE WHEN direction='IN' THEN amount
                              ELSE 0 END) AS in_s
                   FROM fund_ledger_entries WHERE tenant_id=?
                     AND source_type IN ('remittance_attempt',
                                         'remittance_return')
                     AND source_id IN (SELECT id FROM remittance_attempts
                                       WHERE tenant_id=? AND obligation_id=?)
                   GROUP BY source_id""",
                (TENANT_ID, TENANT_ID, oid)).fetchall():
            if int(crow["out_s"]) - int(crow["in_s"]) > \
                    attempt_amounts.get(int(crow["source_id"]), 0):
                attempt_overrun = True
        dims = {
            "obligation_amount": total,
            "cash_out_total": int(cash_out), "cash_returned_total": int(cash_back),
            "net_cash_out": int(cash_out) - int(cash_back),
            "fulfilled": fulfilled, "held_unknown": held,
            "difference_open": int(open_diffs),
            "difference_open_cash": int(open_diffs)
            - int(shortfall_open),
            "difference_resolved": int(resolved_diffs),
            "difference_resolved_cash": int(resolved_diffs)
            - int(shortfall_resolved),
            "difference_resolved_unbacked": int(unbacked_resolved),
            "attempt_overrun": attempt_overrun,
            "anomalies": anomalies,
        }
        dims["unresolved_unknown"] = int(unresolved_unknown)
        dims["fulfilment_excess_actual"] = int(fulfilment_excess)
        dims["difference_open_undisbursed"] = int(shortfall_open)
        dims["difference_resolved_undisbursed"] = int(shortfall_resolved)
        dims["difference_open_cash_shortfall"] = (
            sum(int(d["amount"]) for d in _sf_open_rows)
            - int(shortfall_open))
        dims["difference_resolved_cash_shortfall"] = (
            sum(int(d["amount"]) for d in _sf_res_rows)
            - int(shortfall_resolved))
        dims["executable_remaining"] = (
            total - fulfilled - held - int(unresolved_unknown)
            - int(open_diffs)
            - int(resolved_diffs) - int(unbacked_resolved))
        dims["confirmed"] = (
            fulfilled + int(resolved_diffs) == total
            and held == 0 and int(unresolved_unknown) == 0
            and int(open_diffs) == 0)
        return dims

    def obligation_view103(db, obligation):
        view = dict(obligation)
        snap = view.get("destination_snapshot")
        if isinstance(snap, (str, bytes)):
            view["destination_snapshot"] = json.loads(snap)
        view["dimensions"] = obligation_dimensions(db, obligation)
        return view

    def refresh_obligation_status(db, actor, obligation):
        dims = obligation_dimensions(db, obligation)
        status = obligation["status"]
        if status == "CANCELLED":
            return dims
        if dims["net_cash_out"] > dims["obligation_amount"] or \
                dims.get("attempt_overrun"):
            if not obligation.get("frozen_at"):
                fresh = get(db, "remittance_obligations", obligation["id"])
                update(db, actor, "remittance_obligations", fresh,
                       {"frozen_at": datetime.utcnow()})
                audit103(db, actor, "g103.remittance_obligations.freeze",
                         "remittance_obligations", obligation["id"],
                         result="REJECTED",
                         note="重複扣款検知: 淨出帳が授権額を超過（§8.7）")
            return dims
        attempts = db.execute(
            """SELECT result FROM remittance_attempts WHERE tenant_id=?
               AND obligation_id=? AND result IS NOT NULL
               ORDER BY attempt_seq DESC LIMIT 1""",
            (TENANT_ID, obligation["id"])).fetchone()
        if dims["confirmed"]:
            new_status = "CONFIRMED"
        elif dims["held_unknown"] > 0 or \
                dims.get("unresolved_unknown", 0) > 0:
            # RW-8 (M-06): UNKNOWN is an execution state, not only
            # a cash state -- an unresolved attempt keeps the
            # obligation UNKNOWN even with zero confirmed debit.
            new_status = "UNKNOWN"
        elif attempts is not None and attempts["result"] == "NOT_EXECUTED" \
                and dims["fulfilled"] == 0 and dims["difference_open"] == 0:
            # FIX-P WS-P3 (F-X4-04, P-5 form a): NOT_EXECUTED is a
            # final no-debit result, not an obligation failure; the
            # obligation stays OPEN (spec 7.2) with its hold intact.
            new_status = "OPEN"
        else:
            new_status = "OPEN"
        if new_status != status:
            fresh = get(db, "remittance_obligations", obligation["id"])
            update(db, actor, "remittance_obligations", fresh,
                   {"status": new_status})
        return dims

    def assert_conservation103(db, obligation, *,
                               allow_duplicate_anomaly=False):
        """M-06 / E-02: cash facts and fulfilment facts are computed
        independently and MUST reconcile exactly:
        N_out == F + H + D + P_d. Any break (including a difference
        marked RESOLVED without a disposition fact) isolates the
        obligation: the enclosing transaction is refused, never
        papered over with a fabricated cash entry. The single
        exception is a genuine duplicate-debit anomaly (section 8.7):
        those real cash facts are recorded and the obligation is
        frozen by refresh_obligation_status instead of the facts
        being rolled back."""
        dims = obligation_dimensions(db, obligation)
        if dims["difference_resolved_unbacked"] > 0:
            blocked([f"義務 {obligation['id']} に処置事実のない解消済"
                     "差額があります（bearer の記入だけでは P_d に"
                     "なりません・§8.6）"])
        # RW-8 (M-05): the CASH identity counts cash-backed
        # dimensions only. ARRIVAL_SHORTFALL (a debit that never
        # happened) is excluded from both sides: N_out is actual
        # cash, so the shortfall can no longer be balanced by
        # padding the OUT entry to the attempt amount.
        rhs = (dims["fulfilled"] + dims["held_unknown"]
               + dims["difference_open_cash"]
               + dims["difference_resolved_cash"])
        if dims["net_cash_out"] != rhs:
            duplicate = (dims.get("attempt_overrun")
                         or dims["net_cash_out"] > dims["obligation_amount"])
            if not (allow_duplicate_anomaly and duplicate
                    and obligation.get("frozen_at")):
                blocked([f"義務 {obligation['id']} の守恒が成立しません："
                         f"N_out={dims['net_cash_out']} ≠ "
                         f"F+H+D+P_d={rhs}（異常として隔離・E-02）"])
        return dims

    @router.get("/remittance-obligations", dependencies=[Depends(account_read)])
    def list_obligations103(status: str = None):
        with connect() as db:
            clause = " AND status=?" if status else ""
            params = (TENANT_ID, status) if status else (TENANT_ID,)
            rows = db.execute(
                f"""SELECT * FROM remittance_obligations WHERE tenant_id=?
                    {clause} ORDER BY id""", params).fetchall()
            return {"items": [obligation_view103(db, r) for r in rows],
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.get("/remittance-obligations/{row_id}",
                dependencies=[Depends(account_read)])
    def get_obligation103(row_id: int):
        with connect() as db:
            return obligation_view103(
                db, get(db, "remittance_obligations", row_id))

    # ---- section 8.2/8.3: batches --------------------------------------
    def batch_lines(db, batch_id):
        return db.execute(
            """SELECT a.*, o.settlement_id, o.amount AS obligation_amount,
                      o.destination_snapshot, o.status AS obligation_status
               FROM remittance_attempts a
               JOIN remittance_obligations o ON o.tenant_id=a.tenant_id
                 AND o.id=a.obligation_id
               WHERE a.tenant_id=? AND a.batch_id=? ORDER BY a.row_no, a.id""",
            (TENANT_ID, batch_id)).fetchall()

    def batch_content_hash(db, batch):
        lines = batch_lines(db, batch["id"])
        payload = {
            "fund_account_id": batch["fund_account_id"],
            "transfer_date": str(batch["transfer_date"]),
            "lines": [{"obligation_id": int(l["obligation_id"]),
                       "amount": int(l["attempt_amount"] or 0)}
                      for l in lines],
            "total": int(batch["total_amount"]), "count": len(lines)}
        return hashlib.sha256(json.dumps(
            payload, sort_keys=True).encode()).hexdigest()

    def batch_view103(db, batch):
        view = dict(batch)
        view["lines"] = batch_lines(db, batch["id"])
        view["content_hash"] = batch_content_hash(db, batch)
        return view

    @router.post("/remittance-batches/draft", status_code=201)
    def create_batch_draft(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("fund_account_id", "transfer_date",
                                   "obligation_ids"),
                         required=("fund_account_id", "transfer_date",
                                   "obligation_ids"))
        transfer_date = _check_date(values["transfer_date"], "transfer_date")
        if not isinstance(values["obligation_ids"], list) or \
                not values["obligation_ids"]:
            invalid("obligation_ids は 1 件以上の配列で指定してください")
        if any(not _is_int(oid) for oid in values["obligation_ids"]):
            invalid("obligation_ids は整数の配列で指定してください")
        if len(set(values["obligation_ids"])) != \
                len(values["obligation_ids"]):
            invalid("obligation_ids に重複があります（同一義務を一つの"
                    "バッチに二重に組み入れることはできません・§8.3）")
        def operation(db):
            # B6 module C (frozen spec 11.1): remittance practice is
            # fail-closed while the remittance cutover domain is not
            # ACTIVATED and a plan is in flight; the obligations stay
            # OPEN and accumulate.
            if g106_domain_linkage_blocks(db, "remittance"):
                blocked(["切替領域 remittance が ACTIVATED では"
                         "ありません（§11.1 連動：送金実務は "
                         "fail-closed、義務は OPEN で累積します）"])
            # RW-7 (M-09-R2): period lock BEFORE the account lock.
            lock_periods(db, [_month_of(transfer_date)])
            account = get(db, "fund_accounts",
                          int(values["fund_account_id"]), lock=True)
            if account["status"] != "ACTIVE":
                blocked([f"口座 {account['id']} は ACTIVE ではありません"])
            guard_new_reference(db, account)
            total = 0
            picked = []
            for oid in values["obligation_ids"]:
                obligation = get(db, "remittance_obligations", int(oid),
                                 lock=True)
                if obligation["fund_account_id"] is not None and \
                        int(obligation["fund_account_id"]) != int(account["id"]):
                    blocked([f"義務 {oid} の送金元口座がバッチ口座と"
                             "一致しません（複数口座混在バッチ不可）"])
                if obligation.get("frozen_at"):
                    blocked([f"義務 {oid} は重複検知で凍結されています"])
                # G1-05 PATCH-03-02 / §3.5 (M-2): the execution gate
                # binds at INSTRUCT, alongside the other per-obligation
                # refusals. Deliberate口径 difference: the gate follows
                # the layer-1 precedent and refuses with 409, not with
                # the blocked() 422 used by the neighbouring checks.
                execution_gate_or_409(db, int(oid))
                settlement_block_gate_or_409(db, [int(oid)])
                if obligation["status"] not in ("OPEN", "FAILED"):
                    blocked([f"義務 {oid} は状態 {obligation['status']} のため"
                             "バッチに組み入れできません"])
                dims = obligation_dimensions(db, obligation)
                if dims["executable_remaining"] <= 0:
                    blocked([f"義務 {oid} は再送可能額がありません"])
                open_attempt = db.execute(
                    """SELECT id FROM remittance_attempts WHERE tenant_id=?
                       AND obligation_id=? AND result IS NULL""",
                    (TENANT_ID, oid)).fetchone()
                if open_attempt is not None:
                    blocked([f"義務 {oid} には未結果の試行が存在します"
                             "（再生成禁止・§8.3）"])
                picked.append((obligation, dims["executable_remaining"]))
                total += dims["executable_remaining"]
            batch_id = insert(db, actor, "remittance_batches", dict(
                batch_code=f"RB-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-"
                           f"{_uuid_b4.uuid4().hex[:6]}",
                fund_account_id=int(account["id"]),
                file_hash=hashlib.sha256(
                    f"draft:{account['id']}:{transfer_date}:"
                    f"{sorted(int(o['id']) for o, _ in picked)}".encode()
                ).hexdigest(),
                total_amount=total, row_count=len(picked),
                generated_at=datetime.utcnow(), batch_status="DRAFT",
                transfer_date=transfer_date, created_by_user=actor.user_id))
            for idx, (obligation, amount) in enumerate(picked, start=1):
                seq = db.execute(
                    """SELECT COALESCE(MAX(attempt_seq),0) AS m
                       FROM remittance_attempts WHERE tenant_id=?
                         AND obligation_id=?""",
                    (TENANT_ID, obligation["id"])).fetchone()["m"]
                insert(db, actor, "remittance_attempts", dict(
                    obligation_id=int(obligation["id"]),
                    attempt_seq=int(seq) + 1, batch_id=batch_id,
                    attempt_amount=amount, row_no=idx))
                update(db, actor, "remittance_obligations", obligation,
                       {"status": "INSTRUCTED"})
            batch = get(db, "remittance_batches", batch_id)
            digest = batch_content_hash(db, batch)
            update(db, actor, "remittance_batches", batch,
                   {"version_hash": digest})
            audit103(db, actor, "g103.remittance_batches.draft",
                     "remittance_batches", batch_id,
                     note=f"total:{total} rows:{len(picked)}")
            return batch_view103(db, get(db, "remittance_batches", batch_id))
        return write(operation)

    @router.post("/remittance-batches/{row_id}/approve")
    def approve_batch(row_id: int, actor=Depends(executive)):
        def operation(db):
            batch = get(db, "remittance_batches", row_id, lock=True)
            if batch["batch_status"] != "DRAFT":
                conflict(f"状態 {batch['batch_status']} では承認できません")
            if int(batch["created_by_user"]) == actor.user_id:
                invalid("バッチ作成者と承認者は同一人物ではいけません")
            digest = batch_content_hash(db, batch)
            if batch["version_hash"] and batch["version_hash"] != digest:
                conflict("承認後に明細が変化しています（承認拘束違反）")
            update(db, actor, "remittance_batches", batch,
                   {"batch_status": "APPROVED", "approved_by": actor.user_id,
                    "approved_at": datetime.utcnow(), "version_hash": digest})
            audit103(db, actor, "g103.remittance_batches.approve",
                     "remittance_batches", row_id,
                     approval_ref=f"hash:{digest[:16]}",
                     note=f"total:{batch['total_amount']} "
                          f"rows:{batch['row_count']}")
            return batch_view103(db, get(db, "remittance_batches", row_id))
        return write(operation)

    def build_zengin_file(db, batch):
        """Returns (bytes, blockers). Fixed 120-byte records, Shift_JIS,
        CRLF. Any validation failure blocks the whole generation with
        per-line reasons (section 8.3 strict refusal)."""
        account = get(db, "fund_accounts", int(batch["fund_account_id"]))
        blockers = []
        remitter_code = account.get("remitter_code")
        if not remitter_code:
            blockers.append("送金元口座に依頼人コード（remitter_code）が"
                            "登録されていません")
        remitter_name = normalize_kana(account.get("remitter_name_kana"))
        if not remitter_name:
            blockers.append("送金元口座の依頼人カナ名が未登録か、全銀で"
                            "使用できない文字を含みます")
        bank_name = normalize_kana(account.get("bank_name_kana"))
        branch_name = normalize_kana(account.get("branch_name_kana"))
        if not bank_name:
            blockers.append("送金元口座の銀行名（カナ）が未登録か不正です")
        if not branch_name:
            blockers.append("送金元口座の支店名（カナ）が未登録か不正です")
        if not account.get("bank_code") or not account.get("branch_code") \
                or not account.get("bank_account_number"):
            blockers.append("送金元口座の銀行コード/支店コード/口座番号が"
                            "未登録です")
        lines = batch_lines(db, batch["id"])
        records = []
        total = 0
        for line in lines:
            snap = _json_of(line["destination_snapshot"], {}) or {}
            row_no = line["row_no"]
            holder = normalize_kana(snap.get("bank_account_holder"))
            if not holder:
                blockers.append(
                    f"明細 {row_no}（義務 {line['obligation_id']}）: "
                    "受取人カナ名が未登録か使用できない文字を含みます")
            elif _sjis_len(holder) > 30:
                blockers.append(
                    f"明細 {row_no}（義務 {line['obligation_id']}）: "
                    "受取人カナ名が 30 桁を超えています")
            dest_bank = normalize_kana(snap.get("bank_name_kana"))
            dest_branch = normalize_kana(snap.get("branch_name_kana"))
            if not dest_bank:
                blockers.append(
                    f"明細 {row_no}（義務 {line['obligation_id']}）: "
                    "被仕向銀行名（カナ）が未登録か不正です")
            if not dest_branch:
                blockers.append(
                    f"明細 {row_no}（義務 {line['obligation_id']}）: "
                    "被仕向支店名（カナ）が未登録か不正です")
            if not re.fullmatch(r"[0-9]{4}", snap.get("bank_code") or ""):
                blockers.append(
                    f"明細 {row_no}（義務 {line['obligation_id']}）: "
                    "被仕向銀行番号が不正です")
            if not re.fullmatch(r"[0-9]{3}", snap.get("branch_code") or ""):
                blockers.append(
                    f"明細 {row_no}（義務 {line['obligation_id']}）: "
                    "被仕向支店番号が不正です")
            if not re.fullmatch(r"[0-9]{7}",
                                snap.get("bank_account_number") or ""):
                blockers.append(
                    f"明細 {row_no}（義務 {line['obligation_id']}）: "
                    "口座番号の形式が不正です")
            amount = int(line["attempt_amount"] or 0)
            if amount <= 0 or amount > 9999999999:
                blockers.append(
                    f"明細 {row_no}（義務 {line['obligation_id']}）: "
                    "金額が 10 桁を超えています")
            total += amount
            records.append((line, snap, holder, dest_bank, dest_branch))
        if blockers:
            return None, blockers
        if total != int(batch["total_amount"]):
            return None, ["明細合計がバッチ総額と一致しません"
                          "（承認後の明細変更はできません）"]
        if len(lines) > 999999 or total > 999999999999:
            return None, ["合計件数/金額がトレーラー上限を超えています"
                          "（バッチを分割してください）"]
        account_type = "1" if account["bank_account_type"] == "ORDINARY" \
            else "2"
        transfer = batch["transfer_date"]
        out = []
        try:
            header = b"".join([
                _z_field("1", 1), _z_field("21", 2), _z_field("0", 1),
                _z_field(remitter_code, 10, zero=True),
                _z_field(remitter_name, 40),
                _z_field(transfer.strftime("%m%d"), 4),
                _z_field(account["bank_code"], 4),
                _z_field(bank_name, 15),
                _z_field(account["branch_code"], 3),
                _z_field(branch_name, 15),
                _z_field(account_type, 1),
                _z_field(account["bank_account_number"], 7, zero=True),
                _z_field("", 17)])
            out.append(header)
            for line, snap, holder, dest_bank, dest_branch in records:
                dtype = "1" if snap.get("bank_account_type") == "ORDINARY" \
                    else "2"
                customer = f"A{int(line['id']):09d}"
                out.append(b"".join([
                    _z_field("2", 1),
                    _z_field(snap["bank_code"], 4),
                    _z_field(dest_bank, 15),
                    _z_field(snap["branch_code"], 3),
                    _z_field(dest_branch, 15),
                    _z_field("", 4),
                    _z_field(dtype, 1),
                    _z_field(snap["bank_account_number"], 7, zero=True),
                    _z_field(holder, 30),
                    _z_field(str(int(line["attempt_amount"])), 10, zero=True),
                    _z_field("1", 1),
                    _z_field(customer, 10),
                    _z_field("", 10),
                    _z_field("7", 1),
                    _z_field("", 1),
                    _z_field("", 7)]))
            out.append(b"".join([
                _z_field("8", 1),
                _z_field(str(len(lines)), 6, zero=True),
                _z_field(str(total), 12, zero=True),
                _z_field("", 101)]))
            out.append(b"".join([_z_field("9", 1), _z_field("", 119)]))
        except ValueError:
            return None, ["フィールド桁数の検証に失敗しました"]
        for record in out:
            if len(record) != 120:
                return None, [f"レコード長が 120 バイトではありません"
                              f"（{len(record)}）"]
        return b"\r\n".join(out) + b"\r\n", []

    def _storage_dir():
        path = _os.environ.get("ATTACHMENT_STORAGE_DIR", "/app/attachments")
        _os.makedirs(path, exist_ok=True)
        return path

    @router.post("/remittance-batches/{row_id}/generate-file")
    def generate_batch_file(row_id: int, actor=Depends(finance)):
        # RW-8 (M-39): publication crosses the transaction boundary
        # in the safe direction -- the operation writes the file to
        # a TEMP path and records the DB rows; the rename into the
        # published path happens only AFTER write() commits. A
        # commit failure therefore leaves no published file without
        # DB ownership (the temp file is removed), and a failure
        # before commit leaves the batch untouched.
        _publish = {}

        def operation(db):
            if g106_first_month_gate_blocks(db, "remittance_file_generate"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for remittance_file_generate")
            batch = get(db, "remittance_batches", row_id, lock=True)
            if batch["batch_status"] not in ("APPROVED", "GENERATED"):
                conflict(f"状態 {batch['batch_status']} ではファイル生成"
                         "できません（承認済みが必要です）")
            # M-39 / EX-21: generation re-verifies the FULL approved
            # content hash. Anything that changed the approved lines
            # since approval invalidates generation.
            if batch["version_hash"] != batch_content_hash(db, batch):
                conflict("承認内容ハッシュと現在の明細が一致しません"
                         "（承認拘束違反・§8.3）")
            # G1-05 PATCH-03-02 / §3.5 (M-2): EXECUTE gate -- every
            # obligation on the batch is consulted before the bank
            # file is built.
            for _line in batch_lines(db, row_id):
                execution_gate_or_409(db, int(_line["obligation_id"]))
            settlement_block_gate_or_409(
                db, [int(_l["obligation_id"])
                     for _l in batch_lines(db, row_id)])
            content, errs = build_zengin_file(db, batch)
            if errs:
                blocked(errs)
            digest = hashlib.sha256(content).hexdigest()
            if batch["batch_status"] == "GENERATED":
                if digest != batch["file_hash"] or not batch["file_id"]:
                    # Never silently replace the batch's file
                    # reference with different content.
                    conflict("GENERATED 状態で異なるファイルハッシュが"
                             "生成されました（ファイル参照の静默な"
                             "差し替えは禁止・§8.3）。バッチを取消して"
                             "新規作成してください")
                stored = get(db, "stored_files", int(batch["file_id"]))
                spath = _os.path.join(_storage_dir(),
                                      stored["storage_key"])
                if not _os.path.exists(spath):
                    # RW-9 (M-39): PUBLISH RECOVERY. The DB commit
                    # already recorded GENERATED + file_id + the
                    # approved file hash, but the process died (or
                    # the rename failed) after commit and before the
                    # rename landed. The call is re-entrant: the
                    # content is rebuilt from the SAME approved
                    # lines and may be republished ONLY when the
                    # rebuilt digest equals BOTH the batch's
                    # recorded file_hash and the stored file's
                    # recorded sha256 -- the recovery is bound to
                    # the original approval hash and the original
                    # file identity, and can never publish
                    # different content. The republish itself is
                    # deferred to after THIS call's commit via the
                    # same _publish mechanism.
                    if digest != batch["file_hash"] or \
                            digest != stored["sha256"]:
                        conflict("生成済みファイルの復旧再生成が記録"
                                 "された承認ハッシュと一致しません"
                                 "（別内容の復旧発行は禁止・§8.3）")
                    tmp_path = spath + \
                        f".tmp-{_uuid_b4.uuid4().hex[:8]}"
                    with open(tmp_path, "wb") as handle:
                        handle.write(content)
                    _publish["tmp_path"] = tmp_path
                    _publish["path"] = spath
                    audit103(db, actor,
                             "g103.remittance_batches.publish_recovery",
                             "remittance_batches", row_id,
                             note=f"file_hash:{digest[:16]} "
                                  f"file_id:{batch['file_id']}")
                    return {"batch_id": row_id,
                            "file_id": batch["file_id"],
                            "file_hash": digest,
                            "recovered": True}
                with open(spath, "rb") as handle:
                    if hashlib.sha256(handle.read()).hexdigest() != digest:
                        blocked(["生成済みファイルの実ハッシュが記録と"
                                 "一致しません"])
                return {"batch_id": row_id, "file_id": batch["file_id"],
                        "file_hash": digest, "idempotent": True}
            # Failure convergence (M-39, RW-8 boundary form): the
            # bytes land on a TEMP path inside this transaction; the
            # publish rename is deferred until after the DB commit
            # (see the wrapper below), so no failure mode can leave
            # a published file that the database does not own.
            storage_key = f"zengin/{row_id}-{digest[:16]}.txt"
            path = _os.path.join(_storage_dir(), storage_key)
            tmp_path = path + f".tmp-{_uuid_b4.uuid4().hex[:8]}"
            _os.makedirs(_os.path.dirname(path), exist_ok=True)
            try:
                with open(tmp_path, "wb") as handle:
                    handle.write(content)
                file_id = insert(db, actor, "stored_files", dict(
                    storage_key=storage_key,
                    original_name=f"{batch['batch_code']}.txt",
                    mime_type="text/plain", size_bytes=len(content),
                    sha256=digest, uploaded_by=actor.user_id,
                    status="ACTIVE"))
                insert(db, actor, "file_links", dict(
                    file_id=file_id, entity_type="REMITTANCE_BATCH",
                    entity_id=row_id, link_role="EVIDENCE",
                    visibility_class="INTERNAL", linked_by=actor.user_id))
                update(db, actor, "remittance_batches", batch,
                       {"batch_status": "GENERATED", "file_id": file_id,
                        "file_hash": digest, "generated_by": actor.user_id,
                        "generated_at": datetime.utcnow()})
                _publish["tmp_path"] = tmp_path
                _publish["path"] = path
            except Exception:
                if _os.path.exists(tmp_path):
                    _os.remove(tmp_path)
                raise
            audit103(db, actor, "g103.remittance_batches.generate_file",
                     "remittance_batches", row_id,
                     note=f"file_hash:{digest[:16]} rows:{batch['row_count']}")
            return {"batch_id": row_id, "file_id": file_id,
                    "file_hash": digest, "size_bytes": len(content)}
        try:
            result = write(operation)
        except Exception:
            if _publish.get("tmp_path") and \
                    _os.path.exists(_publish["tmp_path"]):
                _os.remove(_publish["tmp_path"])
            raise
        if _publish.get("tmp_path"):
            _os.replace(_publish["tmp_path"], _publish["path"])
        return result

    @router.get("/remittance-batches/{row_id}/file")
    def download_batch_file(row_id: int, request: Request,
                            actor=Depends(executive)):
        """M-39: the single bank-file download entrance. Executive
        only, step-up required (consumed by this request), exposure
        persisted BEFORE the file content is returned (section 8.4
        boundary, same lock as cancel), and the actual file bytes are
        hash-verified against the batch record before delivery. A
        cancelled batch never delivers its file."""
        # B6 module C (M-073): file delivery is an irreversible
        # entrance -- while the first-month gate is closed it is
        # refused before the step-up check is even consulted.
        with connect() as db:
            if g106_first_month_gate_blocks(db, "remittance_file_download"):
                raise HTTPException(
                    403, "E-GATE-CLOSED: first-month gate is closed "
                         "for remittance_file_download")
        if step_up_check is None or not step_up_check(request):
            raise HTTPException(
                403, "銀行ファイルのダウンロードにはステップアップ"
                     "認証が必要です")
        def operation(db):
            batch = get(db, "remittance_batches", row_id, lock=True)
            if batch["batch_status"] == "CANCELLED":
                conflict("取消済みバッチのファイルは交付できません")
            if not batch["file_id"]:
                conflict("ファイルが生成されていません")
            stored = get(db, "stored_files", int(batch["file_id"]))
            if stored["status"] != "ACTIVE":
                conflict("ファイルは無効化されています")
            path = _os.path.join(_storage_dir(), stored["storage_key"])
            if not _os.path.exists(path):
                blocked(["ファイルがストレージに存在しません"])
            with open(path, "rb") as handle:
                content = handle.read()
            actual = hashlib.sha256(content).hexdigest()
            if actual != batch["file_hash"] or \
                    actual != stored["sha256"]:
                blocked(["ファイルの実ハッシュがバッチ記録と一致し"
                         "ません（交付を中止します）"])
            if not batch["exposed_at"]:
                # G1-05 PATCH-03-02 / §3.5 (M-2): EXECUTE gate -- the
                # first delivery is an execution authorization point,
                # so every obligation on the batch is consulted before
                # anything is recorded. Re-downloads after exposure
                # are not gated here.
                for _line in batch_lines(db, row_id):
                    execution_gate_or_409(db, int(_line["obligation_id"]))
                settlement_block_gate_or_409(
                    db, [int(_l["obligation_id"])
                         for _l in batch_lines(db, row_id)])
                # RW-8 (M-38): the FIRST exposure is an execution
                # authorization point -- the sufficiency guard binds
                # before the exposure is recorded.
                check_batch_account_sufficiency(db, batch)
                update(db, actor, "remittance_batches", batch,
                       {"exposed_at": datetime.utcnow(),
                        "exposed_by": actor.user_id})
            audit103(db, actor, "g103.remittance_batches.download",
                     "remittance_batches", row_id,
                     note=f"file_hash:{(batch['file_hash'] or '')[:16]}")
            import base64 as _b64
            return {"file_id": batch["file_id"],
                    "file_hash": batch["file_hash"],
                    "storage_key": stored["storage_key"],
                    "exposed_at": str(batch["exposed_at"] or
                                       datetime.utcnow()),
                    "content_base64": _b64.b64encode(content).decode()}
        return write(operation)

    def _attempt_remaining_occupation(db, attempt):
        """RW-9 (M-38): one attempt's ACTUAL remaining unexecuted
        authorised occupation. The amount already actually executed
        (net ledger cash of the attempt) is no longer occupation --
        it already reduced the ledger balance, so charging it again
        would double-count. A proven NOT_EXECUTED attempt occupies
        nothing. An attempt with no result yet, a partial result,
        or an unresolved UNKNOWN result keeps occupying the
        unexecuted remainder of its authorised amount."""
        amount = int(attempt["attempt_amount"] or 0)
        if attempt["result"] is not None \
                and attempt["result"] != "UNKNOWN":
            # A FINAL result (SUCCEEDED / RETURNED / NOT_EXECUTED /
            # any established outcome) ends the authorisation: the
            # unexecuted remainder of a final attempt is a
            # difference fact (dimension D), not a continuing
            # occupation of the account. Only a not-yet-resulted
            # attempt and an UNRESOLVED UNKNOWN keep occupying
            # their unexecuted remainder (M-38: partial results at
            # batch level, unresolved UNKNOWN, exposed batches).
            return 0
        net = db.execute(
            """SELECT COALESCE(SUM(CASE WHEN direction='OUT'
                        THEN amount ELSE -amount END),0) AS s
               FROM fund_ledger_entries WHERE tenant_id=?
                 AND source_type IN ('remittance_attempt',
                                     'remittance_return')
                 AND source_id=?""",
            (TENANT_ID, int(attempt["id"]))).fetchone()["s"]
        return max(0, amount - int(net))

    def check_batch_account_sufficiency(db, batch):
        """RW-8 (M-38) + RW-9 (M-38): actual payout account
        sufficiency binds at EXECUTION AUTHORIZATION time -- the
        first file exposure or the submit registration -- never at
        obligation generation. The account row is locked (the
        common lock) and its derived ledger balance recomputed
        in-transaction. RW-9: occupations are derived from each
        attempt's ACTUAL remaining unexecuted authorised amount
        (partial results, unresolved UNKNOWN and already-exposed
        batches included), not from batch totals by status, and
        amounts already booked in the ledger are not charged twice.
        This batch's own charge is its attempts' remaining
        occupation on the same basis."""
        account = get(db, "fund_accounts",
                      int(batch["fund_account_id"]), lock=True)
        balance = derived_balance(db, int(account["id"]))[
            "ledger_balance"]
        others = 0
        for other in db.execute(
                """SELECT * FROM remittance_batches WHERE tenant_id=?
                     AND fund_account_id=? AND id<>?
                     AND (batch_status IN ('GENERATED','SUBMITTED',
                                           'RESULT_RECORDED',
                                           'PARTIALLY_UNKNOWN')
                          OR exposed_at IS NOT NULL)
                     AND batch_status<>'CANCELLED'""",
                (TENANT_ID, int(account["id"]),
                 int(batch["id"]))).fetchall():
            for line in batch_lines(db, int(other["id"])):
                others += _attempt_remaining_occupation(db, line)
        own = 0
        for line in batch_lines(db, int(batch["id"])):
            own += _attempt_remaining_occupation(db, line)
        if balance - int(others) < int(own):
            blocked([f"送金元口座の実残高が不足しています"
                     f"（残高 {balance} 円・他バッチ占有 "
                     f"{int(others)} 円・本バッチ "
                     f"{int(own)} 円）。実行授権（ファイル交付・"
                     "提出登記）の前に口座への資金手当てが必要です"
                     "（§8.4・M-38 拘束時点裁決）"])

    @router.post("/remittance-batches/{row_id}/submit")
    def submit_batch(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("bank_reference",))
        def operation(db):
            if g106_first_month_gate_blocks(db, "remittance_submit"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for remittance_submit")
            batch = get(db, "remittance_batches", row_id, lock=True)
            if batch["batch_status"] != "GENERATED":
                conflict(f"状態 {batch['batch_status']} では提出登記できません")
            # M-39: submission re-verifies the approved content hash
            # and the actual file hash before anything is registered
            # as submitted to the bank.
            if batch["version_hash"] != batch_content_hash(db, batch):
                conflict("承認内容ハッシュと現在の明細が一致しません"
                         "（承認拘束違反・§8.3）")
            # G1-05 PATCH-03-02 / §3.5 (M-2): EXECUTE gate -- submit
            # registration consults every obligation on the batch.
            for _line in batch_lines(db, row_id):
                execution_gate_or_409(db, int(_line["obligation_id"]))
            settlement_block_gate_or_409(
                db, [int(_l["obligation_id"])
                     for _l in batch_lines(db, row_id)])
            # RW-8 (M-38): submit IS the execution authorization --
            # the account sufficiency guard binds here.
            check_batch_account_sufficiency(db, batch)
            stored = get(db, "stored_files", int(batch["file_id"]))
            spath = _os.path.join(_storage_dir(), stored["storage_key"])
            if not _os.path.exists(spath):
                blocked(["ファイルがストレージに存在しません"])
            with open(spath, "rb") as handle:
                if hashlib.sha256(handle.read()).hexdigest() != \
                        batch["file_hash"]:
                    blocked(["ファイルの実ハッシュがバッチ記録と"
                             "一致しません（提出登記を中止します）"])
            now = datetime.utcnow()
            # PATCH-04-04 handover point: submit is the single point
            # just before the external irreversible act; the guard
            # revalidation above ran under the guard-row locks, and
            # the non-duplicable execution identity is persisted in
            # this same transaction (UNIQUE per batch).
            update(db, actor, "remittance_batches", batch,
                   {"batch_status": "SUBMITTED", "submitted_at": now,
                    "submitted_by": actor.user_id,
                    "execution_handover_id":
                        batch["execution_handover_id"] or
                        f"HOV-BATCH-{row_id}-"
                        f"{(batch['file_hash'] or '')[:16]}"})
            for line in batch_lines(db, row_id):
                attempt = get(db, "remittance_attempts", int(line["id"]),
                              lock=True)
                update(db, actor, "remittance_attempts", attempt,
                       {"submitted_at": now})
            audit103(db, actor, "g103.remittance_batches.submit",
                     "remittance_batches", row_id,
                     ref=values.get("bank_reference"),
                     note="銀行への提出登記（§8.4）")
            return batch_view103(db, get(db, "remittance_batches", row_id))
        return write(operation)

    @router.post("/remittance-batches/{row_id}/cancel")
    def cancel_batch(row_id: int, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("reason",), required=("reason",))
        def operation(db):
            batch = get(db, "remittance_batches", row_id, lock=True)
            if batch["batch_status"] in ("SUBMITTED", "RESULT_RECORDED",
                                          "CANCELLED"):
                conflict(f"状態 {batch['batch_status']} では取消できません")
            if batch["exposed_at"]:
                # Section 8.4 / EX-21: an exposed file can never be
                # cancelled as "not executed"; occupancy is released
                # only against hard evidence, via result processing.
                blocked(["ファイルが既に交付（ダウンロード）されているため"
                         "取消できません（RESULT_PENDING）。占有の解放には"
                         "未提出/未実行の確かな証拠による結果処理が必要です"])
            for line in batch_lines(db, row_id):
                attempt = get(db, "remittance_attempts", int(line["id"]),
                              lock=True)
                db.execute(
                    "DELETE FROM remittance_attempts WHERE tenant_id=? AND id=?",
                    (TENANT_ID, attempt["id"]))
                obligation = get(db, "remittance_obligations",
                                 int(line["obligation_id"]), lock=True)
                update(db, actor, "remittance_obligations", obligation,
                       {"status": "OPEN"})
            if batch["file_id"]:
                stored = get(db, "stored_files", int(batch["file_id"]),
                             lock=True)
                update(db, actor, "stored_files", stored,
                       {"status": "DELETED"})
            update(db, actor, "remittance_batches", batch,
                   {"batch_status": "CANCELLED", "file_id": None})
            audit103(db, actor, "g103.remittance_batches.cancel",
                     "remittance_batches", row_id,
                     note=f"明細は DRAFT へ戻りました: {values['reason']}")
            return {"batch_id": row_id, "status": "CANCELLED",
                    "lines_returned_to_draft": True}
        return write(operation)

    @router.get("/remittance-batches", dependencies=[Depends(account_read)])
    def list_batches103():
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM remittance_batches WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,)).fetchall()
            return {"items": [batch_view103(db, r) for r in rows],
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.get("/remittance-batches/{row_id}",
                dependencies=[Depends(account_read)])
    def get_batch103(row_id: int):
        with connect() as db:
            return batch_view103(db, get(db, "remittance_batches", row_id))

    # ---- zengin fixed-length parser (results + section 3.1 reuse) -----
    def parse_zengin_records(raw_bytes):
        """Shared fixed-length parser: returns (header, data_records).
        Each record must be exactly 120 bytes in Shift_JIS."""
        text = raw_bytes.decode("shift_jis")
        records = []
        for chunk in text.replace("\r\n", "\n").split("\n"):
            if chunk == "":
                continue
            encoded = chunk.encode("shift_jis")
            if len(encoded) != 120:
                raise ValueError(
                    f"固定長レコードが 120 バイトではありません（{len(encoded)}）")
            records.append(chunk)
        header = None
        data = []
        trailer = None
        for record in records:
            kind = record[0]
            if kind == "1":
                header = {"remitter_code": record[3:13].strip(),
                          "transfer_mmdd": record[53:57],
                          "bank_code": record[57:61],
                          "branch_code": record[76:79],
                          "account_number": record[95:102]}
            elif kind == "2":
                data.append({
                    "bank_code": record[1:5],
                    "branch_code": record[20:23],
                    "account_number": record[43:50],
                    "payee_name": record[50:80].strip(),
                    "amount": int(record[80:90]),
                    "customer_code1": record[91:101].strip(),
                    "customer_code2": record[101:111].strip(),
                    "result_mark": record[112]})
            elif kind == "8":
                trailer = {"count": int(record[1:7]),
                           "total": int(record[7:19])}
        if trailer is not None:
            if trailer["count"] != len(data) or \
                    trailer["total"] != sum(d["amount"] for d in data):
                raise ValueError("トレーラー合計が明細と一致しません")
        return header, data

    def zengin_raw_records(raw_bytes):
        """Raw 120-byte record strings of a zengin file, in file order
        (header / data / trailer), for the evidence layer (B5)."""
        text = raw_bytes.decode("shift_jis")
        return [chunk for chunk in
                text.replace("\r\n", "\n").split("\n") if chunk != ""]

    def zengin_statement_rows(raw_bytes, direction="IN"):
        """Section 3.1 adapter: zengin data records as statement rows
        (counterparty name as-is, customer code 1 as the bank ref).
        The statement-import pipeline (B5) reads a fixed-length
        incoming-transfer detail file, so its rows are IN; the
        remittance-result path keeps using parse_zengin_records
        directly and is unaffected."""
        _header, data = parse_zengin_records(raw_bytes)
        today = _today_jst()
        rows = []
        for record in data:
            mmdd = (_header or {}).get("transfer_mmdd") or \
                today.strftime("%m%d")
            value_date = date(today.year, int(mmdd[:2]), int(mmdd[2:]))
            rows.append({
                "transaction_date": value_date, "value_date": value_date,
                "direction": direction, "amount": record["amount"],
                "counterparty_name": record["payee_name"],
                "description": "振込入金明細（全銀固定長）",
                "bank_transaction_ref": record["customer_code1"] or None,
                "balance_after": None,
                "account_number": record["account_number"] or None,
                "row_hash": hashlib.sha256(
                    f"zengin|{value_date}|{direction}|{record['amount']}|"
                    f"{record['customer_code1']}".encode()).hexdigest()})
        return rows

    # ---- section 8.5: result intake ------------------------------------
    RESULT_MARK_MAP = {"1": "SUCCEEDED", "2": "NOT_EXECUTED",
                       "3": "RETURNED", "9": "UNKNOWN"}

    # ---- FIX-P WS-P2 (F-X4-03, P-3 form a): UNKNOWN guard linkage ----
    # Result registration that finalises an attempt as UNKNOWN must, in
    # the SAME transaction, generate the two artifacts the consumer
    # side already counts (g103 first-month gate, g106 d_blocking_count,
    # rental.py entrance references): an ACTIVE execution_block with
    # reason REMITTANCE_UNKNOWN_UNVERIFIED (idempotent, actor SYSTEM =
    # set_by None, the g105 set_execution_block / g106 OPENING
    # semantics) and a BLOCKING operation_case bound to the obligation.
    # Final qualification of that UNKNOWN (SUCCEEDED / NOT_EXECUTED /
    # RETURNED) releases the block and progresses the case to RESOLVED
    # with a disposition record, in the same transaction. Registration
    # itself is never blocked; consumers are untouched.
    def fixp_unknown_block(db, actor, obligation_id, basis_ref):
        existing = db.execute(
            """SELECT * FROM execution_blocks WHERE tenant_id=?
               AND obligation_id=? AND reason=?
               AND status='ACTIVE'""",
            (TENANT_ID, obligation_id,
             "REMITTANCE_UNKNOWN_UNVERIFIED")).fetchone()
        if existing is not None:
            return existing
        row_id = insert(db, actor, "execution_blocks", dict(
            block_id=db.execute(
                "SELECT COALESCE(MAX(block_id),0)+1 AS n FROM "
                "execution_blocks WHERE tenant_id=?",
                (TENANT_ID,)).fetchone()["n"],
            obligation_id=int(obligation_id),
            reason="REMITTANCE_UNKNOWN_UNVERIFIED", status="ACTIVE",
            basis_ref=basis_ref, set_by=None, set_at=datetime.utcnow(),
            released_by=None, released_at=None, release_reason=None,
            successor_obligation_id=None, created_actor_type="SYSTEM"))
        return get(db, "execution_blocks", row_id)

    def fixp_unknown_case(db, actor, obligation_id):
        existing = db.execute(
            """SELECT * FROM operation_cases WHERE tenant_id=?
               AND case_type='POST_UNKNOWN'
               AND ref_object_type='REMITTANCE_OBLIGATION'
               AND ref_object_id=?
               AND status IN ('OPEN', 'IN_PROGRESS', 'ESCALATED')
               ORDER BY id LIMIT 1""",
            (TENANT_ID, int(obligation_id))).fetchone()
        if existing is not None:
            return existing
        code_base = f"UNK-{int(obligation_id)}"
        code = code_base
        suffix = 1
        while db.execute(
                """SELECT 1 FROM operation_cases
                   WHERE tenant_id=? AND case_code=?""",
                (TENANT_ID, code)).fetchone() is not None:
            suffix += 1
            code = f"{code_base}-{suffix}"
        row_id = insert(db, actor, "operation_cases", dict(
            case_code=code, case_type="POST_UNKNOWN",
            ref_object_type="REMITTANCE_OBLIGATION",
            ref_object_id=int(obligation_id),
            owner_user_id=actor.user_id, due_date=None, status="OPEN",
            closure_basis=None, go_live_impact="BLOCKING",
            customer_confirmation=None))
        audit103(db, actor, "g103.operation_cases.post_unknown_opened",
                 "operation_cases", row_id,
                 ref=f"obligation:{int(obligation_id)}",
                 note="FIX-P WS-P2: UNKNOWN result registered")
        return get(db, "operation_cases", row_id)

    def fixp_unknown_sync(db, actor, obligation, prior_result, result,
                          evidence_id):
        obligation_id = int(obligation["id"])
        if result == "UNKNOWN":
            fixp_unknown_block(db, actor, obligation_id,
                               f"evidence:{evidence_id}")
            fixp_unknown_case(db, actor, obligation_id)
            return
        if prior_result == "UNKNOWN" and result in (
                "SUCCEEDED", "NOT_EXECUTED", "RETURNED"):
            basis = (f"FIX-P WS-P2: UNKNOWN finally qualified as "
                     f"{result} (evidence {evidence_id})")
            block = db.execute(
                """SELECT * FROM execution_blocks WHERE tenant_id=?
                   AND obligation_id=? AND reason=?
                   AND status='ACTIVE'""",
                (TENANT_ID, obligation_id,
                 "REMITTANCE_UNKNOWN_UNVERIFIED")).fetchone()
            if block is not None:
                update(db, actor, "execution_blocks", block, dict(
                    status="RELEASED", released_by=None,
                    released_at=datetime.utcnow(),
                    release_reason=basis))
            case = db.execute(
                """SELECT * FROM operation_cases WHERE tenant_id=?
                   AND case_type='POST_UNKNOWN'
                   AND ref_object_type='REMITTANCE_OBLIGATION'
                   AND ref_object_id=?
                   AND status IN ('OPEN', 'IN_PROGRESS', 'ESCALATED')
                   ORDER BY id LIMIT 1""",
                (TENANT_ID, obligation_id)).fetchone()
            if case is not None:
                update(db, actor, "operation_cases", case, dict(
                    status="RESOLVED", closure_basis=basis))
                audit103(db, actor,
                         "g103.operation_cases.post_unknown_resolved",
                         "operation_cases", int(case["id"]),
                         ref=f"obligation:{obligation_id}", note=basis)

    def apply_result_line(db, actor, attempt, result, actual_amount,
                          value_date, bank_reference, debit_confirmed,
                          evidence_id, extra_debit=False,
                          debit_amount=None):
        obligation = get(db, "remittance_obligations",
                         int(attempt["obligation_id"]), lock=True)
        # RW-7 (M-05-R2): a frozen obligation still RECORDS real bank
        # facts. Freezing blocks new execution authorization (batch
        # draft / resend check frozen_at themselves); it must never
        # make a real debit or return un-recordable.
        if obligation["status"] == "CANCELLED":
            blocked([f"義務 {obligation['id']} は取消済みのため結果を"
                     "登記できません"])
        # M-05: a real bank debit is identified by its bank fact
        # identity (bank reference when the bank supplies one; the
        # attempt-level fallback otherwise) -- NEVER by attempt id
        # alone when a distinguishing reference exists. Several
        # evidence lines may point at the same fact; a different
        # reference is a different real debit of the same attempt.
        fact_ref = (f"bankref:{bank_reference}" if bank_reference
                    else f"attempt:{attempt['id']}")
        seq = db.execute(
            """SELECT COALESCE(MAX(line_seq),0) AS m FROM bank_evidence_lines
               WHERE tenant_id=? AND evidence_id=?""",
            (TENANT_ID, evidence_id)).fetchone()["m"]
        line_id = insert(db, actor, "bank_evidence_lines", dict(
            evidence_id=evidence_id, line_seq=int(seq) + 1,
            bank_reference=bank_reference, attempt_id=int(attempt["id"]),
            result=result, actual_amount=int(actual_amount),
            bank_value_date=value_date,
            accounting_month=_month_of(_today_jst()),
            bank_fund_fact_ref=fact_ref))
        amount = int(attempt["attempt_amount"] or 0)
        account_id = obligation["fund_account_id"]
        contract_id = db.execute(
            """SELECT management_contract_id FROM owner_settlements
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, obligation["settlement_id"])).fetchone()
        contract_id = contract_id["management_contract_id"] \
            if contract_id else None
        # RW-9 (M-05): the actual DEBIT and the actual ARRIVAL are
        # independent evidence quantities. actual_amount remains the
        # ARRIVAL (what the payee received / the SUCCEEDED line's
        # established amount); debit_amount, when the bank evidence
        # carries it, is the amount that actually left the account.
        # The OUT ledger entry books the DEBIT fact; the two are
        # never silently conflated into one shared actual_amount.
        _debit = int(debit_amount) if debit_amount is not None \
            else int(actual_amount)
        if result in ("SUCCEEDED", "UNKNOWN") and debit_confirmed \
                and account_id:
            # One OUT per REAL debit fact (M-05): a line pointing at
            # an already-booked fact updates evidence only; a line
            # carrying a NEW fact books its own OUT at its actual
            # amount, after which the section 8.7 overrun detection
            # freezes the obligation.
            fact_group = f"remit-debit:{attempt['id']}:{fact_ref}"
            existing = None
            if bank_reference:
                # RW-7 (M-05-R2) + RW-8 (M-05): the bank fact identity
                # does NOT contain the attempt id -- the same bank
                # reference reported against another attempt is the
                # same real debit, never a second OUT. The match is
                # anchored on the full ':bankref:{ref}' segment with
                # LIKE wildcards in the reference escaped, so a
                # longer reference merely ENDING in the same
                # characters can never alias this fact.
                _esc = fact_ref.replace("!", "!!").replace(
                    "%", "!%").replace("_", "!_")
                existing = db.execute(
                    """SELECT id FROM fund_ledger_entries
                       WHERE tenant_id=?
                         AND source_type='remittance_attempt'
                         AND direction='OUT'
                         AND transaction_group_id LIKE ?
                         ESCAPE '!'""",
                    (TENANT_ID, f"%:{_esc}")).fetchone()
            if existing is None:
                existing = db.execute(
                    """SELECT id FROM fund_ledger_entries WHERE tenant_id=?
                       AND source_type='remittance_attempt' AND source_id=?
                       AND direction='OUT' AND transaction_group_id=?""",
                    (TENANT_ID, attempt["id"], fact_group)).fetchone()
            # RW-9 (M-05): an UNREFERENCED debit is its own fund
            # fact (account-namespace row identity). A later
            # REFERENCED line is NEVER merged into it merely
            # because the amounts are equal -- two equal-amount
            # debits are two facts until the bank identity itself
            # (the reference) says otherwise. The former
            # amount-equality annotation match is removed.
            if existing is None and bank_reference \
                    and attempt["result"] == "UNKNOWN":
                # RW-9 (M-05) qualification binding: a REFERENCED
                # line that settles THIS attempt's pending UNKNOWN
                # result (the section 8.5 transition matrix above
                # admits it only as an executive act on final
                # evidence) is the SAME debit acquiring its bank
                # identity. The binding is the attempt's pending
                # state, never amount equality: the provisional
                # entry booked under the attempt-level fallback
                # identity is rebound to the bank fact identity and
                # its amount finalised to the evidence debit; no
                # second OUT is written. A referenced line arriving
                # when the attempt is NOT pending-UNKNOWN is a
                # different real debit and books its own OUT below.
                _fb = db.execute(
                    """SELECT id, amount FROM fund_ledger_entries
                       WHERE tenant_id=?
                         AND source_type='remittance_attempt'
                         AND source_id=? AND direction='OUT'
                         AND transaction_group_id=?""",
                    (TENANT_ID, attempt["id"],
                     f"remit-debit:{attempt['id']}"
                     f":attempt:{attempt['id']}")).fetchone()
                if _fb is not None:
                    db.execute(
                        """UPDATE fund_ledger_entries
                           SET transaction_group_id=?, amount=?
                           WHERE tenant_id=? AND id=?""",
                        (fact_group, _debit, TENANT_ID, _fb["id"]))
                    existing = _fb
            if existing is None:
                first_debit = db.execute(
                    """SELECT id FROM fund_ledger_entries WHERE tenant_id=?
                       AND source_type='remittance_attempt' AND source_id=?
                       AND direction='OUT'""",
                    (TENANT_ID, attempt["id"])).fetchone() is None
                ledger103(db, actor, account_id=int(account_id),
                          contract_id=contract_id, category="OWNER_RENT",
                          entry_type="REMITTANCE", direction="OUT",
                          # RW-8 (M-05): each REAL debit books its own
                          # ACTUAL amount. The former max(attempt,
                          # actual) silently re-booked the attempt
                          # amount for every later, smaller debit of
                          # the same attempt (attempt 40,000 with
                          # actuals 45,000 + 5,000 was booked as
                          # 45,000 + 40,000 instead of 50,000 total).
                          amount=_debit,
                          posting=value_date or _today_jst(),
                          source_type="remittance_attempt",
                          source_id=int(attempt["id"]),
                          group=fact_group,
                          accounting_month=_month_of(_today_jst()))
        if result == "NOT_EXECUTED" and attempt["result"] == "UNKNOWN" \
                and account_id:
            # RW-7 (M-06-R2): qualifying UNKNOWN as NOT_EXECUTED does
            # NOT prove the bank returned the debit. No IN entry is
            # fabricated: the still-unreversed real debit is carried
            # as an OPEN difference (dimension D) until REAL return
            # evidence arrives, so conservation is stated on real
            # facts only.
            prior_out = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS s
                   FROM fund_ledger_entries WHERE tenant_id=?
                     AND source_type='remittance_attempt' AND source_id=?
                     AND direction='OUT'""",
                (TENANT_ID, attempt["id"])).fetchone()["s"]
            prior_back = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS s
                   FROM fund_ledger_entries WHERE tenant_id=?
                     AND source_type='remittance_return' AND source_id=?
                     AND direction='IN'""",
                (TENANT_ID, attempt["id"])).fetchone()["s"]
            unreversed = int(prior_out) - int(prior_back)
            if unreversed > 0:
                insert(db, actor, "remittance_differences", dict(
                    obligation_id=int(obligation["id"]),
                    attempt_id=int(attempt["id"]), amount=unreversed,
                    kind="UNKNOWN_DEBIT_UNRESOLVED", status="OPEN",
                    evidence_ref=f"evidence_line:{line_id}"))
        if result == "RETURNED" and account_id:
            arrived = int(actual_amount)
            if arrived > amount:
                blocked([f"返戻到着額 {arrived} が試行額 {amount} を"
                         "超えています（到着した金額までしか回収できません）"])
            ledger103(db, actor, account_id=int(account_id),
                      contract_id=contract_id, category="OWNER_RENT",
                      entry_type="REMITTANCE_RETURN", direction="IN",
                      amount=arrived, posting=value_date or _today_jst(),
                      source_type="remittance_return",
                      source_id=int(attempt["id"]),
                      group=f"remit-return:{attempt['id']}:{fact_ref}",
                      accounting_month=_month_of(_today_jst()))
            shortfall = amount - arrived
            if shortfall > 0:
                insert(db, actor, "remittance_differences", dict(
                    obligation_id=int(obligation["id"]),
                    attempt_id=int(attempt["id"]), amount=shortfall,
                    kind="RETURN_SHORTFALL", status="OPEN",
                    evidence_ref=f"evidence_line:{line_id}"))
        if result == "SUCCEEDED" and not extra_debit:
            cash_shortfall = max(0, _debit - int(actual_amount))
            undisbursed = max(0, amount - _debit)
            total_shortfall = cash_shortfall + undisbursed
            if total_shortfall:
                evidence_ref = f"evidence_line:{line_id}"
                difference_id = insert(db, actor, "remittance_differences", dict(
                    obligation_id=int(obligation["id"]),
                    attempt_id=int(attempt["id"]), amount=total_shortfall,
                    kind="ARRIVAL_SHORTFALL", status="OPEN",
                    evidence_ref=evidence_ref))
                audit103(db, actor, "g103.remittance_differences.register",
                         "remittance_differences", difference_id, ref=evidence_ref,
                         note={"cash_shortfall": cash_shortfall,
                               "undisbursed": undisbursed})
        fresh_attempt = get(db, "remittance_attempts", int(attempt["id"]))
        update(db, actor, "remittance_attempts", fresh_attempt,
               {"result": result, "evidence_id": evidence_id,
                "bank_debit_date": value_date,
                "accounting_month": _month_of(_today_jst())})
        dims = refresh_obligation_status(db, actor, obligation)
        fixp_unknown_sync(db, actor, obligation, attempt["result"],
                          result, evidence_id)
        return {"attempt_id": int(attempt["id"]), "result": result,
                "dimensions": dims}

    @router.post("/remittance-results/import", status_code=201)
    def import_results(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("evidence_type", "lines",
                                   "content_base64", "file_id"),
                         required=("evidence_type",))
        if values["evidence_type"] not in (
                "BANK_RESULT_FILE", "RETURN_NOTICE", "MANUAL_CONFIRMATION"):
            invalid("evidence_type が正しくありません")
        raw_lines = values.get("lines")
        if raw_lines is None and values.get("content_base64"):
            import base64 as _b64
            raw = _b64.b64decode(values["content_base64"])
            _header, data = parse_zengin_records(raw)
            raw_lines = []
            for record in data:
                code = record["customer_code1"]
                if not code.startswith("A") or not code[1:].isdigit():
                    blocked([f"顧客コード1 {code} から試行を特定できません"])
                mapped = RESULT_MARK_MAP.get(record["result_mark"],
                                             "UNKNOWN")
                raw_lines.append({
                    "attempt_id": int(code[1:]),
                    "result": mapped,
                    "actual_amount": 0 if mapped == "NOT_EXECUTED"
                    else record["amount"],
                    "debit_confirmed": record["result_mark"] in ("1", "9")})
        if not isinstance(raw_lines, list) or not raw_lines:
            invalid("lines は 1 件以上の配列で指定してください")
        lines_direct = values.get("lines") is not None
        def operation(db):
            # M-09: period locks FIRST (actual accounting months =
            # today's accounting month plus each line's bank value
            # month), before any attempt/entity row is locked.
            lock_months = {_month_of(_today_jst())}
            for raw in raw_lines:
                if raw.get("bank_value_date"):
                    lock_months.add(_month_of(_check_date(
                        raw["bank_value_date"], "bank_value_date")))
            lock_periods(db, sorted(lock_months),
                         scope="remittance_result")
            stored_row = None
            if values.get("file_id") is not None:
                if not _is_int(values["file_id"]):
                    invalid("file_id が正しくありません")
                stored_row = get(db, "stored_files",
                                 int(values["file_id"]))
            # B7 S-03 (DEFERRED_SPECIAL_BATCH S-03): a lines-direct
            # import that attaches a file must BIND to it -- the
            # file's registered hash is verified against the physical
            # bytes and the declared lines must equal the lines parsed
            # from the file (zengin result records; the same
            # derivation as the content_base64 path). The file hash
            # and the parsed-line fingerprint are recorded in the
            # envelope (summary / external_reference). When the file
            # cannot bind (unreadable, hash mismatch, unparseable, or
            # the declared lines differ), the envelope is forced down
            # to MANUAL_CONFIRMATION and every line then requires a
            # bank_reference (see the per-line check below). The
            # content_base64 path is untouched: its lines are derived
            # from the file bytes by construction.
            effective_type = values["evidence_type"]
            binding_summary = {}
            binding_ref = None
            if lines_direct and stored_row is not None:
                bound = False
                file_sha = None
                lines_fp = None
                try:
                    _path = _os.path.join(_storage_dir(),
                                          stored_row["storage_key"])
                    with open(_path, "rb") as _handle:
                        _content = _handle.read()
                    file_sha = hashlib.sha256(_content).hexdigest()
                    if file_sha == stored_row["sha256"]:
                        _header, _data = parse_zengin_records(_content)
                        _derived = []
                        for _record in _data:
                            _code = _record["customer_code1"]
                            if not _code.startswith("A") or \
                                    not _code[1:].isdigit():
                                raise ValueError("customer code")
                            _mapped = RESULT_MARK_MAP.get(
                                _record["result_mark"], "UNKNOWN")
                            _derived.append({
                                "attempt_id": int(_code[1:]),
                                "result": _mapped,
                                "actual_amount": 0
                                if _mapped == "NOT_EXECUTED"
                                else _record["amount"],
                                "debit_confirmed":
                                _record["result_mark"] in ("1", "9")})

                        def _norm(_line):
                            _amt = _line.get("actual_amount")
                            if _amt is None:
                                _amt = 0
                            _dc = _line.get("debit_confirmed")
                            if _dc is None:
                                _dc = _line.get("result") == "SUCCEEDED"
                            return {"attempt_id": _line.get("attempt_id"),
                                    "result": _line.get("result"),
                                    "actual_amount": _amt,
                                    "debit_confirmed": _dc}

                        _canon = sorted(
                            json.dumps(d, sort_keys=True)
                            for d in _derived)
                        if len(_derived) == len(raw_lines) and \
                                _canon == sorted(
                                    json.dumps(_norm(l), sort_keys=True)
                                    for l in raw_lines
                                    if isinstance(l, dict)):
                            bound = True
                            lines_fp = hashlib.sha256(
                                "|".join(_canon).encode()).hexdigest()
                except Exception:
                    bound = False
                if bound:
                    binding_summary = {
                        "evidence_binding": "FILE_PARSE_BOUND",
                        "file_sha256": file_sha,
                        "lines_fingerprint": lines_fp}
                    binding_ref = (f"file:{int(values['file_id'])}"
                                   f":sha256:{lines_fp[:32]}")
                else:
                    effective_type = "MANUAL_CONFIRMATION"
                    binding_summary = {
                        "evidence_binding":
                        "FORCED_MANUAL_CONFIRMATION",
                        "declared_evidence_type":
                        values["evidence_type"]}
            evidence_id = insert(db, actor, "bank_evidences", dict(
                evidence_type=effective_type,
                file_id=values.get("file_id"),
                recorded_by=actor.user_id, recorded_at=datetime.utcnow(),
                summary=json.dumps({"lines": len(raw_lines),
                                    **binding_summary}),
                external_reference=binding_ref, bank_account_ref=None,
                amount=None, evidence_date=None, notes=None))
            applied = []
            for raw in raw_lines:
                if not isinstance(raw, dict) or \
                        not _is_int(raw.get("attempt_id")):
                    invalid("lines の attempt_id は整数で指定してください")
                attempt = get(db, "remittance_attempts",
                              int(raw["attempt_id"]), lock=True)
                result = raw.get("result")
                if result not in ("SUCCEEDED", "NOT_EXECUTED", "RETURNED",
                                  "UNKNOWN"):
                    invalid(f"result {result} が正しくありません")
                # M-05: strict types -- a coerced flag or a string
                # amount is not bank evidence.
                if raw.get("actual_amount") is not None and \
                        not _is_int(raw["actual_amount"]):
                    invalid("actual_amount は整数で指定してください")
                if raw.get("debit_confirmed") is not None and \
                        type(raw["debit_confirmed"]) is not bool:
                    invalid("debit_confirmed は真偽値で指定してください")
                actual_amount = raw.get("actual_amount")
                if actual_amount is None:
                    if result in ("SUCCEEDED", "RETURNED"):
                        invalid(f"{result} の actual_amount は必須です")
                    actual_amount = 0
                # RW-9 (M-05): independent debit evidence.
                if raw.get("debit_amount") is not None and \
                        not _is_int(raw["debit_amount"]):
                    invalid("debit_amount は整数で指定してください")
                debit_amount = raw.get("debit_amount")
                if debit_amount is not None and debit_amount < 0:
                    invalid("debit_amount は 0 以上で指定してください")
                debit_confirmed = raw.get("debit_confirmed")
                if debit_confirmed is None:
                    debit_confirmed = result == "SUCCEEDED"
                attempt_amount = int(attempt["attempt_amount"] or 0)
                if actual_amount < 0:
                    invalid("actual_amount は 0 以上で指定してください")
                if result == "SUCCEEDED":
                    if not debit_confirmed:
                        blocked(["SUCCEEDED には出帳が確認された最終成功"
                                 "証拠が必要です（出帳未確認では履行を"
                                 "登記できません・§8.5）"])
                    if actual_amount == 0 and not debit_amount:
                        invalid("SUCCEEDED の到着額が 0 の場合、確認済みの"
                                "正の出帳額（debit_amount）が必要です")
                    if debit_amount is not None and debit_amount < actual_amount:
                        invalid("debit_amount は到着額以上で指定してください")
                    # RW-7 (M-05-R2): an actual debit ABOVE the
                    # attempt amount is a real bank fact and is
                    # recorded as such; section 8.7 overrun detection
                    # freezes the obligation. Refusing the import
                    # would falsify the bank record.
                elif result == "NOT_EXECUTED":
                    if debit_confirmed or actual_amount != 0:
                        blocked(["NOT_EXECUTED は出帳なし"
                                 "（actual_amount=0）の証拠でのみ"
                                 "登記できます"])
                elif result == "UNKNOWN":
                    # RW-7 (M-06-R2): UNKNOWN with NO confirmed debit
                    # (actual_amount=0, debit unconfirmed) is a lawful
                    # state -- the result is simply not yet known.
                    if debit_confirmed and actual_amount <= 0:
                        invalid("UNKNOWN の actual_amount は 1 以上で"
                                "指定してください")
                    if not debit_confirmed and actual_amount != 0:
                        invalid("UNKNOWN で出帳未確認の場合は"
                                "actual_amount=0 で指定してください")
                elif result == "RETURNED":
                    if actual_amount <= 0 or \
                            actual_amount > attempt_amount:
                        invalid("RETURNED の actual_amount は試行額の"
                                "範囲内で指定してください")
                # B7 S-03: in the lines-direct path a
                # MANUAL_CONFIRMATION envelope (declared as such, or
                # forced down by an unbindable attached file) requires
                # a bank_reference on EVERY line -- the former
                # "and no file_id" escape is removed for this path.
                # The content_base64 path keeps the former rule.
                if lines_direct:
                    if effective_type == "MANUAL_CONFIRMATION" \
                            and not raw.get("bank_reference"):
                        blocked(["手動確認の証拠には各行に銀行参照"
                                 "（bank_reference）が必要です"
                                 "（lines 直伝路径では file_id の有無を"
                                 "問わず無条件）"])
                elif values["evidence_type"] == "MANUAL_CONFIRMATION" \
                        and not raw.get("bank_reference") \
                        and not values.get("file_id"):
                    blocked(["手動確認の証拠には銀行参照"
                             "（bank_reference）または証拠ファイルが"
                             "必要です"])
                # Transition matrix (section 8.5): evidence never
                # silently overwrites an established result.
                extra_debit = False
                current = attempt["result"]
                if current is not None:
                    if current == "UNKNOWN" and result != "UNKNOWN":
                        # R1c / M-05: qualifying an UNKNOWN attempt is
                        # a real executive act on final evidence --
                        # never a finance-side or automatic step.
                        if role_of(actor) != "executive":
                            blocked(["UNKNOWN の定性は executive が最終"
                                     "証拠に基づいて行います（finance の"
                                     "登記や自動定性はしません・§8.7）"])
                        if not raw.get("bank_reference") \
                                and not values.get("file_id") \
                                and not values.get("content_base64"):
                            blocked(["UNKNOWN の定性には銀行参照等の"
                                     "最終証拠が必要です"])
                    elif current == "SUCCEEDED" and result == "RETURNED":
                        pass
                    elif current == "SUCCEEDED" \
                            and result in ("SUCCEEDED", "UNKNOWN") \
                            and debit_confirmed \
                            and raw.get("bank_reference"):
                        # A further line for a settled attempt is
                        # admissible only as evidence of a NEW real
                        # debit fact (distinct bank reference); the
                        # same fact re-reported is refused.
                        fact_ref = f"bankref:{raw['bank_reference']}"
                        prior = db.execute(
                            """SELECT id FROM bank_evidence_lines
                               WHERE tenant_id=? AND attempt_id=?
                                 AND bank_fund_fact_ref=?""",
                            (TENANT_ID, attempt["id"],
                             fact_ref)).fetchone()
                        if prior is not None:
                            blocked([f"試行 {attempt['id']} の同一資金事実は"
                                     "既に登記されています（証拠の自動"
                                     "上書きはしません・§8.5）"])
                        extra_debit = True
                    else:
                        blocked([f"試行 {attempt['id']} には既に結果が登記されて"
                                 "います（証拠行の自動上書きはしません・§8.5。"
                                 "UNKNOWN の定性のみ最終証拠で可能です）"])
                value_date = _check_date(raw["bank_value_date"],
                                         "bank_value_date") \
                    if raw.get("bank_value_date") else _today_jst()
                applied.append(apply_result_line(
                    db, actor, attempt, result, actual_amount,
                    value_date, raw.get("bank_reference"),
                    debit_confirmed, evidence_id,
                    extra_debit=extra_debit,
                    debit_amount=debit_amount))
            # batch status derives from its lines (never a blanket state).
            # Attempts that belong to no remittance batch (migration
            # F10 rows carry batch_id NULL -- they belong to a
            # migration batch, not to remittance_batches) derive no
            # batch state; their results are registered as-is
            # (spec 19-5 / 7.5: registration of an actual bank result
            # is never blocked). G1-07 P2-1 fix.
            batch_ids = set()
            for a in applied:
                _bid = get(db, "remittance_attempts",
                           a["attempt_id"])["batch_id"]
                if _bid is not None:
                    batch_ids.add(int(_bid))
            for batch_id in batch_ids:
                lines = batch_lines(db, batch_id)
                batch = get(db, "remittance_batches", batch_id, lock=True)
                if all(l["result"] is not None for l in lines):
                    state = "RESULT_RECORDED"
                elif any(l["result"] == "UNKNOWN" for l in lines):
                    state = "PARTIALLY_UNKNOWN"
                else:
                    state = batch["batch_status"]
                update(db, actor, "remittance_batches", batch,
                       {"batch_status": state})
            # M-06: every touched obligation must reconcile exactly
            # (N_out == F + H + D + P_d) before this import commits;
            # a break rolls the whole import back as an anomaly.
            touched = {int(get(db, "remittance_attempts",
                               a["attempt_id"])["obligation_id"])
                       for a in applied}
            for oid_ in touched:
                assert_conservation103(
                    db, get(db, "remittance_obligations", oid_, lock=True),
                    allow_duplicate_anomaly=True)
            audit103(db, actor, "g103.remittance_results.import",
                     "bank_evidences", evidence_id,
                     note=f"lines:{len(applied)}")
            # G1-05 PATCH-03-02 / PATCH-03-08 (M-2): RESULT_PROCESS
            # consults the gate only to DISCLOSE it. Registration of
            # an already-occurred bank result is never blocked (the
            # fact is recorded as-is, exactly like the frozen_at
            # precedent); later execution is refused at the
            # INSTRUCT / EXECUTE / RESUBMIT entrances above.
            from backend.rental import g105_active_execution_blocks
            blocks_active = []
            for _oid in sorted(touched):
                _rows = g105_active_execution_blocks(db, _oid)
                if _rows:
                    blocks_active.append({
                        "obligation_id": _oid,
                        "reasons": [r["reason"] for r in _rows]})
            # G1-05 B3 / PATCH-03-08: settlement & contract correction
            # holds are likewise only DISCLOSED here -- registration of
            # the occurred result itself is never refused.
            hold_rows = db.execute(
                """SELECT br.target_type, br.target_id, br.block_reason
                   FROM block_registry br
                   JOIN owner_settlements st
                     ON st.tenant_id = br.tenant_id
                    AND ((br.target_type='SETTLEMENT'
                          AND br.target_id = st.id)
                      OR (br.target_type='CONTRACT'
                          AND br.target_id = st.management_contract_id))
                   JOIN remittance_obligations ro
                     ON ro.tenant_id = st.tenant_id
                    AND ro.settlement_id = st.id
                   WHERE br.tenant_id=? AND br.is_blocked=1
                     AND ro.id IN (%s)""" % (
                    ",".join(str(int(o)) for o in sorted(touched)) or "0"),
                (TENANT_ID,)).fetchall() if touched else []
            return {"evidence_id": evidence_id, "applied": applied,
                    "execution_blocks_active": blocks_active,
                    "settlement_blocks_active": [
                        {"target_type": r["target_type"],
                         "target_id": r["target_id"],
                         "block_reason": r["block_reason"]}
                        for r in hold_rows],
                    "note": "UNKNOWN は確定扱いにせず再送も自動では"
                            "行いません（照合異常キュー）"}
        return write(operation)

    @router.get("/remittance-results/exceptions",
                dependencies=[Depends(account_read)])
    def result_exceptions():
        """Reconciliation exception queue: UNKNOWN attempts and open
        differences await human disposition; nothing auto-resends."""
        with connect() as db:
            unknown = db.execute(
                """SELECT a.*, o.settlement_id FROM remittance_attempts a
                   JOIN remittance_obligations o ON o.tenant_id=a.tenant_id
                     AND o.id=a.obligation_id
                   WHERE a.tenant_id=? AND a.result='UNKNOWN' ORDER BY a.id""",
                (TENANT_ID,)).fetchall()
            diffs = db.execute(
                """SELECT * FROM remittance_differences WHERE tenant_id=?
                   AND status='OPEN' ORDER BY id""", (TENANT_ID,)).fetchall()
            return {"unknown_attempts": unknown, "open_differences": diffs,
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.post("/remittance-differences/{row_id}/resolve")
    def resolve_difference(row_id: int, payload: dict,
                           actor=Depends(executive)):
        values = body_of(payload, ("bearer", "note", "disposition_kind",
                                   "evidence_file_id",
                                   "supplementary_settlement_id"),
                         required=("bearer", "note", "disposition_kind"))
        if values["bearer"] not in ("COMPANY", "OWNER", "BANK_FEE"):
            invalid("bearer は COMPANY / OWNER / BANK_FEE のいずれかです")
        if values["disposition_kind"] not in (
                "COMPANY_ABSORPTION", "BANK_FEE_WAIVER", "OWNER_WAIVER",
                "SUPPLEMENTARY_SETTLEMENT"):
            invalid("disposition_kind が正しくありません")
        def operation(db):
            # M-09: period lock on the difference's actual accounting
            # month (its settlement's accounting month) BEFORE the
            # difference / obligation entity locks.
            peek = get(db, "remittance_differences", row_id)
            peek_ob = get(db, "remittance_obligations",
                          int(peek["obligation_id"]))
            peek_st = db.execute(
                """SELECT accounting_month, settlement_month
                   FROM owner_settlements WHERE tenant_id=? AND id=?""",
                (TENANT_ID, peek_ob["settlement_id"])).fetchone()
            lock_periods(
                db, [(peek_st["accounting_month"]
                       or peek_st["settlement_month"]) if peek_st
                     else _month_of(_today_jst())],
                scope="remittance_difference")
            row = get(db, "remittance_differences", row_id, lock=True)
            if row["status"] != "OPEN":
                conflict("既に処置済みの差額です")
            obligation = get(db, "remittance_obligations",
                             int(row["obligation_id"]), lock=True)
            # M-06 (R1c): filling in a bearer alone is NOT a lawful
            # disposition. The resolve must form an actual disposition
            # fact that discharges the difference: an evidence-backed
            # absorption / waiver, or a FINALIZED supplementary
            # settlement of the same contract that carries it.
            evidence_file_id = values.get("evidence_file_id")
            supplementary_id = values.get("supplementary_settlement_id")
            if values["disposition_kind"] == "SUPPLEMENTARY_SETTLEMENT":
                if not _is_int(supplementary_id):
                    invalid("SUPPLEMENTARY_SETTLEMENT には"
                            "supplementary_settlement_id が必要です")
                supp = get(db, "owner_settlements",
                           int(supplementary_id), lock=True)
                origin = db.execute(
                    """SELECT management_contract_id FROM owner_settlements
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, obligation["settlement_id"])).fetchone()
                if supp["status"] != "FINALIZED" or origin is None or \
                        int(supp["management_contract_id"]) != \
                        int(origin["management_contract_id"]) or \
                        int(supp["id"]) == int(obligation["settlement_id"]):
                    blocked(["補充精算は同一契約の FINALIZED 精算で、"
                             "当該義務の精算そのものではないことが"
                             "必要です"])
                # RW-7 (M-06-R2): the supplementary settlement must
                # actually CARRY this difference: it must be a
                # SUPPLEMENTARY settlement chained to the obligation's
                # own original settlement, and the cumulative amount
                # already disposed against it (including this one)
                # may not exceed its payable.
                if supp["settlement_kind"] != "SUPPLEMENTARY" or \
                        int(supp["original_settlement_id"] or 0) != \
                        int(obligation["settlement_id"]):
                    blocked(["補充精算は当該義務の原精算に対する"
                             "SUPPLEMENTARY 精算でなければ、差額処置の"
                             "根拠になりません"])
                _used_pd = db.execute(
                    """SELECT COALESCE(SUM(amount),0) AS s
                       FROM remittance_difference_dispositions
                       WHERE tenant_id=?
                         AND supplementary_settlement_id=?""",
                    (TENANT_ID, int(supp["id"]))).fetchone()["s"]
                if int(_used_pd) + int(row["amount"]) > \
                        int(supp["payable_amount"]):
                    blocked(["補充精算の支払額を超える差額処置は"
                             "できません（累計上限）"])
                # RW-8 (M-06): a payable figure alone is not a
                # release fact. The supplementary must have actually
                # entered the payment pipeline -- its finalize must
                # have generated the replacement remittance
                # obligation -- and cumulative dispositions against
                # it are capped by THAT obligation's amount, the
                # concrete duty that discharges this difference.
                _supp_snap = _json_of(
                    supp["calculation_snapshot"], {}) or {}
                _supp_ob_id = _supp_snap.get(
                    "remittance_obligation_id")
                if not _is_int(_supp_ob_id):
                    blocked(["補充精算の送金義務が生成されていないため、"
                             "差額処置の根拠になりません（具体的な"
                             "解除事実が必要です）"])
                _supp_ob = get(db, "remittance_obligations",
                               int(_supp_ob_id))
                if int(_used_pd) + int(row["amount"]) > \
                        int(_supp_ob["amount"]):
                    blocked(["補充精算の送金義務額を超える差額処置は"
                             "できません（累計上限・義務額基準）"])
            else:
                if not _is_int(evidence_file_id):
                    invalid("処置には証拠ファイル（evidence_file_id）が"
                            "必要です")
                get(db, "stored_files", int(evidence_file_id))
            disposition_id = insert(
                db, actor, "remittance_difference_dispositions", dict(
                    difference_id=row_id,
                    obligation_id=int(row["obligation_id"]),
                    disposition_kind=values["disposition_kind"],
                    bearer=values["bearer"], amount=int(row["amount"]),
                    evidence_file_id=evidence_file_id
                    if values["disposition_kind"] !=
                    "SUPPLEMENTARY_SETTLEMENT" else None,
                    supplementary_settlement_id=supplementary_id
                    if values["disposition_kind"] ==
                    "SUPPLEMENTARY_SETTLEMENT" else None,
                    note=values["note"]))
            update(db, actor, "remittance_differences", row,
                   {"status": "RESOLVED", "bearer": values["bearer"],
                    "resolution_note": values["note"],
                    "resolved_by": actor.user_id,
                    "resolved_at": datetime.utcnow(),
                    "evidence_ref": f"disposition:{disposition_id}"})
            # A resolve moves D to P_d by the SAME amount, so it
            # cannot break a conservation identity that held; the
            # gate itself lives on the result-import path.
            dims = refresh_obligation_status(db, actor, obligation)
            audit103(db, actor, "g103.remittance_differences.resolve",
                     "remittance_differences", row_id,
                     note=f"bearer:{values['bearer']} amount:{row['amount']}")
            return {"difference_id": row_id, "status": "RESOLVED",
                    "dimensions": dims}
        return write(operation)

    @router.post("/remittance-obligations/{row_id}/resend",
                 status_code=201)
    def resend_obligation(row_id: int, payload: dict,
                          actor=Depends(finance)):
        """Residual-only resend: a NEW attempt for at most
        executable_remaining; the original lines never change."""
        values = body_of(payload, ("amount", "transfer_date"),
                         required=("amount", "transfer_date"))
        transfer_date = _check_date(values["transfer_date"], "transfer_date")
        def operation(db):
            if g106_first_month_gate_blocks(db, "remittance_resend"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for remittance_resend")
            # M-09: period lock (transfer month) before entity locks.
            lock_periods(db, [_month_of(transfer_date)],
                         scope="remittance_resend")
            obligation = get(db, "remittance_obligations", row_id, lock=True)
            if obligation.get("frozen_at"):
                blocked(["凍結中の義務は再送できません"])
            # G1-05 PATCH-03-02 / §3.5 (M-2): RESUBMIT gate -- the
            # obligation itself is consulted right after the frozen
            # check (409, layer-1 precedent口径).
            execution_gate_or_409(db, row_id)
            settlement_block_gate_or_409(db, [row_id])
            if obligation["status"] == "UNKNOWN":
                blocked(["結果不明（UNKNOWN）の義務は再送できません"
                         "（最終証拠による定性が必要です）"])
            if obligation["status"] not in ("OPEN", "FAILED"):
                blocked([f"状態 {obligation['status']} の義務は再送できません"])
            # M-03 (section 8.3/8.7): resend shares the SAME
            # unresolved-attempt guard as the ordinary batch path --
            # while any attempt of this obligation has no result, no
            # new attempt may be created through any entrance. The
            # check runs under the obligation row lock taken above,
            # so concurrent resends cannot both pass (M-04).
            open_attempt = db.execute(
                """SELECT id FROM remittance_attempts WHERE tenant_id=?
                   AND obligation_id=? AND result IS NULL""",
                (TENANT_ID, row_id)).fetchone()
            if open_attempt is not None:
                blocked(["未結果の試行が存在する間は再送できません"
                         "（未結果試行ガード・§8.3）"])
            dims = obligation_dimensions(db, obligation)
            if not _is_int(values["amount"]) or values["amount"] <= 0:
                invalid("amount は正の整数で指定してください")
            if values["amount"] > dims["executable_remaining"]:
                blocked([f"再送額 {values['amount']} が再送可能額 "
                         f"{dims['executable_remaining']} を超えています"
                         "（残額のみ再送可・§8.4）"])
            if obligation["fund_account_id"] is None:
                blocked(["送金元口座が未設定の義務は再送できません"])
            account = get(db, "fund_accounts",
                          int(obligation["fund_account_id"]), lock=True)
            batch_id = insert(db, actor, "remittance_batches", dict(
                batch_code=f"RB-R-{_uuid_b4.uuid4().hex[:10]}",
                fund_account_id=int(account["id"]),
                file_hash=hashlib.sha256(
                    f"resend:{row_id}:{values['amount']}".encode()).hexdigest(),
                total_amount=int(values["amount"]), row_count=1,
                generated_at=datetime.utcnow(), batch_status="DRAFT",
                transfer_date=transfer_date, created_by_user=actor.user_id))
            seq = db.execute(
                """SELECT COALESCE(MAX(attempt_seq),0) AS m
                   FROM remittance_attempts WHERE tenant_id=?
                     AND obligation_id=?""",
                (TENANT_ID, row_id)).fetchone()["m"]
            attempt_id = insert(db, actor, "remittance_attempts", dict(
                obligation_id=row_id, attempt_seq=int(seq) + 1,
                batch_id=batch_id, attempt_amount=int(values["amount"]),
                row_no=1))
            update(db, actor, "remittance_obligations", obligation,
                   {"status": "INSTRUCTED"})
            batch = get(db, "remittance_batches", batch_id)
            update(db, actor, "remittance_batches", batch,
                   {"version_hash": batch_content_hash(db, batch)})
            audit103(db, actor, "g103.remittance_obligations.resend",
                     "remittance_obligations", row_id,
                     note=f"new attempt:{attempt_id} amount:{values['amount']}")
            return {"batch_id": batch_id, "attempt_id": attempt_id,
                    "amount": int(values["amount"])}
        return write(operation)

    # ---- section 9: reports ---------------------------------------------
    def settlement_report_facts(db, settlement):
        lines = settlement_lines_of(db, settlement["id"])
        by_type = {}
        for line in lines:
            by_type[line["line_type"]] = by_type.get(line["line_type"], 0) \
                + int(line["amount"])
        snapshot = _json_of(settlement["calculation_snapshot"], {}) or {}
        components = snapshot.get("components") or {}
        obligation = db.execute(
            """SELECT * FROM remittance_obligations WHERE tenant_id=?
               AND settlement_id=?""", (TENANT_ID, settlement["id"])).fetchone()
        dims = obligation_dimensions(db, obligation) if obligation else None
        return {
            "settlement_id": int(settlement["id"]),
            "settlement_kind": settlement["settlement_kind"],
            "management_contract_id": int(settlement["management_contract_id"]),
            "period_month": str(settlement["settlement_month"]),
            "status": settlement["status"],
            # five-way separation: never merged (section 9 / task B)
            "collected_amount": components.get("collected"),
            "management_fee_amount": by_type.get("MANAGEMENT_FEE"),
            "expense_amount": by_type.get("EXPENSE"),
            "adjustment_amount": by_type.get("ADJUSTMENT"),
            "payable_amount": int(settlement["payable_amount"]),
            "lines": [{"line_type": l["line_type"],
                       "source_type": l["source_type"],
                       "amount": int(l["amount"])} for l in lines],
            "remittance": ({"obligation_id": int(obligation["id"]),
                            "status": obligation["status"],
                            "transfer_account_id": obligation["fund_account_id"],
                            "dimensions": dims} if obligation else None),
            "source_settlement_ids": [int(settlement["id"])],
            "cutoff": snapshot.get("cutoff"),
        }

    @router.get("/reports/remittance-statement",
                dependencies=[Depends(account_read)])
    def remittance_statement(settlement_id: int):
        with connect() as db:
            settlement = get(db, "owner_settlements", settlement_id)
            if settlement["status"] != "FINALIZED":
                blocked(["送金明細書は FINALIZED 精算からのみ生成します"
                         "（ドラフトは未確定として分離されます）"])
            facts = settlement_report_facts(db, settlement)
            digest = hashlib.sha256(json.dumps(
                facts, sort_keys=True, ensure_ascii=False,
                default=str).encode()).hexdigest()
            return {"report_type": "REMITTANCE_STATEMENT",
                    "facts": facts, "content_hash": digest,
                    "note": "確定事実（FINALIZED 精算＋履行証拠）からのみ構成"}

    @router.get("/reports/annual-summary",
                dependencies=[Depends(account_read)])
    def annual_summary(management_contract_id: int, year: int):
        with connect() as db:
            return annual_summary_data(db, management_contract_id, year)

    def annual_summary_data(db, management_contract_id, year):
        """M-28 (RW-5): the annual report keeps TWO independent
        attribution axes and never mixes them. (1) Settlement-
        determined amounts (collected / fee / expense / adjustment /
        payable / unremitted remaining) are counted in the year the
        SETTLEMENT belongs to; OPENING settlements are excluded from
        income/expense entirely, and a SUPPLEMENTARY settlement is
        counted exactly once, in its own settlement year. (2) Cash
        amounts (bank debit / confirmed / returned / unknown) are
        counted in the year of the ACTUAL bank_value_date of the
        evidence line, queried independently of any settlement year:
        last year's settlement paid this year is this year's cash and
        last year's payable. The five amount dimensions stay separate
        and the statistics as-of instant is explicit."""
        contract = get(db, "management_contracts", management_contract_id)
        rows = db.execute(
            """SELECT * FROM owner_settlements WHERE tenant_id=?
               AND management_contract_id=? AND settlement_month>=?
               AND settlement_month<? ORDER BY settlement_month, id""",
            (TENANT_ID, management_contract_id,
             date(year, 1, 1), date(year + 1, 1, 1))).fetchall()
        months = {}
        drafts = []
        opening_excluded = []

        def month_entry(month_text):
            return months.setdefault(month_text, {
                "period_month": month_text, "collected_amount": 0,
                "management_fee_amount": 0, "expense_amount": 0,
                "adjustment_amount": 0, "payable_amount": 0,
                "bank_debit_amount": 0, "confirmed_amount": 0,
                "returned_amount": 0, "unknown_amount": 0,
                "unremitted_remaining": 0})

        for row in rows:
            if row["status"] != "FINALIZED":
                drafts.append({"settlement_id": int(row["id"]),
                               "period_month": str(row["settlement_month"]),
                               "status": row["status"],
                               "label": "未確定"})
                continue
            if row["settlement_kind"] == "OPENING":
                opening_excluded.append(int(row["id"]))
                continue
            facts = settlement_report_facts(db, row)
            dims = facts["remittance"]["dimensions"] \
                if facts["remittance"] else None
            entry = month_entry(facts["period_month"])
            for key in ("collected_amount", "management_fee_amount",
                        "expense_amount", "adjustment_amount",
                        "payable_amount"):
                entry[key] += int(facts[key] or 0)
            entry["unremitted_remaining"] += (
                facts["payable_amount"] - dims["fulfilled"]
                - dims["difference_resolved"]) if dims \
                else facts["payable_amount"]
        cash = {"bank_debit_amount": 0, "confirmed_amount": 0,
                "returned_amount": 0, "unknown_amount": 0}
        for line in db.execute(
                """SELECT l.* FROM bank_evidence_lines l
                   JOIN remittance_attempts a
                     ON a.tenant_id=l.tenant_id AND a.id=l.attempt_id
                   JOIN remittance_obligations o
                     ON o.tenant_id=a.tenant_id AND o.id=a.obligation_id
                   JOIN owner_settlements st
                     ON st.tenant_id=o.tenant_id AND st.id=o.settlement_id
                   WHERE l.tenant_id=? AND st.management_contract_id=?
                     AND l.bank_value_date>=? AND l.bank_value_date<?
                   ORDER BY l.bank_value_date, l.id""",
                (TENANT_ID, management_contract_id,
                 date(year, 1, 1), date(year + 1, 1, 1))).fetchall():
            amount = int(line["actual_amount"])
            entry = month_entry(str(line["bank_value_date"])[:7] + "-01")
            if line["result"] == "SUCCEEDED":
                cash["bank_debit_amount"] += amount
                cash["confirmed_amount"] += amount
                entry["bank_debit_amount"] += amount
                entry["confirmed_amount"] += amount
            elif line["result"] == "UNKNOWN":
                # Cash that left but is unconfirmed: visible as its
                # own dimension, never inside confirmed (section 9.3).
                cash["bank_debit_amount"] += amount
                cash["unknown_amount"] += amount
                entry["bank_debit_amount"] += amount
                entry["unknown_amount"] += amount
            elif line["result"] == "RETURNED":
                cash["returned_amount"] += amount
                entry["returned_amount"] += amount
        month_list = [months[k] for k in sorted(months)]
        totals = {}
        for key in ("collected_amount", "management_fee_amount",
                    "expense_amount", "adjustment_amount",
                    "payable_amount", "unremitted_remaining"):
            totals[key] = sum(int(m[key] or 0) for m in month_list)
        totals.update({
            "bank_debit_amount": cash["bank_debit_amount"],
            "confirmed_amount": cash["confirmed_amount"],
            "returned_amount": cash["returned_amount"],
            "unknown_amount": cash["unknown_amount"]})
        return {"report_type": "ANNUAL_SUMMARY",
                "management_contract_id": management_contract_id,
                "year": year, "months": month_list, "totals": totals,
                "cash_year": cash,
                "opening_excluded_settlement_ids": opening_excluded,
                "unconfirmed": drafts,
                "statistics_as_of": datetime.utcnow().isoformat() + "Z",
                "note": "確定額は精算帰属年、現金は bank_value_date の年で"
                        "独立集計します（M-28）。未送金の payable を受領済"
                        "として表示しません；統計基準日は statistics_as_of"}

    # ------------------------------------------------------------------
    # Section 9 / M-29 (RW-5): minimal PDF report generation. The PDF
    # is stored in stored_files and linked to its entity with
    # link_role=REPORT; regeneration always creates a NEW file (the
    # delivered version is never silently replaced) and the link list
    # is the version history. This is deliberately NOT the G1-04
    # six-entity document platform.
    # ------------------------------------------------------------------
    def store_report_pdf(db, actor, *, report_type, entity_type,
                         entity_id, title, headers, rows, meta, contract_id,
                         template_version_id=None):
        from backend.domain_g104 import template_version_content_hash
        from backend.pdf_export import build_pdf_isolated

        document_type = "REMITTANCE_DETAIL" if report_type == "REMITTANCE_STATEMENT" else report_type
        if template_version_id is not None:
            if type(template_version_id) is not int:
                invalid("template_version_id は整数で指定してください")
            ver = get(db, "document_template_versions", template_version_id, lock=True)
            template = get(db, "document_templates", ver["template_id"])
            if template["document_type"] != document_type:
                invalid("テンプレート版の document_type が一致しません")
            if ver["status"] != "ACTIVE" or ver["actual_from"] is None:
                invalid("実適用期間のある ACTIVE なテンプレート版が必要です")
            if ver["layout_file_id"] is not None:
                invalid("この 03 レンダラーは外部レイアウト付きのテンプレート版を使用できません")
            definition = _json_of(ver["body_definition"], {})
            legal_refs = _json_of(ver["legal_source_refs"], {})
            if ver["content_hash"] != template_version_content_hash(definition, "", legal_refs):
                conflict("テンプレート版の承認ハッシュが一致しません")
            title = _check_str(definition.get("title"), "body_definition.title", 160)
        created = datetime.utcnow().isoformat() + "Z"
        # R2-03/R2-04 (Stage2 R3 E1): bind the ACTUAL rendered content, the
        # full source-reference set, the statistics cutoff, the fact date
        # and the template participation (or the honest fixed style) into
        # the generation provenance. The renderer applies only the
        # template body_definition.title; headers/rows are the fixed
        # renderer style -- rendered_scope says exactly that.
        content_snapshot = {"title": title, "headers": headers, "rows": rows}
        # R4-06 (R3-R2-03-01): derive the snapshot `items` map from the
        # ACTUAL rendered content, so a real generated document can pass
        # ISSUE Gate 2 under a NON-EMPTY FINANCIAL_STATEMENT baseline.
        # A baseline item is covered only when a rendered row (label ->
        # value pair rows) or a rendered totals column (wide rows whose
        # first cell is the totals label, keyed by the header labels)
        # carries the baseline item's label (or its item_key); the item
        # value stored is that row's real rendered value, and the row
        # label is recorded as source_row_label. A baseline item whose
        # line the document does not render (or renders without a value)
        # gets NO entry, so Gate 2 still blocks the issue -- coverage is
        # never fabricated here and never supplied by the registration
        # caller (registration stores this bound snapshot verbatim).
        # R5-06-B (STAGE0-M07, GPT ruling
        # SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208): the row ->
        # item mapping is explicit about row structure, and a value
        # counts as SET only when it carries a fact:
        #   * label -> value pairs come ONLY from pair rows of
        #     exactly two columns (the fixed renderer's label/value
        #     form). A multi-column detail row (e.g. one month row of
        #     the annual summary) is never read as label -> value
        #     from its first two cells -- its first cell is a period,
        #     not an item label, and which column would be "the
        #     value" is ambiguous, so the row is refused, not guessed.
        #   * wide totals rows keep their explicit structure (row
        #     length == header length, totals label in the first
        #     cell, columns keyed by the header labels).
        #   * a value is SET only when it is not None and, for
        #     strings, strip() is non-empty; empty / whitespace-only
        #     rendered values never enter the item set.
        def _value_is_set(v):
            if v is None:
                return False
            if isinstance(v, str):
                return v.strip() != ""
            return True

        _label_values = {}
        for _row in rows or []:
            if (isinstance(_row, (list, tuple)) and len(_row) == 2
                    and isinstance(_row[0], str)
                    and _row[0] not in _label_values
                    and _value_is_set(_row[1])):
                _label_values[_row[0]] = _row[1]
        if headers and rows:
            for _row in rows:
                if (isinstance(_row, (list, tuple))
                        and len(_row) == len(headers) and len(_row) > 2
                        and _row[0] in ("年合計", "合計")):
                    for _j, _hdr in enumerate(headers):
                        if (isinstance(_hdr, str) and _j >= 1
                                and _hdr not in _label_values
                                and _value_is_set(_row[_j])):
                            _label_values[_hdr] = _row[_j]
        _derived_items = {}
        try:
            _base_row = db.execute(
                """SELECT items FROM statutory_baselines
                   WHERE tenant_id=? AND legal_class='FINANCIAL_STATEMENT'
                     AND status='ACTIVE' AND confirmed_by IS NOT NULL
                     AND confirmed_by<>registered_by
                   ORDER BY version DESC, id DESC LIMIT 1""",
                (TENANT_ID,)).fetchone()
        except Exception:
            _base_row = None
        if _base_row is not None:
            for _it in (_json_of(_base_row["items"], []) or []):
                if not isinstance(_it, dict) or not _it.get("item_key"):
                    continue
                for _cand in (_it.get("label"), _it.get("item_key")):
                    if (_cand in _label_values
                            and _value_is_set(_label_values[_cand])):
                        _derived_items[_it["item_key"]] = {
                            "value_state": "SET",
                            "value": _label_values[_cand],
                            "source_row_label": _cand}
                        break
        if _derived_items:
            content_snapshot["items"] = _derived_items
        rendered_content_hash = hashlib.sha256(json.dumps(
            content_snapshot, ensure_ascii=False, sort_keys=True,
            default=str).encode("utf-8")).hexdigest()
        if template_version_id is not None:
            render_mode = "TEMPLATE_TITLE"
            bound_template_hash = ver["content_hash"]
            bound_template_title = title
            rendered_scope = {"title": "template_version",
                              "headers": "fixed_renderer",
                              "rows": "fixed_renderer"}
        else:
            render_mode = "FIXED_STYLE"
            bound_template_hash = None
            bound_template_title = None
            rendered_scope = {"title": "caller",
                              "headers": "fixed_renderer",
                              "rows": "fixed_renderer"}
        source_refs = {"source_settlement_ids": meta.get("source_settlement_ids"),
                       "entity_type": entity_type, "entity_id": entity_id}
        for _k in ("statistics_as_of", "cutoff", "cash_basis", "settlement_basis"):
            if meta.get(_k) is not None:
                source_refs[_k] = meta[_k]
        statistics_as_of = (meta.get("statistics_as_of") or meta.get("cutoff")
                            or created)
        pdf = build_pdf_isolated(
            headers, rows, "management_report", created,
            f"user:{actor.user_id}", 30, context={"title": title})
        digest = hashlib.sha256(pdf).hexdigest()
        stamp = datetime.utcnow().strftime("%Y%m%d%H%M%S%f")
        storage_key = (f"reports/{report_type.lower()}/"
                       f"{entity_id}-{stamp}-"
                       f"{_uuid_b4.uuid4().hex[:8]}.pdf")
        path = _os.path.join(_storage_dir(), storage_key)
        _os.makedirs(_os.path.dirname(path), exist_ok=True)
        tmp_path = path + f".tmp-{_uuid_b4.uuid4().hex[:8]}"
        try:
            with open(tmp_path, "wb") as handle:
                handle.write(pdf)
            file_id = insert(db, actor, "stored_files", dict(
                storage_key=storage_key,
                original_name=f"{report_type}-{entity_id}-{stamp}.pdf",
                mime_type="application/pdf", size_bytes=len(pdf),
                sha256=digest, uploaded_by=actor.user_id, status="ACTIVE"))
            insert(db, actor, "file_links", dict(
                file_id=file_id, entity_type=entity_type,
                entity_id=entity_id, link_role="REPORT",
                visibility_class="INTERNAL", linked_by=actor.user_id))
            # The generated file is the stable event identity. Only the renderer
            # writes this provenance, in the same transaction as the file.
            contract = get(db, "management_contracts", contract_id)
            event_id = f"g103:{file_id}"
            style_version_id = f"g103:{report_type.lower()}:v1"
            generation = {
                "event_id": event_id,
                "document_type": document_type,
                "source_fact_type": meta["report_kind"],
                "template_version_id": template_version_id,
                "style_version_id": style_version_id,
                "file_id": file_id,
                "file_sha256": digest,
                "management_contract_id": contract_id,
                "recipient_party_id": contract["payee_party_id"],
                "content_snapshot": content_snapshot,
                "rendered_content_hash": rendered_content_hash,
                "source_refs": source_refs,
                "statistics_as_of": statistics_as_of,
                "fact_date": meta.get("fact_date"),
                "render_mode": render_mode,
                "template_content_hash": bound_template_hash,
                "template_title": bound_template_title,
                "rendered_scope": rendered_scope,
            }
            db.execute(
                "UPDATE stored_files SET g104_generation_fact=? WHERE tenant_id=? AND id=?",
                (json.dumps(generation, ensure_ascii=False), TENANT_ID, file_id),
            )
            _os.replace(tmp_path, path)
        except Exception:
            for stale in (tmp_path, path):
                if _os.path.exists(stale):
                    _os.remove(stale)
            raise
        audit103(db, actor, "g103.reports.generate", "stored_files",
                 file_id,
                 note=f"{report_type} entity:{entity_type}:{entity_id} "
                      f"meta:{json.dumps(meta, ensure_ascii=False, default=str)[:500]}")
        return {"file_id": file_id, "storage_key": storage_key,
                "sha256": digest, "size_bytes": len(pdf),
                "report_type": report_type, "generated_at": created,
                "metadata": meta, "source_event_id": event_id,
                "style_version_id": style_version_id, "template_version_id": template_version_id}

    def generate_settlement_report(payload, actor, *, remittance):
        values = body_of(payload, ("settlement_id", "template_version_id"),
                         required=("settlement_id",))
        def operation(db):
            settlement = get(db, "owner_settlements",
                             int(values["settlement_id"]))
            finalized = settlement["status"] == "FINALIZED"
            if remittance and not finalized:
                blocked(["送金明細書は FINALIZED 精算からのみ生成します"])
            if not finalized and settlement["status"] != "DRAFT":
                blocked(["精算書を生成できる状態ではありません"])
            facts = settlement_report_facts(db, settlement)
            meta = {"report_kind": "確定" if finalized else "案",
                    "source_settlement_ids": facts["source_settlement_ids"],
                    "cutoff": facts["cutoff"],
                    "fact_date": facts["period_month"],
                    "generated_at": datetime.utcnow().isoformat() + "Z"}
            rows = [
                ["収納", facts["collected_amount"]],
                ["管理費", facts["management_fee_amount"]],
                ["費用", facts["expense_amount"]],
                ["調整", facts["adjustment_amount"]],
                ["送金確定額" if finalized else "送金予定額", facts["payable_amount"]],
                ["対象月", facts["period_month"]],
                ["出典精算ID", facts["settlement_id"]],
                ["取数カットオフ", facts["cutoff"]]]
            return store_report_pdf(
                db, actor, report_type="REMITTANCE_STATEMENT" if remittance else "SETTLEMENT_STATEMENT",
                entity_type="SETTLEMENT", entity_id=int(settlement["id"]),
                contract_id=facts["management_contract_id"],
                title="送金明細書" if remittance else "精算書",
                headers=["項目", "金額・内容"], rows=rows, meta=meta, template_version_id=values.get("template_version_id"))
        return write(operation)

    @router.post("/reports/remittance-statement/generate", status_code=201)
    def generate_remittance_statement(payload: dict, actor=Depends(finance)):
        return generate_settlement_report(payload, actor, remittance=True)

    @router.post("/reports/settlement-statement/generate", status_code=201)
    def generate_settlement_statement(payload: dict, actor=Depends(finance)):
        return generate_settlement_report(payload, actor, remittance=False)

    @router.post("/reports/annual-summary/generate", status_code=201)
    def generate_annual_summary(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("management_contract_id", "year", "template_version_id"),
                         required=("management_contract_id", "year"))
        def operation(db):
            data = annual_summary_data(db, int(values["management_contract_id"]),
                                       int(values["year"]))
            meta = {"report_kind": "確定",
                    "source_settlement_ids": [
                        m["period_month"] for m in data["months"]],
                    "fact_date": f"{int(values['year'])}-01-01",
                    "statistics_as_of": data["statistics_as_of"],
                    "generated_at": datetime.utcnow().isoformat() + "Z",
                    "cash_basis": "bank_value_date",
                    "settlement_basis": "settlement_month"}
            rows = [[m["period_month"], m["collected_amount"],
                     m["management_fee_amount"], m["expense_amount"],
                     m["payable_amount"], m["bank_debit_amount"],
                     m["confirmed_amount"], m["returned_amount"],
                     m["unremitted_remaining"]] for m in data["months"]]
            t = data["totals"]
            rows.append(["年合計", t["collected_amount"],
                         t["management_fee_amount"], t["expense_amount"],
                         t["payable_amount"], t["bank_debit_amount"],
                         t["confirmed_amount"], t["returned_amount"],
                         t["unremitted_remaining"]])
            return store_report_pdf(
                db, actor, report_type="ANNUAL_SUMMARY",
                entity_type="MANAGEMENT_CONTRACT",
                entity_id=int(values["management_contract_id"]),
                contract_id=data["management_contract_id"],
                title="年間収支一覧",
                headers=["月", "収納", "管理費", "費用", "精算確定額",
                         "銀行出帳額", "確認成功額", "実返金額",
                         "未送金残額"],
                rows=rows, meta=meta, template_version_id=values.get("template_version_id"))
        return write(operation)

    @router.get("/reports/files", dependencies=[Depends(account_read)])
    def list_report_files(entity_type: str, entity_id: int):
        with connect() as db:
            rows = db.execute(
                """SELECT f.id AS file_id, f.storage_key, f.original_name,
                          f.sha256, f.size_bytes, f.created_at,
                          l.link_role FROM file_links l
                   JOIN stored_files f ON f.tenant_id=l.tenant_id
                     AND f.id=l.file_id
                   WHERE l.tenant_id=? AND l.entity_type=?
                     AND l.entity_id=? AND l.link_role='REPORT'
                   ORDER BY f.id""",
                (TENANT_ID, entity_type, entity_id)).fetchall()
            return {"items": rows,
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    # ---- section 10: month-close execution ------------------------------
    def _month_param(value):
        text = str(value)
        if len(text) == 7:
            text = text + "-01"
        return _check_month(text, "month")

    def month_close_current(db, period):
        return db.execute(
            """SELECT * FROM month_closes WHERE period=?
               ORDER BY snapshot_version DESC LIMIT 1""", (period,)).fetchone()

    def skipped_revalidate(db, month):
        """Close-time SKIPPED re-verification: a SKIPPED whose contract
        now has facts in the month is auto-INVALIDATED in the same
        transaction and reported as a blocker (section 10.2)."""
        blockers = []
        rows = db.execute(
            """SELECT * FROM contract_month_dispositions WHERE tenant_id=?
               AND period_month=? AND result='SKIPPED'
               AND status='CONFIRMED'""", (TENANT_ID, month)).fetchall()
        for row in rows:
            facts = db.execute(
                """SELECT
                   (SELECT COUNT(*) FROM rent_charges WHERE tenant_id=?
                      AND management_contract_id=? AND service_month=?
                      AND status<>'CANCELLED') +
                   (SELECT COUNT(*) FROM payment_allocations pa
                      JOIN rent_charges c ON c.tenant_id=pa.tenant_id
                        AND c.id=pa.charge_id
                      WHERE pa.tenant_id=? AND c.management_contract_id=?
                        AND c.service_month=? AND pa.reversal_of_id IS NULL) +
                   (SELECT COUNT(*) FROM expense_items WHERE tenant_id=?
                      AND management_contract_id=?) AS n""",
                (TENANT_ID, row["management_contract_id"], month,
                 TENANT_ID, row["management_contract_id"], month,
                 TENANT_ID, row["management_contract_id"])).fetchone()["n"]
            if int(facts) > 0:
                update(db, None, "contract_month_dispositions", row,
                       {"status": "INVALIDATED"})
                blockers.append(
                    f"契约 {row['management_contract_id']} の SKIPPED 処置は"
                    "根拠が崩れたため自動失効しました（再登記が必要です）")
        return blockers

    def invalidate_skipped103(db, actor, contract_id, month, *,
                              scope="month"):
        """Section 10.2 / M-08 (RW-5): a fact landing invalidates the
        SKIPPED dispositions whose EVIDENCE it changes, in the SAME
        transaction. The G1-02 signed-off mechanism is restored in
        full: (1) the COMMON contract row lock (the same lock
        confirm_disposition and the rental-side fact triggers take)
        is acquired first, so fact writes and SKIPPED confirmations
        serialize on one guard in either order; (2) the CONFIRMED set
        is re-read FOR UPDATE inside that lock; (3) the invalidation
        range covers the fact's ACTUAL evidence range -- month-bound
        facts (charges / allocations / fee accruals / meter charges
        of one service month) invalidate that month only, while facts
        whose disposition evidence is contract-wide (payments and
        their attributions / conversions, expense quantities, which
        disposition_evidence computes across ALL months) invalidate
        EVERY CONFIRMED SKIPPED month of the contract. Invalidating
        only the single month of a contract-wide fact would leave
        other months consumable on stale evidence (the G1-02 round-7
        counter-example)."""
        db.execute(
            """SELECT id FROM management_contracts WHERE tenant_id=?
               AND id=? FOR UPDATE""", (TENANT_ID, contract_id)).fetchone()
        if scope == "contract":
            rows = db.execute(
                """SELECT * FROM contract_month_dispositions
                   WHERE tenant_id=? AND management_contract_id=?
                     AND result='SKIPPED' AND status='CONFIRMED'
                   ORDER BY period_month, revision FOR UPDATE""",
                (TENANT_ID, contract_id)).fetchall()
        else:
            rows = db.execute(
                """SELECT * FROM contract_month_dispositions
                   WHERE tenant_id=? AND management_contract_id=?
                     AND period_month=? AND result='SKIPPED'
                     AND status='CONFIRMED' FOR UPDATE""",
                (TENANT_ID, contract_id, month)).fetchall()
        for row in rows:
            update(db, actor, "contract_month_dispositions", row,
                   {"status": "INVALIDATED"})
            audit103(db, actor, "g103.dispositions.skipped_invalidated",
                     "contract_month_dispositions", row["id"],
                     note=f"影響事実と同一事務で自動失効（§10.2・"
                          f"範囲:{scope}）")
        return [int(r["id"]) for r in rows]

    def month_close_revalidate103(db, month_date):
        """B6-C-5 (frozen spec 11.1): automatic re-execution in the
        month-close premise. The fund equation of every FINALIZED
        settlement of the month is recomputed with the pure trial
        engine (compute_settlement103, the same re-verification the
        finalize entrance performs) and the occupation derivation of
        every remittance obligation of the month is recomputed from
        its attempts. Any difference becomes a close blocker, so the
        close fails closed; the close's own judgement criteria are
        unchanged."""
        blockers = []
        settlements = db.execute(
            """SELECT * FROM owner_settlements WHERE tenant_id=?
               AND settlement_month=? AND status='FINALIZED'""",
            (TENANT_ID, month_date)).fetchall()
        for st_row in settlements:
            snap = _json_of(st_row["calculation_snapshot"], {}) or {}
            fresh = compute_settlement103(
                db, int(st_row["management_contract_id"]), month_date,
                adjustment_inputs=snap.get("adjustment_inputs") or (),
                expense_choices=snap.get("expense_choices"),
                fee_choices=snap.get("fee_choices"),
                exclude_settlement_id=int(st_row["id"]))
            if int(fresh["totals"]["payable_amount"]) != \
                    int(st_row["payable_amount"]):
                blockers.append(
                    f"精算 {st_row['id']} の方程式復算で差異があります"
                    f"（保存済 payable {int(st_row['payable_amount'])} 円"
                    f" != 再計算 {int(fresh['totals']['payable_amount'])} 円"
                    "・§11.1 月締め前再実行）")
            for obl in db.execute(
                    """SELECT * FROM remittance_obligations
                       WHERE tenant_id=? AND settlement_id=?""",
                    (TENANT_ID, int(st_row["id"]))).fetchall():
                dims = obligation_dimensions(db, obl)
                amount = int(obl["amount"])
                if dims["fulfilled"] > amount \
                        or dims["held_unknown"] > amount \
                        or dims["fulfilled"] + dims["held_unknown"] > amount \
                        or (obl["status"] == "CONFIRMED"
                            and dims["fulfilled"] != amount):
                    blockers.append(
                        f"送金義務 {obl['id']} の占用復算で差異があります"
                        f"（状態 {obl['status']}／金額 {amount} 円／"
                        f"履行 {dims['fulfilled']} 円／"
                        f"保留 {dims['held_unknown']} 円"
                        "・§11.1 月締め前再実行）")
        return blockers

    @router.get("/month-closes/{month}", dependencies=[Depends(account_read)])
    def get_month_close103(month: str):
        period = _month_param(month).strftime("%Y-%m")
        with connect() as db:
            row = month_close_current(db, period)
            if row is None:
                return {"period": period, "status": "OPEN"}
            return {"period": period, "status": row["status"],
                    "snapshot_version": row["snapshot_version"],
                    "origin_period_status": row["origin_period_status"],
                    "origin_scope_ref": row["origin_scope_ref"],
                    "prepared_by": row["prepared_by"],
                    "closed_by": row["closed_by"]}

    def month_contract_ids103(db, month_date):
        """The FULL applicable contract set of the month -- every
        contract carrying any financial fact in it, shared by the
        prepare snapshot and the close premise checks. RW-8 (M-30):
        the former settlements-or-rent-charges union let a contract
        whose only facts are opening balances, unsettled expenses,
        fee accruals, ledger entries or a registered disposition
        escape the per-contract close checks entirely; a rent charge
        in the month is NOT a precondition for inclusion."""
        ids = {int(r["management_contract_id"]) for r in db.execute(
            """SELECT DISTINCT management_contract_id
               FROM owner_settlements WHERE tenant_id=?
                 AND settlement_month=?""",
            (TENANT_ID, month_date)).fetchall()}
        ids |= {int(r["management_contract_id"]) for r in db.execute(
            """SELECT DISTINCT management_contract_id
               FROM rent_charges WHERE tenant_id=?
                 AND service_month=?""",
            (TENANT_ID, month_date)).fetchall()}
        ids |= {int(r["management_contract_id"]) for r in db.execute(
            """SELECT DISTINCT management_contract_id
               FROM fund_ledger_entries WHERE tenant_id=?
                 AND accounting_month=? AND
                   management_contract_id IS NOT NULL""",
            (TENANT_ID, month_date)).fetchall()}
        ids |= {int(r["management_contract_id"]) for r in db.execute(
            """SELECT DISTINCT management_contract_id
               FROM expense_items WHERE tenant_id=?
                 AND incurred_month=?""",
            (TENANT_ID, month_date)).fetchall()}
        ids |= {int(r["management_contract_id"]) for r in db.execute(
            """SELECT DISTINCT management_contract_id
               FROM management_fee_accruals WHERE tenant_id=?
                 AND period_month=?""",
            (TENANT_ID, month_date)).fetchall()}
        ids |= {int(r["management_contract_id"]) for r in db.execute(
            """SELECT DISTINCT management_contract_id
               FROM contract_month_dispositions WHERE tenant_id=?
                 AND period_month=?""",
            (TENANT_ID, month_date)).fetchall()}
        return sorted(ids)

    def month_snapshot103(db, month_date, origin, origin_scope):
        """M-30 (RW-5): the prepare snapshot is a COMPLETE financial
        fact snapshot of the month -- settlements, charges, obligations
        with dimensions, ledger balances, open fee credits, open
        advance-refund obligations, dispositions, reconciliations and
        UNVERIFIABLE obligations -- not just scope/period/origin."""
        settlements = db.execute(
            """SELECT id, management_contract_id, settlement_kind,
                      status, payable_amount FROM owner_settlements
               WHERE tenant_id=? AND settlement_month=? ORDER BY id""",
            (TENANT_ID, month_date)).fetchall()
        charges = db.execute(
            """SELECT management_contract_id, COUNT(*) AS n,
                      COALESCE(SUM(amount),0) AS total FROM rent_charges
               WHERE tenant_id=? AND service_month=?
                 AND status<>'CANCELLED'
               GROUP BY management_contract_id ORDER BY 1""",
            (TENANT_ID, month_date)).fetchall()
        obligations = []
        for row in db.execute(
                """SELECT o.* FROM remittance_obligations o
                   JOIN owner_settlements st
                     ON st.tenant_id=o.tenant_id AND st.id=o.settlement_id
                   WHERE o.tenant_id=? AND st.settlement_month=?
                   ORDER BY o.id""", (TENANT_ID, month_date)).fetchall():
            dims = obligation_dimensions(db, row)
            obligations.append({
                "id": int(row["id"]), "settlement_id": int(row["settlement_id"]),
                "status": row["status"], "amount": int(row["amount"]),
                "fulfilled": dims["fulfilled"],
                "held_unknown": dims["held_unknown"],
                "debit_evidence_status": row["debit_evidence_status"],
                "frozen": row["frozen_at"] is not None})
        balances = {}
        for account in db.execute(
                "SELECT id FROM fund_accounts WHERE tenant_id=?",
                (TENANT_ID,)).fetchall():
            balances[str(account["id"])] = derived_balance(
                db, int(account["id"]))
        credits_open = []
        advance_open = []
        for cid in month_contract_ids103(db, month_date):
            for credit in db.execute(
                    """SELECT c.* FROM management_fee_credits c
                       JOIN management_fee_accruals a
                         ON a.tenant_id=c.tenant_id
                           AND a.id=c.root_accrual_id
                       WHERE c.tenant_id=? AND a.management_contract_id=?
                       ORDER BY c.id""", (TENANT_ID, cid)).fetchall():
                view = credit_view(db, credit)
                if view["open_amount"] > 0:
                    credits_open.append({
                        "credit_id": int(credit["id"]),
                        "root_accrual_id": int(credit["root_accrual_id"]),
                        "management_contract_id": cid,
                        "open_amount": view["open_amount"]})
            for obligation in db.execute(
                    """SELECT o.* FROM advance_refund_obligations o
                       JOIN expense_liabilities li
                         ON li.tenant_id=o.tenant_id
                           AND li.id=o.liability_id
                       JOIN expense_items ei
                         ON ei.tenant_id=li.tenant_id
                           AND ei.id=li.expense_item_id
                       WHERE o.tenant_id=? AND ei.management_contract_id=?
                       ORDER BY o.id""", (TENANT_ID, cid)).fetchall():
                open_amount = int(obligation["amount"]) \
                    - obligation_settled103(db, obligation) \
                    - obligation_reduction103(db, obligation)
                if open_amount > 0:
                    advance_open.append({
                        "obligation_id": int(obligation["id"]),
                        "management_contract_id": cid,
                        "open_amount": open_amount})
        dispositions = db.execute(
            """SELECT result, status, COUNT(*) AS n
               FROM contract_month_dispositions WHERE tenant_id=?
                 AND period_month=? GROUP BY result, status""",
            (TENANT_ID, month_date)).fetchall()
        reconciliations = []
        for account in db.execute(
                "SELECT id FROM fund_accounts WHERE tenant_id=?",
                (TENANT_ID,)).fetchall():
            current = current_reconciliation(db, int(account["id"]),
                                             month_date)
            reconciliations.append({
                "fund_account_id": int(account["id"]),
                "status": current["status"] if current else None,
                "revision": int(current["revision"]) if current else None})
        return {
            "scope": "g103", "period": month_date.strftime("%Y-%m"),
            "origin": origin, "origin_scope_ref": origin_scope,
            "origin_scope_tokens": sorted(_reopen_scope_tokens(
                {"origin_scope_ref": origin_scope}))
            if origin_scope else [],
            "settlements": [
                {"id": int(r["id"]),
                 "management_contract_id": int(r["management_contract_id"]),
                 "settlement_kind": r["settlement_kind"],
                 "status": r["status"],
                 "payable_amount": int(r["payable_amount"])}
                for r in settlements],
            "charges_by_contract": [
                {"management_contract_id": int(r["management_contract_id"]),
                 "count": int(r["n"]), "total": int(r["total"])}
                for r in charges],
            "obligations": obligations,
            "ledger_balances": balances,
            "fee_credits_open": credits_open,
            "advance_refund_obligations_open": advance_open,
            "dispositions": [
                {"result": r["result"], "status": r["status"],
                 "count": int(r["n"])} for r in dispositions],
            "reconciliations": reconciliations,
            "unverifiable_obligation_ids": [
                o["id"] for o in obligations
                if o["debit_evidence_status"] == "UNVERIFIABLE"]}

    @router.post("/month-closes/{month}/prepare", status_code=201)
    def prepare_month103(month: str, actor=Depends(finance)):
        month_date = _month_param(month)
        period = month_date.strftime("%Y-%m")
        def operation(db):
            if g106_first_month_gate_blocks(db, "month_close_prepare"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for month_close_prepare")

            db.execute(
                "INSERT INTO month_close_period_locks(period) VALUES (?) "
                "ON DUPLICATE KEY UPDATE period=period", (period,))
            db.execute(
                "SELECT period FROM month_close_period_locks WHERE period=? "
                "FOR UPDATE", (period,))
            current = month_close_current(db, period)
            origin = current["status"] if current else "OPEN"
            if origin == "PREPARED":
                conflict("既に PREPARED です")
            # M-30 (RW-5): prepare is allowed ONLY from OPEN or
            # REOPENED (frozen section 10.1/10.2). A CLOSED month can
            # never be a prepare source -- it must go through the
            # structured reopen procedure first. (The former behaviour
            # also let the g103 entrance diverge from the frozen
            # state machine; the close suite's CLOSED-origin
            # expectations were corrected with this change, M-16.)
            if origin not in ("OPEN", "REOPENED"):
                conflict(f"状態 {origin} からは prepare できません"
                         "（許容される来源は OPEN / REOPENED のみ・"
                         "§10.1）")
            origin_scope = current["origin_scope_ref"] if current else None
            # M-18: origin_scope_ref is the only scope source carried
            # forward; reopen_reason free text must never become one.
            snapshot = json.dumps(
                month_snapshot103(db, month_date, origin, origin_scope),
                sort_keys=True, ensure_ascii=False, default=str)
            digest = hashlib.sha256(snapshot.encode()).hexdigest()
            version = (current["snapshot_version"] + 1) if current else 1
            row_id = str(_uuid_b4.uuid4())
            db.execute(
                """INSERT INTO month_closes
                   (id, period, snapshot_version, status, snapshot_json,
                    snapshot_sha256, prepared_by, prepared_at,
                    origin_period_status, origin_scope_ref)
                   VALUES (?,?,?,'PREPARED',?,?,?,UTC_TIMESTAMP(6),?,?)""",
                (row_id, period, version, snapshot, digest, actor.user_id,
                 origin, origin_scope))
            audit103(db, actor, "g103.month_closes.prepare", "month_closes",
                     None, ref=row_id, note=f"origin:{origin}")
            return {"period": period, "status": "PREPARED",
                    "origin_period_status": origin,
                    "origin_scope_ref": origin_scope,
                    "snapshot_version": version}
        return write(operation)

    @router.post("/month-closes/{month}/cancel-prepare")
    def cancel_prepare103(month: str, payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("reason",), required=("reason",))
        month_date = _month_param(month)
        period = month_date.strftime("%Y-%m")
        def operation(db):
            db.execute(
                "SELECT period FROM month_close_period_locks WHERE period=? "
                "FOR UPDATE", (period,))
            current = db.execute(
                """SELECT * FROM month_closes WHERE period=?
                   ORDER BY snapshot_version DESC LIMIT 1 FOR UPDATE""",
                (period,)).fetchone()
            if current is None or current["status"] != "PREPARED":
                conflict("PREPARED 状態の月のみ取消できます")
            origin = current["origin_period_status"] or "OPEN"
            if origin == "REOPENED" and actor.user_id and \
                    role_of(actor) != "executive":
                invalid("origin が REOPENED の取消には executive 承認が"
                        "必要です")
            # M-30 (RW-5): cancelling a prepare NEVER deletes the
            # month-close record -- not even for a first OPEN-origin
            # prepare. The snapshot is invalidated in place and the
            # row (with its prepared_by / prepared_at history) is
            # kept; the period returns exactly to its origin status.
            snap = _json_of(current["snapshot_json"], {}) or {}
            snap["snapshot_invalidated"] = True
            snap["invalidated_reason"] = values["reason"]
            db.execute(
                """UPDATE month_closes SET status=?,
                   snapshot_json=?, snapshot_sha256=? WHERE id=?""",
                (origin, json.dumps(snap, ensure_ascii=False,
                                    default=str),
                 hashlib.sha256(json.dumps(
                     snap, sort_keys=True, ensure_ascii=False,
                     default=str).encode()).hexdigest(),
                 current["id"]))
            restored = origin
            audit103(db, actor, "g103.month_closes.cancel_prepare",
                     "month_closes", None, ref=current["id"],
                     note=f"復元先:{restored} 理由:{values['reason']}")
            return {"period": period, "status": restored,
                    "note": "origin へ正確に復元しました（一律 OPEN には"
                            "しません）"}
        return write(operation)

    @router.post("/month-closes/{month}/close")
    def close_month103(month: str, actor=Depends(executive)):
        month_date = _month_param(month)
        period = month_date.strftime("%Y-%m")
        def operation(db):
            if g106_first_month_gate_blocks(db, "month_close_execute"):
                raise HTTPException(403, "E-GATE-CLOSED: first-month gate is closed for month_close_execute")

            db.execute(
                "SELECT period FROM month_close_period_locks WHERE period=? "
                "FOR UPDATE", (period,))
            current = db.execute(
                """SELECT * FROM month_closes WHERE period=?
                   ORDER BY snapshot_version DESC LIMIT 1 FOR UPDATE""",
                (period,)).fetchone()
            if current is None or current["status"] != "PREPARED":
                conflict("PREPARED 状態の月のみ close できます")
            if int(current["prepared_by"]) == actor.user_id:
                invalid("prepare 者と close 者は同一人物ではいけません")
            blockers = []
            open_settlements = db.execute(
                """SELECT id, status FROM owner_settlements WHERE tenant_id=?
                   AND settlement_month=? AND status IN
                   ('DRAFT','SUBMITTED','APPROVED')""",
                (TENANT_ID, month_date)).fetchall()
            for row in open_settlements:
                blockers.append(
                    f"精算 {row['id']} が {row['status']} で未確定です")
            # RW-8 (M-30): the close premise iterates the SAME full
            # applicable contract set as the prepare snapshot
            # (month_contract_ids103), not only contracts that happen
            # to have a rent charge in the month.
            contracts = [{"cid": cid} for cid in
                         month_contract_ids103(db, month_date)]
            for entry in contracts:
                settled = db.execute(
                    """SELECT COUNT(*) AS n FROM owner_settlements
                       WHERE tenant_id=? AND management_contract_id=?
                         AND settlement_month=? AND status='FINALIZED'""",
                    (TENANT_ID, entry["cid"], month_date)).fetchone()["n"]
                disp = db.execute(
                    """SELECT COUNT(*) AS n FROM contract_month_dispositions
                       WHERE tenant_id=? AND management_contract_id=?
                         AND period_month=? AND status='CONFIRMED'""",
                    (TENANT_ID, entry["cid"], month_date)).fetchone()["n"]
                if not settled and not disp:
                    blockers.append(
                        f"契约 {entry['cid']} の精算が FINALIZED でも"
                        "処置登記済みでもありません")
            accounts = db.execute(
                "SELECT id FROM fund_accounts WHERE tenant_id=?",
                (TENANT_ID,)).fetchall()
            for account in accounts:
                blockers.extend(reconciliation_close_gate(
                    db, int(account["id"]), month_date))
            unprocessed = db.execute(
                """SELECT COUNT(*) AS n FROM bank_transactions
                   WHERE tenant_id=? AND status IN ('IMPORTED','HELD')
                     AND transaction_date>=? AND transaction_date<?""",
                (TENANT_ID, month_date,
                 _month_of(month_date + _timedelta(days=32)))).fetchone()["n"]
            if int(unprocessed) > 0:
                blockers.append(
                    f"未処理の銀行行が {int(unprocessed)} 件あります")
            pool = db.execute(
                """SELECT COUNT(*) AS n FROM payments WHERE tenant_id=?
                   AND status='UNALLOCATED' AND management_contract_id IS NULL
                   AND received_date>=? AND received_date<?""",
                (TENANT_ID, month_date,
                 _month_of(month_date + _timedelta(days=32)))).fetchone()["n"]
            if int(pool) > 0:
                blockers.append(
                    f"未識別プール残が {int(pool)} 件あります")
            unfulfilled = db.execute(
                """SELECT o.id FROM remittance_obligations o
                   JOIN owner_settlements s ON s.tenant_id=o.tenant_id
                     AND s.id=o.settlement_id
                   WHERE o.tenant_id=? AND s.settlement_month=?
                     AND o.status NOT IN ('CONFIRMED','CANCELLED')""",
                (TENANT_ID, month_date)).fetchall()
            for row in unfulfilled:
                blockers.append(
                    f"送金義務 {row['id']} が未履行です（警告ではなく阻断）")
            # M-30 (RW-5): the remaining frozen close premises --
            # unredeemed management-fee over-collection credits
            # (recomputed L > 0), unsettled advance-refund obligation
            # remainders, shared-gate anomalies (frozen obligations)
            # and undecided UNVERIFIABLE obligations.
            snap = month_snapshot103(db, month_date,
                                     current["origin_period_status"],
                                     current["origin_scope_ref"])
            for entry in snap["fee_credits_open"]:
                blockers.append(
                    f"管理費超收義務 {entry['credit_id']} に未清償残額 "
                    f"{entry['open_amount']} 円があります（L 復算）")
            for entry in snap["advance_refund_obligations_open"]:
                blockers.append(
                    f"立替返還義務 {entry['obligation_id']} に未清償残額 "
                    f"{entry['open_amount']} 円があります")
            for entry in snap["obligations"]:
                if entry["frozen"]:
                    blockers.append(
                        f"送金義務 {entry['id']} が共有ゲート異常により"
                        "凍結中です")
                if entry["debit_evidence_status"] == "UNVERIFIABLE":
                    blockers.append(
                        f"送金義務 {entry['id']} が UNVERIFIABLE のまま"
                        "未定性です")
            blockers.extend(skipped_revalidate(db, month_date))
            # B6-C-5: fund-equation / occupation re-execution.
            blockers.extend(month_close_revalidate103(db, month_date))
            if blockers:
                blocked(blockers)
            db.execute(
                """UPDATE month_closes SET status='CLOSED', closed_by=?,
                   closed_at=UTC_TIMESTAMP(6) WHERE id=?""",
                (actor.user_id, current["id"]))
            audit103(db, actor, "g103.month_closes.close", "month_closes",
                     None, ref=current["id"], note="前提全項充足")
            return {"period": period, "status": "CLOSED"}
        return write(operation)

    # ---- section 11: metering -------------------------------------------
    @router.post("/utility-tariff-plans", status_code=201)
    def create_tariff_plan(payload: dict, actor=Depends(executive)):
        values = body_of(payload, ("building_id", "meter_type",
                                   "charge_type_id", "basic_fee_amount",
                                   "unit_price", "tier_json",
                                   "rounding_rule", "effective_from",
                                   "effective_to"),
                         required=("meter_type", "charge_type_id",
                                   "basic_fee_amount", "unit_price"))
        if values["meter_type"] not in ("WATER", "ELECTRICITY", "GAS"):
            invalid("meter_type が正しくありません")
        if values.get("rounding_rule", "FLOOR") not in (
                "FLOOR", "ROUND", "CEIL"):
            invalid("rounding_rule が正しくありません")
        def operation(db):
            eff_from = _check_date(values["effective_from"],
                                   "effective_from") \
                if values.get("effective_from") else None
            eff_to = _check_date(values["effective_to"], "effective_to") \
                if values.get("effective_to") else None
            overlap = db.execute(
                """SELECT id FROM utility_tariff_plans WHERE tenant_id=?
                   AND meter_type=? AND charge_type_id=?
                   AND ((building_id IS NULL AND ? IS NULL) OR building_id=?)
                   AND status='ACTIVE'
                   AND (effective_from IS NULL OR ? IS NULL
                        OR effective_from<?)
                   AND (effective_to IS NULL OR ? IS NULL
                        OR effective_to>?)""",
                (TENANT_ID, values["meter_type"], values["charge_type_id"],
                 values.get("building_id"), values.get("building_id"),
                 eff_to, eff_to, eff_from, eff_from)).fetchone()
            if overlap is not None:
                blocked(["有効期間が重なる料金版が既に存在します"])
            row_id = insert(db, actor, "utility_tariff_plans", dict(
                building_id=values.get("building_id"),
                meter_type=values["meter_type"],
                charge_type_id=int(values["charge_type_id"]),
                basic_fee_amount=int(values["basic_fee_amount"]),
                unit_price=str(values["unit_price"]),
                tier_json=json.dumps(values["tier_json"])
                if values.get("tier_json") else None,
                rounding_rule=values.get("rounding_rule", "FLOOR"),
                effective_from=eff_from, effective_to=eff_to,
                status="ACTIVE"))
            audit103(db, actor, "g103.utility_tariff_plans.create",
                     "utility_tariff_plans", row_id)
            return get(db, "utility_tariff_plans", row_id)
        return write(operation)

    @router.post("/utility-meters", status_code=201)
    def create_meter(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("meter_code", "unit_id", "meter_type",
                                   "serial_number", "installed_from",
                                   "installed_to"),
                         required=("meter_code", "unit_id", "meter_type"))
        if values["meter_type"] not in ("WATER", "ELECTRICITY", "GAS"):
            invalid("meter_type が正しくありません")
        def operation(db):
            get(db, "units", int(values["unit_id"]))
            assert_not_revoked103(db, "units", int(values["unit_id"]))
            row_id = insert(db, actor, "utility_meters", dict(
                meter_code=values["meter_code"],
                unit_id=int(values["unit_id"]),
                meter_type=values["meter_type"],
                serial_number=values.get("serial_number"),
                installed_from=_check_date(values["installed_from"],
                                           "installed_from")
                if values.get("installed_from") else None,
                installed_to=_check_date(values["installed_to"],
                                         "installed_to")
                if values.get("installed_to") else None,
                status="ACTIVE"))
            audit103(db, actor, "g103.utility_meters.create",
                     "utility_meters", row_id)
            return get(db, "utility_meters", row_id)
        return write(operation)

    def lease_for_unit_at(db, unit_id, day):
        assert_not_revoked103(db, "units", unit_id)
        row = db.execute(
            """SELECT * FROM leases WHERE tenant_id=? AND unit_id=?
               AND start_date<=?
               AND (actual_move_out_date IS NULL OR actual_move_out_date>=?)
               ORDER BY start_date DESC, id DESC LIMIT 1""",
            (TENANT_ID, unit_id, day, day)).fetchone()
        if row is not None:
            assert_not_revoked103(db, "leases", row["id"])
        return row

    def contract_for_unit_at(db, unit_id, day):
        assert_not_revoked103(db, "units", unit_id)
        row = db.execute(
            """SELECT mc.* FROM management_contract_units cu
               JOIN management_contracts mc ON mc.tenant_id=cu.tenant_id
                 AND mc.id=cu.management_contract_id
               WHERE cu.tenant_id=? AND cu.unit_id=? AND cu.valid_from<=?
                 AND (cu.valid_to IS NULL OR cu.valid_to>=?)
               ORDER BY cu.valid_from DESC LIMIT 1""",
            (TENANT_ID, unit_id, day, day)).fetchone()
        if row is not None:
            assert_not_revoked103(db, "management_contracts", row["id"])
        return row

    def tariff_for(db, unit_id, meter_type, month):
        building = db.execute(
            "SELECT building_id FROM units WHERE tenant_id=? AND id=?",
            (TENANT_ID, unit_id)).fetchone()
        building_id = building["building_id"] if building else None
        rows = db.execute(
            """SELECT * FROM utility_tariff_plans WHERE tenant_id=?
               AND meter_type=? AND status='ACTIVE'
               AND (effective_from IS NULL OR effective_from<=?)
               AND (effective_to IS NULL OR effective_to>?)
               ORDER BY (building_id IS NOT NULL) DESC, id DESC""",
            (TENANT_ID, meter_type, month, month)).fetchall()
        for row in rows:
            if row["building_id"] is None or \
                    int(row["building_id"]) == int(building_id or -1):
                return row
        return None

    def usage_charge_amount(plan, usage):
        """Section 11.3 order: usage -> tier subtotal (decimal) -> plus
        basic fee handled by caller -> rounding rule to integer yen."""
        from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING, \
            ROUND_HALF_UP
        usage = Decimal(str(usage))
        tiers = _json_of(plan["tier_json"], None) if plan.get("tier_json") \
            else None
        if tiers:
            subtotal = Decimal("0")
            lower = Decimal("0")
            for tier in tiers:
                up_to = Decimal(str(tier["up_to"])) \
                    if tier.get("up_to") is not None else None
                segment = usage - lower if up_to is None \
                    else min(usage, up_to) - lower
                if segment > 0:
                    subtotal += segment * Decimal(str(tier["unit_price"]))
                if up_to is not None:
                    lower = up_to
        else:
            subtotal = usage * Decimal(str(plan["unit_price"]))
        return subtotal

    def round_yen(plan, decimal_amount):
        from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING, \
            ROUND_HALF_UP
        rule = plan["rounding_rule"]
        mode = {"FLOOR": ROUND_FLOOR, "ROUND": ROUND_HALF_UP,
                "CEIL": ROUND_CEILING}[rule]
        return int(decimal_amount.quantize(Decimal("1"), rounding=mode))

    @router.post("/meter-readings", status_code=201)
    def create_reading(payload: dict, actor=Depends(manager_role)):
        values = body_of(payload, ("meter_id", "reading_date",
                                   "service_month", "current_value",
                                   "previous_value", "lease_id"),
                         required=("meter_id", "reading_date",
                                   "service_month", "current_value"))
        reading_date = _check_date(values["reading_date"], "reading_date")
        month = _check_month(values["service_month"], "service_month")
        def operation(db):
            meter = get(db, "utility_meters", int(values["meter_id"]),
                        lock=True)
            lock_periods(db, [month])
            lease = None
            if values.get("lease_id"):
                lease = get(db, "leases", int(values["lease_id"]))
                assert_not_revoked103(db, "leases", lease["id"])
                assert_not_revoked103(db, "units", int(meter["unit_id"]))
            else:
                lease = lease_for_unit_at(db, int(meter["unit_id"]),
                                          reading_date)
            if lease is None:
                blocked(["検針日時点で有効な lease がありません"])
            previous = values.get("previous_value")
            if previous is None:
                last = db.execute(
                    """SELECT current_value FROM meter_readings
                       WHERE tenant_id=? AND meter_id=? AND status
                         NOT IN ('SUPERSEDED','CANCELLED')
                       ORDER BY reading_date DESC, revision DESC LIMIT 1""",
                    (TENANT_ID, meter["id"])).fetchone()
                previous = last["current_value"] if last else 0
            from decimal import Decimal
            usage = Decimal(str(values["current_value"])) - \
                Decimal(str(previous))
            if usage < 0:
                blocked(["使用量が負値です（メーター交換/巻戻しは区間事実"
                         "として登記してください・§11.4）"])
            plan = tariff_for(db, int(meter["unit_id"]),
                              meter["meter_type"], month)
            group = f"MR-{_uuid_b4.uuid4().hex[:16]}"
            # M-11 (RW-5 / E-04): billing_unit_key is the billing-unit
            # SERIES identity, derived deterministically from
            # lease_id + meter_type + service_month only. meter_id is
            # the physical reading-fact identity and never enters the
            # series identity; the key is invariant across revisions.
            billing_key = f"{lease['id']}:{meter['meter_type']}:{month}"
            row_id = insert(db, actor, "meter_readings", dict(
                meter_id=int(meter["id"]), lease_id=int(lease["id"]),
                meter_type=meter["meter_type"], reading_date=reading_date,
                service_month=month, previous_value=str(previous),
                current_value=str(values["current_value"]),
                tariff_plan_id=int(plan["id"]) if plan else None,
                tariff_snapshot=json.dumps(
                    {"basic_fee_amount": int(plan["basic_fee_amount"]),
                     "unit_price": str(plan["unit_price"]),
                     "rounding_rule": plan["rounding_rule"]}
                    if plan else {}, ensure_ascii=False),
                usage_amount=str(usage), charge_amount=None, charge_id=None,
                reading_group_id=group, billing_unit_key=billing_key,
                revision=1, status="DRAFT",
                idempotency_key=f"meter:{meter['id']}:{lease['id']}:"
                                f"{month}:r1"))
            audit103(db, actor, "g103.meter_readings.create",
                     "meter_readings", row_id,
                     note=f"usage:{usage}")
            return get(db, "meter_readings", row_id)
        return write(operation)

    @router.post("/meter-readings/{row_id}/confirm")
    def confirm_reading(row_id: int, actor=Depends(manager_role)):
        def operation(db):
            # M-09: period lock on the service month first.
            peek = get(db, "meter_readings", row_id)
            lock_periods(db, [peek["service_month"]], scope="metering")
            row = get(db, "meter_readings", row_id, lock=True)
            if row["status"] != "DRAFT":
                conflict(f"状態 {row['status']} では確定できません")
            update(db, actor, "meter_readings", row, {"status": "CONFIRMED"})
            audit103(db, actor, "g103.meter_readings.confirm",
                     "meter_readings", row_id)
            return get(db, "meter_readings", row_id)
        return write(operation)

    @router.post("/meter-readings/{row_id}/edit")
    def edit_reading(row_id: int, payload: dict,
                     actor=Depends(manager_role)):
        values = body_of(payload, ("current_value", "previous_value"),
                         required=("current_value",))
        def operation(db):
            # M-09: period lock on the service month first.
            peek = get(db, "meter_readings", row_id)
            lock_periods(db, [peek["service_month"]], scope="metering")
            row = get(db, "meter_readings", row_id, lock=True)
            if row["status"] in ("CONFIRMED", "CHARGED"):
                conflict("確定済み reading の直接編集はできません"
                         "（revision による訂正のみ・§11）")
            from decimal import Decimal
            usage = Decimal(str(values["current_value"])) - \
                Decimal(str(values.get("previous_value",
                                       row["previous_value"])))
            update(db, actor, "meter_readings", row,
                   {"current_value": str(values["current_value"]),
                    "usage_amount": str(usage)})
            return get(db, "meter_readings", row_id)
        return write(operation)

    @router.post("/meter-readings/{row_id}/revise", status_code=201)
    def revise_reading(row_id: int, payload: dict,
                       actor=Depends(manager_role)):
        values = body_of(payload, ("current_value", "previous_value",
                                   "lease_id"),
                         required=("current_value",))
        def operation(db):
            row = get(db, "meter_readings", row_id, lock=True)
            if row["status"] in ("SUPERSEDED", "CANCELLED"):
                conflict("失効済み reading は改訂できません")
            lock_periods(db, [row["service_month"]])
            if row["charge_id"]:
                charge = get(db, "rent_charges", int(row["charge_id"]),
                             lock=True)
                if charge["status"] not in ("CANCELLED",):
                    # RW-7 (M-11-R2): same guard as the finalize
                    # stale-series path -- a charge with live
                    # allocations must not be cancelled directly on
                    # the revise path either; the correction /
                    # compensation path is required (section 11.3).
                    if alloc_net(db, "charge_id",
                                 int(charge["id"])) > 0 or \
                            charge_in_finalized_settlement(db, charge):
                        blocked([
                            f"請求 {charge['id']} には有効な"
                            "消込または確定済み精算の事実があるため、"
                            "検針更正による直接取消は"
                            "できません（更正・補償経路が必要です"
                            "・§11.3）"])
                    update(db, actor, "rent_charges", charge,
                           {"status": "CANCELLED",
                            "cancellation_reason": "検針更正による取消（§11.3）"})
            update(db, actor, "meter_readings", row,
                   {"status": "SUPERSEDED"})
            from decimal import Decimal
            previous = values.get("previous_value", row["previous_value"])
            usage = Decimal(str(values["current_value"])) - \
                Decimal(str(previous))
            lease_id = int(values.get("lease_id", row["lease_id"]))
            billing_key = f"{lease_id}:{row['meter_type']}:" \
                          f"{row['service_month']}"
            new_id = insert(db, actor, "meter_readings", dict(
                meter_id=int(row["meter_id"]), lease_id=lease_id,
                meter_type=row["meter_type"],
                reading_date=row["reading_date"],
                service_month=row["service_month"],
                previous_value=str(previous),
                current_value=str(values["current_value"]),
                tariff_plan_id=row["tariff_plan_id"],
                tariff_snapshot=row["tariff_snapshot"],
                usage_amount=str(usage), charge_amount=None, charge_id=None,
                reading_group_id=row["reading_group_id"],
                billing_unit_key=billing_key,
                revision=int(row["revision"]) + 1, status="DRAFT",
                idempotency_key=f"meter:{row['meter_id']}:{lease_id}:"
                                f"{row['service_month']}:"
                                f"r{int(row['revision']) + 1}"))
            audit103(db, actor, "g103.meter_readings.revise",
                     "meter_readings", new_id,
                     ref=f"supersedes:{row_id}")
            return get(db, "meter_readings", new_id)
        return write(operation)

    @router.post("/utility/finalize-month", status_code=201)
    def finalize_metering_month(payload: dict, actor=Depends(manager_role)):
        values = body_of(payload, ("unit_id", "meter_type", "service_month"),
                         required=("unit_id", "meter_type", "service_month"))
        month = _check_month(values["service_month"], "service_month")
        def operation(db):
            # RW-7 (M-09-R2): period lock BEFORE the unit entity lock.
            lock_periods(db, [month])
            unit = get(db, "units", int(values["unit_id"]), lock=True)
            meters = db.execute(
                """SELECT * FROM utility_meters WHERE tenant_id=?
                   AND unit_id=? AND meter_type=? AND status='ACTIVE'
                   AND (installed_from IS NULL OR installed_from<=?)
                   AND (installed_to IS NULL OR installed_to>=?)""",
                (TENANT_ID, unit["id"], values["meter_type"],
                 _month_end(month), month)).fetchall()
            blockers = []
            readings = db.execute(
                """SELECT r.* FROM meter_readings r WHERE r.tenant_id=?
                   AND r.service_month=? AND r.meter_type=?
                   AND r.status IN ('CONFIRMED','CHARGED')
                   AND r.meter_id IN (SELECT id FROM utility_meters
                     WHERE tenant_id=? AND unit_id=?)""",
                (TENANT_ID, month, values["meter_type"],
                 TENANT_ID, unit["id"])).fetchall()
            read_meter_ids = {int(r["meter_id"]) for r in readings}
            for meter in meters:
                if int(meter["id"]) not in read_meter_ids:
                    blockers.append(
                        f"メーター {meter['meter_code']} の当月検針が"
                        "ありません（欠測・推定値は入れません）")
            if not readings:
                blockers.append("確定済み検針がありません")
            plan = tariff_for(db, int(unit["id"]), values["meter_type"],
                              month)
            if plan is None:
                blockers.append("適用料金版がありません")
            # basic-fee attribution (E-03, option 1): (1) lease valid at
            # month end; (2) otherwise the lease whose validity ended
            # latest within the month; (3) otherwise unattributable.
            month_end = _month_end(month)
            basic_lease = lease_for_unit_at(db, int(unit["id"]), month_end)
            if basic_lease is None:
                candidate = db.execute(
                    """SELECT * FROM leases WHERE tenant_id=? AND unit_id=?
                       AND start_date<=? AND actual_move_out_date>=?
                       AND actual_move_out_date<=?
                       ORDER BY actual_move_out_date DESC, start_date DESC,
                         id DESC LIMIT 1""",
                    (TENANT_ID, unit["id"], month_end, month,
                     month_end)).fetchone()
                basic_lease = candidate
            if basic_lease is None:
                blockers.append(
                    "基本費の帰属先 lease がありません（帰属不能）")
            if blockers:
                blocked(blockers)
            from decimal import Decimal
            # M-11 (RW-5): the billing series is the COMPLETE current
            # reading set of the billing unit (lease, meter_type,
            # month). Its revision identity is a fingerprint of the
            # whole set (per physical reading: group + revision +
            # usage + meter). A max(revision) cannot express the set:
            # revising the meter at revision 1 of a two-meter unit
            # leaves max unchanged while usage changes. When the
            # fingerprint changes, the old series charge is cancelled
            # through the legal correction path (never rewritten) and
            # a new charge is created under the new series reference.
            by_lease = {}
            for reading in readings:
                by_lease.setdefault(int(reading["lease_id"]), []).append(
                    reading)
            # M-12 (RW-5): basic-fee attribution is INDEPENDENT of the
            # readings grouping. It follows the frozen E-03 order
            # (month-end lease, else the month's last valid lease)
            # even when that lease has no readings of its own -- the
            # billing unit is then created carrying the basic fee
            # with zero usage, instead of the fee silently vanishing
            # because the lease never entered by_lease.
            if int(basic_lease["id"]) not in by_lease:
                by_lease[int(basic_lease["id"])] = []
            created = []
            corrections = []
            for lease_id, rows in sorted(by_lease.items()):
                usage = sum(Decimal(str(r["usage_amount"])) for r in rows)
                variable = usage_charge_amount(plan, usage)
                basic = int(plan["basic_fee_amount"]) \
                    if int(basic_lease["id"]) == lease_id else 0
                amount = round_yen(plan, variable + Decimal(basic))
                contract = contract_for_unit_at(db, int(unit["id"]), month)
                if contract is None:
                    blocked(["対象ユニットの管理契约がありません"])
                reading_set = [
                    {"reading_group_id": r["reading_group_id"],
                     "revision": int(r["revision"]),
                     "meter_id": int(r["meter_id"]),
                     "usage": str(r["usage_amount"])}
                    for r in sorted(rows, key=lambda r: (
                        int(r["meter_id"]), int(r["revision"]),
                        int(r["id"])))]
                # RW-7 (M-11-R2): the series identity also covers the
                # tariff plan version and the basic-fee attribution --
                # a plan/basic-fee change is a new billing series.
                fingerprint = hashlib.sha256(
                    ("|".join(
                        f"{d['reading_group_id']}:{d['revision']}:"
                        f"{d['usage']}:{d['meter_id']}"
                        for d in reading_set)
                     + f"|plan:{plan['id']}:{plan['basic_fee_amount']}"
                       f":{plan['charge_type_id']}"
                       f":basic:{basic}").encode()
                ).hexdigest()[:16]
                # RW-8 (M-11): the fingerprint is computed over the
                # FULL billing facts in every case -- a basic-only
                # series (no readings) hashes its (empty) reading
                # set together with the plan version and the basic
                # fee, so a tariff version or basic-fee change mints
                # a NEW series identity instead of reusing the old
                # charge under a fixed placeholder fingerprint.
                reference = f"UM:{lease_id}:{values['meter_type']}:" \
                            f"{month}:s{fingerprint}"
                existing = db.execute(
                    """SELECT * FROM rent_charges WHERE tenant_id=?
                       AND source_type='UTILITY_METERING'
                       AND source_reference=?""",
                    (TENANT_ID, reference)).fetchone()
                if existing is not None and \
                        existing["status"] != "CANCELLED":
                    charge_id = int(existing["id"])
                else:
                    if existing is not None:
                        reference = f"{reference}:c{int(existing['id'])}"
                    stale = db.execute(
                        """SELECT * FROM rent_charges WHERE tenant_id=?
                           AND source_type='UTILITY_METERING'
                           AND lease_id=? AND service_month=?
                           AND status<>'CANCELLED'
                           AND source_reference LIKE ?""",
                        (TENANT_ID, lease_id, month,
                         f"UM:{lease_id}:{values['meter_type']}:"
                         f"{month}:%")).fetchall()
                    for old_charge in stale:
                        # RW-7 (M-11-R2): direct status flips are the
                        # legal cancellation path ONLY for an unused
                        # charge. A charge with live allocations (or
                        # consumed by a FINALIZED settlement) must go
                        # through the correction/compensation path --
                        # refuse the whole re-finalize instead of
                        # silently cancelling it here.
                        if alloc_net(db, "charge_id",
                                     int(old_charge["id"])) > 0 or \
                                charge_in_finalized_settlement(
                                    db, old_charge):
                            blocked([
                                f"請求 {old_charge['id']} には有効な"
                                "消込または確定済み精算の事実があるため、"
                                "系列改訂による直接取消は"
                                "できません（更正・補償経路が必要です"
                                "・§11.3）"])
                        update(db, actor, "rent_charges", old_charge,
                               {"status": "CANCELLED",
                                "cancellation_reason":
                                    "検針系列の改訂による更正取消"
                                    "（§11.3・旧請求は書換えず取消）"})
                        corrections.append({
                            "cancelled_charge_id": int(old_charge["id"]),
                            "superseded_reference":
                                old_charge["source_reference"],
                            "new_reference": reference})
                    charge_type = get(db, "charge_types",
                                      int(plan["charge_type_id"]))
                    charge_id = insert(db, actor, "rent_charges", dict(
                        charge_code=f"CH-UM-{lease_id}-"
                                    f"{month.strftime('%Y%m')}-"
                                    f"s{fingerprint[:10]}",
                        lease_id=lease_id,
                        management_contract_id=int(contract["id"]),
                        charge_type_id=int(plan["charge_type_id"]),
                        service_month=month, service_from=month,
                        service_to=month_end, due_date=month_end,
                        amount=amount,
                        tax_category=charge_type["tax_category"],
                        tax_amount=0,
                        beneficiary_snapshot=json.dumps(
                            {"source": "UTILITY_METERING",
                             "basic_fee": basic,
                             "usage": str(usage),
                             "series_fingerprint": fingerprint,
                             "reading_set": reading_set},
                            ensure_ascii=False),
                        source_type="UTILITY_METERING",
                        source_reference=reference, status="UNPAID"))
                for reading in rows:
                    fresh = get(db, "meter_readings", int(reading["id"]))
                    update(db, actor, "meter_readings", fresh,
                           {"status": "CHARGED", "charge_id": charge_id,
                            "charge_amount": amount})
                created.append({"lease_id": lease_id,
                                "charge_id": charge_id, "amount": amount,
                                "usage": str(usage), "basic_fee": basic,
                                "series_fingerprint": fingerprint})
            _basic_contract = contract_for_unit_at(db, int(unit["id"]), month)
            if _basic_contract is not None:
                invalidate_skipped103(db, actor, int(_basic_contract["id"]),
                                      month)
            audit103(db, actor, "g103.utility.finalize_month",
                     "utility_meters", None,
                     note=f"unit:{unit['id']} type:{values['meter_type']} "
                          f"month:{month} charges:{len(created)}")
            return {"unit_id": int(unit["id"]),
                    "meter_type": values["meter_type"],
                    "service_month": str(month), "charges": created,
                    "corrections": corrections,
                    "basic_fee_attributed_lease_id": int(basic_lease["id"])}
        return write(operation)

    @router.get("/utility-meters", dependencies=[Depends(account_read)])
    def list_meters103():
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM utility_meters WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,)).fetchall()
            return {"items": rows,
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    @router.get("/meter-readings", dependencies=[Depends(account_read)])
    def list_readings103():
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM meter_readings WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,)).fetchall()
            return {"items": rows,
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    # ---- section 12.2: opening import (minimum path) --------------------
    # ------------------------------------------------------------------
    # Section 12.2 / M-32 (RW-5): opening import follows the existing
    # migration lifecycle -- DRAFT registration with control totals
    # recorded UP FRONT, full pre-validation, then ONE atomic POSTED
    # by a second person. No per-row capture-and-continue: any blocker
    # aborts the whole posting and nothing is booked. A POSTED batch
    # is immutable (no appends, no rewrites); corrections exist only
    # as CORRECTION rows. This is the minimum capability-verification
    # path, NOT the G1-06 full migration tool.
    # ------------------------------------------------------------------
    OPENING_CATEGORIES = (
        "OPENING_BALANCE", "OPENING_RECEIVABLE", "OPENING_OBLIGATION",
        "OPENING_REMITTANCE_UNKNOWN", "OPENING_PAYMENT", "OPENING_DEPOSIT",
        "OPENING_ADVANCE", "OPENING_FEE_ACCRUAL", "OPENING_PAYABLE",
        "OPENING_PAYABLE_DEDUCTED", "UNRESOLVED")

    def _opening_batch_view(db, batch):
        rows = db.execute(
            """SELECT * FROM migration_batch_items WHERE tenant_id=?
               AND batch_id=? AND item_role='ROOT' ORDER BY id""",
            (TENANT_ID, batch["id"])).fetchall()
        return {"batch_id": int(batch["id"]),
                "batch_code": batch["batch_code"],
                "status": batch["status"],
                "control_totals": _json_of(batch["control_totals"], {}),
                "registered": [
                    {"source_identity_key": r["source_identity_key"],
                     "item_id": int(r["id"]),
                     "object_category": r["object_category"],
                     "amount": int(r["source_amount"]),
                     "result": r["result"]} for r in rows]}

    @router.post("/opening-imports", status_code=201)
    def opening_import(payload: dict, actor=Depends(finance)):
        values = body_of(payload, ("items", "batch_code", "control_totals"),
                         required=("items",))
        if not isinstance(values["items"], list) or not values["items"]:
            invalid("items は 1 件以上の配列で指定してください")
        control_totals = values.get("control_totals")
        if not isinstance(control_totals, dict) or not control_totals \
                or not _is_int(control_totals.get("count")) \
                or not _is_int(control_totals.get("amount")):
            invalid("制御合計（control_totals）は事前登記が必須です："
                    "count と amount（整数）を含むオブジェクトで指定して"
                    "ください（空の制御合計では登録できません・§12.2）")
        seen = set()
        for item in values["items"]:
            if not isinstance(item, dict) or not item.get("source_identity_key") \
                    or not item.get("object_category") \
                    or not _is_int(item.get("amount")):
                invalid("各 item には source_identity_key / "
                        "object_category / amount（整数）が必須です")
            if item["source_identity_key"] in seen:
                invalid("同一バッチ内に重複した source_identity_key が"
                        "あります")
            seen.add(item["source_identity_key"])
        def operation(db):
            batch_code = values.get("batch_code") or \
                f"OPEN-{_uuid_b4.uuid4().hex[:10]}"
            batch = db.execute(
                """SELECT * FROM migration_batches WHERE tenant_id=?
                   AND batch_code=?""", (TENANT_ID, batch_code)).fetchone()
            if batch is not None:
                if batch["status"] == "POSTED":
                    conflict("POSTED 済みバッチへの追加・改写はできません"
                             "（更正は CORRECTION 行でのみ・§12.2）")
                return _opening_batch_view(db, batch)
            batch_id = insert(db, actor, "migration_batches", dict(
                batch_code=batch_code, migration_kind="INITIAL_ONBOARDING",
                source_description="G1-03 §12.2 期初取込最小経路",
                cutoff_date=_today_jst(), first_open_month=_month_of(
                    _today_jst()), status="DRAFT",
                control_totals=json.dumps(control_totals)))
            duplicates = []
            for item in values["items"]:
                key = item["source_identity_key"]
                existing = db.execute(
                    """SELECT * FROM migration_batch_items WHERE tenant_id=?
                       AND root_identity_key=?""",
                    (TENANT_ID, key)).fetchone()
                if existing is not None:
                    duplicates.append(
                        {"source_identity_key": key,
                         "existing_item_id": int(existing["id"]),
                         "note": "同一キーは既存を返し二重計上しません"})
                    continue
                insert(db, actor, "migration_batch_items", dict(
                    batch_id=batch_id, source_system="G103_OPENING",
                    source_namespace="manual",
                    source_record_key=key.rsplit(":", 1)[-1],
                    source_identity_key=key,
                    object_category=item["object_category"],
                    source_payload=json.dumps(item, ensure_ascii=False,
                                              default=str),
                    source_payload_hash=hashlib.sha256(
                        json.dumps(item, sort_keys=True,
                                   default=str).encode()).hexdigest(),
                    target_entity_type=None, target_entity_id=None,
                    source_amount=int(item["amount"]), posted_amount=None,
                    result="PENDING", item_role="ROOT"))
            audit103(db, actor, "g103.opening_imports.register",
                     "migration_batches", batch_id,
                     note=f"items:{len(values['items'])} "
                          f"dup:{len(duplicates)}")
            view = _opening_batch_view(
                db, get(db, "migration_batches", batch_id))
            view["duplicates"] = duplicates
            view["note"] = ("DRAFT 登記のみです。validate → confirm"
                            "（別人）で原子的に POSTED します")
            return view
        return write(operation)

    def validate_opening_batch(db, batch):
        """Full pre-validation of a DRAFT batch: every registered item
        is checked (category, required references) and the registered
        count/amount must equal the control totals recorded up front.
        Returns the blocker list (empty = valid)."""
        blockers = []
        rows = db.execute(
            """SELECT * FROM migration_batch_items WHERE tenant_id=?
               AND batch_id=? AND item_role='ROOT' ORDER BY id""",
            (TENANT_ID, batch["id"])).fetchall()
        items = []
        for row in rows:
            item = _json_of(row["source_payload"], None)
            if not isinstance(item, dict):
                blockers.append(
                    f"item {row['id']} の payload が復元できません")
                continue
            items.append(item)
            category = item.get("object_category")
            if category not in OPENING_CATEGORIES:
                blockers.append(
                    f"未対応の object_category: {category}"
                    f"（{item.get('source_identity_key')}）")
                continue
            def _exists(table, ref):
                if ref is None:
                    blockers.append(
                        f"{category}（{item.get('source_identity_key')}）"
                        f"に必須参照 {table} がありません")
                    return
                if db.execute(
                        f"SELECT 1 FROM {table} WHERE tenant_id=? AND id=?",
                        (TENANT_ID, int(ref))).fetchone() is None:
                    blockers.append(
                        f"{category}（{item.get('source_identity_key')}）"
                        f"の参照 {table}:{ref} が存在しません")
            if category == "OPENING_BALANCE":
                _exists("fund_accounts", item.get("fund_account_id"))
            elif category == "OPENING_RECEIVABLE":
                _exists("leases", item.get("lease_id"))
                _exists("charge_types", item.get("charge_type_id"))
                _exists("management_contracts",
                        item.get("management_contract_id"))
            elif category in ("OPENING_OBLIGATION",
                              "OPENING_REMITTANCE_UNKNOWN"):
                _exists("management_contracts",
                        item.get("management_contract_id"))
                if item.get("payee_destination_id"):
                    _exists("remittance_destinations",
                            item.get("payee_destination_id"))
                elif not (item.get("payee_party_id")
                          and item.get("bank_account_number")):
                    blockers.append(
                        f"{category}（{item.get('source_identity_key')}）"
                        "の送金先登記値が不足しています")
                if category == "OPENING_REMITTANCE_UNKNOWN" and \
                        item.get("debit_evidence_status") not in (
                        None, "DEBIT_CONFIRMED", "DEBIT_NOT_CONFIRMED",
                        "UNVERIFIABLE"):
                    blockers.append("debit_evidence_status が正しくありません")
            elif category == "OPENING_PAYMENT":
                _exists("fund_accounts", item.get("fund_account_id"))
            elif category == "OPENING_DEPOSIT":
                _exists("leases", item.get("lease_id"))
                _exists("management_contracts",
                        item.get("management_contract_id"))
            elif category in ("OPENING_ADVANCE", "OPENING_FEE_ACCRUAL",
                              "OPENING_PAYABLE",
                              "OPENING_PAYABLE_DEDUCTED"):
                _exists("management_contracts",
                        item.get("management_contract_id"))
        totals = _json_of(batch["control_totals"], {}) or {}
        if int(totals.get("count") or -1) != len(rows):
            blockers.append(
                f"制御合計の件数が一致しません（登記 {len(rows)} 件 / "
                f"制御 {totals.get('count')} 件）")
        amount_sum = sum(int(r["source_amount"]) for r in rows)
        if int(totals.get("amount") or -1) != amount_sum:
            blockers.append(
                f"制御合計の金額が一致しません（登記 {amount_sum} / "
                f"制御 {totals.get('amount')}）")
        by_category = totals.get("by_category")
        if isinstance(by_category, dict):
            actual = {}
            for item in items:
                bucket = actual.setdefault(item["object_category"],
                                           {"count": 0, "amount": 0})
                bucket["count"] += 1
                bucket["amount"] += int(item["amount"])
            for cat, expect in by_category.items():
                got = actual.get(cat, {"count": 0, "amount": 0})
                if int(expect.get("count", -1)) != got["count"] or \
                        int(expect.get("amount", -1)) != got["amount"]:
                    blockers.append(
                        f"制御合計（{cat}）が一致しません")
        return blockers

    @router.post("/opening-imports/{batch_id}/validate")
    def validate_opening_import(batch_id: int, actor=Depends(finance)):
        def operation(db):
            batch = get(db, "migration_batches", batch_id, lock=True)
            if batch["status"] != "DRAFT":
                conflict(f"状態 {batch['status']} では検証できません"
                         "（DRAFT のみ）")
            blockers = validate_opening_batch(db, batch)
            if blockers:
                blocked(blockers)
            update(db, actor, "migration_batches", batch,
                   {"status": "VALIDATED", "validated_by": actor.user_id})
            audit103(db, actor, "g103.opening_imports.validate",
                     "migration_batches", batch_id)
            return {"batch_id": batch_id, "status": "VALIDATED",
                    "validated_by": actor.user_id}
        return write(operation)

    @router.post("/opening-imports/{batch_id}/confirm", status_code=201)
    def confirm_opening_import(batch_id: int, actor=Depends(executive)):
        def operation(db):
            batch = get(db, "migration_batches", batch_id, lock=True)
            if batch["status"] != "VALIDATED":
                conflict(f"状態 {batch['status']} では過账できません"
                         "（VALIDATED が必要です）")
            # M-32 dual control: the confirmer is the REAL second
            # person executing this endpoint -- never a user id filled
            # in by the registrant. Registrant != confirmer.
            if int(batch["created_by"] or 0) == actor.user_id:
                invalid("期初過账の確認は登記者本人ではできません"
                        "（制御合計の照合確認は別人・§12.2）")
            blockers = validate_opening_batch(db, batch)
            if blockers:
                blocked(blockers)
            rows = db.execute(
                """SELECT * FROM migration_batch_items WHERE tenant_id=?
                   AND batch_id=? AND item_role='ROOT' ORDER BY id""",
                (TENANT_ID, batch_id)).fetchall()
            items = [_json_of(r["source_payload"], {})
                     for r in rows]
            return execute_opening_posting(db, actor, batch, items)
        return write(operation)

    @router.post("/opening-imports/{batch_id}/corrections", status_code=201)
    def correct_opening_import(batch_id: int, payload: dict,
                               actor=Depends(finance)):
        values = body_of(payload, ("source_identity_key", "reason"),
                         required=("source_identity_key", "reason"))
        def operation(db):
            batch = get(db, "migration_batches", batch_id, lock=True)
            if batch["status"] != "POSTED":
                conflict("CORRECTION は POSTED バッチに対してのみ"
                         "登記できます")
            root = db.execute(
                """SELECT * FROM migration_batch_items WHERE tenant_id=?
                   AND batch_id=? AND root_identity_key=?""",
                (TENANT_ID, batch_id,
                 values["source_identity_key"])).fetchone()
            if root is None:
                invalid("対象の ROOT item がこのバッチにありません")
            seq = db.execute(
                """SELECT COALESCE(MAX(correction_seq),0) AS n
                   FROM migration_batch_items WHERE tenant_id=?
                     AND root_item_id=?""",
                (TENANT_ID, root["id"])).fetchone()["n"]
            correction_id = insert(db, actor, "migration_batch_items",
                                   dict(
                batch_id=batch_id,
                source_system=root["source_system"],
                source_namespace=root["source_namespace"],
                source_record_key=root["source_record_key"],
                source_identity_key=root["source_identity_key"],
                object_category=root["object_category"],
                source_payload_hash=root["source_payload_hash"],
                target_entity_type=None, target_entity_id=None,
                source_amount=0, posted_amount=None, result="PENDING",
                failure_reason=values["reason"], item_role="CORRECTION",
                root_item_id=int(root["id"]),
                correction_seq=int(seq) + 1))
            audit103(db, actor, "g103.opening_imports.correction",
                     "migration_batch_items", correction_id,
                     note=f"root:{root['id']} reason:{values['reason']}")
            return {"correction_item_id": correction_id,
                    "root_item_id": int(root["id"]),
                    "correction_seq": int(seq) + 1,
                    "note": "POSTED item 本体は不変です。更正はこの "
                            "CORRECTION 行でのみ表現します（§12.2）"}
        return write(operation)

    def execute_opening_posting(db, actor, batch, items):
        batch_id = int(batch["id"])
        batch_code = batch["batch_code"]
        posted, duplicates, blocked_items, unresolved = [], [], [], []

        def opening_destination(item):
            """Resolve the opening-registered payee (section 12.2):
            an existing destination id, or the opening-registered
            bank values carried by the item itself. Returns
            (destination row, frozen snapshot dict)."""
            if item.get("payee_destination_id"):
                dest = get(db, "remittance_destinations",
                           int(item["payee_destination_id"]))
            elif item.get("payee_party_id") and \
                    item.get("bank_account_number"):
                version = db.execute(
                    """SELECT COALESCE(MAX(destination_version),0) AS n
                       FROM remittance_destinations
                       WHERE tenant_id=? AND payee_party_id=?""",
                    (TENANT_ID, int(item["payee_party_id"]))
                    ).fetchone()["n"]
                dest_id = insert(db, actor, "remittance_destinations",
                                 dict(
                    payee_party_id=int(item["payee_party_id"]),
                    destination_version=int(version) + 1,
                    bank_code=item.get("bank_code"),
                    branch_code=item.get("branch_code"),
                    bank_account_type=item.get("bank_account_type")
                    or "ORDINARY",
                    bank_account_number=item["bank_account_number"],
                    bank_account_holder=item.get("bank_account_holder"),
                    status="ACTIVE",
                    effective_from=_check_month(
                        item["settlement_month"], "settlement_month")
                    if item.get("settlement_month") else _today_jst(),
                    confirmed_by=actor.user_id))
                dest = get(db, "remittance_destinations", dest_id)
            else:
                invalid("期初送金先の登記値（payee_destination_id、"
                        "または payee_party_id＋bank_account_number）"
                        "が不足しています")
            snapshot = {
                "payee_party_id": int(dest["payee_party_id"]),
                "destination_version": int(dest["destination_version"]),
                "bank_code": dest["bank_code"],
                "branch_code": dest["branch_code"],
                "bank_account_type": dest["bank_account_type"],
                "bank_account_number": dest["bank_account_number"],
                "bank_account_holder": dest["bank_account_holder"],
                "bank_name_kana": dest.get("bank_name_kana"),
                "branch_name_kana": dest.get("branch_name_kana"),
                "fund_account_id": item.get("fund_account_id"),
                "source": "OPENING_IMPORT"}
            return dest, snapshot

        def opening_settlement(item, key, note):
            """The OPENING settlement shell shared by the settled-
            not-remitted and in-flight-unknown opening rows."""
            month = _check_month(item["settlement_month"],
                                 "settlement_month")
            return insert(db, actor, "owner_settlements", dict(
                settlement_code=f"STL-OPEN-"
                                f"{_uuid_b4.uuid4().hex[:8]}",
                management_contract_id=int(
                    item["management_contract_id"]),
                settlement_month=month, cutoff_date=_today_jst(),
                opening_available_balance=0, collected_income=0,
                management_fee=0, approved_expenses=0,
                adjustment_amount=0,
                payable_amount=int(item["amount"]),
                closing_available_balance=0,
                outstanding_expense_balance=0,
                calculation_snapshot=json.dumps(
                    {"source": "OPENING_IMPORT",
                     "settlement_kind": "OPENING",
                     "migration_note": note,
                     "source_batch_code": batch_code,
                     "source_batch_id": batch_id,
                     "source_identity_key": key},
                    ensure_ascii=False),
                status="FINALIZED", settlement_kind="OPENING",
                migration_batch_id=batch_id))
        for item in items:
            key = item.get("source_identity_key")
            category = item.get("object_category")
            amount = item.get("amount")
            if not key or not category or not _is_int(amount):
                invalid("source_identity_key / object_category / "
                        "amount が不足しています（事前検証済みのはず"
                        "の項目が過账時に不正です）")
            existing = db.execute(
                """SELECT * FROM migration_batch_items WHERE tenant_id=?
                   AND root_identity_key=?""",
                (TENANT_ID, key)).fetchone()
            if existing is not None and \
                    int(existing["batch_id"]) != batch_id:
                duplicates.append({"source_identity_key": key,
                                   "existing_item_id": int(existing["id"]),
                                   "note": "同一キーは既存を返し二重計上"
                                           "しません"})
                continue
            target_type, target_id = None, None
            extra, pending_reservation = {}, None
            try:
                if category == "OPENING_BALANCE":
                    account = get(db, "fund_accounts",
                                  int(item["fund_account_id"]), lock=True)
                    target_id = ledger103(
                        db, actor, account_id=int(account["id"]),
                        contract_id=item.get("management_contract_id"),
                        category="OWNER_RENT"
                        if account["account_type"] == "OWNER_FUNDS"
                        else "COMPANY_FUNDS",
                        entry_type="OPENING_BALANCE", direction="IN",
                        amount=amount, posting=_today_jst(),
                        source_type="OPENING_BALANCE",
                        source_id=0, group=f"opening:{key}",
                        accounting_month=_month_of(_today_jst()))
                    target_type = "fund_ledger_entries"
                elif category == "OPENING_RECEIVABLE":
                    lease = get(db, "leases", int(item["lease_id"]))
                    charge_type = get(db, "charge_types",
                                      int(item["charge_type_id"]))
                    month = _check_month(item["service_month"],
                                         "service_month")
                    target_id = insert(db, actor, "rent_charges", dict(
                        charge_code=f"CH-OPEN-{_uuid_b4.uuid4().hex[:10]}",
                        lease_id=int(lease["id"]),
                        management_contract_id=int(
                            item["management_contract_id"]),
                        charge_type_id=int(charge_type["id"]),
                        service_month=month, service_from=month,
                        service_to=_month_end(month),
                        due_date=_month_end(month), amount=amount,
                        tax_category=charge_type["tax_category"],
                        tax_amount=0,
                        beneficiary_snapshot=json.dumps(
                            {"source": "OPENING"}),
                        source_type="OPENING_RECEIVABLE",
                        source_reference=f"opening:{key}",
                        status="UNPAID"))
                    target_type = "rent_charges"
                elif category == "OPENING_OBLIGATION":
                    # Section 12.2 matrix row "settled, not yet
                    # remitted" (B5): OPENING settlement FINALIZED
                    # with the migration note + source batch/item
                    # reference in its snapshot, plus an OPEN
                    # remittance obligation for the payable. NO
                    # cash entry is booked -- the cash side lives
                    # only in OPENING_BALANCE.
                    dest, snap = opening_destination(item)
                    settlement_id = opening_settlement(
                        item, key,
                        "期初移行：已精算未送金（§12.2）。"
                        "精算は FINALIZED として承接し、送金義務のみ"
                        "を生成します。現金は再着地しません")
                    oid = insert(db, actor, "remittance_obligations",
                                 dict(
                        settlement_id=settlement_id,
                        payee_destination_id=int(dest["id"]),
                        destination_snapshot=json.dumps(
                            snap, ensure_ascii=False),
                        amount=amount, status="OPEN",
                        fund_account_id=item.get("fund_account_id"),
                        idempotency_key=f"remit-obligation:"
                                        f"{settlement_id}",
                        migration_batch_id=batch_id))
                    target_type, target_id = ("owner_settlements",
                                              settlement_id)
                    extra = {"obligation_id": oid,
                             "obligation_status": "OPEN",
                             "settlement_kind": "OPENING"}
                elif category == "OPENING_REMITTANCE_UNKNOWN":
                    # Section 12.2 matrix row "in-flight, not yet
                    # confirmed": obligation UNKNOWN + frozen, with
                    # the debit evidence status classified from the
                    # opening record (never uniformly UNKNOWN).
                    evidence_status = item.get(
                        "debit_evidence_status") or "UNVERIFIABLE"
                    if evidence_status not in (
                            "DEBIT_CONFIRMED", "DEBIT_NOT_CONFIRMED",
                            "UNVERIFIABLE"):
                        invalid("debit_evidence_status が正しく"
                                "ありません")
                    dest, snap = opening_destination(item)
                    settlement_id = opening_settlement(
                        item, key,
                        "期初移行：送金処理中未確認款（§12.2）。"
                        "義務は UNKNOWN として凍結します")
                    oid = insert(db, actor, "remittance_obligations",
                                 dict(
                        settlement_id=settlement_id,
                        payee_destination_id=int(dest["id"]),
                        destination_snapshot=json.dumps(
                            snap, ensure_ascii=False),
                        amount=amount, status="UNKNOWN",
                        debit_evidence_status=evidence_status,
                        fund_account_id=item.get("fund_account_id"),
                        idempotency_key=f"remit-obligation:"
                                        f"{settlement_id}",
                        frozen_at=datetime.utcnow(),
                        migration_batch_id=batch_id))
                    if item.get("attempt_amount") or \
                            item.get("bank_debit_date"):
                        insert(db, actor, "remittance_attempts", dict(
                            obligation_id=oid, attempt_seq=1,
                            attempt_amount=int(
                                item.get("attempt_amount") or amount),
                            bank_debit_date=_check_date(
                                item["bank_debit_date"],
                                "bank_debit_date")
                            if item.get("bank_debit_date") else None,
                            accounting_month=_month_of(_today_jst())))
                    target_type, target_id = ("owner_settlements",
                                              settlement_id)
                    extra = {"obligation_id": oid,
                             "obligation_status": "UNKNOWN",
                             "debit_evidence_status": evidence_status}
                elif category == "OPENING_PAYMENT":
                    # Unallocated opening receipts: the payment
                    # fact only; cash is NOT re-booked (it is part
                    # of the opening balance breakdown).
                    account = get(db, "fund_accounts",
                                  int(item["fund_account_id"]),
                                  lock=True)
                    target_id = insert(db, actor, "payments", dict(
                        payment_code=f"BP-OPEN-"
                                     f"{_uuid_b4.uuid4().hex[:8]}",
                        received_date=_check_date(
                            item["received_date"], "received_date")
                        if item.get("received_date") else _today_jst(),
                        amount=amount,
                        payer_name=item.get("payer_name") or "",
                        payer_party_id=item.get("payer_party_id"),
                        payment_source="BANK_TRANSFER",
                        fund_account_id=int(account["id"]),
                        management_contract_id=item.get(
                            "management_contract_id"),
                        external_reference=item.get(
                            "external_reference"),
                        idempotency_key=f"opening:{key}",
                        status="UNALLOCATED", source_type="OPENING",
                        notes=json.dumps(
                            {"source": "OPENING_IMPORT",
                             "source_identity_key": key},
                            ensure_ascii=False),
                        migration_batch_id=batch_id))
                    target_type = "payments"
                elif category == "OPENING_DEPOSIT":
                    # Deposits held: the deposit fact only (the
                    # cash attribution is inside OPENING_BALANCE).
                    target_id = insert(db, actor, "deposits", dict(
                        lease_id=int(item["lease_id"]),
                        management_contract_id=int(
                            item["management_contract_id"]),
                        custodian_type=item.get("custodian_type")
                        or "COMPANY",
                        agreed_amount=amount, received_amount=amount,
                        refunded_amount=0, transferred_amount=0,
                        status="HELD"))
                    target_type = "deposits"
                elif category == "OPENING_ADVANCE":
                    # Unrecovered advances: dual amounts kept
                    # independent (historical paid vs opening
                    # receivable); NO new ledger entry.
                    hist = int(item.get("historical_paid_amount")
                               or amount)
                    recv = int(item.get(
                        "opening_receivable_amount") or amount)
                    contract = get(db, "management_contracts",
                                   int(item["management_contract_id"]))
                    exp_item = insert(db, actor, "expense_items", dict(
                        source_type="MANUAL",
                        source_reference=f"opening:{key}",
                        management_contract_id=int(contract["id"]),
                        description=item.get("description")
                        or "期初未回收立替",
                        amount=hist, tax_amount=0,
                        incurred_month=_month_of(_today_jst()),
                        incurred_date=_today_jst(),
                        confirmed_at=datetime.utcnow(),
                        confirmed_by=actor.user_id, status="CONFIRMED",
                        migration_batch_id=batch_id))
                    liab = insert(db, actor, "expense_liabilities",
                                  dict(
                        expense_item_id=exp_item,
                        cost_bearer_type="OWNER", amount=hist,
                        tax_amount=0))
                    target_id = insert(db, actor, "expense_payments",
                                       dict(
                        expense_item_id=exp_item, liability_id=liab,
                        paid_date=_today_jst(), paid_amount=hist,
                        payer_fund_source=item.get(
                            "payer_fund_source") or "COMPANY_FUNDS",
                        fund_account_id=item.get("fund_account_id"),
                        payee_party_id=int(
                            item.get("payee_party_id")
                            or contract["payee_party_id"]),
                        entry_kind="OPENING_TAKEN_OVER",
                        historical_paid_amount=hist,
                        opening_receivable_amount=recv,
                        idempotency_key=f"opening:{key}",
                        accounting_month=_month_of(_today_jst()),
                        migration_batch_id=batch_id))
                    target_type = "expense_payments"
                    extra = {"historical_paid_amount": hist,
                             "opening_receivable_amount": recv,
                             "liability_id": liab}
                elif category == "OPENING_FEE_ACCRUAL":
                    # Carried-over undeducted management fee: an
                    # OPENING accrual root sharing the normal root
                    # identity (contract, period, fee_item).
                    contract = get(db, "management_contracts",
                                   int(item["management_contract_id"]))
                    period = _check_month(item["period_month"],
                                          "period_month")
                    fee_item_name = item.get("fee_item") \
                        or "MANAGEMENT_FEE"
                    plan_id = item.get("fee_plan_id")
                    terms_version = item.get(
                        "contract_terms_version") or 1
                    if not plan_id:
                        tv = db.execute(
                            """SELECT terms_version, terms_snapshot
                               FROM contract_terms_versions
                               WHERE tenant_id=? AND contract_id=?
                               ORDER BY terms_version DESC LIMIT 1""",
                            (TENANT_ID, contract["id"])).fetchone()
                        if tv is not None:
                            terms_version = int(tv["terms_version"])
                            plan_id = (_json_of(
                                tv["terms_snapshot"], {}) or {}).get(
                                    "fee_plan_id")
                    if not plan_id:
                        invalid("期初管理費には fee_plan_id が必要です")
                    target_id = insert(
                        db, actor, "management_fee_accruals", dict(
                        management_contract_id=int(contract["id"]),
                        period_month=period,
                        posted_month=_month_of(_today_jst()),
                        fee_item=fee_item_name,
                        accrual_kind="ORIGINAL",
                        basis_type=item.get("basis_type")
                        or "CONTRACT_RENT",
                        basis_amount=amount,
                        basis_detail=json.dumps(
                            {"source": "OPENING_IMPORT",
                             "source_identity_key": key,
                             "source_settlement_ref": item.get(
                                 "source_settlement_ref")},
                            ensure_ascii=False),
                        contract_terms_version=int(terms_version),
                        fee_plan_id=int(plan_id),
                        fee_plan_version=int(
                            item.get("fee_plan_version") or 1),
                        rate_snapshot=item.get("rate") or "0",
                        tax_rate_snapshot=item.get("tax_rate") or "0",
                        tax_inclusive_snapshot=1,
                        included_charge_types_snapshot=json.dumps(
                            ["RENT"]),
                        rounding_snapshot="FLOOR",
                        minimum_fee_snapshot=0, accrued_amount=amount,
                        tax_amount=int(item.get("tax_amount") or 0),
                        idempotency_key=f"opening:{contract['id']}:"
                                        f"{period}:{fee_item_name}",
                        status="ACCRUED",
                        migration_batch_id=batch_id))
                    target_type = "management_fee_accruals"
                elif category in ("OPENING_PAYABLE",
                                  "OPENING_PAYABLE_DEDUCTED"):
                    # Confirmed unpaid repairs: items+liabilities;
                    # the deducted variant also carries its
                    # reservation (migration_item_id linked below).
                    exp_item = insert(db, actor, "expense_items", dict(
                        source_type="MANUAL",
                        source_reference=f"opening:{key}",
                        management_contract_id=int(
                            item["management_contract_id"]),
                        description=item.get("description")
                        or "期初已確認未付修繕費",
                        amount=amount, tax_amount=int(
                            item.get("tax_amount") or 0),
                        incurred_month=_month_of(_today_jst()),
                        incurred_date=_today_jst(),
                        confirmed_at=datetime.utcnow(),
                        confirmed_by=actor.user_id, status="CONFIRMED",
                        migration_batch_id=batch_id))
                    liab = insert(db, actor, "expense_liabilities",
                                  dict(
                        expense_item_id=exp_item,
                        cost_bearer_type="OWNER", amount=amount,
                        tax_amount=int(item.get("tax_amount") or 0)))
                    target_type, target_id = "expense_items", exp_item
                    extra = {"liability_id": liab}
                    if category == "OPENING_PAYABLE_DEDUCTED":
                        pending_reservation = liab
                elif category == "UNRESOLVED":
                    # Unfinished adjustments / anomalies: the
                    # landing IS the item row itself (never
                    # silently dropped, never fictionalised).
                    _reg = db.execute(
                        """SELECT * FROM migration_batch_items
                           WHERE tenant_id=? AND batch_id=?
                             AND root_identity_key=?""",
                        (TENANT_ID, batch_id, key)).fetchone()
                    uid = int(_reg["id"])
                    update(db, actor, "migration_batch_items", _reg,
                           {"failure_reason": item.get("reason")
                            or "未完調整・異常事項（§12.2）",
                            "follow_up_due": _check_date(
                                item["follow_up_due"], "follow_up_due")
                            if item.get("follow_up_due") else None})
                    unresolved.append(
                        {"source_identity_key": key, "item_id": uid,
                         "amount": amount})
                    continue
                else:
                    invalid(f"未対応の object_category: {category}")
            except HTTPException:
                # M-32: NO per-row capture-and-continue. Any
                # blocker aborts the WHOLE posting; the enclosing
                # transaction rolls back and nothing is booked.
                raise
            _reg = db.execute(
                """SELECT * FROM migration_batch_items
                   WHERE tenant_id=? AND batch_id=?
                     AND root_identity_key=?""",
                (TENANT_ID, batch_id, key)).fetchone()
            item_id = int(_reg["id"])
            update(db, actor, "migration_batch_items", _reg,
                   {"target_entity_type": target_type,
                    "target_entity_id": target_id,
                    "posted_amount": amount, "result": "POSTED"})
            if pending_reservation is not None:
                # Deducted-unpaid row: the reservation points back
                # at THIS migration item (section 12.2).
                insert(db, actor, "expense_reservations", dict(
                    liability_id=int(pending_reservation),
                    settlement_id=None, settlement_line_id=None,
                    migration_item_id=item_id,
                    reserved_amount=amount, status="ACTIVE"))
            posted.append({"source_identity_key": key,
                           "item_id": item_id,
                           "object_category": category,
                           "target": f"{target_type}:{target_id}",
                           "amount": amount,
                           "is_opening_fact": True, **extra})
        audit103(db, actor, "g103.opening_imports.create",
                 "migration_batches", batch_id,
                 note=f"posted:{len(posted)} dup:{len(duplicates)} "
                      f"blocked:{len(blocked_items)} "
                      f"unresolved:{len(unresolved)}")
        # Gate G1-B reconciliation split (B5): cash is ONLY the
        # OPENING_BALANCE rows; obligations and receivables are
        # reconciled by count + amount and never summed into cash.
        by_category = {}
        for entry in posted:
            bucket = by_category.setdefault(
                entry["object_category"], {"count": 0, "amount": 0})
            bucket["count"] += 1
            bucket["amount"] += entry["amount"]
        obligation_entries = [e for e in posted
                              if e.get("obligation_id")]
        _batch_row = get(db, "migration_batches", batch_id, lock=True)
        update(db, actor, "migration_batches", _batch_row,
               {"status": "POSTED", "posted_by": actor.user_id,
                "reconciled_by": actor.user_id})
        return {"batch_id": batch_id, "posted": posted,
                "duplicates": duplicates, "blocked": blocked_items,
                "unresolved": unresolved,
                "totals": {
                    "posted_count": len(posted),
                    "posted_amount": sum(p["amount"] for p in posted),
                    "duplicate_count": len(duplicates),
                    "blocked_count": len(blocked_items),
                    "unresolved_count": len(unresolved),
                    "by_category": by_category,
                    "cash_amount": by_category.get(
                        "OPENING_BALANCE", {}).get("amount", 0),
                    "obligation_count": len(obligation_entries),
                    "obligation_amount": sum(
                        e["amount"] for e in obligation_entries)},
                "note": "期初残高（現金）は OPENING_BALANCE 事実にのみ"
                        "着地します。義務類は件数・金額のみ照合し、"
                        "現金と合算しません（Gate G1-B）"}


    # ---- F: limited identity correction ---------------------------------
    @router.post("/fund-accounts/{row_id}/identity-correction")
    def identity_correction(row_id: int, payload: dict,
                            actor=Depends(executive)):
        values = body_of(payload, ("fields", "reason", "evidence_ref",
                                   "approval_ref"),
                         required=("fields", "reason", "evidence_ref",
                                   "approval_ref"))
        allowed = {"bank_account_holder", "remitter_code",
                   "bank_name_kana", "branch_name_kana",
                   "remitter_name_kana"}
        fields = values["fields"]
        if not isinstance(fields, dict) or not fields or \
                set(fields) - allowed:
            invalid("更正項目は限定項目（名義・依頼人コード・カナ名）のみ"
                    "です。口座番号・銀行コード等の身份項目は更正できません")
        def operation(db):
            row = get(db, "fund_accounts", row_id, lock=True)
            before = {k: row.get(k) for k in fields}
            update(db, actor, "fund_accounts", row, dict(fields))
            audit103(db, actor, "g103.fund_accounts.identity_correction",
                     "fund_accounts", row_id,
                     approval_ref=values["approval_ref"],
                     ref=values["evidence_ref"],
                     note=f"限定更正 fields:{sorted(fields)} "
                          f"before:{json.dumps(before, ensure_ascii=False, default=str)} "
                          f"reason:{values['reason']}")
            return {"fund_account_id": row_id, "corrected": sorted(fields),
                    "evidence_ref": values["evidence_ref"]}
        return write(operation)


    # ------------------------------------------------------------------
    # FIX-K WS-4 correction path + WS-5 snapshot recomposition
    # (WS-B-type authorised + audited maintenance operations)
    # ------------------------------------------------------------------
    @router.post("/maintenance/bind-expense-refund-ledger-entries")
    def bind_expense_refund_ledger_entries(payload: dict = None,
                                           actor=Depends(finance)):
        """FIX-K WS-4 correction path (contract 7.4 + addendum B,
        ruling K-8): for already-posted refund payments that still
        have no bound fund ledger entry (identified by the 7.3
        predicate -- payer_fund_source='COMPANY_FUNDS',
        entry_kind='ACTUAL', fund_ledger_entry_id IS NULL;
        DIRECT_PARTY is structurally excluded by the fund-source
        condition), book
        the correction entry through the regular path
        (source_type='EXPENSE_REFUND', source_id = the payment id, IN,
        the original expense's fund category) and bind it in the same
        transaction. Attribution is the original refund's
        accounting_month; when that month is locked (PREPARED/CLOSED)
        it is carried forward with the product's own _next_open_month
        semantics and the carry is recorded in the audit / reason.
        posting_date is the correction's execution date. The entry
        carries the banktxn:{id} carrier (ruling K-6) whenever the
        refund's bank_evidence_ref names one, so the bank fact cannot
        be booked again via isolate/convert. No direct DB writes;
        re-running is a no-op."""

        def operation(db):
            targets = db.execute(
                """SELECT * FROM expense_payments WHERE tenant_id=?
                     AND payer_fund_source='COMPANY_FUNDS'
                     AND entry_kind='ACTUAL'
                     AND fund_ledger_entry_id IS NULL
                   ORDER BY id""",
                (TENANT_ID,)).fetchall()
            corrected, carried = [], []
            skipped = {}

            def skip(payment_id, reason):
                skipped.setdefault(reason, []).append(payment_id)

            for payment in targets:
                payment = dict(payment)
                if not payment.get("fund_account_id"):
                    skip(payment["id"], "NO_FUND_ACCOUNT")
                    continue
                item = db.execute(
                    """SELECT * FROM expense_items WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, payment["expense_item_id"])).fetchone()
                account = db.execute(
                    """SELECT * FROM fund_accounts WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, payment["fund_account_id"])).fetchone()
                if item is None or account is None:
                    skip(payment["id"], "CONTEXT_MISSING")
                    continue
                base_month = payment["accounting_month"]
                if isinstance(base_month, str):
                    base_month = date.fromisoformat(base_month[:10])
                base_month = base_month.replace(day=1)
                target_month = base_month
                reason_parts = []
                ref = payment.get("bank_evidence_ref") or ""
                if isinstance(ref, str) and ref.startswith("banktxn:"):
                    reason_parts.append(ref)
                if _month_status(db, base_month) in ("PREPARED", "CLOSED"):
                    target_month = _next_open_month(db, base_month)
                    carried.append(payment["id"])
                    reason_parts.append(
                        f"carried_from:{base_month.strftime('%Y-%m')} "
                        f"(locked) to:{target_month.strftime('%Y-%m')}")
                reason_parts.append(
                    f"fixk-ws4-correction:payment:{payment['id']}")
                lock_periods(db, [target_month])
                entry_id = ledger103(
                    db, actor, account_id=int(account["id"]),
                    contract_id=int(item["management_contract_id"]),
                    category="COMPANY_FUNDS" if account["account_type"] == "COMPANY_FUNDS" else "OWNER_OTHER",
                    entry_type="EXPENSE_REFUND", direction="IN",
                    amount=int(payment["paid_amount"]),
                    posting=_today_jst(),
                    source_type="EXPENSE_REFUND",
                    source_id=int(payment["id"]),
                    group=f"refund-correction:{payment['id']}",
                    reason=" ".join(reason_parts),
                    accounting_month=target_month)
                db.execute(
                    """UPDATE expense_payments SET fund_ledger_entry_id=?
                       WHERE tenant_id=? AND id=?""",
                    (entry_id, TENANT_ID, payment["id"]))
                corrected.append(payment["id"])
            result = {
                "examined": len(targets),
                "corrected": len(corrected),
                "skipped": sum(len(ids) for ids in skipped.values()),
                "skip_reasons": {r: len(ids) for r, ids in skipped.items()},
                "skipped_payment_ids": skipped,
                "corrected_payment_ids": corrected,
                "carried_payment_ids": carried,
            }
            audit103(db, actor, "g103.maintenance.expense_refund_bindings",
                     "expense_payments", None,
                     note=f"examined={result['examined']} "
                          f"corrected={result['corrected']} "
                          f"skipped={result['skipped']} "
                          f"skip_reasons={result['skip_reasons']} "
                          f"carried={carried}")
            return result

        return write(operation)

    @router.post("/maintenance/recompose-obligation-destination-kana")
    def recompose_obligation_destination_kana(payload: dict = None,
                                              actor=Depends(finance)):
        """FIX-K WS-5 A.2 (F-R5-06 layer 2, ruling K-10 form beta):
        recompose ONLY the two kana fields of an obligation's frozen
        destination_snapshot from the payee's current ACTIVE
        destination version (the version obligation generation would
        select today). Targets: obligations whose snapshot lacks a
        kana key or holds NULL for it, while the current ACTIVE
        version holds a non-NULL value. Identity guard: the snapshot's
        bank_code / branch_code / bank_account_type /
        bank_account_number / bank_account_holder must ALL equal the
        current ACTIVE version -- a mismatch is a destination change,
        not a kana completion, and is skipped. Only UNEXECUTED
        obligations are eligible (no generated file, no recorded
        payment result). The audit records kana presence before/after;
        every other snapshot element is unchanged; re-running is a
        no-op. No direct DB writes."""

        def operation(db):
            obligations = db.execute(
                "SELECT * FROM remittance_obligations WHERE tenant_id=? "
                "ORDER BY id",
                (TENANT_ID,)).fetchall()
            recomposed = []
            skipped = {}

            def skip(obligation_id, reason):
                skipped.setdefault(reason, []).append(obligation_id)

            for raw in obligations:
                obligation = dict(raw)
                oid = obligation["id"]
                snapshot = _json_of(obligation["destination_snapshot"],
                                    {}) or {}
                if snapshot.get("bank_name_kana") and \
                        snapshot.get("branch_name_kana"):
                    continue
                executed = db.execute(
                    """SELECT a.id FROM remittance_attempts a
                       LEFT JOIN remittance_batches b
                         ON b.tenant_id=a.tenant_id AND b.id=a.batch_id
                       WHERE a.tenant_id=? AND a.obligation_id=?
                         AND (a.result IS NOT NULL OR b.file_id IS NOT NULL)
                       LIMIT 1""",
                    (TENANT_ID, oid)).fetchone()
                if executed is not None:
                    skip(oid, "ALREADY_EXECUTED")
                    continue
                payee_id = snapshot.get("payee_party_id")
                dest = None
                if payee_id is not None:
                    dest = db.execute(
                        """SELECT * FROM remittance_destinations
                           WHERE tenant_id=? AND payee_party_id=?
                             AND status='ACTIVE'
                             AND effective_from<=?
                           ORDER BY effective_from DESC,
                             destination_version DESC LIMIT 1""",
                        (TENANT_ID, int(payee_id), date.today())).fetchone()
                if dest is None:
                    skip(oid, "NO_ACTIVE_DESTINATION")
                    continue
                if not dest["bank_name_kana"] or not dest["branch_name_kana"]:
                    skip(oid, "KANA_STILL_MISSING")
                    continue
                guard_keys = ("bank_code", "branch_code",
                              "bank_account_type", "bank_account_number",
                              "bank_account_holder")
                if any(str(snapshot.get(k) or "") != str(dest[k] or "")
                       for k in guard_keys):
                    skip(oid, "DESTINATION_IDENTITY_MISMATCH")
                    continue
                before = {"bank_name_kana": snapshot.get("bank_name_kana"),
                          "branch_name_kana":
                              snapshot.get("branch_name_kana")}
                fresh = dict(snapshot)
                fresh["bank_name_kana"] = dest["bank_name_kana"]
                fresh["branch_name_kana"] = dest["branch_name_kana"]
                update(db, actor, "remittance_obligations", obligation,
                       {"destination_snapshot": json.dumps(
                           fresh, ensure_ascii=False)})
                audit103(db, actor,
                         "g103.maintenance.obligation_destination_kana_recomposed",
                         "remittance_obligations", oid,
                         note=f"before:{json.dumps(before, ensure_ascii=False)} "
                              f"after:bank_name_kana={dest['bank_name_kana']} "
                              f"branch_name_kana={dest['branch_name_kana']} "
                              f"destination_version={dest['destination_version']}")
                recomposed.append(oid)
            result = {
                "examined": len(obligations),
                "recomposed": len(recomposed),
                "skipped": sum(len(ids) for ids in skipped.values()),
                "skip_reasons": {r: len(ids) for r, ids in skipped.items()},
                "skipped_obligation_ids": skipped,
                "recomposed_obligation_ids": recomposed,
            }
            audit103(db, actor,
                     "g103.maintenance.obligation_destination_kana_batch",
                     "remittance_obligations", None,
                     note=f"examined={result['examined']} "
                          f"recomposed={result['recomposed']} "
                          f"skipped={result['skipped']} "
                          f"skip_reasons={result['skip_reasons']}")
            return result

        return write(operation)

    # ------------------------------------------------------------------
    # FIX-L WS-C: fee-deduction completion for FINALIZED REGULAR
    # settlements (contract FIXL-CONTRACT-20261218 section 5, form
    # alpha; verdict L-3/L-4/L-5). Authorised + audited maintenance
    # operation. For each settlement matching the predicate
    # (settlement_kind=REGULAR, status=FINALIZED, no MANAGEMENT_FEE
    # line) whose month now has fee accruals, the fee is re-derived
    # ONLY through the regular computation path
    # (compute_settlement103 with the settlement snapshot fee_choices
    # semantics), the MANAGEMENT_FEE lines are appended, deduction
    # rows are created directly as EFFECTIVE under the same fee-family
    # B-cap guard finalize applies, totals are recomputed, and a
    # linked OPEN + unexecuted remittance obligation is corrected to
    # the new payable in the same transaction. Locked periods
    # (PREPARED/CLOSED) fail closed (skip + reason). Settlements that
    # already carry any deduction row are out of scope (idempotent:
    # a re-run is a no-op with zero targets). A guard breach refuses
    # the whole operation (no partial application). The original
    # calculation_snapshot is never overwritten: the correction is
    # recorded as an addendum key plus audit rows. No direct DB
    # writes; API only.
    # ------------------------------------------------------------------
    @router.post("/maintenance/complete-fee-deductions")
    def complete_fee_deductions(payload: dict = None,
                                actor=Depends(finance)):
        def operation(db):
            targets = db.execute(
                """SELECT * FROM owner_settlements s WHERE s.tenant_id=?
                     AND s.settlement_kind='REGULAR'
                     AND s.status='FINALIZED'
                     AND NOT EXISTS (SELECT 1 FROM settlement_lines l
                       WHERE l.tenant_id=s.tenant_id
                         AND l.settlement_id=s.id
                         AND l.line_type='MANAGEMENT_FEE')
                   ORDER BY s.id""", (TENANT_ID,)).fetchall()
            corrected, details = [], []
            skipped = {}

            def skip(sid, reason):
                skipped.setdefault(reason, []).append(sid)

            plans = []
            for raw in targets:
                st = dict(raw)
                sid = int(st["id"])
                month_raw = st.get("accounting_month") or st["settlement_month"]
                month = _check_month(month_raw, "settlement_month") \
                    if isinstance(month_raw, str) else month_raw.replace(day=1)
                if _month_status(db, month) in ("PREPARED", "CLOSED"):
                    skip(sid, "PERIOD_LOCKED")
                    continue
                existing_ded = db.execute(
                    """SELECT id FROM management_fee_deductions
                       WHERE tenant_id=? AND settlement_id=? LIMIT 1""",
                    (TENANT_ID, sid)).fetchone()
                if existing_ded is not None:
                    skip(sid, "HAS_DEDUCTION")
                    continue
                obligation = db.execute(
                    """SELECT * FROM remittance_obligations
                       WHERE tenant_id=? AND settlement_id=?
                       ORDER BY id LIMIT 1""",
                    (TENANT_ID, sid)).fetchone()
                obligation = dict(obligation) if obligation else None
                if obligation is not None:
                    if obligation["status"] != "OPEN":
                        skip(sid, "OBLIGATION_NOT_OPEN")
                        continue
                    attempt = db.execute(
                        """SELECT id FROM remittance_attempts
                           WHERE tenant_id=? AND obligation_id=? LIMIT 1""",
                        (TENANT_ID, int(obligation["id"]))).fetchone()
                    if attempt is not None:
                        skip(sid, "OBLIGATION_EXECUTED_OR_BATCHED")
                        continue
                snapshot = _json_of(st["calculation_snapshot"], {}) or {}
                settle_month = st["settlement_month"]
                if isinstance(settle_month, str):
                    settle_month = _check_month(settle_month,
                                                "settlement_month")
                computed = compute_settlement103(
                    db, int(st["management_contract_id"]), settle_month,
                    adjustment_inputs=snapshot.get("adjustment_inputs") or (),
                    expense_choices=snapshot.get("expense_choices") or None,
                    fee_choices=snapshot.get("fee_choices") or None,
                    exclude_settlement_id=sid)
                fee_lines = [l for l in computed["lines"]
                             if l["line_type"] == "MANAGEMENT_FEE"]
                if not fee_lines:
                    skip(sid, "NO_FEE_ACCRUAL")
                    continue
                for line in fee_lines:
                    root = get(db, "management_fee_accruals",
                               int(line["source_id"]))
                    family = fee_family(db, root)
                    if int(line["amount"]) > family["B"]:
                        invalid("控除累計が債権族 B を超えています"
                                "（FIX-L WS-C guard・全体を拒否します）")
                plans.append((st, computed, fee_lines, obligation))
            for st, computed, fee_lines, obligation in plans:
                sid = int(st["id"])
                before = {"management_fee": int(st["management_fee"]),
                          "payable_amount": int(st["payable_amount"])}
                snapshot = _json_of(st["calculation_snapshot"], {}) or {}
                new_totals = computed["totals"]
                root_ids = []
                for line in fee_lines:
                    line_id = insert(db, actor, "settlement_lines", dict(
                        settlement_id=sid, line_type=line["line_type"],
                        unit_id=None, source_type=line["source_type"],
                        source_id=line["source_id"],
                        description=line["description"],
                        amount=line["amount"], tax_amount=line["tax_amount"],
                        source_month=line["source_month"],
                        rule_snapshot=json.dumps(line["rule_snapshot"],
                                                 ensure_ascii=False)
                        if line["rule_snapshot"] is not None else None,
                        adjustment_of_id=None))
                    insert(db, actor, "management_fee_deductions", dict(
                        root_accrual_id=line["source_id"],
                        settlement_id=sid, settlement_line_id=line_id,
                        amount=line["amount"], reversal_of_id=None,
                        idempotency_key=f"ded:{sid}:{line['source_id']}",
                        effective_status="EFFECTIVE"))
                    root_ids.append(int(line["source_id"]))
                # Totals derivation: the fee lines come from the
                # regular computation path above; the payable is the
                # original snapshot raw_payable reduced by the newly
                # derived fee total, capped by the original available
                # (components.available_end). Recomputing the pool via
                # contract_available103 at correction time would count
                # THIS settlement's own finalized payable and its own
                # obligation hold against itself (double subtraction),
                # so the frozen snapshot components are the correct
                # basis -- the only missing fact at generation time
                # was the fee accrual itself.
                fee_total_new = sum(int(l["amount"]) for l in fee_lines)
                components = snapshot.get("components") or {}
                raw_old = components.get("raw_payable")
                if raw_old is None:
                    raw_old = (int(st["opening_available_balance"])
                               + int(st["collected_income"])
                               - int(st["management_fee"])
                               - int(st["approved_expenses"])
                               + int(st["adjustment_amount"]))
                cap_old = components.get("available_end")
                payable_new = max(int(raw_old) - fee_total_new, 0)
                if cap_old is not None:
                    payable_new = min(payable_new, max(int(cap_old), 0))
                after = {"management_fee": fee_total_new,
                         "payable_amount": payable_new}
                obligation_change = None
                if obligation is not None:
                    obligation_change = {
                        "obligation_id": int(obligation["id"]),
                        "before": int(obligation["amount"]),
                        "after": after["payable_amount"]}
                snapshot["fixl_correction_addendum"] = {
                    "kind": "FIXL_WSC_FEE_DEDUCTION_COMPLETION",
                    "at": datetime.utcnow().isoformat() + "Z",
                    "before_totals": before, "after_totals": after,
                    "fee_root_ids": root_ids,
                    "obligation_change": obligation_change}
                fresh = get(db, "owner_settlements", sid)
                update(db, actor, "owner_settlements", fresh, {
                    "management_fee": after["management_fee"],
                    "payable_amount": after["payable_amount"],
                    "closing_available_balance": payable_new,
                    "calculation_snapshot": json.dumps(
                        snapshot, ensure_ascii=False)})
                if obligation is not None:
                    fresh_ob = get(db, "remittance_obligations",
                                   int(obligation["id"]))
                    update(db, actor, "remittance_obligations", fresh_ob,
                           {"amount": after["payable_amount"]})
                audit103(db, actor,
                         "g103.maintenance.fee_deduction_completed",
                         "owner_settlements", sid,
                         note=f"before_fee={before['management_fee']} "
                              f"after_fee={after['management_fee']} "
                              f"before_payable={before['payable_amount']} "
                              f"after_payable={after['payable_amount']} "
                              f"fee_roots={root_ids} "
                              f"obligation_change={obligation_change}")
                corrected.append(sid)
                details.append({"settlement_id": sid, "before": before,
                                "after": after, "fee_root_ids": root_ids,
                                "obligation_change": obligation_change})
            result = {
                "examined": len(targets), "corrected": len(corrected),
                "skipped": sum(len(v) for v in skipped.values()),
                "skip_reasons": {r: len(v) for r, v in skipped.items()},
                "skipped_settlement_ids": skipped,
                "corrected_settlement_ids": corrected,
                "details": details}
            audit103(db, actor,
                     "g103.maintenance.fee_deduction_completion_batch",
                     "owner_settlements", None,
                     note=f"examined={result['examined']} "
                          f"corrected={result['corrected']} "
                          f"skipped={result['skipped']} "
                          f"skip_reasons={result['skip_reasons']} "
                          f"corrected_ids={corrected}")
            return result

        return write(operation)

    # ------------------------------------------------------------------
    # Section 12.1: cutover domain state machine
    # ------------------------------------------------------------------
    CUTOVER_TRANSITIONS = {
        "NOT_STARTED": {"PREPARING", "FAILED"},
        "PREPARING": {"READY", "FAILED"},
        "READY": {"ACTIVATED", "FAILED"},
        "FAILED": {"PREPARING"},
        "ACTIVATED": set(),
    }

    @router.get("/cutover", dependencies=[Depends(account_read)])
    def list_cutover():
        with connect() as db:
            items = []
            for domain in ("management_fee", "expenses", "remittance"):
                row = db.execute(
                    "SELECT value_json FROM system_configs WHERE config_key=?",
                    (f"cutover:{domain}",)).fetchone()
                items.append({"domain": domain,
                              "state": cutover_state(db, domain),
                              "first_month": _json_of(row["value_json"]) if row else None})
            return {"items": items,
                    "generated_at": datetime.utcnow().isoformat() + "Z"}

    def cutover_settlement_source_ids(db, month):
        """Current-period charges and inputs to the settlement calculation."""
        rows = db.execute(
            """SELECT management_contract_id AS cid
                 FROM rent_charges
                WHERE tenant_id=? AND service_month=? AND status<>'CANCELLED'
               UNION
               SELECT c.management_contract_id
                 FROM payment_allocations a
                 JOIN rent_charges c ON c.tenant_id=a.tenant_id
                  AND c.id=a.charge_id
                WHERE a.tenant_id=? AND c.status<>'CANCELLED'
                  AND c.service_month<=? AND a.reversal_of_id IS NULL
                  AND a.allocation_date BETWEEN ? AND ?
               UNION
               SELECT e.management_contract_id
                 FROM expense_items e
                 JOIN expense_liabilities l ON l.tenant_id=e.tenant_id
                  AND l.expense_item_id=e.id
                WHERE e.tenant_id=? AND e.incurred_month=?
                  AND e.status='CONFIRMED' AND e.confirmed_at IS NOT NULL
               UNION
               SELECT management_contract_id
                 FROM management_fee_accruals
                WHERE tenant_id=? AND period_month=? AND accrual_kind='ORIGINAL'""",
            (TENANT_ID, month, TENANT_ID, month, month, _month_end(month),
             TENANT_ID, month, TENANT_ID, month)).fetchall()
        return {int(row["cid"]) for row in rows}

    @router.post("/cutover/{domain}/state")
    def transition_cutover(domain: str, payload: dict, actor=Depends(executive)):
        if domain not in ("management_fee", "expenses", "remittance"):
            invalid("domain が正しくありません")
        values = body_of(payload, ("state", "first_month", "reason",
                                   "management_contract_id", "period_month"),
                         required=("state",))

        def dual_check_failure(db, contract_id, check_month):
            """Section 7.4 dual-calculation check for one contract x
            month. Returns a failure description, or None on match.
            Any inability to compute is a failure (fail-closed)."""
            try:
                computed = compute_settlement103(
                    db, int(contract_id), check_month)
                legacy, legacy_error = legacy_f03_payable(
                    db, int(contract_id), check_month)
            except HTTPException as error:
                return f"二重計算照合を実行できません（{error.detail}）"
            if legacy is None:
                return legacy_error or "現行直算を取得できません"
            if computed["totals"]["payable_amount"] != legacy["payable"]:
                return (f"new={computed['totals']['payable_amount']} "
                        f"legacy={legacy['payable']}")
            return None

        def operation(db):
            current = cutover_state(db, domain)
            target = values["state"]
            if target not in CUTOVER_TRANSITIONS.get(current, set()):
                conflict(f"切替状態は {current} から {target} へ遷移できません")
            if target == "ACTIVATED" and not values.get("first_month"):
                invalid("有効化には切替首月（first_month）が必要です")
            contract_id = values.get("management_contract_id")
            if target == "ACTIVATED" and contract_id:
                # M-10 (section 12.1 compatibility matrix): the domain
                # state is the UPPER gate. A contract-scoped dual-check
                # can only earn that contract a READY marker; it must
                # never write the domain-global ACTIVATED state, and
                # the global state is returned unchanged.
                if not values.get("reason"):
                    invalid("契约単位の有効化には理由（reason）が必要です")
                check_month = _check_month(
                    values.get("period_month") or values["first_month"],
                    "period_month")
                failure = dual_check_failure(db, contract_id, check_month)
                if failure is not None:
                    blocked(["二重計算照合が未解消のため ACTIVATED に"
                             "できません（§7.4/§12）: " + failure])
                insert(db, actor, "g103_cutover_transitions", dict(
                    domain=domain,
                    scope_ref=f"contract:{contract_id}",
                    from_state=current, to_state="READY",
                    reason=values.get("reason"), actor_id=actor.user_id,
                    first_month=check_month))
                audit103(db, actor, "g103.cutover.contract_ready",
                         "system_configs", None,
                         note=f"{domain}: contract {contract_id} READY "
                              f"(global state unchanged: {current}) "
                              f"reason:{values.get('reason')}")
                return {"domain": domain, "state": current,
                        "contract_state": "READY",
                        "management_contract_id": int(contract_id),
                        "first_month": values.get("first_month"),
                        "reason": values.get("reason"),
                        "actor_id": actor.user_id}
            verified_ids = None
            bootstrap = False
            pending_ids = []
            if target == "ACTIVATED":
                # RW-12 (M-10-R1): the source-fact set is ALWAYS
                # computed independently -- it is never again gated
                # on an optional request field (the former
                # verify_sources switch let a fee/expense activation
                # that omitted period_month treat contracts holding
                # real source facts as outside the applicable set).
                # Fee/expense first-month activation may still
                # precede settlement generation, but a contract with
                # source facts and no settlement snapshot then
                # becomes PENDING VERIFICATION (persisted below)
                # instead of being silently excluded, and the
                # activation is not a true empty-set bootstrap.
                # Remittance consumes settlements, so for that
                # domain a missing snapshot remains a hard failure,
                # and any pending set recorded by the fee/expense
                # domains for the same month is merged into this
                # verification set so it cannot be skipped there
                # either.
                check_month = _check_month(
                    values.get("period_month") or values["first_month"],
                    "period_month")
                source_ids = cutover_settlement_source_ids(db, check_month)
                if domain == "remittance":
                    for _other_domain in ("management_fee", "expenses"):
                        source_ids |= cutover_pending_ids(
                            db, _other_domain, check_month)
                _stl_rows = db.execute(
                    """SELECT management_contract_id AS cid, status,
                              payable_amount, id
                       FROM owner_settlements
                       WHERE tenant_id=? AND settlement_month=?
                         AND calculation_snapshot IS NOT NULL
                         AND JSON_LENGTH(calculation_snapshot) > 0
                       ORDER BY id""",
                    (TENANT_ID, check_month)).fetchall()
                applicable = {}
                for r in _stl_rows:
                    applicable.setdefault(int(r["cid"]), []).append(r)
                ready_ids = [int(r["cid"]) for r in db.execute(
                    """SELECT DISTINCT
                         CAST(SUBSTRING(scope_ref, 10) AS UNSIGNED)
                         AS cid
                       FROM g103_cutover_transitions
                       WHERE domain=? AND to_state='READY'
                         AND scope_ref LIKE 'contract:%%'
                         AND first_month=?""",
                    (domain, check_month)).fetchall()]
                expected_ids = source_ids | applicable.keys() | set(ready_ids)
                verified_ids = []
                failures = []
                for cid in sorted(expected_ids):
                    rows_here = applicable.get(cid) or []
                    if cid in source_ids and not rows_here:
                        if domain == "remittance":
                            failures.append(
                                f"契约 {cid}: 精算計算スナップショットがありません")
                        else:
                            pending_ids.append(cid)
                        continue
                    inflight = [r for r in rows_here
                                if r["status"] != "FINALIZED"]
                    if inflight:
                        try:
                            fresh = compute_settlement103(
                                db, cid, check_month)
                        except HTTPException as error:
                            failures.append(
                                f"契约 {cid}: 二重計算照合を実行"
                                f"できません（{error.detail}）")
                            continue
                        stored = inflight[-1]
                        if int(fresh["totals"]["payable_amount"]) != \
                                int(stored["payable_amount"]):
                            failures.append(
                                f"契约 {cid}: in-flight 精算の二重計算"
                                f"が一致しません（再計算 "
                                f"{fresh['totals']['payable_amount']} "
                                f"≠ 生成時 {int(stored['payable_amount'])}"
                                "・同一凍結原事実上の双算）")
                            continue
                    if any(r["status"] == "FINALIZED" for r in rows_here) \
                            or cid in ready_ids:
                        failure = dual_check_failure(db, cid, check_month)
                        if failure is not None:
                            failures.append(f"契约 {cid}: {failure}")
                            continue
                    verified_ids.append(cid)
                if domain == "remittance":
                    unresolved = {
                        cid
                        for pending_domain in ("management_fee", "expenses",
                                               "remittance")
                        for cid in cutover_pending_ids(
                            db, pending_domain, check_month)
                    }
                    for cid in sorted(unresolved & expected_ids):
                        if cid in verified_ids:
                            verified_ids.remove(cid)
                        failures.append(
                            f"契约 {cid}: 待検証（pending）が未解除のため"
                            "精算 finalize による解除が必要です")
                _covering_rows = db.execute(
                    """SELECT id FROM management_contracts
                       WHERE tenant_id=? AND start_date<=?
                         AND (end_date IS NULL OR end_date>=?)""",
                    (TENANT_ID, _month_end(check_month),
                     check_month)).fetchall()
                excluded_with_basis = [
                    {"contract_id": int(r["id"]),
                     "basis": ("NO_SETTLEMENT_FACT_IN_MONTH: no qualifying "
                               "settlement inputs or verification evidence")}
                    for r in _covering_rows
                    if int(r["id"]) not in expected_ids]
                # Bootstrap is lawful ONLY when the applicable set
                # is truly empty -- no source facts, no snapshots,
                # no READY markers and no pending-verification
                # contracts. A first-month activation carrying a
                # pending set is a pre-activation, never a bootstrap;
                # the scope and the basis are recorded on the
                # transition audit below.
                bootstrap = not expected_ids and not pending_ids
                if failures:
                    blocked(["二重計算照合が未解消のため ACTIVATED に"
                             "できません（§7.4/§12）: "
                             + "／".join(failures)])
                if pending_ids:
                    record_cutover_pending(db, domain, check_month,
                                           pending_ids)
            insert(db, actor, "g103_cutover_transitions", dict(
                domain=domain,
                scope_ref=(f"contract:{contract_id}"
                           if contract_id else "global"),
                from_state=current, to_state=target,
                reason=values.get("reason"), actor_id=actor.user_id,
                first_month=_check_month(values["first_month"],
                                         "first_month")
                if values.get("first_month") else None))
            db.execute(
                """INSERT INTO system_configs (config_key, value_json, updated_at)
                   VALUES (?, ?, UTC_TIMESTAMP())
                   ON DUPLICATE KEY UPDATE value_json=VALUES(value_json)""",
                (f"cutover_state:{domain}", json.dumps(target)))
            if target == "ACTIVATED":
                db.execute(
                    """INSERT INTO system_configs (config_key, value_json, updated_at)
                       VALUES (?, ?, UTC_TIMESTAMP())
                       ON DUPLICATE KEY UPDATE value_json=VALUES(value_json)""",
                    (f"cutover:{domain}",
                     json.dumps(values["first_month"])))
            if target == "ACTIVATED":
                # The audit note stays bounded: the full
                # excluded_with_basis list is returned in the API
                # result and bound here by count + SHA-256 digest
                # (an unbounded list overflows the audit detail
                # column on wide scopes).
                _excl_digest = hashlib.sha256(json.dumps(
                    excluded_with_basis, ensure_ascii=False,
                    sort_keys=True, default=str).encode()).hexdigest()
                audit103(db, actor, "g103.cutover.verified_set",
                         "system_configs", None,
                         note=f"{domain}: month={check_month} "
                              f"applicable={len(expected_ids)} "
                              f"verified={verified_ids} "
                              f"pending={pending_ids} "
                              f"bootstrap={bootstrap} "
                              f"excluded_count={len(excluded_with_basis)} "
                              f"excluded_sha256={_excl_digest}")
            audit103(db, actor, "g103.cutover.transition", "system_configs",
                     None, note=f"{domain}: {current} -> {target} "
                                f"reason:{values.get('reason')}"
                                + (f" verified_contracts:{verified_ids}"
                                   if verified_ids is not None else "")
                                + (" bootstrap:applicable-set-provably-empty"
                                   if target == "ACTIVATED" and bootstrap
                                   else ""))
            result = {"domain": domain, "state": target,
                      "first_month": values.get("first_month"),
                      "reason": values.get("reason"),
                      "actor_id": actor.user_id}
            if verified_ids is not None:
                result["verified_contract_ids"] = verified_ids
                result["verified_scope_bootstrap"] = bool(bootstrap)
                result["pending_verification_contract_ids"] = pending_ids
                result["excluded_with_basis"] = excluded_with_basis
            return result
        return write(operation)


    # B6 module C (frozen spec 11.2): publish the pure
    # trial-calculation engine for the g106 shadow-calculation
    # surface. The functions themselves stay here -- this is only a
    # cross-module handle, no duplicated implementation.
    app.state.g103_trial_calculation = {
        "compute_settlement103": compute_settlement103,
        "compute_fee_f": compute_fee_f,
    }
    app.include_router(router)
    return {"lock_periods": lock_periods,
            "reconciliation_close_gate": reconciliation_close_gate,
            "invalidate_reconciliations": invalidate_reconciliations}
