"""G1-04 live statutory book, reports, complaints & change-flow tests (Batch E suite 4):
Fiscal years, DC-28, DC-29, DC-08, DC-31, S2-22/23/24, DC-30,
DC-03, DC-32, DC-33, S2-26, S2-27, DC-34, DC-10/DC-35, DC-40,
DC-02/DC-24/DC-25/DC-26, DC-27, DC-04.
"""
import json
import os
import sys
import threading
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

exec1 = h.guest()   # user 4, executive
manager = h.demo(2) # user 2, manager (SM-03)
finance = h.demo(3) # user 3, hq_finance (FN-01)

# S3C fixture alignment (STAGE0-M21): statutory_items now carry the six
# statutory fields; the checks below are unchanged in shape and count.
FULL_ITEMS = {
    "委託者名": "帳簿検証委託者",
    "締結年月日": "2026-05-01",
    "対象住宅": "帳簿検証住宅 101号室",
    "受託業務内容": "維持管理",
    "報酬の額": 50000,
    "特約・参考事項": "NONE_CONFIRMED",
}

_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")
_, _, fin_rep_ver_id = h.ensure_active_template(manager, exec1, "FINAL_REPORT")
_, _, expl_chg_ver_id = h.ensure_active_template(manager, exec1, "EXPLANATION_CHANGE")
_, _, concl_chg_ver_id = h.ensure_active_template(manager, exec1, "CONCLUSION_CHANGE")

# S4A fixture alignment (Q5, propositions unchanged): IMPLEMENTED/DONE
# report items now require a valid fact reference; the suite's valid
# reports reference one real ACTIVE stored evidence file.
S4A_EV_FILE_ID, _ = h.make_stored_file("book-report-evidence")
S4A_EV_REF = f"stored_file:{S4A_EV_FILE_ID}"

# ---------------------------------------------------------------------------
# 1. Fiscal years: create 2026 & 2027; overlapping/gap year rejected
# ---------------------------------------------------------------------------
_, existing_fys = finance.call("GET", f"{h.G104}/fiscal-years")
existing_fy_nums = {int(f["fiscal_year"]) for f in existing_fys}

if 2026 not in existing_fy_nums:
    s26, fy26 = manager.call("POST", f"{h.G104}/fiscal-years", {
        "fiscal_year": 2026,
        "start_date": "2026-04-01",
        "end_date": "2027-03-31",
    })
    h.check("FY-01a create fiscal_year 2026", s26 == 201 and fy26["fiscal_year"] == 2026, f"{s26} {fy26}")
else:
    h.check("FY-01a fiscal_year 2026 present", True)

if 2027 not in existing_fy_nums:
    s27, fy27 = manager.call("POST", f"{h.G104}/fiscal-years", {
        "fiscal_year": 2027,
        "start_date": "2027-04-01",
        "end_date": "2028-03-31",
    })
    h.check("FY-01b create fiscal_year 2027", s27 == 201 and fy27["fiscal_year"] == 2027, f"{s27} {fy27}")
else:
    h.check("FY-01b fiscal_year 2027 present", True)

if 2025 not in existing_fy_nums:
    # Setup only (no check added): the ended FY2025 hosts the closure
    # scenarios re-anchored by COV03-M06 / COV09-M04.
    s25, fy25 = manager.call("POST", f"{h.G104}/fiscal-years", {
        "fiscal_year": 2025,
        "start_date": "2025-04-01",
        "end_date": "2026-03-31",
    })
    h.require("BR-M15 setup FY2025 create", s25 == 201, f"{s25} {fy25}")

s_ov, b_ov = manager.call("POST", f"{h.G104}/fiscal-years", {
    "fiscal_year": 2098,
    "start_date": "2026-06-01",
    "end_date": "2027-05-31",
})
s_gap, b_gap = manager.call("POST", f"{h.G104}/fiscal-years", {
    "fiscal_year": 2099,
    "start_date": "2028-05-01",
    "end_date": "2029-03-31",
})
h.check("FY-02 overlapping and gap fiscal years rejected",
        s_ov == 409 and s_gap == 422, f"ov={s_ov} {b_ov} gap={s_gap} {b_gap}")

# ---------------------------------------------------------------------------
# 2. DC-28, DC-29, DC-08, DC-31, S2-22/23/24: Statutory book & closures
# ---------------------------------------------------------------------------
_TERMS_CACHE_BR = {}


def terms_for_br(contract, party):
    # R4 fixture alignment (disclosed): a real terms document stating
    # the FULL_ITEMS facts (M21 sources for the DC-28/DC-29 rows and
    # the FY2025 supplement below).
    if contract in _TERMS_CACHE_BR:
        return _TERMS_CACHE_BR[contract]
    snap = json.dumps(
        {"owner_party_id": party, "fee_amount": 50000,
         "business": "維持管理", "special": "NONE_CONFIRMED",
         "conclusion_date": "2026-05-01",
         "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
        sort_keys=True, ensure_ascii=False)
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to,created_by) "
          f"VALUES (1,{contract},93,'{h.sql_escape(snap)}',"
          f"'2025-04-01',NULL,2)")
    tid = int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        "AND terms_version=93"))
    _TERMS_CACHE_BR[contract] = tid
    return tid


b28 = h.clone_branch("DC28")
b29 = h.clone_branch("DC29")
p28 = h.clone_party("DC28")
c28 = h.clone_contract("DC28", owner_party_id=p28)

s, e28 = finance.call("POST", f"{h.G104}/book-entries", {
    "recorded_branch_id": b28,
    "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL",
    "management_contract_id": c28,
    "owner_party_id": p28,
    "statutory_items": dict(FULL_ITEMS),
    "terms_version_id": terms_for_br(c28, p28),
    "source_event_ref": f"ORIG-DC28-{uuid.uuid4().hex[:8]}",
})
h.require("BR-M15 setup DC-28 entry create", s == 201, f"{s} {e28}")

# DC-28: carryover 2026 -> 2027
s_co, b_co = finance.call("POST", f"{h.G104}/book/carryover", {
    "fiscal_year": 2027,
    "branch_id": b28,
})
_, rows_2027 = finance.call(
    "GET", f"{h.G104}/book-entries?branch_id={b28}&fiscal_year=2027&management_contract_id={c28}",
)
h.check("DC-28 book carryover creates searchable CARRYOVER entry in 2027",
        s_co == 200
        and b_co["created_count"] == 1
        and any(r["source_event_ref"] == f"CARRYOVER:{c28}:2027" for r in rows_2027),
        f"{s_co} {b_co} rows={rows_2027}")

# DC-29: TRANSFER_IN in new branch -> both branches' rows exist
xfer_ref = f"TRANSFER_IN:DC29-{uuid.uuid4().hex[:8]}"
s_tr, e_tr = finance.call("POST", f"{h.G104}/book-entries", {
    "recorded_branch_id": b29,
    "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL",
    "management_contract_id": c28,
    "owner_party_id": p28,
    "statutory_items": dict(FULL_ITEMS, transferred_from=b28),
    "terms_version_id": terms_for_br(c28, p28),
    "source_event_ref": xfer_ref,
})
_, rows_all_br = finance.call("GET", f"{h.G104}/book-entries?management_contract_id={c28}")
branches_present = {r["recorded_branch_id"] for r in rows_all_br}
h.check("DC-29 TRANSFER_IN entry in new branch coexists with original branch rows",
        s_tr == 201 and b28 in branches_present and b29 in branches_present,
        f"{s_tr} {e_tr} branches={branches_present}")

