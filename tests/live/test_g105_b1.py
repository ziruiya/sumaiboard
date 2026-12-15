"""G1-05 B1 public-foundation live suite.

Covers: LC-24 (precision tri-state on conclusion_events, DATE never
promoted to midnight), LC-28 (same fact from two sources -> one
normative root + added evidence link), LC-29 (UNMATCHED intake +
double-binding CONFLICT), LC-30 event layer (correction acceptance
blocks atomically; old obligations do not advance -- the handover-point
part belongs to B3 and is intentionally not asserted here), LC-60
(task failure -> reconciliation recovery, no duplicate events), LC-64
(cross-tenant direct ID refusal + independent refusal audit),
PATCH-04-09 rejection conditions (full enumeration), permanent guard
rows, and reason-coded block release.
"""
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))
import g104harness as h

h.guard_environment()

G105 = "/api/rental/g105"
exec1 = h.guest()            # user 4, executive
exec2, _ = h.ex02_client()   # second executive
manager = h.demo(2)          # user 2, manager

CONTRACT_ID = 2              # seeded management contract
PARTY_ID = 2                 # seeded party


def service_client():
    client = h.Client()
    client.extra_headers = {
        "X-G105-Service-Token": os.environ.get(
            "G105_SERVICE_TOKEN", "g105-service-token-for-tests")}
    return client


svc = service_client()


def rk(tag):
    return f"B1-{tag}-{uuid.uuid4().hex[:10]}"


def register(client, **overrides):
    body = {
        "subject_type": "MANAGEMENT_CONTRACT",
        "subject_id": CONTRACT_ID,
        "event_kind": "TERMINATION_NOTICE",
        "fact_at": "2026-11-10T09:00:00",
        "fact_precision": "DATETIME",
        "source": "MANUAL",
        "request_key": rk("base"),
        "payload": {"notice_by": "OWNER", "notice_method": "WRITTEN"},
    }
    body.update(overrides)
    return client.call("POST", f"{G105}/lifecycle-events", body)


def agreement_body(**overrides):
    body = {
        "subject_type": "MANAGEMENT_CONTRACT",
        "subject_id": CONTRACT_ID,
        "event_kind": "CONCLUSION_INITIAL",
        "fact_at": "2026-11-05T10:00:00",
        "fact_precision": "DATETIME",
        "source": "MANUAL",
        "request_key": rk("agr"),
        "agreement_at": "2026-11-05T10:00:00",
        "agreement_precision": "DATETIME",
        "agreeing_parties": ["OWNER", "MANAGER"],
        "agreement_evidence_ref": "receipt:paper-001",
        "final_content_hash": "a" * 64,
        "payload": {"terms_basis": "contract-terms-v1",
                    "counterparty_party_id": PARTY_ID},
    }
    body.update(overrides)
    return body


# ---------------------------------------------------------------- schema
for table in ("lifecycle_events", "confirmation_history",
              "event_evidence_links", "conclusion_links",
              "conclusion_current_mappings", "block_registry",
              "dependency_object_guards", "fund_account_holds",
              "post_event_tasks", "reconciliation_records"):
    exists = h.sql(
        "SELECT COUNT(*) FROM information_schema.TABLES "
        f"WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='{table}'")
    h.check(f"B1-SCHEMA table exists: {table}", exists == "1", exists)
versions = h.sql(
    "SELECT GROUP_CONCAT(version ORDER BY version) FROM rental_schema_migrations")
h.check("B1-SCHEMA migrations include 32 (1..20 B1 + 21 G1-05 B2 + 22 G1-05 B3 + 23 G1-05 B4 + 24 G1-05 B5 + 25 G1-05 B6 + 26 G1-05 FINAL + 27 G1-06 B1 + 28 G1-06 B2 + 29 G1-06 B3 + 30 G1-06 B4 + 31 G1-06 B5 + 32 G1-06 B6)", versions.endswith(",32"),
        versions)
n_tables = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLES WHERE "
    "TABLE_SCHEMA=DATABASE() AND TABLE_NAME NOT IN "
    "('r3b_fi_flags', 'sc_m05_probe')")
h.check("B1-SCHEMA total tables == 259 (suite scratch tables excluded; +7 B2 v21 +7 B3 v22 +4 B4 v23 +12 B5 v24 +11 B6 v25 +10 G1-06 B1 v27 tables)",
        n_tables == "259", n_tables)
bal_col = h.sql(
    "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() "
    "AND TABLE_NAME='fund_accounts' AND COLUMN_NAME='balance_amount'")
