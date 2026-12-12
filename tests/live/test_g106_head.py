"""G1-06 head-batch live suite: four dedicated execution checks frozen
by the G1-05 spec section 19.3 (canonical placement). The four
scenarios and their expected results, quoted verbatim from the
frozen spec tasking:

- LC-E07 (終了契约の説明履歴検索): "对一种子/自建管理契约生成説明
  （重説等）履歴记录 → 走正规終了流程结束契约 → 断言：①終了后説明
  履歴仍可检索取得（记录件数/内容不变，证据不消）；②对終了契约的
  新规业务操作被拒（选一个有代表性的写入操作，断言非 2xx 且状态
  不变）。"
- LC-E08 (物件範囲の一部退出＝amendment UNITS): "管理契约覆盖 ≥2
  unit → 以 amendment（UNITS 対象範囲変更）退出其中 1 unit → 断言：
  ①契约未終了（status 仍 ACTIVE 类）；②未生成物件級（building 级）
  契约版本（DB 直读：无以 building 为单位的新契约/版本行）；③退出
  unit 的覆盖在 amendment 効力日后结束、残余 unit 覆盖継続；④契约
  版本链一致（现行版本唯一、head 连续）。"
- LC-E09 (定期借家再契約での前払継続): "定期借家 lease 造前払家賃
  （前受/未消込）残高 → 原 lease 終了＋再契約（新 lease）→ 断言：
  ①前払残额仍以未消込・前受形态存在（§7.3 経路：advance/前受记录
  金额不变）；②未自动变成新 lease 的入金（新 lease 名义 payments／
  allocations 无自动生成行，DB 直读件数对照）。"
- LC-E13 (敷金精算確定後の同一債務再控除): "造 lease＋敷金＋可控除
  債務 → 敷金精算确定（債務控除済）→ 再度对同一債務发起控除/精算
  操作 → 断言：①当該債務的有效未清償額为 0/不出现在未清償集合
  （DB 直读）；②再控除不发生（精算总额・控除行件数不变，操作被拒
  或冪等无新增事实，取产品实际口径并在注释中明示）。"

Product-calibre notes (observed behaviour, recorded here so the
assertions below are read correctly):
- LC-E08: the UNITS amendment carries the object scope in the
  contract terms-version snapshot field `unit_ids`; coverage on a
  date is the snapshot of the terms version effective on that date
  (the amendment commit closes the predecessor version with
  effective_to = the amendment effective date and opens the new
  version from that date). No management_contracts row and no
  per-building/per-unit contract version row is created by an
  amendment; management_contract_units is a seed-era link table and
  is not rewritten by amendments.
- LC-E09: an advance (前受) is a payments row with no allocations
  (未消込). The section 7.3 path keeps unallocated advances as an
  unallocated liability across a recontract handover; the handover
  itself creates no payments and no allocations.
- LC-E13: the product's calibre for a repeated deduction is split --
  replaying the SAME settlement part confirmation is an idempotent
  replay (200, no new facts, the LC-47 calibre), while a NEW part
  that tries to deduct the same (already fully deducted) charge is
  refused (non-2xx) because the charge's unpaid amount is now 0.
  Both arms are asserted below.

Snapshot discipline: unified snapshot structure, with
auto_link_evidence=False stated explicitly -- no evidence is ever
auto-linked by this suite.
"""
import json
import sys
import uuid

sys.path.insert(0, ".")
import g104harness as h

G105 = "/api/rental/g105"
G104 = "/api/rental/g104"
G103 = "/api/rental/g103"
AUTO_LINK_EVIDENCE = False
HASH_A = "a" * 64

# Non-JSON error surfaces must surface as a failed check, not as a
# suite crash, so red runs can be counted in full (B5 calibre).
_orig_call_once = h.Client._call_once


def _safe_call_once(self, method, path, payload=None):
    try:
        return _orig_call_once(self, method, path, payload)
    except Exception as exc:  # noqa: BLE001 - red-run counting
        return 0, {"error": str(exc)}


h.Client._call_once = _safe_call_once

h.guard_environment()
manager = h.demo(2)          # user 2, manager
hq = h.demo(3)               # user 3, hq_finance
exec_c = h.guest()           # user 4, executive
exec2, _x = h.ex02_client()  # second executive

SEED_LEASE = int(h.sql(
    "SELECT id FROM leases WHERE tenant_id=1 ORDER BY id LIMIT 1"))
SEED_UNIT = int(h.sql(
    f"SELECT unit_id FROM leases WHERE id={SEED_LEASE}"))
SEED_CONTRACT = int(h.sql(
    "SELECT management_contract_id FROM management_contract_units "
    f"WHERE tenant_id=1 AND unit_id={SEED_UNIT} "
    "ORDER BY valid_from DESC LIMIT 1"))
SEED_CHARGE = int(h.sql(
    "SELECT id FROM rent_charges WHERE tenant_id=1 ORDER BY id LIMIT 1"))
SEED_PAYMENT = int(h.sql(
    "SELECT id FROM payments WHERE tenant_id=1 ORDER BY id LIMIT 1"))
RENT_TYPE = int(h.sql(
    "SELECT id FROM charge_types WHERE tenant_id=1 "
    "AND charge_code='RENT' LIMIT 1"))