# Self-close rejection check: if exec1 prepares, exec1 cannot close
b_self = h.clone_branch("SELFCL")
s_ps, cl_self = exec1.call("POST", f"{h.G104}/book-closures/prepare", {
    "branch_id": b_self,
    "fiscal_year": 2026,
})
h.require("BR-M15 setup self-close prepare", s_ps == 201, f"{s_ps} {cl_self}")
s_cs, b_cs = exec1.call("POST", f"{h.G104}/book-closures/{cl_self['id']}/close", {})
h.check("BK-SELF-CLOSE preparer == closer rejected (422)", s_cs == 422, f"{s_cs} {b_cs}")

# DC-08: prepare (finance) -> close (exec1) -> original_set_hash -> SUPPLEMENT in 2026 with origin 2025
# S3C re-anchor (COV03-M06/COV09-M04): final closure requires an ENDED
# fiscal year, so this scenario runs on FY2025; its ORIGINAL row is
# seeded directly (ORIGINAL writes into an ended year are forbidden by
# the Sec.9.2 boundary rule). Early closure of FY2026 is now a negative
# case in test_g104_rework_stage3c_closure.py.
seed_ref = f"SEED-DC08-{uuid.uuid4().hex[:8]}"
h.sql(
    "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
    "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, entry_kind, "
    "management_contract_id, owner_party_id, statutory_items, "
    "source_event_ref, recorded_by, terms_version_id) VALUES "
    f"(1, {b28}, 2025, {b28}, 2025, 'ORIGINAL', {c28}, {p28}, "
    f"'{h.sql_escape(json.dumps(FULL_ITEMS, ensure_ascii=False))}', "
    f"'{seed_ref}', 3, {terms_for_br(c28, p28)})")
s_prep, cl26 = finance.call("POST", f"{h.G104}/book-closures/prepare", {
    "branch_id": b28,
    "fiscal_year": 2025,
})
h.require("BR-M15 setup DC-08 prepare", s_prep == 201, f"{s_prep} {cl26}")
s_cl, cl26_closed = exec1.call("POST", f"{h.G104}/book-closures/{cl26['id']}/close", {})
orig_hash = cl26_closed.get("original_set_hash")
h.check("DC-08a close 2026 succeeds with original_set_hash and export",
        s_cl == 200
        and cl26_closed["status"] == "CLOSED"
        and len(orig_hash or "") == 64
        and isinstance(cl26_closed.get("export_file_id"), int),
        f"{s_cl} {cl26_closed}")

# DC-08b / DC-31: SUPPLEMENT OMISSION without corrects_entry_id succeeds; fabricating ORIGINAL in closed year rejected
supplement_payload = {
    "recorded_branch_id": b28,
    "recorded_fiscal_year": 2026,
    "origin_branch_id": b28,
    "origin_fiscal_year": 2025,
    "entry_kind": "SUPPLEMENT",
    "supplement_kind": "OMISSION",
    "corrects_entry_id": None,
    "management_contract_id": c28,
    "owner_party_id": p28,
    "statutory_items": dict(FULL_ITEMS),
    "terms_version_id": terms_for_br(c28, p28),
    "source_event_ref": f"SUPP-DC08-{uuid.uuid4().hex[:8]}",
    "correction_reason": "期末締め後の計上漏れ判明",
    "original_fact_date": "2025-10-15",
}
exec1.call("POST", f"{h.G104}/book-entries/confirm", supplement_payload)
s_sup, e_sup = finance.call("POST", f"{h.G104}/book-entries", supplement_payload)
_, cl26_recheck = finance.call("GET", f"{h.G104}/book-closures/{cl26['id']}")
_, origin_2026 = finance.call(
    "GET", f"{h.G104}/book-entries?branch_id={b28}&fiscal_year=2025&include_origin_view=true",
)
s_fab, b_fab = finance.call("POST", f"{h.G104}/book-entries", {
    "recorded_branch_id": b28,
    "recorded_fiscal_year": 2025,
    "entry_kind": "ORIGINAL",
    "management_contract_id": c28,
    "owner_party_id": p28,
    "statutory_items": dict(FULL_ITEMS),
    "terms_version_id": terms_for_br(c28, p28),
    "source_event_ref": f"FAB-DC31-{uuid.uuid4().hex[:8]}",
})
h.check("DC-08b/DC-31 SUPPLEMENT OMISSION preserves original_set_hash, visible in origin view; closed-year ORIGINAL rejected",
        s_sup == 201
        and cl26_recheck["original_set_hash"] == orig_hash
        and any(r["id"] == e_sup["id"] for r in origin_2026)
        and s_fab == 409,
        f"sup={s_sup} hash_eq={cl26_recheck.get('original_set_hash') == orig_hash} fab={s_fab} {b_fab}")

# S2-22/23/24: multiple CORRECTIONs of same entry with seq 1, 2 coexist
# R4 fixture correction (disclosed, see note above): legacy target.
c28d = h.clone_contract("DC28D", owner_party_id=p28)
h.sql(
    "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
    "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, entry_kind, "
    "management_contract_id, owner_party_id, statutory_items, "
    "source_event_ref, recorded_by) VALUES "
    f"(1, {b28}, 2026, {b28}, 2026, 'ORIGINAL', {c28d}, {p28}, "
    f"'{h.sql_escape(json.dumps(FULL_ITEMS, ensure_ascii=False))}', "
    f"'SEED-CORR-{uuid.uuid4().hex[:8]}', 3)")
legacy_target_id = int(h.sql(
    "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
    f"AND management_contract_id={c28d} ORDER BY id DESC LIMIT 1"))


def fee_doc(contract, party, version, fee):
    snap = json.dumps(
        {"owner_party_id": party, "fee_amount": fee,
         "business": "維持管理", "special": "NONE_CONFIRMED",
         "conclusion_date": "2026-05-01",
         "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
        sort_keys=True, ensure_ascii=False)
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,"
          "effective_from,effective_to,created_by) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snap)}',"
          f"'2026-04-01',NULL,2)")
    return int(h.sql(
        f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
        f"AND terms_version={version}"))


correction1_payload = {
    "recorded_branch_id": b28,
    "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION",
    "corrects_entry_id": legacy_target_id,
    "management_contract_id": c28d,
    "owner_party_id": p28,
    "terms_version_id": fee_doc(c28d, p28, 94, 55000),
    "statutory_items": dict(FULL_ITEMS, 報酬の額=55000),
    "source_event_ref": f"CORR1-{uuid.uuid4().hex[:8]}",
    "correction_reason": "第1回訂正",
    "correction_event_ref": f"CEV1-{uuid.uuid4().hex[:8]}",
}
exec1.call("POST", f"{h.G104}/book-entries/confirm", correction1_payload)
s_c1, corr1 = finance.call("POST", f"{h.G104}/book-entries", correction1_payload)
correction2_payload = {
    "recorded_branch_id": b28,
    "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION",
    "corrects_entry_id": legacy_target_id,
    "management_contract_id": c28d,
    "owner_party_id": p28,
    "terms_version_id": fee_doc(c28d, p28, 95, 58000),
    "statutory_items": dict(FULL_ITEMS, 報酬の額=58000),
    "source_event_ref": f"CORR2-{uuid.uuid4().hex[:8]}",
    "correction_reason": "第2回訂正",
    "correction_event_ref": f"CEV2-{uuid.uuid4().hex[:8]}",
}
exec1.call("POST", f"{h.G104}/book-entries/confirm", correction2_payload)
s_c2, corr2 = finance.call("POST", f"{h.G104}/book-entries", correction2_payload)
h.check("S2-22/23/24 multiple CORRECTIONs of same entry coexist with seq 1, 2",
        s_c1 == 201 and s_c2 == 201
        and corr1["correction_seq"] == 1 and corr2["correction_seq"] == 2,
        f"c1={s_c1} seq1={corr1.get('correction_seq')} c2={s_c2} seq2={corr2.get('correction_seq')}")