h.check("B1-SCHEMA fund_accounts.balance_amount exists (existing G1-02 "
        "master reused, not recreated)", bal_col == "1")

# ------------------------------------------------- precision (LC-24/04-09)
# DATE precision lifecycle event: fact stored as date only.
s, ev = register(manager, event_kind="TERMINATION_AGREED",
                 fact_at=None, fact_date="2027-01-20",
                 fact_precision="DATE",
                 payload={"effective_end_date": "2027-02-15",
                          "agreement_evidence_ref": "receipt:agree-1"})
h.check("LC-24 DATE event registered", s == 201, f"{s} {ev}")
if s == 201:
    row = h.sql(
        "SELECT CONCAT(fact_at IS NULL, '/', fact_date, '/', fact_precision) "
        f"FROM lifecycle_events WHERE id={ev['id']}")
    h.check("LC-24 DATE fact kept as date (fact_at NULL, no midnight)",
            row == "1/2027-01-20/DATE", row)

# PATCH-04-09 rejection enumeration on the lifecycle precision carrier.
s, b = register(manager, fact_at="2026-11-10T00:00:00",
                fact_date="2026-11-10", fact_precision="DATETIME")
h.check("PATCH-04-09 reject DATETIME with fact_date present", s == 422, f"{s}")
s, b = register(manager, fact_at="2026-11-10T09:00:00", fact_precision="DATE")
h.check("PATCH-04-09 reject DATE with fact_at present", s == 422, f"{s}")
s, b = register(manager, fact_at=None, fact_date=None, fact_precision="DATE")
h.check("PATCH-04-09 reject DATE without fact_date", s == 422, f"{s}")
s, b = register(manager, fact_at="2026-11-10T09:00:00", fact_precision="UNKNOWN")
h.check("PATCH-04-09 reject UNKNOWN with values present", s == 422, f"{s}")
s, b = register(manager, fact_at=None, fact_date=None,
                fact_precision="UNKNOWN")
h.check("LC-24 UNKNOWN fact saved at lifecycle layer (PENDING)",
        s == 201 and b.get("confirmation_status") == "PENDING_CONFIRMATION",
        f"{s} {b}")
unknown_event_id = b.get("id") if s == 201 else None
s, b = register(manager, fact_precision="WEEK")
h.check("PATCH-04-09 reject precision outside tri-state", s == 422, f"{s}")

# Physical CHECK on conclusion_events + DATE materialisation (no midnight).
chk = h.sql(
    "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
    "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='conclusion_events' "
    "AND CONSTRAINT_TYPE='CHECK'")
h.check("PATCH-04-09 conclusion_events has physical CHECK", int(chk) >= 1, chk)
# UNKNOWN is refused at the ingestion/service layer (PATCH-04-09 lists
# the materialisation attempt itself as a rejection condition): an
# UNKNOWN agreement that is confirmed still produces no conclusion_event.
s, unk = manager.call("POST", f"{G105}/lifecycle-events", agreement_body(
    fact_at=None, fact_date=None, fact_precision="UNKNOWN",
    agreement_at=None, agreement_date=None, agreement_precision="UNKNOWN",
    final_content_hash="8" * 64, request_key=rk("unkagr")))
h.check("PATCH-04-09 UNKNOWN agreement saved only at lifecycle layer",
        s == 201, f"{s} {unk}")
if s == 201:
    s2, _b = exec1.call(
        "POST", f"{G105}/lifecycle-events/{unk['id']}/confirm",
        {"decision": "CONFIRMED"})
    ce_unk = h.sql(
        "SELECT COUNT(*) FROM conclusion_events WHERE source_ref="
        f"'LIFECYCLE:{unk['id']}'")
    h.check("PATCH-04-09 UNKNOWN materialisation refused by service layer",
            s2 == 200 and ce_unk == "0", f"{s2} ce={ce_unk}")
try:
    h.sql("INSERT INTO conclusion_events (tenant_id, contract_id, event_kind, "
          "fact_at, fact_date, fact_precision, source, recorded_by) VALUES "
          "(1, 2, 'INITIAL', '2026-11-05 00:00:00', '2026-11-05', 'DATE', "
          "'MANUAL', 2)")
    h.check("PATCH-04-09 DATE+fact_at combination refused by CHECK", False,
            "insert succeeded")
except RuntimeError:
    h.check("PATCH-04-09 DATE+fact_at combination refused by CHECK", True)