FUND_ACCOUNT = int(h.sql(
    "SELECT id FROM fund_accounts WHERE tenant_id=1 ORDER BY id LIMIT 1"))
PARTY_ID = 2                 # seeded owner party (B2 calibre)


def rk(tag):
    return f"G106-{tag}-{uuid.uuid4().hex[:10]}"


def fid_of(tag):
    return h.make_stored_file(tag)[0]


def commit_body(**overrides):
    body = {
        "agreement_at": "2026-11-30T13:00:00",
        "agreeing_parties": ["OWNER", "MANAGER"],
        "agreement_evidence_ref": "receipt:g106-conclusion",
        "final_content_hash": HASH_A,
        "terms_snapshot": {"start_date": "2026-12-01",
                           "end_date": "2027-11-30"},
    }
    body.update(overrides)
    return body


def issue_explanation(contract_id, root_key,
                      doc_type="EXPLANATION_INITIAL"):
    _, _, ver_id = h.ensure_active_template(manager, exec_c, doc_type)
    return h.create_and_issue_doc(
        manager, exec_c, doc_type, ver_id, contract_id, PARTY_ID,
        business_root_key=root_key, auto_link_evidence=False)


def new_lease(status="OCCUPIED", start="2026-11-01", sched_end=None,
              rent=85000, contract_type=None):
    """B4/B5 calibre: cloned unit + cloned lease + lease parties +
    one EFFECTIVE lease terms version."""
    code = rk("lease")
    unit_number = rk("unit")
    new_unit = h.clone_row("units", SEED_UNIT, {
        "unit_number": f"'{unit_number}'",
    }, f"unit_number='{unit_number}'")
    h.sql(
        "INSERT INTO management_contract_units (tenant_id, "
        "management_contract_id, unit_id, valid_from, valid_to, "
        "created_by, updated_by) VALUES "
        f"(1, {SEED_CONTRACT}, {new_unit}, '2020-01-01', NULL, 2, 2)")
    lid = h.clone_row("leases", SEED_LEASE, {
        "lease_code": f"'{code}'", "unit_id": str(new_unit),
        "application_id": "NULL",
        "status": f"'{status}'",
        "start_date": f"'{start}'",
        "scheduled_end_date": (f"'{sched_end}'" if sched_end else "NULL"),
        "rent_amount": str(rent), "common_fee_amount": "0",
        "actual_move_out_date": "NULL",
        "actual_move_in_date": "NULL",
        **({"contract_type": f"'{contract_type}'"}
           if contract_type else {}),
    }, f"lease_code='{code}'")
    party_rows = h.sql(
        "SELECT id, party_id, party_role FROM lease_parties "
        f"WHERE tenant_id=1 AND lease_id={SEED_LEASE}").split("\n")
    for line in party_rows:
        if not line.strip():
            continue
        row_id, party_id, role = line.split("\t")
        h.clone_row("lease_parties", int(row_id),
                    {"lease_id": str(lid)},
                    f"lease_id={lid} AND party_id={party_id} "
                    f"AND party_role='{role}'")
    snap = {"period_kind": "DEFINITE", "rent_amount": rent,
            "common_fee_amount": 0,
            "proration_rule": "ACTUAL_DAYS_FLOOR"}
    tpl = h.sql(
        "SELECT id FROM lease_terms_versions WHERE tenant_id=1 "
        f"AND contract_id={SEED_LEASE} ORDER BY id LIMIT 1")
    snap_sql = json.dumps(snap).replace("'", "\\'")
    h.clone_row("lease_terms_versions", int(tpl), {
        "contract_id": str(lid), "terms_version": "1",
        "terms_snapshot": f"'{snap_sql}'",
        "effective_from": f"'{start}'", "effective_to": "NULL",
        "version_status": "'EFFECTIVE'", "source": "'INITIAL'",
        "source_amendment_id": "NULL", "supersedes_version_id": "NULL",
    }, f"contract_id={lid} AND terms_version=1")
    return lid


def add_case(lease_id, scheduled=None, legal_end=None, move_out=None):
    def q(v):
        return f"'{v}'" if v else "NULL"
    h.sql(
        "INSERT INTO termination_cases (tenant_id, case_id, "
        "subject_type, subject_id, contract_id, case_status, "
        "scheduled_end_date, legal_end_date, actual_move_out_date, "
        "created_by, updated_by, created_actor_type) VALUES "
        f"(1, 0, 'LEASE', {lease_id}, {SEED_CONTRACT}, 'OPEN', "
        f"{q(scheduled)}, {q(legal_end)}, {q(move_out)}, 2, 2, 'USER')")
    row_id = int(h.sql(
        "SELECT id FROM termination_cases WHERE tenant_id=1 AND "
        f"subject_id={lease_id} ORDER BY id DESC LIMIT 1"))
    h.sql(f"UPDATE termination_cases SET case_id={row_id} "
          f"WHERE id={row_id}")
    return row_id