# ---------------------------------------------------------------------------
# 3. DC-30 concurrency: close year vs concurrent ORIGINAL inserts
# ---------------------------------------------------------------------------
b30 = h.clone_branch("DC30")
p30 = h.clone_party("DC30")
c30 = h.clone_contract("DC30", owner_party_id=p30)
h.sql(
    "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
    "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, entry_kind, "
    "management_contract_id, owner_party_id, statutory_items, "
    "source_event_ref, recorded_by, terms_version_id) VALUES "
    f"(1, {b30}, 2025, {b30}, 2025, 'ORIGINAL', {c30}, {p30}, "
    f"'{h.sql_escape(json.dumps(FULL_ITEMS, ensure_ascii=False))}', "
    f"'INIT-DC30-{uuid.uuid4().hex[:8]}', 3, {terms_for_br(c30, p30)})")
s_p30, cl30 = finance.call("POST", f"{h.G104}/book-closures/prepare", {
    "branch_id": b30,
    "fiscal_year": 2025,
})
h.require("BR-M15 setup DC-30 prepare", s_p30 == 201, f"{s_p30} {cl30}")

barrier30 = threading.Barrier(2)
close_res30 = []
ins_res30 = []

def _closer_30():
    ex = h.guest()
    barrier30.wait()
    close_res30.append(ex.call("POST", f"{h.G104}/book-closures/{cl30['id']}/close", {}))

def _inserter_30():
    fn = h.demo(3)
    barrier30.wait()
    for i in range(10):
        st, bd = fn.call("POST", f"{h.G104}/book-entries", {
            "recorded_branch_id": b30,
            "recorded_fiscal_year": 2025,
            "entry_kind": "ORIGINAL",
            "management_contract_id": c30,
            "owner_party_id": p30,
            "statutory_items": dict(FULL_ITEMS, seq=i),
            "source_event_ref": f"RACE-DC30-{i}-{uuid.uuid4().hex[:8]}",
        })
        ins_res30.append((st, bd))

tc1 = threading.Thread(target=_closer_30)
tc2 = threading.Thread(target=_inserter_30)
tc1.start()
tc2.start()
tc1.join(timeout=h.THREAD_JOIN_TIMEOUT)
tc2.join(timeout=h.THREAD_JOIN_TIMEOUT)
h.check("DC-30 threads finished within timeout (COV08-M04)",
        not tc1.is_alive() and not tc2.is_alive())

s_after30, _ = finance.call("POST", f"{h.G104}/book-entries", {
    "recorded_branch_id": b30,
    "recorded_fiscal_year": 2025,
    "entry_kind": "ORIGINAL",
    "management_contract_id": c30,
    "owner_party_id": p30,
    "statutory_items": dict(FULL_ITEMS),
    "terms_version_id": terms_for_br(c30, p30),
    "source_event_ref": f"POST-DC30-{uuid.uuid4().hex[:8]}",
})
late_orig = int(h.sql(f"""
    SELECT COUNT(*) FROM statutory_book_entries e
    JOIN statutory_book_closures c ON c.id={cl30['id']}
    WHERE e.tenant_id=1 AND e.recorded_branch_id={b30}
      AND e.recorded_fiscal_year=2025 AND e.entry_kind='ORIGINAL'
      AND e.created_at > c.updated_at
"""))
h.check("DC-30 concurrent book close vs ORIGINAL inserts: no ORIGINAL inserted after close",
        close_res30[0][0] == 200
        and close_res30[0][1]["status"] == "CLOSED"
        and s_after30 == 409
        and late_orig == 0
        and all(st in (409, 422) for st, _ in ins_res30),
        f"close={close_res30[0][0]} post={s_after30} late={late_orig} statuses={[r[0] for r in ins_res30]}")

# ---------------------------------------------------------------------------
# 4. Reports: S2-27, DC-03, DC-32, DC-34, DC-10/DC-35, DC-33, S2-26
# ---------------------------------------------------------------------------
# S2-27: leap year 2024-02-29 5 periods match spec 10.7 exactly
s_per27, per27 = manager.call("GET", f"{h.G104}/reports/periods?start_date=2024-02-29&count=5")
got_27 = [(p["period_start"], p["period_end"]) for p in per27.get("periods", [])]
exp_27 = [
    ("2024-02-29", "2025-02-27"),
    ("2025-02-28", "2026-02-27"),
    ("2026-02-28", "2027-02-27"),
    ("2027-02-28", "2028-02-27"),
    ("2028-02-28", "2029-02-27"),
]
h.check("S2-27 periods for 2024-02-29 match spec 10.7 exactly",
        s_per27 == 200 and got_27 == exp_27, f"got={got_27}")

# DC-03 & DC-32: PERIODIC_REPORT lifecycle
p_rep = h.clone_party("DCREP")
c_rep = h.clone_contract("DCREP", owner_party_id=p_rep, extra_overrides={"start_date": "'2026-04-01'"})
s_pr, pr_res = manager.call("GET", f"{h.G104}/reports/periods?contract_id={c_rep}&count=1")
p0_s = pr_res["periods"][0]["period_start"]
p0_e = pr_res["periods"][0]["period_end"]
h.check("DC-03a GET /reports/periods returns [2026-04-01, 2027-03-31]",
        s_pr == 200 and (p0_s, p0_e) == ("2026-04-01", "2027-03-31"), str(pr_res))

# Report with UNRECORDED implementation item -> report-valid false
# SPEC-GAP: domain_g104 checks implementation_items UNRECORDED in GET /criteria/report-valid rather than blocking POST /instances/{id}/issue.
snap_unrec = h.build_snapshot_for_baseline(
    manager, "STATUTORY_REPORT", title="未記録項目テスト報告書",
    extra={"implementation_items": [{"item": "定期巡回", "status": "UNRECORDED"}]},
)
rep_unrec = h.create_and_issue_doc(
    manager, exec1, "PERIODIC_REPORT", rep_ver_id, c_rep, p_rep,
    content_snapshot=snap_unrec,
    subject_refs={"period_start": p0_s, "period_end": p0_e},
)
_, rv_unrec = manager.call("GET", f"{h.G104}/criteria/report-valid?instance_id={rep_unrec['id']}")
h.check("DC-03b report with UNRECORDED implementation item is report-valid=false",
        rv_unrec["valid"] is False, str(rv_unrec))

# Valid report instance -> deliver -> check DC-32 (no explanation -> report-valid false) -> explain -> true
snap_ok = h.build_snapshot_for_baseline(
    manager, "STATUTORY_REPORT", title="定期報告書",
    # RW-3 fixture alignment: implementation_items now cover the
    # independently resolved required set (classified baseline items).
    extra={"implementation_items": [
        {"item": "item1", "status": "DONE", "evidence_ref": S4A_EV_REF},
        {"item": "item2", "status": "DONE", "evidence_ref": S4A_EV_REF},
        {"item": "item3", "status": "DONE", "evidence_ref": S4A_EV_REF},
    ]},
)
rep_ok = h.create_and_issue_doc(
    manager, exec1, "PERIODIC_REPORT", rep_ver_id, c_rep, p_rep,
    content_snapshot=snap_ok,
    subject_refs={"period_start": p0_s, "period_end": p0_e},
)
s_drep, d_rep = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": rep_ok["id"],
    "method": "HAND",
    "destination_snapshot": {"party_id": p_rep, "address": "手交"},
    "execution_idempotency_key": f"dc03-hand-{uuid.uuid4().hex[:8]}",
})
h.require("BR-M15 setup DC-03 delivery", s_drep == 201 and d_rep["completed"] is True, f"{s_drep} {d_rep}")
# RW-3 fixture alignment: completion is the executor's receipt-bound
# event at execute time; no caller append is possible or needed.

_, rv_no_expl = manager.call("GET", f"{h.G104}/criteria/report-valid?instance_id={rep_ok['id']}")
h.check("DC-32 report issued+delivered without explanation -> report-valid=false",
        rv_no_expl["valid"] is False, str(rv_no_expl))

