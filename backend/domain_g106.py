"""G1-06 B1 import foundation: onboarding plans, source namespaces,
import jobs with the section 2.3 state machine, the job_executions
attempt model (spec 1.3), the MASTER-track posting executor, the
section 2.4 post-unknown resolution protocol with posting-generation
fencing, and the permanent master source registry (spec 2.5).

Implements the frozen G1-06 spec V0.5.1 sections 1.2 / 1.3 / 2.1-2.5
(B1 batch scope; see the build brief and acceptance record section 2):

- onboarding_plans approval validation (1.2): a REQUIRED scope must
  carry an object-level criterion (an identity list or an identity-set
  digest); counts + amount control totals alone never prove
  completeness. NOT_APPLICABLE requires a reason. A plan whose scopes
  are empty or all NOT_APPLICABLE cannot be approved.
- source_namespaces are registered / retired by executive only; a job
  may only reference an ACTIVE registered namespace.
- import jobs (physical table onboarding_import_jobs; the legacy
  import_jobs table is a different in-service feature and is untouched)
  follow the 2.3 state machine exactly, one transition service, every
  transition audited. POSTING -> POSTED is never reachable through the
  generic transition: only the posting transaction / the 2.4 protocol
  may establish POSTED. Cancellation after POSTING is refused;
  cancellation and submission serialise on the job row lock.
- input hash (2.3 / 9.2 calibre): canonical hash over the staging
  rows' payload_hash set + mapping binding + declared_totals. It is
  bound as approval_package_hash when the job enters APPROVAL_PENDING;
  any later input change expires the approval (APPROVAL_EXPIRED),
  checked again immediately before POSTING.
- job_executions (1.3): idempotency_key is the logical execution
  identity; a duplicate trigger returns the existing logical execution
  and never creates a second one. Retries append a new attempt_no;
  old attempts are never overwritten. Only one RUNNING attempt per
  key. A RUNNING attempt older than STALE_RUNNING_THRESHOLD_SECONDS
  is swept to UNKNOWN with an audit record; nothing auto-reruns.
- execute_posting (MASTER track in full; OPENING track passes only
  zero-candidate jobs through receipt + state, per the coordinator's
  batch-boundary ruling disclosed in the review package): one
  transaction -- job row lock re-acquired, the attempt's fixed
  posting_generation must equal the job's current generation, roots
  are registered in master_source_registry, posting_receipts is
  written, the job becomes POSTED and the candidate rows are copied
  to import_evidence_archive. Same key + same payload + same target
  is an idempotent hit; same key + different payload rolls the whole
  transaction back, records E-DUP-ROOT and leaves the job
  POST_FAILED. A REVOKED root re-introduced with its original
  payload appends a RESTORE correction; a second root is never
  created (INV-B / IM-E01).
- resolve_post_unknown (2.4): only POST_UNKNOWN jobs are considered;
  an established POSTED is never overwritten. Judgement requires the
  termination proof first (execution record in a final state AND no
  live DB transaction/lock under that execution's worker connection);
  without proof the job stays POST_UNKNOWN (proof_pending) and
  nothing is retried automatically. With proof: receipt present and
  counts matching the approval package -> COMMITTED (job POSTED);
  no trace in the registry / targets -> ROLLED_BACK (job
  POST_FAILED); otherwise the job stays POST_UNKNOWN with an audit
  escalation record (operation_cases is B6 scope). Both judgements
  advance posting_generation, which permanently fences the old
  attempt (its fixed generation no longer matches).

Self-assigned error codes (the section 8 catalogue is B5 scope; these
are used consistently inside this batch and disclosed in the review
package): E-PLAN-EMPTY, E-PLAN-CRITERIA, E-PLAN-NA-REASON,
E-PLAN-ALL-NA, E-NS-UNREGISTERED, E-NS-RETIRED, E-JOB-PLAN-MISSING,
E-JOB-OPENING-DATES, E-TRANSITION, E-POST-DIRECT, E-POST-VIA-EXECUTE,
E-POST-STATE, E-POST-SCOPE, E-POST-TARGET, E-APPROVAL-EXPIRED,
E-NOT-EXPIRED, E-DUP-ROOT, E-FENCED, E-EXEC-RUNNING,
E-REVERSAL-GUARD.

B3 batch (spec section 6, coordinator pre-rulings in the build brief
section 4): M5 management contracts and M6 leases (with contract_units
and lease_parties children) become parseable categories
MGMT_CONTRACT / CONTRACT_UNIT / LEASE / LEASE_PARTY on the same intake
machinery. Established states are reachable only through this posting
path (the section 6.3 migration entry): the whitelists are
MGMT_CONTRACT {ACTIVE, ENDED} and LEASE {SIGNED, OCCUPIED,
TERMINATION_PENDING, ENDED}; DRAFT and any other stated state are
rejected, a missing state is HELD (never inferred). Every M5 / M6 row
must carry a source evidence reference and a migration baseline date;
a missing one is HELD. Posting is aggregate-atomic (spec 2.6): a
HELD / REJECTED mandatory child holds the whole aggregate, a rejected
parent posts no children. Contract rows run the section 5.3 share gate
at validation and again inside the posting transaction over the
merged newest state (O-B2-1), together with the M-026 coverage
uniqueness and party-standing re-checks. Terms V1 is generated
atomically with the contract (source MIGRATION, effective_from = the
migration baseline date). lease_parties rows are registered as
LEASE_PARTY roots whose identity key is the parent lease root key
plus the derived child identifier (role + party source key +
valid_from, spec 3.5); contract_units carry no root and belong to the
parent contract's root. Lease mirrors are derived from the current
lease_parties rows; a source mirror value that disagrees makes the
lease row HELD (the derived value wins, the source value stays as
evidence in staging / registry payloads). Migration obligations
(M-032) are recorded in migration_obligation_notes in the same
transaction; PENDING / UNKNOWN obligations also create the owning
frozen domain's formal record in its earliest state (document
DRAFT / renewal case OPEN / termination case OPEN) holding the note
id, DONE obligations are evidence only. A note closes only when its
domain record reaches its completion state
(try_close_obligation_notes). Self-assigned B3 codes:
E-SHARE-GATE, E-LEASE-PARTY, W-MIGRATION-STATE-UNKNOWN,
W-MIGRATION-EVIDENCE, W-REF-UNRESOLVED, W-ASSIGNEE-UNRESOLVED,
W-FEE-PLAN-UNRESOLVED, W-DESTINATION-UNREGISTERED,
W-FEE-PLAN-UNRESOLVED, W-DESTINATION-UNCONFIRMED, W-SHARE-GATE-CHANGED.

B4 batch (spec section 7, coordinator pre-rulings in acceptance
section 10.4): the OPENING track is posted in full. Sheet kinds
F1-F11 (object categories OPENING_BALANCE .. UNRESOLVED) are received
on the same intake machinery; execute_posting replaces the B1
E-POST-SCOPE pass-through with a real OPENING branch: one
migration_batches row per job, permanent roots in
migration_batch_items, per-object landing per the section 7.3
matrix, the section 7.4 two-layer attribution model
(opening_fund_segments / opening_allocations, segment identity
derived from the attribution basis only), the section 7.5
UNVERIFIABLE execution block (set in the same transaction, SYSTEM),
the section 7.6 completeness declaration (dedicated endpoint) and
the in-transaction revalidation of accounts / destinations /
payees. F1 fixes the per-account migration cutoff on fund_accounts
(section 7.2), which the g103 bank-import cutoff guard consumes
additively (INV-A). Self-assigned B4 codes: W-EVIDENCE-MISSING,
W-OPENING-REF, W-CUSTODIAN-MISMATCH, W-SEGMENT-OCCUPIED,
W-SEGMENT-OVERFLOW, W-DECLARATION-UNKNOWN, E-DECLARATION-MISSING,
E-REVALIDATION, E-SEGMENT-OVERFLOW.

B5 module A (spec section 8, build brief section 4): the error-code
catalogue is closed and structural -- ERROR_CATALOG below is the
single registry (frozen section 8.2 codes, the B1-B4 self-assigned
codes inventoried from the emission sites, and the B5 additions), and
record_import_error refuses any code outside it (E-CATALOG). The
disposition endpoint (section 8.1 / T-9) records ACCEPT /
MAP_TO_EXISTING / REJECT against recorded error codes and
revalidates the row in the same transaction; validate_job_rows is
disposition-aware and re-evaluates aggregate groups and section 8.4
reference propagation (E-REF / E-REF-REJECTED) on every run. The
section 4.2 missing-field warnings W-KANA-MISSING and
W-REPRESENTATIVE-MISSING (F-B2-2) are ordinary WARNINGs
(candidate_flag stays 1, never HELD); the representative warning
fires only for a corporation that is a contract party. The error
report surface (section 8.3) offers code filtering, source /
contract key search, root-cause links, one-shot revalidation with a
diff, paging at 500 rows and stored_files-backed report versions;
section 8.5 subset reconciliation and plan completeness are exposed
as separate judgements (subset_status / plan_completeness). New B5
codes: E-DISPOSITION-INPUT, E-DISPOSITION-STATE, E-DISPOSITION-SCOPE,
E-DISPOSITION-AUTHORITY, E-CATALOG, E-REF, E-REF-REJECTED,
W-KANA-MISSING, W-REPRESENTATIVE-MISSING. Frozen section 8.2 codes
registered ahead of their emitting batches: E-GATE-PLAN, E-CUTOFF,
E-ALLOC-DOUBLE, E-FUND-EQ, E-CTRL-TOTAL.

B5 module B (spec sections 9.1-9.3, build brief section 5): the
dry-run endpoint (POST /jobs/{id}/dry-run) drives the DRY_RUNNING ->
DRY_RUN_DONE / DRY_RUN_FAILED edges with a versioned landing
prediction report (counts, amounts, the deposit equation, an
occupancy recomputation and a conflict list); the report body is a
new stored_files version under the IMPORT_JOB link and its metadata
row lives in import_dry_run_reports (C-6). The approval package
(section 9.2) is completed: compute_input_hash now aggregates the
disposition set, an external-dependency truth snapshot (referenced
account standing, destination versions, the existing shares
composition and the existing root-registry state, with a capture
time and a summary hash), the declared control totals, the
completeness declaration hash, the candidate-subset set hash, the
latest dry-run report hash and the plan version. The snapshot is
stored on the job at package binding and re-read inside the first
posting transaction (after the job row lock, before any candidate
row is read -- M-059); a mismatch submits nothing and expires the
approval. The shared-lock discipline (C-1, method 1) applies the
order job row -> namespace row -> target entity rows on every write
path that can change an approval target. Section 9.3: a validation
run by a manager (or executive) is recorded as VALIDATED, a run by
hq_finance only as PRECHECK (it never creates VALIDATED); unposted
rows are supplemented only through a new job that references the
original (origin_job_id) and walks validation, dry-run and approval
again. New code: E-DRYRUN-STATE.
"""

import csv
import hashlib
import io
import json
import math
import os
import re
import unicodedata
import uuid
import zipfile
from datetime import date, datetime, timedelta
from fractions import Fraction

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pymysql.err import IntegrityError, OperationalError

from backend.deployment_context import deployment_tenant_id

TENANT_ID = deployment_tenant_id()
router = APIRouter(prefix="/api/rental/g106")

NORMALIZED_ROLES = {
    "executive": "executive", "administrator": "executive",
    "hq_staff": "hq_finance", "finance": "hq_finance",
    "store_manager": "manager", "advisor": "advisor", "hr": "hr",
    "owner": "owner",
}

# 正本 entry list, machine-extracted from the G102–G106 and rental.py
# route tables on 2026-12-13 and collated against their parent modules.
D_GATE_MATRIX = {
    "invoice_generate": ("DENY", "POST /api/rental/charges/generate", "rental.py"),
    "payment_allocation": ("DENY", "POST /api/rental/g103/payments/{row_id}/allocations", "domain_g103.py"),
    "fund_occupation": ("DENY", "POST /api/rental/g103/settlements/{row_id}/finalize", "domain_g103.py"),
    "expense_payment": ("DENY", "POST /api/rental/g103/expenses/direct-payments", "domain_g103.py"),
    "remittance_instruction": ("DENY", "POST /api/rental/g103/payment-instructions", "domain_g103.py"),
    "remittance_file_generate": ("DENY", "POST /api/rental/g103/payment-instructions/{row_id}/lines/{line_id}/submit-to-bank", "domain_g103.py"),
    "refund_execute": ("DENY", "POST /api/rental/g103/tenant-refunds/{row_id}/execute", "domain_g103.py"),
    "month_close_prepare": ("DENY", "POST /api/rental/g103/month-closes/{month}/prepare", "domain_g103.py"),
    "month_close_execute": ("DENY", "POST /api/rental/g103/month-closes/{month}/close", "domain_g103.py"),
    "first_settlement_generate": ("DENY", "POST /api/rental/g103/settlements/generate", "domain_g103.py"),
    "management_fee_generate": ("DENY", "POST /api/rental/g103/management-fees/generate", "domain_g103.py"),
    "external_delivery": ("DENY", "POST /api/rental/g104/deliveries/execute", "domain_g104.py"),
    "master_data_reference_edit": ("ALLOW", "POST /api/rental/g106/plans", "domain_g106.py"),
    "trial_calculation": ("ALLOW", "GET /api/rental/g102/recalc/management-fee", "domain_g102.py"),
    "bank_statement_evidence_import": ("ALLOW", "POST /api/rental/g103/bank-imports", "domain_g103.py"),
    "bank_statement_classify": ("ALLOW", "POST /api/rental/g103/bank-transactions/{row_id}/classify", "domain_g103.py"),
    "bank_result_registration": ("ALLOW", "POST /api/rental/g103/payment-instructions/{row_id}/lines/{line_id}/bank-result", "domain_g103.py"),
    "existing_fact_confirmation": ("ALLOW", "POST /api/rental/g103/transfers/{row_id}/confirm", "domain_g103.py"),
}

D_SNAPSHOT_KINDS = ("DECLARED", "VALIDATED", "POSTED")
D_UNRESOLVED_EVIDENCE_FIELDS = ("evidence_file_id", "evidence_ref", "bank_evidence_ref")


# Spec 1.3: a RUNNING execution older than this threshold (seconds) is
# considered stale and is swept to UNKNOWN. Stated as a constant, per
# the build brief.
STALE_RUNNING_THRESHOLD_SECONDS = 900

PLAN_STATUSES = (
    "DRAFT", "IN_PROGRESS", "READY_FOR_FIRST_MONTH", "COMPLETED",
    "SUSPENDED")
PLAN_EDGES = {
    "DRAFT": {"SUSPENDED"},
    "IN_PROGRESS": {"READY_FOR_FIRST_MONTH", "SUSPENDED"},
    "READY_FOR_FIRST_MONTH": {"COMPLETED", "SUSPENDED"},
    "SUSPENDED": {"IN_PROGRESS"},
    "COMPLETED": set(),
}

JOB_STATUSES = (
    "RECEIVED", "PARSING", "PARSE_FAILED", "VALIDATING",
    "VALIDATION_DONE", "DRY_RUNNING", "DRY_RUN_DONE", "DRY_RUN_FAILED",
    "APPROVAL_PENDING", "APPROVED", "APPROVAL_EXPIRED",
    "APPROVAL_REJECTED", "POSTING", "POSTED", "POST_FAILED",
    "POST_UNKNOWN", "RECONCILING", "RECONCILED", "CLOSED",
    "CANCELLED", "REVERSED")

# Spec 2.3 edge set. POSTING is entered only by execute_posting and
# POSTED is established only by the posting transaction / the 2.4
# protocol, so neither appears as a generic target here; the POSTING
# row lists only its non-POSTED exits for completeness of the record
# (they too are driven by the executor / protocol, not by callers).
JOB_EDGES = {
    "RECEIVED": {"PARSING", "CANCELLED"},
    "PARSING": {"PARSE_FAILED", "VALIDATING", "CANCELLED"},
    "PARSE_FAILED": set(),
    "VALIDATING": {"VALIDATION_DONE", "CANCELLED"},
    "VALIDATION_DONE": {"DRY_RUNNING", "CANCELLED"},
    "DRY_RUNNING": {"DRY_RUN_DONE", "DRY_RUN_FAILED", "CANCELLED"},
    "DRY_RUN_FAILED": {"VALIDATION_DONE"},
    "DRY_RUN_DONE": {"VALIDATION_DONE", "APPROVAL_PENDING", "CANCELLED"},
    "APPROVAL_PENDING": {"APPROVED", "APPROVAL_EXPIRED",
                         "APPROVAL_REJECTED", "CANCELLED"},
    "APPROVAL_REJECTED": {"DRY_RUN_DONE"},
    "APPROVED": {"APPROVAL_EXPIRED", "CANCELLED"},
    "APPROVAL_EXPIRED": {"DRY_RUN_DONE"},
    "POSTING": {"POST_FAILED", "POST_UNKNOWN"},
    "POST_FAILED": {"APPROVED", "APPROVAL_EXPIRED"},
    "POST_UNKNOWN": set(),
    "POSTED": {"RECONCILING", "REVERSED"},
    "RECONCILING": {"RECONCILED"},
    "RECONCILED": {"CLOSED", "REVERSED"},
    "CLOSED": {"REVERSED"},
    "CANCELLED": set(),
    "REVERSED": set(),
}

EXECUTION_FINAL_STATES = {"SUCCEEDED", "FAILED", "UNKNOWN"}

# Spec 8.2 closed catalogue (B5 module A): the frozen section 8.2
# registry plus every self-assigned code B1-B4 emitted (inventoried
# from the emission sites in this module; the docstring listings and
# the live emissions agree) plus the B5 additions. record_import_error
# enforces membership; adding a code anywhere without registering it
# here fails structurally.
ERROR_CATALOG = frozenset({
    # B6 module B self-assigned (parallel runs / cutover, spec 11.3)
    "E-EXEC-RIGHT", "E-PARALLEL-TRANSITION", "E-TAKEOVER-STATE",
    "E-TAKEOVER-ROOT", "E-TAKEOVER-IDENTITY", "E-TAKEOVER-KIND",
    "E-CUTOVER-STATE", "E-CUTOVER-PACKAGE", "E-CUTOVER-HELD",
    "E-CUTOVER-FUND-DIFF", "E-DECISION-STATE",
    # frozen section 8.2
    "E-VALUE", "E-FORMULA-KEY", "E-RESOURCE", "E-GATE-PLAN",
    "E-CUTOFF", "E-ALLOC-DOUBLE", "E-FUND-EQ", "E-CTRL-TOTAL",
    "W-FORMULA", "W-DUP-HEURISTIC", "W-MIRROR", "W-STATUS-REF",
    # B1 self-assigned (ratified)
    "E-PLAN-EMPTY", "E-PLAN-CRITERIA", "E-PLAN-NA-REASON",
    "E-PLAN-ALL-NA", "E-NS-UNREGISTERED", "E-NS-RETIRED",
    "E-JOB-PLAN-MISSING", "E-JOB-OPENING-DATES", "E-TRANSITION",
    "E-POST-DIRECT", "E-POST-VIA-EXECUTE", "E-POST-VIA-PROTOCOL",
    "E-POST-STATE", "E-POST-SCOPE", "E-POST-TARGET",
    "E-APPROVAL-EXPIRED", "E-NOT-EXPIRED", "E-DUP-ROOT", "E-FENCED",
    "E-EXEC-RUNNING", "E-REVERSAL-GUARD", "E-FILE-STATE",
    "E-TEMPLATE", "E-DOMAIN", "E-TYPE",
    # B2 self-assigned (ratified)
    "W-SHARE-INCOMPLETE", "W-BRANCH-DEFAULT", "E-DUP-BIZKEY",
    # B3 self-assigned (ratified)
    "E-SHARE-GATE", "E-LEASE-PARTY", "E-COVERAGE-DUP",
    "E-PARTY-NOT-ACTIVE", "W-MIGRATION-STATE-UNKNOWN",
    "W-MIGRATION-EVIDENCE", "W-REF-UNRESOLVED",
    "W-ASSIGNEE-UNRESOLVED", "W-FEE-PLAN-UNRESOLVED",
    "W-DESTINATION-UNREGISTERED", "W-DESTINATION-UNCONFIRMED",
    "W-SHARE-GATE-CHANGED", "W-AGGREGATE-CHILD",
    "W-AGGREGATE-PARENT", "W-MIRROR-MISMATCH",
    # B4 self-assigned (ratified)
    "W-EVIDENCE-MISSING", "W-OPENING-REF", "W-CUSTODIAN-MISMATCH",
    "W-SEGMENT-OCCUPIED", "W-SEGMENT-OVERFLOW",
    "W-DECLARATION-UNKNOWN", "E-DECLARATION-MISSING",
    "E-REVALIDATION", "E-SEGMENT-OVERFLOW", "E-TRACK-MIX",
    "E-OPENING-NONCANDIDATE",
    # B6 module A additions (operation_cases / go-live report)
    "E-CASE-TYPE", "E-CASE-OWNER", "E-CASE-REF", "E-CASE-DUE",
    "E-CASE-IMPACT", "E-CASE-CONFIRMATION", "E-CASE-CODE-DUP",
    "E-CASE-TRANSITION", "E-CASE-CLOSURE-BASIS", "E-REPORT-PLAN",
    "E-REPORT-CONFIRMATION",
    # B5 additions
    "E-DISPOSITION-INPUT", "E-DISPOSITION-STATE",
    "E-DISPOSITION-SCOPE", "E-DISPOSITION-AUTHORITY", "E-CATALOG",
    "E-REF", "E-REF-REJECTED", "E-DRYRUN-STATE",
    "W-KANA-MISSING", "W-REPRESENTATIVE-MISSING",
    # B5 sections 9.4-9.6 / 10 additions (modules C and D emitted
    # these from their own sections; registered here at integration
    # so the closed catalogue covers every literal in this module)
    "E-CORRECTION-ALLOCATION", "E-CORRECTION-APPROVER",
    "E-CORRECTION-STATE", "E-MASTER-SUBSET",
    "E-RECONCILE-CONFIRMED", "E-RECONCILE-STALE",
    "E-GATE-AMBIGUOUS", "E-GATE-CLOSED",
    "E-RECONCILE-STATE", "E-RECONCILER-QUALIFICATION", "E-RECOVERY-PRECONDITION",
    "E-RECOVERY-QUALIFICATION", "E-RECOVERY-STATE", "E-REVERSAL-APPROVER",
    "E-REVERSAL-DEPENDENCY", "E-REVERSAL-STATE", "E-REVOCATION-APPROVER",
    "E-REVOCATION-REFERENCED", "E-REVOKED-ENTITY", "E-UNRESOLVED",
    # B6 module C additions (section 11.2 shadow calculation)
    "E-SHADOW-TABLE", "E-SHADOW-ENGINE", "E-SHADOW-LEAK",
    # B7 module A additions (section 12.3 mapping rules)
    "E-MAP-CONFLICT", "E-MAP-MISSING", "E-MAP-INPUT",
    "E-JOURNAL-INPUT",
    # B7 module B additions (section 12.4)
    "E-JOURNAL-CORRECTION", "E-JOURNAL-EXPORT", "E-JOURNAL-COVERAGE",
    "E-JOURNAL-CONFIRM", "E-JOURNAL-STATE",
    # B7 module C additions (section 12.5 opening linkage / 12.6
    # format adapters)
    "E-OPENING-RULE-MISSING", "E-OPENING-ALL-ENTERED",
    "E-OPENING-UNBALANCED", "E-OPENING-EMPTY", "E-OPENING-STATE",
    "E-FORMAT-CODE-MISSING",
    # B7 module D additions (section 13 accounting reports)
    "E-REPORT-PERIOD", "E-REPORT-SOURCE", "E-REPORT-BATCH",
    # B8 module A additions (section 14 owner portal)
    "E-PORTAL-EVIDENCE", "E-PORTAL-STATE", "E-PORTAL-SUSPENDED",
    "E-PORTAL-QUALIFICATION", "E-PORTAL-INVITATION",
    "E-PORTAL-INVITATION-EXPIRED", "E-PORTAL-SUCCESSION",
    "E-PORTAL-PARTY", "E-PORTAL-BINDING", "E-PORTAL-DELIVERY-TARGET",
    "E-PORTAL-PACKAGE",
    "E-PORTAL-PAPER-BULK", "E-PORTAL-PAPER-EVIDENCE",
    "E-PORTAL-FILE-INTEGRITY",
    # B8 module B additions (section 15 data-return export)
    "E-UNCLASSIFIED", "E-CLASS-INPUT", "E-CLASS-BASIS",
    "E-CLASS-APPROVER", "E-CLASS-STATE", "E-EXPORT-INPUT",
    "E-EXPORT-APPROVER", "E-EXPORT-TRANSITION",
    "E-EXPORT-DOWNLOADER", "E-EXPORT-STEPUP", "E-EXPORT-EXPIRED",
    "E-EXPORT-QUALIFICATION", "E-EXPORT-INTEGRITY",
    "E-EXPORT-FILE-INTEGRITY",
    # B8 module C additions (section 16 manual / tickets / notices)
    "E-MANUAL-VERSION", "E-MANUAL-PATH", "E-TICKET-INPUT",
    "E-TICKET-REF", "E-TICKET-TRANSITION", "E-TICKET-STATE",
    "E-NOTICE-INPUT", "E-NOTICE-SIGNATURE", "E-NOTICE-SCOPE",
    "E-NOTICE-CHAIN", "E-NOTICE-KEY",
    # B8 module D additions (section 17 audit anchoring)
    "E-ANCHOR-REQUEST", "E-ANCHOR-SUSPENDED", "E-ANCHOR-STATE",
    "E-ANCHOR-EXHAUSTED", "E-ANCHOR-STORE", "E-ANCHOR-CHANNEL",
})

# Codes whose presence makes a row HELD (non-candidate) until a
# disposition resolves them (spec 8.1 closed set of approval
# warnings, extended by the B3 / B4 held sets defined in the route
# factory below; this module-level set is the section 8.1 core).
HELD_WARNING_CODES = {"W-DUP-HEURISTIC", "W-MIRROR", "W-STATUS-REF"}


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


def _loads(value):
    if value is None or isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _payload_hash(payload):
    return _sha256(_canonical(payload))


def _normalize_bank_fact_component(value):
    """Mechanical normalisation only (spec 11.3 / B6-C-2): Unicode
    NFKC (full-width -> half-width forms) and removal of every
    whitespace character. No name-similarity or semantic matching is
    ever applied."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    return "".join(ch for ch in text if not ch.isspace())


def canonical_bank_fact_key_detailed(account_ref, txn_date, amount,
                                     counterparty, bank_ref):
    """The single shared canonical bank-fact identity (spec 11.3,
    M-074): derived deterministically from account + transaction
    date + amount + counterparty + bank transaction reference, as a
    SHA-256 over the mechanically normalised components. Used by the
    incremental takeover registration and by the normal bank-import
    dedupe alike. Returns (key, held_reasons); the key is None when
    the identity cannot be derived with certainty -- such a fact is
    HELD and must never be matched by amount alone."""
    reasons = []
    account = _normalize_bank_fact_component(account_ref)
    if not account:
        reasons.append("account_ref")
    date_text = str(txn_date)[:10] if txn_date is not None else ""
    if not date_text:
        reasons.append("txn_date")
    amount_int = None
    if amount is None:
        reasons.append("amount")
    else:
        try:
            amount_int = int(amount)
        except (TypeError, ValueError):
            reasons.append("amount")
    counterparty_n = _normalize_bank_fact_component(counterparty)
    if not counterparty_n:
        reasons.append("counterparty")
    ref = _normalize_bank_fact_component(bank_ref)
    if not ref:
        reasons.append("bank_ref")
    if reasons:
        return None, reasons
    joined = "|".join((account, date_text, str(amount_int),
                       counterparty_n, ref))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest(), []


def canonical_bank_fact_key(account_ref, txn_date, amount, counterparty,
                            bank_ref):
    key, _reasons = canonical_bank_fact_key_detailed(
        account_ref, txn_date, amount, counterparty, bank_ref)
    return key


class _PostingFailure(Exception):
    """A posting-transaction failure that rolls the whole transaction
    back and leaves the job POST_FAILED with the reason recorded
    (spec 2.3 confirmed-rollback path)."""

    def __init__(self, error_code, staging_row_id, message):
        super().__init__(message)
        self.error_code = error_code
        self.staging_row_id = staging_row_id
        self.message = message


class _ApprovalExpiredInTxn(Exception):
    """Raised inside the posting transaction when the M-059
    start-of-posting recheck finds the approval package stale. The
    posting transaction rolls back; the caller commits the
    APPROVAL_EXPIRED transition in a separate step."""


class _DupRoot(_PostingFailure):
    def __init__(self, source_identity_key, staging_row_id):
        super().__init__(
            "E-DUP-ROOT", staging_row_id,
            f"E-DUP-ROOT: {source_identity_key}")
        self.source_identity_key = source_identity_key




def f11_payload_amount(source_payload):
    """B6-C-10 (F-B4-1 / T-12): the single reader for an F11
    (UNRESOLVED) item's amount. The amount is taken from the item's
    payload only; the ledger columns (source_amount / posted_amount,
    which are 0 / NULL for F11 by the section 7.3 matrix) are never
    consulted, and neither is any amount_applicable ledger flag.
    Returns None when the payload carries no numeric amount (amount
    not applicable -- a fabricated 0 is never produced)."""
    payload = _loads(source_payload)
    if not isinstance(payload, dict):
        return None
    amount = payload.get("amount")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):
        return None
    return int(amount)

def register_g106_routes(app, connect, require_actor, audit,
                         normalize_role=None,
                         g104_check_provision_gate=None,
                         g104_issue_execution_receipt=None,
                         step_up_check=None):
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
    g106_write = require_roles("manager", "executive")
    g106_read = require_roles("executive", "hq_finance", "manager")

    # -- shared helpers (same discipline as domain_g105) --------------
    def get(db, table, row_id, *, lock=False):
        row = db.execute(
            f"SELECT * FROM {table} WHERE tenant_id=? AND id=?"
            + (" FOR UPDATE" if lock else ""),
            (TENANT_ID, row_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "対象データが見つかりません")
        return row

    def insert(db, actor, table, values):
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"INSERT INTO {table} (tenant_id, created_by, updated_by, {columns}) "
            f"VALUES (?, ?, ?, {placeholders})",
            (TENANT_ID,
             actor.user_id if actor else None,
             actor.user_id if actor else None,
             *values.values()),
        )
        return db.execute("SELECT LAST_INSERT_ID() AS id").fetchone()["id"]

    def insert_append(db, actor, table, values):
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"INSERT INTO {table} (tenant_id, created_by, {columns}) "
            f"VALUES (?, ?, {placeholders})",
            (TENANT_ID, actor.user_id if actor else None,
             *values.values()),
        )
        return db.execute("SELECT LAST_INSERT_ID() AS id").fetchone()["id"]

    def update(db, actor, table, row, values):
        if not values:
            return
        assignments = ", ".join(f"{key}=?" for key in values)
        result = db.execute(
            f"""UPDATE {table} SET {assignments}, updated_by=?, updated_at=UTC_TIMESTAMP(6),
                version=version+1
                WHERE tenant_id=? AND id=? AND version=?""",
            (*values.values(), actor.user_id if actor else None,
             TENANT_ID, row["id"], row["version"]),
        )
        if result.rowcount != 1:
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

    def record_procedure_completion(db, actor, kind, target_ref, job_id,
                                    batch_id, prerequisite_result):
        record_id = insert_append(db, actor, "procedure_completion_records", {
            "procedure_kind": kind, "target_ref": str(target_ref),
            "job_id": job_id, "batch_id": batch_id,
            "performed_by": actor.user_id, "completed_at": datetime.utcnow(),
            "prerequisite_result": _canonical(prerequisite_result),
        })
        audit106(db, actor, "g106.procedure.completed",
                 "procedure_completion_records", record_id, ref=kind)
        return record_id

    def procedure_completion_exists(db, kind, *, job_id=None, batch_id=None,
                                    target_ref=None):
        sql = ("SELECT 1 FROM procedure_completion_records "
               "WHERE tenant_id=? AND procedure_kind=?")
        args = [TENANT_ID, kind]
        for column, value in (("job_id", job_id), ("batch_id", batch_id),
                              ("target_ref", target_ref)):
            if value is not None:
                sql += f" AND {column}=?"
                args.append(value)
        return db.execute(sql + " LIMIT 1", tuple(args)).fetchone() is not None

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

    def audit106(db, actor, action, target_type, target_id, *,
                 result="SUCCEEDED", ref=None, note=None):
        detail = {"result": result}
        if ref is not None:
            detail["ref"] = ref
        if note is not None:
            detail["note"] = note
        role_override = None
        if actor is not None and getattr(actor, "user_id", None) is None:
            role_override = getattr(actor, "account_role", None) or None
        return audit(
            db, actor.user_id if actor else None, action, target_type,
            target_id, json.dumps(detail, ensure_ascii=False, default=str),
            actor_role_override=role_override,
        )

    def present(row):
        if row is None:
            return None
        out = dict(row)
        for key, value in list(out.items()):
            if isinstance(value, (datetime, date)):
                out[key] = value.isoformat()
            elif isinstance(value, str) and value[:1] in ("{", "["):
                parsed = _loads(value)
                if isinstance(parsed, (dict, list)):
                    out[key] = parsed
        return out

    # -- approval package (spec 9.2 complete form) ---------------------
    # The package hash aggregates every input that decides the
    # posting result (spec 9.2 / M-058): the staging content, the
    # template and mapping bindings, the disposition aggregate, an
    # external-dependency truth snapshot, the declared control
    # totals, the completeness declaration, the candidate subset,
    # the latest dry-run report and the plan version. The snapshot
    # is stored on the job when the package is bound and re-read
    # inside the posting transaction (M-059).
    def _snapshot_party_id(db, job, key):
        row = db.execute(
            """SELECT target_entity_id FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? AND object_category='PARTY'
                 AND source_record_key=?""",
            (TENANT_ID, job["id"], key)).fetchone()
        if row is not None and row["target_entity_id"] is not None:
            return int(row["target_entity_id"])
        party = db.execute(
            """SELECT id FROM parties
               WHERE tenant_id=? AND party_code=?""",
            (TENANT_ID, key)).fetchone()
        if party is not None:
            return int(party["id"])
        root = find_root(
            db, f"{job['source_system']}:{job['source_namespace']}:"
                f"PARTY:{key}")
        if root is not None:
            return int(root["target_entity_id"])
        return None

    def _snapshot_unit_id(db, job, key):
        row = db.execute(
            """SELECT target_entity_id FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? AND object_category='UNIT'
                 AND source_record_key=?""",
            (TENANT_ID, job["id"], key)).fetchone()
        if row is not None and row["target_entity_id"] is not None:
            return int(row["target_entity_id"])
        root = find_root(
            db, f"{job['source_system']}:{job['source_namespace']}:"
                f"UNIT:{key}")
        if root is not None:
            return int(root["target_entity_id"])
        return None

    def approval_external_snapshot(db, job):
        """External-dependency truth for this job, read live: the
        standing of every referenced fund account, the destination
        version each contract row points at, the existing shares
        composition of every referenced unit and the registry state
        of every staging row's permanent root. Deterministic (no
        timestamps inside); the caller adds the capture time."""
        rows = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? ORDER BY id""",
            (TENANT_ID, job["id"])).fetchall()
        account_keys = set()
        dest_refs = set()
        unit_keys = set()
        for row in rows:
            payload = _loads(row["normalized_payload"]) or {}
            if payload.get("account_key"):
                account_keys.add(str(payload["account_key"]))
            if payload.get("payee_key") is not None \
                    and payload.get("destination_version") is not None:
                dest_refs.add((str(payload["payee_key"]),
                               int(payload["destination_version"])))
            # The shares composition binds only for units this
            # job's own SHARE rows will merge into. Units named
            # by contract / coverage rows are guarded at posting
            # time by the section 6 share gate, not by the package.
            if row["object_category"] == "SHARE" \
                    and payload.get("unit_key"):
                unit_keys.add(str(payload["unit_key"]))
        accounts = []
        qualification_accounts = []
        for code in sorted(account_keys):
            account = find_fund_account(db, code)
            accounts.append({
                "account_code": code,
                "exists": account is not None,
            })
            qualification_accounts.append({
                "account_code": code,
                "status": account["status"] if account else None,
                "is_simulated": (int(account["is_simulated"])
                                 if account else None),
                "migration_cutoff_date": (
                    str(account["migration_cutoff_date"])[:10]
                    if account is not None
                    and account["migration_cutoff_date"] else None),
            })
        destinations = []
        qualification_destinations = []
        for payee_key, version in sorted(dest_refs):
            party_id = _snapshot_party_id(db, job, payee_key)
            dest = (find_destination(db, party_id, version)
                    if party_id is not None else None)
            destinations.append({
                "payee_key": payee_key,
                "destination_version": version,
                "exists": dest is not None,
                "destination_id": (int(dest["id"]) if dest else None),
            })
            qualification_destinations.append({
                "payee_key": payee_key,
                "destination_version": version,
                "status": dest["status"] if dest else None,
                "confirmed_by": (int(dest["confirmed_by"])
                                 if dest is not None
                                 and dest["confirmed_by"] is not None
                                 else None),
            })
        shares = []
        for unit_key in sorted(unit_keys):
            unit_id = _snapshot_unit_id(db, job, unit_key)
            entries = []
            if unit_id is not None:
                for share in db.execute(
                        """SELECT party_id, share_numerator,
                                  share_denominator, valid_from, valid_to
                           FROM ownership_shares
                           WHERE tenant_id=? AND unit_id=? ORDER BY id""",
                        (TENANT_ID, unit_id)).fetchall():
                    entries.append([
                        int(share["party_id"]),
                        int(share["share_numerator"]),
                        int(share["share_denominator"]),
                        str(share["valid_from"])[:10],
                        (str(share["valid_to"])[:10]
                         if share["valid_to"] else None)])
            shares.append({"unit_key": unit_key, "unit_id": unit_id,
                           "shares": entries})
        roots = []
        for row in rows:
            key = job_identity_key(job, row)
            root = find_root(db, key)
            roots.append({
                "key": key,
                "exists": root is not None,
                "status": root["status"] if root else None,
                "target_entity_id": (int(root["target_entity_id"])
                                     if root else None),
                "current_hash": (current_root_hash(db, root)
                                 if root else None),
            })
        snapshot = {"accounts": accounts, "destinations": destinations,
                    "shares": shares, "roots": roots}
        snapshot["summary_hash"] = _sha256(_canonical(snapshot))
        snapshot["qualification"] = {
            "accounts": qualification_accounts,
            "destinations": qualification_destinations,
        }
        return snapshot

    def approval_components(db, job):
        rows = db.execute(
            """SELECT id, file_seq, sheet_kind, row_no, payload_hash,
                      candidate_flag, disposition, disposition_by,
                      disposition_at, disposition_note,
                      disposition_target_codes
               FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? ORDER BY id""",
            (TENANT_ID, job["id"])).fetchall()
        dispositions = [
            [int(r["id"]), r["disposition"],
             (int(r["disposition_by"])
              if r["disposition_by"] is not None else None),
             (str(r["disposition_at"]) if r["disposition_at"] else None),
             r["disposition_note"],
             _loads(r["disposition_target_codes"])]
            for r in rows if r["disposition"]]
        candidates = [[r["file_seq"], r["sheet_kind"], r["row_no"]]
                      for r in rows if int(r["candidate_flag"]) == 1]
        plan = db.execute(
            """SELECT approved_at, required_scopes FROM onboarding_plans
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, job["plan_id"])).fetchone()
        latest_report = db.execute(
            """SELECT version, report_hash FROM import_dry_run_reports
               WHERE tenant_id=? AND job_id=?
               ORDER BY version DESC LIMIT 1""",
            (TENANT_ID, job["id"])).fetchone()
        declaration = job["completeness_declaration"]
        external = approval_external_snapshot(db, job)
        qualification = external.pop("qualification", {})
        return {
            "rows": [[r["file_seq"], r["sheet_kind"], r["row_no"],
                      r["payload_hash"]] for r in rows],
            "mapping": [job["mapping_profile_id"],
                        job["mapping_version"]],
            "template": [job["template_code"], job["template_version"]],
            "declared_totals": _loads(job["declared_totals"]),
            "dispositions": dispositions,
            "dispositions_hash": _sha256(_canonical(dispositions)),
            "external_snapshot": external,
            "external_qualification": qualification,
            "declaration_hash": (_sha256(declaration)
                                 if declaration else None),
            "candidates": candidates,
            "candidate_set_hash": _sha256(_canonical(candidates)),
            "dry_run": ({"version": int(latest_report["version"]),
                         "report_hash": latest_report["report_hash"]}
                        if latest_report else None),
            "plan": {
                "plan_id": int(job["plan_id"]),
                "approved_at": (str(plan["approved_at"])
                                if plan is not None
                                and plan["approved_at"] else None),
                "required_scopes": (_loads(plan["required_scopes"])
                                    if plan is not None else None),
            },
        }

    def binding_hash(components):
        """The approval package hash: the canonical hash of the
        binding view of the components (the qualification record
        is evidence, not a binding component)."""
        binding = {k: v for k, v in components.items()
                   if k != "external_qualification"}
        return _sha256(_canonical(binding))

    def compute_input_hash(db, job):
        return binding_hash(approval_components(db, job))

    def store_approval_snapshot(db, actor, job, components):
        """Persist the approval-time snapshot on the job (merged into
        result_summary, other keys preserved) so the M-059 recheck
        inside the posting transaction can read it back."""
        fresh = get(db, "onboarding_import_jobs", job["id"])
        merged = _loads(fresh["result_summary"]) or {}
        merged["approval_snapshot"] = {
            "captured_at": datetime.utcnow().strftime(
                "%Y-%m-%d %H:%M:%S.%f"),
            "package_hash": binding_hash(components),
            "external": components["external_snapshot"],
            "qualification": components.get(
                "external_qualification"),
            "candidate_set_hash": components["candidate_set_hash"],
            "dispositions_hash": components["dispositions_hash"],
            "dry_run": components["dry_run"],
            "declaration_bound": (
                components["declaration_hash"] is not None),
        }
        update(db, actor, "onboarding_import_jobs", fresh,
               {"result_summary": _canonical(merged)})
        job["version"] = fresh["version"] + 1

    def stored_snapshot(job):
        summary = _loads(job.get("result_summary")) or {}
        return summary.get("approval_snapshot")

    def approval_components_match(db, job, stored):
        """True when the approval package is still the one that was
        bound. The strict test is the canonical package hash. One
        idempotency exception (IM-E02): a root that did not exist
        at approval time but has since been registered ACTIVE
        carrying exactly the candidate row's payload hash is the
        entity this job itself would have produced, so its entry
        is normalized back to the approval-time form before the
        hash is taken -- posting then remains an idempotent hit
        rather than becoming an approval change."""
        if (compute_input_hash(db, job)
                == job["approval_package_hash"]):
            return True
        if not stored:
            return False
        current = approval_components(db, job)
        stored_roots = {r["key"]: r for r in
                        (stored.get("external") or {}).get(
                            "roots", [])}
        payload_by_key = {}
        for r in db.execute(
                """SELECT object_category, source_record_key,
                          payload_hash FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=?""",
                (TENANT_ID, job["id"])).fetchall():
            payload_by_key[job_identity_key(job, r)] = r[
                "payload_hash"]
        normalized = _loads(_canonical(current))
        normalized.pop("external_qualification", None)
        if not stored.get("declaration_bound", True):
            # No declaration was bound at approval time; one
            # registered later completes the section 7.6 posting
            # prerequisite and is not an approval change.
            normalized["declaration_hash"] = None
        for entry in normalized["external_snapshot"]["roots"]:
            before = stored_roots.get(entry["key"])
            if (before is not None and entry != before
                    and not before.get("exists")
                    and entry.get("exists")
                    and entry.get("status") == "ACTIVE"
                    and entry.get("current_hash")
                    == payload_by_key.get(entry["key"])):
                entry.update(before)
        snap = normalized["external_snapshot"]
        snap["summary_hash"] = _sha256(_canonical({
            k: snap[k] for k in
            ("accounts", "destinations", "shares", "roots")}))
        return (_sha256(_canonical(normalized))
                == job["approval_package_hash"])

    def lock_namespace(db, job):
        """C-1 shared-lock discipline (method 1): after the job row
        lock, take the namespace row lock. Target entity rows are
        locked after it by the paths that touch them."""
        return db.execute(
            """SELECT id FROM source_namespaces
               WHERE tenant_id=? AND source_system=? AND name=?
               FOR UPDATE""",
            (TENANT_ID, job["source_system"],
             job["source_namespace"])).fetchone()

    def record_validation_kind(db, actor, job):
        """Spec 9.3: only a manager validation run creates the
        VALIDATED distinction; an hq_finance run is a PRECHECK and
        never sets validated_by. The kind is merged into
        result_summary and mirrored on the job's actor columns."""
        role = role_of(actor)
        kind = "VALIDATED" if role in ("manager", "executive") \
            else "PRECHECK"
        fresh = get(db, "onboarding_import_jobs", job["id"])
        merged = _loads(fresh["result_summary"]) or {}
        merged["validation"] = {
            "kind": kind, "by": actor.user_id, "role": role,
            "at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S.%f"),
        }
        changes = {"result_summary": _canonical(merged)}
        if kind == "VALIDATED":
            changes["validated_by"] = actor.user_id
        else:
            changes["prechecked_by"] = actor.user_id
        update(db, actor, "onboarding_import_jobs", fresh, changes)
        return kind

    def job_or_404(db, job_id, *, lock=False):
        return get(db, "onboarding_import_jobs", job_id, lock=lock)

    def transition_job(db, actor, job, to_status, *, note=None):
        from_status = job["status"]
        values = {"status": to_status}
        if to_status == "POSTED":
            values["posted_by"] = actor.user_id
        update(db, actor, "onboarding_import_jobs", job, values)
        audit106(db, actor, "g106.jobs.transition",
                 "onboarding_import_jobs", job["id"],
                 ref=f"{from_status}->{to_status}", note=note)
        job.update(values)
        job["version"] = job["version"] + 1
        return job

    # -- plans (spec 1.2) ----------------------------------------------
    def validate_plan_scopes(scopes):
        """Approval-time completeness validation. Returns an error
        code string or None."""
        if not isinstance(scopes, dict) or not scopes:
            return "E-PLAN-EMPTY"
        required_seen = False
        for category, entry in scopes.items():
            if not isinstance(entry, dict):
                return "E-PLAN-CRITERIA"
            status = entry.get("status")
            if status == "REQUIRED":
                required_seen = True
                keys = entry.get("identity_keys")
                digest = entry.get("identity_digest")
                has_keys = isinstance(keys, list) and len(keys) > 0
                has_digest = isinstance(digest, str) and bool(digest.strip())
                if not has_keys and not has_digest:
                    return "E-PLAN-CRITERIA"
            elif status == "NOT_APPLICABLE":
                reason = entry.get("reason")
                if not isinstance(reason, str) or not reason.strip():
                    return "E-PLAN-NA-REASON"
            else:
                return "E-PLAN-CRITERIA"
        if not required_seen:
            return "E-PLAN-ALL-NA"
        return None

    @router.post("/plans", status_code=201, dependencies=[Depends(g106_write)])
    def create_plan(payload: dict, actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("plan_code", "customer_name", "cutoff_date",
             "first_open_month", "required_scopes"),
            required=("plan_code", "customer_name", "cutoff_date",
                      "first_open_month", "required_scopes"))
        _check_str(values["plan_code"], "plan_code", 32)
        _check_str(values["customer_name"], "customer_name", 200)
        for field in ("cutoff_date", "first_open_month"):
            try:
                date.fromisoformat(str(values[field])[:10])
            except ValueError:
                invalid(f"{field} の日付が正しくありません")
        if not isinstance(values["required_scopes"], dict):
            invalid("required_scopes はオブジェクトで指定してください")

        def operation(db):
            plan_id = insert(db, actor, "onboarding_plans", {
                "plan_code": values["plan_code"],
                "customer_name": values["customer_name"],
                "cutoff_date": str(values["cutoff_date"])[:10],
                "first_open_month": str(values["first_open_month"])[:10],
                "required_scopes": _canonical(values["required_scopes"]),
                "status": "DRAFT",
            })
            audit106(db, actor, "g106.plans.create", "onboarding_plans",
                     plan_id, ref=values["plan_code"])
            return present(get(db, "onboarding_plans", plan_id))
        return write(operation)

    @router.get("/plans/{plan_id}", dependencies=[Depends(g106_read)])
    def get_plan(plan_id: int, actor=Depends(require_actor)):
        def operation(db):
            return present(get(db, "onboarding_plans", plan_id))
        return write(operation)

    @router.post("/plans/{plan_id}/approve", dependencies=[Depends(executive)])
    def approve_plan(plan_id: int, actor=Depends(require_actor)):
        def operation(db):
            plan = get(db, "onboarding_plans", plan_id, lock=True)
            if plan["status"] != "DRAFT":
                conflict("E-TRANSITION: 承認できるのは DRAFT の計画のみです")
            error = validate_plan_scopes(_loads(plan["required_scopes"]))
            if error:
                raise HTTPException(
                    422, f"{error}: 計画の対象級判据が不足しています")
            update(db, actor, "onboarding_plans", plan, {
                "status": "IN_PROGRESS",
                "approved_by": actor.user_id,
                "approved_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
            })
            audit106(db, actor, "g106.plans.approve", "onboarding_plans",
                     plan_id)
            return present(get(db, "onboarding_plans", plan_id))
        return write(operation)

    @router.post("/plans/{plan_id}/transition",
                 dependencies=[Depends(g106_write)])
    def transition_plan(plan_id: int, payload: dict,
                        actor=Depends(require_actor)):
        values = body_of(payload, ("to_status",), required=("to_status",))
        to_status = values["to_status"]
        if to_status not in PLAN_STATUSES:
            invalid("to_status が正しくありません")

        def operation(db):
            plan = get(db, "onboarding_plans", plan_id, lock=True)
            if to_status not in PLAN_EDGES.get(plan["status"], set()):
                conflict(f"E-TRANSITION: {plan['status']} -> {to_status} "
                         "は許可されていません")
            from_status = plan["status"]
            if from_status == "SUSPENDED":
                conflict("E-RECOVERY-STATE: suspended plans must use recover")
            if to_status == "READY_FOR_FIRST_MONTH":
                # FIX-E (F-X2-7): the READY_FOR_FIRST_MONTH transition is
                # gated by the same conjunction as the operational
                # first-month gate (d_evaluate_gate, spec section 10).
                # Evaluate with the candidate status in place so the
                # c7 plan-state condition measures the post-transition
                # state; every other condition is re-evaluated live,
                # exactly as settlements/generate et al. re-evaluate it.
                candidate = dict(plan)
                candidate["status"] = "READY_FOR_FIRST_MONTH"
                gate = d_evaluate_gate(db, candidate)
                if not gate["open"]:
                    raise HTTPException(
                        403, "E-GATE-CLOSED: first-month gate is closed "
                             "for plan_transition_ready_for_first_month")
            update(db, actor, "onboarding_plans", plan,
                   {"status": to_status})
            audit106(db, actor, "g106.plans.transition",
                     "onboarding_plans", plan_id,
                     ref=f"{from_status}->{to_status}")
            return present(get(db, "onboarding_plans", plan_id))
        return write(operation)

    # -- source namespaces (spec 2.5 note) ------------------------------
    @router.post("/source-namespaces", status_code=201,
                 dependencies=[Depends(executive)])
    def create_namespace(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("source_system", "name", "description"),
                         required=("source_system", "name"))
        _check_str(values["source_system"], "source_system", 64)
        _check_str(values["name"], "name", 64)

        def operation(db):
            ns_id = insert(db, actor, "source_namespaces", {
                "source_system": values["source_system"],
                "name": values["name"],
                "description": values.get("description"),
                "status": "ACTIVE",
                "registered_by": actor.user_id,
            })
            audit106(db, actor, "g106.namespaces.create",
                     "source_namespaces", ns_id,
                     ref=f"{values['source_system']}:{values['name']}")
            return present(get(db, "source_namespaces", ns_id))
        return write(operation)

    @router.post("/source-namespaces/{ns_id}/retire",
                 dependencies=[Depends(executive)])
    def retire_namespace(ns_id: int, actor=Depends(require_actor)):
        def operation(db):
            ns = get(db, "source_namespaces", ns_id, lock=True)
            if ns["status"] != "ACTIVE":
                conflict("E-TRANSITION: RETIRED 化できるのは ACTIVE のみです")
            update(db, actor, "source_namespaces", ns, {"status": "RETIRED"})
            audit106(db, actor, "g106.namespaces.retire",
                     "source_namespaces", ns_id)
            return present(get(db, "source_namespaces", ns_id))
        return write(operation)

    @router.get("/source-namespaces/{ns_id}",
                dependencies=[Depends(g106_read)])
    def get_namespace(ns_id: int, actor=Depends(require_actor)):
        def operation(db):
            return present(get(db, "source_namespaces", ns_id))
        return write(operation)

    # -- jobs (spec 2.1 / 2.3) -------------------------------------------
    @router.post("/jobs", status_code=201, dependencies=[Depends(g106_write)])
    def create_job(payload: dict, actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("job_code", "plan_id", "track", "source_system",
             "source_namespace", "source_description", "cutoff_date",
             "first_open_month", "template_code", "template_version",
             "mapping_profile_id", "mapping_version", "file_set",
             "declared_totals", "origin_job_id"),
            required=("job_code", "plan_id", "track", "source_system",
                      "source_namespace", "source_description",
                      "template_code", "template_version", "file_set"))
        _check_str(values["job_code"], "job_code", 32)
        if values["track"] not in ("MASTER", "OPENING"):
            invalid("track は MASTER / OPENING のいずれかです")
        if not _is_int(values["plan_id"]):
            invalid("plan_id は整数で指定してください")
        if not _is_int(values["template_version"]):
            invalid("template_version は整数で指定してください")
        if not isinstance(values["file_set"], (dict, list)):
            invalid("file_set は JSON で指定してください")

        def operation(db):
            plan = db.execute(
                "SELECT * FROM onboarding_plans WHERE tenant_id=? AND id=?",
                (TENANT_ID, values["plan_id"])).fetchone()
            if plan is None:
                raise HTTPException(
                    422, "E-JOB-PLAN-MISSING: plan_id の計画が存在しません")
            ns = db.execute(
                """SELECT * FROM source_namespaces
                   WHERE tenant_id=? AND source_system=? AND name=?""",
                (TENANT_ID, values["source_system"],
                 values["source_namespace"])).fetchone()
            if ns is None:
                raise HTTPException(
                    422, "E-NS-UNREGISTERED: 命名空間が登記されていません")
            if ns["status"] != "ACTIVE":
                raise HTTPException(
                    422, "E-NS-RETIRED: RETIRED の命名空間は使用できません")
            if values["track"] == "OPENING":
                cutoff = values.get("cutoff_date")
                first_month = values.get("first_open_month")
                if not cutoff or not first_month:
                    raise HTTPException(
                        422, "E-JOB-OPENING-DATES: OPENING 轨は cutoff_date / "
                             "first_open_month が必須です")
                if (str(cutoff)[:10] != str(plan["cutoff_date"])[:10]
                        or str(first_month)[:10]
                        != str(plan["first_open_month"])[:10]):
                    raise HTTPException(
                        422, "E-JOB-OPENING-DATES: OPENING の日付が計画と"
                             "一致しません")
            job_id = insert(db, actor, "onboarding_import_jobs", {
                "job_code": values["job_code"],
                "plan_id": values["plan_id"],
                "track": values["track"],
                "source_system": values["source_system"],
                "source_namespace": values["source_namespace"],
                "source_description": values["source_description"],
                "cutoff_date": (str(values["cutoff_date"])[:10]
                                if values.get("cutoff_date") else None),
                "first_open_month": (str(values["first_open_month"])[:10]
                                     if values.get("first_open_month")
                                     else None),
                "template_code": values["template_code"],
                "template_version": values["template_version"],
                "mapping_profile_id": values.get("mapping_profile_id"),
                "mapping_version": values.get("mapping_version"),
                "status": "RECEIVED",
                "file_set": _canonical(values["file_set"]),
                "declared_totals": (_canonical(values["declared_totals"])
                                    if values.get("declared_totals")
                                    is not None else None),
                "origin_job_id": values.get("origin_job_id"),
                "requested_by": actor.user_id,
            })
            audit106(db, actor, "g106.jobs.create",
                     "onboarding_import_jobs", job_id,
                     ref=values["job_code"])
            return present(get(db, "onboarding_import_jobs", job_id))
        return write(operation)

    @router.get("/jobs/{job_id}", dependencies=[Depends(g106_read)])
    def get_job(job_id: int, actor=Depends(require_actor)):
        def operation(db):
            return present(job_or_404(db, job_id))
        return write(operation)

    @router.post("/jobs/{job_id}/transition",
                 dependencies=[Depends(g106_write)])
    def transition_job_endpoint(job_id: int, payload: dict,
                                actor=Depends(require_actor)):
        guard_message = ("E-REVERSAL-GUARD: REVERSED requires a section 9.6 "
                         "procedure completion record; caller flags are not accepted")
        if payload.get("to_status") == "REVERSED" and "reversal_completed" in payload:
            invalid(guard_message)
        values = body_of(payload, ("to_status",),
                         required=("to_status",))
        to_status = values["to_status"]
        if to_status not in JOB_STATUSES:
            invalid("to_status が正しくありません")

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            from_status = job["status"]
            if to_status == "RECONCILED":
                conflict("E-RECONCILE-STATE: use reconcile/confirm")
            if to_status == "POSTED":
                conflict("E-POST-DIRECT: POSTED は落位事務／結果確認協議"
                         "でのみ成立します")
            if to_status == "POSTING":
                conflict("E-POST-VIA-EXECUTE: POSTING へは execute-posting "
                         "経由でのみ遷移します")
            if from_status == "POSTING":
                # F-B1-1: POSTING is driven only by the posting
                # transaction / the section 2.4 protocol (both call
                # transition_job directly); the generic endpoint
                # refuses every other transition out of POSTING.
                conflict("E-POST-VIA-PROTOCOL: POSTING からの遷移は"
                         "落位事務／結果確認協議でのみ成立します")
            if to_status not in JOB_EDGES.get(from_status, set()):
                conflict(f"E-TRANSITION: {from_status} -> {to_status} "
                         "は許可されていません")
            extra = {}
            note = None
            bind_components = None
            if to_status == "APPROVAL_PENDING":
                # The approval package is bound at submission time so a
                # later input change can expire it (spec 9.2). The
                # external-dependency snapshot is stored with the
                # binding for the M-059 start-of-posting recheck.
                bind_components = approval_components(db, job)
                extra["approval_package_hash"] = binding_hash(
                    bind_components)
            elif to_status == "APPROVED" and from_status == "APPROVAL_PENDING":
                if not approval_components_match(
                        db, job, stored_snapshot(job)):
                    # Committed expiry (returned as a decision, raised
                    # by the caller after write() commits).
                    transition_job(db, actor, job, "APPROVAL_EXPIRED",
                                   note="input changed while pending")
                    return {"expired": True}
                bind_components = approval_components(db, job)
            elif to_status == "APPROVED" and from_status == "POST_FAILED":
                if not approval_components_match(
                        db, job, stored_snapshot(job)):
                    transition_job(db, actor, job, "APPROVAL_EXPIRED",
                                   note="input changed after POST_FAILED")
                    return present(job_or_404(db, job_id))
                note = "retry approved with unchanged input"
            elif to_status == "APPROVAL_EXPIRED":
                if approval_components_match(
                        db, job, stored_snapshot(job)):
                    conflict("E-NOT-EXPIRED: 入力は承認包と一致しています")
            elif to_status == "REVERSED":
                if job["track"] == "MASTER":
                    conflict("E-REVERSAL-GUARD: MASTER jobs have no section 9.6 "
                             "binding target; the generic REVERSED edge is unreachable "
                             "(revocation/correction paths apply instead)")
                if not procedure_completion_exists(db, "BATCH_REVERSAL", job_id=job_id):
                    conflict(guard_message)
            if extra:
                update(db, actor, "onboarding_import_jobs", job, extra)
                job.update(extra)
                job["version"] += 1
            if bind_components is not None:
                store_approval_snapshot(db, actor, job, bind_components)
            transition_job(db, actor, job, to_status, note=note)
            return present(job_or_404(db, job_id))
        outcome = write(operation)
        if isinstance(outcome, dict) and outcome.get("expired"):
            raise HTTPException(
                409, "E-APPROVAL-EXPIRED: 承認申請後に入力が変更されました")
        return outcome

    # -- staging rows (spec 2.2) ------------------------------------------
    @router.post("/jobs/{job_id}/staging-rows", status_code=201,
                 dependencies=[Depends(g106_write)])
    def add_staging_row(job_id: int, payload: dict,
                        actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("file_seq", "sheet_kind", "row_no", "source_record_key",
             "object_category", "raw_payload", "normalized_payload",
             "candidate_flag", "row_status", "disposition",
             "superseded_by_row_id", "target_entity_type",
             "target_entity_id", "error_refs"),
            required=("file_seq", "sheet_kind", "row_no",
                      "source_record_key", "raw_payload"))
        for field in ("file_seq", "row_no"):
            if not _is_int(values[field]):
                invalid(f"{field} は整数で指定してください")
        _check_str(values["sheet_kind"], "sheet_kind", 32)
        _check_str(values["source_record_key"], "source_record_key", 191)
        normalized = values.get("normalized_payload")
        if normalized is None:
            normalized = values["raw_payload"]

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            lock_namespace(db, job)
            row_id = insert(db, actor, "import_staging_rows", {
                "job_id": job_id,
                "file_seq": values["file_seq"],
                "sheet_kind": values["sheet_kind"],
                "row_no": values["row_no"],
                "source_record_key": values["source_record_key"],
                "object_category": values.get("object_category"),
                "raw_payload": _canonical(values["raw_payload"]),
                "normalized_payload": _canonical(normalized),
                "payload_hash": _payload_hash(normalized),
                "row_status": values.get("row_status") or "RECEIVED",
                "disposition": values.get("disposition"),
                "candidate_flag": 1 if values.get("candidate_flag") else 0,
                "superseded_by_row_id": values.get("superseded_by_row_id"),
                "target_entity_type": values.get("target_entity_type"),
                "target_entity_id": values.get("target_entity_id"),
                "error_refs": (_canonical(values["error_refs"])
                               if values.get("error_refs") is not None
                               else None),
            })
            audit106(db, actor, "g106.staging_rows.create",
                     "import_staging_rows", row_id, ref=f"job:{job_id}")
            return present(get(db, "import_staging_rows", row_id))
        return write(operation)

    @router.post("/jobs/{job_id}/staging-rows/{row_id}/revise",
                 dependencies=[Depends(g106_write)])
    def revise_staging_row(job_id: int, row_id: int, payload: dict,
                           actor=Depends(require_actor)):
        values = body_of(payload, ("normalized_payload", "raw_payload"))
        if "normalized_payload" not in values and "raw_payload" not in values:
            invalid("normalized_payload / raw_payload のいずれかが必要です")

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            lock_namespace(db, job)
            row = db.execute(
                """SELECT * FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? AND id=? FOR UPDATE""",
                (TENANT_ID, job_id, row_id)).fetchone()
            if row is None:
                raise HTTPException(404, "対象データが見つかりません")
            changes = {}
            normalized = _loads(row["normalized_payload"])
            if "raw_payload" in values:
                changes["raw_payload"] = _canonical(values["raw_payload"])
            if "normalized_payload" in values:
                normalized = values["normalized_payload"]
                changes["normalized_payload"] = _canonical(normalized)
            elif "raw_payload" in values:
                normalized = values["raw_payload"]
                changes["normalized_payload"] = _canonical(normalized)
            changes["payload_hash"] = _payload_hash(normalized)
            update(db, actor, "import_staging_rows", row, changes)
            audit106(db, actor, "g106.staging_rows.revise",
                     "import_staging_rows", row_id, ref=f"job:{job_id}")
            return present(get(db, "import_staging_rows", row_id))
        return write(operation)

    @router.get("/jobs/{job_id}/staging-rows",
                dependencies=[Depends(g106_read)])
    def list_staging_rows(job_id: int, actor=Depends(require_actor)):
        def operation(db):
            job_or_404(db, job_id)
            rows = db.execute(
                """SELECT * FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? ORDER BY id""",
                (TENANT_ID, job_id)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    # -- job_executions (spec 1.3) -----------------------------------------
    def attempts_of(db, idempotency_key, *, lock=False):
        return db.execute(
            """SELECT * FROM job_executions
               WHERE tenant_id=? AND idempotency_key=? ORDER BY attempt_no"""
            + (" FOR UPDATE" if lock else ""),
            (TENANT_ID, idempotency_key)).fetchall()

    def create_attempt(db, actor, *, job_kind, job_ref, idempotency_key,
                       posting_generation=None):
        attempts = attempts_of(db, idempotency_key, lock=True)
        attempt_no = (attempts[-1]["attempt_no"] + 1) if attempts else 1
        exec_id = insert_append(db, actor, "job_executions", {
            "execution_id": str(uuid.uuid4()),
            "job_kind": job_kind,
            "job_ref": job_ref,
            "idempotency_key": idempotency_key,
            "attempt_no": attempt_no,
            "status": "RUNNING",
            "progress_done": 0,
            "progress_total": 0,
            "started_at": datetime.utcnow().strftime(
                "%Y-%m-%d %H:%M:%S.%f"),
            "posting_generation": posting_generation,
            "worker_connection_id": db.execute(
                "SELECT CONNECTION_ID() AS cid").fetchone()["cid"],
        })
        return get(db, "job_executions", exec_id)

    @router.post("/executions/acquire", dependencies=[Depends(g106_write)])
    def acquire_execution(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("job_kind", "job_ref", "idempotency_key"),
                         required=("job_kind", "job_ref", "idempotency_key"))
        _check_str(values["idempotency_key"], "idempotency_key", 191)

        def operation(db):
            attempts = attempts_of(db, values["idempotency_key"], lock=True)
            if attempts:
                latest = attempts[-1]
                if latest["status"] in ("QUEUED", "RUNNING", "SUCCEEDED"):
                    # Duplicate trigger: the existing logical execution
                    # is returned; no new logical execution / attempt.
                    return {"created": False,
                            "execution": present(latest)}
            attempt = create_attempt(
                db, actor, job_kind=values["job_kind"],
                job_ref=values["job_ref"],
                idempotency_key=values["idempotency_key"])
            audit106(db, actor, "g106.executions.acquire",
                     "job_executions", attempt["id"],
                     ref=values["idempotency_key"])
            return {"created": True, "execution": present(attempt)}
        return write(operation)

    @router.post("/executions/sweep-stale",
                 dependencies=[Depends(g106_write)])
    def sweep_stale(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM job_executions
                   WHERE tenant_id=? AND status='RUNNING'
                     AND started_at < UTC_TIMESTAMP() - INTERVAL ? SECOND
                   FOR UPDATE""",
                (TENANT_ID, STALE_RUNNING_THRESHOLD_SECONDS)).fetchall()
            swept = []
            for row in rows:
                update(db, actor, "job_executions", row, {
                    "status": "UNKNOWN",
                    "finished_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                    "error_detail": "STALE_RUNNING_SWEPT_TO_UNKNOWN",
                })
                audit106(db, actor, "g106.executions.stale_unknown",
                         "job_executions", row["id"],
                         ref=row["idempotency_key"])
                swept.append(row["id"])
            return {"swept": swept, "count": len(swept)}
        return write(operation)

    @router.post("/executions/{exec_row_id}/finish",
                 dependencies=[Depends(g106_write)])
    def finish_execution(exec_row_id: int, payload: dict,
                         actor=Depends(require_actor)):
        values = body_of(payload, ("status",), required=("status",))
        if values["status"] not in EXECUTION_FINAL_STATES:
            invalid("status が正しくありません")

        def operation(db):
            row = get(db, "job_executions", exec_row_id, lock=True)
            if row["status"] in EXECUTION_FINAL_STATES:
                conflict("E-TRANSITION: 終了済みの attempt は変更できません")
            update(db, actor, "job_executions", row, {
                "status": values["status"],
                "finished_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
            })
            audit106(db, actor, "g106.executions.finish",
                     "job_executions", exec_row_id, ref=values["status"])
            return present(get(db, "job_executions", exec_row_id))
        return write(operation)

    # -- registry (spec 2.5) ------------------------------------------------
    def current_root_hash(db, root):
        row = db.execute(
            """SELECT after_payload_hash FROM master_source_corrections
               WHERE tenant_id=? AND root_registry_id=?
               ORDER BY correction_seq DESC LIMIT 1""",
            (TENANT_ID, root["id"])).fetchone()
        return row["after_payload_hash"] if row else root["initial_payload_hash"]

    def append_correction(db, actor, root, *, kind, after_hash, job_id):
        seq_row = db.execute(
            """SELECT COALESCE(MAX(correction_seq), 0) AS max_seq
               FROM master_source_corrections
               WHERE tenant_id=? AND root_registry_id=? FOR UPDATE""",
            (TENANT_ID, root["id"])).fetchone()
        corr_id = insert_append(db, actor, "master_source_corrections", {
            "root_registry_id": root["id"],
            "correction_seq": int(seq_row["max_seq"]) + 1,
            "kind": kind,
            "before_payload_hash": current_root_hash(db, root),
            "after_payload_hash": after_hash,
            "job_id": job_id,
        })
        audit106(db, actor, "g106.registry.correction",
                 "master_source_registry", root["id"], ref=kind)
        return corr_id

    @router.get("/registry/roots/{root_id}", dependencies=[Depends(g106_read)])
    def get_root(root_id: int, actor=Depends(require_actor)):
        def operation(db):
            root = get(db, "master_source_registry", root_id)
            corrections = db.execute(
                """SELECT * FROM master_source_corrections
                   WHERE tenant_id=? AND root_registry_id=?
                   ORDER BY correction_seq""",
                (TENANT_ID, root_id)).fetchall()
            out = present(root)
            out["current_payload_hash"] = current_root_hash(db, root)
            out["corrections"] = [present(c) for c in corrections]
            return out
        return write(operation)

    @router.post("/registry/roots/{root_id}/corrections",
                 dependencies=[Depends(g106_write)])
    def add_correction(root_id: int, payload: dict,
                       actor=Depends(require_actor)):
        values = body_of(payload, ("kind", "after_payload_hash", "job_id"),
                         required=("after_payload_hash", "job_id"))
        kind = values.get("kind") or "CORRECTION"
        if kind not in ("CORRECTION", "RESTORE"):
            invalid("kind が正しくありません")
        _check_str(values["after_payload_hash"], "after_payload_hash", 64)

        def operation(db):
            root = get(db, "master_source_registry", root_id, lock=True)
            corr_id = append_correction(
                db, actor, root, kind=kind,
                after_hash=values["after_payload_hash"],
                job_id=values["job_id"])
            return present(get(db, "master_source_corrections", corr_id))
        return write(operation)

    REVOCATION_ENTITY_TABLES = {
        "BUILDING": "buildings", "UNIT": "units", "PARTY": "parties",
        "MGMT_CONTRACT": "management_contracts", "LEASE": "leases",
        "PARKING_LOT": "parking_lots",
        "PARKING_CONTRACT": "parking_contracts",
    }
    REVOCATION_REFERENCES = {
        "BUILDING": (
            ("units", "building_id"), ("complaints", "building_id"),
            ("work_orders", "building_id"),
        ),
        "UNIT": (
            ("leases", "unit_id"), ("management_contract_units", "unit_id"),
            ("applications", "unit_id"), ("complaints", "unit_id"),
            ("work_orders", "unit_id"),
        ),
        "PARTY": (
            ("units", "owner_party_id"),
            ("management_contracts", "owner_party_id"),
            ("management_contracts", "principal_party_id"),
            ("management_contracts", "payee_party_id"),
            ("leases", "tenant_party_id"), ("leases", "guarantor_party_id"),
            ("lease_parties", "party_id"), ("payments", "payer_party_id"),
            ("parking_contracts", "tenant_party_id"),
            ("owner_accounts", "party_id"),
            ("owner_remittances", "payee_party_id"),
            ("ownership_shares", "party_id"),
        ),
        "MGMT_CONTRACT": (
            ("rent_charges", "management_contract_id"),
            ("deposits", "management_contract_id"),
            ("owner_settlements", "management_contract_id"),
            ("payments", "management_contract_id"),
            ("fund_ledger_entries", "management_contract_id"),
        ),
        "PARKING_LOT": (
            ("parking_contracts", "parking_lot_id"),
        ),
        "PARKING_CONTRACT": (),
        "LEASE": (
            # lease_parties rows are constituent facts of the lease
            # aggregate itself (landed atomically with it, spec 6.3),
            # not subsequent business references.
            ("rent_charges", "lease_id"), ("deposits", "lease_id"),
        ),
    }

    def table_exists(db, table):
        return db.execute(
            """SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchone() is not None

    def entity_revoked(db, table, entity_id):
        return db.execute(
            f"""SELECT 1 FROM {table} WHERE tenant_id=? AND id=?
                AND registration_revoked_at IS NOT NULL""",
            (TENANT_ID, entity_id)).fetchone() is not None

    def run_root_revocation(db, actor, root_id, layer, reason):
        root = get(db, "master_source_registry", root_id, lock=True)
        if root["status"] != "ACTIVE":
            conflict("E-TRANSITION: REVOKED 化できるのは ACTIVE のみです")
        job = db.execute(
            """SELECT requested_by FROM onboarding_import_jobs
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, root["job_id"])).fetchone()
        if job is not None and actor.user_id == job["requested_by"]:
            conflict("E-REVOCATION-APPROVER: approver must differ from registrar")
        prerequisites = {"layer": layer}
        if layer == "ENTITY":
            entity_type = root["target_entity_type"]
            table = REVOCATION_ENTITY_TABLES.get(entity_type)
            if table is None:
                invalid("target_entity_type が正しくありません")
            entity_id = root["target_entity_id"]
            entity = get(db, table, entity_id, lock=True)
            checked = []
            blockers = []
            for ref_table, column in REVOCATION_REFERENCES[entity_type]:
                if not table_exists(db, ref_table):
                    continue
                kind = f"{ref_table}.{column}"
                checked.append(kind)
                count = db.execute(
                    f"""SELECT COUNT(*) AS n FROM {ref_table}
                        WHERE tenant_id=? AND {column}=?""",
                    (TENANT_ID, entity_id)).fetchone()["n"]
                if count:
                    blockers.append(kind)
            if blockers:
                conflict("E-REVOCATION-REFERENCED: use the formal correction "
                         "or domain path for " + ", ".join(blockers))
            update(db, actor, table, entity, {
                "registration_revoked_at": datetime.utcnow(),
                "registration_revoked_by": actor.user_id,
                "registration_revoked_reason": reason,
            })
            prerequisites.update(entity_type=entity_type, entity_id=entity_id,
                                 references_checked=checked)
        update(db, actor, "master_source_registry", root, {"status": "REVOKED"})
        record_procedure_completion(
            db, actor, "REGISTRATION_REVOCATION", root["source_identity_key"],
            root["job_id"], None, prerequisites)
        audit106(db, actor, "g106.registry.revoke", "master_source_registry",
                 root_id, ref=layer, note=reason)
        return present(get(db, "master_source_registry", root_id))

    @router.post("/registry/roots/{root_id}/revoke",
                 dependencies=[Depends(executive)])
    def revoke_root(root_id: int, payload: dict | None = None,
                    actor=Depends(require_actor)):
        values = body_of(payload if payload is not None else {}, ("reason", "layer"))
        layer = values.get("layer", "MAPPING")
        if layer not in ("MAPPING", "ENTITY"):
            invalid("layer が正しくありません")
        reason = _check_str(values.get("reason"), "reason", 255,
                            required=layer == "ENTITY")
        return write(lambda db: run_root_revocation(db, actor, root_id, layer, reason))

    @router.post("/registry/roots/{root_id}/revoke-entity",
                 dependencies=[Depends(executive)])
    def revoke_entity(root_id: int, payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("reason",), required=("reason",))
        reason = _check_str(values["reason"], "reason", 255)
        return write(lambda db: run_root_revocation(db, actor, root_id, "ENTITY", reason))

    # -- B2: file intake, normalisation, validation, posting support --
    # (spec sections 3 / 4 / 5; see the B2 build brief)

    def record_import_error(db, actor, job_id, row_id, code, severity,
                            message, detail=None):
        if code not in ERROR_CATALOG:
            # Section 8.2 structural enforcement: emitting a code
            # outside the closed catalogue is a programming error,
            # never a data outcome.
            raise HTTPException(
                500, f"E-CATALOG: 目录外の错误コードです ({code})")
        return insert_append(db, actor, "import_errors", {
            "job_id": job_id,
            "staging_row_id": row_id,
            "error_code": code,
            "severity": severity,
            "message": message,
            "detail": _canonical(detail) if detail is not None else None,
        })

    def find_root(db, source_identity_key):
        return db.execute(
            """SELECT * FROM master_source_registry
               WHERE tenant_id=? AND source_identity_key=?""",
            (TENANT_ID, source_identity_key)).fetchone()

    def job_identity_key(job, row):
        return (f"{job['source_system']}:{job['source_namespace']}:"
                f"{row['object_category']}:{row['source_record_key']}")

    NATIVE_PREFIX = "SUMAIBOARD:NATIVE:"

    def parse_native_key(value):
        """'SUMAIBOARD:NATIVE:{category}:{entity_code}' -> (category,
        entity_code) or None. The entity_code itself may contain ':'
        (UNIT uses '{building_code}:{unit_number}')."""
        if not isinstance(value, str) or not value.startswith(NATIVE_PREFIX):
            return None
        rest = value[len(NATIVE_PREFIX):]
        category, _, code = rest.partition(":")
        if category not in ("BUILDING", "PARTY", "UNIT", "SHARE",
                            "MGMT_CONTRACT", "LEASE", "PARKING_LOT",
                            "PARKING_CONTRACT") \
                or not code:
            return None
        return category, code

    def resolve_entity_by_code(db, category, code):
        if category == "BUILDING":
            row = db.execute(
                """SELECT id FROM buildings
                   WHERE tenant_id=? AND building_code=?""",
                (TENANT_ID, code)).fetchone()
        elif category == "PARTY":
            row = db.execute(
                """SELECT id FROM parties
                   WHERE tenant_id=? AND party_code=?""",
                (TENANT_ID, code)).fetchone()
        elif category == "MGMT_CONTRACT":
            row = db.execute(
                """SELECT id FROM management_contracts
                   WHERE tenant_id=? AND contract_code=?""",
                (TENANT_ID, code)).fetchone()
        elif category == "LEASE":
            row = db.execute(
                """SELECT id FROM leases
                   WHERE tenant_id=? AND lease_code=?""",
                (TENANT_ID, code)).fetchone()
        elif category == "PARKING_LOT":
            row = db.execute(
                """SELECT id FROM parking_lots
                   WHERE tenant_id=? AND lot_code=?""",
                (TENANT_ID, code)).fetchone()
        elif category == "PARKING_CONTRACT":
            row = db.execute(
                """SELECT id FROM parking_contracts
                   WHERE tenant_id=? AND contract_code=?""",
                (TENANT_ID, code)).fetchone()
        elif category == "UNIT":
            building_code, _, unit_number = str(code).partition(":")
            row = db.execute(
                """SELECT u.id AS id FROM units u
                   JOIN buildings b ON b.tenant_id=u.tenant_id
                     AND b.id=u.building_id
                   WHERE u.tenant_id=? AND b.building_code=?
                     AND u.unit_number=?""",
                (TENANT_ID, building_code, unit_number)).fetchone()
        else:
            return None
        if row is None:
            return None
        # Native code resolution is an import eligibility boundary.
        if entity_revoked(db, REVOCATION_ENTITY_TABLES[category], row["id"]):
            conflict(f"E-REVOKED-ENTITY: {category} {code}")
        return category, row["id"]

    def resolve_ref_entity(db, job, category, key):
        """Resolve a reference used inside a job (a source record key
        of a sibling staging row, a native identity key, a registry
        root, or a plain entity code) to (entity_type, entity_id)."""
        if key is None:
            return None
        key = str(key)
        native = parse_native_key(key)
        if native is not None:
            return resolve_entity_by_code(db, native[0], native[1])
        row = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? AND source_record_key=?
                 AND object_category=? ORDER BY id LIMIT 1""",
            (TENANT_ID, job["id"], key, category)).fetchone()
        if row is not None and row["target_entity_id"] is not None:
            return row["target_entity_type"], int(row["target_entity_id"])
        root = find_root(db, f"{job['source_system']}:"
                             f"{job['source_namespace']}:{category}:{key}")
        if root is not None:
            return root["target_entity_type"], int(root["target_entity_id"])
        return resolve_entity_by_code(db, category, key)

    # ---- normalisation (spec 3.6) ------------------------------------
    _FW_TABLE = {}
    for _i in range(0x21, 0x7F):
        _FW_TABLE[0xFF01 + _i - 0x21] = _i
    _FW_TABLE[0x3000] = 0x20

    def fw2hw(text):
        return str(text).translate(_FW_TABLE)

    def _cell_value(raw):
        """Unwrap a raw cell: returns (value, formula, cached)."""
        if isinstance(raw, dict) and "formula" in raw:
            return None, raw.get("formula"), raw.get("cached")
        return raw, None, None

    def norm_str_id(value):
        if value is None:
            return None
        text = fw2hw(str(value)).strip()
        return text if text != "" else None

    def norm_str(value):
        if value is None:
            return None
        text = str(value).strip()
        return text if text != "" else None

    def norm_number(value, *, decimal_ok=False):
        """Returns (number, error_code). Empty is (None, None): an
        empty cell is NULL, never 0 (spec 3.6)."""
        if value is None:
            return None, None
        if isinstance(value, bool):
            return None, "E-TYPE"
        if isinstance(value, (int, float)):
            number = value
        elif isinstance(value, str):
            text = fw2hw(value).strip()
            if text == "":
                return None, None
            if text.startswith("(") and text.endswith(")") \
                    or text.startswith("（"):
                return None, "E-TYPE"
            text = text.replace(",", "").replace("，", "")
            text = text.replace("¥", "").replace("￥", "")
            text = text.replace("円", "").strip()
            if not re.fullmatch(r"-?\d+(\.\d+)?", text or ""):
                return None, "E-TYPE"
            number = float(text) if "." in text else int(text)
        else:
            return None, "E-TYPE"
        if decimal_ok:
            return float(number), None
        if isinstance(number, float):
            if not number.is_integer():
                return None, "E-TYPE"
            number = int(number)
        return number, None

    def norm_date(value, datemode=0):
        """Returns ('YYYY-MM-DD', error_code). Excel serials honour
        the workbook date system; strings accept only YYYY-MM-DD /
        YYYY/MM/DD (wareki etc. are E-TYPE, spec 3.6)."""
        if value is None:
            return None, None
        if isinstance(value, datetime):
            return value.date().isoformat(), None
        if isinstance(value, date):
            return value.isoformat(), None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            base = date(1904, 1, 1) if datemode else date(1899, 12, 30)
            try:
                return (base + timedelta(days=int(value))).isoformat(), None
            except (OverflowError, ValueError):
                return None, "E-TYPE"
        if isinstance(value, str):
            text = fw2hw(value).strip()
            if text == "":
                return None, None
            match = re.fullmatch(r"(\d{4})[-/](\d{2})[-/](\d{2})", text)
            if not match:
                return None, "E-TYPE"
            try:
                return date(int(match.group(1)), int(match.group(2)),
                            int(match.group(3))).isoformat(), None
            except ValueError:
                return None, "E-TYPE"
        return None, "E-TYPE"

    def norm_month(value, datemode=0):
        if isinstance(value, str):
            match = re.fullmatch(r"(\d{4})[-/](\d{2})",
                                 fw2hw(value).strip())
            if match:
                try:
                    return date(int(match.group(1)),
                                int(match.group(2)), 1).isoformat(), None
                except ValueError:
                    return None, "E-TYPE"
        result, error = norm_date(value, datemode)
        if error or result is None:
            return result, error
        return result[:8] + "01", None

    def norm_enum(value, field, dictionary):
        if value is None:
            return None, None
        text = fw2hw(str(value)).strip()
        if text == "":
            return None, None
        domain = (dictionary or {}).get(field)
        if not domain:
            return text, None
        if text in domain:
            return text, None
        for code, label in domain.items():
            if str(label) == text:
                return code, None
        return None, "E-DOMAIN"

    def norm_bool(value):
        if value is None or value == "":
            return None, None
        if value is True or value == 1 or (
                isinstance(value, str)
                and value.strip().upper() in ("TRUE", "1", "YES")):
            return 1, None
        if value is False or value == 0 or (
                isinstance(value, str)
                and value.strip().upper() in ("FALSE", "0", "NO")):
            return 0, None
        return None, "E-TYPE"

    def norm_phone(value):
        if value is None:
            return None, None
        text = fw2hw(str(value)).replace(" ", "").replace("　", "")
        if text == "":
            return None, None
        if not re.fullmatch(r"\+?[\d\-]+", text):
            return None, "E-TYPE"
        digits = text.replace("-", "").replace("+", "")
        if not (7 <= len(digits) <= 15):
            return None, "E-TYPE"
        return text, None

    def norm_email(value):
        if value is None:
            return None, None
        text = fw2hw(str(value)).strip()
        if text == "":
            return None, None
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", text):
            return None, "E-TYPE"
        return text, None

    # (kind, required, key_field) per target field; kind is a
    # normaliser name or 'enum:<dictionary field>'.
    FIELD_SPECS = {
        "BUILDING": {
            "building_code": ("str_id", True, True),
            "building_name": ("str", True, False),
            "postal_code": ("str", False, False),
            "address": ("str", True, False),
            "building_type": ("enum:building_type", True, True),
            "structure_type": ("enum:structure_type", False, True),
            "construction_month": ("month", False, True),
            "floor_count": ("int", False, False),
            "management_start_date": ("date", False, True),
            "branch_code": ("str_id", False, True),
            "notes": ("str", False, False),
        },
        "PARTY": {
            "party_code": ("str_id", True, True),
            "party_type": ("enum:party_type", True, True),
            "display_name": ("str", True, False),
            "name_kana": ("str", False, False),
            "postal_code": ("str", False, False),
            "address": ("str", False, False),
            "phone": ("phone", False, True),
            "email": ("email", False, True),
            "contact_person": ("str", False, False),
            "representative_name": ("str", False, False),
            "invoice_registrant_number": ("str_id", False, True),
            "remittance_account_holder": ("str", False, False),
            "remittance_destination_ref": ("str_id", False, False),
            "notes": ("str", False, False),
        },
        "UNIT": {
            "building_key": ("str_id", True, True),
            "unit_number": ("str_id", True, True),
            "owner_key": ("str_id", True, True),
            "floor_number": ("int", False, False),
            "floor_area": ("decimal", False, False),
            "layout_type": ("enum:layout_type", False, True),
            "advertised_rent": ("money", True, True),
            "advertised_common_fee": ("money", False, True),
            "notes": ("str", False, False),
        },
        "SHARE": {
            "unit_key": ("str_id", True, True),
            "party_key": ("str_id", True, True),
            "share_numerator": ("int", True, True),
            "share_denominator": ("int", True, True),
            "valid_from": ("date", True, True),
            "valid_to": ("date", False, True),
            "acquisition_reason": ("enum:acquisition_reason", True, True),
            "notes": ("str", False, False),
        },
        # Spec 6.1 (M5). Fields whose absence is a HELD condition
        # rather than a hard required error (destination, assignee,
        # migration evidence / baseline, status) are declared
        # not-required here and are judged in the B3 validation phase.
        "MGMT_CONTRACT": {
            "contract_code": ("str_id", True, True),
            "owner_key": ("str_id", True, True),
            "principal_key": ("str_id", True, True),
            "payee_key": ("str_id", True, True),
            "destination_version": ("int", False, True),
            "branch_code": ("str_id", False, True),
            "acquisition_channel": ("str", True, False),
            "accepted_date": ("date", True, True),
            "acquired_date": ("date", False, True),
            "start_date": ("date", True, True),
            "end_date": ("date", False, True),
            "previous_manager_name": ("str", False, False),
            "assigned_user_key": ("str_id", False, True),
            "fee_plan_code": ("str_id", True, True),
            "fee_plan_version": ("int", True, True),
            "fee_rate_type": ("str", False, False),
            "fee_rate_value": ("decimal", False, False),
            "fee_charge_scope": ("str", False, False),
            "proration_rule": ("str", False, False),
            "tax_treatment": ("str", False, False),
            "settlement_cutoff_day": ("int", True, False),
            "remittance_day": ("int", True, False),
            "deposit_custodian": ("str", True, False),
            "status": ("str", False, False),
            "termination_reason": ("str", False, False),
            "migration_baseline_date": ("date", False, True),
            "evidence_ref": ("str", False, False),
            "obligation_type": ("str", False, False),
            "obligation_status": ("str", False, False),
            "obligation_evidence_ref": ("str", False, False),
            "obligation_due_date": ("date", False, True),
            "obligation_assignee_key": ("str_id", False, True),
            "notes": ("str", False, False),
        },
        "CONTRACT_UNIT": {
            "contract_key": ("str_id", True, True),
            "unit_key": ("str_id", True, True),
            "valid_from": ("date", True, True),
            "valid_to": ("date", False, True),
            "notes": ("str", False, False),
        },
        # Spec 6.2 (M6).
        "LEASE": {
            "lease_code": ("str_id", True, True),
            "unit_key": ("str_id", True, True),
            "tenant_key": ("str_id", True, True),
            "guarantor_key": ("str_id", False, True),
            "contract_type": ("str", True, False),
            "signed_date": ("date", False, True),
            "start_date": ("date", True, True),
            "scheduled_end_date": ("date", False, True),
            "actual_move_in_date": ("date", False, True),
            "rent_amount": ("money", True, True),
            "common_fee_amount": ("money", False, True),
            "deposit_amount": ("money", True, True),
            "key_money_amount": ("money", False, True),
            "payment_due_day": ("int", True, False),
            "proration_rule": ("str", True, False),
            "external_signature_status": ("str", True, False),
            "termination_notice_date": ("date", False, True),
            "scheduled_move_out_date": ("date", False, True),
            "actual_move_out_date": ("date", False, True),
            "status": ("str", False, False),
            "termination_reason": ("str", False, False),
            "reason_code": ("str_id", False, True),
            "migration_baseline_date": ("date", False, True),
            "evidence_ref": ("str", False, False),
            "obligation_type": ("str", False, False),
            "obligation_status": ("str", False, False),
            "obligation_evidence_ref": ("str", False, False),
            "obligation_due_date": ("date", False, True),
            "obligation_assignee_key": ("str_id", False, True),
            "notes": ("str", False, False),
        },
        # Spec 6.4 lease_parties child rows.
        "LEASE_PARTY": {
            "lease_key": ("str_id", True, True),
            "party_key": ("str_id", True, True),
            "party_role": ("str", True, False),
            "is_primary": ("bool", False, False),
            "valid_from": ("date", True, True),
            "valid_to": ("date", False, True),
            "notes": ("str", False, False),
        },
        # G1-07 FIX-C (spec 3.2 / M-015): the parking lot master and
        # the parking contract, shaped on the LEASE pattern (object +
        # party + period + monthly amount).
        "PARKING_LOT": {
            "lot_code": ("str_id", True, True),
            "building_key": ("str_id", True, True),
            "monthly_rent": ("money", True, True),
            "status": ("str", False, False),
            "notes": ("str", False, False),
        },
        "PARKING_CONTRACT": {
            "contract_code": ("str_id", True, True),
            "lot_key": ("str_id", True, True),
            "tenant_key": ("str_id", True, True),
            "start_date": ("date", True, True),
            "end_date": ("date", False, True),
            "monthly_rent": ("money", True, True),
            "status": ("str", False, False),
            "notes": ("str", False, False),
        },
        # Spec 7.3 (F1-F11, B4). Fields whose absence is a HELD
        # condition rather than a hard required error (evidence,
        # resolution keys judged in the B4 validation phase) are
        # declared not-required here.
        "OPENING_BALANCE": {
            "account_key": ("str_id", True, True),
            "proven_amount": ("money", True, False),
            "unidentified_amount": ("money", False, False),
            "evidence_file_id": ("int", False, False),
            "notes": ("str", False, False),
        },
        "UNALLOCATED_PAYMENT": {
            "received_date": ("date", True, True),
            "payer_name": ("str", True, False),
            "amount": ("money", True, False),
            "account_key": ("str_id", True, True),
            "bank_reference": ("str", True, False),
            "contract_key": ("str_id", False, True),
            "evidence_file_id": ("int", False, False),
            "notes": ("str", False, False),
        },
        "OPENING_RECEIVABLE": {
            "lease_key": ("str_id", True, True),
            "service_month": ("month", True, True),
            "charge_code": ("str_id", True, True),
            "amount": ("money", True, False),
            "due_date": ("date", True, True),
            "rent_snapshot_amount": ("money", False, False),
            "paid_note": ("str", False, False),
            "evidence_file_id": ("int", False, False),
            "notes": ("str", False, False),
        },
        "DEPOSIT_HELD": {
            "lease_key": ("str_id", True, True),
            "custodian_type": ("str", True, False),
            "account_key": ("str_id", False, True),
            "agreed_amount": ("money", True, False),
            "received_amount": ("money", True, False),
            "refunded_amount": ("money", True, False),
            "transferred_amount": ("money", False, False),
            "evidence_file_id": ("int", False, False),
            "notes": ("str", False, False),
        },
        "ADVANCE_TAKEN_OVER": {
            "vendor_key": ("str_id", True, True),
            "incurred_month": ("month", True, True),
            "description": ("str", True, False),
            "historical_paid_amount": ("money", True, False),
            "opening_receivable_amount": ("money", True, False),
            "evidence_ref": ("str", True, False),
            "expense_claim_key": ("str_id", True, True),
            "contract_key": ("str_id", True, True),
            "notes": ("str", False, False),
        },
        "MGMT_FEE_CARRYOVER": {
            "contract_key": ("str_id", True, True),
            "period_month": ("month", True, True),
            "fee_item": ("str_id", True, True),
            "amount": ("money", True, False),
            "settlement_ref": ("str", False, False),
            "evidence_file_id": ("int", False, False),
            "notes": ("str", False, False),
        },
        "REPAIR_PAYABLE_UNRESERVED": {
            "vendor_key": ("str_id", True, True),
            "confirmed_date": ("date", True, True),
            "amount": ("money", True, False),
            "expense_key": ("str_id", True, True),
            "description": ("str", True, False),
            "contract_key": ("str_id", True, True),
            "notes": ("str", False, False),
        },
        "REPAIR_PAYABLE_RESERVED": {
            "vendor_key": ("str_id", True, True),
            "expense_key": ("str_id", True, True),
            "settlement_key": ("str_id", True, True),
            "deduction_amount": ("money", True, False),
            "paid_amount": ("money", True, False),
            "in_process_amount": ("money", True, False),
            "unpaid_amount": ("money", True, False),
            "account_key": ("str_id", False, True),
            "basis_key": ("str_id", False, True),
            "description": ("str", False, False),
            "contract_key": ("str_id", True, True),
            "notes": ("str", False, False),
        },
        "SETTLED_UNREMITTED": {
            "obligation_seq": ("int", True, True),
            "basis_key": ("str_id", True, True),
            "settlement_month": ("month", True, True),
            "amount": ("money", True, False),
            "payee_key": ("str_id", True, True),
            "account_key": ("str_id", True, True),
            "destination_version": ("int", True, True),
            "contract_key": ("str_id", True, True),
            "evidence_file_id": ("int", False, False),
            "notes": ("str", False, False),
        },
        "REMITTANCE_UNKNOWN": {
            "obligation_seq": ("int", True, True),
            "basis_key": ("str_id", False, True),
            "amount": ("money", True, False),
            "account_key": ("str_id", True, True),
            "executor": ("str", True, False),
            "attempt_date": ("date", True, True),
            "bank_evidence_ref": ("str", True, False),
            "debit_evidence_status": ("str", True, False),
            "payee_key": ("str_id", True, True),
            "destination_version": ("int", True, True),
            "contract_key": ("str_id", True, True),
            "attempt_amount": ("money", False, False),
            "notes": ("str", False, False),
        },
        "UNRESOLVED": {
            "matter_type": ("str", True, False),
            "description": ("str", True, False),
            "follow_up_due": ("date", True, True),
            "follow_up_status": ("str", True, False),
            "assignee_key": ("str_id", True, True),
            "amount": ("money", False, False),
            "related_ref": ("str", False, False),
            "evidence_file_id": ("int", False, False),
            "evidence_ref": ("str", False, False),
            "bank_evidence_ref": ("str", False, False),
            "suspected_unregistered_debt": ("bool", False, False),
            "notes": ("str", False, False),
        },
    }

    STANDARD_COLUMNS = {
        "M1": {"物件キー": "__key__", "物件コード": "building_code",
               "物件名": "building_name", "郵便番号": "postal_code",
               "住所": "address", "建物種別": "building_type",
               "構造": "structure_type", "建築年月": "construction_month",
               "階数": "floor_count", "管理開始日": "management_start_date",
               "営業所コード": "branch_code", "備考": "notes"},
        "M3": {"当事者キー": "__key__", "当事者コード": "party_code",
               "区分": "party_type", "氏名／法人名": "display_name",
               "フリガナ": "name_kana", "郵便番号": "postal_code",
               "住所": "address", "電話": "phone", "メール": "email",
               "担当者名": "contact_person", "代表者名": "representative_name",
               "登録番号": "invoice_registrant_number",
               "送金先口座名義": "remittance_account_holder",
               "送金先参照": "remittance_destination_ref", "備考": "notes"},
        "M2": {"部屋キー": "__key__", "物件キー": "building_key",
               "部屋番号": "unit_number", "所有者キー": "owner_key",
               "階": "floor_number", "専有面積": "floor_area",
               "間取り": "layout_type", "募集賃料": "advertised_rent",
               "募集共益費": "advertised_common_fee", "備考": "notes"},
        "M4": {"持分キー": "__key__", "部屋キー": "unit_key",
               "所有者キー": "party_key", "持分分子": "share_numerator",
               "持分分母": "share_denominator", "効力開始日": "valid_from",
               "効力終了日": "valid_to", "取得事由": "acquisition_reason",
               "備考": "notes"},
        "M5": {"契約キー": "__key__", "契約コード": "contract_code",
               "所有者キー": "owner_key", "精算主体キー": "principal_key",
               "送金先当事者キー": "payee_key",
               "送金目的地バージョン": "destination_version",
               "営業所コード": "branch_code",
               "取得経路": "acquisition_channel", "受託日": "accepted_date",
               "取得日": "acquired_date", "開始日": "start_date",
               "終了日": "end_date", "前管理会社名": "previous_manager_name",
               "担当者キー": "assigned_user_key",
               "料率プランコード": "fee_plan_code",
               "料率プランバージョン": "fee_plan_version",
               "料率種別": "fee_rate_type", "料率値": "fee_rate_value",
               "課金対象範囲": "fee_charge_scope",
               "日割規則": "proration_rule", "消費税扱い区分": "tax_treatment",
               "締め日": "settlement_cutoff_day", "送金日": "remittance_day",
               "敷金保管者": "deposit_custodian", "状態": "status",
               "終了理由": "termination_reason",
               "迁移基準日": "migration_baseline_date",
               "証拠参照": "evidence_ref",
               "義務種別": "obligation_type", "義務状態": "obligation_status",
               "義務証拠参照": "obligation_evidence_ref",
               "義務期限": "obligation_due_date",
               "義務担当者キー": "obligation_assignee_key",
               "備考": "notes"},
        "M5U": {"被覆キー": "__key__", "契約キー": "contract_key",
                "部屋キー": "unit_key", "効力開始日": "valid_from",
                "効力終了日": "valid_to", "備考": "notes"},
        "M6": {"賃貸契約キー": "__key__", "契約コード": "lease_code",
               "部屋キー": "unit_key", "借主キー": "tenant_key",
               "保証人キー": "guarantor_key", "契約種別": "contract_type",
               "署名日": "signed_date", "開始日": "start_date",
               "予定終了日": "scheduled_end_date",
               "入居日": "actual_move_in_date", "賃料": "rent_amount",
               "共益費": "common_fee_amount", "敷金": "deposit_amount",
               "礼金": "key_money_amount", "支払日": "payment_due_day",
               "日割規則": "proration_rule",
               "外部署名状態": "external_signature_status",
               "解約予告日": "termination_notice_date",
               "退去予定日": "scheduled_move_out_date",
               "退去実績日": "actual_move_out_date", "状態": "status",
               "終了理由": "termination_reason", "事由コード": "reason_code",
               "迁移基準日": "migration_baseline_date",
               "証拠参照": "evidence_ref",
               "義務種別": "obligation_type", "義務状態": "obligation_status",
               "義務証拠参照": "obligation_evidence_ref",
               "義務期限": "obligation_due_date",
               "義務担当者キー": "obligation_assignee_key",
               "備考": "notes"},
        "M6P": {"契約当事者キー": "__key__", "賃貸契約キー": "lease_key",
                "当事者キー": "party_key", "役割": "party_role",
                "主担当": "is_primary", "効力開始日": "valid_from",
                "効力終了日": "valid_to", "備考": "notes"},
        "M7": {"区画キー": "__key__", "区画コード": "lot_code",
               "物件キー": "building_key", "区画賃料": "monthly_rent",
               "状態": "status", "備考": "notes"},
        "M8": {"駐車契約キー": "__key__", "契約コード": "contract_code",
               "区画キー": "lot_key", "当事者キー": "tenant_key",
               "開始日": "start_date", "終了日": "end_date",
               "区画賃料": "monthly_rent", "状態": "status",
               "備考": "notes"},
        "F1": {"口座キー": "account_key", "証明額": "proven_amount",
               "未識別額": "unidentified_amount",
               "証拠ファイルID": "evidence_file_id", "備考": "notes"},
        "F2": {"入金キー": "__key__", "入金日": "received_date",
               "支払人名義": "payer_name", "金額": "amount",
               "保管口座キー": "account_key", "銀行明細参照": "bank_reference",
               "帰属契约キー": "contract_key",
               "証拠ファイルID": "evidence_file_id", "備考": "notes"},
        "F3": {"請求キー": "__key__", "賃貸契約キー": "lease_key",
               "所属月": "service_month", "費目コード": "charge_code",
               "未収額": "amount", "支払期限": "due_date",
               "賃料スナップショット額": "rent_snapshot_amount",
               "入金済注記": "paid_note",
               "証拠ファイルID": "evidence_file_id", "備考": "notes"},
        "F4": {"敷金キー": "__key__", "賃貸契約キー": "lease_key",
               "保管主体": "custodian_type", "保管口座キー": "account_key",
               "約定額": "agreed_amount", "受入累計": "received_amount",
               "返還累計": "refunded_amount", "振替累計": "transferred_amount",
               "証拠ファイルID": "evidence_file_id", "備考": "notes"},
        "F5": {"立替キー": "__key__", "業者キー": "vendor_key",
               "費用発生月": "incurred_month", "費用内容": "description",
               "歴史的支払額": "historical_paid_amount",
               "期初債権額": "opening_receivable_amount",
               "証拠参照": "evidence_ref", "費用請求キー": "expense_claim_key",
               "契约キー": "contract_key", "備考": "notes"},
        "F6": {"結転キー": "__key__", "契约キー": "contract_key",
               "対象月": "period_month", "費目コード": "fee_item",
               "結転額": "amount", "精算参照": "settlement_ref",
               "証拠ファイルID": "evidence_file_id", "備考": "notes"},
        "F7": {"修繕キー": "__key__", "業者キー": "vendor_key",
               "費用確定日": "confirmed_date", "金額": "amount",
               "費用キー": "expense_key", "内容": "description",
               "契约キー": "contract_key", "備考": "notes"},
        "F8": {"修繕キー": "__key__", "業者キー": "vendor_key",
               "費用キー": "expense_key", "精算キー": "settlement_key",
               "控除確定額": "deduction_amount", "既払額": "paid_amount",
               "手続中額": "in_process_amount", "未払残額": "unpaid_amount",
               "対象口座キー": "account_key", "帰属根拠キー": "basis_key",
               "内容": "description", "契约キー": "contract_key",
               "備考": "notes"},
        "F9": {"精算キー": "__key__", "義務連番": "obligation_seq",
               "帰属根拠キー": "basis_key", "精算月": "settlement_month",
               "未清償残額": "amount", "送金先当事者キー": "payee_key",
               "対象口座キー": "account_key",
               "目的地バージョン": "destination_version",
               "契约キー": "contract_key",
               "証拠ファイルID": "evidence_file_id", "備考": "notes"},
        "F10": {"精算キー": "__key__", "義務連番": "obligation_seq",
                "帰属根拠キー": "basis_key", "未清償残額": "amount",
                "保管口座キー": "account_key", "実行主体": "executor",
                "試行日": "attempt_date", "銀行証拠参照": "bank_evidence_ref",
                "出金証拠状態": "debit_evidence_status",
                "送金先当事者キー": "payee_key",
                "目的地バージョン": "destination_version",
                "契约キー": "contract_key", "試行金額": "attempt_amount",
                "備考": "notes"},
        "F11": {"事項キー": "__key__", "事項種別": "matter_type",
                "内容": "description", "処置期限": "follow_up_due",
                "処置状態": "follow_up_status", "責任者キー": "assignee_key",
                "金額": "amount", "関聯参照": "related_ref",
                "証拠ファイルID": "evidence_file_id", "証拠参照": "evidence_ref",
                "銀行証拠参照": "bank_evidence_ref",
                "未登録債務疑い": "suspected_unregistered_debt", "備考": "notes"},
    }
    KEY_COLUMNS = {"M1": "物件キー", "M3": "当事者キー",
                   "M2": "部屋キー", "M4": "持分キー",
                   "M5": "契約キー", "M5U": "被覆キー",
                   "M6": "賃貸契約キー", "M6P": "契約当事者キー",
                   "M7": "区画キー", "M8": "駐車契約キー",
                   "F1": "口座キー", "F2": "入金キー", "F3": "請求キー",
                   "F4": "敷金キー", "F5": "立替キー", "F6": "結転キー",
                   "F7": "修繕キー", "F8": "修繕キー", "F9": "精算キー",
                   "F10": "精算キー", "F11": "事項キー"}
    KIND_CATEGORY = {"M1": "BUILDING", "M3": "PARTY",
                     "M2": "UNIT", "M4": "SHARE",
                     "M5": "MGMT_CONTRACT", "M5U": "CONTRACT_UNIT",
                     "M6": "LEASE", "M6P": "LEASE_PARTY",
                     "M7": "PARKING_LOT", "M8": "PARKING_CONTRACT",
                     "F1": "OPENING_BALANCE",
                     "F2": "UNALLOCATED_PAYMENT",
                     "F3": "OPENING_RECEIVABLE", "F4": "DEPOSIT_HELD",
                     "F5": "ADVANCE_TAKEN_OVER",
                     "F6": "MGMT_FEE_CARRYOVER",
                     "F7": "REPAIR_PAYABLE_UNRESERVED",
                     "F8": "REPAIR_PAYABLE_RESERVED",
                     "F9": "SETTLED_UNREMITTED",
                     "F10": "REMITTANCE_UNKNOWN", "F11": "UNRESOLVED"}
    STATE_COLUMNS = ("管理状態", "占有状態",
                     "management_status", "occupancy_status")

    def normalize_row(category, raw_by_field, dictionary, datemode=0):
        """raw_by_field: {target_field: raw cell value}. Returns
        (normalized, errors, warnings) where errors/warnings are
        (code, field, message) tuples."""
        specs = FIELD_SPECS[category]
        normalized = {}
        errors = []
        warnings = []
        for field, (kind, _required, is_key) in specs.items():
            raw = raw_by_field.get(field)
            value, formula, cached = _cell_value(raw)
            if formula is not None:
                if is_key:
                    errors.append(("E-FORMULA-KEY", field,
                                   "关键字段の公式は受付できません"))
                    normalized[field] = None
                    continue
                if cached is None:
                    errors.append(("E-TYPE", field,
                                   "公式の缓存値がありません"))
                    normalized[field] = None
                    continue
                warnings.append(("W-FORMULA", field,
                                 "非关键字段の公式は缓存値を採用しました"))
                value = cached
            if kind == "str_id":
                result, error = norm_str_id(value), None
            elif kind == "str":
                result, error = norm_str(value), None
            elif kind == "bool":
                result, error = norm_bool(value)
            elif kind in ("int", "money"):
                result, error = norm_number(value)
            elif kind == "decimal":
                result, error = norm_number(value, decimal_ok=True)
            elif kind == "date":
                result, error = norm_date(value, datemode)
            elif kind == "month":
                result, error = norm_month(value, datemode)
            elif kind == "phone":
                result, error = norm_phone(value)
            elif kind == "email":
                result, error = norm_email(value)
            elif kind.startswith("enum:"):
                result, error = norm_enum(value, kind[5:], dictionary)
            else:  # pragma: no cover
                result, error = value, None
            if error:
                errors.append((error, field,
                               f"{field} の形式が正しくありません"))
                result = None
            # Keep the B4 payload hash for F11 rows with no new evidence fields.
            if (category == "UNRESOLVED" and result is None
                    and (field in D_UNRESOLVED_EVIDENCE_FIELDS
                         or field == "suspected_unregistered_debt")):
                continue
            normalized[field] = result
        return normalized, errors, warnings

    # ---- field validation (spec sections 4 / 5.1) ---------------------
    def field_validate(category, normalized):
        errors = []
        specs = FIELD_SPECS[category]
        for field, (_kind, required, _key) in specs.items():
            if required and normalized.get(field) is None:
                errors.append(("E-VALUE", field, f"{field} は必須です"))
        postal = normalized.get("postal_code")
        if postal is not None and not re.fullmatch(
                r"\d{3}-\d{4}|\d{7}", str(postal)):
            errors.append(("E-VALUE", "postal_code",
                           "郵便番号の形式が正しくありません"))
        if category == "BUILDING":
            floor_count = normalized.get("floor_count")
            if floor_count is not None and not (1 <= floor_count <= 200):
                errors.append(("E-VALUE", "floor_count",
                               "階数は 1–200 です"))
        if category == "PARTY":
            invoice = normalized.get("invoice_registrant_number")
            if invoice is not None and not re.fullmatch(
                    r"T\d{13}", str(invoice)):
                errors.append(("E-VALUE", "invoice_registrant_number",
                               "登録番号は T＋13 桁数字です"))
        if category == "UNIT":
            floor_number = normalized.get("floor_number")
            if floor_number is not None and not (-5 <= floor_number <= 200):
                errors.append(("E-VALUE", "floor_number",
                               "階は −5–200 です"))
            floor_area = normalized.get("floor_area")
            if floor_area is not None and floor_area <= 0:
                errors.append(("E-VALUE", "floor_area",
                               "専有面積は正数です"))
            for field in ("advertised_rent", "advertised_common_fee"):
                amount = normalized.get(field)
                if amount is not None and amount < 0:
                    errors.append(("E-VALUE", field,
                                   f"{field} は 0 以上です"))
        if category == "MGMT_CONTRACT":
            for field in ("settlement_cutoff_day", "remittance_day"):
                day = normalized.get(field)
                if day is not None and not (1 <= day <= 28 or day == 31):
                    errors.append(("E-VALUE", field,
                                   f"{field} は 1–28 又は 31 です"))
            custodian = normalized.get("deposit_custodian")
            if custodian is not None and custodian not in (
                    "COMPANY", "OWNER", "OTHER"):
                # Section 6.1: the contract-side domain intersected
                # with the section 7.3 F4 custodian_type domain
                # (COMPANY / MANAGER / OWNER / OTHER).
                errors.append(("E-VALUE", "deposit_custodian",
                               "敷金保管者の値域が正しくありません"))
            channel = normalized.get("acquisition_channel")
            if channel is not None and channel not in (
                    "OWN_SALE", "OTHER_PURCHASE", "INHERITANCE",
                    "MANAGEMENT_TRANSFER", "OTHER"):
                errors.append(("E-VALUE", "acquisition_channel",
                               "取得経路の値域が正しくありません"))
            plan_version = normalized.get("fee_plan_version")
            if plan_version is not None and plan_version <= 0:
                errors.append(("E-VALUE", "fee_plan_version",
                               "料率プランバージョンは正数です"))
        if category == "CONTRACT_UNIT":
            valid_from = normalized.get("valid_from")
            valid_to = normalized.get("valid_to")
            if valid_from and valid_to and valid_to < valid_from:
                errors.append(("E-VALUE", "valid_to",
                               "効力終了日は開始日以降です"))
        if category == "LEASE":
            for field in ("rent_amount", "common_fee_amount",
                          "deposit_amount", "key_money_amount"):
                amount = normalized.get(field)
                if amount is not None and amount < 0:
                    errors.append(("E-VALUE", field,
                                   f"{field} は 0 以上です"))
            due_day = normalized.get("payment_due_day")
            if due_day is not None and not (1 <= due_day <= 28
                                            or due_day == 31):
                errors.append(("E-VALUE", "payment_due_day",
                               "支払日は 1–28 又は 31 です"))
        if category == "PARKING_LOT":
            rent = normalized.get("monthly_rent")
            if rent is not None and rent < 0:
                errors.append(("E-VALUE", "monthly_rent",
                               "区画賃料は 0 以上です"))
            status = normalized.get("status")
            if status is not None and status not in ("ACTIVE",
                                                      "INACTIVE"):
                errors.append(("E-VALUE", "status",
                               "区画状態の値域が正しくありません"))
        if category == "PARKING_CONTRACT":
            rent = normalized.get("monthly_rent")
            if rent is not None and rent < 0:
                errors.append(("E-VALUE", "monthly_rent",
                               "区画賃料は 0 以上です"))
            start_date = normalized.get("start_date")
            end_date = normalized.get("end_date")
            if start_date and end_date and end_date < start_date:
                errors.append(("E-VALUE", "end_date",
                               "終了日は開始日以降です"))
            status = normalized.get("status")
            if status is not None and status not in ("ACTIVE",
                                                      "ENDED"):
                errors.append(("E-VALUE", "status",
                               "駐車契約状態の値域が正しくありません"))
        if category == "LEASE_PARTY":
            role = normalized.get("party_role")
            if role is not None and role not in (
                    "LESSEE", "CO_OCCUPANT", "GUARANTOR",
                    "EMERGENCY_CONTACT", "CORPORATE_RESIDENT"):
                errors.append(("E-VALUE", "party_role",
                               "役割の値域が正しくありません"))
            valid_from = normalized.get("valid_from")
            valid_to = normalized.get("valid_to")
            if valid_from and valid_to and valid_to <= valid_from:
                errors.append(("E-VALUE", "valid_to",
                               "効力終了日は開始日より後です"))
        if category == "SHARE":
            numerator = normalized.get("share_numerator")
            denominator = normalized.get("share_denominator")
            if numerator is not None and numerator <= 0:
                errors.append(("E-VALUE", "share_numerator",
                               "持分分子は正数です"))
            if denominator is not None and denominator <= 0:
                errors.append(("E-VALUE", "share_denominator",
                               "持分分母は正数です"))
            valid_from = normalized.get("valid_from")
            valid_to = normalized.get("valid_to")
            if valid_from and valid_to and valid_to <= valid_from:
                errors.append(("E-VALUE", "valid_to",
                               "効力終了日は開始日より後です"))
        # ---- B4 field rules (spec 7.3 amount qualification) --------
        if category == "OPENING_BALANCE":
            proven = normalized.get("proven_amount")
            if proven is not None and proven < 0:
                errors.append(("E-VALUE", "proven_amount",
                               "証明額は 0 以上です"))
            unidentified = normalized.get("unidentified_amount")
            if unidentified is not None and (
                    unidentified < 0
                    or (proven is not None and unidentified > proven)):
                errors.append(("E-VALUE", "unidentified_amount",
                               "未識別額は 0 以上かつ証明額以下です"))
        if category in ("UNALLOCATED_PAYMENT", "OPENING_RECEIVABLE",
                        "MGMT_FEE_CARRYOVER",
                        "REPAIR_PAYABLE_UNRESERVED",
                        "SETTLED_UNREMITTED", "REMITTANCE_UNKNOWN"):
            amount = normalized.get("amount")
            if amount is not None and amount <= 0:
                errors.append(("E-VALUE", "amount",
                               "金額は正数です（§7.3 金額資格）"))
        if category == "DEPOSIT_HELD":
            for field in ("agreed_amount", "received_amount",
                          "refunded_amount", "transferred_amount"):
                amount = normalized.get(field)
                if amount is not None and amount < 0:
                    errors.append(("E-VALUE", field,
                                   f"{field} は 0 以上です"))
            received = normalized.get("received_amount")
            refunded = normalized.get("refunded_amount")
            transferred = normalized.get("transferred_amount")
            if None not in (received, refunded, transferred) and \
                    received - refunded - (transferred or 0) < 0:
                errors.append(("E-VALUE", "received_amount",
                               "残高（受入−返還−振替）が負になります"))
            custodian = normalized.get("custodian_type")
            if custodian is not None and custodian not in (
                    "COMPANY", "OWNER", "OTHER",
                    "管理会社", "オーナー", "その他"):
                errors.append(("E-VALUE", "custodian_type",
                               "保管主体の値域が正しくありません"))
        if category == "ADVANCE_TAKEN_OVER":
            historical = normalized.get("historical_paid_amount")
            receivable = normalized.get("opening_receivable_amount")
            for field, amount in (
                    ("historical_paid_amount", historical),
                    ("opening_receivable_amount", receivable)):
                if amount is not None and amount < 0:
                    errors.append(("E-VALUE", field,
                                   f"{field} は 0 以上です"))
            if historical == 0 and receivable == 0:
                errors.append(("E-VALUE", "historical_paid_amount",
                               "双金額が共に 0 の行は受付できません"))
        if category == "REPAIR_PAYABLE_RESERVED":
            for field in ("deduction_amount", "paid_amount",
                          "in_process_amount", "unpaid_amount"):
                amount = normalized.get(field)
                if amount is not None and amount < 0:
                    errors.append(("E-VALUE", field,
                                   f"{field} は 0 以上です"))
        if category == "REMITTANCE_UNKNOWN":
            status = normalized.get("debit_evidence_status")
            if status is not None and status not in (
                    "DEBIT_CONFIRMED", "DEBIT_NOT_CONFIRMED",
                    "UNVERIFIABLE"):
                errors.append(("E-VALUE", "debit_evidence_status",
                               "出金証拠状態の値域が正しくありません"))
            attempt_amount = normalized.get("attempt_amount")
            if attempt_amount is not None and attempt_amount <= 0:
                errors.append(("E-VALUE", "attempt_amount",
                               "試行金額は正数です"))
        if category in ("SETTLED_UNREMITTED", "REMITTANCE_UNKNOWN"):
            seq = normalized.get("obligation_seq")
            if seq is not None and seq <= 0:
                errors.append(("E-VALUE", "obligation_seq",
                               "義務連番は正数です"))
        return errors

    # ---- share merged-set validation (spec 5.1) -----------------------
    def _share_segments(entries):
        """entries: [{party, num, den, from(date), to(date|None), ref}].
        Returns (overlaps, segments): overlaps are (ref_a, ref_b) pairs
        of the same party with intersecting periods; segments are
        (start, end|None, {party: Fraction}, [refs]) over the union
        timeline cut at every share boundary."""
        overlaps = []
        for i, first in enumerate(entries):
            for second in entries[i + 1:]:
                if first["party"] != second["party"]:
                    continue
                first_end = first["to"] or date(9999, 12, 31)
                second_end = second["to"] or date(9999, 12, 31)
                if first["from"] < second_end and second["from"] < first_end:
                    overlaps.append((first["ref"], second["ref"]))
        boundaries = sorted(
            {e["from"] for e in entries}
            | {e["to"] for e in entries if e["to"] is not None})
        segments = []
        for idx, start in enumerate(boundaries):
            end = boundaries[idx + 1] if idx + 1 < len(boundaries) else None
            holders = {}
            refs = []
            for entry in entries:
                entry_end = entry["to"] or date(9999, 12, 31)
                probe_end = end or date(9999, 12, 31)
                if entry["from"] <= start and entry_end >= probe_end \
                        and entry["from"] < probe_end:
                    holders[entry["party"]] = holders.get(
                        entry["party"], Fraction(0)) + Fraction(
                            entry["num"], entry["den"])
                    refs.append(entry["ref"])
            if refs:
                segments.append((start, end, holders, refs))
        return overlaps, segments

    # ---- share gate predicate (spec 5.3, IM-E06) ----------------------
    def share_gate_violations(db, tenant_id, unit_id, start_date,
                              end_date):
        """Every shared interval (a period in which more than one
        party holds rights in the unit) intersecting the target
        period. The target period is converted to the half-open
        [start_date, end_date + 1 day); end_date None means
        [start_date, infinity). The target is never truncated by any
        plan period (spec 5.3 / M-024)."""
        target_start = start_date
        target_end = (end_date + timedelta(days=1)) if end_date else None
        shares = db.execute(
            """SELECT * FROM ownership_shares
               WHERE tenant_id=? AND unit_id=? ORDER BY valid_from, id""",
            (tenant_id, unit_id)).fetchall()
        entries = [{
            "party": row["party_id"], "num": row["share_numerator"],
            "den": row["share_denominator"], "from": row["valid_from"],
            "to": row["valid_to"], "ref": row["id"],
        } for row in shares]
        if not entries:
            return []
        _overlaps, segments = _share_segments(entries)
        violations = []
        for seg_start, seg_end, holders, _refs in segments:
            if len(holders) < 2:
                continue
            seg_end_open = seg_end or date(9999, 12, 31)
            if seg_start >= (target_end or date(9999, 12, 31)) \
                    or seg_end_open <= target_start:
                continue
            violations.append({
                "party_ids": sorted(holders.keys()),
                "from": seg_start.isoformat(),
                "to": (seg_end - timedelta(days=1)).isoformat()
                      if seg_end else None,
            })
        return violations

    # ---- unit mirror derivation (spec 5.2) -----------------------------
    def derive_unit_mirror(db, actor, unit_id):
        """EXPLICIT switch + owner mirror: the representative is the
        largest holder effective today (ties: registration order),
        following the existing G1-02 derivation convention. Returns
        the representative party id or None."""
        unit = get(db, "units", unit_id, lock=True)
        shares = db.execute(
            """SELECT * FROM ownership_shares
               WHERE tenant_id=? AND unit_id=? ORDER BY valid_from, id""",
            (TENANT_ID, unit_id)).fetchall()
        if not shares:
            return None
        changes = {}
        if unit["share_mode"] != "EXPLICIT":
            changes["share_mode"] = "EXPLICIT"
        today = date.today()
        effective = [s for s in shares
                     if s["valid_from"] <= today
                     and (s["valid_to"] is None or s["valid_to"] > today)]
        pool = effective
        if not pool:
            latest = max(s["valid_from"] for s in shares)
            pool = [s for s in shares if s["valid_from"] == latest]
        totals = {}
        first_seen = {}
        for share in pool:
            party = share["party_id"]
            totals[party] = totals.get(party, Fraction(0)) + Fraction(
                share["share_numerator"], share["share_denominator"])
            first_seen.setdefault(party, share["id"])
        representative = max(
            totals, key=lambda p: (totals[p], -first_seen[p]))
        if int(unit["owner_party_id"]) != int(representative):
            changes["owner_party_id"] = representative
        if changes:
            update(db, actor, "units", unit, changes)
        return representative

    # ---- B3 helpers (spec section 6) -----------------------------------
    B3_HELD_CODES = {
        "W-MIGRATION-STATE-UNKNOWN", "W-MIGRATION-EVIDENCE",
        "W-REF-UNRESOLVED", "W-ASSIGNEE-UNRESOLVED",
        "W-FEE-PLAN-UNRESOLVED", "W-DESTINATION-UNREGISTERED",
        "W-DESTINATION-UNCONFIRMED", "W-SHARE-INCOMPLETE",
        "W-AGGREGATE-CHILD", "W-AGGREGATE-PARENT", "W-MIRROR-MISMATCH",
    }
    MGMT_MIGRATION_STATES = ("ACTIVE", "ENDED")
    LEASE_MIGRATION_STATES = ("SIGNED", "OCCUPIED",
                              "TERMINATION_PENDING", "ENDED")
    LEASE_PARTY_ROLES = ("LESSEE", "CO_OCCUPANT", "GUARANTOR",
                         "EMERGENCY_CONTACT", "CORPORATE_RESIDENT")
    RENT_ZERO_REASON_CODES = {"USAGE_LOAN", "COMPANY_HOUSING",
                              "EVIDENCED_OTHER"}
    OBLIGATION_TYPES = {
        "IMPORTANT_MATTER_EXPLANATION", "MANAGEMENT_REPORT",
        "RENEWAL_PROCEDURE", "TERMINATION_PROCEDURE",
    }
    OBLIGATION_DOMAIN = {
        "IMPORTANT_MATTER_EXPLANATION":
            ("DOCUMENT_INSTANCE", "EXPLANATION_INITIAL",
             "STATUTORY_EXPLANATION"),
        "MANAGEMENT_REPORT":
            ("DOCUMENT_INSTANCE", "PERIODIC_REPORT", "STATUTORY_REPORT"),
        "RENEWAL_PROCEDURE": ("RENEWAL_CASE", None, None),
        "TERMINATION_PROCEDURE": ("TERMINATION_CASE", None, None),
    }

    def resolve_user_id(db, key):
        """Section 4 ruling 6: an assignee is resolved from the source
        key only (an existing user's id or employee_code); there is no
        department-head defaulting in this batch."""
        if key is None:
            return None
        key = str(key)
        row = None
        if key.isdigit():
            row = db.execute(
                "SELECT id FROM users WHERE id=?",
                (int(key),)).fetchone()
        if row is None:
            row = db.execute(
                "SELECT id FROM users WHERE employee_code=?",
                (key,)).fetchone()
        return int(row["id"]) if row is not None else None

    # ---- B4 helpers (spec section 7) --------------------------------
    B4_HELD_CODES = {
        "W-EVIDENCE-MISSING", "W-OPENING-REF", "W-CUSTODIAN-MISMATCH",
        "W-SEGMENT-OCCUPIED", "W-SEGMENT-OVERFLOW",
        "W-DECLARATION-UNKNOWN", "W-DESTINATION-UNREGISTERED",
        "W-DESTINATION-UNCONFIRMED", "W-ASSIGNEE-UNRESOLVED",
    }

    # Section 7.3 F6: source fee labels are mapped onto the frozen
    # section 6 fee-item codes; anything else is unresolvable (HELD).
    FEE_ITEM_MAP = {
        "MANAGEMENT_FEE": "MANAGEMENT_FEE", "MGMT_FEE": "MANAGEMENT_FEE",
        "管理費": "MANAGEMENT_FEE",
        "COMMON_AREA_FEE": "COMMON_AREA_FEE", "共益費": "COMMON_AREA_FEE",
    }

    CUSTODIAN_MAP = {"COMPANY": "COMPANY", "管理会社": "COMPANY",
                     "OWNER": "OWNER", "オーナー": "OWNER",
                     "OTHER": "OTHER", "その他": "OTHER"}

    OPENING_CATEGORIES = (
        "OPENING_BALANCE", "UNALLOCATED_PAYMENT", "OPENING_RECEIVABLE",
        "DEPOSIT_HELD", "ADVANCE_TAKEN_OVER", "MGMT_FEE_CARRYOVER",
        "REPAIR_PAYABLE_UNRESERVED", "REPAIR_PAYABLE_RESERVED",
        "SETTLED_UNREMITTED", "REMITTANCE_UNKNOWN", "UNRESOLVED")

    def find_fund_account(db, account_code):
        if account_code is None:
            return None
        return db.execute(
            """SELECT * FROM fund_accounts
               WHERE tenant_id=? AND account_code=?""",
            (TENANT_ID, account_code)).fetchone()

    def coverage_contract(db, lease_id):
        """The management contract currently covering a lease's unit
        (latest coverage row wins). Returns the contract row or None."""
        return db.execute(
            """SELECT mc.* FROM management_contracts mc
               JOIN management_contract_units cu
                 ON cu.tenant_id=mc.tenant_id
                 AND cu.management_contract_id=mc.id
               JOIN leases l ON l.tenant_id=cu.tenant_id
                 AND l.unit_id=cu.unit_id
               WHERE mc.tenant_id=? AND l.id=?
               ORDER BY cu.valid_from DESC, cu.id DESC LIMIT 1""",
            (TENANT_ID, lease_id)).fetchone()

    def find_destination(db, payee_id, version):
        if payee_id is None or version is None:
            return None
        return db.execute(
            """SELECT * FROM remittance_destinations
               WHERE tenant_id=? AND payee_party_id=? AND destination_version=?""",
            (TENANT_ID, payee_id, version)).fetchone()

    def find_fee_plan(db, plan_code, plan_version):
        if plan_code is None or plan_version is None:
            return None
        return db.execute(
            """SELECT * FROM fee_plans
               WHERE tenant_id=? AND plan_code=? AND plan_version=?""",
            (TENANT_ID, plan_code, plan_version)).fetchone()

    def build_contract_snapshots(db, payload, plan):
        """Compose the section 6.1 terms snapshots from the fee plan
        version plus the contract's individual terms. Returns
        (fee_plan_snapshot, charge_rule_snapshot, missing) where
        missing lists the snapshot elements that could not be filled
        (an empty / partial snapshot must never post)."""
        def _num(value):
            return str(value) if value is not None else None

        included = plan["included_charge_types"]
        if isinstance(included, str):
            included = _loads(included)
        rate_type = payload.get("fee_rate_type") \
            or plan["calculation_basis"]
        rate_value = payload.get("fee_rate_value")
        if rate_value is None:
            rate_value = plan["rate"]
        charge_scope = payload.get("fee_charge_scope") or included
        fee_snapshot = {
            "plan_code": plan["plan_code"],
            "plan_version": plan["plan_version"],
            "rate_type": rate_type,
            "rate_value": _num(rate_value),
            "charge_scope": charge_scope,
            "settlement_cutoff_day": payload.get("settlement_cutoff_day"),
            "remittance_day": payload.get("remittance_day"),
            "proration_rule": payload.get("proration_rule"),
            "tax_treatment": payload.get("tax_treatment"),
            "tax_inclusive": bool(plan["tax_inclusive"]),
            "tax_rate": _num(plan["tax_rate"]),
            "rounding_rule": plan["rounding_rule"],
            "minimum_fee": plan["minimum_fee"],
            "vacancy_exempt": bool(plan["vacancy_exempt"]),
        }
        # FIX-J WS-A (F-R5-03): per-charge-code rule form via the one
        # shared derivation (rental.derive_charge_rule_snapshot --
        # plan_snapshots semantics: every ACTIVE charge_types row of
        # the tenant in id order, BROKERAGE gaining
        # settlement_deduction_allowed=False; included_charge_types
        # never filters). Dictionary supplied via the caller db.
        from backend import rental as _rental_fixj
        charge_snapshot = _rental_fixj.derive_charge_rule_snapshot(
            db, TENANT_ID)
        missing = []
        for element in ("rate_type", "rate_value", "charge_scope",
                        "settlement_cutoff_day", "remittance_day",
                        "proration_rule", "tax_treatment"):
            value = fee_snapshot[element]
            if value is None or value == "" or value == []:
                missing.append(element)
        return fee_snapshot, charge_snapshot, missing

    def create_obligation_domain_record(db, actor, note_id, otype,
                                        target_type, target_id, payload):
        """M-032: create the owning frozen domain's formal record in
        its earliest state, holding the note id as the carry-over key
        (design memo recorded before implementation). Returns
        (domain_record_type, domain_record_id) or None when no
        earliest-state form exists for this target (build brief
        section 4 ruling 3: never invent one)."""
        spec = OBLIGATION_DOMAIN.get(otype)
        if spec is None:
            return None
        kind = spec[0]
        if kind == "DOCUMENT_INSTANCE":
            _kind, doc_type, legal_class = spec
            if target_type == "MGMT_CONTRACT":
                contract = get(db, "management_contracts", target_id)
                mgmt_id, lease_id = target_id, None
                recipient = contract["owner_party_id"]
            else:
                lease = get(db, "leases", target_id)
                mgmt_id, lease_id = None, target_id
                recipient = lease["tenant_party_id"]
            snapshot = {
                "migration_obligation_note_id": note_id,
                "obligation_type": otype,
                "target_type": target_type,
                "target_id": target_id,
                "source": "MIGRATION",
            }
            instance_id = insert(db, actor, "document_instances", {
                "doc_number": f"MIG-{note_id}",
                "document_type": doc_type,
                "legal_class": legal_class,
                "legal_applicability": "STATUTORY",
                "applicability_mode": None,
                "intake_kind": "MIGRATION",
                "template_version_id": 0,
                "management_contract_id": mgmt_id,
                "lease_id": lease_id,
                "recipient_party_id": recipient,
                "subject_refs": _canonical(snapshot),
                "business_root_key": f"MIGRATION-OBLIGATION:{note_id}",
                "revision_no": 1,
                "content_snapshot": _canonical(snapshot),
                "content_hash": _sha256(_canonical(snapshot)),
                "source_fact_type": "DRAFT",
                "source_event_id": None,
                "file_id": None,
                "status": "DRAFT",
                "migration_obligation_note_id": note_id,
            })
            return ("DOCUMENT_INSTANCE", instance_id)
        if kind == "RENEWAL_CASE":
            if target_type == "MGMT_CONTRACT":
                contract = get(db, "management_contracts", target_id)
                subject_type, subject_id = "MANAGEMENT_CONTRACT", target_id
                contract_id = target_id
                term_start = contract["start_date"]
                term_end = contract["end_date"] \
                    or payload.get("migration_baseline_date")
            else:
                lease = get(db, "leases", target_id)
                covering = db.execute(
                    """SELECT mc.id AS id FROM management_contracts mc
                       JOIN management_contract_units cu
                         ON cu.tenant_id=mc.tenant_id
                         AND cu.management_contract_id=mc.id
                       WHERE mc.tenant_id=? AND cu.unit_id=?
                       ORDER BY mc.id LIMIT 1""",
                    (TENANT_ID, lease["unit_id"])).fetchone()
                if covering is None:
                    return None
                subject_type, subject_id = "LEASE", target_id
                contract_id = int(covering["id"])
                term_start = lease["start_date"]
                term_end = lease["scheduled_end_date"] \
                    or payload.get("migration_baseline_date")
            if term_start is None or term_end is None:
                return None
            case_id = db.execute(
                """SELECT COALESCE(MAX(case_id),0)+1 AS n
                   FROM renewal_cases WHERE tenant_id=?""",
                (TENANT_ID,)).fetchone()["n"]
            row_id = insert(db, actor, "renewal_cases", {
                "case_id": case_id,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "contract_id": contract_id,
                "term_identity": f"MIGRATION-OBLIGATION:{note_id}",
                "term_start": term_start,
                "term_end": term_end,
                "case_status": "OPEN",
                "superseded_by_case_id": None,
                "escalated": 0,
                "created_actor_type": "MIGRATION",
                "migration_obligation_note_id": note_id,
            })
            return ("RENEWAL_CASE", row_id)
        # TERMINATION_CASE (G1-05 B3 form, earliest state OPEN).
        if target_type == "MGMT_CONTRACT":
            subject_type, subject_id = "MANAGEMENT_CONTRACT", target_id
            contract_id = target_id
        else:
            subject_type, subject_id = "LEASE", target_id
            contract_id = None
        row_id = insert(db, actor, "termination_cases", {
            "case_id": 0,
            "termination_process_id": None,
            "subject_type": subject_type,
            "subject_id": subject_id,
            "contract_id": contract_id,
            "case_status": "OPEN",
            "tracking_only": 0,
            "prior_case_id": None,
            "created_actor_type": "MIGRATION",
            "migration_obligation_note_id": note_id,
        })
        db.execute(
            """UPDATE termination_cases
               SET case_id=?, termination_process_id=?
               WHERE tenant_id=? AND id=?""",
            (row_id, row_id, TENANT_ID, row_id))
        return ("TERMINATION_CASE", row_id)

    def create_obligation_note(db, actor, job, row, target_type,
                               target_id):
        """M-032 note registration in the posting transaction. DONE
        obligations are evidence only (no domain event is forged);
        PENDING / UNKNOWN obligations also create the domain record."""
        payload = _loads(row["normalized_payload"]) or {}
        otype = payload.get("obligation_type")
        if not otype:
            return None
        existing = db.execute(
            """SELECT id FROM migration_obligation_notes
               WHERE tenant_id=? AND staging_row_id=?""",
            (TENANT_ID, row["id"])).fetchone()
        if existing is not None:
            return int(existing["id"])
        ostatus = payload.get("obligation_status") or "PENDING"
        note_id = insert_append(db, actor, "migration_obligation_notes", {
            "target_type": target_type,
            "target_id": target_id,
            "obligation_type": otype,
            "status": ostatus,
            "evidence_ref": payload.get("obligation_evidence_ref")
                            or payload.get("evidence_ref"),
            "due_date": payload.get("obligation_due_date"),
            "assignee_user_id": resolve_user_id(
                db, payload.get("obligation_assignee_key")),
            "domain_record_type": None,
            "domain_record_id": None,
            "job_id": job["id"],
            "staging_row_id": row["id"],
            "closed_at": None,
        })
        if ostatus == "DONE":
            return note_id
        domain = create_obligation_domain_record(
            db, actor, note_id, otype, target_type, target_id, payload)
        if domain is not None:
            note = get(db, "migration_obligation_notes", note_id)
            update(db, actor, "migration_obligation_notes", note, {
                "domain_record_type": domain[0],
                "domain_record_id": domain[1],
            })
        if ostatus in ("PENDING", "UNKNOWN"):
            # T-10 (C-B6-7): automatic operation_cases linkage in the
            # same transaction as the note registration.
            link_obligation_case(db, actor, note_id)
        return note_id

    def obligation_domain_completed(db, domain_type, domain_id):
        if domain_type == "DOCUMENT_INSTANCE":
            row = db.execute(
                """SELECT status FROM document_instances
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, domain_id)).fetchone()
            return row is not None and row["status"] == "ISSUED"
        if domain_type == "RENEWAL_CASE":
            row = db.execute(
                """SELECT case_status FROM renewal_cases
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, domain_id)).fetchone()
            return row is not None and row["case_status"] == "FULLY_CLOSED"
        if domain_type == "TERMINATION_CASE":
            row = db.execute(
                """SELECT case_status FROM termination_cases
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, domain_id)).fetchone()
            return row is not None and row["case_status"] == "CLOSED"
        return False

    def try_close_obligation_notes(db, actor, note_ids):
        """Section 4 ruling 4: a note closes only when its domain
        record has reached its completion state. UNKNOWN is carried
        as incomplete, never as done. DONE notes (evidence only, no
        domain record) close on their fulfilled-evidence status."""
        closed = []
        for note_id in note_ids:
            note = db.execute(
                """SELECT * FROM migration_obligation_notes
                   WHERE tenant_id=? AND id=? FOR UPDATE""",
                (TENANT_ID, note_id)).fetchone()
            if note is None or note["closed_at"] is not None:
                continue
            if note["status"] == "DONE":
                update(db, actor, "migration_obligation_notes", note, {
                    "closed_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f")})
                closed.append(int(note_id))
                continue
            if not note["domain_record_type"] \
                    or not note["domain_record_id"]:
                continue
            if obligation_domain_completed(
                    db, note["domain_record_type"],
                    int(note["domain_record_id"])):
                update(db, actor, "migration_obligation_notes", note, {
                    "closed_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f")})
                closed.append(int(note_id))
        return closed

    # ---- entity creation for posting (spec 5.2) -------------------------
    def create_entity_for_row(db, actor, job, row, touched_units):
        payload = _loads(row["normalized_payload"]) or {}
        category = row["object_category"]
        if category == "BUILDING":
            branch_id = None
            branch = db.execute(
                """SELECT * FROM branches
                   WHERE tenant_id=? AND branch_code=?""",
                (TENANT_ID, payload.get("branch_code") or "MAIN")
            ).fetchone()
            if branch is not None:
                branch_id = branch["id"]
            new_id = insert(db, actor, "buildings", {
                "building_code": payload.get("building_code"),
                "building_name": payload.get("building_name"),
                "postal_code": payload.get("postal_code"),
                "address": payload.get("address"),
                "building_type": payload.get("building_type"),
                "structure_type": payload.get("structure_type"),
                "construction_month": payload.get("construction_month"),
                "floor_count": payload.get("floor_count"),
                "management_start_date":
                    payload.get("management_start_date"),
                "status": "ACTIVE",
                "notes": payload.get("notes"),
                "branch_id": branch_id,
            })
            return "BUILDING", new_id
        if category == "PARTY":
            new_id = insert(db, actor, "parties", {
                "party_code": payload.get("party_code"),
                "party_type": payload.get("party_type"),
                "display_name": payload.get("display_name"),
                "name_kana": payload.get("name_kana"),
                "postal_code": payload.get("postal_code"),
                "address": payload.get("address"),
                "phone": payload.get("phone"),
                "email": payload.get("email"),
                "contact_person": payload.get("contact_person"),
                "representative_name": payload.get("representative_name"),
                "invoice_registrant_number":
                    payload.get("invoice_registrant_number"),
                "remittance_account_holder":
                    payload.get("remittance_account_holder"),
                "remittance_destination_ref":
                    payload.get("remittance_destination_ref"),
                "status": "ACTIVE",
                "notes": payload.get("notes"),
            })
            return "PARTY", new_id
        if category == "UNIT":
            building = resolve_ref_entity(
                db, job, "BUILDING", payload.get("building_key"))
            owner = resolve_ref_entity(
                db, job, "PARTY", payload.get("owner_key"))
            if building is None or owner is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "部屋の物件／所有者を解決できません")
            new_id = insert(db, actor, "units", {
                "building_id": building[1],
                "unit_number": payload.get("unit_number"),
                "owner_party_id": owner[1],
                "floor_number": payload.get("floor_number"),
                "floor_area": payload.get("floor_area"),
                "layout_type": payload.get("layout_type"),
                "advertised_rent": payload.get("advertised_rent"),
                "advertised_common_fee":
                    payload.get("advertised_common_fee") or 0,
                "management_status": "MANAGED",
                "occupancy_status": "VACANT",
                "notes": payload.get("notes"),
            })
            return "UNIT", new_id
        if category == "SHARE":
            unit = resolve_ref_entity(
                db, job, "UNIT", payload.get("unit_key"))
            party = resolve_ref_entity(
                db, job, "PARTY", payload.get("party_key"))
            if unit is None or party is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "持分の部屋／所有者を解決できません")
            new_id = insert(db, actor, "ownership_shares", {
                "unit_id": unit[1],
                "party_id": party[1],
                "share_numerator": payload.get("share_numerator"),
                "share_denominator": payload.get("share_denominator"),
                "valid_from": payload.get("valid_from"),
                "valid_to": payload.get("valid_to"),
                "acquisition_reason": payload.get("acquisition_reason"),
                "notes": payload.get("notes"),
            })
            touched_units.add(unit[1])
            return "OWNERSHIP_SHARE", new_id
        if category == "MGMT_CONTRACT":
            owner = resolve_ref_entity(
                db, job, "PARTY", payload.get("owner_key"))
            principal = resolve_ref_entity(
                db, job, "PARTY", payload.get("principal_key"))
            payee = resolve_ref_entity(
                db, job, "PARTY", payload.get("payee_key"))
            user_id = resolve_user_id(
                db, payload.get("assigned_user_key"))
            plan = find_fee_plan(db, payload.get("fee_plan_code"),
                                 payload.get("fee_plan_version"))
            if owner is None or principal is None or payee is None \
                    or user_id is None or plan is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "管理契约の当事者／担当者／料率プランを解決できません")
            fee_snap, charge_snap, missing = build_contract_snapshots(
                db, payload, plan)
            if missing:
                raise _PostingFailure(
                    "E-VALUE", row["id"],
                    "条款快照の構成要素が欠落しています: "
                    + ", ".join(missing))
            branch_id = None
            branch_code = payload.get("branch_code")
            if branch_code:
                branch = db.execute(
                    """SELECT id FROM branches
                       WHERE tenant_id=? AND branch_code=?""",
                    (TENANT_ID, branch_code)).fetchone()
                branch_id = branch["id"] if branch else None
            if branch_id is None:
                # Section 6.1: the default branch follows the covered
                # unit's building; fall back to MAIN.
                for child in db.execute(
                        """SELECT * FROM import_staging_rows
                           WHERE tenant_id=? AND job_id=?
                             AND object_category='CONTRACT_UNIT'""",
                        (TENANT_ID, job["id"])).fetchall():
                    child_payload = _loads(
                        child["normalized_payload"]) or {}
                    if child_payload.get("contract_key") != \
                            row["source_record_key"]:
                        continue
                    unit = resolve_ref_entity(
                        db, job, "UNIT", child_payload.get("unit_key"))
                    if unit is None:
                        continue
                    building = db.execute(
                        """SELECT b.branch_id AS branch_id FROM units u
                           JOIN buildings b
                             ON b.tenant_id=u.tenant_id AND b.id=u.building_id
                           WHERE u.tenant_id=? AND u.id=?""",
                        (TENANT_ID, unit[1])).fetchone()
                    if building is not None and building["branch_id"]:
                        branch_id = int(building["branch_id"])
                        break
            if branch_id is None:
                branch = db.execute(
                    """SELECT id FROM branches
                       WHERE tenant_id=? AND branch_code='MAIN'""",
                    (TENANT_ID,)).fetchone()
                branch_id = branch["id"] if branch else None
            dest_id = None
            if payload.get("destination_version") is not None:
                dest = db.execute(
                    """SELECT id FROM remittance_destinations
                       WHERE tenant_id=? AND payee_party_id=?
                         AND destination_version=?""",
                    (TENANT_ID, payee[1],
                     payload["destination_version"])).fetchone()
                dest_id = dest["id"] if dest else None
            new_id = insert(db, actor, "management_contracts", {
                "contract_code": payload.get("contract_code"),
                "owner_party_id": owner[1],
                "principal_party_id": principal[1],
                "payee_party_id": payee[1],
                "acquisition_channel": payload.get("acquisition_channel"),
                "accepted_date": payload.get("accepted_date"),
                "acquired_date": payload.get("acquired_date"),
                "start_date": payload.get("start_date"),
                "end_date": payload.get("end_date"),
                "previous_manager_name":
                    payload.get("previous_manager_name"),
                "assigned_user_id": user_id,
                "fee_plan_id": plan["id"],
                "fee_plan_version": plan["plan_version"],
                "fee_plan_snapshot": _canonical(fee_snap),
                "charge_rule_snapshot": _canonical(charge_snap),
                "settlement_cutoff_day":
                    payload.get("settlement_cutoff_day"),
                "remittance_day": payload.get("remittance_day"),
                "deposit_custodian": payload.get("deposit_custodian"),
                "status": payload.get("status"),
                "termination_reason": payload.get("termination_reason"),
                "notes": payload.get("notes"),
                "branch_id": branch_id,
                "remittance_destination_id": dest_id,
            })
            # Terms V1, generated atomically with the contract row
            # (spec 6.1 / INV-I): source MIGRATION, effective from the
            # migration baseline date, with the migration annotations
            # inside the snapshot.
            terms_snapshot = {
                "fee_plan_snapshot": fee_snap,
                "charge_rule_snapshot": charge_snap,
                "source": "MIGRATION",
                "migration": {
                    "source": "MIGRATION",
                    "baseline_date": payload.get("migration_baseline_date"),
                    "historical_recalculation_start":
                        payload.get("migration_baseline_date"),
                    "evidence_ref": payload.get("evidence_ref"),
                    "source_trust_note":
                        "来源台帳行＋payload_hash による証拠参照の範囲で"
                        "可信とする（迁移基準日以降が歴史可復算起点）",
                },
            }
            insert_append(db, actor, "contract_terms_versions", {
                "contract_id": new_id,
                "terms_version": 1,
                "terms_snapshot": _canonical(terms_snapshot),
                "effective_from": payload.get("migration_baseline_date"),
                "effective_to": None,
                "source_amendment_id": None,
                "supersedes_version_id": None,
                "version_status": "EFFECTIVE",
                "source": "MIGRATION",
                "created_actor_type": "MIGRATION",
            })
            return "MGMT_CONTRACT", new_id
        if category == "LEASE":
            unit = resolve_ref_entity(
                db, job, "UNIT", payload.get("unit_key"))
            tenant = resolve_ref_entity(
                db, job, "PARTY", payload.get("tenant_key"))
            guarantor = resolve_ref_entity(
                db, job, "PARTY", payload.get("guarantor_key"))
            if unit is None or tenant is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "賃貸契约の部屋／借主を解決できません")
            if payload.get("guarantor_key") and guarantor is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "賃貸契约の保証人を解決できません")
            new_id = insert(db, actor, "leases", {
                "lease_code": payload.get("lease_code"),
                "application_id": None,
                "unit_id": unit[1],
                "tenant_party_id": tenant[1],
                "guarantor_party_id": guarantor[1] if guarantor else None,
                "contract_type": payload.get("contract_type"),
                "signed_date": payload.get("signed_date"),
                "start_date": payload.get("start_date"),
                "scheduled_end_date": payload.get("scheduled_end_date"),
                "actual_move_in_date": payload.get("actual_move_in_date"),
                "rent_amount": payload.get("rent_amount"),
                "common_fee_amount": payload.get("common_fee_amount") or 0,
                "deposit_amount": payload.get("deposit_amount"),
                "key_money_amount": payload.get("key_money_amount") or 0,
                "payment_due_day": payload.get("payment_due_day"),
                "proration_rule": payload.get("proration_rule"),
                "external_signature_status":
                    payload.get("external_signature_status"),
                "termination_notice_date":
                    payload.get("termination_notice_date"),
                "scheduled_move_out_date":
                    payload.get("scheduled_move_out_date"),
                "actual_move_out_date":
                    payload.get("actual_move_out_date"),
                "termination_reason": payload.get("termination_reason"),
                "status": payload.get("status"),
            })
            return "LEASE", new_id
        if category == "LEASE_PARTY":
            lease = resolve_ref_entity(
                db, job, "LEASE", payload.get("lease_key"))
            party = resolve_ref_entity(
                db, job, "PARTY", payload.get("party_key"))
            if lease is None or party is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "lease_parties の lease／当事者を解決できません")
            new_id = insert(db, actor, "lease_parties", {
                "lease_id": lease[1],
                "party_id": party[1],
                "party_role": payload.get("party_role"),
                "is_primary": 1 if payload.get("is_primary") else 0,
                "valid_from": payload.get("valid_from"),
                "valid_to": payload.get("valid_to"),
                "notes": payload.get("notes"),
                "created_actor_type": "MIGRATION",
            })
            return "LEASE_PARTY", new_id
        if category == "PARKING_LOT":
            building = resolve_ref_entity(
                db, job, "BUILDING", payload.get("building_key"))
            if building is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "駐車区画の物件を解決できません")
            new_id = insert(db, actor, "parking_lots", {
                "lot_code": payload.get("lot_code"),
                "building_id": building[1],
                "monthly_rent": payload.get("monthly_rent"),
                "status": payload.get("status") or "ACTIVE",
                "notes": payload.get("notes"),
            })
            return "PARKING_LOT", new_id
        if category == "PARKING_CONTRACT":
            lot = resolve_ref_entity(
                db, job, "PARKING_LOT", payload.get("lot_key"))
            tenant = resolve_ref_entity(
                db, job, "PARTY", payload.get("tenant_key"))
            if lot is None or tenant is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "駐車場契約の区画／契約者を解決できません")
            # Posting-time guard (defence in depth behind the
            # validation E-DUP-BIZKEY): never land a second ACTIVE
            # contract on a lot that already has one.
            clash = db.execute(
                """SELECT id FROM parking_contracts
                   WHERE tenant_id=? AND parking_lot_id=?
                     AND status='ACTIVE'""",
                (TENANT_ID, lot[1])).fetchone()
            if clash is not None:
                raise _PostingFailure(
                    "E-DUP-BIZKEY", row["id"],
                    "同一区画に有効な駐車場契約が既に存在します")
            new_id = insert(db, actor, "parking_contracts", {
                "contract_code": payload.get("contract_code"),
                "parking_lot_id": lot[1],
                "tenant_party_id": tenant[1],
                "start_date": payload.get("start_date"),
                "end_date": payload.get("end_date"),
                "monthly_rent": payload.get("monthly_rent"),
                "status": payload.get("status") or "ACTIVE",
                "notes": payload.get("notes"),
            })
            return "PARKING_CONTRACT", new_id
        raise _PostingFailure(
            "E-POST-TARGET", row["id"],
            f"object_category {category} の实体生成は未対応です")


    # ---- whole-job validation (spec sections 4 / 5.1 / 8.1) ------------
    def job_mapping(db, job, sheet_kind):
        """The column mapping bound to the job: the bound mapping
        profile version when bound, else the template standard
        columns for the sheet kind."""
        if job["mapping_profile_id"]:
            profile = db.execute(
                """SELECT * FROM mapping_profiles
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, job["mapping_profile_id"])).fetchone()
            if profile is not None:
                mapping = _loads(profile["mapping"]) or {}
                return {str(k): str(v) for k, v in mapping.items()}
        return dict(STANDARD_COLUMNS.get(sheet_kind, {}))

    def validate_job_rows(db, actor, job, template):
        """Recompute normalisation from raw_payload and run the full
        section 4 / 5.1 validation for every staging row of the job.
        Rewrites the rows' row-linked import_errors. Returns a
        summary dict. Runs inside the caller's transaction."""
        dictionary = _loads(template["dictionary"]) if template else None
        rows = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? ORDER BY id""",
            (TENANT_ID, job["id"])).fetchall()
        db.execute(
            """DELETE FROM import_errors
               WHERE tenant_id=? AND job_id=? AND staging_row_id IS NOT NULL""",
            (TENANT_ID, job["id"]))
        outcomes = {}
        for row in rows:
            category = row["object_category"]
            raw = _loads(row["raw_payload"]) or {}
            mapping = job_mapping(db, job, row["sheet_kind"])
            raw_by_field = {}
            for source_col, value in raw.items():
                target = mapping.get(source_col, source_col)
                if target == "__key__" or target in STATE_COLUMNS \
                        or source_col in STATE_COLUMNS:
                    continue
                if target in FIELD_SPECS.get(category, {}):
                    raw_by_field[target] = value
            normalized, errors, warnings = normalize_row(
                category, raw_by_field, dictionary)
            errors = list(errors) + field_validate(category, normalized)
            if category == "SHARE":
                num = normalized.get("share_numerator")
                den = normalized.get("share_denominator")
                if num and den:
                    divisor = math.gcd(num, den)
                    normalized["share_numerator"] = num // divisor
                    normalized["share_denominator"] = den // divisor
            if category == "BUILDING":
                branch_code = normalized.get("branch_code")
                if branch_code is None:
                    normalized["branch_code"] = "MAIN"
                    warnings.append(("W-BRANCH-DEFAULT", "branch_code",
                                     "営業所コード缺省のため MAIN を"
                                     "適用しました"))
                else:
                    branch = db.execute(
                        """SELECT id FROM branches
                           WHERE tenant_id=? AND branch_code=?""",
                        (TENANT_ID, branch_code)).fetchone()
                    if branch is None:
                        errors.append(("E-VALUE", "branch_code",
                                       "営業所コードが存在しません"))
            if category == "UNIT":
                if any(raw.get(col) not in (None, "")
                       for col in STATE_COLUMNS if col in raw):
                    warnings.append(("W-STATUS-REF", "management_status",
                                     "来源の状態列は参考情報として保存のみ"
                                     "（落位には使用しません）"))
            outcomes[row["id"]] = {
                "row": row, "category": category,
                "normalized": normalized, "errors": errors,
                "warnings": warnings, "held": False,
            }

        # F-B2-2 (spec 4.2, B5 catalogue completion): the two missing
        # field warnings. Both are ordinary WARNINGs (candidate_flag
        # stays 1); neither code belongs to any held set. The
        # representative warning fires only when the party is a
        # corporation AND a contract party (referenced as a party of
        # a management contract / lease / lease-party row in this
        # job).
        contract_party_keys = set()
        for _o in outcomes.values():
            _n = _o["normalized"]
            if _o["category"] == "MGMT_CONTRACT":
                contract_party_keys.update(
                    _n.get(k) for k in
                    ("owner_key", "principal_key", "payee_key"))
            elif _o["category"] == "LEASE":
                contract_party_keys.update(
                    _n.get(k) for k in ("tenant_key", "guarantor_key"))
            elif _o["category"] == "PARKING_CONTRACT":
                contract_party_keys.add(_n.get("tenant_key"))
            elif _o["category"] == "LEASE_PARTY":
                contract_party_keys.add(_n.get("party_key"))
        contract_party_keys.discard(None)
        for _o in outcomes.values():
            if _o["category"] != "PARTY" or _o["errors"]:
                continue
            _n = _o["normalized"]
            if not _n.get("name_kana"):
                _o["warnings"].append(
                    ("W-KANA-MISSING", "name_kana",
                     "フリガナが未記載です（缺失 WARNING）"))
            if _n.get("party_type") == "CORPORATION" \
                    and not _n.get("representative_name") \
                    and _o["row"]["source_record_key"] \
                    in contract_party_keys:
                _o["warnings"].append(
                    ("W-REPRESENTATIVE-MISSING", "representative_name",
                     "法人かつ契约当事者の代表者名が未記載です"
                     "（缺失 WARNING）"))

        def resolved_target(outcome):
            row = outcome["row"]
            root = find_root(db, job_identity_key(job, row))
            if root is not None:
                return (root["target_entity_type"],
                        int(root["target_entity_id"]))
            native = parse_native_key(row["source_record_key"])
            if native is not None:
                return resolve_entity_by_code(db, native[0], native[1])
            return None

        # Business-key duplicates + heuristic duplicates.
        seen_codes = {}
        for outcome in outcomes.values():
            category = outcome["category"]
            normalized = outcome["normalized"]
            row = outcome["row"]
            if outcome["errors"]:
                continue
            code_field = {"BUILDING": "building_code",
                          "PARTY": "party_code"}.get(category)
            if code_field:
                code = normalized.get(code_field)
                if code is None:
                    continue
                seen_key = (category, code)
                if seen_key in seen_codes \
                        and seen_codes[seen_key] != row["source_record_key"]:
                    outcome["errors"].append(
                        ("E-DUP-BIZKEY", code_field,
                         "同一 job 内で業務キーが重複しています"))
                    continue
                seen_codes.setdefault(seen_key, row["source_record_key"])
                if resolved_target(outcome) is not None:
                    continue
                table = "buildings" if category == "BUILDING" else "parties"
                existing = db.execute(
                    f"""SELECT * FROM {table}
                        WHERE tenant_id=? AND {code_field}=?""",
                    (TENANT_ID, code)).fetchone()
                if existing is not None:
                    outcome["errors"].append(
                        ("E-DUP-BIZKEY", code_field,
                         "業務キーが既存实体と衝突しています"))
                    continue
                if category == "BUILDING":
                    twin = db.execute(
                        """SELECT id FROM buildings
                           WHERE tenant_id=? AND building_name=?
                             AND address=?""",
                        (TENANT_ID, normalized.get("building_name"),
                         normalized.get("address"))).fetchone()
                    if twin is not None:
                        outcome["warnings"].append(
                            ("W-DUP-HEURISTIC", "building_name",
                             "物件名＋住所が既存物件と一致します"))
                else:
                    twin = None
                    for field in ("phone", "email", "address"):
                        value = normalized.get(field)
                        if value:
                            twin = db.execute(
                                f"""SELECT id FROM parties
                                    WHERE tenant_id=? AND display_name=?
                                      AND {field}=?""",
                                (TENANT_ID, normalized.get("display_name"),
                                 value)).fetchone()
                            if twin is not None:
                                break
                    if twin is not None:
                        outcome["warnings"].append(
                            ("W-DUP-HEURISTIC", "display_name",
                             "氏名／法人名＋連絡先が既存当事者と一致します"))
            if category == "UNIT":
                unit_number = normalized.get("unit_number")
                building_key = normalized.get("building_key")
                if unit_number is None or building_key is None:
                    continue
                seen_key = ("UNIT", building_key, unit_number)
                if seen_key in seen_codes \
                        and seen_codes[seen_key] != row["source_record_key"]:
                    outcome["errors"].append(
                        ("E-DUP-BIZKEY", "unit_number",
                         "同一 job 内で部屋が重複しています"))
                    continue
                seen_codes.setdefault(seen_key, row["source_record_key"])
                if resolved_target(outcome) is not None:
                    continue
                building = resolve_ref_entity(db, job, "BUILDING",
                                              building_key)
                if building is not None:
                    existing = db.execute(
                        """SELECT id FROM units
                           WHERE tenant_id=? AND building_id=?
                             AND unit_number=?""",
                        (TENANT_ID, building[1], unit_number)).fetchone()
                    if existing is not None:
                        outcome["errors"].append(
                            ("E-DUP-BIZKEY", "unit_number",
                             "部屋が既存实体と衝突しています"))

        # FIX-C: parking lot business-key duplicates (the UNIT
        # pattern): the same (building, lot_code) twice in one job,
        # or a lot_code that already landed as an entity, is a hard
        # E-DUP-BIZKEY. A row whose own root already exists is the
        # idempotent / conflict path and is judged at posting.
        for outcome in outcomes.values():
            if outcome["category"] != "PARKING_LOT" \
                    or outcome["errors"]:
                continue
            normalized = outcome["normalized"]
            row = outcome["row"]
            lot_code = normalized.get("lot_code")
            building_key = normalized.get("building_key")
            if lot_code is None or building_key is None:
                continue
            seen_key = ("PARKING_LOT", building_key, lot_code)
            if seen_key in seen_codes \
                    and seen_codes[seen_key] != row["source_record_key"]:
                outcome["errors"].append(
                    ("E-DUP-BIZKEY", "lot_code",
                     "同一 job 内で区画が重複しています"))
                continue
            seen_codes.setdefault(seen_key, row["source_record_key"])
            if resolved_target(outcome) is not None:
                continue
            existing = db.execute(
                """SELECT id FROM parking_lots
                   WHERE tenant_id=? AND lot_code=?""",
                (TENANT_ID, lot_code)).fetchone()
            if existing is not None:
                outcome["errors"].append(
                    ("E-DUP-BIZKEY", "lot_code",
                     "区画コードが既存实体と衝突しています"))

        # W-MIRROR at validation time: when this job carries the
        # unit's SHARE group, the derived representative wins over the
        # M2 owner column (spec 5.2).
        share_outcomes = [o for o in outcomes.values()
                          if o["category"] == "SHARE" and not o["errors"]]
        units_with_shares = {}
        for outcome in share_outcomes:
            units_with_shares.setdefault(
                outcome["normalized"].get("unit_key"), []).append(outcome)
        for outcome in outcomes.values():
            if outcome["category"] != "UNIT" or outcome["errors"]:
                continue
            group = None
            for token, members in units_with_shares.items():
                unit_ref = resolve_ref_entity(db, job, "UNIT", token)
                this_ref = None
                row = outcome["row"]
                if token == outcome["normalized"].get("building_key"):
                    pass
                # match by the unit's own source key appearing as the
                # SHARE rows' unit_key
                if token == row["source_record_key"]:
                    group = members
                    break
                if unit_ref is not None:
                    resolved = resolved_target(outcome)
                    if resolved is not None and resolved[1] == unit_ref[1]:
                        group = members
                        break
            if group is None:
                # SHARE rows reference units by the M2 row's source
                # key; the common case is the direct token match,
                # handled above. Nothing more to derive here.
                continue
            pool_from = max(o["normalized"]["valid_from"] for o in group
                            if o["normalized"].get("valid_from"))
            totals = {}
            for member in group:
                if member["normalized"].get("valid_from") != pool_from:
                    continue
                party = member["normalized"].get("party_key")
                totals[party] = totals.get(party, Fraction(0)) + Fraction(
                    member["normalized"]["share_numerator"],
                    member["normalized"]["share_denominator"])
            derived = max(totals, key=lambda p: totals[p])
            if derived != outcome["normalized"].get("owner_key"):
                outcome["warnings"].append(
                    ("W-MIRROR", "owner_key",
                     "所有者列が持分派生の镜像と一致しません"
                     "（派生が優先します）"))

        # SHARE merged-set validation (spec 5.1).
        share_groups = {}
        for outcome in share_outcomes:
            share_groups.setdefault(
                outcome["normalized"].get("unit_key"), []).append(outcome)
        for unit_token, members in share_groups.items():
            unit_ref = resolve_ref_entity(db, job, "UNIT", unit_token)
            existing_entries = []
            if unit_ref is not None:
                for share in db.execute(
                        """SELECT s.*, p.party_code AS party_code
                           FROM ownership_shares s
                           JOIN parties p ON p.tenant_id=s.tenant_id
                             AND p.id=s.party_id
                           WHERE s.tenant_id=? AND s.unit_id=?""",
                        (TENANT_ID, unit_ref[1])).fetchall():
                    existing_entries.append({
                        "party": f"code:{share['party_code']}",
                        "num": share["share_numerator"],
                        "den": share["share_denominator"],
                        "from": share["valid_from"],
                        "to": share["valid_to"],
                        "ref": ("db", share["id"]),
                    })
            entries = list(existing_entries)
            for member in members:
                normalized = member["normalized"]
                party_ref = resolve_ref_entity(
                    db, job, "PARTY", normalized.get("party_key"))
                # The party code comes from this run's in-memory
                # outcomes: the PARTY rows' stored normalized_payload
                # is only rewritten in the apply phase below.
                party_code = None
                for other in outcomes.values():
                    if other["category"] == "PARTY" and \
                            other["row"]["source_record_key"] == \
                            normalized.get("party_key"):
                        party_code = other["normalized"].get("party_code")
                        break
                if party_code:
                    token = f"code:{party_code}"
                elif party_ref is not None:
                    code_row = db.execute(
                        "SELECT party_code FROM parties "
                        "WHERE tenant_id=? AND id=?",
                        (TENANT_ID, party_ref[1])).fetchone()
                    token = f"code:{code_row['party_code']}"
                else:
                    token = f"key:{normalized.get('party_key')}"
                entries.append({
                    "party": token,
                    "num": normalized["share_numerator"],
                    "den": normalized["share_denominator"],
                    "from": date.fromisoformat(normalized["valid_from"]),
                    "to": (date.fromisoformat(normalized["valid_to"])
                           if normalized.get("valid_to") else None),
                    "ref": ("row", member["row"]["id"]),
                })
            overlaps, segments = _share_segments(entries)
            member_ids = {m["row"]["id"] for m in members}
            for ref_a, ref_b in overlaps:
                for ref in (ref_a, ref_b):
                    if ref[0] == "row" and ref[1] in member_ids:
                        outcomes[ref[1]]["errors"].append(
                            ("E-VALUE", "valid_from",
                             "同一 unit＋当事者の持分期間が重叠しています"))
            for seg_start, seg_end, holders, refs in segments:
                total = sum(holders.values())
                if total == 1:
                    continue
                row_refs = [r for r in refs
                            if r[0] == "row" and r[1] in member_ids]
                if not row_refs:
                    continue
                detail = {"segment_from": seg_start.isoformat(),
                          "segment_to": seg_end.isoformat()
                          if seg_end else None,
                          "sum": str(total)}
                if total > 1 or existing_entries:
                    for ref in row_refs:
                        outcomes[ref[1]]["errors"].append(
                            ("E-VALUE", "share_numerator",
                             "持分の片段和が 1 ではありません"))
                else:
                    for ref in row_refs:
                        outcomes[ref[1]]["held"] = True
                        outcomes[ref[1]]["warnings"].append(
                            ("W-SHARE-INCOMPLETE", "share_numerator",
                             "完全構成が揃うまで和校验を保留します"
                             "（HELD）"))

        # ---- B3 validation phase (spec section 6) ------------------
        def _hold(outcome, code, field, message):
            outcome["held"] = True
            outcome["warnings"].append((code, field, message))

        def _obligation_validate(outcome):
            n = outcome["normalized"]
            otype = n.get("obligation_type")
            if otype is None:
                return
            if otype not in OBLIGATION_TYPES:
                outcome["errors"].append(
                    ("E-VALUE", "obligation_type",
                     "義務種別が登録値域にありません"))
            ostatus = n.get("obligation_status")
            if ostatus is not None and ostatus not in (
                    "DONE", "PENDING", "UNKNOWN"):
                outcome["errors"].append(
                    ("E-VALUE", "obligation_status",
                     "義務状態は DONE／PENDING／UNKNOWN です"))
            if n.get("obligation_assignee_key") is not None \
                    and resolve_user_id(
                        db, n.get("obligation_assignee_key")) is None:
                _hold(outcome, "W-ASSIGNEE-UNRESOLVED",
                      "obligation_assignee_key",
                      "義務担当者を解決できません")

        b3_parents = {}
        for _o in outcomes.values():
            if _o["category"] in ("MGMT_CONTRACT", "LEASE"):
                b3_parents[_o["row"]["source_record_key"]] = _o
        cu_by_parent = {}
        lp_by_parent = {}
        for _o in outcomes.values():
            if _o["category"] == "CONTRACT_UNIT":
                cu_by_parent.setdefault(
                    _o["normalized"].get("contract_key"), []).append(_o)
            elif _o["category"] == "LEASE_PARTY":
                lp_by_parent.setdefault(
                    _o["normalized"].get("lease_key"), []).append(_o)

        for outcome in outcomes.values():
            category = outcome["category"]
            n = outcome["normalized"]
            row = outcome["row"]
            if category == "MGMT_CONTRACT":
                if outcome["errors"]:
                    continue
                status = n.get("status")
                if status is None:
                    _hold(outcome, "W-MIGRATION-STATE-UNKNOWN", "status",
                          "来源に状態記載が無いため HELD とします"
                          "（状態を推定しません）")
                elif status not in MGMT_MIGRATION_STATES:
                    outcome["errors"].append(
                        ("E-VALUE", "status",
                         "既成状態の白名单外です（迁移入口）"))
                if status == "ENDED" and not n.get("termination_reason"):
                    outcome["errors"].append(
                        ("E-VALUE", "termination_reason",
                         "ENDED の契约には終了理由が必須です"))
                if not n.get("migration_baseline_date") \
                        or not n.get("evidence_ref"):
                    _hold(outcome, "W-MIGRATION-EVIDENCE", "evidence_ref",
                          "来源証拠参照／迁移基準日が欠落しています")
                for key_field in ("owner_key", "principal_key",
                                  "payee_key"):
                    if resolve_ref_entity(
                            db, job, "PARTY",
                            n.get(key_field)) is None:
                        _hold(outcome, "W-REF-UNRESOLVED", key_field,
                              f"{key_field} を解決できません")
                if resolve_user_id(
                        db, n.get("assigned_user_key")) is None:
                    _hold(outcome, "W-ASSIGNEE-UNRESOLVED",
                          "assigned_user_key", "担当者を解決できません")
                plan = find_fee_plan(db, n.get("fee_plan_code"),
                                     n.get("fee_plan_version"))
                if plan is None:
                    _hold(outcome, "W-FEE-PLAN-UNRESOLVED",
                          "fee_plan_code",
                          "既存 fee_plan を解決できません"
                          "（导入で新規プランは作りません）")
                else:
                    _fee, _charge, _missing = build_contract_snapshots(
                        db, n, plan)
                    for element in _missing:
                        outcome["errors"].append(
                            ("E-VALUE", element,
                             f"条款快照の構成要素 {element} が欠落して"
                             "います（空快照は落位できません）"))
                payee = resolve_ref_entity(db, job, "PARTY",
                                           n.get("payee_key"))
                version_no = n.get("destination_version")
                dest = None
                mismatch = False
                if payee is not None and version_no is not None:
                    dest = db.execute(
                        """SELECT * FROM remittance_destinations
                           WHERE tenant_id=? AND payee_party_id=?
                             AND destination_version=?""",
                        (TENANT_ID, payee[1], version_no)).fetchone()
                    if dest is None:
                        other = db.execute(
                            """SELECT id FROM remittance_destinations
                               WHERE tenant_id=?
                                 AND destination_version=?""",
                            (TENANT_ID, version_no)).fetchone()
                        mismatch = other is not None
                if mismatch:
                    outcome["errors"].append(
                        ("E-VALUE", "destination_version",
                         "送金目的地の権利主体が payee と一致しません"))
                elif dest is None:
                    _hold(outcome, "W-DESTINATION-UNREGISTERED",
                          "destination_version",
                          "送金目的地が未登记です（契约行 HELD）")
                elif dest["status"] != "ACTIVE":
                    _hold(outcome, "W-DESTINATION-UNCONFIRMED",
                          "destination_version",
                          "送金目的地が確定済（ACTIVE）ではありません")
                if n.get("branch_code") is not None:
                    branch = db.execute(
                        """SELECT id FROM branches
                           WHERE tenant_id=? AND branch_code=?""",
                        (TENANT_ID, n["branch_code"])).fetchone()
                    if branch is None:
                        outcome["errors"].append(
                            ("E-VALUE", "branch_code",
                             "営業所コードが存在しません"))
                if resolved_target(outcome) is None:
                    existing = db.execute(
                        """SELECT id FROM management_contracts
                           WHERE tenant_id=? AND contract_code=?""",
                        (TENANT_ID, n.get("contract_code"))).fetchone()
                    if existing is not None:
                        outcome["errors"].append(
                            ("E-DUP-BIZKEY", "contract_code",
                             "契約コードが既存契约と衝突しています"
                             "（既有契约の owner／principal 改写は"
                             "导入では行いません）"))
                _obligation_validate(outcome)
                # Share gate at validation time (O-B2-1 (a)): every
                # coverage period of this contract is run through the
                # B2 predicate; shares themselves still register.
                for child in cu_by_parent.get(
                        row["source_record_key"], []):
                    if child["errors"]:
                        continue
                    cn = child["normalized"]
                    unit = resolve_ref_entity(
                        db, job, "UNIT", cn.get("unit_key"))
                    if unit is None:
                        continue
                    token = cn.get("unit_key")
                    incomplete = any(
                        o["category"] == "SHARE"
                        and o["normalized"].get("unit_key") == token
                        and (o["errors"] or o["held"])
                        for o in outcomes.values())
                    if incomplete:
                        _hold(outcome, "W-SHARE-INCOMPLETE",
                              "contract_units",
                              "対象 unit の SHARE グループが未完成の"
                              "ため契约は HELD です")
                        continue
                    end = cn.get("valid_to") or n.get("end_date")
                    violations = share_gate_violations(
                        db, TENANT_ID, unit[1],
                        date.fromisoformat(cn["valid_from"]),
                        date.fromisoformat(end) if end else None)
                    for violation in violations:
                        outcome["errors"].append(
                            ("E-SHARE-GATE", "contract_units",
                             "E-SHARE-GATE: "
                             f"unit={token} "
                             f"権利主体={violation['party_ids']} "
                             f"共有区間={violation['from']}"
                             f"..{violation['to']}"))
            elif category == "LEASE":
                if outcome["errors"]:
                    continue
                status = n.get("status")
                if status is None:
                    _hold(outcome, "W-MIGRATION-STATE-UNKNOWN", "status",
                          "来源に状態記載が無いため HELD とします"
                          "（状態を推定しません）")
                elif status not in LEASE_MIGRATION_STATES:
                    outcome["errors"].append(
                        ("E-VALUE", "status",
                         "既成状態の白名单外です（迁移入口）"))
                if n.get("contract_type") == "FIXED_TERM" \
                        and not n.get("scheduled_end_date"):
                    outcome["errors"].append(
                        ("E-VALUE", "scheduled_end_date",
                         "定期借家は予定終了日が必須です"))
                if status in ("OCCUPIED", "TERMINATION_PENDING",
                              "ENDED") \
                        and not n.get("actual_move_in_date"):
                    outcome["errors"].append(
                        ("E-VALUE", "actual_move_in_date",
                         "OCCUPIED 以上は入居日が必須です"))
                if status in ("TERMINATION_PENDING", "ENDED") \
                        and not n.get("termination_notice_date"):
                    outcome["errors"].append(
                        ("E-VALUE", "termination_notice_date",
                         "TERMINATION_PENDING 以上は解約予告日が"
                         "必須です"))
                if status == "ENDED" and not n.get("termination_reason"):
                    outcome["errors"].append(
                        ("E-VALUE", "termination_reason",
                         "ENDED の lease には終了理由が必須です"))
                if not n.get("migration_baseline_date") \
                        or not n.get("evidence_ref"):
                    _hold(outcome, "W-MIGRATION-EVIDENCE", "evidence_ref",
                          "来源証拠参照／迁移基準日が欠落しています")
                if resolve_ref_entity(
                        db, job, "UNIT", n.get("unit_key")) is None:
                    _hold(outcome, "W-REF-UNRESOLVED", "unit_key",
                          "部屋を解決できません")
                if resolve_ref_entity(
                        db, job, "PARTY", n.get("tenant_key")) is None:
                    _hold(outcome, "W-REF-UNRESOLVED", "tenant_key",
                          "借主を解決できません")
                if n.get("guarantor_key") and resolve_ref_entity(
                        db, job, "PARTY",
                        n.get("guarantor_key")) is None:
                    _hold(outcome, "W-REF-UNRESOLVED", "guarantor_key",
                          "保証人を解決できません")
                if resolved_target(outcome) is None:
                    existing = db.execute(
                        """SELECT id FROM leases
                           WHERE tenant_id=? AND lease_code=?""",
                        (TENANT_ID, n.get("lease_code"))).fetchone()
                    if existing is not None:
                        outcome["errors"].append(
                            ("E-DUP-BIZKEY", "lease_code",
                             "契約コードが既存 lease と衝突しています"))
                # M-035: rent 0 needs a registered qualification; a
                # note in the remarks column never qualifies.
                if n.get("rent_amount") == 0:
                    reason = n.get("reason_code")
                    qualified = (
                        n.get("contract_type") in ("使用貸借",
                                                   "USAGE_LOAN")
                        or reason in RENT_ZERO_REASON_CODES)
                    if reason == "EVIDENCED_OTHER" \
                            and not n.get("evidence_ref"):
                        qualified = False
                    if not qualified:
                        outcome["errors"].append(
                            ("E-VALUE", "rent_amount",
                             "賃料 0 の資格（使用貸借／社宅・会社負担／"
                             "証拠付き事由）がありません"))
                _obligation_validate(outcome)
                # M-034 mirror derivation over the lease_parties
                # children carried by this job.
                children = [c for c in lp_by_parent.get(
                    row["source_record_key"], []) if not c["errors"]]
                all_children = lp_by_parent.get(
                    row["source_record_key"], [])
                if all_children or resolved_target(outcome) is None:
                    ref_date = n.get("start_date")

                    def _covers(child):
                        cn = child["normalized"]
                        return cn.get("valid_from") \
                            and cn["valid_from"] <= ref_date \
                            and (not cn.get("valid_to")
                                 or cn["valid_to"] > ref_date)

                    primaries = [c for c in children
                                 if c["normalized"].get("party_role")
                                 == "LESSEE"
                                 and c["normalized"].get("is_primary")
                                 and _covers(c)]
                    if len(primaries) != 1:
                        outcome["errors"].append(
                            ("E-LEASE-PARTY", "lease_parties",
                             "現在有効な主借主行が缺失／複数です"))
                    else:
                        derived_tenant = primaries[0]["normalized"].get(
                            "party_key")
                        if derived_tenant != n.get("tenant_key"):
                            _hold(outcome, "W-MIRROR-MISMATCH",
                                  "tenant_key",
                                  "来源镜像列（借主）が lease_parties "
                                  "派生と異なります（派生を正とし、"
                                  "来源値は証拠として保持、行は HELD）")
                        guarantors = sorted(
                            (c for c in children
                             if c["normalized"].get("party_role")
                             == "GUARANTOR" and _covers(c)),
                            key=lambda c: (
                                c["normalized"]["valid_from"],
                                c["row"]["id"]))
                        derived_guarantor = (
                            guarantors[0]["normalized"].get("party_key")
                            if guarantors else None)
                        if derived_guarantor != n.get("guarantor_key"):
                            _hold(outcome, "W-MIRROR-MISMATCH",
                                  "guarantor_key",
                                  "来源镜像列（保証人）が lease_parties "
                                  "派生と異なります（派生を正とし、"
                                  "来源値は証拠として保持、行は HELD）")
            elif category == "CONTRACT_UNIT":
                if outcome["errors"]:
                    continue
                if b3_parents.get(n.get("contract_key")) is None \
                        and resolve_ref_entity(
                            db, job, "MGMT_CONTRACT",
                            n.get("contract_key")) is None:
                    outcome["errors"].append(
                        ("E-VALUE", "contract_key",
                         "親契约を解決できません"))
                if resolve_ref_entity(
                        db, job, "UNIT", n.get("unit_key")) is None:
                    _hold(outcome, "W-REF-UNRESOLVED", "unit_key",
                          "部屋を解決できません")
            elif category == "LEASE_PARTY":
                if outcome["errors"]:
                    continue
                if b3_parents.get(n.get("lease_key")) is None \
                        and resolve_ref_entity(
                            db, job, "LEASE",
                            n.get("lease_key")) is None:
                    outcome["errors"].append(
                        ("E-VALUE", "lease_key",
                         "親 lease を解決できません"))
                if resolve_ref_entity(
                        db, job, "PARTY",
                        n.get("party_key")) is None:
                    _hold(outcome, "W-REF-UNRESOLVED", "party_key",
                          "当事者を解決できません")
            elif category == "PARKING_LOT":
                if outcome["errors"]:
                    continue
                if resolve_ref_entity(
                        db, job, "BUILDING",
                        n.get("building_key")) is None:
                    _hold(outcome, "W-REF-UNRESOLVED", "building_key",
                          "物件を解決できません")
            elif category == "PARKING_CONTRACT":
                if outcome["errors"]:
                    continue
                if resolve_ref_entity(
                        db, job, "PARKING_LOT",
                        n.get("lot_key")) is None:
                    _hold(outcome, "W-REF-UNRESOLVED", "lot_key",
                          "区画を解決できません")
                if resolve_ref_entity(
                        db, job, "PARTY",
                        n.get("tenant_key")) is None:
                    _hold(outcome, "W-REF-UNRESOLVED", "tenant_key",
                          "契約者を解決できません")
                if resolved_target(outcome) is None:
                    existing = db.execute(
                        """SELECT id FROM parking_contracts
                           WHERE tenant_id=? AND contract_code=?""",
                        (TENANT_ID,
                         n.get("contract_code"))).fetchone()
                    if existing is not None:
                        outcome["errors"].append(
                            ("E-DUP-BIZKEY", "contract_code",
                             "契約コードが既存の駐車場契約と"
                             "衝突しています"))
                    # One ACTIVE contract per lot (the fixture form
                    # of spec 3.2: 31 contracted lots, one contract
                    # each): a second ACTIVE contract on the same
                    # lot -- in this job or already landed -- is a
                    # hard duplicate, judged on lot_key.
                    lot_ref = resolve_ref_entity(
                        db, job, "PARKING_LOT", n.get("lot_key"))
                    if lot_ref is not None and not outcome["errors"]:
                        clash = db.execute(
                            """SELECT id FROM parking_contracts
                               WHERE tenant_id=? AND parking_lot_id=?
                                 AND status='ACTIVE'""",
                            (TENANT_ID, lot_ref[1])).fetchone()
                        if clash is not None:
                            outcome["errors"].append(
                                ("E-DUP-BIZKEY", "lot_key",
                                 "同一区画に有効な駐車場契約が"
                                 "既に存在します"))
                    for other in outcomes.values():
                        if other is outcome or other["errors"]:
                            continue
                        if other["category"] != "PARKING_CONTRACT":
                            continue
                        if other["row"]["id"] >= row["id"]:
                            continue
                        if other["normalized"].get("lot_key") \
                                == n.get("lot_key"):
                            outcome["errors"].append(
                                ("E-DUP-BIZKEY", "lot_key",
                                 "同一 job 内で同一区画への契約が"
                                 "重複しています"))
                            break

        # ---- B4 validation phase (spec section 7) ------------------
        opening_outcomes = [o for o in outcomes.values()
                            if o["category"] in OPENING_CATEGORIES]
        if opening_outcomes:
            declaration = _loads(job["completeness_declaration"]) \
                if "completeness_declaration" in job.keys() else None
            unknown_contracts = set()
            if isinstance(declaration, dict):
                for entry in declaration.get("contracts") or []:
                    if isinstance(entry, dict) and \
                            entry.get("status") == "UNKNOWN":
                        unknown_contracts.add(entry.get("contract_key"))

            def _b4_hold(outcome, code, field, message):
                outcome["held"] = True
                outcome["warnings"].append((code, field, message))

            def _b4_account(outcome, field="account_key"):
                account = find_fund_account(
                    db, outcome["normalized"].get(field))
                if account is None:
                    _b4_hold(outcome, "W-OPENING-REF", field,
                             "口座を解決できません")
                return account

            def _b4_contract_key(outcome):
                return outcome["normalized"].get("contract_key")

            def _b4_destination(outcome):
                n = outcome["normalized"]
                payee = resolve_ref_entity(db, job, "PARTY",
                                           n.get("payee_key"))
                if payee is None:
                    _b4_hold(outcome, "W-OPENING-REF", "payee_key",
                             "payee を解決できません")
                    return None
                dest = find_destination(db, payee[1],
                                        n.get("destination_version"))
                if dest is None:
                    other = db.execute(
                        """SELECT id FROM remittance_destinations
                           WHERE tenant_id=? AND destination_version=?""",
                        (TENANT_ID, n.get("destination_version"))
                    ).fetchone()
                    if other is not None:
                        outcome["errors"].append(
                            ("E-VALUE", "destination_version",
                             "送金目的地の権利主体が payee と一致しません"))
                    else:
                        _b4_hold(outcome, "W-DESTINATION-UNREGISTERED",
                                 "destination_version",
                                 "送金目的地が未登记です")
                    return None
                if dest["status"] != "ACTIVE":
                    _b4_hold(outcome, "W-DESTINATION-UNCONFIRMED",
                             "destination_version",
                             "送金目的地が确认済（ACTIVE）ではありません")
                return dest

            # F1 roots present in this job, per account code.
            f1_by_account = {}
            for outcome in opening_outcomes:
                if outcome["category"] == "OPENING_BALANCE" \
                        and not outcome["errors"]:
                    f1_by_account.setdefault(
                        outcome["normalized"].get("account_key"),
                        outcome)

            def _b4_require_f1(outcome):
                account_code = outcome["normalized"].get("account_key")
                if account_code is not None and \
                        account_code not in f1_by_account:
                    _b4_hold(outcome, "W-OPENING-REF", "account_key",
                             "同一 job 内に対象口座の F1 根がありません"
                             "（帰属片段の落点がありません）")

            for outcome in opening_outcomes:
                category = outcome["category"]
                n = outcome["normalized"]
                if outcome["errors"]:
                    continue
                if category == "OPENING_BALANCE":
                    _b4_account(outcome)
                    if not n.get("evidence_file_id"):
                        _b4_hold(outcome, "W-EVIDENCE-MISSING",
                                 "evidence_file_id",
                                 "銀行証拠（evidence_file_id）が必須です")
                elif category == "UNALLOCATED_PAYMENT":
                    _b4_account(outcome)
                    _b4_require_f1(outcome)
                    if n.get("contract_key") is not None and \
                            resolve_ref_entity(
                                db, job, "MGMT_CONTRACT",
                                n.get("contract_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "contract_key",
                                 "帰属契约を解決できません")
                elif category == "OPENING_RECEIVABLE":
                    lease = resolve_ref_entity(db, job, "LEASE",
                                               n.get("lease_key"))
                    if lease is None:
                        _b4_hold(outcome, "W-OPENING-REF", "lease_key",
                                 "賃貸契约を解決できません")
                    charge_type = db.execute(
                        """SELECT id FROM charge_types
                           WHERE tenant_id=? AND charge_code=?""",
                        (TENANT_ID, n.get("charge_code"))).fetchone()
                    if charge_type is None:
                        _b4_hold(outcome, "W-OPENING-REF", "charge_code",
                                 "費目を解決できません")
                elif category == "DEPOSIT_HELD":
                    lease = resolve_ref_entity(db, job, "LEASE",
                                               n.get("lease_key"))
                    if lease is None:
                        _b4_hold(outcome, "W-OPENING-REF", "lease_key",
                                 "賃貸契约を解決できません")
                    else:
                        contract = coverage_contract(db, lease[1])
                        if contract is None:
                            _b4_hold(outcome, "W-OPENING-REF", "lease_key",
                                     "被覆管理契约を解決できません")
                        else:
                            mapped = CUSTODIAN_MAP.get(
                                n.get("custodian_type"))
                            if mapped is not None and \
                                    contract["deposit_custodian"] \
                                    != mapped:
                                _b4_hold(
                                    outcome, "W-CUSTODIAN-MISMATCH",
                                    "custodian_type",
                                    "保管主体が契约側 deposit_custodian "
                                    "と一致しません")
                            if mapped == "COMPANY":
                                _b4_account(outcome)
                                _b4_require_f1(outcome)
                elif category == "ADVANCE_TAKEN_OVER":
                    if resolve_ref_entity(db, job, "PARTY",
                                          n.get("vendor_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "vendor_key",
                                 "業者を解決できません")
                    if resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                          n.get("contract_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "contract_key",
                                 "管理契约を解決できません")
                elif category == "MGMT_FEE_CARRYOVER":
                    if resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                          n.get("contract_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "contract_key",
                                 "管理契约を解決できません")
                    mapped_fee = FEE_ITEM_MAP.get(n.get("fee_item"))
                    if mapped_fee is None:
                        _b4_hold(outcome, "W-OPENING-REF", "fee_item",
                                 "費目コードへの映射を解決できません")
                    else:
                        n["fee_item"] = mapped_fee
                elif category == "REPAIR_PAYABLE_UNRESERVED":
                    if resolve_ref_entity(db, job, "PARTY",
                                          n.get("vendor_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "vendor_key",
                                 "業者を解決できません")
                    if resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                          n.get("contract_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "contract_key",
                                 "管理契约を解決できません")
                elif category == "REPAIR_PAYABLE_RESERVED":
                    if resolve_ref_entity(db, job, "PARTY",
                                          n.get("vendor_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "vendor_key",
                                 "業者を解決できません")
                    if resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                          n.get("contract_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "contract_key",
                                 "管理契约を解決できません")
                    total = (n.get("paid_amount") or 0) \
                        + (n.get("in_process_amount") or 0) \
                        + (n.get("unpaid_amount") or 0)
                    if n.get("deduction_amount") is not None and \
                            total != n["deduction_amount"]:
                        outcome["errors"].append(
                            ("E-VALUE", "deduction_amount",
                             "四量等式（控除確定額＝既払＋手続中＋"
                             "未払残額）が一致しません"))
                    if not n.get("account_key") or not n.get("basis_key"):
                        _b4_hold(outcome, "W-OPENING-REF", "basis_key",
                                 "対象口座キー／帰属根拠キーが必須です"
                                 "（推定しません）")
                    else:
                        _b4_account(outcome)
                        _b4_require_f1(outcome)
                elif category == "SETTLED_UNREMITTED":
                    if resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                          n.get("contract_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "contract_key",
                                 "管理契约を解決できません")
                    _b4_account(outcome)
                    _b4_require_f1(outcome)
                    _b4_destination(outcome)
                elif category == "REMITTANCE_UNKNOWN":
                    if resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                          n.get("contract_key")) is None:
                        _b4_hold(outcome, "W-OPENING-REF", "contract_key",
                                 "管理契约を解決できません")
                    if not n.get("account_key"):
                        _b4_hold(outcome, "W-OPENING-REF", "account_key",
                                 "保管口座キーが必須です")
                    else:
                        _b4_account(outcome)
                        _b4_require_f1(outcome)
                    _b4_destination(outcome)
                elif category == "UNRESOLVED":
                    if resolve_user_id(db, n.get("assignee_key")) is None:
                        _b4_hold(outcome, "W-ASSIGNEE-UNRESOLVED",
                                 "assignee_key", "責任者を解決できません")
                # Section 7.6: items of a contract declared UNKNOWN
                # never become candidates.
                contract_key = _b4_contract_key(outcome)
                if category == "DEPOSIT_HELD" and not outcome["errors"]:
                    lease = resolve_ref_entity(db, job, "LEASE",
                                               n.get("lease_key"))
                    if lease is not None:
                        contract = coverage_contract(db, lease[1])
                        if contract is not None:
                            contract_key = contract["contract_code"]
                if contract_key is not None and \
                        contract_key in unknown_contracts:
                    _b4_hold(outcome, "W-DECLARATION-UNKNOWN",
                             "contract_key",
                             "完整性申告で UNKNOWN とされた契约の item "
                             "です（HELD）")

            # Section 7.4 validate-time simulation: segment identity
            # is derived from the attribution basis only; occupation
            # binds are simulated in posting order so that a basis
            # whose segment is already fully bound, and declarations
            # exceeding the F1 root amount, are HELD before posting.
            sim_segments = {}
            sim_totals = {}
            category_order = {name: idx for idx, name in enumerate(
                OPENING_CATEGORIES)}
            sim_rows = sorted(
                (o for o in opening_outcomes if not o["errors"]),
                key=lambda o: (category_order[o["category"]],
                               o["row"]["id"]))

            def _sim_segment(outcome, account_code, basis_key,
                             declared_amount):
                key = (account_code, basis_key)
                if key not in sim_segments:
                    total = sim_totals.get(account_code, 0) \
                        + declared_amount
                    f1 = f1_by_account.get(account_code)
                    if f1 is not None and total > (
                            f1["normalized"].get("proven_amount") or 0):
                        _b4_hold(outcome, "W-SEGMENT-OVERFLOW",
                                 "basis_key",
                                 "宣言帰属の合計が F1 根金額を超えます")
                        return None
                    sim_totals[account_code] = total
                    sim_segments[key] = {"amount": declared_amount,
                                         "occupied": False}
                return sim_segments[key]

            def _sim_bind(outcome, account_code, basis_key,
                          declared_amount, amount):
                segment = _sim_segment(outcome, account_code, basis_key,
                                       declared_amount)
                if segment is None:
                    return
                if segment["occupied"] or amount > segment["amount"]:
                    _b4_hold(outcome, "W-SEGMENT-OCCUPIED", "basis_key",
                             "帰属片段は既に占用されているか、占用額が"
                             "片段の可占用額を超えます")
                else:
                    segment["occupied"] = True

            for outcome in sim_rows:
                if outcome["held"] or any(
                        code in B4_HELD_CODES
                        for code, _f, _m in outcome["warnings"]):
                    continue
                category = outcome["category"]
                n = outcome["normalized"]
                account_code = n.get("account_key")
                if category == "OPENING_BALANCE":
                    if n.get("unidentified_amount"):
                        _sim_segment(outcome, account_code,
                                     "UNIDENTIFIED",
                                     int(n["unidentified_amount"]))
                elif category == "UNALLOCATED_PAYMENT":
                    basis = (f"{job['source_system']}:"
                             f"{job['source_namespace']}:"
                             f"UNALLOCATED_PAYMENT:"
                             f"{outcome['row']['source_record_key']}")
                    _sim_bind(outcome, account_code, basis,
                              int(n["amount"]), int(n["amount"]))
                elif category == "DEPOSIT_HELD":
                    if CUSTODIAN_MAP.get(n.get("custodian_type")) \
                            == "COMPANY":
                        balance = int(n["received_amount"]) \
                            - int(n["refunded_amount"]) \
                            - int(n.get("transferred_amount") or 0)
                        lease = resolve_ref_entity(db, job, "LEASE",
                                                   n.get("lease_key"))
                        lease_key = None
                        if lease is not None:
                            lease_row = db.execute(
                                """SELECT source_identity_key
                                   FROM master_source_registry
                                   WHERE tenant_id=? AND
                                     target_entity_type='LEASE' AND
                                     target_entity_id=?""",
                                (TENANT_ID, lease[1])).fetchone()
                            lease_key = (lease_row["source_identity_key"]
                                         if lease_row else
                                         n.get("lease_key"))
                        basis = (f"DEPOSIT:{lease_key}:"
                                 f"{outcome['row']['source_record_key']}")
                        if balance > 0:
                            _sim_bind(outcome, account_code, basis,
                                      balance, balance)
                elif category == "REPAIR_PAYABLE_RESERVED":
                    reserved = int(n["in_process_amount"]) \
                        + int(n["unpaid_amount"])
                    if reserved > 0:
                        _sim_bind(outcome, account_code,
                                  n["basis_key"], reserved, reserved)
                elif category == "SETTLED_UNREMITTED":
                    _sim_bind(outcome, account_code, n["basis_key"],
                              int(n["amount"]), int(n["amount"]))
                elif category == "REMITTANCE_UNKNOWN":
                    if not n.get("basis_key"):
                        continue
                    if n["debit_evidence_status"] == "DEBIT_CONFIRMED":
                        _sim_segment(outcome, account_code,
                                     n["basis_key"], int(n["amount"]))
                    else:
                        _sim_bind(outcome, account_code, n["basis_key"],
                                  int(n["amount"]), int(n["amount"]))

        # ---- B5 disposition awareness + section 8.4 propagation --
        # A recorded disposition (section 8.1) resolves exactly the
        # recorded codes it targets: ACCEPT releases held warnings,
        # an executive-approved MAP_TO_EXISTING releases the duplicate
        # errors it targets, REJECT fixes the row as non-candidate.
        # Approval of a MAP disposition is read back from the audit
        # log (the disposition_approve record), never from caller
        # supplied state.
        held_all = {"W-DUP-HEURISTIC", "W-MIRROR", "W-STATUS-REF"} \
            | B3_HELD_CODES | B4_HELD_CODES
        approved_map_ids = {
            int(r["target_id"]) for r in db.execute(
                """SELECT target_id FROM audit_logs
                   WHERE action='g106.rows.disposition_approve'
                     AND target_type='import_staging_rows'
                     AND target_id IS NOT NULL""").fetchall()
            if r["target_id"] is not None}
        for outcome in outcomes.values():
            row = outcome["row"]
            disposition = row["disposition"]
            target_codes = set(
                _loads(row["disposition_target_codes"]) or [])
            held_triggers = {code for code, _f, _m
                             in outcome["warnings"]
                             if code in held_all}
            dup_errors = {code for code, _f, _m in outcome["errors"]
                          if code in ("E-DUP-BIZKEY", "E-DUP-ROOT")}
            outcome["disposition_resolved"] = False
            outcome["map_resolved"] = False
            outcome["disposition_rejected"] = False
            if disposition == "REJECT":
                outcome["disposition_rejected"] = True
            elif disposition == "ACCEPT" and held_triggers \
                    and held_triggers <= target_codes:
                outcome["disposition_resolved"] = True
            elif disposition == "MAP_TO_EXISTING" and dup_errors \
                    and dup_errors <= target_codes \
                    and int(row["id"]) in approved_map_ids:
                outcome["disposition_resolved"] = True
                outcome["map_resolved"] = True
            effective_errors = [
                e for e in outcome["errors"]
                if not (outcome["map_resolved"]
                        and e[0] in ("E-DUP-BIZKEY", "E-DUP-ROOT"))]
            outcome["effective_errors"] = effective_errors
            outcome["base_blocked"] = bool(
                effective_errors
                or outcome["disposition_rejected"]
                or ((outcome["held"] or held_triggers)
                    and not outcome["disposition_resolved"]))

        # Section 8.4 reference propagation: a row that references a
        # HELD / REJECTED staging row of the same job (by a *_key
        # field naming the referenced row's source key) stays HELD
        # with E-REF / E-REF-REJECTED until the root cause clears.
        # Aggregate parent/child pairs are covered by the aggregate
        # propagation below and are not double-coded here.
        by_source_key = {o["row"]["source_record_key"]: o
                         for o in outcomes.values()}
        aggregate_child_categories = ("CONTRACT_UNIT", "LEASE_PARTY")
        changed = True
        rounds = 0
        while changed and rounds <= len(outcomes):
            changed = False
            rounds += 1
            for outcome in outcomes.values():
                if outcome["base_blocked"] \
                        or outcome["category"] \
                        in aggregate_child_categories:
                    continue
                for field, value in outcome["normalized"].items():
                    if not field.endswith("_key") \
                            or not isinstance(value, str):
                        continue
                    target = by_source_key.get(value)
                    if target is None or target is outcome \
                            or not target["base_blocked"]:
                        continue
                    code = ("E-REF-REJECTED"
                            if target["disposition_rejected"]
                            or target["effective_errors"]
                            else "E-REF")
                    if any(c == code for c, _f, _m
                           in outcome["warnings"]):
                        continue
                    outcome["warnings"].append(
                        (code, field,
                         "参照先行が HELD／REJECTED の間は引用行も "
                         "HELD です（根因解除後に自動再校验）"))
                    outcome["held"] = True
                    outcome["ref_held"] = True
                    outcome["base_blocked"] = True
                    changed = True
                    break

        # Aggregate propagation (spec 2.6 / M-037), both directions.
        def _blocked(outcome):
            if "base_blocked" in outcome:
                return outcome["base_blocked"]
            if outcome["errors"] or outcome["held"]:
                return True
            return any(code in B3_HELD_CODES for code, _f, _m
                       in outcome["warnings"])

        for parent_key, children in list(cu_by_parent.items()) + \
                list(lp_by_parent.items()):
            parent = b3_parents.get(parent_key)
            if parent is None:
                continue
            if parent["errors"]:
                for child in children:
                    if not child["errors"]:
                        _hold(child, "W-AGGREGATE-PARENT", "parent",
                              "親行が REJECTED のため子行は落位しません")
            elif _blocked(parent):
                for child in children:
                    if not child["errors"]:
                        _hold(child, "W-AGGREGATE-PARENT", "parent",
                              "親行が HELD のため子行は落位しません")
            if not parent["errors"] and any(
                    _blocked(child) for child in children):
                _hold(parent, "W-AGGREGATE-CHILD", "children",
                      "必須子行が HELD／REJECTED のため聚合组全体が "
                      "HELD です")

        summary = {"VALID": 0, "WARNING": 0, "HELD": 0, "REJECTED": 0}
        for outcome in outcomes.values():
            row = outcome["row"]
            errors = outcome["errors"]
            warnings = outcome["warnings"]
            held_codes = {"W-DUP-HEURISTIC", "W-MIRROR",
                          "W-STATUS-REF"} | B3_HELD_CODES | B4_HELD_CODES
            effective_errors = outcome.get("effective_errors", errors)
            if outcome.get("disposition_rejected"):
                status, candidate = "REJECTED", 0
            elif effective_errors:
                status, candidate = "REJECTED", 0
            elif (outcome["held"] or any(
                    code in held_codes for code, _f, _m in warnings)) \
                    and not (outcome.get("disposition_resolved")
                             and not outcome.get("ref_held")
                             and not any(
                                 code in ("W-AGGREGATE-CHILD",
                                          "W-AGGREGATE-PARENT")
                                 for code, _f, _m in warnings)):
                status, candidate = "HELD", 0
            elif warnings:
                status, candidate = "WARNING", 1
            else:
                status, candidate = "VALID", 1
            summary[status] += 1
            error_ids = []
            for code, field, message in errors:
                error_ids.append(record_import_error(
                    db, actor, job["id"], row["id"], code, "ERROR",
                    message, {"field": field}))
            for code, field, message in warnings:
                error_ids.append(record_import_error(
                    db, actor, job["id"], row["id"], code, "WARNING",
                    message, {"field": field}))
            normalized = outcome["normalized"]
            fresh = get(db, "import_staging_rows", row["id"])
            update(db, actor, "import_staging_rows", fresh, {
                "normalized_payload": _canonical(normalized),
                "payload_hash": _payload_hash(normalized),
                "row_status": status,
                "candidate_flag": candidate,
                "error_refs": _canonical(error_ids) if error_ids else None,
            })
        return summary


    # -- OPENING posting (spec section 7, B4) ------------------------------
    def set_opening_execution_block(db, actor, obligation_id, basis_ref):
        """Section 7.5 guard: the g105 set_execution_block semantics
        (idempotent on an ACTIVE block with the same reason,
        created_actor_type SYSTEM when set_by is None), applied from
        the OPENING posting transaction."""
        existing = db.execute(
            """SELECT * FROM execution_blocks WHERE tenant_id=?
               AND obligation_id=? AND reason=? AND status='ACTIVE'""",
            (TENANT_ID, obligation_id,
             "REMITTANCE_UNKNOWN_UNVERIFIED")).fetchone()
        if existing is not None:
            return existing
        row_id = insert(db, actor, "execution_blocks", {
            "block_id": db.execute(
                "SELECT COALESCE(MAX(block_id),0)+1 AS n FROM "
                "execution_blocks WHERE tenant_id=?",
                (TENANT_ID,)).fetchone()["n"],
            "obligation_id": obligation_id,
            "reason": "REMITTANCE_UNKNOWN_UNVERIFIED",
            "status": "ACTIVE", "basis_ref": basis_ref,
            "set_by": None,
            "set_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S.%f"),
            "released_by": None, "released_at": None,
            "release_reason": None, "successor_obligation_id": None,
            "created_actor_type": "SYSTEM"})
        return get(db, "execution_blocks", row_id)


    # ---- B6 module D (F-B5-1): terminal qualification re-read -----
    # Closing option (ii) of the B5 verdict section 6 / F-B5-1: the
    # qualification facts the approval package does NOT bind (account
    # status / is_simulated, destination status, payee
    # registration_revoked, contract rows' share-gate premises) are
    # re-read with locking reads (SELECT ... FOR UPDATE) at the very
    # end of the posting transaction -- after every landing write,
    # before COMMIT -- and re-validated. A plain SELECT would see
    # the transaction's earlier snapshot, so only a locking read
    # observes a disqualification committed by a frozen-domain write
    # path after the section 7.6 / M-026 revalidation ran; the row
    # locks are then held to COMMIT, closing the residual TOCTOU
    # window for these facts. Failure raises _PostingFailure, so the
    # whole transaction rolls back and the job takes the existing
    # POST_FAILED (re-enterable) form. The C-1 shared locks and the
    # section 7.6 revalidation behaviour are unchanged.
    def _terminal_reread_account(db, row, account_code):
        account = db.execute(
            """SELECT * FROM fund_accounts
               WHERE tenant_id=? AND account_code=? FOR UPDATE""",
            (TENANT_ID, account_code)).fetchone()
        if account is None or account["is_simulated"] \
                or account["status"] != "ACTIVE":
            raise _PostingFailure(
                "E-REVALIDATION", row["id"],
                "終端再読で失格しました（口座の启用資格："
                f"{account_code}）")
        return account

    def _terminal_reread_destination(db, job, row, payload):
        try:
            payee = resolve_ref_entity(db, job, "PARTY",
                                       payload.get("payee_key"))
        except HTTPException as error:
            if not str(error.detail).startswith("E-REVOKED-ENTITY"):
                raise
            raise _PostingFailure(
                "E-REVALIDATION", row["id"],
                "Revoked payee") from error
        dest = None
        if payee is not None:
            found = find_destination(
                db, payee[1], payload.get("destination_version"))
            if found is not None:
                dest = db.execute(
                    """SELECT * FROM remittance_destinations
                       WHERE tenant_id=? AND id=? FOR UPDATE""",
                    (TENANT_ID, found["id"])).fetchone()
        if dest is None or dest["status"] != "ACTIVE":
            raise _PostingFailure(
                "E-REVALIDATION", row["id"],
                "終端再読で失格しました（目的地版本が确认済・"
                "現行ではありません）")
        party = db.execute(
            """SELECT status, registration_revoked_at FROM parties
               WHERE tenant_id=? AND id=? FOR UPDATE""",
            (TENANT_ID, payee[1])).fetchone()
        if party is not None and \
                party["registration_revoked_at"] is not None:
            raise _PostingFailure(
                "E-REVALIDATION", row["id"], "Revoked payee")
        if party is None or party["status"] != "ACTIVE":
            raise _PostingFailure(
                "E-REVALIDATION", row["id"],
                "終端再読で失格しました（payee が ACTIVE "
                "ではありません）")
        return dest

    def _terminal_reread_contract(db, contract_row, contract):
        for party_field in ("owner_party_id", "principal_party_id"):
            party = db.execute(
                """SELECT status FROM parties
                   WHERE tenant_id=? AND id=? FOR UPDATE""",
                (TENANT_ID, contract[party_field])).fetchone()
            if party is None or party["status"] != "ACTIVE":
                raise _PostingFailure(
                    "E-PARTY-NOT-ACTIVE", contract_row["id"],
                    "終端再読で失格しました"
                    f"（{party_field} が ACTIVE ではありません）")
        units = db.execute(
            """SELECT * FROM management_contract_units
               WHERE tenant_id=? AND management_contract_id=?
               ORDER BY valid_from, id""",
            (TENANT_ID, contract["id"])).fetchall()
        for cu in units:
            db.execute(
                """SELECT id FROM ownership_shares
                   WHERE tenant_id=? AND unit_id=? FOR UPDATE""",
                (TENANT_ID, int(cu["unit_id"]))).fetchall()
            violations = share_gate_violations(
                db, TENANT_ID, int(cu["unit_id"]),
                cu["valid_from"], cu["valid_to"])
            if violations:
                violation = violations[0]
                raise _PostingFailure(
                    "E-SHARE-GATE", contract_row["id"],
                    "E-SHARE-GATE: "
                    f"unit_id={cu['unit_id']} "
                    f"権利主体={violation['party_ids']} "
                    f"共有区間={violation['from']}"
                    f"..{violation['to']}")

    def post_opening(db, actor, job, attempt, candidates):
        """The OPENING branch of execute_posting (spec 7.3-7.6):
        section 7.6 revalidation, one migration_batches row, the
        permanent migration_batch_items roots, per-category landing,
        the section 7.4 segment / allocation layer and the section
        7.5 guard -- all inside the caller's single transaction
        (INV-D). Returns the posting result dict."""
        job_id = job["id"]
        category_order = {name: idx for idx, name in enumerate(
            OPENING_CATEGORIES)}
        rows = sorted(candidates, key=lambda r: (
            category_order.get(r["object_category"], 99), r["id"]))
        payloads = {r["id"]: _loads(r["normalized_payload"]) or {}
                    for r in rows}

        def _source_amount(row, payload):
            category = row["object_category"]
            if category == "OPENING_BALANCE":
                return int(payload.get("proven_amount") or 0)
            if category == "DEPOSIT_HELD":
                return (int(payload.get("received_amount") or 0)
                        - int(payload.get("refunded_amount") or 0)
                        - int(payload.get("transferred_amount") or 0))
            if category == "ADVANCE_TAKEN_OVER":
                return (int(payload.get("historical_paid_amount") or 0)
                        + int(payload.get(
                            "opening_receivable_amount") or 0))
            if category == "REPAIR_PAYABLE_RESERVED":
                return int(payload.get("deduction_amount") or 0)
            if category == "UNRESOLVED":
                return 0
            return int(payload.get("amount") or 0)

        # ---- FIX-B (F-X2-3) pre-landing atomicity gate -------------
        # An OPENING job that claims completeness -- its plan declares
        # REQUIRED scopes for OPENING categories, or the job carries
        # declared_totals -- must land all-or-nothing (INV-D). Before
        # any landing write, inside this same transaction:
        #   (a) every staging row of the job must be a candidate: a
        #       HELD / REJECTED row anywhere in the job stops the
        #       posting, so a VALID row can never land ahead of a
        #       held family (the X2 partial-landing shape);
        #   (b) no row may carry an identity outside the plan's
        #       REQUIRED OPENING identity scopes (scope completeness
        #       itself is plan-level, judged across the plan's jobs);
        #   (c) the declared totals (count / amount, in total and per
        #       category, in the shapes job creation accepts) must
        #       reconcile against ALL staging rows -- a VALID-flagged
        #       row whose amount diverges from the declared canonical
        #       totals stops the posting itself.
        # Jobs that claim neither (partial-scope test jobs, the B1
        # zero-candidate pass-through) keep the legacy subset
        # behaviour. Failure raises _PostingFailure: the whole
        # transaction rolls back and the job takes the re-enterable
        # POST_FAILED form.
        all_rows = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? ORDER BY id""",
            (TENANT_ID, job_id)).fetchall()
        plan = None
        if job["plan_id"]:
            plan = db.execute(
                """SELECT * FROM onboarding_plans
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, job["plan_id"])).fetchone()
        scopes = (_loads(plan["required_scopes"]) or {}) if plan else {}
        required_opening = {
            category: entry for category, entry in scopes.items()
            if isinstance(entry, dict)
            and entry.get("status") == "REQUIRED"
            and category in OPENING_CATEGORIES}
        declared_totals = _loads(job["declared_totals"]) or {}
        if all_rows and (required_opening or declared_totals):
            candidate_ids = {r["id"] for r in rows}
            noncandidate = [r for r in all_rows
                            if int(r["candidate_flag"]) != 1
                            or r["id"] not in candidate_ids]
            if noncandidate:
                first = noncandidate[0]
                raise _PostingFailure(
                    "E-OPENING-NONCANDIDATE", first["id"],
                    "E-OPENING-NONCANDIDATE: 完全性を宣言した OPENING "
                    "job に未候補行（HELD／REJECTED）が残っています"
                    f"（{first['object_category']} "
                    f"{first['source_record_key']}）-- 落位は全か無かです")
            # Identity completeness is NOT gated per job: it is a
            # plan-level judgement (plan_completeness aggregates all
            # jobs of a plan), a plan may be completed by several jobs,
            # and declared identity_keys are not guaranteed to be
            # literal source_record_keys. The posting gate enforces
            # only (a) no non-candidate rows and (b) the declared-
            # totals reconciliation below.
            if declared_totals:
                all_payloads = {
                    r["id"]: _loads(r["normalized_payload"]) or {}
                    for r in all_rows}
                if declared_totals.get("count") is not None \
                        and int(declared_totals["count"]) != len(all_rows):
                    raise _PostingFailure(
                        "E-CTRL-TOTAL", None,
                        "E-CTRL-TOTAL: 宣言件数 "
                        f"{declared_totals['count']} が staging 全行 "
                        f"{len(all_rows)} 件と一致しません")
                for category, n in \
                        (declared_totals.get("counts") or {}).items():
                    actual = sum(1 for r in all_rows
                                 if r["object_category"] == category)
                    if int(n) != actual:
                        raise _PostingFailure(
                            "E-CTRL-TOTAL", None,
                            "E-CTRL-TOTAL: 宣言件数 "
                            f"（{category}={n}）が staging "
                            f"{actual} 件と一致しません")
                total_amount = sum(
                    _source_amount(r, all_payloads[r["id"]])
                    for r in all_rows)
                if declared_totals.get("amount") is not None \
                        and int(declared_totals["amount"]) != total_amount:
                    raise _PostingFailure(
                        "E-CTRL-TOTAL", None,
                        "E-CTRL-TOTAL: 宣言合計 "
                        f"{declared_totals['amount']} が staging 全行の "
                        f"金額合計 {total_amount} と一致しません")
                for category, amt in \
                        (declared_totals.get("amounts") or {}).items():
                    actual = sum(
                        _source_amount(r, all_payloads[r["id"]])
                        for r in all_rows
                        if r["object_category"] == category)
                    if int(amt) != actual:
                        raise _PostingFailure(
                            "E-CTRL-TOTAL", None,
                            "E-CTRL-TOTAL: 宣言合計 "
                            f"（{category}={amt}）が staging 金額合計 "
                            f"{actual} と一致しません")

        # ---- section 7.6 in-transaction revalidation (M-057) -------
        def _revalidate_account(row, account_code):
            account = find_fund_account(db, account_code)
            if account is None or account["is_simulated"] \
                    or account["status"] != "ACTIVE":
                raise _PostingFailure(
                    "E-REVALIDATION", row["id"],
                    "提交時再検証に失格しました（口座の启用資格："
                    f"{account_code}）")
            return account

        def _revalidate_destination(row, payload):
            try:
                payee = resolve_ref_entity(db, job, "PARTY",
                                           payload.get("payee_key"))
            except HTTPException as error:
                if not str(error.detail).startswith("E-REVOKED-ENTITY"):
                    raise
                raise _PostingFailure(
                    "E-REVALIDATION", row["id"], "Revoked payee") from error
            dest = find_destination(
                db, payee[1] if payee else None,
                payload.get("destination_version"))
            if dest is None or dest["status"] != "ACTIVE":
                raise _PostingFailure(
                    "E-REVALIDATION", row["id"],
                    "提交時再検証に失格しました（目的地版本が确认済・"
                    "現行ではありません）")
            party = db.execute(
                """SELECT status, registration_revoked_at FROM parties
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, payee[1])).fetchone()
            # Recheck payees resolved through an existing source mapping.
            if party is not None and party["registration_revoked_at"] is not None:
                raise _PostingFailure("E-REVALIDATION", row["id"], "Revoked payee")
            if party is None or party["status"] != "ACTIVE":
                raise _PostingFailure(
                    "E-REVALIDATION", row["id"],
                    "提交時再検証に失格しました（payee が ACTIVE "
                    "ではありません）")
            return dest

        for row in rows:
            category = row["object_category"]
            payload = payloads[row["id"]]
            if category in ("OPENING_BALANCE", "UNALLOCATED_PAYMENT",
                            "REPAIR_PAYABLE_RESERVED",
                            "SETTLED_UNREMITTED", "REMITTANCE_UNKNOWN"):
                _revalidate_account(row, payload.get("account_key"))
            if category in ("SETTLED_UNREMITTED", "REMITTANCE_UNKNOWN"):
                _revalidate_destination(row, payload)

        # ---- batch row (pre-ruling 2) --------------------------------
        batch_id = None
        if rows:
            declared = _loads(job["declared_totals"]) or {
                "count": len(rows),
                "amount": sum(int(payloads[r["id"]].get("amount") or 0)
                              for r in rows)}
            batch_id = insert(db, actor, "migration_batches", {
                "batch_code": f"OPN-{job['job_code']}"[:60],
                "migration_kind": "INITIAL_ONBOARDING",
                "source_description": job["source_description"],
                "cutoff_date": str(job["cutoff_date"])[:10],
                "first_open_month": str(job["first_open_month"])[:10],
                "status": "POSTED", "posted_by": actor.user_id,
                "control_totals": _canonical(declared),
                "created_actor_type": "MIGRATION",
            })

        entries = {}

        def _entry_ctx(account):
            return entries.setdefault(int(account["id"]), {
                "account": account, "entry_id": None, "amount": 0,
                "segments": {}})

        def _ensure_segment(ctx, basis_type, basis_key, purpose,
                            contract_id, declared_amount):
            segments = ctx["segments"]
            if basis_key in segments:
                return segments[basis_key]
            segment_id = insert(db, actor, "opening_fund_segments", {
                "fund_entry_id": ctx["entry_id"],
                "segment_key": basis_key, "purpose": purpose,
                "contract_id": contract_id,
                "amount": int(declared_amount), "status": "ACTIVE",
                "basis_type": basis_type, "basis_key": basis_key,
                "created_actor_type": "MIGRATION",
            })
            segment = {"id": segment_id,
                       "amount": int(declared_amount), "occupied": False}
            segments[basis_key] = segment
            return segment

        def _bind(row, segment, ref_type, ref_id, amount):
            if segment["occupied"] or int(amount) > segment["amount"]:
                raise _PostingFailure(
                    "E-SEGMENT-OVERFLOW", row["id"],
                    "帰属片段の可占用額を超える占用です")
            insert(db, actor, "opening_allocations", {
                "segment_id": segment["id"],
                "ref_object_type": ref_type, "ref_object_id": ref_id,
                "amount": int(amount), "status": "ACTIVE",
                "created_actor_type": "MIGRATION",
            })
            segment["occupied"] = True

        def _root_key(row, payload):
            category = row["object_category"]
            if category == "OPENING_BALANCE":
                record = (f"F1:{payload.get('account_key')}:"
                          f"{str(job['cutoff_date'])[:10]}")
            elif category in ("SETTLED_UNREMITTED",
                              "REMITTANCE_UNKNOWN"):
                record = (f"{row['source_record_key']}:"
                          f"{payload.get('obligation_seq')}")
            else:
                record = row["source_record_key"]
            return (f"{job['source_system']}:{job['source_namespace']}:"
                    f"{category}:{record}"), record


        def _make_obligation(row, payload, *, status, debit_status):
            contract = resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                          payload.get("contract_key"))
            payee = resolve_ref_entity(db, job, "PARTY",
                                       payload.get("payee_key"))
            account = find_fund_account(db, payload.get("account_key"))
            dest = find_destination(db, payee[1],
                                    payload.get("destination_version"))
            if contract is None or payee is None or account is None \
                    or dest is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "送金義務の契约／payee／口座／目的地を解決できません")
            identity = (f"{row['source_record_key']}:"
                        f"{payload.get('obligation_seq')}")
            month = payload.get("settlement_month") \
                or str(job["first_open_month"])[:10]
            snapshot = {
                "payee_party_id": payee[1],
                "destination_version": int(dest["destination_version"]),
                "bank_code": dest["bank_code"],
                "branch_code": dest["branch_code"],
                "bank_account_type": dest["bank_account_type"],
                "bank_account_number": dest["bank_account_number"],
                "bank_account_holder": dest["bank_account_holder"],
                "fund_account_id": int(account["id"]),
                "source": "G106_OPENING",
                "obligation_identity": identity,
                "executor": payload.get("executor"),
            }
            settlement_id = insert(db, actor, "owner_settlements", {
                "settlement_code": f"STL-OPEN-{uuid.uuid4().hex[:8]}",
                "management_contract_id": contract[1],
                "settlement_month": month,
                "cutoff_date": str(job["cutoff_date"])[:10],
                "opening_available_balance": 0, "collected_income": 0,
                "management_fee": 0, "approved_expenses": 0,
                "adjustment_amount": 0,
                "payable_amount": int(payload["amount"]),
                "closing_available_balance": 0,
                "outstanding_expense_balance": 0,
                "calculation_snapshot": _canonical({
                    "source": "G106_OPENING",
                    "settlement_kind": "OPENING",
                    "migration_note": "G1-06 §7.3 期初承接（精算 shell）",
                    "source_settlement_key":
                        row["source_record_key"],
                    "obligation_identity": identity,
                    "source_identity_key": _root_key(row, payload)[0]}),
                "status": "FINALIZED", "settlement_kind": "OPENING",
                "migration_batch_id": batch_id,
            })
            obligation_id = insert(db, actor, "remittance_obligations", {
                "settlement_id": settlement_id,
                "payee_destination_id": int(dest["id"]),
                "destination_snapshot": _canonical(snapshot),
                "amount": int(payload["amount"]), "status": status,
                "debit_evidence_status": debit_status,
                "fund_account_id": int(account["id"]),
                "idempotency_key": f"g106-obligation:{settlement_id}",
                "frozen_at": (datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f")
                    if status == "UNKNOWN" else None),
                "migration_batch_id": batch_id,
            })
            return settlement_id, obligation_id, contract[1], account

        registered = 0
        idempotent = 0
        posted_rows = []
        for row in rows:
            category = row["object_category"]
            payload = payloads[row["id"]]
            root_key, record_key = _root_key(row, payload)
            existing = db.execute(
                """SELECT * FROM migration_batch_items
                   WHERE tenant_id=? AND root_identity_key=?
                   FOR UPDATE""",
                (TENANT_ID, root_key)).fetchone()
            if existing is not None:
                if existing["source_payload_hash"] == row["payload_hash"]:
                    idempotent += 1
                    fresh = get(db, "import_staging_rows", row["id"])
                    update(db, actor, "import_staging_rows", fresh, {
                        "target_entity_type":
                            existing["target_entity_type"],
                        "target_entity_id":
                            existing["target_entity_id"]})
                    row = dict(row)
                    row["target_entity_type"] = \
                        existing["target_entity_type"]
                    row["target_entity_id"] = existing["target_entity_id"]
                    row["version"] = row["version"] + 1
                    posted_rows.append(row)
                    continue
                raise _DupRoot(root_key, row["id"])
            amount = _source_amount(row, payload)
            stored_payload = payload
            if category == "UNRESOLVED":
                stored_payload = dict(payload)
                stored_payload["amount_applicable"] = False
            item_id = insert(db, actor, "migration_batch_items", {
                "batch_id": batch_id,
                "source_system": job["source_system"],
                "source_namespace": job["source_namespace"],
                "source_record_key": record_key,
                "source_identity_key": root_key,
                "object_category": category,
                "source_payload_hash": row["payload_hash"],
                "source_payload": _canonical(stored_payload),
                "target_entity_type": None, "target_entity_id": None,
                "source_amount": amount, "posted_amount": None,
                "result": "PENDING",
                "follow_up_due": (payload.get("follow_up_due")
                                  if category == "UNRESOLVED" else None),
                "follow_up_status": (
                    payload.get("follow_up_status")
                    if category == "UNRESOLVED" else None),
                "evidence_file_id": payload.get("evidence_file_id"),
                "item_role": "ROOT",
                "created_actor_type": "MIGRATION",
            })
            if category == "UNRESOLVED":
                # B6-C-4 connection point: the landed F11 root spawns
                # its UNRESOLVED_FOLLOWUP case in the same transaction.
                link_unresolved_case(db, actor, item_id, payload)
            if payload.get("evidence_file_id"):
                link = db.execute(
                    """SELECT id FROM file_links WHERE tenant_id=?
                       AND file_id=? AND entity_type='MIGRATION_BATCH'
                       AND entity_id=? AND link_role='EVIDENCE'""",
                    (TENANT_ID, payload["evidence_file_id"],
                     batch_id)).fetchone()
                if link is None:
                    insert(db, actor, "file_links", {
                        "file_id": payload["evidence_file_id"],
                        "entity_type": "MIGRATION_BATCH",
                        "entity_id": batch_id, "link_role": "EVIDENCE",
                        "visibility_class": "INTERNAL",
                        "linked_by": actor.user_id})
            try:
                target_type, target_id = _land_opening_row(
                    db, actor, job, batch_id, item_id, row, payload,
                    root_key, _entry_ctx, _ensure_segment, _bind,
                    _make_obligation, entries)
            except IntegrityError as error:
                if error.args and error.args[0] == 1062:
                    raise _DupRoot(root_key, row["id"])
                raise
            item = get(db, "migration_batch_items", item_id)
            update(db, actor, "migration_batch_items", item, {
                "target_entity_type": target_type,
                "target_entity_id": target_id,
                "posted_amount": (None if category == "UNRESOLVED"
                                  else amount),
                "result": "POSTED"})
            fresh = get(db, "import_staging_rows", row["id"])
            update(db, actor, "import_staging_rows", fresh, {
                "target_entity_type": target_type,
                "target_entity_id": target_id})
            row = dict(row)
            row["target_entity_type"] = target_type
            row["target_entity_id"] = target_id
            row["version"] = row["version"] + 1
            posted_rows.append(row)
            registered += 1

        # Residual segments + the section 7.4 invariant, measured on
        # the landed state inside the same transaction.
        for ctx in entries.values():
            if ctx["entry_id"] is None:
                continue
            declared = sum(s["amount"] for s in ctx["segments"].values())
            residual = ctx["amount"] - declared
            if residual < 0:
                raise _PostingFailure(
                    "E-SEGMENT-OVERFLOW", None,
                    "宣言帰属の合計が F1 根金額を超えています")
            if residual > 0:
                _ensure_segment(ctx, "POOL", "UNATTRIBUTED_FREE",
                                "UNATTRIBUTED_FREE", None, residual)
            total_segments = db.execute(
                """SELECT COALESCE(SUM(amount),0) AS total
                   FROM opening_fund_segments WHERE tenant_id=?
                     AND fund_entry_id=? AND status='ACTIVE'""",
                (TENANT_ID, ctx["entry_id"])).fetchone()["total"]
            if int(total_segments) != ctx["amount"]:
                raise _PostingFailure(
                    "E-SEGMENT-OVERFLOW", None,
                    "Σsegments が根金額と一致しません")

        total = registered + idempotent
        receipt_id = insert_append(db, actor, "posting_receipts", {
            "job_id": job_id,
            "execution_id": attempt["execution_id"],
            "registered_count": registered,
            "idempotent_count": idempotent, "restored_count": 0,
            "total_count": total,
            "control_totals": job["declared_totals"],
            "committed_at": datetime.utcnow().strftime(
                "%Y-%m-%d %H:%M:%S.%f"),
        })
        for row in posted_rows:
            insert_append(db, actor, "import_evidence_archive", {
                "job_id": job_id, "file_seq": row["file_seq"],
                "sheet_kind": row["sheet_kind"], "row_no": row["row_no"],
                "staging_row_id": row["id"],
                "raw_payload": row["raw_payload"],
                "payload_hash": row["payload_hash"],
                "target_entity_type": row["target_entity_type"],
                "target_entity_id": row["target_entity_id"],
                "disposition_record": _canonical({
                    "disposition": row["disposition"],
                    "row_status": row["row_status"],
                    "receipt_id": receipt_id}),
                "archived_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
            })
        update(db, actor, "job_executions", attempt, {
            "status": "SUCCEEDED",
            "finished_at": datetime.utcnow().strftime(
                "%Y-%m-%d %H:%M:%S.%f"),
            "progress_done": total, "progress_total": total,
            "result_summary": _canonical({
                "registered": registered, "idempotent": idempotent,
                "restored": 0, "receipt_id": receipt_id,
                "batch_id": batch_id}),
        })
        transition_job(db, actor, job, "POSTED")
        audit106(db, actor, "g106.jobs.posted",
                 "onboarding_import_jobs", job_id,
                 ref=attempt["execution_id"])
        # B6 module D (F-B5-1): terminal qualification re-read --
        # locking re-read of the unbound qualification facts after
        # all landing writes, before COMMIT (see helper above).
        for row in rows:
            category = row["object_category"]
            payload = payloads[row["id"]]
            if category in ("OPENING_BALANCE", "UNALLOCATED_PAYMENT",
                            "REPAIR_PAYABLE_RESERVED",
                            "SETTLED_UNREMITTED", "REMITTANCE_UNKNOWN"):
                _terminal_reread_account(
                    db, row, payload.get("account_key"))
            if category in ("SETTLED_UNREMITTED",
                            "REMITTANCE_UNKNOWN"):
                _terminal_reread_destination(db, job, row, payload)
        return {"job": present(job_or_404(db, job_id)),
                "receipt_id": receipt_id, "registered": registered,
                "idempotent": idempotent, "restored": 0, "total": total,
                "batch_id": batch_id}

    def _land_opening_row(db, actor, job, batch_id, item_id, row,
                          payload, root_key, _entry_ctx,
                          _ensure_segment, _bind, _make_obligation,
                          entries):
        """Per-category landing for one OPENING candidate row
        (spec 7.3 matrix). Returns (target_entity_type, target_id)."""
        category = row["object_category"]
        if category == "OPENING_BALANCE":
            account = find_fund_account(db, payload.get("account_key"))
            if account is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"], "口座を解決できません")
            account = get(db, "fund_accounts", int(account["id"]),
                          lock=True)
            ctx = _entry_ctx(account)
            amount = int(payload.get("proven_amount") or 0)
            ctx["amount"] = amount
            if amount > 0:
                entry_id = insert(db, actor, "fund_ledger_entries", {
                    "entry_code": f"L-{uuid.uuid4().hex}",
                    "transaction_group_id":
                        f"g106-opening:{batch_id}:{item_id}",
                    "fund_account_id": int(account["id"]),
                    "management_contract_id": None,
                    "fund_category": account["account_type"],
                    "entry_type": "OPENING_BALANCE", "direction": "IN",
                    "amount": amount,
                    "posting_date": str(job["cutoff_date"])[:10],
                    "accounting_month": str(job["first_open_month"])[:10],
                    "source_type": "OPENING_BALANCE",
                    "source_id": item_id, "reversal_of_id": None,
                    "reason": None, "migration_batch_id": batch_id,
                })
                ctx["entry_id"] = entry_id
                update(db, actor, "fund_accounts", account, {
                    "balance_amount":
                        int(account["balance_amount"] or 0) + amount,
                    "migration_cutoff_date":
                        str(job["cutoff_date"])[:10],
                    "migration_cutoff_batch_id": batch_id})
                if payload.get("unidentified_amount"):
                    _ensure_segment(
                        ctx, "POOL", "UNIDENTIFIED", "UNIDENTIFIED",
                        None, int(payload["unidentified_amount"]))
                return "fund_ledger_entries", entry_id
            # Zero-balance confirmation (M-054): root + cutoff only,
            # never a fictional cash entry or segment.
            update(db, actor, "fund_accounts", account, {
                "migration_cutoff_date": str(job["cutoff_date"])[:10],
                "migration_cutoff_batch_id": batch_id})
            return "fund_accounts", int(account["id"])
        if category == "UNALLOCATED_PAYMENT":
            account = find_fund_account(db, payload.get("account_key"))
            contract = resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                          payload.get("contract_key"))
            payment_id = insert(db, actor, "payments", {
                "payment_code": f"BP-OPEN-{uuid.uuid4().hex[:8]}",
                "received_date": payload.get("received_date"),
                "amount": int(payload["amount"]),
                "payer_name": payload.get("payer_name") or "",
                "payer_party_id": None, "payment_source": "BANK_TRANSFER",
                "fund_account_id": int(account["id"]),
                "management_contract_id": contract[1] if contract else None,
                "external_reference": payload.get("bank_reference"),
                "idempotency_key": f"g106-opening:{root_key}",
                "status": "UNALLOCATED", "source_type": "OPENING",
                "notes": _canonical({"source": "G106_OPENING",
                                     "source_identity_key": root_key}),
                "migration_batch_id": batch_id})
            ctx = entries.get(int(account["id"]))
            if ctx is not None and ctx["entry_id"] is not None:
                segment = _ensure_segment(
                    ctx, "PAYMENT", root_key, "UNALLOCATED_POOL",
                    contract[1] if contract else None,
                    int(payload["amount"]))
                _bind(row, segment, "payment", payment_id,
                      int(payload["amount"]))
            return "payments", payment_id
        if category == "OPENING_RECEIVABLE":
            lease = resolve_ref_entity(db, job, "LEASE",
                                       payload.get("lease_key"))
            lease_row = get(db, "leases", lease[1])
            contract = coverage_contract(db, lease[1])
            if contract is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "被覆管理契约を解決できません")
            charge_type = db.execute(
                """SELECT * FROM charge_types
                   WHERE tenant_id=? AND charge_code=?""",
                (TENANT_ID, payload.get("charge_code"))).fetchone()
            month = str(payload["service_month"])[:10]
            month_end = (date.fromisoformat(month) + timedelta(days=32)
                         ).replace(day=1) - timedelta(days=1)
            charge_id = insert(db, actor, "rent_charges", {
                "charge_code": f"CH-OPEN-{uuid.uuid4().hex[:10]}",
                "lease_id": lease[1],
                "management_contract_id": int(contract["id"]),
                "charge_type_id": int(charge_type["id"]),
                "service_month": month, "service_from": month,
                "service_to": month_end.isoformat(),
                "due_date": payload.get("due_date"),
                "amount": int(payload["amount"]),
                "tax_category": charge_type["tax_category"],
                "tax_amount": 0,
                "beneficiary_snapshot": _canonical({
                    "source": "G106_OPENING",
                    "rent_amount": int(lease_row["rent_amount"]),
                    "common_fee_amount":
                        int(lease_row["common_fee_amount"] or 0),
                    "snapshot_amount":
                        payload.get("rent_snapshot_amount"),
                    "paid_note": payload.get("paid_note"),
                    "beneficiary_type":
                        charge_type["beneficiary_type"]}),
                "source_type": "OPENING_RECEIVABLE",
                "source_reference": row["source_record_key"],
                "status": "UNPAID", "migration_batch_id": batch_id})
            return "rent_charges", charge_id
        if category == "DEPOSIT_HELD":
            lease = resolve_ref_entity(db, job, "LEASE",
                                       payload.get("lease_key"))
            contract = coverage_contract(db, lease[1])
            if contract is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "被覆管理契约を解決できません")
            mapped = CUSTODIAN_MAP.get(payload.get("custodian_type"))
            balance = (int(payload.get("received_amount") or 0)
                       - int(payload.get("refunded_amount") or 0)
                       - int(payload.get("transferred_amount") or 0))
            deposit_id = insert(db, actor, "deposits", {
                "lease_id": lease[1],
                "management_contract_id": int(contract["id"]),
                "custodian_type": mapped,
                "agreed_amount": int(payload["agreed_amount"]),
                "received_amount": int(payload["received_amount"]),
                "refunded_amount": int(payload["refunded_amount"]),
                "transferred_amount":
                    int(payload.get("transferred_amount") or 0),
                "status": "HELD", "migration_batch_id": batch_id})
            if mapped == "COMPANY" and balance > 0:
                account = find_fund_account(db, payload.get("account_key"))
                ctx = entries.get(int(account["id"])) if account else None
                if ctx is not None and ctx["entry_id"] is not None:
                    lease_root = db.execute(
                        """SELECT source_identity_key
                           FROM master_source_registry
                           WHERE tenant_id=? AND
                             target_entity_type='LEASE' AND
                             target_entity_id=?""",
                        (TENANT_ID, lease[1])).fetchone()
                    lease_key = (lease_root["source_identity_key"]
                                 if lease_root else
                                 payload.get("lease_key"))
                    segment = _ensure_segment(
                        ctx, "DEPOSIT",
                        f"DEPOSIT:{lease_key}:"
                        f"{row['source_record_key']}",
                        "DEPOSIT", int(contract["id"]), balance)
                    _bind(row, segment, "deposit", deposit_id, balance)
            return "deposits", deposit_id
        if category in ("ADVANCE_TAKEN_OVER",
                        "REPAIR_PAYABLE_UNRESERVED",
                        "REPAIR_PAYABLE_RESERVED"):
            contract = resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                          payload.get("contract_key"))
            vendor = resolve_ref_entity(db, job, "PARTY",
                                        payload.get("vendor_key"))
            if contract is None or vendor is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "費用の契约／業者を解決できません")
            if category == "ADVANCE_TAKEN_OVER":
                source_type = "OPENING_ADVANCE"
                reference = payload.get("expense_claim_key")
                item_amount = int(payload["historical_paid_amount"])
                liability_amount = int(
                    payload["opening_receivable_amount"])
                paid_amount = item_amount
                description = payload.get("description")
                incurred = payload.get("incurred_month")
            elif category == "REPAIR_PAYABLE_UNRESERVED":
                source_type = "OPENING_REPAIR"
                reference = payload.get("expense_key")
                item_amount = int(payload["amount"])
                liability_amount = item_amount
                paid_amount = None
                description = payload.get("description")
                incurred = payload.get("confirmed_date")
            else:
                source_type = "OPENING_REPAIR"
                reference = payload.get("expense_key")
                item_amount = int(payload["deduction_amount"])
                liability_amount = item_amount
                paid_amount = int(payload["paid_amount"])
                description = payload.get("description")
                incurred = payload.get("settlement_key") and \
                    str(job["cutoff_date"])[:10]
            item = insert(db, actor, "expense_items", {
                "source_type": source_type, "source_reference": reference,
                "management_contract_id": contract[1],
                "description": description or "期初費用",
                "amount": item_amount, "tax_amount": 0,
                "incurred_month": (str(incurred)[:10]
                                   if category !=
                                   "REPAIR_PAYABLE_RESERVED" else
                                   str(job["first_open_month"])[:10]),
                "incurred_date": (str(incurred)[:10]
                                  if incurred else
                                  str(job["cutoff_date"])[:10]),
                "confirmed_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
                "confirmed_by": actor.user_id, "status": "CONFIRMED",
                "migration_batch_id": batch_id})
            liability_id = insert(db, actor, "expense_liabilities", {
                "expense_item_id": item, "cost_bearer_type": "OWNER",
                "cost_bearer_party_id": vendor[1],
                "amount": liability_amount, "tax_amount": 0})
            if paid_amount is not None:
                insert(db, actor, "expense_payments", {
                    "expense_item_id": item, "liability_id": liability_id,
                    "paid_date": str(job["cutoff_date"])[:10],
                    "paid_amount": paid_amount,
                    "payer_fund_source": "COMPANY_FUNDS",
                    "fund_account_id": None, "payee_party_id": vendor[1],
                    "entry_kind": "OPENING_TAKEN_OVER",
                    "historical_paid_amount": (
                        int(payload["historical_paid_amount"])
                        if category == "ADVANCE_TAKEN_OVER"
                        else paid_amount),
                    "opening_receivable_amount": (
                        int(payload["opening_receivable_amount"])
                        if category == "ADVANCE_TAKEN_OVER" else 0),
                    "idempotency_key": f"g106-opening:{root_key}",
                    "accounting_month": str(job["first_open_month"])[:10],
                    "migration_batch_id": batch_id})
            if category == "REPAIR_PAYABLE_RESERVED":
                reserved = (int(payload["in_process_amount"])
                            + int(payload["unpaid_amount"]))
                reservation_id = insert(db, actor,
                                        "expense_reservations", {
                    "liability_id": liability_id, "settlement_id": None,
                    "settlement_line_id": None,
                    "migration_item_id": item_id,
                    "reserved_amount": reserved, "status": "ACTIVE"})
                if reserved > 0:
                    account = find_fund_account(
                        db, payload.get("account_key"))
                    ctx = entries.get(int(account["id"])) \
                        if account else None
                    if ctx is not None and ctx["entry_id"] is not None:
                        segment = _ensure_segment(
                            ctx, "SETTLEMENT", payload["basis_key"],
                            "RESERVATION", contract[1], reserved)
                        _bind(row, segment, "reservation",
                              reservation_id, reserved)
            return "expense_items", item
        if category == "MGMT_FEE_CARRYOVER":
            contract_ref = resolve_ref_entity(db, job, "MGMT_CONTRACT",
                                              payload.get("contract_key"))
            contract = get(db, "management_contracts", contract_ref[1])
            plan = db.execute(
                """SELECT * FROM fee_plans
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, contract["fee_plan_id"])).fetchone()
            if plan is None:
                raise _PostingFailure(
                    "E-POST-TARGET", row["id"],
                    "契约の fee_plan を解決できません")
            accrual_id = insert(db, actor, "management_fee_accruals", {
                "management_contract_id": contract_ref[1],
                "period_month": payload.get("period_month"),
                "posted_month": str(job["first_open_month"])[:10],
                "fee_item": payload.get("fee_item"),
                "accrual_kind": "ORIGINAL", "original_accrual_id": None,
                "basis_type": plan["calculation_basis"],
                "basis_amount": int(payload["amount"]),
                "basis_detail": _canonical({
                    "source": "G106_OPENING",
                    "source_identity_key": root_key,
                    "settlement_ref": payload.get("settlement_ref")}),
                "contract_terms_version":
                    int(contract["terms_version"] or 1),
                "fee_plan_id": int(plan["id"]),
                "fee_plan_version": int(plan["plan_version"]),
                "rate_snapshot": plan["rate"],
                "tax_rate_snapshot": plan["tax_rate"],
                "tax_inclusive_snapshot": plan["tax_inclusive"],
                "included_charge_types_snapshot":
                    plan["included_charge_types"]
                    if isinstance(plan["included_charge_types"], str)
                    else _canonical(plan["included_charge_types"]),
                "rounding_snapshot": plan["rounding_rule"],
                "minimum_fee_snapshot": int(plan["minimum_fee"]),
                "accrued_amount": int(payload["amount"]),
                "tax_amount": 0,
                "idempotency_key": f"g106-opening:{root_key}",
                "status": "ACCRUED", "migration_batch_id": batch_id})
            return "management_fee_accruals", accrual_id
        if category == "SETTLED_UNREMITTED":
            settlement_id, obligation_id, contract_id, account = \
                _make_obligation(row, payload, status="OPEN",
                                 debit_status=None)
            ctx = entries.get(int(account["id"]))
            if ctx is not None and ctx["entry_id"] is not None:
                segment = _ensure_segment(
                    ctx, "SETTLEMENT", payload["basis_key"],
                    "REMITTANCE", contract_id, int(payload["amount"]))
                _bind(row, segment, "obligation", obligation_id,
                      int(payload["amount"]))
            return "owner_settlements", settlement_id
        if category == "REMITTANCE_UNKNOWN":
            debit_status = payload.get("debit_evidence_status")
            settlement_id, obligation_id, contract_id, account = \
                _make_obligation(row, payload, status="UNKNOWN",
                                 debit_status=debit_status)
            insert(db, actor, "remittance_attempts", {
                "obligation_id": obligation_id, "attempt_seq": 1,
                "batch_id": None,
                "submitted_at": f"{payload.get('attempt_date')} 00:00:00",
                "result": None, "evidence_id": None,
                "bank_debit_date": payload.get("attempt_date"),
                "attempt_amount": int(payload.get("attempt_amount")
                                      or payload["amount"]),
                "accounting_month": str(job["first_open_month"])[:10]})
            ctx = entries.get(int(account["id"]))
            if ctx is not None and ctx["entry_id"] is not None:
                segment = _ensure_segment(
                    ctx, "SETTLEMENT", payload["basis_key"],
                    "REMITTANCE", contract_id, int(payload["amount"]))
                if debit_status in ("DEBIT_NOT_CONFIRMED",
                                    "UNVERIFIABLE"):
                    _bind(row, segment, "obligation", obligation_id,
                          int(payload["amount"]))
            if debit_status == "UNVERIFIABLE":
                set_opening_execution_block(db, actor, obligation_id,
                                            root_key)
            return "owner_settlements", settlement_id
        if category == "UNRESOLVED":
            return "migration_batch_items", item_id
        raise _PostingFailure(
            "E-POST-TARGET", row["id"],
            f"object_category {category} の OPENING 落位は未対応です")

    # -- OPENING correction and reversal (spec 9.4 / 9.6) -----------------
    def opening_batch_job(db, batch):
        prefix = "OPN-"
        if not batch["batch_code"].startswith(prefix):
            return None
        return db.execute(
            """SELECT * FROM onboarding_import_jobs
               WHERE tenant_id=? AND track='OPENING' AND job_code=?
               FOR UPDATE""",
            (TENANT_ID, batch["batch_code"][len(prefix):])).fetchone()

    def append_opening_correction(db, actor, root, seq, suffix, payload,
                                  source_amount, posted_amount):
        values = {key: root[key] for key in (
            "batch_id", "source_system", "source_namespace",
            "source_record_key", "object_category",
        )}
        # The generated root_identity_key remains NULL on CORRECTION items.
        values.update({
            "item_role": "CORRECTION", "root_item_id": root["id"],
            "correction_seq": seq, "result": "POSTED",
            "source_identity_key": f"{root['source_identity_key']}:{suffix}:{seq}",
            "source_amount": source_amount, "posted_amount": posted_amount,
            "source_payload": _canonical(payload),
            "source_payload_hash": _payload_hash(payload),
        })
        return insert(db, actor, "migration_batch_items", values)

    def latest_opening_correction(db, root):
        return db.execute(
            """SELECT correction_seq, posted_amount FROM migration_batch_items
               WHERE tenant_id=? AND root_item_id=?
               ORDER BY correction_seq DESC LIMIT 1""",
            (TENANT_ID, root["id"])).fetchone()

    def posted_item_amount(item):
        return int(item["source_amount"] if item["posted_amount"] is None
                   else item["posted_amount"])

    def adjust_opening_ledger(db, actor, batch, entry, group, source_type,
                              source_id, reason, *, corrected_amount=None):
        reversing = corrected_amount is None
        direction = entry["direction"]
        if reversing:
            direction = "OUT" if direction == "IN" else "IN"
        amount = int(entry["amount"]) if reversing else corrected_amount
        account = get(db, "fund_accounts", entry["fund_account_id"], lock=True)
        insert(db, actor, "fund_ledger_entries", {
            "entry_code": f"L-{uuid.uuid4().hex}",
            "transaction_group_id": group,
            "fund_account_id": entry["fund_account_id"],
            "management_contract_id": entry["management_contract_id"],
            "fund_category": entry["fund_category"],
            "entry_type": "REVERSAL" if reversing else entry["entry_type"],
            "direction": direction, "amount": amount,
            "posting_date": batch["first_open_month"],
            "accounting_month": batch["first_open_month"],
            "source_type": source_type, "source_id": source_id,
            "reversal_of_id": entry["id"] if reversing else None,
            "reason": reason, "migration_batch_id": batch["id"],
        })
        signed = amount if direction == "IN" else -amount
        update(db, actor, "fund_accounts", account, {
            "balance_amount": int(account["balance_amount"] or 0) + signed,
        })

    def reassign_opening_allocation(db, actor, batch_id, values):
        allocation = get(db, "opening_allocations", values["allocation_id"],
                         lock=True)
        segment = get(db, "opening_fund_segments", allocation["segment_id"],
                      lock=True)
        entry = get(db, "fund_ledger_entries", segment["fund_entry_id"])
        if allocation["status"] != "ACTIVE" or entry["migration_batch_id"] != batch_id:
            conflict("E-CORRECTION-ALLOCATION: an active allocation in this batch is required")
        ref_type, ref_id = values["new_ref_object_type"], values["new_ref_object_id"]
        update(db, actor, "opening_allocations", allocation, {"status": "RELEASED"})
        # The new allocation ID advances the reconciliation fact version.
        new_id = insert(db, actor, "opening_allocations", {
            "segment_id": segment["id"], "amount": allocation["amount"],
            "ref_object_type": ref_type, "ref_object_id": ref_id, "status": "ACTIVE",
        })
        return {
            "allocation_id": allocation["id"],
            "from": {"type": allocation["ref_object_type"], "id": allocation["ref_object_id"]},
            "to": {"type": ref_type, "id": ref_id},
            "new_allocation_id": new_id,
        }

    # Section 9.4 is the formal path for correcting a single item.
    @router.post("/opening-corrections", dependencies=[Depends(executive)])
    def correct_opening(payload: dict, actor=Depends(require_actor)):
        required = ("batch_id", "root_item_id", "corrected_amount", "reason")
        values = body_of(payload, (*required, "reassign"), required=required)
        batch_id, root_id = values["batch_id"], values["root_item_id"]
        amount = values["corrected_amount"]
        reason = _check_str(values["reason"], "reason", 65535)
        if not all(_is_int(value) and value > 0 for value in (batch_id, root_id)):
            invalid("batch_id / root_item_id が正しくありません")
        if not _is_int(amount) or not 0 <= amount <= 2**63 - 1:
            invalid("corrected_amount が正しくありません")
        reassign = values.get("reassign")
        if reassign is not None:
            fields = ("allocation_id", "new_ref_object_type", "new_ref_object_id")
            reassign = body_of(reassign, fields, required=fields)
            if reassign["new_ref_object_type"] not in (
                    "deposit", "reservation", "obligation", "payment"):
                invalid("new_ref_object_type が正しくありません")
            if not all(_is_int(reassign[key]) and reassign[key] > 0
                       for key in ("allocation_id", "new_ref_object_id")):
                invalid("allocation_id / new_ref_object_id が正しくありません")

        def operation(db):
            batch = get(db, "migration_batches", batch_id, lock=True)
            if batch["status"] not in ("POSTED", "RECONCILED") \
                    or not batch["batch_code"].startswith("OPN-"):
                conflict("E-CORRECTION-STATE: a posted or reconciled OPENING batch is required")
            root = get(db, "migration_batch_items", root_id, lock=True)
            if (root["batch_id"], root["item_role"], root["result"]) != (
                    batch_id, "ROOT", "POSTED"):
                conflict("E-CORRECTION-STATE: a posted root of this batch is required")
            job = opening_batch_job(db, batch)
            if job is not None and actor.user_id == job["requested_by"]:
                conflict("E-CORRECTION-APPROVER: approver must differ from registrar")
            latest = latest_opening_correction(db, root)
            before = posted_item_amount(root) if latest is None else int(latest["posted_amount"])
            seq = 1 if latest is None else latest["correction_seq"] + 1
            root_payload = _loads(root["source_payload"])
            correction_payload = dict(root_payload) if isinstance(root_payload, dict) else {}
            correction_payload.update(before_amount=before, after_amount=amount,
                                      reason=reason, kind="CORRECTION")
            if reassign is not None:
                correction_payload["allocation_reassign"] = reassign_opening_allocation(
                    db, actor, batch_id, reassign)
            correction_id = append_opening_correction(
                db, actor, root, seq, "CORR", correction_payload, amount - before, amount)

            entries = db.execute(
                """SELECT e.*,
                          EXISTS(SELECT 1 FROM fund_ledger_entries r
                                 WHERE r.tenant_id=e.tenant_id
                                   AND r.reversal_of_id=e.id) AS already_reversed
                   FROM fund_ledger_entries e
                   WHERE e.tenant_id=? AND e.migration_batch_id=?
                     AND e.reversal_of_id IS NULL AND e.entry_type<>'REVERSAL'
                     AND (e.source_id=? OR e.source_id IN (
                         SELECT id FROM migration_batch_items
                         WHERE tenant_id=? AND root_item_id=?))
                   ORDER BY e.fund_account_id, e.id FOR UPDATE""",
                (TENANT_ID, batch_id, root_id, TENANT_ID, root_id)).fetchall()
            group = f"g106-correction:{batch_id}:{root_id}:{seq}"
            active = [entry for entry in entries if not entry["already_reversed"]]
            for entry in active:
                adjust_opening_ledger(db, actor, batch, entry, group,
                                      "CORRECTION", correction_id, reason)
            if amount > 0 and root["object_category"] == "OPENING_BALANCE":
                # A correction to zero leaves the original basis available for re-landing.
                templates = active or [entry for entry in entries if entry["source_id"] == root_id]
                for entry in templates:
                    adjust_opening_ledger(db, actor, batch, entry, group,
                                          "CORRECTION", correction_id, reason,
                                          corrected_amount=amount)
            audit106(db, actor, "g106.opening.correction",
                     "migration_batch_items", correction_id, ref=str(root_id), note=reason)
            return {
                "item": present(get(db, "migration_batch_items", correction_id)),
                "before_amount": before, "after_amount": amount,
            }
        return write(operation)

    def opening_reversal_dependencies(db, batch_id):
        # All joins are tenant-scoped, including nullable batch IDs on
        # downstream ledger entries. A NULL batch is outside this batch.
        return db.execute(
            """SELECT COALESCE(i.root_item_id, i.id) AS item_id,
                      'DOWNSTREAM_REVERSAL' AS kind, r.id AS detail
               FROM fund_ledger_entries e
               JOIN fund_ledger_entries r
                 ON r.tenant_id=e.tenant_id AND r.reversal_of_id=e.id
               LEFT JOIN migration_batch_items i
                 ON i.tenant_id=e.tenant_id AND i.batch_id=e.migration_batch_id
                 AND i.id=e.source_id
               WHERE e.tenant_id=? AND e.migration_batch_id=?
                 AND (r.migration_batch_id IS NULL OR r.migration_batch_id<>?)
               UNION ALL
               SELECT i.id, 'PAYMENT_ALLOCATED', a.id
               FROM migration_batch_items i
               JOIN payment_allocations a
                 ON a.tenant_id=i.tenant_id AND a.payment_id=i.target_entity_id
               WHERE i.tenant_id=? AND i.batch_id=? AND i.item_role='ROOT'
                 AND i.result='POSTED' AND i.target_entity_type='payments'
               UNION ALL
               SELECT i.id, 'EXECUTION_BLOCK', b.id
               FROM migration_batch_items i
               JOIN owner_settlements s
                 ON s.tenant_id=i.tenant_id AND s.id=i.target_entity_id
               JOIN remittance_obligations o
                 ON o.tenant_id=s.tenant_id AND o.settlement_id=s.id
                 AND o.migration_batch_id=i.batch_id
               JOIN execution_blocks b
                 ON b.tenant_id=o.tenant_id AND b.obligation_id=o.id
               WHERE i.tenant_id=? AND i.batch_id=? AND i.item_role='ROOT'
                 AND i.result='POSTED' AND i.target_entity_type='owner_settlements'
                 AND b.status='ACTIVE'
                 AND EXISTS (SELECT 1 FROM payments p
                             WHERE p.tenant_id=s.tenant_id
                               AND p.management_contract_id=s.management_contract_id)
               ORDER BY item_id, kind, detail""",
            (TENANT_ID, batch_id, batch_id,
             TENANT_ID, batch_id, TENANT_ID, batch_id)).fetchall()

    @router.post("/opening-batches/{batch_id}/reverse",
                 dependencies=[Depends(executive)])
    def reverse_opening_batch(batch_id: int, payload: dict,
                              actor=Depends(require_actor)):
        values = body_of(payload, ("reason",), required=("reason",))
        reason = _check_str(values["reason"], "reason", 120)

        def operation(db):
            batch = get(db, "migration_batches", batch_id, lock=True)
            if batch["status"] not in ("POSTED", "RECONCILED") \
                    or not batch["batch_code"].startswith("OPN-"):
                conflict("E-REVERSAL-STATE: a posted or reconciled OPENING batch is required")
            job = opening_batch_job(db, batch)
            if job is not None and actor.user_id == job["requested_by"]:
                conflict("E-REVERSAL-APPROVER: approver must differ from registrar")

            roots = db.execute(
                """SELECT * FROM migration_batch_items WHERE tenant_id=? AND batch_id=?
                   AND item_role='ROOT' AND result='POSTED' ORDER BY id FOR UPDATE""",
                (TENANT_ID, batch_id)).fetchall()
            items = db.execute(
                """SELECT id, root_item_id FROM migration_batch_items
                   WHERE tenant_id=? AND batch_id=?""",
                (TENANT_ID, batch_id)).fetchall()
            root_by_source = {item["id"]: item["root_item_id"] or item["id"] for item in items}
            entries = db.execute(
                """SELECT * FROM fund_ledger_entries WHERE tenant_id=? AND migration_batch_id=?
                   ORDER BY fund_account_id, id FOR UPDATE""",
                (TENANT_ID, batch_id)).fetchall()
            root_by_entry = {entry["id"]: root_by_source.get(entry["source_id"])
                             for entry in entries}
            segments = db.execute(
                """SELECT s.* FROM opening_fund_segments s
                   JOIN fund_ledger_entries e ON e.tenant_id=s.tenant_id
                     AND e.id=s.fund_entry_id
                   WHERE e.tenant_id=? AND e.migration_batch_id=?
                   ORDER BY s.id FOR UPDATE""",
                (TENANT_ID, batch_id)).fetchall()
            root_by_segment = {s["id"]: root_by_entry[s["fund_entry_id"]] for s in segments}
            allocations = db.execute(
                """SELECT a.* FROM opening_allocations a
                   JOIN opening_fund_segments s ON s.tenant_id=a.tenant_id
                     AND s.id=a.segment_id
                   JOIN fund_ledger_entries e ON e.tenant_id=s.tenant_id
                     AND e.id=s.fund_entry_id
                   WHERE e.tenant_id=? AND e.migration_batch_id=?
                   ORDER BY a.id FOR UPDATE""",
                (TENANT_ID, batch_id)).fetchall()
            for root in roots:
                if root["target_entity_type"] == "payments":
                    get(db, "payments", root["target_entity_id"], lock=True)
            blockers = list(opening_reversal_dependencies(db, batch_id))
            for segment in segments:
                if segment["status"] != "ACTIVE":
                    blockers.append({"item_id": root_by_segment[segment["id"]],
                                     "kind": "SEGMENT_INACTIVE", "detail": segment["id"]})
            for allocation in allocations:
                if allocation["status"] != "ACTIVE":
                    blockers.append({"item_id": root_by_segment[allocation["segment_id"]],
                                     "kind": "ALLOCATION_INACTIVE", "detail": allocation["id"]})
            if blockers:
                audit106(db, actor, "g106.opening.reversal_blocked",
                         "migration_batches", batch_id, result="BLOCKED", note=blockers)
                # B6-C-4 connection point: the blocked reversal spawns
                # its REVERSAL_BLOCKED case (idempotent while open).
                ensure_case(db, actor, code_base=f"RB-{batch_id}",
                            case_type="REVERSAL_BLOCKED",
                            ref_type="migration_batches",
                            ref_id=batch_id, owner=actor.user_id,
                            due=None, impact="NON_BLOCKING")
                return {"blockers": blockers}

            reversal_ids = {}
            for root in roots:
                latest = latest_opening_correction(db, root)
                seq = 1 if latest is None else latest["correction_seq"] + 1
                reversal_ids[root["id"]] = append_opening_correction(
                    db, actor, root, seq, "REV",
                    {"kind": "BATCH_REVERSAL", "reason": reason},
                    -int(root["source_amount"]), -posted_item_amount(root))
            reversed_entries = {entry["reversal_of_id"] for entry in entries
                                if entry["reversal_of_id"] is not None}
            for entry in entries:
                if (entry["id"] in reversed_entries or entry["reversal_of_id"] is not None
                        or entry["entry_type"] == "REVERSAL"):
                    continue
                adjust_opening_ledger(
                    db, actor, batch, entry, f"g106-reversal:{batch_id}",
                    "BATCH_REVERSAL",
                    reversal_ids.get(root_by_entry[entry["id"]], batch_id), reason)
            for allocation in allocations:
                update(db, actor, "opening_allocations", allocation, {"status": "RELEASED"})
            for segment in segments:
                update(db, actor, "opening_fund_segments", segment, {"status": "RELEASED"})
            for root in roots:
                update(db, actor, "migration_batch_items", root, {
                    "result": "REVERSED", "correction_item_id": reversal_ids[root["id"]],
                })
            update(db, actor, "migration_batches", batch, {
                "status": "REVERSED", "reversed_by": actor.user_id,
                "reversal_approval_ref": reason,
            })
            record_procedure_completion(
                db, actor, "BATCH_REVERSAL", str(batch_id),
                job["id"] if job is not None else None, batch_id,
                {"blockers": 0, "items": len(roots)})
            if job is not None and job["status"] in ("POSTED", "RECONCILED", "CLOSED"):
                transition_job(db, actor, job, "REVERSED")
            audit106(db, actor, "g106.opening.batch_reversed",
                     "migration_batches", batch_id, note=reason)
            return {"batch": present(get(db, "migration_batches", batch_id))}

        outcome = write(operation)
        if "blockers" in outcome:
            conflict("E-REVERSAL-DEPENDENCY: " + _canonical(outcome["blockers"]))
        return outcome

    # -- posting (spec 2.3 / 2.5, MASTER track) ------------------------------
    @router.post("/jobs/{job_id}/execute-posting",
                 dependencies=[Depends(g106_write)])
    def execute_posting(job_id: int, payload: dict,
                        actor=Depends(require_actor)):
        values = body_of(payload, ("attempt_id",))
        supplied_attempt_id = values.get("attempt_id")

        # Phase A: state / scope / fencing / approval-hash gate. The
        # approval-expiry outcome is committed by returning it as a
        # decision (write() commits on success); hard refusals raise.
        def gate(db):
            job = job_or_404(db, job_id, lock=True)
            if supplied_attempt_id is not None:
                attempt = db.execute(
                    """SELECT * FROM job_executions
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, supplied_attempt_id)).fetchone()
                if attempt is None:
                    raise HTTPException(404, "対象データが見つかりません")
                if attempt["posting_generation"] != job["posting_generation"]:
                    raise HTTPException(
                        409, "E-FENCED: attempt の固定世代が現在世代と"
                             "一致しません（提交資格なし）")
            if job["status"] != "APPROVED":
                conflict(f"E-POST-STATE: 落位できるのは APPROVED の job "
                         f"のみです（現在 {job['status']}）")
            candidates = db.execute(
                """SELECT COUNT(*) AS n FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? AND candidate_flag=1""",
                (TENANT_ID, job_id)).fetchone()["n"]
            if job["track"] == "OPENING" and candidates > 0 \
                    and not job["completeness_declaration"]:
                raise HTTPException(
                    422, "E-DECLARATION-MISSING: OPENING の落位には "
                         "§7.6 完整性申告の登记が必須です")
            if not approval_components_match(
                    db, job, stored_snapshot(job)):
                transition_job(db, actor, job, "APPROVAL_EXPIRED",
                               note="input changed before POSTING")
                return {"expired": True}
            return {"expired": False,
                    "job_code": job["job_code"],
                    "approval_package_hash": job["approval_package_hash"],
                    "posting_generation": job["posting_generation"]}
        gate_result = write(gate)
        if gate_result["expired"]:
            raise HTTPException(
                409, "E-APPROVAL-EXPIRED: 入力が承認包と一致しません")

        idempotency_key = (f"{gate_result['job_code']}:"
                           f"{gate_result['approval_package_hash']}")

        # Phase B0: the attempt is created in its own committed step
        # (fixing the current posting_generation on the attempt), so a
        # later rollback of the posting transaction cannot erase the
        # attempt record.
        def make_attempt(db):
            job = job_or_404(db, job_id, lock=True)
            if supplied_attempt_id is not None:
                return {"attempt_id": supplied_attempt_id}
            attempts = attempts_of(db, idempotency_key, lock=True)
            for attempt in attempts:
                if attempt["status"] == "RUNNING":
                    raise HTTPException(
                        409, "E-EXEC-RUNNING: 同一逻辑执行の RUNNING "
                             "attempt が存在します")
            attempt = create_attempt(
                db, actor, job_kind="IMPORT_POSTING",
                job_ref=gate_result["job_code"],
                idempotency_key=idempotency_key,
                posting_generation=job["posting_generation"])
            return {"attempt_id": attempt["id"]}
        attempt_id = write(make_attempt)["attempt_id"]

        # Phase B: the posting transaction itself.
        def posting(db):
            job = job_or_404(db, job_id, lock=True)
            if job["status"] != "APPROVED":
                conflict(f"E-POST-STATE: 落位できるのは APPROVED の job "
                         f"のみです（現在 {job['status']}）")
            # Serialise concurrent postings of the same namespace:
            # identical source identity keys can only be produced
            # inside one namespace, so this lock makes the registry
            # check-and-insert race-free (IM-E02).
            db.execute(
                """SELECT id FROM source_namespaces
                   WHERE tenant_id=? AND source_system=? AND name=?
                   FOR UPDATE""",
                (TENANT_ID, job["source_system"],
                 job["source_namespace"])).fetchone()
            attempt = get(db, "job_executions", attempt_id, lock=True)
            if (attempt["posting_generation"] != job["posting_generation"]
                    or attempt["status"] != "RUNNING"):
                raise HTTPException(
                    409, "E-FENCED: attempt の固定世代／実行資格が"
                         "現在世代と一致しません")
            # M-059 start-of-posting recheck (spec 9.2): inside this
            # first posting transaction, after the job row lock and
            # before any candidate row is read, the external truth
            # and the candidate set are re-read and compared with
            # the approval-time snapshot. Identity is required --
            # a changed destination version expires the approval
            # even when the new version is fully qualified. On a
            # match an audit record is written inside this same
            # transaction (it commits or rolls back with the
            # posting, which is the placement proof).
            approval_snapshot = stored_snapshot(job)
            if approval_snapshot is not None:
                if not approval_components_match(
                        db, job, approval_snapshot):
                    raise _ApprovalExpiredInTxn()
                now_external = approval_external_snapshot(db, job)
                audit106(db, actor, "g106.jobs.approval_recheck",
                         "onboarding_import_jobs", job_id,
                         ref=now_external["summary_hash"])
                # C-1 (method 1, shared lock): target entity rows
                # are locked after the job and namespace rows, in
                # deterministic order, and held to COMMIT.
                snap_external = approval_snapshot.get("external") or {}
                for dest in sorted(
                        snap_external.get("destinations") or [],
                        key=lambda d: d.get("destination_id") or 0):
                    if dest.get("destination_id"):
                        db.execute(
                            """SELECT id FROM remittance_destinations
                               WHERE tenant_id=? AND id=? FOR UPDATE""",
                            (TENANT_ID, dest["destination_id"])).fetchone()
                for share_info in sorted(
                        snap_external.get("shares") or [],
                        key=lambda s: s.get("unit_id") or 0):
                    if share_info.get("unit_id"):
                        db.execute(
                            """SELECT id FROM ownership_shares
                               WHERE tenant_id=? AND unit_id=?
                               FOR UPDATE""",
                            (TENANT_ID, share_info["unit_id"])).fetchall()
            transition_job(db, actor, job, "POSTING")
            candidates = db.execute(
                """SELECT * FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? AND candidate_flag=1
                   ORDER BY id""",
                (TENANT_ID, job_id)).fetchall()
            if job["track"] == "OPENING":
                # B4: the OPENING branch (spec section 7) replaces
                # the B1 zero-candidate pass-through; zero-candidate
                # jobs keep the B1 behaviour inside post_opening
                # (receipt + POSTED, no batch row).
                return post_opening(db, actor, job, attempt, candidates)
            # Spec 2.6 order: BUILDING -> PARTY -> UNIT -> SHARE ->
            # MGMT_CONTRACT -> LEASE -> LEASE_PARTY (contract_units
            # children are handled in the B3 pass below).
            category_order = {"BUILDING": 0, "PARTY": 1, "UNIT": 2,
                              "PARKING_LOT": 3, "SHARE": 4,
                              "MGMT_CONTRACT": 5, "LEASE": 6,
                              "LEASE_PARTY": 7, "PARKING_CONTRACT": 8}
            candidates.sort(key=lambda r: (
                category_order.get(r["object_category"], 4), r["id"]))
            registered = 0
            idempotent = 0
            restored = 0
            touched_units = set()
            share_units = set()
            cu_rows = []
            posted_contracts = {}
            posted_leases = {}

            def note_share_target(target_id):
                share = db.execute(
                    """SELECT unit_id FROM ownership_shares
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, target_id)).fetchone()
                if share is not None:
                    share_units.add(int(share["unit_id"]))

            for row in candidates:
                if not row["object_category"]:
                    raise HTTPException(
                        422, "E-POST-TARGET: 候補行に object_category "
                             "がありません")
                category = row["object_category"]
                if category == "CONTRACT_UNIT":
                    # Child rows carry no root (spec 3.5): they belong
                    # to the parent contract's root and are posted in
                    # the B3 pass below.
                    cu_rows.append(row)
                    continue
                native = parse_native_key(row["source_record_key"])
                if category == "LEASE_PARTY":
                    # Section 3.5 / brief 2(c): the LEASE_PARTY root
                    # identity is derived deterministically from the
                    # parent lease root key plus the child identifier
                    # (role + party source key + valid_from).
                    lp_payload = _loads(row["normalized_payload"]) or {}
                    parent_key = (f"{job['source_system']}:"
                                  f"{job['source_namespace']}:LEASE:"
                                  f"{lp_payload.get('lease_key')}")
                    key = (f"{parent_key}#"
                           f"{lp_payload.get('party_role')}:"
                           f"{lp_payload.get('party_key')}:"
                           f"{lp_payload.get('valid_from')}")
                elif native is not None:
                    key = row["source_record_key"]
                else:
                    key = (f"{job['source_system']}:"
                           f"{job['source_namespace']}:"
                           f"{row['object_category']}:"
                           f"{row['source_record_key']}")
                root = db.execute(
                    """SELECT * FROM master_source_registry
                       WHERE tenant_id=? AND source_identity_key=?
                       FOR UPDATE""",
                    (TENANT_ID, key)).fetchone()
                if root is not None:
                    if row["target_entity_id"] is None:
                        update(db, actor, "import_staging_rows", row, {
                            "target_entity_type":
                                root["target_entity_type"],
                            "target_entity_id":
                                int(root["target_entity_id"]),
                        })
                        row = dict(row)
                        row["target_entity_type"] =                             root["target_entity_type"]
                        row["target_entity_id"] =                             int(root["target_entity_id"])
                        row["version"] = row["version"] + 1
                    current_hash = current_root_hash(db, root)
                    same_target = (
                        root["target_entity_type"]
                        == row["target_entity_type"]
                        and int(root["target_entity_id"])
                        == int(row["target_entity_id"]))
                    if (root["status"] == "REVOKED"
                            and row["payload_hash"]
                            == root["initial_payload_hash"]):
                        append_correction(
                            db, actor, root, kind="RESTORE",
                            after_hash=root["initial_payload_hash"],
                            job_id=job_id)
                        restored += 1
                    elif row["payload_hash"] == current_hash \
                            and same_target:
                        idempotent += 1
                    else:
                        raise _DupRoot(key, row["id"])
                    if category == "SHARE":
                        note_share_target(int(row["target_entity_id"]))
                    if category == "UNIT":
                        touched_units.add(int(row["target_entity_id"]))
                    if category == "MGMT_CONTRACT":
                        posted_contracts[row["id"]] = (
                            int(row["target_entity_id"]), row, False)
                    if category == "LEASE":
                        posted_leases[row["id"]] = (
                            int(row["target_entity_id"]), row, False)
                    continue
                # No root yet: resolve or create the target entity.
                if native is not None:
                    resolved = resolve_entity_by_code(
                        db, native[0], native[1])
                    if resolved is None:
                        raise _PostingFailure(
                            "E-POST-TARGET", row["id"],
                            "原生身份の实体を解決できません")
                    entity_type, entity_id = resolved
                elif category in ("BUILDING", "PARTY", "UNIT", "SHARE",
                                  "MGMT_CONTRACT", "LEASE",
                                  "LEASE_PARTY", "PARKING_LOT",
                                  "PARKING_CONTRACT") \
                        and row["target_entity_id"] is None:
                    entity_type, entity_id = create_entity_for_row(
                        db, actor, job, row, share_units)
                elif row["target_entity_id"] is not None:
                    entity_type = row["target_entity_type"]
                    entity_id = int(row["target_entity_id"])
                else:
                    raise HTTPException(
                        422, "E-POST-TARGET: 候補行に object_category / "
                             "target 回填がありません")
                if row["target_entity_id"] is None \
                        or int(row["target_entity_id"]) != entity_id:
                    update(db, actor, "import_staging_rows", row, {
                        "target_entity_type": entity_type,
                        "target_entity_id": entity_id,
                    })
                    row = dict(row)
                    row["target_entity_type"] = entity_type
                    row["target_entity_id"] = entity_id
                    row["version"] = row["version"] + 1
                insert_append(db, actor, "master_source_registry", {
                    "source_identity_key": key,
                    "target_entity_type": entity_type,
                    "target_entity_id": entity_id,
                    "initial_payload_hash": row["payload_hash"],
                    "status": "ACTIVE",
                    "job_id": job_id,
                    "registered_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                })
                registered += 1
                if category == "SHARE":
                    note_share_target(entity_id)
                if category == "UNIT":
                    touched_units.add(entity_id)
                if category == "MGMT_CONTRACT":
                    posted_contracts[row["id"]] = (entity_id, row, True)
                if category == "LEASE":
                    posted_leases[row["id"]] = (entity_id, row, True)
            # ---- B3 pass (spec 6 / 2.6 / M-026) ---------------------
            # contract_units children (no roots of their own) attach
            # to their parent contract inside the same transaction.
            for cu_row in cu_rows:
                cu_payload = _loads(cu_row["normalized_payload"]) or {}
                parent = resolve_ref_entity(
                    db, job, "MGMT_CONTRACT",
                    cu_payload.get("contract_key"))
                unit = resolve_ref_entity(
                    db, job, "UNIT", cu_payload.get("unit_key"))
                if parent is None or unit is None:
                    raise _PostingFailure(
                        "E-POST-TARGET", cu_row["id"],
                        "被覆行の親契约／部屋を解決できません")
                exists = db.execute(
                    """SELECT id FROM management_contract_units
                       WHERE tenant_id=? AND management_contract_id=?
                         AND unit_id=? AND valid_from=?""",
                    (TENANT_ID, parent[1], unit[1],
                     cu_payload.get("valid_from"))).fetchone()
                if exists is None:
                    insert(db, actor, "management_contract_units", {
                        "management_contract_id": parent[1],
                        "unit_id": unit[1],
                        "valid_from": cu_payload.get("valid_from"),
                        "valid_to": cu_payload.get("valid_to"),
                    })
                fresh = get(db, "import_staging_rows", cu_row["id"])
                update(db, actor, "import_staging_rows", fresh, {
                    "target_entity_type": "MGMT_CONTRACT",
                    "target_entity_id": parent[1],
                })
                for _idx, _cand in enumerate(candidates):
                    if _cand["id"] == cu_row["id"]:
                        _replacement = dict(_cand)
                        _replacement["target_entity_type"] = \
                            "MGMT_CONTRACT"
                        _replacement["target_entity_id"] = parent[1]
                        _replacement["version"] = _cand["version"] + 1
                        candidates[_idx] = _replacement
                        break
            # Lease mirrors are derived from the posted lease_parties
            # rows (M-034): the current primary lessee at the lease
            # start date, and the first current guarantor.
            for lease_id, (lease_entity_id, lease_row, is_new) \
                    in posted_leases.items():
                if not is_new:
                    continue
                lease = get(db, "leases", lease_entity_id, lock=True)
                parties = db.execute(
                    """SELECT * FROM lease_parties
                       WHERE tenant_id=? AND lease_id=?
                       ORDER BY valid_from, id""",
                    (TENANT_ID, lease_entity_id)).fetchall()

                def _covers_lp(lp_row):
                    return lp_row["valid_from"] <= lease["start_date"] \
                        and (lp_row["valid_to"] is None
                             or lp_row["valid_to"] > lease["start_date"])

                primaries = [p for p in parties
                             if p["party_role"] == "LESSEE"
                             and p["is_primary"] and _covers_lp(p)]
                if len(primaries) != 1:
                    raise _PostingFailure(
                        "E-LEASE-PARTY", lease_row["id"],
                        "現在有効な主借主行が缺失／複数です")
                guarantors = [p for p in parties
                              if p["party_role"] == "GUARANTOR"
                              and _covers_lp(p)]
                derived = {
                    "tenant_party_id": int(primaries[0]["party_id"]),
                    "guarantor_party_id": (
                        int(guarantors[0]["party_id"])
                        if guarantors else None),
                }
                changes = {k: v for k, v in derived.items()
                           if lease[k] != v}
                if changes:
                    update(db, actor, "leases", lease, changes)
            # M-032 obligation notes (+ domain records) for the
            # aggregates posted by this job, same transaction.
            for contract_entity_id, contract_row, is_new \
                    in posted_contracts.values():
                if is_new:
                    create_obligation_note(
                        db, actor, job, contract_row, "MGMT_CONTRACT",
                        contract_entity_id)
            for lease_entity_id, lease_row, is_new \
                    in posted_leases.values():
                if is_new:
                    create_obligation_note(
                        db, actor, job, lease_row, "LEASE",
                        lease_entity_id)
            # M-026 in-transaction revalidation for contract rows
            # (O-B2-1 (b)): share gate over the merged newest state,
            # coverage uniqueness and party standing, all on the
            # newest in-transaction state.
            for contract_entity_id, contract_row, is_new \
                    in posted_contracts.values():
                contract = get(db, "management_contracts",
                               contract_entity_id, lock=True)
                for party_field in ("owner_party_id",
                                    "principal_party_id"):
                    party = db.execute(
                        """SELECT status FROM parties
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, contract[party_field])).fetchone()
                    if party is None or party["status"] != "ACTIVE":
                        raise _PostingFailure(
                            "E-PARTY-NOT-ACTIVE", contract_row["id"],
                            "主体資格の事務内再校验に違反しました"
                            f"（{party_field} が ACTIVE ではありません）")
                units = db.execute(
                    """SELECT * FROM management_contract_units
                       WHERE tenant_id=? AND management_contract_id=?
                       ORDER BY valid_from, id""",
                    (TENANT_ID, contract_entity_id)).fetchall()
                for cu in units:
                    start = cu["valid_from"]
                    end = cu["valid_to"]
                    violations = share_gate_violations(
                        db, TENANT_ID, int(cu["unit_id"]), start, end)
                    if violations:
                        violation = violations[0]
                        raise _PostingFailure(
                            "E-SHARE-GATE", contract_row["id"],
                            "E-SHARE-GATE: "
                            f"unit_id={cu['unit_id']} "
                            f"権利主体={violation['party_ids']} "
                            f"共有区間={violation['from']}"
                            f"..{violation['to']}")
                    new_end = (end + timedelta(days=1)) if end \
                        else date(9999, 12, 31)
                    conflicts = db.execute(
                        """SELECT mc.contract_code AS code
                           FROM management_contract_units cu2
                           JOIN management_contracts mc
                             ON mc.tenant_id=cu2.tenant_id
                             AND mc.id=cu2.management_contract_id
                           WHERE cu2.tenant_id=? AND cu2.unit_id=?
                             AND mc.id<>? AND mc.status='ACTIVE'
                             AND cu2.valid_from < ?
                             AND ? < COALESCE(
                                 DATE_ADD(cu2.valid_to,
                                          INTERVAL 1 DAY),
                                 '9999-12-31')""",
                        (TENANT_ID, int(cu["unit_id"]),
                         contract_entity_id, new_end,
                         start)).fetchall()
                    if conflicts:
                        raise _PostingFailure(
                            "E-COVERAGE-DUP", contract_row["id"],
                            "被覆唯一性の事務内再校验に違反しました"
                            f"（unit_id={cu['unit_id']} が "
                            f"{conflicts[0]['code']} と同日に重叠します）")
            # Spec 5.3 third checkpoint + 5.1: inside the posting
            # transaction, re-run the merged-set validation for every
            # unit this job touches with SHARE rows, on the newest
            # state; any violation rolls the whole transaction back.
            for unit_id in sorted(share_units):
                db.execute(
                    """SELECT id FROM units
                       WHERE tenant_id=? AND id=? FOR UPDATE""",
                    (TENANT_ID, unit_id)).fetchone()
                entries = [{
                    "party": share["party_id"],
                    "num": share["share_numerator"],
                    "den": share["share_denominator"],
                    "from": share["valid_from"],
                    "to": share["valid_to"],
                    "ref": share["id"],
                } for share in db.execute(
                    """SELECT * FROM ownership_shares
                       WHERE tenant_id=? AND unit_id=?
                       ORDER BY valid_from, id""",
                    (TENANT_ID, unit_id)).fetchall()]
                overlaps, segments = _share_segments(entries)
                bad_segment = next(
                    (seg for seg in segments
                     if sum(seg[2].values()) != 1), None)
                if overlaps or bad_segment is not None:
                    raise _PostingFailure(
                        "E-VALUE", None,
                        "提交事务内の持分合併集合校验に違反しました"
                        f"（unit {unit_id}）")
            touched_units |= share_units
            for unit_id in sorted(touched_units):
                derive_unit_mirror(db, actor, unit_id)
            total = registered + idempotent + restored
            receipt_id = insert_append(db, actor, "posting_receipts", {
                "job_id": job_id,
                "execution_id": attempt["execution_id"],
                "registered_count": registered,
                "idempotent_count": idempotent,
                "restored_count": restored,
                "total_count": total,
                "control_totals": job["declared_totals"],
                "committed_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
            })
            for row in candidates:
                insert_append(db, actor, "import_evidence_archive", {
                    "job_id": job_id,
                    "file_seq": row["file_seq"],
                    "sheet_kind": row["sheet_kind"],
                    "row_no": row["row_no"],
                    "staging_row_id": row["id"],
                    "raw_payload": row["raw_payload"],
                    "payload_hash": row["payload_hash"],
                    "target_entity_type": row["target_entity_type"],
                    "target_entity_id": row["target_entity_id"],
                    "disposition_record": _canonical({
                        "disposition": row["disposition"],
                        "row_status": row["row_status"],
                        "receipt_id": receipt_id,
                    }),
                    "archived_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                })
            update(db, actor, "job_executions", attempt, {
                "status": "SUCCEEDED",
                "finished_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
                "progress_done": total,
                "progress_total": total,
                "result_summary": _canonical({
                    "registered": registered, "idempotent": idempotent,
                    "restored": restored, "receipt_id": receipt_id}),
            })
            transition_job(db, actor, job, "POSTED")
            audit106(db, actor, "g106.jobs.posted",
                     "onboarding_import_jobs", job_id,
                     ref=attempt["execution_id"])
            # B6 module D (F-B5-1): terminal qualification re-read
            # for contract rows -- locking re-read of the contract
            # parties and of the shares behind the share gate, after
            # all landing writes, before COMMIT.
            for contract_entity_id, contract_row, _is_new \
                    in posted_contracts.values():
                contract = get(db, "management_contracts",
                               contract_entity_id, lock=True)
                _terminal_reread_contract(db, contract_row, contract)
            return {"job": present(job_or_404(db, job_id)),
                    "receipt_id": receipt_id,
                    "registered": registered, "idempotent": idempotent,
                    "restored": restored, "total": total}
        try:
            return write(posting)
        except _ApprovalExpiredInTxn:
            # The posting transaction rolled back in full (nothing
            # was submitted). Commit the expiry as its own step.
            def expire_op(db):
                job = job_or_404(db, job_id, lock=True)
                attempt = get(db, "job_executions", attempt_id,
                              lock=True)
                update(db, actor, "job_executions", attempt, {
                    "status": "FAILED",
                    "finished_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                    "error_detail": "E-APPROVAL-EXPIRED",
                })
                if job["status"] in ("APPROVED", "POSTING"):
                    transition_job(
                        db, actor, job, "APPROVAL_EXPIRED",
                        note="M-059 in-transaction recheck mismatch")
                audit106(db, actor, "g106.jobs.post_expired",
                         "onboarding_import_jobs", job_id,
                         result="FAILED", ref="E-APPROVAL-EXPIRED")
                return present(job_or_404(db, job_id))
            write(expire_op)
            raise HTTPException(
                409, "E-APPROVAL-EXPIRED: 開始時再照合 (M-059) で "
                     "承認包との不一致を検出しました")
        except _DupRoot as dup:
            # The posting transaction has rolled back in full. Record
            # the conflict, fail the attempt and leave the job
            # POST_FAILED (the confirmed-rollback path of spec 2.3).
            def fail_op(db):
                job = job_or_404(db, job_id, lock=True)
                attempt = get(db, "job_executions", attempt_id, lock=True)
                insert_append(db, actor, "import_errors", {
                    "job_id": job_id,
                    "staging_row_id": dup.staging_row_id,
                    "error_code": "E-DUP-ROOT",
                    "severity": "ERROR",
                    "message": ("同一来源身份に異なる payload が提示"
                                "されました"),
                    "detail": _canonical(
                        {"source_identity_key": dup.source_identity_key}),
                })
                update(db, actor, "job_executions", attempt, {
                    "status": "FAILED",
                    "finished_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                    "error_detail": "E-DUP-ROOT",
                })
                if job["status"] in ("APPROVED", "POSTING"):
                    transition_job(db, actor, job, "POST_FAILED",
                                   note="E-DUP-ROOT rollback confirmed")
                audit106(db, actor, "g106.jobs.post_failed",
                         "onboarding_import_jobs", job_id,
                         result="FAILED", ref="E-DUP-ROOT")
                return present(job_or_404(db, job_id))
            write(fail_op)
            raise HTTPException(
                409, f"E-DUP-ROOT: {dup.source_identity_key}")
        except _PostingFailure as failure:
            # Same confirmed-rollback path as E-DUP-ROOT: the posting
            # transaction has rolled back in full; record the reason,
            # fail the attempt and leave the job POST_FAILED.
            def fail_op2(db):
                job = job_or_404(db, job_id, lock=True)
                attempt = get(db, "job_executions", attempt_id,
                              lock=True)
                insert_append(db, actor, "import_errors", {
                    "job_id": job_id,
                    "staging_row_id": failure.staging_row_id,
                    "error_code": failure.error_code,
                    "severity": "ERROR",
                    "message": failure.message,
                    "detail": None,
                })
                update(db, actor, "job_executions", attempt, {
                    "status": "FAILED",
                    "finished_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                    "error_detail": failure.error_code,
                })
                if job["status"] in ("APPROVED", "POSTING"):
                    transition_job(db, actor, job, "POST_FAILED",
                                   note=failure.error_code
                                   + " rollback confirmed")
                audit106(db, actor, "g106.jobs.post_failed",
                         "onboarding_import_jobs", job_id,
                         result="FAILED", ref=failure.error_code)
                return present(job_or_404(db, job_id))
            write(fail_op2)
            raise HTTPException(409, failure.message)

    # -- post-unknown resolution protocol (spec 2.4) -------------------------
    @router.post("/jobs/{job_id}/resolve-post-unknown",
                 dependencies=[Depends(g106_write)])
    def resolve_post_unknown(job_id: int, actor=Depends(require_actor)):
        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            if job["status"] != "POST_UNKNOWN":
                # An established POSTED (or any other state) is never
                # overwritten by the recovery program.
                return {"result": "not_applicable",
                        "job_status": job["status"]}
            idempotency_key = (f"{job['job_code']}:"
                               f"{job['approval_package_hash']}")
            attempts = attempts_of(db, idempotency_key)
            attempt = attempts[-1] if attempts else None
            # Termination proof, part 1: the execution record must be
            # in a final state.
            proof_record_final = (
                attempt is not None
                and attempt["status"] in EXECUTION_FINAL_STATES)
            # Termination proof, part 2: no live DB transaction under
            # the execution's worker connection may still exist.
            proof_no_live_trx = False
            if attempt is not None and attempt["worker_connection_id"]:
                try:
                    live = db.execute(
                        """SELECT COUNT(*) AS n
                           FROM information_schema.innodb_trx
                           WHERE trx_mysql_thread_id=?""",
                        (attempt["worker_connection_id"],)).fetchone()["n"]
                    proof_no_live_trx = int(live) == 0
                except OperationalError:
                    # innodb_trx visibility needs the PROCESS
                    # privilege; without it the termination proof
                    # cannot be established, so the protocol stays
                    # fail-closed (proof_pending), never a 500.
                    proof_no_live_trx = False
            elif attempt is not None:
                proof_no_live_trx = True
            if not (proof_record_final and proof_no_live_trx):
                audit106(db, actor, "g106.jobs.post_unknown_proof_pending",
                         "onboarding_import_jobs", job_id,
                         result="PENDING",
                         note="termination proof not established; "
                              "no automatic retry")
                return {"result": "proof_pending",
                        "job_status": "POST_UNKNOWN"}
            receipt = db.execute(
                """SELECT * FROM posting_receipts
                   WHERE tenant_id=? AND execution_id=?""",
                (TENANT_ID, attempt["execution_id"])).fetchone()
            roots = db.execute(
                """SELECT COUNT(*) AS n FROM master_source_registry
                   WHERE tenant_id=? AND job_id=?""",
                (TENANT_ID, job_id)).fetchone()["n"]
            archived = db.execute(
                """SELECT COUNT(*) AS n FROM import_evidence_archive
                   WHERE tenant_id=? AND job_id=?""",
                (TENANT_ID, job_id)).fetchone()["n"]
            candidates = db.execute(
                """SELECT COUNT(*) AS n FROM import_staging_rows
                   WHERE tenant_id=? AND job_id=? AND candidate_flag=1""",
                (TENANT_ID, job_id)).fetchone()["n"]
            if receipt is not None:
                counts_match = (
                    int(receipt["total_count"]) == int(candidates)
                    and _loads(receipt["control_totals"])
                    == _loads(job["declared_totals"]))
                if counts_match:
                    update(db, actor, "onboarding_import_jobs", job, {
                        "status": "POSTED",
                        "posted_by": receipt["created_by"],
                        "posting_generation":
                            job["posting_generation"] + 1,
                    })
                    audit106(db, actor, "g106.jobs.post_unknown_resolved",
                             "onboarding_import_jobs", job_id,
                             ref="COMMITTED")
                    return {"result": "COMMITTED", "job_status": "POSTED"}
            elif int(roots) == 0 and int(archived) == 0:
                update(db, actor, "onboarding_import_jobs", job, {
                    "status": "POST_FAILED",
                    "posting_generation": job["posting_generation"] + 1,
                    "result_summary": _canonical(
                        {"post_unknown_resolution": "ROLLED_BACK"}),
                })
                audit106(db, actor, "g106.jobs.post_unknown_resolved",
                         "onboarding_import_jobs", job_id,
                         ref="ROLLED_BACK")
                return {"result": "ROLLED_BACK",
                        "job_status": "POST_FAILED"}
            # Judgement impossible: stay POST_UNKNOWN and escalate via
            # audit + result_summary (operation_cases is B6 scope).
            update(db, actor, "onboarding_import_jobs", job, {
                "result_summary": _canonical({
                    "post_unknown_escalation": True,
                    "receipt_present": receipt is not None,
                    "roots": int(roots), "archived": int(archived)}),
            })
            audit106(db, actor, "g106.jobs.post_unknown_escalated",
                     "onboarding_import_jobs", job_id, result="PENDING",
                     note="judgement impossible; operator escalation")
            # B6-C-4 connection point: the undetermined POST_UNKNOWN
            # spawns its POST_UNKNOWN case (idempotent while open).
            ensure_case(
                db, actor, code_base=f"PU-{job_id}",
                case_type="POST_UNKNOWN",
                ref_type="onboarding_import_jobs", ref_id=job_id,
                owner=job["requested_by"] or actor.user_id,
                due=(datetime.utcnow() + timedelta(days=14)).date()
                    .isoformat(),
                impact="BLOCKING")
            return {"result": "undetermined", "job_status": "POST_UNKNOWN"}
        return write(operation)

    # -- migration obligation notes (M-032 closure linkage) ----------
    @router.post("/obligation-notes/try-close",
                 dependencies=[Depends(g106_write)])
    def try_close_obligation_note(payload: dict,
                                  actor=Depends(require_actor)):
        values = body_of(payload, ("note_id",), required=("note_id",))
        if not _is_int(values["note_id"]):
            invalid("note_id は整数で指定してください")

        def operation(db):
            closed = try_close_obligation_notes(
                db, actor, [int(values["note_id"])])
            note = get(db, "migration_obligation_notes",
                       int(values["note_id"]))
            return {"note_id": int(note["id"]),
                    "closed": int(note["id"]) in closed
                              or note["closed_at"] is not None,
                    "status": note["status"],
                    "domain_record_type": note["domain_record_type"],
                    "domain_record_id": note["domain_record_id"]}
        return write(operation)

    @router.get("/obligation-notes/{note_id}",
                dependencies=[Depends(g106_read)])
    def get_obligation_note(note_id: int, actor=Depends(require_actor)):
        def operation(db):
            return present(get(db, "migration_obligation_notes",
                               note_id))
        return write(operation)

    # -- completeness declaration (spec 7.6, B4) -------------------------
    @router.post("/jobs/{job_id}/completeness-declaration",
                 dependencies=[Depends(g106_write)])
    def register_completeness_declaration(job_id: int, payload: dict,
                                          actor=Depends(require_actor)):
        values = body_of(payload, ("declarations", "declared_by_key",
                                   "approved_by_key"),
                         required=("declarations",))
        declarations = values["declarations"]
        if not isinstance(declarations, list) or not declarations:
            invalid("declarations は 1 件以上の配列で指定してください")
        for entry in declarations:
            if not isinstance(entry, dict) \
                    or not entry.get("contract_key") \
                    or entry.get("status") not in (
                        "ITEMS_DECLARED", "ZERO_BALANCE_CONFIRMED",
                        "UNKNOWN"):
                invalid("各申告には contract_key と状態"
                        "（ITEMS_DECLARED／ZERO_BALANCE_CONFIRMED／"
                        "UNKNOWN）が必須です")

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            lock_namespace(db, job)
            if job["track"] != "OPENING":
                raise HTTPException(
                    422, "E-TRACK-MIX: 完整性申告は OPENING job "
                         "専用です")
            declared_by = resolve_user_id(
                db, values.get("declared_by_key")) or actor.user_id
            approved_by = resolve_user_id(
                db, values.get("approved_by_key")) or actor.user_id
            record = {
                "contracts": [
                    {"contract_key": entry["contract_key"],
                     "status": entry["status"]}
                    for entry in declarations],
                "declared_by": declared_by,
                "approved_by": approved_by,
                "declared_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S"),
            }
            fresh = get(db, "onboarding_import_jobs", job_id)
            update(db, actor, "onboarding_import_jobs", fresh, {
                "completeness_declaration": _canonical(record)})
            audit106(db, actor, "g106.jobs.completeness_declaration",
                     "onboarding_import_jobs", job_id,
                     note=f"contracts:{len(declarations)}")
            return {"job_id": job_id, "declaration": record}
        return write(operation)

    # -- templates (spec 3.1) -------------------------------------------
    template_write = require_roles("manager", "hq_finance", "executive")

    @router.post("/templates", status_code=201,
                 dependencies=[Depends(template_write)])
    def create_template(payload: dict, actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("template_code", "template_version", "sheet_kinds",
             "dictionary", "description"),
            required=("template_code", "template_version"))
        _check_str(values["template_code"], "template_code", 32)
        _check_str(str(values["template_version"]), "template_version", 32)
        if values.get("sheet_kinds") is not None \
                and not isinstance(values["sheet_kinds"], dict):
            invalid("sheet_kinds はオブジェクトで指定してください")
        if values.get("dictionary") is not None \
                and not isinstance(values["dictionary"], dict):
            invalid("dictionary はオブジェクトで指定してください")

        def operation(db):
            template_id = insert(db, actor, "import_templates", {
                "template_code": values["template_code"],
                "template_version": str(values["template_version"]),
                "eligibility": "ELIGIBLE",
                "sheet_kinds": (_canonical(values["sheet_kinds"])
                                if values.get("sheet_kinds") is not None
                                else None),
                "dictionary": (_canonical(values["dictionary"])
                               if values.get("dictionary") is not None
                               else None),
                "description": values.get("description"),
            })
            audit106(db, actor, "g106.templates.create",
                     "import_templates", template_id,
                     ref=values["template_code"])
            return present(get(db, "import_templates", template_id))
        return write(operation)

    @router.get("/templates", dependencies=[Depends(g106_read)])
    def list_templates(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM import_templates
                   WHERE tenant_id=? ORDER BY id""",
                (TENANT_ID,)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    @router.post("/templates/{template_id}/withdraw",
                 dependencies=[Depends(executive)])
    def withdraw_template(template_id: int, actor=Depends(require_actor)):
        def operation(db):
            template = get(db, "import_templates", template_id, lock=True)
            if template["eligibility"] != "ELIGIBLE":
                conflict("E-TRANSITION: WITHDRAWN 化できるのは "
                         "ELIGIBLE の模板のみです")
            update(db, actor, "import_templates", template,
                   {"eligibility": "WITHDRAWN"})
            audit106(db, actor, "g106.templates.withdraw",
                     "import_templates", template_id)
            return present(get(db, "import_templates", template_id))
        return write(operation)

    def find_template(db, template_code, template_version):
        return db.execute(
            """SELECT * FROM import_templates
               WHERE tenant_id=? AND template_code=?
                 AND template_version=?""",
            (TENANT_ID, template_code, str(template_version))).fetchone()

    # -- mapping profiles (spec 3.2) --------------------------------------
    @router.post("/mapping-profiles", status_code=201,
                 dependencies=[Depends(template_write)])
    def create_mapping_profile(payload: dict,
                               actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("profile_code", "template_code", "template_version",
             "mapping"),
            required=("profile_code", "template_code",
                      "template_version", "mapping"))
        _check_str(values["profile_code"], "profile_code", 32)
        if not isinstance(values["mapping"], dict):
            invalid("mapping はオブジェクトで指定してください")

        def operation(db):
            latest = db.execute(
                """SELECT COALESCE(MAX(version), 0) AS max_version
                   FROM mapping_profiles
                   WHERE tenant_id=? AND profile_code=? FOR UPDATE""",
                (TENANT_ID, values["profile_code"])).fetchone()
            new_version = int(latest["max_version"]) + 1
            db.execute(
                """UPDATE mapping_profiles SET status='SUPERSEDED'
                   WHERE tenant_id=? AND profile_code=?
                     AND status='ACTIVE'""",
                (TENANT_ID, values["profile_code"]))
            profile_id = insert(db, actor, "mapping_profiles", {
                "profile_code": values["profile_code"],
                "template_code": values["template_code"],
                "template_version": str(values["template_version"]),
                "mapping": _canonical(values["mapping"]),
                "version": new_version,
                "status": "ACTIVE",
            })
            audit106(db, actor, "g106.mapping_profiles.create",
                     "mapping_profiles", profile_id,
                     ref=f"{values['profile_code']} v{new_version}")
            return present(get(db, "mapping_profiles", profile_id))
        return write(operation)

    @router.get("/mapping-profiles", dependencies=[Depends(g106_read)])
    def list_mapping_profiles(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM mapping_profiles
                   WHERE tenant_id=? ORDER BY profile_code, version""",
                (TENANT_ID,)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    # -- file intake (spec 3.3 / 3.4 / 3.7) --------------------------------
    FILE_SIZE_LIMIT = 20 * 1024 * 1024
    UNCOMPRESSED_LIMIT = 200 * 1024 * 1024
    TOTAL_CELLS_LIMIT = 2_000_000
    SHEET_ROWS_LIMIT = 50_000
    CELL_TEXT_LIMIT = 32_000
    SHEET_COUNT_LIMIT = 32
    CSV_WHITELIST = ({"M1", "M2", "M3", "M4", "M5", "M6"}
                     | {"M5U", "M6P", "M7", "M8"}
                     | {f"F{i}" for i in range(1, 12)})
    PARSEABLE_KINDS = {"M1", "M2", "M3", "M4",
                       "M5", "M5U", "M6", "M6P", "M7", "M8"} \
        | {f"F{i}" for i in range(1, 12)}

    def parse_xlsx(content):
        """Two-pass openpyxl read. Returns (meta, sheets, limits) where
        sheets is {sheet_kind: [{source_col: raw value}]} with formula
        cells preserved as {'formula': ..., 'cached': ...}; limits is
        a list of exceeded resource-limit labels."""
        import openpyxl
        limits = []
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            total_uncompressed = 0
            for info in archive.infolist():
                name = info.filename
                if name.startswith("/") or ".." in name.split("/"):
                    raise ValueError("E-TEMPLATE: ZIP のパスが不正です")
                if name.lower().endswith(
                        (".zip", ".gz", ".bz2", ".xz", ".7z", ".rar")):
                    raise ValueError(
                        "E-TEMPLATE: 嵌套压缩は受付できません")
                total_uncompressed += info.file_size
            if total_uncompressed > UNCOMPRESSED_LIMIT:
                limits.append("uncompressed_total")
        book_formula = openpyxl.load_workbook(
            io.BytesIO(content), data_only=False, read_only=True)
        book_cached = openpyxl.load_workbook(
            io.BytesIO(content), data_only=True, read_only=True)
        datemode = book_formula.epoch.year if book_formula.epoch else 1900
        datemode = 1 if datemode == 1904 else 0
        sheet_names = book_formula.sheetnames
        if len(sheet_names) > SHEET_COUNT_LIMIT:
            limits.append("sheet_count")
        meta = {}
        sheets = {}
        total_cells = 0
        for name in sheet_names:
            ws_formula = book_formula[name]
            ws_cached = book_cached[name]
            cached_rows = {}
            for row in ws_cached.iter_rows():
                cached_rows[row[0].row] = {
                    cell.column: cell.value for cell in row}
            parsed_rows = []
            for row in ws_formula.iter_rows():
                values = {}
                for cell in row:
                    total_cells += 1
                    value = cell.value
                    if isinstance(value, str) \
                            and len(value) > CELL_TEXT_LIMIT:
                        limits.append("cell_text")
                    if cell.data_type == "f":
                        cached_value = cached_rows.get(cell.row, {}).get(
                            cell.column)
                        values[cell.column] = {
                            "formula": value, "cached": cached_value}
                    else:
                        values[cell.column] = value
                parsed_rows.append(values)
                if len(parsed_rows) > SHEET_ROWS_LIMIT + 1:
                    limits.append("sheet_rows")
            if name == "__meta":
                for values in parsed_rows:
                    key = values.get(1)
                    if key in ("template_code", "template_version"):
                        meta[str(key)] = values.get(2)
                continue
            header = parsed_rows[0] if parsed_rows else {}
            columns = {col: header[col] for col in header
                       if header[col] is not None}
            data_rows = []
            for values in parsed_rows[1:]:
                record = {}
                for col, col_name in columns.items():
                    if col in values:
                        record[str(col_name)] = values[col]
                if any(v is not None and v != "" for v in record.values()):
                    data_rows.append(record)
            sheets[name] = data_rows
        if total_cells > TOTAL_CELLS_LIMIT:
            limits.append("total_cells")
        return meta, sheets, limits, datemode

    def parse_csv(content, manifest):
        text = content.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text))
        all_rows = list(reader)
        if not all_rows:
            return [], []
        header = all_rows[0]
        limits = []
        if len(all_rows) - 1 > SHEET_ROWS_LIMIT:
            limits.append("sheet_rows")
        records = []
        for raw_row in all_rows[1:]:
            record = {}
            for idx, col_name in enumerate(header):
                value = raw_row[idx] if idx < len(raw_row) else None
                if isinstance(value, str) and len(value) > CELL_TEXT_LIMIT:
                    limits.append("cell_text")
                record[col_name] = value
            if any(v not in (None, "") for v in record.values()):
                records.append(record)
        if manifest.get("product_generated"):
            for record in records:
                for col_name, value in list(record.items()):
                    if isinstance(value, str) and value.startswith("'"):
                        record[col_name] = value[1:]
        return records, limits

    def fail_job_parse(db, actor, job, code, message, detail=None):
        if job["status"] != "PARSE_FAILED":
            if job["status"] == "RECEIVED":
                transition_job(db, actor, job, "PARSING")
            transition_job(db, actor, job, "PARSE_FAILED",
                           note=code)
        record_import_error(db, actor, job["id"], None, code, "ERROR",
                            message, detail)

    @router.post("/jobs/{job_id}/files",
                 dependencies=[Depends(g106_write)])
    def upload_job_file(job_id: int, file: UploadFile = File(...),
                        manifest: str = Form(None),
                        actor=Depends(require_actor)):
        content = file.file.read()
        filename = file.filename or "upload"
        size = len(content)
        digest = hashlib.sha256(content).hexdigest()
        manifest_data = None
        if manifest:
            try:
                manifest_data = json.loads(manifest)
            except ValueError:
                invalid("manifest が JSON ではありません")

        # Phase 1: state + duplicate gate, file registration.
        def phase1(db):
            job = job_or_404(db, job_id, lock=True)
            if job["status"] not in ("RECEIVED", "PARSE_FAILED",
                                     "VALIDATING"):
                conflict("E-FILE-STATE: 受付可能な job 状態では"
                         "ありません")
            existing = db.execute(
                """SELECT sf.id AS file_id FROM stored_files sf
                   JOIN file_links fl ON fl.tenant_id=sf.tenant_id
                     AND fl.file_id=sf.id
                     AND fl.entity_type='IMPORT_JOB'
                   WHERE sf.tenant_id=? AND sf.sha256=?
                   ORDER BY fl.id LIMIT 1""",
                (TENANT_ID, digest)).fetchone()
            if existing is not None:
                link = db.execute(
                    """SELECT entity_id FROM file_links
                       WHERE tenant_id=? AND file_id=?
                         AND entity_type='IMPORT_JOB' LIMIT 1""",
                    (TENANT_ID, existing["file_id"])).fetchone()
                return {"duplicate": True,
                        "existing_job_id": link["entity_id"],
                        "file_id": existing["file_id"]}
            seq_row = db.execute(
                """SELECT COUNT(*) AS n FROM file_links
                   WHERE tenant_id=? AND entity_type='IMPORT_JOB'
                     AND entity_id=?""",
                (TENANT_ID, job_id)).fetchone()
            file_seq = int(seq_row["n"]) + 1
            storage_dir = os.environ.get("ATTACHMENT_STORAGE_DIR") \
                or "/app/attachments"
            storage_key = (f"g106-imports/{job_id}/{file_seq}-"
                           f"{uuid.uuid4().hex[:8]}-"
                           f"{os.path.basename(filename)}")
            target = os.path.join(storage_dir, storage_key)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(content)
            mime = ("application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet"
                    if filename.lower().endswith(".xlsx")
                    else "text/csv")
            file_id = insert(db, actor, "stored_files", {
                "storage_key": storage_key,
                "original_name": filename[:255],
                "mime_type": mime,
                "size_bytes": size,
                "sha256": digest,
                "uploaded_by": actor.user_id,
                "status": "ACTIVE",
            })
            insert(db, actor, "file_links", {
                "file_id": file_id,
                "entity_type": "IMPORT_JOB",
                "entity_id": job_id,
                "link_role": "EVIDENCE",
                "visibility_class": "INTERNAL",
                "linked_by": actor.user_id,
            })
            audit106(db, actor, "g106.jobs.file_received",
                     "onboarding_import_jobs", job_id,
                     ref=f"file_seq={file_seq} sha256={digest[:12]}")
            return {"duplicate": False, "file_id": file_id,
                    "file_seq": file_seq}
        phase1_result = write(phase1)
        if phase1_result["duplicate"]:
            return {"duplicate": True,
                    "existing_job_id": phase1_result["existing_job_id"],
                    "file_id": phase1_result["file_id"]}
        file_seq = phase1_result["file_seq"]

        # Phase 2: parse (no DB writes).
        lower = filename.lower()
        parse_error = None
        sheets = {}
        datemode = 0
        template_ref = {}
        if size > FILE_SIZE_LIMIT:
            parse_error = ("E-RESOURCE", "file size が上限を超えています",
                           {"limit": "file_size"})
        elif lower.endswith(".xlsx"):
            try:
                meta, sheets, limits, datemode = parse_xlsx(content)
            except ValueError as error:
                parse_error = ("E-TEMPLATE", str(error), None)
            except Exception as error:  # unreadable workbook
                parse_error = ("E-TEMPLATE",
                               f"xlsx を解析できません: {error}", None)
            else:
                if limits:
                    parse_error = ("E-RESOURCE",
                                   "資源上限を超えています",
                                   {"limits": sorted(set(limits))})
                elif not meta.get("template_code") \
                        or meta.get("template_version") is None:
                    parse_error = ("E-TEMPLATE",
                                   "__meta の template_code / "
                                   "template_version がありません", None)
                else:
                    template_ref = {
                        "template_code": str(meta["template_code"]),
                        "template_version": str(meta["template_version"]),
                    }
                    for kind in sheets:
                        if kind not in CSV_WHITELIST:
                            parse_error = (
                                "E-TEMPLATE",
                                f"sheet 種別 {kind} は白名单外です", None)
                            break
                        if kind not in PARSEABLE_KINDS:
                            parse_error = (
                                "E-TEMPLATE",
                                f"sheet 種別 {kind} は本批未対応です", None)
                            break
        elif lower.endswith(".csv"):
            if manifest_data is None:
                parse_error = ("E-TEMPLATE",
                               "CSV には manifest が必須です", None)
            elif not manifest_data.get("template_code") \
                    or manifest_data.get("template_version") is None \
                    or not manifest_data.get("sheet_kind"):
                parse_error = ("E-TEMPLATE",
                               "manifest の template_code / "
                               "template_version / sheet_kind が"
                               "ありません", None)
            elif manifest_data["sheet_kind"] not in CSV_WHITELIST:
                return {"job_id": job_id, "file_seq": file_seq,
                        "accepted": False, "error_code": "E-TEMPLATE",
                        "detail": "sheet_kind が白名单外のため不受付です"}
            elif manifest_data["sheet_kind"] not in PARSEABLE_KINDS:
                return {"job_id": job_id, "file_seq": file_seq,
                        "accepted": False, "error_code": "E-TEMPLATE",
                        "detail": "sheet_kind は本批未対応です"}
            else:
                template_ref = {
                    "template_code": str(manifest_data["template_code"]),
                    "template_version":
                        str(manifest_data["template_version"]),
                }
                try:
                    records, limits = parse_csv(content, manifest_data)
                except (UnicodeDecodeError, csv.Error) as error:
                    parse_error = ("E-TEMPLATE",
                                   f"CSV を解析できません: {error}", None)
                else:
                    if limits:
                        parse_error = ("E-RESOURCE",
                                       "資源上限を超えています",
                                       {"limits": sorted(set(limits))})
                    else:
                        sheets = {manifest_data["sheet_kind"]: records}
        else:
            parse_error = ("E-TEMPLATE",
                           "受付できるのは .xlsx と白名单 .csv のみです",
                           None)

        # Phase 3: template eligibility, staging rows, validation.
        def phase3(db):
            job = job_or_404(db, job_id, lock=True)
            if parse_error is not None:
                code, message, detail = parse_error
                fail_job_parse(db, actor, job, code, message, detail)
                return {"job_id": job_id, "file_seq": file_seq,
                        "job_status": "PARSE_FAILED",
                        "error_code": code}
            template = find_template(db, template_ref["template_code"],
                                     template_ref["template_version"])
            if template is None or template["eligibility"] != "ELIGIBLE":
                fail_job_parse(
                    db, actor, job, "E-TEMPLATE",
                    "模板が存在しないか WITHDRAWN です",
                    {"template_code": template_ref["template_code"],
                     "template_version":
                         template_ref["template_version"]})
                return {"job_id": job_id, "file_seq": file_seq,
                        "job_status": "PARSE_FAILED",
                        "error_code": "E-TEMPLATE"}
            if job["status"] == "RECEIVED":
                transition_job(db, actor, job, "PARSING")
            sheet_kinds = _loads(template["sheet_kinds"]) or {}
            for kind in sheets:
                is_opening_kind = kind.startswith("F")
                if (job["track"] == "OPENING") != is_opening_kind:
                    fail_job_parse(
                        db, actor, job, "E-TRACK-MIX",
                        "job の track と sheet 種別が一致しません"
                        "（OPENING job は F 行のみ、MASTER job は "
                        "M 行のみ受付できます）",
                        {"sheet_kind": kind, "track": job["track"]})
                    return {"job_id": job_id, "file_seq": file_seq,
                            "job_status": "PARSE_FAILED",
                            "error_code": "E-TRACK-MIX"}
            created_rows = 0
            for kind, records in sheets.items():
                category = sheet_kinds.get(kind) or KIND_CATEGORY[kind]
                mapping = job_mapping(db, job, kind)
                key_column = KEY_COLUMNS[kind]
                for index, record in enumerate(records, start=1):
                    source_key = record.get(key_column)
                    if source_key is not None:
                        source_key = str(source_key)
                    if not source_key and kind == "M4":
                        source_key = "{}+{}+{}".format(
                            record.get("部屋キー"), record.get("所有者キー"),
                            record.get("効力開始日"))
                    if not source_key and kind in ("M5U", "M6P"):
                        mapped = {}
                        for source_col, value in record.items():
                            mapped[mapping.get(
                                source_col, source_col)] = value
                        if kind == "M5U":
                            source_key = "{}+{}+{}".format(
                                mapped.get("contract_key"),
                                mapped.get("unit_key"),
                                mapped.get("valid_from"))
                        else:
                            source_key = "{}+{}+{}+{}".format(
                                mapped.get("lease_key"),
                                mapped.get("party_role"),
                                mapped.get("party_key"),
                                mapped.get("valid_from"))
                    insert(db, actor, "import_staging_rows", {
                        "job_id": job_id,
                        "file_seq": file_seq,
                        "sheet_kind": kind,
                        "row_no": index,
                        "source_record_key": source_key or "",
                        "object_category": category,
                        "raw_payload": _canonical(record),
                        "normalized_payload": _canonical(record),
                        "payload_hash": _payload_hash(record),
                        "row_status": "RECEIVED",
                        "candidate_flag": 0,
                    })
                    created_rows += 1
            transition_job(db, actor, job, "VALIDATING")
            summary = validate_job_rows(db, actor, job, template)
            transition_job(db, actor, job, "VALIDATION_DONE")
            record_validation_kind(db, actor, job)
            audit106(db, actor, "g106.jobs.file_validated",
                     "onboarding_import_jobs", job_id,
                     ref=f"rows={created_rows}")
            return {"job_id": job_id, "file_seq": file_seq,
                    "job_status": "VALIDATION_DONE",
                    "rows_created": created_rows,
                    "validation": summary}
        return write(phase3)

    # Spec 9.3: hq_finance may run validation as a PRECHECK, so the
    # validate endpoint admits it alongside the writing roles; the
    # distinction is recorded by record_validation_kind and an
    # hq_finance run never creates the VALIDATED state.
    validate_roles = require_roles("manager", "executive",
                                   "hq_finance")

    @router.post("/jobs/{job_id}/validate",
                 dependencies=[Depends(validate_roles)])
    def revalidate_job(job_id: int, actor=Depends(require_actor)):
        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            lock_namespace(db, job)
            if job["status"] not in ("VALIDATION_DONE", "VALIDATING",
                                     "PARSE_FAILED"):
                conflict("E-FILE-STATE: 再校验できる job 状態では"
                         "ありません")
            template = find_template(db, job["template_code"],
                                     job["template_version"])
            summary = validate_job_rows(db, actor, job, template)
            kind = record_validation_kind(db, actor, job)
            audit106(db, actor, "g106.jobs.revalidate",
                     "onboarding_import_jobs", job_id)
            return {"job_id": job_id, "validation": summary,
                    "validation_kind": kind}
        return write(operation)

    # -- share gate evaluation (spec 5.3) -----------------------------------
    @router.post("/share-gate/evaluate",
                 dependencies=[Depends(g106_write)])
    def evaluate_share_gate(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("unit_id", "start_date", "end_date"),
                         required=("unit_id", "start_date"))
        if not _is_int(values["unit_id"]):
            invalid("unit_id は整数で指定してください")
        try:
            start = date.fromisoformat(str(values["start_date"])[:10])
            end = (date.fromisoformat(str(values["end_date"])[:10])
                   if values.get("end_date") else None)
        except ValueError:
            invalid("日付が正しくありません")

        def operation(db):
            unit = db.execute(
                "SELECT id, owner_party_id FROM units WHERE tenant_id=? AND id=?",
                (TENANT_ID, values["unit_id"])).fetchone()
            if unit is None:
                raise HTTPException(404, "対象データが見つかりません")
            violations = share_gate_violations(
                db, TENANT_ID, values["unit_id"], start, end)
            # A revoked unit or holder blocks the share gate for this period.
            revoked_parties = db.execute(
                """SELECT DISTINCT p.id FROM ownership_shares s
                   JOIN parties p ON p.tenant_id=s.tenant_id AND p.id=s.party_id
                   WHERE s.tenant_id=? AND s.unit_id=?
                     AND p.registration_revoked_at IS NOT NULL
                     AND (s.valid_to IS NULL OR s.valid_to>?)
                     AND (? IS NULL OR s.valid_from<=?)
                   ORDER BY p.id""",
                (TENANT_ID, values["unit_id"], start, end, end)).fetchall()
            revoked_party_ids = {row["id"] for row in revoked_parties}
            owner_id = unit["owner_party_id"]
            if owner_id is not None and entity_revoked(db, "parties", owner_id):
                revoked_party_ids.add(owner_id)
            if entity_revoked(db, "units", values["unit_id"]) or revoked_party_ids:
                violations.append({"reason": "E-REVOKED-ENTITY",
                                   "unit_id": values["unit_id"],
                                   "party_ids": sorted(revoked_party_ids)})
            return {"allowed": not violations, "violations": violations}
        return write(operation)

    # -- reconciliation and first-month gate (spec section 10) -------------
    def d_row_amount(row):
        payload = _loads(row["normalized_payload"]) or {}
        category = row["object_category"]
        if category == "OPENING_BALANCE":
            return int(payload.get("proven_amount") or 0)
        if category == "DEPOSIT_HELD":
            return (int(payload.get("received_amount") or 0)
                    - int(payload.get("refunded_amount") or 0)
                    - int(payload.get("transferred_amount") or 0))
        if category == "ADVANCE_TAKEN_OVER":
            return (int(payload.get("historical_paid_amount") or 0)
                    + int(payload.get("opening_receivable_amount") or 0))
        if category == "REPAIR_PAYABLE_RESERVED":
            return int(payload.get("deduction_amount") or 0)
        if category == "UNRESOLVED":
            return 0
        return int(payload.get("amount") or 0)

    def d_batch_of(db, job, *, lock=False):
        return db.execute(
            """SELECT * FROM migration_batches WHERE tenant_id=?
               AND batch_code=?""" + (" FOR UPDATE" if lock else ""),
            (TENANT_ID, f"OPN-{job['job_code']}"[:60])).fetchone()

    def d_scope_category(scope):
        return "OPENING_BALANCE" if scope == "OPENING_ACCOUNTS" else scope

    def d_opening_scope(scope):
        return scope.startswith("OPENING") or scope in OPENING_CATEGORIES

    def d_rows(db, job):
        return db.execute(
            """SELECT * FROM import_staging_rows WHERE tenant_id=?
               AND job_id=? ORDER BY id""", (TENANT_ID, job["id"])).fetchall()

    def d_opening_key(job, row):
        # B4 roots for F1, F9 and F10 carry a canonical record key.
        payload = _loads(row["normalized_payload"]) or {}
        category = row["object_category"]
        if category == "OPENING_BALANCE":
            record = f"F1:{payload.get('account_key')}:{str(job['cutoff_date'])[:10]}"
        elif category in ("SETTLED_UNREMITTED", "REMITTANCE_UNKNOWN"):
            record = f"{row['source_record_key']}:{payload.get('obligation_seq')}"
        else:
            return job_identity_key(job, row)
        return job_identity_key(job, dict(row, source_record_key=record))

    def d_row_landings(db, job, batch, rows):
        keys = set()
        existing = set()
        for row in rows:
            key = job_identity_key(job, row)
            if job["track"] == "OPENING":
                root = db.execute(
                    """SELECT batch_id FROM migration_batch_items
                       WHERE tenant_id=? AND root_identity_key IN (?, ?)
                       ORDER BY root_identity_key=? DESC LIMIT 1""",
                    (TENANT_ID, key, d_opening_key(job, row), key)).fetchone()
                if root is not None:
                    if batch is not None and root["batch_id"] == batch["id"]:
                        keys.add(row["id"])
                    else:
                        existing.add(row["id"])
            else:
                root = find_root(db, key)
                if root is not None:
                    if root["job_id"] == job["id"]:
                        keys.add(row["id"])
                    elif root["job_id"] < job["id"]:
                        existing.add(row["id"])
        return keys, existing

    def d_declared_amount(job, rows):
        amount = (_loads(job["declared_totals"]) or {}).get("amount")
        return int(amount) if amount is not None else sum(map(d_row_amount, rows))

    def d_control_amounts(db, job, kind, *, batch=None, rows=None, landings=None):
        if batch is None and job["track"] == "OPENING":
            batch = d_batch_of(db, job)
        if rows is None:
            rows = d_rows(db, job)
        if landings is None:
            landings = d_row_landings(db, job, batch, rows)
        landed, existing = landings
        scopes = {}
        if job["plan_id"] is not None:
            plan = get(db, "onboarding_plans", job["plan_id"])
            scopes = _loads(plan["required_scopes"]) or {}
        excluded = {d_scope_category(scope): entry.get("reason")
                    for scope, entry in scopes.items()
                    if entry["status"] == "NOT_APPLICABLE"}
        amounts = {"new_posted": 0, "existing_returned": 0, "unposted": 0,
                   "out_of_scope": 0, "out_of_scope_reasons": [],
                   "reason_missing": False}
        candidate_amount = 0
        candidate_count = 0
        for row in rows:
            amount = d_row_amount(row)
            category = row["object_category"]
            out_of_scope = (category in excluded or
                            (job["track"] == "MASTER" and "MASTER" in excluded))
            if row["candidate_flag"]:
                candidate_count += 1
                if not out_of_scope and (row["id"] in landed or row["id"] in existing
                                         or row["row_status"] not in ("HELD", "REJECTED")):
                    candidate_amount += amount
            if out_of_scope:
                reason = excluded.get(category, excluded.get("MASTER"))
                if not isinstance(reason, str) or not reason.strip():
                    amounts["reason_missing"] = True
                elif reason not in amounts["out_of_scope_reasons"]:
                    amounts["out_of_scope_reasons"].append(reason)
                amounts["out_of_scope"] += amount
            elif row["id"] in landed:
                amounts["new_posted"] += amount
            elif row["id"] in existing:
                amounts["existing_returned"] += amount
            elif not row["candidate_flag"] or row["row_status"] in ("HELD", "REJECTED"):
                amounts["unposted"] += amount
        effective = amounts["new_posted"] + amounts["existing_returned"]
        amounts["cumulative_effective"] = effective
        partition = amounts["unposted"] + amounts["out_of_scope"]
        amounts["count"], amounts["total"] = {
            "DECLARED": (len(rows), d_declared_amount(job, rows)),
            "VALIDATED": (candidate_count, candidate_amount + partition),
            "POSTED": (len(landed), effective + partition),
        }[kind]
        return amounts

    def d_next_version(db, table, job_id, *, kind=None):
        sql = f"SELECT COALESCE(MAX(version),0)+1 AS next_version FROM {table} WHERE tenant_id=? AND job_id=?"
        params = (TENANT_ID, job_id)
        if kind is not None:
            sql += " AND snapshot_kind=?"
            params += (kind,)
        return db.execute(sql, params).fetchone()["next_version"]

    def d_make_snapshot(db, actor, job, kind):
        batch = d_batch_of(db, job, lock=(kind == "POSTED")) if job["track"] == "OPENING" else None
        amounts = d_control_amounts(db, job, kind, batch=batch)
        version = d_next_version(db, "import_control_snapshots", job["id"], kind=kind)
        basis = {"basis_kind": kind, "row_count": amounts["count"],
                 "batch_id": batch["id"] if batch else None,
                 "batch_version": batch["version"] if batch else 0}
        digest = _payload_hash({"job_id": job["id"], "kind": kind,
                                "version": version, "amounts": amounts})
        snapshot_id = insert(db, actor, "import_control_snapshots", {
            "job_id": job["id"], "batch_id": basis["batch_id"],
            "snapshot_kind": kind, "version": version,
            "computed_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S.%f"),
            "basis": _canonical(basis), "amounts": _canonical(amounts),
            "snapshot_hash": digest,
        })
        if kind == "POSTED" and batch is not None:
            update(db, actor, "migration_batches", batch,
                   {"control_totals": _canonical(amounts)})
        return get(db, "import_control_snapshots", snapshot_id)

    def d_fact_version(db, job, batch):
        batch_id = batch["id"] if batch else None
        params = (TENANT_ID, batch_id)
        ledger = db.execute(
            """SELECT COALESCE(MAX(id),0) AS seq FROM fund_ledger_entries
               WHERE tenant_id=? AND migration_batch_id=?""", params).fetchone()
        segments = db.execute(
            """SELECT COALESCE(MAX(s.id),0) AS max_id, MAX(s.updated_at) AS max_updated
               FROM opening_fund_segments s JOIN fund_ledger_entries e
                 ON e.tenant_id=s.tenant_id AND e.id=s.fund_entry_id
               WHERE e.tenant_id=? AND e.migration_batch_id=?""", params).fetchone()
        allocations = db.execute(
            """SELECT COALESCE(MAX(a.id),0) AS max_id, MAX(a.updated_at) AS max_updated
               FROM opening_allocations a JOIN opening_fund_segments s
                 ON s.tenant_id=a.tenant_id AND s.id=a.segment_id
               JOIN fund_ledger_entries e
                 ON e.tenant_id=s.tenant_id AND e.id=s.fund_entry_id
               WHERE e.tenant_id=? AND e.migration_batch_id=?""", params).fetchone()
        opening_corrections = db.execute(
            """SELECT COALESCE(MAX(correction_seq),0) AS seq
               FROM migration_batch_items WHERE tenant_id=? AND batch_id=?
               AND item_role='CORRECTION'""", params).fetchone()
        master_corrections = db.execute(
            """SELECT COALESCE(MAX(c.correction_seq),0) AS seq
               FROM master_source_corrections c JOIN master_source_registry r
                 ON r.tenant_id=c.tenant_id AND r.id=c.root_registry_id
               WHERE r.tenant_id=? AND r.job_id=?""",
            (TENANT_ID, job["id"])).fetchone()
        facts = {
            "ledger_max_seq": ledger["seq"], "batch_id": batch_id,
            "batch_version": batch["version"] if batch else 0,
            "segments_max_id": segments["max_id"],
            "segments_max_updated": (str(segments["max_updated"])
                                     if segments["max_updated"] is not None else None),
            "allocations_max_id": allocations["max_id"],
            "allocations_max_updated": (str(allocations["max_updated"])
                                        if allocations["max_updated"] is not None else None),
            "corrections_max_seq": max(opening_corrections["seq"], master_corrections["seq"]),
            "job_version": job["version"],
        }
        return facts, _payload_hash(facts)

    def d_fund_equation(db, batch_id):
        rows = db.execute(
            """SELECT e.id AS entry_id, e.fund_account_id AS account_id,
                      e.amount AS entry_amount, COALESCE(SUM(s.amount),0) AS segments_active_sum
               FROM fund_ledger_entries e LEFT JOIN opening_fund_segments s
                 ON s.tenant_id=e.tenant_id AND s.fund_entry_id=e.id AND s.status='ACTIVE'
               WHERE e.tenant_id=? AND e.migration_batch_id=?
               GROUP BY e.id, e.fund_account_id, e.amount ORDER BY e.id""",
            (TENANT_ID, batch_id)).fetchall()
        return [dict(row, segments_active_sum=int(row["segments_active_sum"]),
                     ok=row["entry_amount"] == row["segments_active_sum"])
                for row in rows]

    def d_occupation(db, batch_id):
        active = """FROM opening_allocations a JOIN opening_fund_segments s
                     ON s.tenant_id=a.tenant_id AND s.id=a.segment_id
                   JOIN fund_ledger_entries e
                     ON e.tenant_id=s.tenant_id AND e.id=s.fund_entry_id
                   WHERE a.tenant_id=? AND e.migration_batch_id=? AND a.status='ACTIVE'"""
        params = (TENANT_ID, batch_id)
        counts = {}
        for field, columns in (
            ("segments_with_multiple_active_allocations", "a.segment_id"),
            ("refs_with_multiple_active_allocations", "a.ref_object_type, a.ref_object_id"),
        ):
            counts[field] = db.execute(
                f"""SELECT COUNT(*) AS n FROM
                    (SELECT 1 {active} GROUP BY {columns} HAVING COUNT(*)>1) duplicates""",
                params).fetchone()["n"]
        counts["over_allocated_segments"] = db.execute(
            f"SELECT COUNT(DISTINCT s.id) AS n {active} AND a.amount>s.amount",
            params).fetchone()["n"]
        return dict(counts, ok=not any(counts.values()))

    def d_root_uniqueness(db, job_id, batch_id):
        duplicates = {}
        for name, table, parent_column, parent_id, key in (
            ("duplicate_root_keys", "migration_batch_items", "batch_id", batch_id, "root_identity_key"),
            ("duplicate_registry_keys", "master_source_registry", "job_id", job_id, "source_identity_key"),
        ):
            rows = db.execute(
                f"""SELECT {key} AS identity_key FROM {table}
                    WHERE tenant_id=? AND {parent_column}=? AND {key} IS NOT NULL
                    GROUP BY {key} HAVING COUNT(*)>1 ORDER BY {key}""",
                (TENANT_ID, parent_id)).fetchall()
            duplicates[name] = [row["identity_key"] for row in rows]
        return dict(duplicates, ok=not any(duplicates.values()))

    def d_master_structure(db, job):
        tables = {"BUILDING": "buildings", "PARTY": "parties", "UNIT": "units",
                  "SHARE": "ownership_shares", "MGMT_CONTRACT": "management_contracts",
                  "LEASE": "leases", "PARKING_LOT": "parking_lots",
                  "PARKING_CONTRACT": "parking_contracts"}
        missing = []
        completeness = {}
        if job["track"] == "MASTER":
            roots = db.execute(
                """SELECT * FROM master_source_registry WHERE tenant_id=? AND job_id=?
                   ORDER BY id""", (TENANT_ID, job["id"])).fetchall()
            for root in roots:
                table = tables.get(root["target_entity_type"])
                if table and db.execute(
                        f"SELECT id FROM {table} WHERE tenant_id=? AND id=?",
                        (TENANT_ID, root["target_entity_id"])).fetchone() is None:
                    missing.append(root["source_identity_key"])
            if job["plan_id"] is not None:
                plan = get(db, "onboarding_plans", job["plan_id"])
                completeness = d_plan_completeness(db, plan, track="MASTER")["detail"]
        return {"subset_ok": not missing, "subset_detail": missing,
                "plan_completeness_ok": all(scope["ok"] for scope in completeness.values()),
                "plan_completeness_detail": completeness}

    def d_unresolved(db, batch_id):
        rows = db.execute(
            """SELECT i.*, EXISTS(
                   SELECT 1 FROM fund_ledger_entries e WHERE e.tenant_id=i.tenant_id
                     AND e.migration_batch_id=i.batch_id AND e.source_id=i.id
               ) AS cash_fact FROM migration_batch_items i
               WHERE i.tenant_id=? AND i.batch_id=? AND i.object_category='UNRESOLVED'
               ORDER BY i.id""", (TENANT_ID, batch_id)).fetchall()
        items = []
        for row in rows:
            payload = _loads(row["source_payload"]) or {}
            evidence = row["evidence_file_id"] is not None or any(
                payload.get(key) for key in D_UNRESOLVED_EVIDENCE_FIELDS)
            follow_up = _loads(row["follow_up_status"])
            owner = (follow_up.get("owner") if isinstance(follow_up, dict)
                     else re.search(r"\bowner\s*[:=]\s*\S+", str(follow_up), re.IGNORECASE))
            reasons = []
            if not evidence:
                reasons.append("evidence missing")
            if payload.get("suspected_unregistered_debt") or not evidence:
                reasons.append("unregistered-debt suspicion")
            if (f11_payload_amount(payload) or 0) > 0 and not evidence:
                reasons.append("zero-diff unprovable")
            if row["cash_fact"] or row["follow_up_status"] is None:
                reasons.append("isolation missing")
            if row["follow_up_due"] is None:
                reasons.append("follow-up due missing")
            if not (payload.get("assignee_key") or payload.get("responsible") or owner):
                reasons.append("responsible party missing")
            items.append({"item_id": row["id"], "ok": not reasons, "reasons": reasons})
        return {"items": items, "blocking": any(not item["ok"] for item in items)}

    def d_run_reconciliation(db, job):
        batch = d_batch_of(db, job) if job["track"] == "OPENING" else None
        batch_id = batch["id"] if batch else None
        rows = d_rows(db, job)
        landed, existing = d_row_landings(db, job, batch, rows)
        amounts = d_control_amounts(db, job, "POSTED", batch=batch, rows=rows,
                                    landings=(landed, existing))
        declared = d_declared_amount(job, rows)
        identity_ok = declared == amounts["total"]
        counts = {
            "staging_rows": len(rows),
            "candidate_rows": sum(bool(row["candidate_flag"]) for row in rows),
            "landed": len(landed),
            "held": sum(row["row_status"] == "HELD" for row in rows),
            "rejected": sum(row["row_status"] == "REJECTED" for row in rows),
        }
        differences = []
        if not identity_ok:
            differences.append(
                f"E-CTRL-TOTAL: declared {declared} != new {amounts['new_posted']}"
                f" + existing {amounts['existing_returned']} + unposted {amounts['unposted']}"
                f" + out_of_scope {amounts['out_of_scope']}")
        if amounts["out_of_scope"] > 0 and amounts["reason_missing"]:
            differences.append("E-CTRL-TOTAL: out-of-scope reason missing")
        missing = [row["id"] for row in rows if row["candidate_flag"]
                   and row["id"] not in landed and row["id"] not in existing]
        if missing:
            differences.append(f"E-CTRL-TOTAL: candidates missing landed facts: {missing}")
        extra = [row["id"] for row in rows if not row["candidate_flag"] and row["id"] in landed]
        if extra:
            differences.append(f"E-CTRL-TOTAL: landed facts outside the candidate set: {extra}")

        fund_equation = d_fund_equation(db, batch_id)
        for entry in fund_equation:
            if not entry["ok"]:
                differences.append(
                    f"E-FUND-EQ: entry {entry['entry_id']} segments "
                    f"{entry['segments_active_sum']} != amount {entry['entry_amount']}")
        occupation = d_occupation(db, batch_id)
        if not occupation["ok"]:
            differences.append(f"E-ALLOC-DOUBLE: {_canonical(occupation)}")
        root_uniqueness = d_root_uniqueness(db, job["id"], batch_id)
        if not root_uniqueness["ok"]:
            differences.append(f"E-DUP-ROOT: {_canonical(root_uniqueness)}")
        master_structure = d_master_structure(db, job)
        if not master_structure["subset_ok"]:
            differences.append(f"E-MASTER-SUBSET: {master_structure['subset_detail']}")
        unresolved = d_unresolved(db, batch_id)
        for item in unresolved["items"]:
            if not item["ok"]:
                differences.append(
                    f"E-UNRESOLVED: item {item['item_id']} " + ", ".join(item["reasons"]))
        return {
            "job_id": job["id"], "batch_id": batch_id, "counts": counts,
            "amounts": amounts, "identity_ok": identity_ok,
            "fund_equation": fund_equation, "occupation": occupation,
            "root_uniqueness": root_uniqueness, "master_structure": master_structure,
            "unresolved": unresolved, "differences": differences,
            "zero_diff": not differences,
        }

    def d_latest_report(db, job_id):
        return db.execute(
            """SELECT * FROM import_reconciliation_reports WHERE tenant_id=?
               AND job_id=? ORDER BY version DESC LIMIT 1""",
            (TENANT_ID, job_id)).fetchone()

    def d_confirmed_zero_diff(report):
        return (report is not None and report["confirmed_by"] is not None
                and report["confirmed_at"] is not None
                and (_loads(report["result"]) or {}).get("zero_diff") is True)

    def d_plan_jobs(db, plan_id):
        return db.execute(
            """SELECT * FROM onboarding_import_jobs WHERE tenant_id=? AND plan_id=?
               ORDER BY id""", (TENANT_ID, plan_id)).fetchall()

    def d_failed_opening_superseded(db, job, plan_jobs, categories=None):
        # FIX-F (F-02, G107-RUN-002 verdict): a POST_FAILED OPENING
        # job is terminally superseded -- for both the completeness
        # reconciliation judgement and the gate's awaiting set --
        # only when a successor OPENING job of the same plan,
        # covering the same staged categories, has RECONCILED, or a
        # formal void / closure of the failed job is recorded as an
        # audited transition into CANCELLED or CLOSED. A failed job
        # with neither keeps blocking (fail-closed: a failure is
        # never silently erased).
        if job["track"] != "OPENING" or job["status"] != "POST_FAILED":
            return False
        for entry in db.execute(
                """SELECT detail FROM audit_logs
                   WHERE action='g106.jobs.transition'
                   AND target_type='onboarding_import_jobs'
                   AND target_id=?""", (job["id"],)).fetchall():
            ref = (_loads(entry["detail"]) or {}).get("ref") or ""
            if ref.endswith("->CANCELLED") or ref.endswith("->CLOSED"):
                return True
        if categories is None:
            categories = {}
            for other in plan_jobs:
                categories[other["id"]] = {
                    row["object_category"] for row in d_rows(db, other)}
        own = categories.get(job["id"], set())
        for other in plan_jobs:
            if other["track"] != "OPENING" \
                    or other["id"] <= job["id"] \
                    or other["status"] != "RECONCILED":
                continue
            if own <= categories.get(other["id"], set()):
                return True
        return False

    def d_plan_completeness(db, plan, *, track=None):
        scopes = _loads(plan["required_scopes"]) or {}
        jobs = d_plan_jobs(db, plan["id"])
        staged = []
        registry = []
        batch_items = []
        reconciled = {}
        row_error_codes = {}
        for job in jobs:
            if track is not None and job["track"] != track:
                continue
            rows = d_rows(db, job)
            staged.extend((job, row) for row in rows)
            for err in db.execute(
                    """SELECT staging_row_id, error_code, severity
                       FROM import_errors WHERE tenant_id=? AND job_id=?
                       AND staging_row_id IS NOT NULL""",
                    (TENANT_ID, job["id"])).fetchall():
                row_error_codes.setdefault(
                    (job["id"], int(err["staging_row_id"])), []).append(
                    (err["error_code"], err["severity"]))
            if job["track"] == "MASTER":
                registry.extend((job, row) for row in db.execute(
                    """SELECT * FROM master_source_registry WHERE tenant_id=?
                       AND job_id=?""", (TENANT_ID, job["id"])).fetchall())
                continue
            reconciled[job["id"]] = (job["status"] == "RECONCILED"
                                     and d_confirmed_zero_diff(d_latest_report(db, job["id"])))
            batch = d_batch_of(db, job)
            if batch is not None:
                batch_items.extend((job, item) for item in db.execute(
                    """SELECT * FROM migration_batch_items WHERE tenant_id=?
                       AND batch_id=? AND item_role='ROOT' AND result='POSTED'""",
                    (TENANT_ID, batch["id"])).fetchall())

        def terminally_disposed(job, row):
            # FIX-F (F-01, G107-RUN-002 verdict): a staged row counts
            # as terminally disposed -- distinct from landed -- only
            # when the product's own records prove a reasoned terminal
            # disposition:
            #   * REJECTED with at least one recorded ERROR (a hard
            #     gate refusal such as E-SHARE-GATE), or a formal
            #     REJECT disposition recorded on the row itself, or
            #   * HELD with at least one recorded import error /
            #     warning stating the hold reason (the F-06 form,
            #     e.g. W-CUSTODIAN-MISMATCH, is recorded this way).
            # A row with no recorded reason is NOT disposed: the
            # fail-closed behaviour for unrecorded rows is unchanged.
            if row["target_entity_id"] is not None:
                return False
            recorded = row_error_codes.get((job["id"], int(row["id"])), [])
            if row["disposition"] == "REJECT" \
                    and row["disposition_by"] is not None:
                return True
            if row["row_status"] == "REJECTED":
                return any(severity == "ERROR"
                           for _code, severity in recorded)
            if row["row_status"] == "HELD":
                return bool(recorded)
            return False

        # FIX-H (F-R3-01, G107-RUN-003 verdict): evaluation-side
        # attribution data for the two aggregate child categories
        # whose rows carry no registry root of their own (spec 3.5).
        #   * CONTRACT_UNIT rows land as management_contract_units
        #     children of their parent contract; a CU row counts as
        #     landed only when the parent contract root is itself
        #     landed AND an MCU row exists for exactly this row
        #     (parent contract + unit + valid_from).
        #   * LEASE_PARTY rows land as derived registry roots of the
        #     form <lease root key>#<role>:<party_key>:<valid_from>;
        #     the landed extraction below recognises that derived
        #     form and maps it back to the staged LP row.
        # Registration forms and FIX-F disposition semantics are
        # untouched; this only changes how landed facts are read.
        _fixh_contract_roots = set()
        _fixh_unit_targets = {}
        for _job, _root in registry:
            _prefix = (f"{_job['source_system']}:"
                       f"{_job['source_namespace']}:")
            _rest = _root["source_identity_key"].removeprefix(_prefix)
            _cat, _, _key = _rest.partition(":")
            if _root["target_entity_id"] is None:
                continue
            if _cat == "MGMT_CONTRACT":
                _fixh_contract_roots.add(int(_root["target_entity_id"]))
            elif _cat == "UNIT":
                _fixh_unit_targets[_key] = int(_root["target_entity_id"])
        _fixh_mcu_pairs = set()
        if db.execute(
                """SELECT 1 FROM information_schema.TABLES
                   WHERE TABLE_SCHEMA=DATABASE()
                   AND TABLE_NAME='management_contract_units'"""
        ).fetchone() is not None:
            for _mcu in db.execute(
                    """SELECT management_contract_id, unit_id,
                       valid_from FROM management_contract_units
                       WHERE tenant_id=?""", (TENANT_ID,)).fetchall():
                _fixh_mcu_pairs.add((
                    int(_mcu["management_contract_id"]),
                    int(_mcu["unit_id"]),
                    str(_mcu["valid_from"])[:10]))

        staged_categories = {}
        for job, row in staged:
            staged_categories.setdefault(job["id"], set()).add(
                row["object_category"])
        superseded_ids = {
            job["id"] for job in jobs
            if d_failed_opening_superseded(db, job, jobs,
                                           staged_categories)}

        detail = {}
        for scope, criteria in scopes.items():
            kind = "OPENING" if d_opening_scope(scope) else "MASTER"
            if track is not None and kind != track:
                continue
            if criteria["status"] == "NOT_APPLICABLE":
                detail[scope] = {"ok": True, "identity_ok": True, "kind": kind,
                                 "status": criteria["status"]}
                continue
            category = d_scope_category(scope)
            matches = (lambda job, value: job["track"] == kind
                       and (scope in ("MASTER", "OPENING") or value == category))
            staged_rows = [(job, row) for job, row in staged
                           if matches(job, row["object_category"])]
            staged_keys = {row["source_record_key"] for _, row in staged_rows}
            landed_keys = set()
            covering_jobs = {job["id"] for job, _ in staged_rows}
            opening_aliases = {
                (job["id"], d_opening_key(job, row)): row["source_record_key"]
                for job, row in staged_rows if kind == "OPENING"
            }
            for job, root in registry:
                prefix = f"{job['source_system']}:{job['source_namespace']}:"
                actual_category, _, key = root["source_identity_key"].removeprefix(prefix).partition(":")
                if matches(job, actual_category) and root["target_entity_id"] is not None:
                    landed_keys.add(key)
                # FIX-H (b): a derived LEASE_PARTY root parses as
                # category LEASE with key
                # "<lease_key>#<role>:<party_key>:<valid_from>".
                # Normalise it back to the staged LP row it came
                # from (exact payload match) for the LEASE_PARTY
                # scope. A staged LP row with no such derived root
                # is not counted (fail-closed unchanged).
                if kind == "MASTER" and category == "LEASE_PARTY" \
                        and actual_category == "LEASE" and "#" in key \
                        and root["target_entity_id"] is not None:
                    _lease_key, _, _derived = key.partition("#")
                    _parts = _derived.split(":")
                    if len(_parts) == 3:
                        _role, _party_key, _valid_from = _parts
                        for _sjob, _srow in staged_rows:
                            _p = _loads(_srow["normalized_payload"]) or {}
                            if _p.get("lease_key") == _lease_key \
                                    and _p.get("party_role") == _role \
                                    and _p.get("party_key") == _party_key \
                                    and str(_p.get("valid_from"))[:10] \
                                        == _valid_from[:10]:
                                landed_keys.add(
                                    _srow["source_record_key"])
            # FIX-H (a): CONTRACT_UNIT attribution. A staged CU row
            # counts as landed only as a pair: its parent contract
            # root is landed, and an MCU row exists for exactly this
            # row (parent contract + resolved unit + valid_from).
            if kind == "MASTER" and category == "CONTRACT_UNIT":
                for _sjob, _srow in staged_rows:
                    if _srow["target_entity_id"] is None:
                        continue
                    _parent_id = int(_srow["target_entity_id"])
                    if _parent_id not in _fixh_contract_roots:
                        continue
                    _p = _loads(_srow["normalized_payload"]) or {}
                    _unit_id = _fixh_unit_targets.get(_p.get("unit_key"))
                    if _unit_id is None:
                        continue
                    if (_parent_id, _unit_id,
                            str(_p.get("valid_from"))[:10]) \
                            in _fixh_mcu_pairs:
                        landed_keys.add(_srow["source_record_key"])
            for job, item in batch_items:
                if matches(job, item["object_category"]):
                    landed_keys.add(opening_aliases.get(
                        (job["id"], item["source_identity_key"]), item["source_record_key"]))
                    covering_jobs.add(job["id"])

            disposed_keys = {row["source_record_key"]
                             for job, row in staged_rows
                             if terminally_disposed(job, row)}
            identity_keys = criteria.get("identity_keys")
            present_keys = staged_keys | landed_keys
            if isinstance(identity_keys, list) and identity_keys:
                expected = set(identity_keys)
                # A batch root can also be declared by its canonical key.
                batch_keys = {item["source_record_key"] for job, item in batch_items
                              if matches(job, item["object_category"])}
                missing = expected - (present_keys | batch_keys)
                extra = staged_keys - expected
                identity_ok = not missing and not extra
            else:
                expected = present_keys
                missing = extra = set()
                digest = criteria.get("identity_digest")
                identity_ok = bool(digest) and _payload_hash(sorted(present_keys)) == digest
            if kind == "MASTER":
                lands_ok = expected <= (landed_keys | disposed_keys)
            else:
                effective_covering = covering_jobs - superseded_ids
                lands_ok = bool(effective_covering) and all(
                    reconciled.get(job_id, False)
                    for job_id in effective_covering)
            detail[scope] = {"ok": identity_ok and lands_ok, "identity_ok": identity_ok,
                             "kind": kind, "status": criteria["status"],
                             "missing_keys": sorted(missing), "extra_keys": sorted(extra),
                             "disposed_keys": sorted(disposed_keys),
                             "landed_or_reconciled": lands_ok}
        master_ok = all(value["ok"] for value in detail.values() if value["kind"] == "MASTER")
        opening_ok = all(value["ok"] for value in detail.values() if value["kind"] == "OPENING")
        return {"ok": master_ok and opening_ok, "master_ok": master_ok,
                "opening_ok": opening_ok, "identity_ok": all(value["identity_ok"]
                                                            for value in detail.values()),
                "detail": detail}

    def d_table_columns(db, table):
        rows = db.execute(
            """SELECT COLUMN_NAME AS name, DATA_TYPE AS data_type FROM information_schema.COLUMNS
               WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=?""",
            (table,)).fetchall()
        return {row["name"]: row["data_type"] for row in rows}

    def d_blocking_count(db):
        guard = db.execute(
            """SELECT COUNT(*) AS n FROM execution_blocks WHERE tenant_id=?
               AND status='ACTIVE' AND reason='REMITTANCE_UNKNOWN_UNVERIFIED'""",
            (TENANT_ID,)).fetchone()["n"]
        cases = None
        if db.execute(
                """SELECT 1 FROM information_schema.TABLES
                   WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='operation_cases'"""
        ).fetchone() is not None:
            status = (" AND status NOT IN ('CLOSED','RESOLVED')"
                      if "status" in d_table_columns(db, "operation_cases") else "")
            cases = db.execute(
                """SELECT COUNT(*) AS n FROM operation_cases
                   WHERE tenant_id=? AND go_live_impact='BLOCKING'""" + status,
                (TENANT_ID,)).fetchone()["n"]
        return {"guard_unresolved": guard, "operation_cases_blocking": cases,
                "operation_cases_status": "NOT_LANDED" if cases is None else "LANDED",
                "total": guard + (cases or 0)}

    def d_mentions_plan(value, code):
        if isinstance(value, dict):
            return code in value or any(d_mentions_plan(item, code) for item in value.values())
        if isinstance(value, list):
            return any(d_mentions_plan(item, code) for item in value)
        return value == code

    def d_parallel_cutover(db, plan):
        try:
            columns = d_table_columns(db, "parallel_runs")
            if not columns:
                return True, "NOT_APPLICABLE: no parallel-run facility"
            where = []
            params = []
            if "tenant_id" in columns:
                where.append("tenant_id=?")
                params.append(TENANT_ID)
            if "plan_id" in columns:
                where.append("plan_id=?")
                params.append(plan["id"])
            sql = "SELECT * FROM parallel_runs"
            if where:
                sql += " WHERE " + " AND ".join(where)
            runs = db.execute(sql, tuple(params)).fetchall()
            if "plan_id" not in columns:
                snapshot_columns = [name for name, data_type in columns.items()
                                    if data_type == "json" or "snapshot" in name.lower()]
                runs = [run for run in runs if any(
                    d_mentions_plan(_loads(run[name]), plan["plan_code"])
                    for name in snapshot_columns)]
            if not runs:
                return True, "NOT_APPLICABLE: no parallel run references this plan"

            decisions = d_table_columns(db, "parallel_run_decisions")
            run_key = "parallel_run_id" if "parallel_run_id" in decisions else "run_id"
            sql = f"SELECT 1 FROM parallel_run_decisions WHERE {run_key}=? AND decision='CUTOVER'"
            missing = []
            for run in runs:
                params = (run["id"],)
                query = sql
                if "tenant_id" in decisions:
                    query += " AND tenant_id=?"
                    params += (TENANT_ID,)
                if db.execute(query + " LIMIT 1", params).fetchone() is None:
                    missing.append(run["id"])
            return not missing, (f"parallel runs without CUTOVER: {missing}"
                                 if missing else "all applicable runs have CUTOVER")
        except Exception:
            return False, "parallel-run cutover could not be verified"

    def d_evaluate_gate(db, plan, *, completeness=None):
        other_plans = db.execute(
            """SELECT COUNT(*) AS n FROM onboarding_plans
               WHERE tenant_id=? AND id<>? AND cutoff_date=? AND first_open_month=?
               AND status IN ('IN_PROGRESS','READY_FOR_FIRST_MONTH','COMPLETED','SUSPENDED')""",
            (TENANT_ID, plan["id"], plan["cutoff_date"], plan["first_open_month"])).fetchone()["n"]
        if completeness is None:
            completeness = d_plan_completeness(db, plan)
        first_month_status = plan["status"] in ("READY_FOR_FIRST_MONTH", "COMPLETED")
        approved = (plan["approved_by"] is not None and plan["approved_at"] is not None
                    and plan["status"] != "DRAFT")
        plan_jobs = d_plan_jobs(db, plan["id"])
        unfinished = [job["id"] for job in plan_jobs
                      if job["track"] == "OPENING" and job["status"] != "RECONCILED"
                      and not d_failed_opening_superseded(db, job, plan_jobs)]
        opening_required = any(scope["kind"] == "OPENING" and scope["status"] == "REQUIRED"
                               for scope in completeness["detail"].values())
        opening_detail = ("OPENING scope reconciliation checked" if opening_required
                          else "no OPENING required scopes")
        if unfinished:
            opening_detail += f"; OPENING jobs awaiting reconciliation: {unfinished}"
        blocking = d_blocking_count(db)
        parallel = d_parallel_cutover(db, plan)
        cutover_keys = tuple(f"cutover_state:{domain}" for domain in
                             ("management_fee", "expenses", "remittance"))
        configs = db.execute(
            "SELECT config_key, value_json FROM system_configs WHERE config_key IN (?, ?, ?)",
            cutover_keys).fetchall()
        activated = {row["config_key"] for row in configs if _loads(row["value_json"]) == "ACTIVATED"}
        inactive = sorted(set(cutover_keys) - activated)
        conditions = {
            "c1_unique_plan": (other_plans == 0 and plan["status"] != "DRAFT",
                               f"other plans for cutoff and first open month: {other_plans}"),
            "c2_approved": (approved, "approval recorded" if approved else "approval missing"),
            "c3_identity_complete": (completeness["identity_ok"], "required scope identities checked"),
            "c4_master_landed": (completeness["master_ok"], "MASTER scope landing checked"),
            "c5_opening_reconciled": (completeness["opening_ok"] and not unfinished, opening_detail),
            "c6_no_blocking": (blocking["total"] == 0, f"blocking items: {blocking['total']}"),
            "c7_plan_state": (first_month_status, f"plan status: {plan['status']}"),
            "c8_parallel_cutover": parallel,
            "c9_cutover_domains": (not inactive, f"cutover domains awaiting activation: {inactive}"),
        }
        suspended = plan["status"] == "SUSPENDED"
        return {"plan_id": plan["id"],
                "open": all(ok for ok, _ in conditions.values()) and not suspended,
                "evaluated_at": datetime.utcnow().isoformat() + "Z",
                "conditions": {name: {"ok": ok, "detail": detail}
                               for name, (ok, detail) in conditions.items()},
                "blocking": blocking, "suspended": suspended}


    # -- B6 module C: section 11.2 shadow calculation -----------------
    # The trial computation itself is the frozen 03 mechanism
    # (domain_g103.compute_settlement103 / compute_fee_f -- pure
    # functions that persist nothing), reached through the handle the
    # g103 register publishes on app.state. This side ONLY stores the
    # outcome in parallel_run_results; no formal ledger row or formal
    # business root (settlement / allocation / charge fact) is ever
    # created here, and the stored result is marked as a trial without
    # audit attribution (M-072).
    SHADOW_ENTITY_TABLES = ("owner_settlements", "settlement_lines",
                            "remittance_obligations",
                            "payment_allocations", "rent_charges",
                            "management_fee_accruals")

    def shadow_entity_counts(db):
        return {table: db.execute(
            f"SELECT COUNT(*) AS n FROM {table} WHERE tenant_id=?",
            (TENANT_ID,)).fetchone()["n"]
            for table in SHADOW_ENTITY_TABLES}

    @router.post("/parallel-runs/{run_id}/shadow-calculations",
                 status_code=201, dependencies=[Depends(g106_write)])
    def create_shadow_calculation(run_id: int, payload: dict,
                                  actor=Depends(require_actor)):
        values = body_of(payload, ("management_contract_id", "calc_kind",
                                   "target_month"),
                         required=("management_contract_id", "calc_kind"))
        calc_kind = values["calc_kind"]
        if calc_kind not in ("SETTLEMENT", "FEE"):
            invalid("calc_kind must be SETTLEMENT or FEE")
        if not _is_int(values["management_contract_id"]):
            invalid("management_contract_id must be an integer")

        def operation(db):
            if not d_table_columns(db, "parallel_run_results"):
                conflict("E-SHADOW-TABLE: parallel_run_results is not "
                         "landed yet (migration v32)")
            run = db.execute(
                """SELECT * FROM parallel_runs WHERE tenant_id=?
                   AND id=?""", (TENANT_ID, run_id)).fetchone()
            if run is None:
                raise HTTPException(404, "parallel run not found")
            month_text = str(values.get("target_month")
                             or run["target_month"])[:7]
            try:
                month = datetime.strptime(
                    month_text + "-01", "%Y-%m-%d").date()
            except ValueError:
                invalid("target_month must be a YYYY-MM month")
            registry = getattr(app.state, "g103_trial_calculation", None)
            if not registry:
                conflict("E-SHADOW-ENGINE: the 03 trial-calculation "
                         "engine is not registered")
            before = shadow_entity_counts(db)
            if calc_kind == "SETTLEMENT":
                computed = registry["compute_settlement103"](
                    db, int(values["management_contract_id"]), month)
                snapshot_ref = computed["snapshot"]
                result_payload = {
                    "shadow": True, "result_kind": "SHADOW",
                    "audit_attribution": None,
                    "note": "試算（影子計算）：正式台帳・正式業務根"
                            "ではありません",
                    "calc_kind": "SETTLEMENT",
                    "management_contract_id":
                        int(values["management_contract_id"]),
                    "target_month": month_text,
                    "lines": computed["lines"],
                    "totals": computed["totals"]}
            else:
                fee_result, fee_error = registry["compute_fee_f"](
                    db, int(values["management_contract_id"]), month)
                if fee_error:
                    invalid(fee_error)
                snapshot_ref = {"fee_basis_detail":
                                fee_result.get("basis_detail")}
                result_payload = {
                    "shadow": True, "result_kind": "SHADOW",
                    "audit_attribution": None,
                    "note": "試算（影子計算）：正式台帳・正式業務根"
                            "ではありません",
                    "calc_kind": "FEE",
                    "management_contract_id":
                        int(values["management_contract_id"]),
                    "target_month": month_text,
                    "fee": {k: v for k, v in fee_result.items()
                            if k != "basis_detail"}}
            if shadow_entity_counts(db) != before:
                conflict("E-SHADOW-LEAK: the trial calculation "
                         "created a formal business root")
            cursor = db.execute(
                """INSERT INTO parallel_run_results
                   (tenant_id, parallel_run_id, target_month, calc_kind,
                    input_snapshot_ref, result_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, UTC_TIMESTAMP(6))""",
                (TENANT_ID, run_id, month_text, calc_kind,
                 json.dumps(snapshot_ref, ensure_ascii=False,
                            default=str),
                 json.dumps(result_payload, ensure_ascii=False,
                            default=str)))
            return {"id": int(cursor.lastrowid),
                    "parallel_run_id": run_id,
                    "target_month": month_text, "calc_kind": calc_kind,
                    "shadow": True}
        return write(operation)

    @router.get("/parallel-runs/{run_id}/shadow-results",
                dependencies=[Depends(g106_read)])
    def list_shadow_results(run_id: int):
        def operation(db):
            if not d_table_columns(db, "parallel_run_results"):
                conflict("E-SHADOW-TABLE: parallel_run_results is not "
                         "landed yet (migration v32)")
            rows = db.execute(
                """SELECT * FROM parallel_run_results
                   WHERE tenant_id=? AND parallel_run_id=?
                   ORDER BY id""", (TENANT_ID, run_id)).fetchall()
            return [{"id": int(r["id"]),
                     "parallel_run_id": int(r["parallel_run_id"]),
                     "target_month": r["target_month"],
                     "calc_kind": r["calc_kind"],
                     "input_snapshot_ref": _loads(r["input_snapshot_ref"]),
                     "result": _loads(r["result_json"]),
                     "created_at": str(r["created_at"])} for r in rows]
        return write(operation)

    @router.post("/jobs/{job_id}/control-snapshots", dependencies=[Depends(g106_write)])
    def create_control_snapshot(job_id: int, payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("snapshot_kind",), required=("snapshot_kind",))
        kind = values["snapshot_kind"]
        if kind not in D_SNAPSHOT_KINDS:
            invalid("snapshot_kind must be DECLARED, VALIDATED or POSTED")

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            snapshot = d_make_snapshot(db, actor, job, kind)
            audit106(db, actor, "g106.reconcile.snapshot", "onboarding_import_jobs",
                     job_id, ref=f"{kind}:{snapshot['version']}")
            return present(snapshot)
        return write(operation)

    @router.get("/jobs/{job_id}/control-snapshots", dependencies=[Depends(g106_read)])
    def list_control_snapshots(job_id: int):
        def operation(db):
            job_or_404(db, job_id)
            rows = db.execute(
                """SELECT * FROM import_control_snapshots WHERE tenant_id=? AND job_id=?
                   ORDER BY snapshot_kind, version""", (TENANT_ID, job_id)).fetchall()
            return [present(row) for row in rows]
        return write(operation)

    def d_store_report(db, actor, job, version, content, digest):
        job_id = job["id"]
        storage_key = f"g106/reconciliation/{job_id}/v{version}.json"
        data = content.encode("utf-8")
        file_id = insert(db, actor, "stored_files", {
            "storage_key": storage_key,
            "original_name": f"reconciliation-{job['job_code']}-v{version}.json",
            "mime_type": "application/json", "size_bytes": len(data), "sha256": digest,
            "uploaded_by": actor.user_id, "status": "ACTIVE", "created_actor_type": "USER",
        })
        insert(db, actor, "file_links", {
            "file_id": file_id, "entity_type": "IMPORT_JOB", "entity_id": job_id,
            "link_role": "REPORT", "visibility_class": "INTERNAL", "linked_by": actor.user_id,
        })
        target = os.path.join(os.environ.get("ATTACHMENT_STORAGE_DIR") or "/app/attachments",
                              storage_key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        temporary = f"{target}.{uuid.uuid4().hex}.tmp"
        try:
            with open(temporary, "wb") as handle:
                handle.write(data)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return file_id

    @router.post("/jobs/{job_id}/reconcile", dependencies=[Depends(g106_write)])
    def reconcile_job(job_id: int, actor=Depends(require_actor)):
        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            previous_status = job["status"]
            if previous_status not in ("POSTED", "RECONCILING", "RECONCILED"):
                conflict("E-RECONCILE-STATE: job is unavailable for reconciliation")
            snapshots = {}
            for kind in D_SNAPSHOT_KINDS:
                snapshot = d_make_snapshot(db, actor, job, kind)
                snapshots[kind] = {"version": snapshot["version"], "hash": snapshot["snapshot_hash"]}

            result = d_run_reconciliation(db, job)
            suspended = False
            plan = None
            if previous_status == "RECONCILED" and job["plan_id"] is not None:
                plan = get(db, "onboarding_plans", job["plan_id"], lock=True)
                suspended = plan["status"] == "SUSPENDED"
            # Bind the report to the version that confirm will lock and read.
            # A fresh report for a previously reconciled job also needs confirmation.
            if previous_status != "RECONCILING":
                transition_job(db, actor, job, "RECONCILING")
            batch = d_batch_of(db, job) if job["track"] == "OPENING" else None
            facts, fact_hash = d_fact_version(db, job, batch)
            report_body = _canonical({"reconciliation": result, "fact_version": facts,
                                      "snapshots": snapshots})
            report_hash = _sha256(report_body)
            version = d_next_version(db, "import_reconciliation_reports", job_id)
            file_id = d_store_report(db, actor, job, version, report_body, report_hash)
            report_id = insert(db, actor, "import_reconciliation_reports", {
                "job_id": job_id, "batch_id": result["batch_id"], "version": version,
                "fact_version": _canonical(facts), "fact_version_hash": fact_hash,
                "report_hash": report_hash, "report_file_id": file_id, "result": _canonical(result),
            })
            if plan is not None and not result["zero_diff"] and plan["status"] in (
                    "READY_FOR_FIRST_MONTH", "IN_PROGRESS"):
                update(db, actor, "onboarding_plans", plan, {"status": "SUSPENDED"})
                audit106(db, actor, "g106.plans.suspend", "onboarding_plans",
                         plan["id"], ref="reconciliation-difference", note={"report_id": report_id})
                # B6-C-4 connection point: the suspension spawns its
                # QUALIFICATION_SUSPENDED case (idempotent while open).
                ensure_case(db, actor, code_base=f"QS-{plan['id']}",
                            case_type="QUALIFICATION_SUSPENDED",
                            ref_type="onboarding_plans",
                            ref_id=int(plan["id"]), owner=actor.user_id,
                            due=None, impact="BLOCKING")
                suspended = True
            audit106(db, actor, "g106.jobs.reconcile", "onboarding_import_jobs",
                     job_id, ref=f"report:{report_id}")
            return {"report": present(get(db, "import_reconciliation_reports", report_id)),
                    "reconciliation": result, "fact_version": facts,
                    "fact_version_hash": fact_hash, "suspended": suspended}
        return write(operation)

    @router.get("/jobs/{job_id}/reconciliation-reports", dependencies=[Depends(g106_read)])
    def list_reconciliation_reports(job_id: int):
        def operation(db):
            job_or_404(db, job_id)
            rows = db.execute(
                """SELECT * FROM import_reconciliation_reports WHERE tenant_id=? AND job_id=?
                   ORDER BY version""", (TENANT_ID, job_id)).fetchall()
            return [present(row) for row in rows]
        return write(operation)

    @router.post("/jobs/{job_id}/reconcile/confirm", dependencies=[Depends(executive)])
    def confirm_reconciliation(job_id: int, payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("report_id",), required=("report_id",))
        report_id = values["report_id"]
        if not _is_int(report_id):
            invalid("report_id must be an integer")

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            if job["status"] not in ("POSTED", "RECONCILING"):
                conflict("E-RECONCILE-STATE: job is unavailable for confirmation")
            if job["status"] == "POSTED":
                transition_job(db, actor, job, "RECONCILING")
            posted_by = job["posted_by"]
            if posted_by is None:
                receipt = db.execute(
                    """SELECT created_by FROM posting_receipts WHERE tenant_id=? AND job_id=?
                       ORDER BY id DESC LIMIT 1""", (TENANT_ID, job_id)).fetchone()
                posted_by = receipt["created_by"] if receipt is not None else None
            for field, user_id in (("posted_by", posted_by), ("requested_by", job["requested_by"])):
                if actor.user_id == user_id:
                    raise HTTPException(403, f"E-RECONCILER-QUALIFICATION: {field} cannot confirm reconciliation")
            batch = d_batch_of(db, job, lock=True) if job["track"] == "OPENING" else None
            report = db.execute(
                """SELECT * FROM import_reconciliation_reports WHERE tenant_id=? AND id=?
                   AND job_id=?""", (TENANT_ID, report_id, job_id)).fetchone()
            if report is None:
                raise HTTPException(404, "reconciliation report not found")
            if report["confirmed_by"] is not None:
                conflict("E-RECONCILE-CONFIRMED: report has already been confirmed")

            _, fact_hash = d_fact_version(db, job, batch)
            result = d_run_reconciliation(db, job)
            if fact_hash != report["fact_version_hash"]:
                conflict("E-RECONCILE-STALE: facts changed since the report; re-run reconciliation")
            if not result["zero_diff"]:
                raise HTTPException(422, "E-CTRL-TOTAL: reconciliation differences remain: "
                                    + "; ".join(result["differences"][:3]))
            db.execute(
                """UPDATE import_reconciliation_reports SET confirmed_by=?, confirmed_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""", (actor.user_id, TENANT_ID, report_id))
            transition_job(db, actor, job, "RECONCILED")
            if batch is not None:
                db.execute(
                    """UPDATE migration_batches SET status='RECONCILED', reconciled_by=?, version=version+1
                       WHERE tenant_id=? AND id=?""", (actor.user_id, TENANT_ID, batch["id"]))
            audit106(db, actor, "g106.jobs.reconcile-confirm", "onboarding_import_jobs",
                     job_id, ref=f"report:{report_id}")
            return dict(present(job_or_404(db, job_id)), report_id=report_id)
        return write(operation)

    @router.get("/plans/{plan_id}/first-month-gate", dependencies=[Depends(g106_read)])
    def get_first_month_gate(plan_id: int):
        def operation(db):
            plan = get(db, "onboarding_plans", plan_id)
            completeness = d_plan_completeness(db, plan)
            result = d_evaluate_gate(db, plan, completeness=completeness)
            result["matrix"] = {
                "closed_entries": [op for op, entry in D_GATE_MATRIX.items() if entry[0] == "DENY"],
                "open_entries": [op for op, entry in D_GATE_MATRIX.items() if entry[0] == "ALLOW"],
            }
            incomplete = [scope for scope, detail in completeness["detail"].items()
                          if not detail["ok"]]
            jobs = d_plan_jobs(db, plan_id)
            job = next((job for job in jobs if job["track"] == "OPENING"
                        and job["status"] != "RECONCILED"), None)
            job_id = job["id"] if job else "<job_id>"
            result["guidance"] = {
                "incomplete_scopes": incomplete,
                "reconciliation_entry": f"/api/rental/g106/jobs/{job_id}/reconcile",
            }
            return result
        return write(operation)

    @router.get("/first-month-gate/blocking-items", dependencies=[Depends(g106_read)])
    def first_month_blocking_items():
        return write(d_blocking_count)

    @router.post("/first-month-gate/check", dependencies=[Depends(g106_read)])
    def check_first_month_gate(payload: dict):
        values = body_of(payload, ("operation", "plan_id"), required=("operation",))
        name = values["operation"]
        if not isinstance(name, str):
            invalid("operation must be a string")
        entry = D_GATE_MATRIX.get(name)
        if entry is None:
            raise HTTPException(403, "E-GATE-AMBIGUOUS: operation is treated as a new "
                                "instruction and refused while the gate is closed")
        plan_id = values.get("plan_id")
        if plan_id is not None and not _is_int(plan_id):
            invalid("plan_id must be an integer")

        def operation(db):
            if plan_id is not None:
                plan = db.execute(
                    "SELECT * FROM onboarding_plans WHERE tenant_id=? AND id=?",
                    (TENANT_ID, plan_id)).fetchone()
            else:
                plans = db.execute(
                    """SELECT * FROM onboarding_plans WHERE tenant_id=?
                       AND status<>'DRAFT' LIMIT 2""", (TENANT_ID,)).fetchall()
                plan = plans[0] if len(plans) == 1 else None
            gate_open = d_evaluate_gate(db, plan)["open"] if plan is not None else None
            if entry[0] == "DENY" and not gate_open:
                raise HTTPException(403, f"E-GATE-CLOSED: first-month gate is closed for operation {name}")
            return {"allowed": True, "gate_open": gate_open, "operation": name}
        return write(operation)

    @router.post("/plans/{plan_id}/recover", dependencies=[Depends(executive)])
    def recover_plan(plan_id: int, payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("correction_actor_id",), required=("correction_actor_id",))
        correction_actor_id = values["correction_actor_id"]
        if not _is_int(correction_actor_id):
            invalid("correction_actor_id must be an integer")

        def operation(db):
            plan = get(db, "onboarding_plans", plan_id, lock=True)
            if plan["status"] != "SUSPENDED":
                conflict("E-RECOVERY-STATE: plan is not suspended")
            if actor.user_id == correction_actor_id:
                raise HTTPException(403, "E-RECOVERY-QUALIFICATION: recovery confirmer "
                                    "must differ from correction performer")
            jobs = d_plan_jobs(db, plan_id)
            opening_jobs = [job for job in jobs if job["track"] == "OPENING"]
            report_ids = []
            for job in opening_jobs:
                latest = d_latest_report(db, job["id"])
                if (not d_confirmed_zero_diff(latest)
                        or latest["confirmed_at"] <= plan["updated_at"]):
                    raise HTTPException(422, "E-RECOVERY-PRECONDITION: re-reconciliation "
                                        "with zero differences is required")
                report_ids.append(latest["id"])
            if not opening_jobs and not any(job["track"] == "MASTER" and job["status"] == "POSTED"
                                            for job in jobs):
                raise HTTPException(422, "E-RECOVERY-PRECONDITION: a posted MASTER job is required")
            update(db, actor, "onboarding_plans", plan, {"status": "IN_PROGRESS"})
            recovery = {"confirmed_by": actor.user_id, "correction_actor_id": correction_actor_id,
                        "at": datetime.utcnow().isoformat() + "Z", "report_ids": report_ids}
            recovery["audit_id"] = audit106(db, actor, "g106.plans.recover", "onboarding_plans",
                                            plan_id, note=recovery)
            return dict(present(get(db, "onboarding_plans", plan_id)), recovery=recovery)
        return write(operation)

    # -- B5 module A: disposition, error report, completeness -------
    # (spec sections 8.1 / 8.3 / 8.4 / 8.5; build brief section 4)
    manager_only = require_roles("manager")

    def _recorded_codes(db, job_id, row_id):
        return db.execute(
            """SELECT error_code, severity FROM import_errors
               WHERE tenant_id=? AND job_id=? AND staging_row_id=?
               ORDER BY id""",
            (TENANT_ID, job_id, row_id)).fetchall()

    def _revalidate_in_txn(db, actor, job):
        template = find_template(db, job["template_code"],
                                 job["template_version"])
        if template is not None:
            validate_job_rows(db, actor, job, template)

    def _disposition_row(db, job_id, row_id, *, lock=False):
        row = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? AND id=?"""
            + (" FOR UPDATE" if lock else ""),
            (TENANT_ID, job_id, row_id)).fetchone()
        if row is None:
            raise HTTPException(404, "対象データが見つかりません")
        return row

    def _apply_disposition(db, actor, job, row):
        """Shared tail of the disposition endpoints: an approval
        earned before this disposition is expired by the change of
        the disposition aggregate (spec 9.2 connection), and the row
        is revalidated inside the same transaction."""
        if job["status"] in ("APPROVAL_PENDING", "APPROVED"):
            transition_job(db, actor, job, "APPROVAL_EXPIRED",
                           note="disposition recorded")
        _revalidate_in_txn(db, actor, job)

    @router.post("/jobs/{job_id}/staging-rows/{row_id}/disposition",
                 dependencies=[Depends(manager_only)])
    @router.post("/jobs/{job_id}/rows/{row_id}/disposition",
                 dependencies=[Depends(manager_only)])
    def record_disposition(job_id: int, row_id: int, payload: dict,
                           actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("disposition", "target_error_codes", "note",
             "existing_entity_ref"),
            required=("disposition", "target_error_codes"))
        disposition = values["disposition"]
        if disposition not in ("ACCEPT", "MAP_TO_EXISTING", "REJECT"):
            invalid("E-DISPOSITION-INPUT: disposition は ACCEPT / "
                    "MAP_TO_EXISTING / REJECT のいずれかです")
        target_codes = values["target_error_codes"]
        if not isinstance(target_codes, list) or not target_codes \
                or not all(isinstance(c, str) for c in target_codes):
            invalid("E-DISPOSITION-INPUT: target_error_codes は "
                    "1 件以上の错误コード配列です")
        if disposition == "REJECT" and not (
                isinstance(values.get("note"), str)
                and values["note"].strip()):
            invalid("E-DISPOSITION-INPUT: REJECT には note が必須です")

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            lock_namespace(db, job)
            if job["status"] in ("POSTING", "POSTED", "RECONCILING",
                                 "RECONCILED", "CLOSED", "REVERSED",
                                 "CANCELLED"):
                conflict("E-DISPOSITION-STATE: 落位済 job の行には "
                         "裁定できません")
            if int(job["requested_by"]) == int(actor.user_id):
                conflict("E-DISPOSITION-AUTHORITY: 裁定者は登记人と "
                         "同一人物にはなれません (INV-K)")
            row = _disposition_row(db, job_id, row_id, lock=True)
            if row["target_entity_id"] is not None:
                conflict("E-DISPOSITION-STATE: 落位済行には "
                         "裁定できません")
            recorded = _recorded_codes(db, job_id, row_id)
            recorded_codes = {r["error_code"] for r in recorded}
            error_codes = {r["error_code"] for r in recorded
                           if r["severity"] == "ERROR"}
            unknown = set(target_codes) - recorded_codes
            if unknown:
                invalid("E-DISPOSITION-INPUT: 当該行に記録のない "
                        "错误コードが含まれます: "
                        + ", ".join(sorted(unknown)))
            changes = {
                "disposition": disposition,
                "disposition_by": actor.user_id,
                "disposition_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
                "disposition_note": values.get("note"),
                "disposition_target_codes": _canonical(
                    sorted(set(target_codes))),
            }
            if disposition in ("ACCEPT", "REJECT"):
                if row["row_status"] not in ("HELD", "WARNING"):
                    conflict("E-DISPOSITION-STATE: 裁定対象は HELD / "
                             "WARNING 行のみです")
                if disposition == "ACCEPT" and error_codes:
                    conflict(
                        "E-DISPOSITION-SCOPE: エラー行の裁定は "
                        "できません。来源修正後の再導入、又は正式更正 "
                        "経路へ回してください")
            else:  # MAP_TO_EXISTING
                if job["track"] != "MASTER":
                    conflict("E-DISPOSITION-SCOPE: MAP_TO_EXISTING は "
                             "MASTER 轨のみです。OPENING の冲突は "
                             "冻结 CORRECTION 経路へ回してください")
                if not set(target_codes) <= {
                        "E-DUP-BIZKEY", "E-DUP-ROOT"} or not (
                        set(target_codes) & error_codes):
                    conflict("E-DISPOSITION-SCOPE: MAP_TO_EXISTING の "
                             "対象は E-DUP-BIZKEY / E-DUP-ROOT のみ"
                             "です。金額・身份の相違は正式更正経路へ "
                             "回してください")
                ref = values.get("existing_entity_ref")
                if not isinstance(ref, dict) \
                        or not ref.get("entity_type") \
                        or not _is_int(ref.get("entity_id")):
                    invalid("E-DISPOSITION-INPUT: MAP_TO_EXISTING には "
                            "existing_entity_ref (種別＋ID) が必須です")
                tables = {"BUILDING": "buildings", "PARTY": "parties",
                          "UNIT": "units",
                          "MGMT_CONTRACT": "management_contracts",
                          "LEASE": "leases",
                          "PARKING_LOT": "parking_lots",
                          "PARKING_CONTRACT": "parking_contracts"}
                table = tables.get(ref["entity_type"])
                if table is None:
                    invalid("E-DISPOSITION-INPUT: entity_type が "
                            "正しくありません")
                entity = db.execute(
                    f"SELECT * FROM {table} WHERE tenant_id=? AND id=?",
                    (TENANT_ID, ref["entity_id"])).fetchone()
                if entity is None:
                    invalid("E-DISPOSITION-INPUT: 対象实体が "
                            "存在しません")
                normalized = _loads(row["normalized_payload"]) or {}
                identity_ok = True
                if ref["entity_type"] == "BUILDING":
                    identity_ok = (
                        entity["building_code"]
                        == normalized.get("building_code")
                        and entity["building_name"]
                        == normalized.get("building_name")
                        and entity["address"]
                        == normalized.get("address"))
                elif ref["entity_type"] == "PARTY":
                    identity_ok = (
                        entity["party_code"]
                        == normalized.get("party_code")
                        and entity["display_name"]
                        == normalized.get("display_name"))
                elif ref["entity_type"] == "MGMT_CONTRACT":
                    identity_ok = (
                        entity["contract_code"]
                        == normalized.get("contract_code"))
                elif ref["entity_type"] == "LEASE":
                    identity_ok = (
                        entity["lease_code"]
                        == normalized.get("lease_code"))
                elif ref["entity_type"] == "UNIT":
                    identity_ok = (
                        str(entity["unit_number"])
                        == str(normalized.get("unit_number")))
                if not identity_ok:
                    conflict("E-DISPOSITION-SCOPE: 既存实体と身份が "
                             "一致しません。映射裁定の対象外であり、"
                             "正式更正経路へ回してください")
                changes["target_entity_type"] = ref["entity_type"]
                changes["target_entity_id"] = ref["entity_id"]
            update(db, actor, "import_staging_rows", row, changes)
            audit106(db, actor, "g106.rows.disposition",
                     "import_staging_rows", row_id, ref=disposition,
                     note=values.get("note"))
            _apply_disposition(db, actor, job, row)
            return present(_disposition_row(db, job_id, row_id))
        return write(operation)

    @router.post(
        "/jobs/{job_id}/staging-rows/{row_id}/disposition/approve",
        dependencies=[Depends(executive)])
    @router.post("/jobs/{job_id}/rows/{row_id}/disposition/approve",
                 dependencies=[Depends(executive)])
    def approve_disposition(job_id: int, row_id: int,
                            actor=Depends(require_actor)):
        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            lock_namespace(db, job)
            row = _disposition_row(db, job_id, row_id, lock=True)
            if row["disposition"] != "MAP_TO_EXISTING":
                conflict("E-DISPOSITION-STATE: 承認対象は "
                         "MAP_TO_EXISTING 裁定のみです")
            if int(row["disposition_by"]) == int(actor.user_id):
                conflict("E-DISPOSITION-AUTHORITY: 承認者は裁定者と "
                         "同一人物にはなれません (INV-K)")
            audit106(db, actor, "g106.rows.disposition_approve",
                     "import_staging_rows", row_id,
                     ref="MAP_TO_EXISTING")
            _apply_disposition(db, actor, job, row)
            return present(_disposition_row(db, job_id, row_id))
        return write(operation)

    # ---- section 8.3 error report surface --------------------------
    def _report_items(db, job_id):
        rows = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? ORDER BY id""",
            (TENANT_ID, job_id)).fetchall()
        errors = db.execute(
            """SELECT * FROM import_errors
               WHERE tenant_id=? AND job_id=?
                 AND staging_row_id IS NOT NULL ORDER BY id""",
            (TENANT_ID, job_id)).fetchall()
        by_row = {}
        for error in errors:
            by_row.setdefault(int(error["staging_row_id"]),
                              []).append(error)
        by_key = {r["source_record_key"]: r for r in rows}

        def _direct_root(row, row_errors):
            codes = {e["error_code"] for e in row_errors}
            normalized = _loads(row["normalized_payload"]) or {}
            if codes & {"E-REF", "E-REF-REJECTED"}:
                for field, value in normalized.items():
                    if field.endswith("_key") \
                            and isinstance(value, str) \
                            and value in by_key \
                            and by_key[value]["row_status"] in (
                                "HELD", "REJECTED"):
                        return int(by_key[value]["id"])
            if "W-AGGREGATE-PARENT" in codes:
                for field in ("contract_key", "lease_key"):
                    value = normalized.get(field)
                    if value in by_key:
                        return int(by_key[value]["id"])
            return None

        direct_root = {}
        for row in rows:
            direct_root[int(row["id"])] = _direct_root(
                row, by_row.get(int(row["id"]), []))
        items = []
        for row in rows:
            row_errors = by_row.get(int(row["id"]), [])
            root_id = direct_root[int(row["id"])]
            chain = None
            if root_id is not None:
                chain = [int(row["id"])]
                seen = {int(row["id"])}
                cursor = root_id
                while cursor is not None and cursor not in seen:
                    chain.insert(0, cursor)
                    seen.add(cursor)
                    cursor = direct_root.get(cursor)
                root_id = chain[0]
            items.append({
                "staging_row_id": int(row["id"]),
                "source_record_key": row["source_record_key"],
                "object_category": row["object_category"],
                "row_status": row["row_status"],
                "candidate_flag": int(row["candidate_flag"]),
                "disposition": row["disposition"],
                "errors": [{
                    "code": e["error_code"],
                    "severity": e["severity"],
                    "message": e["message"],
                } for e in row_errors],
                "root_cause_row_id": root_id,
                "dependency_chain": chain,
                "_normalized": _loads(row["normalized_payload"]) or {},
            })
        return items

    @router.get("/jobs/{job_id}/error-report",
                dependencies=[Depends(g106_read)])
    def get_error_report(job_id: int, error_code: str = None,
                         source_key: str = None,
                         contract_key: str = None, page: int = 1,
                         actor=Depends(require_actor)):
        if page < 1:
            invalid("page は 1 以上です")

        def operation(db):
            job_or_404(db, job_id)
            items = _report_items(db, job_id)
            if error_code:
                items = [i for i in items if any(
                    e["code"] == error_code for e in i["errors"])]
            if source_key:
                items = [i for i in items
                         if source_key in i["source_record_key"]]
            if contract_key:
                def _matches(item):
                    if item["source_record_key"] == contract_key:
                        return True
                    return any(
                        isinstance(v, str) and v == contract_key
                        for k, v in item["_normalized"].items()
                        if k.endswith("_key") or k == "contract_code")
                items = [i for i in items if _matches(i)]
            total = len(items)
            start = (page - 1) * 500
            page_items = items[start:start + 500]
            for item in page_items:
                item.pop("_normalized", None)
            return {"job_id": job_id, "total": total, "page": page,
                    "page_size": 500,
                    "pages": (total + 499) // 500 if total else 0,
                    "items": page_items}
        return write(operation)

    @router.post("/jobs/{job_id}/error-report",
                 dependencies=[Depends(g106_write)])
    def generate_error_report(job_id: int,
                              actor=Depends(require_actor)):
        def operation(db):
            job_or_404(db, job_id, lock=True)
            items = _report_items(db, job_id)
            for item in items:
                item.pop("_normalized", None)
            version = db.execute(
                """SELECT COUNT(*) AS n FROM file_links
                   WHERE tenant_id=? AND entity_type='IMPORT_JOB'
                     AND entity_id=? AND link_role='REPORT'""",
                (TENANT_ID, job_id)).fetchone()["n"] + 1
            report = {"job_id": job_id, "version": version,
                      "generated_at": datetime.utcnow().strftime(
                          "%Y-%m-%d %H:%M:%S.%f"),
                      "total_rows": len(items),
                      "total_errors": sum(
                          len(i["errors"]) for i in items),
                      "items": items}
            content = _canonical(report).encode("utf-8")
            digest = hashlib.sha256(content).hexdigest()
            storage_dir = os.environ.get(
                "ATTACHMENT_STORAGE_DIR") or "/app/attachments"
            storage_key = (f"g106-reports/{job_id}/error-report-"
                           f"v{version}-{digest[:12]}.json")
            target = os.path.join(storage_dir, storage_key)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(content)
            file_id = insert(db, actor, "stored_files", {
                "storage_key": storage_key,
                "original_name":
                    f"g106-error-report-job{job_id}-v{version}.json",
                "mime_type": "application/json",
                "size_bytes": len(content), "sha256": digest,
                "uploaded_by": actor.user_id, "status": "ACTIVE",
            })
            insert(db, actor, "file_links", {
                "file_id": file_id, "entity_type": "IMPORT_JOB",
                "entity_id": job_id, "link_role": "REPORT",
                "visibility_class": "INTERNAL",
                "linked_by": actor.user_id,
            })
            audit106(db, actor, "g106.jobs.error_report",
                     "onboarding_import_jobs", job_id,
                     ref=f"version={version} sha256={digest[:12]}")
            return {"job_id": job_id, "report_version": version,
                    "report_file_id": file_id, "report_hash": digest,
                    "total_rows": report["total_rows"],
                    "total_errors": report["total_errors"]}
        return write(operation)

    @router.get("/jobs/{job_id}/error-report.csv",
                dependencies=[Depends(g106_read)])
    def get_error_report_csv(job_id: int,
                             actor=Depends(require_actor)):
        from fastapi.responses import PlainTextResponse

        def operation(db):
            job_or_404(db, job_id)
            items = _report_items(db, job_id)
            buffer = io.StringIO()
            writer = csv.writer(buffer)

            def guard(cell):
                # Section 3.7 spreadsheet formula-injection guard.
                text = "" if cell is None else str(cell)
                if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
                    return "'" + text
                return text
            writer.writerow(["staging_row_id", "source_record_key",
                             "error_code", "severity", "message"])
            for item in items:
                for error in item["errors"]:
                    writer.writerow([
                        item["staging_row_id"],
                        guard(item["source_record_key"]),
                        guard(error["code"]), guard(error["severity"]),
                        guard(error["message"])])
            return buffer.getvalue()
        return PlainTextResponse(
            write(operation), media_type="text/csv; charset=utf-8")

    @router.post("/jobs/{job_id}/error-report/revalidate",
                 dependencies=[Depends(g106_write)])
    def revalidate_with_diff(job_id: int,
                             actor=Depends(require_actor)):
        def snapshot(db):
            return {(int(r["staging_row_id"]), r["error_code"])
                    for r in db.execute(
                        """SELECT staging_row_id, error_code
                           FROM import_errors
                           WHERE tenant_id=? AND job_id=?
                             AND staging_row_id IS NOT NULL""",
                        (TENANT_ID, job_id)).fetchall()}

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            if job["status"] not in ("VALIDATION_DONE", "VALIDATING",
                                     "PARSE_FAILED"):
                conflict("E-FILE-STATE: 再校验できる job 状態では"
                         "ありません")
            before = snapshot(db)
            template = find_template(db, job["template_code"],
                                     job["template_version"])
            summary = validate_job_rows(db, actor, job, template)
            after = snapshot(db)
            audit106(db, actor, "g106.jobs.revalidate_diff",
                     "onboarding_import_jobs", job_id)
            return {
                "job_id": job_id, "validation": summary,
                "added": [{"staging_row_id": r, "code": c}
                          for r, c in sorted(after - before)],
                "removed": [{"staging_row_id": r, "code": c}
                            for r, c in sorted(before - after)],
            }
        return write(operation)

    # ---- section 8.5 subset / completeness judgements --------------
    def subset_status(db, job):
        rows = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? ORDER BY id""",
            (TENANT_ID, job["id"])).fetchall()
        children = {}
        for row in rows:
            normalized = _loads(row["normalized_payload"]) or {}
            parent_key = normalized.get("contract_key") \
                or normalized.get("lease_key")
            if row["object_category"] in ("CONTRACT_UNIT",
                                          "LEASE_PARTY") and parent_key:
                children.setdefault(parent_key, []).append(row)
        split_groups = 0
        groups = 0
        for row in rows:
            if row["object_category"] not in ("MGMT_CONTRACT",
                                              "LEASE"):
                continue
            members = children.get(row["source_record_key"], [])
            if not members:
                continue
            groups += 1
            posted = [row] + members
            flags = [r["target_entity_id"] is not None
                     for r in posted]
            if any(flags) and not all(flags):
                split_groups += 1
        return {
            "job_id": int(job["id"]), "track": job["track"],
            "job_status": job["status"],
            "total_rows": len(rows),
            "candidate_rows": sum(
                1 for r in rows if int(r["candidate_flag"]) == 1),
            "posted_rows": sum(
                1 for r in rows if r["target_entity_id"] is not None),
            "aggregate_groups": groups,
            "split_groups": split_groups,
            "subset_posted": job["status"] == "POSTED",
            "subset_satisfied": split_groups == 0,
        }

    def plan_completeness(db, plan):
        scopes = _loads(plan["required_scopes"]) or {}
        categories = {}
        overall = True
        for category, entry in scopes.items():
            if not isinstance(entry, dict) \
                    or entry.get("status") != "REQUIRED":
                continue
            keys = entry.get("identity_keys") or []
            landed = {r["source_record_key"] for r in db.execute(
                """SELECT sr.source_record_key
                   FROM import_staging_rows sr
                   JOIN onboarding_import_jobs j
                     ON j.tenant_id=sr.tenant_id AND j.id=sr.job_id
                   WHERE sr.tenant_id=? AND j.plan_id=?
                     AND sr.object_category=?
                     AND sr.target_entity_id IS NOT NULL""",
                (TENANT_ID, plan["id"], category)).fetchall()}
            missing = [k for k in keys if k not in landed]
            categories[category] = {
                "required_keys": keys,
                "landed_keys": sorted(landed & set(keys)),
                "missing_keys": missing,
                "complete": not missing,
            }
            overall = overall and not missing
        return {"plan_id": int(plan["id"]),
                "plan_status": plan["status"],
                "categories": categories, "complete": overall}

    @router.get("/jobs/{job_id}/completeness",
                dependencies=[Depends(g106_read)])
    def get_job_completeness(job_id: int,
                             actor=Depends(require_actor)):
        def operation(db):
            job = job_or_404(db, job_id)
            plan = get(db, "onboarding_plans", job["plan_id"])
            return {"job_id": job_id,
                    "subset": subset_status(db, job),
                    "plan_completeness": plan_completeness(db, plan)}
        return write(operation)

    @router.get("/plans/{plan_id}/completeness",
                dependencies=[Depends(g106_read)])
    def get_plan_completeness(plan_id: int,
                              actor=Depends(require_actor)):
        def operation(db):
            plan = get(db, "onboarding_plans", plan_id)
            jobs = db.execute(
                """SELECT * FROM onboarding_import_jobs
                   WHERE tenant_id=? AND plan_id=? ORDER BY id""",
                (TENANT_ID, plan_id)).fetchall()
            return {"plan_completeness": plan_completeness(db, plan),
                    "job_subsets": [subset_status(db, j) for j in jobs]}
        return write(operation)

    # -- B5 module B: dry-run (spec 9.1), approval recheck support --
    # (spec sections 9.1 / 9.2 / 9.3; build brief section 5)
    DRY_RUN_AMOUNT_FIELDS = {
        "OPENING_BALANCE": "proven_amount",
        "UNALLOCATED_PAYMENT": "amount",
        "OPENING_RECEIVABLE": "amount",
        "DEPOSIT_HELD": "received_amount",
        "ADVANCE_TAKEN_OVER": "opening_receivable_amount",
        "MGMT_FEE_CARRYOVER": "amount",
        "REPAIR_PAYABLE_UNRESERVED": "amount",
        "REPAIR_PAYABLE_RESERVED": "unpaid_amount",
        "SETTLED_UNREMITTED": "amount",
        "REMITTANCE_UNKNOWN": "amount",
        "UNRESOLVED": "amount",
        "UNIT": "advertised_rent",
        "LEASE": "rent_amount",
    }

    def build_dry_run_report(db, job):
        """Landing prediction for the job's current candidate set.
        Read-only over business entities: counts and amounts per
        category, the deposit equation per F4 row, the fund equation
        per F1 account (proven = attributed + unidentified + free),
        share totals per unit, and the conflict list (held/rejected
        rows with their codes, predicted root collisions, predicted
        attribution overflow)."""
        rows = db.execute(
            """SELECT * FROM import_staging_rows
               WHERE tenant_id=? AND job_id=? ORDER BY id""",
            (TENANT_ID, job["id"])).fetchall()
        errors = {}
        for err in db.execute(
                """SELECT staging_row_id, error_code FROM import_errors
                   WHERE tenant_id=? AND job_id=?
                     AND staging_row_id IS NOT NULL ORDER BY id""",
                (TENANT_ID, job["id"])).fetchall():
            errors.setdefault(int(err["staging_row_id"]), []).append(
                err["error_code"])
        counts = {"total": len(rows), "candidates": 0,
                  "by_status": {}, "by_category": {}}
        amounts = {}
        conflicts = []
        idempotent = []
        deposit_equation = []
        fund_accounts = {}
        share_totals = {}
        for row in rows:
            status = row["row_status"]
            counts["by_status"][status] = \
                counts["by_status"].get(status, 0) + 1
            category = row["object_category"] or "UNKNOWN"
            counts["by_category"][category] = \
                counts["by_category"].get(category, 0) + 1
            payload = _loads(row["normalized_payload"]) or {}
            candidate = int(row["candidate_flag"]) == 1
            if candidate:
                counts["candidates"] += 1
                field = DRY_RUN_AMOUNT_FIELDS.get(category)
                value = payload.get(field) if field else None
                if isinstance(value, (int, float)) \
                        and not isinstance(value, bool):
                    amounts[category] = amounts.get(category, 0) + value
                key = job_identity_key(job, row)
                root = find_root(db, key)
                if root is not None:
                    if row["payload_hash"] == \
                            current_root_hash(db, root):
                        idempotent.append({
                            "staging_row_id": int(row["id"]),
                            "source_record_key":
                                row["source_record_key"],
                            "source_identity_key": key})
                    else:
                        conflicts.append({
                            "type": "E-DUP-ROOT",
                            "staging_row_id": int(row["id"]),
                            "source_record_key":
                                row["source_record_key"],
                            "source_identity_key": key,
                            "detail": "既存根と payload が異なります"
                                      "（落位時は E-DUP-ROOT）"})
            if status in ("HELD", "REJECTED"):
                conflicts.append({
                    "type": "ROW_BLOCKED",
                    "staging_row_id": int(row["id"]),
                    "source_record_key": row["source_record_key"],
                    "row_status": status,
                    "error_codes": errors.get(int(row["id"]), [])})
            if not candidate:
                continue
            if category == "DEPOSIT_HELD":
                received = payload.get("received_amount") or 0
                refunded = payload.get("refunded_amount") or 0
                transferred = payload.get("transferred_amount") or 0
                deposit_equation.append({
                    "lease_key": payload.get("lease_key"),
                    "agreed_amount": payload.get("agreed_amount"),
                    "received_amount": received,
                    "refunded_amount": refunded,
                    "transferred_amount": transferred,
                    "held_amount": received - refunded - transferred,
                    "balanced": received - refunded - transferred >= 0})
                if payload.get("account_key"):
                    entry = fund_accounts.setdefault(
                        str(payload["account_key"]),
                        {"proven": 0, "unidentified": 0,
                         "attributed": 0})
                    entry["attributed"] += received
            elif category == "OPENING_BALANCE":
                entry = fund_accounts.setdefault(
                    str(payload.get("account_key")),
                    {"proven": 0, "unidentified": 0, "attributed": 0})
                entry["proven"] += payload.get("proven_amount") or 0
                entry["unidentified"] += \
                    payload.get("unidentified_amount") or 0
            elif category == "UNALLOCATED_PAYMENT":
                if payload.get("account_key"):
                    entry = fund_accounts.setdefault(
                        str(payload["account_key"]),
                        {"proven": 0, "unidentified": 0,
                         "attributed": 0})
                    entry["attributed"] += payload.get("amount") or 0
            elif category == "SHARE":
                unit_key = str(payload.get("unit_key"))
                num = payload.get("share_numerator")
                den = payload.get("share_denominator")
                if num and den:
                    total = share_totals.setdefault(
                        unit_key, Fraction(0, 1))
                    share_totals[unit_key] = total + Fraction(num, den)
        fund_equation = []
        for account_key in sorted(fund_accounts):
            entry = fund_accounts[account_key]
            free = (entry["proven"] - entry["unidentified"]
                    - entry["attributed"])
            fund_equation.append({
                "account_key": account_key, "proven": entry["proven"],
                "unidentified": entry["unidentified"],
                "attributed": entry["attributed"],
                "unattributed_free": free, "overflow": free < 0})
            if free < 0:
                conflicts.append({
                    "type": "E-SEGMENT-OVERFLOW",
                    "account_key": account_key,
                    "detail": "帰属宣言の合計が F1 証明額を超えます"})
        return {
            "job_id": int(job["id"]), "job_code": job["job_code"],
            "track": job["track"],
            "generated_at": datetime.utcnow().strftime(
                "%Y-%m-%d %H:%M:%S.%f"),
            "counts": counts,
            "amounts_by_category": amounts,
            "deposit_equation": deposit_equation,
            "fund_equation": fund_equation,
            "share_totals": [
                {"unit_key": key,
                 "total": f"{total.numerator}/{total.denominator}",
                 "complete": total == 1}
                for key, total in sorted(share_totals.items())],
            "conflicts": conflicts,
            "idempotent_predicted": idempotent,
        }

    @router.post("/jobs/{job_id}/dry-run",
                 dependencies=[Depends(g106_write)])
    def dry_run_job(job_id: int, payload: dict,
                    actor=Depends(require_actor)):
        body_of(payload, ())

        def operation(db):
            job = job_or_404(db, job_id, lock=True)
            lock_namespace(db, job)
            if job["status"] not in ("VALIDATION_DONE", "DRY_RUN_DONE",
                                     "DRY_RUN_FAILED"):
                conflict("E-DRYRUN-STATE: 試導入できるのは "
                         "VALIDATION_DONE / DRY_RUN_DONE / "
                         "DRY_RUN_FAILED の job のみです")
            transition_job(db, actor, job, "DRY_RUNNING")
            try:
                report = build_dry_run_report(db, job)
            except Exception:
                transition_job(db, actor, job, "DRY_RUN_FAILED",
                               note="dry-run prediction failed")
                raise
            content = _canonical(report).encode("utf-8")
            digest = hashlib.sha256(content).hexdigest()
            version = int(db.execute(
                """SELECT COALESCE(MAX(version), 0) AS v
                   FROM import_dry_run_reports
                   WHERE tenant_id=? AND job_id=?""",
                (TENANT_ID, job_id)).fetchone()["v"]) + 1
            storage_dir = os.environ.get(
                "ATTACHMENT_STORAGE_DIR") or "/app/attachments"
            storage_key = (f"g106-reports/{job_id}/dry-run-"
                           f"v{version}-{digest[:12]}.json")
            target = os.path.join(storage_dir, storage_key)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(content)
            file_id = insert(db, actor, "stored_files", {
                "storage_key": storage_key,
                "original_name":
                    f"g106-dry-run-job{job_id}-v{version}.json",
                "mime_type": "application/json",
                "size_bytes": len(content), "sha256": digest,
                "uploaded_by": actor.user_id, "status": "ACTIVE",
            })
            insert(db, actor, "file_links", {
                "file_id": file_id, "entity_type": "IMPORT_JOB",
                "entity_id": job_id, "link_role": "REPORT",
                "visibility_class": "INTERNAL",
                "linked_by": actor.user_id,
            })
            summary = {
                "counts": report["counts"],
                "amounts_by_category": report["amounts_by_category"],
                "conflict_count": len(report["conflicts"]),
                "conflicts": report["conflicts"],
                "fund_equation": report["fund_equation"],
                "deposit_equation": report["deposit_equation"],
            }
            report_id = insert(db, actor, "import_dry_run_reports", {
                "job_id": job_id, "version": version,
                "report_hash": digest, "report_file_id": file_id,
                "summary": _canonical(summary),
            })
            transition_job(db, actor, job, "DRY_RUN_DONE")
            audit106(db, actor, "g106.jobs.dry_run",
                     "onboarding_import_jobs", job_id,
                     ref=f"version={version} sha256={digest[:12]}")
            return {"job_id": job_id, "version": version,
                    "report_id": report_id, "report_file_id": file_id,
                    "report_hash": digest, "summary": summary,
                    "job_status": "DRY_RUN_DONE"}
        return write(operation)

    @router.get("/jobs/{job_id}/dry-run-reports",
                dependencies=[Depends(g106_read)])
    def list_dry_run_reports(job_id: int,
                             actor=Depends(require_actor)):
        def operation(db):
            job_or_404(db, job_id)
            rows = db.execute(
                """SELECT * FROM import_dry_run_reports
                   WHERE tenant_id=? AND job_id=? ORDER BY version""",
                (TENANT_ID, job_id)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    # -- B6 module A: operation_cases (spec 11.4) ----------------------
    # Case registry for operational matters. Existing records keep
    # their own form (B6-C-4); a case is an additive companion record
    # pointing at the existing record through ref_object. Closure
    # requires closure_basis (INV-K). go_live_impact defaults follow
    # the module A rule table (build brief sections 3.2/3.3):
    #   UNRESOLVED_FOLLOWUP  BLOCKING when the section 10.6 conditions
    #                        hold (evidence missing / suspected
    #                        unregistered debt), else NON_BLOCKING
    #   REVERSAL_BLOCKED     NON_BLOCKING (the reversal itself stays
    #                        refused by E-REVERSAL-DEPENDENCY; the case
    #                        is the tracking / escalation record)
    #   POST_UNKNOWN         BLOCKING
    #   QUALIFICATION_SUSPENDED BLOCKING
    #   ANCHOR_FAILURE       BLOCKING
    #   MIGRATION_OBLIGATION BLOCKING when the obligation type is
    #                        fund-attribution related (name carries a
    #                        fund marker), else NON_BLOCKING
    #   OTHER                NON_BLOCKING
    # An explicit go_live_impact in the creation payload overrides the
    # default.
    CASE_TYPES = (
        "UNRESOLVED_FOLLOWUP", "REVERSAL_BLOCKED", "POST_UNKNOWN",
        "QUALIFICATION_SUSPENDED", "ANCHOR_FAILURE",
        "MIGRATION_OBLIGATION", "OTHER")
    CASE_EDGES = {
        "OPEN": {"IN_PROGRESS", "ESCALATED"},
        "IN_PROGRESS": {"RESOLVED", "ESCALATED"},
        "ESCALATED": {"IN_PROGRESS", "RESOLVED"},
        "RESOLVED": set(),
    }
    CASE_DUE_REQUIRED = {
        "MIGRATION_OBLIGATION", "UNRESOLVED_FOLLOWUP", "POST_UNKNOWN"}
    FUND_OBLIGATION_MARKERS = (
        "REMITTANCE", "SETTLEMENT", "DEPOSIT", "PAYMENT", "FUND")

    def case_default_impact(case_type, *, obligation_type=None):
        if case_type in ("POST_UNKNOWN", "QUALIFICATION_SUSPENDED",
                         "ANCHOR_FAILURE"):
            return "BLOCKING"
        if case_type == "MIGRATION_OBLIGATION":
            text = str(obligation_type or "").upper()
            if any(marker in text for marker in FUND_OBLIGATION_MARKERS):
                return "BLOCKING"
            return "NON_BLOCKING"
        return "NON_BLOCKING"

    def case_present(db, row):
        out = present(row)
        if row["ref_object_type"] == "migration_batch_items":
            item = db.execute(
                """SELECT source_payload FROM migration_batch_items
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, row["ref_object_id"])).fetchone()
            out["amount"] = (f11_payload_amount(item["source_payload"])
                             if item is not None else None)
        return out

    def create_case_row(db, actor, *, case_code, case_type, ref_type,
                        ref_id, owner, due, impact, confirmation=None):
        case_id = insert_append(db, actor, "operation_cases", {
            "case_code": case_code, "case_type": case_type,
            "ref_object_type": ref_type, "ref_object_id": ref_id,
            "owner_user_id": owner, "due_date": due, "status": "OPEN",
            "closure_basis": None, "go_live_impact": impact,
            "customer_confirmation": (_canonical(confirmation)
                                      if confirmation is not None
                                      else None),
        })
        audit106(db, actor, "g106.operation_cases.created",
                 "operation_cases", case_id, ref=case_type,
                 note={"case_code": case_code})
        return case_id

    def ensure_case(db, actor, *, code_base, case_type, ref_type,
                    ref_id, owner, due, impact):
        """Idempotent companion-case creation for the existing-record
        connection points: an unresolved case for the same ref is
        reused, never duplicated."""
        existing = db.execute(
            """SELECT id FROM operation_cases WHERE tenant_id=?
               AND case_type=? AND ref_object_type=? AND ref_object_id=?
               AND status IN ('OPEN', 'IN_PROGRESS', 'ESCALATED')
               ORDER BY id LIMIT 1""",
            (TENANT_ID, case_type, ref_type, ref_id)).fetchone()
        if existing is not None:
            return int(existing["id"]), False
        code = code_base
        suffix = 1
        while db.execute(
                """SELECT 1 FROM operation_cases
                   WHERE tenant_id=? AND case_code=?""",
                (TENANT_ID, code)).fetchone() is not None:
            suffix += 1
            code = f"{code_base}-{suffix}"
        case_id = create_case_row(
            db, actor, case_code=code, case_type=case_type,
            ref_type=ref_type, ref_id=ref_id, owner=owner, due=due,
            impact=impact)
        return case_id, True

    def link_obligation_case(db, actor, note_id):
        """T-10 (C-B6-7): a PENDING / UNKNOWN obligation note spawns
        its MIGRATION_OBLIGATION case in the note's own transaction.
        The case_code is derived deterministically from the note id
        (MC-<note_id>) so the (tenant, case_code) uniqueness makes a
        second spawn structurally impossible. Unassigned notes spawn
        nothing: assignment is required first (the bulk link endpoint
        picks them up once assigned)."""
        note = db.execute(
            """SELECT * FROM migration_obligation_notes
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, note_id)).fetchone()
        if note is None or note["status"] not in ("PENDING", "UNKNOWN"):
            return None
        if not note["assignee_user_id"]:
            return None
        code = f"MC-{note_id}"
        existing = db.execute(
            """SELECT id FROM operation_cases
               WHERE tenant_id=? AND case_code=?""",
            (TENANT_ID, code)).fetchone()
        if existing is not None:
            return int(existing["id"])
        return create_case_row(
            db, actor, case_code=code,
            case_type="MIGRATION_OBLIGATION",
            ref_type="MIGRATION_OBLIGATION_NOTE", ref_id=int(note_id),
            owner=int(note["assignee_user_id"]), due=note["due_date"],
            impact=case_default_impact(
                "MIGRATION_OBLIGATION",
                obligation_type=note["obligation_type"]))

    def link_unresolved_case(db, actor, item_id, payload):
        """F11 connection point (B6-C-4): a landed UNRESOLVED root
        spawns its UNRESOLVED_FOLLOWUP case (code UF-<item_id>). The
        impact follows section 10.6: evidence missing or a suspected
        unregistered debt makes the matter BLOCKING."""
        owner = resolve_user_id(db, payload.get("assignee_key"))
        if owner is None:
            return None
        code = f"UF-{item_id}"
        existing = db.execute(
            """SELECT id FROM operation_cases
               WHERE tenant_id=? AND case_code=?""",
            (TENANT_ID, code)).fetchone()
        if existing is not None:
            return int(existing["id"])
        evidence = any(payload.get(key)
                       for key in D_UNRESOLVED_EVIDENCE_FIELDS)
        blocking = (not evidence) or bool(
            payload.get("suspected_unregistered_debt"))
        return create_case_row(
            db, actor, case_code=code,
            case_type="UNRESOLVED_FOLLOWUP",
            ref_type="migration_batch_items", ref_id=int(item_id),
            owner=owner, due=payload.get("follow_up_due"),
            impact="BLOCKING" if blocking else "NON_BLOCKING")

    @router.post("/operation-cases/link-obligation-notes",
                 dependencies=[Depends(g106_write)])
    def link_obligation_notes(actor=Depends(require_actor)):
        """T-10 bulk link: one pass over the PENDING / UNKNOWN notes
        that predate B6 (or were left unassigned); re-running spawns
        nothing twice (deterministic case_code)."""
        def operation(db):
            notes = db.execute(
                """SELECT id FROM migration_obligation_notes
                   WHERE tenant_id=? AND status IN ('PENDING', 'UNKNOWN')
                   ORDER BY id""", (TENANT_ID,)).fetchall()
            created = 0
            skipped_unassigned = 0
            already_linked = 0
            for note in notes:
                note_id = int(note["id"])
                before = db.execute(
                    """SELECT id FROM operation_cases
                       WHERE tenant_id=? AND case_code=?""",
                    (TENANT_ID, f"MC-{note_id}")).fetchone()
                if before is not None:
                    already_linked += 1
                    continue
                case_id = link_obligation_case(db, actor, note_id)
                if case_id is None:
                    skipped_unassigned += 1
                else:
                    created += 1
            audit106(db, actor, "g106.operation_cases.bulk_link",
                     "migration_obligation_notes", 0,
                     note={"created": created,
                           "skipped_unassigned": skipped_unassigned,
                           "already_linked": already_linked})
            return {"created": created,
                    "skipped_unassigned": skipped_unassigned,
                    "already_linked": already_linked}
        return write(operation)

    # Spec 19-7 threshold: an anchoring failure that is still
    # outstanding more than this many hours after it occurred is a
    # long-term anchor-channel failure.
    ANCHOR_FAILURE_ESCALATION_HOURS = 72

    def _anchor_failure_notice(db, actor, case):
        """Spec 19-7 customer notice for one long-failed anchor case.

        Generated through the same LOCAL incident_notices path the
        local-notice endpoint writes (source LOCAL, OPEN,
        ALL_TENANTS), with a deterministic notice_key per case so a
        re-run of the sweep never creates a second notice for the
        same case. The wording states facts only (the anchoring has
        not completed; retry and recovery work continue) and never
        speaks of data loss. Returns True when a notice was created.
        """
        notice_key = f"ANCHOR-FAIL-CASE-{int(case['id'])}"
        existing = db.execute(
            """SELECT id FROM incident_notices WHERE tenant_id=?
               AND notice_key=?""",
            (TENANT_ID, notice_key)).fetchone()
        if existing is not None:
            return False
        if case["ref_object_type"] == "audit_anchors":
            anchor = db.execute(
                """SELECT anchor_request_id, created_at
                   FROM audit_anchors WHERE tenant_id=? AND id=?""",
                (TENANT_ID, case["ref_object_id"])).fetchone()
            request_id = (anchor["anchor_request_id"]
                          if anchor is not None else
                          str(case["ref_object_id"]))
            failed_at = (anchor["created_at"]
                         if anchor is not None else None)
            subject = f"锚定要求 {request_id}"
            when = (f"（失敗発生：{failed_at}）"
                    if failed_at is not None else "")
        else:
            subject = ("锚定通道の検証異常による锚定停止 "
                       f"(trigger {int(case['ref_object_id'])})")
            when = ""
        title = "锚定通道の長期障害のお知らせ"
        body = (f"{subject} の外部锚定が失敗したまま72時間を"
                f"超えて継続しています{when}。外部锚定はまだ"
                "完了していません。再試行と復旧作業を継続して"
                "います。")
        db.execute(
            """INSERT INTO incident_notices
               (tenant_id, notice_key, title, body, severity, status,
                effective_from, effective_to, visible_scope,
                visible_tenants, source, signature, supersedes_id,
                created_by, created_at)
               VALUES (?,?,?,?, 'HIGH', 'OPEN', NULL, NULL,
                       'ALL_TENANTS', NULL, 'LOCAL', NULL, NULL, ?,
                       UTC_TIMESTAMP())""",
            (TENANT_ID, notice_key, title, body, actor.user_id))
        notice_id = db.execute(
            "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]
        audit106(db, actor, "g106.incident_notice.auto_create",
                 "incident_notices", notice_id, ref=notice_key,
                 note=(f"spec 19-7: anchor failure case "
                       f"{int(case['id'])} outstanding >72h"))
        return True

    @router.post("/operation-cases/escalate-overdue",
                 dependencies=[Depends(g106_write)])
    def escalate_overdue_cases(actor=Depends(require_actor)):
        """Spec 11.4 / F11: matters past their due date escalate.

        Spec 19-7 (B9 rework): ANCHOR_FAILURE matters carry no
        due_date, so the due-date branch can never reach them. A
        second branch therefore escalates an ANCHOR_FAILURE matter
        whose failure is still outstanding more than 72 hours after
        it occurred (the referenced audit_anchors row is still
        FAILED / RETRY_EXHAUSTED, or the referenced SUSPENSION
        trigger is still PENDING), measured on the same DB clock
        (UTC_TIMESTAMP) that stamps the failure records and that
        the due-date branch above already uses (CURRENT_DATE).
        Each such escalation also generates the factual customer
        notice of spec 19-7 through the LOCAL notice path.
        """
        def operation(db):
            rows = db.execute(
                """SELECT * FROM operation_cases WHERE tenant_id=?
                   AND status IN ('OPEN', 'IN_PROGRESS')
                   AND due_date IS NOT NULL
                   AND due_date < CURRENT_DATE ORDER BY id""",
                (TENANT_ID,)).fetchall()
            escalated = []
            for row in rows:
                update(db, actor, "operation_cases", row,
                       {"status": "ESCALATED"})
                audit106(db, actor, "g106.operation_cases.transition",
                         "operation_cases", row["id"],
                         ref=f"{row['status']}->ESCALATED",
                         note="overdue sweep")
                escalated.append(int(row["id"]))
            anchor_rows = db.execute(
                """SELECT c.* FROM operation_cases c
                   WHERE c.tenant_id=? AND c.case_type='ANCHOR_FAILURE'
                     AND c.status IN ('OPEN', 'IN_PROGRESS')
                     AND (
                       (c.ref_object_type='audit_anchors' AND EXISTS (
                           SELECT 1 FROM audit_anchors a
                           WHERE a.tenant_id=c.tenant_id
                             AND a.id=c.ref_object_id
                             AND a.status IN ('FAILED',
                                              'RETRY_EXHAUSTED')
                             AND a.created_at < UTC_TIMESTAMP()
                                 - INTERVAL ? HOUR))
                       OR
                       (c.ref_object_type='anchor_triggers' AND EXISTS (
                           SELECT 1 FROM anchor_triggers t
                           WHERE t.tenant_id=c.tenant_id
                             AND t.id=c.ref_object_id
                             AND t.trigger_kind='SUSPENSION'
                             AND t.process_status='PENDING'
                             AND t.created_at < UTC_TIMESTAMP()
                                 - INTERVAL ? HOUR))
                     )
                   ORDER BY c.id""",
                (TENANT_ID, ANCHOR_FAILURE_ESCALATION_HOURS,
                 ANCHOR_FAILURE_ESCALATION_HOURS)).fetchall()
            anchor_escalated = []
            notices_created = 0
            for row in anchor_rows:
                if int(row["id"]) in escalated:
                    continue
                update(db, actor, "operation_cases", row,
                       {"status": "ESCALATED"})
                audit106(db, actor, "g106.operation_cases.transition",
                         "operation_cases", row["id"],
                         ref=f"{row['status']}->ESCALATED",
                         note="anchor failure >72h sweep (spec 19-7)")
                escalated.append(int(row["id"]))
                anchor_escalated.append(int(row["id"]))
                if _anchor_failure_notice(db, actor, row):
                    notices_created += 1
            return {"escalated": escalated, "count": len(escalated),
                    "anchor_escalated": anchor_escalated,
                    "notices_created": notices_created}
        return write(operation)

    @router.post("/operation-cases", status_code=201,
                 dependencies=[Depends(g106_write)])
    def create_operation_case(payload: dict,
                              actor=Depends(require_actor)):
        values = body_of(
            payload,
            ("case_code", "case_type", "ref_object_type",
             "ref_object_id", "owner_user_id", "due_date",
             "go_live_impact", "customer_confirmation"),
            required=("case_type", "ref_object_type", "ref_object_id"))
        case_type = values.get("case_type")
        if case_type not in CASE_TYPES:
            invalid(f"E-CASE-TYPE: case_type must be one of "
                    f"{', '.join(CASE_TYPES)}")
        owner = values.get("owner_user_id")
        if not _is_int(owner):
            invalid("E-CASE-OWNER: owner_user_id is required "
                    "(unassigned cases are refused)")
        ref_id = values.get("ref_object_id")
        if not _is_int(ref_id):
            invalid("E-CASE-REF: ref_object_id must be an integer")
        ref_type = _check_str(values.get("ref_object_type"),
                              "ref_object_type", 64)
        due = values.get("due_date")
        if due is not None:
            if not isinstance(due, str):
                invalid("E-CASE-DUE: due_date must be a date string")
            try:
                datetime.strptime(due, "%Y-%m-%d")
            except ValueError:
                invalid("E-CASE-DUE: due_date must be YYYY-MM-DD")
        if case_type in CASE_DUE_REQUIRED and not due:
            invalid(f"E-CASE-DUE: due_date is required for "
                    f"{case_type}")
        impact = values.get("go_live_impact")
        if impact is not None and impact not in ("BLOCKING",
                                                 "NON_BLOCKING"):
            invalid("E-CASE-IMPACT: go_live_impact must be BLOCKING "
                    "or NON_BLOCKING")
        if impact is None:
            impact = case_default_impact(case_type)
        confirmation = values.get("customer_confirmation")
        if confirmation is not None and not isinstance(confirmation,
                                                        dict):
            invalid("E-CASE-CONFIRMATION: customer_confirmation must "
                    "be an object")
        provided_code = values.get("case_code")
        if provided_code is not None:
            provided_code = _check_str(provided_code, "case_code", 32)

        def operation(db):
            user = db.execute(
                "SELECT id FROM users WHERE id=?",
                (owner,)).fetchone()
            if user is None:
                invalid("E-CASE-OWNER: owner user does not exist")
            code = provided_code
            if code is not None:
                if db.execute(
                        """SELECT 1 FROM operation_cases
                           WHERE tenant_id=? AND case_code=?""",
                        (TENANT_ID, code)).fetchone() is not None:
                    conflict(f"E-CASE-CODE-DUP: case_code {code} "
                             f"already exists in this tenant")
            else:
                for _attempt in range(5):
                    candidate = "OC-" + uuid.uuid4().hex[:12].upper()
                    if db.execute(
                            """SELECT 1 FROM operation_cases
                               WHERE tenant_id=? AND case_code=?""",
                            (TENANT_ID, candidate)).fetchone() is None:
                        code = candidate
                        break
                if code is None:
                    conflict("E-CASE-CODE-DUP: could not generate a "
                             "unique case_code")
            case_id = create_case_row(
                db, actor, case_code=code, case_type=case_type,
                ref_type=ref_type, ref_id=ref_id, owner=owner,
                due=due, impact=impact, confirmation=confirmation)
            return case_present(
                db, get(db, "operation_cases", case_id))
        return write(operation)

    @router.get("/operation-cases", dependencies=[Depends(g106_read)])
    def list_operation_cases(status: str = None, case_type: str = None,
                             go_live_impact: str = None,
                             actor=Depends(require_actor)):
        def operation(db):
            sql = ("SELECT * FROM operation_cases WHERE tenant_id=?")
            args = [TENANT_ID]
            for column, value in (("status", status),
                                  ("case_type", case_type),
                                  ("go_live_impact", go_live_impact)):
                if value is not None:
                    sql += f" AND {column}=?"
                    args.append(value)
            rows = db.execute(sql + " ORDER BY id",
                              tuple(args)).fetchall()
            return [case_present(db, row) for row in rows]
        return write(operation)

    @router.get("/operation-cases/{case_id}",
                dependencies=[Depends(g106_read)])
    def get_operation_case(case_id: int, actor=Depends(require_actor)):
        def operation(db):
            return case_present(db, get(db, "operation_cases", case_id))
        return write(operation)

    @router.post("/operation-cases/{case_id}/transition",
                 dependencies=[Depends(g106_write)])
    def transition_operation_case(case_id: int, payload: dict,
                                  actor=Depends(require_actor)):
        values = body_of(payload, ("to_status", "closure_basis"),
                         required=("to_status",))
        to_status = values["to_status"]

        def operation(db):
            row = get(db, "operation_cases", case_id, lock=True)
            if to_status not in CASE_EDGES.get(row["status"], set()):
                conflict(f"E-CASE-TRANSITION: {row['status']} -> "
                         f"{to_status} is not permitted")
            changes = {"status": to_status}
            if to_status == "RESOLVED":
                basis = values.get("closure_basis") \
                    or row["closure_basis"]
                if not basis or not str(basis).strip():
                    invalid("E-CASE-CLOSURE-BASIS: closure_basis "
                            "(evidence reference) is required to "
                            "resolve a case (INV-K)")
                changes["closure_basis"] = basis
            elif values.get("closure_basis") is not None:
                changes["closure_basis"] = values["closure_basis"]
            update(db, actor, "operation_cases", row, changes)
            audit106(db, actor, "g106.operation_cases.transition",
                     "operation_cases", case_id,
                     ref=f"{row['status']}->{to_status}")
            return case_present(db, get(db, "operation_cases", case_id))
        return write(operation)

    # -- B6 module A: go-live completion report (B6-C-9) ---------------
    @router.post("/go-live-report", status_code=201,
                 dependencies=[Depends(g106_write)])
    def generate_go_live_report(payload: dict,
                                actor=Depends(require_actor)):
        """Introduction completion report: stored_files versioning
        plus a file_links meta row on the plan (no plan-scoped report
        meta table exists; the dry-run / reconciliation meta tables
        are job-bound, so the link row is the meta row -- disclosed in
        the module A report). Mandatory sections: the open-case list,
        the go_live_impact split and the customer confirmation
        identity; a missing section fails generation itself."""
        values = body_of(payload, ("plan_id", "customer_confirmation"),
                         required=("plan_id",))
        plan_id = values["plan_id"]
        if not _is_int(plan_id):
            invalid("E-REPORT-PLAN: plan_id must be an integer")
        confirmation = values.get("customer_confirmation")
        if not isinstance(confirmation, dict) \
                or not confirmation.get("confirmed_by"):
            invalid("E-REPORT-CONFIRMATION: customer_confirmation with "
                    "confirmed_by is mandatory for the go-live report")

        def operation(db):
            plan = get(db, "onboarding_plans", plan_id)
            rows = db.execute(
                """SELECT * FROM operation_cases WHERE tenant_id=?
                   AND status IN ('OPEN', 'IN_PROGRESS', 'ESCALATED')
                   ORDER BY id""", (TENANT_ID,)).fetchall()
            open_cases = [case_present(db, row) for row in rows]
            split = {"BLOCKING": 0, "NON_BLOCKING": 0}
            f11_total = 0
            for case in open_cases:
                split[case["go_live_impact"]] = \
                    split.get(case["go_live_impact"], 0) + 1
                if case.get("amount"):
                    f11_total += int(case["amount"])
            blocking = d_blocking_count(db)
            report = {
                "plan_id": int(plan["id"]),
                "plan_code": plan["plan_code"],
                "generated_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
                "open_cases": open_cases,
                "open_cases_total": len(open_cases),
                "go_live_impact_counts": split,
                "f11_amount_total": f11_total,
                "blocking": blocking,
                "customer_confirmation": confirmation,
            }
            content = _canonical(report)
            digest = _sha256(content)
            version = int(db.execute(
                """SELECT COUNT(*) AS n FROM file_links
                   WHERE tenant_id=? AND entity_type='ONBOARDING_PLAN'
                     AND entity_id=? AND link_role='REPORT'""",
                (TENANT_ID, plan_id)).fetchone()["n"]) + 1
            storage_key = (f"g106/go-live/{plan_id}/"
                           f"v{version}-{digest[:12]}.json")
            data = content.encode("utf-8")
            file_id = insert(db, actor, "stored_files", {
                "storage_key": storage_key,
                "original_name": f"go-live-report-plan{plan_id}"
                                 f"-v{version}.json",
                "mime_type": "application/json",
                "size_bytes": len(data), "sha256": digest,
                "uploaded_by": actor.user_id, "status": "ACTIVE",
                "created_actor_type": "USER",
            })
            insert(db, actor, "file_links", {
                "file_id": file_id, "entity_type": "ONBOARDING_PLAN",
                "entity_id": plan_id, "link_role": "REPORT",
                "visibility_class": "INTERNAL",
                "linked_by": actor.user_id,
            })
            target = os.path.join(
                os.environ.get("ATTACHMENT_STORAGE_DIR")
                or "/app/attachments", storage_key)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(data)
            audit106(db, actor, "g106.go_live_report.generated",
                     "onboarding_plans", plan_id,
                     ref=f"version={version} sha256={digest[:12]}")
            return {"plan_id": plan_id, "version": version,
                    "report_file_id": file_id, "report_hash": digest,
                    **report}
        return write(operation)

    # -- B6 module B: parallel runs and formal cutover (spec 11.3) --
    # The vessel for parallel running, the single execution right
    # (M-076), the two-track incremental takeover with its waterline
    # (M-074), cross-plan inheritance, and the CUTOVER hard conditions
    # (M-075 / M-077). DDL for parallel_runs / parallel_run_decisions /
    # takeover_absorbed_identities and the migration_batches waterline
    # columns is owned by migration v32 (module A); this section only
    # reads and writes those objects.
    PR_TRANSITIONS = {
        "PLANNED": {"RUNNING"},
        "RUNNING": {"COMPARED"},
        "COMPARED": set(),
        "DECIDED": set(),
    }

    def pr_insert(db, table, values):
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"INSERT INTO {table} (tenant_id, {columns}) "
            f"VALUES (?, {placeholders})",
            (TENANT_ID, *values.values()))
        return db.execute("SELECT LAST_INSERT_ID() AS id").fetchone()["id"]

    def pr_get_run(db, run_id, *, lock=False):
        row = db.execute(
            "SELECT * FROM parallel_runs WHERE tenant_id=? AND id=?"
            + (" FOR UPDATE" if lock else ""),
            (TENANT_ID, run_id)).fetchone()
        if row is None:
            raise HTTPException(404, "対象データが見つかりません")
        return row

    def pr_update_run(db, run_id, values):
        assignments = ", ".join(f"{key}=?" for key in values)
        db.execute(
            f"UPDATE parallel_runs SET {assignments}, "
            "updated_at=UTC_TIMESTAMP(6) WHERE tenant_id=? AND id=?",
            (*values.values(), TENANT_ID, run_id))

    def pr_absorbed_state(db):
        """The tenant-wide ACTIVE absorbed identity state. Absorbed
        uniqueness is plan-independent (spec 21.3 partial unique), so
        the cumulative state is global: a new plan inherits it."""
        rows = db.execute(
            """SELECT identity_kind, identity_key, absorbed_amount
               FROM takeover_absorbed_identities
               WHERE tenant_id=? AND status='ACTIVE'
               ORDER BY identity_key""", (TENANT_ID,)).fetchall()
        bank_keys = sorted(r["identity_key"] for r in rows
                           if r["identity_kind"] == "BANK_FACT")
        return {
            "identity_count": len(rows),
            "bank_identity_count": len(bank_keys),
            "absorbed_total": sum(int(r["absorbed_amount"] or 0)
                                  for r in rows
                                  if r["identity_kind"] == "BANK_FACT"),
            "identity_digest": _sha256("|".join(bank_keys)),
        }

    def pr_run_batches(db, run_id):
        return db.execute(
            """SELECT * FROM migration_batches WHERE tenant_id=?
               AND batch_code LIKE ? ORDER BY id""",
            (TENANT_ID, f"TKO-R{run_id}-%")).fetchall()

    def pr_run_held_count(db, run_id):
        batches = pr_run_batches(db, run_id)
        if not batches:
            return 0
        ids = ", ".join(str(int(b["id"])) for b in batches)
        return db.execute(
            f"""SELECT COUNT(*) AS n FROM takeover_absorbed_identities
                WHERE tenant_id=? AND status='HELD'
                AND batch_id IN ({ids})""",
            (TENANT_ID,)).fetchone()["n"]

    @router.post("/parallel-runs/canonical-bank-fact-key",
                 dependencies=[Depends(g106_read)])
    def canonical_bank_fact_key_endpoint(payload: dict,
                                         actor=Depends(require_actor)):
        values = body_of(payload, ("account_ref", "txn_date", "amount",
                                   "counterparty", "bank_ref"))
        key, reasons = canonical_bank_fact_key_detailed(
            values.get("account_ref"), values.get("txn_date"),
            values.get("amount"), values.get("counterparty"),
            values.get("bank_ref"))
        return {"key": key, "held": key is None, "held_reasons": reasons}

    @router.post("/parallel-runs/bank-import-classify",
                 dependencies=[Depends(g106_write)])
    def bank_import_classify(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("facts",), required=("facts",))
        if not isinstance(values["facts"], list):
            invalid("facts はリストで指定してください")

        def operation(db):
            results = []
            for fact in values["facts"]:
                if not isinstance(fact, dict):
                    invalid("facts の要素が正しくありません")
                key = canonical_bank_fact_key(
                    fact.get("account_ref"), fact.get("txn_date"),
                    fact.get("amount"), fact.get("counterparty"),
                    fact.get("bank_ref"))
                if key is None:
                    classification = "HELD"
                else:
                    hit = db.execute(
                        """SELECT 1 FROM takeover_absorbed_identities
                           WHERE tenant_id=? AND identity_kind='BANK_FACT'
                           AND identity_key=? AND status='ACTIVE'
                           LIMIT 1""", (TENANT_ID, key)).fetchone()
                    classification = ("ABSORBED_EVIDENCE_ONLY" if hit
                                      else "NEW")
                results.append({"key": key,
                                "classification": classification})
            # Absorbed rows are evidence classification only on the
            # normal import side: this classification never creates a
            # cash fact, so regenerations are structurally zero here;
            # the g103 convert path applies the same rule (see
            # domain_g103.convert_txn).
            return {"results": results, "cash_regenerations": 0}
        return write(operation)

    @router.post("/parallel-runs", status_code=201,
                 dependencies=[Depends(g106_write)])
    def create_parallel_run(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("plan_id", "target_month"),
                         required=("plan_id", "target_month"))

        def operation(db):
            plan = get(db, "onboarding_plans", values["plan_id"])
            run_id = pr_insert(db, "parallel_runs", {
                "plan_id": plan["id"],
                "target_month": str(values["target_month"])[:7],
                "status": "PLANNED", "holds_execution_right": 0,
                "created_at": datetime.utcnow(),
                "updated_at": datetime.utcnow(),
            })
            audit106(db, actor, "g106.parallel_run.create",
                     "parallel_runs", run_id, ref=plan["plan_code"])
            return present(pr_get_run(db, run_id))
        return write(operation)

    @router.get("/parallel-runs/{run_id}",
                dependencies=[Depends(g106_read)])
    def get_parallel_run(run_id: int, actor=Depends(require_actor)):
        def operation(db):
            return present(pr_get_run(db, run_id))
        return write(operation)

    @router.get("/plans/{plan_id}/parallel-runs",
                dependencies=[Depends(g106_read)])
    def list_parallel_runs(plan_id: int, actor=Depends(require_actor)):
        def operation(db):
            get(db, "onboarding_plans", plan_id)
            rows = db.execute(
                """SELECT * FROM parallel_runs WHERE tenant_id=?
                   AND plan_id=? ORDER BY id""",
                (TENANT_ID, plan_id)).fetchall()
            return [present(row) for row in rows]
        return write(operation)

    @router.post("/parallel-runs/{run_id}/transition",
                 dependencies=[Depends(g106_write)])
    def transition_parallel_run(run_id: int, payload: dict,
                                actor=Depends(require_actor)):
        values = body_of(payload, ("to_status", "comparison_summary",
                                   "diff_items"),
                         required=("to_status",))
        target = values["to_status"]

        def operation(db):
            run = pr_get_run(db, run_id, lock=True)
            allowed = PR_TRANSITIONS.get(run["status"], set())
            if target not in allowed:
                conflict(f"E-PARALLEL-TRANSITION: {run['status']} から "
                         f"{target} への遷移は許可されていません")
            updates = {"status": target}
            if target == "RUNNING":
                # Single execution right (M-076): the plan row lock
                # serialises acquisition; the generated-column UNIQUE
                # on exec_right_key is the database backstop.
                plan = get(db, "onboarding_plans", run["plan_id"],
                           lock=True)
                holder = db.execute(
                    """SELECT id FROM parallel_runs WHERE tenant_id=?
                       AND plan_id=? AND holds_execution_right=1
                       AND id<>? LIMIT 1""",
                    (TENANT_ID, plan["id"], run_id)).fetchone()
                if holder is not None:
                    conflict("E-EXEC-RIGHT: 同一計画で執行権を保持中の "
                             "並行運行が既にあります"
                             f"（run {holder['id']}）")
                updates["holds_execution_right"] = 1
            if target == "COMPARED":
                summary = values.get("comparison_summary")
                if summary is None:
                    summary = _loads(run["comparison_summary"])
                if summary is None:
                    invalid("comparison_summary が必要です")
                updates["comparison_summary"] = _canonical(summary)
                if values.get("diff_items") is not None:
                    updates["diff_items"] = _canonical(values["diff_items"])
            pr_update_run(db, run_id, updates)
            audit106(db, actor, "g106.parallel_run.transition",
                     "parallel_runs", run_id, ref=target)
            return present(pr_get_run(db, run_id))
        return write(operation)

    @router.post("/parallel-runs/{run_id}/takeover",
                 dependencies=[Depends(g106_write)])
    def takeover_parallel_run(run_id: int, payload: dict,
                              actor=Depends(require_actor)):
        values = body_of(payload, ("boundary_at", "facts"),
                         required=("boundary_at", "facts"))
        if not isinstance(values["facts"], list) or not values["facts"]:
            invalid("facts が必要です")
        boundary_raw = str(values["boundary_at"]).replace("T", " ")
        try:
            boundary = datetime.fromisoformat(boundary_raw)
        except ValueError:
            invalid("boundary_at が正しくありません")

        def operation(db):
            run = pr_get_run(db, run_id, lock=True)
            if run["status"] not in ("RUNNING", "COMPARED"):
                conflict("E-TAKEOVER-STATE: 接管は RUNNING / COMPARED "
                         "の並行運行でのみ実行できます")
            plan = get(db, "onboarding_plans", run["plan_id"])
            seq = db.execute(
                """SELECT COUNT(*) AS n FROM migration_batches
                   WHERE tenant_id=? AND batch_code LIKE ?""",
                (TENANT_ID, f"TKO-R{run_id}-%")).fetchone()["n"] + 1
            batch_id = insert(db, actor, "migration_batches", {
                "batch_code": f"TKO-R{run_id}-{seq}"[:60],
                "migration_kind": "OPENING_ADJUSTMENT",
                "source_description":
                    f"G106 B6 incremental takeover run {run_id}",
                "cutoff_date": str(plan["cutoff_date"])[:10],
                "first_open_month": str(plan["first_open_month"])[:10],
                "status": "POSTED", "posted_by": actor.user_id,
                "control_totals": _canonical(
                    {"count": len(values["facts"]), "amount": 0}),
                "created_actor_type": "MIGRATION",
            })
            absorbed, skipped, held = [], [], []
            for fact in values["facts"]:
                if not isinstance(fact, dict):
                    invalid("facts の要素が正しくありません")
                kind = fact.get("kind")
                if kind == "BANK_FACT":
                    key, reasons = canonical_bank_fact_key_detailed(
                        fact.get("account_ref"), fact.get("txn_date"),
                        fact.get("amount"), fact.get("counterparty"),
                        fact.get("bank_ref"))
                    amount = fact.get("amount")
                    if key is None:
                        held_key = "HELD:" + _payload_hash(
                            {k: fact.get(k) for k in (
                                "account_ref", "txn_date", "amount",
                                "counterparty", "bank_ref")})
                        pr_insert(db, "takeover_absorbed_identities", {
                            "batch_id": batch_id,
                            "identity_kind": "BANK_FACT",
                            "identity_key": held_key,
                            "source_ref": fact.get("bank_ref"),
                            "absorbed_amount": int(amount or 0),
                            "status": "HELD",
                            "created_at": datetime.utcnow(),
                            "updated_at": datetime.utcnow(),
                        })
                        held.append({"identity_key": held_key,
                                     "held_reasons": reasons})
                        continue
                    existing = db.execute(
                        """SELECT id FROM takeover_absorbed_identities
                           WHERE tenant_id=? AND identity_kind='BANK_FACT'
                           AND identity_key=? AND status='ACTIVE'
                           LIMIT 1""", (TENANT_ID, key)).fetchone()
                    if existing is not None:
                        # Already absorbed (this or any other plan):
                        # evidence classification only, never a new
                        # fact (M-074 anti-duplication boundary).
                        skipped.append({"identity_key": key,
                                        "classification":
                                            "EVIDENCE_ONLY"})
                        continue
                    root_key = fact.get("root_identity_key")
                    root = db.execute(
                        """SELECT * FROM migration_batch_items
                           WHERE tenant_id=? AND source_identity_key=?
                           AND item_role='ROOT' LIMIT 1""",
                        (TENANT_ID, root_key)).fetchone() \
                        if root_key else None
                    if root is None:
                        invalid("E-TAKEOVER-ROOT: 原 F1 根が見つかりません"
                                f"（{root_key}）")
                    pr_insert(db, "takeover_absorbed_identities", {
                        "batch_id": batch_id,
                        "identity_kind": "BANK_FACT",
                        "identity_key": key,
                        "source_ref": fact.get("bank_ref"),
                        "absorbed_amount": int(amount),
                        "status": "ACTIVE",
                        "created_at": datetime.utcnow(),
                        "updated_at": datetime.utcnow(),
                    })
                    # Land against the ORIGINAL F1 root as an
                    # OPENING_ADJUSTMENT item in this batch, in the
                    # frozen CORRECTION item form (root_identity_key
                    # stays NULL): the original fact is taken over,
                    # never counted as a new period occurrence. The
                    # identity registration above and this landing
                    # share one atomic commit boundary (this
                    # transaction).
                    corr_seq = db.execute(
                        """SELECT COALESCE(MAX(correction_seq), 0) AS s
                           FROM migration_batch_items
                           WHERE tenant_id=? AND root_item_id=?""",
                        (TENANT_ID, root["id"])).fetchone()["s"] + 1
                    item_values = {k: root[k] for k in (
                        "source_system", "source_namespace",
                        "source_record_key", "object_category")}
                    item_values.update({
                        "batch_id": batch_id,
                        "item_role": "CORRECTION",
                        "root_item_id": root["id"],
                        "correction_seq": corr_seq,
                        "result": "POSTED",
                        "source_identity_key":
                            f"{root_key}:TAKEOVER:{batch_id}:{key[:12]}",
                        "source_amount": int(amount),
                        "posted_amount": int(amount),
                        "source_payload": _canonical({
                            "takeover": True,
                            "canonical_bank_fact_key": key,
                            "parallel_run_id": run_id}),
                        "source_payload_hash": _payload_hash(
                            {"canonical_bank_fact_key": key}),
                        "created_actor_type": "MIGRATION",
                    })
                    insert(db, actor, "migration_batch_items",
                           item_values)
                    absorbed.append({"kind": kind, "identity_key": key,
                                     "amount": int(amount)})
                elif kind in ("MASTER_SOURCE", "OBLIGATION"):
                    if kind == "MASTER_SOURCE":
                        identity_key = fact.get("source_identity_key")
                        amount = 0
                    else:
                        identity_key = fact.get("obligation_identity")
                        amount = int(fact.get("amount") or 0)
                    if not identity_key:
                        invalid(f"E-TAKEOVER-IDENTITY: {kind} の身份が"
                                "必要です")
                    existing = db.execute(
                        """SELECT id FROM takeover_absorbed_identities
                           WHERE tenant_id=? AND identity_kind=?
                           AND identity_key=? AND status='ACTIVE'
                           LIMIT 1""",
                        (TENANT_ID, kind, identity_key)).fetchone()
                    if existing is not None:
                        skipped.append({"identity_key": identity_key,
                                        "classification":
                                            "EVIDENCE_ONLY"})
                        continue
                    pr_insert(db, "takeover_absorbed_identities", {
                        "batch_id": batch_id,
                        "identity_kind": kind,
                        "identity_key": identity_key,
                        "source_ref": identity_key,
                        "absorbed_amount": amount,
                        "status": "ACTIVE",
                        "created_at": datetime.utcnow(),
                        "updated_at": datetime.utcnow(),
                    })
                    absorbed.append({"kind": kind,
                                     "identity_key": identity_key,
                                     "amount": amount})
                else:
                    invalid(f"E-TAKEOVER-KIND: kind {kind} は未対応です")
            state = pr_absorbed_state(db)
            db.execute(
                """UPDATE migration_batches
                   SET takeover_boundary_at=?,
                       takeover_identity_digest=?,
                       takeover_absorbed_total=?
                   WHERE tenant_id=? AND id=?""",
                (boundary, state["identity_digest"],
                 state["absorbed_total"], TENANT_ID, batch_id))
            audit106(db, actor, "g106.parallel_run.takeover",
                     "parallel_runs", run_id,
                     ref=f"batch={batch_id} absorbed={len(absorbed)} "
                         f"skipped={len(skipped)} held={len(held)}")
            return {"batch_id": batch_id, "absorbed": absorbed,
                    "skipped": skipped, "held": held,
                    "waterline": {
                        "boundary_at": boundary.isoformat(),
                        "identity_digest": state["identity_digest"],
                        "absorbed_total": state["absorbed_total"]}}
        return write(operation)

    @router.get("/parallel-runs/{run_id}/takeover-state",
                dependencies=[Depends(g106_read)])
    def get_takeover_state(run_id: int, actor=Depends(require_actor)):
        def operation(db):
            pr_get_run(db, run_id)
            state = pr_absorbed_state(db)
            batches = pr_run_batches(db, run_id)
            latest = None
            for batch in batches:
                if batch["takeover_boundary_at"] is not None:
                    latest = batch["takeover_boundary_at"]
            state.update({
                "run_id": run_id,
                "latest_boundary_at":
                    latest.isoformat() if latest is not None else None,
                "held_count": pr_run_held_count(db, run_id),
                "batches": [present(b) for b in batches],
            })
            return state
        return write(operation)

    @router.get("/parallel-runs/{run_id}/decisions",
                dependencies=[Depends(g106_read)])
    def list_parallel_decisions(run_id: int,
                                actor=Depends(require_actor)):
        def operation(db):
            pr_get_run(db, run_id)
            rows = db.execute(
                """SELECT * FROM parallel_run_decisions
                   WHERE tenant_id=? AND parallel_run_id=?
                   ORDER BY id""", (TENANT_ID, run_id)).fetchall()
            return [present(row) for row in rows]
        return write(operation)

    @router.post("/parallel-runs/{run_id}/decisions",
                 dependencies=[Depends(executive)])
    def decide_parallel_run(run_id: int, payload: dict,
                            actor=Depends(require_actor)):
        values = body_of(payload, (
            "decision", "effective_date", "old_side_total",
            "difference_label", "qualification_snapshot",
            "comparison_ref", "note"),
            required=("decision",))
        decision = values["decision"]
        if decision not in ("CUTOVER", "EXTEND", "ABORT"):
            invalid("decision が正しくありません")

        def operation(db):
            run = pr_get_run(db, run_id, lock=True)
            now = datetime.utcnow()
            base = {
                "parallel_run_id": run_id, "decision": decision,
                "decided_by": actor.user_id, "decided_at": now,
                "effective_date": values.get("effective_date"),
                "note": values.get("note"),
                "created_at": now,
            }
            if decision == "EXTEND":
                if run["status"] == "DECIDED":
                    conflict("E-DECISION-STATE: DECIDED の並行運行は"
                             "延長できません")
                decision_id = pr_insert(db, "parallel_run_decisions",
                                        base)
                audit106(db, actor, "g106.parallel_run.decision",
                         "parallel_runs", run_id, ref="EXTEND")
                return present(db.execute(
                    """SELECT * FROM parallel_run_decisions
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, decision_id)).fetchone())
            if decision == "ABORT":
                # M-077: decisions are appended, never overwritten.
                # Landed takeover facts are KEPT (they are real
                # absorbed facts, not shadow results); abandoning a
                # takeover goes only through the formal section 9.6
                # reversal path. The execution right is released.
                decision_id = pr_insert(db, "parallel_run_decisions",
                                        base)
                pr_update_run(db, run_id, {
                    "status": "DECIDED", "decision": "ABORT",
                    "decided_by": actor.user_id, "decided_at": now,
                    "holds_execution_right": 0})
                audit106(db, actor, "g106.parallel_run.decision",
                         "parallel_runs", run_id, ref="ABORT")
                return present(db.execute(
                    """SELECT * FROM parallel_run_decisions
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, decision_id)).fetchone())
            # CUTOVER (M-075 hard conditions, C-B6-8 approval package
            # bound to the decision record).
            if run["status"] != "COMPARED":
                conflict("E-CUTOVER-STATE: CUTOVER は COMPARED の"
                         "並行運行でのみ成立します")
            qualification = values.get("qualification_snapshot")
            comparison_ref = values.get("comparison_ref")
            if comparison_ref is None and run["comparison_summary"]:
                comparison_ref = {
                    "comparison_summary":
                        _loads(run["comparison_summary"])}
            if not isinstance(qualification, dict) or not qualification:
                conflict("E-CUTOVER-PACKAGE: 資格確認スナップショットが"
                         "承認包に含まれていません")
            if comparison_ref is None:
                conflict("E-CUTOVER-PACKAGE: 対照結果が承認包に含まれて"
                         "いません")
            if values.get("old_side_total") is None:
                invalid("old_side_total が必要です")
            if pr_run_held_count(db, run_id) > 0:
                conflict("E-CUTOVER-HELD: 規範銀行事実身份を導出できない"
                         "HELD 事実を含む範囲では CUTOVER できません")
            state = pr_absorbed_state(db)
            absorbed_total = state["absorbed_total"]
            fund_difference = (int(values["old_side_total"])
                               - absorbed_total)
            # Judged by the nature of the amount, never by a label:
            # a fund difference relabelled as a calibre difference
            # (difference_label) is still a fund difference (M-075).
            if fund_difference != 0:
                conflict("E-CUTOVER-FUND-DIFF: 資金差異が零ではありま"
                         f"せん（旧側 {int(values['old_side_total'])} "
                         f"- 吸収済 {absorbed_total} = "
                         f"{fund_difference}）")
            batches = [b for b in pr_run_batches(db, run_id)
                       if b["takeover_boundary_at"] is not None]
            if not batches:
                conflict("E-CUTOVER-PACKAGE: 最終処理境界を結bindする"
                         "接管水位がありません")
            boundary_value = max(b["takeover_boundary_at"]
                                 for b in batches)
            reconciliation_hash = _sha256(_canonical({
                "parallel_run_id": run_id,
                "old_side_total": int(values["old_side_total"]),
                "absorbed_total": absorbed_total,
                "fund_difference": 0,
                "identity_digest": state["identity_digest"],
                "boundary_value": str(boundary_value),
            }))
            base.update({
                "boundary_value": boundary_value,
                "reconciliation_hash": reconciliation_hash,
                "qualification_snapshot": _canonical(qualification),
                "comparison_ref": _canonical(comparison_ref),
            })
            decision_id = pr_insert(db, "parallel_run_decisions", base)
            # CUTOVER completes the parallel run (M-076: the right
            # is released on ABORT or on completion); the formal
            # execution authority opens at the effective date.
            pr_update_run(db, run_id, {
                "status": "DECIDED", "decision": "CUTOVER",
                "decided_by": actor.user_id, "decided_at": now,
                "holds_execution_right": 0,
                "cutover_effective_date": values.get("effective_date")})
            audit106(db, actor, "g106.parallel_run.decision",
                     "parallel_runs", run_id, ref="CUTOVER")
            return present(db.execute(
                """SELECT * FROM parallel_run_decisions
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, decision_id)).fetchone())
        return write(operation)

    # =================================================================
    # B7 module A additions (spec sections 12.1-12.3, build brief
    # section 3): the single normative-fact enumeration entry, the
    # account_mapping_rules registry with activation-time
    # E-MAP-CONFLICT validation and deterministic selection, and the
    # synchronous idempotent journal generation (12.2 / 12.4
    # generation side). Corrections / export / coverage live in
    # module B; the opening mode lives in module C.
    # =================================================================

    # Closed source_kind value set (acceptance 13.3 ruling O-3) with
    # its economic_event_kind and presentation role (build brief
    # section 3.2 table is the authority).
    JOURNAL_SOURCE_KINDS = {
        "RENT_RECEIPT": ("RENT", "RECOGNITION"),
        "MGMT_FEE_ACCRUAL": ("MGMT_FEE", "RECOGNITION"),
        "MGMT_FEE_DEDUCTION": ("MGMT_FEE", "OFFSET"),
        "REPAIR_RESERVE": ("REPAIR", "RESERVE"),
        "REPAIR_PAYMENT": ("REPAIR", "RECOGNITION"),
        "ADVANCE_PAYMENT": ("ADVANCE", "RECOGNITION"),
        "ADVANCE_RECOVERY": ("ADVANCE", "OFFSET"),
        "DEPOSIT_RECEIPT": ("DEPOSIT", "RECOGNITION"),
        "DEPOSIT_REFUND": ("DEPOSIT", "OFFSET"),
        "SETTLEMENT_REMITTANCE": ("SETTLEMENT", "OFFSET"),
        "BANK_CHARGE": ("BANK_CHARGE", "RECOGNITION"),
        "OPENING_BALANCE": ("OPENING", "TRANSFER"),
        "OPENING_ITEM": ("OPENING", "TRANSFER"),
        "OTHER_ADJUSTMENT": (None, None),
    }

    SUMMARY_PLACEHOLDERS = {"{契約名}", "{対象月}", "{部屋番号}",
                            "{金額}", "{費目}"}

    def _journal_fact(entity, source_id, journal_date, amount,
                      fund_category, source_kind, tax_amount=None):
        if isinstance(journal_date, datetime):
            journal_date = journal_date.date()
        return {
            "source_entity": entity, "source_id": int(source_id),
            "journal_date": journal_date, "amount": int(amount),
            "fund_category": fund_category, "source_kind": source_kind,
            "tax_amount": (None if tax_amount is None
                           else int(tax_amount)),
        }

    def enumerate_journal_facts(db, tenant_id, source_kind,
                                period_month):
        """The single enumeration entry for normative journal facts
        (B7-C-3): generation (module A) and coverage comparison
        (module B) both pass through here. Each source_kind reads
        exactly its one normative source (spec 12.1); excluded
        carriers (payments / rent_charges / settlement aggregates /
        fund_ledger deductions / liabilities / expense_items /
        deposits rows / obligations) are never referenced.
        period_month is 'YYYY-MM'; journal_date follows the frozen
        1.6 calibre (funds date, else determination date)."""
        month = period_month
        if source_kind == "RENT_RECEIPT":
            rows = db.execute(
                """SELECT id, posting_date, amount, fund_category
                   FROM fund_ledger_entries WHERE tenant_id=?
                     AND entry_type='RECEIPT' AND direction='IN'
                     AND fund_category<>'DEPOSIT'
                     AND reversal_of_id IS NULL
                     AND DATE_FORMAT(posting_date, '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("fund_ledger_entries", r["id"],
                                  r["posting_date"], r["amount"],
                                  r["fund_category"], source_kind)
                    for r in rows]
        if source_kind == "DEPOSIT_RECEIPT":
            rows = db.execute(
                """SELECT id, posting_date, amount, fund_category
                   FROM fund_ledger_entries WHERE tenant_id=?
                     AND entry_type='RECEIPT' AND direction='IN'
                     AND fund_category='DEPOSIT'
                     AND reversal_of_id IS NULL
                     AND DATE_FORMAT(posting_date, '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("fund_ledger_entries", r["id"],
                                  r["posting_date"], r["amount"],
                                  r["fund_category"], source_kind)
                    for r in rows]
        if source_kind == "DEPOSIT_REFUND":
            rows = db.execute(
                """SELECT id, posting_date, amount, fund_category
                   FROM fund_ledger_entries WHERE tenant_id=?
                     AND entry_type='TENANT_REFUND' AND direction='OUT'
                     AND fund_category='DEPOSIT'
                     AND reversal_of_id IS NULL
                     AND DATE_FORMAT(posting_date, '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("fund_ledger_entries", r["id"],
                                  r["posting_date"], r["amount"],
                                  r["fund_category"], source_kind)
                    for r in rows]
        if source_kind == "BANK_CHARGE":
            rows = db.execute(
                """SELECT id, posting_date, amount, fund_category
                   FROM fund_ledger_entries WHERE tenant_id=?
                     AND entry_type='BANK_CHARGE'
                     AND reversal_of_id IS NULL
                     AND DATE_FORMAT(posting_date, '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("fund_ledger_entries", r["id"],
                                  r["posting_date"], r["amount"],
                                  r["fund_category"], source_kind)
                    for r in rows]
        if source_kind == "MGMT_FEE_ACCRUAL":
            rows = db.execute(
                """SELECT id, period_month, accrued_amount, tax_amount
                   FROM management_fee_accruals WHERE tenant_id=?
                     AND accrual_kind='ORIGINAL' AND status='ACCRUED'
                     AND DATE_FORMAT(period_month, '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("management_fee_accruals", r["id"],
                                  r["period_month"],
                                  r["accrued_amount"], None, source_kind,
                                  tax_amount=r["tax_amount"])
                    for r in rows]
        if source_kind == "MGMT_FEE_DEDUCTION":
            rows = db.execute(
                """SELECT id, created_at, amount
                   FROM management_fee_deductions WHERE tenant_id=?
                     AND effective_status='EFFECTIVE'
                     AND reversal_of_id IS NULL
                     AND DATE_FORMAT(created_at, '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("management_fee_deductions", r["id"],
                                  r["created_at"], r["amount"], None,
                                  source_kind)
                    for r in rows]
        if source_kind == "REPAIR_RESERVE":
            # The occupation fact itself is the reservation row (its
            # movements carry only CONSUME / RELEASE / REVERSAL, no
            # reserve-creation type exists in the live tree); the
            # occupation is not a recognition (spec 12.1 role table).
            rows = db.execute(
                """SELECT id, created_at, reserved_amount
                   FROM expense_reservations WHERE tenant_id=?
                     AND status IN ('ACTIVE', 'EXHAUSTED')
                     AND DATE_FORMAT(created_at, '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("expense_reservations", r["id"],
                                  r["created_at"],
                                  r["reserved_amount"], None,
                                  source_kind)
                    for r in rows]
        if source_kind in ("REPAIR_PAYMENT", "ADVANCE_PAYMENT"):
            advance = "EXISTS" if source_kind == "ADVANCE_PAYMENT" \
                else "NOT EXISTS"
            rows = db.execute(
                f"""SELECT id, paid_date, paid_amount
                    FROM expense_payments WHERE tenant_id=?
                      AND entry_kind='ACTUAL'
                      AND reversal_of_id IS NULL
                      AND {advance} (SELECT 1 FROM
                          advance_refund_obligations aro
                          WHERE aro.tenant_id=expense_payments.tenant_id
                            AND aro.origin_payment_id=
                                expense_payments.id)
                      AND DATE_FORMAT(paid_date, '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("expense_payments", r["id"],
                                  r["paid_date"], r["paid_amount"],
                                  None, source_kind)
                    for r in rows]
        if source_kind == "ADVANCE_RECOVERY":
            rows = db.execute(
                """SELECT id, accounting_month, amount
                   FROM liability_fulfillments WHERE tenant_id=?
                     AND fulfillment_type='ADVANCE_RECOVERY'
                     AND reversal_of_id IS NULL
                     AND DATE_FORMAT(accounting_month, '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("liability_fulfillments", r["id"],
                                  r["accounting_month"], r["amount"],
                                  None, source_kind)
                    for r in rows]
        if source_kind == "SETTLEMENT_REMITTANCE":
            rows = db.execute(
                """SELECT a.id AS id,
                          COALESCE(a.bank_debit_date,
                                   a.accounting_month,
                                   DATE(a.submitted_at)) AS fact_date,
                          o.amount AS amount
                   FROM remittance_attempts a
                   JOIN remittance_obligations o
                     ON o.tenant_id=a.tenant_id AND o.id=a.obligation_id
                   WHERE a.tenant_id=? AND a.result='SUCCEEDED'
                     AND DATE_FORMAT(COALESCE(a.bank_debit_date,
                             a.accounting_month, DATE(a.submitted_at)),
                             '%%Y-%%m')=?""",
                (tenant_id, month)).fetchall()
            return [_journal_fact("remittance_attempts", r["id"],
                                  r["fact_date"], r["amount"], None,
                                  source_kind)
                    for r in rows]
        # OPENING_BALANCE / OPENING_ITEM belong to the opening mode
        # (module C); OTHER_ADJUSTMENT has no normative source in
        # this batch. The normal-mode enumeration is empty for both.
        return []

    def enumerate_period_facts(db, tenant_id, period_month):
        facts = []
        for kind in JOURNAL_SOURCE_KINDS:
            if kind in ("OPENING_BALANCE", "OPENING_ITEM",
                        "OTHER_ADJUSTMENT"):
                continue
            facts.extend(enumerate_journal_facts(
                db, tenant_id, kind, period_month))
        facts.sort(key=lambda f: (f["source_kind"], f["source_entity"],
                                  f["source_id"]))
        return facts

    # -- mapping rules (spec 12.3) ------------------------------------
    def _active_rules(db, source_kind=None):
        sql = ("SELECT * FROM account_mapping_rules WHERE tenant_id=? "
               "AND status='ACTIVE'")
        args = [TENANT_ID]
        if source_kind is not None:
            sql += " AND source_kind=?"
            args.append(source_kind)
        return db.execute(sql, tuple(args)).fetchall()

    def _validate_rule_activation(db, candidate):
        """E-MAP-CONFLICT activation gate (spec 12.1 M-080, brief
        3.3): (1) an offset rule must not credit the account the
        recognition rule of the same economic event credits (the
        MGMT_FEE_DEDUCTION revenue-account combination is the frozen
        instance); (2) two recognition-role source_kinds of one
        economic_event_kind may not be active together."""
        kind = candidate["source_kind"]
        event, role = JOURNAL_SOURCE_KINDS[kind]
        if event is None:
            return
        for other in _active_rules(db):
            if other["rule_code"] == candidate["rule_code"]:
                continue
            o_event, o_role = JOURNAL_SOURCE_KINDS[other["source_kind"]]
            if o_event != event:
                continue
            if role == "RECOGNITION" and o_role == "RECOGNITION" \
                    and other["source_kind"] != kind:
                conflict(
                    "E-MAP-CONFLICT: 同一の経済事実種別 "
                    f"({event}) に対して認識役割の source_kind が "
                    "複数有効になります")
            if {role, o_role} == {"RECOGNITION", "OFFSET"} \
                    and other["credit_account_code"] == \
                    candidate["credit_account_code"]:
                conflict(
                    "E-MAP-CONFLICT: 消込規則の貸方科目が認識規則の "
                    f"収益認識科目と同一です ({event})")

    def _select_rule(db, fact):
        """Deterministic selection (M-082): exact fund_category
        match beats the explicitly-marked all-categories rule; a
        NULL-category rule without the explicit mark never matches.
        Returns (rule, conflict_flag)."""
        rows = [r for r in _active_rules(db, fact["source_kind"])
                if r["effective_from"] <= fact["journal_date"]
                and (r["effective_to"] is None
                     or r["effective_to"] >= fact["journal_date"])]
        exact = [r for r in rows
                 if r["fund_category"] is not None
                 and fact["fund_category"] is not None
                 and r["fund_category"] == fact["fund_category"]]
        general = [r for r in rows
                   if r["fund_category"] is None
                   and int(r["applies_to_all_fund_categories"]) == 1]
        for tier in (exact, general):
            if len(tier) == 1:
                return tier[0], False
            if len(tier) > 1:
                return None, True
        return None, False

    def _expand_summary(template, fact):
        if not template:
            return None
        out = template
        out = out.replace("{対象月}",
                          fact["journal_date"].strftime("%Y-%m"))
        out = out.replace("{金額}", str(fact["amount"]))
        out = out.replace("{契約名}", "")
        out = out.replace("{部屋番号}", "")
        out = out.replace("{費目}", fact["source_kind"])
        return out[:200]

    @router.post("/mapping-rules", status_code=201,
                 dependencies=[Depends(executive)])
    def create_mapping_rule(payload: dict,
                            actor=Depends(require_actor)):
        values = body_of(payload, (
            "rule_code", "source_kind", "fund_category",
            "applies_to_all_fund_categories", "debit_account_code",
            "debit_account_name", "debit_sub_name",
            "credit_account_code", "credit_account_name",
            "credit_sub_name", "tax_category", "debit_tax_category",
            "credit_tax_category", "summary_template", "status",
            "effective_from", "effective_to"),
            required=("rule_code", "source_kind", "debit_account_code",
                      "debit_account_name", "credit_account_code",
                      "credit_account_name", "effective_from"))
        _check_str(values["rule_code"], "rule_code", 32)
        if values["source_kind"] not in JOURNAL_SOURCE_KINDS:
            invalid("E-MAP-INPUT: source_kind が閉値域外です")
        _check_str(values["debit_account_code"], "debit_account_code",
                   16)
        _check_str(values["credit_account_code"],
                   "credit_account_code", 16)
        status = values.get("status", "ACTIVE")
        if status not in ("ACTIVE", "INACTIVE"):
            invalid("E-MAP-INPUT: status が正しくありません")
        template = values.get("summary_template")
        if template:
            for token in re.findall(r"\{[^}]*\}", template):
                if token not in SUMMARY_PLACEHOLDERS:
                    invalid("E-MAP-INPUT: summary_template の占位符が "
                            f"閉集合外です ({token})")

        def operation(db):
            rows = db.execute(
                """SELECT * FROM account_mapping_rules
                   WHERE tenant_id=? AND rule_code=?
                   ORDER BY version""",
                (TENANT_ID, values["rule_code"])).fetchall()
            if rows and rows[-1]["source_kind"] != values["source_kind"]:
                invalid("E-MAP-INPUT: rule_code の source_kind は "
                        "版本を通じて不変です")
            version = (rows[-1]["version"] + 1) if rows else 1
            candidate = dict(values)
            candidate.setdefault("fund_category", None)
            candidate.setdefault("applies_to_all_fund_categories", 0)
            if status == "ACTIVE":
                _validate_rule_activation(db, candidate)
                for row in rows:
                    if row["status"] == "ACTIVE":
                        db.execute(
                            """UPDATE account_mapping_rules
                               SET status='INACTIVE',
                                   updated_by=?,
                                   updated_at=UTC_TIMESTAMP(6)
                               WHERE tenant_id=? AND id=?""",
                            (actor.user_id, TENANT_ID, row["id"]))
            rule_id = insert(db, actor, "account_mapping_rules", {
                "rule_code": values["rule_code"],
                "version": version,
                "source_kind": values["source_kind"],
                "fund_category": values.get("fund_category"),
                "applies_to_all_fund_categories": 1 if values.get(
                    "applies_to_all_fund_categories") else 0,
                "debit_account_code": values["debit_account_code"],
                "debit_account_name": values["debit_account_name"],
                "debit_sub_name": values.get("debit_sub_name"),
                "credit_account_code": values["credit_account_code"],
                "credit_account_name": values["credit_account_name"],
                "credit_sub_name": values.get("credit_sub_name"),
                "tax_category": values.get("tax_category"),
                "debit_tax_category": values.get("debit_tax_category"),
                "credit_tax_category": values.get(
                    "credit_tax_category"),
                "summary_template": template,
                "status": status,
                "effective_from": values["effective_from"],
                "effective_to": values.get("effective_to"),
            })
            audit106(db, actor, "g106.mapping_rules.create",
                     "account_mapping_rules", rule_id,
                     ref=values["rule_code"])
            return present(get(db, "account_mapping_rules", rule_id))
        return write(operation)

    @router.get("/mapping-rules", dependencies=[Depends(g106_read)])
    def list_mapping_rules(rule_code: str = None,
                           actor=Depends(require_actor)):
        def operation(db):
            sql = ("SELECT * FROM account_mapping_rules "
                   "WHERE tenant_id=?")
            args = [TENANT_ID]
            if rule_code:
                sql += " AND rule_code=?"
                args.append(rule_code)
            rows = db.execute(sql + " ORDER BY rule_code, version",
                              tuple(args)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    # -- journal generation (spec 12.2 / 12.4 generation side) --------
    journal_generation_dep = require_roles("hq_finance")

    @router.post("/journal-generations",
                 dependencies=[Depends(journal_generation_dep)])
    def generate_journal(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("period_month", "idempotency_key"),
                         required=("period_month",))
        period = values["period_month"]
        if not isinstance(period, str) \
                or not re.fullmatch(r"\d{4}-\d{2}", period):
            invalid("E-JOURNAL-INPUT: period_month は YYYY-MM です")
        key = values.get("idempotency_key") \
            or f"journal-gen:{TENANT_ID}:{period}"

        def plan(db):
            attempts = attempts_of(db, key)
            done = [a for a in attempts if a["status"] == "SUCCEEDED"]
            if done:
                return {"done": True,
                        "summary": _loads(done[-1]["result_summary"])}
            facts = enumerate_period_facts(db, TENANT_ID, period)
            chosen = {}
            conflicts = []
            missing = []
            for fact in facts:
                rule, is_conflict = _select_rule(db, fact)
                if is_conflict:
                    conflicts.append(fact["source_kind"])
                elif rule is None:
                    missing.append(
                        f"{fact['source_kind']}"
                        f"({fact['source_entity']}:{fact['source_id']})")
                else:
                    chosen[(fact["source_entity"],
                            fact["source_id"])] = (fact, rule)
            return {"done": False, "chosen": chosen,
                    "conflicts": sorted(set(conflicts)),
                    "missing": missing}
        planned = write(plan)
        if planned["done"]:
            summary = dict(planned["summary"] or {})
            summary["created"] = 0
            summary["reused"] = True
            return summary
        if planned["conflicts"] or planned["missing"]:
            def mark_failed(db):
                attempt = create_attempt(
                    db, actor, job_kind="JOURNAL_GENERATION",
                    job_ref=period, idempotency_key=key)
                row = get(db, "job_executions", attempt["id"])
                update(db, actor, "job_executions", row, {
                    "status": "FAILED",
                    "finished_at": datetime.utcnow().strftime(
                        "%Y-%m-%d %H:%M:%S.%f"),
                    "error_detail": _canonical({
                        "conflicts": planned["conflicts"],
                        "missing": planned["missing"]}),
                })
                return attempt["id"]
            write(mark_failed)
            if planned["conflicts"]:
                conflict("E-MAP-CONFLICT: 同具体性の規則が競合して "
                         "いるため整批を阻断しました ("
                         + ", ".join(planned["conflicts"]) + ")")
            conflict("E-MAP-MISSING: 一致する映射規則がありません ("
                     + ", ".join(planned["missing"]) + ")")

        def execute(db):
            attempt = create_attempt(
                db, actor, job_kind="JOURNAL_GENERATION",
                job_ref=period, idempotency_key=key)
            created = 0
            for fact, rule in planned["chosen"].values():
                fact_key = (f"{fact['source_entity']}:"
                            f"{fact['source_id']}")
                canonical = f"{fact_key}:STANDARD"
                existing = db.execute(
                    """SELECT id FROM journal_lines WHERE tenant_id=?
                       AND canonical_fact_key=?""",
                    (TENANT_ID, canonical)).fetchone()
                if existing:
                    continue
                debit_tax_category = rule["debit_tax_category"] \
                    or rule["tax_category"]
                credit_tax_category = rule["credit_tax_category"] \
                    or rule["tax_category"]
                insert_append(db, actor, "journal_lines", {
                    "canonical_fact_key": canonical,
                    "fact_key": fact_key,
                    "source_entity": fact["source_entity"],
                    "source_id": fact["source_id"],
                    "presentation_kind": "STANDARD",
                    "source_kind": fact["source_kind"],
                    "correction_seq": 0,
                    "correction_event_key": None,
                    "rule_id": rule["id"],
                    "rule_version": rule["version"],
                    "journal_date": fact["journal_date"],
                    "debit_account_code": rule["debit_account_code"],
                    "debit_account_name": rule["debit_account_name"],
                    "debit_sub_name": rule["debit_sub_name"],
                    "debit_tax_category": debit_tax_category,
                    "debit_tax_amount": None,
                    "credit_account_code": rule["credit_account_code"],
                    "credit_account_name": rule["credit_account_name"],
                    "credit_sub_name": rule["credit_sub_name"],
                    "credit_tax_category": credit_tax_category,
                    "credit_tax_amount": fact["tax_amount"],
                    "amount": fact["amount"],
                    "summary": _expand_summary(
                        rule["summary_template"], fact),
                    "export_batch_id": None,
                    "reversal_of_line_id": None,
                })
                created += 1
            summary = {"period_month": period, "created": created,
                       "execution_id": attempt["execution_id"]}
            row = get(db, "job_executions", attempt["id"])
            update(db, actor, "job_executions", row, {
                "status": "SUCCEEDED",
                "finished_at": datetime.utcnow().strftime(
                    "%Y-%m-%d %H:%M:%S.%f"),
                "progress_done": created,
                "progress_total": created,
                "result_summary": _canonical(summary),
            })
            audit106(db, actor, "g106.journal.generate",
                     "job_executions", attempt["id"], ref=period)
            return summary
        return write(execute)

    # B7 module B additions (spec 12.4: correction chain, the two
    # export operations, coverage reconciliation, batch lifecycle)
    # Correction chain (M-083): the original line is kept; a REV line
    # (same amount, debit/credit swapped, reversal_of_line_id pointing
    # at the currently effective line) and a COR line are created in
    # one atomic commit. The correction event identity is carried on
    # the COR row's correction_event_key: the v33 UNIQUE
    # (tenant_id, fact_key, correction_event_key) admits exactly one
    # row per (fact, event), and the REV row is bound to the event
    # through the shared correction_seq, its :REV:{seq} canonical
    # suffix and reversal_of_line_id. A retry of the same event
    # returns the existing pair without issuing a new seq.
    # Export (M-084/M-085): redownload re-acquires the existing
    # batch file (no new facts); an incremental export batch is built
    # only from lines whose export_batch_id is still NULL. Batch
    # confirmation recomputes the expected row set
    # {fact + presentation_kind + correction_seq} and the
    # per-source_kind control totals independently from journal_lines
    # and requires an exact match with the batched rows -- balanced
    # debit/credit totals alone never confirm a batch. Confirmation
    # is executive-only and the confirmer must differ from the
    # generator (section 18 / INV-K). SUPERSEDED applies only to
    # unexported DRAFT batches. File generation goes through the
    # format adapter of module C at integration; this module stores
    # GENERIC_CSV content (the batch keeps its requested format).
    journal_write = require_roles("manager", "executive", "hq_finance")
    B7B_BATCH_STATUSES = ("DRAFT", "CONFIRMED", "EXPORTED",
                          "SUPERSEDED", "FAILED")
    B7B_FORMATS = ("YAYOI", "KANTAHO", "GENERIC_CSV")
    B7B_OPENING_KINDS = ("OPENING_BALANCE", "OPENING_ITEM")

    def b7b_insert(db, table, values):
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"INSERT INTO {table} (tenant_id, {columns}) "
            f"VALUES (?, {placeholders})",
            (TENANT_ID, *values.values()))
        return db.execute(
            "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]

    def b7b_get_batch(db, batch_id, *, lock=False):
        row = db.execute(
            "SELECT * FROM journal_export_batches "
            "WHERE tenant_id=? AND id=?"
            + (" FOR UPDATE" if lock else ""),
            (TENANT_ID, batch_id)).fetchone()
        if row is None:
            raise HTTPException(404, "対象データが見つかりません")
        return row

    def b7b_generic_csv(lines):
        out = ["journal_date,debit_account,debit_amount,"
               "credit_account,credit_amount,summary"]
        for row in lines:
            out.append(",".join((
                str(row["journal_date"]), row["debit_account_name"],
                str(int(row["amount"])), row["credit_account_name"],
                str(int(row["amount"])), row["summary"] or "")))
        return "\n".join(out) + "\n"

    def b7b_store_file(db, actor, batch_code, content):
        data = content.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        storage_key = f"g106-journal/{batch_code}.csv"
        file_id = insert(db, actor, "stored_files", {
            "storage_key": storage_key,
            "original_name": f"journal-{batch_code}.csv",
            "mime_type": "text/csv", "size_bytes": len(data),
            "sha256": digest, "uploaded_by": actor.user_id,
            "status": "ACTIVE",
        })
        storage_dir = os.environ.get("ATTACHMENT_STORAGE_DIR") \
            or "/app/attachments"
        target = os.path.join(storage_dir, storage_key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        temporary = f"{target}.{uuid.uuid4().hex}.tmp"
        try:
            with open(temporary, "wb") as handle:
                handle.write(data)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return file_id

    def b7b_coverage(db, batch):
        """Independent coverage recomputation (M-085): the expected
        row set is rebuilt from journal_lines -- every line in the
        batch period that is either in this batch or still unexported,
        mode-filtered, minus the recorded exclusions -- and the
        per-source_kind control totals are recomputed from the line
        amounts themselves, never copied from the batch totals."""
        rows = db.execute(
            """SELECT * FROM journal_lines WHERE tenant_id=?
               AND (export_batch_id=? OR export_batch_id IS NULL)
               ORDER BY id""",
            (TENANT_ID, batch["id"])).fetchall()
        period = batch["period_month"]
        mode = batch["mode"] or "NORMAL"

        def in_scope(row):
            if period and str(row["journal_date"])[:7] != period:
                return False
            if mode == "OPENING":
                return row["source_kind"] in B7B_OPENING_KINDS
            return row["source_kind"] not in B7B_OPENING_KINDS

        exclusions = _loads(batch["exclusions_json"]) or []
        excluded_keys = {
            (e.get("fact_key"), e.get("presentation_kind", "STANDARD"),
             int(e.get("correction_seq") or 0))
            for e in exclusions if isinstance(e, dict)}

        def key_of(row):
            return (row["fact_key"], row["presentation_kind"],
                    int(row["correction_seq"]))

        def entry(row):
            return {"fact_key": row["fact_key"],
                    "presentation_kind": row["presentation_kind"],
                    "correction_seq": int(row["correction_seq"]),
                    "canonical_fact_key": row["canonical_fact_key"],
                    "source_kind": row["source_kind"],
                    "amount": int(row["amount"])}

        expected = [entry(r) for r in rows
                    if in_scope(r) and key_of(r) not in excluded_keys]
        actual_rows = db.execute(
            """SELECT * FROM journal_lines WHERE tenant_id=?
               AND export_batch_id=? ORDER BY id""",
            (TENANT_ID, batch["id"])).fetchall()
        actual = [entry(r) for r in actual_rows]
        exp_keys = sorted((e["fact_key"], e["presentation_kind"],
                           e["correction_seq"], e["canonical_fact_key"])
                          for e in expected)
        act_keys = sorted((e["fact_key"], e["presentation_kind"],
                           e["correction_seq"], e["canonical_fact_key"])
                          for e in actual)
        exp_totals = {}
        for e in expected:
            exp_totals[e["source_kind"]] = (
                exp_totals.get(e["source_kind"], 0) + e["amount"])
        act_totals = {}
        for e in actual:
            act_totals[e["source_kind"]] = (
                act_totals.get(e["source_kind"], 0) + e["amount"])
        expected_total = sum(exp_totals.values())
        verified = (
            exp_keys == act_keys and exp_totals == act_totals
            and int(batch["total_debit"]) == expected_total
            and int(batch["total_credit"]) == expected_total)
        return {
            "verified": verified,
            "expected_count": len(expected),
            "actual_count": len(actual),
            "missing": [list(k) for k in
                        sorted(set(exp_keys) - set(act_keys))],
            "extra": [list(k) for k in
                      sorted(set(act_keys) - set(exp_keys))],
            "source_kind_totals_expected": exp_totals,
            "source_kind_totals_actual": act_totals,
            "batch_total_debit": int(batch["total_debit"]),
            "batch_total_credit": int(batch["total_credit"]),
            "balanced_only_is_not_sufficient": True,
        }

    def b7b_present_batch(db, batch):
        out = present(batch)
        out["coverage"] = _loads(batch["coverage_json"])
        out["exclusions"] = _loads(batch["exclusions_json"]) or []
        return out

    @router.post("/journal-lines/{line_id}/corrections",
                 dependencies=[Depends(journal_write)])
    def correct_journal_line(line_id: int, payload: dict,
                             actor=Depends(require_actor)):
        values = body_of(payload, (
            "correction_event_key", "amount", "rule_id", "rule_version",
            "journal_date", "debit_account_code", "debit_account_name",
            "debit_sub_name", "debit_tax_category", "debit_tax_amount",
            "credit_account_code", "credit_account_name",
            "credit_sub_name", "credit_tax_category",
            "credit_tax_amount", "summary"),
            required=("correction_event_key",))
        event_key = _check_str(values["correction_event_key"],
                               "correction_event_key", 191)
        if values.get("amount") is not None and (
                not _is_int(values["amount"]) or values["amount"] <= 0):
            invalid("E-JOURNAL-CORRECTION: amount が正しくありません")

        def operation(db):
            target = get(db, "journal_lines", line_id, lock=True)
            fact_key = target["fact_key"]
            chain = db.execute(
                """SELECT * FROM journal_lines WHERE tenant_id=?
                   AND fact_key=? ORDER BY correction_seq, id
                   FOR UPDATE""",
                (TENANT_ID, fact_key)).fetchall()
            keyed = db.execute(
                """SELECT * FROM journal_lines WHERE tenant_id=?
                   AND correction_event_key=?""",
                (TENANT_ID, event_key)).fetchall()
            for keyed_row in keyed:
                if keyed_row["fact_key"] != fact_key:
                    conflict("E-JOURNAL-CORRECTION: "
                             "correction_event_key が別の対象行で"
                             "使用されています（競合）")
            for row in chain:
                if row["correction_event_key"] == event_key:
                    # B9-C-2(b) / F-B7-4: idempotent replay is only
                    # for the SAME content. A retry whose amount,
                    # rule_id or rule_version differs from the
                    # recorded correction is a key-reuse conflict:
                    # refuse it and create no rows on either side.
                    if values.get("amount") is not None and \
                            int(values["amount"]) != int(row["amount"]):
                        conflict("E-JOURNAL-CORRECTION: "
                                 "correction_event_key が異なる金額で"
                                 "再利用されています（競合）")
                    if values.get("rule_id") is not None and \
                            int(values["rule_id"]) != int(row["rule_id"]):
                        conflict("E-JOURNAL-CORRECTION: "
                                 "correction_event_key が異なる rule_id "
                                 "で再利用されています（競合）")
                    if values.get("rule_version") is not None and \
                            int(values["rule_version"]) != \
                            int(row["rule_version"]):
                        conflict("E-JOURNAL-CORRECTION: "
                                 "correction_event_key が異なる "
                                 "rule_version で再利用されています"
                                 "（競合）")
                    seq = int(row["correction_seq"])
                    root_canonical = row["canonical_fact_key"].rsplit(
                        f":COR:{seq}", 1)[0]
                    rev = next(
                        (r for r in chain
                         if r["canonical_fact_key"]
                         == f"{root_canonical}:REV:{seq}"), None)
                    return {"reversal_line": present(rev),
                            "correction_line": present(row),
                            "correction_seq": seq,
                            "idempotent_replay": True}
            if values.get("amount") is None:
                invalid("E-JOURNAL-CORRECTION: 新規更正には amount が"
                        "必要です")
            originals = [r for r in chain
                         if int(r["correction_seq"]) == 0
                         and ":REV:" not in r["canonical_fact_key"]
                         and ":COR:" not in r["canonical_fact_key"]]
            if not originals:
                conflict("E-JOURNAL-CORRECTION: 原行が見つかりません")
            original = originals[0]
            root_canonical = original["canonical_fact_key"]
            corrections = [r for r in chain
                           if ":COR:" in r["canonical_fact_key"]]
            effective = (max(corrections,
                             key=lambda r: int(r["correction_seq"]))
                         if corrections else original)
            seq = max(int(r["correction_seq"]) for r in chain) + 1
            now = datetime.utcnow()
            base = {
                "fact_key": fact_key,
                "source_entity": effective["source_entity"],
                "source_id": effective["source_id"],
                "presentation_kind": effective["presentation_kind"],
                "source_kind": effective["source_kind"],
                "correction_seq": seq,
                "export_batch_id": None,
                "created_by": actor.user_id, "created_at": now,
            }
            rev_values = dict(base)
            rev_values.update({
                "canonical_fact_key": f"{root_canonical}:REV:{seq}",
                "correction_event_key": None,
                "rule_id": effective["rule_id"],
                "rule_version": effective["rule_version"],
                "journal_date": effective["journal_date"],
                "debit_account_code": effective["credit_account_code"],
                "debit_account_name": effective["credit_account_name"],
                "debit_sub_name": effective["credit_sub_name"],
                "debit_tax_category": effective["credit_tax_category"],
                "debit_tax_amount": effective["credit_tax_amount"],
                "credit_account_code": effective["debit_account_code"],
                "credit_account_name": effective["debit_account_name"],
                "credit_sub_name": effective["debit_sub_name"],
                "credit_tax_category": effective["debit_tax_category"],
                "credit_tax_amount": effective["debit_tax_amount"],
                "amount": effective["amount"],
                "summary": effective["summary"],
                "reversal_of_line_id": effective["id"],
            })
            rev_id = b7b_insert(db, "journal_lines", rev_values)
            cor_values = dict(base)
            cor_values.update({
                "canonical_fact_key": f"{root_canonical}:COR:{seq}",
                "correction_event_key": event_key,
                "rule_id": values.get("rule_id") or effective["rule_id"],
                "rule_version": (values.get("rule_version")
                                 or effective["rule_version"]),
                "journal_date": (values.get("journal_date")
                                 or effective["journal_date"]),
                "debit_account_code": (
                    values.get("debit_account_code")
                    or effective["debit_account_code"]),
                "debit_account_name": (
                    values.get("debit_account_name")
                    or effective["debit_account_name"]),
                "debit_sub_name": (
                    values.get("debit_sub_name")
                    if values.get("debit_sub_name") is not None
                    else effective["debit_sub_name"]),
                "debit_tax_category": (
                    values.get("debit_tax_category")
                    if values.get("debit_tax_category") is not None
                    else effective["debit_tax_category"]),
                "debit_tax_amount": (
                    values.get("debit_tax_amount")
                    if values.get("debit_tax_amount") is not None
                    else effective["debit_tax_amount"]),
                "credit_account_code": (
                    values.get("credit_account_code")
                    or effective["credit_account_code"]),
                "credit_account_name": (
                    values.get("credit_account_name")
                    or effective["credit_account_name"]),
                "credit_sub_name": (
                    values.get("credit_sub_name")
                    if values.get("credit_sub_name") is not None
                    else effective["credit_sub_name"]),
                "credit_tax_category": (
                    values.get("credit_tax_category")
                    if values.get("credit_tax_category") is not None
                    else effective["credit_tax_category"]),
                "credit_tax_amount": (
                    values.get("credit_tax_amount")
                    if values.get("credit_tax_amount") is not None
                    else effective["credit_tax_amount"]),
                "amount": values["amount"],
                "summary": (values.get("summary")
                            if values.get("summary") is not None
                            else effective["summary"]),
                "reversal_of_line_id": None,
            })
            cor_id = b7b_insert(db, "journal_lines", cor_values)
            audit106(db, actor, "g106.journal.correction",
                     "journal_lines", cor_id,
                     ref=f"event={event_key} seq={seq} "
                         f"rev={rev_id}")
            return {
                "reversal_line": present(get(db, "journal_lines",
                                             rev_id)),
                "correction_line": present(get(db, "journal_lines",
                                               cor_id)),
                "correction_seq": seq, "idempotent_replay": False}
        return write(operation)

    @router.post("/journal-export-batches",
                 dependencies=[Depends(journal_write)])
    def create_journal_export_batch(payload: dict,
                                    actor=Depends(require_actor)):
        values = body_of(payload, (
            "batch_code", "mode", "period_month", "format",
            "exclusions", "scope_identity"),
            required=("period_month", "format"))
        period = values["period_month"]
        if not isinstance(period, str) or not re.fullmatch(
                r"\d{4}-\d{2}", period):
            invalid("E-JOURNAL-EXPORT: period_month が正しくありません")
        fmt = values["format"]
        if fmt not in B7B_FORMATS:
            invalid("E-JOURNAL-EXPORT: format が正しくありません")
        mode = values.get("mode") or "NORMAL"
        if mode not in ("NORMAL", "OPENING"):
            invalid("E-JOURNAL-EXPORT: mode が正しくありません")
        exclusions = values.get("exclusions") or []
        if not isinstance(exclusions, list):
            invalid("E-JOURNAL-EXPORT: exclusions が正しくありません")
        for entry in exclusions:
            if not isinstance(entry, dict) \
                    or not entry.get("fact_key") \
                    or not entry.get("reason"):
                invalid("E-JOURNAL-EXPORT: 除外には事実と理由が"
                        "必要です")
        excluded_keys = {
            (e["fact_key"], e.get("presentation_kind", "STANDARD"),
             int(e.get("correction_seq") or 0)) for e in exclusions}
        batch_code = values.get("batch_code") or (
            "JB-" + uuid.uuid4().hex[:12].upper())
        _check_str(batch_code, "batch_code", 32)

        def operation(db):
            candidates = db.execute(
                """SELECT * FROM journal_lines WHERE tenant_id=?
                   AND export_batch_id IS NULL
                   ORDER BY id FOR UPDATE""",
                (TENANT_ID,)).fetchall()
            candidates = [r for r in candidates
                          if str(r["journal_date"])[:7] == period]
            if mode == "OPENING":
                candidates = [r for r in candidates
                              if r["source_kind"] in B7B_OPENING_KINDS]
            else:
                candidates = [r for r in candidates
                              if r["source_kind"]
                              not in B7B_OPENING_KINDS]
            included = [
                r for r in candidates
                if (r["fact_key"], r["presentation_kind"],
                    int(r["correction_seq"])) not in excluded_keys]
            total = sum(int(r["amount"]) for r in included)
            now = datetime.utcnow()
            batch_id = b7b_insert(db, "journal_export_batches", {
                "batch_code": batch_code, "mode": mode,
                "period_month": period, "format": fmt,
                "status": "DRAFT", "total_debit": total,
                "total_credit": total, "coverage_json": None,
                "exclusions_json": _canonical(exclusions),
                "file_id": None,
                "scope_identity": values.get("scope_identity"),
                "generated_by": actor.user_id, "confirmed_by": None,
                "confirmed_at": None, "created_at": now,
                "updated_at": now,
            })
            for row in included:
                db.execute(
                    """UPDATE journal_lines SET export_batch_id=?
                       WHERE tenant_id=? AND id=?""",
                    (batch_id, TENANT_ID, row["id"]))
            content = b7b_generic_csv(included)
            file_id = b7b_store_file(db, actor, batch_code, content)
            batch = b7b_get_batch(db, batch_id, lock=True)
            coverage = b7b_coverage(db, batch)
            db.execute(
                """UPDATE journal_export_batches SET file_id=?,
                   coverage_json=?, updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (file_id, _canonical(coverage), TENANT_ID, batch_id))
            audit106(db, actor, "g106.journal.export_batch.create",
                     "journal_export_batches", batch_id,
                     ref=f"lines={len(included)} total={total}")
            return b7b_present_batch(
                db, b7b_get_batch(db, batch_id))
        return write(operation)

    @router.get("/journal-export-batches",
                dependencies=[Depends(g106_read)])
    def list_journal_export_batches(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM journal_export_batches
                   WHERE tenant_id=? ORDER BY id""",
                (TENANT_ID,)).fetchall()
            return [b7b_present_batch(db, r) for r in rows]
        return write(operation)

    @router.get("/journal-export-batches/{batch_id}",
                dependencies=[Depends(g106_read)])
    def get_journal_export_batch(batch_id: int,
                                 actor=Depends(require_actor)):
        def operation(db):
            return b7b_present_batch(db, b7b_get_batch(db, batch_id))
        return write(operation)

    @router.get("/journal-export-batches/{batch_id}/download",
                dependencies=[Depends(g106_read)])
    def redownload_journal_export_batch(
            batch_id: int, actor=Depends(require_actor)):
        def operation(db):
            batch = b7b_get_batch(db, batch_id)
            if batch["file_id"] is None:
                conflict("E-JOURNAL-EXPORT: ファイルが未生成です")
            stored = db.execute(
                """SELECT * FROM stored_files WHERE tenant_id=?
                   AND id=?""",
                (TENANT_ID, batch["file_id"])).fetchone()
            if stored is None:
                conflict("E-JOURNAL-EXPORT: ファイルが見つかりません")
            storage_dir = os.environ.get("ATTACHMENT_STORAGE_DIR") \
                or "/app/attachments"
            target = os.path.join(storage_dir, stored["storage_key"])
            content = None
            if os.path.exists(target):
                with open(target, encoding="utf-8") as handle:
                    content = handle.read()
            if content is None:
                lines = db.execute(
                    """SELECT * FROM journal_lines WHERE tenant_id=?
                       AND export_batch_id=? ORDER BY id""",
                    (TENANT_ID, batch_id)).fetchall()
                content = b7b_generic_csv(lines)
            return {"batch_id": batch_id,
                    "file_id": int(batch["file_id"]),
                    "mode": "REDOWNLOAD", "content": content,
                    "batch": b7b_present_batch(db, batch)}
        return write(operation)

    @router.post("/journal-export-batches/{batch_id}/confirm",
                 dependencies=[Depends(executive)])
    def confirm_journal_export_batch(batch_id: int,
                                     actor=Depends(require_actor)):
        def operation(db):
            batch = b7b_get_batch(db, batch_id, lock=True)
            if batch["status"] != "DRAFT":
                conflict("E-JOURNAL-STATE: DRAFT の批次のみ確認でき"
                         "ます")
            if int(batch["generated_by"]) == actor.user_id:
                conflict("E-JOURNAL-CONFIRM: 確認者は生成者と異なる"
                         " executive でなければなりません")
            coverage = b7b_coverage(db, batch)
            if not coverage["verified"]:
                db.execute(
                    """UPDATE journal_export_batches
                       SET status='FAILED', coverage_json=?,
                       updated_at=UTC_TIMESTAMP(6)
                       WHERE tenant_id=? AND id=?""",
                    (_canonical(coverage), TENANT_ID, batch_id))
                return {"coverage_failed": coverage}
            db.execute(
                """UPDATE journal_export_batches
                   SET status='CONFIRMED', coverage_json=?,
                   confirmed_by=?, confirmed_at=UTC_TIMESTAMP(6),
                   updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (_canonical(coverage), actor.user_id, TENANT_ID,
                 batch_id))
            audit106(db, actor, "g106.journal.export_batch.confirm",
                     "journal_export_batches", batch_id,
                     ref="coverage-verified")
            return {"batch": b7b_present_batch(
                        db, b7b_get_batch(db, batch_id)),
                    "coverage": coverage}
        result = write(operation)
        if isinstance(result, dict) and result.get("coverage_failed"):
            cov = result["coverage_failed"]
            conflict("E-JOURNAL-COVERAGE: 覆蓋対照が一致しません"
                     f"(expected={cov['expected_count']} "
                     f"actual={cov['actual_count']})")
        return result

    @router.post("/journal-export-batches/{batch_id}/export",
                 dependencies=[Depends(journal_write)])
    def export_journal_export_batch(batch_id: int,
                                    actor=Depends(require_actor)):
        def operation(db):
            batch = b7b_get_batch(db, batch_id, lock=True)
            if batch["status"] != "CONFIRMED":
                conflict("E-JOURNAL-STATE: CONFIRMED の批次のみ輸出"
                         "できます")
            db.execute(
                """UPDATE journal_export_batches SET status='EXPORTED',
                   updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, batch_id))
            audit106(db, actor, "g106.journal.export_batch.export",
                     "journal_export_batches", batch_id,
                     ref=f"file_id={batch['file_id']}")
            return b7b_present_batch(
                db, b7b_get_batch(db, batch_id))
        return write(operation)

    @router.post("/journal-export-batches/{batch_id}/supersede",
                 dependencies=[Depends(journal_write)])
    def supersede_journal_export_batch(batch_id: int,
                                       actor=Depends(require_actor)):
        def operation(db):
            batch = b7b_get_batch(db, batch_id, lock=True)
            if batch["status"] != "DRAFT":
                conflict("E-JOURNAL-STATE: SUPERSEDED は未輸出の下書き"
                         "批次にのみ使えます")
            db.execute(
                """UPDATE journal_lines SET export_batch_id=NULL
                   WHERE tenant_id=? AND export_batch_id=?""",
                (TENANT_ID, batch_id))
            db.execute(
                """UPDATE journal_export_batches
                   SET status='SUPERSEDED',
                   updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, batch_id))
            audit106(db, actor, "g106.journal.export_batch.supersede",
                     "journal_export_batches", batch_id)
            return b7b_present_batch(
                db, b7b_get_batch(db, batch_id))
        return write(operation)


    # -- B7 module C additions (spec 12.5 opening accounting linkage
    # mode + opening_accounting_scopes + spec 12.6 format adapters) --
    # The opening mode is separated from the normal mode by
    # journal_export_batches.mode='OPENING' (B7-C-5). Its mother set
    # is the RECONCILED (or later) opening facts at their effective
    # values under the acceptance-record section 13.4 calibre: the
    # root amount with every landed CORRECTION applied (a section 9.4
    # correction replaces the amount via its after_amount payload; an
    # increment-form correction -- the B6 takeover landing form --
    # adds its source_amount). Corrections never appear as separate
    # facts, and no fact is expressed both as a period occurrence and
    # as an opening transfer. F10 reclassification after qualification
    # uses a REV/COR chain inside the opening mode (adjudication
    # O-4); this is the minimal in-mode form -- at integration the
    # generic correction machinery (module B) is the canonical path.
    OA_SHORT = {
        "OPENING_BALANCE": "F1", "UNALLOCATED_PAYMENT": "F2",
        "OPENING_RECEIVABLE": "F3", "DEPOSIT_HELD": "F4",
        "ADVANCE_TAKEN_OVER": "F5", "MGMT_FEE_CARRYOVER": "F6",
        "REPAIR_PAYABLE_UNRESERVED": "F7",
        "REPAIR_PAYABLE_RESERVED": "F8", "SETTLED_UNREMITTED": "F9",
        "REMITTANCE_UNKNOWN": "F10", "UNRESOLVED": "F11",
    }
    OA_NATURE = {
        "F1": "DEBIT", "F2": "CREDIT", "F3": "DEBIT", "F4": "CREDIT",
        "F5": "DEBIT", "F6": "DEBIT", "F7": "CREDIT", "F8": "CREDIT",
        "F9": "CREDIT", "F10": "CREDIT", "F11": "NONE",
    }
    OA_CUSTODIAN = {"COMPANY": "COMPANY", "管理会社": "COMPANY",
                    "OWNER": "OWNER", "オーナー": "OWNER",
                    "OTHER": "OTHER", "その他": "OTHER"}
    OA_FORMATS = ("YAYOI", "KANTAHO", "GENERIC_CSV")
    OA_SAMPLE_CODES = {"普通預金": "1110", "預り金": "2110",
                       "管理費債権": "1150"}
    OA_SCOPE_SENTINEL = "__scope_identity__"

    def oa_insert(db, actor, table, values):
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"INSERT INTO {table} (tenant_id, {columns}) "
            f"VALUES (?, {placeholders})",
            (TENANT_ID, *values.values()))
        return db.execute(
            "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]

    def oa_scope_identity(db, actor):
        row = db.execute(
            """SELECT scope_identity FROM opening_accounting_scopes
               WHERE tenant_id=? ORDER BY id LIMIT 1""",
            (TENANT_ID,)).fetchone()
        if row is not None:
            return row["scope_identity"]
        identity = "OSC-" + uuid.uuid4().hex[:24]
        oa_insert(db, actor, "opening_accounting_scopes", {
            "scope_identity": identity, "object_key": OA_SCOPE_SENTINEL,
            "entered_flag": 0, "evidence_file_id": None, "version": 1,
            "updated_by": actor.user_id,
            "updated_at": datetime.utcnow()})
        return identity

    def oa_scopes(db, identity):
        rows = db.execute(
            """SELECT * FROM opening_accounting_scopes
               WHERE tenant_id=? AND scope_identity=?
                 AND object_key<>? ORDER BY object_key""",
            (TENANT_ID, identity, OA_SCOPE_SENTINEL)).fetchall()
        return {row["object_key"]: row for row in rows}

    def oa_effective_amount(db, root):
        """Effective value of one landed opening root (section 13.4
        calibre). Returns (amount, extras). F5 expresses only its
        opening_receivable component (the historical component is
        evidence only and is never journalised, in any mode); F8 is
        measured by the reservation sum (T-12 general rule: the
        payload split is the authority, the ledger column is not
        re-read); F11 has no amount here (payload listing only)."""
        category = root["object_category"]
        payload = _loads(root["source_payload"])
        if not isinstance(payload, dict):
            payload = {}
        corrections = db.execute(
            """SELECT * FROM migration_batch_items
               WHERE tenant_id=? AND root_item_id=? AND
                     item_role='CORRECTION' AND result='POSTED'
               ORDER BY correction_seq""",
            (TENANT_ID, root["id"])).fetchall()
        if category == "ADVANCE_TAKEN_OVER":
            amount = int(payload.get("opening_receivable_amount") or 0)
            for corr in corrections:
                cpayload = _loads(corr["source_payload"])
                if isinstance(cpayload, dict) and \
                        cpayload.get("opening_receivable_amount") \
                        is not None:
                    amount = int(cpayload["opening_receivable_amount"])
            return amount, {
                "historical_paid_amount":
                    int(payload.get("historical_paid_amount") or 0)}
        if category == "REPAIR_PAYABLE_RESERVED":
            total = db.execute(
                """SELECT COALESCE(SUM(reserved_amount), 0) AS total
                   FROM expense_reservations
                   WHERE tenant_id=? AND migration_item_id=?
                     AND status='ACTIVE'""",
                (TENANT_ID, root["id"])).fetchone()["total"]
            if total:
                return int(total), {}
        amount = root["posted_amount"]
        if amount is None:
            amount = root["source_amount"]
        amount = int(amount or 0)
        for corr in corrections:
            cpayload = _loads(corr["source_payload"])
            if isinstance(cpayload, dict) and \
                    cpayload.get("after_amount") is not None:
                amount = int(cpayload["after_amount"])
            else:
                amount += int(corr["source_amount"] or 0)
        return amount, {}

    def oa_mother_facts(db, actor):
        identity = oa_scope_identity(db, actor)
        scopes = oa_scopes(db, identity)
        batches = db.execute(
            """SELECT * FROM migration_batches
               WHERE tenant_id=? AND status IN ('RECONCILED', 'CLOSED')
               ORDER BY id""", (TENANT_ID,)).fetchall()
        facts = []
        first_open = None
        for batch in batches:
            month = str(batch["first_open_month"])[:10]
            if first_open is None or month < first_open:
                first_open = month
            roots = db.execute(
                """SELECT * FROM migration_batch_items
                   WHERE tenant_id=? AND batch_id=? AND
                         item_role='ROOT' AND result='POSTED'
                   ORDER BY id""",
                (TENANT_ID, batch["id"])).fetchall()
            for root in roots:
                category = root["object_category"]
                short = OA_SHORT.get(category)
                if short is None:
                    continue
                payload = _loads(root["source_payload"])
                if not isinstance(payload, dict):
                    payload = {}
                fact_key = f"migration_batch_items:{root['id']}"
                object_key = fact_key
                if category == "OPENING_BALANCE":
                    entry = db.execute(
                        """SELECT fa.account_code FROM
                           fund_ledger_entries e JOIN fund_accounts fa
                             ON fa.tenant_id=e.tenant_id
                             AND fa.id=e.fund_account_id
                           WHERE e.tenant_id=? AND
                                 e.source_type='OPENING_BALANCE' AND
                                 e.source_id=? LIMIT 1""",
                        (TENANT_ID, root["id"])).fetchone()
                    if entry is not None:
                        object_key = f"account:{entry['account_code']}"
                amount, extras = oa_effective_amount(db, root)
                expression = None
                note = None
                if category == "UNRESOLVED":
                    note = "LISTING_ONLY"
                elif category == "DEPOSIT_HELD" and \
                        OA_CUSTODIAN.get(
                            str(payload.get("custodian_type"))) \
                        != "COMPANY":
                    note = "NOTE_ONLY"
                else:
                    expression = {"nature": OA_NATURE[short]}
                scope_row = scopes.get(object_key)
                facts.append({
                    "root_item_id": int(root["id"]),
                    "fact_key": fact_key,
                    "source_identity_key": root["source_identity_key"],
                    "object_key": object_key,
                    "object_category": category,
                    "category": short,
                    "effective_amount": amount,
                    "historical_paid_amount":
                        extras.get("historical_paid_amount"),
                    "listing_amount":
                        f11_payload_amount(payload)
                        if category == "UNRESOLVED" else None,
                    "expression": expression,
                    "note": note,
                    "excluded": bool(scope_row is not None and
                                     scope_row["entered_flag"]),
                    "batch_id": int(batch["id"]),
                    "first_open_month": month,
                    "source_record_key": root["source_record_key"],
                })
        return identity, first_open, facts

    def oa_rule(db, source_kind, category=None):
        if category is None:
            rows = db.execute(
                """SELECT * FROM account_mapping_rules
                   WHERE tenant_id=? AND source_kind=? AND
                         fund_category IS NULL AND status='ACTIVE'
                   ORDER BY version DESC, id DESC""",
                (TENANT_ID, source_kind)).fetchall()
        else:
            rows = db.execute(
                """SELECT * FROM account_mapping_rules
                   WHERE tenant_id=? AND source_kind=? AND
                         fund_category=? AND status='ACTIVE'
                   ORDER BY version DESC, id DESC""",
                (TENANT_ID, source_kind, category)).fetchall()
        return rows[0] if rows else None

    def oa_batch_view(row):
        out = present(row)
        out["coverage"] = _loads(row["coverage_json"])
        out["exclusions"] = _loads(row["exclusions_json"])
        return out

    @router.get("/opening-accounting/scopes",
                dependencies=[Depends(g106_read)])
    def oa_list_scopes(actor=Depends(require_actor)):
        def operation(db):
            identity = oa_scope_identity(db, actor)
            rows = oa_scopes(db, identity)
            return {
                "scope_identity": identity,
                "scopes": [{
                    "object_key": key,
                    "entered_flag": bool(row["entered_flag"]),
                    "evidence_file_id": row["evidence_file_id"],
                    "version": int(row["version"]),
                } for key, row in sorted(rows.items())],
            }
        return write(operation)

    @router.post("/opening-accounting/scopes",
                 dependencies=[Depends(g106_write)])
    def oa_register_scope(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("object_key", "entered_flag",
                                   "evidence_file_id"),
                         required=("object_key", "entered_flag"))
        object_key = _check_str(values["object_key"], "object_key", 191)
        if object_key == OA_SCOPE_SENTINEL:
            invalid("object_key が正しくありません")
        if not isinstance(values["entered_flag"], bool):
            invalid("entered_flag が正しくありません")
        evidence = values.get("evidence_file_id")
        if evidence is not None and not _is_int(evidence):
            invalid("evidence_file_id が正しくありません")

        def operation(db):
            identity = oa_scope_identity(db, actor)
            existing = db.execute(
                """SELECT * FROM opening_accounting_scopes
                   WHERE tenant_id=? AND scope_identity=? AND
                         object_key=?""",
                (TENANT_ID, identity, object_key)).fetchone()
            if existing is None:
                row_id = oa_insert(db, actor,
                                   "opening_accounting_scopes", {
                    "scope_identity": identity,
                    "object_key": object_key,
                    "entered_flag": 1 if values["entered_flag"] else 0,
                    "evidence_file_id": evidence, "version": 1,
                    "updated_by": actor.user_id,
                    "updated_at": datetime.utcnow()})
            else:
                row_id = existing["id"]
                db.execute(
                    """UPDATE opening_accounting_scopes
                       SET entered_flag=?, evidence_file_id=?,
                           version=version+1, updated_by=?,
                           updated_at=UTC_TIMESTAMP(6)
                       WHERE tenant_id=? AND id=?""",
                    (1 if values["entered_flag"] else 0, evidence,
                     actor.user_id, TENANT_ID, row_id))
            row = db.execute(
                """SELECT * FROM opening_accounting_scopes
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, row_id)).fetchone()
            audit106(db, actor, "g106.opening_accounting.scope",
                     "opening_accounting_scopes", row_id,
                     ref=object_key)
            return {
                "scope_identity": identity,
                "object_key": object_key,
                "entered_flag": bool(row["entered_flag"]),
                "evidence_file_id": row["evidence_file_id"],
                "version": int(row["version"]),
            }
        return write(operation)

    @router.get("/opening-accounting/facts",
                dependencies=[Depends(g106_read)])
    def oa_list_facts(actor=Depends(require_actor)):
        def operation(db):
            identity, first_open, facts = oa_mother_facts(db, actor)
            return {"scope_identity": identity,
                    "first_open_month": first_open, "facts": facts}
        return write(operation)

    @router.post("/opening-accounting/batches",
                 dependencies=[Depends(g106_write)])
    def oa_generate_batch(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("format",), required=("format",))
        fmt = values["format"]
        if fmt not in OA_FORMATS:
            invalid("format が正しくありません")

        def operation(db):
            identity, first_open, facts = oa_mother_facts(db, actor)
            if not facts:
                conflict("E-OPENING-EMPTY: RECONCILED 済の期初事実が"
                         "ありません")
            expressed = [f for f in facts
                         if f["expression"] is not None
                         and f["effective_amount"] > 0]
            included = [f for f in expressed if not f["excluded"]]
            if not included:
                raise HTTPException(
                    409, "E-OPENING-ALL-ENTERED: 会計ソフト側で範囲"
                    "全体が入力済みのため期初仕訳の輸出は禁止します。"
                    "期初残高対照表（帳票 1 / REPORT_1）を出力して"
                    "ください")
            counterpart_rule = oa_rule(db, "OPENING_BALANCE")
            if counterpart_rule is None:
                conflict("E-OPENING-RULE-MISSING: OPENING_BALANCE")
            counterpart_code = counterpart_rule["credit_account_code"]
            rules = {}
            missing = []
            for fact in included:
                if fact["category"] in rules or \
                        fact["category"] in missing:
                    continue
                rule = oa_rule(db, "OPENING_ITEM", fact["category"])
                if rule is None:
                    missing.append(fact["category"])
                else:
                    rules[fact["category"]] = rule
            if missing:
                conflict("E-OPENING-RULE-MISSING: "
                         + ", ".join(sorted(missing)))
            for fact in included:
                rule = rules[fact["category"]]
                if counterpart_code not in (
                        rule["debit_account_code"],
                        rule["credit_account_code"]):
                    conflict(
                        "E-OPENING-UNBALANCED: 科目規則 "
                        f"{rule['rule_code']} が単一の期初衔接相手科目"
                        "に対して立ちません")
            coverage_hash = _sha256(_canonical({
                "scope_identity": identity, "format": fmt,
                "counterpart_rule": [
                    int(counterpart_rule["id"]),
                    int(counterpart_rule["version"])],
                "facts": [[f["fact_key"], f["effective_amount"],
                           int(rules[f["category"]]["id"])]
                          for f in included],
            }))
            existing = db.execute(
                """SELECT * FROM journal_export_batches
                   WHERE tenant_id=? AND mode='OPENING' AND
                         scope_identity=? AND status IN
                         ('DRAFT', 'CONFIRMED', 'EXPORTED')
                   ORDER BY id""",
                (TENANT_ID, identity)).fetchall()
            for row in existing:
                coverage = _loads(row["coverage_json"])
                if isinstance(coverage, dict) and \
                        coverage.get("hash") == coverage_hash:
                    return oa_batch_view(row)
            db.execute(
                """UPDATE journal_export_batches
                   SET status='SUPERSEDED', updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND mode='OPENING' AND
                         status='DRAFT'""", (TENANT_ID,))
            seq = db.execute(
                """SELECT COUNT(*) AS n FROM journal_export_batches
                   WHERE tenant_id=? AND mode='OPENING'""",
                (TENANT_ID,)).fetchone()["n"] + 1
            total = sum(f["effective_amount"] for f in included)
            batch_id = oa_insert(db, actor, "journal_export_batches", {
                "batch_code": f"OPA-{seq:04d}", "mode": "OPENING",
                "period_month": (first_open or "")[:7] or None,
                "format": fmt, "status": "DRAFT",
                "total_debit": total, "total_credit": total,
                "coverage_json": None, "exclusions_json": None,
                "file_id": None, "scope_identity": identity,
                "generated_by": actor.user_id, "confirmed_by": None,
                "confirmed_at": None, "created_at": datetime.utcnow(),
                "updated_at": datetime.utcnow()})
            line_ids = []
            for fact in included:
                rule = rules[fact["category"]]
                canonical = f"{fact['fact_key']}:OPENING"
                line = db.execute(
                    """SELECT * FROM journal_lines
                       WHERE tenant_id=? AND canonical_fact_key=?""",
                    (TENANT_ID, canonical)).fetchone()
                if line is None:
                    line_id = oa_insert(db, actor, "journal_lines", {
                        "canonical_fact_key": canonical,
                        "fact_key": fact["fact_key"],
                        "source_entity": "migration_batch_items",
                        "source_id": fact["root_item_id"],
                        "presentation_kind": "OPENING",
                        "source_kind": "OPENING_BALANCE"
                            if fact["category"] == "F1"
                            else "OPENING_ITEM",
                        "correction_seq": 0,
                        "correction_event_key": None,
                        "rule_id": int(rule["id"]),
                        "rule_version": int(rule["version"]),
                        "journal_date": fact["first_open_month"],
                        "debit_account_code":
                            rule["debit_account_code"],
                        "debit_account_name":
                            rule["debit_account_name"],
                        "debit_sub_name": rule["debit_sub_name"],
                        "debit_tax_category":
                            rule["debit_tax_category"]
                            or rule["tax_category"],
                        "debit_tax_amount": None,
                        "credit_account_code":
                            rule["credit_account_code"],
                        "credit_account_name":
                            rule["credit_account_name"],
                        "credit_sub_name": rule["credit_sub_name"],
                        "credit_tax_category":
                            rule["credit_tax_category"]
                            or rule["tax_category"],
                        "credit_tax_amount": None,
                        "amount": fact["effective_amount"],
                        "summary": "会計期初残高の移転 "
                            f"{fact['category']} "
                            f"{fact['source_record_key']}"[:200],
                        "export_batch_id": None,
                        "reversal_of_line_id": None,
                        "created_by": actor.user_id,
                        "created_at": datetime.utcnow()})
                else:
                    line_id = int(line["id"])
                line_ids.append(line_id)
            coverage = {
                "hash": coverage_hash,
                "fact_keys": [f["fact_key"] for f in included],
                "line_ids": line_ids,
                "amounts": {f["fact_key"]: f["effective_amount"]
                            for f in included},
            }
            exclusions = [{
                "fact_key": f["fact_key"],
                "object_key": f["object_key"],
                "root_item_id": f["root_item_id"],
                "reason": "ENTERED_IN_SOFTWARE",
            } for f in expressed if f["excluded"]]
            db.execute(
                """UPDATE journal_export_batches
                   SET coverage_json=?, exclusions_json=?,
                       updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (_canonical(coverage), _canonical(exclusions),
                 TENANT_ID, batch_id))
            audit106(db, actor, "g106.opening_accounting.generate",
                     "journal_export_batches", batch_id,
                     ref=coverage_hash[:12])
            row = db.execute(
                """SELECT * FROM journal_export_batches
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, batch_id)).fetchone()
            return oa_batch_view(row)
        return write(operation)

    def oa_batch_lines(db, batch):
        coverage = _loads(batch["coverage_json"])
        line_ids = []
        if isinstance(coverage, dict):
            line_ids = [int(x) for x in coverage.get("line_ids") or []]
        rows = []
        if line_ids:
            marks = ", ".join("?" for _ in line_ids)
            rows = db.execute(
                f"""SELECT * FROM journal_lines
                    WHERE tenant_id=? AND id IN ({marks})
                    ORDER BY id""",
                (TENANT_ID, *line_ids)).fetchall()
        extra = db.execute(
            """SELECT * FROM journal_lines
               WHERE tenant_id=? AND export_batch_id=? ORDER BY id""",
            (TENANT_ID, batch["id"])).fetchall()
        seen = {int(r["id"]) for r in rows}
        rows.extend(r for r in extra if int(r["id"]) not in seen)
        return rows

    def oa_render(fmt, lines, code_map=None):
        """Format adapter layer (spec 12.6): converts canonical
        journal lines to a target format. Byte-level details of the
        vendor formats (code page, separator) are absorbed here and
        recorded in the road's version-alignment record; the
        canonical lines are never affected."""
        def fields(line):
            date_text = str(line["journal_date"])[:10]
            return date_text, line["debit_account_name"], \
                int(line["amount"]), line["credit_account_name"], \
                line.get("summary") or ""
        if fmt == "GENERIC_CSV":
            out = ["journal_date,debit_account,debit_amount,"
                   "credit_account,credit_amount,summary"]
            for line in lines:
                d, dn, amt, cn, summary = fields(line)
                out.append(f"{d},{dn},{amt},{cn},{amt},{summary}")
            return {"format": fmt, "text": "\n".join(out) + "\n",
                    "rows": [row.split(",") for row in out[1:]]}
        if fmt == "YAYOI":
            rows = []
            for line in lines:
                d, dn, amt, cn, summary = fields(line)
                rows.append([d.replace("-", "/"), dn, str(amt), cn,
                             str(amt), summary])
            return {"format": fmt, "rows": rows,
                    "text": "\n".join(",".join(r) for r in rows)}
        if fmt == "KANTAHO":
            codes = dict(OA_SAMPLE_CODES)
            if code_map:
                codes.update({str(k): str(v)
                              for k, v in code_map.items()})
            rows = []
            for line in lines:
                d, dn, amt, cn, summary = fields(line)
                if dn not in codes or cn not in codes:
                    conflict("E-FORMAT-CODE-MISSING: 科目コード表に"
                             "無い科目です")
                rows.append([d.replace("-", "/"), codes[dn],
                             str(amt), codes[cn], str(amt), summary])
            return {"format": fmt, "rows": rows,
                    "text": "\n".join(",".join(r) for r in rows)}
        invalid("format が正しくありません")

    @router.post("/opening-accounting/format",
                 dependencies=[Depends(g106_write)])
    def oa_format(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("format", "lines", "code_map"),
                         required=("format", "lines"))
        fmt = values["format"]
        if fmt not in OA_FORMATS:
            invalid("format が正しくありません")
        raw_lines = values["lines"]
        if not isinstance(raw_lines, list) or not raw_lines:
            invalid("lines が必要です")
        lines = []
        for raw in raw_lines:
            if not isinstance(raw, dict):
                invalid("lines の要素が正しくありません")
            try:
                amount = int(raw["amount"])
            except (KeyError, TypeError, ValueError):
                invalid("lines の金額が正しくありません")
            lines.append({
                "journal_date": str(raw.get("journal_date") or ""),
                "debit_account_name": str(raw.get("debit_account")
                                          or ""),
                "credit_account_name": str(raw.get("credit_account")
                                           or ""),
                "amount": amount,
                "summary": str(raw.get("summary") or ""),
            })
        return oa_render(fmt, lines, values.get("code_map"))

    @router.post("/opening-accounting/batches/{batch_id}/export",
                 dependencies=[Depends(g106_write)])
    def oa_export_batch(batch_id: int, payload: dict,
                        actor=Depends(require_actor)):
        body_of(payload, ())

        def operation(db):
            batch = get(db, "journal_export_batches", batch_id,
                        lock=True)
            if batch["mode"] != "OPENING":
                conflict("E-OPENING-STATE: 期初モードの批次では"
                         "ありません")
            if batch["status"] == "EXPORTED":
                return dict(oa_batch_view(batch),
                            status="EXPORTED",
                            file_id=batch["file_id"])
            if batch["status"] not in ("DRAFT", "CONFIRMED"):
                conflict("E-OPENING-STATE: 輸出できる状態では"
                         "ありません")
            lines = oa_batch_lines(db, batch)
            counterpart_rule = oa_rule(db, "OPENING_BALANCE")
            counterpart_code = counterpart_rule[
                "credit_account_code"] if counterpart_rule else None
            total_debit = 0
            total_credit = 0
            for line in lines:
                if counterpart_code is not None and \
                        counterpart_code not in (
                            line["debit_account_code"],
                            line["credit_account_code"]):
                    conflict(
                        "E-OPENING-UNBALANCED: 批次の仕訳集合が単一"
                        "の期初衔接相手科目に対して立っていません"
                        f"（line {line['id']}）")
                total_debit += int(line["amount"])
                total_credit += int(line["amount"])
            if total_debit != total_credit or \
                    total_debit != int(batch["total_debit"]) or \
                    total_credit != int(batch["total_credit"]):
                conflict("E-OPENING-UNBALANCED: 借方・貸方合計が"
                         "一致しません")
            rendered = oa_render(batch["format"], lines)
            content = rendered["text"]
            data = content.encode("utf-8")
            storage_key = (f"g106/opening-accounting/"
                           f"{batch['batch_code']}.csv")
            file_id = oa_insert(db, actor, "stored_files", {
                "storage_key": storage_key,
                "original_name": f"{batch['batch_code']}.csv",
                "mime_type": "text/csv", "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "uploaded_by": actor.user_id, "status": "ACTIVE",
                "created_actor_type": "USER"})
            target = os.path.join(
                os.environ.get("ATTACHMENT_STORAGE_DIR")
                or "/app/attachments", storage_key)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(data)
            for line in lines:
                if line["export_batch_id"] is None:
                    db.execute(
                        """UPDATE journal_lines SET export_batch_id=?
                           WHERE tenant_id=? AND id=?""",
                        (batch_id, TENANT_ID, line["id"]))
            db.execute(
                """UPDATE journal_export_batches
                   SET status='EXPORTED', file_id=?,
                       updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (file_id, TENANT_ID, batch_id))
            audit106(db, actor, "g106.opening_accounting.export",
                     "journal_export_batches", batch_id,
                     ref=batch["batch_code"])
            return {"id": batch_id, "status": "EXPORTED",
                    "file_id": int(file_id), "content": content}
        return write(operation)

    @router.post("/opening-accounting/reclassify",
                 dependencies=[Depends(g106_write)])
    def oa_reclassify(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, (
            "root_item_id", "correction_event_key",
            "debit_account_code", "debit_account_name",
            "credit_account_code", "credit_account_name"),
            required=("root_item_id", "correction_event_key",
                      "debit_account_code", "debit_account_name",
                      "credit_account_code", "credit_account_name"))
        root_id = values["root_item_id"]
        if not _is_int(root_id) or root_id <= 0:
            invalid("root_item_id が正しくありません")
        event_key = _check_str(values["correction_event_key"],
                               "correction_event_key", 191)

        def operation(db):
            fact_key = f"migration_batch_items:{root_id}"
            # The (fact_key, correction_event_key) unique admits
            # one row per correction event, so the pair is anchored
            # on the REV row's event key and the COR row is reached
            # through its canonical key (same seq).
            existing = db.execute(
                """SELECT * FROM journal_lines
                   WHERE tenant_id=? AND fact_key=? AND
                         correction_event_key=? ORDER BY id""",
                (TENANT_ID, fact_key, event_key)).fetchall()
            if existing:
                rev = existing[0]
                seq0 = int(rev["correction_seq"])
                cor = db.execute(
                    """SELECT * FROM journal_lines
                       WHERE tenant_id=? AND canonical_fact_key=?""",
                    (TENANT_ID,
                     f"{fact_key}:OPENING:COR:{seq0}")).fetchone()
                if cor is not None:
                    return {"rev_line_id": int(rev["id"]),
                            "cor_line_id": int(cor["id"]),
                            "correction_seq": seq0}
            lines = db.execute(
                """SELECT * FROM journal_lines
                   WHERE tenant_id=? AND fact_key=? AND
                         presentation_kind='OPENING'
                   ORDER BY correction_seq, id""",
                (TENANT_ID, fact_key)).fetchall()
            if not lines:
                conflict("E-OPENING-STATE: 期初仕訳行がありません")
            current = lines[-1]
            seq = max(int(r["correction_seq"]) for r in lines) + 1
            base = f"{fact_key}:OPENING"
            amount = int(current["amount"])
            rev_id = oa_insert(db, actor, "journal_lines", {
                "canonical_fact_key": f"{base}:REV:{seq}",
                "fact_key": fact_key,
                "source_entity": "migration_batch_items",
                "source_id": root_id, "presentation_kind": "OPENING",
                "source_kind": current["source_kind"],
                "correction_seq": seq,
                "correction_event_key": event_key,
                "rule_id": int(current["rule_id"]),
                "rule_version": int(current["rule_version"]),
                "journal_date": current["journal_date"],
                "debit_account_code": current["credit_account_code"],
                "debit_account_name": current["credit_account_name"],
                "debit_sub_name": current["credit_sub_name"],
                "debit_tax_category": current["credit_tax_category"],
                "debit_tax_amount": current["credit_tax_amount"],
                "credit_account_code": current["debit_account_code"],
                "credit_account_name": current["debit_account_name"],
                "credit_sub_name": current["debit_sub_name"],
                "credit_tax_category": current["debit_tax_category"],
                "credit_tax_amount": current["debit_tax_amount"],
                "amount": amount,
                "summary": (current["summary"] or "")[:200],
                "export_batch_id": current["export_batch_id"],
                "reversal_of_line_id": int(current["id"]),
                "created_by": actor.user_id,
                "created_at": datetime.utcnow()})
            cor_id = oa_insert(db, actor, "journal_lines", {
                "canonical_fact_key": f"{base}:COR:{seq}",
                "fact_key": fact_key,
                "source_entity": "migration_batch_items",
                "source_id": root_id, "presentation_kind": "OPENING",
                "source_kind": current["source_kind"],
                "correction_seq": seq,
                "correction_event_key": None,
                "rule_id": int(current["rule_id"]),
                "rule_version": int(current["rule_version"]),
                "journal_date": current["journal_date"],
                "debit_account_code": values["debit_account_code"],
                "debit_account_name": values["debit_account_name"],
                "debit_sub_name": None, "debit_tax_category": None,
                "debit_tax_amount": None,
                "credit_account_code": values["credit_account_code"],
                "credit_account_name": values["credit_account_name"],
                "credit_sub_name": None, "credit_tax_category": None,
                "credit_tax_amount": None,
                "amount": amount,
                "summary": (current["summary"] or "")[:200],
                "export_batch_id": current["export_batch_id"],
                "reversal_of_line_id": None,
                "created_by": actor.user_id,
                "created_at": datetime.utcnow()})
            audit106(db, actor, "g106.opening_accounting.reclassify",
                     "migration_batch_items", root_id, ref=event_key)
            return {"rev_line_id": int(rev_id),
                    "cor_line_id": int(cor_id), "correction_seq": seq}
        return write(operation)


    # -- B7 module D additions (spec section 13: four accounting
    # reports + transcription boundary) ------------------------------
    # All four reports are read-only derivations for internal
    # management / accounting linkage (CF-06-05: NOT 04 statutory
    # documents). Rendering reuses the 04 document base
    # (pdf_export.build_pdf_isolated); nothing is registered in
    # document_templates. Outputs are stored via stored_files
    # versioning + file_links (B7-C-8, the B6 go-live report form;
    # no new meta table). Amounts are yen; the sign convention
    # "balance increase is positive" is stated on every report.
    # Generation never writes to a normative source or a business
    # entity (C-B7-13, this road's share: report generation +
    # opening-fact reading).
    from backend.pdf_export import build_pdf_isolated as _d_pdf

    D_REPORT_SIGN = "残高増加を正"
    D_HELD_CATEGORIES = (
        "OWNER_RENT", "OWNER_OTHER", "DEPOSIT", "UNALLOCATED",
        "UNIDENTIFIED", "ADVANCE")
    D_RECLASS_TYPES = ("RECLASSIFICATION", "ADVANCE_MATURITY")
    D_OWN_CATEGORY = "COMPANY_FUNDS"

    def _d_cell(value):
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return _canonical(value)
        return value

    def _d_store_report(db, actor, kind, title, columns, labels, rows,
                        extra):
        import csv as _csv
        import io as _io
        buf = _io.StringIO()
        buf.write(f"# {title}\n")
        buf.write(f"# 符号規約: {D_REPORT_SIGN}（残高増加を正）\n")
        writer = _csv.writer(buf)
        writer.writerow(labels)
        for row in rows:
            writer.writerow([_d_cell(row.get(key)) for key in columns])
        if extra.get("exclusions"):
            buf.write("# exclusions\n")
            for exclusion in extra["exclusions"]:
                buf.write("# " + _canonical(exclusion) + "\n")
        csv_text = buf.getvalue()
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        pdf_rows = [[str(_d_cell(row.get(key))) for key in columns]
                    for row in rows]
        pdf_bytes = _d_pdf(
            labels, pdf_rows, "management_report", now,
            str(actor.user_id), 60,
            context={"title": f"{title}（符号規約：{D_REPORT_SIGN}）"})
        version = int(db.execute(
            """SELECT COUNT(*) AS n FROM stored_files
               WHERE tenant_id=? AND storage_key LIKE ?""",
            (TENANT_ID, f"g106/accounting-reports/{kind}/%"),
        ).fetchone()["n"]) + 1
        entity_id = int(db.execute(
            """SELECT COALESCE(MAX(entity_id),0) AS m FROM file_links
               WHERE tenant_id=? AND entity_type='ACCOUNTING_REPORT'""",
            (TENANT_ID,)).fetchone()["m"]) + 1
        ids = {}
        import hashlib as _hl
        for fmt, data, mime in (
                ("csv", csv_text.encode("utf-8"), "text/csv"),
                ("pdf", pdf_bytes, "application/pdf")):
            digest = _hl.sha256(data).hexdigest()
            storage_key = (f"g106/accounting-reports/{kind}/"
                           f"v{version}.{fmt}")
            file_id = insert(db, actor, "stored_files", {
                "storage_key": storage_key,
                "original_name": f"{kind}-report-v{version}.{fmt}",
                "mime_type": mime, "size_bytes": len(data),
                "sha256": digest, "uploaded_by": actor.user_id,
                "status": "ACTIVE", "created_actor_type": "USER",
            })
            insert(db, actor, "file_links", {
                "file_id": file_id, "entity_type": "ACCOUNTING_REPORT",
                "entity_id": entity_id, "link_role": "REPORT",
                "visibility_class": "INTERNAL",
                "linked_by": actor.user_id,
            })
            target = os.path.join(
                os.environ.get("ATTACHMENT_STORAGE_DIR")
                or "/app/attachments", storage_key)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(data)
            ids[f"{fmt}_file_id"] = file_id
        audit106(db, actor, "g106.accounting_report.generated",
                 "stored_files", ids["pdf_file_id"],
                 ref=f"{kind}:v{version}")
        return {
            "report_kind": kind, "title": title,
            "sign_convention": D_REPORT_SIGN, "version": version,
            "columns": labels, "rows": rows, "csv": csv_text,
            "pdf_base64": __import__("base64").b64encode(
                pdf_bytes).decode("ascii"),
            **ids, **extra,
        }

    # Report 1: opening balance list (spec 13-1, C-B7-11(a)).
    @router.post("/accounting-reports/opening-balances", status_code=201,
                 dependencies=[Depends(g106_write)])
    def report_opening_balances(payload: dict,
                                actor=Depends(require_actor)):
        values = body_of(payload, ("batch_id", "as_of"))
        batch_id = values.get("batch_id")
        as_of = values.get("as_of")
        if batch_id is not None and not _is_int(batch_id):
            invalid("batch_id が正しくありません")

        def operation(db):
            if as_of:
                rows = []
                found = db.execute(
                    """SELECT e.fund_account_id AS aid,
                              COALESCE(SUM(CASE WHEN e.direction='IN'
                                  THEN e.amount ELSE -e.amount END),0)
                                  AS amount
                       FROM fund_ledger_entries e
                       WHERE e.tenant_id=? AND e.posting_date<=?
                       GROUP BY e.fund_account_id
                       ORDER BY e.fund_account_id""",
                    (TENANT_ID, str(as_of)[:10])).fetchall()
                for found_row in found:
                    account = get(db, "fund_accounts",
                                  int(found_row["aid"]))
                    rows.append({
                        "account_code": account["account_code"],
                        "account_name": account["account_name"],
                        "account_type": account["account_type"],
                        "contract_id": None, "contract_code": None,
                        "purpose": "LEDGER_DERIVED",
                        "amount": int(found_row["amount"]),
                        "root_amount": int(found_row["amount"]),
                        "item_ref": f"fund_accounts:{account['id']}",
                        "entry_id": None, "segment_id": None,
                        "allocations": []})
                return _d_store_report(
                    db, actor, "opening-balances",
                    "期初残高一覧表（任意時点版）",
                    ("account_code", "account_name", "account_type",
                     "contract_code", "purpose", "amount", "item_ref"),
                    ("口座コード", "口座名義", "口座種別", "契约",
                     "帰属種別", "金額", "根拠 item 参照"),
                    rows, {"as_of": str(as_of)[:10]})
            batches = db.execute(
                """SELECT * FROM migration_batches WHERE tenant_id=?
                   AND status IN ('RECONCILED', 'CLOSED')
                   AND migration_kind='INITIAL_ONBOARDING'"""
                + (" AND id=?" if batch_id is not None else "")
                + " ORDER BY id",
                (TENANT_ID, batch_id) if batch_id is not None
                else (TENANT_ID,)).fetchall()
            if batch_id is not None and not batches:
                invalid("E-REPORT-BATCH: RECONCILED 済の批次では"
                        "ありません")
            rows = []
            root_total = 0
            segment_total = 0
            for batch in batches:
                entries = db.execute(
                    """SELECT * FROM fund_ledger_entries
                       WHERE tenant_id=? AND migration_batch_id=?
                         AND source_type='OPENING_BALANCE'
                         AND reversal_of_id IS NULL
                       ORDER BY id""",
                    (TENANT_ID, batch["id"])).fetchall()
                for entry in entries:
                    account = get(db, "fund_accounts",
                                  int(entry["fund_account_id"]))
                    root_item_id = int(entry["source_id"])
                    correction = db.execute(
                        """SELECT posted_amount FROM migration_batch_items
                           WHERE tenant_id=? AND root_item_id=?
                             AND item_role='CORRECTION'
                           ORDER BY correction_seq DESC LIMIT 1""",
                        (TENANT_ID, root_item_id)).fetchone()
                    # Section 13.4 settled calibre: the effective
                    # value applies every landed CORRECTION increment
                    # to the root.
                    root_amount = int(
                        correction["posted_amount"]
                        if correction is not None
                        and correction["posted_amount"] is not None
                        else entry["amount"])
                    root_total += root_amount
                    segments = db.execute(
                        """SELECT * FROM opening_fund_segments
                           WHERE tenant_id=? AND fund_entry_id=?
                           ORDER BY id""",
                        (TENANT_ID, entry["id"])).fetchall()
                    for segment in segments:
                        segment_total += int(segment["amount"])
                        allocations = db.execute(
                            """SELECT * FROM opening_allocations
                               WHERE tenant_id=? AND segment_id=?
                               ORDER BY id""",
                            (TENANT_ID, segment["id"])).fetchall()
                        contract_code = None
                        if segment["contract_id"] is not None:
                            contract = db.execute(
                                """SELECT contract_code FROM
                                   management_contracts
                                   WHERE tenant_id=? AND id=?""",
                                (TENANT_ID,
                                 int(segment["contract_id"]))).fetchone()
                            contract_code = (contract["contract_code"]
                                             if contract else None)
                        rows.append({
                            "account_code": account["account_code"],
                            "account_name": account["account_name"],
                            "account_type": account["account_type"],
                            "contract_id": segment["contract_id"],
                            "contract_code": contract_code,
                            "purpose": segment["purpose"],
                            "amount": int(segment["amount"]),
                            "root_amount": root_amount,
                            "item_ref":
                                f"migration_batch_items:{root_item_id}",
                            "entry_id": int(entry["id"]),
                            "segment_id": int(segment["id"]),
                            "segment_key": segment["segment_key"],
                            "segment_status": segment["status"],
                            "basis_ref":
                                f"{segment['basis_type']}:"
                                f"{segment['basis_key']}",
                            "allocations": [{
                                "id": int(a["id"]),
                                "ref_object_type": a["ref_object_type"],
                                "ref_object_id": int(a["ref_object_id"]),
                                "amount": int(a["amount"]),
                                "status": a["status"],
                            } for a in allocations]})
            return _d_store_report(
                db, actor, "opening-balances", "期初残高一覧表",
                ("account_code", "account_name", "account_type",
                 "contract_code", "purpose", "amount", "root_amount",
                 "item_ref", "basis_ref"),
                ("口座コード", "口座名義", "口座種別", "契约",
                 "帰属種別", "金額", "根金額（実効値）",
                 "根拠 item 参照", "帰属根拠"),
                rows, {"root_total": root_total,
                       "segment_total": segment_total,
                       "batch_ids": [int(b["id"]) for b in batches]})
        return write(operation)

    # Report 2: journal listing (spec 13-2, C-B7-11(b)).
    D_JL_COLUMNS = (
        "id", "canonical_fact_key", "fact_key", "source_entity",
        "source_id", "presentation_kind", "source_kind",
        "correction_seq", "correction_event_key", "rule_id",
        "rule_version", "journal_date", "debit_account_code",
        "debit_account_name", "debit_sub_name", "debit_tax_category",
        "debit_tax_amount", "credit_account_code", "credit_account_name",
        "credit_sub_name", "credit_tax_category", "credit_tax_amount",
        "amount", "summary", "export_batch_id", "reversal_of_line_id")

    @router.post("/accounting-reports/journal-listing", status_code=201,
                 dependencies=[Depends(g106_write)])
    def report_journal_listing(payload: dict,
                               actor=Depends(require_actor)):
        values = body_of(payload, ("batch_id", "period_from",
                                   "period_to"))
        batch_id = values.get("batch_id")
        period_from = values.get("period_from")
        period_to = values.get("period_to")
        if batch_id is None and not (period_from and period_to):
            invalid("batch_id 又は期間（period_from/period_to）が"
                    "必要です")

        def operation(db):
            landed = db.execute(
                """SELECT COUNT(*) AS n FROM information_schema.TABLES
                   WHERE TABLE_SCHEMA=DATABASE()
                     AND TABLE_NAME='journal_lines'""").fetchone()["n"]
            if not landed:
                invalid("E-REPORT-SOURCE: journal_lines は未落位です"
                        "（迁移 v33）")
            exclusions = []
            batch_info = None
            if batch_id is not None:
                batch = db.execute(
                    """SELECT * FROM journal_export_batches
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, batch_id)).fetchone()
                if batch is None:
                    raise HTTPException(404, "対象データが見つかりません")
                batch_info = {
                    "batch_id": int(batch["id"]),
                    "batch_code": batch["batch_code"],
                    "mode": batch["mode"], "status": batch["status"],
                    "format": batch["format"],
                    "period_month": batch["period_month"],
                    "total_debit": int(batch["total_debit"]),
                    "total_credit": int(batch["total_credit"])}
                exclusions = _loads(batch["exclusions_json"]) or []
                lines = db.execute(
                    """SELECT * FROM journal_lines
                       WHERE tenant_id=? AND export_batch_id=?
                       ORDER BY journal_date, id""",
                    (TENANT_ID, batch_id)).fetchall()
            else:
                lines = db.execute(
                    """SELECT * FROM journal_lines
                       WHERE tenant_id=? AND journal_date>=?
                         AND journal_date<=?
                       ORDER BY journal_date, id""",
                    (TENANT_ID, str(period_from)[:10],
                     str(period_to)[:10])).fetchall()
                batches = db.execute(
                    """SELECT exclusions_json FROM journal_export_batches
                       WHERE tenant_id=? AND period_month>=?
                         AND period_month<=?""",
                    (TENANT_ID, str(period_from)[:7],
                     str(period_to)[:7])).fetchall()
                for brow in batches:
                    exclusions.extend(_loads(brow["exclusions_json"])
                                      or [])
                batch_info = {"period_from": str(period_from)[:10],
                              "period_to": str(period_to)[:10]}
            rows = []
            for line in lines:
                row = {key: (str(line[key]) if key == "journal_date"
                             else line[key]) for key in D_JL_COLUMNS}
                row.update(batch_info)
                rows.append(row)
            columns = D_JL_COLUMNS + ("batch_code",)
            return _d_store_report(
                db, actor, "journal-listing", "仕訳一覧表",
                columns, columns, rows,
                {"batch": batch_info, "exclusions": exclusions})
        return write(operation)

    # Report 3: custody (azukari) changes (spec 13-3, C-B7-12(a)).
    @router.post("/accounting-reports/custody-changes", status_code=201,
                 dependencies=[Depends(g106_write)])
    def report_custody_changes(payload: dict,
                               actor=Depends(require_actor)):
        values = body_of(payload, ("period_from", "period_to"),
                         required=("period_from", "period_to"))
        period_from = str(values["period_from"])[:10]
        period_to = str(values["period_to"])[:10]
        if not period_from < period_to:
            invalid("E-REPORT-PERIOD: period_from は period_to より"
                    "前でなければなりません")

        def operation(db):
            held = ",".join(f"'{c}'" for c in D_HELD_CATEGORIES)
            opening_rows = db.execute(
                f"""SELECT management_contract_id AS cid,
                       COALESCE(SUM(CASE WHEN direction='IN'
                           THEN amount ELSE -amount END),0) AS total
                    FROM fund_ledger_entries
                    WHERE tenant_id=? AND fund_category<>'COMPANY_FUNDS'
                      AND ((fund_category IN ({held}) AND posting_date<?)
                           OR (migration_batch_id IS NOT NULL
                               AND posting_date<?))
                    GROUP BY management_contract_id""",
                (TENANT_ID, period_from, period_to)).fetchall()
            opening = {r["cid"]: int(r["total"]) for r in opening_rows}
            movements = db.execute(
                f"""SELECT * FROM fund_ledger_entries
                    WHERE tenant_id=? AND posting_date>=?
                      AND posting_date<? AND migration_batch_id IS NULL
                      AND fund_category IN ({held}, 'COMPANY_FUNDS')
                    ORDER BY id""",
                (TENANT_ID, period_from, period_to)).fetchall()
            groups = {}
            for entry in movements:
                groups.setdefault(entry["transaction_group_id"],
                                  []).append(entry)
            bank = {}
            attribution = {}
            conversion = {}
            conversion_refs = {}

            def _add(table, cid, amount):
                table[cid] = table.get(cid, 0) + amount

            for group_id, legs in groups.items():
                held_legs = [e for e in legs
                             if e["fund_category"] != D_OWN_CATEGORY]
                if not held_legs:
                    continue
                is_reclass = any(
                    e["entry_type"] in D_RECLASS_TYPES for e in legs)
                crossing = is_reclass and any(
                    e["fund_category"] == D_OWN_CATEGORY for e in legs)
                for leg in held_legs:
                    signed = (int(leg["amount"])
                              if leg["direction"] == "IN"
                              else -int(leg["amount"]))
                    cid = leg["management_contract_id"]
                    if not is_reclass:
                        _add(bank, cid, signed)
                    elif crossing:
                        _add(conversion, cid, signed)
                        conversion_refs.setdefault(cid, set()).add(
                            f"{leg['source_type']}:{leg['source_id']}")
                    else:
                        _add(attribution, cid, signed)
            contract_ids = (set(opening) | set(bank) | set(attribution)
                            | set(conversion))
            rows = []
            for cid in sorted(contract_ids,
                              key=lambda v: (v is None, v or 0)):
                bank_net = bank.get(cid, 0)
                row_opening = opening.get(cid, 0)
                row_attr = attribution.get(cid, 0)
                row_conv = conversion.get(cid, 0)
                contract_code = None
                if cid is not None:
                    contract = db.execute(
                        """SELECT contract_code FROM management_contracts
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, cid)).fetchone()
                    contract_code = (contract["contract_code"]
                                     if contract else None)
                rows.append({
                    "contract_id": cid, "contract_code": contract_code,
                    "opening_balance": row_opening,
                    "bank_in": max(bank_net, 0) if bank_net else 0,
                    "bank_out": max(-bank_net, 0) if bank_net else 0,
                    "bank_net": bank_net,
                    "attribution_change": row_attr,
                    "nature_conversion": row_conv,
                    "nature_conversion_refs":
                        sorted(conversion_refs.get(cid, set())),
                    "closing_balance":
                        row_opening + bank_net + row_attr + row_conv})
            # bank_in / bank_out must be gross, not the net split:
            # recompute gross from the non-reclass held legs.
            gross = {}
            for group_id, legs in groups.items():
                if any(e["entry_type"] in D_RECLASS_TYPES for e in legs):
                    continue
                for leg in legs:
                    if leg["fund_category"] == D_OWN_CATEGORY:
                        continue
                    cid = leg["management_contract_id"]
                    pair = gross.setdefault(cid, [0, 0])
                    if leg["direction"] == "IN":
                        pair[0] += int(leg["amount"])
                    else:
                        pair[1] += int(leg["amount"])
            for row in rows:
                pair = gross.get(row["contract_id"], [0, 0])
                row["bank_in"], row["bank_out"] = pair
            return _d_store_report(
                db, actor, "custody-changes", "預り金増減表",
                ("contract_code", "opening_balance", "bank_in",
                 "bank_out", "attribution_change", "nature_conversion",
                 "nature_conversion_refs", "closing_balance"),
                ("契约", "期初残高", "当期実銀行増減（入）",
                 "当期実銀行増減（出）", "帰属変化", "性質転換",
                 "性質転換根拠事実参照", "期末残高"),
                rows, {"period_from": period_from,
                       "period_to": period_to})
        return write(operation)

    # Report 4: go-live verification summary (spec 13-4, C-B7-12(b)).
    # The column definition IS the B6 go-live completion report's:
    # this derivation reuses the same open-case query, case_present
    # (whose F11 amount comes from f11_payload_amount, the single
    # payload reader) and impact split -- no second item definition.
    @router.post("/accounting-reports/go-live-summary", status_code=201,
                 dependencies=[Depends(g106_write)])
    def report_go_live_summary(payload: dict,
                               actor=Depends(require_actor)):
        values = body_of(payload, ("plan_id", "customer_confirmation"),
                         required=("plan_id",))
        plan_id = values["plan_id"]
        if not _is_int(plan_id):
            invalid("E-REPORT-PLAN: plan_id must be an integer")
        confirmation = values.get("customer_confirmation")
        if not isinstance(confirmation, dict) \
                or not confirmation.get("confirmed_by"):
            invalid("E-REPORT-CONFIRMATION: customer_confirmation with "
                    "confirmed_by is mandatory for the go-live report")

        def operation(db):
            plan = get(db, "onboarding_plans", plan_id)
            found = db.execute(
                """SELECT * FROM operation_cases WHERE tenant_id=?
                   AND status IN ('OPEN', 'IN_PROGRESS', 'ESCALATED')
                   ORDER BY id""", (TENANT_ID,)).fetchall()
            open_cases = [case_present(db, row) for row in found]
            split = {"BLOCKING": 0, "NON_BLOCKING": 0}
            f11_total = 0
            for case in open_cases:
                split[case["go_live_impact"]] = \
                    split.get(case["go_live_impact"], 0) + 1
                if case.get("amount"):
                    f11_total += int(case["amount"])
            rows = [{
                "case_code": c.get("case_code"),
                "case_type": c.get("case_type"),
                "status": c.get("status"),
                "go_live_impact": c.get("go_live_impact"),
                "owner_user_id": c.get("owner_user_id"),
                "due_date": (str(c["due_date"])[:10]
                             if c.get("due_date") else None),
                "amount": c.get("amount"),
                "ref_object_type": c.get("ref_object_type"),
                "ref_object_id": c.get("ref_object_id"),
            } for c in open_cases]
            return _d_store_report(
                db, actor, "go-live-summary", "導入検証サマリ",
                ("case_code", "case_type", "status", "go_live_impact",
                 "owner_user_id", "due_date", "amount",
                 "ref_object_type", "ref_object_id"),
                ("case コード", "case 種別", "状態",
                 "go_live_impact", "責任者", "処置期限", "金額",
                 "関聯種別", "関聯 ID"),
                rows, {
                    "plan_id": int(plan["id"]),
                    "plan_code": plan["plan_code"],
                    "open_cases_total": len(rows),
                    "go_live_impact_counts": split,
                    "f11_amount_total": f11_total,
                    "blocking": d_blocking_count(db),
                    "customer_confirmation": confirmation})
        return write(operation)


    # ================================================================
    # B8 module C (spec 16): bundled manual distribution, support
    # tickets, incident notices. The manual's canonical copy is the
    # static document set under docs/manual/ in this repository
    # (version directories + CURRENT pointer); the online endpoints
    # below are a replica distribution of that bundled copy and serve
    # its bytes unchanged. Support tickets keep the customer-visible
    # surface strictly separate from internal_note. Vendor incident
    # notices arrive only as signed packages; the Ed25519 public key
    # is read from the VENDOR_NOTICE_PUBLIC_KEY environment variable
    # and no signing key exists anywhere in the application.
    # ================================================================
    import base64 as _b8c_b64
    import os as _b8c_os

    _B8C_MANUAL_ROOT = _b8c_os.path.join(
        _b8c_os.path.dirname(_b8c_os.path.dirname(
            _b8c_os.path.abspath(__file__))), "docs", "manual")
    _B8C_TICKET_TRANSITIONS = {
        "OPEN": {"IN_PROGRESS"},
        "IN_PROGRESS": {"ANSWERED"},
        "ANSWERED": {"CLOSED", "IN_PROGRESS"},
        "CLOSED": {"REOPENED"},
        "REOPENED": {"IN_PROGRESS"},
    }
    _B8C_TICKET_CATEGORIES = {
        "OPERATION", "DATA", "INCIDENT", "CONTRACT", "BILLING"}
    _B8C_REF_TABLES = {
        "JOB": ("onboarding_import_jobs", "job_code"),
        "PLAN": ("onboarding_plans", "plan_code"),
        "BATCH": ("migration_batches", "batch_code"),
        "CONTRACT": ("management_contracts", "contract_code"),
    }
    _B8C_NOTICE_FIELDS = (
        "notice_key", "title", "body", "severity", "status",
        "effective_from", "effective_to", "visible_scope",
        "visible_tenants")
    _B8C_SEVERITIES = {"LOW", "MEDIUM", "HIGH", "CRITICAL"}
    _B8C_NOTICE_STATUSES = {"OPEN", "UPDATE", "RESOLVED", "CANCELLED"}

    def _b8c_manual_versions():
        versions = []
        if _b8c_os.path.isdir(_B8C_MANUAL_ROOT):
            for name in sorted(_b8c_os.listdir(_B8C_MANUAL_ROOT)):
                if name.startswith("v") and _b8c_os.path.isdir(
                        _b8c_os.path.join(_B8C_MANUAL_ROOT, name)):
                    versions.append(name)
        return versions

    def _b8c_manual_current():
        pointer = _b8c_os.path.join(_B8C_MANUAL_ROOT, "CURRENT")
        try:
            with open(pointer, encoding="utf-8") as handle:
                return handle.read().strip()
        except OSError:
            return None

    @router.get("/manual", dependencies=[Depends(g106_read)])
    def b8c_manual_index(actor=Depends(require_actor)):
        return {"current_version": _b8c_manual_current(),
                "versions": _b8c_manual_versions()}

    @router.get("/manual/content", dependencies=[Depends(g106_read)])
    def b8c_manual_content(version: str, name: str,
                           actor=Depends(require_actor)):
        if version not in _b8c_manual_versions():
            raise HTTPException(404, "E-MANUAL-VERSION: 指定された版の"
                                "手冊がありません")
        if (not name or name in (".", "..") or "/" in name
                or "\\" in name or ".." in name
                or not name.endswith(".md")):
            invalid("E-MANUAL-PATH: 手冊ファイル名が正しくありません")
        target = _b8c_os.path.join(_B8C_MANUAL_ROOT, version, name)
        if not _b8c_os.path.isfile(target):
            raise HTTPException(404, "E-MANUAL-PATH: 指定された手冊"
                                "ファイルがありません")
        with open(target, "rb") as handle:
            raw = handle.read()
        return {"version": version, "name": name,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "content": raw.decode("utf-8")}

    # -- support tickets ---------------------------------------------
    def _b8c_ticket_or_404(db, ticket_id, *, lock=False):
        row = db.execute(
            "SELECT * FROM support_tickets WHERE tenant_id=? AND id=?"
            + (" FOR UPDATE" if lock else ""), (TENANT_ID, ticket_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "対象データが見つかりません")
        return row

    def _b8c_verify_refs(db, refs):
        if refs is None:
            return []
        if not isinstance(refs, list):
            invalid("E-TICKET-REF: related_refs は配列で指定してください")
        verified = []
        for ref in refs:
            if not isinstance(ref, dict):
                invalid("E-TICKET-REF: related_refs の形式が不正です")
            ref_type = ref.get("ref_type")
            ref_id = ref.get("ref_id")
            if ref_type not in _B8C_REF_TABLES or not _is_int(ref_id):
                invalid("E-TICKET-REF: 参照種別または参照 ID が不正です")
            table, label_col = _B8C_REF_TABLES[ref_type]
            row = db.execute(
                f"SELECT id, {label_col} AS label FROM {table} "
                "WHERE tenant_id=? AND id=?", (TENANT_ID, ref_id),
            ).fetchone()
            if row is None:
                invalid(f"E-TICKET-REF: 参照先 {ref_type}#{ref_id} が"
                        "実在しません")
            verified.append({"ref_type": ref_type, "ref_id": ref_id,
                             "exists": True,
                             "label": row["label"]})
        return verified

    def _b8c_ticket_present(db, row, *, internal):
        out = present(row)
        out["related_refs"] = _loads(row["related_refs"]) or []
        replies = db.execute(
            """SELECT * FROM support_ticket_replies
               WHERE tenant_id=? AND ticket_id=? ORDER BY id""",
            (TENANT_ID, row["id"])).fetchall()
        out["replies"] = [present(r) for r in replies]
        if not internal:
            out.pop("internal_note", None)
        return out

    @router.post("/support-tickets", status_code=201,
                 dependencies=[Depends(g106_write)])
    def b8c_create_ticket(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, (
            "ticket_code", "category", "title", "body", "related_refs",
            "customer_visibility", "assignee", "internal_note"),
            required=("ticket_code", "category", "title", "body"))
        _check_str(values["ticket_code"], "ticket_code", 32)
        _check_str(values["title"], "title", 200)
        if values["category"] not in _B8C_TICKET_CATEGORIES:
            invalid("E-TICKET-INPUT: category が不正です")
        visibility = values.get("customer_visibility") or "ALL"
        if visibility not in ("ALL", "META_ONLY"):
            invalid("E-TICKET-INPUT: customer_visibility が不正です")
        if not isinstance(values["body"], str) or not values["body"]:
            invalid("E-TICKET-INPUT: body が不正です")

        def operation(db):
            verified = _b8c_verify_refs(db, values.get("related_refs"))
            assignee = values.get("assignee")
            if assignee is not None:
                if not _is_int(assignee) or db.execute(
                        "SELECT id FROM users WHERE id=?",
                        (assignee,)).fetchone() is None:
                    invalid("E-TICKET-INPUT: assignee が実在しません")
            db.execute(
                """INSERT INTO support_tickets
                   (tenant_id, ticket_code, category, title, body,
                    related_refs, status, assignee, customer_visibility,
                    internal_note, created_by, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,UTC_TIMESTAMP(),
                           UTC_TIMESTAMP())""",
                (TENANT_ID, values["ticket_code"], values["category"],
                 values["title"], values["body"], _canonical(verified),
                 "OPEN", assignee, visibility,
                 values.get("internal_note"), actor.user_id))
            ticket_id = db.execute(
                "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]
            audit106(db, actor, "g106.support_ticket.create",
                     "support_tickets", ticket_id,
                     ref=values["ticket_code"])
            return _b8c_ticket_present(
                db, _b8c_ticket_or_404(db, ticket_id), internal=True)
        return write(operation)

    @router.get("/support-tickets/unassigned",
                dependencies=[Depends(g106_read)])
    def b8c_unassigned_tickets(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM support_tickets WHERE tenant_id=?
                   AND assignee IS NULL
                   AND status IN ('OPEN','IN_PROGRESS','ANSWERED',
                                  'REOPENED')
                   ORDER BY id""", (TENANT_ID,)).fetchall()
            return [_b8c_ticket_present(db, r, internal=True)
                    for r in rows]
        return write(operation)

    @router.get("/support-tickets/{ticket_id}",
                dependencies=[Depends(g106_read)])
    def b8c_get_ticket(ticket_id: int, actor=Depends(require_actor)):
        def operation(db):
            return _b8c_ticket_present(
                db, _b8c_ticket_or_404(db, ticket_id), internal=True)
        return write(operation)

    @router.get("/support-tickets/{ticket_id}/customer",
                dependencies=[Depends(g106_read)])
    def b8c_get_ticket_customer(ticket_id: int,
                                actor=Depends(require_actor)):
        def operation(db):
            row = _b8c_ticket_or_404(db, ticket_id)
            if row["customer_visibility"] == "META_ONLY":
                return {"id": row["id"],
                        "ticket_code": row["ticket_code"],
                        "category": row["category"],
                        "title": row["title"],
                        "status": row["status"],
                        "customer_visibility": "META_ONLY",
                        "related_refs":
                            _loads(row["related_refs"]) or [],
                        "replies": []}
            return _b8c_ticket_present(db, row, internal=False)
        return write(operation)

    @router.post("/support-tickets/{ticket_id}/assign",
                 dependencies=[Depends(executive)])
    def b8c_assign_ticket(ticket_id: int, payload: dict,
                          actor=Depends(require_actor)):
        values = body_of(payload, ("assignee",), required=("assignee",))

        def operation(db):
            row = _b8c_ticket_or_404(db, ticket_id, lock=True)
            assignee = values["assignee"]
            if not _is_int(assignee) or db.execute(
                    "SELECT id FROM users WHERE id=?",
                    (assignee,)).fetchone() is None:
                invalid("E-TICKET-INPUT: assignee が実在しません")
            db.execute(
                """UPDATE support_tickets SET assignee=?,
                   updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (assignee, TENANT_ID, ticket_id))
            audit106(db, actor, "g106.support_ticket.assign",
                     "support_tickets", ticket_id, ref=str(assignee))
            return _b8c_ticket_present(
                db, _b8c_ticket_or_404(db, ticket_id), internal=True)
        return write(operation)

    @router.post("/support-tickets/{ticket_id}/transition",
                 dependencies=[Depends(g106_write)])
    def b8c_transition_ticket(ticket_id: int, payload: dict,
                              actor=Depends(require_actor)):
        values = body_of(payload, ("to_status",), required=("to_status",))

        def operation(db):
            row = _b8c_ticket_or_404(db, ticket_id, lock=True)
            target = values["to_status"]
            allowed = _B8C_TICKET_TRANSITIONS.get(row["status"], set())
            if target not in allowed:
                conflict(f"E-TICKET-TRANSITION: {row['status']} から "
                         f"{target} への遷移は許可されていません")
            db.execute(
                """UPDATE support_tickets SET status=?,
                   updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (target, TENANT_ID, ticket_id))
            audit106(db, actor, "g106.support_ticket.transition",
                     "support_tickets", ticket_id,
                     ref=f"{row['status']}->{target}")
            return _b8c_ticket_present(
                db, _b8c_ticket_or_404(db, ticket_id), internal=True)
        return write(operation)

    @router.post("/support-tickets/{ticket_id}/internal-note",
                 dependencies=[Depends(executive)])
    def b8c_ticket_internal_note(ticket_id: int, payload: dict,
                                 actor=Depends(require_actor)):
        values = body_of(payload, ("internal_note",),
                         required=("internal_note",))

        def operation(db):
            _b8c_ticket_or_404(db, ticket_id, lock=True)
            db.execute(
                """UPDATE support_tickets SET internal_note=?,
                   updated_at=UTC_TIMESTAMP(6)
                   WHERE tenant_id=? AND id=?""",
                (values["internal_note"], TENANT_ID, ticket_id))
            audit106(db, actor, "g106.support_ticket.internal_note",
                     "support_tickets", ticket_id)
            return _b8c_ticket_present(
                db, _b8c_ticket_or_404(db, ticket_id), internal=True)
        return write(operation)

    @router.post("/support-tickets/{ticket_id}/replies", status_code=201,
                 dependencies=[Depends(g106_write)])
    def b8c_reply_ticket(ticket_id: int, payload: dict,
                         actor=Depends(require_actor)):
        values = body_of(payload, ("body", "attachment_file_id"),
                         required=("body",))

        def operation(db):
            row = _b8c_ticket_or_404(db, ticket_id, lock=True)
            if row["status"] == "CLOSED":
                conflict("E-TICKET-STATE: CLOSED の工单には返信できません")
            attachment = values.get("attachment_file_id")
            if attachment is not None:
                if not _is_int(attachment) or db.execute(
                        """SELECT id FROM stored_files
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, attachment)).fetchone() is None:
                    invalid("E-TICKET-REF: 添付ファイルが実在しません")
            db.execute(
                """INSERT INTO support_ticket_replies
                   (tenant_id, ticket_id, speaker_user_id, speaker_role,
                    body, attachment_file_id, created_at)
                   VALUES (?,?,?,?,?,?,UTC_TIMESTAMP())""",
                (TENANT_ID, ticket_id, actor.user_id, role_of(actor),
                 values["body"], attachment))
            reply_id = db.execute(
                "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]
            audit106(db, actor, "g106.support_ticket.reply",
                     "support_ticket_replies", reply_id,
                     ref=str(ticket_id))
            reply = db.execute(
                """SELECT * FROM support_ticket_replies
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, reply_id)).fetchone()
            return present(reply)
        return write(operation)

    @router.get("/support-tickets/{ticket_id}/replies/{reply_id}/attachment",
                dependencies=[Depends(g106_read)])
    def b8c_reply_attachment(ticket_id: int, reply_id: int,
                             actor=Depends(require_actor)):
        def operation(db):
            _b8c_ticket_or_404(db, ticket_id)
            reply = db.execute(
                """SELECT * FROM support_ticket_replies
                   WHERE tenant_id=? AND id=? AND ticket_id=?""",
                (TENANT_ID, reply_id, ticket_id)).fetchone()
            if reply is None:
                raise HTTPException(404, "対象データが見つかりません")
            if reply["attachment_file_id"] is None:
                conflict("E-TICKET-STATE: この返信に添付はありません")
            stored = db.execute(
                """SELECT * FROM stored_files
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, reply["attachment_file_id"])).fetchone()
            if stored is None:
                conflict("E-TICKET-REF: 添付ファイルが見つかりません")
            storage_dir = _b8c_os.environ.get(
                "ATTACHMENT_STORAGE_DIR") or "/app/attachments"
            target = _b8c_os.path.join(storage_dir,
                                       stored["storage_key"])
            if not _b8c_os.path.exists(target):
                conflict("E-TICKET-STATE: 添付ファイル本体がありません")
            with open(target, "rb") as handle:
                content = handle.read()
            return {"file_id": stored["id"],
                    "original_name": stored["original_name"],
                    "mime_type": stored["mime_type"],
                    "size_bytes": stored["size_bytes"],
                    "sha256": stored["sha256"],
                    "content_base64":
                        _b8c_b64.b64encode(content).decode()}
        return write(operation)

    # -- incident notices ---------------------------------------------
    def _b8c_notice_present(row):
        return present(row)

    def _b8c_check_notice_scope(visible_scope, visible_tenants):
        if visible_scope == "ALL_TENANTS":
            return
        if visible_scope == "TENANT_LIST":
            if (isinstance(visible_tenants, list) and visible_tenants
                    and all(t == TENANT_ID for t in visible_tenants)):
                return
            invalid("E-NOTICE-SCOPE: 対象範囲が当部署を含みません")
        invalid("E-NOTICE-INPUT: visible_scope が不正です")

    @router.post("/incident-notices/local", status_code=201,
                 dependencies=[Depends(g106_write)])
    def b8c_create_local_notice(payload: dict,
                                actor=Depends(require_actor)):
        values = body_of(payload, (
            "notice_key", "title", "body", "severity", "status",
            "effective_from", "effective_to", "visible_scope",
            "visible_tenants"),
            required=("notice_key", "title", "body", "severity"))
        _check_str(values["notice_key"], "notice_key", 64)
        _check_str(values["title"], "title", 200)
        if values["severity"] not in _B8C_SEVERITIES:
            invalid("E-NOTICE-INPUT: severity が不正です")
        status = values.get("status") or "OPEN"
        if status != "OPEN":
            invalid("E-NOTICE-INPUT: LOCAL 告知の新規発信は OPEN のみです")
        scope = values.get("visible_scope") or "ALL_TENANTS"
        _b8c_check_notice_scope(scope, values.get("visible_tenants"))

        def operation(db):
            db.execute(
                """INSERT INTO incident_notices
                   (tenant_id, notice_key, title, body, severity, status,
                    effective_from, effective_to, visible_scope,
                    visible_tenants, source, signature, supersedes_id,
                    created_by, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?, 'LOCAL', NULL, NULL, ?,
                           UTC_TIMESTAMP())""",
                (TENANT_ID, values["notice_key"], values["title"],
                 values["body"], values["severity"], status,
                 values.get("effective_from"),
                 values.get("effective_to"), scope,
                 _canonical(values["visible_tenants"])
                 if values.get("visible_tenants") is not None else None,
                 actor.user_id))
            notice_id = db.execute(
                "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]
            audit106(db, actor, "g106.incident_notice.local_create",
                     "incident_notices", notice_id,
                     ref=values["notice_key"])
            row = db.execute(
                """SELECT * FROM incident_notices
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, notice_id)).fetchone()
            return _b8c_notice_present(row)
        return write(operation)

    @router.post("/incident-notices/vendor-import",
                 dependencies=[Depends(executive)])
    def b8c_import_vendor_notice(payload: dict,
                                 actor=Depends(require_actor)):
        values = body_of(payload, _B8C_NOTICE_FIELDS + ("signature",))
        for key in ("notice_key", "title", "body", "severity", "status",
                    "visible_scope", "signature"):
            if values.get(key) is None:
                invalid(f"E-NOTICE-INPUT: {key} が必須です")
        public_raw = _b8c_os.environ.get("VENDOR_NOTICE_PUBLIC_KEY")
        if not public_raw:
            raise HTTPException(
                503, "E-NOTICE-KEY: 検証鍵が配備されていません")
        fields = {name: values.get(name) for name in _B8C_NOTICE_FIELDS}
        canonical = json.dumps(fields, ensure_ascii=False,
                               sort_keys=True, separators=(",", ":"))
        verified = False
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives.asymmetric.ed25519 \
                import Ed25519PublicKey
            public_key = Ed25519PublicKey.from_public_bytes(
                _b8c_b64.b64decode(public_raw))
            public_key.verify(_b8c_b64.b64decode(values["signature"]),
                              canonical.encode("utf-8"))
            verified = True
        except Exception:  # noqa: BLE001 - any failure is a bad signature
            verified = False
        if not verified:
            def reject_audit(db):
                audit106(db, actor, "g106.incident_notice.import_rejected",
                         "incident_notices", None, result="FAILED",
                         ref=str(fields.get("notice_key")),
                         note="E-NOTICE-SIGNATURE")
                return None
            write(reject_audit)
            invalid("E-NOTICE-SIGNATURE: 署名検証に失敗しました")
        if fields["severity"] not in _B8C_SEVERITIES:
            invalid("E-NOTICE-INPUT: severity が不正です")
        if fields["status"] not in _B8C_NOTICE_STATUSES:
            invalid("E-NOTICE-INPUT: status が不正です")
        _b8c_check_notice_scope(fields["visible_scope"],
                                fields["visible_tenants"])

        def operation(db):
            existing = db.execute(
                """SELECT * FROM incident_notices WHERE tenant_id=?
                   AND notice_key=? AND signature=?""",
                (TENANT_ID, fields["notice_key"],
                 values["signature"])).fetchone()
            if existing is not None:
                return 200, _b8c_notice_present(existing)
            latest = db.execute(
                """SELECT * FROM incident_notices WHERE tenant_id=?
                   AND notice_key=? AND source='VENDOR'
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, fields["notice_key"])).fetchone()
            supersedes_id = None
            if fields["status"] == "OPEN":
                if latest is not None:
                    conflict("E-NOTICE-CHAIN: この notice_key の告知は"
                             "既に取り込まれています")
            else:
                if latest is None:
                    invalid("E-NOTICE-CHAIN: 状態変更の前提となる"
                            "告知がありません")
                supersedes_id = latest["id"]
            db.execute(
                """INSERT INTO incident_notices
                   (tenant_id, notice_key, title, body, severity, status,
                    effective_from, effective_to, visible_scope,
                    visible_tenants, source, signature, supersedes_id,
                    created_by, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?, 'VENDOR', ?, ?, ?,
                           UTC_TIMESTAMP())""",
                (TENANT_ID, fields["notice_key"], fields["title"],
                 fields["body"], fields["severity"], fields["status"],
                 fields["effective_from"], fields["effective_to"],
                 fields["visible_scope"],
                 _canonical(fields["visible_tenants"])
                 if fields["visible_tenants"] is not None else None,
                 values["signature"], supersedes_id, actor.user_id))
            notice_id = db.execute(
                "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]
            audit106(db, actor, "g106.incident_notice.vendor_import",
                     "incident_notices", notice_id,
                     ref=fields["notice_key"])
            row = db.execute(
                """SELECT * FROM incident_notices
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, notice_id)).fetchone()
            return 201, _b8c_notice_present(row)
        outcome = write(operation)
        if isinstance(outcome, tuple):
            status_code, body = outcome
            if status_code == 200:
                return body
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=201, content=body)
        return outcome

    @router.get("/incident-notices/display",
                dependencies=[Depends(g106_read)])
    def b8c_display_notices(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT n.* FROM incident_notices n
                   WHERE n.tenant_id=?
                     AND n.id = (SELECT MAX(n2.id) FROM incident_notices n2
                                 WHERE n2.tenant_id=n.tenant_id
                                   AND n2.notice_key=n.notice_key)
                     AND (n.effective_from IS NULL
                          OR n.effective_from <= UTC_TIMESTAMP())
                     AND (n.effective_to IS NULL
                          OR n.effective_to >= UTC_TIMESTAMP())
                   ORDER BY n.id""", (TENANT_ID,)).fetchall()
            return [_b8c_notice_present(r) for r in rows]
        return write(operation)



    # =================================================================
    # B8 module A additions (spec section 14 owner portal, build brief
    # section 4 road A): the section 14.1 enablement decision with
    # mandatory evidence references and evidence version binding, the
    # section 14.2 continuing-qualification gate consumed at the head
    # of every portal request (B8-C-9 single consumption gate: the
    # three premise digests are recomputed in one read and compared
    # with the decision row; a mismatch suspends the landlord scope in
    # a committed side transaction before the request is refused), the
    # section 14.3 invitation lifecycle (the single active credential
    # per landlord is structurally guaranteed by the v34 partial
    # unique uq_portal_invitation_active), and the section 14.4
    # delivery semantics (a portal download registers a delivery
    # attempt in domain_g104's document_deliveries; whether the
    # attempt completes is read from the 04-side evaluation, never
    # recomputed here; paper-delivery recording stops in bulk at
    # MAILED and reaches DELIVERED only individually with evidence).
    # Self-assigned codes: E-PORTAL-EVIDENCE, E-PORTAL-STATE,
    # E-PORTAL-SUSPENDED, E-PORTAL-QUALIFICATION, E-PORTAL-INVITATION,
    # E-PORTAL-INVITATION-EXPIRED, E-PORTAL-SUCCESSION, E-PORTAL-PARTY,
    # E-PORTAL-BINDING, E-PORTAL-DELIVERY-TARGET, E-PORTAL-PAPER-BULK,
    # E-PORTAL-PAPER-EVIDENCE (registered in ERROR_CATALOG above).
    # =================================================================
    import secrets as _b8_secrets

    # Auth configuration key set for the section 14.1 evidence binding
    # (B8-C-9 inventory, surveyed from main.py SYSTEM_CONFIG_DEFAULTS
    # and the auth.* writers at build time): every auth.* policy key.
    # The MFA policy key auth.mfa_required_roles is part of the set.
    B8_AUTH_CONFIG_KEYS = (
        "auth.mfa_required_roles",
        "auth.password_min_length",
        "auth.password_require_uppercase",
        "auth.password_require_lowercase",
        "auth.password_require_number",
        "auth.password_require_symbol",
        "auth.password_history_count",
        "auth.login_max_failed_attempts",
        "auth.login_lock_duration_minutes",
        "auth.login_rate_limit_count",
        "auth.login_rate_limit_window_minutes",
        "auth.session_idle_timeout_minutes",
        "auth.session_absolute_timeout_hours",
        "auth.password_reset_link_ttl_minutes",
        "auth.policy_epoch",
        "auth.mfa_key_check",
    )

    def b8_auth_config_hash(db):
        placeholders = ", ".join("?" for _ in B8_AUTH_CONFIG_KEYS)
        rows = db.execute(
            f"""SELECT config_key, value_json FROM system_configs
                WHERE config_key IN ({placeholders})""",
            tuple(B8_AUTH_CONFIG_KEYS)).fetchall()
        found = {row["config_key"]: _loads(row["value_json"])
                 for row in rows}
        material = {key: found.get(key) for key in B8_AUTH_CONFIG_KEYS}
        return _sha256(_canonical(material))

    def b8_visibility_digest(db):
        # Digest target (B8-C-9 (ii)): every file_links row's
        # (entity_type, entity_id, link_role, visibility_class) tuple.
        rows = db.execute(
            """SELECT entity_type, entity_id, link_role,
                      visibility_class FROM file_links
               WHERE tenant_id=? ORDER BY entity_type, entity_id,
                      link_role, visibility_class, file_id""",
            (TENANT_ID,)).fetchall()
        material = [[row["entity_type"], int(row["entity_id"]),
                     row["link_role"], row["visibility_class"]]
                    for row in rows]
        return _sha256(_canonical(material))

    def b8_destination_digest(db):
        # Digest target (surveyed at build time): the APPROVED
        # destination set = remittance_destinations rows in status
        # 'ACTIVE' (the status a destination reaches only through the
        # g102 confirm flow: register by hq_finance, confirm by
        # executive, confirmer != registrar). Identity + bank fields +
        # effective date + confirmer are digested.
        rows = db.execute(
            """SELECT id, payee_party_id, destination_version,
                      bank_code, branch_code, bank_account_type,
                      bank_account_number, bank_account_holder,
                      effective_from, confirmed_by
               FROM remittance_destinations
               WHERE tenant_id=? AND status='ACTIVE' ORDER BY id""",
            (TENANT_ID,)).fetchall()
        material = [[int(row["id"]), int(row["payee_party_id"]),
                     int(row["destination_version"]), row["bank_code"],
                     row["branch_code"], row["bank_account_type"],
                     row["bank_account_number"],
                     row["bank_account_holder"],
                     str(row["effective_from"]), row["confirmed_by"]]
                    for row in rows]
        return _sha256(_canonical(material))

    def b8_premises(db):
        from backend.deployment_context import deployment_id as _dep_id
        return {
            "auth_config_hash": b8_auth_config_hash(db),
            "visibility_digest": b8_visibility_digest(db),
            "destination_digest": b8_destination_digest(db),
            "deployment_id": _dep_id(),
            "app_version": os.environ.get("APP_VERSION", "3.5.0"),
        }

    def b8_portal_insert(db, values):
        now = datetime.utcnow()
        values = dict(values)
        values.setdefault("created_at", now)
        values.setdefault("updated_at", now)
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"""INSERT INTO portal_enablement (tenant_id, {columns})
                VALUES (?, {placeholders})""",
            (TENANT_ID, *values.values()))
        return db.execute(
            "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]

    def b8_portal_update(db, row, values):
        assignments = ", ".join(f"{key}=?" for key in values)
        db.execute(
            f"""UPDATE portal_enablement SET {assignments},
                updated_at=?, version=version+1
                WHERE tenant_id=? AND id=?""",
            (*values.values(), datetime.utcnow(), TENANT_ID, row["id"]))

    def b8_enablement_row(db, *, lock=False):
        return db.execute(
            """SELECT * FROM portal_enablement WHERE tenant_id=?
               AND row_kind='ENABLEMENT' ORDER BY id LIMIT 1"""
            + (" FOR UPDATE" if lock else ""),
            (TENANT_ID,)).fetchone()

    def b8_validate_checklist(db, checklist):
        if not isinstance(checklist, list) or not checklist:
            invalid("E-PORTAL-EVIDENCE: checklist with evidence "
                    "references is mandatory for an enablement decision")
        premises = b8_premises(db)
        bound_items = []
        for item in checklist:
            if not isinstance(item, dict):
                invalid("E-PORTAL-EVIDENCE: checklist items must be "
                        "objects")
            file_id = item.get("evidence_file_id")
            verified_by = item.get("verified_by")
            verified_at = item.get("verified_at")
            if not item.get("key") or not _is_int(file_id) \
                    or not _is_int(verified_by) or not verified_at:
                invalid("E-PORTAL-EVIDENCE: every checklist item "
                        "requires an evidence file reference, a "
                        "verifier and a verification time")
            evidence = db.execute(
                """SELECT id FROM stored_files WHERE tenant_id=?
                   AND id=?""", (TENANT_ID, file_id)).fetchone()
            if evidence is None:
                invalid("E-PORTAL-EVIDENCE: evidence file "
                        f"{file_id} does not exist")
            bound_items.append({
                "key": item["key"], "evidence_file_id": file_id,
                "verified_by": verified_by,
                "verified_at": verified_at,
                "bound_auth_config_hash": premises["auth_config_hash"],
                "bound_deployment_id": premises["deployment_id"],
                "bound_app_version": premises["app_version"],
            })
        return bound_items, premises

    @router.get("/portal/enablement",
                dependencies=[Depends(g106_read)])
    def b8_get_enablement(actor=Depends(require_actor)):
        with connect() as db:
            row = b8_enablement_row(db)
            if row is None:
                raise HTTPException(404, "開放判定はまだ行われていません")
            out = present(row)
            current = b8_premises(db)
            stored = _loads(row["premise_digests"]) or {}
            out["current_premises"] = current
            out["premises_match"] = all(
                stored.get(key) == current[key] for key in
                ("auth_config_hash", "visibility_digest",
                 "destination_digest", "deployment_id", "app_version"))
            return out

    @router.post("/portal/enablement/decide",
                 dependencies=[Depends(executive)])
    def b8_decide_enablement(payload: dict,
                             actor=Depends(require_actor)):
        values = body_of(payload, ("decision", "checklist"),
                         required=("decision",))
        if values["decision"] not in ("ENABLED", "DISABLED"):
            invalid("E-PORTAL-STATE: decision must be ENABLED or "
                    "DISABLED")

        def operation(db):
            row = b8_enablement_row(db, lock=True)
            if row is not None and row["decision"] == "SUSPENDED" \
                    and values["decision"] == "ENABLED":
                conflict("E-PORTAL-SUSPENDED: a suspended enablement "
                         "is restored only through the section 14.1 "
                         "re-evaluation path")
            if values["decision"] == "ENABLED":
                bound_items, premises = b8_validate_checklist(
                    db, values.get("checklist"))
                fields = {
                    "decision": "ENABLED", "decided_by": actor.user_id,
                    "decided_at": datetime.utcnow(),
                    "checklist": _canonical(bound_items),
                    "evidence_file_id": bound_items[0]["evidence_file_id"],
                    "premise_digests": _canonical(premises),
                }
            else:
                fields = {"decision": "DISABLED",
                          "decided_by": actor.user_id,
                          "decided_at": datetime.utcnow()}
            if row is None:
                row_id = b8_portal_insert(db, dict(
                    {"row_kind": "ENABLEMENT",
                     "enablement_key": TENANT_ID}, **fields))
            else:
                b8_portal_update(db, row, fields)
                row_id = row["id"]
            audit106(db, actor, "g106.portal.enablement.decided",
                     "portal_enablement", row_id,
                     ref=values["decision"])
            return present(db.execute(
                """SELECT * FROM portal_enablement
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, row_id)).fetchone())
        return write(operation)

    @router.post("/portal/enablement/disable",
                 dependencies=[Depends(executive)])
    def b8_disable_enablement(payload: dict = None,
                              actor=Depends(require_actor)):
        def operation(db):
            row = b8_enablement_row(db, lock=True)
            if row is None:
                invalid("E-PORTAL-STATE: no enablement decision exists")
            b8_portal_update(db, row, {
                "decision": "DISABLED", "decided_by": actor.user_id,
                "decided_at": datetime.utcnow()})
            audit106(db, actor, "g106.portal.enablement.manual_disabled",
                     "portal_enablement", row["id"], ref="DISABLED")
            return present(db.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND id=?""", (TENANT_ID, row["id"])).fetchone())
        return write(operation)

    @router.post("/portal/enablement/reevaluate",
                 dependencies=[Depends(executive)])
    def b8_reevaluate_enablement(payload: dict,
                                 actor=Depends(require_actor)):
        values = body_of(payload, ("checklist",),
                         required=("checklist",))

        def operation(db):
            row = b8_enablement_row(db, lock=True)
            if row is None:
                invalid("E-PORTAL-STATE: no enablement decision exists")
            bound_items, premises = b8_validate_checklist(
                db, values["checklist"])
            b8_portal_update(db, row, {
                "decision": "ENABLED", "decided_by": actor.user_id,
                "decided_at": datetime.utcnow(),
                "checklist": _canonical(bound_items),
                "evidence_file_id": bound_items[0]["evidence_file_id"],
                "premise_digests": _canonical(premises)})
            suspended = db.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND row_kind='BINDING' AND decision='SUSPENDED'""",
                (TENANT_ID,)).fetchall()
            for binding in suspended:
                snapshot = dict(premises)
                snapshot["party_id"] = binding["party_id"]
                b8_portal_update(db, binding, {
                    "decision": None, "suspension_reason": None,
                    "premise_digests": _canonical(snapshot)})
            audit106(db, actor, "g106.portal.enablement.reevaluated",
                     "portal_enablement", row["id"],
                     ref=f"suspended_scopes_cleared={len(suspended)}")
            return present(db.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND id=?""", (TENANT_ID, row["id"])).fetchone())
        return write(operation)

    # -- section 14.3 invitation lifecycle ----------------------------
    def b8_succession_held(db, party_id):
        row = db.execute(
            """SELECT COUNT(*) AS n FROM succession_mappings
               WHERE tenant_id=? AND predecessor_party_id=?
                 AND status<>'CONFIRMED'""",
            (TENANT_ID, party_id)).fetchone()
        return int(row["n"]) > 0

    def b8_eligible_contracts(db, party_id):
        rows = db.execute(
            """SELECT * FROM management_contracts WHERE tenant_id=?
               AND owner_party_id=? AND status='ACTIVE' ORDER BY id""",
            (TENANT_ID, party_id)).fetchall()
        eligible = []
        for contract in rows:
            gone = db.execute(
                """SELECT COUNT(*) AS n FROM succession_mappings
                   WHERE tenant_id=? AND contract_id=?
                     AND predecessor_party_id=? AND status='CONFIRMED'
                     AND (effective_from IS NULL
                          OR effective_from<=CURRENT_DATE)""",
                (TENANT_ID, contract["id"], party_id)).fetchone()
            if int(gone["n"]) == 0:
                eligible.append(contract)
        return eligible

    def b8_party_eligible(db, party_id, contract_id=None):
        party = db.execute(
            """SELECT * FROM parties WHERE tenant_id=? AND id=?""",
            (TENANT_ID, party_id)).fetchone()
        if party is None:
            invalid("E-PORTAL-PARTY: landlord party not found")
        if party["status"] != "ACTIVE":
            invalid("E-PORTAL-PARTY: landlord identity is not "
                    "currently valid")
        if b8_succession_held(db, party_id):
            invalid("E-PORTAL-SUCCESSION: issuance is held while a "
                    "succession for this landlord is unconfirmed")
        contracts = b8_eligible_contracts(db, party_id)
        if contract_id is not None:
            if int(contract_id) not in [int(c["id"]) for c in contracts]:
                invalid("E-PORTAL-PARTY: the contract is outside the "
                        "landlord's currently valid contract range")
        elif not contracts:
            invalid("E-PORTAL-PARTY: the landlord has no currently "
                    "valid contract range")
        return party, contracts

    @router.post("/portal/invitations", status_code=201,
                 dependencies=[Depends(g106_write)])
    def b8_issue_invitation(payload: dict,
                            actor=Depends(require_actor)):
        values = body_of(payload, ("party_id", "contract_id",
                                   "expires_hours"),
                         required=("party_id",))
        if not _is_int(values["party_id"]):
            invalid("E-PORTAL-PARTY: party_id must be an integer")
        expires_hours = values.get("expires_hours", 72)
        if not _is_int(expires_hours) or not 1 <= expires_hours <= 720:
            invalid("E-PORTAL-INVITATION: expires_hours out of range")

        def operation(db):
            _party, contracts = b8_party_eligible(
                db, values["party_id"], values.get("contract_id"))
            contract_id = values.get("contract_id") \
                or int(contracts[0]["id"])
            previous = db.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND row_kind='INVITATION' AND party_id=?
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, values["party_id"])).fetchone()
            if previous is not None \
                    and previous["invitation_status"] == "ISSUED" \
                    and previous["active_key"] is not None:
                # Reissue: the old credential is revoked first, in
                # the same transaction, so two live credentials never
                # coexist (the partial unique also forbids it).
                b8_portal_update(db, previous, {
                    "invitation_status": "REVOKED", "active_key": None})
            credential = "SB-PORTAL-" + _b8_secrets.token_urlsafe(24)
            now = datetime.utcnow()
            row_id = b8_portal_insert(db, {
                "row_kind": "INVITATION", "party_id": values["party_id"],
                "contract_id": int(contract_id),
                "credential_hash": _sha256(credential),
                "invitation_status": "ISSUED",
                "issued_by": actor.user_id, "issued_at": now,
                "expires_at": now + timedelta(hours=expires_hours),
                "previous_invitation_id": (int(previous["id"])
                                           if previous is not None
                                           else None),
                "active_key": f"ACTIVE:{values['party_id']}",
            })
            audit106(db, actor, "g106.portal.invitation.issued",
                     "portal_enablement", row_id,
                     ref=f"party:{values['party_id']}")
            return {
                "id": row_id, "party_id": values["party_id"],
                "contract_id": int(contract_id),
                "invitation_status": "ISSUED",
                "credential": credential,
                "expires_at": (now + timedelta(hours=expires_hours)
                               ).isoformat(),
                "previous_invitation_id": (int(previous["id"])
                                           if previous is not None
                                           else None),
            }
        return write(operation)

    @router.post("/portal/invitations/{invitation_id}/revoke",
                 dependencies=[Depends(g106_write)])
    def b8_revoke_invitation(invitation_id: int, payload: dict = None,
                             actor=Depends(require_actor)):
        def operation(db):
            row = db.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND id=? AND row_kind='INVITATION' FOR UPDATE""",
                (TENANT_ID, invitation_id)).fetchone()
            if row is None:
                raise HTTPException(404, "招待が見つかりません")
            if row["invitation_status"] != "ISSUED":
                conflict("E-PORTAL-INVITATION: only an ISSUED "
                         "invitation can be revoked")
            b8_portal_update(db, row, {
                "invitation_status": "REVOKED", "active_key": None})
            audit106(db, actor, "g106.portal.invitation.revoked",
                     "portal_enablement", invitation_id)
            return present(db.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND id=?""", (TENANT_ID, invitation_id)).fetchone())
        return write(operation)

    def b8_expire_invitation(invitation_id):
        # The EXPIRED transition must survive the refusal of the bind
        # request itself, so it commits on its own connection (the
        # reject_audit pattern), never inside the refused transaction.
        with connect() as db2:
            row = db2.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND id=? AND row_kind='INVITATION'""",
                (TENANT_ID, invitation_id)).fetchone()
            if row is not None \
                    and row["invitation_status"] == "ISSUED":
                b8_portal_update(db2, row, {
                    "invitation_status": "EXPIRED", "active_key": None})

    @router.post("/portal/invitations/bind", status_code=201)
    def b8_bind_invitation(payload: dict,
                           actor=Depends(require_actor)):
        values = body_of(payload, ("credential",),
                         required=("credential",))
        if not isinstance(values["credential"], str) \
                or not values["credential"]:
            invalid("E-PORTAL-INVITATION: credential is required")
        credential_hash = _sha256(values["credential"])
        with connect() as db:
            probe = db.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND row_kind='INVITATION' AND credential_hash=?""",
                (TENANT_ID, credential_hash)).fetchone()
        if probe is not None and probe["expires_at"] is not None \
                and probe["expires_at"] < datetime.utcnow() \
                and probe["invitation_status"] == "ISSUED":
            b8_expire_invitation(int(probe["id"]))

        def operation(db):
            row = db.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND row_kind='INVITATION' AND credential_hash=?
                   FOR UPDATE""",
                (TENANT_ID, credential_hash)).fetchone()
            if row is None:
                invalid("E-PORTAL-INVITATION: unknown credential")
            if row["invitation_status"] == "EXPIRED" or (
                    row["expires_at"] is not None
                    and row["expires_at"] < datetime.utcnow()):
                invalid("E-PORTAL-INVITATION-EXPIRED: the credential "
                        "has expired")
            if row["invitation_status"] != "ISSUED":
                invalid("E-PORTAL-INVITATION: the credential is no "
                        "longer usable (consumed or revoked)")
            party_id = int(row["party_id"])
            b8_party_eligible(db, party_id, row["contract_id"])
            existing = db.execute(
                """SELECT id FROM portal_enablement WHERE tenant_id=?
                   AND row_kind='BINDING' AND party_id=?
                   AND binding_status='ACTIVE'""",
                (TENANT_ID, party_id)).fetchone()
            if existing is not None:
                conflict("E-PORTAL-BINDING: an ACTIVE binding already "
                         "exists for this landlord")
            account = db.execute(
                """SELECT * FROM owner_accounts WHERE tenant_id=?
                   AND user_id=?""",
                (TENANT_ID, actor.user_id)).fetchone()
            if account is not None \
                    and int(account["party_id"]) != party_id:
                invalid("E-PORTAL-BINDING: this user is already bound "
                        "to another landlord party")
            if account is None:
                insert(db, actor, "owner_accounts", {
                    "user_id": actor.user_id, "party_id": party_id})
            snapshot = dict(b8_premises(db))
            snapshot["party_id"] = party_id
            binding_id = b8_portal_insert(db, {
                "row_kind": "BINDING", "party_id": party_id,
                "contract_id": row["contract_id"],
                "bound_user_id": actor.user_id,
                "invitation_id": int(row["id"]),
                "binding_status": "ACTIVE",
                "bound_at": datetime.utcnow(),
                "premise_digests": _canonical(snapshot),
            })
            b8_portal_update(db, row, {
                "invitation_status": "BOUND", "active_key": None})
            audit106(db, actor, "g106.portal.invitation.bound",
                     "portal_enablement", binding_id,
                     ref=f"invitation:{row['id']}")
            return present(db.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND id=?""", (TENANT_ID, binding_id)).fetchone())
        return write(operation)

    # -- section 14.2 continuing qualification (single gate) ----------
    def b8_persist_scope_change(binding_id, fields, actor, action, note):
        # Suspension / revocation must be committed even though the
        # portal request that detected the collapse is refused; the
        # change therefore commits on its own connection (the
        # reject_audit pattern) before the refusal is raised.
        with connect() as db2:
            row = db2.execute(
                """SELECT * FROM portal_enablement WHERE tenant_id=?
                   AND id=?""", (TENANT_ID, binding_id)).fetchone()
            if row is not None:
                b8_portal_update(db2, row, fields)
                audit106(db2, actor, action, "portal_enablement",
                         binding_id, note=note)

    def b8_portal_gate(db, actor, party_id):
        """The section 14.2 qualification evaluation, consumed at the
        head of every portal request. Returns the ACTIVE binding row
        for (party, actor) or raises 403; premise collapse suspends
        the landlord scope (committed side transaction) and a stale
        landlord identity revokes the binding, in both cases before
        the refusal."""
        enablement = b8_enablement_row(db)
        if enablement is None or enablement["decision"] != "ENABLED":
            raise HTTPException(
                403, "E-PORTAL-QUALIFICATION: the portal is not "
                     "currently enabled for this tenant")
        binding = db.execute(
            """SELECT * FROM portal_enablement WHERE tenant_id=?
               AND row_kind='BINDING' AND party_id=?
               AND bound_user_id=? AND binding_status='ACTIVE'
               ORDER BY id DESC LIMIT 1""",
            (TENANT_ID, party_id, actor.user_id)).fetchone()
        if binding is None:
            raise HTTPException(
                403, "E-PORTAL-BINDING: no ACTIVE portal binding for "
                     "this landlord and user")
        if binding["decision"] == "SUSPENDED":
            raise HTTPException(
                403, "E-PORTAL-SUSPENDED: this landlord scope is "
                     "suspended pending re-evaluation")
        party = db.execute(
            """SELECT * FROM parties WHERE tenant_id=? AND id=?""",
            (TENANT_ID, party_id)).fetchone()
        if party is None or party["status"] != "ACTIVE" \
                or not b8_eligible_contracts(db, party_id):
            b8_persist_scope_change(
                int(binding["id"]), {"binding_status": "REVOKED"},
                actor, "g106.portal.binding.revoked_stale_identity",
                "landlord identity no longer current at evaluation")
            raise HTTPException(
                403, "E-PORTAL-BINDING: the bound landlord identity "
                     "is no longer current; the binding was revoked")
        stored = _loads(enablement["premise_digests"]) or {}
        current = b8_premises(db)
        mismatched = [key for key in ("auth_config_hash",
                                      "visibility_digest",
                                      "destination_digest")
                      if stored.get(key) != current[key]]
        if mismatched:
            reason = "premise mismatch: " + ",".join(mismatched)
            b8_persist_scope_change(
                int(binding["id"]),
                {"decision": "SUSPENDED", "suspension_reason": reason},
                actor, "g106.portal.scope.suspended", reason)
            raise HTTPException(
                403, "E-PORTAL-SUSPENDED: " + reason +
                     "; the landlord scope was suspended")
        return binding

    def b8_file_party(db, link):
        entity_type, entity_id = link["entity_type"], int(link["entity_id"])
        if entity_type == "MANAGEMENT_CONTRACT":
            row = db.execute(
                """SELECT owner_party_id FROM management_contracts
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, entity_id)).fetchone()
            return int(row["owner_party_id"]) if row else None
        if entity_type == "UNIT":
            row = db.execute(
                """SELECT owner_party_id FROM units WHERE tenant_id=?
                   AND id=?""", (TENANT_ID, entity_id)).fetchone()
            return int(row["owner_party_id"]) if row else None
        if entity_type == "LEASE":
            row = db.execute(
                """SELECT u.owner_party_id AS p FROM leases l
                   JOIN units u ON u.tenant_id=l.tenant_id
                     AND u.id=l.unit_id
                   WHERE l.tenant_id=? AND l.id=?""",
                (TENANT_ID, entity_id)).fetchone()
            return int(row["p"]) if row else None
        # BUILDING and every other entity type: a building's units
        # may span several landlords, so no single landlord scope can
        # be derived; such links are not portal-deliverable.
        return None

    @router.get("/portal/parties/{party_id}")
    def b8_portal_view(party_id: int, actor=Depends(require_actor)):
        with connect() as db:
            b8_portal_gate(db, actor, party_id)
            party = get(db, "parties", party_id)
            contracts = db.execute(
                """SELECT id, contract_code, status, start_date,
                          end_date FROM management_contracts
                   WHERE tenant_id=? AND owner_party_id=?
                   ORDER BY id""", (TENANT_ID, party_id)).fetchall()
            files = db.execute(
                """SELECT l.id AS link_id, l.file_id,
                          l.entity_type, l.entity_id, l.link_role,
                          f.original_name, f.sha256
                   FROM file_links l JOIN stored_files f
                     ON f.tenant_id=l.tenant_id AND f.id=l.file_id
                   WHERE l.tenant_id=?
                     AND l.visibility_class='OWNER_VISIBLE'
                     AND l.entity_type='MANAGEMENT_CONTRACT'
                     AND l.entity_id IN (SELECT id FROM
                         management_contracts WHERE tenant_id=?
                         AND owner_party_id=?) ORDER BY l.id""",
                (TENANT_ID, TENANT_ID, party_id)).fetchall()
            return {
                "party_id": party_id,
                "party": present(party),
                "contracts": [present(c) for c in contracts],
                "visible_files": [present(f) for f in files],
            }

    @router.get("/portal/files/{link_id}/download")
    def b8_portal_download(link_id: int, actor=Depends(require_actor)):
        with connect() as db:
            link = db.execute(
                """SELECT * FROM file_links WHERE tenant_id=? AND id=?""",
                (TENANT_ID, link_id)).fetchone()
            if link is None:
                raise HTTPException(404, "ファイルリンクが見つかりません")
            party_id = b8_file_party(db, link)
            if party_id is None:
                raise HTTPException(
                    403, "E-PORTAL-BINDING: the file does not belong "
                         "to a landlord scope")
            b8_portal_gate(db, actor, party_id)
            if link["visibility_class"] != "OWNER_VISIBLE":
                raise HTTPException(
                    403, "E-PORTAL-QUALIFICATION: the file is not "
                         "OWNER_VISIBLE")

        def operation(db):
            link = db.execute(
                """SELECT * FROM file_links WHERE tenant_id=? AND id=?
                   FOR UPDATE""", (TENANT_ID, link_id)).fetchone()
            stored = get(db, "stored_files", int(link["file_id"]))
            instance = db.execute(
                """SELECT * FROM document_instances WHERE tenant_id=?
                   AND file_id=? AND recipient_party_id=?
                   ORDER BY id DESC LIMIT 1""",
                (TENANT_ID, int(link["file_id"]), party_id)).fetchone()
            if instance is None:
                invalid("E-PORTAL-DELIVERY-TARGET: the file is not "
                        "bound to a deliverable document instance for "
                        "this landlord, so no delivery attempt can be "
                        "registered")
            if not instance["package_hash"]:
                # FIX-P / FIXO-F1 (P-6 form a): explicit fail-closed
                # guard -- a NULL package_hash must be refused here,
                # never fall through to the document_deliveries
                # package_hash NOT NULL constraint as a DB error.
                invalid("E-PORTAL-PACKAGE: the document instance has "
                        "no issued package (package_hash is NULL), so "
                        "no delivery attempt can be registered")
            # C-07-2 open form: the stored body is integrity-checked
            # BEFORE any delivery attempt is registered; a missing or
            # digest-mismatched body is a 422 and leaves no attempt.
            data = b8_read_stored_bytes(stored)
            if data is None or len(data) != int(stored["size_bytes"]) \
                    or hashlib.sha256(data).hexdigest() != stored["sha256"]:
                raise HTTPException(
                    422, "E-PORTAL-FILE-INTEGRITY: the stored file body "
                         "is missing or does not match its registered "
                         "digest, so no delivery attempt was registered")
            attempt = db.execute(
                """SELECT COALESCE(MAX(attempt_no), 0) AS m
                   FROM document_deliveries WHERE tenant_id=?
                   AND instance_id=? FOR UPDATE""",
                (TENANT_ID, instance["id"])).fetchone()["m"]
            now = datetime.utcnow()
            # C-07-2 open form: the g104 provision gate is evaluated
            # for real inside the operation (portal_evaluation lifts
            # only the blanket portal refusal inside the gate). When
            # the g104 callables are not wired, the gate cannot be
            # evaluated and the download stays fail-closed.
            gate_ok, gate_consent_id = False, None
            if g104_check_provision_gate is not None \
                    and g104_issue_execution_receipt is not None:
                gate_ok, gate_consent_id, _gate_reason = \
                    g104_check_provision_gate(
                        db, party_id, instance["document_type"],
                        "PORTAL_VIEW", None, at_time=now,
                        portal_evaluation=True)
            delivery_id = insert(db, actor, "document_deliveries", {
                "instance_id": int(instance["id"]),
                "attempt_no": int(attempt) + 1,
                "method": "PORTAL_VIEW",
                "destination_snapshot": _canonical(
                    {"party_id": party_id, "via": "OWNER_PORTAL"}),
                "package_hash": instance["package_hash"],
                "consent_id": gate_consent_id if gate_ok else None,
                "authorized_at": now,
                "method_type": "PORTAL_VIEW", "record_format": None,
                "qualification_check": "PASSED" if gate_ok else "FAILED",
                "initiated_by": actor.user_id, "initiated_at": now,
                "channel": "SYSTEM_EXECUTED",
                "execution_idempotency_key":
                    f"portal-{uuid.uuid4().hex}",
                "request_hash": _sha256(_canonical({
                    "channel": "SYSTEM_EXECUTED", "method": "PORTAL_VIEW",
                    "instance_id": int(instance["id"]),
                    "party_id": party_id,
                    "attempt_no": int(attempt) + 1})),
                "status": "INITIATED",
            })
            if gate_ok:
                # Internal issuance path only (no public API reaches
                # it): the receipt and the RECORD_COMPLETED event
                # share the same fact instant `now`, so the trusted
                # completion set can form on the 04 side.
                delivery_row = get(db, "document_deliveries", delivery_id)
                receipt_id = g104_issue_execution_receipt(
                    db, actor, delivery_row, "portal-view", "SUCCESS",
                    f"portal-view:{delivery_id}", now)
                insert(db, actor, "delivery_events", {
                    "delivery_id": delivery_id,
                    "event_type": "RECORD_COMPLETED",
                    "occurred_at": now,
                    "recorded_by": actor.user_id,
                    "receipt_id": receipt_id,
                    "note": "executor:portal-view",
                })
            audit106(db, actor, "g106.portal.download",
                     "document_deliveries", delivery_id,
                     ref=f"file:{link['file_id']}")
            if gate_ok:
                return (data, stored["original_name"],
                        stored["mime_type"])
            return {
                "link_id": link_id, "file_id": int(link["file_id"]),
                "original_name": stored["original_name"],
                "sha256": stored["sha256"],
                "size_bytes": int(stored["size_bytes"]),
                "delivery_id": delivery_id,
                "delivery_registered": True,
            }
        from fastapi.responses import Response
        result = write(operation)
        if isinstance(result, tuple):
            data, original_name, mime_type = result
            return Response(
                content=data,
                media_type=mime_type or "application/octet-stream",
                headers={"Content-Disposition":
                         f'attachment; filename="{original_name}"'})
        return result

    # -- section 14.4 paper delivery recording -------------------------
    def b8_paper_record(db, actor, instance, target_status,
                        evidence_file_id):
        attempt = db.execute(
            """SELECT COALESCE(MAX(attempt_no), 0) AS m
               FROM document_deliveries WHERE tenant_id=?
               AND instance_id=? FOR UPDATE""",
            (TENANT_ID, instance["id"])).fetchone()["m"]
        now = datetime.utcnow()
        event_type = ("DISPATCHED" if target_status == "MAILED"
                      else "DELIVERED_BASIS")
        delivery_id = insert(db, actor, "document_deliveries", {
            "instance_id": int(instance["id"]),
            "attempt_no": int(attempt) + 1,
            "method": "PAPER_MAIL",
            "destination_snapshot": _canonical(
                {"party_id": int(instance["recipient_party_id"]),
                 "via": "PAPER"}),
            "package_hash": instance["package_hash"],
            "method_type": "PAPER_MAIL", "record_format": None,
            "initiated_by": actor.user_id, "initiated_at": now,
            "manual_occurred_at": now,
            "channel": "MANUAL_REGISTERED",
            "execution_idempotency_key": f"paper-{uuid.uuid4().hex}",
            "request_hash": _sha256(_canonical({
                "channel": "MANUAL_REGISTERED", "method": "PAPER_MAIL",
                "instance_id": int(instance["id"]),
                "target_status": target_status,
                "attempt_no": int(attempt) + 1})),
            "legality_assessment": "UNVERIFIED",
            "status": "INITIATED",
        })
        insert(db, actor, "delivery_events", {
            "delivery_id": delivery_id, "event_type": event_type,
            "occurred_at": now, "recorded_by": actor.user_id,
            "evidence_file_id": evidence_file_id,
            "note": f"portal paper recording: {target_status}",
        })
        return delivery_id

    @router.post("/portal/paper-deliveries/bulk", status_code=201,
                 dependencies=[Depends(g106_write)])
    def b8_paper_bulk(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("instance_ids", "target_status"),
                         required=("instance_ids", "target_status"))
        if values["target_status"] == "DELIVERED":
            invalid("E-PORTAL-PAPER-BULK: bulk recording stops at "
                    "MAILED; DELIVERED requires an individual record "
                    "with evidence")
        if values["target_status"] != "MAILED":
            invalid("E-PORTAL-PAPER-BULK: bulk target_status must be "
                    "MAILED")
        if not isinstance(values["instance_ids"], list) \
                or not values["instance_ids"] \
                or any(not _is_int(i) for i in values["instance_ids"]):
            invalid("E-PORTAL-PAPER-BULK: instance_ids must be a "
                    "non-empty list of integers")

        def operation(db):
            delivery_ids = []
            for instance_id in values["instance_ids"]:
                instance = get(db, "document_instances", instance_id,
                               lock=True)
                if not instance["package_hash"]:
                    invalid("E-PORTAL-DELIVERY-TARGET: the instance "
                            "has no issued package")
                delivery_ids.append(b8_paper_record(
                    db, actor, instance, "MAILED", None))
            audit106(db, actor, "g106.portal.paper.bulk",
                     "document_deliveries", delivery_ids[0],
                     ref=f"count={len(delivery_ids)}")
            return {"recorded": len(delivery_ids),
                    "delivery_ids": delivery_ids,
                    "target_status": "MAILED"}
        return write(operation)

    @router.post("/portal/paper-deliveries/individual", status_code=201,
                 dependencies=[Depends(g106_write)])
    def b8_paper_individual(payload: dict,
                            actor=Depends(require_actor)):
        values = body_of(payload, ("instance_id", "target_status",
                                   "evidence_file_id"),
                         required=("instance_id", "target_status"))
        if values["target_status"] not in ("MAILED", "DELIVERED"):
            invalid("E-PORTAL-PAPER-EVIDENCE: target_status must be "
                    "MAILED or DELIVERED")
        if values["target_status"] == "DELIVERED" \
                and not _is_int(values.get("evidence_file_id")):
            invalid("E-PORTAL-PAPER-EVIDENCE: DELIVERED requires an "
                    "individual evidence file")

        def operation(db):
            instance = get(db, "document_instances",
                           values["instance_id"], lock=True)
            if not instance["package_hash"]:
                invalid("E-PORTAL-DELIVERY-TARGET: the instance has "
                        "no issued package")
            if values.get("evidence_file_id") is not None:
                get(db, "stored_files", values["evidence_file_id"])
            delivery_id = b8_paper_record(
                db, actor, instance, values["target_status"],
                values.get("evidence_file_id"))
            audit106(db, actor, "g106.portal.paper.individual",
                     "document_deliveries", delivery_id,
                     ref=values["target_status"])
            return {"delivery_id": delivery_id,
                    "target_status": values["target_status"]}
        return write(operation)
    # B8 module B additions (spec section 15: data-return export --
    # classification registry with reverse check, three-layer
    # integrity, export state machine and designated-downloader
    # authorisation). Tables data_classification_registry /
    # export_packages arrive with migration v34 (road A); this block
    # only consumes them. Step-up: register_g106_routes receives the
    # standard step_up_check from main.py (the same injected check as
    # domain_g103, FIX-R WS-R2), and the download path applies it to
    # the requesting session itself -- the same store, 10-minute TTL,
    # single-use consumption and session binding as the domain_g103
    # injected check (spec 15.3 connection point).
    # =================================================================

    finance_dep = require_roles("hq_finance")
    export_exec_dep = require_roles("hq_finance", "executive")

    CLASSIFICATIONS = ("RETURNABLE", "EXCLUDED_SECURITY", "INTERNAL_ONLY")
    # F-03 (FIX-G): the export round-trip parser must accept every
    # legitimate field the database itself can hold in a RETURNABLE
    # column (result_summary JSON measured 151,098 bytes in RUN-002);
    # the csv module default of 131,072 bytes is below that. The limit
    # is raised only for the archive round-trip parse in
    # b8_build_archive and restored immediately afterwards, so the
    # input-side parsers keep the module default.
    EXPORT_CSV_FIELD_LIMIT = 256 * 1024 * 1024
    EXPORT_STATUSES = (
        "REQUESTED", "APPROVED", "GENERATING", "GENERATED", "DELIVERED",
        "EXPIRED", "FAILED", "INVALIDATED", "CANCELLED")
    EXPORT_EDGES = {
        "REQUESTED": {"APPROVED", "CANCELLED"},
        "APPROVED": {"GENERATING", "CANCELLED"},
        "GENERATING": {"GENERATED", "FAILED"},
        "GENERATED": {"DELIVERED", "EXPIRED", "INVALIDATED"},
        "FAILED": {"GENERATING"},
        "DELIVERED": set(),
        "EXPIRED": set(),
        "INVALIDATED": set(),
        "CANCELLED": set(),
    }
    # Business-evidence tables (spec 15.1): business evidence, bank
    # information, contract history and financial facts may not be
    # classified away on a generic basis.
    BUSINESS_EVIDENCE_TABLES = frozenset({
        "buildings", "units", "parties", "ownership_shares",
        "management_contracts", "contract_units", "leases",
        "lease_parties", "fund_accounts", "fund_ledger_entries",
        "bank_transactions", "bank_evidences", "settlements",
        "settlement_lines", "payment_instructions",
        "remittance_instructions", "remittance_attempts", "invoices",
        "charges", "payments", "migration_batches",
        "migration_batch_items", "journal_lines",
        "journal_export_batches", "contracts", "introductions",
        "negotiations", "fee_entitlements", "owner_accounts",
        "document_deliveries", "delivery_attempts",
    })
    GENERIC_BASES = {"security", "internal", "secret", "excluded",
                     "安全", "内部", "秘密", "除外", "security reasons"}
    # Section 21.2 FILE_ID columns (file-reference registry): the
    # returnable tables' direct stored_files references.
    EXPORT_FILE_ID_COLUMNS = {
        "journal_export_batches": ("file_id",),
        "export_packages": ("manifest_file_id", "archive_file_id"),
        "support_ticket_replies": ("attachment_file_id",),
        "onboarding_plans": ("completion_report_file_id",),
        "migration_obligation_notes": ("evidence_file_id",),
        "portal_enablement": ("evidence_file_id",),
        "parallel_runs": ("decision_snapshot_file_id",),
        "operation_cases": ("closure_evidence_file_id",),
        "migration_batch_items": ("evidence_file_id",),
    }
    # file_links RECORD_REF references: entity_type -> owning table.
    # Only entity types whose owning table is RETURNABLE contribute
    # their linked files to the return set (spec 15.2 / 21.2).
    EXPORT_FILE_LINK_ENTITIES = {
        "IMPORT_JOB": "onboarding_import_jobs",
        "MIGRATION_BATCH": "migration_batches",
    }
    # Seed override map (spec 15.1): secret-bearing tables are
    # EXCLUDED_SECURITY as whole tables; internal bookkeeping tables
    # are INTERNAL_ONLY. Everything else defaults to RETURNABLE
    # (basis: business data). Field-level overrides live in
    # EXPORT_SEED_FIELD_OVERRIDES plus the secret-column scan in the
    # seed operation.
    EXPORT_SEED_TABLE_OVERRIDES = {
        "auth_sessions": (
            "EXCLUDED_SECURITY",
            "認証セッション識別子と token_hash を含むため業務返還対象外"),
        "auth_mfa_challenges": (
            "EXCLUDED_SECURITY",
            "MFA チャレンジの秘密情報を含むため業務返還対象外"),
        "auth_login_attempts": (
            "EXCLUDED_SECURITY",
            "認証試行の識別情報を含むため業務返還対象外"),
        "mfa_enrollments": (
            "EXCLUDED_SECURITY",
            "MFA 秘钥の登録情報を含むため業務返還対象外"),
        "user_recovery_codes": (
            "EXCLUDED_SECURITY",
            "回復コードを含むため業務返還対象外"),
        "mfa_recovery_grants": (
            "EXCLUDED_SECURITY",
            "MFA 回復の認可情報を含むため業務返還対象外"),
        "password_reset_tokens": (
            "EXCLUDED_SECURITY",
            "パスワード再設定トークンを含むため業務返還対象外"),
        "password_history": (
            "EXCLUDED_SECURITY",
            "過去のパスワードハッシュを含むため業務返還対象外"),
        "system_configs": (
            "INTERNAL_ONLY",
            "認証設定を含む内部設定値のため業務返還対象外"),
        "data_classification_registry": (
            "INTERNAL_ONLY",
            "分類登记そのもの（内部実装）のため業務返還対象外"),
        "export_packages": (
            "INTERNAL_ONLY",
            "導出包の内部管理記録のため業務返還対象外"),
        "job_executions": (
            "INTERNAL_ONLY",
            "内部実行記録のため業務返還対象外"),
    }
    EXPORT_SEED_FIELD_OVERRIDES = {
        "users": (
            {"field": "password_hash",
             "basis": "パスワードハッシュ（認証秘密）"},
            {"field": "totp_secret_enc",
             "basis": "MFA 秘钥（認証秘密）"},
        ),
    }
    EXPORT_SECRET_COLUMN_RE = re.compile(
        r"(password|secret|token_hash|api_key|private_key)")

    class _ExportIntegrity(Exception):
        def __init__(self, code, http_status, message):
            super().__init__(message)
            self.code = code
            self.http_status = http_status
            self.message = message

    def b8_now():
        return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    def b8_insert(db, table, values):
        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        now = b8_now()
        db.execute(
            f"INSERT INTO {table} (tenant_id, {columns}, created_at, "
            f"updated_at) VALUES (?, {placeholders}, ?, ?)",
            (TENANT_ID, *values.values(), now, now))
        return db.execute(
            "SELECT LAST_INSERT_ID() AS id").fetchone()["id"]

    def b8_touch(db, table, row, values):
        assignments = ", ".join(f"{key}=?" for key in values)
        db.execute(
            f"UPDATE {table} SET {assignments}, updated_at=? "
            "WHERE tenant_id=? AND id=?",
            (*values.values(), b8_now(), TENANT_ID, row["id"]))

    def b8_pkg_update(db, row, values):
        assignments = ", ".join(f"{key}=?" for key in values)
        result = db.execute(
            f"UPDATE export_packages SET {assignments}, updated_at=?, "
            "version=version+1 WHERE tenant_id=? AND id=? AND version=?",
            (*values.values(), b8_now(), TENANT_ID, row["id"],
             row["version"]))
        if result.rowcount != 1:
            conflict("他の操作で更新されました。"
                     "最新のデータを読み込んでください")

    def b8_db_tables(db):
        rows = db.execute(
            """SELECT table_name AS table_name FROM information_schema.tables
               WHERE table_schema=DATABASE() AND table_type='BASE TABLE'
               ORDER BY table_name""").fetchall()
        return [r["table_name"] for r in rows]

    def b8_table_columns(db, table):
        rows = db.execute(
            """SELECT column_name AS column_name FROM information_schema.columns
               WHERE table_schema=DATABASE() AND table_name=?
               ORDER BY ordinal_position""", (table,)).fetchall()
        return [r["column_name"] for r in rows]

    def b8_pk_columns(db, table):
        rows = db.execute(
            """SELECT column_name AS column_name FROM information_schema.key_column_usage
               WHERE table_schema=DATABASE() AND table_name=?
                 AND constraint_name='PRIMARY'
               ORDER BY ordinal_position""", (table,)).fetchall()
        return [r["column_name"] for r in rows]

    def b8_latest_classifications(db):
        """Latest APPROVED registry row per table (highest version)."""
        rows = db.execute(
            """SELECT * FROM data_classification_registry
               WHERE tenant_id=? AND status='APPROVED'
               ORDER BY table_name, version""", (TENANT_ID,)).fetchall()
        latest = {}
        for row in rows:
            latest[row["table_name"]] = row
        return latest

    def b8_unclassified_tables(db):
        latest = b8_latest_classifications(db)
        return [t for t in b8_db_tables(db) if t not in latest]

    def b8_invalidate_packages(db, actor, reason):
        rows = db.execute(
            """SELECT * FROM export_packages WHERE tenant_id=?
               AND status IN ('REQUESTED', 'APPROVED', 'GENERATING',
                              'GENERATED')
               FOR UPDATE""", (TENANT_ID,)).fetchall()
        invalidated = []
        for pkg in rows:
            b8_pkg_update(db, pkg, {
                "status": "INVALIDATED", "pinned_file_ids": "[]"})
            audit106(db, actor, "g106.exports.invalidated",
                     "export_packages", pkg["id"], ref=reason)
            invalidated.append(pkg["id"])
        return invalidated

    def b8_approve_classification(db, actor, row):
        previous = db.execute(
            """SELECT * FROM data_classification_registry
               WHERE tenant_id=? AND table_name=? AND status='APPROVED'
                 AND version<? ORDER BY version DESC LIMIT 1""",
            (TENANT_ID, row["table_name"], row["version"])).fetchone()
        b8_touch(db, "data_classification_registry", row, {
            "status": "APPROVED", "approved_by": actor.user_id})
        # Only a change to an already-effective classification
        # invalidates live packages (spec 15.1); a first registration
        # for a previously unclassified table changes nothing that
        # any package was generated from.
        changed = (
            previous is not None
            and (previous["classification"] != row["classification"]
                 or _canonical(_loads(previous["excluded_fields"]) or [])
                 != _canonical(_loads(row["excluded_fields"]) or [])))
        invalidated = []
        if changed:
            invalidated = b8_invalidate_packages(
                db, actor, f"classification:{row['table_name']}")
        return invalidated

    def b8_validate_classification(values):
        table = values.get("table_name")
        classification = values.get("classification")
        basis = values.get("basis")
        if not isinstance(table, str) or not table.strip() \
                or len(table) > 120:
            invalid("E-CLASS-INPUT: table_name が正しくありません")
        if classification not in CLASSIFICATIONS:
            invalid("E-CLASS-INPUT: classification が正しくありません")
        if not isinstance(basis, str) or not basis.strip():
            invalid("E-CLASS-BASIS: 分類根拠（basis）が必須です")
        excluded = values.get("excluded_fields") or []
        if not isinstance(excluded, list):
            invalid("E-CLASS-INPUT: excluded_fields が正しくありません")
        for entry in excluded:
            if not isinstance(entry, dict) \
                    or not isinstance(entry.get("field"), str) \
                    or not entry.get("field"):
                invalid("E-CLASS-INPUT: excluded_fields の field が"
                        "正しくありません")
            if not isinstance(entry.get("basis"), str) \
                    or not entry["basis"].strip():
                invalid("E-CLASS-BASIS: 字段級除外には個別根拠が必須です")
        if classification != "RETURNABLE" \
                and table in BUSINESS_EVIDENCE_TABLES \
                and (len(basis.strip()) < 10
                     or basis.strip().lower() in GENERIC_BASES):
            invalid("E-CLASS-BASIS: 業務証拠・銀行情報・契約履歴・"
                    "財務事実の表を除外するには個別根拠が必要です")
        return table, classification, basis, excluded

    # -- classification registry (spec 15.1) ---------------------------
    @router.post("/export-classifications/seed", status_code=201,
                 dependencies=[Depends(finance_dep)])
    def seed_classifications(actor=Depends(require_actor)):
        def operation(db):
            tables = b8_db_tables(db)
            existing = {
                r["table_name"] for r in db.execute(
                    """SELECT DISTINCT table_name
                       FROM data_classification_registry
                       WHERE tenant_id=?""", (TENANT_ID,)).fetchall()}
            registered = []
            for table in tables:
                if table in existing:
                    continue
                override = EXPORT_SEED_TABLE_OVERRIDES.get(table)
                if override is not None:
                    classification, basis = override
                    excluded = []
                else:
                    classification = "RETURNABLE"
                    basis = "業務データ"
                    excluded = [dict(e) for e in
                                EXPORT_SEED_FIELD_OVERRIDES.get(table, ())]
                    seen = {e["field"] for e in excluded}
                    for column in b8_table_columns(db, table):
                        if column not in seen \
                                and EXPORT_SECRET_COLUMN_RE.search(column):
                            excluded.append({
                                "field": column,
                                "basis": "認証秘密字段（字段級安全除外）"})
                row_id = b8_insert(db, "data_classification_registry", {
                    "table_name": table,
                    "classification": classification,
                    "excluded_fields": _canonical(excluded) if excluded
                    else None,
                    "basis": basis,
                    "registered_by": actor.user_id,
                    "approved_by": None,
                    "status": "PENDING",
                    "version": 1,
                })
                registered.append(row_id)
            audit106(db, actor, "g106.exports.classifications.seed",
                     "data_classification_registry", None,
                     ref=f"tables:{len(tables)}",
                     note={"registered": len(registered)})
            return {"registered": len(registered),
                    "total_tables": len(tables),
                    "already_registered": len(existing)}
        return write(operation)

    @router.post("/export-classifications", status_code=201,
                 dependencies=[Depends(finance_dep)])
    def register_classification(payload: dict,
                                actor=Depends(require_actor)):
        values = body_of(payload, ("table_name", "classification",
                                   "basis", "excluded_fields"),
                         required=("table_name", "classification"))
        table, classification, basis, excluded = \
            b8_validate_classification(values)

        def operation(db):
            if table not in b8_db_tables(db):
                invalid(f"E-CLASS-INPUT: table {table} が存在しません")
            columns = b8_table_columns(db, table)
            for entry in excluded:
                if entry["field"] not in columns:
                    invalid(f"E-CLASS-INPUT: field {entry['field']} は "
                            f"{table} に存在しません")
            version = db.execute(
                """SELECT COALESCE(MAX(version), 0) AS v
                   FROM data_classification_registry
                   WHERE tenant_id=? AND table_name=?""",
                (TENANT_ID, table)).fetchone()["v"] + 1
            row_id = b8_insert(db, "data_classification_registry", {
                "table_name": table, "classification": classification,
                "excluded_fields": _canonical(excluded) if excluded
                else None,
                "basis": basis, "registered_by": actor.user_id,
                "approved_by": None, "status": "PENDING",
                "version": version,
            })
            audit106(db, actor, "g106.exports.classifications.register",
                     "data_classification_registry", row_id,
                     ref=f"{table}:{classification}")
            return present(get(db, "data_classification_registry", row_id))
        return write(operation)

    @router.post("/export-classifications/{row_id}/approve",
                 dependencies=[Depends(executive)])
    def approve_classification(row_id: int, actor=Depends(require_actor)):
        def operation(db):
            row = get(db, "data_classification_registry", row_id, lock=True)
            if row["status"] != "PENDING":
                conflict("E-CLASS-STATE: PENDING の登记のみ承認できます")
            if row["registered_by"] == actor.user_id:
                conflict("E-CLASS-APPROVER: 承認者は登记人と"
                         "異ならなければなりません")
            invalidated = b8_approve_classification(db, actor, row)
            audit106(db, actor, "g106.exports.classifications.approve",
                     "data_classification_registry", row_id,
                     ref=row["table_name"],
                     note={"invalidated_packages": invalidated})
            return present(get(db, "data_classification_registry", row_id))
        return write(operation)

    @router.post("/export-classifications/{row_id}/reject",
                 dependencies=[Depends(executive)])
    def reject_classification(row_id: int, actor=Depends(require_actor)):
        def operation(db):
            row = get(db, "data_classification_registry", row_id, lock=True)
            if row["status"] != "PENDING":
                conflict("E-CLASS-STATE: PENDING の登记のみ却下できます")
            if row["registered_by"] == actor.user_id:
                conflict("E-CLASS-APPROVER: 却下者は登记人と"
                         "異ならなければなりません")
            b8_touch(db, "data_classification_registry", row, {
                "status": "REJECTED", "approved_by": actor.user_id})
            audit106(db, actor, "g106.exports.classifications.reject",
                     "data_classification_registry", row_id,
                     ref=row["table_name"])
            return present(get(db, "data_classification_registry", row_id))
        return write(operation)

    @router.post("/export-classifications/bulk-approve",
                 dependencies=[Depends(executive)])
    def bulk_approve_classifications(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM data_classification_registry
                   WHERE tenant_id=? AND status='PENDING'
                   ORDER BY table_name, version FOR UPDATE""",
                (TENANT_ID,)).fetchall()
            approved = 0
            invalidated = []
            for row in rows:
                if row["registered_by"] == actor.user_id:
                    continue
                invalidated += b8_approve_classification(db, actor, row)
                approved += 1
            audit106(db, actor, "g106.exports.classifications.bulk_approve",
                     "data_classification_registry", None,
                     ref=f"approved:{approved}",
                     note={"invalidated_packages": invalidated})
            return {"approved": approved,
                    "invalidated_packages": invalidated}
        return write(operation)

    @router.get("/export-classifications",
                dependencies=[Depends(g106_read)])
    def list_classifications():
        def operation(db):
            rows = db.execute(
                """SELECT * FROM data_classification_registry
                   WHERE tenant_id=? ORDER BY table_name, version""",
                (TENANT_ID,)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    # -- export packages (spec 15.2 / 15.3) ----------------------------
    def b8_store_file(db, actor, storage_key, original_name, mime, data):
        file_id = insert(db, actor, "stored_files", {
            "storage_key": storage_key, "original_name": original_name,
            "mime_type": mime, "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "uploaded_by": actor.user_id, "status": "ACTIVE",
            "created_actor_type": "USER",
        })
        target = os.path.join(
            os.environ.get("ATTACHMENT_STORAGE_DIR") or "/app/attachments",
            storage_key)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        temporary = f"{target}.{uuid.uuid4().hex}.tmp"
        try:
            with open(temporary, "wb") as handle:
                handle.write(data)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return file_id

    def b8_read_stored_bytes(row):
        target = os.path.join(
            os.environ.get("ATTACHMENT_STORAGE_DIR") or "/app/attachments",
            row["storage_key"])
        if not os.path.exists(target):
            return None
        with open(target, "rb") as handle:
            return handle.read()

    def b8_finish_attempt(db, actor, attempt_id, status, detail=None):
        row = get(db, "job_executions", attempt_id, lock=True)
        values = {"status": status,
                  "finished_at": datetime.utcnow().strftime(
                      "%Y-%m-%d %H:%M:%S.%f")}
        if detail is not None:
            values["error_detail"] = detail
        update(db, actor, "job_executions", row, values)

    @router.post("/export-packages", status_code=201,
                 dependencies=[Depends(finance_dep)])
    def request_export_package(payload: dict,
                               actor=Depends(require_actor)):
        values = body_of(payload, ("package_code", "reason",
                                   "designated_downloader_id"),
                         required=("package_code", "reason",
                                   "designated_downloader_id"))
        _check_str(values["package_code"], "package_code", 32)
        _check_str(values["reason"], "reason", 500)
        if not _is_int(values["designated_downloader_id"]):
            invalid("E-EXPORT-INPUT: designated_downloader_id が"
                    "正しくありません")

        def operation(db):
            user = db.execute(
                "SELECT * FROM users WHERE id=?",
                (values["designated_downloader_id"],)).fetchone()
            if user is None or user["account_status"] != "ACTIVE":
                invalid("E-EXPORT-INPUT: 指定ダウンロード者が"
                        "存在しないか有効ではありません")
            row_id = b8_insert(db, "export_packages", {
                "package_code": values["package_code"],
                "requested_by": actor.user_id, "approved_by": None,
                "reason": values["reason"], "status": "REQUESTED",
                "designated_downloader_id":
                    values["designated_downloader_id"],
                "version": 1,
            })
            audit106(db, actor, "g106.exports.request",
                     "export_packages", row_id,
                     ref=values["package_code"])
            return present(get(db, "export_packages", row_id))
        return write(operation)

    @router.get("/export-packages", dependencies=[Depends(g106_read)])
    def list_export_packages():
        def operation(db):
            rows = db.execute(
                """SELECT * FROM export_packages WHERE tenant_id=?
                   ORDER BY id""", (TENANT_ID,)).fetchall()
            return [present(r) for r in rows]
        return write(operation)

    @router.get("/export-packages/{pkg_id}",
                dependencies=[Depends(g106_read)])
    def get_export_package(pkg_id: int):
        def operation(db):
            return present(get(db, "export_packages", pkg_id))
        return write(operation)

    @router.post("/export-packages/{pkg_id}/approve",
                 dependencies=[Depends(executive)])
    def approve_export_package(pkg_id: int, actor=Depends(require_actor)):
        def operation(db):
            pkg = get(db, "export_packages", pkg_id, lock=True)
            if pkg["status"] != "REQUESTED":
                conflict("E-EXPORT-TRANSITION: REQUESTED の包のみ"
                         "承認できます")
            if pkg["requested_by"] == actor.user_id:
                conflict("E-EXPORT-APPROVER: 承認者は申請人と"
                         "異ならなければなりません")
            b8_pkg_update(db, pkg, {
                "status": "APPROVED", "approved_by": actor.user_id})
            audit106(db, actor, "g106.exports.approve",
                     "export_packages", pkg_id, ref=pkg["package_code"])
            return present(get(db, "export_packages", pkg_id))
        return write(operation)

    @router.post("/export-packages/{pkg_id}/cancel",
                 dependencies=[Depends(export_exec_dep)])
    def cancel_export_package(pkg_id: int, actor=Depends(require_actor)):
        def operation(db):
            pkg = get(db, "export_packages", pkg_id, lock=True)
            if pkg["status"] not in EXPORT_EDGES or \
                    "CANCELLED" not in EXPORT_EDGES[pkg["status"]]:
                conflict("E-EXPORT-TRANSITION: この状態からは"
                         "取消できません")
            b8_pkg_update(db, pkg, {
                "status": "CANCELLED", "pinned_file_ids": "[]"})
            audit106(db, actor, "g106.exports.cancel",
                     "export_packages", pkg_id, ref=pkg["package_code"])
            return present(get(db, "export_packages", pkg_id))
        return write(operation)

    def b8_collect_file_ids(db, returnable):
        file_ids = set()
        for table, columns in EXPORT_FILE_ID_COLUMNS.items():
            if table not in returnable:
                continue
            existing = b8_table_columns(db, table)
            for column in columns:
                if column not in existing:
                    continue
                rows = db.execute(
                    f"SELECT DISTINCT {column} AS fid FROM {table} "
                    "WHERE tenant_id=? AND "
                    f"{column} IS NOT NULL", (TENANT_ID,)).fetchall()
                file_ids.update(int(r["fid"]) for r in rows)
        link_types = [et for et, tbl in EXPORT_FILE_LINK_ENTITIES.items()
                      if tbl in returnable]
        if link_types:
            marks = ", ".join("?" for _ in link_types)
            rows = db.execute(
                f"""SELECT DISTINCT file_id AS fid FROM file_links
                    WHERE tenant_id=? AND entity_type IN ({marks})""",
                (TENANT_ID, *link_types)).fetchall()
            file_ids.update(int(r["fid"]) for r in rows)
        return sorted(file_ids)

    def b8_build_archive(db, pkg, classifications, snapshot_at):
        """Fix the mother set, run the three-layer integrity check and
        build the ZIP in memory. Raises _ExportIntegrity on any layer
        failure; returns (zip_bytes, manifest, pinned_ids)."""
        db_tables = b8_db_tables(db)
        returnable = {t for t in db_tables
                      if t in classifications
                      and classifications[t]["classification"]
                      == "RETURNABLE"}
        pinned_ids = b8_collect_file_ids(db, returnable)

        def fmt(value):
            return "" if value is None else str(value)

        tables_manifest = []
        csv_blobs = {}
        for table in sorted(returnable):
            reg = classifications[table]
            excluded = {e["field"] for e in
                        (_loads(reg["excluded_fields"]) or [])}
            columns = [c for c in b8_table_columns(db, table)
                       if c not in excluded]
            pk_columns = [c for c in b8_pk_columns(db, table)
                          if c not in excluded]
            col_sql = ", ".join(f"`{c}`" for c in columns)
            order = (", ".join(f"`{c}`" for c in pk_columns)
                     if pk_columns else col_sql)
            rows = db.execute(
                f"SELECT {col_sql} FROM {table} ORDER BY {order}"
            ).fetchall()
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(columns)
            for row in rows:
                writer.writerow([fmt(row[c]) for c in columns])
            csv_text = buf.getvalue()
            # Row layer: parse the CSV back and compare the primary
            # key set with the fixed mother set (duplicates detected).
            previous_limit = csv.field_size_limit(
                EXPORT_CSV_FIELD_LIMIT)
            try:
                parsed = list(csv.reader(io.StringIO(csv_text)))
            finally:
                csv.field_size_limit(previous_limit)
            header, data_rows = parsed[0], parsed[1:]
            if header != columns or len(data_rows) != len(rows):
                raise _ExportIntegrity(
                    "E-EXPORT-INTEGRITY", 422,
                    f"{table}: CSV round-trip row mismatch")
            if pk_columns:
                idx = [columns.index(c) for c in pk_columns]
                mother = [tuple(fmt(row[c]) for c in pk_columns)
                          for row in rows]
                parsed_keys = [tuple(r[i] for i in idx)
                               for r in data_rows]
                if len(set(parsed_keys)) != len(parsed_keys):
                    raise _ExportIntegrity(
                        "E-EXPORT-INTEGRITY", 422,
                        f"{table}: duplicate primary key in CSV")
                if set(parsed_keys) != set(mother):
                    raise _ExportIntegrity(
                        "E-EXPORT-INTEGRITY", 422,
                        f"{table}: primary-key set mismatch")
                digest_source = sorted(mother)
            else:
                digest_source = sorted(
                    tuple(fmt(row[c]) for c in columns) for row in rows)
            csv_bytes = csv_text.encode("utf-8")
            csv_blobs[table] = csv_bytes
            tables_manifest.append({
                "table": table, "columns": columns,
                "pk_columns": pk_columns, "row_count": len(rows),
                "pk_digest": _sha256(_canonical(digest_source)),
                "csv_sha256": hashlib.sha256(csv_bytes).hexdigest(),
                "csv_size_bytes": len(csv_bytes),
            })
        # Table layer: every database table is classified (checked by
        # the caller before generation) and every RETURNABLE table is
        # present in the manifest.
        if {t["table"] for t in tables_manifest} != returnable:
            raise _ExportIntegrity(
                "E-EXPORT-INTEGRITY", 422,
                "manifest does not cover every RETURNABLE table")
        # File layer: every pinned reference must resolve and its
        # body, size and SHA-256 must match the stored_files record.
        files_manifest = []
        file_blobs = {}
        for file_id in pinned_ids:
            row = db.execute(
                """SELECT * FROM stored_files
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, file_id)).fetchone()
            if row is None:
                raise _ExportIntegrity(
                    "E-EXPORT-FILE-INTEGRITY", 422,
                    f"file {file_id}: stored_files row missing")
            data = b8_read_stored_bytes(row)
            if data is None:
                raise _ExportIntegrity(
                    "E-EXPORT-FILE-INTEGRITY", 422,
                    f"file {file_id}: physical body missing")
            if len(data) != int(row["size_bytes"]) \
                    or hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise _ExportIntegrity(
                    "E-EXPORT-FILE-INTEGRITY", 422,
                    f"file {file_id}: size/SHA-256 mismatch")
            file_blobs[file_id] = (row["original_name"], data)
            files_manifest.append({
                "file_id": file_id, "storage_key": row["storage_key"],
                "original_name": row["original_name"],
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            })
        manifest = {
            "package_code": pkg["package_code"],
            "snapshot_at": snapshot_at,
            "tables": tables_manifest,
            "files": files_manifest,
            "integrity": {"table_level": True, "row_level": True,
                          "file_level": True},
        }
        manifest_bytes = _canonical(manifest).encode("utf-8")
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", manifest_bytes)
            for table in sorted(csv_blobs):
                zf.writestr(f"tables/{table}.csv", csv_blobs[table])
            for file_id in pinned_ids:
                name, data = file_blobs[file_id]
                safe = os.path.basename(str(name)) or "file"
                zf.writestr(f"files/{file_id}_{safe}", data)
        return zip_buf.getvalue(), manifest, manifest_bytes, pinned_ids

    @router.post("/export-packages/{pkg_id}/generate",
                 dependencies=[Depends(export_exec_dep)])
    def generate_export_package(pkg_id: int,
                                actor=Depends(require_actor)):
        key = f"export-package:{pkg_id}"

        def prep(db):
            pkg = get(db, "export_packages", pkg_id, lock=True)
            if pkg["status"] not in ("APPROVED", "FAILED"):
                conflict("E-EXPORT-TRANSITION: APPROVED の包のみ"
                         "生成できます")
            attempts = attempts_of(db, key, lock=True)
            if attempts and attempts[-1]["status"] == "RUNNING":
                conflict("E-EXEC-RUNNING: 生成が実行中です")
            missing = b8_unclassified_tables(db)
            attempt = create_attempt(
                db, actor, job_kind="EXPORT_PACKAGE",
                job_ref=str(pkg_id), idempotency_key=key)
            if missing:
                b8_finish_attempt(
                    db, actor, attempt["id"], "FAILED",
                    f"E-UNCLASSIFIED: {','.join(missing)}")
                audit106(db, actor, "g106.exports.generate_blocked",
                         "export_packages", pkg_id, result="FAILED",
                         ref="E-UNCLASSIFIED",
                         note={"unclassified": missing})
                return {"blocked": missing}
            b8_pkg_update(db, pkg, {
                "status": "GENERATING", "execution_key": key})
            audit106(db, actor, "g106.exports.generate_start",
                     "export_packages", pkg_id, ref=key)
            return {"attempt_id": attempt["id"],
                    "attempt_no": attempt["attempt_no"]}
        prep_result = write(prep)
        if prep_result.get("blocked"):
            raise HTTPException(
                409, "E-UNCLASSIFIED: 未分類表があります: "
                + ", ".join(prep_result["blocked"]))
        attempt_id = prep_result["attempt_id"]
        attempt_no = prep_result["attempt_no"]
        snapshot_at = b8_now()
        try:
            with connect() as db:
                pkg = get(db, "export_packages", pkg_id)
                classifications = b8_latest_classifications(db)
                pinned_preview = b8_collect_file_ids(
                    db, {t for t in b8_db_tables(db)
                         if t in classifications
                         and classifications[t]["classification"]
                         == "RETURNABLE"})

                def pin_op(pin_db):
                    row = get(pin_db, "export_packages", pkg_id, lock=True)
                    b8_pkg_update(pin_db, row, {
                        "pinned_file_ids": _canonical(pinned_preview),
                        "snapshot_at": snapshot_at})
                    return True
                write(pin_op)
                built = b8_build_archive(db, pkg, classifications,
                                         snapshot_at)
            zip_bytes, manifest, manifest_bytes, pinned_ids = built
        except _ExportIntegrity as failure:
            def fail_op(db):
                pkg = get(db, "export_packages", pkg_id, lock=True)
                b8_pkg_update(db, pkg, {
                    "status": "FAILED", "pinned_file_ids": "[]"})
                b8_finish_attempt(db, actor, attempt_id, "FAILED",
                                  failure.code)
                audit106(db, actor, "g106.exports.generate_failed",
                         "export_packages", pkg_id, result="FAILED",
                         ref=failure.code, note=failure.message)
                return True
            write(fail_op)
            raise HTTPException(failure.http_status,
                                f"{failure.code}: {failure.message}")

        def finalize(db):
            pkg = get(db, "export_packages", pkg_id, lock=True)
            base = f"g106/export/{pkg['package_code']}/a{attempt_no}"
            manifest_id = b8_store_file(
                db, actor, f"{base}/manifest.json", "manifest.json",
                "application/json", manifest_bytes)
            archive_id = b8_store_file(
                db, actor, f"{base}/archive.zip", "archive.zip",
                "application/zip", zip_bytes)
            expires = (datetime.utcnow() + timedelta(days=30)).strftime(
                "%Y-%m-%d %H:%M:%S")
            b8_pkg_update(db, pkg, {
                "status": "GENERATED", "manifest_file_id": manifest_id,
                "archive_file_id": archive_id, "expires_at": expires})
            b8_finish_attempt(db, actor, attempt_id, "SUCCEEDED")
            audit106(db, actor, "g106.exports.generated",
                     "export_packages", pkg_id,
                     ref=pkg["package_code"],
                     note={"tables": len(manifest["tables"]),
                           "files": len(manifest["files"])})
            return {"package": present(get(db, "export_packages", pkg_id)),
                    "integrity": manifest["integrity"],
                    "tables": len(manifest["tables"]),
                    "files": len(manifest["files"])}
        return write(finalize)

    @router.post("/export-packages/{pkg_id}/download")
    def download_export_package(pkg_id: int, request: Request,
                                actor=Depends(require_actor)):
        from fastapi.responses import Response

        def expire_check(db):
            pkg = get(db, "export_packages", pkg_id, lock=True)
            if pkg["status"] == "GENERATED" \
                    and pkg["expires_at"] is not None \
                    and pkg["expires_at"] < datetime.utcnow():
                b8_pkg_update(db, pkg, {
                    "status": "EXPIRED", "pinned_file_ids": "[]"})
                audit106(db, actor, "g106.exports.expired",
                         "export_packages", pkg_id,
                         ref=pkg["package_code"])
                return True
            return pkg["status"] == "EXPIRED"
        if write(expire_check):
            raise HTTPException(
                409, "E-EXPORT-EXPIRED: ダウンロード期限を"
                "過ぎています")

        def operation(db):
            pkg = get(db, "export_packages", pkg_id, lock=True)
            if pkg["designated_downloader_id"] != actor.user_id:
                raise HTTPException(
                    403, "E-EXPORT-DOWNLOADER: 指定ダウンロード者"
                    "本人のみダウンロードできます")
            if pkg["status"] != "GENERATED":
                conflict("E-EXPORT-TRANSITION: GENERATED の包のみ"
                         "ダウンロードできます")
            user = db.execute(
                "SELECT * FROM users WHERE id=?",
                (pkg["designated_downloader_id"],)).fetchone()
            role_ok = False
            if user is not None and user["account_status"] == "ACTIVE":
                shim = type("A", (), {
                    "account_role": user["role"]})()
                role_ok = role_of(shim) in (
                    "executive", "hq_finance", "manager")
            if not role_ok:
                raise HTTPException(
                    403, "E-EXPORT-QUALIFICATION: ダウンロード者の"
                    "在籍・役割が再検証を通過しませんでした")
            # FIX-R WS-R2 (F-X5J-03): the step-up check is bound to
            # THIS request's session via the standard injected check
            # (main.py _g103_step_up_check): it validates only the
            # requesting session's step_up_at (10-minute TTL) and
            # consumes that session's step_up_at only. Another
            # session's step-up neither authorises nor is consumed.
            if step_up_check is None or not step_up_check(request):
                raise HTTPException(
                    403, "E-EXPORT-STEPUP: 有効なステップアップ"
                    "認証が必要です")
            archive = db.execute(
                """SELECT * FROM stored_files
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, pkg["archive_file_id"])).fetchone()
            data = b8_read_stored_bytes(archive) if archive else None
            if data is None:
                raise HTTPException(
                    422, "E-EXPORT-FILE-INTEGRITY: 返還包の本体が"
                    "見つかりません")
            b8_pkg_update(db, pkg, {
                "status": "DELIVERED", "delivered_by": actor.user_id,
                "delivered_at": b8_now()})
            audit106(db, actor, "g106.exports.download",
                     "export_packages", pkg_id, ref=pkg["package_code"])
            return data
        data = write(operation)
        return Response(
            content=data, media_type="application/zip",
            headers={"Content-Disposition":
                     f'attachment; filename="export-{pkg_id}.zip"'})


    # -- B8 module D: section 17 external audit anchoring --------------
    # Anchoring of the audit_events chain (seq = audit_events.id, head
    # = the event_hash of the maximum-id row; coordinator ruling
    # B8-C-4) to a create-only external anchor store (B8-C-3). Design
    # points fixed by this road:
    # - Retry policy (spec 17.4): exponential backoff with base
    #   ANCHOR_RETRY_BASE_SECONDS=60s, factor 2, cap
    #   ANCHOR_RETRY_MAX_SECONDS=3600s; at most ANCHOR_MAX_ATTEMPTS=5
    #   attempts per anchor_request_id, after which the row is
    #   RETRY_EXHAUSTED and next_retry_at is NULL.
    # - Channel form (spec 17.5): a channel is a key prefix in the
    #   anchor store ("<channel>/<chain_id>/<key>"); the active
    #   channel is the channel of the latest STORED anchor, default
    #   "main". Verification always judges the highest checkpoint
    #   across ALL channels.
    # - Alert linkage (spec 17.4): a failed anchor write raises an
    #   operation_cases companion case (case_type ANCHOR_FAILURE,
    #   BLOCKING) through the B6 ensure_case linkage; the alert
    #   clears only when BOTH a new anchor has succeeded AND a
    #   section 17.2 verification has returned OK after that success
    #   (_anchor_evaluate_alert).
    # - The recompute below replicates main.py verify_audit_chain's
    #   event dict construction exactly (hash_version 1 and 2); the
    #   suite cross-checks agreement against main.py's own verifier
    #   through /api/operations/status.
    import urllib.error as _anchor_uerr
    import urllib.request as _anchor_ureq
    from backend.deployment_context import deployment_id as _deployment_id

    ANCHOR_RUN_KINDS = ("SCHEDULED", "MONTH_CLOSE", "REVERSAL",
                        "MANUAL", "RECOVERY")
    ANCHOR_RETRY_BASE_SECONDS = 60
    ANCHOR_RETRY_MAX_SECONDS = 3600
    ANCHOR_MAX_ATTEMPTS = 5
    ANCHOR_STORE_TIMEOUT = 4
    _ANCHOR_REQUEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
    _ANCHOR_CHANNEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

    def _anchor_chain_id():
        return f"{_deployment_id()}-t{TENANT_ID}"

    def _anchor_retry_delay(attempt_no):
        return min(
            ANCHOR_RETRY_BASE_SECONDS * (2 ** (attempt_no - 1)),
            ANCHOR_RETRY_MAX_SECONDS)

    def _anchor_http(method, path, token, body=None):
        base = os.environ.get("ANCHOR_STORE_URL", "").rstrip("/")
        if not base or not token:
            return 0, b""
        req = _anchor_ureq.Request(base + path, data=body, method=method)
        req.add_header("Authorization", "Bearer " + token)
        try:
            with _anchor_ureq.urlopen(
                    req, timeout=ANCHOR_STORE_TIMEOUT) as resp:
                return resp.status, resp.read()
        except _anchor_uerr.HTTPError as error:
            return error.code, error.read()
        except Exception:  # noqa: BLE001 - store unreachable == status 0
            return 0, b""

    def _anchor_read_token():
        return os.environ.get("ANCHOR_READ_TOKEN", "")

    def _anchor_write_token():
        return os.environ.get("ANCHOR_WRITE_TOKEN", "")

    def _anchor_put(key, body):
        return _anchor_http("PUT", "/objects/" + key,
                            _anchor_write_token(), body)

    def _anchor_get(key):
        return _anchor_http("GET", "/objects/" + key,
                            _anchor_read_token())

    def _anchor_candidates():
        """Every checkpoint claim in the store, across all channels.

        CHANNEL_GENESIS objects contribute the checkpoint they embed
        (the previous channel's last trusted checkpoint). Raises
        RuntimeError when the store cannot be listed."""
        status, raw = _anchor_http("GET", "/objects",
                                   _anchor_read_token())
        if status != 200:
            raise RuntimeError(f"anchor store list returned {status}")
        candidates = []
        for item in _loads(raw.decode("utf-8")).get("objects", []):
            key = item["key"]
            got_status, got = _anchor_get(key)
            if got_status != 200:
                continue
            try:
                obj = json.loads(got.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(obj, dict):
                continue
            channel = key.split("/", 1)[0]
            if obj.get("kind") == "CHANNEL_GENESIS":
                embedded = obj.get("checkpoint") or {}
                if embedded.get("seq") is not None:
                    candidates.append({
                        "seq": int(embedded["seq"]),
                        "hash": embedded["hash"],
                        "channel": embedded.get("channel") or channel,
                        "key": key, "via": "CHANNEL_GENESIS"})
            elif obj.get("seq") is not None \
                    and obj.get("hash") is not None:
                candidates.append({
                    "seq": int(obj["seq"]), "hash": obj["hash"],
                    "channel": obj.get("channel") or channel,
                    "key": key, "via": "CHECKPOINT"})
        return candidates

    def _anchor_recompute_to(db, upto_seq):
        """Recompute the chain hash at upto_seq with the exact event
        dict construction of main.py verify_audit_chain. Returns
        (ok, computed_hash, anomaly_code)."""
        if upto_seq == 0:
            return True, "0" * 64, None
        rows = db.execute(
            "SELECT * FROM audit_events WHERE id<=? ORDER BY id",
            (upto_seq,)).fetchall()
        if not rows or int(rows[-1]["id"]) != upto_seq:
            return False, None, "MISSING_EVENT"
        previous_hash = "0" * 64
        for row in rows:
            event_at = row["event_at"]
            if isinstance(event_at, datetime):
                event_at = event_at.isoformat(timespec="seconds")
            event = {
                "actor_id": row["actor_id"],
                "actor_role": row["actor_role"],
                "action": row["action"],
                "object_type": row["object_type"],
                "object_id": row["object_id"],
                "reason": row["reason"],
                "event_at": event_at,
                "previous_hash": previous_hash,
            }
            if row["object_id_text"] is not None:
                event["object_id_text"] = row["object_id_text"]
            hash_version = row["hash_version"] \
                if "hash_version" in row.keys() else 1
            if hash_version == 2:
                event.update(
                    event_type=row["event_type"], result=row["result"],
                    error_code=row["error_code"],
                    request_id=row["request_id"],
                    before_hash=row["before_hash"],
                    after_hash=row["after_hash"], hash_version=2)
            elif hash_version != 1:
                return False, None, "UNSUPPORTED_HASH_VERSION"
            expected = hashlib.sha256(
                (previous_hash + json.dumps(
                    event, ensure_ascii=False, sort_keys=True)
                 ).encode("utf-8")).hexdigest()
            if row["previous_hash"] != previous_hash:
                return False, None, "CHAIN_BREAK"
            if row["event_hash"] != expected:
                return False, None, "HASH_MISMATCH"
            previous_hash = expected
        return True, previous_hash, None

    def _anchor_tail_linkage(db, seq_n, hash_n):
        rows = db.execute(
            "SELECT id, previous_hash, event_hash FROM audit_events "
            "WHERE id>? ORDER BY id", (seq_n,)).fetchall()
        previous = hash_n
        checked = 0
        for row in rows:
            if row["previous_hash"] != previous:
                return False, checked
            previous = row["event_hash"]
            checked += 1
        return True, checked

    def _anchor_verify_core(db):
        """Section 17.2 verification against the store as truth; the
        business DB's anchor_storage_ref is never consulted."""
        current_max = int(db.execute(
            "SELECT COALESCE(MAX(id), 0) AS m FROM audit_events"
        ).fetchone()["m"])
        try:
            candidates = _anchor_candidates()
        except Exception:  # noqa: BLE001
            return {"result": "STORE_UNREACHABLE",
                    "current_max_seq": current_max,
                    "external_highest_seq": None,
                    "external_highest_hash": None,
                    "external_highest_channel": None,
                    "tail_events_checked": 0, "anomaly_code": None,
                    "checkpoints": []}
        base = {"current_max_seq": current_max,
                "checkpoints": [
                    {"seq": c["seq"], "channel": c["channel"],
                     "key": c["key"], "via": c["via"]}
                    for c in candidates]}
        if not candidates:
            return {"result": "NO_CHECKPOINT",
                    "external_highest_seq": None,
                    "external_highest_hash": None,
                    "external_highest_channel": None,
                    "tail_events_checked": 0, "anomaly_code": None,
                    **base}
        highest = max(candidates, key=lambda c: c["seq"])
        base.update({
            "external_highest_seq": highest["seq"],
            "external_highest_hash": highest["hash"],
            "external_highest_channel": highest["channel"]})
        if current_max < highest["seq"]:
            return {"result": "ANOMALY", "anomaly_code": "REGRESSION",
                    "tail_events_checked": 0, **base}
        ok, computed, code = _anchor_recompute_to(db, highest["seq"])
        if not ok:
            return {"result": "ANOMALY", "anomaly_code": code,
                    "tail_events_checked": 0, **base}
        if computed != highest["hash"]:
            return {"result": "ANOMALY",
                    "anomaly_code": "HASH_MISMATCH",
                    "tail_events_checked": 0, **base}
        tail_ok, tail_count = _anchor_tail_linkage(
            db, highest["seq"], highest["hash"])
        if not tail_ok:
            return {"result": "ANOMALY",
                    "anomaly_code": "TAIL_LINKAGE",
                    "tail_events_checked": tail_count, **base}
        return {"result": "OK", "anomaly_code": None,
                "tail_events_checked": tail_count, **base}

    def _anchor_pending_suspension(db):
        return db.execute(
            """SELECT * FROM anchor_triggers WHERE tenant_id=?
               AND trigger_kind='SUSPENSION' AND process_status='PENDING'
               ORDER BY id LIMIT 1""", (TENANT_ID,)).fetchone()

    def _anchor_insert_trigger(db, *, kind, target_ref, key, status,
                               summary=None):
        db.execute(
            """INSERT INTO anchor_triggers
               (tenant_id, trigger_kind, target_ref, idempotency_key,
                process_status, result_summary, created_at, processed_at)
               VALUES (?, ?, ?, ?, ?, ?, UTC_TIMESTAMP(), ?)""",
            (TENANT_ID, kind, target_ref, key, status,
             _canonical(summary) if summary is not None else None,
             datetime.utcnow() if status != "PENDING" else None))
        return int(db.execute(
            "SELECT LAST_INSERT_ID() AS id").fetchone()["id"])

    def _anchor_suspend(db, actor, core):
        """Record ANCHORING_SUSPENDED for a verification anomaly
        (idempotent per anomaly fingerprint) and link the operations
        case. Returns the suspension trigger id."""
        key = (f"susp:{core.get('anomaly_code')}:"
               f"{core.get('external_highest_seq')}:"
               f"{core.get('current_max_seq')}")
        existing = db.execute(
            """SELECT id FROM anchor_triggers WHERE tenant_id=?
               AND idempotency_key=?""", (TENANT_ID, key)).fetchone()
        if existing is not None:
            return int(existing["id"])
        trigger_id = _anchor_insert_trigger(
            db, kind="SUSPENSION", target_ref=_anchor_chain_id(),
            key=key, status="PENDING",
            summary={"state": "ANCHORING_SUSPENDED",
                     "anomaly_code": core.get("anomaly_code"),
                     "external_highest_seq":
                         core.get("external_highest_seq"),
                     "current_max_seq": core.get("current_max_seq")})
        ensure_case(
            db, actor, code_base=f"AF-SUSP-{trigger_id}",
            case_type="ANCHOR_FAILURE", ref_type="anchor_triggers",
            ref_id=trigger_id, owner=actor.user_id, due=None,
            impact=case_default_impact("ANCHOR_FAILURE"))
        audit106(db, actor, "g106.anchors.suspended", "anchor_triggers",
                 trigger_id, ref=core.get("anomaly_code"))
        return trigger_id

    def _anchor_open_cases(db):
        return db.execute(
            """SELECT * FROM operation_cases WHERE tenant_id=?
               AND case_type='ANCHOR_FAILURE'
               AND status IN ('OPEN', 'IN_PROGRESS', 'ESCALATED')
               ORDER BY id""", (TENANT_ID,)).fetchall()

    def _anchor_alert_state(db):
        cases = _anchor_open_cases(db)
        return {"alert_active": bool(cases),
                "open_case_ids": [int(c["id"]) for c in cases]}

    def _anchor_evaluate_alert(db, actor):
        """Dual-condition alert clearing (spec 17.4): the alert
        clears only when a new anchor has succeeded after the failure
        AND a section 17.2 verification recorded OK after that
        success. Resolves the linked ANCHOR_FAILURE cases when both
        hold; otherwise leaves them untouched."""
        cases = _anchor_open_cases(db)
        if not cases:
            return {"alert_active": False, "cleared_case_ids": []}
        failed_refs = []
        stored_ref = None
        suspension_ids = []
        for case in cases:
            if case["ref_object_type"] == "audit_anchors":
                row = db.execute(
                    "SELECT status FROM audit_anchors "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, case["ref_object_id"])).fetchone()
                if row is None:
                    continue
                if row["status"] in ("FAILED", "RETRY_EXHAUSTED"):
                    failed_refs.append(int(case["ref_object_id"]))
                elif row["status"] == "STORED":
                    stored_ref = max(stored_ref or 0,
                                     int(case["ref_object_id"]))
            elif case["ref_object_type"] == "anchor_triggers":
                suspension_ids.append(int(case["ref_object_id"]))
        if failed_refs:
            base = max(failed_refs)
            success = db.execute(
                """SELECT id FROM audit_anchors WHERE tenant_id=?
                   AND status='STORED' AND id>? ORDER BY id LIMIT 1""",
                (TENANT_ID, base)).fetchone()
            success_id = int(success["id"]) if success else None
        elif stored_ref is not None:
            success_id = stored_ref
        else:
            success_id = None
        if success_id is None:
            return {"alert_active": True, "cleared_case_ids": []}
        verify_trigger_id = None
        triggers = db.execute(
            """SELECT * FROM anchor_triggers WHERE tenant_id=?
               AND trigger_kind='VERIFICATION'
               AND process_status='PROCESSED' ORDER BY id DESC
               LIMIT 50""", (TENANT_ID,)).fetchall()
        for trigger in triggers:
            summary = _loads(trigger["result_summary"]) or {}
            if summary.get("result") != "OK":
                continue
            if int(summary.get("verified_stored_anchor_id") or 0) \
                    < success_id:
                continue
            if suspension_ids and int(trigger["id"]) <= max(
                    suspension_ids):
                continue
            verify_trigger_id = int(trigger["id"])
            break
        if verify_trigger_id is None:
            return {"alert_active": True, "cleared_case_ids": []}
        basis = (f"anchor success #{success_id} + section 17.2 "
                 f"verification OK (trigger #{verify_trigger_id})")
        cleared = []
        for case in cases:
            row = get(db, "operation_cases", int(case["id"]), lock=True)
            if row["status"] == "OPEN":
                update(db, actor, "operation_cases", row,
                       {"status": "IN_PROGRESS"})
                row = get(db, "operation_cases", int(case["id"]),
                          lock=True)
            update(db, actor, "operation_cases", row,
                   {"status": "RESOLVED", "closure_basis": basis})
            audit106(db, actor, "g106.anchors.alert_cleared",
                     "operation_cases", int(case["id"]),
                     ref="ANCHOR_FAILURE", note=basis)
            cleared.append(int(case["id"]))
        return {"alert_active": False, "cleared_case_ids": cleared}

    def _anchor_snapshot(db):
        """(last_event_seq, chain_head_hash) from ONE statement over
        ONE row, so the pair can never mix two chain states."""
        row = db.execute(
            "SELECT id, event_hash FROM audit_events "
            "ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return 0, "0" * 64
        return int(row["id"]), row["event_hash"]

    def _anchor_active_channel(db):
        row = db.execute(
            """SELECT channel FROM audit_anchors WHERE tenant_id=?
               AND status='STORED' ORDER BY id DESC LIMIT 1""",
            (TENANT_ID,)).fetchone()
        return row["channel"] if row else "main"

    def _anchor_checkpoint_object(*, seq, head_hash, snapshot_at,
                                  request_id, trigger_kind, channel):
        return {
            "kind": "CHECKPOINT", "chain_id": _anchor_chain_id(),
            "seq": seq, "hash": head_hash,
            "snapshot_at": snapshot_at.strftime("%Y-%m-%d %H:%M:%S"),
            "request_id": request_id, "trigger_kind": trigger_kind,
            "environment_id": _deployment_id(), "channel": channel}

    def _anchor_key(channel, seq, request_id):
        return (f"{channel}/{_anchor_chain_id()}/{seq:012d}-"
                f"{request_id}.json")

    def _anchor_finish_attempt(db, actor, attempt, status, error=None):
        row = get(db, "job_executions", int(attempt["id"]), lock=True)
        changes = {"status": status,
                   "finished_at": datetime.utcnow().strftime(
                       "%Y-%m-%d %H:%M:%S.%f")}
        if error:
            changes["error_detail"] = error[:500]
        update(db, actor, "job_executions", row, changes)

    def _anchor_store_body(key, body):
        """PUT a checkpoint body; a 409 whose existing bytes equal
        ours is an earlier success whose response was lost."""
        status, _raw = _anchor_put(key, body)
        if status == 201:
            return True, status
        if status == 409:
            got_status, got = _anchor_get(key)
            if got_status == 200 and got == body:
                return True, status
        return False, status

    def _anchor_finalize(db, actor, anchor_id, attempt, *, stored,
                         put_status, key):
        row = get(db, "audit_anchors", anchor_id, lock=True)
        if stored:
            db.execute(
                """UPDATE audit_anchors SET status='STORED',
                   anchor_storage_ref=?, anchored_at=UTC_TIMESTAMP(),
                   next_retry_at=NULL, version=version+1,
                   updated_at=UTC_TIMESTAMP()
                   WHERE tenant_id=? AND id=?""",
                (key, TENANT_ID, anchor_id))
            _anchor_finish_attempt(db, actor, attempt, "SUCCEEDED")
            audit106(db, actor, "g106.anchors.stored", "audit_anchors",
                     anchor_id, ref=row["anchor_request_id"])
            _anchor_evaluate_alert(db, actor)
        else:
            reason = (f"anchor store write failed "
                      f"(PUT status {put_status})")
            attempt_no = int(row["attempt_no"])
            if attempt_no >= ANCHOR_MAX_ATTEMPTS:
                db.execute(
                    """UPDATE audit_anchors SET
                       status='RETRY_EXHAUSTED', failure_reason=?,
                       next_retry_at=NULL, version=version+1,
                       updated_at=UTC_TIMESTAMP()
                       WHERE tenant_id=? AND id=?""",
                    (reason, TENANT_ID, anchor_id))
            else:
                db.execute(
                    """UPDATE audit_anchors SET status='FAILED',
                       failure_reason=?,
                       next_retry_at=UTC_TIMESTAMP() + INTERVAL ?
                       SECOND, version=version+1,
                       updated_at=UTC_TIMESTAMP()
                       WHERE tenant_id=? AND id=?""",
                    (reason, _anchor_retry_delay(attempt_no),
                     TENANT_ID, anchor_id))
            _anchor_finish_attempt(db, actor, attempt, "FAILED",
                                   error=reason)
            audit106(db, actor, "g106.anchors.failed", "audit_anchors",
                     anchor_id, ref=row["anchor_request_id"],
                     note=reason)
            ensure_case(
                db, actor, code_base=f"AF-{anchor_id}",
                case_type="ANCHOR_FAILURE", ref_type="audit_anchors",
                ref_id=anchor_id, owner=actor.user_id, due=None,
                impact=case_default_impact("ANCHOR_FAILURE"))
        return present(get(db, "audit_anchors", anchor_id))

    def _anchor_execute(actor, *, anchor_request_id, trigger_kind,
                        channel):
        """One anchoring run: idempotency, suspension gate, mandatory
        pre-anchor verification, single-statement snapshot, create-
        only store write, outcome recording. Returns the presented
        anchor row."""
        def phase1(db):
            existing = db.execute(
                """SELECT * FROM audit_anchors WHERE tenant_id=?
                   AND anchor_request_id=?""",
                (TENANT_ID, anchor_request_id)).fetchone()
            if existing is not None:
                return ("existing", present(existing))
            if _anchor_pending_suspension(db) is not None:
                conflict("E-ANCHOR-SUSPENDED: anchoring is suspended "
                         "pending operational handling and executive "
                         "confirmation")
            core = _anchor_verify_core(db)
            if core["result"] == "ANOMALY":
                # The suspension record must COMMIT before the 409
                # is raised (write() rolls back on exception), so it
                # is returned as an outcome and raised by the caller.
                trigger_id = _anchor_suspend(db, actor, core)
                return ("anomaly", trigger_id, core)
            seq, head_hash = _anchor_snapshot(db)
            snapshot_at = datetime.utcnow()
            db.execute(
                """INSERT INTO audit_anchors
                   (tenant_id, chain_id, anchor_request_id,
                    last_event_seq, chain_head_hash, snapshot_at,
                    anchored_at, environment_id, anchor_storage_ref,
                    trigger_kind, status, failure_reason, attempt_no,
                    next_retry_at, channel, version, created_at,
                    updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?,
                           'PENDING', NULL, 1, NULL, ?, 1,
                           UTC_TIMESTAMP(), UTC_TIMESTAMP())""",
                (TENANT_ID, _anchor_chain_id(), anchor_request_id,
                 seq, head_hash, snapshot_at, _deployment_id(),
                 trigger_kind, channel))
            anchor_id = int(db.execute(
                "SELECT LAST_INSERT_ID() AS id").fetchone()["id"])
            attempt = create_attempt(
                db, actor, job_kind="ANCHOR", job_ref=str(anchor_id),
                idempotency_key=f"anchor:{anchor_request_id}")
            audit106(db, actor, "g106.anchors.run", "audit_anchors",
                     anchor_id, ref=anchor_request_id,
                     note={"pre_anchor_verification": core["result"],
                           "trigger_kind": trigger_kind,
                           "channel": channel})
            return ("created", anchor_id, seq, head_hash, snapshot_at,
                    attempt)

        outcome = write(phase1)
        if outcome[0] == "existing":
            return outcome[1]
        if outcome[0] == "anomaly":
            conflict("E-ANCHOR-SUSPENDED: pre-anchor verification "
                     f"found {outcome[2]['anomaly_code']}; suspension "
                     f"trigger {outcome[1]}")
        _, anchor_id, seq, head_hash, snapshot_at, attempt = outcome
        obj = _anchor_checkpoint_object(
            seq=seq, head_hash=head_hash, snapshot_at=snapshot_at,
            request_id=anchor_request_id, trigger_kind=trigger_kind,
            channel=channel)
        key = _anchor_key(channel, seq, anchor_request_id)
        body = json.dumps(obj, ensure_ascii=False,
                          sort_keys=True).encode("utf-8")
        stored, put_status = _anchor_store_body(key, body)

        def phase3(db):
            return _anchor_finalize(
                db, actor, anchor_id, attempt, stored=stored,
                put_status=put_status, key=key)
        return write(phase3)

    def _anchor_resend(actor, anchor_id):
        """Retry = resend of the SAME request: same (seq, hash)
        target, same store key, attempt_no advanced. A supplementary
        anchor at the current head is a different record (new
        request), never this path."""
        def phase1(db):
            row = get(db, "audit_anchors", anchor_id, lock=True)
            if row["status"] == "RETRY_EXHAUSTED":
                conflict("E-ANCHOR-EXHAUSTED: this anchor request "
                         "has exhausted its retry budget")
            if row["status"] != "FAILED":
                conflict("E-ANCHOR-STATE: only a FAILED anchor can "
                         "be resent")
            if _anchor_pending_suspension(db) is not None:
                conflict("E-ANCHOR-SUSPENDED: anchoring is suspended "
                         "pending operational handling and executive "
                         "confirmation")
            db.execute(
                """UPDATE audit_anchors SET attempt_no=attempt_no+1,
                   status='PENDING', version=version+1,
                   updated_at=UTC_TIMESTAMP()
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, anchor_id))
            attempt = create_attempt(
                db, actor, job_kind="ANCHOR", job_ref=str(anchor_id),
                idempotency_key=f"anchor:{row['anchor_request_id']}")
            audit106(db, actor, "g106.anchors.retry", "audit_anchors",
                     anchor_id, ref=row["anchor_request_id"])
            return row, attempt

        row, attempt = write(phase1)
        obj = _anchor_checkpoint_object(
            seq=int(row["last_event_seq"]),
            head_hash=row["chain_head_hash"],
            snapshot_at=row["snapshot_at"],
            request_id=row["anchor_request_id"],
            trigger_kind=row["trigger_kind"], channel=row["channel"])
        key = _anchor_key(row["channel"], int(row["last_event_seq"]),
                          row["anchor_request_id"])
        body = json.dumps(obj, ensure_ascii=False,
                          sort_keys=True).encode("utf-8")
        stored, put_status = _anchor_store_body(key, body)

        def phase3(db):
            return _anchor_finalize(
                db, actor, anchor_id, attempt, stored=stored,
                put_status=put_status, key=key)
        return write(phase3)

    def _anchor_record_verification(actor):
        """Run section 17.2 verification, persist it as a VERIFICATION
        trigger, suspend on anomaly, evaluate alert clearing on OK."""
        def operation(db):
            core = _anchor_verify_core(db)
            stored_max = db.execute(
                """SELECT COALESCE(MAX(id), 0) AS m FROM audit_anchors
                   WHERE tenant_id=? AND status='STORED'""",
                (TENANT_ID,)).fetchone()["m"]
            core["verified_stored_anchor_id"] = int(stored_max)
            trigger_id = _anchor_insert_trigger(
                db, kind="VERIFICATION", target_ref=_anchor_chain_id(),
                key=f"verify:{uuid.uuid4().hex}", status="PROCESSED",
                summary=core)
            audit106(db, actor, "g106.anchors.verify",
                     "anchor_triggers", trigger_id, ref=core["result"])
            if core["result"] == "ANOMALY":
                core["suspension_trigger_id"] = _anchor_suspend(
                    db, actor, core)
            core["alert"] = (
                _anchor_evaluate_alert(db, actor)
                if core["result"] == "OK"
                else _anchor_alert_state(db))
            core["verification_trigger_id"] = trigger_id
            return core
        return write(operation)

    @router.post("/anchors/run", status_code=201,
                 dependencies=[Depends(g106_write)])
    def anchor_run(payload: dict, actor=Depends(require_actor)):
        values = body_of(payload, ("anchor_request_id", "trigger_kind",
                                   "channel"),
                         required=("anchor_request_id", "trigger_kind"))
        request_id = values["anchor_request_id"]
        if not isinstance(request_id, str) \
                or not _ANCHOR_REQUEST_RE.match(request_id):
            invalid("E-ANCHOR-REQUEST: anchor_request_id must be "
                    "1-120 chars of [A-Za-z0-9._-]")
        if values["trigger_kind"] not in ANCHOR_RUN_KINDS:
            invalid("E-ANCHOR-REQUEST: trigger_kind must be one of "
                    + ", ".join(ANCHOR_RUN_KINDS))
        channel = values.get("channel")
        if channel is not None and (
                not isinstance(channel, str)
                or not _ANCHOR_CHANNEL_RE.match(channel)):
            invalid("E-ANCHOR-REQUEST: channel name is invalid")

        def resolve_channel(db):
            return channel or _anchor_active_channel(db)
        chosen = write(resolve_channel)
        return _anchor_execute(
            actor, anchor_request_id=request_id,
            trigger_kind=values["trigger_kind"], channel=chosen)

    @router.post("/anchors/process-due",
                 dependencies=[Depends(g106_write)])
    def anchor_process_due(actor=Depends(require_actor)):
        def due(db):
            return db.execute(
                """SELECT id FROM audit_anchors WHERE tenant_id=?
                   AND status='FAILED' AND next_retry_at IS NOT NULL
                   AND next_retry_at <= UTC_TIMESTAMP() ORDER BY id""",
                (TENANT_ID,)).fetchall()
        processed = []
        for row in write(due):
            try:
                _anchor_resend(actor, int(row["id"]))
                processed.append(int(row["id"]))
            except HTTPException:
                continue
        return {"processed": len(processed), "anchor_ids": processed}

    @router.post("/anchors/verify", dependencies=[Depends(g106_write)])
    def anchor_verify(actor=Depends(require_actor)):
        return _anchor_record_verification(actor)

    @router.get("/anchors/status", dependencies=[Depends(g106_read)])
    def anchor_status(actor=Depends(require_actor)):
        def operation(db):
            core = _anchor_verify_core(db)
            last_seq = core.get("external_highest_seq")
            current_max = int(core.get("current_max_seq") or 0)
            return {
                "chain_id": _anchor_chain_id(),
                "active_channel": _anchor_active_channel(db),
                "last_checkpoint_seq": last_seq,
                "last_checkpoint_hash":
                    core.get("external_highest_hash"),
                "last_checkpoint_channel":
                    core.get("external_highest_channel"),
                "current_max_seq": current_max,
                "unanchored_tail_events": (
                    current_max - last_seq
                    if last_seq is not None else current_max),
                "verification_result": core["result"],
                "alert": _anchor_alert_state(db),
                "suspended": _anchor_pending_suspension(db)
                is not None,
                "detection_limit": {
                    "guaranteed_range": (
                        "events up to the last external checkpoint "
                        "(the anchored range)"),
                    "unanchored_tail_guaranteed": False,
                    "exposure_window": (
                        "锚定間隔＝露出窓: events after the last "
                        "checkpoint (the unanchored tail) are outside "
                        "the detection guarantee"),
                },
            }
        return write(operation)

    @router.post("/anchors/triggers", status_code=201,
                 dependencies=[Depends(g106_write)])
    def anchor_trigger_create(payload: dict,
                              actor=Depends(require_actor)):
        values = body_of(payload, ("trigger_kind", "target_ref",
                                   "idempotency_key"),
                         required=("trigger_kind", "idempotency_key"))
        kind = values["trigger_kind"]
        if kind not in ANCHOR_RUN_KINDS + ("VERIFICATION",):
            invalid("E-ANCHOR-REQUEST: trigger_kind cannot be "
                    "registered manually")
        key = _check_str(values["idempotency_key"],
                         "idempotency_key", 200)

        def operation(db):
            existing = db.execute(
                """SELECT * FROM anchor_triggers WHERE tenant_id=?
                   AND idempotency_key=?""",
                (TENANT_ID, key)).fetchone()
            if existing is not None:
                return present(existing)
            trigger_id = _anchor_insert_trigger(
                db, kind=kind, target_ref=values.get("target_ref"),
                key=key, status="PENDING")
            audit106(db, actor, "g106.anchors.trigger_created",
                     "anchor_triggers", trigger_id, ref=kind)
            return present(get(db, "anchor_triggers", trigger_id))
        return write(operation)

    @router.get("/anchors/triggers", dependencies=[Depends(g106_read)])
    def anchor_trigger_list(kind: str = None, status: str = None,
                            actor=Depends(require_actor)):
        def operation(db):
            sql = "SELECT * FROM anchor_triggers WHERE tenant_id=?"
            args = [TENANT_ID]
            if kind is not None:
                sql += " AND trigger_kind=?"
                args.append(kind)
            if status is not None:
                sql += " AND process_status=?"
                args.append(status)
            rows = db.execute(sql + " ORDER BY id",
                              tuple(args)).fetchall()
            return [present(row) for row in rows]
        return write(operation)

    @router.post("/anchors/triggers/{trigger_id}/process",
                 dependencies=[Depends(g106_write)])
    def anchor_trigger_process(trigger_id: int,
                               actor=Depends(require_actor)):
        def claim(db):
            row = get(db, "anchor_triggers", trigger_id, lock=True)
            if row["process_status"] != "PENDING":
                conflict("E-ANCHOR-STATE: trigger already processed")
            return row
        row = write(claim)
        if row["trigger_kind"] == "VERIFICATION":
            core = _anchor_record_verification(actor)
            summary = {"status": core["result"],
                       "verification_trigger_id":
                           core["verification_trigger_id"]}
        else:
            request_id = "trig-" + _sha256(
                row["idempotency_key"])[:24]

            def active(db):
                return _anchor_active_channel(db)
            result = _anchor_execute(
                actor, anchor_request_id=request_id,
                trigger_kind=row["trigger_kind"],
                channel=write(active))
            summary = {"status": result["status"],
                       "anchor_id": result["id"],
                       "anchor_request_id": request_id}

        def finish(db):
            db.execute(
                """UPDATE anchor_triggers SET
                   process_status='PROCESSED', result_summary=?,
                   processed_at=UTC_TIMESTAMP() WHERE tenant_id=?
                   AND id=?""",
                (_canonical(summary), TENANT_ID, trigger_id))
            audit106(db, actor, "g106.anchors.trigger_processed",
                     "anchor_triggers", trigger_id,
                     ref=row["trigger_kind"])
            return present(get(db, "anchor_triggers", trigger_id))
        return write(finish)

    @router.post("/anchors/suspensions/{trigger_id}/confirm",
                 dependencies=[Depends(executive)])
    def anchor_suspension_confirm(trigger_id: int, payload: dict,
                                  actor=Depends(require_actor)):
        values = body_of(payload, ("note",), required=())
        note = values.get("note")
        if note is not None:
            _check_str(note, "note", 300)

        def operation(db):
            row = get(db, "anchor_triggers", trigger_id, lock=True)
            if row["trigger_kind"] != "SUSPENSION":
                conflict("E-ANCHOR-STATE: not a suspension record")
            if row["process_status"] != "PENDING":
                conflict("E-ANCHOR-STATE: suspension already handled")
            db.execute(
                """UPDATE anchor_triggers SET
                   process_status='PROCESSED', result_summary=?,
                   processed_at=UTC_TIMESTAMP() WHERE tenant_id=?
                   AND id=?""",
                (_canonical({"confirmed_by": actor.user_id,
                             "note": note}), TENANT_ID, trigger_id))
            audit106(db, actor, "g106.anchors.suspension_confirmed",
                     "anchor_triggers", trigger_id, note=note)
            return present(get(db, "anchor_triggers", trigger_id))
        return write(operation)

    @router.post("/anchors/channel-switch",
                 dependencies=[Depends(executive)])
    def anchor_channel_switch(payload: dict,
                              actor=Depends(require_actor)):
        values = body_of(payload, ("new_channel", "anchor_request_id"),
                         required=("new_channel",
                                   "anchor_request_id"))
        new_channel = values["new_channel"]
        request_id = values["anchor_request_id"]
        if not isinstance(new_channel, str) \
                or not _ANCHOR_CHANNEL_RE.match(new_channel):
            invalid("E-ANCHOR-REQUEST: new_channel name is invalid")
        if not isinstance(request_id, str) \
                or not _ANCHOR_REQUEST_RE.match(request_id):
            invalid("E-ANCHOR-REQUEST: anchor_request_id must be "
                    "1-120 chars of [A-Za-z0-9._-]")

        def phase1(db):
            if _anchor_pending_suspension(db) is not None:
                conflict("E-ANCHOR-SUSPENDED: anchoring is suspended "
                         "pending operational handling and executive "
                         "confirmation")
            core = _anchor_verify_core(db)
            if core["result"] == "ANOMALY":
                trigger_id = _anchor_suspend(db, actor, core)
                return ("anomaly", trigger_id, core)
            if core["result"] != "OK":
                invalid("E-ANCHOR-CHANNEL: no trusted checkpoint "
                        "exists to carry into the new channel")
            old_channel = _anchor_active_channel(db)
            if new_channel == old_channel:
                invalid("E-ANCHOR-CHANNEL: new_channel is already "
                        "the active channel")
            on_old = [c for c in core["checkpoints"]
                      if c["channel"] == old_channel]
            if not on_old:
                invalid("E-ANCHOR-CHANNEL: the active channel holds "
                        "no checkpoint to carry over")
            highest_old = max(on_old, key=lambda c: c["seq"])
            full = [c for c in _anchor_candidates()
                    if c["key"] == highest_old["key"]]
            return ("ok", old_channel, full[0] if full else highest_old)
        switch_outcome = write(phase1)
        if switch_outcome[0] == "anomaly":
            conflict("E-ANCHOR-SUSPENDED: pre-switch verification "
                     f"found {switch_outcome[2]['anomaly_code']}; "
                     f"suspension trigger {switch_outcome[1]}")
        _, old_channel, old_cp = switch_outcome

        genesis = {
            "kind": "CHANNEL_GENESIS", "chain_id": _anchor_chain_id(),
            "channel": new_channel, "previous_channel": old_channel,
            "checkpoint": {"seq": old_cp["seq"], "hash": old_cp["hash"],
                           "channel": old_channel},
            "request_id": request_id,
            "environment_id": _deployment_id(),
            "snapshot_at": datetime.utcnow().strftime(
                "%Y-%m-%d %H:%M:%S")}
        genesis_key = (f"{new_channel}/{_anchor_chain_id()}/"
                       f"genesis-{old_cp['seq']:012d}-"
                       f"{request_id}.json")
        genesis_body = json.dumps(genesis, ensure_ascii=False,
                                  sort_keys=True).encode("utf-8")
        stored, put_status = _anchor_store_body(genesis_key,
                                                genesis_body)
        if not stored:
            raise HTTPException(
                502, f"E-ANCHOR-STORE: genesis write to the new "
                     f"channel failed (PUT status {put_status})")
        first = _anchor_execute(
            actor, anchor_request_id=request_id,
            trigger_kind="MANUAL", channel=new_channel)

        def phase4(db):
            core = _anchor_verify_core(db)
            if core["result"] != "OK" \
                    or core.get("external_highest_channel") \
                    != new_channel:
                _anchor_insert_trigger(
                    db, kind="CHANNEL_SWITCH",
                    target_ref=_anchor_chain_id(),
                    key=f"switch:{request_id}", status="FAILED",
                    summary={"from_channel": old_channel,
                             "to_channel": new_channel,
                             "genesis_key": genesis_key,
                             "verification": core["result"]})
                conflict("E-ANCHOR-CHANNEL: first checkpoint on the "
                         "new channel did not verify; switch not "
                         "confirmed")
            trigger_id = _anchor_insert_trigger(
                db, kind="CHANNEL_SWITCH",
                target_ref=_anchor_chain_id(),
                key=f"switch:{request_id}", status="PROCESSED",
                summary={"from_channel": old_channel,
                         "to_channel": new_channel,
                         "genesis_key": genesis_key,
                         "first_anchor_id": first["id"]})
            audit106(db, actor, "g106.anchors.channel_switch",
                     "anchor_triggers", trigger_id,
                     ref=f"{old_channel}->{new_channel}")
            return {"genesis_key": genesis_key,
                    "from_channel": old_channel,
                    "to_channel": new_channel,
                    "first_checkpoint": first,
                    "verification": core["result"]}
        return write(phase4)

    @router.get("/anchors", dependencies=[Depends(g106_read)])
    def anchor_list(actor=Depends(require_actor)):
        def operation(db):
            rows = db.execute(
                """SELECT * FROM audit_anchors WHERE tenant_id=?
                   ORDER BY id""", (TENANT_ID,)).fetchall()
            return [present(row) for row in rows]
        return write(operation)

    @router.get("/anchors/{anchor_id}",
                dependencies=[Depends(g106_read)])
    def anchor_get(anchor_id: int, actor=Depends(require_actor)):
        def operation(db):
            return present(get(db, "audit_anchors", anchor_id))
        return write(operation)

    @router.post("/anchors/{anchor_id}/retry",
                 dependencies=[Depends(g106_write)])
    def anchor_retry(anchor_id: int, actor=Depends(require_actor)):
        return _anchor_resend(actor, anchor_id)

    app.include_router(router)
