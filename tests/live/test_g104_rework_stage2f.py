"""RW-6 Stage 2 R3 sub-batch B: STAGE0-M27 statutory-date timezone attribution.

Frozen rule (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R2-20261207 s2.2):
  * Precise-instant ordering comparisons live on the UTC axis.
  * A Japanese business-fact DATE is attributed in JST (Asia/Tokyo).
  * Statutory DATE fields keep their literal date (no timezone conversion).
  * Server registration instants are stored as naive UTC (declared storage
    contract); stored DATETIME values are therefore read back as UTC.
  * External DATETIME strings: an explicit offset is converted to UTC;
    a naive string is read as UTC under the G104 API's declared contract
    (the API itself serialises stored instants as naive UTC and clients
    feed those strings back, e.g. delivery-event occurred_at reused as an
    explanation started_at) -- never guessed from the server environment.
  * DATE-precision facts keep the literal date; DATETIME-precision facts
    are attributed to their JST calendar date. The STAGE0-M19 precision
    interval comparison is unchanged.

Field / call-site classification (domain_g104.py, audited for this batch):
  DATE category (literal, unchanged): _check_date fields; template
    planned_from/to, actual_from/to; contract_terms_versions
    effective_from/to; fiscal_years start/end_date; original_fact_date;
    report period_start/period_end (DATE params and subject_refs strings);
    conclusion fact_at with fact_precision=DATE.
  INSTANT category (UTC axis, unchanged): _fact_interval/_fact_before,
    consent presented_at < consent_obtained_at <= now, provision-block
    windows, exemption valid_from/valid_to ordering.
  REGISTRATION category (naive UTC storage, unchanged): _now_utc(),
    *_at audit/registration stamps, DB UTC_TIMESTAMP(6) updated_at.
  ATTRIBUTION category (fixed by this batch): a stored naive-UTC DATETIME
    that must yield a business DATE -- conclusion-event fact dates used
    for terms coverage, report-period start, book-entry trusted event
    date, report-exemption renewal window and obligation reconciliation;
    complaint occurred_at / received_at / resolved_at / action dates in
    the report period set and the complaint gate; the SQL derived-set
    complaint probe (DATE(occurred_at) -> JST-shifted DATE).

Counterexamples use payload values (business fields), not the system
clock: the test app is pinned to 2026-11-30 12:00 by FAKETIME.
Key instant: JST 2026-12-07 00:30 == UTC 2026-12-06T15:30:00Z. Stored as
naive UTC, the pre-fix _as_date() attributes it to 2026-12-06 -- one day
before the Japanese statutory date.
"""
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()
manager = h.demo(2)      # user 2, manager
executive = h.guest()    # user 4, executive
finance = h.demo(3)      # user 3, hq_finance


def tag():
    return "M27-" + uuid.uuid4().hex[:10]


def post(path, payload, status=201, reason=None, client=None, label=""):
    actual, body = (client or manager).call("POST", h.G104 + path, payload)
    h.check(f"{path} returns {status} {label}",
            actual == status and (reason is None or reason in str(body.get("detail"))),
            repr((actual, body)))
    return body


def get(path, client=None):
    status, body = (client or manager).call("GET", h.G104 + path)
    assert status == 200, (path, status, body)
    return body


def contract_fixture():
    party = h.clone_party(tag())
    return h.clone_contract(tag(), owner_party_id=party), party


def make_terms(contract, party, effective_from, effective_to, version=1):
    snapshot = json.dumps({"owner_party_id": party, "fee": version}, sort_keys=True)
    to_sql = "NULL" if effective_to is None else f"'{effective_to}'"
    h.sql("INSERT INTO contract_terms_versions "
          "(tenant_id,contract_id,terms_version,terms_snapshot,effective_from,effective_to) "
          f"VALUES (1,{contract},{version},'{h.sql_escape(snapshot)}',"
          f"'{effective_from}',{to_sql})")
    return int(h.sql(f"SELECT id FROM contract_terms_versions WHERE contract_id={contract} "
                     f"AND terms_version={version}"))


def conclusion_event(contract, fact_at, precision=None, terms_version_id=None):
    payload = dict(contract_id=contract, event_kind="INITIAL", source="MANUAL",
                   fact_at=fact_at)
    if precision is not None:
        payload["fact_precision"] = precision
    if terms_version_id is not None:
        payload["terms_version_id"] = terms_version_id
    return payload