s_exrep, _ = manager.call("POST", f"{h.G104}/explanations", {
    "instance_id": rep_ok["id"],
    "delivery_id": d_rep["id"],
    "party_id": p_rep,
    "method": "IN_PERSON",
    # R4-05 fixture correction (disclosed): the explanation is placed
    # at the bound delivery's completion time instead of 2026-11-20,
    # which preceded that completion (post-hoc splice shape).
    "started_at": d_rep["events"][0]["occurred_at"],
    "ended_at": d_rep["events"][0]["occurred_at"],
    "outcome": "COMPLETED",
    "understanding_confirmed": True,
})
h.require("BR-M15 setup DC-03 explanation", s_exrep == 201, f"{s_exrep}")
_, rv_ok = manager.call("GET", f"{h.G104}/criteria/report-valid?instance_id={rep_ok['id']}")
_, rc_ok = manager.call(
    "GET", f"{h.G104}/criteria/report-complete?contract_id={c_rep}&period_start={p0_s}&period_end={p0_e}",
)
h.check("DC-03c report delivered+explained -> report-valid=true and report-complete=true",
        rv_ok["valid"] is True and rc_ok["complete"] is True, f"rv={rv_ok} rc={rc_ok}")

# DC-34: UNCLASSIFIED complaint in period -> blocks report gate & report-valid; exclude/classify clears
s_c1, cmp1 = manager.call("POST", "/api/rental/complaints", {
    "building_id": 1,
    "category": "NOISE",
    "urgency": "NORMAL",
    "description": "DC-34 未分類苦情",
    "assigned_user_id": 2,
    "received_at": "2026-06-01T01:00:00Z",
})
h.require("BR-M15 setup DC-34 complaint", s_c1 == 201, f"{s_c1} {cmp1}")
manager.call("POST", f"{h.G104}/complaints/{cmp1['id']}/classify", {
    "statutory_class": "UNCLASSIFIED",
    "classification_note": "契約紐付けのみ",
    "management_contract_id": c_rep,
    "occurred_at": "2026-06-01T00:00:00Z",
})
_, rset_blk = manager.call(
    "GET", f"{h.G104}/complaints/report-set?contract_id={c_rep}&period_start={p0_s}&period_end={p0_e}",
)
_, rv_blk = manager.call("GET", f"{h.G104}/criteria/report-valid?instance_id={rep_ok['id']}")
# SPEC-GAP: domain_g104 enforces complaint_gate at GET /criteria/report-valid and GET /complaints/report-set rather than blocking POST /instances/{id}/issue.
h.check("DC-34a UNCLASSIFIED complaint blocks report-set gate and report-valid=false",
        len(rset_blk["gate_blockers"]) >= 1 and rv_blk["valid"] is False,
        f"blockers={rset_blk['gate_blockers']} rv={rv_blk}")

s_excl, _ = exec1.call("POST", f"{h.G104}/complaints/{cmp1['id']}/exclude-from-report", {
    "contract_id": c_rep,
    "basis": "対象外苦情と判定",
})
_, rset_clr = manager.call(
    "GET", f"{h.G104}/complaints/report-set?contract_id={c_rep}&period_start={p0_s}&period_end={p0_e}",
)
_, rv_clr = manager.call("GET", f"{h.G104}/criteria/report-valid?instance_id={rep_ok['id']}")
h.check("DC-34b exclude-from-report clears gate_blockers and restores report-valid=true",
        s_excl == 201 and rset_clr["gate_blockers"] == [] and rv_clr["valid"] is True,
        f"excl={s_excl} blk={rset_clr['gate_blockers']} rv={rv_clr}")

# DC-10 / DC-35: complaints report-set (STATUTORY_TENANT only, carried_open vs new_in_period)
p_cmp = h.clone_party("DC35")
c_cmp = h.clone_contract("DC35", owner_party_id=p_cmp)
_, cmp_new = manager.call("POST", "/api/rental/complaints", {
    "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
    "description": "期間内新発生", "assigned_user_id": 2, "received_at": "2026-05-10T01:00:00Z",
})
manager.call("POST", f"{h.G104}/complaints/{cmp_new['id']}/classify", {
    "statutory_class": "STATUTORY_TENANT",
    "classification_note": "入居者法定苦情",
    "management_contract_id": c_cmp,
    "occurred_at": "2026-05-10T00:00:00Z",
})
manager.call("POST", f"{h.G104}/complaints/{cmp_new['id']}/actions", {
    "action_type": "RECEIVED",
    "occurred_at": "2026-05-10T01:00:00Z",
    "summary": "受付",
})

_, cmp_other = manager.call("POST", "/api/rental/complaints", {
    "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
    "description": "対象外サービス", "assigned_user_id": 2, "received_at": "2026-05-12T01:00:00Z",
})
manager.call("POST", f"{h.G104}/complaints/{cmp_other['id']}/classify", {
    "statutory_class": "OTHER_SERVICE",
    "classification_note": "管理業務外",
    "management_contract_id": c_cmp,
    "occurred_at": "2026-05-12T00:00:00Z",
})

_, cmp_car = manager.call("POST", "/api/rental/complaints", {
    "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
    "description": "前期繰越苦情", "assigned_user_id": 2, "received_at": "2026-02-01T01:00:00Z",
})
manager.call("POST", f"{h.G104}/complaints/{cmp_car['id']}/classify", {
    "statutory_class": "STATUTORY_TENANT",
    "classification_note": "前期未解決繰越",
    "management_contract_id": c_cmp,
    "occurred_at": "2026-02-01T00:00:00Z",
})
manager.call("POST", f"{h.G104}/complaints/{cmp_car['id']}/actions", {
    "action_type": "RECEIVED",
    "occurred_at": "2026-02-01T01:00:00Z",
    "summary": "前期受付",
})

_, rset35 = manager.call(
    "GET", f"{h.G104}/complaints/report-set?contract_id={c_cmp}&period_start=2026-04-01&period_end=2027-03-31",
)
new_ids = {r["id"] for r in rset35["new_in_period"]}
car_ids = {r["id"] for r in rset35["carried_open"]}
pop_ids = {r["id"] for r in rset35["population"]}
h.check("DC-10/DC-35 report-set counts STATUTORY_TENANT only and separates carried_open from new_in_period",
        cmp_new["id"] in new_ids
        and cmp_other["id"] not in pop_ids
        and cmp_car["id"] in car_ids
        and cmp_car["id"] not in new_ids,
        f"new={new_ids} car={car_ids} pop={pop_ids}")

# DC-33 & S2-26: half-year coverage + report-exemptions/determine without facts -> NOT_EXEMPT -> second half completes
p_half = h.clone_party("DC33")
c_half = h.clone_contract("DC33", owner_party_id=p_half, extra_overrides={"start_date": "'2026-04-01'"})

def _issue_deliver_explain_report(doc_type, v_id, cid, pid, ps, pe):
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title=f"{doc_type} ({ps}..{pe})",
        # RW-3 fixture alignment: cover the classified required set.
        extra={"implementation_items": [
            {"item": "item1", "status": "DONE", "evidence_ref": S4A_EV_REF},
            {"item": "item2", "status": "DONE", "evidence_ref": S4A_EV_REF},
            {"item": "item3", "status": "DONE", "evidence_ref": S4A_EV_REF},
        ]},
    )
    inst = h.create_and_issue_doc(
        manager, exec1, doc_type, v_id, cid, pid,
        content_snapshot=snap,
        subject_refs={"period_start": ps, "period_end": pe},
    )
    _, d = manager.call("POST", f"{h.G104}/deliveries/execute", {
        "instance_id": inst["id"],
        "method": "HAND",
        "destination_snapshot": {"party_id": pid, "address": "手交"},
        "execution_idempotency_key": f"rep-{inst['id']}-{uuid.uuid4().hex[:8]}",
    })
    # RW-3 fixture alignment: the executor's receipt-bound event at
    # execute time completes the delivery (d["completed"] is True).
    manager.call("POST", f"{h.G104}/explanations", {
        "instance_id": inst["id"],
        "delivery_id": d["id"],
        "party_id": pid,
        "method": "IN_PERSON",
        # R4-05 fixture correction (disclosed): explanation at the
        # bound delivery's completion time (was 2026-11-20, before
        # that completion -- post-hoc splice shape).
        "started_at": d["events"][0]["occurred_at"],
        "ended_at": d["events"][0]["occurred_at"],
        "outcome": "COMPLETED",
        "understanding_confirmed": True,
    })
    return inst

