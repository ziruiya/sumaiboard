"""G1-04 Stage 4 package A (FIX-D-A) behaviour suite.

Verifies the frozen package-A propositions (GPT verdict
SUMAIBOARD-G1-04-STAGE4-PRECONSTRUCTION-20261209, sections 4.1/Q5/Q6):
- COV03-M12: undeterminable report period => no required-set derivation,
  Valid=false with reasons, no report_required_sets row persisted.
- COV03-M13: NOT_IMPLEMENTED needs a non-blank explanation;
  NOT_APPLICABLE needs a verifiable fact reference (free text alone is
  not a credible basis) and must not contradict derived facts.
- Q5: IMPLEMENTED/DONE items need a valid reference to the
  corresponding implementation fact.
- COV03-M17: report-complete distinguishes all-valid reports,
  contributing reports, contribution intervals (per-report mapping)
  and uncovered gap intervals.
- M23-F1: money derivation consumes only DETERMINED G1-03 facts --
  settlements only when FINALIZED; fee accruals under the G1-03
  fee_family validity rule (system rows count with approved_by=None,
  unapproved manual corrections do not, approved ones do). The s4prep
  observational assertion S4P-M23-OBS (DRAFT settlement derived money
  at the baseline) is converted here into the new correct-behaviour
  assertion S4A-N09-DRAFT.
"""
import os
import subprocess
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.BASE = os.environ.get("S4A_BASE", "http://127.0.0.1:18499")
h.APP_CONTAINER = os.environ.get("S4A_APP_CONTAINER", "g104s4a-app")
h.MYSQL_CONTAINER = os.environ.get("S4A_MYSQL_CONTAINER", "g104s4a-mysql")

_out = subprocess.run(["docker", "exec", h.APP_CONTAINER, "printenv",
                       "DEPLOYMENT_ID"], capture_output=True, text=True)
assert _out.stdout.strip() == os.environ.get("S4A_DEPLOYMENT_ID", "sumaiboard-g104s4a"), _out.stdout
assert h.sql("SELECT DATABASE()") == h.DB_NAME
print("s4a environment guard OK")

exec1 = h.guest()    # executive
manager = h.demo(2)  # manager

_, _, rep_ver_id = h.ensure_active_template(manager, exec1, "PERIODIC_REPORT")

EV_FILE_ID, _ = h.make_stored_file("s4a-evidence")
EV_REF = f"stored_file:{EV_FILE_ID}"
FEE_PLAN_ID = int(h.sql("SELECT id FROM fee_plans ORDER BY id LIMIT 1"))
USER_ID = int(h.sql("SELECT id FROM users ORDER BY id LIMIT 1"))

P_START, P_END = "2026-04-01", "2027-03-31"


def done_items():
    return [{"item": f"item{i}", "status": "DONE", "evidence_ref": EV_REF}
            for i in (1, 2, 3)]


def issue_report(cid, pid, ps, pe, items=None, subject_refs=None):
    if items is None:
        items = done_items()
    snap = h.build_snapshot_for_baseline(
        manager, "STATUTORY_REPORT", title=f"PERIODIC_REPORT ({ps}..{pe})",
        extra={"implementation_items": items})
    inst = h.create_and_issue_doc(
        manager, exec1, "PERIODIC_REPORT", rep_ver_id, cid, pid,
        content_snapshot=snap,
        subject_refs=({"period_start": ps, "period_end": pe}
                      if subject_refs is None else subject_refs))
    _, d = manager.call("POST", f"{h.G104}/deliveries/execute", {
        "instance_id": inst["id"],
        "method": "HAND",
        "destination_snapshot": {"party_id": pid, "address": "手交"},
        "execution_idempotency_key": f"rep-{inst['id']}-{uuid.uuid4().hex[:8]}",
    })
    manager.call("POST", f"{h.G104}/explanations", {
        "instance_id": inst["id"],
        "delivery_id": d["id"],
        "party_id": pid,
        "method": "IN_PERSON",
        "started_at": d["events"][0]["occurred_at"],
        "ended_at": d["events"][0]["occurred_at"],
        "outcome": "COMPLETED",
        "understanding_confirmed": True,
    })
    return inst


def valid(iid):
    _, rv = manager.call(
        "GET", f"{h.G104}/criteria/report-valid?instance_id={iid}")
    return rv


def complete(cid, ps, pe):
    _, rc = manager.call(
        "GET", f"{h.G104}/criteria/report-complete?contract_id={cid}"
               f"&period_start={ps}&period_end={pe}")
    return rc


def fresh(tag):
    p = h.clone_party(tag)
    c = h.clone_contract(tag, owner_party_id=p)
    return p, c