def periods_start(contract):
    body = get(f"/reports/periods?contract_id={contract}&count=1")
    return body["start_date"], body["periods"][0]


# ---------------------------------------------------------------------------
# 1. Report-period start attribution (conclusion-event fact date).
# ---------------------------------------------------------------------------
c_a, _ = contract_fixture()
post("/conclusion-events", conclusion_event(c_a, "2026-12-06T15:30:00Z"))
start, p1 = periods_start(c_a)
h.check("M27-01 JST 00:30 fact (UTC 12-06 15:30) starts period on JST date 2026-12-07",
        start == "2026-12-07" and p1["period_start"] == "2026-12-07"
        and p1["period_end"] == "2027-12-06", repr((start, p1)))

c_b, _ = contract_fixture()
post("/conclusion-events", conclusion_event(c_b, "2026-12-07T14:30:00Z"))
start, _ = periods_start(c_b)
h.check("M27-02 JST 23:30 fact stays on 2026-12-07 (no over-shift)",
        start == "2026-12-07", repr(start))

c_c, _ = contract_fixture()
post("/conclusion-events", conclusion_event(c_c, "2026-12-31T15:30:00Z"))
start, p1 = periods_start(c_c)
h.check("M27-03 year boundary: JST 2027-01-01 00:30 fact starts period 2027-01-01",
        start == "2027-01-01" and p1["period_start"] == "2027-01-01"
        and p1["period_end"] == "2027-12-31", repr((start, p1)))

c_d, _ = contract_fixture()
post("/conclusion-events", conclusion_event(c_d, "2026-12-07T00:30:00+09:00"))
start, _ = periods_start(c_d)
h.check("M27-04 explicit +09:00 input is stored as UTC and attributed to JST 2026-12-07",
        start == "2026-12-07", repr(start))

c_e, _ = contract_fixture()
post("/conclusion-events", conclusion_event(c_e, "2026-12-07", precision="DATE"))
start, _ = periods_start(c_e)
h.check("M27-05 DATE-precision fact keeps literal date 2026-12-07 (no conversion)",
        start == "2026-12-07", repr(start))

# ---------------------------------------------------------------------------
# 2. Terms coverage: fact date attribution + DATE/DATETIME strict boundary.
# ---------------------------------------------------------------------------
c_f, p_f = contract_fixture()
tv_f = make_terms(c_f, p_f, "2026-12-07", "2027-01-01")
post("/conclusion-events",
     conclusion_event(c_f, "2026-12-06T15:30:00Z", terms_version_id=tv_f),
     label="M27-06")

c_g, p_g = contract_fixture()
tv_g = make_terms(c_g, p_g, "2026-12-07", "2027-01-01")
s, body = manager.call("POST", h.G104 + "/conclusion-events",
                       conclusion_event(c_g, "2026-12-06T14:30:00Z",
                                        terms_version_id=tv_g))
h.check("M27-07 JST 2026-12-06 23:30 fact is still before terms start (rejected)",
        s == 422, repr((s, body)))

c_h, p_h = contract_fixture()
tv_h = make_terms(c_h, p_h, "2026-12-07", None)
post("/conclusion-events",
     conclusion_event(c_h, "2026-12-07", precision="DATE", terms_version_id=tv_h),
     label="M27-08")

# ---------------------------------------------------------------------------
# 3. Book entry: trusted conclusion-event date attribution (ledger year).
# ---------------------------------------------------------------------------
if not any(r["fiscal_year"] == 2026 for r in get("/fiscal-years")):
    post("/fiscal-years", dict(fiscal_year=2026, start_date="2026-04-01",
                               end_date="2027-03-31"))
branch = h.clone_branch(tag())
c_i, p_i = contract_fixture()
# R4 fixture alignment (disclosed): the terms document bound to the
# M27-11 supplement states the six facts the supplement records.
_snapshot_i = json.dumps(
    {"owner_party_id": p_i, "fee_amount": 50000,
     "business": "維持管理", "special": "NONE_CONFIRMED",
     "conclusion_date": "2026-05-01",
     "housing": [{"building": "帳簿検証住宅", "unit": "101"}]},
    sort_keys=True, ensure_ascii=False)