_issue_deliver_explain_report("PERIODIC_REPORT", rep_ver_id, c_half, p_half, "2026-04-01", "2026-09-30")
_, rc_half = manager.call(
    "GET", f"{h.G104}/criteria/report-complete?contract_id={c_half}&period_start=2026-04-01&period_end=2027-03-31",
)
s_det_no, det_no = exec1.call("POST", f"{h.G104}/report-exemptions/determine", {
    "contract_id": c_half,
    "applicable_period": "2026-04-01..2027-03-31",
    "basis_evidence": "更新事実未確認",
})
h.check("DC-33 half-period report -> report-complete=false and exemption determine without facts -> NOT_EXEMPT",
        rc_half["complete"] is False
        and s_det_no == 201 and det_no["determination"] == "NOT_EXEMPT",
        f"rc={rc_half} det={det_no}")

_issue_deliver_explain_report("PERIODIC_REPORT", rep_ver_id, c_half, p_half, "2026-10-01", "2027-03-31")
_, rc_full = manager.call(
    "GET", f"{h.G104}/criteria/report-complete?contract_id={c_half}&period_start=2026-04-01&period_end=2027-03-31",
)
h.check("S2-26 two half-year reports complete full year",
        rc_full["complete"] is True and rc_full["gaps"] == [], str(rc_full))

# ---------------------------------------------------------------------------
# 5. DC-40: historical explanation HISTORY_UNKNOWN -> expl-compliant false
# ---------------------------------------------------------------------------
p40 = h.clone_party("DC40")
c40 = h.clone_contract("DC40", owner_party_id=p40)
s_h40, h40 = manager.call("POST", f"{h.G104}/historical-explanations", {
    "contract_id": c40,
    "history_status": "HISTORY_UNKNOWN",
})
_, ce40 = manager.call("POST", f"{h.G104}/conclusion-events", {
    "contract_id": c40,
    "event_kind": "INITIAL",
    "fact_at": "2026-11-01T00:00:00Z",
    "source": "MIGRATION",
})
_, comp40 = manager.call(
    "GET", f"{h.G104}/criteria/expl-compliant?contract_id={c40}&conclusion_event_id={ce40['id']}",
)
h.check("DC-40 HISTORY_UNKNOWN recorded -> expl-compliant=false",
        s_h40 == 201 and h40["history_status"] == "HISTORY_UNKNOWN" and comp40["compliant"] is False,
        f"h40={h40} comp={comp40}")

# ---------------------------------------------------------------------------
# 6. DC-02 / DC-24 / DC-25 / DC-26: change determination, ready, proposed_hash, conclusion duty
# ---------------------------------------------------------------------------
p_chg = h.clone_party("DCCHG")
c_chg = h.clone_contract("DCCHG", owner_party_id=p_chg)
s_cd, cd = manager.call("POST", f"{h.G104}/change-determinations", {
    "amendment_ref": "AMD-DC24",
    "contract_id": c_chg,
    "mode": "DELTA",
    "changed_items": ["item2"],
    "basis": "管理報酬率の変更",
})
h.require("BR-M15 setup DC-24 change-determination", s_cd == 201, f"{s_cd} {cd}")
s_cdc, cd_conf = exec1.call("POST", f"{h.G104}/change-determinations/{cd['id']}/confirm", {})
h.require("BR-M15 setup DC-24 confirm", s_cdc == 200 and cd_conf["basis"]["confirmed_by_executive"] is True, f"{s_cdc} {cd_conf}")

snap_chg = {
    "title": "変更重要事項説明書",
    "changed_items": ["item2"],
    "proposed_terms_hash": "HASH-AMD-V1",
    "items": {"item2": {"value_state": "SET", "value": "月額賃料の6%"}},
}
inst_chg = h.create_and_issue_doc(
    manager, exec1, "EXPLANATION_CHANGE", expl_chg_ver_id, c_chg, p_chg,
    applicability_mode="DELTA",
    content_snapshot=snap_chg,
)
_, d_chg = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst_chg["id"],
    "method": "HAND",
    "destination_snapshot": {"party_id": p_chg, "address": "手交"},
    "execution_idempotency_key": f"dc24-hand-{uuid.uuid4().hex[:8]}",
})
# RW-3 fixture alignment: executor completion at execute time (above).
manager.call("POST", f"{h.G104}/explanations", {
    "instance_id": inst_chg["id"],
    "delivery_id": d_chg["id"],
    "party_id": p_chg,
    "method": "IN_PERSON",
    "started_at": d_chg["events"][0]["occurred_at"],
    "ended_at": d_chg["events"][0]["occurred_at"],
    "outcome": "COMPLETED",
    "understanding_confirmed": True,
})

_, rdy_v1 = manager.call("GET", f"{h.G104}/criteria/expl-ready?contract_id={c_chg}&proposed_hash=HASH-AMD-V1")
_, rdy_v2 = manager.call("GET", f"{h.G104}/criteria/expl-ready?contract_id={c_chg}&proposed_hash=HASH-AMD-V2")
h.check("DC-02/DC-24/DC-26 change DELTA expl-ready=true for matching proposed_hash, false after hash change",
        rdy_v1["ready"] is True and rdy_v2["ready"] is False, f"v1={rdy_v1} v2={rdy_v2}")

# Conclusion event CHANGE creates duty
_, ce_chg = manager.call("POST", f"{h.G104}/conclusion-events", {
    "contract_id": c_chg,
    "event_kind": "CHANGE",
    "fact_at": "2026-11-25T05:00:00Z",
    "source": "MANUAL",
    "source_ref": "AMD-DC24",
})
_, duty_before = manager.call("GET", f"{h.G104}/criteria/conclusion-duty?conclusion_event_id={ce_chg['id']}")
inst_concl = h.create_and_issue_doc(
    manager, exec1, "CONCLUSION_CHANGE", concl_chg_ver_id, c_chg, p_chg,
    business_root_key=f"CONCL:{ce_chg['id']}", source_event_id=str(ce_chg["id"]),
)
_, duty_issued = manager.call("GET", f"{h.G104}/criteria/conclusion-duty?conclusion_event_id={ce_chg['id']}")
manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": inst_concl["id"],
    "method": "HAND",
    "destination_snapshot": {"party_id": p_chg, "address": "手交"},
    "execution_idempotency_key": f"dc25-hand-{uuid.uuid4().hex[:8]}",
})
# RW-3 fixture alignment: executor completion at execute time (above).
_, duty_after = manager.call("GET", f"{h.G104}/criteria/conclusion-duty?conclusion_event_id={ce_chg['id']}")
h.check("DC-25 conclusion-duty tracks CHANGE event: exists false -> true after CONCL instance -> complete after delivery",
        duty_before["exists"] is False
        and duty_issued["exists"] is True and duty_issued["issued"] is True and duty_issued["delivered"] is False
        and duty_after["complete"] is True,
        f"before={duty_before} issued={duty_issued} after={duty_after}")