def add_event(lease_id, kind, fact_date):
    key = rk("ev")
    h.sql(
        "INSERT INTO lifecycle_events (tenant_id, subject_type, "
        "subject_id, event_kind, fact_date, fact_precision, source, "
        "source_ref, request_key, payload, root_event_id, "
        "supersedes_event_id, confirmation_status, recorded_by, "
        "recorded_actor_type, created_by, updated_by, "
        "created_actor_type) VALUES (1, 'LEASE', "
        f"{lease_id}, '{kind}', '{fact_date}', 'DATE', 'MANUAL', "
        f"'g106-head:{key}', '{key}', '{{}}', 0, NULL, 'CONFIRMED', "
        "2, 'USER', 2, 2, 'USER')")
    eid = int(h.sql(
        "SELECT id FROM lifecycle_events WHERE tenant_id=1 AND "
        f"request_key='{key}'"))
    h.sql(f"UPDATE lifecycle_events SET root_event_id={eid} "
          f"WHERE id={eid}")
    return eid


def primary_party(lease_id):
    return int(h.sql(
        "SELECT party_id FROM lease_parties WHERE tenant_id=1 "
        f"AND lease_id={lease_id} AND party_role='LESSEE' "
        "AND is_primary=1 LIMIT 1"))


def make_payment(payer_party_id, amount, status="UNALLOCATED"):
    code = rk("pay")
    return h.clone_row("payments", SEED_PAYMENT, {
        "payment_code": f"'{code}'", "received_date": "'2026-12-05'",
        "amount": str(amount), "payer_party_id": str(payer_party_id),
        "fund_account_id": str(FUND_ACCOUNT),
        "management_contract_id": str(SEED_CONTRACT),
        "idempotency_key": f"'{code}'", "status": f"'{status}'",
        "external_reference": "NULL",
    }, f"payment_code='{code}'")


# ================================================================
# LC-E07 終了契约の説明履歴検索
# ================================================================
c7 = h.clone_contract("e07", extra_overrides={"status": "'DRAFT'"})
inst7 = issue_explanation(c7, f"CONCL:{c7}")
s, expl7 = manager.call("POST", f"{G104}/explanations", {
    "instance_id": inst7["id"], "party_id": PARTY_ID,
    "method": "IN_PERSON", "outcome": "COMPLETED",
    "understanding_confirmed": True,
    "started_at": "2026-11-30T10:00:00",
    "ended_at": "2026-11-30T10:30:00"})
h.check("LC-E07 positive control: explanation history record created "
        "on the fixture contract (IN_PERSON COMPLETED)",
        s == 201 and expl7.get("outcome") == "COMPLETED", f"{s} {expl7}")
s, before_list = manager.call(
    "GET", f"{G104}/explanations?instance_id={inst7['id']}")
before_ids = sorted(r["id"] for r in before_list) \
    if s == 200 and isinstance(before_list, list) else []
before_db = h.sql(
    "SELECT COUNT(*) FROM explanation_records WHERE tenant_id=1 "
    f"AND instance_id={inst7['id']}")
h.check("LC-E07 positive control: explanation history is searchable "
        "before termination (API list == DB rows)",
        s == 200 and len(before_ids) == 1 and before_db == "1",
        f"{s} ids={before_ids} db={before_db}")
# Regular conclusion, then the regular termination flow (3.6):
# TERMINATION_EFFECTIVE registration + executive ENDED transition.
s, b = exec_c.call("POST", f"{G105}/contracts/{c7}/conclusion/commit",
                   commit_body())
h.check("LC-E07 fixture: conclusion commit activates the contract",
        s == 200 and b.get("routed") == "COMMITTED", f"{s} {b}")
s, ev7 = manager.call("POST", f"{G105}/lifecycle-events", {
    "subject_type": "MANAGEMENT_CONTRACT", "subject_id": c7,
    "event_kind": "TERMINATION_EFFECTIVE",
    "fact_at": "2026-11-20T10:00:00", "fact_precision": "DATETIME",
    "source": "MANUAL", "request_key": rk("teff"),
    "payload": {"end_kind": "EXPIRY", "basis_ref": "record:g106-term",
                "qualification_ref": "record:g106-qual"}})
h.require("LC-E07 fixture: TERMINATION_EFFECTIVE registered",
          s == 201, f"{s} {ev7}")
s, b = exec_c.call(
    "POST", f"{G105}/lifecycle-events/{ev7['id']}/ended-transition", {})
h.check("LC-E07 fixture: ENDED transition completes the regular "
        "termination flow", s == 200 and b.get("contract_status")
        == "ENDED", f"{s} {b}")
status7 = h.sql(f"SELECT status FROM management_contracts WHERE id={c7}")
h.check("LC-E07 fixture: contract is ENDED in DB",
        status7 == "ENDED", status7)
s, after_list = manager.call(
    "GET", f"{G104}/explanations?instance_id={inst7['id']}")
after_ids = sorted(r["id"] for r in after_list) \
    if s == 200 and isinstance(after_list, list) else []
after_db = h.sql(
    "SELECT COUNT(*) FROM explanation_records WHERE tenant_id=1 "
    f"AND instance_id={inst7['id']}")
h.check("LC-E07 (1) after termination the explanation history is "
        "still searchable: same record ids via the search API",
        s == 200 and after_ids == before_ids and len(after_ids) == 1,
        f"{s} before={before_ids} after={after_ids}")
h.check("LC-E07 (1) explanation history rows are not erased by "
        "termination (DB count unchanged)",
        after_db == before_db == "1", f"before={before_db} after={after_db}")
content7 = ""
if after_list and isinstance(after_list, list):
    content7 = (f"{after_list[0].get('outcome')}/"
                f"{after_list[0].get('method')}/"
                f"{after_list[0].get('understanding_confirmed')}")