def insert_settlement(cid, month, status, code):
    h.sql(
        "INSERT INTO owner_settlements "
        "(tenant_id, settlement_code, management_contract_id, "
        " settlement_month, settlement_kind, cutoff_date, "
        " opening_available_balance, collected_income, management_fee, "
        " approved_expenses, adjustment_amount, payable_amount, "
        " closing_available_balance, outstanding_expense_balance, "
        " calculation_snapshot, status) "
        f"VALUES (1, '{code}', {cid}, '{month}', 'REGULAR', "
        f"'{month}', 0, 0, 0, 0, 0, 0, 0, 0, '{{}}', '{status}')")
    return int(h.sql(
        f"SELECT id FROM owner_settlements WHERE settlement_code='{code}'"))


def insert_accrual(cid, month, kind, key, approved_by, root_id=None):
    h.sql(
        "INSERT INTO management_fee_accruals "
        "(tenant_id, management_contract_id, period_month, posted_month, "
        " fee_item, accrual_kind, original_accrual_id, basis_type, "
        " basis_amount, basis_detail, contract_terms_version, fee_plan_id, "
        " fee_plan_version, rate_snapshot, tax_rate_snapshot, "
        " tax_inclusive_snapshot, included_charge_types_snapshot, "
        " rounding_snapshot, minimum_fee_snapshot, accrued_amount, "
        " tax_amount, idempotency_key, approved_by, status) "
        f"VALUES (1, {cid}, '{month}', '{month}', 'MANAGEMENT_FEE', "
        f"'{kind}', {root_id if root_id else 'NULL'}, 'MONTHLY', 0, '{{}}', "
        f"1, {FEE_PLAN_ID}, 1, '0.100000', '0.100000', 1, '[]', 'FLOOR', 0, "
        f"1000, 100, '{key}', "
        f"{approved_by if approved_by else 'NULL'}, 'ACCRUED')")
    return int(h.sql(
        "SELECT id FROM management_fee_accruals WHERE "
        f"idempotency_key='{key}'"))


# ------------------------------------------------------------ P00 control
p, c = fresh("S4AP00")
r = issue_report(c, p, P_START, P_END)
rv = valid(r["id"])
h.check("S4A-P00 control: report with fact-referenced DONE items is valid",
        rv["valid"] is True, str(rv))

# ------------------------------------------------------------ N01 (M12)
p, c = fresh("S4AN01")
r = issue_report(c, p, P_START, P_END, subject_refs={})
rv = valid(r["id"])
rs_rows = h.sql(
    f"SELECT COUNT(*) FROM report_required_sets WHERE instance_id={r['id']}")
h.check("S4A-N01 missing period: Valid=false with COV03-M12 reason and "
        "no report_required_sets row persisted (D-BASE-N06)",
        rv["valid"] is False
        and any("COV03-M12" in x for x in rv["reasons"])
        and rs_rows == "0",
        f"valid={rv} rs_rows={rs_rows}")

# ------------------------------------------------------------ N02 (M12)
p, c = fresh("S4AN02A")
r = issue_report(c, p, P_START, P_END,
                 subject_refs={"period_start": "2027-03-31",
                               "period_end": "2026-04-01"})
rv = valid(r["id"])
rs_rows = h.sql(
    f"SELECT COUNT(*) FROM report_required_sets WHERE instance_id={r['id']}")
h.check("S4A-N02a inverted period: no required set derived, Valid=false",
        rv["valid"] is False
        and any("COV03-M12" in x for x in rv["reasons"])
        and rs_rows == "0",
        f"valid={rv} rs_rows={rs_rows}")

p, c = fresh("S4AN02B")
r = issue_report(c, p, P_START, P_END,
                 subject_refs={"period_start": "not-a-date",
                               "period_end": "2027-03-31"})
rv = valid(r["id"])
h.check("S4A-N02b unparseable period: no required set derived, Valid=false",
        rv["valid"] is False
        and any("COV03-M12" in x for x in rv["reasons"]),
        str(rv))

p, c = fresh("S4AN02C")
r = issue_report(c, p, P_START, P_END,
                 subject_refs={"period_start": "2026-04-01"})
rv = valid(r["id"])
h.check("S4A-N02c period_end missing: Valid=false with COV03-M12 reason",
        rv["valid"] is False
        and any("COV03-M12" in x for x in rv["reasons"]),
        str(rv))