# ---------------------------------------------------------------------------
# 7. DC-27: exemption with Rule 30 item 6 requires entrustor_category 1..4
# ---------------------------------------------------------------------------
s_ex6_no, _ = manager.call("POST", f"{h.G104}/exemptions", {
    "party_id": p_chg,
    "legal_basis": "RULE30-6",
    "qualification_evidence": "特定委託者資格証明書",
})
s_ex6_ok, ex6 = manager.call("POST", f"{h.G104}/exemptions", {
    "party_id": p_chg,
    "legal_basis": "RULE30-6",
    "entrustor_category": 2,
    "qualification_evidence": "特定委託者（2号）資格証明書",
})
s_ex6_conf, ex6_conf = exec1.call("POST", f"{h.G104}/exemptions/{ex6['id']}/confirm", {})
h.check("DC-27 Rule 30 item 6 without entrustor_category rejected (422); with category 2 created & confirmed",
        s_ex6_no == 422 and s_ex6_ok == 201 and s_ex6_conf == 200 and ex6_conf["status"] == "CONFIRMED",
        f"no={s_ex6_no} ok={s_ex6_ok} conf={s_ex6_conf}")

# ---------------------------------------------------------------------------
# 8. DC-04: renewal exemption & final report obligation
# ---------------------------------------------------------------------------
# SPEC-GAP: domain_g104 has no dedicated termination-triggered final-report obligation generator endpoint;
# final report obligations are modeled via FINAL_REPORT instances, /reports/periods, and /report-exemptions/determine.
p04 = h.clone_party("DC04")
c04 = h.clone_contract("DC04", owner_party_id=p04, extra_overrides={"start_date": "'2025-11-01'"})
_, ce04_ren = manager.call("POST", f"{h.G104}/conclusion-events", {
    "contract_id": c04,
    "event_kind": "RENEWAL",
    "fact_at": "2026-11-01T00:00:00Z",
    "source": "MANUAL",
})
_, det04_miss = exec1.call("POST", f"{h.G104}/report-exemptions/determine", {
    "contract_id": c04,
    "applicable_period": "2025-11-01..2026-10-31",
    "basis_evidence": "更新前連続報告未了確認",
})
_issue_deliver_explain_report("PERIODIC_REPORT", rep_ver_id, c04, p04, "2025-11-01", "2026-10-31")
_, det04_ok = exec1.call("POST", f"{h.G104}/report-exemptions/determine", {
    "contract_id": c04,
    "applicable_period": "2025-11-01..2026-10-31",
    "basis_evidence": "更新前1年間の連続報告完了確認",
})
fin_rep = _issue_deliver_explain_report("FINAL_REPORT", fin_rep_ver_id, c04, p04, "2026-11-01", "2026-11-30")
_, rv_fin = manager.call("GET", f"{h.G104}/criteria/report-valid?instance_id={fin_rep['id']}")
# S4B alignment (Q1 ruling B, DC04_ALIGNMENT: AUTHORIZED): the report below
# is issued/delivered/explained only AFTER the 2026-11-01 renewal (at the
# 2026-11-30 faketime), so the frozen proposition is: late fulfillment
# completes the existing report obligation (report-complete=true) but does
# NOT retroactively create the exemption; the pre-renewal half
# (NOT_EXEMPT when reports missing) is unchanged.
_, rc04_full = manager.call(
    "GET", f"{h.G104}/criteria/report-complete?contract_id={c04}&period_start=2025-11-01&period_end=2026-10-31")
h.check("DC-04 (S4B aligned) renewal exemption NOT_EXEMPT when reports missing -> still NOT_EXEMPT when the report is completed only after renewal (late fulfillment completes the obligation, exemption not retroactively created); FINAL_REPORT valid",
        det04_miss["determination"] == "NOT_EXEMPT"
        and det04_ok["determination"] == "NOT_EXEMPT"
        and rc04_full["complete"] is True
        and rv_fin["valid"] is True,
        f"miss={det04_miss['determination']} ok={det04_ok['determination']} rc={rc04_full} fin={rv_fin}")


# ---------------------------------------------------------------------------
# 7. S5-H4 COV09 strengthening (book_report side)
# ---------------------------------------------------------------------------
import hashlib as _hashlib

def _canon_sha(value):
    return _hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, default=str,
    ).encode("utf-8")).hexdigest()

# COV09-M01: fiscal years that already exist are verified for their
# COMPLETE start/end dates (baseline FY-01a/b passed unconditionally
# on the pre-existing branch).
_, fys_now = finance.call("GET", f"{h.G104}/fiscal-years")
fy_map = {int(f["fiscal_year"]): f for f in fys_now}
h.check("BR-M01 pre-existing fiscal years carry complete start/end dates",
        fy_map.get(2026, {}).get("start_date") == "2026-04-01"
        and fy_map.get(2026, {}).get("end_date") == "2027-03-31"
        and fy_map.get(2027, {}).get("start_date") == "2027-04-01"
        and fy_map.get(2027, {}).get("end_date") == "2028-03-31",
        f"fy2026={fy_map.get(2026)} fy2027={fy_map.get(2027)}")

# COV09-M02 (disposition-2 MUSTFIX): DC-29 must rest on a REAL branch
# transfer fact (spec 9.1 M-80): a G1-02 BRANCH amendment on the
# contract, confirmed, changes the contract branch; the receiving
# branch then records a TRANSFER_IN:<amendment_id> book row citing the
# origin branch/row, and the origin branch rows remain.
bx_old = h.clone_branch("M02OLD")
bx_new = h.clone_branch("M02NEW")
px = h.clone_party("M02")
cx = h.clone_contract("M02", owner_party_id=px,
                      extra_overrides={"branch_id": str(bx_old),
                                       "start_date": "'2025-10-01'"})
s_eo, e_old = finance.call("POST", f"{h.G104}/book-entries", {
    "recorded_branch_id": bx_old,
    "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL",
    "management_contract_id": cx,
    "owner_party_id": px,
    "statutory_items": dict(FULL_ITEMS),
    "terms_version_id": terms_for_br(cx, px),
    "source_event_ref": f"ORIG-M02-{uuid.uuid4().hex[:8]}",
})
h.require("BR-M02 setup origin entry", s_eo == 201, f"{s_eo} {e_old}")
s_amd, amd = manager.call(
    "POST", f"/api/rental/g102/management-contracts/{cx}/amendments", {
        "change_type": "BRANCH", "changes": {"branch_id": bx_new},
        "reason": "営業所移管", "effective_date": "2026-10-01"})
h.require("BR-M02 setup BRANCH amendment", s_amd == 201, f"{s_amd} {amd}")
s_amc, amd_conf = exec1.call(
    "POST", f"/api/rental/g102/management-contract-amendments/{amd['id']}/confirm", {})
branch_after = int(h.sql(
    f"SELECT branch_id FROM management_contracts WHERE id={cx}"))
ti_terms_id = int(h.sql(
    f"SELECT id FROM contract_terms_versions WHERE contract_id={cx} "
    "ORDER BY terms_version DESC LIMIT 1"))
s_ti, e_ti = finance.call("POST", f"{h.G104}/book-entries", {
    "recorded_branch_id": bx_new,
    "recorded_fiscal_year": 2026,
    "entry_kind": "ORIGINAL",
    "management_contract_id": cx,
    "owner_party_id": px,
    "statutory_items": dict(FULL_ITEMS, transferred_from=bx_old),
    "terms_version_id": ti_terms_id,
    "source_event_ref": f"TRANSFER_IN:{amd['id']}",
})
_, rows_old_after = finance.call(
    "GET", f"{h.G104}/book-entries?branch_id={bx_old}&fiscal_year=2026&management_contract_id={cx}")
_, rows_new_after = finance.call(
    "GET", f"{h.G104}/book-entries?branch_id={bx_new}&fiscal_year=2026&management_contract_id={cx}")