h.check("LC-E07 (1) the retrieved history content is unchanged "
        "(COMPLETED / IN_PERSON / confirmed)",
        content7 == "COMPLETED/IN_PERSON/True", content7)
n_prop7 = h.sql(
    "SELECT COUNT(*) FROM amendment_proposals WHERE tenant_id=1 "
    f"AND contract_id={c7}")
s, b = manager.call("POST", f"{G105}/amendment-proposals", {
    "proposal_id": 940701, "contract_id": c7, "change_type": "OTHER",
    "after_snapshot": {"deposit_custodian": "X"},
    "reason": "終了後の新規操作", "planned_effective_date": "2026-12-10"})
h.check("LC-E07 (2) a new business write (amendment proposal) on "
        "the ENDED contract is refused (non-2xx)",
        not (200 <= s < 300), f"{s} {b}")
n_prop7_after = h.sql(
    "SELECT COUNT(*) FROM amendment_proposals WHERE tenant_id=1 "
    f"AND contract_id={c7}")
status7_after = h.sql(
    f"SELECT status FROM management_contracts WHERE id={c7}")
h.check("LC-E07 (2) the refused write leaves state unchanged "
        "(no proposal row, contract still ENDED)",
        n_prop7_after == n_prop7 and status7_after == "ENDED",
        f"proposals {n_prop7}->{n_prop7_after} status={status7_after}")

# ================================================================
# LC-E08 物件範囲の一部退出 (amendment UNITS)
# ================================================================
c8 = h.clone_contract("e08")  # ACTIVE (clone_contract calibre)
unit_ids8 = [SEED_UNIT]
for _ in range(2):
    un = rk("unit")
    unit_ids8.append(h.clone_row("units", SEED_UNIT, {
        "unit_number": f"'{un}'"}, f"unit_number='{un}'"))
exit_unit8 = unit_ids8[2]
keep_units8 = unit_ids8[:2]
for uid8 in unit_ids8:
    h.sql(
        "INSERT INTO management_contract_units (tenant_id, "
        "management_contract_id, unit_id, valid_from, valid_to, "
        "created_by, updated_by) VALUES "
        f"(1, {c8}, {uid8}, '2020-01-01', NULL, 2, 2)")
snap8 = {"start_date": "2026-12-01", "end_date": "2027-11-30",
         "unit_ids": unit_ids8}
tpl8 = int(h.sql(
    "SELECT id FROM contract_terms_versions WHERE tenant_id=1 "
    f"AND contract_id={SEED_CONTRACT} ORDER BY id LIMIT 1"))
snap8_sql = json.dumps(snap8).replace("'", "\\'")
h.clone_row("contract_terms_versions", tpl8, {
    "contract_id": str(c8), "terms_version": "1",
    "terms_snapshot": f"'{snap8_sql}'",
    "effective_from": "'2026-12-01'", "effective_to": "NULL",
    "version_status": "'EFFECTIVE'",
}, f"contract_id={c8} AND terms_version=1")
contracts_before8 = h.sql(
    "SELECT COUNT(*) FROM management_contracts WHERE tenant_id=1")
versions_before8 = int(h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions WHERE tenant_id=1 "
    f"AND contract_id={c8}"))


def resolve_units8(on_date):
    row = h.sql(
        "SELECT terms_snapshot FROM contract_terms_versions "
        f"WHERE tenant_id=1 AND contract_id={c8} "
        "AND version_status<>'SUPERSEDED' "
        f"AND effective_from<='{on_date}' "
        f"AND (effective_to IS NULL OR effective_to>'{on_date}') "
        "ORDER BY effective_from DESC, terms_version DESC LIMIT 1")
    if not row:
        return None
    return json.loads(row).get("unit_ids")


h.check("LC-E08 positive control: fixture contract covers 3 units "
        "before the amendment",
        resolve_units8("2026-12-09") == unit_ids8,
        str(resolve_units8("2026-12-09")))
after8 = dict(snap8, unit_ids=keep_units8)
s, p8 = manager.call("POST", f"{G105}/amendment-proposals", {
    "proposal_id": 940801, "contract_id": c8, "change_type": "UNITS",
    "after_snapshot": after8, "reason": "一部退出",
    "planned_effective_date": "2026-12-10"})
h.require("LC-E08 fixture: UNITS proposal registered", s == 201,
          f"{s} {p8}")
s, b = exec_c.call("POST",
                   f"{G105}/amendment-proposals/{p8['id']}/review",
                   {"decision": "APPROVED"})
h.require("LC-E08 fixture: review pre-creates the PENDING amendment",
          s == 200 and b.get("amendment_id"), f"{s} {b}")
amd8 = b["amendment_id"]
_, _, ver_chg8 = h.ensure_active_template(
    manager, exec_c, "EXPLANATION_CHANGE")
h.create_and_issue_doc(manager, exec_c, "EXPLANATION_CHANGE",
                       ver_chg8, c8, PARTY_ID,
                       business_root_key=f"EXPL-CHG:{amd8}",
                       auto_link_evidence=False)
# UNITS is a second-person type: the PENDING creator (exec_c) may not
# confirm; the second executive (exec2) commits.
s, b = exec2.call("POST", f"{G105}/contracts/{c8}/amendments/commit", {
    "proposal_ids": [p8["id"]],
    "agreement_at": "2026-11-30T13:00:00",
    "agreeing_parties": ["OWNER", "MANAGER"],
    "agreement_evidence_ref": "receipt:g106-chg",
    "final_content_hash": HASH_A, "effective_date": "2026-12-10"})