# ------------------------------------------------------------ N03 (M13 NI)
p, c = fresh("S4AN03")
items = done_items()
items[0] = {"item": "item1", "status": "NOT_IMPLEMENTED"}
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4A-N03 NOT_IMPLEMENTED without explanation fails (COV03-M13)",
        rv["valid"] is False
        and any("NOT_IMPLEMENTED" in x and "COV03-M13" in x
                for x in rv["reasons"]),
        str(rv))

p, c = fresh("S4AP01")
items = done_items()
items[0] = {"item": "item1", "status": "NOT_IMPLEMENTED",
            "note": "対象設備が存在しないため未実施"}
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4A-P01 control: NOT_IMPLEMENTED with explanation is valid",
        rv["valid"] is True, str(rv))

# ------------------------------------------------------------ N04 (M13 NA)
p, c = fresh("S4AN04")
items = done_items()
items[0] = {"item": "item1", "status": "NOT_APPLICABLE",
            "basis": "特に対象外だと思う"}
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4A-N04 free-text-only NOT_APPLICABLE basis is not credible "
        "(COV03-M13)",
        rv["valid"] is False
        and any("NOT_APPLICABLE" in x and "COV03-M13" in x
                for x in rv["reasons"]),
        str(rv))

p, c = fresh("S4AP02")
items = done_items()
items[0] = {"item": "item1", "status": "NOT_APPLICABLE",
            "basis": f"適用性確認証跡 {EV_REF}"}
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4A-P02 control: NOT_APPLICABLE with verifiable fact reference "
        "is valid",
        rv["valid"] is True, str(rv))

# ------------------------------------------------------------ N05 (M13 NA vs derived)
p, c = fresh("S4AN05")
insert_settlement(c, "2026-05-01", "FINALIZED", "S4A-N05-STL")
items = done_items()
items.append({"item": "management.money", "status": "NOT_APPLICABLE",
              "basis": f"適用性確認証跡 {EV_REF}"})
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4A-N05 NOT_APPLICABLE contradicting a derived fact is rejected",
        rv["valid"] is False
        and any("management.money" in x for x in rv["reasons"]),
        str(rv))

# ------------------------------------------------------------ N06 (Q5)
p, c = fresh("S4AN06A")
items = done_items()
items[0] = {"item": "item1", "status": "DONE"}
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4A-N06a DONE without a fact reference gets no completeness "
        "qualification (Q5)",
        rv["valid"] is False
        and any("Q5" in x for x in rv["reasons"]),
        str(rv))

p, c = fresh("S4AN06B")
items = done_items()
items[0] = {"item": "item1", "status": "IMPLEMENTED",
            "evidence_ref": "stored_file:99999999"}
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4A-N06b IMPLEMENTED with a non-existent fact reference fails (Q5)",
        rv["valid"] is False
        and any("Q5" in x for x in rv["reasons"]),
        str(rv))

# ------------------------------------------------------------ N07/N08 (M17)
p, c = fresh("S4AN07")
r = issue_report(c, p, "2026-04-01", "2027-03-31")
rc = complete(c, "2027-04-01", "2028-03-31")
h.check("S4A-N07 disjoint valid report is all-valid but NOT a contributor",
        rc["complete"] is False
        and rc["valid_report_ids"] == [r["id"]]
        and rc["all_valid_report_ids"] == [r["id"]]
        and rc["contributing_report_ids"] == []
        and rc["contributions"] == []
        and rc["covered_intervals"] == []
        and rc["gaps"] == [{"start": "2027-04-01", "end": "2028-03-31"}],
        str(rc))

p, c = fresh("S4AN08")
r1 = issue_report(c, p, "2026-04-01", "2026-09-30")
r2 = issue_report(c, p, "2026-10-01", "2027-03-31")
rc = complete(c, "2026-04-01", "2027-03-31")
contrib = {x["report_id"]: x for x in rc["contributions"]}
h.check("S4A-N08 adjacent reports jointly cover: contribution intervals "
        "map to report ids",
        rc["complete"] is True
        and rc["gaps"] == []
        and rc["contributing_report_ids"] == [r1["id"], r2["id"]]
        and contrib[r1["id"]]["contribution_start"] == "2026-04-01"
        and contrib[r1["id"]]["contribution_end"] == "2026-09-30"
        and contrib[r2["id"]]["contribution_start"] == "2026-10-01"
        and contrib[r2["id"]]["contribution_end"] == "2027-03-31"
        and rc["covered_intervals"] == [
            {"start": "2026-04-01", "end": "2027-03-31"}],
        str(rc))