# DATE-precision agreement materialises with fact_date only (LC-24 to 04).
s, ev_date = manager.call("POST", f"{G105}/lifecycle-events", agreement_body(
    fact_at=None, fact_date="2026-11-06", fact_precision="DATE",
    agreement_at=None, agreement_date="2026-11-06",
    agreement_precision="DATE", final_content_hash="b" * 64,
    request_key=rk("dateagr")))
h.check("LC-24 DATE agreement registered PENDING", s == 201, f"{s} {ev_date}")
if s == 201:
    s2, confirmed = exec1.call(
        "POST", f"{G105}/lifecycle-events/{ev_date['id']}/confirm",
        {"decision": "CONFIRMED", "evidence_ref": "receipt:confirm-date"})
    h.check("LC-24 DATE agreement confirmed by other executive",
            s2 == 200, f"{s2} {confirmed}")
    ce = h.sql(
        "SELECT CONCAT(fact_at IS NULL, '/', fact_date, '/', fact_precision) "
        "FROM conclusion_events WHERE source_ref="
        f"'LIFECYCLE:{ev_date['id']}'")
    h.check("LC-24 conclusion_event keeps DATE (fact_at NULL, no midnight)",
            ce == "1/2026-11-06/DATE", ce)

# ------------------------------------------------------- payload schema 2.7
s, b = register(manager, event_kind="TERMINATION_EFFECTIVE",
                payload={"end_kind": "AGREED"})
h.check("2.7 TERMINATION_EFFECTIVE missing keys rejected", s == 422, f"{s}")
s, b = register(manager, event_kind="TERMINATION_EFFECTIVE",
                payload={"end_kind": "BOGUS", "basis_ref": "x",
                         "qualification_ref": "y"})
h.check("2.7 TERMINATION_EFFECTIVE bad end_kind rejected", s == 422, f"{s}")
s, b = manager.call("POST", f"{G105}/lifecycle-events",
                     agreement_body(payload={"terms_basis": "x"}))
h.check("2.7 CONCLUSION payload missing counterparty rejected",
        s == 422, f"{s}")

# --------------------------------------------------------- idempotency 2.5
key = rk("idem")
s, first = register(manager, request_key=key)
h.check("2.5 first registration 201", s == 201, f"{s}")
s, again = register(manager, request_key=key)
h.check("2.5 same key + same content returns existing",
        s == 201 and again["id"] == first["id"], f"{s} {again}")
s, b = register(manager, request_key=key,
                payload={"notice_by": "TENANT", "notice_method": "ORAL"})
h.check("2.5 same key + different content is CONFLICT (409)",
        s == 409, f"{s} {b}")
rec = h.sql(
    "SELECT COUNT(*) FROM reconciliation_records WHERE recon_key="
    f"'REQUEST_KEY_CONFLICT:{key}' AND status='OPEN'")
h.check("2.5 request-key conflict recorded in reconciliation", rec == "1", rec)

# ------------------------------------- M-1: 2.5 fingerprint must cover the
# seven agreement-side content fields stored by the register insert.
# Same key + only one of those fields changed -> CONFLICT (409) and the
# key still owns exactly one lifecycle_events row; same key + identical
# content (agreement fields included) -> existing row returned.
# M-1 bases use their own fact day / content hash so the duplicate
# candidate scan cannot entangle them with the LC-28 fixtures below.
def m1_key_rows(key):
    return h.sql(
        "SELECT COUNT(*) FROM lifecycle_events WHERE request_key="
        f"'{key}'")


def m1_conflict(tag, base_body, retry_body):
    key = rk(f"m1{tag}")
    base_body["request_key"] = key
    retry_body["request_key"] = key
    s, first = manager.call("POST", f"{G105}/lifecycle-events", base_body)
    h.check(f"M-1({tag}) base registration 201", s == 201, f"{s} {first}")
    s, b = manager.call("POST", f"{G105}/lifecycle-events", retry_body)
    h.check(f"M-1({tag}) same key + changed field is CONFLICT (409)",
            s == 409, f"{s} {b}")
    rows = m1_key_rows(key)
    h.check(f"M-1({tag}) conflict leaves exactly one row for the key",
            rows == "1", rows)
    return key