h.check("LC-E08 positive control: UNITS amendment commit succeeds "
        "(second-person rule honoured)",
        s == 200 and b.get("amendment_ids") == [amd8], f"{s} {b}")
status8 = h.sql(f"SELECT status FROM management_contracts WHERE id={c8}")
h.check("LC-E08 (1) contract is NOT terminated by the partial exit "
        "(status still ACTIVE)", status8 == "ACTIVE", status8)
contracts_after8 = h.sql(
    "SELECT COUNT(*) FROM management_contracts WHERE tenant_id=1")
versions_after8 = int(h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions WHERE tenant_id=1 "
    f"AND contract_id={c8}"))
h.check("LC-E08 (2) no building-level contract/version was created: "
        "management_contracts count unchanged and exactly one new "
        "contract-level terms version (the amendment version itself)",
        contracts_after8 == contracts_before8
        and versions_after8 == versions_before8 + 1,
        f"contracts {contracts_before8}->{contracts_after8} "
        f"versions {versions_before8}->{versions_after8}")
cov_before8 = resolve_units8("2026-12-09")
cov_after8 = resolve_units8("2026-12-10")
h.check("LC-E08 (3) the exited unit's coverage ends at the "
        "amendment effective date (covered 2026-12-09, not covered "
        "from 2026-12-10)",
        cov_before8 is not None and exit_unit8 in cov_before8
        and cov_after8 is not None and exit_unit8 not in cov_after8,
        f"before={cov_before8} after={cov_after8}")
h.check("LC-E08 (3) the remaining units' coverage continues after "
        "the effective date",
        cov_after8 is not None
        and all(u in cov_after8 for u in keep_units8),
        f"after={cov_after8}")
chain8 = h.sql(
    "SELECT GROUP_CONCAT(terms_version ORDER BY terms_version) "
    "FROM contract_terms_versions WHERE tenant_id=1 "
    f"AND contract_id={c8}")
open_heads8 = h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions WHERE tenant_id=1 "
    f"AND contract_id={c8} AND version_status='EFFECTIVE' "
    "AND effective_to IS NULL")
max8 = h.sql(
    "SELECT MAX(terms_version) FROM contract_terms_versions "
    f"WHERE tenant_id=1 AND contract_id={c8}")
head_is_max8 = h.sql(
    "SELECT COUNT(*) FROM contract_terms_versions WHERE tenant_id=1 "
    f"AND contract_id={c8} AND effective_to IS NULL "
    f"AND terms_version={max8 or 0}")
expected_chain8 = ",".join(str(i) for i in range(1, versions_after8 + 1))
h.check("LC-E08 (4) version chain is consistent: terms_version "
        "sequence is contiguous from 1 with no gaps",
        chain8 == expected_chain8, f"chain={chain8} want={expected_chain8}")
h.check("LC-E08 (4) exactly one current (open-ended EFFECTIVE) "
        "version exists and it is the chain head (max version)",
        open_heads8 == "1" and head_is_max8 == "1",
        f"open={open_heads8} head_is_max={head_is_max8} max={max8}")

# ================================================================
# LC-E08 D-HEAD-2: same-day fallback base closure (rework batch).
# Boundary: the fixture contract initial version V1 starts on day
# X (2026-12-01); an amendment committed with effective_date == X
# resolves its base through the fallback path (no version is
# effective on X-1), and that same-day base must become SUPERSEDED
# with effective_to = X so exactly one open EFFECTIVE head remains
# (02 section 3.3 same-day rule). Positive control: a later-date
# amendment on the same chain must still close its predecessor
# the normal way (EFFECTIVE with effective_to = the later date).
# ================================================================
c8b = h.clone_contract("e08b")  # ACTIVE (clone_contract calibre)
unit_ids8b = [SEED_UNIT]
for _ in range(2):
    un = rk("unit")
    unit_ids8b.append(h.clone_row("units", SEED_UNIT, {
        "unit_number": f"'{un}'"}, f"unit_number='{un}'"))
for uid8b in unit_ids8b:
    h.sql(
        "INSERT INTO management_contract_units (tenant_id, "
        "management_contract_id, unit_id, valid_from, valid_to, "
        "created_by, updated_by) VALUES "
        f"(1, {c8b}, {uid8b}, '2020-01-01', NULL, 2, 2)")
snap8b = {"start_date": "2026-12-01", "end_date": "2027-11-30",
          "unit_ids": unit_ids8b}
tpl8b = int(h.sql(
    "SELECT id FROM contract_terms_versions WHERE tenant_id=1 "
    f"AND contract_id={SEED_CONTRACT} ORDER BY id LIMIT 1"))
snap8b_sql = json.dumps(snap8b).replace("'", "\\'")
h.clone_row("contract_terms_versions", tpl8b, {
    "contract_id": str(c8b), "terms_version": "1",
    "terms_snapshot": f"'{snap8b_sql}'",
    "effective_from": "'2026-12-01'", "effective_to": "NULL",
    "version_status": "'EFFECTIVE'",
}, f"contract_id={c8b} AND terms_version=1")