p, c = fresh("S4AN08B")
r = issue_report(c, p, "2026-01-01", "2026-12-31")
rc = complete(c, "2026-04-01", "2027-03-31")
h.check("S4A-N08b crossing report is clipped to the query period in its "
        "contribution mapping",
        rc["contributing_report_ids"] == [r["id"]]
        and rc["contributions"][0]["period_start"] == "2026-01-01"
        and rc["contributions"][0]["contribution_start"] == "2026-04-01"
        and rc["contributions"][0]["contribution_end"] == "2026-12-31"
        and rc["gaps"] == [{"start": "2027-01-01", "end": "2027-03-31"}],
        str(rc))

# ------------------------------------------------------------ N09 (M23-F1 settlements)
for status in ("DRAFT", "SUBMITTED", "APPROVED"):
    p, c = fresh(f"S4AN09{status[:4]}")
    insert_settlement(c, "2026-05-01", status, f"S4A-N09-{status}")
    r = issue_report(c, p, P_START, P_END)
    rv = valid(r["id"])
    h.check(f"S4A-N09 {status} settlement does NOT derive management.money "
            "(converted from S4P-M23-OBS: DRAFT derived at baseline)",
            rv["valid"] is True, str(rv))

# ------------------------------------------------------------ N10 (M23-F1 FINALIZED)
p, c = fresh("S4AN10")
sid = insert_settlement(c, "2026-05-01", "FINALIZED", "S4A-N10-STL")
r = issue_report(c, p, P_START, P_END)
rv = valid(r["id"])
h.check("S4A-N10a FINALIZED settlement in period derives management.money "
        "(report without the money item is invalid)",
        rv["valid"] is False
        and any("management.money" in x for x in rv["reasons"]),
        str(rv))
items = done_items()
items.append({"item": "management.money", "status": "IMPLEMENTED",
              "evidence_ref": f"settlement:{sid}"})
r = issue_report(c, p, P_START, P_END, items=items)
rv = valid(r["id"])
h.check("S4A-N10b report recording the money item with the FINALIZED "
        "settlement as its fact reference is valid",
        rv["valid"] is True, str(rv))

# ------------------------------------------------------------ N11 (M23-F1 system fee)
p, c = fresh("S4AN11")
insert_accrual(c, "2026-05-01", "ORIGINAL",
               f"mgmtfee:{c}:2026-05-01:MANAGEMENT_FEE", None)
r = issue_report(c, p, P_START, P_END)
rv = valid(r["id"])
h.check("S4A-N11 system-generated fee accrual (approved_by=None) DOES "
        "derive management.money (not mistakenly excluded)",
        rv["valid"] is False
        and any("management.money" in x for x in rv["reasons"]),
        str(rv))

# ------------------------------------------------------------ N12 (M23-F1 exclusions)
p, c = fresh("S4AN12A")
root = insert_accrual(c, "2025-05-01", "ORIGINAL",
                      f"mgmtfee:{c}:2025-05-01:MANAGEMENT_FEE", None)
insert_accrual(c, "2026-05-01", "DIFFERENCE",
               f"manual:s4a-n12a-{uuid.uuid4().hex[:8]}", None,
               root_id=root)
r = issue_report(c, p, P_START, P_END)
rv = valid(r["id"])
h.check("S4A-N12a unapproved manual fee correction does NOT derive "
        "management.money",
        rv["valid"] is True, str(rv))

p, c = fresh("S4AN12B")
root = insert_accrual(c, "2025-05-01", "ORIGINAL",
                      f"mgmtfee:{c}:2025-05-01:MANAGEMENT_FEE", None)
insert_accrual(c, "2026-05-01", "DIFFERENCE",
               f"manual:s4a-n12b-{uuid.uuid4().hex[:8]}", USER_ID,
               root_id=root)
r = issue_report(c, p, P_START, P_END)
rv = valid(r["id"])
h.check("S4A-N12b approved manual fee correction derives management.money "
        "per the G1-03 rule",
        rv["valid"] is False
        and any("management.money" in x for x in rv["reasons"]),
        str(rv))

p, c = fresh("S4AN12C")
seed_sid = insert_settlement(c, "2025-05-01", "FINALIZED", "S4A-N12C-OUT")
h.sql(
    "INSERT INTO owner_remittances "
    "(tenant_id, remittance_code, settlement_id, payee_party_id, "
    " destination_snapshot, scheduled_amount, scheduled_date, status) "
    f"VALUES (1, 'S4A-N12C-MOCK', {seed_sid}, {p}, '{{}}', 1000, "
    "'2026-05-01', 'COMPLETED')")
r = issue_report(c, p, P_START, P_END)
rv = valid(r["id"])
h.check("S4A-N12c mock owner_remittances and out-of-period facts do NOT "
        "derive this period's money item",
        rv["valid"] is True, str(rv))

h.finish()