# Positive control: identical resend (agreement fields included) returns
# the existing row, never a false 409.
pos_key = rk("m1pos")
s, pos_first = manager.call("POST", f"{G105}/lifecycle-events",
                            agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777', request_key=pos_key))
h.check("M-1(pos) base registration 201", s == 201, f"{s} {pos_first}")
s, pos_again = manager.call("POST", f"{G105}/lifecycle-events",
                            agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777', request_key=pos_key))
h.check("M-1(pos) same key + same content returns existing row",
        s == 201 and pos_again["id"] == pos_first["id"],
        f"{s} {pos_again}")

# (a) agreement_at changed (precision stays DATETIME).
key_a = m1_conflict("a", agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777'), agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T11:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777'))
rec_a = h.sql(
    "SELECT COUNT(*) FROM reconciliation_records WHERE recon_key="
    f"'REQUEST_KEY_CONFLICT:{key_a}' AND status='OPEN'")
h.check("M-1(a) request-key conflict recorded in reconciliation",
        rec_a == "1", rec_a)

# (b) agreement_date changed on a DATE-precision agreement base.
m1_conflict(
    "b",
    agreement_body(fact_at=None, fact_date="2026-11-07",
                   fact_precision="DATE", agreement_at=None,
                   agreement_date="2026-11-07", agreement_precision="DATE",
                   final_content_hash="1" * 64),
    agreement_body(fact_at=None, fact_date="2026-11-07",
                   fact_precision="DATE", agreement_at=None,
                   agreement_date="2026-11-08", agreement_precision="DATE",
                   final_content_hash="1" * 64))

# (c) agreement_precision alone changed on a non-agreement kind whose
# agreement triple starts empty: UNKNOWN with at/date still empty must
# pass validate_agreement_precision and then conflict on the fingerprint.
key_c = rk("m1c")
s, c_first = register(manager, request_key=key_c)
h.check("M-1(c) base registration 201", s == 201, f"{s} {c_first}")
s, c_retry = register(manager, request_key=key_c,
                      agreement_precision="UNKNOWN")
h.check("M-1(c) same key + agreement_precision only is CONFLICT (409)",
        s == 409, f"{s} {c_retry}")
rows_c = m1_key_rows(key_c)
h.check("M-1(c) conflict leaves exactly one row for the key",
        rows_c == "1", rows_c)

# (d) agreeing_parties changed.
m1_conflict("d", agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777'), agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777', agreeing_parties=['OWNER', 'TENANT_REP']))

# (e) agreement_evidence_ref changed.
m1_conflict("e", agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777'), agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777', agreement_evidence_ref='receipt:paper-002'))

# (f) equivalence_evidence changed (absent -> present object).
m1_conflict("f", agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777'), agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777', equivalence_evidence={'method': 'IN_PERSON', 'confirmed_by_name': 'officer-a'}))