def commit_units8b(proposal_id, after_snapshot, effective_date):
    s, p = manager.call("POST", f"{G105}/amendment-proposals", {
        "proposal_id": proposal_id, "contract_id": c8b,
        "change_type": "UNITS", "after_snapshot": after_snapshot,
        "reason": "D-HEAD-2", "planned_effective_date": effective_date})
    h.require(f"LC-E08 D-HEAD-2 fixture: UNITS proposal registered "
              f"({effective_date})", s == 201, f"{s} {p}")
    s, b = exec_c.call(
        "POST", f"{G105}/amendment-proposals/{p['id']}/review",
        {"decision": "APPROVED"})
    h.require(f"LC-E08 D-HEAD-2 fixture: review pre-creates the "
              f"PENDING amendment ({effective_date})",
              s == 200 and b.get("amendment_id"), f"{s} {b}")
    amd = b["amendment_id"]
    _, _, ver_chg = h.ensure_active_template(
        manager, exec_c, "EXPLANATION_CHANGE")
    h.create_and_issue_doc(manager, exec_c, "EXPLANATION_CHANGE",
                           ver_chg, c8b, PARTY_ID,
                           business_root_key=f"EXPL-CHG:{amd}",
                           auto_link_evidence=False)
    return exec2.call("POST",
                      f"{G105}/contracts/{c8b}/amendments/commit", {
                          "proposal_ids": [p["id"]],
                          "agreement_at": "2026-11-30T13:00:00",
                          "agreeing_parties": ["OWNER", "MANAGER"],
                          "agreement_evidence_ref": "receipt:g106-chg",
                          "final_content_hash": HASH_A,
                          "effective_date": effective_date})


def open_head8b():
    return h.sql(
        "SELECT COUNT(*) FROM contract_terms_versions "
        "WHERE tenant_id=1 "
        f"AND contract_id={c8b} AND version_status='EFFECTIVE' "
        "AND effective_to IS NULL")


def version_row8b(terms_version):
    return h.sql(
        "SELECT CONCAT(version_status, '/', "
        "COALESCE(effective_to, 'NULL')) FROM "
        "contract_terms_versions WHERE tenant_id=1 "
        f"AND contract_id={c8b} AND terms_version={terms_version}")


# Boundary: amendment effective on V1 own start date (fallback base).
after8b = dict(snap8b, unit_ids=unit_ids8b[:2])
s, b = commit_units8b(940802, after8b, "2026-12-01")
h.check("LC-E08 D-HEAD-2 boundary: an amendment committed with "
        "effective_date == V1 effective_from (fallback same-day "
        "base) succeeds",
        s == 200 and bool(b.get("amendment_ids")), f"{s} {b}")
open8b = open_head8b()
head8b = h.sql(
    "SELECT terms_version FROM contract_terms_versions "
    "WHERE tenant_id=1 "
    f"AND contract_id={c8b} AND version_status='EFFECTIVE' "
    "AND effective_to IS NULL ORDER BY terms_version DESC LIMIT 1")
h.check("LC-E08 D-HEAD-2 boundary: exactly one open EFFECTIVE "
        "version remains after the same-day commit and it is the "
        "new chain head (terms_version 2)",
        open8b == "1" and head8b == "2",
        f"open={open8b} head={head8b}")
h.check("LC-E08 D-HEAD-2 boundary: the fallback same-day base V1 "
        "is SUPERSEDED with effective_to = the effective date",
        version_row8b(1) == "SUPERSEDED/2026-12-01",
        version_row8b(1))
# Positive control: later-date amendment closes its base normally.
after8c = dict(snap8b, unit_ids=unit_ids8b[:1])
s, b = commit_units8b(940803, after8c, "2026-12-15")
h.check("LC-E08 D-HEAD-2 positive control: a later-date UNITS "
        "amendment commit succeeds on the same chain",
        s == 200 and bool(b.get("amendment_ids")), f"{s} {b}")
h.check("LC-E08 D-HEAD-2 positive control: the predecessor base "
        "is closed the normal way (still EFFECTIVE, effective_to "
        "= the later effective date, NOT superseded) and exactly "
        "one open head remains",
        version_row8b(2) == "EFFECTIVE/2026-12-15"
        and open_head8b() == "1",
        f"v2={version_row8b(2)} open={open_head8b()}")

# ================================================================
# LC-E09 定期借家再契約での前払継続
# ================================================================
old9 = new_lease(status="TERMINATION_PENDING", start="2025-04-01",
                 sched_end="2027-02-15", contract_type="FIXED_TERM")
add_case(old9, scheduled="2027-02-15", legal_end="2027-02-15")
new9 = new_lease(status="SIGNED", start="2027-02-15",
                 contract_type="FIXED_TERM")
party9 = primary_party(old9)
# Advance rent: a payment received for the old lease with NO
# allocation at all -- the whole amount is 前受/未消込.
pay9 = make_payment(party9, 85000, status="UNALLOCATED")
alloc9_before = h.sql(
    "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id=1 "
    f"AND payment_id={pay9}")
s, st9 = hq.call("GET", f"{G103}/payments/{pay9}/state")
h.check("LC-E09 positive control: the advance exists before the "
        "recontract as a fully unallocated payment (state endpoint: "
        "unallocated_amount == 85000, no allocations)",
        s == 200 and st9.get("unallocated_amount") == 85000
        and alloc9_before == "0", f"{s} {st9} alloc={alloc9_before}")
