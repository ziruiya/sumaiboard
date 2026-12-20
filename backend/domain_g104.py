"""G1-04 statutory document, delivery, consent, explanation, conclusion,
statutory book, report, complaint, receipt, and reconciliation services.

Implements S2-S6 (Batch B) and S7-S13 (Batch C):
S7 (explanations, exemptions, readiness/compliance criteria, change
determinations, historical explanations), S8 (conclusion events, conclusion
duty criteria, historical conclusion acceptance), S9 (fiscal years, statutory
book entries, carryover, closures, gap dispositions), S10 (report periods,
report validity/completeness criteria, report exemptions), S11 (complaint
classification, append-only actions, case links, report set, gate, legacy
migration), S12 (external document receipts), and S13 (obligation
reconciliation).
"""

import calendar
import hashlib
import hmac
import json
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException
from pymysql.err import IntegrityError, OperationalError

from backend.deployment_context import deployment_tenant_id
from backend.pdf_export import build_pdf_isolated

TENANT_ID = deployment_tenant_id()
router = APIRouter(prefix="/api/rental/g104")

NORMALIZED_ROLES = {
    "executive": "executive", "administrator": "executive",
    "hq_staff": "hq_finance", "finance": "hq_finance",
    "store_manager": "manager", "advisor": "advisor", "hr": "hr",
    "owner": "owner",
}

DUTY_KINDS = {
    "EXPLANATION", "EXPLANATION_CHANGE", "CONCLUSION_DOC", "BOOK", "REPORT",
}
APPLICABILITY_CONCLUSIONS = {
    "APPLICABLE", "NOT_APPLICABLE", "HISTORICAL_UNKNOWN", "CURRENT_DUE",
    "FULL", "DELTA", "NONE",
}
LQ_STATUSES = {"CONFIRMED", "PROVISIONAL", "UNRESOLVED"}

EXPLANATION_METHODS = {"IN_PERSON", "IT_REMOTE", "PHONE"}
EXPLANATION_OUTCOMES = {"COMPLETED", "INCOMPLETE", "FAILED"}
IT_REMOTE_REQUIRED_CONDITIONS = (
    "bidirectional_av",
    "materials_confirmable",
    "materials_sent_beforehand",
    "environment_checked",
    "recovery_procedure",
)
REPORT_PHONE_REQUIRED_CONDITIONS = (
    "identity_verified",
    "materials_delivered",
    "qa_possible",
    "understanding",
)
# Act 14(1) and Rule 35. The IDs are independent of template and baseline items.
CONCLUSION_STATUTORY_ITEMS_V1 = (
    "rental_housing", "management_method", "contract_period", "remuneration",
    "renewal_termination", "manager_registration", "management_services",
    "subcontracting", "liability", "owner_reporting", "tenant_notification",
)
EXEMPTION_END_KINDS = {"EXPIRY_NATURAL", "FUTURE_REVOCATION", "ORIGINAL_ERROR"}
CHANGE_MODES = {"FULL", "DELTA", "NONE"}
# applicability_determinations.conclusion is VARCHAR(24); map >24-char
# historical intake states cleanly while preserving full names in basis JSON.
HISTORICAL_EXPLANATION_STATUSES = {
    "HISTORY_COMPLETED_WITH_EVIDENCE",
    "HISTORY_COMPLETED_UNVERIFIED",
    "HISTORY_UNKNOWN",
    "NOT_APPLICABLE_CONFIRMED",
}
HISTORICAL_STATUS_TO_DB = {
    "HISTORY_COMPLETED_WITH_EVIDENCE": "HIST_WITH_EVIDENCE",
    "HISTORY_COMPLETED_UNVERIFIED": "HIST_UNVERIFIED",
    "HISTORY_UNKNOWN": "HISTORY_UNKNOWN",
    "NOT_APPLICABLE_CONFIRMED": "NOT_APPLICABLE_CONFIRMED",
}
DB_TO_HISTORICAL_STATUS = {v: k for k, v in HISTORICAL_STATUS_TO_DB.items()}
CONCLUSION_EVENT_KINDS = {"INITIAL", "RENEWAL", "CHANGE", "EXPIRY", "TERMINATION"}
CONCLUSION_END_EVENT_KINDS = {"EXPIRY", "TERMINATION"}
CONCLUSION_EVENT_SOURCES = {
    "SYSTEM", "MANUAL", "MIGRATION", "EXTERNAL_REGISTERED",
}
CONCLUSION_FACT_PRECISIONS = {"DATETIME", "DATE"}
BOOK_ENTRY_KINDS = {"ORIGINAL", "CHANGE", "CORRECTION", "SUPPLEMENT"}
COMPLAINT_CLASSES = {"STATUTORY_TENANT", "OTHER_SERVICE", "UNCLASSIFIED"}
COMPLAINT_ACTION_TYPES = {
    "RECEIVED", "CONTACT", "INVESTIGATION", "RESPONSE",
    "RESOLVED", "REOPENED", "CORRECTION",
}
RECEIPT_SUBJECT_TYPES = {"LEASE", "MANAGEMENT_CONTRACT", "DOCUMENT_INSTANCE"}

LEGAL_CLASS_BY_DOCUMENT_TYPE = {
    "EXPLANATION_INITIAL": "STATUTORY_EXPLANATION",
    "EXPLANATION_CHANGE": "STATUTORY_EXPLANATION",
    "CONCLUSION_INITIAL": "STATUTORY_CONCLUSION",
    "CONCLUSION_CHANGE": "STATUTORY_CONCLUSION",
    "PERIODIC_REPORT": "STATUTORY_REPORT",
    "FINAL_REPORT": "STATUTORY_REPORT",
    "SETTLEMENT_STATEMENT": "FINANCIAL_STATEMENT",
    "REMITTANCE_DETAIL": "FINANCIAL_STATEMENT",
    "ANNUAL_SUMMARY": "FINANCIAL_STATEMENT",
    "OPERATIONAL": "OPERATIONAL",
    # G1-05 B6 section 18.3 registration (PATCH-04-01/04-03): the four
    # G1-05 document types enter the G1-04 type registry here.
    "RENEWAL_NOTICE": "OPERATIONAL",
    "RENEWAL_NOTICE_LEASE": "OPERATIONAL",
    "DUNNING_REMINDER": "OPERATIONAL",
    "DUNNING_DEMAND": "OPERATIONAL",
    "DEPOSIT_SETTLEMENT": "FINANCIAL_STATEMENT",
}
STATUTORY_DOCUMENT_TYPES = tuple(
    doc_type for doc_type, legal_cls in LEGAL_CLASS_BY_DOCUMENT_TYPE.items()
    if legal_cls.startswith("STATUTORY_")
)
LEGAL_CLASSES = set(LEGAL_CLASS_BY_DOCUMENT_TYPE.values())
FINANCIAL_03_DOCUMENT_TYPES = {
    "SETTLEMENT_STATEMENT", "REMITTANCE_DETAIL", "ANNUAL_SUMMARY",
}

APPLICABILITY_MODES = {None, "FULL", "DELTA"}
LEGAL_APPLICABILITY_VALUES = {"STATUTORY", "VOLUNTARY_EQUIVALENT"}
SOURCE_FACT_TYPES = {"案", "確定", "実績", "DRAFT", "CONFIRMED", "ACTUAL"}
DRAFT_FACT_TYPES = {"案", "DRAFT"}
VALUE_STATES = {"SET", "NOT_AGREED", "NOT_APPLICABLE", "UNKNOWN"}
VALID_VALUE_STATES = {"SET", "NOT_AGREED", "NOT_APPLICABLE"}

ELECTRONIC_METHODS = {"EMAIL_SEND", "PORTAL_POST", "PORTAL_VIEW", "MEDIA"}
PAPER_METHODS = {"HAND", "PAPER_MAIL"}
DISABLED_PORTAL_METHODS = {"PORTAL_POST", "PORTAL_VIEW"}
ALL_DELIVERY_METHODS = ELECTRONIC_METHODS | PAPER_METHODS

INITIAL_DELIVERY_EVENTS = {
    "RECORD_COMPLETED", "VIEW_AVAILABLE", "DELIVERED_BASIS", "DISPATCHED",
}
# RW-1 M-03: events that *constitute* delivery completion. A SYSTEM_EXECUTED
# attempt must never be born with one of these attached by the caller: the
# system performs no actual sending, so completion facts may only be
# appended afterwards as separately recorded events (or via the honest
# MANUAL_REGISTERED path), never manufactured by the execute request.
COMPLETION_INITIAL_EVENTS = {
    "RECORD_COMPLETED", "DELIVERED_BASIS", "VIEW_AVAILABLE",
    "RECEIPT_CONFIRMED",
}
DELIVERY_EVENT_TYPES = {
    "DISPATCHED", "RECORD_COMPLETED", "VIEW_AVAILABLE", "VIEWED",
    "RECEIPT_CONFIRMED", "DELIVERED_BASIS", "FAILED", "BOUNCED",
    "CANCELLED", "CORRECTION", "UNKNOWN_RESULT",
}
LEGALITY_ASSESSMENTS = {"LEGAL", "ILLEGAL_RECORDED", "UNVERIFIED"}

# ---------------------------------------------------------------------------
# RW-3 trusted fact model (spec supplement SUMAIBOARD-G1-04-FACT-MODEL-
# FREEZE-20261207, items 1-4).
#
# (1) Delivery executors are registered by the server at startup only.
# This build registers NO production executor: execute is fail-closed for
# every method until a future authorized batch registers a real transport
# executor. Receipts are issued exclusively by the internal executor path
# (_issue_execution_receipt); the public API cannot create a receipt or
# attach one to an event.
DELIVERY_EXECUTORS = {}


def register_delivery_executor(method, executor_id, fn):
    DELIVERY_EXECUTORS[method] = (executor_id, fn)


def _register_startup_executors():
    # RW4-M01: the simulated test executor is NOT part of this package.
    # It lives outside the application (tests/live/g104_test_executor.py)
    # and can enter the process only through this explicit plugin
    # injection point: the dedicated env var G104_TEST_EXECUTOR_PLUGIN
    # must point at the plugin file. Production / sample / verify
    # startup paths never set it, and the production image does not
    # contain the tests tree at all, so the simulated executor is
    # structurally unreachable outside the isolated test stack. The old
    # env-switch + DEPLOYMENT_ID substring gate is deleted, and no
    # application code reads caller-supplied steering fields.
    plugin_path = os.environ.get("G104_TEST_EXECUTOR_PLUGIN", "").strip()
    if not plugin_path:
        return
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "g104_test_executor_plugin", plugin_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(
            f"G104_TEST_EXECUTOR_PLUGIN cannot be loaded: {plugin_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.register_executors(register_delivery_executor)


_register_startup_executors()

# (3) RW3-M01 minimal recipient role mapping. The target contract's
# owner/principal/payee are only a CANDIDATE set; eligibility depends on
# the document's legal class (frozen spec: SS4.1 recipient is the
# entrustor or its registered agent; the SS13/SS14/SS20 explanation,
# conclusion and report duties are owed to the entrustor side, i.e.
# owner/principal; financial statements (SS3.5/SS4.8 remittance and
# settlement documents) are the payee's own payment documents, so the
# payee qualifies within that financial relationship only). Any
# (legal_class, role) pair not listed here is rejected (fail-closed).
RECIPIENT_ROLE_MAP = {
    "STATUTORY_EXPLANATION": ("owner_party_id", "principal_party_id"),
    "STATUTORY_CONCLUSION": ("owner_party_id", "principal_party_id"),
    "STATUTORY_REPORT": ("owner_party_id", "principal_party_id"),
    "FINANCIAL_STATEMENT": (
        "owner_party_id", "principal_party_id", "payee_party_id",
    ),
    "OPERATIONAL": ("owner_party_id", "principal_party_id"),
}

# (2) RW3-M04: baseline items are classified into statutory document
# items (DOCUMENT_ITEM, enforced by the ISSUE gate) and entrusted-business
# implementation items (IMPLEMENTATION_ITEM, the report required set).
BASELINE_ITEM_KINDS = {"IMPLEMENTATION_ITEM", "DOCUMENT_ITEM"}
REPORT_DERIVED_MONEY_KEY = "management.money"
REPORT_DERIVED_COMPLAINTS_KEY = "management.complaints"
CONSENT_SCOPE_TYPES = {"ALL_STATUTORY", "SPECIFIC"}


def invalid(message):
    raise HTTPException(422, message)


def conflict(message):
    raise HTTPException(409, message)


def blocked(blockers):
    raise HTTPException(422, {"blockers": list(blockers)})


def _is_int(value):
    return type(value) is int


def _check_str(value, field, max_len, *, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        invalid(f"{field} が正しくありません")
    return value


def _check_date(value, field):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        invalid(f"{field} の日付が正しくありません")


# STAGE0-M27 semantic categories for dates/instants in this module:
# DATE: statutory DATE fields keep their literal calendar date (no conversion);
#   _as_date() may only be used for DATE-typed values.
# INSTANT: precise ordering comparisons use the UTC axis (_fact_interval /
#   _fact_before, STAGE0-M19 precision intervals). R4-01 (M27 residual):
#   a DATE-precision fact denotes the JST (Asia/Tokyo) natural day, so on
#   the UTC axis its interval is [D-1 15:00Z, D 15:00Z) -- the D-1 naive
#   DATETIME = UTC contract must NOT be extended to statutory DATE day
#   boundaries (GPT R3 ruling, M27 PARTIAL).
# REGISTRATION: DATETIME columns store naive UTC. Server stamps use _now_utc();
#   external strings with an explicit offset are converted to UTC, and a naive
#   string denotes UTC under the declared contract of this API (the API
#   serialises stored instants as naive UTC and clients feed those strings
#   back) -- the meaning is fixed here, never guessed from the environment.
# ATTRIBUTION: a business-fact DATE derived from a stored UTC DATETIME is its
#   JST (Asia/Tokyo) calendar date -- use _jst_date() / _event_fact_date().
def _check_datetime(value, field):
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            invalid(f"{field} の日時が正しくありません")
    else:
        invalid(f"{field} の日時が正しくありません")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _jst_date(value):
    if value is None:
        return None
    if isinstance(value, str):
        if len(value) <= 10:
            return date.fromisoformat(value[:10])
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        value = datetime.fromisoformat(value)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return (value + timedelta(hours=9)).date()
    return value


def _event_fact_date(value, precision):
    if precision == "DATE":
        return _as_date(value)
    return _jst_date(value)


def _ce_fact(row):
    """PATCH-04-09 (G1-05 B1): the stored fact value of a
    conclusion_events row under the three-column form -- fact_date
    for DATE precision, fact_at otherwise (UNKNOWN rows, which are
    never materialised here, carry neither)."""
    if row["fact_precision"] == "DATE":
        return row["fact_date"]
    return row["fact_at"]


def _as_instant(value):
    """A stored DATETIME value as a naive-UTC datetime (the module's
    REGISTRATION contract: DATETIME columns store naive UTC).  A bare
    date denotes its UTC midnight.  None when unparseable."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    return None


def _event_fact_moment(value, precision):
    """The credible precise moment of a conclusion-event fact, or
    None when the fact carries DATE precision only.  A moment is
    never fabricated from a date-precision fact (R6-M21-01-A)."""
    if precision != "DATETIME":
        return None
    return _as_instant(value)


def _party_update_after_fact(db, party_id, fact_date, fact_moment):
    """S3-R6-02 (R7, R7-N04; COV03-M08 residual R6-M21-01-A):
    owner_name_stale time comparison, on one JST-consistent axis.

    * A fact with a credible precise moment (fact_moment) is
      compared by INSTANT: a party-master update recorded after
      that moment voids the current name for the fact; an update
      before it does not.
    * A DATE-precision fact cannot order same-day events, so a
      party-master update on the fact's own JST day is
      conservatively counted as voiding (stale), as is any later
      day.  Audit instants are stored naive-UTC; their JST
      calendar day is derived with _jst_date, the module's
      ATTRIBUTION rule -- never with the storage axis's DATE().
    """
    rows = db.execute(
        "SELECT event_at FROM audit_events "
        "WHERE action='rental.parties.updated' "
        "AND object_type='parties' AND object_id=?",
        (int(party_id),),
    ).fetchall()
    for r in rows:
        instant = _as_instant(r["event_at"])
        if instant is None:
            continue
        if fact_moment is not None:
            if instant > fact_moment:
                return True
        elif _jst_date(instant) >= fact_date:
            return True
    return False


def _book_row_trusted_fact_moment(db, row):
    """The credible precise moment of a stored row's fact: the
    DATETIME-precision fact_at of the conclusion event its lineage
    root is bound to, else None (a DATE-precision event, a declared
    original fact date and a carryover boundary are date-precision
    bases and yield no moment)."""
    root = _book_row_root(db, row)
    ref = root["source_event_ref"] or ""
    concl = re.fullmatch(r"CONCL:([1-9][0-9]{0,18})", ref)
    if concl is None:
        return None
    event = db.execute(
        "SELECT fact_at, fact_date, fact_precision FROM conclusion_events "
        "WHERE tenant_id=? AND id=?",
        (TENANT_ID, int(concl[1])),
    ).fetchone()
    if event is None:
        return None
    return _event_fact_moment(_ce_fact(event), event["fact_precision"])


def _row_records_verified_event(db, row):
    """True when the row verifiably records a real conclusion
    event: its lineage root's ref is CONCL:<id>, the event exists
    and belongs to the row's contract, the bound terms versions
    correspond, and the row's fact date corresponds to the event's
    trusted fact date (the CONCL correspondence of
    _expected_book_facts, without branch/year attribution)."""
    root = _book_row_root(db, row)
    ref = root["source_event_ref"] or ""
    concl = re.fullmatch(r"CONCL:([1-9][0-9]{0,18})", ref)
    if concl is None:
        return False
    event = db.execute(
        "SELECT * FROM conclusion_events WHERE tenant_id=? AND id=?",
        (TENANT_ID, int(concl[1])),
    ).fetchone()
    if event is None:
        return False
    if int(event["contract_id"]) != int(root["management_contract_id"]):
        return False
    ev_terms = event["terms_version_id"]
    row_terms = root["terms_version_id"]
    if (ev_terms is None) != (row_terms is None) or (
            ev_terms is not None and int(ev_terms) != int(row_terms)):
        return False
    trusted = _event_fact_date(_ce_fact(event), event["fact_precision"])
    if trusted is not None and root["original_fact_date"] is not None \
            and _as_date(root["original_fact_date"]) != trusted:
        return False
    return True


def _check_fact_time(value, field):
    if type(value) is date:
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    return _check_datetime(value, field)


def _fact_interval(fact):
    # R5-05-B: a composite fact (the synthetic interval built by
    # _delivery_completion_fact for MEDIA) is already an interval
    # pair on this axis; pass it through unchanged.
    if isinstance(fact, tuple):
        return fact
    # The day is half-open. An exact timestamp is a single instant.
    if isinstance(fact, datetime):
        day = fact.toordinal()
        point = (day, fact.hour, fact.minute, fact.second, fact.microsecond)
        return point, point
    # R4-01: a DATE fact is the JST natural day of that literal date:
    # [D 00:00 JST, D+1 00:00 JST) == [D-1 15:00Z, D 15:00Z) on the UTC
    # axis. Previously the day was placed at UTC midnight, which let an
    # instant early in the JST day (e.g. 2026-11-19T16:00Z = 2026-11-20
    # 01:00 JST) appear strictly before a DATE fact of the same JST day.
    day = fact.toordinal()
    return (day - 1, 15, 0, 0, 0), (day, 15, 0, 0, 0)


def _fact_before(left, right, *, inclusive=False):
    if left is None or right is None:
        return False
    _, upper = _fact_interval(left)
    lower, _ = _fact_interval(right)
    if inclusive or type(left) is date:
        return upper <= lower
    return upper < lower


def _fact_not_after(left, right):
    # R5-05-A (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208,
    # superseding the R4-05 upper<=upper rule): "left not after right"
    # is PROVEN only when the latest instant left can denote does not
    # exceed the EARLIEST instant right can denote
    # (left.upper <= right.lower). Comparing upper <= upper cannot
    # prove an order: a left inside a DATE right's JST day, and two
    # same-day DATE facts, are unprovable and fail closed here. For
    # exact timestamps this is plain <=, so D == E still qualifies.
    if left is None or right is None:
        return False
    _, left_upper = _fact_interval(left)
    right_lower, _ = _fact_interval(right)
    return left_upper <= right_lower


def _now_utc():
    return datetime.utcnow()


def _today_jst():
    return (datetime.utcnow() + timedelta(hours=9)).date()


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def canonical_sha256(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def template_version_content_hash(body_definition, layout_sha256, legal_source_refs, *, legacy=False):
    checklist = body_definition.get("checklist", []) if isinstance(body_definition, dict) else []
    raw = (
        canonical_json(body_definition)
        + (layout_sha256 or "")
        + canonical_json(checklist if checklist is not None else [])
    )
    if not legacy:
        raw += canonical_json(legal_source_refs)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()



# ---------------------------------------------------------------------------
# RW-6 Stage 3 R2 (S3-R1-06/07/08): the SINGLE complaint fact core.
# Both the g104 write paths (nested handlers below) and the legacy
# rental paths (backend/rental.py, which imports these functions)
# derive complaint state and issued-report impacts through here --
# there is no second implementation.
# ---------------------------------------------------------------------------
COMPLAINT_STATE_CHANGING_ACTIONS = {"RESOLVED", "REOPENED"}


def complaint_valid_actions(actions):
    """The valid fact set: CORRECTION rows are not facts themselves,
    and any action a CORRECTION targets is invalidated."""
    corrected_ids = {
        int(a["corrects_action_id"])
        for a in actions
        if a["action_type"] == "CORRECTION"
        and a["corrects_action_id"] is not None
    }
    return [
        a for a in actions
        if int(a["id"]) not in corrected_ids
        and a["action_type"] != "CORRECTION"
    ]


def complaint_action_date(action):
    """The JST calendar date an action fact occurred on, or None when
    its occurrence time is UNKNOWN. The registration time (created_at)
    is NEVER used as a substitute occurrence time (S3-R1-07)."""
    if action["occurred_unknown"] == 1 or action["occurred_at"] is None:
        return None
    return _jst_date(action["occurred_at"])


def derive_complaint_status(actions):
    """Derive (status, latest_action_type, resolved_at,
    latest_state_change_type) from one valid action set.

    Only state-changing actions (RESOLVED / REOPENED) move the derived
    status: an ordinary CONTACT / INVESTIGATION / RESPONSE after a
    RESOLVED never reopens the complaint, and only an explicit
    REOPENED does. resolved_at is the occurred_at of the RESOLVED
    action that currently determines the RESOLVED state (None when
    that action's time is unknown -- the time is not fabricated), so
    status and resolved_at can never contradict each other. Actions
    are ordered by occurrence time; an unknown-time action is ordered
    by its registration sequence, which is the only order known for
    it."""
    valid = complaint_valid_actions(actions)
    if not valid:
        return "OPEN", None, None, None
    ordered = sorted(
        valid,
        key=lambda a: (
            a["occurred_at"] if a["occurred_at"] is not None
            else a["created_at"],
            int(a["id"]),
        ),
    )
    status = "OPEN"
    resolved_at = None
    latest_state_change = None
    for a in ordered:
        if a["action_type"] == "RESOLVED":
            status = "RESOLVED"
            resolved_at = a["occurred_at"]
            latest_state_change = "RESOLVED"
        elif a["action_type"] == "REOPENED":
            status = "OPEN"
            resolved_at = None
            latest_state_change = "REOPENED"
    return status, ordered[-1]["action_type"], resolved_at, latest_state_change


def legacy_virtual_actions(row):
    """S3-R2-05(2): the fact set a pre-actions legacy complaints row
    still carries in its own columns (received_at / status /
    resolved_at / resolution_summary), synthesised WITHOUT writing
    anything. Consumption of a legacy row must never silently read
    'no actions' as OPEN/unresolved when the row itself records a
    resolution; the migrate-actions endpoint remains available to
    materialise these facts, but no consumer depends on it having
    been run."""
    acts = []
    received = row["received_at"]
    acts.append({
        "id": -1, "action_type": "RECEIVED",
        "occurred_at": received, "occurred_unknown": 0,
        "created_at": received if received is not None
        else row["created_at"],
        "corrects_action_id": None,
    })
    resolved_at = row["resolved_at"]
    summary = row["resolution_summary"]
    has_summary = isinstance(summary, str) and bool(summary.strip())
    if resolved_at is not None and (has_summary
                                     or row["status"] in ("RESOLVED",
                                                          "CLOSED")):
        acts.append({
            "id": -2, "action_type": "RESOLVED",
            "occurred_at": resolved_at, "occurred_unknown": 0,
            "created_at": resolved_at, "corrects_action_id": None,
        })
    elif row["status"] in ("RESOLVED", "CLOSED"):
        acts.append({
            "id": -2, "action_type": "RESOLVED",
            "occurred_at": None, "occurred_unknown": 1,
            "created_at": row["created_at"], "corrects_action_id": None,
        })
    return acts


def legacy_materialization_rows(row):
    """S3-R3-05-A: the WRITE-TIME counterpart of
    legacy_virtual_actions. When a legacy row that still carries its
    facts only in its own columns receives its FIRST real action
    append, the virtual facts are materialised as real
    complaint_actions rows inside the SAME transaction, so the
    recorded history can never silently vanish once the action set
    becomes non-empty. Only facts the row itself records are
    materialised: the reception (received_at) and a resolution ONLY
    when resolved_at / a terminal status actually record one. No
    handling time, resolution time or actor is fabricated -- the
    materialised rows carry actor=None and the row's own summary /
    description text."""
    out = []
    for a in legacy_virtual_actions(row):
        if a["action_type"] == "RECEIVED":
            summary = row["description"] or "苦情受付"
        elif a["action_type"] == "RESOLVED":
            summary = (row["resolution_summary"]
                       if isinstance(row["resolution_summary"], str)
                       and row["resolution_summary"].strip()
                       else "解決（旧記録）")
        else:
            continue
        out.append({
            "complaint_id": int(row["id"]),
            "action_type": a["action_type"],
            "occurred_at": a["occurred_at"],
            "occurred_unknown": a["occurred_unknown"],
            "actor": None,
            "summary": summary,
            "evidence_ref": None,
            "corrects_action_id": None,
        })
    return out


def _impact_span_intersects(span, period_start, period_end):
    start, end = span
    if period_start is None or period_end is None:
        return True
    if start is not None and start > period_end:
        return False
    if end is not None and end < period_start:
        return False
    return True


def record_complaint_report_impacts_core(db, tenant_id, complaint_id, *,
                                         impact_key, operation,
                                         contract_ids, spans, write_audit):
    """S3-R1-08 single impact-detection core (D-S3-1 carrier:
    audit_events, approved). A fact change is described by the
    relevance spans of the complaint BEFORE and AFTER the change
    (each span is (occurrence_date, resolution_date); either end may
    be None -- unknown occurrence or still unresolved -- in which
    case the span is open on that side) plus the span of the changed
    action fact itself. Every ISSUED report of an affected contract
    whose period intersects any span gains one persistent
    CORRECTION_CANDIDATE disposition. The disposition's identity is
    (report instance, impact_key): impact_key is unique per distinct
    fact change, so a genuine retry of the same change is idempotent
    while two distinct changes are never merged. Issued reports are
    never modified; impacts are append-only audit facts in the same
    transaction as the change itself. Returns newly recorded count.
    """
    targets = {int(c) for c in contract_ids if c is not None}
    if not targets:
        return 0
    seen = set()
    for row in db.execute(
        """SELECT reason FROM audit_events
           WHERE action='g104.complaints.report_impact'
             AND object_type='complaints' AND object_id=?""",
        (complaint_id,),
    ).fetchall():
        try:
            detail = _parse_json(row["reason"], {})
            note = _parse_json(detail.get("note"), {}) \
                if isinstance(detail, dict) else {}
        except ValueError:
            continue
        if isinstance(note, dict) and note.get("instance_id") is not None:
            if note.get("impact_key"):
                seen.add((int(note["instance_id"]), note["impact_key"]))
            else:
                seen.add((int(note["instance_id"]),
                          "legacy:" + str(note.get("operation"))))
    created = 0
    for cid in sorted(targets):
        reps = db.execute(
            """SELECT id, subject_refs FROM document_instances
               WHERE tenant_id=? AND management_contract_id=?
                 AND document_type IN ('PERIODIC_REPORT', 'FINAL_REPORT')
                 AND status='ISSUED'""",
            (tenant_id, cid),
        ).fetchall()
        for rep in reps:
            srefs = _parse_json(rep["subject_refs"], {})
            rs = _as_date(srefs.get("period_start")) \
                if isinstance(srefs, dict) else None
            re_ = _as_date(srefs.get("period_end")) \
                if isinstance(srefs, dict) else None
            if not any(_impact_span_intersects(span, rs, re_)
                       for span in spans):
                continue
            key = (int(rep["id"]), impact_key)
            if key in seen:
                continue
            seen.add(key)
            note = {
                "disposition": "CORRECTION_CANDIDATE",
                "instance_id": int(rep["id"]),
                "contract_id": cid,
                "period_start": rs.isoformat() if rs else None,
                "period_end": re_.isoformat() if re_ else None,
                "operation": operation,
                "impact_key": impact_key,
            }
            write_audit(note, f"instance:{rep['id']}")
            created += 1
    return created


def _parse_json(value, default=None):

    if value is None:
        return default
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8")
    if isinstance(value, str):
        return json.loads(value)
    return value


def _deserialize_row(row, json_fields):
    if row is None:
        return None
    out = dict(row)
    for field in json_fields:
        if field in out and out[field] is not None:
            out[field] = _parse_json(out[field])
    return out


def _as_date(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _add_years_date(d, years):
    target_year = d.year + years
    if d.month == 2 and d.day == 29 and not calendar.isleap(target_year):
        return date(target_year, 2, 28)
    return date(target_year, d.month, d.day)


def report_periods(contract_start, n):
    """Spec 10.7 period algorithm: each period ends the day before the next-year
    anniversary of that period's start (Feb 29 -> Feb 28 in non-leap year, end Feb 27)."""
    if not _is_int(n) or n < 1:
        invalid("period count は1以上の整数で指定してください")
    start = _as_date(contract_start)
    if start is None:
        invalid("contract_start が正しくありません")
    periods = []
    cur_start = start
    for _ in range(n):
        anniv = _add_years_date(cur_start, 1)
        cur_end = anniv - timedelta(days=1)
        periods.append((cur_start, cur_end))
        cur_start = cur_end + timedelta(days=1)
    return periods


def _build_instance_pdf_bytes(inst, doc_number):
    snapshot = _parse_json(inst["content_snapshot"], {})
    title = (
        (snapshot.get("title") if isinstance(snapshot, dict) else None)
        or f"{inst['document_type']} ({doc_number})"
    )
    rows = [["文書番号", doc_number], ["文書種別", inst["document_type"]]]
    if isinstance(snapshot, dict):
        items = snapshot.get("items")
        if isinstance(items, dict):
            for key in sorted(items):
                entry = items[key]
                if isinstance(entry, dict):
                    val_str = entry.get("value")
                    state_str = entry.get("value_state", "")
                    text = f"{state_str}: {val_str}" if val_str is not None else str(state_str)
                else:
                    text = str(entry)
                rows.append([key, text])
        elif isinstance(items, list):
            for entry in items:
                rows.append([str(entry), ""])
        for extra_key in sorted(k for k in snapshot if k not in ("items", "title")):
            rows.append([extra_key, canonical_json(snapshot[extra_key])])
    pdf = build_pdf_isolated(
        ["項目", "内容"],
        rows,
        "management_report",
        inst["issued_at"].isoformat() + "Z",
        f"user:{inst['issued_by']}",
        30,
        context={"title": title},
    )
    return pdf, hashlib.sha256(pdf).hexdigest()


def _book_entry_view(row):
    return _deserialize_row(row, ("statutory_items",))


# ---------------------------------------------------------------------------
# RW-6 Stage 3 FIX-C (COV03-M21): six statutory items, independent predicates.
# Value states follow the frozen M21-D3 matrix: missing key / NULL / empty
# or blank string / empty array or object = MISSING; an explicit UNKNOWN
# marker is a distinct state that only the conclusion date may carry, and
# only on the historical inheritance path (M21-D4). A lawful zero fee is
# SET; an explicit confirmation of no special terms is a valid fact.
# ---------------------------------------------------------------------------
STATUTORY_BOOK_FIELDS = (
    "委託者名", "締結年月日", "対象住宅",
    "受託業務内容", "報酬の額", "特約・参考事項",
)


def _statutory_value_state(value):
    if value is None:
        return "MISSING"
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return "MISSING"
        if text == "UNKNOWN":
            return "UNKNOWN"
        return "SET"
    if isinstance(value, dict):
        if value.get("value_status") == "UNKNOWN":
            return "UNKNOWN"
        if not value:
            return "MISSING"
        return "SET"
    if isinstance(value, (list, tuple)):
        if not len(value):
            return "MISSING"
        if all(v is None or (isinstance(v, str) and not v.strip())
               for v in value):
            return "MISSING"
        return "SET"
    return "SET"


def _book_historical_ref(ref):
    return isinstance(ref, str) and ref.startswith(
        ("HISTORICAL:", "CARRYOVER:", "MIGRATION:"))


def _migration_item_for_row(db, row):
    return db.execute(
        """SELECT mbi.*, mb.status AS batch_status,
                  mb.posted_by AS batch_posted_by
           FROM migration_batch_items mbi
           JOIN migration_batches mb
             ON mb.tenant_id=mbi.tenant_id AND mb.id=mbi.batch_id
           WHERE mbi.tenant_id=? AND mbi.result='POSTED'
             AND mb.status IN ('POSTED', 'RECONCILED')
             AND mbi.target_entity_type='statutory_book_entries'
             AND mbi.target_entity_id=? LIMIT 1""",
        (TENANT_ID, int(row["id"])),
    ).fetchone()


def _previous_fiscal_year(db, fiscal_year):
    """The fiscal year preceding ``fiscal_year`` BY THE FISCAL-YEAR
    TABLE (start_date order) -- the one derivation used by carryover
    generation, closure and source verification alike (S3-R4-03-03:
    the R4 verification side used recorded_fiscal_year - 1 while
    generation used the table; they are not equivalent under every
    year configuration)."""
    row = db.execute(
        "SELECT start_date FROM fiscal_years "
        "WHERE tenant_id=? AND fiscal_year=?",
        (TENANT_ID, int(fiscal_year)),
    ).fetchone()
    if row is None:
        return int(fiscal_year) - 1
    prev = db.execute(
        """SELECT fiscal_year FROM fiscal_years
           WHERE tenant_id=? AND start_date<?
           ORDER BY start_date DESC LIMIT 1""",
        (TENANT_ID, row["start_date"]),
    ).fetchone()
    return int(prev["fiscal_year"]) if prev else int(fiscal_year) - 1


def _carryover_bound_prev_row(db, row):
    """The source row BOUND to this carryover row at generation time:
    the per-row carryover audit written by the generation operation
    itself names the actual source row id.  None when the row carries
    no generation binding."""
    hits = db.execute(
        """SELECT reason FROM audit_events
           WHERE action='g104.book.carryover'
             AND object_type='statutory_book_entries'
             AND object_id=? ORDER BY id""",
        (int(row["id"]),),
    ).fetchall()
    for hit in hits:
        detail = _parse_json(hit["reason"], {})
        note = detail.get("note") if isinstance(detail, dict) else None
        if isinstance(note, str):
            m = re.search(r"source_entry_id=([1-9][0-9]*)", note)
            if m is not None:
                return db.execute(
                    "SELECT * FROM statutory_book_entries "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, int(m[1])),
                ).fetchone()
    return None


def _carryover_source_row(db, row):
    """The concrete previous-year source row of a carryover row:
    ONLY the source bound at generation time (S3-R4-03-03), and
    only when the bound row actually corresponds to this carryover
    row -- same contract, previous fiscal year (recorded or origin
    pair).  The binding is immutable: a later previous-year
    correction never rebinds it (R5-N08).

    S3-R5-03 (R6, R6-N06; R5-M21-02): the legacy dynamic fallback
    to the latest previous-year row is DELETED.  A missing binding,
    an unreadable / nonexistent binding target, or a binding whose
    identity does not correspond to this row proves NO source: the
    row is treated as source-unproven -- it routes to the
    pending-confirmation / gap path and is never granted
    authoritative-source status by dynamically adopting another
    row.  The same holds for carryover rows formed before R5 whose
    actual source cannot be proven.  No new table is introduced;
    the binding continues to ride the existing audit carrier."""
    bound = _carryover_bound_prev_row(db, row)
    if bound is None:
        return None
    if int(bound["management_contract_id"]) != int(
            row["management_contract_id"]):
        return None
    prev_fy = _previous_fiscal_year(db, row["recorded_fiscal_year"])
    if int(bound["recorded_fiscal_year"]) != prev_fy \
            and int(bound["origin_fiscal_year"]) != prev_fy:
        return None
    return bound


def _row_provenance_trusted(db, row, _depth=0):
    """S3-R3-03 (R4, N08): SPECIFIC-row provenance.  A row is a trusted
    historical record only when its own identity traces to a real
    inheritance source:

    * HISTORICAL:/MIGRATION: rows: a migration registry record whose
      batch is POSTED/RECONCILED with an identified poster, whose
      POSTED item targets THIS entry, and whose source payload hash
      is a real integrity hash (64 hex, not the all-zero placeholder
      of a test-style insert);
    * CARRYOVER:<contract>:<fiscal_year> rows: the exact system ref,
      ORIGINAL kind, the carryover operation's audit for that
      branch x year, UNIQUENESS of the ref (a forged twin destroys
      trust), AND the previous-year source row itself trusted --
      carryover never launders an unproven origin row;
    * any row: the registration audit event bound to THIS row id
      (the row was created through the validated registration path).
    """
    if _depth > 10:
        return False
    ref = row["source_event_ref"] or ""
    if ref.startswith(("HISTORICAL:", "MIGRATION:")):
        item = _migration_item_for_row(db, row)
        if item is None:
            return False
        digest = item["source_payload_hash"] or ""
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            return False
        if set(digest) == {"0"}:
            return False
        if item["batch_posted_by"] is None:
            return False
        return True
    if ref.startswith("CARRYOVER:"):
        expected_ref = (
            f"CARRYOVER:{int(row['management_contract_id'])}"
            f":{int(row['recorded_fiscal_year'])}")
        if ref != expected_ref or row["entry_kind"] != "ORIGINAL":
            return False
        twins = db.execute(
            """SELECT COUNT(*) AS n FROM statutory_book_entries
               WHERE tenant_id=? AND source_event_ref=?""",
            (TENANT_ID, ref),
        ).fetchone()
        if int(twins["n"]) != 1:
            return False
        audit_ref_prefix = (
            f"branch:{int(row['recorded_branch_id'])}"
            f":fy:{int(row['recorded_fiscal_year'])}:created=")
        hit = db.execute(
            """SELECT 1 FROM audit_events
               WHERE action='g104.book.carryover'
                 AND reason LIKE ? LIMIT 1""",
            ('%\"ref\": \"' + audit_ref_prefix + '%',),
        ).fetchone()
        if hit is None:
            return False
        prev = _carryover_source_row(db, row)
        if prev is None:
            return False
        return _row_provenance_trusted(db, prev, _depth + 1)
    hit = db.execute(
        """SELECT 1 FROM audit_events
           WHERE action='g104.book_entries.create'
             AND object_type='statutory_book_entries'
             AND object_id=? AND result='SUCCEEDED' LIMIT 1""",
        (int(row["id"]),),
    ).fetchone()
    return hit is not None


def _book_historical_trusted(db, row):
    """Trusted historical-inheritance qualification for a stored book
    row.  A caller-chosen source_event_ref PREFIX is never proof (the
    R2 closure-side forgery path); qualification requires the
    specific-row provenance chain of _row_provenance_trusted."""
    if not _book_historical_ref(row["source_event_ref"]):
        return False
    return _row_provenance_trusted(db, row)


def _verified_source_ref(db, row):
    """S3-R5-02 (R6, R6-N02/N03; COV03-M07 residual R5-02-A): the
    system fact ref a stored book row VERIFIABLY denotes, resolved
    against the real records behind the ref -- never its string
    shape.  Returns the ref when a real source record exists and
    corresponds to this row's fact:

    * CONCL:<event id>: the conclusion event exists and belongs to
      this row's contract;
    * CONTRACT:<contract id>: the id is this row's contract AND the
      row's fact date is the contract's start date (the initial
      contract fact itself);
    * CARRYOVER:<contract id>:<fiscal year>: the row carries the
      full carryover provenance chain and a resolvable bound source
      row (see _row_provenance_trusted / _carryover_source_row);
    * HISTORICAL: / MIGRATION:: a real migration registry record
      targets THIS row (posted batch, identified poster, integrity
      hash) -- the provenance chain of _row_provenance_trusted.

    A caller-shaped string with no record behind it (e.g.
    HISTORICAL:MANUAL-123 with no migration fact) verifies NOTHING
    and returns None.  Shared by S3-R5-01 and S3-R5-02, as the R5
    adjudication expressly permits one fact-identity function.
    """
    ref = row["source_event_ref"] or ""
    concl = re.fullmatch(r"CONCL:([1-9][0-9]{0,18})", ref)
    if concl is not None:
        event = db.execute(
            "SELECT contract_id FROM conclusion_events "
            "WHERE tenant_id=? AND id=?",
            (TENANT_ID, int(concl[1])),
        ).fetchone()
        if event is not None and int(event["contract_id"]) == int(
                row["management_contract_id"]):
            return ref
        return None
    contract_m = re.fullmatch(r"CONTRACT:([1-9][0-9]*)", ref)
    if contract_m is not None:
        if int(contract_m[1]) != int(row["management_contract_id"]):
            return None
        contract = db.execute(
            "SELECT start_date FROM management_contracts "
            "WHERE tenant_id=? AND id=?",
            (TENANT_ID, int(contract_m[1])),
        ).fetchone()
        if contract is not None \
                and row["original_fact_date"] is not None \
                and _as_date(row["original_fact_date"]) == _as_date(
                    contract["start_date"]):
            return ref
        return None
    if ref.startswith(("HISTORICAL:", "MIGRATION:")):
        # S3-R7-01 (R8; R7-01-A): the verified identity is the
        # ACTUAL source record behind the ref, never the display
        # ref string itself.  Two different migration records that
        # merely share a label (e.g. both tagged HISTORICAL) are
        # different facts; only rows tracing to one and the same
        # legacy source record (its source identity key, falling
        # back to the migration item itself) share an identity.
        if not _row_provenance_trusted(db, row):
            return None
        item = _migration_item_for_row(db, row)
        if item is None:
            return None
        ident = item["source_identity_key"] or item["source_record_key"]
        if ident:
            return (f"MIGSRC:{item['source_system']}:"
                    f"{item['source_namespace']}:{ident}")
        return f"MIGITEM:{int(item['id'])}"
    carry = re.fullmatch(r"CARRYOVER:([1-9][0-9]*):([1-9][0-9]*)", ref)
    if carry is not None:
        if _row_provenance_trusted(db, row):
            src = _carryover_source_row(db, row)
            if src is not None:
                # The actual common source is the bound previous-
                # year source ROW, not the ref label.
                return f"CARRYOVER_SRC:{int(src['id'])}"
        return None
    return None


def _entry_common_source_identity(db, entry, target_row):
    """S3-R7-01 (R8; COV03-M07 residual R7-01-A): the common
    source identity criterion of the ENTRY non-lineage fallback,
    in its ONE lawful form: both rows VERIFY against one and the
    same ACTUAL source -- the same real conclusion event,
    contract fact, migration source record or carryover source
    row, resolved by _verified_source_ref to the source record's
    own identity (never a shared display ref string).

    The R7 second form -- a SUCCEEDED g104.book_entries.create
    audit on the supplement -- is DELETED per the R7 signoff
    adjudication (REJECTED_AS_STANDALONE_PROOF): a successful
    registration audit proves the operation happened; it does not
    prove the supplement and the target denote one and the same
    actual fact.  Field equality plus registration is a bypass,
    not a source.  One-sided proof never suffices either: the
    target must prove the same source as the supplement.
    """
    verified = _verified_source_ref(db, entry)
    if verified is None:
        return False
    return verified == _verified_source_ref(db, target_row)


def _entry_lineage_rows(db, entry):
    """The entry itself plus its correction-lineage ancestors
    (root last), cycle-safe."""
    rows = [entry]
    seen = {int(entry["id"])}
    cursor = entry["corrects_entry_id"]
    while cursor is not None and int(cursor) not in seen:
        seen.add(int(cursor))
        row = db.execute(
            "SELECT * FROM statutory_book_entries "
            "WHERE tenant_id=? AND id=?",
            (TENANT_ID, int(cursor)),
        ).fetchone()
        if row is None:
            break
        rows.append(row)
        cursor = row["corrects_entry_id"]
    return rows


def _entry_denotes_initial_contract_fact(db, entry, contract):
    """S3-R5-02 (R6, R6-N02): True only when the entry -- or a row
    of its correction lineage -- denotes the contract's INITIAL
    fact itself: a lineage row of this contract whose fact date IS
    the contract start date, or whose source ref verifiably is the
    CONTRACT fact (see _verified_source_ref).  Same-contract
    identity alone (another event's supplement, an unrelated row)
    never denotes the initial fact."""
    cid = int(contract["id"])
    c_start = _as_date(contract["start_date"])
    rows = [row for row in _entry_lineage_rows(db, entry)
            if int(row["management_contract_id"]) == cid]
    for row in rows:
        # S3-R6-01 (R7, R7-N01; COV03-M07 residual R6-02-A): fact
        # identity is judged FIRST by the identity the row
        # VERIFIABLY denotes -- the event itself and its kind --
        # never by calendar coincidence.  A row that verifiably
        # denotes a specific fact denotes the initial contract
        # fact only when that fact IS the initial one: the
        # CONTRACT fact itself, or this contract's INITIAL
        # conclusion event.  A same-day CHANGE / RENEWAL event, a
        # carryover fact or a historical record denotes ANOTHER
        # fact, and a fact date equal to the contract start date
        # does not override that identity.
        verified = _verified_source_ref(db, row)
        if verified is not None:
            if verified == f"CONTRACT:{cid}":
                return True
            concl_v = re.fullmatch(
                r"CONCL:([1-9][0-9]{0,18})", verified)
            if concl_v is not None:
                event = db.execute(
                    "SELECT event_kind FROM conclusion_events "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, int(concl_v[1])),
                ).fetchone()
                if event is not None \
                        and event["event_kind"] == "INITIAL":
                    return True
            continue
        if re.fullmatch(r"CONCL:([1-9][0-9]{0,18})",
                        row["source_event_ref"] or "") is not None:
            # The row CLAIMS a conclusion-event identity that does
            # not verify (no such event, or another contract's
            # event): a claimed-but-unverifiable event identity
            # denotes nothing, and date equality cannot resurrect
            # it as the initial contract fact.
            continue
        if row["original_fact_date"] is not None and _as_date(
                row["original_fact_date"]) == c_start:
            return True
    # A supplement that verifiably denotes NO other fact, written
    # for a contract that has no conclusion events at all: the
    # initial contract fact is the only recordable fact of this
    # contract, and the supplement (bound to the gap's branch x
    # year by the caller's origin-attribution check) denotes it.
    # As soon as the entry verifiably denotes another fact (a real
    # conclusion event, a carryover), or the contract HAS events
    # whose facts the entry could belong to, this path is closed.
    events = db.execute(
        "SELECT COUNT(*) AS n FROM conclusion_events "
        "WHERE tenant_id=? AND contract_id=?",
        (TENANT_ID, cid),
    ).fetchone()
    if int(events["n"]) == 0 and all(
            _verified_source_ref(db, row) is None for row in rows):
        return True
    return False


def _book_row_inheritance_items(db, row):
    """The stated record a trusted historical row inherits from: the
    migration payload's statutory_items for a migration-provenanced
    row, or the previous-year source row's items for a genuine
    carryover row.  None when there is no such record."""
    ref = row["source_event_ref"] or ""
    if ref.startswith(("HISTORICAL:", "MIGRATION:")):
        item = _migration_item_for_row(db, row)
        if item is None:
            return None
        payload = _parse_json(item["source_payload"], {})
        if isinstance(payload, dict) \
                and isinstance(payload.get("statutory_items"), dict):
            return payload["statutory_items"]
        return None
    if ref.startswith("CARRYOVER:"):
        prev = _carryover_source_row(db, row)
        if prev is None:
            return None
        items = _parse_json(prev["statutory_items"], {})
        return items if isinstance(items, dict) else None
    return None


def _book_row_root(db, row):
    """The root fact row of a correction lineage (S3-R3-03 item 6 /
    X-4): a CORRECTION row's fact identity is its TARGET's -- the
    closure side must resolve the target's bound event and fact date,
    exactly as registration does when it validates the correction
    through the target's source_event_ref."""
    seen = set()
    cursor = row
    while cursor["corrects_entry_id"] is not None \
            and int(cursor["corrects_entry_id"]) not in seen:
        seen.add(int(cursor["corrects_entry_id"]))
        target = db.execute(
            "SELECT * FROM statutory_book_entries "
            "WHERE tenant_id=? AND id=?",
            (TENANT_ID, int(cursor["corrects_entry_id"])),
        ).fetchone()
        if target is None:
            break
        cursor = target
    return cursor


def _book_row_trusted_fact_date(db, row):
    """The trusted fact date of a stored book row, for closure-side
    revalidation equivalence (S3-R2-03 item 6): the bound conclusion
    event's trusted date when the row's (lineage root's) ref is a
    CONCL fact, else the row's own recorded original fact date, else
    None.  Registration validates with fact_date=trusted_event_date;
    closure must judge the same row by the same date and the same
    sources.
    """
    root = _book_row_root(db, row)
    ref = root["source_event_ref"] or ""
    concl = re.fullmatch(r"CONCL:([1-9][0-9]{0,18})", ref)
    if concl is not None:
        event = db.execute(
            "SELECT * FROM conclusion_events WHERE tenant_id=? AND id=?",
            (TENANT_ID, int(concl[1])),
        ).fetchone()
        if event is not None:
            return _event_fact_date(_ce_fact(event), event["fact_precision"])
    if row["original_fact_date"] is not None:
        return _as_date(row["original_fact_date"])
    if root["original_fact_date"] is not None:
        return _as_date(root["original_fact_date"])
    return None


def _book_row_past_fact(db, row):
    """S3-R5-03 (R6, R6-N04; R5-M21-01): FACT-TIME semantics, kept
    strictly separate from historical-INHERITANCE qualification
    (_book_historical_trusted).  A row's fact is situated in the
    past when a REAL time basis exists -- the trusted fact date
    (the bound conclusion event's date, or the row's recorded
    original fact date) -- and that date precedes today.  A
    caller-chosen ref prefix is not a time basis, and the absence
    of a time basis is not a past fact."""
    fact_date = _book_row_trusted_fact_date(db, row)
    return fact_date is not None and fact_date < date.today()


def _book_row_boundary_context(db, row):
    """S3-R5-03 (R6, R6-N07; R5-M21-03): True when the row is a
    carryover row to be judged at its target-year boundary: its
    lineage root carries the exact CARRYOVER ref of this contract
    and recorded year, and its trusted fact date IS that fiscal
    year's start -- the boundary the generation operation itself
    wrote into the row (S3-R4-03-04).  Closure revalidation and
    gap revalidation pass the same boundary_current semantics the
    generation side used, so one row is judged by one semantics
    in all three places."""
    root = _book_row_root(db, row)
    ref = root["source_event_ref"] or ""
    carry = re.fullmatch(r"CARRYOVER:([1-9][0-9]*):([1-9][0-9]*)", ref)
    if carry is None:
        return False
    if int(carry[1]) != int(row["management_contract_id"]) \
            or int(carry[2]) != int(row["recorded_fiscal_year"]):
        return False
    fy = db.execute(
        "SELECT start_date FROM fiscal_years "
        "WHERE tenant_id=? AND fiscal_year=?",
        (TENANT_ID, int(row["recorded_fiscal_year"])),
    ).fetchone()
    if fy is None:
        return False
    fact_date = _book_row_trusted_fact_date(db, row)
    return fact_date is not None and fact_date == _as_date(
        fy["start_date"])


def _book_row_trusted_event_date(db, row):
    """The fact_date PARAMETER for the statutory predicate, exactly as
    registration passes it: the trusted date of the conclusion event
    the row is bound to (source_event_ref CONCL:<id>), else None.

    R3 cross-cluster fix (T01): _book_row_trusted_fact_date above is
    the row's point-in-time date for SOURCE derivation (as_of -- which
    unit assignments were effective), but it must NOT be passed as the
    predicate's fact_date.  Registration validates with
    fact_date=trusted_event_date, which is None for every non-CONCL
    row; the closure-side fallback to the row's declared
    original_fact_date silently subjected such rows to the
    conclusion-date-may-not-postdate-the-fact check that registration
    never applied to them, so a lawfully registered SUPPLEMENT row
    (declared fact date earlier than its recorded conclusion date)
    blocked its own closure.  Same predicate, same parameters: the
    event date, or None.
    """
    root = _book_row_root(db, row)
    ref = root["source_event_ref"] or ""
    concl = re.fullmatch(r"CONCL:([1-9][0-9]{0,18})", ref)
    if concl is None:
        return None
    event = db.execute(
        "SELECT * FROM conclusion_events WHERE tenant_id=? AND id=?",
        (TENANT_ID, int(concl[1])),
    ).fetchone()
    if event is None:
        return None
    return _event_fact_date(_ce_fact(event), event["fact_precision"])


def _book_row_concl_event_kind(db, row):
    """The event_kind of the conclusion event a stored row's lineage
    root is bound to (CONCL:<id>), else None.  The statutory
    predicate distinguishes what an event can prove by its kind
    (S3-R4-03-01): only an INITIAL event proves a conclusion date."""
    root = _book_row_root(db, row)
    ref = root["source_event_ref"] or ""
    concl = re.fullmatch(r"CONCL:([1-9][0-9]{0,18})", ref)
    if concl is None:
        return None
    event = db.execute(
        "SELECT event_kind FROM conclusion_events "
        "WHERE tenant_id=? AND id=?",
        (TENANT_ID, int(concl[1])),
    ).fetchone()
    return event["event_kind"] if event is not None else None


def _statutory_sources_from_snapshot(snapshot):
    """Determinate authoritative values carried by a terms snapshot.

    Only keys that state an actual business fact are read: a numeric fee
    amount (fee_amount / amount / \u5831\u916c\u306e\u984d), a positive
    minimum fee inside fee_plan_snapshot, the entrusted business text,
    the special-terms text and an explicit conclusion date.  A bare
    "fee" key is a version marker in existing snapshots, not a fee fact,
    and is deliberately not treated as one.

    S3-R2-03 source model: a bound terms snapshot is a formal contract
    document (source identity = its terms_version_id).  When the
    snapshot states ANY statutory fact (fee / business / special /
    conclusion date / point-in-time entrustor name), it is a statutory
    source document (``snapshot_statutory``) and every one of the six
    items must then be PROVEN from the authoritative source set --
    absence of a source is a failure (gap), never a pass by shape.
    Absence-type facts (lawful zero fee, agreed no-special-terms) are
    determinate only when the document states them explicitly
    (fee_amount == 0, a fee_zero_confirmed statement, special text
    "NONE_CONFIRMED", a special_none_confirmed statement); a missing
    key is NOT such a statement.  A ``source_confirmation`` block
    {kind, ref, confirmed_by} records a traceable confirmation
    (manual confirmation / formal document / migration record) and is
    carried in ``sources`` so predicates and audits can cite it.
    """
    sources = {}
    if not isinstance(snapshot, dict):
        return sources
    statutory_keys = (
        "fee_amount", "amount", "\u5831\u916c\u306e\u984d",
        "fee_plan_snapshot", "fee_zero_confirmed",
        "business", "\u53d7\u8a17\u696d\u52d9\u5185\u5bb9",
        "business_content",
        "special", "\u7279\u7d04\u30fb\u53c2\u8003\u4e8b\u9805",
        "special_terms", "special_none_confirmed",
        "conclusion_date", "\u7de0\u7d50\u5e74\u6708\u65e5",
        "owner_name", "\u59d4\u8a17\u8005\u540d",
    )
    if any(key in snapshot for key in statutory_keys):
        sources["snapshot_statutory"] = True
    for key in ("owner_name", "\u59d4\u8a17\u8005\u540d"):
        value = snapshot.get(key)
        if isinstance(value, str) and value.strip():
            # Point-in-time entrustor name frozen in the document; it
            # outranks the party record's CURRENT display name.
            sources["owner_name"] = value.strip()
            sources["owner_name_from_snapshot"] = True
            break
    confirmation = snapshot.get("source_confirmation")
    if isinstance(confirmation, dict):
        kind = confirmation.get("kind")
        ref = confirmation.get("ref")
        confirmer = confirmation.get("confirmed_by")
        fact = confirmation.get("fact")
        value = confirmation.get("value")
        if (kind in ("MANUAL_CONFIRMATION", "CONTRACT_DOCUMENT",
                     "MIGRATION_RECORD", "CONCLUSION_EVENT")
                and isinstance(ref, str) and ref.strip()
                and (isinstance(confirmer, str) and confirmer.strip()
                     or isinstance(confirmer, int))
                and fact in STATUTORY_BOOK_FIELDS
                and value is not None and str(value).strip()):
            # S3-R3-03 (R4): a confirmation block in a document is only
            # a CANDIDATE.  It becomes a source only after
            # _verify_source_confirmation traces it to a real record
            # (an audit event written by the authenticated confirmer,
            # a conclusion event, a contract document, or a migration
            # record) that binds THIS contract, THIS fact and THIS
            # value.  Field-shape alone proves nothing (N06).
            sources["source_confirmation_candidate"] = {
                "kind": kind, "ref": ref.strip(),
                "confirmed_by": confirmer,
                "fact": fact, "value": str(value),
            }
    if snapshot.get("fee_zero_confirmed") is True:
        # The document itself states the agreed fee is lawfully zero.
        sources["fee_zero"] = True
    if snapshot.get("special_none_confirmed") is True:
        # The document itself states both parties agreed there are no
        # special terms.
        sources["special_none"] = True
    for key in ("fee_amount", "amount", "\u5831\u916c\u306e\u984d"):
        value = snapshot.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            sources["fee_amount"] = value
            break
    plan = snapshot.get("fee_plan_snapshot")
    if isinstance(plan, dict):
        minimum = plan.get("minimum_fee")
        if (isinstance(minimum, (int, float))
                and not isinstance(minimum, bool) and minimum > 0):
            sources["fee_positive"] = True
        if plan.get("rate") is not None:
            sources["fee_rate"] = str(plan["rate"])
    for key in ("business", "\u53d7\u8a17\u696d\u52d9\u5185\u5bb9",
                "business_content"):
        value = snapshot.get(key)
        if isinstance(value, str) and value.strip():
            sources["business"] = value
            break
    for key in ("special", "\u7279\u7d04\u30fb\u53c2\u8003\u4e8b\u9805",
                "special_terms"):
        value = snapshot.get(key)
        if isinstance(value, str) and value.strip():
            if value.strip() == "NONE_CONFIRMED":
                # The snapshot itself confirms there are no special
                # terms: a determinate "none" fact, not a special text.
                sources["special_none"] = True
            else:
                sources["special"] = value
            break
    for key in ("conclusion_date", "\u7de0\u7d50\u5e74\u6708\u65e5"):
        value = snapshot.get(key)
        if isinstance(value, str) and value.strip():
            sources["concl_date"] = value
            break
    return sources


def _confirmation_proves(sources, field, value_str):
    """True only when a VERIFIED source confirmation binds exactly
    this statutory field and this value.  One confirmation proves one
    fact; it never leaks onto another field or another value (N06)."""
    conf = (sources or {}).get("source_confirmation")
    if not isinstance(conf, dict):
        return False
    return conf.get("fact") == field and str(conf.get("value")) == str(value_str)


def _verify_source_confirmation(db, contract_id, terms, cand):
    """Trace a source_confirmation candidate to a real record.

    Returns the verified confirmation dict, or None.  Verification is
    kind-specific and always binds contract + fact + value + the real
    confirmer identity recorded by the system (never the value the
    document merely claims):

    * MANUAL_CONFIRMATION: an audit event written through
      POST /book/source-confirmations by the authenticated confirmer;
      its recorded note must bind this contract, fact and value (and
      the terms version / conclusion event when those are cited).
    * CONCLUSION_EVENT: ref is CONCL:<event id>; the event belongs to
      this contract, was recorded by the claimed confirmer, and (for
      the conclusion-date fact) its trusted date equals the value.
    * CONTRACT_DOCUMENT: ref is a terms version id of this contract;
      that document's creator is the claimed confirmer and its
      snapshot states the fact with the claimed value.
    * MIGRATION_RECORD: ref is a migration batch item id; the item is
      POSTED in a POSTED/RECONCILED batch and its source payload
      states this fact with this value; the confirmer is the batch
      poster or the item creator.
    """
    try:
        confirmer = int(cand.get("confirmed_by"))
    except (TypeError, ValueError):
        return None
    kind = cand.get("kind")
    ref = cand.get("ref") or ""
    fact = cand.get("fact")
    value = str(cand.get("value"))
    verified = {"kind": kind, "ref": ref, "confirmed_by": confirmer,
                "fact": fact, "value": value}
    if kind == "MANUAL_CONFIRMATION":
        events = db.execute(
            """SELECT * FROM audit_events
               WHERE action='g104.book.source_confirmation'
                 AND object_type='management_contracts'
                 AND object_id=? AND result='SUCCEEDED'""",
            (int(contract_id),),
        ).fetchall()
        for event in events:
            detail = _parse_json(event["reason"], {})
            if not isinstance(detail, dict) or detail.get("ref") != ref:
                continue
            note = detail.get("note")
            if isinstance(note, str):
                note = _parse_json(note, {})
            if not isinstance(note, dict):
                continue
            if note.get("contract_id") != int(contract_id):
                continue
            if note.get("fact") != fact or str(note.get("value")) != value:
                continue
            if event["actor_id"] is None \
                    or int(event["actor_id"]) != confirmer:
                continue
            if note.get("terms_version_id") is not None \
                    and terms is not None \
                    and int(note["terms_version_id"]) != int(terms["id"]):
                continue
            if note.get("event_id") is not None:
                ev = db.execute(
                    "SELECT contract_id FROM conclusion_events "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, int(note["event_id"])),
                ).fetchone()
                if ev is None or int(ev["contract_id"]) != int(contract_id):
                    continue
                verified["event_id"] = int(note["event_id"])
            return verified
        return None
    if kind == "CONCLUSION_EVENT":
        match = re.fullmatch(r"CONCL:([1-9][0-9]{0,18})", ref)
        if match is None:
            return None
        event = db.execute(
            "SELECT * FROM conclusion_events WHERE tenant_id=? AND id=?",
            (TENANT_ID, int(match[1])),
        ).fetchone()
        if event is None or int(event["contract_id"]) != int(contract_id):
            return None
        if event["recorded_by"] is None \
                or int(event["recorded_by"]) != confirmer:
            return None
        if fact == "\u7de0\u7d50\u5e74\u6708\u65e5":
            trusted = _event_fact_date(_ce_fact(event), event["fact_precision"])
            if trusted is None or trusted.isoformat() != value:
                return None
        verified["event_id"] = int(match[1])
        return verified
    if kind == "CONTRACT_DOCUMENT":
        if not ref.isdigit():
            return None
        doc = db.execute(
            """SELECT * FROM contract_terms_versions
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, int(ref)),
        ).fetchone()
        if doc is None or int(doc["contract_id"]) != int(contract_id):
            return None
        if doc["created_by"] is None \
                or int(doc["created_by"]) != confirmer:
            return None
        doc_sources = _statutory_sources_from_snapshot(
            _parse_json(doc["terms_snapshot"], {}))
        stated = None
        if fact == "\u7de0\u7d50\u5e74\u6708\u65e5":
            stated = doc_sources.get("concl_date")
        elif fact == "\u5831\u916c\u306e\u984d":
            stated = doc_sources.get("fee_amount")
        elif fact == "\u53d7\u8a17\u696d\u52d9\u5185\u5bb9":
            stated = doc_sources.get("business")
        elif fact == "\u7279\u7d04\u30fb\u53c2\u8003\u4e8b\u9805":
            stated = doc_sources.get("special")
        elif fact == "\u59d4\u8a17\u8005\u540d":
            stated = doc_sources.get("owner_name")
        if stated is None or str(stated) != value:
            return None
        return verified
    if kind == "MIGRATION_RECORD":
        if not ref.isdigit():
            return None
        item = db.execute(
            """SELECT mbi.*, mb.status AS batch_status,
                      mb.posted_by AS batch_posted_by
               FROM migration_batch_items mbi
               JOIN migration_batches mb
                 ON mb.tenant_id=mbi.tenant_id AND mb.id=mbi.batch_id
               WHERE mbi.tenant_id=? AND mbi.id=?""",
            (TENANT_ID, int(ref)),
        ).fetchone()
        if item is None or item["result"] != "POSTED" \
                or item["batch_status"] not in ("POSTED", "RECONCILED"):
            return None
        payload = _parse_json(item["source_payload"], {})
        if not isinstance(payload, dict) \
                or payload.get("fact") != fact \
                or str(payload.get("value")) != value:
            return None
        posters = {item["batch_posted_by"], item["created_by"]}
        if confirmer not in posters:
            return None
        return verified
    return None


def _housing_recorded_pairs(value, authoritative):
    """Extract the recorded housing identity set, or None when any
    element is unidentifiable.  A structured element WITHOUT building
    identity is unidentifiable (never matched by room number alone);
    a text segment identifies a unit only when it names the building
    AND the exact unit number (digit-boundary match: 1010 is not
    101)."""
    pairs = set()
    state = {"ok": True}

    def _add_dict(d):
        bval = None
        uval = None
        for k in ("building", "building_name", "\u5efa\u7269",
                  "\u5efa\u7269\u540d"):
            if isinstance(d.get(k), (str, int)) and str(d[k]).strip():
                bval = str(d[k]).strip()
                break
        for k in ("unit", "unit_number", "\u4f4f\u5b85",
                  "\u90e2\u5ba4", "room"):
            if isinstance(d.get(k), (str, int)) and str(d[k]).strip():
                uval = str(d[k]).strip()
                break
        if bval is None or uval is None:
            state["ok"] = False
            return
        pairs.add((bval, uval))

    def _add_text(text):
        segments = re.split(r"[\u3001,\uff0c\u30fb\n]+", text)
        for seg in segments:
            seg = seg.strip()
            if not seg:
                continue
            matched = [
                pair for pair in authoritative
                if pair[0] in seg and re.search(
                    r"(?<![0-9])" + re.escape(pair[1]) + r"(?![0-9])",
                    seg)]
            if len(matched) != 1:
                state["ok"] = False
                return
            pairs.add(matched[0])

    def _collect(v):
        if isinstance(v, str):
            _add_text(v)
        elif isinstance(v, dict):
            _add_dict(v)
        elif isinstance(v, (list, tuple)):
            for item in v:
                _collect(item)
        else:
            state["ok"] = False

    _collect(value)
    if not state["ok"] or not pairs:
        return None
    return pairs


def _housing_set_exact(value, units):
    """S3-R3-03 (R4, N07): the recorded housing set must correspond
    EXACTLY to the authoritative set -- every authoritative unit is
    recorded, and nothing beyond it is recorded."""
    authoritative = {
        (str(u["building_name"]), str(u["unit_number"])) for u in units}
    recorded = _housing_recorded_pairs(value, authoritative)
    return recorded is not None and recorded == authoritative


def _inheritance_proves(sources, field, recorded):
    """A provenance-trusted historical row's own stated record (the
    migration payload's items, or the previous-year row a genuine
    carryover derived from) proves a field when it states the same
    value.  This is the ONLY inheritance basis; an unproven row has
    no inheritance_items and proves nothing."""
    if (sources or {}).get("terms_bound"):
        return False
    inherited = (sources or {}).get("inheritance_items")
    if not isinstance(inherited, dict) or field not in inherited:
        return False
    return canonical_json(inherited[field]) == canonical_json(recorded)


def _statutory_items_problems(items, historical, sources=None,
                              fact_date=None, boundary_current=False,
                              past_fact=False):
    """Return the list of statutory fields failing the M21 predicates.

    R4 source model (S3-R3-03, frozen by the R3 signoff): every one of
    the six items must be PROVEN by an authoritative source -- the
    bound terms document (a formal contract document), the entrustor
    party record, the unit-assignment record, a bound conclusion
    event, a VERIFIED source confirmation, or (only on the
    provenance-trusted historical path) the inherited record itself.
    Compatibility reading of legacy snapshots is preserved, but a
    legacy FORM (unbound terms, empty snapshot, bare ``fee`` marker,
    owner-only snapshot) states no fact and proves nothing: absence
    of a source is a failure (gap), never a pass by shape (N05).
    ``historical`` is a TRUSTED historical-inheritance context; it is
    never derived from a caller-chosen source_event_ref prefix.
    ``fact_date`` is the trusted fact date of a bound conclusion
    event: the recorded conclusion date may not postdate the fact it
    records.
    ``past_fact`` (S3-R5-03, R6) is the FACT-TIME semantics of the
    row being judged -- its fact is situated in the past on a real
    time basis -- kept separate from ``historical`` (inheritance
    qualification).  Together with the point-in-time validity of
    the party record itself (see _book_sources: a party-master
    update after the fact voids the current name as a source for
    that fact), it decides when the entrustor name must be proven
    by a fact-time source -- a frozen document name, a verified
    confirmation, the trusted inherited record, or the correction
    lineage's own stated record -- instead of by the party
    record's current name alone.
    """
    sources = sources or {}
    if not isinstance(items, dict):
        return list(STATUTORY_BOOK_FIELDS)
    problems = []
    for field in STATUTORY_BOOK_FIELDS:
        if field not in items:
            problems.append(field)
            continue
        value = items[field]
        state = _statutory_value_state(value)
        if state == "MISSING":
            problems.append(field)
            continue
        if state == "UNKNOWN":
            if field == "\u7de0\u7d50\u5e74\u6708\u65e5" and historical:
                continue
            problems.append(field)
            continue
        ok = True
        if field == "\u7de0\u7d50\u5e74\u6708\u65e5":
            raw = value.get("date") if isinstance(value, dict) else value
            try:
                parsed = _as_date(raw)
            except Exception:
                parsed = None
            if parsed is None:
                ok = False
            else:
                expected = sources.get("concl_date")
                proven = False
                if expected is not None:
                    try:
                        if parsed == _as_date(expected):
                            proven = True
                        else:
                            ok = False
                    except Exception:
                        ok = False
                if ok and not proven:
                    # S3-R4-03-01 (R5, R5-N06): the bound
                    # conclusion event proves a conclusion date ONLY
                    # when the claimed date IS that event's own fact
                    # date (equality): an INITIAL event proves its
                    # own conclusion date, and a CHANGE event proves
                    # the date its own change was concluded.  NO
                    # event -- INITIAL, CHANGE or RENEWAL -- proves
                    # an arbitrary EARLIER date: the R4
                    # ``parsed <= fact_date`` presumption is deleted.
                    # A verified confirmation proves the exact date
                    # it binds; a trusted inherited record proves the
                    # date it states.
                    if (sources.get("concl_event_kind") is not None
                            and fact_date is not None
                            and parsed == fact_date):
                        proven = True
                    elif _confirmation_proves(
                            sources, field, parsed.isoformat()):
                        proven = True
                    elif historical and _inheritance_proves(
                            sources, field, value):
                        proven = True
                if ok and not proven:
                    ok = False
                if ok and fact_date is not None and parsed > fact_date:
                    ok = False
        elif field == "\u59d4\u8a17\u8005\u540d":
            if isinstance(value, str):
                name = value.strip()
            elif isinstance(value, dict):
                name = None
                for k in ("name", "party_name", "\u59d4\u8a17\u8005\u540d"):
                    if isinstance(value.get(k), str) and value[k].strip():
                        name = value[k].strip()
                        break
            else:
                name = None
            if not name:
                ok = False
            elif sources.get("owner_name") is not None \
                    and name != sources["owner_name"]:
                if sources.get("owner_name_from_snapshot"):
                    # A point-in-time name frozen in the bound
                    # document is authoritative; a mismatch fails.
                    ok = False
                else:
                    # S3-R5-03 (R6, R6-N05; R5-M21-01 second half):
                    # a mismatch against the party record's CURRENT
                    # name is NOT decided before the historical
                    # sources are consulted.  A verified
                    # confirmation, the trusted inherited record,
                    # or (at registration) the correction lineage's
                    # own stated record proves the historical name
                    # even though it differs from today's party
                    # name; only when no historical basis proves it
                    # does the mismatch stand.
                    ok = _confirmation_proves(sources, field, name) \
                        or _inheritance_proves(sources, field, value) \
                        or (sources.get("lineage_owner_name") is not None
                            and sources["lineage_owner_name"] == name)
            elif sources.get("owner_name") is None:
                # No point-in-time party source at all (no party
                # record, or the record was changed after the fact
                # -- see _book_sources): the name stands only on a
                # fact-time basis.
                ok = _confirmation_proves(sources, field, name) or (
                    (historical or past_fact) and _inheritance_proves(
                        sources, field, value)) or (
                    past_fact
                    and sources.get("lineage_owner_name") is not None
                    and sources["lineage_owner_name"] == name)
            if ok and historical and not boundary_current \
                    and not sources.get("owner_name_from_snapshot"):
                # R3-03-D + S3-R4-03-02 (R5, R5-N07) + S3-R5-03
                # (R6, R6-N04; R5-M21-01): a historical fact's
                # entrustor name is NOT proven by the party record's
                # CURRENT name -- source validity is judged at the
                # FACT's point in time, whether or not a terms
                # document is bound and whatever the ref prefix
                # looks like.  For a trusted historical-inheritance
                # row this strict check applies directly; for an
                # ordinary row the same fact-time separation is
                # realized by the party record's point-in-time
                # validity in _book_sources (a post-fact party
                # update voids the current name as a source, so the
                # row falls to the fact-time bases above) -- the
                # two mechanisms share the fact-time semantics and
                # neither is gated on the row's inheritance
                # qualification.  Only a point-in-time name frozen
                # in the bound document
                # (owner_name_from_snapshot, handled above), a
                # verified confirmation, the trusted inherited
                # record, or the correction lineage's own stated
                # record can prove a historical name.
                ok = _confirmation_proves(sources, field, name) or (
                    _inheritance_proves(sources, field, value)) or (
                    sources.get("lineage_owner_name") is not None
                    and sources["lineage_owner_name"] == name)
        elif field == "\u5bfe\u8c61\u4f4f\u5b85":
            units = sources.get("housing_units") \
                or sources.get("snapshot_housing_units")
            if units:
                # Exact set correspondence (N07): every authoritative
                # unit recorded, nothing beyond it recorded.
                ok = _housing_set_exact(value, units)
            elif historical and _inheritance_proves(
                    sources, field, value):
                ok = True
            else:
                # A-3 (NOT_ACCEPTED): with no unit-assignment record
                # and no other authoritative housing source, the
                # recorded housing is an unproven claim -- a missing
                # fact, never a fallback pass.
                ok = False
        elif field == "\u53d7\u8a17\u696d\u52d9\u5185\u5bb9":
            source_business = sources.get("business")
            meaningful = None
            if isinstance(value, str):
                meaningful = value.strip() or None
            elif isinstance(value, list):
                if any(isinstance(v, str) and v.strip() for v in value):
                    meaningful = value
            elif isinstance(value, dict):
                for k in ("content", "\u5185\u5bb9", "business",
                          "\u696d\u52d9\u5185\u5bb9",
                          "\u53d7\u8a17\u696d\u52d9\u5185\u5bb9",
                          "items", "services"):
                    candidate = value.get(k)
                    if isinstance(candidate, str) and candidate.strip():
                        meaningful = candidate.strip()
                        break
                    if isinstance(candidate, list) and any(
                            isinstance(v, str) and v.strip()
                            for v in candidate):
                        meaningful = candidate
                        break
            if meaningful is None:
                ok = False
            elif source_business is not None:
                # S3-R4-03-05 (R5, R5-N10): exact correspondence --
                # the recorded business set must EQUAL the
                # authoritative business set.  Containment (the
                # authoritative business plus unproven extras) is
                # not correspondence and proves nothing extra.
                def _biz_set(v):
                    if isinstance(v, str):
                        return {v.strip()} if v.strip() else set()
                    if isinstance(v, list):
                        return {x.strip() for x in v
                                if isinstance(x, str) and x.strip()}
                    return None
                _mset = _biz_set(meaningful)
                _sset = _biz_set(source_business)
                ok = (_mset is not None and _sset is not None
                      and _mset == _sset)
            else:
                ok = (
                    isinstance(meaningful, str)
                    and _confirmation_proves(sources, field, meaningful)
                ) or (historical and _inheritance_proves(
                    sources, field, value))
        elif field == "\u5831\u916c\u306e\u984d":
            fee_amount = sources.get("fee_amount")
            fee_rate = sources.get("fee_rate")

            def _amount_str(amount):
                if isinstance(amount, float) and amount.is_integer():
                    return str(int(amount))
                return str(amount)

            def _fee_ok(amount):
                if amount is None or amount < 0:
                    return False
                if fee_amount is not None:
                    return amount == fee_amount
                if sources.get("fee_zero"):
                    return amount == 0
                if _confirmation_proves(
                        sources, field, _amount_str(amount)):
                    return True
                if historical and not sources.get("terms_bound"):
                    inherited = (sources.get("inheritance_items")
                                 or {}).get(field)
                    if isinstance(inherited, (int, float)) \
                            and not isinstance(inherited, bool) \
                            and inherited == amount:
                        return True
                # No determinate fee fact in any authoritative
                # source: 0, 50,000 and 999,999 are ALL unproven.
                return False

            if isinstance(value, bool):
                ok = False
            elif isinstance(value, (int, float)):
                ok = _fee_ok(value)
            elif isinstance(value, str):
                # A bare unstructured string is not a fee fact; only
                # a formula referencing the bound terms' authoritative
                # rate qualifies.
                ok = fee_rate is not None and fee_rate in value
            elif isinstance(value, dict):
                amount = value.get("amount")
                if isinstance(amount, (int, float)) \
                        and not isinstance(amount, bool):
                    ok = _fee_ok(amount)
                else:
                    formula = None
                    for k in ("formula", "rate", "\u7b97\u5b9a\u65b9\u6cd5"):
                        if isinstance(value.get(k), str) and value[k].strip():
                            formula = value[k]
                            break
                    ok = (formula is not None and fee_amount is None
                          and fee_rate is not None
                          and fee_rate in formula)
            else:
                ok = False
        elif field == "\u7279\u7d04\u30fb\u53c2\u8003\u4e8b\u9805":
            source_special = sources.get("special")
            special_none = bool(sources.get("special_none"))
            # Normalize the recorded claim to ("NONE",) or ("TEXT", t).
            claim = None
            if isinstance(value, str):
                claim = ("NONE",) if value.strip() == "NONE_CONFIRMED" \
                    else ("TEXT", value.strip())
            elif isinstance(value, dict):
                if value.get("confirmed_none") is True:
                    claim = ("NONE",)
                else:
                    for k in ("text", "\u5185\u5bb9", "note"):
                        if isinstance(value.get(k), str) and value[k].strip():
                            claim = ("TEXT", value[k].strip())
                            break
            elif isinstance(value, list):
                texts = [v for v in value
                         if isinstance(v, str) and v.strip()]
                if texts:
                    claim = ("TEXT", texts[0]) if len(texts) == 1 \
                        else ("LIST", texts)
            if claim is None:
                ok = False
            elif source_special is not None:
                ok = claim == ("TEXT", source_special) or (
                    claim[0] == "LIST" and source_special in claim[1])
            elif special_none:
                ok = claim == ("NONE",)
            else:
                # No special-terms fact in any source: neither a text
                # claim nor a no-special claim is proven by absence.
                if claim == ("NONE",):
                    ok = _confirmation_proves(
                        sources, field, "NONE_CONFIRMED") or (
                        historical and _inheritance_proves(
                            sources, field, value))
                elif claim[0] == "TEXT":
                    ok = _confirmation_proves(
                        sources, field, claim[1]) or (
                        historical and _inheritance_proves(
                            sources, field, value))
                else:
                    ok = historical and _inheritance_proves(
                        sources, field, value)
        if not ok:
            problems.append(field)
    return problems


def _rebuild_g104_file(db, file_row):
    key = file_row["storage_key"]
    owner_params = (TENANT_ID, file_row["id"])
    if key.startswith("g104/instances/"):
        instances = db.execute(
            """SELECT * FROM document_instances WHERE tenant_id=? AND file_id=?
               AND issued_at IS NOT NULL AND issued_by IS NOT NULL ORDER BY id""",
            owner_params,
        ).fetchall()
        for inst in instances:
            raw, digest = _build_instance_pdf_bytes(inst, inst["doc_number"])
            if digest == file_row["sha256"]:
                return raw
    elif key.startswith("g104/closures/"):
        closure = db.execute(
            """SELECT * FROM statutory_book_closures
               WHERE tenant_id=? AND export_file_id=? AND status='CLOSED'""",
            owner_params,
        ).fetchone()
        if closure is not None and closure["export_hash"] == file_row["sha256"]:
            entries = db.execute(
                """SELECT * FROM statutory_book_entries
                   WHERE tenant_id=? AND recorded_branch_id=? AND recorded_fiscal_year=?
                   ORDER BY id""",
                (TENANT_ID, closure["branch_id"], closure["fiscal_year"]),
            ).fetchall()
            raw = canonical_json([_book_entry_view(row) for row in entries]).encode("utf-8")
            if hashlib.sha256(raw).hexdigest() == file_row["sha256"]:
                return raw
    return None



def _g104_file_sha256(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _publish_g104_file(tmp_path, path, expected_sha256):
    try:
        os.link(tmp_path, path)
    except FileExistsError:
        try:
            digest = _g104_file_sha256(path)
        finally:
            Path(tmp_path).unlink(missing_ok=True)
        if digest == expected_sha256:
            return "already_present"
        raise RuntimeError("g104 publish refused: existing file hash mismatch: " + str(path))
    Path(tmp_path).unlink(missing_ok=True)
    return "published"


def register_g104_routes(app, connect, require_actor, audit, normalize_role=None):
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
    manager = require_roles("manager", "executive")
    # Batch B defined only executive/manager/g104_read; allow both hq_finance
    # and manager (plus executive) for S9 book & S10 report-exemption creation,
    # while confirmations/closures/determinations remain executive-only.
    hq_finance = require_roles("hq_finance", "manager", "executive")
    explainer_or_manager = require_roles("advisor", "manager", "executive")
    g104_read = require_roles("executive", "hq_finance", "manager")

    # R2-03 (Stage2 R3 E1): the 03 service identity is a dedicated
    # internal token (env G103_SERVICE_TOKEN), NOT a user session role.
    # The system has no other service-token mechanism (auth is
    # session-cookie + account_role only), so this is the minimal
    # carrier: register-03 and its idempotent retry accept ONLY this
    # identity; an ordinary manager/executive session cannot act as 03.
    # Unconfigured token = fail-closed for everyone.
    class _G103ServiceActor:
        user_id = None
        account_role = "g103_service"
        store_id = None

    SERVICE_03_ACTOR = _G103ServiceActor()

    def service_03(x_g103_service_token: str = Header(
            default=None, alias="X-G103-Service-Token")):
        expected = os.environ.get("G103_SERVICE_TOKEN")
        if (not expected or not x_g103_service_token
                or not hmac.compare_digest(str(x_g103_service_token),
                                           str(expected))):
            raise HTTPException(
                403, "この操作を行う権限がありません（03サービス身份が必要です）")
        return SERVICE_03_ACTOR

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
        values = dict(
            values,
            tenant_id=TENANT_ID,
            created_by=actor.user_id if actor else None,
            updated_by=actor.user_id if actor else None,
        )
        placeholders = ", ".join("?" for _ in values)
        return db.execute(
            f"INSERT INTO {table} ({', '.join(values)}) VALUES ({placeholders})",
            tuple(values.values()),
        ).lastrowid

    def update(db, actor, table, row, values, *, bump_version=True):
        if not values:
            return
        assignments = ", ".join(f"{key}=?" for key in values)
        ver_clause = ", version=version+1" if bump_version else ""
        result = db.execute(
            f"""UPDATE {table} SET {assignments}, updated_by=?, updated_at=UTC_TIMESTAMP(6){ver_clause}
                WHERE tenant_id=? AND id=? AND version=?""",
            (
                *values.values(),
                actor.user_id if actor else None,
                TENANT_ID,
                row["id"],
                row["version"],
            ),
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

    def audit104(db, actor, action, target_type, target_id, *,
                 result="SUCCEEDED", ref=None, note=None):
        detail = {"result": result}
        if ref is not None:
            detail["ref"] = ref
        if note is not None:
            detail["note"] = note
        # R4-07 (R3-R2-03-02): an actor with no user row (the 03 service
        # identity) must be classified by its explicit account role via
        # actor_role_override; passing only user_id=None made the public
        # audit classify register-03 rows as generic 'system' instead of
        # the distinct 'g103_service' identity.
        role_override = None
        if actor is not None and getattr(actor, "user_id", None) is None:
            role_override = getattr(actor, "account_role", None) or None
        return audit(
            db,
            actor.user_id if actor else None,
            action,
            target_type,
            target_id,
            json.dumps(detail, ensure_ascii=False, default=str),
            actor_role_override=role_override,
        )

    def reject_audit(actor, action, target_type, target_id, reason, *,
                     extra=None):
        detail = {"result": "REJECTED", "reason": reason}
        if extra is not None:
            detail.update(extra)
        detail_json = json.dumps(detail, ensure_ascii=False, default=str)
        with connect() as db2:
            has_events = db2.execute(
                """SELECT 1 FROM information_schema.TABLES
                   WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='audit_events'"""
            ).fetchone()
            if has_events is None:
                return None
            return audit(
                db2,
                actor.user_id if actor else None,
                action,
                target_type,
                target_id,
                detail_json,
                result="REJECTED",
                error_code=str(action).upper().replace(".", "_")[:80],
            )

    def _storage_dir():
        path = os.environ.get("ATTACHMENT_STORAGE_DIR", "/app/attachments")
        os.makedirs(path, exist_ok=True)
        return path

    def _require_physical_evidence(sf):
        # R4-02 (R3-M13-01, second half): a registered hash in
        # stored_files is NOT physical verification. Correction
        # evidence must be an ACTIVE stored file whose physical bytes
        # hash to the registered sha256 -- the same standard the
        # R2-03 registration path applies to generated files.
        if sf["status"] != "ACTIVE":
            invalid("証憑ファイルが有効な状態ではありません"
                    "（更正証憑には ACTIVE なファイルが必要です）")
        physical_path = os.path.join(_storage_dir(), sf["storage_key"])
        if not os.path.isfile(physical_path):
            invalid("証憑ファイルの実物が見つかりません")
        if _g104_file_sha256(physical_path) != sf["sha256"]:
            invalid("証憑ファイル実物のハッシュが登記ハッシュと一致しません")
        return sf

    def _physically_verified_evidence_file(db, evidence_file_id):
        return _require_physical_evidence(
            get(db, "stored_files", evidence_file_id))

    def _store_instance_pdf(db, actor, inst, doc_number, publish):
        pdf, digest = _build_instance_pdf_bytes(inst, doc_number)
        stamp = _now_utc().strftime("%Y%m%d%H%M%S%f")
        storage_key = (
            f"g104/instances/{inst['id']}-{stamp}-{uuid.uuid4().hex[:8]}.pdf"
        )
        path = os.path.join(_storage_dir(), storage_key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp_path = path + f".tmp-{uuid.uuid4().hex[:8]}"
        try:
            with open(tmp_path, "wb") as handle:
                handle.write(pdf)
            file_id = insert(db, actor, "stored_files", dict(
                storage_key=storage_key,
                original_name=f"{doc_number}.pdf",
                mime_type="application/pdf",
                size_bytes=len(pdf),
                sha256=digest,
                uploaded_by=actor.user_id,
                status="ACTIVE",
            ))
            publish.append((tmp_path, path, digest))
        except Exception:
            Path(tmp_path).unlink(missing_ok=True)
            raise
        return file_id, digest

    # ------------------------------------------------------------------
    # S2: Applicability determinations and legal confirmations
    # ------------------------------------------------------------------
    def lq_status(db, lq_id):
        row = db.execute(
            """SELECT status FROM legal_confirmation_records
               WHERE tenant_id=? AND lq_id=?""",
            (TENANT_ID, lq_id),
        ).fetchone()
        return row["status"] if row is not None else "UNRESOLVED"

    def lq_version_at(db, lq_id, when_dt):
        return db.execute(
            """SELECT * FROM legal_confirmation_versions
               WHERE tenant_id=? AND lq_id=? AND applicability='EFFECTIVE'
                 AND effective_from <= ? AND (effective_to IS NULL OR effective_to > ?)
               ORDER BY version_no DESC LIMIT 1""",
            (TENANT_ID, lq_id, when_dt, when_dt),
        ).fetchone()

    # R4-03/R4-04 (R3-M20-01..03): exactly one LQ governs a category of
    # explanations -- LQ-02 governs PHONE explanations of
    # EXPLANATION_CHANGE documents (see the completion gate in
    # create_explanation). Corrections and historical reviews filed
    # under any other LQ have no governed explanations.
    LQ_GOVERNED = {"LQ-02": ("PHONE", "EXPLANATION_CHANGE")}

    def _lq_correction_covering(db, lq_id, when_dt):
        return db.execute(
            """SELECT * FROM legal_confirmation_corrections
               WHERE tenant_id=? AND lq_id=?
                 AND (affected_from IS NULL OR affected_from <= ?)
                 AND (affected_to IS NULL OR affected_to > ?)
               ORDER BY id LIMIT 1""",
            (TENANT_ID, lq_id, when_dt, when_dt),
        ).fetchone()

    def _expl_fact_dt(row):
        ended = row["ended_at"]
        if ended is not None:
            return _check_datetime(ended, "ended_at") \
                if isinstance(ended, str) else ended
        ended_on = row["ended_on"]
        if ended_on is not None:
            day = ended_on if type(ended_on) is date \
                else _check_datetime(ended_on, "ended_on")
            if isinstance(day, datetime):
                day = day.date()
            # A DATE fact denotes the whole JST natural day (R4-01);
            # its interval starts at D-1 15:00 UTC.
            return datetime(day.year, day.month, day.day) \
                - timedelta(hours=9)
        started = row["started_at"]
        if started is not None:
            return _check_datetime(started, "started_at") \
                if isinstance(started, str) else started
        return None

    def lq_status_at(db, lq_id, when_dt):
        version = lq_version_at(db, lq_id, when_dt)
        if version is not None:
            # R4-03 (R3-M20-02): a confirmed original-determination
            # error covering this instant withdraws the version's
            # compliance effect for that interval. The version row
            # itself is preserved; it just no longer proves CONFIRMED.
            if _lq_correction_covering(db, lq_id, when_dt) is not None:
                return "UNRESOLVED", "CORRECTED", version
            return version["status"], "EFFECTIVE", version
        rows = db.execute(
            """SELECT DISTINCT applicability FROM legal_confirmation_versions
               WHERE tenant_id=? AND lq_id=?""",
            (TENANT_ID, lq_id),
        ).fetchall()
        kinds = {row["applicability"] for row in rows}
        if "HISTORICAL_UNCONFIRMED" in kinds or (
            "EFFECTIVE" not in kinds and db.execute(
                "SELECT id FROM legal_confirmation_records WHERE tenant_id=? AND lq_id=?",
                (TENANT_ID, lq_id),
            ).fetchone() is not None
        ):
            return "UNRESOLVED", "HISTORICAL_UNCONFIRMED", None
        return "UNRESOLVED", "UNCONFIRMED", None

    @router.post("/applicability", status_code=201)
    def create_applicability(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("contract_id", "duty_kind", "conclusion", "basis"),
            required=("contract_id", "duty_kind", "conclusion", "basis"),
        )
        if not _is_int(values["contract_id"]):
            invalid("contract_id は整数で指定してください")
        duty_kind = values["duty_kind"]
        conclusion = values["conclusion"]
        if not isinstance(duty_kind, str) or duty_kind not in DUTY_KINDS:
            invalid("duty_kind が正しくありません")
        change_modes = {"FULL", "DELTA", "NONE"}
        allowed = (change_modes if duty_kind == "EXPLANATION_CHANGE"
                   else APPLICABILITY_CONCLUSIONS - change_modes)
        if not isinstance(conclusion, str) or conclusion not in allowed:
            invalid("conclusion が duty_kind と一致しません")
        basis = _check_str(values["basis"], "basis", 10000)
        try:
            parsed = json.loads(basis)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and (parsed.keys() & {
            "confirmed_by_executive", "confirmed_by", "confirmed_at", "confirm_note",
        }):
            invalid("確認情報は承認操作でのみ登録できます")
        if duty_kind == "REPORT" and conclusion == "NOT_APPLICABLE" and (
            isinstance(parsed, dict) and "complaint_id" in parsed
        ):
            invalid("苦情の除外判定には exclude-from-report を使用してください")
        if duty_kind == "EXPLANATION_CHANGE" and conclusion == "NONE":
            invalid("変更説明不要の確認には change-determinations を使用してください")

        def operation(db):
            get(db, "management_contracts", values["contract_id"])
            row_id = insert(db, actor, "applicability_determinations", dict(
                contract_id=values["contract_id"],
                duty_kind=values["duty_kind"],
                conclusion=values["conclusion"],
                basis=values["basis"],
                determined_by=actor.user_id,
                determined_at=_now_utc(),
                status="ACTIVE",
            ))
            audit104(
                db, actor, "g104.applicability.create",
                "applicability_determinations", row_id,
                ref=f"contract:{values['contract_id']}:{values['duty_kind']}",
            )
            return dict(get(db, "applicability_determinations", row_id))

        return write(operation)

    @router.get("/applicability", dependencies=[Depends(g104_read)])
    def list_applicability(contract_id: Optional[int] = None):
        with connect() as db:
            if contract_id is not None:
                rows = db.execute(
                    """SELECT * FROM applicability_determinations
                       WHERE tenant_id=? AND contract_id=? ORDER BY id""",
                    (TENANT_ID, contract_id),
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT * FROM applicability_determinations
                       WHERE tenant_id=? ORDER BY id""",
                    (TENANT_ID,),
                ).fetchall()
            return [_historical_applicability_view(db, row) for row in rows]

    @router.post("/legal-confirmations")
    def upsert_legal_confirmation(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("lq_id", "status", "owner", "basis_ref", "scope", "effective_from"),
            required=("lq_id", "status", "owner", "basis_ref", "scope"),
        )
        _check_str(values["lq_id"], "lq_id", 16)
        if not isinstance(values["status"], str) or values["status"] not in LQ_STATUSES:
            invalid("status が正しくありません")
        _check_str(values["owner"], "owner", 120)
        _check_str(values["basis_ref"], "basis_ref", 10000)
        _check_str(values["scope"], "scope", 10000)

        requested_from = (
            _check_datetime(values["effective_from"], "effective_from")
            if "effective_from" in values else None
        )

        def operation(db):
            now = _now_utc()
            existing = db.execute(
                """SELECT * FROM legal_confirmation_records
                   WHERE tenant_id=? AND lq_id=? FOR UPDATE""",
                (TENANT_ID, values["lq_id"]),
            ).fetchone()
            effective_from = requested_from if requested_from is not None else now
            versions = db.execute(
                """SELECT * FROM legal_confirmation_versions
                   WHERE tenant_id=? AND lq_id=? ORDER BY version_no""",
                (TENANT_ID, values["lq_id"]),
            ).fetchall()
            effective_versions = [v for v in versions if v["applicability"] == "EFFECTIVE"]
            if effective_versions and effective_from <= max(
                v["effective_from"] for v in effective_versions
            ):
                invalid("effective_from は最新の版の発効時刻より後である必要があります")
            # R4-03 (R3-M20-01): an ordinary confirmation must not be
            # backdated over an already-recorded governed explanation
            # fact that was NOT judged CONFIRMED at its fact time (no
            # covering CONFIRMED version, or the covering version has
            # since been impugned by a correction). Such history can
            # only be legitimised through the dedicated historical
            # review procedure, never by an ordinary status switch.
            governed = LQ_GOVERNED.get(values["lq_id"])
            # R5-03-A (STAGE0-M20, GPT ruling
            # SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208): the
            # anti-backdating rule is intrinsic to this upsert and
            # must NOT depend on any explanation fact being recorded
            # yet (the R4-03 fact scan below left GPT's five-step
            # bypass open: backdate first, register the historical
            # explanation afterwards). An ordinary CONFIRMED version
            # for a governed LQ must not create NEW coverage over an
            # already-elapsed period: every segment of
            # [effective_from, now) must already be CONFIRMED-covered
            # by pre-existing versions (coverage impugned by a
            # correction does not count -- lq_status_at already
            # reflects that). Statuses are piecewise constant between
            # version and correction boundaries, so checking every
            # segment start inside the interval is exact.
            # Future-effective registrations and continuations over
            # already-confirmed periods are unaffected. Retroactive
            # legitimisation remains reserved to the historical
            # review procedure; the correction path is not this path.
            if governed is not None and values["status"] == "CONFIRMED" \
                    and effective_from < now:
                points = {effective_from}
                for v in versions:
                    for col in ("effective_from", "effective_to"):
                        boundary = v[col]
                        if boundary is None:
                            continue
                        if isinstance(boundary, str):
                            boundary = _check_datetime(boundary, col)
                        if effective_from < boundary < now:
                            points.add(boundary)
                corr_rows = db.execute(
                    """SELECT affected_from, affected_to
                       FROM legal_confirmation_corrections
                       WHERE tenant_id=? AND lq_id=?""",
                    (TENANT_ID, values["lq_id"]),
                ).fetchall()
                for crow in corr_rows:
                    for col in ("affected_from", "affected_to"):
                        boundary = crow[col]
                        if boundary is None:
                            continue
                        if isinstance(boundary, str):
                            boundary = _check_datetime(boundary, col)
                        if effective_from < boundary < now:
                            points.add(boundary)
                for point in sorted(points):
                    if lq_status_at(db, values["lq_id"], point)[0] != "CONFIRMED":
                        invalid(
                            "effective_from を、既存の版で CONFIRMED として"
                            "カバーされていない経過期間に遡って設定することは"
                            "できません（履歴の適法化は履歴審査手続でのみ可能です）"
                        )
            if governed is not None:
                fact_rows = db.execute(
                    """SELECT e.ended_at, e.ended_on, e.started_at
                       FROM explanation_records e
                       JOIN document_instances i
                         ON i.tenant_id=e.tenant_id AND i.id=e.instance_id
                       WHERE e.tenant_id=? AND e.method=?
                         AND i.document_type=?""",
                    (TENANT_ID, governed[0], governed[1]),
                ).fetchall()
                for fact_row in fact_rows:
                    fact_dt = _expl_fact_dt(fact_row)
                    if fact_dt is None or effective_from > fact_dt:
                        continue
                    covering = lq_version_at(db, values["lq_id"], fact_dt)
                    if (
                        covering is not None
                        and covering["status"] == "CONFIRMED"
                        and _lq_correction_covering(
                            db, values["lq_id"], fact_dt) is None
                    ):
                        continue
                    invalid(
                        "effective_from を、記録済みの未確認期間の説明事実"
                        "より前に遡って設定することはできません"
                        "（履歴の適法化は履歴審査手続でのみ可能です）"
                    )
            entry = {
                "status": values["status"],
                "owner": values["owner"],
                "basis_ref": values["basis_ref"],
                "scope": values["scope"],
                "decided_by": actor.user_id,
                "decided_at": now.isoformat() + "Z",
            }
            if existing is None:
                row_id = insert(db, actor, "legal_confirmation_records", dict(
                    lq_id=values["lq_id"],
                    status=values["status"],
                    owner=values["owner"],
                    basis_ref=values["basis_ref"],
                    scope=values["scope"],
                    decided_by=actor.user_id,
                    decided_at=now,
                    history=canonical_json([entry]),
                ))
            else:
                hist = _parse_json(existing["history"], [])
                if not isinstance(hist, list):
                    hist = []
                hist.append(entry)
                update(db, actor, "legal_confirmation_records", existing, dict(
                    status=values["status"],
                    owner=values["owner"],
                    basis_ref=values["basis_ref"],
                    scope=values["scope"],
                    decided_by=actor.user_id,
                    decided_at=now,
                    history=canonical_json(hist),
                ))
                row_id = existing["id"]
            for version in effective_versions:
                if version["effective_to"] is None:
                    update(db, actor, "legal_confirmation_versions", version,
                           dict(effective_to=effective_from))
            version_id = insert(db, actor, "legal_confirmation_versions", dict(
                entry,
                lq_record_id=row_id,
                lq_id=values["lq_id"],
                version_no=(versions[-1]["version_no"] if versions else 0) + 1,
                decided_at=now,
                effective_from=effective_from,
                effective_to=None,
                applicability="EFFECTIVE",
            ))
            audit104(
                db, actor, "g104.legal_confirmations.upsert",
                "legal_confirmation_records", row_id,
                ref=f"{values['lq_id']}:{values['status']}",
            )
            record = _deserialize_row(
                get(db, "legal_confirmation_records", row_id), ("history",),
            )

            record["current_version"] = dict(get(db, "legal_confirmation_versions", version_id))
            return record

        return write(operation)

    @router.get("/legal-confirmations", dependencies=[Depends(g104_read)])
    def list_legal_confirmations():
        with connect() as db:
            rows = db.execute(
                """SELECT r.*, CASE WHEN EXISTS (
                       SELECT 1 FROM legal_confirmation_versions v
                       WHERE v.tenant_id=r.tenant_id AND v.lq_id=r.lq_id
                         AND v.applicability='EFFECTIVE'
                   ) THEN 'EFFECTIVE' ELSE 'HISTORICAL_UNCONFIRMED' END AS historical_applicability
                   FROM legal_confirmation_records r WHERE r.tenant_id=? ORDER BY r.id""",
                (TENANT_ID,),
            ).fetchall()
            return [_deserialize_row(r, ("history",)) for r in rows]

    @router.get("/legal-confirmations/{lq_id}/versions", dependencies=[Depends(g104_read)])
    def list_legal_confirmation_versions(lq_id: str):
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM legal_confirmation_versions
                   WHERE tenant_id=? AND lq_id=? ORDER BY version_no""",
                (TENANT_ID, lq_id),
            ).fetchall()
            return [dict(row) for row in rows]

    @router.get("/legal-confirmations/{lq_id}/at", dependencies=[Depends(g104_read)])
    def legal_confirmation_at(lq_id: str, at: Optional[str] = None):
        when_dt = _check_datetime(at, "at")
        with connect() as db:
            status, applicability, version = lq_status_at(db, lq_id, when_dt)
            return dict(lq_id=lq_id, at=at, status=status, applicability=applicability,
                        version=dict(version) if version is not None else None)

    def lq_reason_and_evidence(values):
        if not isinstance(values["reason"], str) or not values["reason"].strip():
            invalid("理由を入力してください")
        if not _is_int(values["evidence_file_id"]):
            invalid("evidence_file_id は整数で指定してください")
        return values["reason"].strip()

    def lq_evidence_file(db, evidence_file_id):
        try:
            return get(db, "stored_files", evidence_file_id)
        except HTTPException as error:
            if error.status_code == 404:
                invalid("指定された証憑ファイルが見つかりません")
            raise

    @router.post("/legal-confirmations/{lq_id}/corrections", status_code=201)
    def correct_legal_confirmation(lq_id: str, payload: dict, actor=Depends(manager)):
        _check_str(lq_id, "lq_id", 16)
        fields = ("correction_kind", "reason", "evidence_file_id", "affected_from", "affected_to")
        values = body_of(payload, fields, required=fields)
        if values["correction_kind"] != "ORIGINAL_DETERMINATION_ERROR":
            invalid("correction_kind は ORIGINAL_DETERMINATION_ERROR を指定してください")
        reason = lq_reason_and_evidence(values)
        affected_from = _check_datetime(values["affected_from"], "affected_from")
        affected_to = _check_datetime(values["affected_to"], "affected_to")
        if affected_from >= affected_to:
            invalid("affected_to は affected_from より後である必要があります")

        def operation(db):
            evidence = _require_physical_evidence(
                lq_evidence_file(db, values["evidence_file_id"]))
            correction_id = insert(db, actor, "legal_confirmation_corrections", dict(
                lq_id=lq_id,
                correction_kind=values["correction_kind"],
                reason=reason,
                evidence_file_id=evidence["id"],
                evidence_sha256=evidence["sha256"],
                corrected_by=actor.user_id,
                corrected_at=_now_utc(),
                affected_from=affected_from,
                affected_to=affected_to,
            ))
            audit104(
                db, actor, "g104.legal_confirmations.correction",
                "legal_confirmation_corrections", correction_id, ref=lq_id,
            )
            # Lock affected explanations before checking for tasks across corrections.
            # R4-04 (R3-M20-03): the scan is bound by the corrected
            # LQ's actual association -- only explanations of the
            # category this LQ governs, and only those whose fact time
            # was actually judged under an EFFECTIVE CONFIRMED version
            # of this LQ. A correction under an LQ with no governed
            # category sweeps nothing.
            governed = LQ_GOVERNED.get(lq_id)
            affected = []
            if governed is not None:
                # R5-01-B: the SQL pre-filter must not exclude a DATE
                # fact whose JST natural day overlaps the correction
                # window: a DATE denotes [D-1 15:00Z, D 15:00Z) on the
                # UTC axis, while CAST(ended_on AS DATETIME) places it
                # at UTC midnight, so a window such as
                # 2026-11-19T16:00Z..18:00Z vs DATE 2026-11-20 was
                # lost by the unwidened pre-filter. Widen the SQL
                # window by one day on both sides and make the precise
                # overlap judgement in code on _fact_interval.
                scan_from = affected_from - timedelta(days=1)
                scan_to = affected_to + timedelta(days=1)
                candidates = db.execute(
                    """SELECT e.id, e.instance_id, e.ended_at, e.ended_on,
                              e.started_at
                       FROM explanation_records e
                       JOIN document_instances i ON i.tenant_id=e.tenant_id AND i.id=e.instance_id
                       WHERE e.tenant_id=? AND e.method=? AND e.outcome='COMPLETED'
                         AND i.document_type=?
                         AND COALESCE(e.ended_at, CAST(e.ended_on AS DATETIME(6)), e.started_at) >= ?
                         AND COALESCE(e.ended_at, CAST(e.ended_on AS DATETIME(6)), e.started_at) < ?
                       ORDER BY e.id FOR UPDATE OF e""",
                    (TENANT_ID, governed[0], governed[1],
                     scan_from, scan_to),
                ).fetchall()
                win_lo, _ = _fact_interval(affected_from)
                win_hi, _ = _fact_interval(affected_to)
                for candidate in candidates:
                    fact_dt = _expl_fact_dt(candidate)
                    if fact_dt is None:
                        continue
                    raw_fact = (candidate["ended_at"]
                                if candidate["ended_at"] is not None
                                else candidate["ended_on"]
                                if candidate["ended_on"] is not None
                                else candidate["started_at"])
                    if raw_fact is None:
                        continue
                    fact_value = _check_fact_time(raw_fact, "ended_at")
                    f_lo, f_hi = _fact_interval(fact_value)
                    if f_lo == f_hi:
                        # A point fact is covered iff it lies in
                        # [affected_from, affected_to).
                        overlaps = win_lo <= f_lo < win_hi
                    else:
                        # A DATE fact is covered iff its JST-day
                        # interval overlaps the correction window.
                        overlaps = f_lo < win_hi and win_lo < f_hi
                    if not overlaps:
                        continue
                    version = lq_version_at(db, lq_id, fact_dt)
                    if version is not None and version["status"] == "CONFIRMED":
                        affected.append(candidate)
            for explanation in affected:
                task = db.execute(
                    """SELECT id FROM legal_confirmation_correction_tasks
                       WHERE tenant_id=? AND explanation_record_id=? LIMIT 1""",
                    (TENANT_ID, explanation["id"]),
                ).fetchone()
                if task is not None:
                    continue
                try:
                    insert(db, actor, "legal_confirmation_correction_tasks", dict(
                        correction_id=correction_id,
                        lq_id=lq_id,
                        explanation_record_id=explanation["id"],
                        instance_id=explanation["instance_id"],
                        task_kind="LQ_DETERMINATION_ERROR_REVIEW",
                        status="OPEN",
                        detail=reason,
                    ))
                except IntegrityError as error:
                    if error.args[0] != 1062:
                        raise
            return dict(get(db, "legal_confirmation_corrections", correction_id))

        return write(operation)

    @router.get("/legal-confirmations/{lq_id}/correction-tasks", dependencies=[Depends(g104_read)])
    def list_legal_confirmation_correction_tasks(lq_id: str):
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM legal_confirmation_correction_tasks
                   WHERE tenant_id=? AND lq_id=? ORDER BY id""",
                (TENANT_ID, lq_id),
            ).fetchall()
            return [dict(row) for row in rows]

    @router.post("/legal-confirmations/{lq_id}/historical-reviews", status_code=201)
    def review_legal_confirmation_history(lq_id: str, payload: dict, actor=Depends(manager)):
        _check_str(lq_id, "lq_id", 16)
        fields = ("explanation_id", "decision", "reason", "evidence_file_id")
        values = body_of(payload, fields, required=fields)
        if values["decision"] not in ("LEGITIMATE", "NOT_LEGITIMATE"):
            invalid("decision が正しくありません")
        if not _is_int(values["explanation_id"]):
            invalid("explanation_id は整数で指定してください")
        reason = lq_reason_and_evidence(values)

        def operation(db):
            explanation = db.execute(
                """SELECT e.id, e.instance_id, e.method,
                          i.document_type AS instance_type
                   FROM explanation_records e
                   JOIN document_instances i
                     ON i.tenant_id=e.tenant_id AND i.id=e.instance_id
                   WHERE e.tenant_id=? AND e.id=? FOR UPDATE OF e""",
                (TENANT_ID, values["explanation_id"]),
            ).fetchone()
            if explanation is None:
                invalid("対象の説明記録が見つかりません")
            # R4-04 (R3-M20-03): a historical review is bound to the
            # LQ that governs the explanation's category. A review
            # filed under another LQ, or against an explanation of a
            # category the LQ does not govern, is refused and can
            # never take effect.
            governed = LQ_GOVERNED.get(lq_id)
            if governed is None or (
                explanation["method"], explanation["instance_type"]
            ) != governed:
                invalid(
                    "履歴審査は、対象の説明区分を統治する法務確認"
                    "（LQ）に対してのみ登録できます"
                )
            existing = db.execute(
                """SELECT id FROM legal_confirmation_historical_reviews
                   WHERE tenant_id=? AND explanation_record_id=?""",
                (TENANT_ID, explanation["id"]),
            ).fetchone()
            if existing is not None:
                conflict("この説明記録の履歴審査は既に登録されています")
            # R5-04-B (STAGE0-M20, GPT ruling
            # SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208): the
            # historical-review entry applies the SAME physical
            # evidence verification as the correction entry (R4-02):
            # the stored file must be ACTIVE and its physical bytes
            # must hash to the registered sha256. Reading registered
            # metadata alone is not verification.
            evidence = _require_physical_evidence(
                lq_evidence_file(db, values["evidence_file_id"]))
            review_id = insert(db, actor, "legal_confirmation_historical_reviews", dict(
                lq_id=lq_id,
                explanation_record_id=explanation["id"],
                instance_id=explanation["instance_id"],
                decision=values["decision"],
                reason=reason,
                evidence_file_id=evidence["id"],
                evidence_sha256=evidence["sha256"],
                reviewed_by=actor.user_id,
                reviewed_at=_now_utc(),
            ))
            audit104(
                db, actor, "g104.legal_confirmations.historical_review",
                "legal_confirmation_historical_reviews", review_id, ref=lq_id,
            )
            return dict(get(db, "legal_confirmation_historical_reviews", review_id))

        return write(operation)

    @router.get("/legal-confirmations/{lq_id}/historical-reviews", dependencies=[Depends(g104_read)])
    def list_legal_confirmation_historical_reviews(lq_id: str):
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM legal_confirmation_historical_reviews
                   WHERE tenant_id=? AND lq_id=? ORDER BY id""",
                (TENANT_ID, lq_id),
            ).fetchall()
            return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # S3: Document types, templates, versions, and statutory baselines
    # ------------------------------------------------------------------
    @router.post("/document-types", status_code=201)
    def create_document_type(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("document_type", "legal_class"),
            required=("document_type", "legal_class"),
        )
        doc_type = values["document_type"]
        if not isinstance(doc_type, str) or doc_type not in LEGAL_CLASS_BY_DOCUMENT_TYPE:
            invalid("未知の document_type です")
        expected_class = LEGAL_CLASS_BY_DOCUMENT_TYPE[doc_type]
        if values["legal_class"] != expected_class:
            invalid(
                f"document_type {doc_type} の legal_class は "
                f"{expected_class} である必要があります"
            )

        def operation(db):
            row_id = insert(db, actor, "document_types", dict(
                document_type=doc_type,
                legal_class=expected_class,
                status="ACTIVE",
            ))
            audit104(
                db, actor, "g104.document_types.create",
                "document_types", row_id, ref=doc_type,
            )
            return dict(get(db, "document_types", row_id))

        return write(operation)

    @router.post("/document-types/{type_id}/default-template")
    def set_default_template(type_id: int, payload: dict,
                             actor=Depends(manager)):
        values = body_of(payload, ("template_id", "default_template_id"))
        tpl_id = values.get("template_id")
        if tpl_id is None:
            tpl_id = values.get("default_template_id")
        if not _is_int(tpl_id):
            invalid("template_id は整数で指定してください")

        def operation(db):
            dtype = get(db, "document_types", type_id, lock=True)
            tmpl = get(db, "document_templates", tpl_id)
            if tmpl["document_type"] != dtype["document_type"]:
                invalid("テンプレートの document_type が文書種別と一致しません")
            update(db, actor, "document_types", dtype, {
                "default_template_id": tmpl["id"],
            })
            audit104(
                db, actor, "g104.document_types.default_template",
                "document_types", type_id, ref=f"template:{tmpl['id']}",
            )
            return dict(get(db, "document_types", type_id))

        return write(operation)

    @router.get("/document-types", dependencies=[Depends(g104_read)])
    def list_document_types():
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM document_types WHERE tenant_id=? ORDER BY id",
                (TENANT_ID,),
            ).fetchall()
            return [dict(r) for r in rows]

    @router.post("/templates", status_code=201)
    def create_template(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("document_type", "template_name", "description"),
            required=("document_type", "template_name"),
        )
        _check_str(values["document_type"], "document_type", 48)
        _check_str(values["template_name"], "template_name", 160)
        if values.get("description") is not None and not isinstance(values["description"], str):
            invalid("description が正しくありません")

        def operation(db):
            dtype = db.execute(
                """SELECT * FROM document_types
                   WHERE tenant_id=? AND document_type=?""",
                (TENANT_ID, values["document_type"]),
            ).fetchone()
            if dtype is None:
                invalid("指定された document_type は登録されていません")
            row_id = insert(db, actor, "document_templates", dict(
                document_type=values["document_type"],
                template_name=values["template_name"],
                description=values.get("description"),
                status="ACTIVE",
            ))
            audit104(
                db, actor, "g104.templates.create",
                "document_templates", row_id, ref=values["document_type"],
            )
            return dict(get(db, "document_templates", row_id))

        return write(operation)

    @router.get("/templates", dependencies=[Depends(g104_read)])
    def list_templates(document_type: Optional[str] = None):
        with connect() as db:
            if document_type is not None:
                rows = db.execute(
                    """SELECT * FROM document_templates
                       WHERE tenant_id=? AND document_type=? ORDER BY id""",
                    (TENANT_ID, document_type),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM document_templates WHERE tenant_id=? ORDER BY id",
                    (TENANT_ID,),
                ).fetchall()
            return [dict(r) for r in rows]

    def _template_version_view(row):
        return _deserialize_row(row, ("body_definition", "legal_source_refs"))

    @router.post("/templates/{template_id}/versions", status_code=201)
    def create_template_version(template_id: int, payload: dict,
                                actor=Depends(manager)):
        values = body_of(
            payload,
            (
                "body_definition", "layout_file_id", "legal_source_refs",
                "planned_from", "planned_to", "version_no",
            ),
            required=("body_definition", "legal_source_refs", "planned_from"),
        )
        body_def = values["body_definition"]
        if not isinstance(body_def, dict):
            invalid("body_definition は JSON オブジェクトで指定してください")
        legal_refs = values["legal_source_refs"]
        if not isinstance(legal_refs, (dict, list)):
            invalid("legal_source_refs が正しくありません")
        planned_from = _check_date(values["planned_from"], "planned_from")
        planned_to = (
            _check_date(values["planned_to"], "planned_to")
            if values.get("planned_to") is not None else None
        )
        if planned_to is not None and planned_to < planned_from:
            invalid("planned_to は planned_from 以降である必要があります")
        layout_file_id = values.get("layout_file_id")
        if layout_file_id is not None and not _is_int(layout_file_id):
            invalid("layout_file_id は整数で指定してください")
        if values.get("version_no") is not None and (
            not _is_int(values["version_no"]) or values["version_no"] < 1
        ):
            invalid("version_no は1以上の整数で指定してください")

        def operation(db):
            get(db, "document_templates", template_id, lock=True)
            layout_sha = ""
            if layout_file_id is not None:
                sf = get(db, "stored_files", layout_file_id)
                layout_sha = sf["sha256"]
            version_no = values.get("version_no")
            if version_no is None:
                max_row = db.execute(
                    """SELECT COALESCE(MAX(version_no), 0) AS m
                       FROM document_template_versions
                       WHERE tenant_id=? AND template_id=? FOR UPDATE""",
                    (TENANT_ID, template_id),
                ).fetchone()
                version_no = int(max_row["m"]) + 1
            content_hash = template_version_content_hash(
                body_def, layout_sha, legal_refs,
            )
            row_id = insert(db, actor, "document_template_versions", dict(
                template_id=template_id,
                version_no=version_no,
                body_definition=canonical_json(body_def),
                layout_file_id=layout_file_id,
                content_hash=content_hash,
                legal_source_refs=canonical_json(legal_refs),
                planned_from=planned_from,
                planned_to=planned_to,
                status="DRAFT",
            ))
            audit104(
                db, actor, "g104.template_versions.create",
                "document_template_versions", row_id,
                ref=f"template:{template_id}:v{version_no}",
            )
            return _template_version_view(
                get(db, "document_template_versions", row_id),
            )

        return write(operation)

    @router.post("/template-versions/{version_id}/revise")
    def revise_template_version(version_id: int, payload: dict,
                                actor=Depends(manager)):
        values = body_of(
            payload,
            ("body_definition", "layout_file_id", "legal_source_refs",
             "planned_from", "planned_to"),
        )

        def operation(db):
            ver = get(db, "document_template_versions", version_id, lock=True)
            if ver["status"] != "DRAFT":
                conflict(
                    f"状態 {ver['status']} のテンプレート版は変更できません"
                    "（DRAFT のみ改訂可能）"
                )
            body_def = (
                values["body_definition"]
                if "body_definition" in values
                else _parse_json(ver["body_definition"], {})
            )
            if not isinstance(body_def, dict):
                invalid("body_definition は JSON オブジェクトで指定してください")
            legal_refs = (
                values["legal_source_refs"]
                if "legal_source_refs" in values
                else _parse_json(ver["legal_source_refs"], {})
            )
            if not isinstance(legal_refs, (dict, list)):
                invalid("legal_source_refs が正しくありません")
            layout_file_id = (
                values["layout_file_id"]
                if "layout_file_id" in values
                else ver["layout_file_id"]
            )
            layout_sha = ""
            if layout_file_id is not None:
                if not _is_int(layout_file_id):
                    invalid("layout_file_id は整数で指定してください")
                layout_sha = get(db, "stored_files", layout_file_id)["sha256"]
            planned_from = (
                _check_date(values["planned_from"], "planned_from")
                if "planned_from" in values else _as_date(ver["planned_from"])
            )
            planned_to = (
                _check_date(values["planned_to"], "planned_to")
                if "planned_to" in values and values["planned_to"] is not None
                else (None if "planned_to" in values else _as_date(ver["planned_to"]))
            )
            if planned_to is not None and planned_to < planned_from:
                invalid("planned_to は planned_from 以降である必要があります")
            content_hash = template_version_content_hash(
                body_def, layout_sha, legal_refs,
            )
            update(db, actor, "document_template_versions", ver, dict(
                body_definition=canonical_json(body_def),
                layout_file_id=layout_file_id,
                legal_source_refs=canonical_json(legal_refs),
                planned_from=planned_from,
                planned_to=planned_to,
                content_hash=content_hash,
            ))
            audit104(
                db, actor, "g104.template_versions.revise",
                "document_template_versions", version_id,
            )
            return _template_version_view(
                get(db, "document_template_versions", version_id),
            )

        return write(operation)

    def template_hash_for_row(db, ver, *, legacy=False):
        layout_sha = (
            get(db, "stored_files", ver["layout_file_id"])["sha256"]
            if ver["layout_file_id"] is not None else ""
        )
        return template_version_content_hash(
            _parse_json(ver["body_definition"], {}), layout_sha,
            _parse_json(ver["legal_source_refs"], {}), legacy=legacy,
        )

    @router.post("/template-versions/{version_id}/approve")
    def approve_template_version(version_id: int,
                                 payload: Optional[dict] = Body(default=None),
                                 actor=Depends(executive)):
        values = body_of(payload or {}, ("reapprove_legacy",))

        def operation(db):
            ver = get(db, "document_template_versions", version_id, lock=True)
            status = ver["status"]
            reapprove_legacy = values.get("reapprove_legacy") is True
            allowed = ("DRAFT", "APPROVED", "ACTIVE", "SUPERSEDED") if reapprove_legacy else ("DRAFT",)
            if status not in allowed:
                conflict(f"状態 {status} のテンプレート版は承認できません")
            if ver["created_by"] == actor.user_id:
                invalid("テンプレート版の作成者と承認者は同一人物ではいけません")
            recomputed = template_hash_for_row(db, ver)
            expected = template_hash_for_row(db, ver, legacy=True) if reapprove_legacy else recomputed
            if expected != ver["content_hash"]:
                conflict(
                    "テンプレート内容ハッシュが一致しないため承認が失効しました（DC-15）"
                )
            update(db, actor, "document_template_versions", ver, dict(
                status="APPROVED" if status == "DRAFT" else status,
                approved_by=actor.user_id,
                approved_at=_now_utc(),
                content_hash=recomputed,
            ))
            audit104(
                db, actor, "g104.template_versions.approve",
                "document_template_versions", version_id,
                ref=recomputed,
                note=(f"legacy_content_hash:{expected}" if reapprove_legacy else None),
            )
            return _template_version_view(
                get(db, "document_template_versions", version_id),
            )

        return write(operation)

    @router.post("/template-versions/{version_id}/activate")
    def activate_template_version(version_id: int,
                                  payload: Optional[dict] = Body(default=None),
                                  actor=Depends(manager)):
        values = body_of(payload or {}, ("force", "activation_date"))
        activation_date = (
            _check_date(values["activation_date"], "activation_date")
            if values.get("activation_date") is not None
            else _today_jst()
        )

        def operation(db):
            ver = get(db, "document_template_versions", version_id, lock=True)
            if ver["status"] != "APPROVED":
                conflict(
                    f"状態 {ver['status']} のテンプレート版は有効化できません"
                    "（APPROVED が必要です）"
                )
            if ver["content_hash"] != template_hash_for_row(db, ver):
                conflict("テンプレート内容ハッシュが一致しないため承認が失効しました（DC-15）")
            tmpl = get(db, "document_templates", ver["template_id"], lock=True)
            others = db.execute(
                """SELECT * FROM document_template_versions
                   WHERE tenant_id=? AND template_id=? AND id<>? FOR UPDATE""",
                (TENANT_ID, ver["template_id"], version_id),
            ).fetchall()
            active_others = [r for r in others if r["status"] == "ACTIVE"]
            if len(active_others) > 1:
                conflict("複数の ACTIVE 版が存在するため切り替えできません")
            now = _now_utc()
            for old_ver in active_others:
                old_from = _as_date(old_ver["actual_from"])
                if old_from is not None and old_from > activation_date:
                    conflict(
                        "既存 ACTIVE 版の適用開始日が有効化日より後で重複しています"
                    )
                update(db, actor, "document_template_versions", old_ver, dict(
                    actual_to=activation_date,
                    status="SUPERSEDED",
                    superseded_by_version_id=ver["id"],
                ))
            update(db, actor, "document_template_versions", ver, dict(
                actual_from=activation_date,
                status="ACTIVE",
                activated_at=now,
            ))
            update(db, actor, "document_templates", tmpl, dict(
                default_version_id=ver["id"],
            ))
            audit104(
                db, actor, "g104.template_versions.activate",
                "document_template_versions", version_id,
                ref=str(activation_date),
            )
            return _template_version_view(
                get(db, "document_template_versions", version_id),
            )

        return write(operation)

    @router.get("/templates/{template_id}/versions", dependencies=[Depends(g104_read)])
    def list_versions_for_template(template_id: int):
        with connect() as db:
            get(db, "document_templates", template_id)
            rows = db.execute(
                """SELECT * FROM document_template_versions
                   WHERE tenant_id=? AND template_id=? ORDER BY version_no, id""",
                (TENANT_ID, template_id),
            ).fetchall()
            return [_template_version_view(r) for r in rows]

    @router.get("/template-versions", dependencies=[Depends(g104_read)])
    def list_template_versions(template_id: Optional[int] = None,
                               status: Optional[str] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if template_id is not None:
            clauses.append("template_id=?")
            args.append(template_id)
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM document_template_versions
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_template_version_view(r) for r in rows]

    @router.get("/template-versions/{version_id}", dependencies=[Depends(g104_read)])
    def get_template_version(version_id: int):
        with connect() as db:
            return _template_version_view(
                get(db, "document_template_versions", version_id),
            )

    @router.post("/baselines", status_code=201)
    def create_baseline(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("legal_class", "law_source_ref", "items", "version", "effective_from"),
            required=("legal_class", "law_source_ref", "items", "version", "effective_from"),
        )
        if values["legal_class"] not in LEGAL_CLASSES:
            invalid("legal_class が正しくありません")
        _check_str(values["law_source_ref"], "law_source_ref", 32)
        if not isinstance(values["items"], list):
            invalid("items は JSON 配列で指定してください")
        # RW3-M04: item_kind (supplement item 2) is passed through and
        # validated; unknown kinds are rejected, never silently stored.
        for _it in values["items"]:
            if isinstance(_it, dict) and _it.get("item_kind") is not None \
                    and _it["item_kind"] not in BASELINE_ITEM_KINDS:
                invalid(
                    "items の item_kind は IMPLEMENTATION_ITEM / "
                    "DOCUMENT_ITEM のいずれかです（RW3-M04）"
                )
        if not _is_int(values["version"]) or values["version"] < 1:
            invalid("version は1以上の整数で指定してください")
        effective_from = _check_date(values["effective_from"], "effective_from")

        def operation(db):
            row_id = insert(db, actor, "statutory_baselines", dict(
                legal_class=values["legal_class"],
                law_source_ref=values["law_source_ref"],
                items=canonical_json(values["items"]),
                effective_from=effective_from,
                status="PENDING",
                registered_by=actor.user_id,
                confirmed_by=None,
                version=values["version"],
            ))
            audit104(
                db, actor, "g104.baselines.create",
                "statutory_baselines", row_id,
                ref=f"{values['legal_class']}:v{values['version']}",
            )
            return _deserialize_row(
                get(db, "statutory_baselines", row_id), ("items",),
            )

        return write(operation)

    @router.post("/baselines/{baseline_id}/confirm")
    def confirm_baseline(baseline_id: int,
                         payload: Optional[dict] = Body(default=None),
                         actor=Depends(executive)):
        def operation(db):
            base = get(db, "statutory_baselines", baseline_id, lock=True)
            if base["registered_by"] == actor.user_id:
                invalid("基準の登録者と確認者は同一人物ではいけません")
            if base["status"] != "PENDING" and not (
                base["status"] == "ACTIVE" and base["confirmed_by"] is None
            ):
                conflict("未確認の法定基準のみ確認できます")
            update(
                db, actor, "statutory_baselines", base,
                {"confirmed_by": actor.user_id, "status": "ACTIVE"}, bump_version=False,
            )
            audit104(
                db, actor, "g104.baselines.confirm",
                "statutory_baselines", baseline_id,
            )
            return _deserialize_row(
                get(db, "statutory_baselines", baseline_id), ("items",),
            )

        return write(operation)

    @router.post("/baselines/{baseline_id}/supersede")
    def supersede_baseline(baseline_id: int,
                           payload: Optional[dict] = Body(default=None),
                           actor=Depends(manager)):
        def operation(db):
            base = get(db, "statutory_baselines", baseline_id, lock=True)
            if base["status"] == "SUPERSEDED":
                conflict("この法定基準は既に SUPERSEDED です")
            update(
                db, actor, "statutory_baselines", base,
                {"status": "SUPERSEDED"}, bump_version=False,
            )
            audit104(
                db, actor, "g104.baselines.supersede",
                "statutory_baselines", baseline_id,
            )
            return _deserialize_row(
                get(db, "statutory_baselines", baseline_id), ("items",),
            )

        return write(operation)

    @router.get("/baselines", dependencies=[Depends(g104_read)])
    def list_baselines(legal_class: Optional[str] = None,
                       status: Optional[str] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if legal_class is not None:
            clauses.append("legal_class=?")
            args.append(legal_class)
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM statutory_baselines
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_deserialize_row(r, ("items",)) for r in rows]

    # ------------------------------------------------------------------
    # S4: Document instances, second-confirm, 7-gate ISSUE, void/discard, 03 bridge
    # ------------------------------------------------------------------
    def _instance_view(row):
        out = _deserialize_row(
            row, ("subject_refs", "content_snapshot", "package_manifest"),
        )
        if out is not None:
            out["second_confirm_hash"] = out.get("approval_hash")
        return out

    def compute_instance_approval_hash(db, inst):
        snapshot = _parse_json(inst["content_snapshot"], {})
        subject_refs = _parse_json(inst["subject_refs"], {})
        ver_row = db.execute(
            """SELECT content_hash FROM document_template_versions
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, inst["template_version_id"]),
        ).fetchone()
        tpl_hash = ver_row["content_hash"] if ver_row else ""
        attachments = (
            snapshot.get("attachments", [])
            if isinstance(snapshot, dict) else []
        )
        return canonical_sha256({
            "content_hash": canonical_sha256(snapshot),
            "template_version_id": inst["template_version_id"],
            "template_content_hash": tpl_hash,
            "attachments": attachments,
            "recipient_party_id": inst["recipient_party_id"],
            "subject_refs": subject_refs,
            "source_fact_type": inst["source_fact_type"],
            "source_event_id": inst["source_event_id"],
        })

    def correction_mismatch(parent, child):
        for field in ("business_root_key", "management_contract_id", "document_type"):
            if parent[field] != child[field]:
                return f"{field} が差し替え元と一致しません"
        if child["revision_no"] <= parent["revision_no"]:
            return "revision_no は差し替え元より大きい必要があります"
        return None

    def confirmed_baseline(base):
        return (base is not None and base["confirmed_by"] is not None
                and base["confirmed_by"] != base["registered_by"])

    @router.post("/instances", status_code=201)
    def create_instance(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            (
                "document_type", "template_version_id",
                "management_contract_id", "recipient_party_id",
                "subject_refs", "business_root_key", "content_snapshot",
                "applicability_mode", "legal_applicability", "intake_kind",
                "source_fact_type", "source_event_id", "revision_no",
                "supersedes_instance_id",
            ),
            required=(
                "document_type",
                "management_contract_id", "recipient_party_id",
                "business_root_key", "content_snapshot",
            ),
        )
        _check_str(values["document_type"], "document_type", 48)
        version_id = values.get("template_version_id")
        if version_id is not None and not _is_int(version_id):
            invalid("template_version_id は整数で指定してください")
        if not _is_int(values["management_contract_id"]):
            invalid("management_contract_id は整数で指定してください")
        if not _is_int(values["recipient_party_id"]):
            invalid("recipient_party_id は整数で指定してください")
        _check_str(values["business_root_key"], "business_root_key", 191)
        if not isinstance(values["content_snapshot"], dict):
            invalid("content_snapshot は JSON オブジェクトで指定してください")
        subject_refs = values.get("subject_refs")
        if subject_refs is None:
            subject_refs = {}
        elif not isinstance(subject_refs, (dict, list)):
            invalid("subject_refs が正しくありません")
        app_mode = values.get("applicability_mode")
        if app_mode not in APPLICABILITY_MODES:
            invalid("applicability_mode が正しくありません")
        intake_kind = values.get("intake_kind") or "NORMAL"
        _check_str(intake_kind, "intake_kind", 24)
        if intake_kind == "HISTORICAL_ACCEPTED":
            invalid("intake_kind=HISTORICAL_ACCEPTED は accept-historical 専用です")
        source_fact_type = values.get("source_fact_type")
        if source_fact_type is not None and source_fact_type not in SOURCE_FACT_TYPES:
            invalid("source_fact_type が正しくありません")
        if values.get("revision_no") is not None and (
            not _is_int(values["revision_no"]) or values["revision_no"] < 1
        ):
            invalid("revision_no は1以上の整数で指定してください")
        supersedes_id = values.get("supersedes_instance_id")
        if supersedes_id is not None and not _is_int(supersedes_id):
            invalid("supersedes_instance_id は整数で指定してください")

        def operation(db):
            dtype = db.execute(
                """SELECT * FROM document_types
                   WHERE tenant_id=? AND document_type=?""",
                (TENANT_ID, values["document_type"]),
            ).fetchone()
            if dtype is None:
                invalid("指定された document_type は登録されていません")
            legal_class = dtype["legal_class"]
            legal_app = values.get("legal_applicability") or (
                "STATUTORY" if legal_class.startswith("STATUTORY_")
                else "VOLUNTARY_EQUIVALENT"
            )
            if legal_app not in LEGAL_APPLICABILITY_VALUES:
                invalid("legal_applicability が正しくありません")
            if legal_class == "FINANCIAL_STATEMENT" and (
                source_fact_type is not None or values.get("source_event_id") is not None
            ):
                invalid("03 の生成事実は register-03 で登録してください")

            if version_id is None:
                ver = db.execute(
                    """SELECT v.* FROM document_templates t
                       JOIN document_template_versions v
                         ON v.tenant_id=t.tenant_id AND v.id=t.default_version_id
                         AND v.template_id=t.id
                       WHERE t.tenant_id=? AND t.id=? AND t.document_type=?
                         AND t.status='ACTIVE' AND v.status='ACTIVE'""",
                    (TENANT_ID, dtype["default_template_id"], values["document_type"]),
                ).fetchone()
                if ver is None:
                    invalid("既定テンプレートに ACTIVE な版がありません")
            else:
                ver = get(db, "document_template_versions", version_id)
            tmpl = get(db, "document_templates", ver["template_id"])
            if tmpl["document_type"] != values["document_type"]:
                invalid("テンプレート版の document_type が一致しません")
            get(db, "management_contracts", values["management_contract_id"], lock=True)
            get(db, "parties", values["recipient_party_id"])

            root_key = values["business_root_key"]
            root_rows = db.execute(
                """SELECT * FROM document_instances
                   WHERE tenant_id=? AND business_root_key=?
                   ORDER BY revision_no FOR UPDATE""",
                (TENANT_ID, root_key),
            ).fetchall()

            if supersedes_id is not None:
                parent = get(db, "document_instances", supersedes_id, lock=True)
                if parent["status"] != "ISSUED":
                    conflict("差し替え元の文書インスタンスは ISSUED である必要があります")
                mismatch = correction_mismatch(
                    parent, dict(values, revision_no=values.get("revision_no") or parent["revision_no"] + 1),
                )
                if mismatch:
                    invalid(mismatch)
                issued_child = db.execute(
                    """SELECT id FROM document_instances
                       WHERE tenant_id=? AND supersedes_instance_id=?
                         AND status IN ('ISSUED', 'CORRECTED') FOR UPDATE""",
                    (TENANT_ID, supersedes_id),
                ).fetchone()
                if issued_child is not None:
                    conflict("差し替え元は既に後続版により改訂されています")

            explicit_rev = values.get("revision_no")
            matching = None
            if explicit_rev is None and supersedes_id is not None:
                matching = next((r for r in root_rows if r["status"] == "DRAFT"
                                 and r["supersedes_instance_id"] == supersedes_id), None)
                next_rev = (matching["revision_no"] if matching is not None
                            else max(r["revision_no"] for r in root_rows) + 1)
            else:
                next_rev = explicit_rev or 1
                matching = next((r for r in root_rows if r["revision_no"] == next_rev), None)

            row_values = dict(
                document_type=values["document_type"],
                legal_class=legal_class,
                legal_applicability=legal_app,
                applicability_mode=app_mode,
                intake_kind=intake_kind,
                template_version_id=ver["id"],
                management_contract_id=values["management_contract_id"],
                recipient_party_id=values["recipient_party_id"],
                subject_refs=subject_refs,
                business_root_key=root_key,
                revision_no=next_rev,
                supersedes_instance_id=supersedes_id,
                content_snapshot=values["content_snapshot"],
                content_hash=canonical_sha256(values["content_snapshot"]),
                source_fact_type=source_fact_type,
                source_event_id=values.get("source_event_id"),
                status="DRAFT",
            )
            if matching is not None:
                if matching["status"] == "DRAFT":
                    saved = _instance_view(matching)
                    if canonical_json({key: saved[key] for key in row_values}) == canonical_json(row_values) \
                            and saved["file_id"] is None:
                        return saved
                    conflict("同一の冪等キーで文書内容が異なります")
                conflict(
                    f"business_root_key={root_key} revision_no={next_rev} は"
                    f"既に存在します（status={matching['status']}）"
                )
            if supersedes_id is None and (root_rows or next_rev != 1):
                invalid("revision_no の後続版には差し替え元が必要です")

            row_id = insert(db, actor, "document_instances", dict(
                row_values, subject_refs=canonical_json(subject_refs),
                content_snapshot=canonical_json(values["content_snapshot"]),
            ))
            audit104(
                db, actor, "g104.instances.create",
                "document_instances", row_id,
                ref=f"{root_key}#r{next_rev}",
            )
            return _instance_view(get(db, "document_instances", row_id))

        return write(operation)

    @router.post("/instances/{instance_id}/second-confirm")
    def second_confirm_instance(instance_id: int,
                                payload: Optional[dict] = Body(default=None),
                                actor=Depends(manager)):
        def operation(db):
            inst = get(db, "document_instances", instance_id, lock=True)
            if inst["status"] != "DRAFT":
                conflict(f"状態 {inst['status']} の文書は二次確認できません")
            if inst["created_by"] == actor.user_id:
                invalid("起案者と二次確認者は同一人物ではいけません")
            approval_hash = compute_instance_approval_hash(db, inst)
            update(db, actor, "document_instances", inst, dict(
                approval_hash=approval_hash,
                second_confirmer_id=actor.user_id,
                second_confirmed_at=_now_utc(),
            ))
            audit104(
                db, actor, "g104.instances.second_confirm",
                "document_instances", instance_id, ref=approval_hash,
            )
            return _instance_view(get(db, "document_instances", instance_id))

        return write(operation)

    @router.post("/instances/{instance_id}/issue")
    def issue_instance(instance_id: int,
                       payload: Optional[dict] = Body(default=None),
                       actor=Depends(manager)):
        values = body_of(payload or {}, ("fact_date",))
        fact_date = (
            _check_date(values["fact_date"], "fact_date")
            if values.get("fact_date") is not None else _today_jst()
        )

        def fail_issue(reason, *, exc_fn=blocked):
            reject_audit(
                actor, "g104.issue.rejected", "document_instances",
                instance_id, reason,
            )
            if exc_fn is blocked:
                blocked([reason])
            exc_fn(reason)

        publish = []

        def operation(db):
            inst = get(db, "document_instances", instance_id, lock=True)
            if inst["status"] != "DRAFT":
                fail_issue(
                    f"状態 {inst['status']} の文書は発行できません（DRAFT が必要です）",
                    exc_fn=conflict,
                )

            # Gate 1: Template version applicability + baseline reference
            ver = db.execute(
                """SELECT * FROM document_template_versions
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, inst["template_version_id"]),
            ).fetchone()
            if (ver is None or ver["status"] not in ("ACTIVE", "SUPERSEDED")
                    or ver["actual_from"] is None
                    or (ver["status"] == "SUPERSEDED" and ver["actual_to"] is None)):
                fail_issue("テンプレート版に有効な実適用期間がありません（DC-14）")
            if ver["content_hash"] != template_hash_for_row(db, ver):
                fail_issue("テンプレート内容ハッシュが一致しないため承認が失効しました（DC-15）")
            start_d = _as_date(ver["actual_from"])
            end_d = _as_date(ver["actual_to"])
            if (start_d is not None and fact_date < start_d) or (
                end_d is not None and fact_date > end_d
            ):
                fail_issue(
                    f"テンプレート版の適用期間（{start_d}〜{end_d or '無期限'}）が"
                    f"事実日 {fact_date} をカバーしていません（DC-14）"
                )
            legal_refs = _parse_json(ver["legal_source_refs"], {})
            if isinstance(legal_refs, dict) and legal_refs.get("baseline_id") is not None:
                baseline_ref = legal_refs["baseline_id"]
                if not (_is_int(baseline_ref) or (
                    isinstance(baseline_ref, str) and re.fullmatch(r"[1-9][0-9]{0,18}", baseline_ref)
                )):
                    fail_issue("法定基準の baseline_id が正しくありません（DC-14）")
                ref_base = db.execute(
                    """SELECT * FROM statutory_baselines
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, int(baseline_ref)),
                ).fetchone()
                allowed_base_status = (("ACTIVE", "SUPERSEDED") if ver["status"] == "SUPERSEDED"
                                       else ("ACTIVE",))
                if not confirmed_baseline(ref_base) or ref_base["status"] not in allowed_base_status:
                    fail_issue(
                        "テンプレート版が参照する法定基準が失効（SUPERSEDED / "
                        "NOT_APPLICABLE）しています（DC-14）"
                    )

            # Gate 2: Statutory baseline coverage
            snapshot = _parse_json(inst["content_snapshot"], {})
            raw_items = snapshot.get("items") if isinstance(snapshot, dict) else None
            if isinstance(raw_items, dict):
                items_dict = raw_items
            elif isinstance(raw_items, list):
                items_dict = {
                    it["item_key"]: it
                    for it in raw_items
                    if isinstance(it, dict) and it.get("item_key")
                }
            else:
                items_dict = {}

            active_base = db.execute(
                """SELECT * FROM statutory_baselines
                   WHERE tenant_id=? AND legal_class=? AND status='ACTIVE'
                     AND confirmed_by IS NOT NULL AND confirmed_by<>registered_by
                   ORDER BY version DESC, id DESC LIMIT 1""",
                (TENANT_ID, inst["legal_class"]),
            ).fetchone()
            baseline_items = (
                _parse_json(active_base["items"], [])
                if active_base is not None else []
            )
            if not isinstance(baseline_items, list):
                baseline_items = []
            # RW-1 M-02: statutory documents fail closed. A missing ACTIVE
            # baseline, an empty baseline, or a baseline whose items lack
            # item_key must block ISSUE -- never degrade to zero checks.
            if inst["legal_class"].startswith("STATUTORY_"):
                if active_base is None:
                    fail_issue(
                        "有効な法定基準（ACTIVE）が存在しないため発行できません"
                        "（RW-1 M-02 fail-closed）"
                    )
                if not baseline_items or any(
                    not isinstance(it, dict) or not it.get("item_key")
                    for it in baseline_items
                ):
                    fail_issue(
                        "法定基準の内容が異常（項目キーの欠落・空）のため"
                        "発行できません（RW-1 M-02 fail-closed）"
                    )
            if inst["applicability_mode"] == "DELTA":
                changed_raw = (
                    snapshot.get("changed_items", [])
                    if isinstance(snapshot, dict) else []
                )
                changed_keys = (
                    set(changed_raw.keys()) if isinstance(changed_raw, dict)
                    else set(changed_raw or [])
                )
                always_keys = {
                    it["item_key"] for it in baseline_items
                    if isinstance(it, dict)
                    and it.get("item_key")
                    and (it.get("always_in_delta") or it.get("delta_affected"))
                }
                required_keys = changed_keys | always_keys
            else:
                required_keys = {
                    it["item_key"] for it in baseline_items
                    if isinstance(it, dict) and it.get("item_key")
                }
            # RW-1 M-02 (same-pattern): a statutory DELTA issue whose
            # required set computes to empty has nothing verified either.
            if (
                inst["legal_class"].startswith("STATUTORY_")
                and inst["applicability_mode"] == "DELTA"
                and not required_keys
            ):
                fail_issue(
                    "DELTA 発行の必須項目集合が空のため発行できません"
                    "（RW-1 M-02 fail-closed）"
                )
            for req_key in sorted(required_keys):
                entry = items_dict.get(req_key)
                if not isinstance(entry, dict) or (
                    entry.get("value_state") not in VALID_VALUE_STATES
                ):
                    fail_issue(
                        f"法定項目 {req_key} が未記載または UNKNOWN です（DC-09/DC-13）"
                    )

            # Gate 3: Source legality (no UNKNOWN in any content_snapshot items)
            for item_key, entry in items_dict.items():
                state = (
                    entry.get("value_state") if isinstance(entry, dict) else entry
                )
                if state == "UNKNOWN":
                    fail_issue(
                        f"項目 {item_key} の value_state が UNKNOWN のため発行できません"
                    )

            # Gate 4: Recipient / contract consistency
            party_row = db.execute(
                "SELECT id FROM parties WHERE tenant_id=? AND id=?",
                (TENANT_ID, inst["recipient_party_id"]),
            ).fetchone()
            if party_row is None:
                fail_issue("宛先当事者（recipient_party_id）が存在しません")
            contract_row = db.execute(
                "SELECT * FROM management_contracts WHERE tenant_id=? AND id=?",
                (TENANT_ID, inst["management_contract_id"]),
            ).fetchone()
            if contract_row is None:
                fail_issue("管理委託契約（management_contract_id）が存在しません")
            # RW3-M01 (supplement item 3): recipient eligibility is
            # contract-specific and role-mapped by legal class. The
            # RW-2 cross-contract inheritance (other contracts sharing an
            # owner/principal) and the unconditional linked-unit-owner
            # path are deleted: neither establishes authority over THIS
            # contract's documents. Unit owners qualify only when they
            # are themselves the target contract's mapped recipient.
            role_columns = RECIPIENT_ROLE_MAP.get(inst["legal_class"])
            if role_columns is None:
                fail_issue(
                    f"法定区分 {inst['legal_class']} の受領ロールマッピングが"
                    "存在しないため発行できません（RW3-M01 fail-closed）"
                )
            legit_recipients = {
                int(contract_row[col])
                for col in role_columns
                if contract_row[col] is not None
            }
            # FIX-Q WS-Q1 (Q-2(a)/Q-3(a)/Q-4(a)): for dunning document
            # types only (DUNNING_REMINDER / DUNNING_DEMAND), the debtor
            # of the dunning case linked by business_root_key is added
            # to the eligible set as a union with the map-derived set.
            # RECIPIENT_ROLE_MAP itself is unchanged. The case is
            # identified with the FIX-P hardened parse (prefix
            # "DUNNING:" + numeric case id; any malformed form yields
            # no eligibility basis) and dunning_cases.debtor_party_id
            # is the canonical debtor value. The eligibility basis is
            # recorded so debtor-based and role-based passes stay
            # distinguishable in audit/evidence (see the issue audit
            # note below).
            gate4_recipient_basis = None
            if inst["document_type"] in (
                    "DUNNING_REMINDER", "DUNNING_DEMAND"):
                _role_hit = int(inst["recipient_party_id"]) in legit_recipients
                _debtor_hit = False
                _case_id = None
                _root_parts = str(
                    inst["business_root_key"] or "").split(":")
                if len(_root_parts) >= 2 \
                        and _root_parts[0] == "DUNNING" \
                        and _root_parts[1].isdigit():
                    _case_id = int(_root_parts[1])
                    _case_row = db.execute(
                        "SELECT debtor_party_id FROM dunning_cases "
                        "WHERE tenant_id=? AND id=?",
                        (TENANT_ID, _case_id),
                    ).fetchone()
                    if _case_row is not None:
                        legit_recipients.add(
                            int(_case_row["debtor_party_id"]))
                        _debtor_hit = (
                            int(inst["recipient_party_id"])
                            == int(_case_row["debtor_party_id"]))
                _basis_parts = []
                if _role_hit:
                    _basis_parts.append("ROLE_MAP")
                if _debtor_hit:
                    _basis_parts.append(
                        f"DUNNING_CASE_DEBTOR:{_case_id}")
                if _basis_parts:
                    gate4_recipient_basis = (
                        "recipient_basis=" + "+".join(_basis_parts))
            if int(inst["recipient_party_id"]) not in legit_recipients:
                fail_issue(
                    "宛先当事者が対象契約の文书種別に対応する受領ロール"
                    "（委託者側／財務文書の payee）に該当しません（RW3-M01）"
                )

            # Gate 5: Second confirmation binding
            if (
                inst["legal_class"].startswith("STATUTORY_")
                or inst["legal_class"] == "FINANCIAL_STATEMENT"
            ):
                if not inst["second_confirmer_id"] or not inst["approval_hash"]:
                    fail_issue(
                        "法定書面・会計書面の発行には二次確認が必要です（DC-15/S2-06）"
                    )
                expected_approval = compute_instance_approval_hash(db, inst)
                if (
                    inst["approval_hash"] != expected_approval
                    or inst["content_hash"] != canonical_sha256(snapshot)
                ):
                    fail_issue(
                        "二次確認後に承認対象内容が変更されたため発行できません（DC-15/S2-06）"
                    )

            # Gate 6: FINANCIAL_STATEMENT source_fact_type cannot be DRAFT/案
            if inst["legal_class"] == "FINANCIAL_STATEMENT":
                if inst["source_fact_type"] is not None or inst["source_event_id"] is not None:
                    source_file = (
                        get(db, "stored_files", inst["file_id"])
                        if inst["file_id"] is not None else None
                    )
                    generation = (_parse_json(source_file["g104_generation_fact"], {})
                                  if source_file is not None else {})
                    source_refs = _parse_json(inst["subject_refs"], {})
                    if (
                        not isinstance(generation, dict)
                        or generation.get("registered_instance_id") != instance_id
                        or generation.get("event_id") != inst["source_event_id"]
                        or generation.get("file_sha256") != source_file["sha256"]
                        or not isinstance(source_refs, dict)
                        or generation.get("style_version_id") != source_refs.get("style_version_id")
                        or any(generation.get(field) != inst[field] for field in (
                            "document_type", "management_contract_id", "recipient_party_id",
                            "source_fact_type", "template_version_id", "file_id",
                        ))
                    ):
                        fail_issue("会計書面を 03 の生成事実と照合できません")
                    # R4-06 (R3-R2-03-01): Gate 6 must continue the
                    # COMPLETE v2 binding established at registration,
                    # not only the legacy field subset above. The same
                    # actual generated content and file that were bound
                    # at registration / second-confirmation must be the
                    # ones consumed here: every v2 field present, the
                    # rendered-content hash recomputed over the bound
                    # snapshot, the bound snapshot identical to this
                    # instance's confirmed snapshot, the full source
                    # set and statistics cutoff identical to the ones
                    # stored in subject_refs at registration, the
                    # physical file bytes hashing to the bound hash,
                    # and the template participation (hash, title
                    # chain, rendered_scope, fact-date interval)
                    # re-verified against the current template version.
                    _v2_fields = (
                        "content_snapshot", "rendered_content_hash",
                        "source_refs", "statistics_as_of", "fact_date",
                        "render_mode", "template_content_hash",
                        "template_title", "rendered_scope",
                    )
                    _gen_snapshot = generation.get("content_snapshot")
                    # R5-06-A: fact-date IDENTITY against the value
                    # bound into subject_refs at registration (and
                    # covered by the second-confirmation approval
                    # hash), not only interval legality (the interval
                    # re-check below is kept as the legality layer).
                    _bound_fact_date = (
                        source_refs.get("fact_date")
                        if isinstance(source_refs, dict) else None)
                    try:
                        _fact_date_same = (
                            _bound_fact_date is not None
                            and _as_date(generation.get("fact_date")) is not None
                            and _as_date(generation.get("fact_date"))
                                == _as_date(_bound_fact_date))
                    except Exception:
                        _fact_date_same = False
                    _gen_ok = (
                        all(f in generation for f in _v2_fields)
                        and isinstance(_gen_snapshot, dict)
                        and canonical_sha256(_gen_snapshot)
                            == generation.get("rendered_content_hash")
                        and canonical_json(_gen_snapshot)
                            == canonical_json(snapshot)
                        and isinstance(generation.get("source_refs"), dict)
                        and isinstance(source_refs, dict)
                        and source_refs.get("source_refs")
                            == generation.get("source_refs")
                        and source_refs.get("statistics_as_of")
                            == generation.get("statistics_as_of")
                        and bool(generation.get("statistics_as_of"))
                        and bool(generation.get("fact_date"))
                        and _fact_date_same
                    )
                    if _gen_ok:
                        _phys_path = (
                            os.path.join(_storage_dir(),
                                         source_file["storage_key"])
                            if source_file is not None else None)
                        _gen_ok = (
                            _phys_path is not None
                            and os.path.isfile(_phys_path)
                            and _g104_file_sha256(_phys_path)
                                == source_file["sha256"]
                            and source_file["sha256"]
                                == generation.get("file_sha256"))
                    if _gen_ok and generation.get("template_version_id"):
                        _body_def = (_parse_json(ver["body_definition"], {})
                                     if ver is not None else {})
                        _body_title = (_body_def.get("title")
                                       if isinstance(_body_def, dict)
                                       else None)
                        _gen_ok = (
                            generation.get("render_mode") == "TEMPLATE_TITLE"
                            and ver is not None
                            and generation.get("template_content_hash")
                                == template_hash_for_row(db, ver)
                            and generation.get("template_title")
                                == _gen_snapshot.get("title")
                            and _gen_snapshot.get("title") == _body_title
                            and generation.get("rendered_scope") == {
                                "title": "template_version",
                                "headers": "fixed_renderer",
                                "rows": "fixed_renderer"})
                        if _gen_ok:
                            try:
                                _gfd = _as_date(generation.get("fact_date"))
                            except Exception:
                                _gfd = None
                            _gs = _as_date(ver["actual_from"])
                            _ge = _as_date(ver["actual_to"])
                            _gen_ok = (
                                _gfd is not None
                                and not (_gs is not None and _gfd < _gs)
                                and not (_ge is not None and _gfd > _ge))
                    elif _gen_ok:
                        _gen_ok = (
                            generation.get("render_mode") == "FIXED_STYLE"
                            and generation.get("template_content_hash") is None
                            and generation.get("template_title") is None
                            and generation.get("rendered_scope") == {
                                "title": "caller",
                                "headers": "fixed_renderer",
                                "rows": "fixed_renderer"})
                    if not _gen_ok:
                        fail_issue("会計書面を 03 の生成事実と照合できません")
                sft = inst["source_fact_type"]
                if sft in DRAFT_FACT_TYPES or (
                    sft is not None and sft not in SOURCE_FACT_TYPES
                ):
                    fail_issue(
                        "会計書面の案（DRAFT/案）は確定版として発行できません（DC-36）"
                    )

            parent = None
            if inst["supersedes_instance_id"] is not None:
                parent = get(db, "document_instances", inst["supersedes_instance_id"], lock=True)
                mismatch = correction_mismatch(parent, inst)
                if mismatch:
                    fail_issue(mismatch)
                if parent["status"] != "ISSUED":
                    fail_issue(
                        "差し替え元文書が ISSUED ではないため発行できません",
                        exc_fn=conflict,
                    )

            # Gate 7: File generation, doc_number sequence, ISSUED, parent CORRECTED
            year = _today_jst().year
            db.execute(
                """INSERT INTO doc_number_sequences
                   (tenant_id, fiscal_year, last_seq, created_by, updated_by)
                   VALUES (?, ?, 0, ?, ?)
                   ON DUPLICATE KEY UPDATE fiscal_year=fiscal_year""",
                (TENANT_ID, year, actor.user_id, actor.user_id),
            )
            seq_row = db.execute(
                """SELECT * FROM doc_number_sequences
                   WHERE tenant_id=? AND fiscal_year=? FOR UPDATE""",
                (TENANT_ID, year),
            ).fetchone()
            next_seq = int(seq_row["last_seq"]) + 1
            update(
                db, actor, "doc_number_sequences", seq_row, {"last_seq": next_seq},
            )
            doc_number = f"DOC-{year}-{next_seq:06d}"

            issued_at = _now_utc()
            if inst["file_id"] is not None:
                sf = get(db, "stored_files", int(inst["file_id"]))
                file_id = sf["id"]
                file_sha256 = sf["sha256"]
            else:
                file_id, file_sha256 = _store_instance_pdf(
                    db, actor, dict(inst, issued_at=issued_at, issued_by=actor.user_id),
                    doc_number, publish,
                )

            # RW4-M03 (scheme 2): for report documents, resolve the
            # required set BEFORE the package is bound and persist it as
            # independent immutable metadata (report_required_sets);
            # only its set_hash enters package_manifest. The confirmed
            # content_snapshot / content_hash are never rewritten here,
            # so approval_hash, package_manifest.content_hash and
            # document_instances.content_hash stay one consistent chain.
            required_set_payload = None
            if inst["document_type"] in ("PERIODIC_REPORT", "FINAL_REPORT"):
                req, base_id, base_ver, derived, req_basis, req_err = \
                    _report_required_set(db, inst)
                if req_err is not None and "COV03-M12" not in req_err:
                    fail_issue(req_err)
                # COV03-M12 / D-BASE-N06 (S4A): a report whose period
                # cannot be determined is issued WITHOUT a persisted
                # required set and WITHOUT a required_set_hash binding
                # (a rejected derivation must not be written into
                # report_required_sets); _report_valid_check then
                # resolves live, fails closed with the period reason,
                # and the report can never be Valid.
                required_set_payload = None if req_err is not None else {
                    "instance_id": int(instance_id),
                    "baseline_id": base_id,
                    "baseline_version": base_ver,
                    "required": sorted(req),
                    "derived": sorted(derived),
                    "basis": req_basis,
                }
                if required_set_payload is not None:
                    required_set_payload["set_hash"] = _required_set_hash(
                        instance_id, base_id, base_ver, req, derived,
                        req_basis)

            package_manifest = {
                "doc_number": doc_number,
                "document_type": inst["document_type"],
                "legal_class": inst["legal_class"],
                "template_version_id": inst["template_version_id"],
                "recipient_party_id": inst["recipient_party_id"],
                "content_hash": inst["content_hash"],
                "approval_hash": inst["approval_hash"],
                "file_id": file_id,
                "file_sha256": file_sha256,
            }
            if required_set_payload is not None:
                package_manifest["required_set_hash"] = \
                    required_set_payload["set_hash"]
            package_hash = canonical_sha256(package_manifest)

            if parent is not None:
                update(
                    db, actor, "document_instances", parent,
                    {"status": "CORRECTED"},
                )

            issue_values = dict(
                doc_number=doc_number,
                file_id=file_id,
                package_manifest=canonical_json(package_manifest),
                package_hash=package_hash,
                status="ISSUED",
                issued_by=actor.user_id,
                issued_at=issued_at,
            )
            update(db, actor, "document_instances", inst, issue_values)
            if required_set_payload is not None:
                # RW4-M03: persist the required set as independent
                # immutable metadata in the same transaction as ISSUE.
                insert(db, actor, "report_required_sets", dict(
                    instance_id=int(instance_id),
                    baseline_id=required_set_payload["baseline_id"],
                    baseline_version=required_set_payload["baseline_version"],
                    required_items=canonical_json(
                        required_set_payload["required"]),
                    derived_items=canonical_json(
                        required_set_payload["derived"]),
                    basis=canonical_json(required_set_payload["basis"]),
                    set_hash=required_set_payload["set_hash"],
                ))
            audit104(
                db, actor, "g104.instances.issue",
                "document_instances", instance_id, ref=doc_number,
                note=gate4_recipient_basis,
            )
            return _instance_view(get(db, "document_instances", instance_id))

        try:
            result = write(operation)
        except Exception:
            for tmp_path, _, _ in publish:
                Path(tmp_path).unlink(missing_ok=True)
            raise
        for entry in publish:
            _publish_g104_file(*entry)
        return result

    @router.post("/instances/{instance_id}/void")
    def void_instance(instance_id: int, payload: dict,
                      actor=Depends(executive)):
        values = body_of(payload, ("void_reason",), required=("void_reason",))
        _check_str(values["void_reason"], "void_reason", 10000)

        def operation(db):
            inst = get(db, "document_instances", instance_id, lock=True)
            if inst["status"] != "ISSUED":
                conflict(f"状態 {inst['status']} の文書は無効化（VOID）できません")
            update(db, actor, "document_instances", inst, dict(
                status="VOID",
                void_reason=values["void_reason"],
                voided_by=actor.user_id,
                voided_at=_now_utc(),
            ))
            audit104(
                db, actor, "g104.instances.void",
                "document_instances", instance_id, ref=inst["doc_number"],
                note=values["void_reason"],
            )
            return _instance_view(get(db, "document_instances", instance_id))

        return write(operation)

    @router.post("/instances/{instance_id}/discard")
    def discard_instance(instance_id: int,
                         payload: Optional[dict] = Body(default=None),
                         actor=Depends(manager)):
        def operation(db):
            inst = get(db, "document_instances", instance_id, lock=True)
            if inst["status"] != "DRAFT":
                conflict(f"状態 {inst['status']} の文書は破棄できません（DRAFT のみ）")
            update(db, actor, "document_instances", inst, {"status": "DISCARDED"})
            audit104(
                db, actor, "g104.instances.discard",
                "document_instances", instance_id,
            )
            return _instance_view(get(db, "document_instances", instance_id))

        return write(operation)

    @router.post("/instances/register-03", status_code=201)
    def register_03_instance(payload: dict, actor=Depends(service_03)):
        values = body_of(
            payload,
            (
                "source_event_id", "document_type", "template_version_id",
                "style_version_id", "source_fact_type", "file_id",
                "file_sha256", "management_contract_id", "recipient_party_id",
                "content_snapshot", "business_root_key", "subject_refs",
                "applicability_mode", "intake_kind",
                "source_refs", "statistics_as_of",
            ),
            required=(
                "source_event_id", "document_type", "source_fact_type",
                "file_id", "management_contract_id", "recipient_party_id",
                "content_snapshot",
            ),
        )
        _check_str(values["source_event_id"], "source_event_id", 120)
        doc_type = values["document_type"]
        if not isinstance(doc_type, str) or doc_type not in FINANCIAL_03_DOCUMENT_TYPES:
            invalid(
                "register-03 は SETTLEMENT_STATEMENT / REMITTANCE_DETAIL / "
                "ANNUAL_SUMMARY のみ登録できます"
            )
        if not isinstance(values["source_fact_type"], str) or values["source_fact_type"] not in SOURCE_FACT_TYPES:
            invalid("source_fact_type が正しくありません")
        if not _is_int(values["file_id"]):
            invalid("file_id は整数で指定してください")
        if not _is_int(values["management_contract_id"]):
            invalid("management_contract_id は整数で指定してください")
        if not _is_int(values["recipient_party_id"]):
            invalid("recipient_party_id は整数で指定してください")
        if not isinstance(values["content_snapshot"], dict):
            invalid("content_snapshot は JSON オブジェクトで指定してください")
        raw_subject_refs = values.get("subject_refs")
        if raw_subject_refs is not None and not isinstance(raw_subject_refs, dict):
            invalid("subject_refs は JSON オブジェクトで指定してください")
        subject_refs = dict(raw_subject_refs or {})
        style_id = values.get("style_version_id")
        raw_tpl_ver = values.get("template_version_id")
        if isinstance(raw_tpl_ver, str):
            _check_str(raw_tpl_ver, "template_version_id", 120)
            if style_id is not None and style_id != raw_tpl_ver:
                invalid("style_version_id が template_version_id と一致しません")
            style_id, raw_tpl_ver = raw_tpl_ver, None
        elif raw_tpl_ver is not None and not _is_int(raw_tpl_ver):
            invalid("template_version_id が正しくありません")
        if style_id is not None:
            _check_str(style_id, "style_version_id", 120)
        app_mode = values.get("applicability_mode")
        if app_mode not in APPLICABILITY_MODES:
            invalid("applicability_mode が正しくありません")
        intake_kind = values.get("intake_kind") or "NORMAL"
        _check_str(intake_kind, "intake_kind", 24)
        if intake_kind == "HISTORICAL_ACCEPTED":
            invalid("intake_kind=HISTORICAL_ACCEPTED は accept-historical 専用です")
        root_key = values.get("business_root_key") or (
            f"FINANCIAL:{values['source_event_id']}"
        )
        _check_str(root_key, "business_root_key", 191)

        def operation(db):
            event_id_match = re.fullmatch(r"g103:([1-9][0-9]{0,18})", values["source_event_id"])
            if event_id_match is None:
                invalid("03 の生成事実が見つかりません")
            file_id = int(event_id_match.group(1))
            sf = db.execute(
                "SELECT * FROM stored_files WHERE tenant_id=? AND id=? FOR UPDATE",
                (TENANT_ID, file_id),
            ).fetchone()
            event = _parse_json(sf["g104_generation_fact"]) if sf is not None else None
            if not isinstance(event, dict) or event.get("event_id") != values["source_event_id"]:
                invalid("03 の生成事実が見つかりません")
            existing = (
                get(db, "document_instances", event["registered_instance_id"])
                if event.get("registered_instance_id") is not None else None
            )

            def mismatch(reason):
                if existing is not None:
                    conflict(f"同一の生成イベントで登録内容が異なります: {reason}")
                invalid(reason)

            for field in ("document_type", "management_contract_id", "recipient_party_id",
                          "source_fact_type", "file_id"):
                if values[field] != event[field]:
                    mismatch(f"{field} が 03 の生成事実と一致しません")
            if sf["id"] != event["file_id"] or sf["sha256"] != event["file_sha256"] or (
                values.get("file_sha256") is not None and values["file_sha256"] != event["file_sha256"]
            ):
                mismatch("file_sha256 が 03 の生成事実と一致しません")

            resolved_tpl_ver_id = event["template_version_id"] or 0
            if raw_tpl_ver is not None and raw_tpl_ver != event["template_version_id"]:
                mismatch("テンプレート版が 03 の生成事実と一致しません")
            if resolved_tpl_ver_id:
                ver = get(db, "document_template_versions", resolved_tpl_ver_id)
                if get(db, "document_templates", ver["template_id"])["document_type"] != doc_type:
                    mismatch("テンプレート版の document_type が一致しません")

            for claimed_style in (style_id, subject_refs.get("style_version_id")):
                if claimed_style is not None and claimed_style != event["style_version_id"]:
                    mismatch("style_version_id が 03 の生成事実と一致しません")
            subject_refs["style_version_id"] = event["style_version_id"]

            # R2-03/R2-04 (Stage2 R3 E1): verify the COMPLETE generation
            # binding before any registration (first or retry). The
            # caller-submitted snapshot is never trusted: the stored
            # content is the generation-bound snapshot itself.
            gen_snapshot = event.get("content_snapshot")
            gen_source_refs = event.get("source_refs")
            gen_statistics_as_of = event.get("statistics_as_of")
            if (not isinstance(gen_snapshot, dict)
                    or not event.get("rendered_content_hash")
                    or not isinstance(gen_source_refs, dict)
                    or not gen_statistics_as_of):
                mismatch("03 の生成事実に内容バインディング（レンダリング内容・出典全集・統計截止時点）が不足しています")
            if canonical_sha256(gen_snapshot) != event["rendered_content_hash"]:
                mismatch("生成事実のレンダリング内容ハッシュが一致しません")
            if canonical_json(values["content_snapshot"]) != canonical_json(gen_snapshot):
                mismatch("content_snapshot が 03 の実際に生成した内容と一致しません")
            if (values.get("source_refs") is not None
                    and canonical_json(values["source_refs"]) != canonical_json(gen_source_refs)):
                mismatch("source_refs が 03 の生成事実の出典全集と一致しません")
            if (values.get("statistics_as_of") is not None
                    and values["statistics_as_of"] != gen_statistics_as_of):
                mismatch("statistics_as_of が 03 の生成事実と一致しません")
            # Physical file verification: read the stored file bytes,
            # never only the stored_files metadata / provenance hashes.
            physical_path = os.path.join(_storage_dir(), sf["storage_key"])
            if not os.path.isfile(physical_path):
                mismatch("03 の生成ファイル実物が見つかりません")
            else:
                with open(physical_path, "rb") as _handle:
                    physical_hash = hashlib.sha256(_handle.read()).hexdigest()
                if (physical_hash != sf["sha256"]
                        or physical_hash != event["file_sha256"]):
                    mismatch("ファイル実物のハッシュが 03 の生成事実と一致しません")
            # R2-04: template participation proof + fact-date interval.
            if event.get("template_version_id"):
                if (event.get("render_mode") != "TEMPLATE_TITLE"
                        or not event.get("template_content_hash")):
                    mismatch("テンプレート版の実レンダリング参加が証明できません")
                tpl_ver = get(db, "document_template_versions",
                              int(event["template_version_id"]))
                if template_hash_for_row(db, tpl_ver) != event["template_content_hash"]:
                    mismatch("テンプレート版の内容ハッシュが生成時のバインディングと一致しません")
                if (tpl_ver["status"] not in ("ACTIVE", "SUPERSEDED")
                        or tpl_ver["actual_from"] is None):
                    mismatch("テンプレート版に有効な実適用期間がありません")
                # R4-07 (R3-R2-04-01): a SUPERSEDED version without
                # actual_to is the same abnormal state ISSUE Gate 1
                # rejects; registration must not accept it either.
                if (tpl_ver["status"] == "SUPERSEDED"
                        and tpl_ver["actual_to"] is None):
                    mismatch("テンプレート版が SUPERSEDED なのに実適用期間の終了（actual_to）がありません（Gate 1 と同一の異常状態）")
                # R4-07 (R3-R2-04-01): template participation consistency.
                # The claimed template_title, the ACTUAL snapshot title
                # and the template body_definition.title must be one and
                # the same title, and rendered_scope must be exactly the
                # honest scope for TEMPLATE_TITLE (only the title comes
                # from the template version; headers/rows are the fixed
                # renderer). A hash/render_mode/date check alone does not
                # prove the declared participation range.
                _body_def = _parse_json(tpl_ver["body_definition"], {})
                _body_title = (_body_def.get("title")
                               if isinstance(_body_def, dict) else None)
                if (event.get("template_title") != gen_snapshot.get("title")
                        or gen_snapshot.get("title") != _body_title):
                    mismatch("テンプレート題名・生成内容の題名・テンプレート本文の題名が一致しません")
                if event.get("rendered_scope") != {
                        "title": "template_version",
                        "headers": "fixed_renderer",
                        "rows": "fixed_renderer"}:
                    mismatch("rendered_scope がテンプレート参加範囲（題名のみ）の申告と一致しません")
                try:
                    fact_d = _as_date(event.get("fact_date"))
                except Exception:
                    fact_d = None
                if fact_d is None:
                    mismatch("生成事実日がバインドされていません")
                start_d = _as_date(tpl_ver["actual_from"])
                end_d = _as_date(tpl_ver["actual_to"])
                if (start_d is not None and fact_d < start_d) or (
                        end_d is not None and fact_d > end_d):
                    mismatch("生成事実日がテンプレート版の実適用期間外です")
            elif event.get("render_mode") != "FIXED_STYLE":
                mismatch("固定レンダラー様式のバインディングがありません")
            elif (event.get("rendered_scope") != {
                    "title": "caller", "headers": "fixed_renderer",
                    "rows": "fixed_renderer"}
                    or event.get("template_title") is not None
                    or event.get("template_content_hash") is not None):
                # R4-07: a fixed-style generation must declare exactly
                # the fixed scope and must not claim template title
                # participation it did not perform.
                mismatch("固定レンダラー様式の rendered_scope／テンプレート申告が一致しません")
            # R5-06-A (STAGE0-M07, GPT ruling
            # SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208): the
            # generation fact_date is a provenance-identity field of
            # the v2 binding. It must be persisted into subject_refs
            # here, at registration, so the second-confirmation
            # approval hash (which covers subject_refs) binds it and
            # ISSUE Gate 6 can verify IDENTITY against it -- before
            # R5-06 registration persisted only source_refs /
            # statistics_as_of and Gate 6 checked the fact date for
            # legality (template interval) only, so a fact date moved
            # inside the interval still issued. The field audit of the
            # v2 binding found fact_date to be the sole
            # provenance-identity field in that state; every other v2
            # field was already identity-bound (see Gate 6).
            gen_fact_date = event.get("fact_date")
            if not gen_fact_date:
                mismatch("生成事実日がバインドされていません")
            try:
                _as_date(gen_fact_date)
            except Exception:
                mismatch("生成事実日がバインドされていません")
            subject_refs["source_refs"] = gen_source_refs
            subject_refs["statistics_as_of"] = gen_statistics_as_of
            subject_refs["fact_date"] = gen_fact_date
            bound_snapshot = gen_snapshot
            if existing is not None:
                saved = _instance_view(existing)
                if (saved["business_root_key"] != root_key
                        or saved["applicability_mode"] != app_mode
                        or saved["intake_kind"] != intake_kind
                        or canonical_json(saved["subject_refs"]) != canonical_json(subject_refs)
                        or saved["content_hash"] != canonical_sha256(bound_snapshot)):
                    mismatch("文書の登録内容が一致しません")
                return saved

            content_hash = canonical_sha256(bound_snapshot)
            row_id = insert(db, actor, "document_instances", dict(
                document_type=doc_type,
                legal_class=LEGAL_CLASS_BY_DOCUMENT_TYPE[doc_type],
                legal_applicability="VOLUNTARY_EQUIVALENT",
                applicability_mode=app_mode,
                intake_kind=intake_kind,
                template_version_id=resolved_tpl_ver_id,
                management_contract_id=values["management_contract_id"],
                recipient_party_id=values["recipient_party_id"],
                subject_refs=canonical_json(subject_refs),
                business_root_key=root_key,
                revision_no=1,
                content_snapshot=canonical_json(bound_snapshot),
                content_hash=content_hash,
                source_fact_type=values["source_fact_type"],
                source_event_id=values["source_event_id"],
                file_id=values["file_id"],
                status="DRAFT",
            ))
            generation = dict(event, registered_instance_id=row_id)
            update(db, actor, "stored_files", sf, {
                "g104_generation_fact": canonical_json(generation),
            })
            audit104(
                db, actor, "g104.instances.register_03",
                "document_instances", row_id,
                ref=values["source_event_id"],
            )
            return _instance_view(get(db, "document_instances", row_id))

        return write(operation)

    @router.get("/instances/pending-03", dependencies=[Depends(g104_read)])
    def list_pending_03():
        with connect() as db:
            rows = db.execute(
                """SELECT i.* FROM document_instances i
                   JOIN stored_files f ON f.tenant_id=i.tenant_id AND f.id=i.file_id
                     AND JSON_EXTRACT(f.g104_generation_fact, '$.registered_instance_id')=i.id
                   WHERE i.tenant_id=? AND i.status='DRAFT'
                   ORDER BY i.id""",
                (TENANT_ID,),
            ).fetchall()
            return [_instance_view(r) for r in rows]

    @router.get("/instances/by-event/{source_event_id}",
                dependencies=[Depends(g104_read)])
    def get_instance_by_event(source_event_id: str):
        with connect() as db:
            if source_event_id.startswith("g103:"):
                row = db.execute(
                    """SELECT i.* FROM document_instances i
                       JOIN stored_files f ON f.tenant_id=i.tenant_id AND f.id=i.file_id
                         AND JSON_EXTRACT(f.g104_generation_fact, '$.registered_instance_id')=i.id
                       WHERE i.tenant_id=? AND i.source_event_id=?""",
                    (TENANT_ID, source_event_id),
                ).fetchone()
            else:
                row = db.execute(
                    """SELECT * FROM document_instances
                       WHERE tenant_id=? AND source_event_id=? ORDER BY id LIMIT 1""",
                    (TENANT_ID, source_event_id),
                ).fetchone()
            if row is None:
                raise HTTPException(404, "指定されたデータが見つかりません")
            return _instance_view(row)

    @router.get("/instances", dependencies=[Depends(g104_read)])
    def list_instances(status: Optional[str] = None,
                       document_type: Optional[str] = None,
                       management_contract_id: Optional[int] = None,
                       business_root_key: Optional[str] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        if document_type is not None:
            clauses.append("document_type=?")
            args.append(document_type)
        if management_contract_id is not None:
            clauses.append("management_contract_id=?")
            args.append(management_contract_id)
        if business_root_key is not None:
            clauses.append("business_root_key=?")
            args.append(business_root_key)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM document_instances
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_instance_view(r) for r in rows]

    # ------------------------------------------------------------------
    # S6: Consents, provision blocks, provision gate, portal gate
    # ------------------------------------------------------------------
    def _consent_view(row):
        return _deserialize_row(
            row, ("scope_types", "method_types", "presentation_snapshot"),
        )

    def _block_view(row):
        return _deserialize_row(row, ("scope",))

    def _provision_block_scope(scope):
        allowed = {
            "document_types": LEGAL_CLASS_BY_DOCUMENT_TYPE,
            "method_types": ELECTRONIC_METHODS,
        }
        if not isinstance(scope, dict) or scope.keys() - allowed.keys():
            invalid("scope の構造が正しくありません")
        for key, items in scope.items():
            if not isinstance(items, list) or any(
                not isinstance(item, str) or item not in allowed[key] for item in items
            ):
                invalid(f"scope.{key} が正しくありません")
        return scope

    def _persisted_block_scope(block):
        try:
            return _provision_block_scope(_parse_json(block["scope"]))
        except (HTTPException, ValueError):
            return None

    def check_provision_gate(db, party_id, document_type, method_type,
                             record_format=None, *, at_time=None,
                             consent_id=None, historical=False,
                             require_format=False, portal_evaluation=False):
        if method_type in DISABLED_PORTAL_METHODS and not portal_evaluation:
            return (
                False, None,
                f"ポータル交付方法 {method_type} は G1-06 まで無効化されています",
            )
        if require_format and (not isinstance(record_format, str) or not record_format.strip()):
            return False, None, "電子交付の record_format が確認できません"
        fact = at_time if historical else (at_time or _now_utc())
        if fact is None:
            return False, None, "電子交付の発生日時が確認できません"
        fact_start, _ = _fact_interval(fact)
        blocks = db.execute(
            """SELECT * FROM provision_blocks
               WHERE tenant_id=? AND party_id=?
                 AND status IN ('ACTIVE_BLOCK', 'FORMALIZED', 'RELEASED')""",
            (TENANT_ID, party_id),
        ).fetchall()
        for blk in blocks:
            start = blk["received_at"]
            end = blk["ended_at"]
            if end is None and blk["status"] != "ACTIVE_BLOCK" and not historical:
                # Legacy transitions changed only status and updated_at.
                # Section 1.5: a system timestamp cannot prove when an
                # external fact ended, so historical evaluation keeps the
                # end unknown (conservative) instead of presuming it.
                end = blk["updated_at"]
            if (_fact_before(fact, start)
                    or (end is not None and _fact_interval(end)[0] <= fact_start)):
                continue
            scope = _persisted_block_scope(blk)
            if scope is None:
                return False, None, f"提供停止ブロック（id={blk['id']}）の scope が不正です"
            docs = scope.get("document_types", [])
            methods = scope.get("method_types", [])
            if (not docs or document_type in docs) and (not methods or method_type in methods):
                return (
                    False, None,
                    f"提供停止ブロック（id={blk['id']}）が有効なため電子提供できません",
                )

        rows = db.execute(
            """SELECT g.*, c.record_format, c.status AS consent_status,
                      c.valid_from, c.valid_to
               FROM consent_grants g
               JOIN electronic_consents c
                 ON c.tenant_id=g.tenant_id AND c.id=g.consent_id
               WHERE g.tenant_id=? AND c.party_id=?
                 AND g.document_type=? AND g.method_type=?
               ORDER BY g.id DESC""",
            (TENANT_ID, party_id, document_type, method_type),
        ).fetchall()
        for row in rows:
            if row["consent_status"] not in ("ACTIVE", "WITHDRAWN", "SUPERSEDED"):
                continue
            if row["consent_status"] != "ACTIVE" and (not historical or row["valid_to"] is None):
                continue
            if row["grant_status"] == "ENDED":
                if (not historical or row["grant_valid_to"] is None
                        or row["end_reason"] not in ("WITHDRAWN", "SUPERSEDED")):
                    continue
            elif row["grant_status"] != "ACTIVE" or row["end_reason"] is not None:
                continue
            starts = (row["grant_valid_from"], row["valid_from"])
            ends = (row["grant_valid_to"], row["valid_to"])
            if any(start is None or _fact_interval(start)[0] > fact_start for start in starts):
                continue
            if any(end is not None and not _fact_before(fact, end) for end in ends):
                continue
            if record_format is not None and row["record_format"] != record_format:
                continue
            if consent_id is not None and row["consent_id"] != consent_id:
                continue
            return True, row["consent_id"], "OK"
        return False, None, "有効な電子承諾（consent_grant）が存在しません"

    @router.post("/consents", status_code=201)
    def create_consent(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            (
                "party_id", "scope_type", "scope_types", "method_types",
                "record_format", "presentation_snapshot", "acquisition_channel",
                "confirmer_evidence", "evidence_file_id",
                "consent_obtained_at", "acquired_at",
            ),
            required=(
                "party_id", "scope_type", "method_types", "record_format",
                "presentation_snapshot", "acquisition_channel",
            ),
        )
        if not _is_int(values["party_id"]):
            invalid("party_id は整数で指定してください")
        if values["scope_type"] not in CONSENT_SCOPE_TYPES:
            invalid("scope_type が正しくありません")
        scope_types = values.get("scope_types")
        if values["scope_type"] == "SPECIFIC":
            if not isinstance(scope_types, list) or not scope_types or any(
                dt not in LEGAL_CLASS_BY_DOCUMENT_TYPE for dt in scope_types
            ):
                invalid("scope_types が正しくありません")
        elif scope_types is not None and not isinstance(scope_types, list):
            invalid("scope_types は配列で指定してください")
        method_types = values["method_types"]
        if not isinstance(method_types, list) or not method_types or any(
            not isinstance(m, str) or not m.strip() or len(m) > 24
            for m in method_types
        ):
            invalid("method_types が正しくありません")
        _check_str(values["record_format"], "record_format", 64)
        pres = values["presentation_snapshot"]
        if not isinstance(pres, dict) or not all(
            pres.get(k) for k in ("version", "presented_at", "channel")
        ):
            invalid(
                "presentation_snapshot には version / presented_at / channel が必要です"
            )
        _check_datetime(pres["presented_at"], "presentation_snapshot.presented_at")
        _check_str(values["acquisition_channel"], "acquisition_channel", 16)
        if values.get("evidence_file_id") is not None and not _is_int(
            values["evidence_file_id"]
        ):
            invalid("evidence_file_id は整数で指定してください")
        consent_obtained_at = (
            _check_datetime(values["consent_obtained_at"], "consent_obtained_at")
            if values.get("consent_obtained_at") is not None else None
        )
        acquired_at = (
            _check_datetime(values["acquired_at"], "acquired_at")
            if values.get("acquired_at") is not None
            else (consent_obtained_at or _now_utc())
        )

        def operation(db):
            get(db, "parties", values["party_id"])
            if values.get("evidence_file_id") is not None:
                get(db, "stored_files", values["evidence_file_id"])
            row_id = insert(db, actor, "electronic_consents", dict(
                party_id=values["party_id"],
                scope_type=values["scope_type"],
                scope_types=(
                    canonical_json(scope_types)
                    if scope_types is not None else None
                ),
                method_types=canonical_json(method_types),
                record_format=values["record_format"],
                presentation_snapshot=canonical_json(pres),
                acquisition_channel=values["acquisition_channel"],
                acquired_at=acquired_at,
                consent_obtained_at=consent_obtained_at,
                acquired_by=actor.user_id,
                confirmer_evidence=values.get("confirmer_evidence"),
                evidence_file_id=values.get("evidence_file_id"),
                status="PENDING_EVIDENCE",
            ))
            audit104(
                db, actor, "g104.consents.create",
                "electronic_consents", row_id,
                ref=f"party:{values['party_id']}",
            )
            return _consent_view(get(db, "electronic_consents", row_id))

        return write(operation)

    def _expand_grants_for_consent(db, actor, consent_id, scope_type,
                                   scope_types, method_types, valid_from):
        doc_types = (
            list(STATUTORY_DOCUMENT_TYPES)
            if scope_type == "ALL_STATUTORY"
            else list(scope_types or [])
        )
        grant_map = {}
        for dt in doc_types:
            for mt in method_types:
                gid = insert(db, actor, "consent_grants", dict(
                    consent_id=consent_id,
                    document_type=dt,
                    method_type=mt,
                    grant_status="ACTIVE",
                    grant_valid_from=valid_from,
                ))
                grant_map[(dt, mt)] = gid
        return grant_map

    def check_consent_role(actor, consent_id, action, roles):
        if role_of(actor) not in roles:
            reason = "この操作を行う権限がありません"
            reject_audit(actor, f"g104.consents.{action}_rejected",
                         "electronic_consents", consent_id, reason)
            raise HTTPException(403, reason)

    def lock_consent_by_party(db, consent_id):
        consent = get(db, "electronic_consents", consent_id)
        get(db, "parties", consent["party_id"], lock=True)
        return get(db, "electronic_consents", consent_id, lock=True)

    @router.post("/consents/{consent_id}/activate")
    def activate_consent(consent_id: int,
                         payload: Optional[dict] = Body(default=None),
                         actor=Depends(require_actor)):
        check_consent_role(actor, consent_id, "activate", ("executive",))

        def operation(db):
            consent = lock_consent_by_party(db, consent_id)
            if consent["status"] != "PENDING_EVIDENCE":
                conflict(
                    f"状態 {consent['status']} の承諾は有効化できません"
                    "（PENDING_EVIDENCE が必要です）"
                )
            pres = _parse_json(consent["presentation_snapshot"], {})
            if (
                not isinstance(pres, dict)
                or not pres.get("version")
                or not pres.get("presented_at")
                or not pres.get("channel")
                or not consent["confirmer_evidence"]
                or consent["consent_obtained_at"] is None
            ):
                invalid(
                    "明示資料提示・確認証跡・取得日時が揃っていないため"
                    "有効化できません（PENDING_EVIDENCE 維持）"
                )
            presented_at = _check_datetime(
                pres["presented_at"], "presentation_snapshot.presented_at",
            )
            obtained_at = _check_datetime(
                consent["consent_obtained_at"], "consent_obtained_at",
            )
            now = _now_utc()
            if not (presented_at < obtained_at <= now):
                invalid(
                    "時刻順序が不正です"
                    "（presented_at < consent_obtained_at <= now が必要です）"
                )
            update(db, actor, "electronic_consents", consent, dict(
                status="ACTIVE",
                system_activated_at=now,
                valid_from=obtained_at,
            ))
            scope_types = _parse_json(consent["scope_types"], [])
            method_types = _parse_json(consent["method_types"], [])
            new_grant_map = _expand_grants_for_consent(
                db, actor, consent["id"], consent["scope_type"],
                scope_types, method_types, obtained_at,
            )
            if consent["supersedes_consent_id"] is not None:
                old_consent = get(db, "electronic_consents", consent["supersedes_consent_id"], lock=True)
                if old_consent["status"] != "ACTIVE" or old_consent["party_id"] != consent["party_id"]:
                    conflict("差し替え元の承諾は有効ではありません")
                old_grants = db.execute(
                    """SELECT * FROM consent_grants
                       WHERE tenant_id=? AND consent_id=?
                       FOR UPDATE""",
                    (TENANT_ID, old_consent["id"]),
                ).fetchall()
                for og in old_grants:
                    new_gid = new_grant_map.get(
                        (og["document_type"], og["method_type"]),
                    )
                    if new_gid is not None and og["end_reason"] == "SUPERSEDED":
                        conflict("差し替え元の対象承諾は既に差し替え済みです")
                    if new_gid is not None and og["grant_status"] == "ACTIVE":
                        update(db, actor, "consent_grants", og, dict(
                            grant_status="ENDED",
                            grant_valid_to=obtained_at,
                            end_reason="SUPERSEDED",
                            superseded_by_grant_id=new_gid,
                        ))
                remaining = db.execute(
                    """SELECT COUNT(*) AS n FROM consent_grants
                       WHERE tenant_id=? AND consent_id=? AND grant_status='ACTIVE'""",
                    (TENANT_ID, old_consent["id"]),
                ).fetchone()["n"]
                if int(remaining) == 0:
                    update(db, actor, "electronic_consents", old_consent, dict(
                        status="SUPERSEDED",
                        valid_to=obtained_at,
                    ))
            audit104(
                db, actor, "g104.consents.activate",
                "electronic_consents", consent_id,
            )
            out = _consent_view(get(db, "electronic_consents", consent_id))
            out["grants"] = [
                dict(r) for r in db.execute(
                    """SELECT * FROM consent_grants
                       WHERE tenant_id=? AND consent_id=? ORDER BY id""",
                    (TENANT_ID, consent_id),
                ).fetchall()
            ]
            return out

        return write(operation)

    @router.post("/consents/{consent_id}/withdraw")
    def withdraw_consent(consent_id: int, payload: dict,
                         actor=Depends(manager)):
        values = body_of(
            payload,
            ("scope_document_types", "withdrawal_channel",
             "withdrawal_evidence_file_id"),
            required=("withdrawal_channel",),
        )
        _check_str(values["withdrawal_channel"], "withdrawal_channel", 24)
        target_types = values.get("scope_document_types")
        if target_types is not None and (
            not isinstance(target_types, list) or not target_types
            or any(not isinstance(item, str) or item not in LEGAL_CLASS_BY_DOCUMENT_TYPE
                   for item in target_types)
        ):
            invalid("scope_document_types が正しくありません")
        evidence_id = values.get("withdrawal_evidence_file_id")
        if evidence_id is not None and not _is_int(evidence_id):
            invalid("withdrawal_evidence_file_id は整数で指定してください")
        scope = set(target_types) if target_types is not None else None
        request_hash = canonical_sha256(dict(
            scope=sorted(scope) if scope is not None else None,
            channel=values["withdrawal_channel"], evidence_file_id=evidence_id,
        ))

        def operation(db):
            consent = lock_consent_by_party(db, consent_id)
            grants = db.execute(
                """SELECT * FROM consent_grants
                   WHERE tenant_id=? AND consent_id=? ORDER BY id FOR UPDATE""",
                (TENANT_ID, consent_id),
            ).fetchall()
            if scope is not None and scope - {g["document_type"] for g in grants}:
                invalid("scope_document_types が承諾の対象に含まれていません")
            affected = [g["id"] for g in grants if g["withdrawal_request_hash"] == request_hash
                        and g["end_reason"] == "WITHDRAWN"]
            if not affected:
                selected = [g for g in grants if g["grant_status"] == "ACTIVE"
                            and (scope is None or g["document_type"] in scope)]
                if consent["status"] != "ACTIVE" or not selected:
                    conflict("対象の有効な承諾がないため撤回できません")
                if evidence_id is not None:
                    get(db, "stored_files", evidence_id)
                now = _now_utc()
                for grant in selected:
                    update(db, actor, "consent_grants", grant, dict(
                        grant_status="ENDED", grant_valid_to=now, end_reason="WITHDRAWN",
                        withdrawal_request_hash=request_hash,
                    ))
                affected = [g["id"] for g in selected]
                patch = dict(withdrawal_channel=values["withdrawal_channel"],
                             withdrawal_evidence_file_id=evidence_id)
                if all(g["grant_status"] != "ACTIVE" or g["id"] in affected for g in grants):
                    patch.update(status="WITHDRAWN", valid_to=now, withdrawn_at=now)
                update(db, actor, "electronic_consents", consent, patch)
                audit104(db, actor, "g104.consents.withdraw", "electronic_consents",
                         consent_id, ref=values["withdrawal_channel"])

            out = _consent_view(get(db, "electronic_consents", consent_id))
            out["grants"] = [
                dict(r) for r in db.execute(
                    """SELECT * FROM consent_grants
                       WHERE tenant_id=? AND consent_id=? ORDER BY id""",
                    (TENANT_ID, consent_id),
                ).fetchall()
            ]
            out["affected_grant_ids"] = affected
            out["affected_grants"] = [g for g in out["grants"] if g["id"] in affected]
            return out

        return write(operation)

    @router.post("/consents/{consent_id}/supersede", status_code=201)
    def supersede_consent(consent_id: int, payload: dict,
                          actor=Depends(require_actor)):
        check_consent_role(actor, consent_id, "supersede", ("manager", "executive"))
        values = body_of(
            payload,
            (
                "scope_type", "scope_types", "method_types", "record_format",
                "presentation_snapshot", "acquisition_channel",
                "confirmer_evidence", "evidence_file_id", "consent_obtained_at",
            ),
            required=(
                "scope_type", "method_types", "record_format",
                "presentation_snapshot", "acquisition_channel",
                "confirmer_evidence", "consent_obtained_at",
            ),
        )
        if values["scope_type"] not in CONSENT_SCOPE_TYPES:
            invalid("scope_type が正しくありません")
        scope_types = values.get("scope_types")
        if values["scope_type"] == "SPECIFIC":
            if not isinstance(scope_types, list) or not scope_types or any(
                dt not in LEGAL_CLASS_BY_DOCUMENT_TYPE for dt in scope_types
            ):
                invalid("scope_types が正しくありません")
        method_types = values["method_types"]
        if not isinstance(method_types, list) or not method_types or any(
            not isinstance(m, str) or not m.strip() or len(m) > 24
            for m in method_types
        ):
            invalid("method_types が正しくありません")
        _check_str(values["record_format"], "record_format", 64)
        pres = values["presentation_snapshot"]
        if not isinstance(pres, dict) or not all(
            pres.get(k) for k in ("version", "presented_at", "channel")
        ):
            invalid(
                "presentation_snapshot には version / presented_at / channel が必要です"
            )
        presented_at = _check_datetime(
            pres["presented_at"], "presentation_snapshot.presented_at",
        )
        obtained_at = _check_datetime(
            values["consent_obtained_at"], "consent_obtained_at",
        )
        _check_str(values["acquisition_channel"], "acquisition_channel", 16)
        _check_str(values["confirmer_evidence"], "confirmer_evidence", 10000)
        if values.get("evidence_file_id") is not None and not _is_int(
            values["evidence_file_id"]
        ):
            invalid("evidence_file_id は整数で指定してください")

        def operation(db):
            old_consent = lock_consent_by_party(db, consent_id)
            if old_consent["status"] != "ACTIVE":
                conflict("ACTIVE な承諾のみ差し替えを登録できます")
            if obtained_at <= _check_datetime(old_consent["consent_obtained_at"], "consent_obtained_at"):
                invalid("差し替えの取得日時は元の承諾より後である必要があります")
            if values.get("evidence_file_id") is not None:
                get(db, "stored_files", values["evidence_file_id"])
            now = _now_utc()
            if not (presented_at < obtained_at <= now):
                invalid(
                    "時刻順序が不正です"
                    "（presented_at < consent_obtained_at <= now が必要です）"
                )
            new_id = insert(db, actor, "electronic_consents", dict(
                party_id=old_consent["party_id"],
                scope_type=values["scope_type"],
                scope_types=(
                    canonical_json(scope_types)
                    if scope_types is not None else None
                ),
                method_types=canonical_json(method_types),
                record_format=values["record_format"],
                presentation_snapshot=canonical_json(pres),
                acquisition_channel=values["acquisition_channel"],
                acquired_at=obtained_at,
                consent_obtained_at=obtained_at,
                acquired_by=actor.user_id,
                confirmer_evidence=values["confirmer_evidence"],
                evidence_file_id=values.get("evidence_file_id"),
                status="PENDING_EVIDENCE",
                supersedes_consent_id=consent_id,
            ))
            audit104(
                db, actor, "g104.consents.supersede",
                "electronic_consents", new_id,
                ref=f"supersedes:{consent_id}",
            )
            out = _consent_view(get(db, "electronic_consents", new_id))
            out["grants"] = [
                dict(r) for r in db.execute(
                    """SELECT * FROM consent_grants
                       WHERE tenant_id=? AND consent_id=? ORDER BY id""",
                    (TENANT_ID, new_id),
                ).fetchall()
            ]
            return out

        return write(operation)

    @router.post("/provision-blocks", status_code=201)
    def create_provision_block(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("party_id", "scope", "received_at", "source_note"),
            required=("party_id", "scope", "received_at", "source_note"),
        )
        if not _is_int(values["party_id"]):
            invalid("party_id は整数で指定してください")
        _provision_block_scope(values["scope"])
        received_at = _check_datetime(values["received_at"], "received_at")
        _check_str(values["source_note"], "source_note", 10000)

        def operation(db):
            get(db, "parties", values["party_id"], lock=True)
            row_id = insert(db, actor, "provision_blocks", dict(
                party_id=values["party_id"],
                scope=canonical_json(values["scope"]),
                received_at=received_at,
                recorded_at=_now_utc(),
                source_note=values["source_note"],
                status="ACTIVE_BLOCK",
                recorded_by=actor.user_id,
            ))
            audit104(
                db, actor, "g104.provision_blocks.create",
                "provision_blocks", row_id,
                ref=f"party:{values['party_id']}",
            )
            return _block_view(get(db, "provision_blocks", row_id))

        return write(operation)

    @router.post("/provision-blocks/{block_id}/formalize")
    def formalize_provision_block(block_id: int,
                                  payload: Optional[dict] = Body(default=None),
                                  actor=Depends(manager)):
        values = body_of(
            payload or {},
            ("withdrawal_channel", "withdrawal_evidence_file_id"),
        )
        channel = values.get("withdrawal_channel") or "ORAL_FORMALIZED"
        _check_str(channel, "withdrawal_channel", 24)
        if values.get("withdrawal_evidence_file_id") is not None and not _is_int(
            values["withdrawal_evidence_file_id"]
        ):
            invalid("withdrawal_evidence_file_id は整数で指定してください")

        def operation(db):
            blk = get(db, "provision_blocks", block_id)
            get(db, "parties", blk["party_id"], lock=True)
            blk = get(db, "provision_blocks", block_id, lock=True)
            if blk["status"] != "ACTIVE_BLOCK":
                conflict(f"状態 {blk['status']} のブロックは正式化できません")
            if values.get("withdrawal_evidence_file_id") is not None:
                get(db, "stored_files", values["withdrawal_evidence_file_id"])
            scope = _persisted_block_scope(blk)
            if scope is None:
                invalid("提供停止ブロックの scope が不正です")
            doc_scope = set(scope.get("document_types", []))
            method_scope = set(scope.get("method_types", []))
            now = _now_utc()
            if now < blk["received_at"]:
                invalid("received_at より前に提供停止を正式化できません")
            grants = db.execute(
                """SELECT g.* FROM consent_grants g
                   JOIN electronic_consents c
                     ON c.tenant_id=g.tenant_id AND c.id=g.consent_id
                   WHERE g.tenant_id=? AND c.party_id=? AND g.grant_status='ACTIVE'
                   FOR UPDATE""",
                (TENANT_ID, blk["party_id"]),
            ).fetchall()
            touched_consents = set()
            for g in grants:
                if (not doc_scope or g["document_type"] in doc_scope) and (
                    not method_scope or g["method_type"] in method_scope
                ):
                    update(db, actor, "consent_grants", g, dict(
                        grant_status="ENDED",
                        grant_valid_to=now,
                        end_reason="WITHDRAWN",
                    ))
                    touched_consents.add(int(g["consent_id"]))
            for cid in sorted(touched_consents):
                rem = db.execute(
                    """SELECT COUNT(*) AS n FROM consent_grants
                       WHERE tenant_id=? AND consent_id=? AND grant_status='ACTIVE'""",
                    (TENANT_ID, cid),
                ).fetchone()["n"]
                if int(rem) == 0:
                    c_row = get(db, "electronic_consents", cid, lock=True)
                    if c_row["status"] == "ACTIVE":
                        update(db, actor, "electronic_consents", c_row, dict(
                            status="WITHDRAWN",
                            valid_to=now,
                            withdrawn_at=now,
                            withdrawal_channel=channel,
                            withdrawal_evidence_file_id=values.get(
                                "withdrawal_evidence_file_id"
                            ),
                        ))
            update(db, actor, "provision_blocks", blk, {"status": "FORMALIZED", "ended_at": now})
            audit104(
                db, actor, "g104.provision_blocks.formalize",
                "provision_blocks", block_id,
            )
            return _block_view(get(db, "provision_blocks", block_id))

        return write(operation)

    @router.post("/provision-blocks/{block_id}/release")
    def release_provision_block(block_id: int, payload: dict,
                                actor=Depends(manager)):
        values = body_of(payload, ("confirmed",), required=("confirmed",))
        if values["confirmed"] is not True:
            invalid("停止解除には confirmed=true が必要です")

        def operation(db):
            blk = get(db, "provision_blocks", block_id)
            get(db, "parties", blk["party_id"], lock=True)
            blk = get(db, "provision_blocks", block_id, lock=True)
            if blk["status"] != "ACTIVE_BLOCK":
                conflict(f"状態 {blk['status']} のブロックは解除できません")
            now = _now_utc()
            if now < blk["received_at"]:
                invalid("received_at より前に提供停止を解除できません")
            update(db, actor, "provision_blocks", blk, {"status": "RELEASED", "ended_at": now})
            audit104(
                db, actor, "g104.provision_blocks.release",
                "provision_blocks", block_id,
            )
            return _block_view(get(db, "provision_blocks", block_id))

        return write(operation)

    @router.get("/provision-blocks", dependencies=[Depends(g104_read)])
    def list_provision_blocks(party_id: Optional[int] = None,
                              status: Optional[str] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if party_id is not None:
            clauses.append("party_id=?")
            args.append(party_id)
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM provision_blocks
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_block_view(r) for r in rows]

    @router.post("/portal-grants", status_code=201)
    def create_portal_grant(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("instance_id", "party_id", "method_type"),
            required=("instance_id", "party_id"),
        )
        reject_audit(
            actor,
            "g104.portal_grant.rejected",
            "portal_grants",
            values.get("instance_id"),
            "ポータル交付機能は G1-06 実装まで無効化されています（spec 6.5）",
        )
        blocked(["ポータル交付（portal_grants）は G1-06 ゲートにより無効化されています（spec 6.5）"])

    @router.get("/consents", dependencies=[Depends(g104_read)])
    def list_consents(party_id: Optional[int] = None,
                      status: Optional[str] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if party_id is not None:
            clauses.append("party_id=?")
            args.append(party_id)
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM electronic_consents
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_consent_view(r) for r in rows]

    @router.get("/consents/{consent_id}", dependencies=[Depends(g104_read)])
    def get_consent(consent_id: int):
        with connect() as db:
            row = get(db, "electronic_consents", consent_id)
            out = _consent_view(row)
            out["grants"] = [
                dict(r) for r in db.execute(
                    """SELECT * FROM consent_grants
                       WHERE tenant_id=? AND consent_id=? ORDER BY id""",
                    (TENANT_ID, consent_id),
                ).fetchall()
            ]
            return out

    # ------------------------------------------------------------------
    # S5: Deliveries (execute, register-manual, events, derived completion)
    # ------------------------------------------------------------------
    def _delivery_view(db, row):
        out = _deserialize_row(row, ("destination_snapshot",))
        out.pop("request_hash", None)
        events = [
            dict(e) for e in db.execute(
                """SELECT * FROM delivery_events
                   WHERE tenant_id=? AND delivery_id=? ORDER BY id""",
                (TENANT_ID, row["id"]),
            ).fetchall()
        ]
        out["events"] = events
        if row["channel"] == "MANUAL_REGISTERED":
            # RW3-M03: LEGAL is a derived predicate (verification-bound),
            # never a stored caller claim. The stored column keeps only
            # the recorded fact (ILLEGAL_RECORDED / UNVERIFIED).
            out["legality_assessment"] = _manual_legality(db, row, events=events)
        out["completed"] = delivery_completed(db, row, events=events)
        return out

    # -- RW3-M02: trusted execution receipts (supplement item 1) --------
    def _issue_execution_receipt(db, actor, delivery, executor_id, result,
                                 execution_reference, executed_at):
        """Internal issuance path ONLY. Called by the server-side executor
        flow at the SS5.5 submission point; no public API reaches this."""
        dest = _parse_json(delivery["destination_snapshot"], {})
        dest_party = dest.get("party_id")
        if dest_party is None:
            dest_party = dest.get("recipient_party_id")
        receipt_id = insert(db, actor, "delivery_execution_receipts", dict(
            delivery_id=delivery["id"],
            package_hash=delivery["package_hash"],
            method=delivery["method"],
            destination_party_id=int(dest_party),
            destination_hash=canonical_sha256(dest),
            result=result,
            executed_at=executed_at,
            executor_id=executor_id,
            execution_reference=execution_reference,
        ))
        return receipt_id

    def _receipt_valid_for_completion(db, receipt, delivery, inst, dest):
        dest_party = dest.get("party_id")
        if dest_party is None:
            dest_party = dest.get("recipient_party_id")
        return (
            int(receipt["delivery_id"]) == int(delivery["id"])
            and receipt["package_hash"] == delivery["package_hash"]
            and receipt["package_hash"] == inst["package_hash"]
            and receipt["method"] == delivery["method"]
            and _is_int(dest_party)
            and int(receipt["destination_party_id"]) == int(dest_party)
            and receipt["destination_hash"] == canonical_sha256(dest)
            and receipt["result"] == "SUCCESS"
        )

    def _system_qualifying_event_types(db, delivery, inst, dest, events):
        """Event types that may count toward SYSTEM_EXECUTED completion:
        only events carrying a receipt_id whose receipt binds this exact
        delivery/package/method/destination with result=SUCCESS. Stored
        files no longer play any role in system completion."""
        qualifying = set()
        for e in events:
            if e["receipt_id"] is None:
                continue
            receipt = db.execute(
                """SELECT * FROM delivery_execution_receipts
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, int(e["receipt_id"])),
            ).fetchone()
            if receipt is not None and _receipt_valid_for_completion(
                db, receipt, delivery, inst, dest,
            ):
                qualifying.add(e["event_type"])
        return qualifying

    # -- RW3-M03 + RW4-M02: manual verification binding ----------------
    def _manual_verifiable_event(method, event_type):
        return event_type in ("DELIVERED_BASIS", "RECORD_COMPLETED") or (
            method == "MEDIA" and event_type == "RECEIPT_CONFIRMED"
        )

    # R5-02 (GPT ruling SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208,
    # R5-02; disclosure D-R4-3 REJECTED): an INVALIDATE correction
    # carries a reason category -- JUDGMENT_ERROR (the verifier
    # misjudged; the evidence itself is sound) or EVIDENCE_ERROR (the
    # shared evidence itself is discredited). Carrier, zero schema
    # change: the category is stored as a leading structured token in
    # the existing reason fact text ("[EVIDENCE_ERROR] <reason>").
    # A fact whose category cannot be determined (legacy rows written
    # before this token existed) conservatively derives as
    # EVIDENCE_ERROR, the wider scope: keeping LEGAL/COMPLETED on
    # possibly discredited evidence is the unsafe direction.
    CORRECTION_CATEGORIES = ("EVIDENCE_ERROR", "JUDGMENT_ERROR")

    def _correction_category_of(reason):
        text = reason if isinstance(reason, str) else ""
        for category in CORRECTION_CATEGORIES:
            if text.startswith("[" + category + "]"):
                return category
        return "EVIDENCE_ERROR"

    def _verified_manual_events(db, delivery, inst, events):
        """The events of this MANUAL_REGISTERED delivery that carry a
        valid PASSED verification binding for THIS delivery and THIS
        event (package / method / recipient / evidence hash / occurred_at
        all bound; electronic methods additionally need the historical
        provision gate). RW4-M02: legality, completion and completion
        time all derive from exactly this set -- one event's verification
        never lends credibility to another, unverified event. Auxiliary
        process events are not completion facts and need no verification.
        M13 also requires that the verification is not formally invalidated.
        """
        invalidated_ids = {
            int(e["corrects_event_id"])
            for e in events
            if e["event_type"] == "CORRECTION"
            and e["correction_effect"] == "INVALIDATE"
            and e["corrects_event_id"] is not None
        }
        correction_rows = db.execute(
            """SELECT c.original_verification_id AS orig_id,
                      c.delivery_id AS d_id,
                      c.reason AS c_reason,
                      v.event_id AS ev_id, v.evidence_file_id AS ef_id,
                      v.evidence_sha256 AS e_sha, v.verified_by AS v_by
               FROM manual_verification_corrections c
               JOIN manual_delivery_verifications v
                 ON v.tenant_id=c.tenant_id
                AND v.id=c.original_verification_id
               WHERE c.tenant_id=? AND c.delivery_id=?
                 AND c.correction_effect='INVALIDATE'""",
            (TENANT_ID, delivery["id"]),
        ).fetchall()
        invalidated_verification_ids = {
            int(row["orig_id"]) for row in correction_rows
        }
        # R4-02 (R3-M13-01) as corrected by R5-02 (R4 ruling; D-R4-3
        # REJECTED): invalidation scope follows the correction's
        # reason category, because verifier independence is NOT
        # evidence independence -- a second person reading the same
        # wrong evidence does not make it true.
        # - EVIDENCE_ERROR: the shared evidence itself is discredited.
        #   R6-02-01 (R5 ruling
        #   SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R5-20261208): the taint
        #   key is (delivery, evidence sha256) -- evidence CONTENT
        #   identity within this delivery. The R5-02 key (event,
        #   evidence file, evidence hash) let the same wrong physical
        #   evidence, re-registered under a new evidence file id (or
        #   a new event), escape the taint and keep/restore
        #   LEGAL/COMPLETED; content identity closes that: EVERY
        #   PASSED in this delivery whose evidence content hash
        #   equals the corrected evidence's hash falls, whoever
        #   verified it, whatever event or file id it is bound to,
        #   and re-uploading the same wrong file cannot restore
        #   credibility. The taint never crosses deliveries/tenants
        #   (this query is already scoped to THIS delivery).
        # - JUDGMENT_ERROR: only the misjudging verifier's own records
        #   over that evidence fall (event, evidence file, evidence
        #   hash, verifier); another verifier's judgement over sound
        #   evidence stands. Judgement errors do NOT propagate by
        #   content (key unchanged from R5-02).
        # Records on a genuinely different evidence basis (another
        # evidence hash) are independent and keep their effect under
        # either category. This is NOT a "latest FAILED overturns
        # PASSED" rule: FAILED records never taint anything; only a
        # formal INVALIDATE correction does.
        tainted_evidence_keys = {
            (int(row["d_id"]), row["e_sha"])
            for row in correction_rows
            if _correction_category_of(row["c_reason"]) == "EVIDENCE_ERROR"
        }
        tainted_judgment_keys = {
            (int(row["ev_id"]), int(row["ef_id"]), row["e_sha"],
             int(row["v_by"]))
            for row in correction_rows
            if _correction_category_of(row["c_reason"]) == "JUDGMENT_ERROR"
        }
        verified = []
        for e in events:
            if int(e["id"]) in invalidated_ids:
                continue
            if not _manual_verifiable_event(delivery["method"], e["event_type"]):
                continue
            vers = db.execute(
                """SELECT * FROM manual_delivery_verifications
                   WHERE tenant_id=? AND delivery_id=? AND event_id=?
                     AND verification_result='PASSED'""",
                (TENANT_ID, delivery["id"], e["id"]),
            ).fetchall()
            for v in vers:
                if int(v["id"]) in invalidated_verification_ids:
                    continue
                if (int(delivery["id"]), v["evidence_sha256"]) \
                        in tainted_evidence_keys:
                    continue
                if (int(v["event_id"]), int(v["evidence_file_id"]),
                        v["evidence_sha256"], int(v["verified_by"])) \
                        in tainted_judgment_keys:
                    continue
                if v["package_hash"] != delivery["package_hash"]:
                    continue
                if v["method"] != delivery["method"]:
                    continue
                if int(v["recipient_party_id"]) != int(inst["recipient_party_id"]):
                    continue
                if (v["occurred_at"] != e["occurred_at"]
                        or v["occurred_on"] != e["occurred_on"]):
                    continue
                if (delivery["method"] == "MEDIA"
                        and e["event_type"] in ("DELIVERED_BASIS", "RECEIPT_CONFIRMED")
                        and e["evidence_file_id"] != v["evidence_file_id"]):
                    continue
                sf = db.execute(
                    """SELECT sha256, status FROM stored_files
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, int(v["evidence_file_id"])),
                ).fetchone()
                if sf is None or sf["sha256"] != v["evidence_sha256"]:
                    continue
                if (delivery["method"] == "MEDIA"
                        and e["event_type"] in ("DELIVERED_BASIS", "RECEIPT_CONFIRMED")
                        and sf["status"] != "ACTIVE"):
                    continue
                if delivery["method"] in ELECTRONIC_METHODS:
                    # Supplement item 4: manual electronic delivery also
                    # requires the provision gate as of the occurrence
                    # time (historical consent), not just evidence.
                    ok, _cid, _reason = check_provision_gate(
                        db, inst["recipient_party_id"],
                        inst["document_type"], delivery["method"],
                        delivery["record_format"],
                        at_time=e["occurred_at"] or e["occurred_on"],
                        historical=True, require_format=True,
                    )
                    if not ok:
                        continue
                verified.append(e)
                break
        return verified

    def _manual_legality(db, delivery, *, events=None):
        if delivery["legality_assessment"] == "ILLEGAL_RECORDED":
            # Recorded illegality is a preserved fact; later evidence or
            # verification never upgrades it automatically.
            return "ILLEGAL_RECORDED"
        inst = db.execute(
            """SELECT id, recipient_party_id, document_type
               FROM document_instances WHERE tenant_id=? AND id=?""",
            (TENANT_ID, delivery["instance_id"]),
        ).fetchone()
        if inst is None:
            return "UNVERIFIED"
        if events is None:
            events = db.execute(
                """SELECT * FROM delivery_events
                   WHERE tenant_id=? AND delivery_id=? ORDER BY id""",
                (TENANT_ID, delivery["id"]),
            ).fetchall()
        if any(e["event_type"] != "RECEIPT_CONFIRMED"
               for e in _verified_manual_events(db, delivery, inst, events)):
            return "LEGAL"
        return "UNVERIFIED"

    def _trusted_completion_events(db, delivery, *, events=None):
        """RW4-M02/M05 shared trusted-event resolution. Returns the live
        (non-invalidated, non-CORRECTION) events that may contribute to
        this delivery's completion facts:
        - SYSTEM_EXECUTED: only events whose receipt binds this exact
          delivery/package/method/destination with result=SUCCESS.
        - MANUAL_REGISTERED: only events in the verified set
          (_verified_manual_events).
        Current and historical completion both derive
        from this single set, so state and time can never disagree."""
        inst = db.execute(
            """SELECT id, recipient_party_id, package_hash, document_type
               FROM document_instances WHERE tenant_id=? AND id=?""",
            (TENANT_ID, delivery["instance_id"]),
        ).fetchone()
        if inst is None:
            return []
        dest = _parse_json(delivery["destination_snapshot"], {})
        if not isinstance(dest, dict):
            return []
        if events is None:
            events = db.execute(
                """SELECT * FROM delivery_events
                   WHERE tenant_id=? AND delivery_id=? ORDER BY id""",
                (TENANT_ID, delivery["id"]),
            ).fetchall()
        invalidated_ids = {
            int(e["corrects_event_id"])
            for e in events
            if e["event_type"] == "CORRECTION"
            and e["correction_effect"] == "INVALIDATE"
            and e["corrects_event_id"] is not None
        }
        live_events = [
            e for e in events
            if int(e["id"]) not in invalidated_ids
            and e["event_type"] != "CORRECTION"
        ]
        channel = delivery["channel"]
        if channel == "SYSTEM_EXECUTED":
            trusted = []
            for e in live_events:
                if e["receipt_id"] is None:
                    continue
                receipt = db.execute(
                    """SELECT * FROM delivery_execution_receipts
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, int(e["receipt_id"])),
                ).fetchone()
                if (receipt is not None and e["occurred_at"] == receipt["executed_at"]
                        and _receipt_valid_for_completion(db, receipt, delivery, inst, dest)):
                    trusted.append(e)
            return trusted
        if channel == "MANUAL_REGISTERED":
            verified_ids = {
                int(e["id"])
                for e in _verified_manual_events(db, delivery, inst, events)
            }
            return [e for e in live_events if int(e["id"]) in verified_ids]
        return []

    def _delivery_completion_fact(db, delivery, *, fact_filter=None):
        """R4-05: the fact time at which this delivery's trusted
        completion event set became satisfied, or None. EMAIL_SEND
        completes at its RECORD_COMPLETED event; HAND / PAPER_MAIL at
        DELIVERED_BASIS; MEDIA at the composite interval of
        RECORD_COMPLETED and (RECEIPT_CONFIRMED or DELIVERED_BASIS)
        (R5-05-B: lower = max of lowers, upper = max of uppers,
        returned as an interval pair). Only trusted events (the same
        set delivery_completed consumes) count, and only events
        passing fact_filter, so the completion time and the
        completion judgement can never disagree."""
        method = delivery["method"]
        if method not in ("EMAIL_SEND", "MEDIA", "HAND", "PAPER_MAIL",
                          "PORTAL_VIEW"):
            return None
        events = []
        for event in _trusted_completion_events(db, delivery):
            raw = event["occurred_at"] or event["occurred_on"]
            if raw is None:
                continue
            fact = _check_fact_time(raw, "occurred_at")
            if fact_filter is not None and not fact_filter(fact):
                continue
            events.append((fact, event["event_type"]))
        events.sort(key=lambda pair: _fact_interval(pair[0]))
        seen = set()
        first_of_type = {}
        for fact, event_type in events:
            seen.add(event_type)
            first_of_type.setdefault(event_type, fact)
            if method == "EMAIL_SEND" and "RECORD_COMPLETED" in seen:
                return fact
            if method == "PORTAL_VIEW" and "RECORD_COMPLETED" in seen:
                return fact
            if method in ("HAND", "PAPER_MAIL") \
                    and "DELIVERED_BASIS" in seen:
                return fact
            if method == "MEDIA" and "RECORD_COMPLETED" in seen and (
                "RECEIPT_CONFIRMED" in seen or "DELIVERED_BASIS" in seen
            ):
                # R5-05-B: the MEDIA completion fact is the COMPOSITE
                # of the necessary events' intervals, not the single
                # event that completed the set: completion cannot be
                # proven before the latest possible instant of EVERY
                # necessary event. lower = max of the necessary
                # events' lowers, upper = max of their uppers. The
                # confirming event is the one that completed the set
                # (the other necessary event is RECORD_COMPLETED).
                confirm_candidates = [
                    t for t in ("RECEIPT_CONFIRMED", "DELIVERED_BASIS")
                    if t in seen
                ]
                confirm_type = min(
                    confirm_candidates,
                    key=lambda t: _fact_interval(first_of_type[t]))
                parts = [first_of_type["RECORD_COMPLETED"],
                         first_of_type[confirm_type]]
                lowers, uppers = zip(*(_fact_interval(f) for f in parts))
                return max(lowers), max(uppers)
        return None

    def delivery_completed(db, delivery, *, events=None, fact_filter=None):
        inst = db.execute(
            """SELECT id, recipient_party_id, package_hash, document_type
               FROM document_instances WHERE tenant_id=? AND id=?""",
            (TENANT_ID, delivery["instance_id"]),
        ).fetchone()
        if inst is None or not inst["package_hash"]:
            return False
        if delivery["package_hash"] != inst["package_hash"]:
            return False
        dest = _parse_json(delivery["destination_snapshot"], {})
        if not isinstance(dest, dict):
            return False
        dest_party = dest.get("party_id")
        if dest_party is None:
            dest_party = dest.get("recipient_party_id")
        # RW-1 M-06: a delivery with no bound destination identity can
        # never be counted complete; absence must not skip the check.
        if dest_party is None or not _is_int(dest_party):
            return False
        if int(dest_party) != int(inst["recipient_party_id"]):
            return False

        if events is None:
            events = db.execute(
                """SELECT * FROM delivery_events
                   WHERE tenant_id=? AND delivery_id=? ORDER BY id""",
                (TENANT_ID, delivery["id"]),
            ).fetchall()
        channel = delivery["channel"]
        method = delivery["method"]
        if channel == "SYSTEM_EXECUTED":
            if method in ELECTRONIC_METHODS:
                if (
                    delivery["consent_id"] is None
                    or delivery["authorized_at"] is None
                    or delivery["qualification_check"] == "FAILED"
                ):
                    return False
                allowed, _, _ = check_provision_gate(
                    db, inst["recipient_party_id"], inst["document_type"], method,
                    delivery["record_format"], at_time=delivery["authorized_at"],
                    consent_id=delivery["consent_id"], historical=True,
                    portal_evaluation=(method in DISABLED_PORTAL_METHODS),
                )
                if not allowed:
                    return False
        elif channel == "MANUAL_REGISTERED":
            if _manual_legality(db, delivery, events=events) != "LEGAL":
                return False
        else:
            return False

        valid_types = {
            e["event_type"]
            for e in _trusted_completion_events(db, delivery, events=events)
            if fact_filter is None or fact_filter(e["occurred_at"] or e["occurred_on"])
        }
        if method == "EMAIL_SEND":
            return "RECORD_COMPLETED" in valid_types
        if method == "MEDIA":
            return "RECORD_COMPLETED" in valid_types and (
                "RECEIPT_CONFIRMED" in valid_types
                or "DELIVERED_BASIS" in valid_types
            )
        if method in ("HAND", "PAPER_MAIL"):
            return "DELIVERED_BASIS" in valid_types
        if method == "PORTAL_VIEW":
            return "RECORD_COMPLETED" in valid_types
        return False

    def _validate_delivery_destination(inst, destination_snapshot):
        # RW-1 M-06: every delivery attempt (execute + manual) must bind a
        # concrete destination party identical to the instance recipient.
        if not isinstance(destination_snapshot, dict) or not destination_snapshot:
            invalid(
                "destination_snapshot に対象当事者が含まれていません"
                "（RW-1 M-06）"
            )
        dest_party = destination_snapshot.get("party_id")
        if dest_party is None:
            dest_party = destination_snapshot.get("recipient_party_id")
        if dest_party is None or not _is_int(dest_party):
            invalid(
                "destination_snapshot に party_id が必要です（RW-1 M-06）"
            )
        if int(dest_party) != int(inst["recipient_party_id"]):
            invalid(
                "交付先当事者が文書の宛先と一致しません（RW-1 M-06）"
            )

    def _delivery_retry(db, key, request_hash):
        existing = db.execute(
            """SELECT * FROM document_deliveries
               WHERE tenant_id=? AND execution_idempotency_key=? FOR UPDATE""",
            (TENANT_ID, key),
        ).fetchone()
        if existing is None:
            return None
        if existing["request_hash"] != request_hash:
            conflict("execution_idempotency_key が別の交付試行に使用されています"
                     "（交付先・方法・形式・事実が一致しません）")
        return _delivery_view(db, existing)

    def _delivery_request_hash(channel, values, **facts):
        identity = {key: value for key, value in values.items()
                    if key != "execution_idempotency_key" and value is not None}
        method_type = values.get("method_type")
        identity.update(method_type=values["method"] if method_type is None else method_type, **facts)
        return canonical_sha256(dict(channel=channel, request=identity))

    @router.post("/deliveries/execute", status_code=201)
    def execute_delivery(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            (
                "instance_id", "method", "destination_snapshot",
                "execution_idempotency_key", "consent_id", "method_type",
                "record_format", "initial_event", "occurred_at",
                "evidence_file_id", "note",
            ),
            required=(
                "instance_id", "method", "destination_snapshot",
                "execution_idempotency_key",
            ),
        )
        if not _is_int(values["instance_id"]):
            invalid("instance_id は整数で指定してください")
        method = values["method"]
        if method not in ALL_DELIVERY_METHODS:
            invalid("method が正しくありません")
        if not isinstance(values["destination_snapshot"], dict):
            invalid("destination_snapshot は JSON オブジェクトで指定してください")
        _check_str(
            values["execution_idempotency_key"], "execution_idempotency_key", 120,
        )
        initial_event = values.get("initial_event")
        if initial_event is not None and initial_event not in INITIAL_DELIVERY_EVENTS:
            invalid("initial_event が正しくありません")
        # RW-1 M-03: completion facts cannot be attached at execute time.
        if initial_event is not None and initial_event in COMPLETION_INITIAL_EVENTS:
            reject_audit(
                actor, "g104.delivery.rejected", "document_instances",
                values["instance_id"],
                f"initial_event={initial_event} は交付完了事実のため実行時に"
                "付与できません（RW-1 M-03）",
            )
            invalid(
                "交付完了を構成するイベントは実行リクエストで宣言できません"
                "（RW-1 M-03）"
            )
        if values.get("consent_id") is not None and not _is_int(values["consent_id"]):
            invalid("consent_id は整数で指定してください")
        if values.get("evidence_file_id") is not None and not _is_int(
            values["evidence_file_id"]
        ):
            invalid("evidence_file_id は整数で指定してください")

        if method in DISABLED_PORTAL_METHODS:
            reject_audit(
                actor, "g104.delivery.rejected", "document_instances",
                values["instance_id"],
                f"ポータル交付方法 {method} は G1-06 まで無効化されています（spec 6.5）",
            )
            blocked([
                f"交付方法 {method} は G1-06 まで無効化されています（spec 6.5）"
            ])

        requested_at = (
            _check_datetime(values["occurred_at"], "occurred_at")
            if values.get("occurred_at") is not None else None
        )
        request_hash = _delivery_request_hash("SYSTEM_EXECUTED", values, occurred_at=requested_at)

        def operation(db):
            retry = _delivery_retry(db, values["execution_idempotency_key"], request_hash)
            if retry is not None:
                return retry

            # RW-1 M-04: the consent method_type is server-bound to the actual
            # execution method; a divergent caller-supplied value is rejected.
            if (
                values.get("method_type") is not None
                and values["method_type"] != method
            ):
                reject_audit(
                    actor, "g104.delivery.rejected", "document_instances",
                    values["instance_id"],
                    "method_type が実際の交付方法と一致しません（RW-1 M-04）",
                )
                invalid("method_type は実際の交付方法と一致する必要があります（RW-1 M-04）")
            inst = get(db, "document_instances", values["instance_id"], lock=True)
            retry = _delivery_retry(db, values["execution_idempotency_key"], request_hash)
            if retry is not None:
                return retry
            _check_str(values.get("record_format"), "record_format", 64, required=False)
            if inst["status"] != "ISSUED" or not inst["package_hash"]:
                reject_audit(
                    actor, "g104.delivery.rejected", "document_instances",
                    inst["id"],
                    f"状態 {inst['status']} の文書は交付実行できません（ISSUED が必要です）",
                )
                blocked(["ISSUED 状態の文書のみ交付実行できます"])

            # RW-1 M-04/M-06 (inside txn): destination binding + method binding
            _validate_delivery_destination(inst, values["destination_snapshot"])
            method_type = method
            record_format = values.get("record_format")
            now = _now_utc()

            # RW3-M02 (supplement item 1 (d)(2)): a method with no
            # server-registered executor is refused outright -- no
            # SYSTEM_EXECUTED fact is created. This build registers no
            # production executor, so the execute entry point is
            # fail-closed as a whole; the refusal is audit-recorded.
            executor_entry = DELIVERY_EXECUTORS.get(method)
            if executor_entry is None:
                reason = (
                    f"交付方法 {method} にはサーバ登録済みの実行器が存在しないため"
                    "実行できません（RW3-M02 fail-closed）"
                )
                reject_audit(
                    actor, "g104.delivery.rejected", "document_instances",
                    inst["id"], reason,
                )
                blocked([reason])
            executor_id, executor_fn = executor_entry

            if method in ELECTRONIC_METHODS:
                get(db, "parties", int(inst["recipient_party_id"]), lock=True)
                ok, gate_consent_id, reason = check_provision_gate(
                    db,
                    inst["recipient_party_id"],
                    inst["document_type"],
                    method_type,
                    record_format,
                    at_time=now,
                    consent_id=values.get("consent_id"),
                )
                if not ok:
                    reject_audit(
                        actor, "g104.delivery.rejected", "document_instances",
                        inst["id"], reason,
                    )
                    blocked([reason])
                consent_id = gate_consent_id
                qual_check = "PASSED"
            else:
                consent_id = None
                qual_check = "NOT_REQUIRED"

            max_attempt = db.execute(
                """SELECT COALESCE(MAX(attempt_no), 0) AS m
                   FROM document_deliveries
                   WHERE tenant_id=? AND instance_id=? FOR UPDATE""",
                (TENANT_ID, inst["id"]),
            ).fetchone()["m"]
            attempt_no = int(max_attempt) + 1

            deliv_id = insert(db, actor, "document_deliveries", dict(
                instance_id=inst["id"],
                attempt_no=attempt_no,
                method=method,
                destination_snapshot=canonical_json(values["destination_snapshot"]),
                package_hash=inst["package_hash"],
                consent_id=consent_id,
                authorized_at=now,
                method_type=method_type,
                record_format=record_format,
                qualification_check=qual_check,
                initiated_by=actor.user_id,
                initiated_at=now,
                channel="SYSTEM_EXECUTED",
                execution_idempotency_key=values["execution_idempotency_key"],
                request_hash=request_hash,
                status="INITIATED",
            ))
            if initial_event is not None:
                occ = requested_at or now
                if values.get("evidence_file_id") is not None:
                    get(db, "stored_files", values["evidence_file_id"])
                insert(db, actor, "delivery_events", dict(
                    delivery_id=deliv_id,
                    event_type=initial_event,
                    occurred_at=occ,
                    recorded_by=actor.user_id,
                    evidence_file_id=values.get("evidence_file_id"),
                    note=values.get("note"),
                ))
            # RW3-M02: the registered executor performs the act at the
            # submission point; its outcome is bound into a trusted
            # receipt by the internal issuance path, and the resulting
            # event (if any) carries that receipt. FAILED/UNKNOWN
            # outcomes are recorded honestly and never complete.
            outcome = executor_fn(method, {
                "instance_id": inst["id"],
                "method_type": method_type,
                "record_format": record_format,
                "destination_snapshot": values["destination_snapshot"],
                "execution_idempotency_key": values["execution_idempotency_key"],
            })
            exec_result = outcome.get("result")
            if exec_result not in ("SUCCESS", "FAILED", "UNKNOWN"):
                exec_result = "UNKNOWN"
            delivery_row = get(db, "document_deliveries", deliv_id)
            receipt_id = _issue_execution_receipt(
                db, actor, delivery_row, executor_id, exec_result,
                outcome.get("execution_reference")
                or f"{executor_id}:{deliv_id}",
                now,
            )
            if exec_result == "SUCCESS":
                submit_event = {
                    "EMAIL_SEND": "RECORD_COMPLETED",
                    "HAND": "DELIVERED_BASIS",
                    "MEDIA": "RECORD_COMPLETED",
                    "PAPER_MAIL": "DISPATCHED",
                }.get(method, "DISPATCHED")
                insert(db, actor, "delivery_events", dict(
                    delivery_id=deliv_id,
                    event_type=submit_event,
                    occurred_at=now,
                    recorded_by=actor.user_id,
                    receipt_id=receipt_id,
                    note=f"executor:{executor_id}",
                ))
            else:
                insert(db, actor, "delivery_events", dict(
                    delivery_id=deliv_id,
                    event_type=(
                        "FAILED" if exec_result == "FAILED"
                        else "UNKNOWN_RESULT"
                    ),
                    occurred_at=now,
                    recorded_by=actor.user_id,
                    receipt_id=receipt_id,
                    note=f"executor:{executor_id}:{exec_result}",
                ))
            audit104(
                db, actor, "g104.deliveries.execute",
                "document_deliveries", deliv_id,
                ref=f"instance:{inst['id']}:attempt:{attempt_no}",
            )
            return _delivery_view(db, get(db, "document_deliveries", deliv_id))

        return write(operation)

    @router.post("/deliveries/register-manual", status_code=201)
    def register_manual_delivery(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            (
                "instance_id", "method", "destination_snapshot",
                "execution_idempotency_key", "legality_assessment",
                "historical_copy_ref", "method_type", "record_format",
                "occurred_at", "events", "note", "evidence_file_id",
            ),
            required=("instance_id", "method", "destination_snapshot"),
        )
        if not _is_int(values["instance_id"]):
            invalid("instance_id は整数で指定してください")
        method = values["method"]
        if method not in ALL_DELIVERY_METHODS:
            invalid("method が正しくありません")
        if method in DISABLED_PORTAL_METHODS:
            reject_audit(
                actor, "g104.delivery.rejected", "document_instances",
                values["instance_id"],
                f"ポータル交付方法 {method} は G1-06 まで無効化されています（spec 6.5）",
            )
            blocked([
                f"交付方法 {method} は G1-06 まで無効化されています（spec 6.5）"
            ])
        if not isinstance(values["destination_snapshot"], dict):
            invalid("destination_snapshot は JSON オブジェクトで指定してください")
        if values.get("legality_assessment") is not None and (
            values["legality_assessment"] not in LEGALITY_ASSESSMENTS
        ):
            invalid("legality_assessment が正しくありません")
        idem_key = (
            values.get("execution_idempotency_key")
            or f"manual-{uuid.uuid4().hex}"
        )
        _check_str(idem_key, "execution_idempotency_key", 120)
        occurred = values.get("occurred_at")
        if occurred is not None:
            occurred = _check_fact_time(occurred, "occurred_at")
        events_payload = values.get("events", [])
        if not isinstance(events_payload, list):
            invalid("events は JSON 配列で指定してください")
        if occurred is None and not events_payload:
            invalid("過去の交付の occurred_at または events.occurred_at が必要です")
        initial_events = []
        for event in events_payload:
            ev = body_of(event, ("event_type", "occurred_at", "evidence_file_id", "note"),
                         required=("event_type",))
            event_type = ev["event_type"]
            if not isinstance(event_type, str) or event_type not in DELIVERY_EVENT_TYPES:
                invalid("events 内の event_type が正しくありません")
            if event_type == "CORRECTION":
                invalid("初期登録時に CORRECTION イベントは登録できません")
            event_time = ev.get("occurred_at")
            if event_time is None:
                event_time = occurred
            event_time = _check_fact_time(event_time, "events.occurred_at")
            evidence_id = ev.get("evidence_file_id")
            if evidence_id is not None and not _is_int(evidence_id):
                invalid("events.evidence_file_id は整数で指定してください")
            initial_events.append(dict(
                event_type=event_type,
                occurred_at=event_time if isinstance(event_time, datetime) else None,
                occurred_on=event_time if type(event_time) is date else None,
                evidence_file_id=evidence_id, note=ev.get("note"),
            ))
        request_hash = _delivery_request_hash("MANUAL_REGISTERED", values,
                                              occurred_at=occurred, events=initial_events)

        def operation(db):
            retry = _delivery_retry(db, idem_key, request_hash)
            if retry is not None:
                return retry

            inst = get(db, "document_instances", values["instance_id"], lock=True)
            retry = _delivery_retry(db, idem_key, request_hash)
            if retry is not None:
                return retry
            _check_str(values.get("record_format"), "record_format", 64, required=False)
            if not inst["package_hash"]:
                invalid("発行済みパッケージ（package_hash）がない文書には登録できません")

            # RW-1 M-06: manual registrations are bound to the recipient too.
            _validate_delivery_destination(inst, values["destination_snapshot"])
            # RW-1 M-04: method_type is server-bound to the actual method.
            if (
                values.get("method_type") is not None
                and values["method_type"] != method
            ):
                invalid("method_type は実際の交付方法と一致する必要があります（RW-1 M-04）")
            method_type = method
            # RW3-M03 (supplement item 4): registration records only the
            # honest fact. ILLEGAL_RECORDED is preserved as recorded;
            # everything else starts UNVERIFIED. LEGAL is never stored
            # from caller claims or mere file existence -- it is derived
            # at read time from a bound manual verification record
            # (_manual_legality).
            claimed_legality = values.get("legality_assessment")
            if claimed_legality == "ILLEGAL_RECORDED":
                legality = "ILLEGAL_RECORDED"
            else:
                legality = "UNVERIFIED"

            max_attempt = db.execute(
                """SELECT COALESCE(MAX(attempt_no), 0) AS m
                   FROM document_deliveries
                   WHERE tenant_id=? AND instance_id=? FOR UPDATE""",
                (TENANT_ID, inst["id"]),
            ).fetchone()["m"]
            attempt_no = int(max_attempt) + 1
            now = _now_utc()

            deliv_id = insert(db, actor, "document_deliveries", dict(
                instance_id=inst["id"],
                attempt_no=attempt_no,
                method=method,
                destination_snapshot=canonical_json(values["destination_snapshot"]),
                package_hash=inst["package_hash"],
                method_type=method_type,
                record_format=values.get("record_format"),
                initiated_by=actor.user_id,
                initiated_at=now,
                manual_occurred_at=occurred if isinstance(occurred, datetime) else None,
                manual_occurred_on=occurred if type(occurred) is date else None,
                channel="MANUAL_REGISTERED",
                execution_idempotency_key=idem_key,
                request_hash=request_hash,
                historical_copy_ref=values.get("historical_copy_ref"),
                legality_assessment=legality,
                status="INITIATED",
            ))
            for event in initial_events:
                if event["evidence_file_id"] is not None:
                    get(db, "stored_files", event["evidence_file_id"])
                insert(db, actor, "delivery_events", dict(
                    event, delivery_id=deliv_id, recorded_by=actor.user_id,
                ))
            audit104(
                db, actor, "g104.deliveries.register_manual",
                "document_deliveries", deliv_id,
                ref=f"instance:{inst['id']}:{legality}",
            )
            return _delivery_view(db, get(db, "document_deliveries", deliv_id))

        return write(operation)

    @router.post("/deliveries/{delivery_id}/events", status_code=201)
    def append_delivery_event(delivery_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(
            payload,
            (
                "event_type", "corrects_event_id", "correction_effect",
                "occurred_at", "evidence_file_id", "note",
            ),
            required=("event_type", "occurred_at"),
        )
        event_type = values["event_type"]
        if event_type not in DELIVERY_EVENT_TYPES:
            invalid("event_type が正しくありません")
        occurred = _check_fact_time(values["occurred_at"], "occurred_at")
        if event_type == "CORRECTION":
            if not _is_int(values.get("corrects_event_id")):
                invalid("CORRECTION には corrects_event_id が必要です")
            if values.get("correction_effect") != "INVALIDATE":
                invalid(
                    "correction_effect は INVALIDATE のみ許可されています"
                    "（REPLACE は禁止）"
                )
        else:
            if (
                values.get("corrects_event_id") is not None
                or values.get("correction_effect") is not None
            ):
                invalid("CORRECTION 以外では corrects_event_id / correction_effect を指定できません")
        if values.get("evidence_file_id") is not None and not _is_int(
            values["evidence_file_id"]
        ):
            invalid("evidence_file_id は整数で指定してください")

        def operation(db):
            deliv = get(db, "document_deliveries", delivery_id, lock=True)
            if (
                deliv["channel"] == "SYSTEM_EXECUTED"
                and event_type in (
                    "RECORD_COMPLETED", "DELIVERED_BASIS", "VIEW_AVAILABLE",
                    "RECEIPT_CONFIRMED",
                )
            ):
                # RW3-M02: system completion events exist only as
                # receipt-bound events issued by the executor path.
                # The public API cannot create them, with or without an
                # evidence file, and cannot specify a receipt_id
                # (body_of rejects the key).
                reason = (
                    "システム実行の完了イベントは実行器の回執に紐付くもの"
                    "だけが有効であり、公開APIからは作成できません（RW3-M02）"
                )
                reject_audit(
                    actor, "g104.delivery.rejected", "document_deliveries",
                    delivery_id, reason,
                )
                invalid(reason)
            if event_type == "CORRECTION":
                target = db.execute(
                    """SELECT * FROM delivery_events
                       WHERE tenant_id=? AND id=? AND delivery_id=?""",
                    (TENANT_ID, values["corrects_event_id"], delivery_id),
                ).fetchone()
                if target is None:
                    invalid("訂正対象のイベントがこの交付試行に見つかりません")
            if values.get("evidence_file_id") is not None:
                get(db, "stored_files", values["evidence_file_id"])
            ev_id = insert(db, actor, "delivery_events", dict(
                delivery_id=delivery_id,
                event_type=event_type,
                corrects_event_id=values.get("corrects_event_id"),
                correction_effect=values.get("correction_effect"),
                occurred_at=occurred if isinstance(occurred, datetime) else None,
                occurred_on=occurred if type(occurred) is date else None,
                recorded_by=actor.user_id,
                evidence_file_id=values.get("evidence_file_id"),
                note=values.get("note"),
            ))
            audit104(
                db, actor, "g104.delivery_events.append",
                "delivery_events", ev_id,
                ref=f"delivery:{delivery_id}:{event_type}",
            )
            return {
                "event": dict(get(db, "delivery_events", ev_id)),
                "delivery": _delivery_view(
                    db, get(db, "document_deliveries", delivery_id),
                ),
            }

        return write(operation)

    @router.post("/deliveries/{delivery_id}/verifications", status_code=201)
    def create_manual_verification(delivery_id: int, payload: dict,
                                   actor=Depends(manager)):
        # RW3-M03: a verification is recorded by an authorized role; the
        # verifier identity is the authenticated actor -- callers cannot
        # supply verified_by (body_of rejects the key). The record binds
        # delivery/event/package/method/recipient and the evidence file
        # bound to that event, with its measured sha256.
        values = body_of(
            payload,
            ("event_id", "evidence_file_id", "verification_result"),
            required=("event_id", "evidence_file_id", "verification_result"),
        )
        if not _is_int(values["event_id"]):
            invalid("event_id は整数で指定してください")
        if not _is_int(values["evidence_file_id"]):
            invalid("evidence_file_id は整数で指定してください")
        if values["verification_result"] not in ("PASSED", "FAILED"):
            invalid("verification_result は PASSED / FAILED のいずれかです")

        def operation(db):
            deliv = get(db, "document_deliveries", delivery_id, lock=True)
            if deliv["channel"] != "MANUAL_REGISTERED":
                invalid("人工交付（MANUAL_REGISTERED）の試行にのみ核査記録を登録できます")
            ev = db.execute(
                """SELECT * FROM delivery_events
                   WHERE tenant_id=? AND id=? AND delivery_id=?""",
                (TENANT_ID, values["event_id"], delivery_id),
            ).fetchone()
            if ev is None:
                invalid("対象イベントがこの交付試行に見つかりません")
            if not _manual_verifiable_event(deliv["method"], ev["event_type"]):
                invalid("核査対象は交付基礎イベントまたは MEDIA の受領確認です")
            if ev["evidence_file_id"] is None or int(ev["evidence_file_id"]) != int(values["evidence_file_id"]):
                invalid("核査証憑は対象イベントに紐付く証憑ファイルでなければなりません")
            sf = get(db, "stored_files", values["evidence_file_id"])
            inst = get(db, "document_instances", deliv["instance_id"])
            row_id = insert(db, actor, "manual_delivery_verifications", dict(
                delivery_id=delivery_id,
                event_id=ev["id"],
                package_hash=deliv["package_hash"],
                method=deliv["method"],
                recipient_party_id=inst["recipient_party_id"],
                evidence_file_id=sf["id"],
                evidence_sha256=sf["sha256"],
                occurred_at=ev["occurred_at"],
                occurred_on=ev["occurred_on"],
                verified_by=actor.user_id,
                verified_at=_now_utc(),
                verification_result=values["verification_result"],
            ))
            audit104(
                db, actor, "g104.deliveries.verify_manual",
                "manual_delivery_verifications", row_id,
                ref=f"delivery:{delivery_id}:event:{ev['id']}",
            )
            return dict(get(db, "manual_delivery_verifications", row_id))

        return write(operation)

    @router.post("/deliveries/{delivery_id}/verifications/{verification_id}/corrections",
                 status_code=201)
    def correct_manual_verification(delivery_id: int, verification_id: int,
                                    payload: dict, actor=Depends(manager)):
        fields = ("correction_effect", "reason", "evidence_file_id",
                  "reason_category")
        values = body_of(
            payload, fields,
            required=("correction_effect", "reason", "evidence_file_id"))
        if values["correction_effect"] != "INVALIDATE":
            invalid("correction_effect は INVALIDATE を指定してください")
        if not _is_int(values["evidence_file_id"]):
            invalid("evidence_file_id は整数で指定してください")
        if not isinstance(values["reason"], str) or not values["reason"].strip():
            invalid("訂正理由を入力してください")
        # R5-02: the reason category decides the invalidation scope
        # (see _correction_category_of). It is optional at the API and
        # defaults to EVIDENCE_ERROR -- the conservative, wider scope --
        # when omitted; the chosen category is stored as a leading
        # token in the reason fact text (zero schema change).
        category = values.get("reason_category") or "EVIDENCE_ERROR"
        if category not in CORRECTION_CATEGORIES:
            invalid("reason_category は EVIDENCE_ERROR / JUDGMENT_ERROR "
                    "のいずれかです")
        reason = "[" + category + "] " + values["reason"].strip()

        def operation(db):
            deliv = get(db, "document_deliveries", delivery_id, lock=True)
            if deliv["channel"] != "MANUAL_REGISTERED":
                invalid("人工交付（MANUAL_REGISTERED）の試行にのみ核査訂正を登録できます")
            ver = db.execute(
                """SELECT * FROM manual_delivery_verifications
                   WHERE tenant_id=? AND id=? AND delivery_id=?""",
                (TENANT_ID, verification_id, delivery_id),
            ).fetchone()
            if ver is None:
                invalid("対象の核査記録がこの交付試行に見つかりません")
            if ver["verification_result"] != "PASSED":
                invalid("PASSED の核査記録のみ無効化できます")
            existing = db.execute(
                """SELECT id FROM manual_verification_corrections
                   WHERE tenant_id=? AND original_verification_id=?""",
                (TENANT_ID, verification_id),
            ).fetchone()
            if existing is not None:
                conflict("この核査記録は既に訂正されています")
            sf = _physically_verified_evidence_file(
                db, values["evidence_file_id"])
            row_id = insert(db, actor, "manual_verification_corrections", dict(
                delivery_id=delivery_id,
                event_id=ver["event_id"],
                original_verification_id=ver["id"],
                correction_effect="INVALIDATE",
                reason=reason,
                evidence_file_id=sf["id"],
                evidence_sha256=sf["sha256"],
                corrected_by=actor.user_id,
                corrected_at=_now_utc(),
            ))
            audit104(
                db, actor, "g104.deliveries.correct_verification",
                "manual_verification_corrections", row_id,
                ref=f"delivery:{delivery_id}:verification:{verification_id}",
            )
            events = db.execute(
                """SELECT * FROM delivery_events
                   WHERE tenant_id=? AND delivery_id=? ORDER BY id""",
                (TENANT_ID, delivery_id),
            ).fetchall()
            if not delivery_completed(db, deliv, events=events):
                insert(db, actor, "manual_verification_correction_tasks", dict(
                    correction_id=row_id,
                    delivery_id=delivery_id,
                    event_id=ver["event_id"],
                    instance_id=deliv["instance_id"],
                    task_kind="VERIFICATION_INVALIDATED_REDELIVERY",
                    status="OPEN",
                    detail=reason,
                ))
            return dict(get(db, "manual_verification_corrections", row_id))

        return write(operation)

    @router.get("/deliveries/{delivery_id}/verification-corrections",
                dependencies=[Depends(g104_read)])
    def list_verification_corrections(delivery_id: int):
        with connect() as db:
            get(db, "document_deliveries", delivery_id)
            rows = db.execute(
                """SELECT * FROM manual_verification_corrections
                   WHERE tenant_id=? AND delivery_id=? ORDER BY id""",
                (TENANT_ID, delivery_id),
            ).fetchall()
            return [dict(row) for row in rows]

    @router.get("/verifications/review-queue", dependencies=[Depends(g104_read)])
    def list_verification_review_queue():
        with connect() as db:
            rows = db.execute(
                """SELECT id, delivery_id, event_id, verification_result,
                          evidence_file_id, evidence_sha256, verified_by
                   FROM manual_delivery_verifications WHERE tenant_id=? ORDER BY id""",
                (TENANT_ID,),
            ).fetchall()
            correction_rows = db.execute(
                """SELECT c.original_verification_id AS orig_id,
                          c.delivery_id AS c_delivery_id,
                          c.reason AS c_reason,
                          v.event_id AS ev_id, v.evidence_file_id AS ef_id,
                          v.evidence_sha256 AS e_sha, v.verified_by AS v_by
                   FROM manual_verification_corrections c
                   JOIN manual_delivery_verifications v
                     ON v.tenant_id=c.tenant_id
                    AND v.id=c.original_verification_id
                   WHERE c.tenant_id=? AND c.correction_effect='INVALIDATE'""",
                (TENANT_ID,),
            ).fetchall()
            invalidated_ids = {
                int(row["orig_id"]) for row in correction_rows
            }
            # R5-02 as corrected by R6-02-01 (R5 ruling): same
            # category-aware scopes as _verified_manual_events --
            # EVIDENCE_ERROR taints by evidence CONTENT identity,
            # key (delivery, evidence sha256), regardless of event,
            # evidence file id or verifier; JUDGMENT_ERROR taints
            # only the misjudging verifier's records (key unchanged).
            tainted_evidence_keys = {
                (int(row["c_delivery_id"]), row["e_sha"])
                for row in correction_rows
                if _correction_category_of(row["c_reason"]) == "EVIDENCE_ERROR"
            }
            tainted_judgment_keys = {
                (int(row["c_delivery_id"]), int(row["ev_id"]),
                 int(row["ef_id"]), row["e_sha"], int(row["v_by"]))
                for row in correction_rows
                if _correction_category_of(row["c_reason"]) == "JUDGMENT_ERROR"
            }
        groups = {}
        for row in rows:
            key = (row["delivery_id"], row["event_id"])
            passed_ids, failed_ids = groups.setdefault(key, ([], []))
            if (row["verification_result"] == "PASSED"
                    and int(row["id"]) not in invalidated_ids
                    and (int(row["delivery_id"]), row["evidence_sha256"])
                        not in tainted_evidence_keys
                    and (int(row["delivery_id"]), int(row["event_id"]),
                         int(row["evidence_file_id"]), row["evidence_sha256"],
                         int(row["verified_by"])) not in tainted_judgment_keys):
                passed_ids.append(row["id"])
            elif row["verification_result"] == "FAILED":
                failed_ids.append(row["id"])
        return [
            dict(
                delivery_id=delivery_id,
                event_id=event_id,
                kind="CONFLICTING_VERIFICATIONS",
                passed_verification_ids=passed_ids,
                failed_verification_ids=failed_ids,
            )
            for (delivery_id, event_id), (passed_ids, failed_ids) in sorted(groups.items())
            if passed_ids and failed_ids
        ]

    @router.get("/verifications/correction-tasks", dependencies=[Depends(g104_read)])
    def list_verification_correction_tasks():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM manual_verification_correction_tasks
                   WHERE tenant_id=? ORDER BY id""",
                (TENANT_ID,),
            ).fetchall()
            return [dict(row) for row in rows]

    @router.get("/instances/{instance_id}/delivery-status",
                dependencies=[Depends(g104_read)])
    def get_instance_delivery_status(instance_id: int):
        with connect() as db:
            get(db, "document_instances", instance_id)
            rows = db.execute(
                """SELECT * FROM document_deliveries
                   WHERE tenant_id=? AND instance_id=?
                   ORDER BY attempt_no, id""",
                (TENANT_ID, instance_id),
            ).fetchall()
            attempts = [_delivery_view(db, r) for r in rows]
            return {
                "instance_id": instance_id,
                "delivered": any(a["completed"] for a in attempts),
                "attempts": attempts,
            }

    @router.get("/instances/{instance_id}", dependencies=[Depends(g104_read)])
    def get_instance_detail(instance_id: int):
        with connect() as db:
            inst = get(db, "document_instances", instance_id)
            out = _instance_view(inst)
            deliv_rows = db.execute(
                """SELECT * FROM document_deliveries
                   WHERE tenant_id=? AND instance_id=?
                   ORDER BY attempt_no, id""",
                (TENANT_ID, instance_id),
            ).fetchall()
            deliveries = [_delivery_view(db, r) for r in deliv_rows]
            events = [ev for d in deliveries for ev in d["events"]]
            chain_rows = db.execute(
                """SELECT * FROM document_instances
                   WHERE tenant_id=? AND business_root_key=?
                   ORDER BY revision_no, id""",
                (TENANT_ID, inst["business_root_key"]),
            ).fetchall()
            out["deliveries"] = deliveries
            out["events"] = events
            out["chain"] = [_instance_view(r) for r in chain_rows]
            return out

    # ------------------------------------------------------------------
    # Shared Batch C helpers
    # ------------------------------------------------------------------
    def _user_role_of(role_str):
        if normalize_role is not None:
            return normalize_role(role_str)
        return NORMALIZED_ROLES.get(role_str, role_str)

    def _executive_fact(db, action, object_type, object_id, ref, *, other_than=None, actor_id=None):
        events = db.execute(
            """SELECT actor_id, actor_role FROM audit_events
               WHERE action=? AND object_type=? AND object_id=? AND result='SUCCEEDED'
                 AND JSON_UNQUOTE(JSON_EXTRACT(
                     CASE WHEN JSON_VALID(reason) THEN reason ELSE NULL END, '$.ref'))=?""",
            (action, object_type, object_id, ref),
        ).fetchall()
        return any(
            event["actor_id"] is not None
            and event["actor_id"] != other_than
            and (actor_id is None or event["actor_id"] == actor_id)
            and _user_role_of(event["actor_role"]) == "executive"
            for event in events
        )

    def _determiner_fact(db, action, object_type, object_id, ref, *, actor_id=None):
        # Frozen spec 14.2: a determination owned by manager (executive is
        # included through the manager role hierarchy) is a trusted fact
        # when the audit event actor matches the recorded determiner.
        events = db.execute(
            """SELECT actor_id, actor_role FROM audit_events
               WHERE action=? AND object_type=? AND object_id=? AND result='SUCCEEDED'
                 AND JSON_UNQUOTE(JSON_EXTRACT(
                     CASE WHEN JSON_VALID(reason) THEN reason ELSE NULL END, '$.ref'))=?""",
            (action, object_type, object_id, ref),
        ).fetchall()
        return any(
            event["actor_id"] is not None
            and (actor_id is None or event["actor_id"] == actor_id)
            and _user_role_of(event["actor_role"]) in ("manager", "executive")
            for event in events
        )

    def _store_json_export(db, actor, closure_id, branch_id, fiscal_year,
                           payload_obj, publish):
        raw = canonical_json(payload_obj).encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        stamp = _now_utc().strftime("%Y%m%d%H%M%S%f")
        storage_key = (
            f"g104/closures/{closure_id}-{stamp}-{uuid.uuid4().hex[:8]}.json"
        )
        path = os.path.join(_storage_dir(), storage_key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp_path = path + f".tmp-{uuid.uuid4().hex[:8]}"
        try:
            with open(tmp_path, "wb") as handle:
                handle.write(raw)
            file_id = insert(db, actor, "stored_files", dict(
                storage_key=storage_key,
                original_name=f"book-closure-{branch_id}-{fiscal_year}.json",
                mime_type="application/json",
                size_bytes=len(raw),
                sha256=digest,
                uploaded_by=actor.user_id,
                status="ACTIVE",
            ))
            publish.append((tmp_path, path, digest))
        except Exception:
            Path(tmp_path).unlink(missing_ok=True)
            raise
        return file_id, digest

    def _parse_rule30_item(legal_basis):
        _check_str(legal_basis, "legal_basis", 64)
        text = legal_basis.strip()
        m = re.fullmatch(
            r"(?:RULE30[-_]?|規則30条|第30条)?([1-8])号?", text, re.IGNORECASE,
        )
        if not m:
            invalid("legal_basis は規則30条第1号〜第8号（例: RULE30-6）で指定してください")
        return int(m.group(1))

    def _parse_entrustor_cat(value):
        if _is_int(value) and 1 <= value <= 4:
            return value
        if isinstance(value, str):
            m = re.fullmatch(
                r"(?:RULE30[-_]?|規則30条|第30条)?([1-4])号?",
                value.strip(), re.IGNORECASE,
            )
            if m:
                return int(m.group(1))
        invalid("規則30条6号（受託者）では entrustor_category に1〜4の指定が必要です（DC-27）")

    def _confirm_applicability_row(db, actor, det_id, payload=None):
        values = body_of(payload or {}, ("confirmed_by_executive", "note"))
        if values.get("confirmed_by_executive") is False:
            invalid("confirmed_by_executive を false にすることはできません")
        det = get(db, "applicability_determinations", det_id, lock=True)
        now = _now_utc()
        raw_basis = det["basis"]
        parsed_basis = None
        if isinstance(raw_basis, str) and raw_basis.strip().startswith("{"):
            try:
                parsed_basis = json.loads(raw_basis)
            except ValueError:
                parsed_basis = None
        if isinstance(parsed_basis, dict):
            basis_obj = dict(parsed_basis)
        else:
            basis_obj = {"basis": raw_basis}
        basis_obj["confirmed_by_executive"] = True
        basis_obj["confirmed_by"] = actor.user_id
        basis_obj["confirmed_at"] = now.isoformat() + "Z"
        if values.get("note") is not None:
            basis_obj["confirm_note"] = values["note"]
        update(db, actor, "applicability_determinations", det, dict(
            basis=canonical_json(basis_obj),
            determined_by=actor.user_id,
            determined_at=now,
            status="ACTIVE",
        ))
        audit104(
            db, actor, "g104.applicability.confirm",
            "applicability_determinations", det_id,
            ref=(canonical_sha256(basis_obj)
                 if det["duty_kind"] == "EXPLANATION_CHANGE" and det["conclusion"] == "NONE"
                 else f"{det['duty_kind']}:{det['conclusion']}"),
        )
        return _deserialize_row(
            get(db, "applicability_determinations", det_id), ("basis",),
        )

    @router.post("/applicability/{app_id}/confirm")
    def confirm_applicability(app_id: int,
                              payload: Optional[dict] = Body(default=None),
                              actor=Depends(executive)):
        return write(lambda db: _confirm_applicability_row(db, actor, app_id, payload))

    # ------------------------------------------------------------------
    # S7: Explanations, exemptions, readiness/compliance, change & history
    # ------------------------------------------------------------------
    def _explanation_view(row):
        out = _deserialize_row(row, ("method_conditions",))
        if out is not None:
            out["understanding_confirmed"] = bool(out.get("understanding_confirmed"))
        return out

    def _exemption_view(row):
        out = dict(row)
        evidence = out["qualification_evidence"]
        if isinstance(evidence, str) and evidence.lstrip().startswith("{"):
            try:
                parsed = _parse_json(evidence)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                out["qualification_evidence"] = parsed
        return out

    def exemption_valid_at(db, party_id, when):
        # R4-01: a DATE-precision 'when' denotes the whole JST natural
        # day, so the exemption must cover [day_start, day_end) entirely
        # on the UTC axis -- a point check inside the day would credit
        # exemptions that begin or end part-way through the JST day.
        # A DATETIME 'when' keeps the original point semantics.
        if when is None:
            return False
        if type(when) is date:
            day_start = (datetime(when.year, when.month, when.day)
                         - timedelta(hours=9))
            day_end = day_start + timedelta(days=1)
            range_sql = "AND valid_from<=? AND (valid_to IS NULL OR valid_to>=?)"
            range_params = (day_start, day_end)
        else:
            when_dt = _check_datetime(when, "when")
            range_sql = "AND valid_from<=? AND (valid_to IS NULL OR valid_to>?)"
            range_params = (when_dt, when_dt)
        rows = db.execute(
            """SELECT legal_basis, entrustor_category, qualification_evidence
               FROM explanation_exemptions
               WHERE tenant_id=? AND party_id=?
                 AND status IN ('CONFIRMED', 'ENDED')
                 AND confirmed_by IS NOT NULL
                 AND confirmed_at IS NOT NULL
                 AND (end_kind IS NULL OR end_kind IN ('EXPIRY_NATURAL', 'FUTURE_REVOCATION'))
                 AND (status <> 'ENDED' OR valid_to IS NOT NULL)
                 AND valid_from IS NOT NULL
                 """ + range_sql,
            (TENANT_ID, party_id) + range_params,
        ).fetchall()
        for exemption in rows:
            try:
                item = _parse_rule30_item(exemption["legal_basis"])
            except HTTPException:
                continue
            if item != 6 or (
                exemption["entrustor_category"] in (1, 2, 3, 4)
                and (exemption["qualification_evidence"] or "").strip()
            ):
                return True
        return False

    def _missing_explanation_confirmations(method, conditions):
        keys = {
            "IT_REMOTE": IT_REMOTE_REQUIRED_CONDITIONS,
            "PHONE": REPORT_PHONE_REQUIRED_CONDITIONS,
        }.get(method, ())
        return [key for key in keys
                if not isinstance(conditions, dict) or conditions.get(key) is not True]

    def _explanation_confirmations_valid(record):
        try:
            conditions = _parse_json(record["method_conditions"], {})
        except ValueError:
            return False
        return not _missing_explanation_confirmations(record["method"], conditions)

    def _materials_file_matches(db, evidence_id, content_hash):
        row = db.execute(
            """SELECT sha256 FROM stored_files
               WHERE tenant_id=? AND id=? AND status='ACTIVE'""",
            (TENANT_ID, evidence_id),
        ).fetchone()
        return row is not None and row["sha256"] == content_hash

    def _explanation_materials_valid(db, inst, record):
        if record["party_id"] != inst["recipient_party_id"]:
            return False
        snapshot = _parse_json(inst["content_snapshot"])
        manifest = _parse_json(inst["package_manifest"])
        if (
            not isinstance(snapshot, dict) or not isinstance(manifest, dict)
            or canonical_sha256(snapshot) != inst["content_hash"]
            or manifest.get("content_hash") != inst["content_hash"]
            or canonical_sha256(manifest) != inst["package_hash"]
        ):
            return False
        if record["materials_evidence_file_id"] is not None:
            return (
                record["materials_content_hash"] == inst["content_hash"]
                and _materials_file_matches(db, record["materials_evidence_file_id"], inst["content_hash"])
            )
        began = record["started_at"] or record["ended_at"] or record["ended_on"]
        return (
            inst["issued_at"] is not None
            and _fact_before(inst["issued_at"], began, inclusive=True)
            and (
                record["materials_package_hash"] == inst["package_hash"]
                or (record["materials_package_hash"] is None and record["delivery_id"] is not None)
            )
        )

    def _bound_delivery_for_explanation(db, inst, record):
        """R3 R2-02: the ONE delivery this explanation record is bound to,
        or None. Completion qualification is a fact-chain identity, not
        coexistence on the same instance and not artifact-hash equality
        alone: the record must name its delivery (delivery_id is
        mandatory for qualification), that delivery must belong to this
        instance, carry this instance's current package, be addressed to
        the explanation's party (the instance recipient), and the
        record's stamped materials package (when present) must be the
        very package that delivery carried. A later delivery the record
        never named can never retroactively qualify it."""
        if record["delivery_id"] is None:
            return None
        delivery = db.execute(
            """SELECT * FROM document_deliveries
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, int(record["delivery_id"])),
        ).fetchone()
        if delivery is None:
            return None
        if int(delivery["instance_id"]) != int(inst["id"]):
            return None
        if not inst["package_hash"] or delivery["package_hash"] != inst["package_hash"]:
            return None
        if (record["materials_package_hash"] is not None
                and record["materials_package_hash"] != delivery["package_hash"]):
            return None
        dest = _parse_json(delivery["destination_snapshot"], {})
        if not isinstance(dest, dict):
            return None
        dest_party = dest.get("party_id")
        if dest_party is None:
            dest_party = dest.get("recipient_party_id")
        if not _is_int(dest_party) or int(dest_party) != int(record["party_id"]):
            return None
        return delivery

    @router.post("/explanations", status_code=201)
    def create_explanation(payload: dict, actor=Depends(explainer_or_manager)):
        values = body_of(
            payload,
            (
                "instance_id", "delivery_id", "party_id", "explainer_user_id",
                "method", "method_conditions", "started_at", "ended_at",
                "outcome", "understanding_confirmed", "incomplete_reason",
                "continuation_of", "materials_content_hash", "materials_evidence_file_id",
            ),
            required=("instance_id", "party_id", "method", "outcome",
                      "understanding_confirmed"),
        )
        if not _is_int(values["instance_id"]):
            invalid("instance_id は整数で指定してください")
        if values.get("delivery_id") is not None and not _is_int(values["delivery_id"]):
            invalid("delivery_id は整数で指定してください")
        if not _is_int(values["party_id"]):
            invalid("party_id は整数で指定してください")
        if values.get("explainer_user_id") is not None and not _is_int(
            values["explainer_user_id"]
        ):
            invalid("explainer_user_id は整数で指定してください")
        caller_role = role_of(actor)
        if caller_role in ("manager", "executive"):
            explainer_user_id = (
                values.get("explainer_user_id")
                if values.get("explainer_user_id") is not None
                else actor.user_id
            )
        else:
            if (
                values.get("explainer_user_id") is not None
                and int(values["explainer_user_id"]) != int(actor.user_id)
            ):
                raise HTTPException(
                    403, "説明者本人以外は他者の explainer_user_id を指定できません",
                )
            explainer_user_id = actor.user_id
        if values["method"] not in EXPLANATION_METHODS:
            invalid("method が正しくありません")
        if values["outcome"] not in EXPLANATION_OUTCOMES:
            invalid("outcome が正しくありません")
        if not isinstance(values["understanding_confirmed"], bool):
            invalid("understanding_confirmed は真偽値で指定してください")
        conds = values.get("method_conditions")
        if conds is None:
            conds = {}
        elif not isinstance(conds, dict):
            invalid("method_conditions は JSON オブジェクトで指定してください")
        started_at = (
            _check_datetime(values["started_at"], "started_at")
            if values.get("started_at") is not None else None
        )
        ended = (
            _check_fact_time(values["ended_at"], "ended_at")
            if values.get("ended_at") is not None else None
        )
        if ended is not None and started_at is not None and _fact_before(ended, started_at):
            invalid("ended_at は started_at 以降である必要があります")
        materials_hash = values.get("materials_content_hash")
        evidence_id = values.get("materials_evidence_file_id")
        if materials_hash is not None or evidence_id is not None:
            if not isinstance(materials_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", materials_hash):
                invalid("materials_content_hash が正しくありません")
            if not _is_int(evidence_id):
                invalid("materials_evidence_file_id は整数で指定してください")
        if values["outcome"] == "COMPLETED" and not values["understanding_confirmed"]:
            invalid("理解確認（understanding_confirmed=true）なしで COMPLETED は登録できません")
        if values["outcome"] != "COMPLETED":
            _check_str(values.get("incomplete_reason"), "incomplete_reason", 10000)
        if values.get("continuation_of") is not None and not _is_int(
            values["continuation_of"]
        ):
            invalid("continuation_of は整数で指定してください")

        def operation(db):
            inst = get(db, "document_instances", values["instance_id"], lock=True)
            if materials_hash is not None:
                if (materials_hash != inst["content_hash"]
                        or materials_hash != canonical_sha256(_parse_json(inst["content_snapshot"]))):
                    invalid("materials_content_hash が説明書面の内容と一致しません")
                if not _materials_file_matches(db, evidence_id, materials_hash):
                    invalid("materials_evidence_file_id の資料内容が一致しません")
            if int(inst["recipient_party_id"]) != int(values["party_id"]):
                invalid("party_id が文書インスタンスの宛先当事者（recipient_party_id）と一致しません")
            u_row = db.execute(
                "SELECT id FROM users WHERE id=?", (explainer_user_id,),
            ).fetchone()
            if u_row is None:
                invalid("explainer_user_id に指定されたユーザーが存在しません")
            if values.get("delivery_id") is not None:
                deliv = get(db, "document_deliveries", values["delivery_id"])
                if int(deliv["instance_id"]) != int(inst["id"]):
                    invalid("delivery_id が指定された文書インスタンスに属していません")
                if not inst["package_hash"] or deliv["package_hash"] != inst["package_hash"]:
                    invalid("delivery_id が現在の文書インスタンス版（package_hash）と一致しません")
            if values.get("continuation_of") is not None:
                cont = get(db, "explanation_records", values["continuation_of"])
                if int(cont["instance_id"]) != int(inst["id"]):
                    invalid("continuation_of が同一文書インスタンスの説明記録ではありません")

            if values["outcome"] == "COMPLETED":
                if values["method"] == "PHONE":
                    if inst["document_type"] == "EXPLANATION_CHANGE":
                        if type(ended) is date:
                            # R4-01: a DATE-precision completion denotes
                            # the whole JST natural day; LQ-02 must be
                            # CONFIRMED for that entire day, not merely
                            # at its UTC-midnight point.
                            day_start = (datetime(ended.year, ended.month,
                                                  ended.day)
                                         - timedelta(hours=9))
                            day_end = day_start + timedelta(days=1)
                            version = lq_version_at(db, "LQ-02", day_start)
                            eff_to = (version["effective_to"]
                                      if version is not None else None)
                            if isinstance(eff_to, str):
                                eff_to = _check_datetime(eff_to, "effective_to")
                            # R4-03 (R3-M20-02): a correction whose
                            # interval overlaps this JST day withdraws
                            # the CONFIRMED effect for that day.
                            day_corr = db.execute(
                                """SELECT id FROM legal_confirmation_corrections
                                   WHERE tenant_id=? AND lq_id='LQ-02'
                                     AND (affected_from IS NULL
                                          OR affected_from < ?)
                                     AND (affected_to IS NULL
                                          OR affected_to > ?)
                                   LIMIT 1""",
                                (TENANT_ID, day_end, day_start),
                            ).fetchone()
                            lq_ok = (
                                version is not None
                                and version["status"] == "CONFIRMED"
                                and (eff_to is None or eff_to >= day_end)
                                and day_corr is None
                            )
                        else:
                            if isinstance(ended, datetime):
                                fact_dt = ended
                            elif ended is not None:
                                fact_dt = datetime(ended.year, ended.month, ended.day)
                            else:
                                fact_dt = started_at if started_at is not None else _now_utc()
                            lq_ok = lq_status_at(db, "LQ-02", fact_dt)[0] == "CONFIRMED"
                        if not lq_ok:
                            reject_audit(
                                actor, "g104.explanation.rejected",
                                "document_instances", inst["id"],
                                "変更説明の電話完了には LQ-02=CONFIRMED が必要です",
                            )
                            invalid("変更説明の電話による COMPLETED には LQ-02=CONFIRMED が必要です")
                    elif inst["document_type"] not in ("PERIODIC_REPORT", "FINAL_REPORT"):
                        reject_audit(
                            actor, "g104.explanation.rejected",
                            "document_instances", inst["id"],
                            f"{inst['document_type']} の電話説明は COMPLETED できません",
                        )
                        invalid(
                            f"{inst['document_type']} では電話による COMPLETED は許可されていません"
                            "（INCOMPLETE として記録してください）"
                        )
                missing_conds = _missing_explanation_confirmations(values["method"], conds)
                if missing_conds:
                    invalid(
                        "説明の COMPLETED には必須条件"
                        f"（{', '.join(missing_conds)}）の確認（true）が必要です"
                    )

            row_id = insert(db, actor, "explanation_records", dict(
                instance_id=inst["id"],
                delivery_id=values.get("delivery_id"),
                party_id=values["party_id"],
                explainer_user_id=explainer_user_id,
                method=values["method"],
                method_conditions=canonical_json(conds),
                started_at=started_at,
                ended_at=ended if isinstance(ended, datetime) else None,
                ended_on=ended if type(ended) is date else None,
                materials_content_hash=materials_hash,
                materials_evidence_file_id=evidence_id,
                materials_package_hash=inst["package_hash"] if inst["status"] == "ISSUED" else None,
                outcome=values["outcome"],
                understanding_confirmed=1 if values["understanding_confirmed"] else 0,
                incomplete_reason=values.get("incomplete_reason"),
                continuation_of=values.get("continuation_of"),
                recorded_by=actor.user_id,
            ))
            audit104(
                db, actor, "g104.explanations.create",
                "explanation_records", row_id,
                ref=f"instance:{inst['id']}:{values['method']}:{values['outcome']}",
            )
            return _explanation_view(get(db, "explanation_records", row_id))

        return write(operation)

    @router.get("/explanations", dependencies=[Depends(g104_read)])
    def list_explanations(instance_id: Optional[int] = None,
                          party_id: Optional[int] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if instance_id is not None:
            clauses.append("instance_id=?")
            args.append(instance_id)
        if party_id is not None:
            clauses.append("party_id=?")
            args.append(party_id)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM explanation_records
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_explanation_view(r) for r in rows]

    @router.post("/exemptions", status_code=201)
    def create_exemption(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("party_id", "legal_basis", "qualification_evidence",
             "entrustor_category"),
            required=("party_id", "legal_basis", "qualification_evidence"),
        )
        if not _is_int(values["party_id"]):
            invalid("party_id は整数で指定してください")
        item_no = _parse_rule30_item(values["legal_basis"])
        qual_ev = values["qualification_evidence"]
        if isinstance(qual_ev, dict):
            if not qual_ev:
                invalid("qualification_evidence が正しくありません")
            qual_ev_str = _check_str(canonical_json(qual_ev), "qualification_evidence", 10000)
        else:
            qual_ev_str = _check_str(qual_ev, "qualification_evidence", 10000)
        category = None
        if item_no == 6:
            if "entrustor_category" not in values or values["entrustor_category"] is None:
                invalid("規則30条6号（受託者）では entrustor_category（1〜4）が必要です（DC-27）")
            category = _parse_entrustor_cat(values["entrustor_category"])
        elif values.get("entrustor_category") is not None:
            invalid("entrustor_category は規則30条6号の資格にのみ指定できます")

        def operation(db):
            get(db, "parties", values["party_id"])
            row_id = insert(db, actor, "explanation_exemptions", dict(
                party_id=values["party_id"],
                legal_basis=values["legal_basis"].strip(),
                qualification_evidence=qual_ev_str,
                entrustor_category=category,
                status="PENDING_CONFIRMATION",
                registered_by=actor.user_id,
            ))
            audit104(
                db, actor, "g104.exemptions.create",
                "explanation_exemptions", row_id,
                ref=f"party:{values['party_id']}:{values['legal_basis']}",
            )
            return _exemption_view(get(db, "explanation_exemptions", row_id))

        return write(operation)

    @router.post("/exemptions/{exemption_id}/confirm")
    def confirm_exemption(exemption_id: int,
                          payload: Optional[dict] = Body(default=None),
                          actor=Depends(executive)):
        values = body_of(payload or {}, ("valid_from", "valid_to"))
        valid_from = (
            _check_datetime(values["valid_from"], "valid_from")
            if values.get("valid_from") is not None else _now_utc()
        )
        valid_to = (
            _check_datetime(values["valid_to"], "valid_to")
            if values.get("valid_to") is not None else None
        )
        if valid_to is not None and valid_to <= valid_from:
            invalid("valid_to は valid_from より後である必要があります")

        def operation(db):
            ex = get(db, "explanation_exemptions", exemption_id, lock=True)
            if ex["registered_by"] == actor.user_id:
                invalid("免除要件の登録者と確認者は同一人物ではいけません")
            if ex["status"] != "PENDING_CONFIRMATION":
                conflict(f"状態 {ex['status']} の免除記録は確認できません")
            if _parse_rule30_item(ex["legal_basis"]) == 6 and ex["entrustor_category"] is None:
                invalid("規則30条6号の確認には entrustor_category の登録が必要です")
            update(db, actor, "explanation_exemptions", ex, dict(
                status="CONFIRMED",
                confirmed_by=actor.user_id,
                confirmed_at=_now_utc(),
                valid_from=valid_from,
                valid_to=valid_to,
            ))
            audit104(
                db, actor, "g104.exemptions.confirm",
                "explanation_exemptions", exemption_id,
            )
            return _exemption_view(get(db, "explanation_exemptions", exemption_id))

        return write(operation)

    @router.post("/exemptions/{exemption_id}/end")
    def end_exemption(exemption_id: int, payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("end_kind", "end_reason", "valid_to"),
            required=("end_kind", "end_reason"),
        )
        if values["end_kind"] not in EXEMPTION_END_KINDS:
            invalid("end_kind が正しくありません")
        _check_str(values["end_reason"], "end_reason", 10000)
        new_valid_to = (
            _check_datetime(values["valid_to"], "valid_to")
            if values.get("valid_to") is not None else None
        )

        def operation(db):
            ex = get(db, "explanation_exemptions", exemption_id, lock=True)
            if ex["status"] != "CONFIRMED":
                conflict(f"状態 {ex['status']} の免除記録は終了できません")
            kind = values["end_kind"]
            now = _now_utc()
            existing_end = ex["valid_to"]
            patch = dict(status="ENDED", end_kind=kind, end_reason=values["end_reason"])
            if kind == "ORIGINAL_ERROR":
                if new_valid_to is not None:
                    invalid("ORIGINAL_ERROR に valid_to は指定できません")
            elif kind == "EXPIRY_NATURAL":
                # R4-09 (R3-COV02-M06-01): natural expiry must rest on
                # the valid_to predetermined at confirmation time. A
                # record confirmed with valid_to=None has no established
                # end fact, so the caller may not back-fill a past
                # valid_to in this call and present it as a natural
                # expiry; this route carries no formal verification /
                # evidence binding for an independently verified expiry
                # fact either. Predetermine valid_to at confirmation,
                # or use FUTURE_REVOCATION / ORIGINAL_ERROR instead.
                if existing_end is None:
                    invalid("自然満了は確認時に既定された valid_to に基づく必要があります"
                            "（valid_to 未設定の免除は自然満了できません）")
                cutoff = existing_end if new_valid_to is None else new_valid_to
                if (cutoff > now or cutoff <= ex["valid_from"]
                        or cutoff != existing_end):
                    invalid("自然満了の valid_to は既定の満了時点である必要があります")
                patch["valid_to"] = cutoff
            else:
                cutoff = new_valid_to if new_valid_to is not None else now
                if (cutoff < now or cutoff <= ex["valid_from"]
                        or (existing_end is not None and cutoff >= existing_end)):
                    invalid("取消の valid_to は現在以降かつ自然満了より前である必要があります")
                patch["valid_to"] = cutoff
            update(db, actor, "explanation_exemptions", ex, patch)
            audit104(
                db, actor, "g104.exemptions.end",
                "explanation_exemptions", exemption_id,
                ref=values["end_kind"], note=values["end_reason"],
            )
            return _exemption_view(get(db, "explanation_exemptions", exemption_id))

        return write(operation)

    @router.get("/exemptions", dependencies=[Depends(g104_read)])
    def list_exemptions(party_id: Optional[int] = None,
                        status: Optional[str] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if party_id is not None:
            clauses.append("party_id=?")
            args.append(party_id)
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM explanation_exemptions
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_exemption_view(r) for r in rows]

    @router.post("/change-determinations", status_code=201)
    def create_change_determination(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("amendment_ref", "contract_id", "mode", "changed_items", "basis"),
            required=("amendment_ref", "contract_id", "mode", "changed_items", "basis"),
        )
        _check_str(values["amendment_ref"], "amendment_ref", 120)
        if not _is_int(values["contract_id"]):
            invalid("contract_id は整数で指定してください")
        if values["mode"] not in CHANGE_MODES:
            invalid("mode は FULL / DELTA / NONE のいずれかで指定してください")
        if not isinstance(values["changed_items"], (list, dict)):
            invalid("changed_items は JSON 配列またはオブジェクトで指定してください")
        _check_str(values["basis"], "basis", 10000)

        def operation(db):
            get(db, "management_contracts", values["contract_id"])
            basis_payload = {
                "amendment_ref": values["amendment_ref"],
                "changed_items": values["changed_items"],
                "basis": values["basis"],
                "confirmed_by_executive": False,
            }
            row_id = insert(db, actor, "applicability_determinations", dict(
                contract_id=values["contract_id"],
                duty_kind="EXPLANATION_CHANGE",
                conclusion=values["mode"],
                basis=canonical_json(basis_payload),
                determined_by=actor.user_id,
                determined_at=_now_utc(),
                status="ACTIVE",
            ))
            audit104(
                db, actor, "g104.change_determinations.create",
                "applicability_determinations", row_id,
                ref=f"contract:{values['contract_id']}:{values['mode']}",
            )
            return _deserialize_row(
                get(db, "applicability_determinations", row_id), ("basis",),
            )

        return write(operation)

    @router.post("/change-determinations/{det_id}/confirm")
    def confirm_change_determination(det_id: int,
                                     payload: Optional[dict] = Body(default=None),
                                     actor=Depends(executive)):
        def operation(db):
            det = get(db, "applicability_determinations", det_id)
            if det["duty_kind"] != "EXPLANATION_CHANGE":
                invalid("対象レコードは EXPLANATION_CHANGE 判定ではありません")
            return _confirm_applicability_row(db, actor, det_id, payload)

        return write(operation)

    @router.get("/change-determinations", dependencies=[Depends(g104_read)])
    def list_change_determinations(contract_id: Optional[int] = None):
        clauses = ["tenant_id=?", "duty_kind='EXPLANATION_CHANGE'"]
        args = [TENANT_ID]
        if contract_id is not None:
            clauses.append("contract_id=?")
            args.append(contract_id)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM applicability_determinations
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_deserialize_row(r, ("basis",)) for r in rows]

    def _historical_evidence_file(db, ref):
        match = re.fullmatch(r"stored_file:([1-9][0-9]{0,18})", ref) if isinstance(ref, str) else None
        if match is None:
            return False
        row = db.execute(
            "SELECT status FROM stored_files WHERE tenant_id=? AND id=?",
            (TENANT_ID, int(match[1])),
        ).fetchone()
        return row is not None and row["status"] == "ACTIVE"

    def _historical_applicability_view(db, row):
        out = dict(row)
        fallback = {
            "HIST_WITH_EVIDENCE": "HISTORY_COMPLETED_UNVERIFIED",
            "NOT_APPLICABLE_CONFIRMED": "HISTORY_UNKNOWN",
        }.get(row["conclusion"])
        if row["duty_kind"] == "EXPLANATION" and fallback is not None:
            try:
                basis = _parse_json(row["basis"], {})
            except ValueError:
                basis = {}
            if not isinstance(basis, dict):
                basis = {}
            if not _historical_evidence_file(db, basis.get("evidence_ref")):
                out["conclusion"] = HISTORICAL_STATUS_TO_DB[fallback]
                out["basis"] = canonical_json(dict(basis, history_status=fallback))
        return out

    @router.post("/historical-explanations", status_code=201)
    def create_historical_explanation(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("contract_id", "history_status", "evidence_ref"),
            required=("contract_id", "history_status"),
        )
        if not _is_int(values["contract_id"]):
            invalid("contract_id は整数で指定してください")
        hist_status = values["history_status"]
        if hist_status not in HISTORICAL_EXPLANATION_STATUSES:
            invalid("history_status が正しくありません")
        evidence_ref = values.get("evidence_ref")
        evidenced = hist_status in ("HISTORY_COMPLETED_WITH_EVIDENCE", "NOT_APPLICABLE_CONFIRMED")
        if evidence_ref is None and evidenced:
            invalid("この履歴状態には evidence_ref が必要です")
        if evidence_ref is not None:
            _check_str(evidence_ref, "evidence_ref", 10000)
            if not re.fullmatch(r"stored_file:[1-9][0-9]{0,18}", evidence_ref):
                invalid("evidence_ref は stored_file:<id> で指定してください")

        def operation(db):
            get(db, "management_contracts", values["contract_id"])
            if evidence_ref is not None and not _historical_evidence_file(db, evidence_ref):
                invalid("evidence_ref の証拠ファイルが見つかりません")
            basis_payload = {
                "history_status": hist_status,
                "evidence_ref": values.get("evidence_ref"),
            }
            row_id = insert(db, actor, "applicability_determinations", dict(
                contract_id=values["contract_id"],
                duty_kind="EXPLANATION",
                conclusion=HISTORICAL_STATUS_TO_DB[hist_status],
                basis=canonical_json(basis_payload),
                determined_by=actor.user_id,
                determined_at=_now_utc(),
                status="ACTIVE",
            ))
            audit104(
                db, actor, "g104.historical_explanations.create",
                "applicability_determinations", row_id,
                ref=f"contract:{values['contract_id']}:{hist_status}",
            )
            out = _deserialize_row(
                get(db, "applicability_determinations", row_id), ("basis",),
            )
            out["history_status"] = hist_status
            out["conclusion"] = hist_status
            return out

        return write(operation)

    def statutory_recipients_exempt(db, contract, when):
        parties = {contract[column] for column in RECIPIENT_ROLE_MAP["STATUTORY_EXPLANATION"]}
        return None not in parties and all(exemption_valid_at(db, party_id, when) for party_id in parties)

    def _lq_correction_covers_fact(db, lq_id, record):
        # R5-04-A: does an original-determination-error correction
        # interval cover this record's fact? A DATE fact denotes the
        # whole JST natural day, so any overlap with the day voids it;
        # a DATETIME fact is voided when the correction covers its
        # instant.
        fact_dt = _expl_fact_dt(record)
        if fact_dt is None:
            return False
        if record["ended_on"] is not None:
            day_start = fact_dt
            day_end = day_start + timedelta(days=1)
            row = db.execute(
                """SELECT id FROM legal_confirmation_corrections
                   WHERE tenant_id=? AND lq_id=?
                     AND (affected_from IS NULL OR affected_from < ?)
                     AND (affected_to IS NULL OR affected_to > ?)
                   LIMIT 1""",
                (TENANT_ID, lq_id, day_end, day_start),
            ).fetchone()
            return row is not None
        return _lq_correction_covering(db, lq_id, fact_dt) is not None

    def _lq_confirmed_for_fact(db, lq_id, record):
        # R5-04-A (STAGE0-M20, GPT ruling
        # SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208): direct
        # fact-time qualification -- the version effective at the
        # fact's own time must be CONFIRMED and cover the fact (for a
        # DATE fact, the whole JST natural day, mirroring the
        # completion gate in create_explanation). lq_status_at is
        # already correction-aware for instant facts.
        fact_dt = _expl_fact_dt(record)
        if fact_dt is None:
            return False
        if record["ended_on"] is not None:
            day_start = fact_dt
            day_end = day_start + timedelta(days=1)
            version = lq_version_at(db, lq_id, day_start)
            if version is None or version["status"] != "CONFIRMED":
                return False
            eff_to = version["effective_to"]
            if isinstance(eff_to, str):
                eff_to = _check_datetime(eff_to, "effective_to")
            if eff_to is not None and eff_to < day_end:
                return False
            return not _lq_correction_covers_fact(db, lq_id, record)
        return lq_status_at(db, lq_id, fact_dt)[0] == "CONFIRMED"

    def _explanation_and_delivery_at(db, inst, fact_filter):
        records = db.execute(
            """SELECT * FROM explanation_records
               WHERE tenant_id=? AND instance_id=?""",
            (TENANT_ID, inst["id"]),
        ).fetchall()
        # R3 R2-02: only the delivery each record is explicitly bound
        # to may qualify it (see _bound_delivery_for_explanation); an
        # unbound record (delivery_id NULL) never qualifies, and no
        # other delivery on the instance -- earlier or later, related
        # or not -- may substitute for the bound one.
        # R4-03 (R3-M20-02): the predicate also consumes LQ correction
        # and historical-review facts. A record under an OPEN LQ
        # correction task, or reviewed NOT_LEGITIMATE, keeps its
        # historical row but loses its compliance effect.
        # R5-03-B (STAGE0-M20, GPT ruling
        # SUMAIBOARD-G1-04-RW6-STAGE2-FIXAB-R4-20261208): a LEGITIMATE
        # historical review resolves ONLY the historical
        # legal-qualification dimension. It never substitutes for the
        # record's own completion facts: qualification always requires
        # outcome == COMPLETED and understanding_confirmed == True on
        # the record itself (re-legitimisation never rewrites the row,
        # and the review does not compensate for missing facts).
        for record in records:
            review = db.execute(
                """SELECT decision FROM legal_confirmation_historical_reviews
                   WHERE tenant_id=? AND explanation_record_id=?""",
                (TENANT_ID, record["id"]),
            ).fetchone()
            if review is not None and review["decision"] == "NOT_LEGITIMATE":
                continue
            open_task = db.execute(
                """SELECT id FROM legal_confirmation_correction_tasks
                   WHERE tenant_id=? AND explanation_record_id=?
                     AND status='OPEN' LIMIT 1""",
                (TENANT_ID, record["id"]),
            ).fetchone()
            if open_task is not None:
                continue
            legitimised = (
                review is not None and review["decision"] == "LEGITIMATE"
            )
            # R5-03-B: outcome / understanding are the record's own
            # mandatory facts in EVERY case; a LEGITIMATE review does
            # not compensate for either (it is consumed below, for the
            # qualification dimension only).
            if not (
                record["outcome"] == "COMPLETED"
                and record["understanding_confirmed"]
            ):
                continue
            # R5-04-A: governed explanations must ALSO pass the direct
            # fact-time qualification check (lq_status_at semantics).
            # Neither a missing correction task (the correction scan
            # never generated one) nor the absence of a historical
            # version covering the fact may bypass it. A LEGITIMATE
            # historical review cures ONLY this qualification
            # dimension -- and only when the fact does not fall inside
            # a correction interval (a corrected interval stays void
            # even with a review). This is the single consumption
            # point: expl-ready, expl-compliant and report-valid all
            # reach qualification through this predicate.
            governed_lq = None
            for cand_lq, cand_gov in LQ_GOVERNED.items():
                if (record["method"] == cand_gov[0]
                        and inst["document_type"] == cand_gov[1]):
                    governed_lq = cand_lq
                    break
            if governed_lq is not None and not _lq_confirmed_for_fact(
                    db, governed_lq, record):
                if not (legitimised and not _lq_correction_covers_fact(
                        db, governed_lq, record)):
                    continue
            if not fact_filter(record["ended_at"] or record["ended_on"]):
                continue
            if not _explanation_confirmations_valid(record):
                continue
            if not _explanation_materials_valid(db, inst, record):
                continue
            delivery = _bound_delivery_for_explanation(db, inst, record)
            if delivery is None:
                continue
            if not delivery_completed(db, delivery, fact_filter=fact_filter):
                continue
            # R4-05 (R3-R2-02-01): the bound delivery and the
            # explanation must ALSO satisfy the real temporal relation
            # the explanation method requires; each fact merely
            # preceding the evaluation instant is not a fact chain.
            #   IT_REMOTE: materials_sent_beforehand -- the delivery
            #     must complete strictly before the explanation begins
            #     (started_at when recorded, otherwise its end); a
            #     delivery during or after the explanation never
            #     cures the beforehand condition.
            #   IN_PERSON / PHONE: the delivery must complete no later
            #     than the explanation end; a delivery completed after
            #     the explanation ended cannot be spliced into the
            #     earlier explanation fact.
            # Registration time is not a fact time: an honestly
            # back-registered explanation whose truthful fact times
            # satisfy the relation above keeps its qualification.
            completion_fact = _delivery_completion_fact(
                db, delivery, fact_filter=fact_filter)
            if completion_fact is None:
                continue
            ended_fact = record["ended_at"] or record["ended_on"]
            if ended_fact is not None and not isinstance(
                ended_fact, (datetime, date)
            ):
                ended_fact = _check_fact_time(ended_fact, "ended_at")
            if record["method"] == "IT_REMOTE":
                # R5-05-C: materials_sent_beforehand is a relation to
                # the explanation START. A missing started_at leaves
                # that relation UNVERIFIED; the end fact must not
                # stand in for the start.
                begin_fact = record["started_at"]
                if begin_fact is None:
                    continue
                if not isinstance(begin_fact, (datetime, date)):
                    begin_fact = _check_fact_time(begin_fact, "started_at")
                if not _fact_before(completion_fact, begin_fact):
                    continue
            elif not _fact_not_after(completion_fact, ended_fact):
                continue
            return True
        return False

    def _check_expl_ready(db, contract_id, at_dt, proposed_hash=None):
        contract = get(db, "management_contracts", contract_id)
        instances = db.execute(
            """SELECT * FROM document_instances
               WHERE tenant_id=? AND management_contract_id=?
                 AND document_type IN ('EXPLANATION_INITIAL', 'EXPLANATION_CHANGE')
                 AND status='ISSUED'
               ORDER BY id DESC""",
            (TENANT_ID, contract_id),
        ).fetchall()
        for inst in instances:
            if inst["issued_at"] is None or inst["issued_at"] > at_dt:
                continue
            snap = _parse_json(inst["content_snapshot"], {})
            if proposed_hash is not None:
                snap_hash = (
                    snap.get("proposed_terms_hash")
                    if isinstance(snap, dict) else None
                )
                if snap_hash != proposed_hash:
                    continue
            if _explanation_and_delivery_at(
                db, inst, lambda fact: _fact_before(fact, at_dt, inclusive=True),
            ):
                return {"ready": True, "branch": "A", "instance_id": inst["id"]}

        if statutory_recipients_exempt(db, contract, at_dt):
            return {"ready": True, "branch": "B"}
        return {
            "ready": False,
            "branch": None,
            "reasons": ["指定時点までに対象書面の説明・交付、または確認済みの免除を確認できません"],
        }

    def _unique_conclusion_source(db, event):
        if not event["source_ref"]:
            return False
        matches = db.execute(
            """SELECT id, source_ref FROM conclusion_events
               WHERE tenant_id=? AND contract_id=? AND event_kind=? AND source_ref=?
               LIMIT 2""",
            (TENANT_ID, event["contract_id"], event["event_kind"], event["source_ref"]),
        ).fetchall()
        return len(matches) == 1 and matches[0]["id"] == event["id"]

    def _check_expl_compliant(db, contract_id, conclusion_event_id):
        contract = get(db, "management_contracts", contract_id)
        ce = get(db, "conclusion_events", conclusion_event_id)
        if int(ce["contract_id"]) != int(contract_id):
            invalid("conclusion_event_id が contract_id と一致しません")
        if ce["event_kind"] in CONCLUSION_END_EVENT_KINDS:
            # D7-08 (B): EXPIRY / TERMINATION carry no explanation
            # compliance branch; out of scope for this check on every
            # reach path (never fall into EXPLANATION_INITIAL).
            return {"compliant": True, "branch": None, "applicable": False}
        # PATCH-04-09: DATE facts live in fact_date; UNKNOWN facts
        # carry no credible value (conclusion_time stays None).
        if ce["fact_precision"] == "DATE":
            fact_at = _as_date(ce["fact_date"])
            conclusion_time = fact_at
        elif ce["fact_precision"] == "DATETIME":
            fact_at = _check_datetime(ce["fact_at"], "fact_at")
            conclusion_time = fact_at
        else:
            fact_at = None
            conclusion_time = None
        explanation_type = ("EXPLANATION_CHANGE" if ce["event_kind"] == "CHANGE"
                            else "EXPLANATION_INITIAL")
        unique_source = _unique_conclusion_source(db, ce)
        terms_hash = None
        if ce["terms_version_id"] is not None:
            version = db.execute(
                "SELECT * FROM contract_terms_versions WHERE tenant_id=? AND id=? AND contract_id=?",
                (TENANT_ID, ce["terms_version_id"], contract_id),
            ).fetchone()
            fact_date = _event_fact_date(fact_at, ce["fact_precision"])
            if version is not None and fact_date is not None and \
                    _terms_cover_date(version, fact_date):
                terms = _parse_json(version["terms_snapshot"], {})
                if isinstance(terms, dict) and terms:
                    terms_hash = canonical_sha256(terms)
        instances = db.execute(
            """SELECT * FROM document_instances
                WHERE tenant_id=? AND management_contract_id=?
                  AND document_type=? AND legal_class='STATUTORY_EXPLANATION'
                  AND legal_applicability='STATUTORY'
                  AND status='ISSUED'
                ORDER BY id DESC""",
            (TENANT_ID, contract_id, explanation_type),
        ).fetchall()
        for inst in instances:
            refs = _parse_json(inst["subject_refs"], {})
            if not isinstance(refs, dict):
                continue
            if "conclusion_event_id" in refs:
                target = refs["conclusion_event_id"]
                matches_event = _is_int(target) and target == ce["id"]
            else:
                matches_event = unique_source and refs.get("amendment_ref") == ce["source_ref"]
            snapshot = _parse_json(inst["content_snapshot"], {})
            if (
                not matches_event
                or terms_hash is None
                or not isinstance(snapshot, dict)
                or canonical_sha256(snapshot) != inst["content_hash"]
                or canonical_sha256(snapshot.get("explained_terms")) != terms_hash
                or ("proposed_terms_hash" in snapshot and snapshot["proposed_terms_hash"] != terms_hash)
            ):
                continue
            if _explanation_and_delivery_at(
                db, inst, lambda fact: _fact_before(fact, conclusion_time),
            ):
                return {"compliant": True, "branch": "A", "instance_id": inst["id"]}

        # R5-01-A: when the conclusion fact's precision is UNKNOWN
        # (conclusion_time is None) there is no determinate time at
        # which the exemption could be proven; the stored fact_at
        # instant must NOT be substituted. exemption_valid_at(None)
        # is False, so branch B fails closed for UNKNOWN precision.
        if statutory_recipients_exempt(db, contract, conclusion_time):
            return {"compliant": True, "branch": "B"}

        if ce["event_kind"] == "CHANGE" and unique_source:
            none_rows = db.execute(
                """SELECT * FROM applicability_determinations
                   WHERE tenant_id=? AND contract_id=?
                     AND duty_kind='EXPLANATION_CHANGE'
                     AND conclusion='NONE' AND status='ACTIVE'
                   ORDER BY id DESC""",
                (TENANT_ID, contract_id),
            ).fetchall()
            for row in none_rows:
                try:
                    basis_obj = _parse_json(row["basis"], {})
                except ValueError:
                    continue
                if not isinstance(basis_obj, dict):
                    continue
                if (
                    basis_obj.get("confirmed_by_executive") is not True
                    or basis_obj.get("confirmed_by") != row["determined_by"]
                    or not ce["source_ref"]
                    or basis_obj.get("amendment_ref") != ce["source_ref"]
                ):
                    continue
                if not _executive_fact(db, "g104.applicability.confirm",
                                       "applicability_determinations", row["id"],
                                       canonical_sha256(basis_obj), actor_id=row["determined_by"]):
                    continue
                return {
                    "compliant": True,
                    "branch": "C",
                    "determination_id": row["id"],
                }

        return {
            "compliant": False,
            "branch": None,
            "reasons": ["対象の締結事実と条件に対応する事前の説明・交付、または確認済みの免除がありません"]
                       + (["変更参照が未指定または一意ではありません"]
                          if ce["event_kind"] == "CHANGE" and not unique_source else []),
        }

    @router.get("/criteria/expl-ready", dependencies=[Depends(g104_read)])
    def get_expl_ready(contract_id: int,
                       at: Optional[str] = None,
                       proposed_hash: Optional[str] = None,
                       agreed_hash: Optional[str] = None):
        at_dt = _check_datetime(at, "at") if at is not None else _now_utc()
        target_hash = proposed_hash if proposed_hash is not None else agreed_hash
        with connect() as db:
            return _check_expl_ready(db, contract_id, at_dt, target_hash)

    @router.get("/criteria/expl-compliant", dependencies=[Depends(g104_read)])
    def get_expl_compliant(contract_id: int, conclusion_event_id: int):
        with connect() as db:
            return _check_expl_compliant(db, contract_id, conclusion_event_id)

    # ------------------------------------------------------------------
    # S8: Conclusion events, conclusion duty criteria, historical accept
    # ------------------------------------------------------------------
    def _conclusion_event_view(row):
        return {key: value for key, value in row.items() if key != "terms_version_key"}

    @router.post("/conclusion-events", status_code=201)
    def create_conclusion_event(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            (
                "contract_id", "event_kind", "fact_at", "fact_date",
                "fact_precision",
                "terms_version_id", "source", "source_ref",
                "equivalence_evidence",
            ),
            required=("contract_id", "event_kind", "source"),
        )
        if not _is_int(values["contract_id"]):
            invalid("contract_id は整数で指定してください")
        if values["event_kind"] not in CONCLUSION_EVENT_KINDS:
            invalid("event_kind が正しくありません")
        fact_precision = values.get("fact_precision")
        if fact_precision is None:
            fact_precision = "DATETIME"
        if fact_precision not in CONCLUSION_FACT_PRECISIONS:
            invalid("fact_precision が正しくありません")
        # PATCH-04-09 three-value ingestion: DATETIME keeps fact_at
        # only, DATE keeps fact_date only (a legacy date-only fact_at
        # is accepted as the same literal date), every other
        # combination is refused; UNKNOWN is never materialised.
        raw_at = values.get("fact_at")
        raw_date = values.get("fact_date")
        if fact_precision == "DATETIME":
            if raw_date is not None:
                invalid("DATETIME 精度では fact_date を指定できません")
            if raw_at is None:
                invalid("fact_at は必須です")
            fact_at = _check_fact_time(raw_at, "fact_at")
            if type(fact_at) is date:
                invalid("日付のみの fact_at には fact_precision=DATE が必要です")
            fact_date = None
        else:
            fact_at = None
            fact_date = None
            if raw_date is not None:
                parsed_date = _check_fact_time(raw_date, "fact_date")
                if type(parsed_date) is not date:
                    invalid("fact_date は日付で指定してください")
                fact_date = parsed_date
            if raw_at is not None:
                parsed_at = _check_fact_time(raw_at, "fact_at")
                if type(parsed_at) is not date:
                    parsed_at = _as_date(parsed_at)
                if fact_date is not None and fact_date != parsed_at:
                    invalid("fact_at と fact_date が一致しません")
                fact_date = parsed_at
            if fact_date is None:
                invalid("DATE 精度では fact_date が必要です")
        if values["source"] not in CONCLUSION_EVENT_SOURCES:
            invalid("source が正しくありません")
        if values.get("terms_version_id") is not None and not _is_int(
            values["terms_version_id"]
        ):
            invalid("terms_version_id は整数で指定してください")
        if values.get("source_ref") is not None:
            _check_str(values["source_ref"], "source_ref", 120)

        if values.get("equivalence_evidence") is not None:
            _check_str(values["equivalence_evidence"], "equivalence_evidence", 10000)

        def equivalent(existing):
            expected = dict(source=values["source"], fact_precision=fact_precision,
                            source_ref=values.get("source_ref"),
                            equivalence_evidence=values.get("equivalence_evidence"))
            differences = [key for key, value in expected.items() if existing[key] != value]
            if differences:
                conflict("既存の契約締結事実と一致しません: " + ", ".join(differences))
            return _conclusion_event_view(existing)

        def operation(db):
            contract = get(db, "management_contracts", values["contract_id"])
            if values["event_kind"] in CONCLUSION_END_EVENT_KINDS:
                # D7-08 (iii)-1 (verdict: candidate (b), fail-closed):
                # registration of an EXPIRY / TERMINATION fact requires
                # the contract row's confirmed end state -- status ENDED
                # with an end_date that is set and not in the future.
                # The check is state based, adds no write path, and
                # applies to the two new kinds only.
                contract_end = _as_date(contract["end_date"])
                if contract["status"] != "ENDED" or contract_end is None \
                        or contract_end > _today_jst():
                    invalid("契約行の終了状態が確定していないため、満了・終止の締結事実は登録できません")
            tv_id = values.get("terms_version_id")
            if tv_id is not None:
                tv = get(db, "contract_terms_versions", tv_id)
                if int(tv["contract_id"]) != int(values["contract_id"]):
                    invalid("terms_version_id が contract_id と一致しません")
                if not _terms_cover_date(tv, _event_fact_date(
                        fact_date if fact_precision == "DATE" else fact_at,
                        fact_precision)):
                    invalid("terms_version_id の適用期間に事実日が含まれていません")
            # PATCH-04-09 identity: an exact three-value match is the
            # same fact; the same calendar date carried in the other
            # representation (DATETIME row vs DATE repost, or the
            # reverse) is the same fact with a different precision and
            # goes through the equivalence conflict (409), never a
            # second normative root.
            candidates = db.execute(
                """SELECT * FROM conclusion_events
                   WHERE tenant_id=? AND contract_id=? AND event_kind=?
                     AND (terms_version_id=? OR (terms_version_id IS NULL AND ? IS NULL))
                   FOR UPDATE""",
                (TENANT_ID, values["contract_id"], values["event_kind"],
                 tv_id, tv_id)).fetchall()
            incoming_date = (fact_date if fact_precision == "DATE"
                             else _as_date(fact_at))
            exact = None
            cross = None
            for row in candidates:
                if row["fact_precision"] == fact_precision:
                    if fact_precision == "DATE":
                        if _as_date(row["fact_date"]) == fact_date:
                            exact = row
                            break
                    elif _as_instant(row["fact_at"]) == fact_at:
                        exact = row
                        break
                elif _as_date(_ce_fact(row)) == incoming_date:
                    cross = row
            if exact is not None:
                return equivalent(exact)
            if cross is not None:
                conflict("既存の契約締結事実と一致しません: fact_precision")

            try:
                row_id = insert(db, actor, "conclusion_events", dict(
                    contract_id=values["contract_id"],
                    event_kind=values["event_kind"],
                    fact_at=fact_at,
                    fact_date=fact_date,
                    fact_precision=fact_precision,
                    terms_version_id=tv_id,
                    source=values["source"],
                    source_ref=values.get("source_ref"),
                    equivalence_evidence=values.get("equivalence_evidence"),
                    recorded_by=actor.user_id,
                ))
            except IntegrityError as error:
                if error.args[0] == 1062:
                    for row in db.execute(
                            """SELECT * FROM conclusion_events
                               WHERE tenant_id=? AND contract_id=?
                                 AND event_kind=?
                                 AND (terms_version_id=? OR
                                      (terms_version_id IS NULL AND ? IS NULL))
                               FOR UPDATE""",
                            (TENANT_ID, values["contract_id"],
                             values["event_kind"], tv_id, tv_id)).fetchall():
                        if row["fact_precision"] != fact_precision:
                            continue
                        if fact_precision == "DATE":
                            if _as_date(row["fact_date"]) == fact_date:
                                return equivalent(row)
                        elif _as_instant(row["fact_at"]) == fact_at:
                            return equivalent(row)
                raise
            audit104(
                db, actor, "g104.conclusion_events.create",
                "conclusion_events", row_id,
                ref=f"contract:{values['contract_id']}:{values['event_kind']}",
            )
            return _conclusion_event_view(get(db, "conclusion_events", row_id))

        return write(operation)

    @router.get("/conclusion-events", dependencies=[Depends(g104_read)])
    def list_conclusion_events(contract_id: Optional[int] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if contract_id is not None:
            clauses.append("contract_id=?")
            args.append(contract_id)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM conclusion_events
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_conclusion_event_view(row) for row in rows]

    def _check_conclusion_duty(db, conclusion_event_id):
        event = get(db, "conclusion_events", conclusion_event_id)
        root_key = f"CONCL:{conclusion_event_id}"
        if event["event_kind"] in CONCLUSION_END_EVENT_KINDS:
            # D7-08 (B): EXPIRY / TERMINATION carry no conclusion-duty
            # branch; out of scope on every reach path (never fall
            # into CONCLUSION_INITIAL).
            return {
                "conclusion_event_id": conclusion_event_id,
                "business_root_key": root_key,
                "exists": True,
                "issued": True,
                "delivered": True,
                "complete": True,
                "reason": None,
                "applicable": False,
            }
        doc_type = ("CONCLUSION_CHANGE" if event["event_kind"] == "CHANGE"
                    else "CONCLUSION_INITIAL")
        rows = db.execute(
            """SELECT * FROM document_instances
               WHERE tenant_id=? AND source_event_id=? AND management_contract_id=?
                 AND document_type=? AND legal_class='STATUTORY_CONCLUSION'
                 AND legal_applicability='STATUTORY'
               ORDER BY revision_no, id""",
            (TENANT_ID, str(conclusion_event_id), event["contract_id"], doc_type),
        ).fetchall()
        active_rows = [r for r in rows if r["status"] != "DISCARDED"]
        exists = len(active_rows) > 0
        issued_rows = [r for r in active_rows if r["status"] == "ISSUED"]
        issued = len(issued_rows) > 0
        delivered = False
        for inst in issued_rows:
            delivs = db.execute(
                """SELECT * FROM document_deliveries
                   WHERE tenant_id=? AND instance_id=? ORDER BY id""",
                (TENANT_ID, inst["id"]),
            ).fetchall()
            if any(delivery_completed(db, d) for d in delivs):
                delivered = True
                break
        return {
            "conclusion_event_id": conclusion_event_id,
            "business_root_key": root_key,
            "exists": exists,
            "issued": issued,
            "delivered": delivered,
            "complete": exists and issued and delivered,
            "reason": (
                "対象の締結事実に紐づく契約締結時書面がありません" if not exists
                else "契約締結時書面が未発行です" if not issued
                else "契約締結時書面の交付が完了していません" if not delivered
                else None
            ),
        }

    @router.get("/criteria/conclusion-duty", dependencies=[Depends(g104_read)])
    def get_conclusion_duty(conclusion_event_id: int):
        with connect() as db:
            return _check_conclusion_duty(db, conclusion_event_id)

    def _verify_historical_conclusion_items(item_checks):
        checks = item_checks if isinstance(item_checks, dict) else {}
        missing = [key for key in CONCLUSION_STATUTORY_ITEMS_V1 if checks.get(key) is not True]
        if missing:
            invalid("契約締結時書面の法定記載事項（item_checks）が不足しています: "
                    + ", ".join(missing))

    @router.post("/instances/accept-historical", status_code=201)
    def accept_historical_instance(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            (
                "document_type", "template_version_id",
                "management_contract_id", "recipient_party_id",
                "business_root_key", "subject_refs", "content_snapshot",
                "item_checks", "file_id", "source_event_id",
                "applicability_mode",
            ),
            required=("management_contract_id", "recipient_party_id",
                      "item_checks", "file_id"),
        )
        doc_type = values.get("document_type") or "CONCLUSION_INITIAL"
        if doc_type not in ("CONCLUSION_INITIAL", "CONCLUSION_CHANGE"):
            invalid("accept-historical は CONCLUSION_INITIAL / CONCLUSION_CHANGE のみ対応しています")
        if not _is_int(values["management_contract_id"]):
            invalid("management_contract_id は整数で指定してください")
        if not _is_int(values["recipient_party_id"]):
            invalid("recipient_party_id は整数で指定してください")
        if not _is_int(values["file_id"]):
            invalid("file_id は整数で指定してください")
        item_checks = values["item_checks"]
        if not isinstance(item_checks, dict):
            invalid("item_checks は item_key -> bool の JSON オブジェクトで指定してください")
        raw_snap = values.get("content_snapshot")
        if raw_snap is None:
            raw_snap = {}
        elif not isinstance(raw_snap, dict):
            invalid("content_snapshot は JSON オブジェクトで指定してください")
        subject_refs = values.get("subject_refs")
        if subject_refs is None:
            subject_refs = {}
        elif not isinstance(subject_refs, (dict, list)):
            invalid("subject_refs が正しくありません")
        app_mode = values.get("applicability_mode")
        if app_mode not in APPLICABILITY_MODES:
            invalid("applicability_mode が正しくありません")

        def operation(db):
            get(db, "stored_files", values["file_id"])
            contract = get(db, "management_contracts", values["management_contract_id"])
            if values["recipient_party_id"] not in {
                contract[column] for column in RECIPIENT_ROLE_MAP["STATUTORY_CONCLUSION"]
            }:
                invalid("recipient_party_id が対象契約の受領当事者と一致しません")
            get(db, "parties", values["recipient_party_id"])

            try:
                _verify_historical_conclusion_items(item_checks)
            except HTTPException as error:
                reject_audit(actor, "g104.instances.accept_historical_rejected",
                             "document_instances", None, error.detail)
                raise

            tpl_ver_id = values.get("template_version_id")
            if tpl_ver_id is not None:
                if not _is_int(tpl_ver_id):
                    invalid("template_version_id は整数で指定してください")
                ver = get(db, "document_template_versions", tpl_ver_id)
                if get(db, "document_templates", ver["template_id"])["document_type"] != doc_type:
                    invalid("テンプレート版の document_type が一致しません")
            else:
                tpl_ver_id = 0

            root_key = values.get("business_root_key") or (
                f"CONCL:{values['source_event_id']}"
                if values.get("source_event_id")
                else f"HIST:{values['management_contract_id']}:{uuid.uuid4().hex[:12]}"
            )
            _check_str(root_key, "business_root_key", 191)
            snapshot = dict(raw_snap)
            snapshot["item_checks"] = dict(item_checks)
            snapshot["statutory_item_set_version"] = 1
            snapshot["file_id"] = values["file_id"]
            content_hash = canonical_sha256(snapshot)

            row_id = insert(db, actor, "document_instances", dict(
                document_type=doc_type,
                legal_class="STATUTORY_CONCLUSION",
                legal_applicability="STATUTORY",
                applicability_mode=app_mode,
                intake_kind="HISTORICAL_ACCEPTED",
                template_version_id=tpl_ver_id,
                management_contract_id=values["management_contract_id"],
                recipient_party_id=values["recipient_party_id"],
                subject_refs=canonical_json(subject_refs),
                business_root_key=root_key,
                revision_no=1,
                content_snapshot=canonical_json(snapshot),
                content_hash=content_hash,
                source_event_id=values.get("source_event_id"),
                file_id=values["file_id"],
                status="DRAFT",
            ))
            audit104(
                db, actor, "g104.instances.accept_historical",
                "document_instances", row_id, ref=root_key,
            )
            return _instance_view(get(db, "document_instances", row_id))

        return write(operation)

    @router.post("/instances/{instance_id}/accept-historical-confirm")
    def accept_historical_confirm(instance_id: int,
                                  payload: Optional[dict] = Body(default=None),
                                  actor=Depends(executive)):
        values = body_of(
            payload or {},
            ("historical_issued_date", "delivery_evidence_ref",
             "delivery_evidence"),
        )
        hist_issued_raw = values.get("historical_issued_date")
        hist_issued_dt = (
            _check_datetime(hist_issued_raw, "historical_issued_date")
            if hist_issued_raw is not None else None
        )
        deliv_ev = (
            values.get("delivery_evidence_ref")
            or values.get("delivery_evidence")
        )
        if deliv_ev is not None:
            _check_str(deliv_ev, "delivery_evidence_ref", 500)

        def operation(db):
            inst = get(db, "document_instances", instance_id, lock=True)
            if inst["intake_kind"] != "HISTORICAL_ACCEPTED":
                invalid("intake_kind=HISTORICAL_ACCEPTED の文書インスタンスのみ確定できます")
            if inst["document_type"] not in ("CONCLUSION_INITIAL", "CONCLUSION_CHANGE"):
                invalid("accept-historical-confirm の document_type が正しくありません")
            if inst["status"] != "DRAFT":
                conflict(f"状態 {inst['status']} の文書は受入確定できません（DRAFT のみ）")
            if inst["file_id"] is None:
                invalid("file_id が設定されていません")
            sf = get(db, "stored_files", int(inst["file_id"]))
            snapshot = _parse_json(inst["content_snapshot"], {})
            _verify_historical_conclusion_items(
                snapshot.get("item_checks") if isinstance(snapshot, dict) else None,
            )

            year = (
                hist_issued_dt.year
                if hist_issued_dt is not None else _today_jst().year
            )
            db.execute(
                """INSERT INTO doc_number_sequences
                   (tenant_id, fiscal_year, last_seq, created_by, updated_by)
                   VALUES (?, ?, 0, ?, ?)
                   ON DUPLICATE KEY UPDATE fiscal_year=fiscal_year""",
                (TENANT_ID, year, actor.user_id, actor.user_id),
            )
            seq_row = db.execute(
                """SELECT * FROM doc_number_sequences
                   WHERE tenant_id=? AND fiscal_year=? FOR UPDATE""",
                (TENANT_ID, year),
            ).fetchone()
            next_seq = int(seq_row["last_seq"]) + 1
            update(
                db, actor, "doc_number_sequences", seq_row, {"last_seq": next_seq},
            )
            doc_number = f"DOC-{year}-{next_seq:06d}"

            package_manifest = {
                "doc_number": doc_number,
                "document_type": inst["document_type"],
                "legal_class": inst["legal_class"],
                "intake_kind": inst["intake_kind"],
                "recipient_party_id": inst["recipient_party_id"],
                "content_hash": inst["content_hash"],
                "file_id": sf["id"],
                "file_sha256": sf["sha256"],
                "delivery_evidence": deliv_ev if deliv_ev else "UNCONFIRMED",
            }
            if inst["source_event_id"] is not None:
                package_manifest["source_event_id"] = inst["source_event_id"]
            if hist_issued_dt is None:
                package_manifest["historical_issued_unknown"] = True
            package_hash = canonical_sha256(package_manifest)

            update(db, actor, "document_instances", inst, dict(
                doc_number=doc_number,
                package_manifest=canonical_json(package_manifest),
                package_hash=package_hash,
                status="ISSUED",
                issued_by=actor.user_id,
                issued_at=hist_issued_dt,
            ))
            audit104(
                db, actor, "g104.instances.accept_historical_confirm",
                "document_instances", instance_id, ref=doc_number,
            )
            return _instance_view(get(db, "document_instances", instance_id))

        return write(operation)

    # ------------------------------------------------------------------
    # S9: Fiscal years, statutory book entries, carryover, closures, gaps
    # ------------------------------------------------------------------
    def _reconcile_g104_files(db, repair: bool):
        root = Path(_storage_dir())
        result = dict(
            checked=0, ok=0, missing=0, repaired=0, repair_refused=0, hash_mismatch=0,
            orphans=[], stale_tmp=[], details=[],
        )

        def record(key, status, file_id=None):
            if len(result["details"]) < 200:
                result["details"].append(
                    dict(storage_key=key, status=status, file_id=file_id)
                )

        query = """SELECT id, storage_key, sha256 FROM stored_files
                   WHERE tenant_id=? AND storage_key LIKE ? AND status='ACTIVE'
                   ORDER BY id"""
        # Serialize repairs of the same stored file.
        if repair:
            query += " FOR UPDATE"
        rows = db.execute(query, (TENANT_ID, "g104/%")).fetchall()
        for row in rows:
            result["checked"] += 1
            key = row["storage_key"]
            path = root / key
            try:
                digest = _g104_file_sha256(path)
            except FileNotFoundError:
                result["missing"] += 1
                status = "MISSING"
                if repair and key.startswith(("g104/instances/", "g104/closures/")):
                    raw = _rebuild_g104_file(db, row)
                    if raw is None:
                        result["repair_refused"] += 1
                        status = "REPAIR_REFUSED_HASH"
                    else:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        tmp_path = path.with_name(path.name + f".tmp-{uuid.uuid4().hex}")
                        try:
                            tmp_path.write_bytes(raw)
                            try:
                                outcome = _publish_g104_file(str(tmp_path), str(path), row["sha256"])
                            except RuntimeError:
                                result["hash_mismatch"] += 1
                                status = "HASH_MISMATCH"
                            else:
                                if outcome == "published":
                                    result["repaired"] += 1
                                    status = "REPAIRED"
                                else:
                                    result["ok"] += 1
                                    status = "OK"
                        finally:
                            tmp_path.unlink(missing_ok=True)
            else:
                if digest == row["sha256"]:
                    result["ok"] += 1
                    status = "OK"
                else:
                    result["hash_mismatch"] += 1
                    status = "HASH_MISMATCH"
            record(key, status, row["id"])

        referenced = {
            row["storage_key"] for row in db.execute(
                "SELECT storage_key FROM stored_files WHERE storage_key LIKE ?", ("g104/%",)
            ).fetchall()
        }
        for subdir in ("g104/instances", "g104/closures"):
            for directory, dirs, names in os.walk(root / subdir):
                dirs.sort()
                for name in sorted(names):
                    key = (Path(directory) / name).relative_to(root).as_posix()
                    if ".tmp-" in key:
                        result["stale_tmp"].append(key)
                        record(key, "STALE_TMP")
                    elif key not in referenced:
                        result["orphans"].append(key)
                        record(key, "ORPHAN")
        return result

    @router.get("/files/reconciliation", dependencies=[Depends(g104_read)])
    def get_files_reconciliation():
        with connect() as db:
            return _reconcile_g104_files(db, repair=False)

    @router.post("/files/reconciliation/repair")
    def repair_files_reconciliation(actor=Depends(executive)):
        def operation(db):
            # Repair publishes hash-verified bytes for existing rows. The audit
            # is the only database write in this transaction.
            result = _reconcile_g104_files(db, repair=True)
            audit104(
                db, actor, "g104.files.reconciliation_repair", "stored_files", None,
                note=canonical_json({
                    key: result[key] for key in ("checked", "missing", "repaired", "repair_refused")
                }),
            )
            return result

        return write(operation)

    @router.post("/fiscal-years", status_code=201)
    def create_fiscal_year(payload: dict, actor=Depends(manager)):
        values = body_of(
            payload,
            ("fiscal_year", "start_date", "end_date"),
            required=("fiscal_year", "start_date", "end_date"),
        )
        if not _is_int(values["fiscal_year"]):
            invalid("fiscal_year は整数で指定してください")
        start_d = _check_date(values["start_date"], "start_date")
        end_d = _check_date(values["end_date"], "end_date")
        if end_d <= start_d:
            invalid("end_date は start_date より後である必要があります")

        def operation(db):
            existing = db.execute(
                """SELECT * FROM fiscal_years
                   WHERE tenant_id=? ORDER BY start_date FOR UPDATE""",
                (TENANT_ID,),
            ).fetchall()
            for fy in existing:
                if int(fy["fiscal_year"]) == int(values["fiscal_year"]):
                    conflict(f"事業年度 {values['fiscal_year']} は既に登録されています")
                ex_s = _as_date(fy["start_date"])
                ex_e = _as_date(fy["end_date"])
                if not (end_d < ex_s or start_d > ex_e):
                    conflict("既存の事業年度と期間が重複しています")
            if existing:
                first_start = _as_date(existing[0]["start_date"])
                last_end = _as_date(existing[-1]["end_date"])
                if not (
                    start_d == last_end + timedelta(days=1)
                    or end_d + timedelta(days=1) == first_start
                ):
                    invalid("事業年度は既存年度と隙間なく連続（前年度終了日+1日 == 開始日）している必要があります")

            row_id = insert(db, actor, "fiscal_years", dict(
                fiscal_year=values["fiscal_year"],
                start_date=start_d,
                end_date=end_d,
            ))
            audit104(
                db, actor, "g104.fiscal_years.create",
                "fiscal_years", row_id, ref=str(values["fiscal_year"]),
            )
            return dict(get(db, "fiscal_years", row_id))

        return write(operation)

    @router.get("/fiscal-years", dependencies=[Depends(g104_read)])
    def list_fiscal_years():
        with connect() as db:
            rows = db.execute(
                "SELECT * FROM fiscal_years WHERE tenant_id=? ORDER BY start_date",
                (TENANT_ID,),
            ).fetchall()
            return [dict(r) for r in rows]

    def _book_sources(db, contract_id, terms, owner_party_id, as_of=None,
                      fact_moment=None):
        """Authoritative source facts for the M21 predicates: the actual
        entrustor (owner party), the housing identifiers of the
        contract's units, and the determinate values of the bound terms
        snapshot.

        S3-R2-03: ``as_of`` filters unit assignments to those effective
        on that date (valid_from <= as_of < =valid_to semantics:
        valid_from <= as_of AND (valid_to IS NULL OR valid_to >=
        as_of)); carryover passes the target-year boundary so the
        housing set is the set actually managed in the target year.
        The full unit set is exposed as ``housing_units`` (building +
        unit identity pairs) for set-coverage validation; the entrustor
        name prefers the point-in-time name frozen in the bound terms
        document over the party record's current display name.
        """
        sources = {}
        party = db.execute(
            "SELECT display_name FROM parties WHERE tenant_id=? AND id=?",
            (TENANT_ID, owner_party_id),
        ).fetchone()
        if party is not None:
            # S3-R5-03 (R6, R6-N04; R5-M21-01): the party record is a
            # point-in-time source for the entrustor name only when
            # the record has not been changed since the fact.  A
            # party-master update recorded in the audit trail AFTER
            # the as_of date means the CURRENT display name is not
            # valid at the fact's point in time: it then proves
            # neither the historical name nor the current one, and
            # the name must be proven by a point-in-time document,
            # a verified confirmation, or the trusted inherited
            # record.  This is fact-time semantics, independent of
            # any historical-INHERITANCE qualification of the row
            # being judged -- an ordinary CONCL row is covered
            # exactly like a migration-inherited one.
            stale = False
            if as_of is not None:
                # S3-R6-02 (R7, R7-N04; R6-M21-01-A): the comparison
                # is by credible instant when the fact has one, and
                # conservatively same-day-inclusive on the JST axis
                # when it has date precision only -- see
                # _party_update_after_fact.
                stale = _party_update_after_fact(
                    db, owner_party_id, _as_date(as_of), fact_moment)
            if stale:
                sources["owner_name_stale"] = True
            else:
                sources["owner_name"] = party["display_name"]
                # The party record states the CURRENT name only; it
                # is not, by itself, a point-in-time source
                # (S3-R4-03-02) -- the staleness check above is what
                # makes it one for THIS fact's point in time.
                sources["owner_name_from_party"] = True
        unit_sql = (
            """SELECT u.unit_number, b.building_name, b.address
               FROM management_contract_units mcu
               JOIN units u ON u.tenant_id=mcu.tenant_id AND u.id=mcu.unit_id
               JOIN buildings b ON b.tenant_id=u.tenant_id
                 AND b.id=u.building_id
               WHERE mcu.tenant_id=? AND mcu.management_contract_id=?""")
        unit_args = [TENANT_ID, contract_id]
        if as_of is not None:
            unit_sql += (
                " AND mcu.valid_from<=?"
                " AND (mcu.valid_to IS NULL OR mcu.valid_to>=?)")
            unit_args.extend([as_of, as_of])
        unit_rows = db.execute(unit_sql, tuple(unit_args)).fetchall()
        tokens = set()
        units = []
        for u in unit_rows:
            for key in ("unit_number", "building_name", "address"):
                if u[key] is not None and str(u[key]).strip():
                    tokens.add(str(u[key]))
            if u["unit_number"] is not None and u["building_name"]:
                units.append({
                    "unit_number": str(u["unit_number"]),
                    "building_name": str(u["building_name"]),
                    "address": (str(u["address"])
                                if u["address"] is not None else None),
                })
        if tokens:
            sources["housing_tokens"] = tokens
        if units:
            sources["housing_units"] = units
        if terms is not None:
            sources["terms_bound"] = True
            snapshot = _parse_json(terms["terms_snapshot"], {})
            sources.update(_statutory_sources_from_snapshot(snapshot))
            if sources.get("owner_name_from_snapshot"):
                sources.pop("owner_name_from_party", None)
            if isinstance(snapshot, dict):
                # A-3: a formal contract document that STATES the
                # managed housing is an authoritative housing source
                # in its own right (distinct from the assignment
                # record); the recorded set must correspond exactly.
                housing = snapshot.get("housing_units") \
                    or snapshot.get("housing")
                if isinstance(housing, list) and housing:
                    snap_units = []
                    for entry in housing:
                        if isinstance(entry, dict):
                            bname = entry.get("building") or entry.get(
                                "building_name")
                            unum = entry.get("unit") or entry.get(
                                "unit_number")
                            if bname and unum:
                                snap_units.append({
                                    "building_name": str(bname),
                                    "unit_number": str(unum)})
                    if snap_units:
                        sources["snapshot_housing_units"] = snap_units
                candidate = sources.pop(
                    "source_confirmation_candidate", None)
                if candidate is not None:
                    verified = _verify_source_confirmation(
                        db, contract_id, terms, candidate)
                    if verified is not None:
                        sources["source_confirmation"] = verified
                    else:
                        sources["source_confirmation_unverified"] = True
        return sources

    def _verified_lineage_owner_name(db, root):
        """S3-R6-02 (R7, R7-N05/N06; COV03-M08 residual
        R6-M21-01-B): the ONE historical-name source rule, shared
        by registration, closure revalidation and gap
        revalidation -- same source set, same judgment, all three
        faces.

        A correction lineage may inherit its root row's stated
        entrustor name only when that name is itself PROVEN by
        the sources that prove an independent row's name: the
        bound terms document, a verified source confirmation,
        the provenance-trusted inherited record, or the point-
        in-time party record.  (The root's own verified fact
        record -- a real conclusion event -- is NOT a name
        source: S3-R7-02 / R8 deleted that leg.)  Lineage
        membership proves the RELATIONSHIP only, never the
        root's content: a self-stated name with no such proof
        gains no authority by sitting at a lineage root, a name
        contradicted by the root's own document or verified
        confirmation is void, and a candidate that merely
        repeats the party's current name while that name is
        already void at the root's fact time (owner_name_stale)
        is not proven either (the R7-N04 principle: a later
        current name never proves an earlier historical name).
        Returns the proven name, or None.
        """
        items = _parse_json(root["statutory_items"], {})
        if not isinstance(items, dict):
            return None
        raw_name = items.get("\u59d4\u8a17\u8005\u540d")
        name = None
        if isinstance(raw_name, str):
            name = raw_name.strip() or None
        elif isinstance(raw_name, dict):
            for k in ("name", "party_name", "\u59d4\u8a17\u8005\u540d"):
                if isinstance(raw_name.get(k), str) \
                        and raw_name[k].strip():
                    name = raw_name[k].strip()
                    break
        if not name:
            return None
        root_terms = None
        if root["terms_version_id"] is not None:
            root_terms = db.execute(
                "SELECT * FROM contract_terms_versions "
                "WHERE tenant_id=? AND id=?",
                (TENANT_ID, int(root["terms_version_id"])),
            ).fetchone()
        root_sources = _book_sources(
            db, int(root["management_contract_id"]), root_terms,
            int(root["owner_party_id"]),
            as_of=_book_row_trusted_fact_date(db, root),
            fact_moment=_book_row_trusted_fact_moment(db, root))
        _kind = _book_row_concl_event_kind(db, root)
        if _kind is not None:
            root_sources["concl_event_kind"] = _kind
        if _book_historical_trusted(db, root):
            inherited = _book_row_inheritance_items(db, root)
            if inherited is not None:
                root_sources["inheritance_items"] = inherited
        # Determinate contradiction first: a bound document, or a
        # verified confirmation, stating a DIFFERENT name voids
        # the root's self-statement outright.
        if root_sources.get("owner_name_from_snapshot") \
                and root_sources.get("owner_name") is not None \
                and root_sources["owner_name"] != name:
            return None
        conf = root_sources.get("source_confirmation")
        if isinstance(conf, dict) \
                and conf.get("fact") == "\u59d4\u8a17\u8005\u540d" \
                and conf.get("value") is not None \
                and str(conf["value"]).strip() != name:
            return None
        # Positive proof by the independent-row source set.
        if root_sources.get("owner_name") is not None \
                and root_sources["owner_name"] == name:
            return name
        if _confirmation_proves(
                root_sources, "\u59d4\u8a17\u8005\u540d", name):
            return name
        if _inheritance_proves(
                root_sources, "\u59d4\u8a17\u8005\u540d", raw_name):
            return name
        # S3-R7-02 (R8; COV03-M08 residual R7-M21-01): the former
        # event-record leg is DELETED per the R7 signoff
        # adjudication (EVENT_RECORD_PRONG:
        # REJECTED_AS_NAME_PROOF).  conclusion_events carries no
        # frozen entrustor-name fact (verified against the actual
        # schema: contract_id / event_kind / fact_at /
        # fact_precision / terms_version_id / source / source_ref /
        # equivalence_evidence / recorded_by -- no name field), so
        # a real event's existence can prove the event's identity
        # and time but never a name the event does not record.
        # A root self-statement with no document, no verified
        # confirmation, no trusted inheritance and no point-in-
        # time party proof inherits nothing.
        return None

    def _expected_book_facts(db, branch_id, fy_row):
        """Fact-level closure expectation for one branch x fiscal year.

        Returns (expected, covered): expected maps fact_ref -> contract
        id for every recordable business fact (conclusion events in the
        year at event granularity, the carryover fact for contracts
        effective at the year-start boundary, and the initial contract
        fact for contracts that began inside the year without events);
        covered is the set of fact_refs discharged by book entries,
        following CORRECTION lineage through corrects_entry_id.
        """
        fy_num = int(fy_row["fiscal_year"])
        fy_start = _as_date(fy_row["start_date"])
        fy_end = _as_date(fy_row["end_date"])
        entries = db.execute(
            """SELECT * FROM statutory_book_entries
               WHERE tenant_id=?
                 AND ((recorded_branch_id=? AND recorded_fiscal_year=?)
                      OR (origin_branch_id=? AND origin_fiscal_year=?))""",
            (TENANT_ID, branch_id, fy_num, branch_id, fy_num),
        ).fetchall()
        by_id = {int(r["id"]): r for r in entries}

        def entry_by_id(entry_id):
            if entry_id in by_id:
                return by_id[entry_id]
            row = db.execute(
                "SELECT * FROM statutory_book_entries "
                "WHERE tenant_id=? AND id=?",
                (TENANT_ID, entry_id),
            ).fetchone()
            if row is not None:
                by_id[int(row["id"])] = row
            return row

        # S3-R2-02 (coverage identity): a book row discharges a fact
        # only when the row's identity VERIFIES against the fact's
        # authoritative record -- same contract, and for CONCL facts
        # the same conclusion event with matching terms version and a
        # compatible fact date; for CARRYOVER facts the exact system
        # ref of an ORIGINAL row of that contract in that year.  A
        # bare identical string is never sufficient.
        def row_verified_ref(row):
            ref = row["source_event_ref"]
            if not ref:
                return None
            concl = re.fullmatch(r"CONCL:([1-9][0-9]{0,18})", ref)
            if concl is not None:
                event = db.execute(
                    "SELECT * FROM conclusion_events "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, int(concl[1])),
                ).fetchone()
                if event is None:
                    return None
                if int(event["contract_id"]) != int(
                        row["management_contract_id"]):
                    return None
                ev_terms = event["terms_version_id"]
                row_terms = row["terms_version_id"]
                if (ev_terms is None) != (row_terms is None) or (
                        ev_terms is not None
                        and int(ev_terms) != int(row_terms)):
                    return None
                trusted = _event_fact_date(_ce_fact(event), event["fact_precision"])
                if trusted is not None \
                        and row["original_fact_date"] is not None \
                        and _as_date(row["original_fact_date"]) != trusted:
                    return None
                # S3-R4-02-B (R5, R5-N05): attribution closure -- the
                # row must belong (recorded pair OR origin pair) to
                # THIS branch x fiscal year, and a known event date
                # must fall inside this fiscal year.  A row recorded
                # under another branch x year never discharges this
                # branch x year's fact, not even through a correction
                # lineage that points at it.
                if not (
                        (int(row["recorded_branch_id"]) == branch_id
                         and int(row["recorded_fiscal_year"]) == fy_num)
                        or (int(row["origin_branch_id"]) == branch_id
                            and int(row["origin_fiscal_year"]) == fy_num)):
                    return None
                if trusted is not None and not (
                        fy_start <= trusted <= fy_end):
                    return None
                return ref
            carry = re.fullmatch(
                r"CARRYOVER:([1-9][0-9]*):([1-9][0-9]*)", ref)
            if carry is not None:
                if not (int(carry[1]) == int(row["management_contract_id"])
                        and int(carry[2]) == int(row["recorded_fiscal_year"])
                        and row["entry_kind"] == "ORIGINAL"):
                    return None
                # S3-R4-02-B (R5): the string form is necessary but
                # not sufficient -- the row must carry the specific
                # provenance chain and a resolvable concrete source
                # row (the row bound at generation time).
                if not _row_provenance_trusted(db, row):
                    return None
                if _carryover_source_row(db, row) is None:
                    return None
                return ref
            return None

        covered_refs = set()
        covered_contracts = set()
        for row in entries:
            covered_contracts.add(int(row["management_contract_id"]))
            verified = row_verified_ref(row)
            if verified:
                covered_refs.add(verified)
            seen = set()
            target_id = row["corrects_entry_id"]
            while target_id is not None and int(target_id) not in seen:
                seen.add(int(target_id))
                target = entry_by_id(int(target_id))
                if target is None:
                    break
                verified = row_verified_ref(target)
                if verified:
                    covered_refs.add(verified)
                target_id = target["corrects_entry_id"]

        bound = db.execute(
            """SELECT * FROM management_contracts
               WHERE tenant_id=? AND branch_id=?
                 AND start_date<=? AND (end_date IS NULL OR end_date>=?)""",
            (TENANT_ID, branch_id, fy_end, fy_start),
        ).fetchall()
        contracts = {int(r["id"]): r for r in bound}
        for cid in covered_contracts:
            if cid not in contracts:
                row = db.execute(
                    "SELECT * FROM management_contracts "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, cid),
                ).fetchone()
                if row is not None:
                    contracts[cid] = row
        # S3-R2-02 (historical attribution independence): candidate
        # contracts are ALSO discovered from the authoritative unit
        # assignment record -- contracts whose units sit in buildings
        # of THIS branch with an assignment period overlapping the
        # year -- regardless of the contract's CURRENT branch_id and
        # regardless of whether any book row exists.  A contract whose
        # branch attribution changed, leaving its original branch with
        # no book rows, is still found here.
        via_units = db.execute(
            """SELECT DISTINCT mcu.management_contract_id AS cid
               FROM management_contract_units mcu
               JOIN units u ON u.tenant_id=mcu.tenant_id
                 AND u.id=mcu.unit_id
               JOIN buildings b ON b.tenant_id=u.tenant_id
                 AND b.id=u.building_id
               WHERE mcu.tenant_id=? AND b.branch_id=?
                 AND mcu.valid_from<=?
                 AND (mcu.valid_to IS NULL OR mcu.valid_to>=?)""",
            (TENANT_ID, branch_id, fy_end, fy_start),
        ).fetchall()
        for hit in via_units:
            cid = int(hit["cid"])
            if cid not in contracts:
                row = db.execute(
                    "SELECT * FROM management_contracts "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, cid),
                ).fetchone()
                if row is not None:
                    contracts[cid] = row

        # S3-R3-02 (R4, N04): branch attribution is proven at EVENT
        # granularity.  A contract's unit assignments (building ->
        # branch, with validity periods) determine which branch a
        # fact belongs to ON ITS OWN DATE; a contract whose units
        # moved between branches inside one year never has one event
        # attributed to two branches.  When no assignment is
        # effective on the fact date, the fact is attributed to the
        # contract's recorded branch alone, where it blocks closure
        # as a pending-confirmation fact rather than being silently
        # confirmed for several branches.
        _assignment_cache = {}

        def branches_at(cid, when):
            if cid not in _assignment_cache:
                rows = db.execute(
                    """SELECT b.branch_id AS bid, mcu.valid_from,
                              mcu.valid_to
                       FROM management_contract_units mcu
                       JOIN units u ON u.tenant_id=mcu.tenant_id
                         AND u.id=mcu.unit_id
                       JOIN buildings b ON b.tenant_id=u.tenant_id
                         AND b.id=u.building_id
                       WHERE mcu.tenant_id=?
                         AND mcu.management_contract_id=?""",
                    (TENANT_ID, cid),
                ).fetchall()
                _assignment_cache[cid] = [
                    (int(r["bid"]), _as_date(r["valid_from"]),
                     _as_date(r["valid_to"])
                     if r["valid_to"] is not None else None)
                    for r in rows]
            intervals = _assignment_cache[cid]
            if not intervals:
                return None
            return {
                bid for bid, vf, vt in intervals
                if vf <= when and (vt is None or vt >= when)}

        def attributed(cid, contract, when):
            ba = branches_at(cid, when)
            if ba is None:
                return int(contract["branch_id"]) == branch_id
            if ba:
                return branch_id in ba
            return int(contract["branch_id"]) == branch_id

        expected = {}
        unknown_event_ids = {}
        for cid, contract in contracts.items():
            events = db.execute(
                """SELECT * FROM conclusion_events
                   WHERE tenant_id=? AND contract_id=? ORDER BY id""",
                (TENANT_ID, cid),
            ).fetchall()
            event_facts = []
            for event in events:
                fact_date = _event_fact_date(_ce_fact(event), event["fact_precision"])
                if fact_date is None:
                    # S3-R2-02: an unknown-date conclusion event must
                    # not silently vanish from the expected set; it is
                    # surfaced below as an explicit pending fact.
                    unknown_event_ids.setdefault(cid, []).append(
                        int(event["id"]))
                    continue
                if fy_start <= fact_date <= fy_end:
                    event_facts.append(event)
            for event in event_facts:
                ev_date = _event_fact_date(_ce_fact(event), event["fact_precision"])
                if attributed(cid, contract, ev_date):
                    expected[f"CONCL:{int(event['id'])}"] = cid
            c_start = _as_date(contract["start_date"])
            c_end = _as_date(contract["end_date"])
            if c_start < fy_start:
                # Began before this year: the year's fact for an ongoing
                # contract is its carryover, judged at the year-start
                # boundary (not by the contract's status today).
                if c_end is None or c_end >= fy_start:
                    if attributed(cid, contract, fy_start):
                        expected[f"CARRYOVER:{cid}:{fy_num}"] = cid
            elif c_start <= fy_end and not events:
                if attributed(cid, contract, c_start):
                    expected[f"CONTRACT:{cid}"] = cid
            for eid in unknown_event_ids.get(cid, []):
                # S3-R3-02 (R4, N03): EVERY unknown-date event is its
                # own stable, independently disposable fact
                # (CONCL-UNKNOWN:<contract_id>:<event_id>).  Two
                # unknown events of one contract are never compressed
                # into a single contract-level identity, and a
                # disposition for one never discharges the other.
                expected[f"CONCL-UNKNOWN:{cid}:{eid}"] = cid

        covered = set()
        for ref in expected:
            if ref.startswith("CONTRACT:"):
                cid = int(ref.split(":")[1])
                # S3-R3-02 (R4): coverage identity for the initial
                # contract fact is CLOSED -- an arbitrary ORIGINAL /
                # CHANGE row of the contract does NOT discharge it.
                # The row must denote the contract's initial fact
                # itself: its fact date is the contract's start date,
                # or it is verifiably bound to one of the contract's
                # conclusion events (row_verified_ref).
                c_start = _as_date(contracts[cid]["start_date"])
                if any(
                        int(r["management_contract_id"]) == cid
                        and r["entry_kind"] in ("ORIGINAL", "CHANGE")
                        and (
                            (r["original_fact_date"] is not None
                             and _as_date(r["original_fact_date"])
                             == c_start)
                            or (row_verified_ref(r) or "").startswith(
                                "CONCL:"))
                        for r in entries):
                    covered.add(ref)
            elif ref.startswith("CONCL-UNKNOWN:"):
                eid = int(ref.split(":")[2])
                if f"CONCL:{eid}" in covered_refs:
                    covered.add(ref)
            elif ref in covered_refs:
                covered.add(ref)
        return expected, covered

    def _terms_cover_date(terms, fact_date):
        end = _as_date(terms["effective_to"])
        return _as_date(terms["effective_from"]) <= fact_date and (end is None or fact_date < end)

    def _book_entry_matches(row, values, original_fact_date):
        return (
            all(row[field] == values.get(field) for field in (
                "owner_party_id", "terms_version_id", "corrects_entry_id",
                "supplement_kind", "correction_reason", "correction_event_ref",
            ))
            and canonical_json(_parse_json(row["statutory_items"])) == canonical_json(values["statutory_items"])
            and _as_date(row["original_fact_date"]) == original_fact_date
        )

    @router.post("/book/source-confirmations", status_code=201)
    def create_source_confirmation(payload: dict,
                                   actor=Depends(hq_finance)):
        """S3-R3-03 (R4, N06): record a REAL source confirmation.

        The confirmer is the AUTHENTICATED actor -- the client can
        never choose confirmed_by.  The confirmation is persisted as
        an audit event whose note binds one contract, one statutory
        fact and one exact value (optionally one terms version and/or
        one conclusion event).  A terms snapshot may then cite it as
        source_confirmation {kind: MANUAL_CONFIRMATION, ref,
        confirmed_by, fact, value}; _verify_source_confirmation
        traces the citation back to this record before it proves
        anything.
        """
        values = body_of(
            payload,
            ("contract_id", "fact", "value", "terms_version_id",
             "event_id"),
            required=("contract_id", "fact", "value"),
        )
        if not _is_int(values["contract_id"]):
            invalid("contract_id は整数で指定してください")
        if values["fact"] not in STATUTORY_BOOK_FIELDS:
            invalid("fact は法定記載事項のいずれかで指定してください")
        if isinstance(values["value"], bool) or not isinstance(
                values["value"], (str, int, float)):
            invalid("value は確認した事実の内容そのものを指定してください")
        if values.get("terms_version_id") is not None and not _is_int(
                values["terms_version_id"]):
            invalid("terms_version_id は整数で指定してください")
        if values.get("event_id") is not None and not _is_int(
                values["event_id"]):
            invalid("event_id は整数で指定してください")

        def operation(db):
            contract = get(
                db, "management_contracts", values["contract_id"])
            if values.get("terms_version_id") is not None:
                tv = get(db, "contract_terms_versions",
                         values["terms_version_id"])
                if int(tv["contract_id"]) != int(contract["id"]):
                    invalid("terms_version_id が contract_id と一致しません")
            if values.get("event_id") is not None:
                ev = get(db, "conclusion_events", values["event_id"])
                if int(ev["contract_id"]) != int(contract["id"]):
                    invalid("event_id が contract_id と一致しません")
            note = {
                "contract_id": int(contract["id"]),
                "fact": values["fact"],
                "value": str(values["value"]),
                "terms_version_id": values.get("terms_version_id"),
                "event_id": values.get("event_id"),
            }
            ref = canonical_sha256(dict(
                note, actor=actor.user_id, nonce=uuid.uuid4().hex))
            audit104(
                db, actor, "g104.book.source_confirmation",
                "management_contracts", contract["id"], ref=ref,
                note=json.dumps(note, ensure_ascii=False))
            return {
                "confirmation_ref": ref,
                "confirmed_by": actor.user_id,
                "contract_id": int(contract["id"]),
                "fact": values["fact"],
                "value": str(values["value"]),
            }

        return write(operation)

    @router.post("/book-entries/confirm")
    def confirm_book_entry(payload: dict, actor=Depends(executive)):
        return _write_book_entry(payload, actor, confirm=True)

    @router.post("/book-entries", status_code=201)
    def create_book_entry(payload: dict,
                          x_executive_confirmer_id: Optional[str] = Header(default=None),
                          actor=Depends(hq_finance)):
        if x_executive_confirmer_id is not None:
            invalid("X-Executive-Confirmer-Id では役員確認を指定できません")
        return _write_book_entry(payload, actor)

    def _write_book_entry(payload, actor, *, confirm=False):
        values = body_of(
            payload,
            (
                "recorded_branch_id", "recorded_fiscal_year",
                "origin_branch_id", "origin_fiscal_year",
                "entry_kind", "management_contract_id", "owner_party_id",
                "statutory_items", "source_event_ref", "terms_version_id",
                "corrects_entry_id", "supplement_kind", "correction_reason",
                "correction_event_ref", "original_fact_date",
            ),
            required=(
                "entry_kind", "management_contract_id", "owner_party_id",
                "statutory_items", "source_event_ref",
            ),
        )
        kind = values["entry_kind"]
        if kind not in BOOK_ENTRY_KINDS:
            invalid("entry_kind が正しくありません")
        if not _is_int(values["management_contract_id"]):
            invalid("management_contract_id は整数で指定してください")
        if not _is_int(values["owner_party_id"]):
            invalid("owner_party_id は整数で指定してください")
        if not isinstance(values["statutory_items"], (dict, list)):
            invalid("statutory_items は JSON オブジェクトまたは配列で指定してください")
        _check_str(values["source_event_ref"], "source_event_ref", 191)
        if values.get("terms_version_id") is not None and not _is_int(
            values["terms_version_id"]
        ):
            invalid("terms_version_id は整数で指定してください")

        protected = kind in ("CORRECTION", "SUPPLEMENT")
        if confirm and not protected:
            invalid("役員確認の対象は CORRECTION / SUPPLEMENT のみです")

        if kind == "CORRECTION":
            if not _is_int(values.get("corrects_entry_id")):
                invalid("CORRECTION には corrects_entry_id が必要です")
            _check_str(values.get("correction_reason"), "correction_reason", 10000)
            _check_str(values.get("correction_event_ref"), "correction_event_ref", 191)
        elif kind == "SUPPLEMENT":
            if values.get("supplement_kind") != "OMISSION":
                invalid("SUPPLEMENT の supplement_kind は OMISSION である必要があります")
            if values.get("corrects_entry_id") is not None:
                invalid("SUPPLEMENT では corrects_entry_id は NULL である必要があります")
            _check_str(values.get("correction_reason"), "correction_reason", 10000)
            if values.get("original_fact_date") is None:
                invalid("SUPPLEMENT には original_fact_date が必要です")
        orig_fact_date = (
            _check_date(values["original_fact_date"], "original_fact_date")
            if values.get("original_fact_date") is not None else None
        )

        def operation(db):
            effective_fact_date = orig_fact_date
            # S3-R2-04 (LOCK_ORDER_UNIFICATION): EVERY multi-lock write
            # path in this module takes the branches common lock FIRST,
            # before any contract / book-entry / closure / disposition
            # row lock.  The previous order (contract row and the
            # correction target row at the old L7302/L7305, branches only
            # later) was the exact reverse of the closure path (branches
            # first, entries FOR UPDATE after) and formed a static
            # deadlock cycle: correction txn holds the target row and
            # waits for the branch lock while the closure txn holds the
            # branch lock and waits for the target row.  The branch set
            # is computed from UNLOCKED peeks / caller values only; the
            # origin attribution it depends on is immutable for an
            # existing entry (COV03-M03), and the locked re-read below
            # re-verifies it before any use.
            peek_target = None
            if kind == "CORRECTION":
                peek_target = get(
                    db, "statutory_book_entries", values["corrects_entry_id"])
            if kind == "CORRECTION":
                _origin_b = peek_target["origin_branch_id"]
                _recorded_b = (
                    values.get("recorded_branch_id")
                    if values.get("recorded_branch_id") is not None
                    else _origin_b)
            elif kind in ("ORIGINAL", "CHANGE"):
                _origin_b = (
                    values.get("origin_branch_id")
                    if values.get("origin_branch_id") is not None
                    else values.get("recorded_branch_id"))
                _recorded_b = _origin_b
            else:  # SUPPLEMENT
                _origin_b = (
                    values.get("origin_branch_id")
                    if values.get("origin_branch_id") is not None
                    else values.get("recorded_branch_id"))
                _recorded_b = (
                    values.get("recorded_branch_id")
                    if values.get("recorded_branch_id") is not None
                    else _origin_b)
            for lock_branch_id in sorted(
                    {b for b in (_origin_b, _recorded_b) if _is_int(b)}):
                get(db, "branches", lock_branch_id, lock=True)
            contract = get(db, "management_contracts", values["management_contract_id"], lock=True)
            target = None
            if kind == "CORRECTION":
                target = get(db, "statutory_book_entries", values["corrects_entry_id"], lock=True)
                if (int(target["origin_branch_id"]) != int(peek_target["origin_branch_id"])
                        or int(target["origin_fiscal_year"]) != int(peek_target["origin_fiscal_year"])):
                    conflict("訂正対象の帰属が競合により変更されました。再読み込みしてください")
                if target["management_contract_id"] != contract["id"]:
                    invalid("corrects_entry_id が management_contract_id と一致しません")
                # COV03-M03: the corrected fact identity is derived from
                # the target record. Origin attribution and contract are
                # already derived/checked above; the owner and the terms
                # version (the attribution pair of INV-04-08) must also
                # match the target -- a correction expresses corrected
                # CONTENT (statutory_items), it does not re-attribute the
                # original fact to a different owner or terms version.
                if values["owner_party_id"] != target["owner_party_id"]:
                    invalid("CORRECTION の owner_party_id は訂正対象の元の事実と同一でなければなりません")
                if target["terms_version_id"] is not None \
                        and values.get("terms_version_id") != target["terms_version_id"]:
                    invalid("CORRECTION の terms_version_id は訂正対象の元の事実と同一でなければなりません")
                # S3-R1-01: a correction expresses corrected content; it
                # may not re-date the original fact.  An omitted fact
                # date inherits the target's (the identity is the
                # target's), an explicit different one is rejected.
                if target["original_fact_date"] is not None:
                    if (effective_fact_date is not None
                            and _as_date(target["original_fact_date"]) != effective_fact_date):
                        invalid("CORRECTION で元の事実日を変更することはできません")
                    effective_fact_date = _as_date(target["original_fact_date"])
            get(db, "parties", values["owner_party_id"])
            terms = (get(db, "contract_terms_versions", values["terms_version_id"])
                     if values.get("terms_version_id") is not None else None)
            if terms is not None and terms["contract_id"] != contract["id"]:
                invalid("terms_version_id が management_contract_id と一致しません")

            event_ref = target["source_event_ref"] if target is not None else values["source_event_ref"]
            event_match = re.fullmatch(r"CONCL:([1-9][0-9]{0,18})", event_ref)
            event_date = orig_fact_date
            trusted_event_date = None
            if event_match is not None:
                event = get(db, "conclusion_events", int(event_match[1]))
                if (event["contract_id"] != contract["id"]
                        or event["terms_version_id"] != values.get("terms_version_id")):
                    invalid("source_event_ref が management_contract_id / terms_version_id と一致しません")
                trusted_event_date = _event_fact_date(_ce_fact(event), event["fact_precision"])
                if event_date is not None and event_date != trusted_event_date:
                    invalid("original_fact_date が source_event_ref の事実日と一致しません")
                event_date = trusted_event_date
            if (kind == "CORRECTION" and target is not None
                    and target["original_fact_date"] is None
                    and effective_fact_date is not None):
                # S3-R3-01 (R4, N01): a fact date that was UNKNOWN may
                # be concretized only on proof of CORRESPONDENCE with
                # the target fact itself -- never merely because the
                # caller typed a date, and never by citing ANOTHER
                # event of the same contract (an INITIAL event does
                # not prove a CHANGE fact, even when the dates happen
                # to agree).  The lawful bases are exactly: (a) the
                # conclusion event the target fact itself is bound to,
                # whose trusted date equals the claimed date; or (b)
                # a VERIFIED source confirmation bound to that same
                # event and that exact date.
                target_event_id = (
                    int(event_match[1]) if event_match is not None
                    else None)
                basis_ok = (
                    trusted_event_date is not None
                    and effective_fact_date == trusted_event_date)
                if not basis_ok and target_event_id is not None \
                        and terms is not None:
                    candidate = _statutory_sources_from_snapshot(
                        _parse_json(terms["terms_snapshot"], {})).get(
                        "source_confirmation_candidate")
                    if candidate is not None:
                        verified = _verify_source_confirmation(
                            db, contract["id"], terms, candidate)
                        if (verified is not None
                                and verified.get("event_id")
                                == target_event_id
                                and verified.get("fact")
                                == "\u7de0\u7d50\u5e74\u6708\u65e5"
                                and verified.get("value")
                                == effective_fact_date.isoformat()):
                            basis_ok = True
                cev = re.fullmatch(
                    r"CONCL:([1-9][0-9]{0,18})",
                    values.get("correction_event_ref") or "")
                if cev is not None and target_event_id is not None \
                        and int(cev[1]) != target_event_id:
                    # A citation of a different event is an explicit
                    # correspondence failure, not an alternative basis.
                    basis_ok = False
                if not basis_ok:
                    invalid("未知だった事実日を具体化するには、訂正対象の事実自体に結び付いた締結イベントまたは検証可能な確認による根拠が必要です")
            today = _today_jst()
            if terms is not None and not _terms_cover_date(terms, event_date or today):
                invalid("terms_version_id の適用期間に事実日が含まれていません")
            if terms is not None and not _terms_cover_date(terms, today) and trusted_event_date is None:
                invalid("現行と異なる terms_version_id には契約締結事実が必要です")
            if terms is not None:
                snapshot = _parse_json(terms["terms_snapshot"], {})
                owner = snapshot.get("owner_party_id") if isinstance(snapshot, dict) else None
                if not _is_int(owner) or owner != values["owner_party_id"]:
                    invalid("owner_party_id が契約条件版の所有者と一致しません")
            if values["owner_party_id"] != contract["owner_party_id"] and (
                terms is None or trusted_event_date is None
                or terms["effective_to"] is None or _as_date(terms["effective_to"]) > today
            ):
                invalid("owner_party_id の履歴には契約締結事実と terms_version_id が必要です")

            correction_seq = None

            if kind in ("ORIGINAL", "CHANGE"):
                # COV03-M03: for ORIGINAL/CHANGE the recorded attribution IS
                # the origin attribution; an explicitly contradicting pair
                # is rejected instead of silently overriding one side.
                if (
                    values.get("recorded_branch_id") is not None
                    and values.get("origin_branch_id") is not None
                    and values["recorded_branch_id"] != values["origin_branch_id"]
                ) or (
                    values.get("recorded_fiscal_year") is not None
                    and values.get("origin_fiscal_year") is not None
                    and values["recorded_fiscal_year"] != values["origin_fiscal_year"]
                ):
                    invalid("ORIGINAL/CHANGE では recorded と origin の帰属を矛盾なく指定してください")
                origin_branch_id = (
                    values.get("origin_branch_id")
                    if values.get("origin_branch_id") is not None
                    else values.get("recorded_branch_id")
                )
                origin_fy = (
                    values.get("origin_fiscal_year")
                    if values.get("origin_fiscal_year") is not None
                    else values.get("recorded_fiscal_year")
                )
                if not _is_int(origin_branch_id) or not _is_int(origin_fy):
                    invalid("origin_branch_id と origin_fiscal_year が必要です")
                recorded_branch_id = origin_branch_id
                recorded_fy = origin_fy
            elif kind == "CORRECTION":
                origin_branch_id, origin_fy = target["origin_branch_id"], target["origin_fiscal_year"]
                if (values.get("origin_branch_id") not in (None, origin_branch_id)
                        or values.get("origin_fiscal_year") not in (None, origin_fy)):
                    invalid("訂正の origin_branch_id / origin_fiscal_year が元の記載と一致しません")
                recorded_branch_id = (
                    values.get("recorded_branch_id")
                    if values.get("recorded_branch_id") is not None
                    else origin_branch_id
                )
                if values.get("recorded_fiscal_year") is not None:
                    recorded_fy = values["recorded_fiscal_year"]
                else:
                    open_fy = db.execute(
                        """SELECT fiscal_year FROM fiscal_years
                           WHERE tenant_id=? AND start_date<=? AND end_date>=?
                           ORDER BY fiscal_year DESC LIMIT 1""",
                        (TENANT_ID, today, today),
                    ).fetchone()
                    if open_fy is None:
                        invalid("現在日を含むオープンな事業年度が登録されていません")
                    recorded_fy = int(open_fy["fiscal_year"])
            else:  # SUPPLEMENT
                origin_branch_id = (
                    values.get("origin_branch_id")
                    if values.get("origin_branch_id") is not None
                    else values.get("recorded_branch_id")
                )
                if not _is_int(origin_branch_id):
                    invalid("SUPPLEMENT には origin_branch_id が必要です")
                if values.get("origin_fiscal_year") is not None:
                    origin_fy = values["origin_fiscal_year"]
                else:
                    orig_fy_row = db.execute(
                        """SELECT fiscal_year FROM fiscal_years
                           WHERE tenant_id=? AND start_date<=? AND end_date>=?
                           LIMIT 1""",
                        (TENANT_ID, orig_fact_date, orig_fact_date),
                    ).fetchone()
                    if orig_fy_row is None:
                        invalid("original_fact_date に該当する事業年度が見つかりません")
                    origin_fy = int(orig_fy_row["fiscal_year"])
                recorded_branch_id = (
                    values.get("recorded_branch_id")
                    if values.get("recorded_branch_id") is not None
                    else origin_branch_id
                )
                if values.get("recorded_fiscal_year") is not None:
                    recorded_fy = values["recorded_fiscal_year"]
                else:
                    open_fy = db.execute(
                        """SELECT fiscal_year FROM fiscal_years
                           WHERE tenant_id=? AND start_date<=? AND end_date>=?
                           ORDER BY fiscal_year DESC LIMIT 1""",
                        (TENANT_ID, today, today),
                    ).fetchone()
                    if open_fy is None:
                        invalid("現在日を含むオープンな事業年度が登録されていません")
                    recorded_fy = int(open_fy["fiscal_year"])

            locations = dict(origin_branch_id=origin_branch_id, origin_fiscal_year=origin_fy,
                             recorded_branch_id=recorded_branch_id, recorded_fiscal_year=recorded_fy)
            if not all(_is_int(value) for value in locations.values()):
                invalid("支店 ID と事業年度は整数で指定してください")
            # STAGE0-M22 + S3-R2-04: the branches common lock shared by
            # registration, carryover, prepare and close was ALREADY
            # taken at the head of this operation, before the contract
            # and correction-target row locks (unified lock order).
            # Without it, a registration whose closure SELECT finds no
            # closure row holds no lock in common with prepare/close
            # (READ COMMITTED) and can commit into a year that was
            # closed in between, outside the closed set.  Re-locking the
            # same rows here would be a no-op; the origin/recorded pair
            # derived below is asserted to be the pair locked above.
            _unlocked_derived = (
                {origin_branch_id, recorded_branch_id}
                - {b for b in (_origin_b, _recorded_b) if _is_int(b)})
            if _unlocked_derived:
                # S3-R3-04 lock-order residual: the derived pair MUST
                # be a subset of the pair locked at the head of this
                # operation.  The R3 candidate locked any extra branch
                # HERE -- after the contract and correction-target rows
                # were already held -- which would reintroduce exactly
                # the reversed lock order the unification removed if
                # the branch ever became reachable.  A derivation
                # mismatch is therefore a hard rejection instead: the
                # exception rolls the whole transaction back, so the
                # failure is safe (no partial write) and no branches
                # lock is ever taken late.  By the derivations above
                # (ORIGINAL/CHANGE: recorded == origin; CORRECTION:
                # origin is the locked target's immutable origin and
                # recorded is the caller value already locked at the
                # head; SUPPLEMENT: the same caller pair) this set is
                # empty on every current path.
                conflict("帰属支店の派生が共通ロック済み集合と一致しません。再読み込みしてください")
            # COV03-M04: the origin fiscal year must exist and must be the
            # fiscal year that actually contains the fact date (trusted
            # conclusion-event date, or the declared original fact date).
            origin_fy_row = db.execute(
                "SELECT id FROM fiscal_years WHERE tenant_id=? AND fiscal_year=?",
                (TENANT_ID, origin_fy),
            ).fetchone()
            if origin_fy_row is None:
                invalid(f"原帰属の事業年度 {origin_fy} が登録されていません")
            if event_date is not None:
                fact_fy_row = db.execute(
                    """SELECT fiscal_year FROM fiscal_years
                       WHERE tenant_id=? AND start_date<=? AND end_date>=?
                       LIMIT 1""",
                    (TENANT_ID, event_date, event_date),
                ).fetchone()
                if fact_fy_row is None:
                    invalid("事実日に該当する事業年度が登録されていません")
                if int(fact_fy_row["fiscal_year"]) != origin_fy:
                    invalid("origin_fiscal_year が事実日の属する事業年度と一致しません")
            if kind in ("ORIGINAL", "CHANGE"):
                early_dup = db.execute(
                    """SELECT * FROM statutory_book_entries
                       WHERE tenant_id=? AND source_event_ref=?
                         AND entry_kind=? FOR UPDATE""",
                    (TENANT_ID, values["source_event_ref"], kind),
                ).fetchone()
                if early_dup is not None:
                    if not (
                        early_dup["management_contract_id"] == values["management_contract_id"]
                        and _book_entry_matches(
                            early_dup, values, effective_fact_date)
                        and all(early_dup[key] == value
                                for key, value in locations.items())
                    ):
                        conflict("source_event_ref の登録済み帳簿内容が一致しません")
                    return _book_entry_view(early_dup)
            if protected and not confirm:
                _appr_values = {key: value for key, value in values.items()
                                if value is not None}
                _appr_ref = canonical_sha256(dict(_appr_values, **locations))
                if not _executive_fact(
                        db, "g104.book_entries.confirm",
                        "management_contracts", contract["id"], _appr_ref,
                        other_than=actor.user_id):
                    invalid("CORRECTION / SUPPLEMENT の内容に対する別の役員確認が必要です")
            # STAGE0-M21 (M21-D5, registration line of defence) +
            # S3-R1-11: the six statutory items are validated against
            # the actual authoritative sources (entrustor, terms
            # version, housing).  The ordinary registration path NEVER
            # carries the historical UNKNOWN exception: a caller-chosen
            # HISTORICAL:/CARRYOVER:/MIGRATION: prefix is not a
            # historical-inheritance context.
            # S3-R3-03 item 6 (X-4): registration judges the fact
            # AS OF THE FACT DATE (the bound event's trusted date, or
            # the corrected target's fact date, or the declared
            # original fact date) -- the same time semantics closure
            # revalidation applies to the stored row.  "Today" is
            # only the fallback for a fact with no date at all.
            sources = _book_sources(
                db, contract["id"], terms, values["owner_party_id"],
                as_of=event_date or effective_fact_date or today,
                fact_moment=(_event_fact_moment(_ce_fact(event), event["fact_precision"])
                    if event_match is not None else None))
            if event_match is not None:
                sources["concl_event_kind"] = event["event_kind"]
            # S3-R5-03 (R6, R6-N04; R5-M21-01): at registration the
            # historical-name strict check is driven by the
            # FACT-TIME semantics of the fact being written, not by
            # the correction target's inheritance qualification.
            # For a CORRECTION, the lineage root's trusted fact
            # date decides past-fact status, and the lineage root's
            # own stated record -- its trusted inheritance record
            # when one exists, else the root row's stated items --
            # is the historical-name basis the claim is verified
            # against; the party record's current name cannot
            # substitute for it.
            reg_past_fact = False
            if target is not None:
                reg_root = _book_row_root(db, target)
                reg_root_date = _book_row_trusted_fact_date(
                    db, reg_root)
                if reg_root_date is not None and reg_root_date < today:
                    reg_past_fact = True
                    # S3-R6-02 (R7, R7-N05/N06; R6-M21-01-B):
                    # the lineage basis is no longer the root
                    # row's self-statement taken directly -- the
                    # shared rule returns the root's name only
                    # when that name is itself proven by the
                    # independent-row source set (document /
                    # confirmation / event record / trusted
                    # inheritance / point-in-time party record).
                    reg_name = _verified_lineage_owner_name(
                        db, reg_root)
                    if reg_name is not None:
                        sources["lineage_owner_name"] = reg_name
            # S3-R5-03 (R6, R6-N07; R5-M21-03): a SUPPLEMENT that
            # discharges a carryover fact of its recorded year, with
            # the target-year boundary as its fact date, is judged
            # by the same boundary semantics as carryover
            # generation and closure revalidation.
            reg_boundary = False
            carry_reg = re.fullmatch(
                r"CARRYOVER:([1-9][0-9]*):([1-9][0-9]*)",
                values.get("source_event_ref") or "")
            if carry_reg is not None \
                    and int(carry_reg[1]) == int(
                        values["management_contract_id"]) \
                    and int(carry_reg[2]) == recorded_fy \
                    and effective_fact_date is not None:
                fy_reg = db.execute(
                    "SELECT start_date FROM fiscal_years "
                    "WHERE tenant_id=? AND fiscal_year=?",
                    (TENANT_ID, recorded_fy),
                ).fetchone()
                if fy_reg is not None and effective_fact_date == \
                        _as_date(fy_reg["start_date"]):
                    reg_boundary = True
            problems = _statutory_items_problems(
                values["statutory_items"],
                target is not None
                and _book_historical_trusted(db, target),
                sources, fact_date=trusted_event_date,
                boundary_current=reg_boundary,
                past_fact=reg_past_fact)
            if problems:
                invalid(
                    "法定帳簿の記載事項が不完全です: " + ", ".join(problems))
            if protected:
                approval_values = {key: value for key, value in values.items() if value is not None}
                approval_ref = canonical_sha256(dict(approval_values, **locations))
                approval_action = "g104.book_entries.confirm"
                if confirm:
                    audit104(db, actor, approval_action, "management_contracts",
                             contract["id"], ref=approval_ref)
                    return {"confirmed_by": actor.user_id, "confirmation_hash": approval_ref}
                if not _executive_fact(db, approval_action, "management_contracts",
                                       contract["id"], approval_ref, other_than=actor.user_id):
                    invalid("CORRECTION / SUPPLEMENT の内容に対する別の役員確認が必要です")

            existing_dup = db.execute(
                """SELECT * FROM statutory_book_entries
                   WHERE tenant_id=? AND source_event_ref=? AND entry_kind=?
                   FOR UPDATE""",
                (TENANT_ID, values["source_event_ref"], kind),
            ).fetchone()
            if existing_dup is not None:
                # COV03-M09: idempotency compares the complete fact
                # identity AND the actual content for every entry kind;
                # any divergence is an explicit conflict, never a silent
                # return of the previously stored row.
                if not (
                    existing_dup["management_contract_id"] == values["management_contract_id"]
                    and _book_entry_matches(existing_dup, values, effective_fact_date)
                    and all(existing_dup[key] == value for key, value in locations.items())
                ):
                    conflict("source_event_ref の登録済み帳簿内容が一致しません")
                return _book_entry_view(existing_dup)
            if values.get("correction_event_ref") is not None:
                dup_corr = db.execute(
                    """SELECT id FROM statutory_book_entries
                       WHERE tenant_id=? AND correction_event_ref=? FOR UPDATE""",
                    (TENANT_ID, values["correction_event_ref"]),
                ).fetchone()
                if dup_corr is not None:
                    conflict("correction_event_ref は登録済みです")

            if target is not None:
                max_seq = db.execute(
                    """SELECT COALESCE(MAX(correction_seq), 0) AS m
                       FROM statutory_book_entries
                       WHERE tenant_id=? AND corrects_entry_id=? FOR UPDATE""",
                    (TENANT_ID, target["id"]),
                ).fetchone()["m"]
                correction_seq = int(max_seq) + 1

            get(db, "branches", origin_branch_id)
            get(db, "branches", recorded_branch_id)
            fy_rec = db.execute(
                "SELECT * FROM fiscal_years WHERE tenant_id=? AND fiscal_year=?",
                (TENANT_ID, recorded_fy),
            ).fetchone()
            if fy_rec is None:
                invalid(f"事業年度 {recorded_fy} が登録されていません")

            closure = db.execute(
                """SELECT * FROM statutory_book_closures
                   WHERE tenant_id=? AND branch_id=? AND fiscal_year=? FOR UPDATE""",
                (TENANT_ID, recorded_branch_id, recorded_fy),
            ).fetchone()
            if closure is not None and closure["status"] == "CLOSED":
                reject_audit(
                    actor, "g104.book_entries.rejected",
                    "statutory_book_closures", closure["id"],
                    f"支店 {recorded_branch_id}・年度 {recorded_fy} は既に確定（CLOSED）されています",
                )
                conflict("対象支店・年度の法定帳簿は既に確定（CLOSED）されているため登録できません")
            if (closure is not None and closure["status"] == "PREPARED"
                    and kind in ("ORIGINAL", "CHANGE")):
                # S3-R1-05 (frozen specification): after PREPARED,
                # ordinary registration is frozen.  Restoring it is
                # only possible through a lawful closure state
                # transition, never implicitly.  SUPPLEMENT / CORRECTION
                # remain available as the gap-discharge path.
                reject_audit(
                    actor, "g104.book_entries.rejected",
                    "statutory_book_closures", closure["id"],
                    f"支店 {recorded_branch_id}・年度 {recorded_fy} は閉鎖準備中（PREPARED）のため通常登録は凍結されています",
                )
                conflict("対象支店・年度の法定帳簿は閉鎖準備中（PREPARED）のため通常登録（ORIGINAL/CHANGE）は凍結されています")

            if kind in ("ORIGINAL", "CHANGE") and _as_date(fy_rec["end_date"]) < today:
                reject_audit(
                    actor, "g104.book_entries.rejected",
                    "statutory_book_entries", None,
                    f"年度 {recorded_fy} は終了済みのため ORIGINAL/CHANGE 登録不可",
                )
                invalid(
                    f"事業年度 {recorded_fy} は終了日（{fy_rec['end_date']}）を過ぎているため "
                    "ORIGINAL/CHANGE は登録できません。当年度の SUPPLEMENT または CORRECTION を使用してください"
                )

            origin_fy_rec = db.execute(
                "SELECT * FROM fiscal_years WHERE tenant_id=? AND fiscal_year=?",
                (TENANT_ID, origin_fy),
            ).fetchone()
            if (kind in ("CORRECTION", "SUPPLEMENT")
                    and values.get("recorded_fiscal_year") is not None
                    and _as_date(fy_rec["start_date"]) > today
                    and origin_fy_rec is not None
                    and _as_date(origin_fy_rec["start_date"]) <= today):
                # S3-R3-01 (R4, N02) + S3-R4-01-A (R5, R5-N01): a
                # CORRECTION / SUPPLEMENT whose origin year has begun
                # (already ended OR the current open year) may be
                # recorded only in the current open year or in its
                # origin year's lawful PREPARED gap window -- never
                # directly in a future year, which would sever the
                # entry from both the fact's year and the recording
                # act's year.  The R4 form of this guard required the
                # origin year to have ENDED, so a fact of the current
                # open year could still be recorded straight into a
                # future year; that path is now closed as well.
                reject_audit(
                    actor, "g104.book_entries.rejected",
                    "statutory_book_entries", None,
                    f"年度 {recorded_fy} は未開始のため CORRECTION/SUPPLEMENT の直接指定不可",
                )
                invalid(
                    f"事業年度 {recorded_fy} は開始日（{fy_rec['start_date']}）前のため "
                    "CORRECTION/SUPPLEMENT をその年度へ直接記録できません")
            if (kind in ("CORRECTION", "SUPPLEMENT")
                    and values.get("recorded_fiscal_year") is not None
                    and _as_date(fy_rec["end_date"]) < today
                    and closure is not None
                    and closure["status"] == "PREPARED"):
                # S3-R3-01 (R4, N02): PREPARED status alone is NOT a
                # lawful gap-discharge window.  The entry must bind
                # to an ACTUAL gap disposition of this branch x year
                # for the very fact it corrects / supplements
                # (ENTRY:<target> for a correction; the contract /
                # event / carryover fact for a supplement).
                # S3-R4-01-B (R5, R5-N02/N03): the gap must be the
                # REAL target gap of THIS recorded branch x year.
                # Only refs that verifiably denote the very fact this
                # entry discharges are admissible: ENTRY:<target> for
                # a correction; for a supplement, its own CONCL fact
                # (event of this contract, dated inside the recorded
                # year -- or its event-level UNKNOWN form), its own
                # CARRYOVER fact of the recorded year, or the CONTRACT
                # fact of a contract that began inside the recorded
                # year.  Other years' gaps, other categories' gaps
                # and already-completed gaps authorize nothing.
                gap_refs = set()
                if kind == "CORRECTION" and target is not None:
                    gap_refs.add(f"ENTRY:{int(target['id'])}")
                elif kind == "SUPPLEMENT":
                    cid = int(values["management_contract_id"])
                    own_ref = values.get("source_event_ref") or ""
                    concl_m = re.fullmatch(r"CONCL:([1-9][0-9]*)", own_ref)
                    carry_m = re.fullmatch(
                        r"CARRYOVER:([1-9][0-9]*):([1-9][0-9]*)", own_ref)
                    if concl_m is not None:
                        ev = db.execute(
                            "SELECT * FROM conclusion_events "
                            "WHERE tenant_id=? AND id=?",
                            (TENANT_ID, int(concl_m[1])),
                        ).fetchone()
                        if ev is not None and int(ev["contract_id"]) == cid:
                            ev_date = _event_fact_date(_ce_fact(ev), ev["fact_precision"])
                            if ev_date is None:
                                gap_refs.add(
                                    f"CONCL-UNKNOWN:{cid}:{concl_m[1]}")
                            elif (_as_date(fy_rec["start_date"]) <= ev_date
                                    <= _as_date(fy_rec["end_date"])):
                                gap_refs.add(own_ref)
                    elif carry_m is not None:
                        if (int(carry_m[1]) == cid
                                and int(carry_m[2]) == recorded_fy):
                            gap_refs.add(own_ref)
                    if own_ref == f"CONTRACT:{cid}":
                        # S3-R5-01 (R6, R6-N01; COV03-M04 residual
                        # R5-01-A): the CONTRACT ref is admissible
                        # ONLY when this supplement's own fact IS the
                        # initial contract fact -- its own ref denotes
                        # that very fact and its fact date is the
                        # contract start date inside the recorded
                        # year.  The former unconditional add (whenever
                        # the contract began inside the recorded year)
                        # lent the same contract's CONTRACT gap to
                        # unrelated CONCL / CARRYOVER supplements as a
                        # spare authorization; the candidate gap set
                        # now contains only gaps whose category AND
                        # identity correspond to the fact being
                        # written.
                        c_start = _as_date(contract["start_date"])
                        if (effective_fact_date is not None
                                and effective_fact_date == c_start
                                and _as_date(fy_rec["start_date"])
                                <= c_start
                                <= _as_date(fy_rec["end_date"])):
                            gap_refs.add(own_ref)
                    elif concl_m is None and carry_m is None \
                            and not re.fullmatch(
                                r"CONTRACT:[1-9][0-9]*", own_ref) \
                            and not own_ref.startswith(
                                ("HISTORICAL:", "MIGRATION:")):
                        # S3-R5-01 identity completion (R6; same
                        # fact-identity standard as
                        # _entry_denotes_initial_contract_fact): a
                        # supplement that denotes NO other fact --
                        # no conclusion-event ref, no carryover ref,
                        # no other contract's ref, no historical /
                        # migration provenance claim -- written for a
                        # contract that has NO conclusion events at
                        # all denotes the initial contract fact,
                        # which is that contract's only recordable
                        # fact (the M22 T01 / S3C-M07 lawful shape).
                        # As soon as the contract HAS events, or the
                        # supplement denotes one of them, the
                        # CONTRACT gap authorizes nothing here.
                        ev_count = db.execute(
                            "SELECT COUNT(*) AS n FROM conclusion_events "
                            "WHERE tenant_id=? AND contract_id=?",
                            (TENANT_ID, cid),
                        ).fetchone()
                        c_start = _as_date(contract["start_date"])
                        if int(ev_count["n"]) == 0 and (
                                _as_date(fy_rec["start_date"]) <= c_start
                                <= _as_date(fy_rec["end_date"])):
                            gap_refs.add(f"CONTRACT:{cid}")
                gap_hit = None
                if gap_refs:
                    gap_hit = db.execute(
                        """SELECT 1 FROM closure_gap_dispositions
                           WHERE tenant_id=?
                             AND branch_id=? AND fiscal_year=?
                             AND fact_ref IN ({})
                             AND disposition_status='PENDING_SUPPLEMENT'
                           LIMIT 1""".format(
                            ", ".join("?" for _ in gap_refs)),
                        (TENANT_ID, recorded_branch_id, recorded_fy,
                         *sorted(gap_refs)),
                    ).fetchone()
                if gap_hit is None:
                    reject_audit(
                        actor, "g104.book_entries.rejected",
                        "statutory_book_entries", None,
                        f"年度 {recorded_fy} の PREPARED は実際の欠落処置に結び付かないため補記・訂正不可",
                    )
                    invalid(
                        "PREPARED 状態だけでは欠落補記ウィンドウは成立しません。"
                        "対象支店・年度に、その事実自体に対する実際の欠落処置"
                        "（gap disposition）が必要です")
            if (kind in ("CORRECTION", "SUPPLEMENT")
                    and values.get("recorded_fiscal_year") is not None
                    and _as_date(fy_rec["end_date"]) < today
                    and not (closure is not None
                             and closure["status"] == "PREPARED")):
                # S3-R2-01 residual 2: the recorded fiscal year of a
                # CORRECTION / SUPPLEMENT is the year the correcting /
                # supplementing ACT occurs, distinct from the original
                # fact's origin year.  It may not be freely chosen to
                # bypass period limits: an already-ended year accepts
                # such entries ONLY inside its lawful gap-discharge
                # window -- while that branch x year's closure is
                # PREPARED.  Otherwise the entry is recorded in the
                # currently open fiscal year (the default derivation).
                reject_audit(
                    actor, "g104.book_entries.rejected",
                    "statutory_book_entries", None,
                    f"年度 {recorded_fy} は終了済みのため CORRECTION/SUPPLEMENT の直接指定不可",
                )
                invalid(
                    f"事業年度 {recorded_fy} は終了日（{fy_rec['end_date']}）を過ぎているため "
                    "CORRECTION/SUPPLEMENT をその年度へ直接記録できません。"
                    "記録年度は当年度（オープンな事業年度）とするか、対象支店・年度の閉鎖が "
                    "PREPARED の欠落補記ウィンドウ内でのみ指定できます"
                )

            row_id = insert(db, actor, "statutory_book_entries", dict(
                recorded_branch_id=recorded_branch_id,
                recorded_fiscal_year=recorded_fy,
                origin_branch_id=origin_branch_id,
                origin_fiscal_year=origin_fy,
                entry_kind=kind,
                management_contract_id=values["management_contract_id"],
                owner_party_id=values["owner_party_id"],
                statutory_items=canonical_json(values["statutory_items"]),
                source_event_ref=values["source_event_ref"],
                terms_version_id=values.get("terms_version_id"),
                corrects_entry_id=values.get("corrects_entry_id"),
                supplement_kind=values.get("supplement_kind"),
                correction_reason=values.get("correction_reason"),
                correction_event_ref=values.get("correction_event_ref"),
                correction_seq=correction_seq,
                original_fact_date=effective_fact_date,
                recorded_by=actor.user_id,
            ))
            audit104(
                db, actor, "g104.book_entries.create",
                "statutory_book_entries", row_id,
                ref=f"{kind}:{recorded_branch_id}:{recorded_fy}",
                note=f"confirmation_hash={approval_ref}" if protected else None,
            )
            return _book_entry_view(get(db, "statutory_book_entries", row_id))

        return write(operation)

    @router.get("/book-entries", dependencies=[Depends(g104_read)])
    def list_book_entries(branch_id: Optional[int] = None,
                          fiscal_year: Optional[int] = None,
                          management_contract_id: Optional[int] = None,
                          contract_id: Optional[int] = None,
                          include_origin_view: bool = False):
        target_contract = (
            management_contract_id
            if management_contract_id is not None else contract_id
        )
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if include_origin_view and branch_id is not None and fiscal_year is not None:
            # COV03-M10: branch and fiscal year are matched as a pair
            # within ONE attribution dimension (recorded pair OR origin
            # pair); splicing the recorded branch with the origin year
            # (or vice versa) must not produce a match.
            clauses.append(
                "((recorded_branch_id=? AND recorded_fiscal_year=?)"
                " OR (origin_branch_id=? AND origin_fiscal_year=?))")
            args.extend([branch_id, fiscal_year, branch_id, fiscal_year])
        else:
            if branch_id is not None:
                if include_origin_view:
                    clauses.append("(recorded_branch_id=? OR origin_branch_id=?)")
                    args.extend([branch_id, branch_id])
                else:
                    clauses.append("recorded_branch_id=?")
                    args.append(branch_id)
            if fiscal_year is not None:
                if include_origin_view:
                    clauses.append("(recorded_fiscal_year=? OR origin_fiscal_year=?)")
                    args.extend([fiscal_year, fiscal_year])
                else:
                    clauses.append("recorded_fiscal_year=?")
                    args.append(fiscal_year)
        if target_contract is not None:
            clauses.append("management_contract_id=?")
            args.append(target_contract)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM statutory_book_entries
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [_book_entry_view(r) for r in rows]

    @router.post("/book/carryover")
    def carryover_book_entries(payload: dict, actor=Depends(hq_finance)):
        values = body_of(
            payload, ("fiscal_year", "branch_id"),
            required=("fiscal_year", "branch_id"),
        )
        if not _is_int(values["fiscal_year"]) or not _is_int(values["branch_id"]):
            invalid("fiscal_year と branch_id は整数で指定してください")
        fy_num = values["fiscal_year"]
        branch_id = values["branch_id"]

        def operation(db):
            # STAGE0-M22 common lock (see _write_book_entry).
            get(db, "branches", branch_id, lock=True)
            fy = db.execute(
                "SELECT * FROM fiscal_years WHERE tenant_id=? AND fiscal_year=?",
                (TENANT_ID, fy_num),
            ).fetchone()
            if fy is None:
                invalid(f"事業年度 {fy_num} が登録されていません")
            closure = db.execute(
                """SELECT * FROM statutory_book_closures
                   WHERE tenant_id=? AND branch_id=? AND fiscal_year=? FOR UPDATE""",
                (TENANT_ID, branch_id, fy_num),
            ).fetchone()
            if closure is not None and closure["status"] == "CLOSED":
                conflict("対象支店・年度の法定帳簿は既に確定（CLOSED）されています")
            if closure is not None and closure["status"] == "PREPARED":
                # S3-R1-05: carryover is ordinary registration; PREPARED
                # freezes it like ORIGINAL/CHANGE.
                conflict("対象支店・年度の法定帳簿は閉鎖準備中（PREPARED）のため結転登録は凍結されています")

            prev_fy_row = db.execute(
                """SELECT fiscal_year FROM fiscal_years
                   WHERE tenant_id=? AND start_date<?
                   ORDER BY start_date DESC LIMIT 1""",
                (TENANT_ID, fy["start_date"]),
            ).fetchone()
            prev_fy = int(prev_fy_row["fiscal_year"]) if prev_fy_row else fy_num - 1

            prev_entries = db.execute(
                """SELECT e.*, mc.owner_party_id AS mc_owner_party_id,
                          mc.status AS mc_status
                   FROM statutory_book_entries e
                   JOIN management_contracts mc
                     ON mc.tenant_id=e.tenant_id AND mc.id=e.management_contract_id
                   WHERE e.tenant_id=?
                     AND ((e.origin_branch_id=? AND e.origin_fiscal_year=?)
                          OR (e.recorded_branch_id=? AND e.recorded_fiscal_year=?))
                   ORDER BY e.management_contract_id, e.id DESC""",
                (TENANT_ID, branch_id, prev_fy, branch_id, prev_fy),
            ).fetchall()

            latest_by_contract = {}
            for row in prev_entries:
                cid = int(row["management_contract_id"])
                if cid not in latest_by_contract:
                    latest_by_contract[cid] = row

            boundary = _as_date(fy["start_date"])
            created = []
            skipped = []
            for cid, prev_row in sorted(latest_by_contract.items()):
                if not _row_provenance_trusted(db, prev_row):
                    # S3-R3-03 (R4, N08): carryover is an inheritance
                    # operation, not a laundering operation -- a
                    # previous-year row with no specific provenance
                    # chain (raw insert, test-style record) is skipped
                    # and left to the gap mechanism, exactly like a
                    # predicate-failing contract.
                    skipped.append(cid)
                    continue
                # COV03-M08: carryover is derived from the contract and
                # terms facts effective at the TARGET year's start
                # boundary -- not from the contract's status today.
                contract = get(db, "management_contracts", cid)
                c_start = _as_date(contract["start_date"])
                c_end = _as_date(contract["end_date"])
                if c_start > boundary or (c_end is not None and c_end < boundary):
                    continue
                terms_rows = db.execute(
                    """SELECT * FROM contract_terms_versions
                       WHERE tenant_id=? AND contract_id=?
                       ORDER BY effective_from DESC, id DESC""",
                    (TENANT_ID, cid),
                ).fetchall()
                carry_terms_id = prev_row["terms_version_id"]
                carry_owner = prev_row["owner_party_id"]
                if terms_rows:
                    covering = None
                    for trow in terms_rows:
                        t_from = _as_date(trow["effective_from"])
                        t_to = _as_date(trow["effective_to"])
                        if t_from <= boundary and (t_to is None or boundary < t_to):
                            covering = trow
                            break
                    if covering is None:
                        # The contract has terms history but none of it
                        # is effective at the target boundary: there is
                        # no valid fact to carry into the target year.
                        continue
                    carry_terms_id = covering["id"]
                    snap = _parse_json(covering["terms_snapshot"], {})
                    snap_owner = snap.get("owner_party_id") if isinstance(snap, dict) else None
                    if _is_int(snap_owner):
                        carry_owner = snap_owner
                ref = f"CARRYOVER:{cid}:{fy_num}"
                existing = db.execute(
                    """SELECT * FROM statutory_book_entries
                       WHERE tenant_id=? AND source_event_ref=? AND entry_kind='ORIGINAL'
                       FOR UPDATE""",
                    (TENANT_ID, ref),
                ).fetchone()
                if existing is not None:
                    continue
                # S3-R1-04: the carried row's six statutory contents are
                # RE-DERIVED from the authoritative facts effective at
                # the target-year boundary (boundary terms version,
                # boundary entrustor, the contract's housing).  A field
                # may be inherited from the previous row only after the
                # shared M21 predicate confirms it is still valid
                # against those boundary sources; a field with no
                # complete source basis is not certified complete --
                # the contract is skipped here and its carryover fact
                # remains for the gap mechanism at closure.
                boundary_terms = None
                if terms_rows:
                    boundary_terms = covering
                elif prev_row["terms_version_id"] is not None:
                    boundary_terms = db.execute(
                        """SELECT * FROM contract_terms_versions
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, prev_row["terms_version_id"]),
                    ).fetchone()
                # S3-R2-03 item 7: housing sources are the unit
                # assignments effective AT THE TARGET-YEAR BOUNDARY.
                sources = _book_sources(
                    db, cid, boundary_terms, carry_owner, as_of=boundary)
                prev_items = _parse_json(prev_row["statutory_items"], {})
                if isinstance(prev_items, dict):
                    # The trusted previous row's own stated record is
                    # the inheritance basis for fields the boundary
                    # sources do not themselves prove.
                    sources["inheritance_items"] = prev_items
                derived = _parse_json(prev_row["statutory_items"], {})
                if not isinstance(derived, dict):
                    derived = {}
                derived = dict(derived)
                if sources.get("owner_name") is not None:
                    derived["委託者名"] = sources["owner_name"]
                if sources.get("fee_amount") is not None:
                    derived["報酬の額"] = sources["fee_amount"]
                if sources.get("business") is not None:
                    derived["受託業務内容"] = sources["business"]
                if sources.get("special") is not None:
                    derived["特約・参考事項"] = sources["special"]
                elif sources.get("special_none"):
                    # S3-R2-03 item 7: an explicit agreed-none fact in
                    # the boundary snapshot generates an explicit
                    # no-special-terms fact in the carried row; the
                    # previous row's special terms are NEVER inherited
                    # across a confirmed-none boundary.
                    derived["特約・参考事項"] = {"confirmed_none": True}
                if sources.get("concl_date") is not None:
                    derived["締結年月日"] = sources["concl_date"]
                if sources.get("housing_units"):
                    # Re-derive the housing content from the boundary
                    # unit set itself (building + unit identities).
                    derived["対象住宅"] = [
                        f"{u['building_name']} {u['unit_number']}号室"
                        for u in sources["housing_units"]
                    ]
                if _statutory_items_problems(derived, True, sources,
                                             boundary_current=True):
                    skipped.append(cid)
                    continue
                new_id = insert(db, actor, "statutory_book_entries", dict(
                    recorded_branch_id=branch_id,
                    recorded_fiscal_year=fy_num,
                    origin_branch_id=branch_id,
                    origin_fiscal_year=fy_num,
                    entry_kind="ORIGINAL",
                    management_contract_id=cid,
                    owner_party_id=carry_owner,
                    statutory_items=canonical_json(derived),
                    source_event_ref=ref,
                    terms_version_id=carry_terms_id,
                    # S3-R4-03-04 (R5, R5-N09): the carried row
                    # carries the target-year boundary as its fact
                    # date, so closure-side revalidation derives
                    # row_fact_date = the boundary and judges the
                    # SAME boundary housing set as generation --
                    # never the all-period set a None date reads.
                    original_fact_date=boundary,
                    recorded_by=actor.user_id,
                ))
                # S3-R4-03-03 (R5, R5-N08): per-row generation
                # binding -- this audit names the ACTUAL source row
                # this target row was generated from.  Verification
                # reads the binding back; a later previous-year
                # correction can never rebind the source.
                audit104(
                    db, actor, "g104.book.carryover",
                    "statutory_book_entries", new_id,
                    ref=ref,
                    note=f"source_entry_id={int(prev_row['id'])}",
                )
                created.append(_book_entry_view(get(db, "statutory_book_entries", new_id)))

            audit104(
                db, actor, "g104.book.carryover",
                "statutory_book_entries", None,
                ref=f"branch:{branch_id}:fy:{fy_num}:created={len(created)}",
            )
            return {
                "fiscal_year": fy_num,
                "branch_id": branch_id,
                "created_count": len(created),
                "skipped_count": len(skipped),
                "skipped_contract_ids": skipped,
                "entries": created,
            }

        return write(operation)

    @router.post("/book-closures/prepare", status_code=201)
    def prepare_book_closure(payload: dict, actor=Depends(hq_finance)):
        values = body_of(
            payload, ("branch_id", "fiscal_year"),
            required=("branch_id", "fiscal_year"),
        )
        if not _is_int(values["branch_id"]) or not _is_int(values["fiscal_year"]):
            invalid("branch_id と fiscal_year は整数で指定してください")

        def operation(db):
            # STAGE0-M22 common lock (see _write_book_entry).
            get(db, "branches", values["branch_id"], lock=True)
            fy = db.execute(
                "SELECT * FROM fiscal_years WHERE tenant_id=? AND fiscal_year=?",
                (TENANT_ID, values["fiscal_year"]),
            ).fetchone()
            if fy is None:
                invalid(f"事業年度 {values['fiscal_year']} が登録されていません")
            existing = db.execute(
                """SELECT * FROM statutory_book_closures
                   WHERE tenant_id=? AND branch_id=? AND fiscal_year=? FOR UPDATE""",
                (TENANT_ID, values["branch_id"], values["fiscal_year"]),
            ).fetchone()
            if existing is not None:
                return dict(existing)

            row_id = insert(db, actor, "statutory_book_closures", dict(
                branch_id=values["branch_id"],
                fiscal_year=values["fiscal_year"],
                status="PREPARED",
                prepared_by=actor.user_id,
                prepared_at=_now_utc(),
                closure_base_date=_as_date(fy["end_date"]),
                entry_count=0,
            ))
            audit104(
                db, actor, "g104.book_closures.prepare",
                "statutory_book_closures", row_id,
                ref=f"branch:{values['branch_id']}:fy:{values['fiscal_year']}",
            )
            return dict(get(db, "statutory_book_closures", row_id))

        return write(operation)

    @router.post("/book-closures/{closure_id}/close")
    def close_book_closure(closure_id: int,
                           payload: Optional[dict] = Body(default=None),
                           actor=Depends(executive)):
        publish = []

        def operation(db):
            # STAGE0-M22 common lock: the branch row is taken BEFORE the
            # closure row so the lock order matches registration (which
            # never holds the closure row while waiting for the branch).
            closure_peek = get(db, "statutory_book_closures", closure_id)
            get(db, "branches", int(closure_peek["branch_id"]), lock=True)
            closure = get(db, "statutory_book_closures", closure_id, lock=True)
            if closure["status"] == "CLOSED":
                return dict(closure)
            if int(closure["prepared_by"]) == int(actor.user_id):
                invalid("帳簿閉鎖の準備者（prepared_by）と確定者は同一人物ではいけません")

            branch_id = int(closure["branch_id"])
            fy_num = int(closure["fiscal_year"])
            fy = db.execute(
                "SELECT * FROM fiscal_years WHERE tenant_id=? AND fiscal_year=?",
                (TENANT_ID, fy_num),
            ).fetchone()
            if fy is None:
                invalid(f"事業年度 {fy_num} が登録されていません")
            # COV03-M06: a fiscal year is closed AT its year-end day
            # (規則38条3項). Preparation inside the year is allowed, but
            # a final closure must not extinguish the normal
            # registration rights of a year that has not ended yet.
            if _today_jst() <= _as_date(fy["end_date"]):
                reject_audit(
                    actor, "g104.book_closures.close_rejected",
                    "statutory_book_closures", closure_id,
                    f"事業年度 {fy_num} は未終了のため最終閉鎖不可",
                )
                invalid(
                    f"事業年度 {fy_num} は終了日（{fy['end_date']}）を過ぎていないため "
                    "最終閉鎖できません。年度内の準備（PREPARED）は可能です")

            recorded_entries = db.execute(
                """SELECT * FROM statutory_book_entries
                   WHERE tenant_id=? AND recorded_branch_id=? AND recorded_fiscal_year=?
                   ORDER BY id FOR UPDATE""",
                (TENANT_ID, branch_id, fy_num),
            ).fetchall()

            prev_fy_row = db.execute(
                """SELECT fiscal_year FROM fiscal_years
                   WHERE tenant_id=? AND start_date<?
                   ORDER BY start_date DESC LIMIT 1""",
                (TENANT_ID, fy["start_date"]),
            ).fetchone()
            prev_fy = int(prev_fy_row["fiscal_year"]) if prev_fy_row else fy_num - 1

            # S3-R1-02: the completeness set is built at recordable-
            # fact granularity (event identity + effective attribution
            # + terms facts), not compressed to contract ids: a book
            # row for a contract never covers that contract's OTHER
            # recordable facts.  The carryover side is judged at the
            # target-year boundary inside _expected_book_facts (the
            # same boundary semantics as COV03-M08), not by the
            # contract's current status.
            expected_facts, covered_facts = _expected_book_facts(
                db, branch_id, fy)
            disposed_refs = {
                r["fact_ref"]
                for r in db.execute(
                    """SELECT fact_ref FROM closure_gap_dispositions
                       WHERE tenant_id=? AND branch_id=? AND fiscal_year=?""",
                    (TENANT_ID, branch_id, fy_num),
                ).fetchall()
            }
            missing_facts = [
                ref for ref in sorted(expected_facts)
                if ref not in covered_facts and ref not in disposed_refs
            ]
            if missing_facts:
                reject_audit(
                    actor, "g104.book_closures.close_rejected",
                    "statutory_book_closures", closure_id,
                    f"未処理ギャップあり: {', '.join(missing_facts)}",
                )
                blocked([f"記載漏れ（disposition 未登録）があるため閉鎖できません: {', '.join(missing_facts)}"])

            # STAGE0-M21 (M21-D5, closure line of defence) +
            # S3-R1-11: every recorded row is re-validated against the
            # six statutory predicates WITH its authoritative sources
            # inside the closure transaction.  Stored historical facts
            # keep their historical-inheritance context here (the
            # registration path never grants it from a caller-chosen
            # prefix).  Historical incomplete rows do not pass
            # silently; they are handled through the existing
            # gap-disposition mechanism (fact_ref ENTRY:<entry_id>) or
            # block the closure.
            incomplete_refs = []
            for r in recorded_entries:
                row_terms = None
                if r["terms_version_id"] is not None:
                    row_terms = db.execute(
                        """SELECT * FROM contract_terms_versions
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, r["terms_version_id"]),
                    ).fetchone()
                # S3-R2-03 items 5+6: closure revalidation is the
                # SAME predicate with the SAME semantics and
                # parameters as registration -- trusted historical
                # qualification comes from provenance records, never
                # from the ref prefix, and the row's trusted fact date
                # is passed exactly as registration passes
                # trusted_event_date.
                row_fact_date = _book_row_trusted_fact_date(db, r)
                row_sources = _book_sources(
                    db, int(r["management_contract_id"]), row_terms,
                    int(r["owner_party_id"]), as_of=row_fact_date,
                    fact_moment=_book_row_trusted_fact_moment(db, r))
                _row_kind = _book_row_concl_event_kind(db, r)
                if _row_kind is not None:
                    row_sources["concl_event_kind"] = _row_kind
                # S3-R6-02 (R7, R7-N06; R6-M21-01-B): closure
                # revalidation applies the SAME shared historical-
                # name source rule as registration -- a name the
                # shared rule proves for the row's lineage root is
                # a source here exactly as it is there.
                if _book_row_past_fact(db, r):
                    _row_lineage_name = _verified_lineage_owner_name(
                        db, _book_row_root(db, r))
                    if _row_lineage_name is not None:
                        row_sources["lineage_owner_name"] = (
                            _row_lineage_name)
                if _book_historical_trusted(db, r):
                    inherited = _book_row_inheritance_items(db, r)
                    if inherited is not None:
                        row_sources["inheritance_items"] = inherited
                # S3-R5-03 (R6, R6-N04/N07; R5-M21-01/03): closure
                # revalidation judges each row by its FACT-TIME
                # semantics (past_fact) and, for carryover rows, by
                # the SAME boundary semantics generation used
                # (boundary_current) -- not by inheritance
                # qualification alone, and not by a different
                # semantics than the row was created under.
                if _statutory_items_problems(
                        _parse_json(r["statutory_items"]),
                        _book_historical_trusted(db, r),
                        row_sources,
                        fact_date=_book_row_trusted_event_date(db, r),
                        boundary_current=_book_row_boundary_context(
                            db, r),
                        past_fact=_book_row_past_fact(db, r)):
                    entry_ref = f"ENTRY:{int(r['id'])}"
                    if entry_ref not in disposed_refs:
                        incomplete_refs.append(entry_ref)
            if incomplete_refs:
                reject_audit(
                    actor, "g104.book_closures.close_rejected",
                    "statutory_book_closures", closure_id,
                    f"六項不完全な帳簿行あり: {', '.join(incomplete_refs)}",
                )
                blocked([f"法定帳簿の六項が不完全な行（disposition 未登録）があるため閉鎖できません: {', '.join(incomplete_refs)}"])

            export_rows = [_book_entry_view(r) for r in recorded_entries]
            export_file_id, export_hash = _store_json_export(
                db, actor, closure_id, branch_id, fy_num, export_rows, publish,
            )
            orig_rows = [
                r for r in recorded_entries if r["entry_kind"] in ("ORIGINAL", "CHANGE")
            ]
            orig_canonical = [
                [
                    int(r["id"]),
                    r["source_event_ref"],
                    r["entry_kind"],
                    _parse_json(r["statutory_items"]),
                ]
                for r in sorted(orig_rows, key=lambda x: int(x["id"]))
            ]
            original_set_hash = canonical_sha256(orig_canonical)
            base_date = _as_date(fy["end_date"])
            retention_until = _add_years_date(base_date, 5)

            update(db, actor, "statutory_book_closures", closure, dict(
                status="CLOSED",
                closed_by=actor.user_id,
                closed_at=_now_utc(),
                closure_base_date=base_date,
                original_set_hash=original_set_hash,
                export_file_id=export_file_id,
                export_hash=export_hash,
                entry_count=len(recorded_entries),
                retention_until=retention_until,
            ))
            audit104(
                db, actor, "g104.book_closures.close",
                "statutory_book_closures", closure_id, ref=export_hash,
            )
            return dict(get(db, "statutory_book_closures", closure_id))

        try:
            result = write(operation)
        except Exception:
            for tmp_path, _, _ in publish:
                Path(tmp_path).unlink(missing_ok=True)
            raise
        for entry in publish:
            _publish_g104_file(*entry)
        return result

    @router.get("/book-closures/{closure_id}", dependencies=[Depends(g104_read)])
    def get_book_closure(closure_id: int):
        with connect() as db:
            closure = get(db, "statutory_book_closures", closure_id)
            gaps = db.execute(
                """SELECT * FROM closure_gap_dispositions
                   WHERE tenant_id=? AND branch_id=? AND fiscal_year=?
                   ORDER BY id""",
                (TENANT_ID, closure["branch_id"], closure["fiscal_year"]),
            ).fetchall()
            open_gap_count = sum(
                1 for g in gaps if g["disposition_status"] == "PENDING_SUPPLEMENT"
            )
            out = dict(closure)
            out["closed"] = closure["status"] == "CLOSED"
            out["open_gap_count"] = open_gap_count
            out["gaps"] = [dict(g) for g in gaps]
            return out

    @router.post("/gap-dispositions", status_code=201)
    def create_gap_disposition(payload: dict, actor=Depends(hq_finance)):
        values = body_of(
            payload,
            ("closure_id", "branch_id", "fiscal_year", "fact_ref",
             "gap_reason", "supplement_plan"),
            required=("branch_id", "fiscal_year", "fact_ref", "gap_reason"),
        )
        if not _is_int(values["branch_id"]) or not _is_int(values["fiscal_year"]):
            invalid("branch_id と fiscal_year は整数で指定してください")
        if values.get("closure_id") is not None and not _is_int(values["closure_id"]):
            invalid("closure_id は整数で指定してください")
        _check_str(values["fact_ref"], "fact_ref", 191)
        _check_str(values["gap_reason"], "gap_reason", 10000)

        def operation(db):
            # S3-R1-05: gap operations share the closure common lock
            # discipline -- the branches row is locked FIRST, before
            # any closure/disposition state is read for a decision.
            get(db, "branches", values["branch_id"], lock=True)
            fy = db.execute(
                "SELECT * FROM fiscal_years WHERE tenant_id=? AND fiscal_year=?",
                (TENANT_ID, values["fiscal_year"]),
            ).fetchone()
            if fy is None:
                invalid(f"事業年度 {values['fiscal_year']} が登録されていません")
            # COV03-M11: gap facts of a CLOSED closure are frozen; no
            # new disposition may be created for a closed branch x year.
            pair_closure = db.execute(
                """SELECT * FROM statutory_book_closures
                   WHERE tenant_id=? AND branch_id=? AND fiscal_year=?
                   FOR UPDATE""",
                (TENANT_ID, values["branch_id"], values["fiscal_year"]),
            ).fetchone()
            if pair_closure is not None and pair_closure["status"] == "CLOSED":
                conflict("対象支店・年度の法定帳簿は既に確定（CLOSED）されているため欠落処置は登録できません")
            # S3-R1-03: a disposition binds to a concrete recordable
            # fact.  Only the strict fact_ref formats are recognized;
            # unknown or unparseable formats are rejected explicitly,
            # and the referenced fact must actually be missing and
            # belong to the target branch x year x contract.
            fact_ref = values["fact_ref"]
            contract_match = re.fullmatch(r"CONTRACT:([1-9][0-9]*)", fact_ref)
            concl_match = re.fullmatch(r"CONCL:([1-9][0-9]*)", fact_ref)
            unknown_match = re.fullmatch(
                r"CONCL-UNKNOWN:([1-9][0-9]*):([1-9][0-9]*)", fact_ref)
            carry_match = re.fullmatch(
                r"CARRYOVER:([1-9][0-9]*):([1-9][0-9]*)", fact_ref)
            entry_match = re.fullmatch(r"ENTRY:([1-9][0-9]*)", fact_ref)
            if contract_match is not None or concl_match is not None \
                    or unknown_match is not None \
                    or carry_match is not None:
                if carry_match is not None and \
                        int(carry_match[2]) != int(values["fiscal_year"]):
                    invalid("CARRYOVER fact_ref の年度が fiscal_year と一致しません")
                expected_facts, covered_facts = _expected_book_facts(
                    db, int(values["branch_id"]), fy)
                if fact_ref not in expected_facts:
                    invalid("fact_ref が対象支店・年度の記帳対象事実ではありません")
                if fact_ref in covered_facts:
                    invalid("fact_ref の事実は既に帳簿に記録されており欠落していません")
            elif entry_match is not None:
                entry = db.execute(
                    """SELECT * FROM statutory_book_entries
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, int(entry_match[1])),
                ).fetchone()
                if entry is None:
                    invalid("fact_ref の帳簿行が存在しません")
                if not (
                    (int(entry["recorded_branch_id"]) == int(values["branch_id"])
                     and int(entry["recorded_fiscal_year"]) == int(values["fiscal_year"]))
                    or (int(entry["origin_branch_id"]) == int(values["branch_id"])
                        and int(entry["origin_fiscal_year"]) == int(values["fiscal_year"]))
                ):
                    invalid("fact_ref の帳簿行が対象支店・年度に帰属していません")
                entry_terms = None
                if entry["terms_version_id"] is not None:
                    entry_terms = db.execute(
                        """SELECT * FROM contract_terms_versions
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, entry["terms_version_id"]),
                    ).fetchone()
                entry_fact_date = _book_row_trusted_fact_date(db, entry)
                entry_sources = _book_sources(
                    db, int(entry["management_contract_id"]), entry_terms,
                    int(entry["owner_party_id"]), as_of=entry_fact_date,
                    fact_moment=_book_row_trusted_fact_moment(
                        db, entry))
                _entry_kind = _book_row_concl_event_kind(db, entry)
                if _entry_kind is not None:
                    entry_sources["concl_event_kind"] = _entry_kind
                # S3-R6-02 (R7, R7-N06; R6-M21-01-B): gap
                # revalidation applies the SAME shared historical-
                # name source rule as registration and closure.
                if _book_row_past_fact(db, entry):
                    _entry_lineage_name = (
                        _verified_lineage_owner_name(
                            db, _book_row_root(db, entry)))
                    if _entry_lineage_name is not None:
                        entry_sources["lineage_owner_name"] = (
                            _entry_lineage_name)
                if _book_historical_trusted(db, entry):
                    inherited = _book_row_inheritance_items(db, entry)
                    if inherited is not None:
                        entry_sources["inheritance_items"] = inherited
                # S3-R5-03 (R6, R6-N07; R5-M21-03): gap
                # revalidation applies the SAME fact-time and
                # boundary semantics as closure revalidation and
                # carryover generation.
                if not _statutory_items_problems(
                        _parse_json(entry["statutory_items"]),
                        _book_historical_trusted(db, entry),
                        entry_sources,
                        fact_date=_book_row_trusted_event_date(
                            db, entry),
                        boundary_current=_book_row_boundary_context(
                            db, entry),
                        past_fact=_book_row_past_fact(db, entry)):
                    invalid("fact_ref の帳簿行は完全であり欠落事実ではありません")
            else:
                invalid("fact_ref の形式が正しくありません（CONTRACT:<id> / CONCL:<id> / CONCL-UNKNOWN:<contract_id>:<event_id> / CARRYOVER:<id>:<fiscal_year> / ENTRY:<id>）")
            dup_disp = db.execute(
                """SELECT id FROM closure_gap_dispositions
                   WHERE tenant_id=? AND branch_id=? AND fiscal_year=?
                     AND fact_ref=? FOR UPDATE""",
                (TENANT_ID, values["branch_id"], values["fiscal_year"],
                 values["fact_ref"]),
            ).fetchone()
            if dup_disp is not None:
                conflict("同一の欠落事実に対する disposition が既に登録されています")
            if values.get("closure_id") is not None:
                cl = get(db, "statutory_book_closures", values["closure_id"])
                if (
                    int(cl["branch_id"]) != int(values["branch_id"])
                    or int(cl["fiscal_year"]) != int(values["fiscal_year"])
                ):
                    invalid("closure_id の branch_id / fiscal_year が一致しません")
            row_id = insert(db, actor, "closure_gap_dispositions", dict(
                closure_id=values.get("closure_id"),
                branch_id=values["branch_id"],
                fiscal_year=values["fiscal_year"],
                fact_ref=values["fact_ref"],
                gap_reason=values["gap_reason"],
                supplement_plan=values.get("supplement_plan"),
                disposition_status="PENDING_SUPPLEMENT",
                disposed_by=actor.user_id,
            ))
            audit104(
                db, actor, "g104.gap_dispositions.create",
                "closure_gap_dispositions", row_id, ref=values["fact_ref"],
            )
            return dict(get(db, "closure_gap_dispositions", row_id))

        return write(operation)

    @router.post("/gap-dispositions/{disp_id}/mark-supplemented")
    def mark_gap_supplemented(disp_id: int, payload: dict,
                              actor=Depends(hq_finance)):
        values = body_of(
            payload, ("supplement_entry_id",),
            required=("supplement_entry_id",),
        )
        if not _is_int(values["supplement_entry_id"]):
            invalid("supplement_entry_id は整数で指定してください")

        def operation(db):
            # S3-R1-05: common lock discipline -- branches row first,
            # then the disposition row.
            disp_peek = get(db, "closure_gap_dispositions", disp_id)
            get(db, "branches", int(disp_peek["branch_id"]), lock=True)
            disp = get(db, "closure_gap_dispositions", disp_id, lock=True)
            # COV03-M11: gap facts of a CLOSED closure are frozen.
            pair_closure = db.execute(
                """SELECT * FROM statutory_book_closures
                   WHERE tenant_id=? AND branch_id=? AND fiscal_year=?
                   FOR UPDATE""",
                (TENANT_ID, disp["branch_id"], disp["fiscal_year"]),
            ).fetchone()
            if pair_closure is not None and pair_closure["status"] == "CLOSED":
                invalid("対象支店・年度の法定帳簿は既に確定（CLOSED）されているため欠落処置は変更できません")
            entry = get(db, "statutory_book_entries", values["supplement_entry_id"])
            if entry["entry_kind"] not in ("SUPPLEMENT", "CORRECTION"):
                invalid("supplement_entry_id は SUPPLEMENT または CORRECTION である必要があります")
            # COV03-M07 + S3-R1-03: the supplement must belong to the
            # SAME actual missing fact the disposition is about; a
            # different event of the same contract never substitutes.
            fact_ref = disp["fact_ref"] or ""
            fact_match = re.fullmatch(r"CONTRACT:([0-9]+)", fact_ref)
            if fact_match is not None:
                if int(entry["management_contract_id"]) != int(fact_match[1]):
                    invalid("補記・訂正エントリの管理契約がギャップの対象事実と一致しません")
                # S3-R5-02 (R6, R6-N02; COV03-M07 residual R5-02-A):
                # contract-id equality is NOT fact identity.  The
                # discharging entry (or its correction lineage) must
                # denote the truly missing INITIAL contract fact
                # itself; a supplement written for another event of
                # the same contract never closes this gap.
                gap_contract = db.execute(
                    "SELECT * FROM management_contracts "
                    "WHERE tenant_id=? AND id=?",
                    (TENANT_ID, int(fact_match[1])),
                ).fetchone()
                if gap_contract is None or not \
                        _entry_denotes_initial_contract_fact(
                            db, entry, gap_contract):
                    invalid("補記・訂正エントリがギャップの対象事実（初期契約事実）と一致しません")
            unknown_match = re.fullmatch(
                r"CONCL-UNKNOWN:([0-9]+):([0-9]+)", fact_ref)
            if unknown_match is not None:
                if int(entry["management_contract_id"]) != int(
                        unknown_match[1]):
                    invalid("補記・訂正エントリの管理契約がギャップの対象事実と一致しません")
                # S3-R3-02 (R4, N03): the discharging entry must bind
                # to THIS unknown event (its own ref or its correction
                # lineage), not merely to the same contract.
                lineage_refs_u = {entry["source_event_ref"]}
                seen_u = set()
                cursor_u = entry["corrects_entry_id"]
                while cursor_u is not None and int(cursor_u) not in seen_u:
                    seen_u.add(int(cursor_u))
                    trow = db.execute(
                        """SELECT source_event_ref, corrects_entry_id
                           FROM statutory_book_entries
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, int(cursor_u)),
                    ).fetchone()
                    if trow is None:
                        break
                    lineage_refs_u.add(trow["source_event_ref"])
                    cursor_u = trow["corrects_entry_id"]
                if f"CONCL:{unknown_match[2]}" not in lineage_refs_u:
                    invalid("補記・訂正エントリがギャップの対象事実（未知イベント）と一致しません")
            concl_match = re.fullmatch(r"CONCL:([0-9]+)", fact_ref)
            carry_match = re.fullmatch(r"CARRYOVER:([0-9]+):([0-9]+)", fact_ref)
            if concl_match is not None or carry_match is not None:
                # The discharging entry must carry the fact's own
                # identity, directly or through its correction lineage.
                lineage_refs = {entry["source_event_ref"]}
                seen = set()
                target_id = entry["corrects_entry_id"]
                while target_id is not None and int(target_id) not in seen:
                    seen.add(int(target_id))
                    target = db.execute(
                        """SELECT source_event_ref, corrects_entry_id
                           FROM statutory_book_entries
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, int(target_id)),
                    ).fetchone()
                    if target is None:
                        break
                    lineage_refs.add(target["source_event_ref"])
                    target_id = target["corrects_entry_id"]
                if fact_ref not in lineage_refs:
                    invalid("補記・訂正エントリがギャップの対象事実（イベント）と一致しません")
            entry_match = re.fullmatch(r"ENTRY:([0-9]+)", fact_ref)
            if entry_match is not None:
                # S3-R1-03: ENTRY facts are matched by the correction
                # lineage -- the supplement's corrects_entry_id chain
                # must lead to the original incomplete fact.  Requiring
                # the new row's primary key to equal the original's was
                # wrong and is corrected here.
                target_entry_id = int(entry_match[1])
                target_row = get(db, "statutory_book_entries", target_entry_id)
                lineage_ok = False
                seen = set()
                cursor = entry
                while cursor is not None:
                    if int(cursor["id"]) == target_entry_id:
                        lineage_ok = True
                        break
                    nxt = cursor["corrects_entry_id"]
                    if nxt is None or int(nxt) in seen:
                        break
                    seen.add(int(nxt))
                    cursor = db.execute(
                        """SELECT * FROM statutory_book_entries
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, int(nxt)),
                    ).fetchone()
                if not lineage_ok and not (
                    entry["source_event_ref"] == target_row["source_event_ref"]
                    and entry["entry_kind"] in ("SUPPLEMENT", "CORRECTION")
                    # S3-R2-02/03: the string-equality fallback is
                    # lawful only when the supplement provably denotes
                    # the SAME authoritative business fact as the
                    # target: same contract, same terms version and
                    # same origin attribution -- not merely the same
                    # ref string.
                    and int(entry["management_contract_id"])
                        == int(target_row["management_contract_id"])
                    and (entry["terms_version_id"] is None) == (
                        target_row["terms_version_id"] is None)
                    and (entry["terms_version_id"] is None
                         or int(entry["terms_version_id"])
                         == int(target_row["terms_version_id"]))
                    and int(entry["origin_branch_id"])
                        == int(target_row["origin_branch_id"])
                    and int(entry["origin_fiscal_year"])
                        == int(target_row["origin_fiscal_year"])
                    # S3-R3-02 (R4): the fallback must also verify the
                    # ORIGINAL FACT DATE -- the supplement and the
                    # target must denote the same dated fact, not two
                    # independent facts of one contract-year that
                    # happen to share a ref string.
                    and (entry["original_fact_date"] is None) == (
                        target_row["original_fact_date"] is None)
                    and (entry["original_fact_date"] is None
                         or _as_date(entry["original_fact_date"])
                         == _as_date(target_row["original_fact_date"]))
                    # S3-R4-02-C (R5, R5-X1): string / contract /
                    # terms / date / attribution equality does NOT
                    # prove the same actual fact when the source ref
                    # is a plain caller-chosen string and BOTH fact
                    # dates are unknown -- there is no verifiable
                    # same-fact basis (no lineage, no system-bound
                    # ref, no date identity).  The fallback is closed
                    # for that constellation.
                    # S3-R6-01 (R7, R7-N02/N03; COV03-M07 residual
                    # R6-02-B): the non-lineage alternative path is
                    # governed by a COMMON SOURCE IDENTITY
                    # criterion for every date constellation, not
                    # only when both dates are unknown: the
                    # supplement AND the target must each verify
                    # against one and the same actual source (the
                    # same real event / contract fact / migration
                    # / carryover record, resolved by
                    # _verified_source_ref).  One-sided proof,
                    # date equality and unverifiable strings grant
                    # no same-fact identity; the genuine
                    # correction-lineage path above is untouched,
                    # and pairs that jointly verify against a real
                    # source keep the fallback lawful.
                    and _entry_common_source_identity(
                        db, entry, target_row)
                ):
                    invalid("補記・訂正エントリがギャップの対象事実（訂正譜系）と一致しません")
            if (
                int(entry["origin_branch_id"]) != int(disp["branch_id"])
                or int(entry["origin_fiscal_year"]) != int(disp["fiscal_year"])
            ):
                invalid("補記・訂正エントリの帰属支店・年度（origin）がギャップと一致しません")
            update(db, actor, "closure_gap_dispositions", disp, dict(
                disposition_status="SUPPLEMENTED",
                supplement_entry_id=entry["id"],
            ))
            audit104(
                db, actor, "g104.gap_dispositions.mark_supplemented",
                "closure_gap_dispositions", disp_id,
                ref=f"entry:{entry['id']}",
            )
            return dict(get(db, "closure_gap_dispositions", disp_id))

        return write(operation)

    @router.post("/gap-dispositions/{disp_id}/final")
    def finalize_gap_disposition(disp_id: int, payload: dict,
                                 actor=Depends(hq_finance)):
        values = body_of(
            payload, ("final_disposition_basis",),
            required=("final_disposition_basis",),
        )
        _check_str(values["final_disposition_basis"], "final_disposition_basis", 10000)

        def operation(db):
            # S3-R1-05: common lock discipline -- branches row first,
            # then the disposition row.
            disp_peek = get(db, "closure_gap_dispositions", disp_id)
            get(db, "branches", int(disp_peek["branch_id"]), lock=True)
            disp = get(db, "closure_gap_dispositions", disp_id, lock=True)
            # COV03-M11: gap facts of a CLOSED closure are frozen.
            pair_closure = db.execute(
                """SELECT * FROM statutory_book_closures
                   WHERE tenant_id=? AND branch_id=? AND fiscal_year=?
                   FOR UPDATE""",
                (TENANT_ID, disp["branch_id"], disp["fiscal_year"]),
            ).fetchone()
            if pair_closure is not None and pair_closure["status"] == "CLOSED":
                invalid("対象支店・年度の法定帳簿は既に確定（CLOSED）されているため欠落処置は変更できません")
            update(db, actor, "closure_gap_dispositions", disp, dict(
                disposition_status="FINAL_DISPOSITION",
                final_disposition_basis=values["final_disposition_basis"],
            ))
            audit104(
                db, actor, "g104.gap_dispositions.final",
                "closure_gap_dispositions", disp_id,
            )
            return dict(get(db, "closure_gap_dispositions", disp_id))

        return write(operation)

    # S3-R2-04 (S3-R1-05 residual): lawful reopening of a
    # FINAL_DISPOSITION gap disposition.  The frozen specification
    # (COV03-M11) requires the necessary confirmation and audit
    # conditions for a lawful reopen but does not enumerate them; the
    # R2 candidate required only a free-text reopen_basis, which the
    # Stage-3 R2 signoff rejected as insufficient.  CONSTRUCTION RULE
    # (strictest reasonable reading, disclosed for signoff ruling):
    # a reopen is lawful only when ALL of the following hold --
    #   (1) reopen_basis: a concrete reason text (as before);
    #   (2) reopen_evidence_file_id: a reference to an ACTIVE stored
    #       file whose physical bytes hash-match the registered file
    #       (the basis document for the reopening);
    #   (3) a PRIOR confirmation of the identical reopen content
    #       (canonical hash of disp_id + basis + evidence file) by a
    #       DIFFERENT executive, recorded through
    #       /gap-dispositions/{id}/reopen-confirm -- the same
    #       two-person discipline the CORRECTION/SUPPLEMENT book-entry
    #       path already applies;
    #   (5) S3-R3-04: the confirmation is bound to the CURRENT final
    #       disposition generation (immutable snapshot hash of the
    #       disposition content, disposer and disposition time) --
    #       a confirmation recorded against an earlier generation is
    #       void once the gap reaches FINAL_DISPOSITION again;
    #   (6) S3-R3-04: the confirmation is bound to the evidence
    #       file's physical content hash at confirmation time, not
    #       merely to the file id / current metadata consistency;
    #   (4) the closure for the branch x year is not CLOSED (as
    #       before; reopening a disposition never reopens a closure).
    # And the previous final disposition must remain historically
    # traceable: the reopen audit event carries a full snapshot of
    # the pre-reopen disposition row (previous status, previous
    # final_disposition_basis, disposed_by, supplement_entry_id) in
    # its detail, instead of the old behaviour of clearing the basis
    # field behind a generic audit row with no old values.
    def _final_disposition_generation(disp):
        # S3-R3-04 (R3-04-A): the identity of the CURRENT final
        # disposition generation of a gap disposition -- an immutable
        # snapshot hash over everything that constitutes this
        # generation: the disposition content (fact, basis, supplement
        # link), the disposer identity (disposed_by / updated_by) and
        # the disposition time (updated_at), plus the row version,
        # which strictly advances on every state transition.  After a
        # lawful reopen and a NEW final disposition, the generation
        # differs even when the new basis text, the disposer and the
        # evidence file are all identical to the first generation, so
        # a confirmation recorded against an earlier generation can
        # never be replayed against a later one (N10).
        return canonical_sha256({
            "disp_id": int(disp["id"]),
            "closure_id": disp["closure_id"],
            "branch_id": int(disp["branch_id"]),
            "fiscal_year": int(disp["fiscal_year"]),
            "fact_ref": disp["fact_ref"],
            "disposition_status": disp["disposition_status"],
            "final_disposition_basis": disp["final_disposition_basis"],
            "disposed_by": disp["disposed_by"],
            "disposed_by_actor": disp["updated_by"],
            "supplement_entry_id": disp["supplement_entry_id"],
            "version": int(disp["version"]),
            "updated_at": str(disp["updated_at"]),
        })

    def _reopen_confirmation_ref(disp, values, evidence_sha256):
        # S3-R3-04 (R3-04-A): the confirmation hash binds THREE
        # things: (a) the reopen content (basis + evidence file id),
        # (b) the CURRENT final disposition generation (above), and
        # (c) the evidence file's physical content hash AT
        # CONFIRMATION TIME (evidence_sha256, computed from the actual
        # bytes by _reopen_precheck).  The reopen path recomputes all
        # three from the live rows, so a later disposition generation
        # -- or ANY change to the evidence file's bytes after the
        # confirmation, even with the stored_files metadata updated to
        # match the new bytes so the physical-vs-registered check
        # still passes -- changes the recomputed hash and the stored
        # confirmation no longer matches.
        return canonical_sha256({
            "disp_id": int(disp["id"]),
            "reopen_basis": values["reopen_basis"],
            "reopen_evidence_file_id": values["reopen_evidence_file_id"],
            "reopen_evidence_sha256": evidence_sha256,
            "final_disposition_generation":
                _final_disposition_generation(disp),
        })

    def _reopen_precheck(db, disp_id, values):
        disp_peek = get(db, "closure_gap_dispositions", disp_id)
        get(db, "branches", int(disp_peek["branch_id"]), lock=True)
        disp = get(db, "closure_gap_dispositions", disp_id, lock=True)
        pair_closure = db.execute(
            """SELECT * FROM statutory_book_closures
               WHERE tenant_id=? AND branch_id=? AND fiscal_year=?
               FOR UPDATE""",
            (TENANT_ID, disp["branch_id"], disp["fiscal_year"]),
        ).fetchone()
        if pair_closure is not None and pair_closure["status"] == "CLOSED":
            invalid("対象支店・年度の法定帳簿は既に確定（CLOSED）されているため欠落処置は再開できません")
        if disp["disposition_status"] != "FINAL_DISPOSITION":
            invalid("再開できるのは FINAL_DISPOSITION の欠落処置のみです")
        sf = _physically_verified_evidence_file(
            db, values["reopen_evidence_file_id"])
        # The hash of the file's actual bytes NOW (the physical check
        # above has just proven they equal the registered sha256, but
        # the value bound into the confirmation is the content hash
        # itself, so a later content change is detected even if the
        # registered metadata is moved along with the bytes).
        evidence_sha256 = _g104_file_sha256(
            os.path.join(_storage_dir(), sf["storage_key"]))
        return disp, evidence_sha256

    @router.post("/gap-dispositions/{disp_id}/reopen-confirm")
    def confirm_gap_disposition_reopen(disp_id: int, payload: dict,
                                       actor=Depends(executive)):
        values = body_of(
            payload, ("reopen_basis", "reopen_evidence_file_id"),
            required=("reopen_basis", "reopen_evidence_file_id"),
        )
        _check_str(values["reopen_basis"], "reopen_basis", 10000)
        if not _is_int(values["reopen_evidence_file_id"]):
            invalid("reopen_evidence_file_id は整数で指定してください")

        def operation(db):
            disp, evidence_sha256 = _reopen_precheck(db, disp_id, values)
            ref = _reopen_confirmation_ref(disp, values, evidence_sha256)
            audit104(
                db, actor, "g104.gap_dispositions.reopen_confirm",
                "closure_gap_dispositions", disp_id, ref=ref)
            return {"confirmed_by": actor.user_id,
                    "confirmation_hash": ref,
                    "final_disposition_generation":
                        _final_disposition_generation(disp),
                    "reopen_evidence_sha256": evidence_sha256}

        return write(operation)

    @router.post("/gap-dispositions/{disp_id}/reopen")
    def reopen_gap_disposition(disp_id: int, payload: dict,
                               actor=Depends(hq_finance)):
        values = body_of(
            payload, ("reopen_basis", "reopen_evidence_file_id"),
            required=("reopen_basis", "reopen_evidence_file_id"),
        )
        _check_str(values["reopen_basis"], "reopen_basis", 10000)
        if not _is_int(values["reopen_evidence_file_id"]):
            invalid("reopen_evidence_file_id は整数で指定してください")

        def operation(db):
            # S3-R1-05 + S3-R2-04: a FINAL_DISPOSITION gap may be
            # lawfully reopened while its closure is not CLOSED, under
            # the same common lock discipline and the confirmation /
            # evidence / history conditions frozen above.  This is
            # strictly distinct from reopening the closure itself: a
            # CLOSED closure original set stays frozen and its gaps
            # may not be reopened.
            disp, evidence_sha256 = _reopen_precheck(db, disp_id, values)
            ref = _reopen_confirmation_ref(disp, values, evidence_sha256)
            if not _executive_fact(
                    db, "g104.gap_dispositions.reopen_confirm",
                    "closure_gap_dispositions", disp_id, ref,
                    other_than=actor.user_id):
                invalid("欠落処置の再開には、再開根拠と根拠ファイルに対する別の役員の事前確認（reopen-confirm）が必要です")
            previous = {
                "disposition_status": disp["disposition_status"],
                "final_disposition_basis": disp["final_disposition_basis"],
                "disposed_by": disp["disposed_by"],
                "supplement_entry_id": disp["supplement_entry_id"],
                "fact_ref": disp["fact_ref"],
            }
            update(db, actor, "closure_gap_dispositions", disp, dict(
                disposition_status="PENDING_SUPPLEMENT",
                final_disposition_basis=None,
            ))
            audit104(
                db, actor, "g104.gap_dispositions.reopen",
                "closure_gap_dispositions", disp_id,
                ref=values["reopen_basis"],
                note=canonical_json({
                    "reopen_basis": values["reopen_basis"],
                    "reopen_evidence_file_id":
                        values["reopen_evidence_file_id"],
                    "reopen_confirmation_hash": ref,
                    "reopen_evidence_sha256": evidence_sha256,
                    "final_disposition_generation":
                        _final_disposition_generation(disp),
                    "previous_final_disposition": previous,
                }),
            )
            return dict(get(db, "closure_gap_dispositions", disp_id))

        return write(operation)

    @router.get("/gap-dispositions", dependencies=[Depends(g104_read)])
    def list_gap_dispositions(branch_id: Optional[int] = None,
                              fiscal_year: Optional[int] = None,
                              closure_id: Optional[int] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if branch_id is not None:
            clauses.append("branch_id=?")
            args.append(branch_id)
        if fiscal_year is not None:
            clauses.append("fiscal_year=?")
            args.append(fiscal_year)
        if closure_id is not None:
            clauses.append("closure_id=?")
            args.append(closure_id)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM closure_gap_dispositions
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # S11 helper: complaint_gate (used by S10 report-valid & S11 report-set)
    # ------------------------------------------------------------------
    def _contract_building_ids(db, contract_id):
        rows = db.execute(
            """SELECT DISTINCT u.building_id
               FROM management_contract_units mcu
               JOIN units u ON u.tenant_id=mcu.tenant_id AND u.id=mcu.unit_id
               WHERE mcu.tenant_id=? AND mcu.management_contract_id=?""",
            (TENANT_ID, contract_id),
        ).fetchall()
        return {int(r["building_id"]) for r in rows if r["building_id"] is not None}

    def _complaint_exclusion_basis(complaint_id, contract_id, reason):
        return {
            "complaint_id": complaint_id,
            "contract_id": contract_id,
            "scope": "UNCLASSIFIED_REPORT_GATE",
            "basis": reason,
        }

    def _excluded_complaint_ids(db, contract_id):
        rows = db.execute(
            """SELECT id, basis, determined_by FROM applicability_determinations
               WHERE tenant_id=? AND contract_id=?
                 AND duty_kind='REPORT' AND conclusion='NOT_APPLICABLE'
                 AND status='ACTIVE'""",
            (TENANT_ID, contract_id),
        ).fetchall()
        excluded = set()
        for row in rows:
            raw = row["basis"]
            try:
                basis = _parse_json(raw, {})
            except ValueError:
                continue
            if not isinstance(basis, dict):
                continue
            complaint_id, reason = basis.get("complaint_id"), basis.get("basis")
            if (
                not _is_int(complaint_id) or not isinstance(reason, str) or not reason.strip()
                or basis != _complaint_exclusion_basis(complaint_id, contract_id, reason)
            ):
                continue
            if _determiner_fact(db, "g104.complaints.exclude_from_report",
                               "applicability_determinations", row["id"], canonical_sha256(basis),
                               actor_id=row["determined_by"]):
                excluded.add(complaint_id)
        return excluded

    def _linked_ids_asof(db, contract_id, p_end):
        """S3-R2-06(3): the ONE period rule for case links, shared by
        the gate, report-set and the derived-item probe: a link is a
        subsequent fact and applies only to periods ending on or
        after its creation date."""
        return {
            int(r["complaint_id"])
            for r in db.execute(
                """SELECT complaint_id, created_at FROM complaint_case_links
                   WHERE tenant_id=? AND management_contract_id=?""",
                (TENANT_ID, contract_id),
            ).fetchall()
            if p_end is None or r["created_at"] is None
            or _jst_date(r["created_at"]) <= p_end
        }

    def complaint_gate(db, contract_id, period_start=None, period_end=None):
        """S3-R2-06(3): the gate consumes the SAME single fact set as
        report-set and the derived-item probe
        (_complaint_period_facts + _linked_ids_asof) -- it no longer
        re-implements attribution/link/exclusion semantics. An
        UNCLASSIFIED complaint belonging as-of blocks without a
        reasoned exclusion; a classified statutory complaint whose
        occurrence time is UNKNOWN blocks as well."""
        p_start = _as_date(period_start) if period_start is not None else None
        p_end = _as_date(period_end) if period_end is not None else None
        b_ids = _contract_building_ids(db, contract_id)
        excluded_ids = _excluded_complaint_ids(db, contract_id)
        linked_ids = _linked_ids_asof(db, contract_id, p_end)
        rows = db.execute(
            """SELECT * FROM complaints
               WHERE tenant_id=? ORDER BY id""",
            (TENANT_ID,),
        ).fetchall()
        blockers = []
        for c in rows:
            cid = int(c["id"])
            if cid in excluded_ids:
                continue
            if p_end is not None:
                facts = _complaint_period_facts(
                    db, c, p_start if p_start is not None else p_end,
                    p_end)
                asof_class = facts["asof_class"]
                asof_contract = facts["asof_contract"]
                occ_unknown = facts["occ_unknown"]
                occ_d = facts["occ_date"]
            else:
                asof_class, asof_contract = (
                    c["statutory_class"], c["management_contract_id"])
                occ_unknown = (c["occurred_unknown"] == 1
                               or c["occurred_at"] is None)
                occ_d = (None if occ_unknown
                         else _jst_date(c["occurred_at"]))
            belongs = (
                (asof_contract is not None
                 and int(asof_contract) == int(contract_id))
                or cid in linked_ids
                or (asof_contract is None
                    and c["building_id"] is not None
                    and int(c["building_id"]) in b_ids)
            )
            if not belongs:
                continue
            if asof_class == "UNCLASSIFIED":
                if occ_unknown:
                    in_scope = True
                elif p_start is not None and p_end is not None:
                    in_scope = p_start <= occ_d <= p_end
                else:
                    in_scope = True
                if in_scope:
                    blockers.append(
                        f"未分類の苦情（complaint_id={cid}）が除外判定なしで存在します"
                    )
            elif (
                asof_class == "STATUTORY_TENANT"
                and p_start is not None and p_end is not None
                and occ_unknown
            ):
                blockers.append(
                    f"発生時期不明の法定苦情（complaint_id={cid}）は"
                    "影響期間が未確定のため、報告前に確認が必要です"
                )
        return blockers

    # ------------------------------------------------------------------
    # S10: Report periods, validity/completeness criteria, exemptions
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # S4A (Stage 4 package A): report-period / fact-reference predicates
    # ------------------------------------------------------------------
    def _report_period(srefs):
        """COV03-M12: resolve subject_refs period_start/period_end.

        Returns (p_start, p_end, error). The period must be present,
        parseable as dates and non-inverted; anything else is an error
        and no valid required set may be derived from it."""
        if not isinstance(srefs, dict):
            return None, None, (
                "報告書の対象期間（subject_refs）が記録されていないため"
                "必須項目集合を確定できません（COV03-M12）")
        raw_s = srefs.get("period_start")
        raw_e = srefs.get("period_end")
        if (
            raw_s is None or raw_e is None
            or (isinstance(raw_s, str) and not raw_s.strip())
            or (isinstance(raw_e, str) and not raw_e.strip())
        ):
            return None, None, (
                "報告書の対象期間（period_start / period_end）が不足して"
                "いるため必須項目集合を確定できません（COV03-M12）")
        try:
            p_start = _as_date(raw_s)
            p_end = _as_date(raw_e)
        except (ValueError, TypeError):
            return None, None, (
                "報告書の対象期間が解釈できないため必須項目集合を"
                "確定できません（COV03-M12）")
        if p_start is None or p_end is None:
            return None, None, (
                "報告書の対象期間が不足しているため必須項目集合を"
                "確定できません（COV03-M12）")
        if p_end < p_start:
            return None, None, (
                "報告書の対象期間が逆転しているため（period_end < "
                "period_start）必須項目集合を確定できません（COV03-M12）")
        return p_start, p_end, None

    def _fee_accrual_effective(row):
        """M23-F1 (Q6-B): the G1-03 fee_family A-counting rule in
        predicate form (domain_g103.fee_family): a row counts unless
        it is an as-yet-unapproved manual correction (accrual_kind
        != ORIGINAL, approved_by NULL, idempotency_key 'manual:'
        prefix). System-generated ORIGINAL / DIFFERENCE rows count
        with approved_by=None; approved manual corrections count."""
        return not (
            row["accrual_kind"] != "ORIGINAL"
            and row["approved_by"] is None
            and str(row["idempotency_key"] or "").startswith("manual:")
        )

    _REPORT_REF_TOKEN = re.compile(
        r"(stored_file|settlement|fee_accrual|complaint|"
        r"document_instance|contract):(\d+)")

    def _doc_item_statuses(doc):
        """The item -> recorded-status map of a document's own
        content_snapshot implementation_items (the structured record
        of WHAT the document actually states)."""
        snap = _parse_json(doc["content_snapshot"], {})
        items = snap.get("implementation_items") if isinstance(snap, dict) else None
        out = {}
        if isinstance(items, dict):
            entries = list(items.items())
        elif isinstance(items, list):
            entries = [
                (it.get("item") or it.get("item_key") or it.get("name"), it)
                if isinstance(it, dict) else (None, it)
                for it in items
            ]
        else:
            entries = []
        for key, it in entries:
            if isinstance(key, str) and isinstance(it, dict) and it.get("status"):
                out[key] = it["status"]
        return out

    def _doc_item_refs(doc, item_key):
        """All reference strings a document's snapshot records for
        one item (evidence / basis fields), for the issued-record
        association proof."""
        snap = _parse_json(doc["content_snapshot"], {})
        items = snap.get("implementation_items") if isinstance(snap, dict) else None
        entries = []
        if isinstance(items, dict):
            entries = [items.get(item_key)]
        elif isinstance(items, list):
            entries = [
                it for it in items if isinstance(it, dict)
                and (it.get("item") or it.get("item_key") or it.get("name")) == item_key
            ]
        refs = []
        for it in entries:
            if not isinstance(it, dict):
                continue
            for fld in ("evidence_ref", "fact_ref", "basis_ref", "evidence",
                        "na_basis", "applicability_basis", "basis", "note"):
                v = it.get(fld)
                if isinstance(v, str):
                    refs.append(v)
        return " ".join(refs)

    def _report_fact_ref_valid(db, inst, value, *, allow_contract=False,
                               item_key=None, proof="IMPLEMENTED",
                               at_cutoff=None):
        """COV03-M13 / Q5 + S4-R1-01: a basis / evidence reference is
        credible only as a typed reference (<kind>:<id>) that proves
        THIS report item: bound to this report's contract, to the
        report period (or the fact's applicable period) and to the
        item's proof nature (IMPLEMENTED fact vs NOT_APPLICABLE fact),
        and the source itself must be in a determined/effective state.
        In particular (verdict S4-R1-01): a tenant ACTIVE stored_file
        that is linked to ANOTHER contract proves nothing here;
        a settlement proves the money item only when FINALIZED (the
        M23-F1 determined-state parity) and inside the report period;
        a document_instance must be ISSUED, of this contract, and its
        period must overlap the report period; the contract ID itself
        never proves an item (in particular never NOT_APPLICABLE).
        When at_cutoff is given (S4-R1-02), dated source confirmations
        (settlement / fee-accrual last-change time, document issuance)
        must additionally be provable no later than the cutoff; a
        confirmation that only exists after the cutoff cannot create
        cutoff-time proof. For stored_file (S4-R2-02) the verifiable
        cutoff carrier is the file_links association's own creation
        time: an association that cannot be proven to have existed by
        the cutoff gives no historical proof (fail closed); no
        timestamp is ever fabricated."""
        if not isinstance(value, str) or not value.strip():
            return False
        contract_id = int(inst["management_contract_id"])
        srefs = _parse_json(inst["subject_refs"], {})
        p_start, p_end, period_err = _report_period(
            srefs if isinstance(srefs, dict) else {})
        if period_err is not None:
            return False

        def _confirmed_by_cutoff(raw):
            if at_cutoff is None:
                return True
            parsed = _s4b_parse_fact(raw)
            if parsed is None:
                return False
            return _s4b_not_after(parsed, at_cutoff)

        for kind, raw_id in _REPORT_REF_TOKEN.findall(value):
            rid = int(raw_id)
            if kind == "stored_file":
                row = db.execute(
                    """SELECT status FROM stored_files
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, rid),
                ).fetchone()
                if row is None or row["status"] != "ACTIVE":
                    continue
                # Link discipline: a file explicitly linked to a
                # contract / document of ANOTHER contract belongs to
                # that other matter and proves nothing here. A file
                # with no contract/document link is tenant-level
                # evidence (the pre-R2 fixture form) and stays usable.
                links = db.execute(
                    """SELECT entity_type, entity_id, created_at
                       FROM file_links
                       WHERE tenant_id=? AND file_id=?""",
                    (TENANT_ID, rid),
                ).fetchall()
                foreign = False
                for lk in links:
                    if lk["entity_type"] == "MANAGEMENT_CONTRACT":
                        if int(lk["entity_id"]) != contract_id:
                            foreign = True
                    elif lk["entity_type"] == "DOCUMENT_INSTANCE":
                        doc = db.execute(
                            """SELECT management_contract_id
                               FROM document_instances
                               WHERE tenant_id=? AND id=?""",
                            (TENANT_ID, int(lk["entity_id"])),
                        ).fetchone()
                        if doc is not None and int(
                                doc["management_contract_id"]) != contract_id:
                            foreign = True
                # NOTE (S4-R2-01): a foreign link never contributes
                # a positive association for THIS contract (the
                # positive sets below only collect this contract's
                # links), but it does not poison a file that also
                # has a genuine item-relevant association here; a
                # file whose associations are exclusively foreign
                # fails on the empty positive set. Absence of a
                # foreign link is NOT proof either: A stored_file proves an item only with a
                # POSITIVE, verifiable business association: a link
                # to this contract, or to a document of this contract.
                # Item/proof relevance: at least one associated
                # document of this contract must itself record THIS
                # item with a status matching the proof nature
                # (DONE/IMPLEMENTED for IMPLEMENTED; NOT_APPLICABLE
                # for NOT_APPLICABLE -- implementation evidence never
                # automatically proves non-applicability).
                contract_link_times = []
                doc_links = []
                for lk in links:
                    if lk["entity_type"] == "MANAGEMENT_CONTRACT" \
                            and int(lk["entity_id"]) == contract_id:
                        contract_link_times.append(lk["created_at"])
                    elif lk["entity_type"] == "DOCUMENT_INSTANCE":
                        doc = db.execute(
                            """SELECT * FROM document_instances
                               WHERE tenant_id=? AND id=?""",
                            (TENANT_ID, int(lk["entity_id"])),
                        ).fetchone()
                        if doc is not None and int(
                                doc["management_contract_id"]) == contract_id:
                            doc_links.append((doc, lk["created_at"]))
                if not contract_link_times and not doc_links:
                    continue
                if item_key is not None:
                    want = ("DONE", "IMPLEMENTED") \
                        if proof != "NOT_APPLICABLE" else ("NOT_APPLICABLE",)
                    if not any(
                            _doc_item_statuses(doc).get(item_key) in want
                            for doc, _t in doc_links):
                        continue
                if at_cutoff is not None:
                    # S4-R2-02 (COV03-M14): historical eligibility
                    # needs a verifiable association-establishment
                    # time no later than the cutoff. Two verifiable
                    # carriers, either suffices: (a) the file_links
                    # association's own creation time is provably no
                    # later than the cutoff; (b) an associated
                    # document of this contract was ISSUED no later
                    # than the cutoff and its own frozen snapshot
                    # cites this file for this item -- the issued
                    # record itself proves the association existed
                    # at issuance. No provable time, no historical
                    # proof -- fail closed, never a fabricated
                    # timestamp.
                    times = contract_link_times + [t for _d, t in doc_links]
                    proven = any(
                        t is not None and _s4b_not_after(
                            _s4b_parse_fact(t), at_cutoff)
                        for t in times)
                    if not proven and item_key is not None:
                        token = f"stored_file:{rid}"
                        for doc, _t in doc_links:
                            if token not in _doc_item_refs(doc, item_key):
                                continue
                            di = _s4b_parse_fact(doc["issued_at"])
                            if di is not None and _s4b_not_after(di, at_cutoff):
                                proven = True
                                break
                    if not proven:
                        continue
                return True
            elif kind == "settlement":
                if item_key is not None and \
                        item_key != REPORT_DERIVED_MONEY_KEY:
                    continue
                row = db.execute(
                    """SELECT * FROM owner_settlements
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, rid),
                ).fetchone()
                if row is None or \
                        int(row["management_contract_id"]) != contract_id:
                    continue
                # M23-F1 parity: only the determined state proves an
                # implemented money fact (DRAFT / SUBMITTED / APPROVED
                # do not, exactly as in the money derivation).
                if row["status"] != "FINALIZED":
                    continue
                month = _as_date(row["settlement_month"])
                if month is None or not (p_start <= month <= p_end):
                    continue
                if not _confirmed_by_cutoff(row["updated_at"]):
                    continue
                return True
            elif kind == "fee_accrual":
                if item_key is not None and \
                        item_key != REPORT_DERIVED_MONEY_KEY:
                    continue
                row = db.execute(
                    """SELECT * FROM management_fee_accruals
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, rid),
                ).fetchone()
                if row is None or \
                        int(row["management_contract_id"]) != contract_id:
                    continue
                if not _fee_accrual_effective(row):
                    continue
                month = _as_date(row["period_month"])
                if month is None or not (p_start <= month <= p_end):
                    continue
                if not _confirmed_by_cutoff(row["updated_at"]):
                    continue
                return True
            elif kind == "complaint":
                if item_key is not None and \
                        item_key != REPORT_DERIVED_COMPLAINTS_KEY:
                    continue
                row = db.execute(
                    """SELECT * FROM complaints
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, rid),
                ).fetchone()
                if row is None:
                    continue
                # S4-R2-01 (COV03-M13): a complaint proves the
                # complaints item only under the SAME in-period
                # applicable-complaint fact predicate as the derived
                # item probe (_report_required_set): statutory-tenant
                # as-of classification, attribution to this contract
                # (as-of or as-of case link), known occurrence, and
                # an in-period / carried-open relation to THIS
                # report period -- never mere same-contract existence.
                facts = _complaint_period_facts(db, row, p_start, p_end)
                if facts["asof_class"] != "STATUTORY_TENANT":
                    continue
                if not (
                    (facts["asof_contract"] is not None
                     and int(facts["asof_contract"]) == contract_id)
                    or int(rid) in _linked_ids_asof(db, contract_id, p_end)
                ):
                    continue
                if facts["occ_unknown"]:
                    continue
                if not (
                    p_start <= facts["occ_date"] <= p_end
                    or (facts["occ_date"] < p_start
                        and facts["start_status"] != "RESOLVED")
                    or facts["in_period_actions"]
                ):
                    continue
                if at_cutoff is not None and not _s4b_not_after(
                        facts["occ_date"], at_cutoff):
                    continue
                return True
            elif kind == "document_instance":
                row = db.execute(
                    """SELECT * FROM document_instances
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, rid),
                ).fetchone()
                if row is None or rid == int(inst["id"]):
                    continue
                if int(row["management_contract_id"]) != contract_id:
                    continue
                # The proving document must itself be in an effective
                # state (ISSUED; a draft / void / superseded draft
                # proves nothing) and its own period must overlap the
                # report period (proof relation to THIS matter).
                if row["status"] != "ISSUED":
                    continue
                drefs = _parse_json(row["subject_refs"], {})
                d_start, d_end, d_err = _report_period(
                    drefs if isinstance(drefs, dict) else {})
                if d_err is not None:
                    continue
                if d_end < p_start or d_start > p_end:
                    continue
                if item_key is not None:
                    # S4-R2-01 (COV03-M13): the proving document must
                    # itself record THIS item with a status matching
                    # the proof nature; a same-contract document about
                    # other items, or an implementation record offered
                    # as an applicability basis, proves nothing here.
                    want = ("DONE", "IMPLEMENTED") \
                        if proof != "NOT_APPLICABLE" else ("NOT_APPLICABLE",)
                    if _doc_item_statuses(row).get(item_key) not in want:
                        continue
                if not _confirmed_by_cutoff(row["issued_at"]):
                    continue
                return True
            elif kind == "contract":
                # S4-R1-01 (A04): the contract's own existence never
                # proves a specific item, implemented or not
                # applicable. allow_contract is retained in the
                # signature for call-site compatibility only.
                continue
        return False

    def _required_set_hash(instance_id, baseline_id, baseline_version,
                           required, derived, basis):
        """RW4-M03: integrity hash over the persisted required-set
        metadata payload (report_required_sets)."""
        return canonical_sha256({
            "instance_id": int(instance_id),
            "baseline_id": baseline_id,
            "baseline_version": baseline_version,
            "required": sorted(required),
            "derived": sorted(derived),
            "basis": basis,
        })

    def _report_required_set(db, inst):
        """RW3-M04 (supplement item 2) + RW4-M04: the required
        implementation-item set is resolved INDEPENDENTLY of the
        caller's submission: required = B_applicable U F_derived.
        B_applicable: IMPLEMENTATION_ITEM entries of the ACTIVE statutory
        baseline for the report's legal_class, filtered by each item's
        applicability condition against the target contract.
        F_derived (append-only, exactly two kinds): a real money fact for
        the contract inside the report period derives management.money;
        an in-scope SS11 complaint fact derives management.complaints.
        Returns (required, baseline_id, baseline_version, derived, basis,
        error), where basis records the per-item applicability
        determination (APPLICABLE / NOT_APPLICABLE).
        RW4-M04: applicability is THREE-VALUED. A condition referencing a
        missing contract field, a NULL value, or a non-flag type is
        UNKNOWN and fails closed (error) -- never a KeyError, never
        silently treated as not-applicable. A baseline with NO
        IMPLEMENTATION_ITEM at all cannot form a valid set (anomalous
        empty set -> error); a baseline whose IMPLEMENTATION_ITEMs are
        all judged NOT_APPLICABLE on known values yields a LEGAL empty
        set, with the determinations recorded in basis."""
        srefs = _parse_json(inst["subject_refs"], {})
        # COV03-M12 (S4A): the report period must be present, parseable
        # and non-inverted before ANY required set is derived; an
        # undeterminable period fails closed with an error (and, per
        # D-BASE-N06, no report_required_sets row may be persisted
        # for such a report -- see the issuance path).
        p_start, p_end, period_err = _report_period(srefs)
        if period_err is not None:
            return (set(), None, None, set(), {}, period_err)
        base = db.execute(
            """SELECT * FROM statutory_baselines
               WHERE tenant_id=? AND legal_class=? AND status='ACTIVE'
               ORDER BY version DESC, id DESC LIMIT 1""",
            (TENANT_ID, inst["legal_class"]),
        ).fetchone()
        if base is None:
            return (set(), None, None, set(), {},
                    "有効な法定基準（ACTIVE）が存在しないため必須項目集合を"
                    "確定できません（RW3-M04）")
        items = _parse_json(base["items"], [])
        if not isinstance(items, list):
            return (set(), None, None, set(), {},
                    "法定基準の items が異常です（RW3-M04）")
        contract = db.execute(
            """SELECT * FROM management_contracts
               WHERE tenant_id=? AND id=?""",
            (TENANT_ID, inst["management_contract_id"]),
        ).fetchone()
        required = set()
        basis = {}
        impl_count = 0
        for it in items:
            if not isinstance(it, dict):
                continue
            if it.get("item_kind") != "IMPLEMENTATION_ITEM":
                continue
            impl_count += 1
            key = it.get("item_key")
            if not key:
                return (set(), None, None, set(), {},
                        "法定基準の IMPLEMENTATION_ITEM に item_key が"
                        "ありません（RW3-M04）")
            app = it.get("applicability")
            if app is None or app == "ALWAYS" or app == {"always": True}:
                determination = "APPLICABLE"
            elif isinstance(app, dict) and app.get("contract_field"):
                field = app["contract_field"]
                value = None
                found = False
                if isinstance(field, str) and contract is not None:
                    try:
                        value = contract[field]
                        found = True
                    except (KeyError, IndexError, TypeError):
                        found = False
                if not found or value is None:
                    determination = "UNKNOWN"
                elif isinstance(value, bool):
                    determination = "APPLICABLE" if value else "NOT_APPLICABLE"
                elif isinstance(value, (int, float)):
                    determination = "APPLICABLE" if value != 0 else "NOT_APPLICABLE"
                else:
                    determination = "UNKNOWN"
            else:
                determination = "UNKNOWN"
            if determination == "UNKNOWN":
                return (set(), None, None, set(), {},
                        f"項目 {key} の適用条件を判定できません"
                        "（適用性 UNKNOWN・RW4-M04）")
            basis[key] = determination
            if determination == "APPLICABLE":
                required.add(key)
        if impl_count == 0:
            return (set(), None, None, set(), {},
                    "法定基準に受託業務項目（IMPLEMENTATION_ITEM）が存在しない"
                    "ため有効な必須項目集合を形成できません（RW4-M04）")
        derived = set()
        if p_start is not None and p_end is not None:
            # M23-F1 (S4A, GPT Q6): only DETERMINED G1-03 money facts
            # derive management.money. Settlements count only in
            # status FINALIZED (DRAFT / SUBMITTED / APPROVED are not
            # determined facts; FINALIZED is the terminal determined
            # state of the G1-03 state machine). Fee accruals count
            # under the G1-03 fee_family validity rule
            # (_fee_accrual_effective): system-generated rows count
            # with approved_by=None, unapproved manual corrections
            # do not, approved manual corrections do.
            money = db.execute(
                """SELECT 1 FROM owner_settlements
                   WHERE tenant_id=? AND management_contract_id=?
                     AND settlement_month>=? AND settlement_month<=?
                     AND status='FINALIZED'
                   LIMIT 1""",
                (TENANT_ID, inst["management_contract_id"], p_start, p_end),
            ).fetchone()
            if money is None:
                fee_rows = db.execute(
                    """SELECT * FROM management_fee_accruals
                       WHERE tenant_id=? AND management_contract_id=?
                         AND period_month>=? AND period_month<=?""",
                    (TENANT_ID, inst["management_contract_id"],
                     p_start, p_end),
                ).fetchall()
                if any(_fee_accrual_effective(r) for r in fee_rows):
                    money = fee_rows[0]
            if money is not None:
                derived.add(REPORT_DERIVED_MONEY_KEY)
            complaint_found = False
            for crow in db.execute(
                """SELECT * FROM complaints
                   WHERE tenant_id=? ORDER BY id""",
                (TENANT_ID,),
            ).fetchall():
                facts = _complaint_period_facts(
                    db, crow, p_start, p_end)
                if facts["asof_class"] != "STATUTORY_TENANT":
                    continue
                linked = int(crow["id"]) in _linked_ids_asof(
                    db, inst["management_contract_id"], p_end)
                if not (
                    (facts["asof_contract"] is not None
                     and int(facts["asof_contract"])
                     == int(inst["management_contract_id"]))
                    or linked
                ):
                    continue
                if facts["occ_unknown"]:
                    continue
                if (
                    p_start <= facts["occ_date"] <= p_end
                    or (facts["occ_date"] < p_start
                        and facts["start_status"] != "RESOLVED")
                    or facts["in_period_actions"]
                ):
                    complaint_found = True
                    break
            if complaint_found:
                derived.add(REPORT_DERIVED_COMPLAINTS_KEY)
        required |= derived
        return (required, int(base["id"]), int(base["version"]), derived,
                basis, None)

    def _report_valid_check(db, inst):
        reasons = []
        if inst["document_type"] not in ("PERIODIC_REPORT", "FINAL_REPORT"):
            reasons.append("対象文書種別が定期報告書（PERIODIC_REPORT / FINAL_REPORT）ではありません")
        if inst["status"] != "ISSUED":
            reasons.append(f"文書状態が {inst['status']} のため有効ではありません（ISSUED が必要）")
        child = db.execute(
            """SELECT id FROM document_instances
               WHERE tenant_id=? AND supersedes_instance_id=?
                 AND status IN ('ISSUED', 'CORRECTED') LIMIT 1""",
            (TENANT_ID, inst["id"]),
        ).fetchone()
        if child is not None:
            reasons.append("後続版に差し替えられているため最新（chain head）ではありません")

        # R4-05 (R3-R2-02-01 / COV02-M01): report validity consumes
        # the SAME fact-chain predicate as expl-ready / expl-compliant
        # (_explanation_and_delivery_at): a bound, completed delivery
        # whose completion satisfies the explanation method's real
        # temporal relation to a COMPLETED explanation of this very
        # instance. The former independent existence path (any
        # completed delivery + any COMPLETED explanation, unrelated
        # to each other and to their fact times) is removed.
        # R5-05-D: current validity may only credit facts already
        # completed at the query instant; a timed fact that has not
        # yet happened (its interval ends after now) is not a current
        # completion. Same inclusive at-instant semantics as
        # expl-ready's at_dt filter.
        if not _explanation_and_delivery_at(
            db, inst,
            lambda fact: fact is not None and _fact_before(
                fact, _now_utc(), inclusive=True),
        ):
            reasons.append(
                "完了した交付に紐付き、その時間関係を満たす完了した"
                "報告説明（同一事実連鎖）が存在しません（R4-05）")

        snap = _parse_json(inst["content_snapshot"], {})
        impl_items = snap.get("implementation_items") if isinstance(snap, dict) else None
        # RW2-M04 (kept): every submitted item needs a distinct identity
        # and a recorded status (DONE is the IMPLEMENTED alias).
        recorded_statuses = ("IMPLEMENTED", "NOT_IMPLEMENTED", "NOT_APPLICABLE", "DONE")
        submitted = {}
        submission_empty = True
        if isinstance(impl_items, (list, dict)) and impl_items:
            submission_empty = False
            if isinstance(impl_items, dict):
                entries = impl_items.items()
            else:
                entries = (
                    (item.get("item") or item.get("item_key") or item.get("name"), item)
                    if isinstance(item, dict) else (None, item)
                    for item in impl_items
                )
            for identity, item in entries:
                if (
                    not isinstance(identity, str)
                    or not identity.strip()
                    or identity in submitted
                    or not isinstance(item, dict)
                    or item.get("status") not in recorded_statuses
                ):
                    reasons.append(
                        "implementation_items に識別子または状態の不備・重複があります（RW2-M04）"
                    )
                    submitted = {}
                    break
                submitted[identity] = item
        # RW3-M04 + RW4-M03 + RW5-M01: coverage against the
        # INDEPENDENTLY resolved required set. The set persisted at
        # ISSUE as independent immutable metadata
        # (report_required_sets, migration v16) governs when present
        # -- its set_hash integrity is verified first (tampering
        # fails closed) AND, per RW5-M01, the row set_hash must equal
        # the required_set_hash frozen in the issuance package -- so
        # later baseline revisions do not rewrite historical validity;
        # instances without a persisted row resolve live ONLY when
        # their package declares no required_set_hash binding
        # (historical documents); a declared binding with a missing
        # row fails closed. The caller's submission never defines
        # the set.
        required = None
        derived = set()
        # RW5-M01: the issuance package froze the required set's hash
        # into package_manifest.required_set_hash at ISSUE. Reading the
        # persisted set must close that binding: the row's set_hash has
        # to equal the frozen package value (a self-consistent rewrite
        # of the row alone is not the issued set), and a package that
        # declares the binding but has no persisted row fails closed --
        # the live-recompute fallback below is kept ONLY for historical
        # documents whose package carries no such binding.
        manifest = _parse_json(inst["package_manifest"], {})
        bound_set_hash = (
            manifest.get("required_set_hash")
            if isinstance(manifest, dict) else None
        )
        rs_row = db.execute(
            """SELECT * FROM report_required_sets
               WHERE tenant_id=? AND instance_id=?""",
            (TENANT_ID, inst["id"]),
        ).fetchone()
        if rs_row is not None:
            rs_required = _parse_json(rs_row["required_items"], [])
            rs_derived = _parse_json(rs_row["derived_items"], [])
            rs_basis = _parse_json(rs_row["basis"], {})
            if (
                not isinstance(rs_required, list)
                or not isinstance(rs_derived, list)
                or not isinstance(rs_basis, dict)
                or _required_set_hash(
                    inst["id"], rs_row["baseline_id"],
                    rs_row["baseline_version"],
                    rs_required, rs_derived, rs_basis,
                ) != rs_row["set_hash"]
            ):
                reasons.append(
                    "保存された必須項目集合のハッシュが一致しません（RW4-M03）")
            elif bound_set_hash and rs_row["set_hash"] != bound_set_hash:
                reasons.append(
                    "保存された必須項目集合のハッシュが発行パッケージの"
                    "required_set_hash と一致しません（RW5-M01）")
            else:
                required = set(rs_required)
                derived = set(rs_derived)
        elif bound_set_hash:
            reasons.append(
                "発行パッケージに required_set_hash が記録されているにも"
                "かかわらず保存された必須項目集合が存在しません（RW5-M01）")
            required = None
        else:
            required, _bid, _bver, derived, _basis, req_err = \
                _report_required_set(db, inst)
            if req_err is not None:
                reasons.append(req_err)
                required = None
        if required is not None and submission_empty and required:
            # RW4-M04: an empty submission is a failure only when the
            # resolved required set is non-empty; a legally empty set
            # (all items judged NOT_APPLICABLE, recorded in basis) does
            # not fail for this reason.
            reasons.append("implementation_items が未記録、空、または形式不正です（RW2-M04）")
        if required is not None:
            missing = sorted(required - set(submitted))
            if missing:
                reasons.append(
                    "必須の受託業務項目が未記録です: "
                    + ", ".join(missing) + "（RW3-M04）"
                )
            for key in sorted(required & set(submitted)):
                item = submitted[key]
                item_status = item.get("status")
                if item_status == "NOT_IMPLEMENTED":
                    # COV03-M13 (S4A): NOT_IMPLEMENTED requires a
                    # non-blank explanation of the non-implementation.
                    ni_note = (
                        item.get("note")
                        or item.get("ni_note")
                        or item.get("explanation")
                        or item.get("reason")
                    )
                    if not (isinstance(ni_note, str) and ni_note.strip()):
                        reasons.append(
                            f"項目 {key} の NOT_IMPLEMENTED に未実施の"
                            "説明がありません（COV03-M13）"
                        )
                elif item_status in ("IMPLEMENTED", "DONE"):
                    # Q5 (S4A): an implemented status needs a valid
                    # reference to the corresponding implementation
                    # fact; the display status alone is not evidence.
                    impl_ref = (
                        item.get("evidence_ref")
                        or item.get("fact_ref")
                        or item.get("basis_ref")
                        or item.get("evidence")
                    )
                    if not _report_fact_ref_valid(db, inst, impl_ref,
                                                  item_key=key,
                                                  proof="IMPLEMENTED"):
                        reasons.append(
                            f"項目 {key} の {item_status} に実施事実への"
                            "有効な根拠引用がありません（COV03-M13/Q5）"
                        )
                elif item_status == "NOT_APPLICABLE":
                    basis = (
                        item.get("na_basis")
                        or item.get("applicability_basis")
                        or item.get("basis")
                        or item.get("note")
                    )
                    if not basis:
                        reasons.append(
                            f"項目 {key} の NOT_APPLICABLE に適用性根拠が"
                            "ありません（RW3-M04）"
                        )
                    elif key in derived:
                        reasons.append(
                            f"項目 {key} は実在する業務事実と矛盾するため"
                            "NOT_APPLICABLE にできません（RW3-M04）"
                        )
                    elif not _report_fact_ref_valid(
                        db, inst, basis, allow_contract=True,
                        item_key=key, proof="NOT_APPLICABLE"
                    ):
                        # COV03-M13 (S4A): the basis must point at a
                        # verifiable applicability fact of this
                        # contract/report; free text alone is not a
                        # credible basis.
                        reasons.append(
                            f"項目 {key} の NOT_APPLICABLE の根拠が検証"
                            "可能な適用性事実を指していません（COV03-M13）"
                        )

        srefs = _parse_json(inst["subject_refs"], {})
        _p_start, _p_end, period_err = _report_period(srefs)
        if period_err is not None:
            # COV03-M12 (S4A): an undeterminable report period can
            # never be Valid. The complaint gate is evaluated with
            # its no-period semantics instead of raising on the
            # unparseable raw values.
            if period_err not in reasons:
                reasons.append(period_err)
            gate_blockers = complaint_gate(
                db, inst["management_contract_id"], None, None,
            )
        else:
            gate_blockers = complaint_gate(
                db, inst["management_contract_id"],
                srefs.get("period_start"), srefs.get("period_end"),
            )
        reasons.extend(gate_blockers)
        return len(reasons) == 0, reasons

    def _report_complete_check(db, contract_id, period_start, period_end):
        p_start = _as_date(period_start)
        p_end = _as_date(period_end)
        if p_start is None or p_end is None or p_end < p_start:
            invalid("period_start / period_end が正しくありません")
        rows = db.execute(
            """SELECT * FROM document_instances
               WHERE tenant_id=? AND management_contract_id=?
                 AND document_type IN ('PERIODIC_REPORT', 'FINAL_REPORT')
                 AND status='ISSUED'
               ORDER BY id""",
            (TENANT_ID, contract_id),
        ).fetchall()
        intervals = []
        valid_ids = []
        contributions = []
        for inst in rows:
            ok, _ = _report_valid_check(db, inst)
            if not ok:
                continue
            srefs = _parse_json(inst["subject_refs"], {})
            if not isinstance(srefs, dict):
                continue
            rs = _as_date(srefs.get("period_start"))
            re_ = _as_date(srefs.get("period_end"))
            if rs is None or re_ is None or re_ < rs:
                continue
            valid_ids.append(int(inst["id"]))
            if re_ < p_start or rs > p_end:
                continue
            # RW-1 M-08 (spec 10.7): a single report period may not exceed
            # one year (end <= start + 1 year - 1 day). An over-long report
            # never contributes coverage to the Complete predicate.
            if re_ > _add_years_date(rs, 1) - timedelta(days=1):
                continue
            c_start = max(rs, p_start)
            c_end = min(re_, p_end)
            intervals.append((c_start, c_end))
            # COV03-M17 (S4A): record WHICH report contributed WHICH
            # clipped interval, so consumers can distinguish the
            # all-valid set from the actually-contributing set.
            contributions.append({
                "report_id": int(inst["id"]),
                "period_start": rs.isoformat(),
                "period_end": re_.isoformat(),
                "contribution_start": c_start.isoformat(),
                "contribution_end": c_end.isoformat(),
            })
        intervals.sort(key=lambda pair: (pair[0], pair[1]))
        gaps = []
        cursor = p_start
        for iv_s, iv_e in intervals:
            if iv_s > cursor:
                gaps.append((cursor, iv_s - timedelta(days=1)))
            if iv_e + timedelta(days=1) > cursor:
                cursor = iv_e + timedelta(days=1)
        if cursor <= p_end:
            gaps.append((cursor, p_end))
        covered = []
        for iv_s, iv_e in intervals:
            if covered and iv_s <= covered[-1][1] + timedelta(days=1):
                if iv_e > covered[-1][1]:
                    covered[-1] = (covered[-1][0], iv_e)
            else:
                covered.append((iv_s, iv_e))
        return {
            "complete": len(gaps) == 0,
            "gaps": [
                {"start": g[0].isoformat(), "end": g[1].isoformat()}
                for g in gaps
            ],
            "valid_report_ids": valid_ids,
            # COV03-M17 (S4A): the four-way distinction for consumers:
            # all valid reports of the contract / the reports that
            # actually contribute coverage to THIS period / their
            # contribution intervals (per-report mapping + merged
            # union) / the uncovered gap intervals (gaps, above).
            "all_valid_report_ids": list(valid_ids),
            "contributing_report_ids": [
                c["report_id"] for c in contributions
            ],
            "contributions": contributions,
            "covered_intervals": [
                {"start": c[0].isoformat(), "end": c[1].isoformat()}
                for c in covered
            ],
        }


    # ------------------------------------------------------------------
    # S4B (FIX-D-B, COV03-M14/M15/M16): report-exemption lifecycle.
    # Q1 ruling B: eligibility is judged at the REAL renewal fact time,
    # not at determination-record time and not at evaluation time.
    # Q3 ruling B: zero-schema structured binding in basis_evidence.
    # Q7: three-way invalidation, revalidated at consumption time.
    # These helpers only CONSUME the Valid/Complete predicates
    # (_report_valid_check / _explanation_and_delivery_at); they do
    # not redefine them (package A owns those predicates).
    # ------------------------------------------------------------------
    def _s4b_parse_fact(value):
        if value is None or isinstance(value, (datetime, date)):
            return value
        if isinstance(value, tuple):
            return value
        if isinstance(value, str):
            try:
                return _check_fact_time(value, "fact")
            except Exception:
                return None
        return None

    def _s4b_not_after(fact, cutoff):
        parsed = _s4b_parse_fact(fact)
        if parsed is None or cutoff is None:
            return False
        return _fact_not_after(parsed, cutoff)

    def _s4b_provably_after(fact, cutoff):
        """True only when fact is PROVABLY later than cutoff under
        the S4B interval semantics (fact's earliest instant is after
        cutoff's latest instant). Same-day / precision-indeterminate
        pairs are NOT provably after (and not provably before)."""
        f = _s4b_parse_fact(fact)
        c = _s4b_parse_fact(cutoff)
        if f is None or c is None:
            return False
        f_lo, _f_hi = _fact_interval(f)
        _c_lo, c_hi = _fact_interval(c)
        return f_lo > c_hi

    def _annual_duty_proven(db, contract_id, period_end):
        """S4-R2-04 (COV04-M13): independent historical applicability
        evidence for an annual period of a contract whose termination
        date is unknown -- a credible business fact proving the
        contract was in force at the period's maturity: a conclusion
        event of this contract dated on/after the period end, or a
        Valid issued report whose own period reaches the period end.
        The contract's start_date and its current ENDED status alone
        never prove continued force."""
        for ev in db.execute(
                """SELECT fact_at, fact_date, fact_precision FROM conclusion_events
                   WHERE tenant_id=? AND contract_id=?""",
                (TENANT_ID, contract_id)).fetchall():
            d = _event_fact_date(_ce_fact(ev), ev["fact_precision"])
            if d is not None and d >= period_end:
                return True
        for inst in db.execute(
                """SELECT * FROM document_instances
                   WHERE tenant_id=? AND management_contract_id=?
                     AND document_type IN ('PERIODIC_REPORT', 'FINAL_REPORT')
                     AND status='ISSUED'""",
                (TENANT_ID, contract_id)).fetchall():
            srefs = _parse_json(inst["subject_refs"], {})
            if not isinstance(srefs, dict):
                continue
            rs = _as_date(srefs.get("period_start"))
            re_ = _as_date(srefs.get("period_end"))
            if rs is None or re_ is None or re_ < period_end or rs > period_end:
                continue
            ok, _r = _report_valid_check(db, inst)
            if ok:
                return True
        return False

    def _s4b_valid_at_cutoff(db, inst, cutoff):
        ok, _reasons = _report_valid_check(db, inst)
        if not ok:
            return False
        # S4-R1-02 (COV03-M14): current Valid is not enough -- every
        # OTHER necessary condition must also be provable AT the
        # renewal cutoff. In particular each item's proof source must
        # already have been confirmed by the cutoff (a settlement
        # FINALIZED only after the renewal, or a proving document
        # issued only after it, cannot retroactively create
        # renewal-time eligibility). Sources whose confirmation time
        # cannot be proven are treated as not provable at the cutoff
        # inside _report_fact_ref_valid(at_cutoff=...).
        snap = _parse_json(inst["content_snapshot"], {})
        impl_items = snap.get("implementation_items") \
            if isinstance(snap, dict) else None
        entries = []
        if isinstance(impl_items, dict):
            entries = list(impl_items.items())
        elif isinstance(impl_items, list):
            entries = [
                (it.get("item") or it.get("item_key") or it.get("name"), it)
                if isinstance(it, dict) else (None, it)
                for it in impl_items
            ]
        for key, item in entries:
            if not isinstance(item, dict):
                continue
            st = item.get("status")
            if st in ("IMPLEMENTED", "DONE"):
                ref = (item.get("evidence_ref") or item.get("fact_ref")
                       or item.get("basis_ref") or item.get("evidence"))
                if not _report_fact_ref_valid(
                        db, inst, ref, item_key=key,
                        proof="IMPLEMENTED", at_cutoff=cutoff):
                    return False
            elif st == "NOT_APPLICABLE":
                basis = (item.get("na_basis")
                         or item.get("applicability_basis")
                         or item.get("basis") or item.get("note"))
                if basis and not _report_fact_ref_valid(
                        db, inst, basis, item_key=key,
                        proof="NOT_APPLICABLE", at_cutoff=cutoff):
                    return False
        return _explanation_and_delivery_at(
            db, inst,
            lambda fact: fact is not None and _s4b_not_after(fact, cutoff))

    def _s4b_complete_at_cutoff(db, contract_id, period_start, period_end, cutoff):
        p_start = _as_date(period_start)
        p_end = _as_date(period_end)
        rows = db.execute(
            """SELECT * FROM document_instances
               WHERE tenant_id=? AND management_contract_id=?
                 AND document_type IN ('PERIODIC_REPORT', 'FINAL_REPORT')
                 AND status='ISSUED'
               ORDER BY id""",
            (TENANT_ID, contract_id),
        ).fetchall()
        intervals = []
        contributing = []
        for inst in rows:
            if not _s4b_valid_at_cutoff(db, inst, cutoff):
                continue
            srefs = _parse_json(inst["subject_refs"], {})
            if not isinstance(srefs, dict):
                continue
            rs = _as_date(srefs.get("period_start"))
            re_ = _as_date(srefs.get("period_end"))
            if rs is None or re_ is None or re_ < rs:
                continue
            if re_ < p_start or rs > p_end:
                continue
            if re_ > _add_years_date(rs, 1) - timedelta(days=1):
                continue
            intervals.append((max(rs, p_start), min(re_, p_end)))
            contributing.append({
                "instance_id": int(inst["id"]),
                "period_start": rs.isoformat(),
                "period_end": re_.isoformat(),
            })
        intervals.sort(key=lambda pair: (pair[0], pair[1]))
        gaps = []
        cursor = p_start
        for iv_s, iv_e in intervals:
            if iv_s > cursor:
                gaps.append((cursor, iv_s - timedelta(days=1)))
            if iv_e + timedelta(days=1) > cursor:
                cursor = iv_e + timedelta(days=1)
        if cursor <= p_end:
            gaps.append((cursor, p_end))
        return {
            "complete": len(gaps) == 0,
            "gaps": [{"start": g[0].isoformat(), "end": g[1].isoformat()} for g in gaps],
            "contributing_reports": contributing,
        }

    def _s4b_renewal_cutoff(ce):
        """The credible cutoff fact of a renewal event, or None when
        its time cannot be determined at the recorded precision
        (never fabricate a time-of-day)."""
        prec = ce["fact_precision"]
        if prec == "DATETIME":
            parsed = _s4b_parse_fact(ce["fact_at"])
            return parsed if isinstance(parsed, datetime) else None
        if prec == "DATE":
            return _event_fact_date(_ce_fact(ce), prec)
        return None

    def _s4b_renewal_snapshot(ce):
        prec = ce["fact_precision"]
        if prec == "DATETIME":
            parsed = _s4b_parse_fact(ce["fact_at"])
            return parsed.isoformat() if isinstance(parsed, datetime) else None
        if prec == "DATE":
            d = _event_fact_date(_ce_fact(ce), prec)
            return d.isoformat() if d is not None else None
        return None

    def _s4b_binding_of(row):
        raw = row["basis_evidence"]
        if isinstance(raw, str) and raw.lstrip().startswith("{"):
            try:
                obj = json.loads(raw)
            except ValueError:
                return None
            if isinstance(obj, dict) and obj.get("binding_kind") == "S4B_REPORT_EXEMPTION_V1":
                return obj
        return None

    def _s4b_invalidation_of(row):
        raw = row["invalidation_reason"]
        if isinstance(raw, str) and raw.lstrip().startswith("{"):
            try:
                obj = json.loads(raw)
            except ValueError:
                return None
            if isinstance(obj, dict) and isinstance(obj.get("s4b_invalidation"), dict):
                return obj["s4b_invalidation"]
        return None

    def _s4b_exemption_covers(db, row, period_start, period_end):
        """Consumption-time revalidation (M15/M16): an EXEMPT row
        eliminates ONLY the specific obligation period fully inside
        its system-derived applicable period, and only while its
        bound facts still hold NOW: same real RENEWAL event (same
        contract, kind, precision and fact time), and the bound
        contributing reports still complete the window AT the
        renewal cutoff. Manual invalidation is honoured by kind:
        ORIGINAL_ERROR erases retroactively; EXPIRY_NATURAL /
        FUTURE_REVOCATION only for periods ending before the
        effective date; an unstructured legacy invalidation fails
        closed. The original row is never mutated here."""
        if row["determination"] != "EXEMPT":
            return False
        # S4-R2-03 (COV03-M16): the correction LINEAGE supersedes --
        # ANY structured determination that corrects THIS row (EXEMPT
        # or not) replaces it, so in a multi-generation chain
        # (E1 EXEMPT -> E2 EXEMPT -> E3 NOT_EXEMPT) neither E1 (its
        # corrector E2 exists) nor E2 (its corrector E3 exists) may
        # be consumed again. The original rows are retained unmutated
        # (history preserved); no report VOID is involved.
        for other in db.execute(
                """SELECT * FROM report_exemption_determinations
                   WHERE tenant_id=? AND contract_id=?""",
                (TENANT_ID, int(row["contract_id"]))).fetchall():
            ob = _s4b_binding_of(other)
            if ob is not None and                     ob.get("corrects_exemption_id") == int(row["id"]):
                return False
        binding = _s4b_binding_of(row)
        if binding is None:
            return False
        preserved = False
        if row["invalidated_at"] is not None:
            inv = _s4b_invalidation_of(row)
            if inv is None:
                return False
            kind = inv.get("kind")
            if kind == "ORIGINAL_ERROR":
                return False
            if kind in ("EXPIRY_NATURAL", "FUTURE_REVOCATION"):
                eff = _s4b_parse_fact(inv.get("effective_at"))
                if isinstance(eff, datetime):
                    eff_date = _jst_date(eff)
                elif type(eff) is date:
                    eff_date = eff
                else:
                    return False
                if not (period_end < eff_date):
                    return False
                # S4-R2-03 (COV03-M16): a FUTURE_REVOCATION /
                # EXPIRY_NATURAL invalidation preserves the lawful
                # effect for periods ending before the change takes
                # effect. The automatic revalidation below must
                # therefore NOT re-judge such a period by the
                # reports' CURRENT state (a report destroyed by the
                # very subsequent change cannot retroactively erase
                # the pre-change period); it is judged by the
                # binding's recorded renewal-time coverage plus the
                # destruction-timing guard in the preserved branch.
                preserved = True
            else:
                return False
        win = binding.get("window") or {}
        ws = _as_date(win.get("start"))
        we = _as_date(win.get("end"))
        if ws is None or we is None:
            return False
        if not (ws <= period_start and period_end <= we):
            return False
        ce_id = binding.get("renewal_event_id")
        if not _is_int(ce_id):
            return False
        ce = db.execute(
            "SELECT * FROM conclusion_events WHERE tenant_id=? AND id=?",
            (TENANT_ID, ce_id),
        ).fetchone()
        if ce is None or int(ce["contract_id"]) != int(row["contract_id"]) \
                or ce["event_kind"] != "RENEWAL":
            return False
        if binding.get("renewal_fact_precision") != ce["fact_precision"]:
            return False
        if binding.get("renewal_fact_at") != _s4b_renewal_snapshot(ce):
            return False
        cutoff = _s4b_renewal_cutoff(ce)
        if cutoff is None:
            return False
        if preserved:
            conds = binding.get("conditions") or {}
            if not conds.get("coverage_complete_at_renewal"):
                return False
            bound_ids = {c.get("instance_id") for c in
                         (binding.get("contributing_reports") or [])}
            if not bound_ids:
                return False
            for bid in bound_ids:
                inst = db.execute(
                    """SELECT * FROM document_instances
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, bid),
                ).fetchone()
                if inst is None:
                    return False
                if inst["status"] == "ISSUED":
                    continue
                if inst["status"] == "VOID":
                    vd = _s4b_parse_fact(inst["voided_at"])
                    vdate = _jst_date(vd) if isinstance(vd, datetime) else vd
                    if vdate is None or vdate <= period_end:
                        return False
                    continue
                if inst["status"] == "CORRECTED":
                    child = db.execute(
                        """SELECT created_at FROM document_instances
                           WHERE tenant_id=? AND supersedes_instance_id=?
                           ORDER BY id LIMIT 1""",
                        (TENANT_ID, bid),
                    ).fetchone()
                    if child is None:
                        return False
                    cd = _s4b_parse_fact(child["created_at"])
                    cdate = _jst_date(cd) if isinstance(cd, datetime) else cd
                    if cdate is None or cdate <= period_end:
                        return False
                    continue
                return False
            return True
        cov = _s4b_complete_at_cutoff(db, int(row["contract_id"]), ws, we, cutoff)
        if not cov["complete"]:
            return False
        bound_ids = {c.get("instance_id") for c in (binding.get("contributing_reports") or [])}
        cur_ids = {c["instance_id"] for c in cov["contributing_reports"]}
        if not bound_ids.issubset(cur_ids):
            return False
        return True

    @router.get("/reports/periods", dependencies=[Depends(g104_read)])
    def get_report_periods(contract_id: Optional[int] = None,
                           count: int = 1,
                           start_date: Optional[str] = None):
        if count < 1 or count > 100:
            invalid("count は1〜100の範囲で指定してください")
        with connect() as db:
            if start_date is not None:
                base_start = _check_date(start_date, "start_date")
            elif contract_id is not None:
                contract = get(db, "management_contracts", contract_id)
                ce = db.execute(
                    """SELECT fact_at, fact_date, fact_precision FROM conclusion_events
                       WHERE tenant_id=? AND contract_id=?
                       ORDER BY fact_at ASC, id ASC LIMIT 1""",
                    (TENANT_ID, contract_id),
                ).fetchone()
                base_start = (
                    _event_fact_date(_ce_fact(ce), ce["fact_precision"])
                    if ce is not None else _as_date(contract["start_date"])
                )
            else:
                invalid("contract_id または start_date を指定してください")
            periods = report_periods(base_start, count)
            return {
                "start_date": base_start.isoformat(),
                "periods": [
                    {
                        "period_no": idx + 1,
                        "period_start": ps.isoformat(),
                        "period_end": pe.isoformat(),
                    }
                    for idx, (ps, pe) in enumerate(periods)
                ],
            }

    @router.get("/criteria/report-valid", dependencies=[Depends(g104_read)])
    def get_report_valid(instance_id: int):
        with connect() as db:
            inst = get(db, "document_instances", instance_id)
            ok, reasons = _report_valid_check(db, inst)
            return {"instance_id": instance_id, "valid": ok, "reasons": reasons}

    @router.get("/criteria/report-complete", dependencies=[Depends(g104_read)])
    def get_report_complete(contract_id: int, period_start: str, period_end: str):
        p_s = _check_date(period_start, "period_start")
        p_e = _check_date(period_end, "period_end")
        if p_e < p_s:
            invalid("period_end は period_start 以降である必要があります")
        with connect() as db:
            get(db, "management_contracts", contract_id)
            return _report_complete_check(db, contract_id, p_s, p_e)

    @router.post("/report-exemptions", status_code=201)
    def create_report_exemption_request(payload: dict, actor=Depends(hq_finance)):
        values = body_of(
            payload, ("contract_id", "applicable_period", "basis_evidence"),
            required=("contract_id", "basis_evidence"),
        )
        if not _is_int(values["contract_id"]):
            invalid("contract_id は整数で指定してください")
        _check_str(values["basis_evidence"], "basis_evidence", 10000)
        if values.get("applicable_period") is not None:
            _check_str(values["applicable_period"], "applicable_period", 64)

        def operation(db):
            get(db, "management_contracts", values["contract_id"])
            row_id = insert(db, actor, "report_exemption_determinations", dict(
                contract_id=values["contract_id"],
                determination="NOT_EXEMPT",
                basis_evidence=f"{values['basis_evidence']} [PENDING_EXECUTIVE_DETERMINATION]",
                determined_by=actor.user_id,
                determined_at=_now_utc(),
                applicable_period=values.get("applicable_period"),
            ))
            audit104(
                db, actor, "g104.report_exemptions.create",
                "report_exemption_determinations", row_id,
                ref=f"contract:{values['contract_id']}",
            )
            return dict(get(db, "report_exemption_determinations", row_id))

        return write(operation)

    @router.post("/report-exemptions/determine", status_code=201)
    def determine_report_exemption(payload: dict, actor=Depends(executive)):
        values = body_of(
            payload, ("contract_id", "applicable_period", "basis_evidence",
                      "corrects_exemption_id"),
            required=("contract_id", "basis_evidence"),
        )
        if not _is_int(values["contract_id"]):
            invalid("contract_id は整数で指定してください")
        _check_str(values["basis_evidence"], "basis_evidence", 10000)
        if values.get("applicable_period") is not None:
            _check_str(values["applicable_period"], "applicable_period", 64)
        if values.get("corrects_exemption_id") is not None and not _is_int(
                values["corrects_exemption_id"]):
            invalid("corrects_exemption_id は整数で指定してください")

        def operation(db):
            cid = values["contract_id"]
            get(db, "management_contracts", cid)
            fail_reasons = []
            # S4B (Q3 ruling B): structured binding, zero schema. The
            # stored basis_evidence is a machine-parseable JSON binding
            # (real same-contract RENEWAL event id, the reports that
            # actually participated, the conditions applied); the
            # caller's free text is preserved inside it, never parsed
            # back out of natural language.
            binding = {
                "binding_kind": "S4B_REPORT_EXEMPTION_V1",
                "caller_basis_evidence": values["basis_evidence"],
                "renewal_event_id": None,
                "renewal_fact_precision": None,
                "renewal_fact_at": None,
                "renewal_fact_date": None,
                "window": None,
                "contributing_reports": [],
                "conditions": {},
                "corrects_exemption_id": values.get("corrects_exemption_id"),
            }
            derived_period = None

            if values.get("corrects_exemption_id") is not None:
                orig = db.execute(
                    """SELECT * FROM report_exemption_determinations
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, values["corrects_exemption_id"]),
                ).fetchone()
                if orig is None or int(orig["contract_id"]) != int(cid):
                    invalid("corrects_exemption_id が対象契約の判定を指していません")

            renewal_ce = db.execute(
                """SELECT * FROM conclusion_events
                   WHERE tenant_id=? AND contract_id=? AND event_kind='RENEWAL'
                   ORDER BY fact_at DESC, id DESC LIMIT 1""",
                (TENANT_ID, cid),
            ).fetchone()
            if renewal_ce is None:
                fail_reasons.append("更新締結事実（RENEWAL conclusion_event）が存在しません")
            else:
                binding["renewal_event_id"] = int(renewal_ce["id"])
                binding["renewal_fact_precision"] = renewal_ce["fact_precision"]
                binding["renewal_fact_at"] = _s4b_renewal_snapshot(renewal_ce)
                renewal_date = _event_fact_date(_ce_fact(renewal_ce), renewal_ce["fact_precision"])
                binding["renewal_fact_date"] = renewal_date.isoformat() if renewal_date else None
                # PATCH-04-09: an UNKNOWN-precision renewal carries no
                # fact value at all, so no window can be derived; the
                # determination then fails closed via the S4B-M14
                # cutoff path below instead of crashing here.
                if renewal_date is not None:
                    win_start = _add_years_date(renewal_date, -1)
                    win_end = renewal_date - timedelta(days=1)
                    derived_period = f"{win_start.isoformat()}..{win_end.isoformat()}"
                    binding["window"] = {"start": win_start.isoformat(), "end": win_end.isoformat()}
                # S4B (Q1 ruling B): eligibility is judged at the REAL
                # renewal fact time. A report counts only if its
                # delivery+explanation actually completed no later
                # than the renewal fact (precision-aware: a DATE
                # renewal cannot prove same-day order). Late
                # fulfillment may complete the report obligation
                # itself, but never retroactively creates eligibility.
                cutoff = _s4b_renewal_cutoff(renewal_ce)
                if cutoff is None:
                    fail_reasons.append(
                        "更新事実の時刻精度が不明のため、更新時点の免除資格を証明できません（S4B-M14）")
                    binding["conditions"]["coverage_complete_at_renewal"] = False
                else:
                    cov = _s4b_complete_at_cutoff(db, cid, win_start, win_end, cutoff)
                    binding["contributing_reports"] = cov["contributing_reports"]
                    binding["conditions"]["coverage_complete_at_renewal"] = cov["complete"]
                    binding["conditions"]["coverage_gaps_at_renewal"] = cov["gaps"]
                    if not cov["complete"]:
                        fail_reasons.append(
                            f"更新時点までに交付＋説明が完了した報告書で"
                            f"更新前1年間（{win_start}〜{win_end}）を連続カバーできていません"
                        )

            # S4-R1-02 (COV03-M14): the unfinished-report check is
            # rebuilt AT the renewal instant, never from current
            # state. A report counts as blocking at the renewal only
            # when it already existed at the cutoff (record creation
            # no later than the cutoff) and had not been issued by
            # the cutoff: a draft created after the renewal for the
            # next period cannot negate established eligibility
            # (B02), and a report that was pending at the renewal
            # still blocks even after it is later issued/completed
            # (B03). CORRECTED rows block when no successor had been
            # issued by the cutoff. Existence/issuance are compared
            # at the renewal fact's own precision via the S4B fact
            # comparison (same-day order unprovable fails closed,
            # Q1-B semantics preserved).
            pending_reports = []
            cutoff = _s4b_renewal_cutoff(renewal_ce) \
                if renewal_ce is not None else None
            if cutoff is not None:
                all_reports = db.execute(
                    """SELECT * FROM document_instances
                       WHERE tenant_id=? AND management_contract_id=?
                         AND document_type IN ('PERIODIC_REPORT', 'FINAL_REPORT')
                       ORDER BY id""",
                    (TENANT_ID, cid),
                ).fetchall()
                for pr in all_reports:
                    created = _s4b_parse_fact(pr["created_at"])
                    if created is not None and _s4b_provably_after(
                            created, cutoff):
                        continue
                    issued = _s4b_parse_fact(pr["issued_at"])
                    issued_by = issued is not None and _s4b_not_after(
                        issued, cutoff)
                    if pr["status"] == "CORRECTED":
                        # S4-R2-02 (COV03-M14): an already-issued
                        # report that entered an unfinished correction
                        # BEFORE the cutoff blocks by its historical
                        # state at the cutoff -- the original issued_at
                        # must not skip this check. The correction's
                        # own timing is proven by its successor draft:
                        # a correction provably initiated only after
                        # the cutoff does not block (B05), and a
                        # correction completed by a successor issued
                        # by the cutoff does not block either.
                        children = db.execute(
                            """SELECT * FROM document_instances
                               WHERE tenant_id=? AND supersedes_instance_id=?
                               ORDER BY id""",
                            (TENANT_ID, pr["id"]),
                        ).fetchall()
                        if children:
                            child_created = _s4b_parse_fact(
                                children[0]["created_at"])
                            if child_created is not None and \
                                    _s4b_provably_after(child_created, cutoff):
                                continue
                            if any(
                                    r2["status"] == "ISSUED" and _s4b_not_after(
                                        _s4b_parse_fact(r2["issued_at"]), cutoff)
                                    for r2 in children):
                                continue
                            pending_reports.append(pr)
                        else:
                            # CORRECTED with no successor record: the
                            # unfinished correction cannot be proven
                            # to have arisen only after the cutoff --
                            # fail closed.
                            pending_reports.append(pr)
                        continue
                    if issued_by:
                        continue
                    # Existed at the cutoff (or existence cannot be
                    # disproven at the recorded precision -- a
                    # same-day DATE ambiguity never counts as proven
                    # absence) and not issued by it: an unfinished
                    # report at the renewal.
                    pending_reports.append(pr)
            for pr in pending_reports:
                if pr["status"] in ("DRAFT", "ISSUED", "VOID"):
                    fail_reasons.append(
                        f"未発行（DRAFT）の報告書（id={pr['id']}）が残存しています"
                    )
                else:
                    fail_reasons.append(
                        f"訂正中（CORRECTED）の報告書（id={pr['id']}）の後続発行が未完了です"
                    )
            binding["conditions"]["no_pending_reports"] = not any(
                "未発行" in r or "訂正中" in r for r in fail_reasons)

            determination = "NOT_EXEMPT" if fail_reasons else "EXEMPT"
            binding["determination"] = determination
            binding["fail_reasons"] = fail_reasons
            # S4B (Q3): applicable_period is DERIVED from the renewal
            # fact by the system. A caller-supplied period that
            # disagrees is overridden by the derived value and the
            # override is left on record in the binding.
            binding["caller_applicable_period"] = values.get("applicable_period")
            binding["applicable_period"] = derived_period
            binding["applicable_period_overridden"] = bool(
                derived_period is not None
                and values.get("applicable_period") is not None
                and values.get("applicable_period") != derived_period)
            stored_period = derived_period if derived_period is not None \
                else values.get("applicable_period")

            row_id = insert(db, actor, "report_exemption_determinations", dict(
                contract_id=cid,
                determination=determination,
                basis_evidence=canonical_json(binding),
                determined_by=actor.user_id,
                determined_at=_now_utc(),
                applicable_period=stored_period,
            ))
            audit104(
                db, actor, "g104.report_exemptions.determine",
                "report_exemption_determinations", row_id,
                ref=f"contract:{cid}:{determination}",
            )
            return dict(get(db, "report_exemption_determinations", row_id))

        return write(operation)

    @router.post("/report-exemptions/{exemption_id}/invalidate")
    def invalidate_report_exemption(exemption_id: int, payload: dict,
                                    actor=Depends(manager)):
        values = body_of(
            payload, ("invalidation_reason", "reason", "invalidation_kind",
                      "end_kind", "classification", "effective_at",
                      "effective_basis_ref"),
        )
        reason = values.get("invalidation_reason") or values.get("reason")
        _check_str(reason, "invalidation_reason", 10000)
        # S4B (Q7 three-way classification): ORIGINAL_ERROR /
        # EXPIRY_NATURAL / FUTURE_REVOCATION. Default when the caller
        # does not classify: FUTURE_REVOCATION effective at the
        # invalidation instant (never retroactive by default).
        kind = (values.get("invalidation_kind") or values.get("end_kind")
                or values.get("classification") or "FUTURE_REVOCATION")
        if kind not in ("ORIGINAL_ERROR", "EXPIRY_NATURAL", "FUTURE_REVOCATION"):
            invalid("invalidation_kind が正しくありません（ORIGINAL_ERROR / EXPIRY_NATURAL / FUTURE_REVOCATION）")
        eff_raw = values.get("effective_at")

        def operation(db):
            row = get(db, "report_exemption_determinations", exemption_id, lock=True)
            if row["invalidated_at"] is not None:
                conflict("この報告書免除判定は既に失効しています")
            now = _now_utc()
            # S4-R2-03 (COV03-M16): a FUTURE_REVOCATION may carry a
            # credible actual-change basis -- a typed reference to a
            # real fact of THIS contract (a conclusion event, or an
            # ISSUED document of the contract) whose own fact time is
            # the actual change time and is provably AFTER the
            # exemption's renewal fact (a subsequent change, never a
            # retroactive rewrite to/before the eligibility origin).
            # With such a basis the FACT time governs, and the
            # registration time (now) must not overwrite it. Without
            # one, a caller-supplied past date is still clamped to
            # the registration instant (no backdating).
            basis_eff_iso = None
            basis_ref = values.get("effective_basis_ref")
            if kind == "FUTURE_REVOCATION" and isinstance(basis_ref, str):
                m2 = re.fullmatch(
                    r"(conclusion_event|document_instance):(\d+)",
                    basis_ref.strip())
                if m2:
                    cand = None
                    if m2.group(1) == "conclusion_event":
                        ev = db.execute(
                            """SELECT * FROM conclusion_events
                               WHERE tenant_id=? AND id=?""",
                            (TENANT_ID, int(m2.group(2))),
                        ).fetchone()
                        if ev is not None and int(ev["contract_id"]) == int(
                                row["contract_id"]):
                            cand = _s4b_parse_fact(_ce_fact(ev))
                    else:
                        doc = db.execute(
                            """SELECT * FROM document_instances
                               WHERE tenant_id=? AND id=?""",
                            (TENANT_ID, int(m2.group(2))),
                        ).fetchone()
                        if doc is not None and int(
                                doc["management_contract_id"]) == int(
                                row["contract_id"]) \
                                and doc["status"] == "ISSUED":
                            cand = _s4b_parse_fact(doc["issued_at"])
                    if cand is not None:
                        bind0 = _s4b_binding_of(row)
                        ren = _s4b_parse_fact(
                            (bind0 or {}).get("renewal_fact_at"))
                        if ren is not None and _fact_before(ren, cand):
                            basis_eff_iso = cand.isoformat()
            if kind == "EXPIRY_NATURAL":
                # S4-R1-03-C (COV03-M16): natural expiry is a fact of
                # the applicable period itself. Its effective time is
                # ALWAYS derived here from the period (the day after
                # the derived applicable period ends); a
                # caller-supplied effective_at may neither advance
                # nor delay it and is ignored for this kind.
                ap = row["applicable_period"] or ""
                m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})", ap.strip())
                if m:
                    eff_iso = (_as_date(m.group(2)) + timedelta(days=1)).isoformat()
                else:
                    eff_iso = now.date().isoformat()
            elif basis_eff_iso is not None:
                eff_iso = basis_eff_iso
            elif eff_raw is not None:
                eff = _check_fact_time(eff_raw, "effective_at")
                eff_iso = eff.isoformat() if eff is not None else None
                if kind == "FUTURE_REVOCATION" and eff is not None:
                    # S4-R1-03-C: a future revocation takes effect at
                    # the actual condition change; a caller date in
                    # the past may not backdate it (no retroactive
                    # revocation) -- it is clamped to the invalidation
                    # instant, never earlier.
                    eff_dt = eff if isinstance(eff, datetime) else \
                        datetime(eff.year, eff.month, eff.day)
                    if eff_dt < now:
                        eff_iso = now.isoformat()
            elif kind == "ORIGINAL_ERROR":
                binding = _s4b_binding_of(row)
                eff_iso = (binding or {}).get("renewal_fact_at") or now.isoformat()
            else:
                eff_iso = now.isoformat()
            # The original determination row and its basis are kept;
            # only invalidated_at / invalidation_reason are written,
            # the latter as a structured, parseable record.
            stored_reason = canonical_json({
                "s4b_invalidation": {
                    "kind": kind,
                    "reason": reason,
                    "effective_at": eff_iso,
                    "effective_basis_ref": (
                        basis_ref if basis_eff_iso is not None else None),
                    "invalidated_at": now.isoformat(),
                },
                "reason_text": reason,
            })
            update(db, actor, "report_exemption_determinations", row, dict(
                invalidated_at=now,
                invalidation_reason=stored_reason,
            ))
            audit104(
                db, actor, "g104.report_exemptions.invalidate",
                "report_exemption_determinations", exemption_id, note=reason,
            )
            return dict(get(db, "report_exemption_determinations", exemption_id))

        return write(operation)

    @router.get("/report-exemptions", dependencies=[Depends(g104_read)])
    def list_report_exemptions(contract_id: Optional[int] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if contract_id is not None:
            clauses.append("contract_id=?")
            args.append(contract_id)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM report_exemption_determinations
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # S11: Complaints classification, actions, case links, report set
    # ------------------------------------------------------------------
    def _complaint_view(row):
        return _deserialize_row(row, ("classification_history",))

    def _derive_complaint_status(actions):
        """S3-R1-06: thin alias of the single module-level derivation
        core (derive_complaint_status); see its contract there."""
        return derive_complaint_status(actions)

    def _strict_unknown_flag(values, *, default=False):
        """FIX-E (COV04-M09): occurred_unknown is a strict JSON boolean.
        Strings/numbers are rejected, never coerced via bool()."""
        if "occurred_unknown" not in values:
            return default
        value = values["occurred_unknown"]
        if type(value) is not bool:
            invalid("occurred_unknown は真偽値（true/false）で指定してください")
        return value

    def _complaint_manager(complaint_id: int = None,
                           actor=Depends(require_actor)):
        """FIX-E (COV04-M16): manager gate for complaint write paths;
        role rejections leave an independent REJECTED audit record
        (frozen Sec.14.4 list: unauthorized access attempts).
        S3-R3-08-B: the gate fires BEFORE any business lookup, so the
        complaint_id in the URL is an UNVERIFIED REQUEST TARGET, not a
        confirmed business object -- the audit records it as exactly
        that (object_id = the requested id, explicitly marked
        UNVERIFIED_REQUEST_TARGET), instead of dropping it."""
        if role_of(actor) not in ("manager", "executive"):
            reject_audit(actor, "g104.complaints.access.rejected",
                         "complaints", complaint_id,
                         "role gate: manager/executive required",
                         extra={
                             "target_verification":
                                 "UNVERIFIED_REQUEST_TARGET",
                             "requested_object_id": complaint_id,
                         })
            raise HTTPException(403, "この操作を行う権限がありません")
        return actor

    def _record_impacts(db, actor, complaint_id, *, impact_key,
                        operation, contract_ids, spans):
        """S3-R1-08: g104-side caller of the single module-level
        impact core; the audit writer binds the core to this
        transaction's audit chain (same-transaction discipline)."""
        def write_audit(note, ref):
            audit104(
                db, actor, "g104.complaints.report_impact",
                "complaints", complaint_id,
                ref=ref, note=canonical_json(note),
            )
        return record_complaint_report_impacts_core(
            db, TENANT_ID, complaint_id, impact_key=impact_key,
            operation=operation, contract_ids=contract_ids, spans=spans,
            write_audit=write_audit,
        )

    def _relevance_span(occ_date, resolved_dt):
        """A complaint's relevance span for issued reports:
        (occurrence date, resolution date); either end None means
        open (unknown occurrence / not yet resolved)."""
        end = None
        if resolved_dt is not None:
            end = (_jst_date(resolved_dt)
                   if isinstance(resolved_dt, datetime) else resolved_dt)
        return (occ_date, end)

    def _complaint_occ_date(c):
        if c["occurred_unknown"] == 1 or c["occurred_at"] is None:
            return None
        return _jst_date(c["occurred_at"])

    def _materialize_legacy_actions(db, actor, crow):
        """S3-R3-05-A: first-write materialisation of a legacy row's
        own recorded facts (see legacy_materialization_rows). Runs
        inside the caller's transaction under the complaint row lock:
        if the append later fails, the materialisation rolls back
        with it -- no half-migrated state is ever left behind, and no
        manual migration step is needed."""
        existing = db.execute(
            """SELECT 1 FROM complaint_actions
               WHERE tenant_id=? AND complaint_id=? LIMIT 1""",
            (TENANT_ID, int(crow["id"])),
        ).fetchone()
        if existing is not None:
            return 0
        n = 0
        for vals in legacy_materialization_rows(crow):
            insert(db, actor, "complaint_actions", vals)
            n += 1
        return n

    def _actions_and_resolved(db, complaint_id):
        actions = db.execute(
            """SELECT * FROM complaint_actions
               WHERE tenant_id=? AND complaint_id=? ORDER BY id""",
            (TENANT_ID, complaint_id),
        ).fetchall()
        if not actions:
            crow = db.execute(
                """SELECT * FROM complaints
                   WHERE tenant_id=? AND id=?""",
                (TENANT_ID, complaint_id),
            ).fetchone()
            if crow is not None:
                actions = legacy_virtual_actions(crow)
        _, _, resolved_dt, _ = derive_complaint_status(actions)
        return actions, resolved_dt

    def _linked_contract_ids(db, complaint_id):
        return {
            int(r["management_contract_id"])
            for r in db.execute(
                """SELECT management_contract_id FROM complaint_case_links
                   WHERE tenant_id=? AND complaint_id=?""",
                (TENANT_ID, complaint_id),
            ).fetchall()
        }

    def _complaint_asof(db, c, period_end):
        """S3-R1-07: resolve classification and attribution AS OF a
        period end from the EXPLICIT segment history -- never by
        walking backwards from the current values.

        classification_history is an append-only segment list. Each
        non-correction entry states the full (class, contract) state
        taking effect at its recorded time; the FIRST entry is the
        determination of the original fact and stands from the
        occurrence. An ERROR_CORRECTION entry does not create a new
        segment: it rewrites the ONE prior segment it targets
        (corrects_history_index, or the latest prior segment when no
        target is named), so a later SUBSEQUENT_CHANGE keeps its own
        segment. Segments are walked FORWARD and the last segment
        effective on or before period_end governs."""
        hist = _parse_json(c["classification_history"], [])
        if not isinstance(hist, list) or not hist:
            return c["statutory_class"], c["management_contract_id"]
        entries = [e for e in hist if isinstance(e, dict)]
        if not entries:
            return c["statutory_class"], c["management_contract_id"]
        overrides = {}
        for i, e in enumerate(entries):
            if e.get("change_kind") != "ERROR_CORRECTION":
                continue
            target = e.get("corrects_history_index")
            if not _is_int(target) or not (0 <= target < i):
                target = None
                for j in range(i - 1, -1, -1):
                    if entries[j].get("change_kind") != "ERROR_CORRECTION":
                        target = j
                        break
            if target is not None:
                overrides[target] = e
        state_class = entries[0].get("from", "UNCLASSIFIED")
        state_contract = entries[0].get("from_contract_id")
        first_segment = True
        for i, e in enumerate(entries):
            if e.get("change_kind") == "ERROR_CORRECTION":
                continue
            if first_segment:
                eff_d = None
                first_segment = False
            else:
                at_raw = e.get("at")
                eff_d = None
                if isinstance(at_raw, str) and at_raw:
                    try:
                        eff_d = _jst_date(_check_datetime(at_raw, "at"))
                    except Exception:
                        eff_d = None
            if eff_d is not None and eff_d > period_end:
                continue
            src = overrides.get(i, e)
            if src.get("to") is not None:
                state_class = src["to"]
            if "to_contract_id" in src:
                state_contract = src["to_contract_id"]
        return state_class, state_contract

    def _complaint_period_facts(db, c, p_s, p_e):
        """S3-R1-07: the ONE as-of fact set for a complaint in a
        period -- consumed identically by report-set, complaint_gate,
        and the report derived-item probe. Unknown-time actions are
        excluded from every period bucket (their registration time is
        not an occurrence time) and reported separately."""
        asof_class, asof_contract = _complaint_asof(db, c, p_e)
        actions = db.execute(
            """SELECT * FROM complaint_actions
               WHERE tenant_id=? AND complaint_id=? ORDER BY id""",
            (TENANT_ID, int(c["id"])),
        ).fetchall()
        if not actions:
            actions = legacy_virtual_actions(c)
        valid = complaint_valid_actions(actions)
        unknown_actions = [
            a for a in valid if complaint_action_date(a) is None
        ]
        current_status, _, _, _ = derive_complaint_status(valid)
        end_status, _, _, _ = derive_complaint_status([
            a for a in valid
            if complaint_action_date(a) is not None
            and complaint_action_date(a) <= p_e
        ])
        start_status, _, _, _ = derive_complaint_status([
            a for a in valid
            if complaint_action_date(a) is not None
            and complaint_action_date(a) < p_s
        ])
        in_period = [
            a for a in valid
            if complaint_action_date(a) is not None
            and p_s <= complaint_action_date(a) <= p_e
        ]
        occ_unknown = c["occurred_unknown"] == 1 or c["occurred_at"] is None
        return {
            "asof_class": asof_class,
            "asof_contract": asof_contract,
            "valid_actions": valid,
            "unknown_actions": unknown_actions,
            "current_status": current_status,
            "start_status": start_status,
            "end_status": end_status,
            "in_period_actions": in_period,
            "resolved_in_period": any(
                a["action_type"] == "RESOLVED" for a in in_period),
            "occ_unknown": occ_unknown,
            "occ_date": (
                None if occ_unknown else _jst_date(c["occurred_at"])),
        }

    @router.get("/complaints/unassigned", dependencies=[Depends(g104_read)])
    def list_unassigned_complaints():
        with connect() as db:
            rows = db.execute(
                """SELECT * FROM complaints
                   WHERE tenant_id=? AND management_contract_id IS NULL
                   ORDER BY id""",
                (TENANT_ID,),
            ).fetchall()
            items = [_complaint_view(r) for r in rows]
            return {"count": len(items), "complaints": items}

    @router.get("/complaints/report-set", dependencies=[Depends(g104_read)])
    def get_complaints_report_set(contract_id: int,
                                  period_start: str,
                                  period_end: str):
        p_s = _check_date(period_start, "period_start")
        p_e = _check_date(period_end, "period_end")
        if p_e < p_s:
            invalid("period_end は period_start 以降である必要があります")
        with connect() as db:
            get(db, "management_contracts", contract_id)
            blockers = complaint_gate(db, contract_id, p_s, p_e)
            # FIX-E (COV04-M02): case links apply from their creation
            # (a subsequent fact); links created after the period end
            # do not rewrite that period's set.
            linked_ids = _linked_ids_asof(db, contract_id, p_e)
            all_rows = db.execute(
                """SELECT * FROM complaints
                   WHERE tenant_id=?
                   ORDER BY id""",
                (TENANT_ID,),
            ).fetchall()

            new_in_period = []
            carried_open = []
            continued = []
            resolved_in_period = []
            population = []
            unknown_occurred = []
            unknown_actions = []

            for c in all_rows:
                cid = int(c["id"])
                # S3-R1-07: one shared as-of fact set (also used by
                # the gate and the derived-item probe).
                facts = _complaint_period_facts(db, c, p_s, p_e)
                if facts["asof_class"] != "STATUTORY_TENANT":
                    continue
                is_direct = (
                    facts["asof_contract"] is not None
                    and int(facts["asof_contract"]) == int(contract_id)
                )
                if not (is_direct or cid in linked_ids):
                    continue

                c_view = _complaint_view(c)
                # S3-R2-06(3): the period view explicitly carries the
                # as-of classification and attribution it was selected
                # by, not only the current row's fields.
                c_view["asof_class"] = facts["asof_class"]
                c_view["asof_contract"] = facts["asof_contract"]
                # S3-R1-07 (COV04-M05): period-end and current status
                # are separate, explicitly named projections.
                c_view["derived_status"] = facts["current_status"]
                c_view["status_at_period_start"] = facts["start_status"]
                c_view["status_at_period_end"] = facts["end_status"]

                if facts["unknown_actions"]:
                    # Unknown-time actions are single-listed as
                    # uncertain facts: they enter NO period bucket.
                    u_view = dict(c_view)
                    u_view["unknown_action_count"] = len(
                        facts["unknown_actions"])
                    unknown_actions.append(u_view)

                if facts["occ_unknown"]:
                    # Unknown occurrence time stays unknown; never
                    # attributed to a period via receipt time.
                    unknown_occurred.append(c_view)
                    continue
                occ_d = facts["occ_date"]
                if occ_d > p_e:
                    continue

                if p_s <= occ_d <= p_e:
                    new_in_period.append(c_view)
                    population.append(c_view)
                elif occ_d < p_s and facts["start_status"] != "RESOLVED":
                    carried_open.append(c_view)
                    if facts["in_period_actions"]:
                        continued.append(c_view)
                    population.append(c_view)
                elif facts["in_period_actions"]:
                    continued.append(c_view)
                    population.append(c_view)

                if facts["resolved_in_period"]:
                    resolved_in_period.append(c_view)

            return {
                "contract_id": contract_id,
                "period_start": p_s.isoformat(),
                "period_end": p_e.isoformat(),
                "gate_blockers": blockers,
                "new_in_period": new_in_period,
                "carried_open": carried_open,
                "continued": continued,
                "resolved_in_period": resolved_in_period,
                "population": population,
                "unknown_occurred": unknown_occurred,
                "unknown_actions": unknown_actions,
            }

    @router.post("/complaints/{complaint_id}/classify")
    def classify_complaint(complaint_id: int, payload: dict,
                           actor=Depends(_complaint_manager)):
        # S3-R1-10: every rejection on this frozen Sec.14.4 path
        # leaves exactly ONE independent REJECTED audit record
        # (separate connection; it survives the business rollback).
        try:
            return _classify_complaint(complaint_id, payload, actor)
        except HTTPException as exc:
            reject_audit(actor, "g104.complaints.classify.rejected",
                         "complaints", complaint_id, str(exc.detail))
            raise

    def _classify_complaint(complaint_id, payload, actor):
        values = body_of(
            payload,
            (
                "statutory_class", "classification_note",
                "reporter_attribute", "occurred_at", "occurred_unknown",
                "management_contract_id", "attribution_reason",
                "change_kind", "corrects_history_index", "request_id",
            ),
            required=("statutory_class", "classification_note"),
        )
        if values["statutory_class"] not in COMPLAINT_CLASSES:
            invalid("statutory_class が正しくありません")
        _check_str(values["classification_note"], "classification_note", 10000)
        if values.get("reporter_attribute") is not None:
            _check_str(values["reporter_attribute"], "reporter_attribute", 16)
        # S3-R1-07: a change is either a SUBSEQUENT_CHANGE (a new
        # segment from the change time) or an ERROR_CORRECTION (a
        # rewrite of ONE prior segment, named by
        # corrects_history_index when the caller must say which).
        change_kind = values.get("change_kind", "SUBSEQUENT_CHANGE")
        if change_kind not in ("SUBSEQUENT_CHANGE", "ERROR_CORRECTION"):
            invalid("change_kind が正しくありません")
        if ("corrects_history_index" in values
                and change_kind != "ERROR_CORRECTION"):
            invalid("corrects_history_index は ERROR_CORRECTION のときのみ"
                    "指定できます")
        # COV04-M09 (CLOSED, kept): strict boolean + mutual exclusion.
        occ_touched = "occurred_at" in values or "occurred_unknown" in values
        occ_unknown = _strict_unknown_flag(values, default=False) \
            if "occurred_unknown" in values else False
        if occ_touched:
            if occ_unknown and values.get("occurred_at") is not None:
                invalid("occurred_unknown=true の場合 occurred_at は指定できません")
            if not occ_unknown and values.get("occurred_at") is None:
                invalid("occurred_unknown=false の場合 occurred_at が必要です")
        occ_at = (
            _check_datetime(values["occurred_at"], "occurred_at")
            if values.get("occurred_at") is not None and not occ_unknown
            else None
        )
        if "management_contract_id" in values and values["management_contract_id"] is not None:
            if not _is_int(values["management_contract_id"]):
                invalid("management_contract_id は整数で指定してください")
        # S3-R3-06-A: a stable request identity, when the caller
        # supplies one, is the ONLY retry identity for classify.
        request_id = values.get("request_id")
        if request_id is not None:
            _check_str(request_id, "request_id", 64)
        # S3-R4-04 / R4-06-A: the request identity binds the fields
        # the request ACTUALLY provided and their provided status,
        # captured here from the payload alone. Values derived from
        # the complaint's CURRENT state (its present attribution or
        # occurrence) must never rebuild the original request
        # identity at retry time: a field the caller omitted stays
        # "not provided" in the identity even when the first
        # processing followed the then-current business value.
        req_provided = {
            "management_contract_id":
                "management_contract_id" in values,
            "reporter_attribute": "reporter_attribute" in values,
            "attribution_reason": "attribution_reason" in values,
            "change_kind": "change_kind" in values,
            "corrects_history_index":
                "corrects_history_index" in values,
            "occurred_at": "occurred_at" in values,
            "occurred_unknown": "occurred_unknown" in values,
        }
        req_contract_id = values.get("management_contract_id")
        req_change_kind = values.get("change_kind")
        req_attribution_reason = values.get("attribution_reason")

        def operation(db):
            c = get(db, "complaints", complaint_id, lock=True)
            if (
                "management_contract_id" in values
                and values["management_contract_id"] is not None
            ):
                get(db, "management_contracts", values["management_contract_id"])

            new_contract_id = (
                values["management_contract_id"]
                if "management_contract_id" in values
                else c["management_contract_id"]
            )
            now = _now_utc()
            hist = _parse_json(c["classification_history"], [])
            if not isinstance(hist, list):
                hist = []
            corrects_index = values.get("corrects_history_index")
            if corrects_index is not None:
                if not _is_int(corrects_index) or not (
                        0 <= corrects_index < len(hist)):
                    invalid("corrects_history_index が履歴の範囲外です")
                # S3-R2-06(2): a correction must target a real fact
                # segment, never another ERROR_CORRECTION entry --
                # history resolution skips correction entries, so
                # correcting one would succeed with no effect.
                if hist[corrects_index].get("change_kind") == \
                        "ERROR_CORRECTION":
                    invalid("訂正対象が既に訂正記録そのものであるため、"
                            "訂正の訂正はできません（対象の実績セグメントを"
                            "指定してください）")
            # S3-R3-06-A: retry identity for classify is the stable
            # request identity, searched over the WHOLE segment
            # history (never only the last segment), comparing EVERY
            # mutable request field -- statutory class, contract,
            # note, change kind, correction target, reporter_attribute
            # and the occurrence payload at FULL datetime precision.
            # Same identity + same content: the original change is
            # returned, no second segment, no second impact -- even
            # when later changes have landed since. Same identity +
            # different content: an explicit conflict. No identity:
            # the request is a new fact change (content equality
            # alone NEVER makes two requests the same request).
            if request_id is not None:
                for e in hist:
                    if not isinstance(e, dict) \
                            or e.get("request_id") != request_id:
                        continue
                    if isinstance(e.get("request_provided"), dict):
                        # S3-R4-04 / R4-06-A: compare the PROVIDED
                        # identity only -- which fields were given,
                        # and the values as given. The derived
                        # to_contract_id of the segment is a business
                        # EFFECT of the first processing, not part of
                        # the request identity: when the contract
                        # field was omitted, a later legitimate
                        # attribution change must not turn the
                        # original retry into a conflict.
                        same = (
                            e.get("request_provided") == req_provided
                            and e.get("to")
                            == values["statutory_class"]
                            and e.get("request_contract_id")
                            == req_contract_id
                            and e.get("attribution_reason")
                            == req_attribution_reason
                            and e.get("note")
                            == values["classification_note"]
                            and e.get("request_change_kind")
                            == req_change_kind
                            and e.get("corrects_history_index")
                            == corrects_index
                            and e.get("reporter_attribute")
                            == values.get("reporter_attribute")
                            and e.get("occurred_touched")
                            == bool(occ_touched)
                            and e.get("occurred_unknown")
                            == (occ_unknown if occ_touched else None)
                            and e.get("occurred_at")
                            == (occ_at.isoformat()
                                if occ_at is not None else None))
                    else:
                        # Segments written before R4-06-A carry no
                        # provided-status record; keep the R4
                        # comparison for them unchanged.
                        same = (
                            e.get("change_kind") == change_kind
                            and e.get("to") == values["statutory_class"]
                            and e.get("to_contract_id")
                            == new_contract_id
                            and e.get("note")
                            == values["classification_note"]
                            and e.get("corrects_history_index")
                            == corrects_index
                            and e.get("reporter_attribute")
                            == values.get("reporter_attribute")
                            and e.get("occurred_touched")
                            == bool(occ_touched)
                            and e.get("occurred_unknown")
                            == (occ_unknown if occ_touched else None)
                            and e.get("occurred_at")
                            == (occ_at.isoformat()
                                if occ_at is not None else None))
                    if not same:
                        conflict("同一 request_id が異なる内容で再送"
                                 "されました（classify）")
                    out = _complaint_view(c)
                    out["report_correction_candidate"] = False
                    out["idempotent_retry"] = True
                    return out
            entry = {
                "from": c["statutory_class"],
                "to": values["statutory_class"],
                "from_contract_id": c["management_contract_id"],
                "to_contract_id": new_contract_id,
                "note": values["classification_note"],
                "by": actor.user_id,
                "at": now.isoformat() + "Z",
                "change_kind": change_kind,
                # S3-R3-06-A: the request identity and the full
                # mutable-field payload ride in the segment itself
                # (classification_history is JSON; no schema change),
                # so a later retry can be recognised and compared
                # exactly.
                "request_id": request_id,
                # S3-R4-04 / R4-06-A: the provided identity of the
                # request rides in the same segment JSON (no schema
                # change): which fields were provided, and the
                # contract / change-kind / attribution-reason values
                # exactly as provided (null when not provided).
                "request_provided": req_provided,
                "request_contract_id": req_contract_id,
                "request_change_kind": req_change_kind,
                "attribution_reason": req_attribution_reason,
                "reporter_attribute": values.get("reporter_attribute"),
                "occurred_touched": bool(occ_touched),
                "occurred_unknown": (occ_unknown if occ_touched
                                     else None),
                "occurred_at": (occ_at.isoformat()
                                if occ_at is not None else None),
            }
            if corrects_index is not None:
                entry["corrects_history_index"] = corrects_index
            hist.append(entry)

            if (
                "management_contract_id" in values
                and values["management_contract_id"] != c["management_contract_id"]
            ):
                if change_kind == "ERROR_CORRECTION":
                    # The correction binds to the segment it corrects:
                    # its effective time is that segment's start (the
                    # occurrence for the initial segment).
                    if corrects_index is not None and corrects_index > 0:
                        tgt_at = hist[corrects_index].get("at")
                        try:
                            eff_at = _check_datetime(tgt_at, "at") \
                                if tgt_at else now
                        except Exception:
                            eff_at = now
                    else:
                        eff_at = (
                            occ_at if occ_touched and occ_at is not None
                            else c["occurred_at"]
                        )
                        if eff_at is None:
                            eff_at = now
                else:
                    eff_at = now
                insert(db, actor, "complaint_attribution_history", dict(
                    complaint_id=complaint_id,
                    from_contract_id=c["management_contract_id"],
                    to_contract_id=new_contract_id,
                    effective_at=eff_at,
                    reason=(
                        values.get("attribution_reason")
                        or values["classification_note"]
                    ),
                    changed_by=actor.user_id,
                ))

            _, resolved_dt = _actions_and_resolved(db, complaint_id)
            before_occ = _complaint_occ_date(c)
            after_occ = (
                _jst_date(occ_at) if occ_touched and occ_at is not None
                else before_occ
            )
            if occ_touched and occ_unknown:
                after_occ = None

            # S3-R2-06(1): the CURRENT projection is the as-of state
            # at the END of the (updated) segment timeline, never the
            # values of the one segment a correction rewrote. For a
            # SUBSEQUENT_CHANGE the timeline end is the new segment
            # itself, so this is the same write as before; for an
            # ERROR_CORRECTION of an early segment it keeps the later
            # segments' state as the current truth.
            probe = dict(c)
            probe["classification_history"] = canonical_json(hist)
            cur_class, cur_contract = _complaint_asof(
                db, probe, date(9999, 12, 31))
            patch = dict(
                statutory_class=cur_class,
                classification_note=values["classification_note"],
                classification_history=canonical_json(hist),
            )
            if "reporter_attribute" in values:
                patch["reporter_attribute"] = values["reporter_attribute"]
            patch["management_contract_id"] = cur_contract
            if "occurred_at" in values or "occurred_unknown" in values:
                patch["occurred_at"] = occ_at
                patch["occurred_unknown"] = 1 if occ_unknown else 0
            update(db, actor, "complaints", c, patch)

            # S3-R1-08: classification/attribution/occurrence changes
            # go through the single impact core, with the before and
            # after relevance spans of the complaint.
            candidate = False
            changed = (
                c["statutory_class"] != values["statutory_class"]
                or c["management_contract_id"] != new_contract_id
                or (occ_touched and before_occ != after_occ)
                or change_kind == "ERROR_CORRECTION"
            )
            if changed:
                # S3-R2-06(4b): the check set covers EVERY attribution
                # the complaint has ever held (segment history and
                # the attribution-history table), not only the
                # pre/post values of this one write -- a report
                # already issued for an old attribution is exactly
                # what a correction must surface.
                check_cids = {
                    cid for cid in (c["management_contract_id"], new_contract_id)
                    if cid is not None
                }
                for e in hist:
                    if isinstance(e, dict):
                        for k in ("from_contract_id", "to_contract_id"):
                            if e.get(k) is not None:
                                check_cids.add(e[k])
                for r in db.execute(
                        """SELECT from_contract_id, to_contract_id
                           FROM complaint_attribution_history
                           WHERE tenant_id=? AND complaint_id=?""",
                        (TENANT_ID, complaint_id)).fetchall():
                    for k in ("from_contract_id", "to_contract_id"):
                        if r[k] is not None:
                            check_cids.add(r[k])
                check_cids.update(_linked_contract_ids(db, complaint_id))
                impact_key = "classify:" + canonical_sha256({
                    "complaint_id": complaint_id,
                    "hist_index": len(hist) - 1,
                    "at": now.isoformat(),
                })[:24]
                created = _record_impacts(
                    db, actor, complaint_id,
                    impact_key=impact_key, operation="CLASSIFY",
                    contract_ids=check_cids,
                    spans=[
                        _relevance_span(before_occ, resolved_dt),
                        _relevance_span(after_occ, resolved_dt),
                    ],
                )
                candidate = created > 0 or db.execute(
                    """SELECT 1 FROM audit_events
                       WHERE action='g104.complaints.report_impact'
                         AND object_type='complaints' AND object_id=?
                       LIMIT 1""",
                    (complaint_id,),
                ).fetchone() is not None

            audit104(
                db, actor, "g104.complaints.classify",
                "complaints", complaint_id,
                ref=values["statutory_class"],
                note="report_correction_candidate=true" if candidate else None,
            )
            out = _complaint_view(get(db, "complaints", complaint_id))
            out["report_correction_candidate"] = candidate
            return out

        return write(operation)

    @router.post("/complaints/{complaint_id}/actions", status_code=201)
    def append_complaint_action(complaint_id: int, payload: dict,
                                actor=Depends(_complaint_manager)):
        # S3-R1-10: exactly one independent REJECTED audit per
        # rejection on this frozen path (see classify).
        try:
            return _append_complaint_action(complaint_id, payload, actor)
        except HTTPException as exc:
            reject_audit(actor, "g104.complaints.actions.rejected",
                         "complaints", complaint_id, str(exc.detail))
            raise

    def _append_complaint_action(complaint_id, payload, actor):
        values = body_of(
            payload,
            (
                "action_type", "occurred_at", "occurred_unknown",
                "summary", "evidence_ref", "corrects_action_id",
                "request_id",
            ),
            required=("action_type", "summary"),
        )
        atype = values["action_type"]
        if atype not in COMPLAINT_ACTION_TYPES:
            invalid("action_type が正しくありません")
        _check_str(values["summary"], "summary", 10000)
        # COV04-M09 (CLOSED, kept): strict boolean + mutual exclusion.
        occ_unknown = _strict_unknown_flag(values, default=False)
        if occ_unknown and values.get("occurred_at") is not None:
            invalid("occurred_unknown=true の場合 occurred_at は指定できません")
        if values.get("occurred_at") is not None:
            occ_at = _check_datetime(values["occurred_at"], "occurred_at")
        elif occ_unknown:
            occ_at = None
        else:
            invalid("occurred_at（または occurred_unknown=true）が必要です")
        if values.get("evidence_ref") is not None:
            _check_str(values["evidence_ref"], "evidence_ref", 191)
        if atype == "CORRECTION":
            if not _is_int(values.get("corrects_action_id")):
                invalid("CORRECTION には corrects_action_id が必要です")
        elif values.get("corrects_action_id") is not None:
            invalid("CORRECTION 以外では corrects_action_id を指定できません")
        # S3-R3-06-A: stable request identity (see classify). The
        # identity + a hash of the full request content are recorded
        # in the append audit of the original write (audit_events is
        # the append-only carrier; complaint_actions needs no new
        # column), so a retry is recognised by identity, never by
        # content equality.
        request_id = values.get("request_id")
        if request_id is not None:
            _check_str(request_id, "request_id", 64)
        content_hash = canonical_sha256({
            "complaint_id": complaint_id,
            "action_type": atype,
            "occurred_at": (occ_at.isoformat()
                            if occ_at is not None else None),
            "occurred_unknown": bool(occ_unknown),
            "summary": values["summary"],
            "evidence_ref": values.get("evidence_ref"),
            "corrects_action_id": values.get("corrects_action_id"),
            "actor_id": actor.user_id,
        })

        def operation(db):
            c = get(db, "complaints", complaint_id, lock=True)
            # S3-R3-05-A: a legacy row's recorded facts are
            # materialised in THIS transaction before the first real
            # action lands, so they survive the append (and roll
            # back with it if the append is rejected).
            _materialize_legacy_actions(db, actor, c)
            _, resolved_before = _actions_and_resolved(db, complaint_id)
            target = None
            if atype == "CORRECTION":
                target = db.execute(
                    """SELECT * FROM complaint_actions
                       WHERE tenant_id=? AND id=? AND complaint_id=?""",
                    (TENANT_ID, values["corrects_action_id"], complaint_id),
                ).fetchone()
                if target is None:
                    invalid("訂正対象のアクションがこの苦情に見つかりません")
                # S3-R2-06(2): correcting a CORRECTION is a lineage
                # error -- valid-action resolution already excludes
                # CORRECTION rows, so it would succeed with no effect.
                if target["action_type"] == "CORRECTION":
                    invalid("訂正対象が訂正記録そのものであるため、"
                            "訂正の訂正はできません（対象の実績アクションを"
                            "指定してください）")
            # S3-R3-06-A: retry identity for action appends is the
            # stable request identity recorded in the original
            # append's audit -- searched over ALL prior appends of
            # this complaint, so a retry of an early request is still
            # recognised after later facts exist. Same identity +
            # same content hash: the original fact row is returned
            # (no second row, no second impact). Same identity +
            # different content: explicit conflict. Two requests with
            # different identities are independent facts EVEN IF
            # their content is identical (two real phone calls with
            # unknown times and the same summary both survive).
            if request_id is not None:
                for au in db.execute(
                        """SELECT object_id, reason FROM audit_events
                           WHERE action='g104.complaints.actions.append'
                             AND object_type='complaint_actions'
                           ORDER BY id""").fetchall():
                    detail = _parse_json(au["reason"], {})
                    if not isinstance(detail, dict):
                        continue
                    if not str(detail.get("ref") or "").startswith(
                            f"complaint:{complaint_id}:"):
                        continue
                    note = _parse_json(detail.get("note"), {})
                    if not isinstance(note, dict) \
                            or note.get("request_id") != request_id:
                        continue
                    if note.get("content_sha256") != content_hash:
                        conflict("同一 request_id が異なる内容で再送"
                                 "されました（actions）")
                    ex = db.execute(
                        """SELECT * FROM complaint_actions
                           WHERE tenant_id=? AND id=?""",
                        (TENANT_ID, int(au["object_id"])),
                    ).fetchone()
                    if ex is None:
                        conflict("request_id の原事実が見つかりません")
                    acts_now, _ = _actions_and_resolved(db, complaint_id)
                    (ds_now, lat_now, _, _) = \
                        derive_complaint_status(acts_now)
                    return {"action": dict(ex),
                            "derived_status": ds_now,
                            "latest_action_type": lat_now,
                            "idempotent_retry": True}
            row_id = insert(db, actor, "complaint_actions", dict(
                complaint_id=complaint_id,
                action_type=atype,
                occurred_at=occ_at,
                occurred_unknown=1 if occ_unknown else 0,
                actor=actor.user_id,
                summary=values["summary"],
                evidence_ref=values.get("evidence_ref"),
                corrects_action_id=values.get("corrects_action_id"),
            ))
            actions, resolved_after = _actions_and_resolved(
                db, complaint_id)
            (derived_status, latest_action_type,
             derived_resolved_at, _) = derive_complaint_status(actions)
            # S3-R1-06: resolved_at is the projection of the SAME
            # valid action set as the derived status; the operational
            # status follows the explicit mapping -- RESOLVED state
            # requires a valid RESOLVED fact, an operational RESOLVED
            # whose fact set no longer supports it falls back to
            # OPEN, CLOSED is reopened only by REOPENED/CORRECTION,
            # and non-state-changing actions never move it.
            patch = {"resolved_at": derived_resolved_at}
            if derived_status == "RESOLVED" and c["status"] in ("OPEN", "IN_PROGRESS"):
                patch["status"] = "RESOLVED"
            elif derived_status == "OPEN" and c["status"] == "RESOLVED":
                patch["status"] = "OPEN"
            elif (derived_status == "OPEN" and c["status"] == "CLOSED"
                    and atype in ("REOPENED", "CORRECTION")):
                patch["status"] = "OPEN"
            update(db, actor, "complaints", c, patch)
            # S3-R1-08: EVERY action fact (including in-period
            # CONTACT/INVESTIGATION and corrections, whose impact
            # range is the corrected fact's own span) goes through
            # the single impact core.
            occ_d = _complaint_occ_date(c)
            act_date = None if occ_unknown else _jst_date(occ_at)
            impact_cids = {c["management_contract_id"]}
            impact_cids.update(_linked_contract_ids(db, complaint_id))
            # S3-R2-06(4b): historical attributions are checked too.
            hist_c = _parse_json(c["classification_history"], [])
            if isinstance(hist_c, list):
                for e in hist_c:
                    if isinstance(e, dict):
                        for k in ("from_contract_id", "to_contract_id"):
                            if e.get(k) is not None:
                                impact_cids.add(e[k])
            # S3-R3-06-B: the impact discovery set is the COMPLETE
            # historical attribution set -- the independent
            # attribution-history table is consumed here exactly as
            # the classify path already consumes it, so every write
            # entry sees the same historical attributions.
            for r in db.execute(
                    """SELECT from_contract_id, to_contract_id
                       FROM complaint_attribution_history
                       WHERE tenant_id=? AND complaint_id=?""",
                    (TENANT_ID, complaint_id)).fetchall():
                for k in ("from_contract_id", "to_contract_id"):
                    if r[k] is not None:
                        impact_cids.add(r[k])
            # S3-R2-06(4a): for a CORRECTION the changed fact's own
            # span is the CORRECTED action's occurrence date, not
            # the correction's registration/occurrence date.
            if atype == "CORRECTION" and target is not None:
                tgt_date = complaint_action_date(target)
                changed_span = ((tgt_date, tgt_date)
                                if tgt_date is not None else (None, None))
            else:
                changed_span = ((act_date, act_date)
                                if act_date is not None else (None, None))
            _record_impacts(
                db, actor, complaint_id,
                impact_key=f"action:{row_id}",
                operation=f"ACTION_{atype}",
                contract_ids=impact_cids,
                spans=[
                    _relevance_span(occ_d, resolved_before),
                    _relevance_span(occ_d, resolved_after),
                    changed_span,
                ],
            )
            audit104(
                db, actor, "g104.complaints.actions.append",
                "complaint_actions", row_id,
                ref=f"complaint:{complaint_id}:{atype}:{derived_status}",
                note=(canonical_json({
                    "request_id": request_id,
                    "content_sha256": content_hash,
                }) if request_id is not None else None),
            )
            return {
                "action": dict(get(db, "complaint_actions", row_id)),
                "derived_status": derived_status,
                "latest_action_type": latest_action_type,
            }

        return write(operation)

    @router.get("/complaints/{complaint_id}/actions", dependencies=[Depends(g104_read)])
    def list_complaint_actions(complaint_id: int):
        with connect() as db:
            get(db, "complaints", complaint_id)
            rows = db.execute(
                """SELECT * FROM complaint_actions
                   WHERE tenant_id=? AND complaint_id=? ORDER BY id""",
                (TENANT_ID, complaint_id),
            ).fetchall()
            if not rows:
                rows = legacy_virtual_actions(
                    get(db, "complaints", complaint_id))
            (derived_status, latest_action_type,
             derived_resolved_at, latest_state_change) = \
                derive_complaint_status(rows)
            return {
                "complaint_id": complaint_id,
                "derived_status": derived_status,
                "latest_action_type": latest_action_type,
                "latest_state_change_type": latest_state_change,
                "derived_resolved_at": (
                    derived_resolved_at.isoformat()
                    if derived_resolved_at is not None else None
                ),
                "actions": [dict(r) for r in rows],
            }

    def _case_link_basis(db, link_id):
        """The business basis persisted for a case link: it is the
        note of the link's creation audit record (append-only,
        queryable, comparable) -- S3-R1-09."""
        row = db.execute(
            """SELECT reason FROM audit_events
               WHERE action='g104.complaints.case_links.create'
                 AND object_type='complaint_case_links' AND object_id=?
               ORDER BY id LIMIT 1""",
            (link_id,),
        ).fetchone()
        if row is None:
            return None
        detail = _parse_json(row["reason"], {})
        if isinstance(detail, dict):
            return detail.get("note")
        return None

    @router.post("/complaints/{complaint_id}/case-links", status_code=201)
    def create_complaint_case_link(complaint_id: int, payload: dict,
                                   actor=Depends(_complaint_manager)):
        # S3-R1-10: exactly one independent REJECTED audit per
        # rejection on this frozen path (see classify).
        try:
            return _create_complaint_case_link(
                complaint_id, payload, actor)
        except HTTPException as exc:
            # S3-R2-08: the audit object is the REAL request target
            # (the complaint the link was requested for); the
            # proposed link identity (case_id + contract) rides in
            # the reason -- a not-yet-created link row has no id, and
            # the complaint's id is not a complaint_case_links id.
            reject_audit(
                actor, "g104.complaints.case_links.rejected",
                "complaints", complaint_id,
                f"{exc.detail} [case_id={payload.get('case_id')} "
                f"management_contract_id="
                f"{payload.get('management_contract_id')}]"
                if isinstance(payload, dict) else str(exc.detail))
            raise

    def _create_complaint_case_link(complaint_id, payload, actor):
        values = body_of(
            payload, ("case_id", "management_contract_id", "basis"),
            required=("case_id", "management_contract_id", "basis"),
        )
        _check_str(values["case_id"], "case_id", 64)
        _check_str(values["basis"], "basis", 10000)
        if not _is_int(values["management_contract_id"]):
            invalid("management_contract_id は整数で指定してください")

        def operation(db):
            # S3-R1-09: case_id exclusivity is enforced against REAL
            # database concurrency. Every case-link creation in the
            # tenant first takes the tenant's always-present first
            # branches row FOR UPDATE -- a common lock object that
            # exists before any case_id does -- so two concurrent
            # creations of the same fresh case_id are serialised and
            # the second one observes the first one's committed row
            # (READ COMMITTED). A SELECT ... FOR UPDATE on the
            # not-yet-existing link row alone would lock nothing.
            lock_row = db.execute(
                """SELECT id FROM branches
                   WHERE tenant_id=? ORDER BY id LIMIT 1""",
                (TENANT_ID,),
            ).fetchone()
            if lock_row is None:
                # S3-R2-07(2): the common lock object is a hard
                # precondition -- without it there is no exclusivity
                # discipline, so creation must fail, never proceed
                # silently unlocked.
                invalid("共通ロック対象（支店）が存在しないため、"
                        "関連付けを作成できません")
            get(db, "branches", int(lock_row["id"]), lock=True)
            complaint = get(db, "complaints", complaint_id, lock=True)
            get(db, "management_contracts", values["management_contract_id"])
            # S3-R1-09: the relation must be a real business fact
            # EFFECTIVE AT the complaint's occurrence: the contract
            # is the complaint's own attribution, or it managed a
            # unit in the complaint's building under an assignment
            # whose valid period covers the occurrence date. Sharing
            # a building at some unrelated time is not a basis.
            occ_d = _complaint_occ_date(complaint)
            # S3-R3-07-A: the received time is NEVER substituted for
            # the occurrence time. A complaint received in June may
            # have occurred in April, before a contract that began
            # in May ever managed the unit; received_at proves
            # reception only (pending-confirmation flows and other
            # explicitly reception-based business), never an
            # occurrence-time management relation. With no recorded
            # occurrence time there is NO valid-period evidence, so
            # only the complaint's own real attribution can establish
            # a link (checked separately below).
            # S3-R2-07(3)/M16 ordering: identity checks for an
            # EXISTING pair (and case_id clashes) are judged
            # BEFORE the business-relation proof. A resubmission
            # against an existing link is an identity question
            # (case_id / basis), not a re-proof of the relation
            # that was established at creation -- the complaint
            # may legitimately have become UNKNOWN-timed since.
            # The relation proof below governs NEW links only.
            existing = db.execute(
                """SELECT * FROM complaint_case_links
                   WHERE tenant_id=? AND complaint_id=? AND management_contract_id=?
                   FOR UPDATE""",
                (TENANT_ID, complaint_id, values["management_contract_id"]),
            ).fetchone()
            if existing is not None:
                # A repeat submission must match BOTH the case_id
                # and the persisted business basis; any divergence
                # is an explicit conflict, never a silent return of
                # the old record. An exact repeat is a true retry:
                # same row, no new impact identity.
                if existing["case_id"] != values["case_id"]:
                    conflict("同一の苦情・契約には異なる case_id が既に"
                             "関連付けられています")
                original_basis = _case_link_basis(db, int(existing["id"]))
                if original_basis is None:
                    # S3-R2-07(3): with no persisted basis audit the
                    # original request cannot be proven identical to
                    # this one; presuming equality would silently
                    # bless an unverifiable retry, so it conflicts
                    # and the gap must be resolved explicitly.
                    conflict("既存関連の業務根拠（basis）が記録されて"
                             "おらず、再提出が同一リクエストであること"
                             "を確認できないため競合として扱います")
                if (original_basis is not None
                        and original_basis != values["basis"]):
                    conflict("同一の苦情・契約には異なる業務根拠（basis）が"
                             "既に関連付けられています")
                out = dict(existing)
                out["basis"] = original_basis
                return out
            clash = db.execute(
                """SELECT * FROM complaint_case_links
                   WHERE tenant_id=? AND case_id=? AND complaint_id<>?
                   FOR UPDATE""",
                (TENANT_ID, values["case_id"], complaint_id),
            ).fetchone()
            if clash is not None:
                conflict("この case_id は別の苦情の業務身份に既に"
                         "紐付いています")
            attributed = (
                complaint["management_contract_id"] is not None
                and int(complaint["management_contract_id"])
                == int(values["management_contract_id"])
            )
            # S3-R2-07(1): an UNKNOWN occurrence date is NOT a
            # wildcard that satisfies every assignment period. With
            # no occurrence date there is no valid-period evidence,
            # so the building-assignment relation alone can never
            # establish a link (the complaint's own attribution
            # remains a valid basis, checked separately above).
            unit_rel = False
            if occ_d is not None:
                unit_rel = db.execute(
                    """SELECT 1 FROM management_contract_units mcu
                       JOIN units u
                         ON u.tenant_id=mcu.tenant_id AND u.id=mcu.unit_id
                       WHERE mcu.tenant_id=? AND mcu.management_contract_id=?
                         AND u.building_id=?
                         AND mcu.valid_from<=?
                         AND (mcu.valid_to IS NULL OR mcu.valid_to>=?)
                       LIMIT 1""",
                    (TENANT_ID, values["management_contract_id"],
                     complaint["building_id"], occ_d, occ_d),
                ).fetchone() is not None
            if not (attributed or unit_rel):
                invalid("対象契約と苦情に業務上の関連（同一建物・帰属）が"
                        "苦情の発生時点で有効でないため関連付けできません")
            row_id = insert(db, actor, "complaint_case_links", dict(
                case_id=values["case_id"],
                complaint_id=complaint_id,
                management_contract_id=values["management_contract_id"],
            ))
            audit104(
                db, actor, "g104.complaints.case_links.create",
                "complaint_case_links", row_id,
                ref=f"{values['case_id']}:{complaint_id}:{values['management_contract_id']}",
                note=values["basis"],
            )
            _, resolved_dt = _actions_and_resolved(db, complaint_id)
            _record_impacts(
                db, actor, complaint_id,
                impact_key=f"case-link:{row_id}",
                operation="CASE_LINK",
                contract_ids={values["management_contract_id"]},
                spans=[_relevance_span(occ_d, resolved_dt)],
            )
            out = dict(get(db, "complaint_case_links", row_id))
            out["basis"] = values["basis"]
            return out

        return write(operation)

    @router.get("/complaints/{complaint_id}/report-impacts",
                dependencies=[Depends(g104_read)])
    def list_complaint_report_impacts(complaint_id: int):
        """FIX-E (COV04-M06): persistent, queryable correction
        dispositions recorded by the unified impact detection."""
        with connect() as db:
            get(db, "complaints", complaint_id)
            rows = db.execute(
                """SELECT id, actor_id, event_at, reason FROM audit_events
                   WHERE action='g104.complaints.report_impact'
                     AND object_type='complaints' AND object_id=?
                   ORDER BY id""",
                (complaint_id,),
            ).fetchall()
            impacts = []
            for row in rows:
                detail = _parse_json(row["reason"], {})
                note = {}
                if isinstance(detail, dict):
                    try:
                        note = _parse_json(detail.get("note"), {})
                    except ValueError:
                        note = {}
                if not isinstance(note, dict):
                    note = {}
                impacts.append({
                    "id": int(row["id"]),
                    "complaint_id": complaint_id,
                    "instance_id": note.get("instance_id"),
                    "contract_id": note.get("contract_id"),
                    "period_start": note.get("period_start"),
                    "period_end": note.get("period_end"),
                    "operation": note.get("operation"),
                    "impact_key": note.get("impact_key"),
                    "disposition": note.get("disposition"),
                    "recorded_by": row["actor_id"],
                    "recorded_at": row["event_at"],
                })
            return {"complaint_id": complaint_id, "impacts": impacts}

    @router.post("/complaints/{complaint_id}/exclude-from-report", status_code=201)
    def exclude_complaint_from_report(complaint_id: int, payload: dict,
                                      actor=Depends(_complaint_manager)):
        # S3-R1-10: exactly one independent REJECTED audit per
        # rejection on this frozen path (see classify).
        try:
            return _exclude_complaint_from_report(
                complaint_id, payload, actor)
        except HTTPException as exc:
            reject_audit(actor, "g104.complaints.exclude.rejected",
                         "complaints", complaint_id, str(exc.detail))
            raise

    def _exclude_complaint_from_report(complaint_id, payload, actor):
        values = body_of(
            payload, ("contract_id", "basis"),
            required=("contract_id", "basis"),
        )
        if not _is_int(values["contract_id"]):
            invalid("contract_id は整数で指定してください")
        _check_str(values["basis"], "basis", 10000)

        def operation(db):
            complaint = get(db, "complaints", complaint_id, lock=True)
            contract_id = values["contract_id"]
            get(db, "management_contracts", contract_id)
            if complaint["statutory_class"] != "UNCLASSIFIED":
                invalid("除外判定は未分類の苦情の報告ゲートにのみ適用できます")
            linked = db.execute(
                """SELECT id FROM complaint_case_links
                   WHERE tenant_id=? AND management_contract_id=? AND complaint_id=? LIMIT 1""",
                (TENANT_ID, contract_id, complaint_id),
            ).fetchone()
            attributed = complaint["management_contract_id"]
            by_building = (
                attributed is None
                and complaint["building_id"] in _contract_building_ids(db, contract_id)
            )
            if attributed != contract_id and linked is None and not by_building:
                invalid("contract_id が苦情の対象契約に一致しません")
            basis = _complaint_exclusion_basis(complaint_id, contract_id, values["basis"])
            # S3-R2-06(4c): frozen retry identity for exclusions --
            # an identical re-send (same contract, same basis) of an
            # ACTIVE determination returns that determination; it
            # never creates a second row or a second impact.
            for ex in db.execute(
                    """SELECT * FROM applicability_determinations
                       WHERE tenant_id=? AND contract_id=?
                         AND duty_kind='REPORT'
                         AND conclusion='NOT_APPLICABLE'
                         AND status='ACTIVE' ORDER BY id""",
                    (TENANT_ID, contract_id)).fetchall():
                try:
                    ex_basis = _parse_json(ex["basis"], {})
                except ValueError:
                    continue
                if ex_basis == basis:
                    return _deserialize_row(ex, ("basis",))
            row_id = insert(db, actor, "applicability_determinations", dict(
                contract_id=values["contract_id"],
                duty_kind="REPORT",
                conclusion="NOT_APPLICABLE",
                basis=canonical_json(basis),
                determined_by=actor.user_id,
                determined_at=_now_utc(),
                status="ACTIVE",
            ))
            audit104(
                db, actor, "g104.complaints.exclude_from_report",
                "applicability_determinations", row_id,
                ref=canonical_sha256(basis),
            )
            # S3-R1-08: an exclusion decision changes the issued
            # report's object set -- it goes through the same single
            # impact core as every other fact change.
            _, resolved_dt = _actions_and_resolved(db, complaint_id)
            _record_impacts(
                db, actor, complaint_id,
                impact_key=f"exclude:{row_id}",
                operation="EXCLUDE",
                contract_ids={contract_id},
                spans=[_relevance_span(
                    _complaint_occ_date(complaint), resolved_dt)],
            )
            return _deserialize_row(
                get(db, "applicability_determinations", row_id), ("basis",),
            )

        return write(operation)

    @router.post("/complaints/migrate-actions")
    def migrate_complaint_actions(payload: Optional[dict] = Body(default=None),
                                  actor=Depends(manager)):
        def operation(db):
            rows = db.execute(
                "SELECT * FROM complaints WHERE tenant_id=? ORDER BY id FOR UPDATE",
                (TENANT_ID,),
            ).fetchall()
            migrated = 0
            skipped = 0
            for c in rows:
                cid = int(c["id"])
                has_actions = db.execute(
                    """SELECT 1 FROM complaint_actions
                       WHERE tenant_id=? AND complaint_id=? LIMIT 1""",
                    (TENANT_ID, cid),
                ).fetchone()
                if has_actions is not None:
                    skipped += 1
                    continue
                insert(db, actor, "complaint_actions", dict(
                    complaint_id=cid,
                    action_type="RECEIVED",
                    occurred_at=c["received_at"],
                    occurred_unknown=0,
                    actor=c["assigned_user_id"],
                    summary=c["description"] or "苦情受付（移行）",
                ))
                has_summary = bool(
                    isinstance(c["resolution_summary"], str)
                    and c["resolution_summary"].strip()
                )
                if has_summary and c["resolved_at"] is not None:
                    insert(db, actor, "complaint_actions", dict(
                        complaint_id=cid,
                        action_type="RESOLVED",
                        occurred_at=c["resolved_at"],
                        occurred_unknown=0,
                        actor=c["assigned_user_id"],
                        summary=c["resolution_summary"],
                    ))
                elif (
                    c["status"] in ("CLOSED", "RESOLVED")
                    and c["resolved_at"] is None
                ):
                    insert(db, actor, "complaint_actions", dict(
                        complaint_id=cid,
                        action_type="RESOLVED",
                        occurred_at=None,
                        occurred_unknown=1,
                        actor=c["assigned_user_id"],
                        summary=(
                            c["resolution_summary"]
                            if has_summary else "解決済み（日時不明・移行）"
                        ),
                    ))
                migrated += 1
            audit104(
                db, actor, "g104.complaints.migrate_actions",
                "complaint_actions", None,
                ref=f"migrated={migrated}:skipped={skipped}",
            )
            return {"migrated_count": migrated, "skipped_count": skipped}

        return write(operation)

    # ------------------------------------------------------------------
    # S12: External document receipts
    # ------------------------------------------------------------------
    @router.post("/receipts", status_code=201)
    def create_external_receipt(payload: dict, actor=Depends(manager)):
        if isinstance(payload, dict) and payload.get("verification_level") == "VERIFIED":
            invalid("verification_level に VERIFIED は指定できません")
        values = body_of(
            payload,
            (
                "subject_type", "subject_id", "instance_id", "file_id",
                "returned_file_hash", "source_document_hash",
                "service_name", "external_namespace", "external_reference",
                "signed_at_external", "obtained_at", "supersede",
                "executive_confirmed",
            ),
            required=(
                "subject_type", "subject_id", "file_id", "service_name",
                "external_namespace", "external_reference", "obtained_at",
            ),
        )
        if values["subject_type"] not in RECEIPT_SUBJECT_TYPES:
            invalid("subject_type が正しくありません")
        if not _is_int(values["subject_id"]) or not _is_int(values["file_id"]):
            invalid("subject_id と file_id は整数で指定してください")
        if values.get("instance_id") is not None and not _is_int(values["instance_id"]):
            invalid("instance_id は整数で指定してください")
        _check_str(values["service_name"], "service_name", 120)
        _check_str(values["external_namespace"], "external_namespace", 120)
        _check_str(values["external_reference"], "external_reference", 191)
        obtained_at = _check_datetime(values["obtained_at"], "obtained_at")
        signed_at = (
            _check_datetime(values["signed_at_external"], "signed_at_external")
            if values.get("signed_at_external") is not None else None
        )

        def operation(db):
            sf = get(db, "stored_files", values["file_id"])
            actual_hash = sf["sha256"]
            if (
                values.get("returned_file_hash") is not None
                and values["returned_file_hash"] != actual_hash
            ):
                invalid("returned_file_hash が stored_files の sha256 と一致しません")

            subj_table = {
                "LEASE": "leases",
                "MANAGEMENT_CONTRACT": "management_contracts",
                "DOCUMENT_INSTANCE": "document_instances",
            }[values["subject_type"]]
            get(db, subj_table, values["subject_id"])

            source_doc_hash = values.get("source_document_hash")
            # RW-1 M-09: resolve the explicit or implicit source instance.
            instance_id = values.get("instance_id")
            if instance_id is None and values["subject_type"] == "DOCUMENT_INSTANCE":
                instance_id = values["subject_id"]
            bound_inst = (
                get(db, "document_instances", instance_id)
                if instance_id is not None else None
            )
            mismatch = False
            if bound_inst is not None:
                inst = bound_inst
                if (
                    values["subject_type"] == "MANAGEMENT_CONTRACT"
                    and inst["management_contract_id"] != values["subject_id"]
                ):
                    mismatch = True
                elif (
                    values["subject_type"] == "DOCUMENT_INSTANCE"
                    and int(inst["id"]) != int(values["subject_id"])
                ):
                    mismatch = True
                elif values["subject_type"] == "LEASE":
                    link = db.execute(
                        """SELECT f.id FROM file_links f
                           JOIN leases l ON l.tenant_id=f.tenant_id AND l.id=f.entity_id
                           JOIN management_contract_units u
                             ON u.tenant_id=l.tenant_id AND u.unit_id=l.unit_id
                           WHERE f.tenant_id=? AND f.file_id=? AND f.entity_type='LEASE'
                             AND f.entity_id=? AND f.link_role='EVIDENCE'
                             AND u.management_contract_id=?
                             AND (u.valid_to IS NULL OR u.valid_to>=l.start_date)
                             AND (l.actual_move_out_date IS NULL OR u.valid_from<=l.actual_move_out_date)
                           LIMIT 1""",
                        (TENANT_ID, inst["file_id"], values["subject_id"], inst["management_contract_id"]),
                    ).fetchone()
                    if link is None:
                        mismatch = True
                # RW-1 M-09: a caller-supplied source_document_hash must
                # equal the bound instance's actual content_hash.
                if (
                    source_doc_hash is not None
                    and source_doc_hash != inst["content_hash"]
                ):
                    mismatch = True
                if source_doc_hash is None:
                    source_doc_hash = inst["content_hash"]

            # RW2-M05: the external key is idempotent only for the same identity.
            existing = db.execute(
                """SELECT * FROM external_document_receipts
                   WHERE tenant_id=? AND external_namespace=?
                     AND external_reference=? AND returned_file_hash=?
                   FOR UPDATE""",
                (
                    TENANT_ID, values["external_namespace"],
                    values["external_reference"], actual_hash,
                ),
            ).fetchone()
            if existing is not None:
                if (
                    existing["status"] != "VOID"
                    and not mismatch
                    and existing["subject_type"] == values["subject_type"]
                    and existing["subject_id"] == values["subject_id"]
                    and existing["instance_id"] == instance_id
                    and existing["file_id"] == values["file_id"]
                    and existing["source_document_hash"] == source_doc_hash
                ):
                    return ("OK", dict(existing))
                mismatch = True

            if mismatch:
                conflict_reference = values["external_reference"]
                if existing is not None:
                    # The unique key includes VOID rows. Keep the file hash and
                    # audit the original reference while assigning a distinct key.
                    suffix = f"-void-{uuid.uuid4().hex}"
                    conflict_reference = conflict_reference[:191 - len(suffix)] + suffix
                conflict_id = insert(db, actor, "external_document_receipts", dict(
                    subject_type=values["subject_type"],
                    subject_id=values["subject_id"],
                    instance_id=instance_id,
                    file_id=values["file_id"],
                    returned_file_hash=actual_hash,
                    source_document_hash=source_doc_hash,
                    service_name=values["service_name"],
                    external_namespace=values["external_namespace"],
                    external_reference=conflict_reference,
                    verification_level="REGISTERED_ONLY",
                    signed_at_external=signed_at,
                    obtained_at=obtained_at,
                    status="VOID",
                    void_reason="IDENTITY_MISMATCH",
                    registered_by=actor.user_id,
                ))
                audit104(
                    db, actor, "g104.receipts.identity_mismatch",
                    "external_document_receipts", conflict_id,
                    result="REJECTED",
                    ref=f"{values['external_namespace']}:{values['external_reference']}",
                )
                return ("MISMATCH", conflict_id)

            active_others = db.execute(
                """SELECT * FROM external_document_receipts
                   WHERE tenant_id=? AND external_namespace=?
                     AND external_reference=? AND status='ACTIVE'
                     AND returned_file_hash<>?
                   FOR UPDATE""",
                (
                    TENANT_ID, values["external_namespace"],
                    values["external_reference"], actual_hash,
                ),
            ).fetchall()
            if active_others:
                if values.get("supersede") is not True:
                    conflict(
                        "同一 namespace/reference で異なるハッシュの有効な受領証憑が"
                        "既に存在します（supersede=true が必要です）"
                    )
                if role_of(actor) != "executive":
                    raise HTTPException(
                        403, "既存受領証憑の差し替え（supersede）には executive 権限が必要です",
                    )

            new_id = insert(db, actor, "external_document_receipts", dict(
                subject_type=values["subject_type"],
                subject_id=values["subject_id"],
                instance_id=instance_id,
                file_id=values["file_id"],
                returned_file_hash=actual_hash,
                source_document_hash=source_doc_hash,
                service_name=values["service_name"],
                external_namespace=values["external_namespace"],
                external_reference=values["external_reference"],
                verification_level="REGISTERED_ONLY",
                signed_at_external=signed_at,
                obtained_at=obtained_at,
                status="ACTIVE",
                registered_by=actor.user_id,
            ))
            for old_rec in active_others:
                update(db, actor, "external_document_receipts", old_rec, dict(
                    status="SUPERSEDED",
                    superseded_by_receipt_id=new_id,
                ))
            audit104(
                db, actor, "g104.receipts.create",
                "external_document_receipts", new_id,
                ref=f"{values['external_namespace']}:{values['external_reference']}",
            )
            return ("OK", dict(get(db, "external_document_receipts", new_id)))

        outcome, result = write(operation)
        if outcome == "MISMATCH":
            raise HTTPException(
                409,
                {
                    "message": "対象文書との同一性が一致しません（IDENTITY_MISMATCH）",
                    "conflict_receipt_id": result,
                },
            )
        return result

    @router.post("/receipts/{receipt_id}/confirm")
    def confirm_external_receipt(receipt_id: int,
                                 payload: Optional[dict] = Body(default=None),
                                 actor=Depends(executive)):
        if isinstance(payload, dict) and payload.get("verification_level") == "VERIFIED":
            invalid("verification_level に VERIFIED は設定できません")
        values = body_of(payload or {}, ("note", "verification_level"))
        if values.get("verification_level") not in (None, "EXECUTIVE_CONFIRMED"):
            invalid("verification_level は EXECUTIVE_CONFIRMED のみ許可されています")

        def operation(db):
            rec = get(db, "external_document_receipts", receipt_id, lock=True)
            if rec["status"] != "ACTIVE":
                conflict(f"状態 {rec['status']} の受領証憑は確認できません")
            update(db, actor, "external_document_receipts", rec, dict(
                verification_level="EXECUTIVE_CONFIRMED",
                executive_confirmed_by=actor.user_id,
                executive_confirmed_at=_now_utc(),
            ))
            audit104(
                db, actor, "g104.receipts.confirm",
                "external_document_receipts", receipt_id,
                note=values.get("note"),
            )
            return dict(get(db, "external_document_receipts", receipt_id))

        return write(operation)

    @router.post("/receipts/{receipt_id}/void")
    def void_external_receipt(receipt_id: int, payload: dict,
                              actor=Depends(manager)):
        values = body_of(payload, ("void_reason",), required=("void_reason",))
        _check_str(values["void_reason"], "void_reason", 10000)

        def operation(db):
            rec = get(db, "external_document_receipts", receipt_id, lock=True)
            if rec["status"] == "VOID":
                conflict("この受領証憑は既に VOID です")
            update(db, actor, "external_document_receipts", rec, dict(
                status="VOID",
                void_reason=values["void_reason"],
            ))
            audit104(
                db, actor, "g104.receipts.void",
                "external_document_receipts", receipt_id,
                note=values["void_reason"],
            )
            return dict(get(db, "external_document_receipts", receipt_id))

        return write(operation)

    @router.get("/receipts", dependencies=[Depends(g104_read)])
    def list_external_receipts(subject_type: Optional[str] = None,
                               subject_id: Optional[int] = None,
                               instance_id: Optional[int] = None,
                               external_namespace: Optional[str] = None,
                               external_reference: Optional[str] = None,
                               status: Optional[str] = None):
        clauses = ["tenant_id=?"]
        args = [TENANT_ID]
        if subject_type is not None:
            clauses.append("subject_type=?")
            args.append(subject_type)
        if subject_id is not None:
            clauses.append("subject_id=?")
            args.append(subject_id)
        if instance_id is not None:
            clauses.append("instance_id=?")
            args.append(instance_id)
        if external_namespace is not None:
            clauses.append("external_namespace=?")
            args.append(external_namespace)
        if external_reference is not None:
            clauses.append("external_reference=?")
            args.append(external_reference)
        if status is not None:
            clauses.append("status=?")
            args.append(status)
        with connect() as db:
            rows = db.execute(
                f"""SELECT * FROM external_document_receipts
                    WHERE {' AND '.join(clauses)} ORDER BY id""",
                tuple(args),
            ).fetchall()
            return [dict(r) for r in rows]

    @router.get("/receipts/{receipt_id}", dependencies=[Depends(g104_read)])
    def get_external_receipt(receipt_id: int):
        with connect() as db:
            return dict(get(db, "external_document_receipts", receipt_id))

    # ------------------------------------------------------------------
    # S13: Obligation reconciliation (detect & report gaps; no auto-issue)
    # ------------------------------------------------------------------
    @router.post("/reconcile/obligations")
    def reconcile_obligations(payload: Optional[dict] = Body(default=None),
                              actor=Depends(manager)):
        values = body_of(payload or {}, ("contract_id",))
        filter_cid = values.get("contract_id")
        if filter_cid is not None and not _is_int(filter_cid):
            invalid("contract_id は整数で指定してください")

        def operation(db):
            today = _today_jst()

            # --- COV04-M14: a filtered contract that does not exist is an
            # explicit NOT_FOUND, never a silent no-gap result.
            filter_contract = None
            if filter_cid is not None:
                filter_contract = db.execute(
                    """SELECT * FROM management_contracts
                       WHERE tenant_id=? AND id=?""",
                    (TENANT_ID, filter_cid),
                ).fetchone()
                if filter_contract is None:
                    audit104(
                        db, actor, "g104.reconcile.obligations",
                        "conclusion_events", filter_cid,
                        ref="checked=0:gaps=0:not_found=1",
                    )
                    return {
                        "checked": 0,
                        "contracts_checked": 0,
                        "gaps": [],
                        "status": "NOT_FOUND",
                        "contract_id": filter_cid,
                        "contract_results": [{
                            "contract_id": filter_cid,
                            "status": "NOT_FOUND",
                            "gaps": 0,
                        }],
                    }

            # --- COV04-M11: the reconciliation population is enumerated
            # independently from management_contracts (plus applicability
            # facts below), NOT from conclusion_events alone.  A contract
            # with no events at all is therefore still reconciled.
            if filter_cid is not None:
                contract_rows = [filter_contract]
            else:
                contract_rows = db.execute(
                    """SELECT * FROM management_contracts
                       WHERE tenant_id=? ORDER BY id""",
                    (TENANT_ID,),
                ).fetchall()
            contracts_by_id = {int(r["id"]): r for r in contract_rows}

            clauses = ["tenant_id=?"]
            args = [TENANT_ID]
            if filter_cid is not None:
                clauses.append("contract_id=?")
                args.append(filter_cid)
            events = db.execute(
                f"""SELECT * FROM conclusion_events
                    WHERE {' AND '.join(clauses)}
                    ORDER BY contract_id, fact_at, id""",
                tuple(args),
            ).fetchall()
            events_by_contract = {}
            for ce in events:
                events_by_contract.setdefault(int(ce["contract_id"]), []).append(ce)
            # Orphan events (contract row gone) keep their previous
            # event-level checks; they cannot derive contract facts.
            population = sorted(set(contracts_by_id) | set(events_by_contract))

            gaps = []
            applicable_by_contract = {cid: False for cid in population}
            gap_count_by_contract = {cid: 0 for cid in population}

            def add_gap(cid, gap):
                gaps.append(gap)
                gap_count_by_contract[cid] += 1
                applicable_by_contract[cid] = True

            earliest_by_contract = {}
            for cid in population:
                contract = contracts_by_id.get(cid)
                c_events = events_by_contract.get(cid, [])
                if c_events:
                    applicable_by_contract[cid] = True
                for ce in c_events:
                    ce_date = _event_fact_date(_ce_fact(ce), ce["fact_precision"])
                    if cid not in earliest_by_contract or ce_date < earliest_by_contract[cid]:
                        earliest_by_contract[cid] = ce_date

                # COV04-M11: a commenced contract with no INITIAL event of
                # its own has an explicit, identifiable gap.  Events of
                # other contracts are never counted here (events are
                # grouped strictly by their own contract_id above).
                if contract is not None and not any(
                        ce["event_kind"] == "INITIAL" for ce in c_events):
                    c_start = _as_date(contract["start_date"])
                    if c_start is None or c_start <= today:
                        add_gap(cid, {
                            "kind": "MISSING_INITIAL_CONCLUSION",
                            "contract_id": cid,
                            "event_kind": "INITIAL",
                        })

                for ce in c_events:
                    ce_id = int(ce["id"])
                    duty = _check_conclusion_duty(db, ce_id)
                    if not duty["exists"]:
                        add_gap(cid, {
                            "kind": "MISSING_CONCLUSION_INSTANCE",
                            "contract_id": cid,
                            "conclusion_event_id": ce_id,
                            "event_kind": ce["event_kind"],
                        })
                    elif not duty["issued"]:
                        add_gap(cid, {
                            "kind": "UNISSUED_CONCLUSION_INSTANCE",
                            "contract_id": cid,
                            "conclusion_event_id": ce_id,
                            "event_kind": ce["event_kind"],
                        })
                    elif not duty["delivered"]:
                        add_gap(cid, {
                            "kind": "UNDELIVERED_CONCLUSION_INSTANCE",
                            "contract_id": cid,
                            "conclusion_event_id": ce_id,
                            "event_kind": ce["event_kind"],
                        })

                    if ce["event_kind"] in CONCLUSION_END_EVENT_KINDS \
                            and contract is not None:
                        # D7-08 (iii)-2: surface a divergence between
                        # the event's fact date and the contract row's
                        # end_date (the derivation supply source, C).
                        # Fires only when both dates exist and differ;
                        # no new persistence (scan-response gaps only).
                        event_date = _event_fact_date(
                            _ce_fact(ce), ce["fact_precision"])
                        contract_end = _as_date(contract["end_date"])
                        if event_date is not None and contract_end is not None \
                                and event_date != contract_end:
                            add_gap(cid, {
                                "kind": "CONCLUSION_END_DATE_MISMATCH",
                                "contract_id": cid,
                                "conclusion_event_id": ce_id,
                                "event_kind": ce["event_kind"],
                                "event_fact_date": event_date.isoformat(),
                                "contract_end_date": contract_end.isoformat(),
                                "contract_status": contract["status"],
                            })

                    if ce["event_kind"] == "INITIAL":
                        expl_res = _check_expl_compliant(db, cid, ce_id)
                        if not expl_res["compliant"]:
                            add_gap(cid, {
                                "kind": "EXPLANATION_NON_COMPLIANT",
                                "contract_id": cid,
                                "conclusion_event_id": ce_id,
                                "event_kind": ce["event_kind"],
                            })
                    elif ce["event_kind"] == "CHANGE" and contract is not None:
                        # COV04-M12: CHANGE events are checked for the
                        # change-explanation duty through the SAME
                        # _check_expl_compliant predicate used for INITIAL
                        # (its branch C already consumes a lawful NONE:
                        # same amendment_ref, executive-confirmed chain).
                        # No separate Valid/EXEMPT predicate is written here.
                        expl_res = _check_expl_compliant(db, cid, ce_id)
                        if not expl_res["compliant"]:
                            det_rows = db.execute(
                                """SELECT * FROM applicability_determinations
                                   WHERE tenant_id=? AND contract_id=?
                                     AND duty_kind='EXPLANATION_CHANGE'
                                     AND status='ACTIVE'
                                   ORDER BY id DESC""",
                                (TENANT_ID, cid),
                            ).fetchall()
                            matching = []
                            for det in det_rows:
                                try:
                                    basis_obj = _parse_json(det["basis"], {})
                                except ValueError:
                                    continue
                                if (isinstance(basis_obj, dict)
                                        and ce["source_ref"]
                                        and basis_obj.get("amendment_ref") == ce["source_ref"]):
                                    matching.append((det, basis_obj))
                            if not matching:
                                add_gap(cid, {
                                    "kind": "CHANGE_DETERMINATION_MISSING",
                                    "contract_id": cid,
                                    "conclusion_event_id": ce_id,
                                    "event_kind": ce["event_kind"],
                                })
                            elif any(det["conclusion"] == "NONE"
                                     for det, _ in matching):
                                add_gap(cid, {
                                    "kind": "EXPLANATION_NON_COMPLIANT",
                                    "contract_id": cid,
                                    "conclusion_event_id": ce_id,
                                    "event_kind": ce["event_kind"],
                                    "reason_code": "NONE_NOT_CONFIRMED_OR_UNTRUSTED",
                                })
                            else:
                                add_gap(cid, {
                                    "kind": "EXPLANATION_NON_COMPLIANT",
                                    "contract_id": cid,
                                    "conclusion_event_id": ce_id,
                                    "event_kind": ce["event_kind"],
                                })

            # --- COV04-M13: annual + final-report obligations derived from
            # the contract's own start (earliest conclusion fact, else the
            # contract start_date) using report_periods (spec 10.7
            # anniversary algorithm) and the contract lifecycle facts.
            for cid in population:
                contract = contracts_by_id.get(cid)
                if cid in earliest_by_contract:
                    start_d = earliest_by_contract[cid]
                elif contract is not None:
                    start_d = _as_date(contract["start_date"])
                else:
                    start_d = None
                if start_d is None:
                    continue

                # Termination facts (Q4): carrier is management_contracts
                # end_date/status.  A scheduled end_date on an ACTIVE
                # contract is NOT a termination; ENDED/CANCELLED with a
                # past end_date is a confirmed termination; ENDED/CANCELLED
                # without an end_date is uncertain and must not be presumed.
                term_d = None
                uncertain_term = False
                if contract is not None:
                    c_status = contract["status"]
                    c_end = _as_date(contract["end_date"])
                    if c_status in ("ENDED", "CANCELLED"):
                        if c_end is not None and c_end <= today:
                            term_d = c_end
                        elif c_end is None:
                            uncertain_term = True
                        else:
                            # S4-R1-04-C (COV04-M13): status says
                            # ended but the termination date is still
                            # in the future -- an explicit state/fact
                            # contradiction, never silently treated
                            # as a normal active lifecycle.
                            add_gap(cid, {
                                "kind": "TERMINATION_DATE_CONTRADICTION",
                                "contract_id": cid,
                                "end_date": c_end.isoformat(),
                            })
                if uncertain_term:
                    # S4-R1-04-C: the uncertainty is explicit; the
                    # contract is NOT skipped wholesale -- the annual
                    # section below still runs (its independently
                    # provable duties stay visible through the other
                    # channels), but no termination date is presumed,
                    # so no annual period is fabricated from an
                    # unknown termination and no final obligation is
                    # derived (cf. D-C-N07b: no presumed date).
                    add_gap(cid, {
                        "kind": "TERMINATION_DATE_UNCERTAIN",
                        "contract_id": cid,
                    })

                if True:  # S4-R1-04-A: entry is governed solely by
                    # report_periods inside the loop (the former outer
                    # _add_years_date guard disagreed with it on
                    # leap-day boundaries and is removed).
                    # S4B (M15/M16): exemption consumption is per-period
                    # and revalidated at consumption time via
                    # _s4b_exemption_covers -- an EXEMPT determination
                    # eliminates ONLY the specific obligation period
                    # inside its own derived applicable period whose
                    # bound facts still hold; it never skips the whole
                    # contract (integration resolution: package C loop
                    # structure with package B consumption semantics).
                    exempt_rows = db.execute(
                        """SELECT * FROM report_exemption_determinations
                           WHERE tenant_id=? AND contract_id=?
                             AND determination='EXEMPT'
                           ORDER BY id""",
                        (TENANT_ID, cid),
                    ).fetchall()
                    idx = 1
                    while idx <= 100:
                        p_s, p_e = report_periods(start_d, idx)[-1]
                        if p_e >= today:
                            break
                        if term_d is not None and (p_s > term_d or p_e > term_d):
                            break
                        applicable_by_contract[cid] = True
                        cov = _report_complete_check(db, cid, p_s, p_e)
                        if uncertain_term and not _annual_duty_proven(
                                db, cid, p_e):
                            # No annual gap is fabricated from an
                            # unknown termination date (D-C-N07b):
                            # without independent historical
                            # applicability evidence the period is not
                            # presumed. With such evidence (S4-R2-04)
                            # the matured annual duty below stays
                            # visible as a REPORT_COVERAGE_GAP.
                            idx += 1
                            continue
                        if not cov["complete"]:
                            if any(_s4b_exemption_covers(db, r, p_s, p_e)
                                   for r in exempt_rows):
                                idx += 1
                                continue
                            add_gap(cid, {
                                "kind": "REPORT_COVERAGE_GAP",
                                "contract_id": cid,
                                "period_start": p_s.isoformat(),
                                "period_end": p_e.isoformat(),
                                "gaps": cov["gaps"],
                            })
                        idx += 1

                if term_d is not None:
                    # Final-report obligation, derived here as an
                    # identifiable gap (Q4: no separate generator, no new
                    # event kind).  The final period is the anniversary
                    # period containing the termination date.
                    applicable_by_contract[cid] = True
                    f_start = start_d
                    idx = 1
                    while idx <= 100:
                        p_s, p_e = report_periods(start_d, idx)[-1]
                        if p_s <= term_d <= p_e or p_s > term_d:
                            f_start = p_s
                            break
                        idx += 1
                    if f_start > term_d:
                        f_start = start_d
                    covered = False
                    fin_rows = db.execute(
                        """SELECT * FROM document_instances
                           WHERE tenant_id=? AND management_contract_id=?
                             AND document_type='FINAL_REPORT'
                             AND status='ISSUED'
                           ORDER BY id""",
                        (TENANT_ID, cid),
                    ).fetchall()
                    for inst in fin_rows:
                        ok, _ = _report_valid_check(db, inst)
                        if not ok:
                            continue
                        srefs = _parse_json(inst["subject_refs"], {})
                        if not isinstance(srefs, dict):
                            continue
                        rs = _as_date(srefs.get("period_start"))
                        re_ = _as_date(srefs.get("period_end"))
                        if rs is None or re_ is None:
                            continue
                        if rs <= f_start and re_ >= term_d:
                            # S4-R1-04-B (COV04-M13): the same
                            # single-report maximum-period qualification
                            # as _report_complete_check -- an over-long
                            # FINAL_REPORT never discharges the
                            # final-report obligation.
                            if re_ > _add_years_date(rs, 1) - timedelta(days=1):
                                continue
                            covered = True
                            break
                    if not covered:
                        add_gap(cid, {
                            "kind": "MISSING_FINAL_REPORT",
                            "contract_id": cid,
                            "period_start": f_start.isoformat(),
                            "period_end": term_d.isoformat(),
                            "termination_date": term_d.isoformat(),
                        })

            contract_results = []
            for cid in population:
                if gap_count_by_contract[cid] > 0:
                    c_status = "GAPS_FOUND"
                elif not applicable_by_contract[cid]:
                    c_status = "NOT_APPLICABLE"
                else:
                    c_status = "OK"
                contract_results.append({
                    "contract_id": cid,
                    "status": c_status,
                    "gaps": gap_count_by_contract[cid],
                })
            if filter_cid is not None:
                overall = contract_results[0]["status"] if contract_results else "NOT_FOUND"
            else:
                overall = "GAPS_FOUND" if gaps else "OK"

            audit104(
                db, actor, "g104.reconcile.obligations",
                "conclusion_events", filter_cid,
                ref=f"checked={len(events)}:gaps={len(gaps)}",
            )
            return {
                "checked": len(events),
                "contracts_checked": len(contract_results),
                "gaps": gaps,
                "status": overall,
                "contract_results": contract_results,
            }

        return write(operation)

    app.include_router(router)
    return {
        "lq_status": lq_status,
        "check_provision_gate": check_provision_gate,
        "issue_execution_receipt": _issue_execution_receipt,
        "delivery_completed": delivery_completed,
        "reject_audit": reject_audit,
        "canonical_sha256": canonical_sha256,
        "compute_instance_approval_hash": compute_instance_approval_hash,
        "exemption_valid_at": exemption_valid_at,
        "report_periods": report_periods,
        "complaint_gate": complaint_gate,
    }