h.check("BR-M02 real BRANCH amendment (M-80) drives TRANSFER_IN row; origin rows preserved",
        s_amc == 200 and branch_after == bx_new
        and s_ti == 201
        and any(r["id"] == e_old["id"] for r in rows_old_after)
        and any(r["source_event_ref"] == f"TRANSFER_IN:{amd['id']}" for r in rows_new_after),
        f"confirm={s_amc} branch={branch_after}->{bx_new} ti={s_ti} {e_ti} "
        f"old_rows={[r['id'] for r in rows_old_after]} new_refs={[r['source_event_ref'] for r in rows_new_after]}")

# COV09-M03: correction/book confirmations must come from the
# executive's own authenticated session. A finance creation attempt
# without any confirm is rejected; a manager-session confirm attempt
# does NOT enable creation; a payload-carried self-declared
# confirmed_by does not substitute for the executive session either.
pm03 = h.clone_party("M03")
cm03 = h.clone_contract("M03", owner_party_id=pm03)
bm03 = h.clone_branch("M03")
h.sql(
    "INSERT INTO statutory_book_entries (tenant_id, recorded_branch_id, "
    "recorded_fiscal_year, origin_branch_id, origin_fiscal_year, entry_kind, "
    "management_contract_id, owner_party_id, statutory_items, "
    "source_event_ref, recorded_by) VALUES "
    f"(1, {bm03}, 2026, {bm03}, 2026, 'ORIGINAL', {cm03}, {pm03}, "
    f"'{h.sql_escape(json.dumps(FULL_ITEMS, ensure_ascii=False))}', "
    f"'SEED-M03-{uuid.uuid4().hex[:8]}', 3)")
m03_target = int(h.sql(
    "SELECT id FROM statutory_book_entries WHERE tenant_id=1 "
    f"AND management_contract_id={cm03} ORDER BY id DESC LIMIT 1"))
m03_payload = {
    "recorded_branch_id": bm03,
    "recorded_fiscal_year": 2026,
    "entry_kind": "CORRECTION",
    "corrects_entry_id": m03_target,
    "management_contract_id": cm03,
    "owner_party_id": pm03,
    "terms_version_id": fee_doc(cm03, pm03, 96, 51000),
    "statutory_items": dict(FULL_ITEMS, 報酬の額=51000),
    "source_event_ref": f"CORR-M03-{uuid.uuid4().hex[:8]}",
    "correction_reason": "M03訂正",
    "correction_event_ref": f"CEV-M03-{uuid.uuid4().hex[:8]}",
}
s_no_conf, b_no_conf = finance.call("POST", f"{h.G104}/book-entries", m03_payload)
manager.call("POST", f"{h.G104}/book-entries/confirm", m03_payload)
s_mgr_conf, b_mgr_conf = finance.call("POST", f"{h.G104}/book-entries", m03_payload)
exec1.call("POST", f"{h.G104}/book-entries/confirm", m03_payload)
s_conf_ok, e_conf_ok = finance.call("POST", f"{h.G104}/book-entries", m03_payload)
# A confirm whose payload carries a self-declared confirmed_by binds
# DIFFERENT content, so it cannot enable creation of the clean
# payload: the confirmation is bound to the exact confirmed content
# and to the executive session, never to a caller-declared name.
m03_payload2 = dict(m03_payload,
                    statutory_items=dict(FULL_ITEMS, 報酬の額=52000),
                    terms_version_id=fee_doc(cm03, pm03, 97, 52000),
                    source_event_ref=f"CORR-M03B-{uuid.uuid4().hex[:8]}",
                    correction_event_ref=f"CEV-M03B-{uuid.uuid4().hex[:8]}")
exec1.call("POST", f"{h.G104}/book-entries/confirm",
           dict(m03_payload2, confirmed_by=999999))
s_spoof, b_spoof = finance.call("POST", f"{h.G104}/book-entries", m03_payload2)
h.check("BR-M03 correction confirm requires executive session; no-confirm and manager confirm rejected, self-declared confirmed_by does not enable creation",
        s_no_conf in (409, 422) and s_mgr_conf in (409, 422)
        and s_conf_ok == 201 and s_spoof in (409, 422),
        f"no_confirm={s_no_conf} after_manager_confirm={s_mgr_conf} after_exec_confirm={s_conf_ok} spoof_confirm_create={s_spoof} {b_spoof}")

# COV09-M04 (from COV03-M06): final closure of a fiscal year that has
# not ended yet is rejected and the closure stays PREPARED.
bm04 = h.clone_branch("M04")
s_p04, cl04 = finance.call("POST", f"{h.G104}/book-closures/prepare", {
    "branch_id": bm04, "fiscal_year": 2026})
h.require("BR-M04 setup prepare FY2026", s_p04 == 201, f"{s_p04} {cl04}")
s_c04, b_c04 = exec1.call("POST", f"{h.G104}/book-closures/{cl04['id']}/close", {})
_, cl04_after = finance.call("GET", f"{h.G104}/book-closures/{cl04['id']}")
h.check("BR-M04 early final closure of un-ended FY2026 rejected; closure stays PREPARED",
        s_c04 in (409, 422) and cl04_after["status"] == "PREPARED",
        f"close={s_c04} {b_c04} after={cl04_after.get('status')}")

# COV09-M05: independently recompute the FY2025 closure's
# original_set_hash from the recorded rows and verify the actual
# export file bytes against the stored export_hash.
_, rows_c26 = finance.call(
    "GET", f"{h.G104}/book-entries?branch_id={b28}&fiscal_year=2025")
orig_canon = [
    [int(r["id"]), r["source_event_ref"], r["entry_kind"], r["statutory_items"]]
    for r in sorted(rows_c26, key=lambda x: int(x["id"]))
    if r["entry_kind"] in ("ORIGINAL", "CHANGE")
]
recomputed_hash = _canon_sha(orig_canon)
export_ok = h.verify_stored_file_bytes(cl26_closed["export_file_id"])[0]
_, export_bytes = h.read_stored_file_bytes(cl26_closed["export_file_id"])
export_digest = _hashlib.sha256(export_bytes).hexdigest() if export_bytes else None
h.check("BR-M05 original_set_hash independently recomputed; export file bytes match export_hash",
        recomputed_hash == orig_hash
        and export_ok
        and export_digest == cl26_closed.get("export_hash"),
        f"recomputed={recomputed_hash} stored={orig_hash} export_ok={export_ok} "
        f"digest={export_digest} export_hash={cl26_closed.get('export_hash')}")

# COV09-M06: DC-30 closure set consistency -- recompute the raced
# closure's original_set_hash from its committed rows; the committed
# set must equal the recomputation (no late ORIGINAL slipped in).
_, cl30_now = finance.call("GET", f"{h.G104}/book-closures/{cl30['id']}")
_, rows_c30 = finance.call(
    "GET", f"{h.G104}/book-entries?branch_id={b30}&fiscal_year=2025")
canon30 = [
    [int(r["id"]), r["source_event_ref"], r["entry_kind"], r["statutory_items"]]
    for r in sorted(rows_c30, key=lambda x: int(x["id"]))
    if r["entry_kind"] in ("ORIGINAL", "CHANGE")
]
h.check("BR-M06 DC-30 closure set hash recomputes exactly from committed rows; all 10 race attempts individually rejected",
        cl30_now["status"] == "CLOSED"
        and _canon_sha(canon30) == cl30_now["original_set_hash"]
        and len(ins_res30) == 10
        and all(st in (409, 422) for st, _ in ins_res30),
        f"closure_hash={cl30_now.get('original_set_hash')} recomputed={_canon_sha(canon30)} attempts={[r[0] for r in ins_res30]}")

# COV09-M07: UNRECORDED isolated -- a twin report identical to a
# fully valid one except ONE implementation item flipped to
# UNRECORDED (delivered + explained the same way) must be invalid
# with a reason naming that item.
p_m07 = h.clone_party("M07")
c_m07 = h.clone_contract("M07", owner_party_id=p_m07,
                         extra_overrides={"start_date": "'2026-04-01'"})
