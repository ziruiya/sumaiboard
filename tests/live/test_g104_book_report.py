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
    assert s25 == 201, (s25, fy25)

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
assert s == 201, (s, e28)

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
assert s_ps == 201, (s_ps, cl_self)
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
assert s_prep == 201, (s_prep, cl26)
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
assert s_p30 == 201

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
tc1.join()
tc2.join()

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
assert s_drep == 201 and d_rep["completed"] is True, (s_drep, d_rep)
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
assert s_exrep == 201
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
assert s_c1 == 201, (s_c1, cmp1)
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
assert s_cd == 201, (s_cd, cd)
s_cdc, cd_conf = exec1.call("POST", f"{h.G104}/change-determinations/{cd['id']}/confirm", {})
assert s_cdc == 200 and cd_conf["basis"]["confirmed_by_executive"] is True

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

h.finish()