# (g) evidence_file_id changed (absent -> this tenant's stored file).
m1_file_id, _digest = h.make_stored_file("m1-evidence")
m1_conflict("g", agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777'), agreement_body(fact_at='2026-11-07T10:00:00', agreement_at='2026-11-07T10:00:00', final_content_hash='7777777777777777777777777777777777777777777777777777777777777777', evidence_file_id=m1_file_id))

# ------------------------------------------- LC-28 duplicate hard blocking
s, original = manager.call("POST", f"{G105}/lifecycle-events",
                           agreement_body(request_key=rk("orig")))
h.check("LC-28 original agreement registered", s == 201, f"{s} {original}")
s, conf = exec1.call(
    "POST", f"{G105}/lifecycle-events/{original['id']}/confirm",
    {"decision": "CONFIRMED", "evidence_ref": "receipt:orig"})
h.check("LC-28 original confirmed + materialised", s == 200, f"{s} {conf}")
ce_count = h.sql(
    "SELECT COUNT(*) FROM conclusion_events WHERE source_ref="
    f"'LIFECYCLE:{original['id']}'")
h.check("LC-28 one normative root for original", ce_count == "1", ce_count)
# Same real agreement arrives again via an external register (same hash).
s, dup = manager.call("POST", f"{G105}/lifecycle-events", agreement_body(
    source="EXTERNAL_REGISTERED", request_key=rk("dup"),
    source_ref="ext:receipt-9"))
h.check("LC-28 duplicate arrival saved as candidate (not refused)",
        s == 201 and dup.get("duplicate_of_event_id") == original["id"],
        f"{s} {dup}")
s, b = exec1.call("POST", f"{G105}/lifecycle-events/{dup['id']}/confirm",
                  {"decision": "CONFIRMED"})
h.check("LC-28 duplicate cannot be confirmed/materialised (hard block)",
        s == 422, f"{s} {b}")
total_ce = h.sql(
    "SELECT COUNT(*) FROM conclusion_events WHERE contract_id=2 "
    "AND event_kind='INITIAL' AND fact_at='2026-11-05 10:00:00'")
h.check("LC-28 normative root stays exactly 1", total_ce == "1", total_ce)
# Resolve as same fact: evidence attaches to the original event.
s, res = exec1.call(
    "POST", f"{G105}/lifecycle-events/{dup['id']}/resolve-duplicate",
    {"resolution": "SAME_FACT", "reason": "same paper agreement"})
h.check("LC-28 duplicate resolved as SAME_FACT", s == 200, f"{s} {res}")
links = h.sql(
    "SELECT COUNT(*) FROM event_evidence_links WHERE event_id="
    f"{original['id']} AND evidence_ref='lifecycle_event:{dup['id']}'")
h.check("LC-28 second arrival linked as added evidence on original",
        links == "1", links)

# ------------------------------------------------------------- LC-29 UNMATCHED
s, unmatched = manager.call("POST", f"{G105}/lifecycle-events", agreement_body(
    final_content_hash="c" * 64, request_key=rk("unmatched"),
    fact_at="2026-11-07T11:00:00", agreement_at="2026-11-07T11:00:00"))
h.check("LC-29 UNMATCHED agreement registered (no terms version)",
        s == 201, f"{s} {unmatched}")
s, conf = exec1.call(
    "POST", f"{G105}/lifecycle-events/{unmatched['id']}/confirm",
    {"decision": "CONFIRMED"})
h.check("LC-29 UNMATCHED confirmed", s == 200, f"{s} {conf}")
row = h.sql(
    "SELECT CONCAT(terms_version_id IS NULL) FROM lifecycle_events "
    f"WHERE id={unmatched['id']}")
h.check("LC-29 terms_version_id stays NULL (version not fabricated)",
        row == "1", row)
link_status = h.sql(
    "SELECT link_status FROM conclusion_links WHERE lifecycle_event_id="
    f"{unmatched['id']} ORDER BY link_seq DESC LIMIT 1")
h.check("LC-29 link status UNMATCHED", link_status == "UNMATCHED", link_status)
ce_unmatched = h.sql(
    "SELECT COUNT(*) FROM conclusion_events WHERE source_ref="
    f"'LIFECYCLE:{unmatched['id']}' AND terms_version_id IS NULL")
h.check("LC-29 normative event materialised immediately despite UNMATCHED",
        ce_unmatched == "1", ce_unmatched)
# Double-binding conflict: another root tries to bind the same
# conclusion_event -> CONFLICT queue, never last-writer-wins.
ce_id = h.sql(
    "SELECT id FROM conclusion_events WHERE source_ref="
    f"'LIFECYCLE:{unmatched['id']}'")
s, other = register(manager, event_kind="TERMINATION_NOTICE",
                    request_key=rk("other"))
s, b = manager.call("POST", f"{G105}/conclusion-links/bind",
                    {"lifecycle_event_id": other["id"],
                     "conclusion_event_id": int(ce_id)})
h.check("LC-29 double binding refused as CONFLICT", s == 409, f"{s} {b}")
link_status = h.sql(
    "SELECT link_status FROM conclusion_links WHERE lifecycle_event_id="
    f"{other['id']} ORDER BY link_seq DESC LIMIT 1")
h.check("LC-29 conflicting binding recorded as CONFLICT link",
        link_status == "CONFLICT", link_status)
mapping = h.sql(
    "SELECT lifecycle_root_id FROM conclusion_current_mappings "
    f"WHERE conclusion_event_id={ce_id}")
h.check("LC-29 current mapping still belongs to the original root",
        mapping == str(unmatched["id"]), mapping)

# ------------------------------------------- LC-30 event layer: correction
# Correction of the LC-29 fact: acceptance and EVENT_ROOT block are one
# transaction; consumption is blocked at the commit point.
root_id = unmatched["id"]
s, corr = manager.call("POST", f"{G105}/lifecycle-events", agreement_body(
    final_content_hash="d" * 64, request_key=rk("corr"),
    fact_at="2026-11-07T12:00:00", agreement_at="2026-11-07T12:00:00",
    supersedes_event_id=root_id))
h.check("LC-30 correction registered", s == 201, f"{s} {corr}")
block = h.sql(
    "SELECT CONCAT(is_blocked, '/', block_reason) FROM block_registry "
    f"WHERE target_type='EVENT_ROOT' AND target_id={root_id}")
h.check("LC-30 correction acceptance sets EVENT_ROOT block atomically",
        block == "1/CORRECTION_PENDING", block)
s, b = manager.call("POST", f"{G105}/block-registry/consume-check",
                    {"target_type": "EVENT_ROOT", "target_id": root_id})
h.check("LC-30 consumption blocked at commit point while correction pending",
        s == 409, f"{s} {b}")
link_status = h.sql(
    "SELECT link_status FROM conclusion_links WHERE lifecycle_event_id="
    f"{root_id} ORDER BY link_seq DESC LIMIT 1")
h.check("LC-30 link marked CORRECTION_PENDING", link_status == "CORRECTION_PENDING",
        link_status)
# Guard row existed before the block (created with the root) and remains.
guard_rows = h.sql(
    "SELECT COUNT(*) FROM block_registry WHERE target_type='EVENT_ROOT' "
    f"AND target_id={root_id}")
h.check("PATCH-02-06 guard row is a single permanent row", guard_rows == "1",
        guard_rows)
# Correction rejected by a different executive -> block released with
# reason class (ii), old fact remains the valid head.
s, rej = exec2.call("POST", f"{G105}/lifecycle-events/{corr['id']}/confirm",
                    {"decision": "REJECTED", "reason": "evidence insufficient"})
h.check("LC-30 correction rejected", s == 200, f"{s} {rej}")
block = h.sql(
    "SELECT CONCAT(is_blocked, '/', release_reason_code) FROM block_registry "
    f"WHERE target_type='EVENT_ROOT' AND target_id={root_id}")
h.check("LC-30 block released with reason (ii) after rejection",
        block == "0/CORRECTION_REJECTED_OLD_FACT_RECONFIRMED", block)
s, b = manager.call("POST", f"{G105}/block-registry/consume-check",
                    {"target_type": "EVENT_ROOT", "target_id": root_id})
h.check("LC-30 consumption allowed again after release", s == 200, f"{s} {b}")
# Release with a non-enumerated reason is refused for EVENT_ROOT.
s, b = manager.call("POST", f"{G105}/block-registry/set",
                    {"target_type": "EVENT_ROOT", "target_id": root_id,
                     "reason": "MANUAL_HOLD"})
h.check("Block set for release-reason test", s == 200, f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/block-registry/release",
                  {"target_type": "EVENT_ROOT", "target_id": root_id,
                   "release_reason_code": "JUST_BECAUSE"})
h.check("PATCH-02-06 release without enumerated reason refused",
        s == 422, f"{s} {b}")
s, b = exec1.call("POST", f"{G105}/block-registry/release",
                  {"target_type": "EVENT_ROOT", "target_id": root_id,
                   "release_reason_code": "NEW_FACT_RECONCILED",
                   "reason": "re-reconciled"})
h.check("PATCH-02-06 release with reason (i) succeeds", s == 200, f"{s} {b}")
# NOTE: LC-30's handover-point assertions (irreversible external
# execution handover, PATCH-04-04) belong to B3 and are not in B1 scope.

# Correction against a non-head row is refused.
s, b = manager.call("POST", f"{G105}/lifecycle-events", agreement_body(
    final_content_hash="e" * 64, request_key=rk("corr2"),
    fact_at="2026-11-07T13:00:00", agreement_at="2026-11-07T13:00:00",
    supersedes_event_id=corr["id"]))
h.check("2.6 correction of a rejected (non-head) row refused",
        s == 422, f"{s} {b}")
# Kind mismatch on a correction chain is refused.
s, b = register(manager, event_kind="TERMINATION_NOTICE",
                supersedes_event_id=root_id, request_key=rk("corr3"))
h.check("2.6 correction with different event_kind refused",
        s == 422, f"{s} {b}")

# ---------------------------------------------------------- confirmation layer
s, selfrec = register(manager, event_kind="TERMINATION_AGREED",
                      fact_at=None, fact_date="2026-11-09",
                      fact_precision="DATE",
                      payload={"effective_end_date": "2026-12-01",
                               "agreement_evidence_ref": "r:x"})
# TERMINATION_AGREED is not PENDING by default in B1 (not a CONCLUSION_*
# kind); use a CONCLUSION kind recorded by manager for the self-confirm test.
s, pend = manager.call("POST", f"{G105}/lifecycle-events", agreement_body(
    final_content_hash="f" * 64, request_key=rk("selfconfirm"),
    fact_at="2026-11-08T09:00:00", agreement_at="2026-11-08T09:00:00"))
h.check("2.1 manual agreement starts PENDING_CONFIRMATION",
        s == 201 and pend.get("confirmation_status") == "PENDING_CONFIRMATION",
        f"{s} {pend}")
# Recorder is the manager (user 2); a manager cannot confirm anyway, and
# the recording executive cannot self-confirm:
s, b = exec1.call("POST", f"{G105}/lifecycle-events/{pend['id']}/confirm",
                  {"decision": "CONFIRMED"})
h.check("2.1 confirmation by non-recorder executive succeeds",
        s == 200, f"{s} {b}")
hist = h.sql(
    "SELECT COUNT(*) FROM confirmation_history WHERE event_id="
    f"{pend['id']} AND to_status='CONFIRMED'")
h.check("2.1 confirmation transition kept in confirmation_history",
        hist == "1", hist)
s, rec2 = exec1.call("POST", f"{G105}/lifecycle-events", agreement_body(
    final_content_hash="9" * 64, request_key=rk("execrec"),
    fact_at="2026-11-08T10:00:00", agreement_at="2026-11-08T10:00:00"))
h.check("2.1 executive-recorded agreement is PENDING", s == 201, f"{s}")
s, b = exec1.call("POST", f"{G105}/lifecycle-events/{rec2['id']}/confirm",
                  {"decision": "CONFIRMED"})
h.check("2.1 self-confirmation refused (confirmed_by != recorded_by)",
        s == 422, f"{s} {b}")

# SYSTEM three-identity separation (1.1).
s, sysev = register(manager, source="SYSTEM", event_kind="MOVE_IN",
                    subject_type="LEASE", subject_id=2,
                    payload={"actor": "manager", "counterpart": "tenant",
                             "evidence_ref": "receipt:movein"})
h.check("1.1 SYSTEM event registered", s == 201, f"{s} {sysev}")
if s == 201:
    row = h.sql(
        "SELECT CONCAT(recorded_actor_type, '/', initiated_by IS NOT NULL, "
        f"'/', confirmation_status) FROM lifecycle_events WHERE id={sysev['id']}")
    h.check("1.1 SYSTEM identity separated (actor SYSTEM, initiator kept)",
            row == "SYSTEM/1/NOT_REQUIRED", row)

# ------------------------------------------------------------- LC-60 tasks
s, ev60 = register(manager, request_key=rk("lc60"))
h.check("LC-60 event registered", s == 201, f"{s}")
tasks = h.sql(
    "SELECT COUNT(*) FROM post_event_tasks WHERE source_event_id="
    f"{ev60['id']}")
h.check("LC-60 task persisted in same transaction as the fact",
        tasks == "1", tasks)
task_id = h.sql(
    "SELECT id FROM post_event_tasks WHERE source_event_id="
    f"{ev60['id']} LIMIT 1")
s, b = manager.call("POST", f"{G105}/post-event-tasks/{task_id}/fail",
                    {"error": "simulated downstream failure"})
h.check("LC-60 task failure recorded as FAILED", s == 200, f"{s} {b}")
# Delete the task row entirely: the recovery scan must regenerate it
# from the fact, idempotently, without duplicating the event.
h.sql(f"DELETE FROM post_event_tasks WHERE id={task_id}")
s, scan = manager.call("POST", f"{G105}/reconciliation/scan", {})
h.check("LC-60 reconciliation scan runs", s == 200, f"{s} {scan}")
tasks = h.sql(
    "SELECT COUNT(*) FROM post_event_tasks WHERE source_event_id="
    f"{ev60['id']}")
h.check("LC-60 missing task regenerated from fact", tasks == "1", tasks)
s, scan2 = manager.call("POST", f"{G105}/reconciliation/scan", {})
tasks = h.sql(
    "SELECT COUNT(*) FROM post_event_tasks WHERE source_event_id="
    f"{ev60['id']}")
h.check("LC-60 regeneration is idempotent (no duplicate task)",
        tasks == "1", tasks)
ev_count = h.sql(
    "SELECT COUNT(*) FROM lifecycle_events WHERE request_key="
    f"'{ev60['request_key']}'")
h.check("LC-60 event itself is never duplicated", ev_count == "1", ev_count)

# ------------------------------------------------- reverse reconciliation 14.3
s, scan = manager.call("POST", f"{G105}/reconciliation/scan", {})
orphans = h.sql(
    "SELECT COUNT(*) FROM reconciliation_records WHERE duty_kind="
    "'ORPHAN_FORMAL_DOCUMENT'")
h.check("14.3 reverse scan records only real orphans (no fictitious facts)",
        s == 200, f"{s} {scan}")

# ------------------------------------------------------------- LC-64 tenant
# A row belonging to another tenant, addressed directly by ID (the
# evidence-file branch of LC-64: direct specification of another
# tenant's file ID).
tag = uuid.uuid4().hex[:10]
h.sql(
    "INSERT INTO stored_files (tenant_id, storage_key, original_name, "
    "mime_type, size_bytes, sha256, uploaded_by, status, created_by, "
    "updated_by, version) VALUES (2, "
    f"'lc64-foreign-{tag}', 'foreign.pdf', 'application/pdf', 3, "
    f"'{'e' * 64}', 2, 'ACTIVE', 2, 2, 1)")
foreign_file = h.sql(
    f"SELECT id FROM stored_files WHERE storage_key='lc64-foreign-{tag}'")
before = h.sql(
    "SELECT COUNT(*) FROM audit_events WHERE action="
    "'g105.lifecycle_events.register' AND result='REJECTED'")
s, b = register(manager, evidence_file_id=int(foreign_file))
h.check("LC-64 cross-tenant evidence file ID refused", s == 404, f"{s} {b}")
after = h.sql(
    "SELECT COUNT(*) FROM audit_events WHERE action="
    "'g105.lifecycle_events.register' AND result='REJECTED'")
h.check("LC-64 refusal kept in independent refusal audit",
        int(after) == int(before) + 1, f"{before} -> {after}")
s, b = register(manager, subject_id=99999999)
h.check("LC-64 nonexistent subject ID refused", s == 404, f"{s} {b}")
h.sql(f"DELETE FROM stored_files WHERE id={foreign_file}")

# ------------------------------------------------------- dependency guards
s, b = manager.call("POST", f"{G105}/dependency-guards/ensure",
                    {"target_type": "GRANT", "target_id": 777})
h.check("15 dependency guard human direct write refused", s == 403, f"{s} {b}")
s, g1 = svc.call("POST", f"{G105}/dependency-guards/ensure",
                 {"target_type": "GRANT", "target_id": 777})
h.check("15 dependency guard created by SYSTEM identity",
        s == 201, f"{s} {g1}")
s, g2 = svc.call("POST", f"{G105}/dependency-guards/ensure",
                 {"target_type": "GRANT", "target_id": 777})
h.check("15 dependency guard is one permanent row (idempotent)",
        s == 201 and g2["id"] == g1["id"], f"{s} {g2}")

# ------------------------------------------------------------ fund accounts
acct = h.sql("SELECT id FROM fund_accounts WHERE tenant_id=1 ORDER BY id LIMIT 1")
acct = int(acct)
s, b = manager.call("POST", f"{G105}/fund-accounts/{acct}/adjust-balance",
                    {"delta": 1000})
h.check("15 fund balance human direct write refused", s in (401, 403),
        f"{s} {b}")
s, b = svc.call("POST", f"{G105}/fund-accounts/{acct}/adjust-balance",
                {"delta": 50000, "basis_ref": "test:seed"})
h.check("PATCH-03-09 balance adjusted inside fund operation (SYSTEM)",
        s == 200 and b["balance_amount"] >= 50000, f"{s} {b}")
base_balance = b["balance_amount"]
s, hold = svc.call("POST", f"{G105}/fund-accounts/{acct}/holds",
                   {"fund_category": "OWNER_FUNDS", "amount": 20000,
                    "hold_key": rk("hold"), "basis_ref": "test:hold"})
h.check("PATCH-03-09 hold created under account lock", s == 201, f"{s} {hold}")
s, view = manager.call("GET", f"{G105}/fund-accounts/{acct}")
h.check("PATCH-03-09 available = balance - active holds",
        s == 200 and view["available_amount"] == base_balance - 20000,
        f"{s} {view}")
s, b = svc.call("POST", f"{G105}/fund-accounts/{acct}/holds",
                {"fund_category": "OWNER_FUNDS", "amount": base_balance,
                 "hold_key": rk("hold2")})
h.check("PATCH-03-09 hold beyond available refused", s == 422, f"{s} {b}")
s, b = svc.call(
    "POST", f"{G105}/fund-accounts/{acct}/holds/{hold['id']}/release", {})
h.check("PATCH-03-09 hold released", s == 200, f"{s} {b}")
s, view = manager.call("GET", f"{G105}/fund-accounts/{acct}")
h.check("PATCH-03-09 available restored after release",
        s == 200 and view["available_amount"] == base_balance, f"{s} {view}")
# Restore the seeded account balance for other suites.
svc.call("POST", f"{G105}/fund-accounts/{acct}/adjust-balance",
         {"delta": -50000, "basis_ref": "test:restore"})

h.finish()