good07 = _issue_deliver_explain_report(
    "PERIODIC_REPORT", rep_ver_id, c_m07, p_m07, "2026-04-01", "2027-03-31")
_, rv_good07 = manager.call(
    "GET", f"{h.G104}/criteria/report-valid?instance_id={good07['id']}")
snap_unrec07 = h.build_snapshot_for_baseline(
    manager, "STATUTORY_REPORT", title="M07 未記録分離",
    extra={"implementation_items": [
        {"item": "item1", "status": "UNRECORDED"},
        {"item": "item2", "status": "DONE", "evidence_ref": S4A_EV_REF},
        {"item": "item3", "status": "DONE", "evidence_ref": S4A_EV_REF},
    ]})
bad07 = h.create_and_issue_doc(
    manager, exec1, "PERIODIC_REPORT", rep_ver_id, c_m07, p_m07,
    content_snapshot=snap_unrec07,
    subject_refs={"period_start": "2026-04-01", "period_end": "2027-03-31"})
s_d07, d07 = manager.call("POST", f"{h.G104}/deliveries/execute", {
    "instance_id": bad07["id"], "method": "HAND",
    "destination_snapshot": {"party_id": p_m07, "address": "手交"},
    "execution_idempotency_key": f"m07-{uuid.uuid4().hex[:8]}"})
h.require("BR-M07 setup twin delivery", s_d07 == 201 and d07["completed"] is True,
          f"{s_d07} {d07}")
manager.call("POST", f"{h.G104}/explanations", {
    "instance_id": bad07["id"], "delivery_id": d07["id"], "party_id": p_m07,
    "method": "IN_PERSON",
    "started_at": d07["events"][0]["occurred_at"],
    "ended_at": d07["events"][0]["occurred_at"],
    "outcome": "COMPLETED", "understanding_confirmed": True})
_, rv_bad07 = manager.call(
    "GET", f"{h.G104}/criteria/report-valid?instance_id={bad07['id']}")
reasons07 = " ".join(rv_bad07.get("reasons", []))
h.check("BR-M07 UNRECORDED isolated: valid twin passes, UNRECORDED twin invalid with item-named reason",
        rv_good07["valid"] is True
        and rv_bad07["valid"] is False
        and ("item1" in reasons07 or "UNRECORDED" in reasons07 or "未記録" in reasons07),
        f"good={rv_good07} bad={rv_bad07}")

# COV09-M08: half-year stage -- after only the first half report,
# complete=false with the gap EXACTLY the second half and the first
# report the sole contributor; after the second half, complete=true
# with both contributing.
p_m08 = h.clone_party("M08")
c_m08 = h.clone_contract("M08", owner_party_id=p_m08,
                         extra_overrides={"start_date": "'2026-04-01'"})
h1_m08 = _issue_deliver_explain_report(
    "PERIODIC_REPORT", rep_ver_id, c_m08, p_m08, "2026-04-01", "2026-09-30")
_, rc_m08_half = manager.call(
    "GET", f"{h.G104}/criteria/report-complete?contract_id={c_m08}&period_start=2026-04-01&period_end=2027-03-31")
h2_m08 = _issue_deliver_explain_report(
    "PERIODIC_REPORT", rep_ver_id, c_m08, p_m08, "2026-10-01", "2027-03-31")
_, rc_m08_full = manager.call(
    "GET", f"{h.G104}/criteria/report-complete?contract_id={c_m08}&period_start=2026-04-01&period_end=2027-03-31")
h.check("BR-M08 half-year stage: exact second-half gap and sole contributor, then full coverage",
        rc_m08_half["complete"] is False
        and rc_m08_half["gaps"] == [{"start": "2026-10-01", "end": "2027-03-31"}]
        and rc_m08_half["contributing_report_ids"] == [h1_m08["id"]]
        and rc_m08_full["complete"] is True
        and rc_m08_full["contributing_report_ids"] == [h1_m08["id"], h2_m08["id"]],
        f"half={rc_m08_half} full={rc_m08_full}")

# COV09-M10: the final-report obligation is DERIVED from the actual
# termination fact (contract ENDED with end_date): reconcile first
# shows MISSING_FINAL_REPORT; a valid FINAL_REPORT covering the final
# period discharges it.
p_m10 = h.clone_party("M10")
c_m10 = h.clone_contract("M10", owner_party_id=p_m10, extra_overrides={
    "start_date": "'2025-10-01'", "status": "'ENDED'",
    "end_date": "'2026-09-30'"})
s_rec10, rec10_before = manager.call(
    "POST", f"{h.G104}/reconcile/obligations", {"contract_id": c_m10})
gaps10_before = [g for g in rec10_before.get("gaps", [])
                 if g.get("contract_id") == c_m10
                 and g.get("kind") == "MISSING_FINAL_REPORT"]
fin10 = _issue_deliver_explain_report(
    "FINAL_REPORT", fin_rep_ver_id, c_m10, p_m10, "2025-10-01", "2026-09-30")
_, rv_fin10 = manager.call(
    "GET", f"{h.G104}/criteria/report-valid?instance_id={fin10['id']}")
s_rec10b, rec10_after = manager.call(
    "POST", f"{h.G104}/reconcile/obligations", {"contract_id": c_m10})
gaps10_after = [g for g in rec10_after.get("gaps", [])
                if g.get("contract_id") == c_m10
                and g.get("kind") == "MISSING_FINAL_REPORT"]
h.check("BR-M10 termination fact derives MISSING_FINAL_REPORT; valid FINAL_REPORT discharges it",
        s_rec10 == 200 and len(gaps10_before) == 1
        and gaps10_before[0].get("termination_date") == "2026-09-30"
        and rv_fin10["valid"] is True
        and s_rec10b == 200 and gaps10_after == [],
        f"before={gaps10_before} fin_valid={rv_fin10} after={gaps10_after}")

# COV09-M16: the one-year contribution cap isolated -- a single
# report whose own period spans THREE years is itself Valid, yet it
# contributes nothing to report-complete; a one-year report on the
# same contract then completes exactly its year.
p_m16 = h.clone_party("M16")
c_m16 = h.clone_contract("M16", owner_party_id=p_m16,
                         extra_overrides={"start_date": "'2026-04-01'"})
long16 = _issue_deliver_explain_report(
    "PERIODIC_REPORT", rep_ver_id, c_m16, p_m16, "2026-04-01", "2029-03-31")
_, rv_long16 = manager.call(
    "GET", f"{h.G104}/criteria/report-valid?instance_id={long16['id']}")
_, rc_m16_long = manager.call(
    "GET", f"{h.G104}/criteria/report-complete?contract_id={c_m16}&period_start=2026-04-01&period_end=2027-03-31")
yr16 = _issue_deliver_explain_report(
    "PERIODIC_REPORT", rep_ver_id, c_m16, p_m16, "2026-04-01", "2027-03-31")
_, rc_m16_yr = manager.call(
    "GET", f"{h.G104}/criteria/report-complete?contract_id={c_m16}&period_start=2026-04-01&period_end=2027-03-31")
h.check("BR-M16 over-long report is Valid itself but contributes nothing (1-year cap); one-year report completes",
        rv_long16["valid"] is True
        and rc_m16_long["complete"] is False
        and rc_m16_long["contributing_report_ids"] == []
        and long16["id"] in rc_m16_long["all_valid_report_ids"]
        and rc_m16_yr["complete"] is True
        and rc_m16_yr["contributing_report_ids"] == [yr16["id"]],
        f"rv_long={rv_long16} rc_long={rc_m16_long} rc_yr={rc_m16_yr}")

# COV09-M09: already aligned in Stage 4 (Q1=B) -- regression kept by
# DC-04 above; no new case in this package (see verify file).

h.finish()