h.sql("INSERT INTO contract_terms_versions "
      "(tenant_id,contract_id,terms_version,terms_snapshot,"
      "effective_from,effective_to) "
      f"VALUES (1,{c_i},1,'{h.sql_escape(_snapshot_i)}',"
      f"'2026-12-07',NULL)")
tv_i = int(h.sql(f"SELECT id FROM contract_terms_versions WHERE contract_id={c_i} "
                 "AND terms_version=1"))
s_ev, ev = manager.call("POST", h.G104 + "/conclusion-events",
                        conclusion_event(c_i, "2026-12-06T15:30:00Z",
                                         terms_version_id=tv_i))
h.check("M27-09 book fixture conclusion event accepted (JST fact date)",
        s_ev == 201, repr((s_ev, ev)))
if s_ev == 201:
    supp = dict(entry_kind="SUPPLEMENT", supplement_kind="OMISSION",
                management_contract_id=c_i, owner_party_id=p_i,
                terms_version_id=tv_i, statutory_items={
                    "委託者名": "帳簿検証委託者", "締結年月日": "2026-05-01",
                    "対象住宅": "帳簿検証住宅 101号室", "受託業務内容": "維持管理",
                    "報酬の額": 50000, "特約・参考事項": "NONE_CONFIRMED",
                },
                source_event_ref=f"CONCL:{ev['id']}",
                correction_reason="Omitted record",
                recorded_branch_id=branch, recorded_fiscal_year=2026)

    neg = dict(supp, original_fact_date="2026-12-06")
    manager.call("POST", h.G104 + "/book-entries/confirm", neg)  # status differs pre/post fix
    s, body = finance.call("POST", h.G104 + "/book-entries", neg)
    h.check("M27-10 book SUPPLEMENT with UTC date 2026-12-06 mismatches JST fact date (422)",
            s == 422 and "事実日" in str(body.get("detail")), repr((s, body)))

    pos = dict(supp, original_fact_date="2026-12-07")
    post("/book-entries/confirm", pos, 200, client=executive)
    post("/book-entries", pos, 201, client=finance, label="M27-11")
else:
    h.check("M27-10 book SUPPLEMENT with UTC date 2026-12-06 mismatches JST fact date (422)",
            False, "fixture event was rejected, supplement flow unreachable")
    h.check("/book-entries returns 201 M27-11", False,
            "fixture event was rejected, supplement flow unreachable")

# ---------------------------------------------------------------------------
# 4. Complaint report set: occurrence / receipt dates attributed in JST.
# ---------------------------------------------------------------------------
def make_complaint(received_at, occurred_at):
    status, complaint = manager.call("POST", "/api/rental/complaints", {
        "building_id": 1, "category": "NOISE", "urgency": "NORMAL",
        "description": tag(), "assigned_user_id": 2, "received_at": received_at,
    })
    assert status == 201, (status, complaint)
    cid = complaint["id"]
    s2, b2 = manager.call("POST", h.G104 + f"/complaints/{cid}/classify", dict(
        statutory_class="STATUTORY_TENANT", classification_note="M27",
        management_contract_id=contract_r, occurred_at=occurred_at))
    assert s2 == 200, (s2, b2)
    return cid


contract_r, _ = contract_fixture()
cid_july = make_complaint("2026-06-30T16:00:00Z", "2026-06-30T15:30:00Z")
cid_guard = make_complaint("2026-07-01T14:30:00Z", "2026-07-01T14:30:00Z")

july = get(f"/complaints/report-set?contract_id={contract_r}"
           "&period_start=2026-07-01&period_end=2026-07-31")
july_new = {row["id"] for row in july["new_in_period"]}
h.check("M27-12 complaint at JST 2026-07-01 00:30 is new in the July period",
        cid_july in july_new, repr(july_new))
h.check("M27-13 complaint at JST 2026-07-01 23:30 is new in the July period (guard)",
        cid_guard in july_new, repr(july_new))

june = get(f"/complaints/report-set?contract_id={contract_r}"
           "&period_start=2026-06-01&period_end=2026-06-30")
june_new = {row["id"] for row in june["new_in_period"]}
june_pop = {row["id"] for row in june["population"]}
h.check("M27-14 JST-July complaint is absent from the June period set",
        cid_july not in june_new and cid_july not in june_pop,
        repr((june_new, june_pop)))