payments_total9 = h.sql("SELECT COUNT(*) FROM payments WHERE tenant_id=1")
new_alloc9_before = h.sql(
    "SELECT COUNT(*) FROM payment_allocations a JOIN rent_charges c "
    "ON c.tenant_id=a.tenant_id AND c.id=a.charge_id "
    f"WHERE a.tenant_id=1 AND c.lease_id={new9}")
ho_fid9 = fid_of("g106-handover")
s, b = manager.call(
    "POST", f"{G105}/leases/{old9}/handover-arrangement",
    {"new_lease_id": new9, "deposit_path": "RETURN",
     "evidence_ref": f"stored_file:{ho_fid9}",
     "effective_date": "2027-02-15"})
h.require("LC-E09 fixture: handover arrangement recorded",
          s == 201, f"{s} {b}")
s, b = manager.call("POST", f"{G105}/recontract-handover",
                    {"old_lease_id": old9, "new_lease_id": new9,
                     "effective_date": "2027-02-15"})
h.check("LC-E09 positive control: recontract handover completes "
        "(old lease ENDED, new lease OCCUPIED)",
        s == 200 and b.get("old_lease_status") == "ENDED"
        and b.get("new_lease_status") == "OCCUPIED", f"{s} {b}")
pay9_row = h.sql(
    "SELECT CONCAT(amount, '/', status) FROM payments "
    f"WHERE id={pay9}")
alloc9_after = h.sql(
    "SELECT COUNT(*) FROM payment_allocations WHERE tenant_id=1 "
    f"AND payment_id={pay9}")
s, st9b = hq.call("GET", f"{G103}/payments/{pay9}/state")
h.check("LC-E09 (1) after the recontract the advance still exists "
        "in unallocated / advance form (section 7.3 path): amount "
        "and status unchanged, still zero allocations, state "
        "endpoint still reports the full amount unallocated",
        pay9_row == "85000/UNALLOCATED" and alloc9_after == "0"
        and s == 200 and st9b.get("unallocated_amount") == 85000,
        f"row={pay9_row} alloc={alloc9_after} state={st9b}")
payments_total9_after = h.sql(
    "SELECT COUNT(*) FROM payments WHERE tenant_id=1")
new_alloc9_after = h.sql(
    "SELECT COUNT(*) FROM payment_allocations a JOIN rent_charges c "
    "ON c.tenant_id=a.tenant_id AND c.id=a.charge_id "
    f"WHERE a.tenant_id=1 AND c.lease_id={new9}")
new_pay9 = h.sql(
    "SELECT COUNT(*) FROM payments WHERE tenant_id=1 "
    f"AND id<>{pay9} AND payer_party_id={party9} "
    "AND received_date>='2027-02-15'")
h.check("LC-E09 (2) the advance was NOT auto-converted into income "
        "of the new lease: payments total unchanged, no allocations "
        "appeared on the new lease's charges",
        payments_total9_after == payments_total9
        and new_alloc9_before == "0" and new_alloc9_after == "0",
        f"payments {payments_total9}->{payments_total9_after} "
        f"new-lease alloc {new_alloc9_before}->{new_alloc9_after} "
        f"(informational later payments by party: {new_pay9})")

# ================================================================
# LC-E13 敷金精算確定後の同一債務再控除
# ================================================================
lease13 = new_lease(status="ENDED")
add_case(lease13, legal_end="2026-11-30")
add_event(lease13, "MOVE_OUT_COMPLETED", "2026-11-30")
add_event(lease13, "TERMINATION_EFFECTIVE", "2026-11-30")
party13 = primary_party(lease13)
h.sql(
    "INSERT INTO deposits (tenant_id, lease_id, "
    "management_contract_id, custodian_type, agreed_amount, "
    "received_amount, refunded_amount, transferred_amount, "
    "status, created_by, updated_by) VALUES (1, "
    f"{lease13}, {SEED_CONTRACT}, 'MANAGER', 160000, 160000, 0, 0, "
    "'HELD', 2, 2)")
dep13 = int(h.sql(
    "SELECT id FROM deposits WHERE tenant_id=1 AND "
    f"lease_id={lease13} ORDER BY id DESC LIMIT 1"))
ref13 = rk("chg")
chg13 = h.clone_row("rent_charges", SEED_CHARGE, {
    "charge_code": f"'{ref13}'", "lease_id": str(lease13),
    "management_contract_id": str(SEED_CONTRACT),
    "charge_type_id": str(RENT_TYPE),
    "service_month": "'2026-11-01'", "service_from": "'2026-11-01'",
    "service_to": "'2026-11-30'", "due_date": "'2026-11-30'",
    "amount": "32000", "tax_amount": "0",
    "source_type": "'MANUAL'", "source_reference": f"'{ref13}'",
    "status": "'UNPAID'", "debtor_party_id": str(party13),
    "creditor_party_id": "NULL", "creditor_source": "NULL",
    "cancellation_reason": "NULL",
}, f"charge_code='{ref13}'")