# ---------------------------------------------------------------------------
# 5. Obligation reconciliation: earliest fact date drives report periods.
# ---------------------------------------------------------------------------
c_k, _ = contract_fixture()
post("/conclusion-events", conclusion_event(c_k, "2025-11-28T15:30:00Z"))
rec = post("/reconcile/obligations", {"contract_id": c_k}, 200)
cov_gaps = [g for g in rec["gaps"]
            if g["kind"] == "REPORT_COVERAGE_GAP" and g["contract_id"] == c_k]
h.check("M27-15 obligation coverage period starts on JST date 2025-11-29",
        any(g["period_start"] == "2025-11-29" for g in cov_gaps)
        and not any(g["period_start"] == "2025-11-28" for g in cov_gaps),
        repr(cov_gaps))

# ---------------------------------------------------------------------------
# 6. Naive DATETIME inputs follow the declared UTC contract (never a
#    server-environment guess): a naive string denotes the same instant
#    as the Z-suffixed form, and its business date is the JST date.
# ---------------------------------------------------------------------------
c_l, _ = contract_fixture()
s, body = manager.call("POST", h.G104 + "/conclusion-events",
                       conclusion_event(c_l, "2026-12-06T15:30:00"))
start, _ = periods_start(c_l) if s == 201 else (None, None)
h.check("M27-16 naive fact_at is read as UTC (declared contract): stored "
        "2026-12-06T15:30:00, JST period start 2026-12-07",
        s == 201 and str(body.get("fact_at"))[:19] == "2026-12-06T15:30:00"
        and start == "2026-12-07", repr((s, body, start)))

cid_naive = make_complaint("2026-06-30T16:00:00Z", "2026-06-30T15:30:00")
july2 = get(f"/complaints/report-set?contract_id={contract_r}"
            "&period_start=2026-07-01&period_end=2026-07-31")
h.check("M27-17 naive occurred_at is read as UTC: JST 2026-07-01 complaint "
        "is new in the July period",
        cid_naive in {row["id"] for row in july2["new_in_period"]},
        repr([row["id"] for row in july2["new_in_period"]]))

# ---------------------------------------------------------------------------
# 7. Template switch day: DATE fields keep their literal dates.
# ---------------------------------------------------------------------------
base_id, _, _ = h.ensure_active_template(manager, executive, "EXPLANATION_INITIAL")
s, tmpl = manager.call("POST", h.G104 + "/templates", {
    "document_type": "EXPLANATION_INITIAL",
    "template_name": f"TPL-M27-{uuid.uuid4().hex[:6]}",
    "description": "M27 switch-day probe",
})
assert s == 201, (s, tmpl)


def make_version(planned_from):
    s2, ver = manager.call("POST", h.G104 + f"/templates/{tmpl['id']}/versions", {
        "body_definition": {"title": "M27", "items": [
            {"item_key": "item1", "label": "x", "item_kind": "DOCUMENT_ITEM"}],
            "checklist": []},
        "legal_source_refs": {"baseline_id": base_id},
        "planned_from": planned_from,
    })
    assert s2 == 201, (s2, ver)
    s3, app = executive.call(
        "POST", h.G104 + f"/template-versions/{ver['id']}/approve", {})
    assert s3 == 200, (s3, app)
    return ver["id"]


v1 = make_version("2026-12-01")
s, act1 = manager.call("POST", h.G104 + f"/template-versions/{v1}/activate",
                       {"activation_date": "2026-12-07"})
assert s == 200, (s, act1)
h.check("M27-18 template v1 actual_from is the literal activation date 2026-12-07",
        str(act1.get("actual_from"))[:10] == "2026-12-07", repr(act1))

v2 = make_version("2026-12-08")
s, act2 = manager.call("POST", h.G104 + f"/template-versions/{v2}/activate",
                       {"activation_date": "2026-12-08"})
assert s == 200, (s, act2)
old = get(f"/template-versions/{v1}")
h.check("M27-19 template switch: v1 actual_to == v2 actual_from == 2026-12-08 (literal)",
        str(old.get("actual_to"))[:10] == "2026-12-08"
        and str(act2.get("actual_from"))[:10] == "2026-12-08",
        repr((old, act2)))

h.finish()