def charge_unpaid13(charge_id):
    amt = int(h.sql(f"SELECT amount FROM rent_charges WHERE id={charge_id}"))
    paid = int(h.sql(
        "SELECT COALESCE(SUM(amount),0) FROM payment_allocations "
        f"WHERE tenant_id=1 AND charge_id={charge_id} "
        "AND reversal_of_id IS NULL"))
    applied = int(h.sql(
        "SELECT COALESCE(SUM(amount),0) FROM deposit_applications "
        f"WHERE tenant_id=1 AND applied_to_kind='CHARGE' "
        f"AND applied_to_id={charge_id} AND reversal_of_id IS NULL"))
    return amt - paid - applied


def settlement_totals13(settlement_id):
    lines = h.sql(
        "SELECT COUNT(*) FROM deposit_settlement_lines l "
        "JOIN deposit_settlement_parts p "
        "ON p.tenant_id=l.tenant_id AND p.id=l.part_id "
        f"WHERE l.tenant_id=1 AND p.settlement_id={settlement_id}")
    applied = h.sql(
        "SELECT COALESCE(SUM(applied_amount),0) "
        "FROM deposit_settlement_lines l "
        "JOIN deposit_settlement_parts p "
        "ON p.tenant_id=l.tenant_id AND p.id=l.part_id "
        f"WHERE l.tenant_id=1 AND p.settlement_id={settlement_id}")
    return lines, applied


s, b = hq.call("POST", f"{G105}/deposit-settlements", {
    "deposit_id": dep13, "idempotency_key": rk("settle")})
h.require("LC-E13 fixture: deposit settlement created", s == 201,
          f"{s} {b}")
set13 = b["id"]
s, b = hq.call("POST", f"{G105}/deposit-settlements/{set13}/parts", {
    "part_kind": "STANDARD", "premise_kind": "MOVE_OUT",
    "idempotency_key": rk("part")})
h.require("LC-E13 fixture: settlement part drafted", s == 201,
          f"{s} {b}")
part13 = b["id"]
s, b = exec_c.call(
    "POST", f"{G105}/deposit-settlement-parts/{part13}/confirm", {
        "lines": [{"target_kind": "CHARGE", "target_id": chg13,
                   "applied_amount": 32000}],
        "authorized_amount": 160000,
        "final_meter_status": "NOT_APPLICABLE"})
h.check("LC-E13 positive control: settlement confirmation deducts "
        "the debt once (D == 32000)",
        s == 200 and b.get("amount_d") == 32000, f"{s} {b}")
lines13, applied13 = settlement_totals13(set13)
h.check("LC-E13 (1) the deducted debt's effective unpaid amount "
        "is 0 (DB: charge amount - allocations - deposit "
        "applications == 0)",
        charge_unpaid13(chg13) == 0, str(charge_unpaid13(chg13)))
s, debts13 = manager.call(
    "GET", f"{G105}/leases/{lease13}/settlement-debts")
unpaid_set13 = []
if s == 200 and isinstance(debts13, dict):
    unpaid_set13 = [d["target_id"] for d in debts13.get("debts", [])
                    if d.get("unpaid", 0) > 0]
h.check("LC-E13 (1) the debt no longer appears in the lease's "
        "unpaid-debt set (settlement-debts view)",
        s == 200 and chg13 not in unpaid_set13,
        f"{s} unpaid_set={unpaid_set13}")
# Product calibre (see header): replaying the SAME part confirmation
# is an idempotent replay; a NEW part re-deducting the same charge
# is refused. Both must leave the settled facts untouched.
s, b = exec_c.call(
    "POST", f"{G105}/deposit-settlement-parts/{part13}/confirm", {
        "lines": [{"target_kind": "CHARGE", "target_id": chg13,
                   "applied_amount": 32000}],
        "authorized_amount": 160000,
        "final_meter_status": "NOT_APPLICABLE"})
lines13b, applied13b = settlement_totals13(set13)
h.check("LC-E13 (2) replaying the same confirmation is idempotent: "
        "no new deduction facts (line count and applied total "
        "unchanged)",
        lines13b == lines13 and applied13b == applied13,
        f"replay_status={s} lines {lines13}->{lines13b} "
        f"applied {applied13}->{applied13b}")
s, b = hq.call("POST", f"{G105}/deposit-settlements/{set13}/parts", {
    "part_kind": "STANDARD", "premise_kind": "MOVE_OUT",
    "idempotency_key": rk("part2")})
h.require("LC-E13 fixture: second part drafted for the re-deduction "
          "attempt", s == 201, f"{s} {b}")
part13b = b["id"]
s, b = exec_c.call(
    "POST", f"{G105}/deposit-settlement-parts/{part13b}/confirm", {
        "lines": [{"target_kind": "CHARGE", "target_id": chg13,
                   "applied_amount": 32000}],
        "authorized_amount": 160000,
        "final_meter_status": "NOT_APPLICABLE"})
lines13c, applied13c = settlement_totals13(set13)
h.check("LC-E13 (2) a fresh re-deduction of the same debt is "
        "refused (non-2xx) and creates no new facts: settlement "
        "total and deduction line count unchanged",
        not (200 <= s < 300) and lines13c == lines13
        and applied13c == applied13,
        f"{s} {b} lines {lines13}->{lines13c} "
        f"applied {applied13}->{applied13c}")
h.check("LC-E13 (1) after both re-deduction attempts the debt's "
        "unpaid amount is still 0",
        charge_unpaid13(chg13) == 0, str(charge_unpaid13(chg13)))

h.finish()
