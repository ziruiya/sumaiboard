import React, { useEffect, useState } from "react";
import { apiFetch } from "./api.js";
import { todayJst } from "./jst-date.js";

const DOC_TYPES = [
  "EXPLANATION_INITIAL",
  "EXPLANATION_CHANGE",
  "CONCLUSION_INITIAL",
  "CONCLUSION_CHANGE",
  "PERIODIC_REPORT",
  "FINAL_REPORT",
  "SETTLEMENT_STATEMENT",
  "REMITTANCE_DETAIL",
  "ANNUAL_SUMMARY",
  "OPERATIONAL",
];

const INSTANCE_STATUSES = ["DRAFT", "ISSUED", "CORRECTED", "VOID", "DISCARDED"];
const LEGAL_CLASSES = [
  "STATUTORY_EXPLANATION",
  "STATUTORY_CONCLUSION",
  "STATUTORY_REPORT",
  "FINANCIAL_STATEMENT",
  "OPERATIONAL",
];
const LEGAL_CLASS_BY_DOC_TYPE = {
  EXPLANATION_INITIAL: "STATUTORY_EXPLANATION",
  EXPLANATION_CHANGE: "STATUTORY_EXPLANATION",
  CONCLUSION_INITIAL: "STATUTORY_CONCLUSION",
  CONCLUSION_CHANGE: "STATUTORY_CONCLUSION",
  PERIODIC_REPORT: "STATUTORY_REPORT",
  FINAL_REPORT: "STATUTORY_REPORT",
  SETTLEMENT_STATEMENT: "FINANCIAL_STATEMENT",
  REMITTANCE_DETAIL: "FINANCIAL_STATEMENT",
  ANNUAL_SUMMARY: "FINANCIAL_STATEMENT",
  OPERATIONAL: "OPERATIONAL",
};
const DELIVERY_METHODS = [
  ["EMAIL_SEND", "EMAIL_SEND（メール送信）", false],
  ["MEDIA", "MEDIA（記録媒体）", false],
  ["HAND", "HAND（手交）", false],
  ["PAPER_MAIL", "PAPER_MAIL（郵送）", false],
  ["PORTAL_POST", "PORTAL_POST（G1-06まで無効）", true],
  ["PORTAL_VIEW", "PORTAL_VIEW（G1-06まで無効）", true],
];
const DELIVERY_EVENT_TYPES = [
  "DISPATCHED",
  "RECORD_COMPLETED",
  "VIEW_AVAILABLE",
  "VIEWED",
  "RECEIPT_CONFIRMED",
  "DELIVERED_BASIS",
  "FAILED",
  "BOUNCED",
  "CANCELLED",
  "CORRECTION",
];
const HISTORICAL_ITEM_KEYS = [
  "rental_housing", "management_method", "contract_period", "remuneration",
  "renewal_termination", "manager_registration", "management_services",
  "subcontracting", "liability", "owner_reporting", "tenant_notification",
];
const VERIFICATION_CORRECTION_CATEGORIES = ["EVIDENCE_ERROR", "JUDGMENT_ERROR"];
const EXPLANATION_METHODS = ["IN_PERSON", "IT_REMOTE", "PHONE"];
const EXPLANATION_OUTCOMES = ["COMPLETED", "INCOMPLETE", "FAILED"];
// COV05-M15: method_conditions are explicit per-method confirmations.
// Keys mirror the backend required-condition sets (IT_REMOTE_REQUIRED_
// CONDITIONS / REPORT_PHONE_REQUIRED_CONDITIONS in domain_g104.py).
// Every box starts unchecked; nothing is pre-confirmed.
const EXPLANATION_METHOD_CONDITIONS = {
  IN_PERSON: [],
  IT_REMOTE: [
    ["bidirectional_av", "双方向の音声・映像で説明できる状態だった"],
    ["materials_confirmable", "相手方が説明資料を確認できる状態だった"],
    ["materials_sent_beforehand", "資料を説明開始前に送付していた"],
    ["environment_checked", "相手方の受信環境を確認した"],
    ["recovery_procedure", "中断時の再開手順を案内した"],
  ],
  PHONE: [
    ["identity_verified", "本人確認を実施した"],
    ["materials_delivered", "資料を交付済みだった"],
    ["qa_possible", "質疑応答が可能な状態だった"],
    ["understanding", "相手方の理解を確認した"],
  ],
};

function buildMethodConditions(method, checked) {
  const out = {};
  for (const [key] of EXPLANATION_METHOD_CONDITIONS[method] || []) {
    if (checked[key]) out[key] = true;
  }
  return out;
}

function missingMethodConditions(method, checked) {
  return (EXPLANATION_METHOD_CONDITIONS[method] || [])
    .filter(([key]) => !checked[key])
    .map(([key]) => key);
}

// COV05-M15: submission is intercepted unless the user explicitly
// confirmed understanding (and, for COMPLETED, every required
// method condition). Throwing here means no request is sent at all.
function validateExplanationSubmission(form, checked) {
  if (form.outcome === "COMPLETED" && !form.understanding_confirmed) {
    throw new Error(
      "理解確認が未チェックのため登録できません（実際に理解を確認した場合のみチェックしてください）",
    );
  }
  if (form.outcome === "COMPLETED") {
    const missing = missingMethodConditions(form.method, checked);
    if (missing.length > 0) {
      throw new Error(
        `説明方法 ${form.method} の必須条件が未確認です: ${missing.join(", ")}`,
      );
    }
  }
}
const CONCLUSION_EVENT_KINDS = ["INITIAL", "RENEWAL", "CHANGE", "EXPIRY", "TERMINATION"];
const CONCLUSION_SOURCES = ["SYSTEM", "MANUAL", "MIGRATION", "EXTERNAL_REGISTERED"];
const BOOK_ENTRY_KINDS = ["ORIGINAL", "CHANGE", "CORRECTION", "SUPPLEMENT"];
const COMPLAINT_CLASSES = ["STATUTORY_TENANT", "OTHER_SERVICE", "UNCLASSIFIED"];
const COMPLAINT_ACTION_TYPES = [
  "RECEIVED",
  "CONTACT",
  "INVESTIGATION",
  "RESPONSE",
  "RESOLVED",
  "REOPENED",
  "CORRECTION",
];
const RECEIPT_SUBJECT_TYPES = ["LEASE", "MANAGEMENT_CONTRACT", "DOCUMENT_INSTANCE"];

function parseJsonInput(raw, label) {
  try {
    return JSON.parse(raw);
  } catch {
    throw new Error(`${label} の JSON 形式が正しくありません`);
  }
}

function parseIntField(val, label) {
  const s = String(val ?? "").trim();
  const n = Number(s);
  if (!s || !Number.isInteger(n) || n <= 0) {
    throw new Error(`${label} は正の整数で指定してください`);
  }
  return n;
}

function optIntField(val, label) {
  const s = String(val ?? "").trim();
  if (!s) return undefined;
  return parseIntField(s, label);
}

function nowIsoUtc() {
  return new Date().toISOString().slice(0, 19);
}

function pillToneForStatus(status) {
  if (["ISSUED", "ACTIVE", "CONFIRMED", "COMPLETED", "EXECUTIVE_CONFIRMED", "CLOSED", "RESOLVED"].includes(status)) {
    return "pill pill-green";
  }
  if (["DRAFT", "PENDING", "PENDING_EVIDENCE", "PENDING_CONFIRMATION", "PREPARED", "OPEN", "REGISTERED_ONLY"].includes(status)) {
    return "pill pill-blue";
  }
  if (["CORRECTED", "APPROVED", "SUPERSEDED", "PENDING_SUPPLEMENT", "INCOMPLETE"].includes(status)) {
    return "pill pill-orange";
  }
  if (["VOID", "DISCARDED", "WITHDRAWN", "ACTIVE_BLOCK", "FAILED", "ENDED"].includes(status)) {
    return "pill pill-red";
  }
  return "pill";
}

function deriveDeliveryBadge(row, detailDeliveryStatus) {
  if (detailDeliveryStatus) {
    return detailDeliveryStatus.delivered
      ? { label: "交付済", cls: "pill pill-green" }
      : (detailDeliveryStatus.attempts || []).length > 0
        ? { label: "交付試行あり", cls: "pill pill-orange" }
        : { label: "未交付", cls: "pill pill-blue" };
  }
  if (typeof row.delivered === "boolean") {
    return row.delivered
      ? { label: "交付済", cls: "pill pill-green" }
      : { label: "未交付", cls: "pill pill-blue" };
  }
  if (row.delivery_status) {
    return { label: row.delivery_status, cls: pillToneForStatus(row.delivery_status) };
  }
  if (Array.isArray(row.deliveries)) {
    if (row.deliveries.some((d) => d.completed)) return { label: "交付済", cls: "pill pill-green" };
    if (row.deliveries.length > 0) return { label: "交付試行あり", cls: "pill pill-orange" };
    return { label: "未交付", cls: "pill pill-blue" };
  }
  return {
    label: row.status === "DRAFT" ? "未発行" : "詳細で確認",
    cls: "pill",
  };
}

function deriveExplanationBadge(row) {
  if (row.explanation_status) {
    return { label: row.explanation_status, cls: pillToneForStatus(row.explanation_status) };
  }
  const needsExpl = [
    "EXPLANATION_INITIAL",
    "EXPLANATION_CHANGE",
    "PERIODIC_REPORT",
    "FINAL_REPORT",
  ].includes(row.document_type);
  return {
    label: needsExpl ? "要確認" : "対象外",
    cls: needsExpl ? "pill pill-orange" : "pill",
  };
}

function deriveObligationBadge(row) {
  const label = row.obligation_status || row.legal_applicability || "-";
  return {
    label,
    cls: row.obligation_status ? pillToneForStatus(row.obligation_status) : "pill pill-violet",
  };
}

// S5-G6 (COV05-M26 / COV06-M01) role capabilities for G1-04.
// The backend remains the authority (domain_g104.py require_roles /
// _complaint_manager); this mapping mirrors its NORMALIZED_ROLES and
// gates so the UI can hide/disable operations the signed-in role may
// never perform: executive = administrator|executive, manager gate
// (canWrite) = executive|store_manager, hq_finance gate (canFinance)
// = manager gate | hq_staff|finance, explainer gate (canExplain) =
// manager gate | advisor, read gate (canRead) = executive|hq_finance|
// manager (advisor/hr/owner have no G1-04 read gate).
function g104CapsForRole(accountRole) {
  const canExecutive = accountRole === "administrator" || accountRole === "executive";
  const canWrite = canExecutive || accountRole === "store_manager";
  const canFinance = canWrite || accountRole === "hq_staff" || accountRole === "finance";
  const canExplain = canWrite || accountRole === "advisor";
  const canRead = canFinance;
  return { canRead, canWrite, canExecutive, canFinance, canExplain };
}

function g104RoleNotice(caps) {
  if (!caps) return "";
  if (!caps.canRead) {
    return "この役割では G1-04 の参照・操作権限がありません（参照には manager／hq_finance／executive のいずれかが必要です）";
  }
  if (!caps.canWrite && !caps.canExecutive) {
    return "この役割は参照と帳簿系の一部操作のみ可能です（分類・発行等の書込操作は manager／executive 役割が必要です）";
  }
  return "";
}

// S5-G6 (COV05-M22/M24) complaint classify form helpers.
// Backend semantics verified live (S5Q-22, s5g6 probe):
// - occurred_at / occurred_unknown are tri-state BY KEY PRESENCE:
//   both keys omitted = occurrence untouched (existing value kept);
//   occurred_unknown=true (occurred_at absent) = clear to unknown;
//   occurred_unknown=false REQUIRES an occurred_at, else 422.
// - statutory_class / classification_note are REQUIRED by the backend
//   (omission = 422), so they cannot be left out of the payload; the
//   differential guarantee for them is that the form is always
//   backfilled from the target complaint's actual record (M24) and a
//   submission with no change at all is blocked client-side, so an
//   untouched field can never overwrite a record with stale defaults.
function emptyClassifyForm() {
  return {
    complaint_id: "",
    statutory_class: "STATUTORY_TENANT",
    classification_note: "",
    management_contract_id: "",
    reporter_attribute: "",
    occurred_at: "",
    occurrence_mode: "UNCHANGED",
  };
}

function classifyFormFromComplaint(c) {
  return {
    complaint_id: String(c.id),
    statutory_class: c.statutory_class || "UNCLASSIFIED",
    classification_note: c.classification_note || "",
    management_contract_id:
      c.management_contract_id !== null && c.management_contract_id !== undefined
        ? String(c.management_contract_id)
        : "",
    reporter_attribute: c.reporter_attribute || "",
    occurred_at: c.occurred_unknown
      ? ""
      : c.occurred_at
        ? String(c.occurred_at).replace(" ", "T")
        : "",
    occurrence_mode: "UNCHANGED",
  };
}

function buildClassifyPayload(form) {
  const payload = {
    statutory_class: form.statutory_class,
    classification_note: form.classification_note.trim(),
  };
  const mc = optIntField(form.management_contract_id, "management_contract_id");
  if (mc !== undefined) payload.management_contract_id = mc;
  if (form.reporter_attribute.trim()) {
    payload.reporter_attribute = form.reporter_attribute.trim();
  }
  if (form.occurrence_mode === "SET") {
    const at = form.occurred_at.trim();
    if (!at) {
      throw new Error(
        "発生日時を指定する場合は occurred_at を入力してください（未入力のままでは送信しません）",
      );
    }
    payload.occurred_at = at;
    payload.occurred_unknown = false;
  } else if (form.occurrence_mode === "UNKNOWN") {
    payload.occurred_unknown = true;
  }
  // occurrence_mode === "UNCHANGED": send NEITHER occurred_at nor
  // occurred_unknown, so the backend keeps the existing occurrence.
  return payload;
}

function classifyFormChanged(form, baseline) {
  if (!baseline) return true;
  const keys = [
    "statutory_class",
    "classification_note",
    "management_contract_id",
    "reporter_attribute",
    "occurred_at",
    "occurrence_mode",
  ];
  return keys.some((k) => String(form[k] ?? "") !== String(baseline[k] ?? ""));
}

export default function G104Admin({ apiBase, accountRole }) {
  const [section, setSection] = useState("instances");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [blockers, setBlockers] = useState([]);
  const caps = g104CapsForRole(accountRole);
  const roleNotice = g104RoleNotice(caps);

  const call = async (method, path, payload) => {
    const response = await apiFetch(`${apiBase}/api/rental/g104/${path}`, {
      method,
      credentials: "include",
      headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
      body: payload !== undefined ? JSON.stringify(payload) : undefined,
    });
    const body = await response.json().catch(() => null);
    if (!response.ok) {
      const detail = body?.detail;
      if (detail && Array.isArray(detail.blockers)) {
        setBlockers(detail.blockers);
        throw new Error(detail.blockers.join(" / "));
      }
      if (detail && typeof detail === "object" && detail.message) {
        throw new Error(detail.message);
      }
      throw new Error(typeof detail === "string" ? detail : `HTTP ${response.status}`);
    }
    setBlockers([]);
    return body;
  };

  // S5-G5 COV05-M27: runAction distinguishes (a) the action itself
  // failing, (b) the action succeeding but the follow-up reload failing.
  // opts.onStale is invoked on either failure path so result holders can
  // mark previously shown results as stale instead of silently presenting
  // them as current.
  const runAction = async (fn, successMsg, reloadFn, opts = {}) => {
    setError("");
    setNotice("");
    let out;
    try {
      out = await fn();
    } catch (e) {
      if (opts.onStale) opts.onStale();
      setError(String(e.message || e));
      return null;
    }
    if (successMsg) setNotice(successMsg);
    if (reloadFn) {
      try {
        await reloadFn(out);
      } catch (e) {
        if (opts.onStale) opts.onStale();
        setError(
          `処理は成功しましたが再読込に失敗しました: ${String(e.message || e)}（表示中の結果は古い可能性があります）`,
        );
      }
    }
    return out;
  };

  const tabs = [
    ["instances", "文書一覧"],
    ["templates", "テンプレート管理"],
    ["consents", "承諾管理"],
    ["explanations", "説明・締結"],
    ["books", "法定帳簿"],
    ["reports", "報告書"],
    ["complaints", "苦情"],
    ["receipts", "外部回存"],
  ];

  return (
    <div className="rental-stack">
      <p className="muted">
        G1-04 文書・法令管理：法定書面生成・交付・電子承諾・説明／締結記録・法定帳簿・定期報告・苦情分類・外部回存
      </p>
      <p className="muted">
        {`現在の役割: ${accountRole || "不明"} | 参照: ${caps.canRead ? "可" : "不可"} | 書込（manager）: ${caps.canWrite ? "可" : "不可"} | 役員操作（executive）: ${caps.canExecutive ? "可" : "不可"} | 帳簿系（hq_finance）: ${caps.canFinance ? "可" : "不可"}`}
      </p>
      {roleNotice && <div className="panel" role="note">{roleNotice}</div>}
      <div className="trend-controls">
        {tabs.map(([id, label]) => (
          <button
            type="button"
            key={id}
            className={`secondary-btn view-tab${section === id ? " is-active" : ""}`}
            aria-pressed={section === id}
            onClick={() => {
              setError("");
              setNotice("");
              setBlockers([]);
              setSection(id);
            }}
          >
            {label}
          </button>
        ))}
      </div>
      {notice && <p role="status">{notice}</p>}
      {error && <div className="panel" role="alert">{error}</div>}
      {blockers.length > 0 && (
        <div className="panel" role="alert">
          <h3>阻断事由</h3>
          <ul>{blockers.map((b, i) => <li key={i}>{b}</li>)}</ul>
        </div>
      )}
      {section === "instances" && <InstancesView call={call} runAction={runAction} caps={caps} />}
      {section === "templates" && <TemplatesView call={call} runAction={runAction} caps={caps} />}
      {section === "consents" && <ConsentsView call={call} runAction={runAction} caps={caps} />}
      {section === "explanations" && <ExplanationsView call={call} runAction={runAction} caps={caps} />}
      {section === "books" && <BooksView call={call} runAction={runAction} accountRole={accountRole} caps={caps} />}
      {section === "reports" && <ReportsView call={call} runAction={runAction} caps={caps} />}
      {section === "complaints" && <ComplaintsView call={call} runAction={runAction} caps={caps} />}
      {section === "receipts" && <ReceiptsView call={call} runAction={runAction} caps={caps} />}
    </div>
  );
}

function InstancesView({ call, runAction, caps }) {
  const [items, setItems] = useState([]);
  const [filters, setFilters] = useState({ document_type: "", status: "" });
  const [showCreate, setShowCreate] = useState(false);
  const [errorLocal, setErrorLocal] = useState("");
  const [form, setForm] = useState({
    document_type: "EXPLANATION_INITIAL",
    template_version_id: "",
    management_contract_id: "",
    recipient_party_id: "",
    business_root_key: "",
    conclusion_event_id: "",
    amendment_ref: "",
    report_period_start: "",
    report_period_end: "",
    supersedes_instance_id: "",
    content_snapshot: "{}",
  });
  const [selectedId, setSelectedId] = useState(null);
  const [detail, setDetail] = useState(null);
  const [deliveryStatus, setDeliveryStatus] = useState(null);
  const [delivForm, setDelivForm] = useState({
    method: "EMAIL_SEND",
    destination_snapshot: "{}",
    execution_idempotency_key: `deliv-${Date.now()}`,
    consent_id: "",
    note: "",
  });
  const [eventForm, setEventForm] = useState({
    delivery_id: "",
    event_type: "RECORD_COMPLETED",
    occurred_at: nowIsoUtc(),
    note: "",
    corrects_event_id: "",
    evidence_file_id: "",
  });
  // S5-G1 COV05-M02: manual delivery registration / verification / correction forms.
  const [manualForm, setManualForm] = useState({
    method: "HAND",
    destination_snapshot: "{}",
    execution_idempotency_key: "",
    occurred_at: nowIsoUtc(),
    event_type: "DELIVERED_BASIS",
    evidence_file_id: "",
    note: "",
    legality_assessment: "",
    record_format: "",
  });
  const [verifyForm, setVerifyForm] = useState({
    delivery_id: "",
    event_id: "",
    evidence_file_id: "",
    verification_result: "PASSED",
  });
  const [correctionForm, setCorrectionForm] = useState({
    delivery_id: "",
    verification_id: "",
    reason: "",
    reason_category: "EVIDENCE_ERROR",
    evidence_file_id: "",
  });
  const [verCorrections, setVerCorrections] = useState([]);
  // S5-G1 COV05-M04 (adjudicated scope): historical acceptance wizard (spec 8.6).
  const [histForm, setHistForm] = useState({
    document_type: "CONCLUSION_INITIAL",
    template_version_id: "",
    management_contract_id: "",
    recipient_party_id: "",
    business_root_key: "",
    file_id: "",
    source_event_id: "",
    applicability_mode: "FULL",
    content_snapshot: "{}",
  });
  const [histChecks, setHistChecks] = useState(
    Object.fromEntries(HISTORICAL_ITEM_KEYS.map((k) => [k, false])),
  );
  const [histConfirmForm, setHistConfirmForm] = useState({
    instance_id: "",
    historical_issued_date: "",
    delivery_evidence_ref: "",
  });

  const loadList = async (activeFilters = filters) => {
    const qs = new URLSearchParams();
    if (activeFilters.document_type) qs.set("document_type", activeFilters.document_type);
    if (activeFilters.status) qs.set("status", activeFilters.status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const rows = await call("GET", `instances${suffix}`);
    setItems(Array.isArray(rows) ? rows : []);
  };

  const loadDetail = async (id) => {
    const [inst, ds] = await Promise.all([
      call("GET", `instances/${id}`),
      call("GET", `instances/${id}/delivery-status`),
    ]);
    setSelectedId(id);
    setDetail(inst);
    setDeliveryStatus(ds);
    // S5-G1 COV05-M05: switching instances fully resets every delivery /
    // event / verification form, so no delivery identity or event field
    // from the previous instance can be submitted against this one.
    const firstAttempt = (ds?.attempts || [])[0];
    const firstDeliveryId = firstAttempt ? String(firstAttempt.id) : "";
    setEventForm({
      delivery_id: firstDeliveryId,
      event_type: "RECORD_COMPLETED",
      occurred_at: nowIsoUtc(),
      note: "",
      corrects_event_id: "",
      evidence_file_id: "",
    });
    setDelivForm({
      method: "EMAIL_SEND",
      destination_snapshot: JSON.stringify({ party_id: inst.recipient_party_id }),
      execution_idempotency_key: `deliv-${id}-${Date.now()}`,
      consent_id: "",
      note: "",
    });
    setManualForm({
      method: "HAND",
      destination_snapshot: JSON.stringify({ party_id: inst.recipient_party_id }),
      execution_idempotency_key: `manual-${id}-${Date.now()}`,
      occurred_at: nowIsoUtc(),
      event_type: "DELIVERED_BASIS",
      evidence_file_id: "",
      note: "",
      legality_assessment: "",
      record_format: "",
    });
    setVerifyForm({
      delivery_id: firstDeliveryId,
      event_id: "",
      evidence_file_id: "",
      verification_result: "PASSED",
    });
    setCorrectionForm({
      delivery_id: firstDeliveryId,
      verification_id: "",
      reason: "",
      reason_category: "EVIDENCE_ERROR",
      evidence_file_id: "",
    });
    const correctionLists = await Promise.all(
      (ds?.attempts || []).map((a) =>
        call("GET", `deliveries/${a.id}/verification-corrections`).catch(() => []),
      ),
    );
    setVerCorrections(
      correctionLists.flatMap((rows, i) =>
        (Array.isArray(rows) ? rows : []).map((r) => ({
          ...r,
          delivery_id: (ds?.attempts || [])[i]?.id,
        })),
      ),
    );
  };

  useEffect(() => {
    runAction(() => loadList(filters));
  }, []);

  const createInstance = () => {
    if (form.document_type === "PERIODIC_REPORT" || form.document_type === "FINAL_REPORT") {
      if (!form.report_period_start || !form.report_period_end) {
        setErrorLocal("報告書の生成には period_start / period_end（構造化期間）が必須です");
        return;
      }
      if (form.report_period_end < form.report_period_start) {
        setErrorLocal("period_end は period_start 以降である必要があります");
        return;
      }
    }
    return runAction(
      () =>
        call("POST", "instances", {
          document_type: form.document_type,
          template_version_id: form.template_version_id.trim()
            ? parseIntField(form.template_version_id, "template_version_id")
            : undefined,
          management_contract_id: parseIntField(form.management_contract_id, "management_contract_id"),
          recipient_party_id: parseIntField(form.recipient_party_id, "recipient_party_id"),
          business_root_key: form.business_root_key.trim(),
          ...((form.document_type === "PERIODIC_REPORT" || form.document_type === "FINAL_REPORT")
            ? {
                subject_refs: {
                  period_start: form.report_period_start,
                  period_end: form.report_period_end,
                },
              }
            : {}),
          ...(form.document_type.startsWith("CONCLUSION_") && form.conclusion_event_id.trim()
            ? { source_event_id: String(parseIntField(form.conclusion_event_id, "conclusion_event_id")) }
            : {}),
          ...(form.document_type.startsWith("EXPLANATION_") && form.conclusion_event_id.trim()
            ? { subject_refs: { conclusion_event_id: parseIntField(form.conclusion_event_id, "conclusion_event_id") } }
            : form.document_type.startsWith("EXPLANATION_") && form.amendment_ref.trim()
              ? { subject_refs: { amendment_ref: form.amendment_ref.trim() } }
              : {}),
          ...(form.supersedes_instance_id.trim()
            ? { supersedes_instance_id: parseIntField(form.supersedes_instance_id, "supersedes_instance_id") }
            : {}),
          content_snapshot: parseJsonInput(form.content_snapshot, "content_snapshot"),
        }),
      "文書インスタンスを生成しました",
      async (created) => {
        setShowCreate(false);
        await loadList();
        if (created?.id) await loadDetail(created.id);
      },
    );
  };

  const attempts = deliveryStatus?.attempts || detail?.deliveries || [];

  return (
    <div className="rental-stack">
      <div className="panel rental-form">
        <div className="rental-fields">
          <label>
            文書種別
            <select
              value={filters.document_type}
              onChange={(e) => {
                const next = { ...filters, document_type: e.target.value };
                setFilters(next);
                runAction(() => loadList(next));
              }}
            >
              <option value="">すべて</option>
              {DOC_TYPES.map((dt) => <option key={dt} value={dt}>{dt}</option>)}
            </select>
          </label>
          <label>
            文書状態
            <select
              value={filters.status}
              onChange={(e) => {
                const next = { ...filters, status: e.target.value };
                setFilters(next);
                runAction(() => loadList(next));
              }}
            >
              <option value="">すべて</option>
              {INSTANCE_STATUSES.map((st) => <option key={st} value={st}>{st}</option>)}
            </select>
          </label>
        </div>
        <div className="rental-controls">
          <button type="button" className="secondary-btn" onClick={() => runAction(() => loadList())}>
            再読込
          </button>
          <button type="button" className="primary-btn" onClick={() => setShowCreate((v) => !v)}>
            {showCreate ? "閉じる" : "生成"}
          </button>
        </div>
      </div>

      {showCreate && (
        <div className="panel rental-form">
          <h3>文書インスタンス生成</h3>
          <div className="rental-fields">
            <label>
              document_type
              <select
                value={form.document_type}
                onChange={(e) => setForm({ ...form, document_type: e.target.value })}
              >
                {DOC_TYPES.map((dt) => <option key={dt} value={dt}>{dt}</option>)}
              </select>
            </label>
            <label>
              template_version_id（省略時は既定の有効版）
              <input
                inputMode="numeric"
                value={form.template_version_id}
                onChange={(e) => setForm({ ...form, template_version_id: e.target.value })}
              />
            </label>
            <label>
              management_contract_id
              <input
                inputMode="numeric"
                value={form.management_contract_id}
                onChange={(e) => setForm({ ...form, management_contract_id: e.target.value })}
              />
            </label>
            <label>
              recipient_party_id
              <input
                inputMode="numeric"
                value={form.recipient_party_id}
                onChange={(e) => setForm({ ...form, recipient_party_id: e.target.value })}
              />
            </label>
            <label>
              business_root_key
              <input
                value={form.business_root_key}
                onChange={(e) => setForm({ ...form, business_root_key: e.target.value })}
              />
            </label>
            {(form.document_type.startsWith("CONCLUSION_") || form.document_type.startsWith("EXPLANATION_")) && (
              <label>
                契約締結事実 ID
                <input
                  inputMode="numeric"
                  value={form.conclusion_event_id}
                  onChange={(e) => setForm({ ...form, conclusion_event_id: e.target.value })}
                />
              </label>
            )}
            {(form.document_type === "PERIODIC_REPORT" || form.document_type === "FINAL_REPORT") && (
              <>
                <label>
                  period_start（報告書の対象期間・開始）
                  <input
                    type="date"
                    value={form.report_period_start}
                    onChange={(e) => setForm({ ...form, report_period_start: e.target.value })}
                  />
                </label>
                <label>
                  period_end（報告書の対象期間・終了）
                  <input
                    type="date"
                    value={form.report_period_end}
                    onChange={(e) => setForm({ ...form, report_period_end: e.target.value })}
                  />
                </label>
              </>
            )}
            <label>
              supersedes_instance_id（訂正版の場合のみ：差し替え元の発行済文書 ID）
              <input
                inputMode="numeric"
                value={form.supersedes_instance_id}
                onChange={(e) => setForm({ ...form, supersedes_instance_id: e.target.value })}
              />
            </label>
            {form.document_type.startsWith("EXPLANATION_") && !form.conclusion_event_id.trim() && (
              <label>
                契約締結事実の source_ref
                <input
                  value={form.amendment_ref}
                  onChange={(e) => setForm({ ...form, amendment_ref: e.target.value })}
                />
              </label>
            )}
          </div>
          <label>
            {form.document_type.startsWith("EXPLANATION_")
              ? "content_snapshot（explained_terms に説明した契約条件を入力）"
              : "content_snapshot (JSON)"}
            <textarea
              rows={4}
              value={form.content_snapshot}
              onChange={(e) => setForm({ ...form, content_snapshot: e.target.value })}
            />
          </label>
          {errorLocal && <div className="panel" role="alert">{errorLocal}</div>}
          <div className="rental-controls">
            <button type="button" className="primary-btn" disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"} onClick={createInstance}>
              生成を実行
            </button>
          </div>
        </div>
      )}

      <div className="panel table-scroll">
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>文書番号</th>
              <th>種別</th>
              <th>契約 / 宛先</th>
              <th>文書状態</th>
              <th>交付状態</th>
              <th>説明状態</th>
              <th>義務状態</th>
            </tr>
          </thead>
          <tbody>
            {items.length === 0 && (
              <tr>
                <td colSpan={8}>データがありません</td>
              </tr>
            )}
            {items.map((row) => {
              const delivBadge = deriveDeliveryBadge(row, selectedId === row.id ? deliveryStatus : null);
              const explBadge = deriveExplanationBadge(row);
              const oblBadge = deriveObligationBadge(row);
              return (
                <tr
                  key={row.id}
                  className="click-row"
                  onClick={() => runAction(() => loadDetail(row.id))}
                >
                  <td>#{row.id}</td>
                  <td>{row.doc_number || `${row.business_root_key}#r${row.revision_no}`}</td>
                  <td>{row.document_type}</td>
                  <td>{`契約 ${row.management_contract_id} / 当事者 ${row.recipient_party_id}`}</td>
                  <td><span className={pillToneForStatus(row.status)}>{row.status}</span></td>
                  <td><span className={delivBadge.cls}>{delivBadge.label}</span></td>
                  <td><span className={explBadge.cls}>{explBadge.label}</span></td>
                  <td><span className={oblBadge.cls}>{oblBadge.label}</span></td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {detail && (
        <div className="panel rental-stack">
          <div className="panel-head">
            <h3>{`文書詳細 #${detail.id} (${detail.doc_number || detail.business_root_key})`}</h3>
            <div className="rental-controls">
              <span className={pillToneForStatus(detail.status)}>{`文書: ${detail.status}`}</span>
              <span className={deriveDeliveryBadge(detail, deliveryStatus).cls}>
                {`交付: ${deriveDeliveryBadge(detail, deliveryStatus).label}`}
              </span>
              <span className={deriveExplanationBadge(detail).cls}>
                {`説明: ${deriveExplanationBadge(detail).label}`}
              </span>
              <span className={deriveObligationBadge(detail).cls}>
                {`義務: ${deriveObligationBadge(detail).label}`}
              </span>
            </div>
          </div>
          <p className="muted">
            {`種別: ${detail.document_type} / 契約: ${detail.management_contract_id} / 宛先: ${detail.recipient_party_id} / テンプレート版: ${detail.template_version_id} / rev ${detail.revision_no}`}
          </p>
          <p>
            <strong>package_hash:</strong> <code>{detail.package_hash || "未発行"}</code>
          </p>
          <p>
            <strong>approval_hash:</strong> <code>{detail.approval_hash || "未確認"}</code>
          </p>
          <details open>
            <summary>content_snapshot</summary>
            <pre>{JSON.stringify(detail.content_snapshot, null, 2)}</pre>
          </details>

          <div className="rental-controls">
            <button
              type="button"
              className="secondary-btn"
              onClick={() =>
                runAction(
                  () => call("POST", `instances/${detail.id}/second-confirm`, {}),
                  "第二者確認を完了しました",
                  async () => {
                    await loadList();
                    await loadDetail(detail.id);
                  },
                )
              } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
              第二者確認
            </button>
            <button
              type="button"
              className="primary-btn"
              onClick={() =>
                runAction(
                  () => call("POST", `instances/${detail.id}/issue`, {}),
                  "文書を発行しました",
                  async () => {
                    await loadList();
                    await loadDetail(detail.id);
                  },
                )
              } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
              発行
            </button>
          </div>

          <fieldset className="rental-form">
            <legend>交付実行（POST /deliveries/execute）</legend>
            <div className="rental-fields">
              <label>
                交付方法
                <select
                  value={delivForm.method}
                  onChange={(e) => setDelivForm({ ...delivForm, method: e.target.value })}
                >
                  {DELIVERY_METHODS.map(([val, label, disabled]) => (
                    <option key={val} value={val} disabled={disabled}>{label}</option>
                  ))}
                </select>
              </label>
              <label>
                execution_idempotency_key
                <input
                  value={delivForm.execution_idempotency_key}
                  onChange={(e) => setDelivForm({ ...delivForm, execution_idempotency_key: e.target.value })}
                />
              </label>
              <label>
                consent_id（任意）
                <input
                  inputMode="numeric"
                  value={delivForm.consent_id}
                  onChange={(e) => setDelivForm({ ...delivForm, consent_id: e.target.value })}
                />
              </label>
              <p className="hint">
                現在のバージョンではシステム実行（SYSTEM_EXECUTED）は利用できません：
                登録済みの実行器が存在しないため、実行リクエストはサーバ側で
                拒否されます。交付は下の「人工交付登記（MANUAL_REGISTERED）」から
                登記してください（RW3-M02）。
              </p>
            </div>
            <label>
              destination_snapshot (JSON)
              <textarea
                rows={2}
                value={delivForm.destination_snapshot}
                onChange={(e) => setDelivForm({ ...delivForm, destination_snapshot: e.target.value })}
              />
            </label>
            <div className="rental-controls">
              <button
                type="button"
                className="primary-btn"
                disabled
                title="現在のバージョンではシステム実行は利用できません（人工交付登記のみ）"
                onClick={() =>
                  runAction(
                    () =>
                      call("POST", "deliveries/execute", {
                        instance_id: detail.id,
                        method: delivForm.method,
                        destination_snapshot: parseJsonInput(
                          delivForm.destination_snapshot,
                          "destination_snapshot",
                        ),
                        execution_idempotency_key: delivForm.execution_idempotency_key.trim(),
                        ...(optIntField(delivForm.consent_id, "consent_id") !== undefined
                          ? { consent_id: optIntField(delivForm.consent_id, "consent_id") }
                          : {}),
                        ...(delivForm.note ? { note: delivForm.note } : {}),
                      }),
                    "交付を実行しました",
                    () => loadDetail(detail.id),
                  )
                }
              >
                交付実行
              </button>
            </div>
          </fieldset>

          <h4>交付タイムライン（attempts: {attempts.length} 件）</h4>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Delivery ID</th>
                  <th>試行</th>
                  <th>方法 / チャネル</th>
                  <th>判定</th>
                  <th>イベント履歴</th>
                </tr>
              </thead>
              <tbody>
                {attempts.length === 0 && (
                  <tr>
                    <td colSpan={5}>交付試行はまだありません</td>
                  </tr>
                )}
                {attempts.map((a) => (
                  <tr key={a.id}>
                    <td>#{a.id}</td>
                    <td>{`#${a.attempt_no} (${a.status})`}</td>
                    <td>{`${a.method} / ${a.channel}`}</td>
                    <td>
                      <span className={a.completed ? "pill pill-green" : "pill pill-orange"}>
                        {a.completed ? "完了" : "未完了"}
                      </span>
                    </td>
                    <td>
                      {(a.events || []).length === 0
                        ? "イベントなし"
                        : (a.events || []).map((ev) => (
                            <div key={ev.id}>
                              {`#${ev.id} ${ev.event_type} (${ev.occurred_at || ev.occurred_on || ""})${ev.note ? ` - ${ev.note}` : ""}`}
                              <button
                                type="button"
                                className="secondary-btn"
                                onClick={() => {
                                  setVerifyForm({
                                    delivery_id: String(a.id),
                                    event_id: String(ev.id),
                                    evidence_file_id: ev.evidence_file_id ? String(ev.evidence_file_id) : "",
                                    verification_result: "PASSED",
                                  });
                                  setCorrectionForm((prev) => ({ ...prev, delivery_id: String(a.id) }));
                                  setEventForm((prev) => ({ ...prev, delivery_id: String(a.id) }));
                                }}
                              >
                                核査対象に設定
                              </button>
                            </div>
                          ))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <fieldset className="rental-form">
            <legend>人工交付登記（POST /deliveries/register-manual）</legend>
            <div className="rental-fields">
              <label>
                交付方法（人工交付）
                <select
                  value={manualForm.method}
                  onChange={(e) => setManualForm({ ...manualForm, method: e.target.value })}
                >
                  {DELIVERY_METHODS.map(([val, label, disabled]) => (
                    <option key={val} value={val} disabled={disabled}>{label}</option>
                  ))}
                </select>
              </label>
              <label>
                execution_idempotency_key
                <input
                  value={manualForm.execution_idempotency_key}
                  onChange={(e) => setManualForm({ ...manualForm, execution_idempotency_key: e.target.value })}
                />
              </label>
              <label>
                occurred_at（実際の交付発生時刻）
                <input
                  value={manualForm.occurred_at}
                  onChange={(e) => setManualForm({ ...manualForm, occurred_at: e.target.value })}
                />
              </label>
              <label>
                初期イベント event_type
                <select
                  value={manualForm.event_type}
                  onChange={(e) => setManualForm({ ...manualForm, event_type: e.target.value })}
                >
                  {DELIVERY_EVENT_TYPES.filter((et) => et !== "CORRECTION").map((et) => (
                    <option key={et} value={et}>{et}</option>
                  ))}
                </select>
              </label>
              <label>
                evidence_file_id（初期イベントの証憑）
                <input
                  inputMode="numeric"
                  value={manualForm.evidence_file_id}
                  onChange={(e) => setManualForm({ ...manualForm, evidence_file_id: e.target.value })}
                />
              </label>
              <label>
                legality_assessment（任意：ILLEGAL_RECORDED のみ記録として保持）
                <select
                  value={manualForm.legality_assessment}
                  onChange={(e) => setManualForm({ ...manualForm, legality_assessment: e.target.value })}
                >
                  <option value="">指定なし</option>
                  <option value="UNVERIFIED">UNVERIFIED</option>
                  <option value="ILLEGAL_RECORDED">ILLEGAL_RECORDED</option>
                </select>
              </label>
              <label>
                record_format（任意）
                <input
                  value={manualForm.record_format}
                  onChange={(e) => setManualForm({ ...manualForm, record_format: e.target.value })}
                />
              </label>
              <label>
                note（任意）
                <input
                  value={manualForm.note}
                  onChange={(e) => setManualForm({ ...manualForm, note: e.target.value })}
                />
              </label>
            </div>
            <label>
              destination_snapshot (JSON)
              <textarea
                rows={2}
                value={manualForm.destination_snapshot}
                onChange={(e) => setManualForm({ ...manualForm, destination_snapshot: e.target.value })}
              />
            </label>
            <div className="rental-controls">
              <button
                type="button"
                className="primary-btn"
                onClick={() =>
                  runAction(
                    () =>
                      call("POST", "deliveries/register-manual", {
                        instance_id: detail.id,
                        method: manualForm.method,
                        destination_snapshot: parseJsonInput(
                          manualForm.destination_snapshot,
                          "destination_snapshot",
                        ),
                        execution_idempotency_key: manualForm.execution_idempotency_key.trim(),
                        occurred_at: manualForm.occurred_at.trim(),
                        events: [
                          {
                            event_type: manualForm.event_type,
                            occurred_at: manualForm.occurred_at.trim(),
                            ...(optIntField(manualForm.evidence_file_id, "evidence_file_id") !== undefined
                              ? { evidence_file_id: optIntField(manualForm.evidence_file_id, "evidence_file_id") }
                              : {}),
                          },
                        ],
                        ...(manualForm.note ? { note: manualForm.note } : {}),
                        ...(manualForm.legality_assessment
                          ? { legality_assessment: manualForm.legality_assessment }
                          : {}),
                        ...(manualForm.record_format ? { record_format: manualForm.record_format } : {}),
                      }),
                    "人工交付を登記しました",
                    () => loadDetail(detail.id),
                  )
                } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                人工交付を登記
              </button>
            </div>
          </fieldset>

          <fieldset className="rental-form">
            <legend>交付核査（POST /deliveries/{`{id}`}/verifications）</legend>
            <div className="rental-fields">
              <label>
                delivery_id
                <input
                  inputMode="numeric"
                  value={verifyForm.delivery_id}
                  onChange={(e) => setVerifyForm({ ...verifyForm, delivery_id: e.target.value })}
                />
              </label>
              <label>
                event_id（交付基礎イベント）
                <input
                  inputMode="numeric"
                  value={verifyForm.event_id}
                  onChange={(e) => setVerifyForm({ ...verifyForm, event_id: e.target.value })}
                />
              </label>
              <label>
                evidence_file_id（対象イベントに紐付く証憑）
                <input
                  inputMode="numeric"
                  value={verifyForm.evidence_file_id}
                  onChange={(e) => setVerifyForm({ ...verifyForm, evidence_file_id: e.target.value })}
                />
              </label>
              <label>
                verification_result
                <select
                  value={verifyForm.verification_result}
                  onChange={(e) => setVerifyForm({ ...verifyForm, verification_result: e.target.value })}
                >
                  <option value="PASSED">PASSED</option>
                  <option value="FAILED">FAILED</option>
                </select>
              </label>
            </div>
            <div className="rental-controls">
              <button
                type="button"
                className="primary-btn"
                onClick={() =>
                  runAction(
                    () => {
                      const did = parseIntField(verifyForm.delivery_id, "delivery_id");
                      return call("POST", `deliveries/${did}/verifications`, {
                        event_id: parseIntField(verifyForm.event_id, "event_id"),
                        evidence_file_id: parseIntField(verifyForm.evidence_file_id, "evidence_file_id"),
                        verification_result: verifyForm.verification_result,
                      });
                    },
                    "交付核査を登録しました",
                    () => loadDetail(detail.id),
                  )
                } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                核査を登録
              </button>
            </div>
          </fieldset>

          <fieldset className="rental-form">
            <legend>核査訂正（POST /deliveries/{`{id}`}/verifications/{`{verification_id}`}/corrections）</legend>
            <div className="rental-fields">
              <label>
                delivery_id
                <input
                  inputMode="numeric"
                  value={correctionForm.delivery_id}
                  onChange={(e) => setCorrectionForm({ ...correctionForm, delivery_id: e.target.value })}
                />
              </label>
              <label>
                verification_id（PASSED 核査記録）
                <input
                  inputMode="numeric"
                  value={correctionForm.verification_id}
                  onChange={(e) => setCorrectionForm({ ...correctionForm, verification_id: e.target.value })}
                />
              </label>
              <label>
                reason_category
                <select
                  value={correctionForm.reason_category}
                  onChange={(e) => setCorrectionForm({ ...correctionForm, reason_category: e.target.value })}
                >
                  {VERIFICATION_CORRECTION_CATEGORIES.map((c) => (
                    <option key={c} value={c}>{c}</option>
                  ))}
                </select>
              </label>
              <label>
                evidence_file_id（訂正証憑）
                <input
                  inputMode="numeric"
                  value={correctionForm.evidence_file_id}
                  onChange={(e) => setCorrectionForm({ ...correctionForm, evidence_file_id: e.target.value })}
                />
              </label>
              <label>
                reason（訂正理由）
                <input
                  value={correctionForm.reason}
                  onChange={(e) => setCorrectionForm({ ...correctionForm, reason: e.target.value })}
                />
              </label>
            </div>
            <div className="rental-controls">
              <button
                type="button"
                className="secondary-btn"
                onClick={() =>
                  runAction(
                    () => {
                      const did = parseIntField(correctionForm.delivery_id, "delivery_id");
                      const vid = parseIntField(correctionForm.verification_id, "verification_id");
                      return call("POST", `deliveries/${did}/verifications/${vid}/corrections`, {
                        correction_effect: "INVALIDATE",
                        reason: correctionForm.reason.trim(),
                        reason_category: correctionForm.reason_category,
                        evidence_file_id: parseIntField(correctionForm.evidence_file_id, "evidence_file_id"),
                      });
                    },
                    "核査訂正を登録しました",
                    () => loadDetail(detail.id),
                  )
                } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                核査を訂正（INVALIDATE）
              </button>
            </div>
            {verCorrections.length > 0 && (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr><th>訂正 ID</th><th>Delivery</th><th>元の核査</th><th>理由</th><th>証憑</th></tr>
                  </thead>
                  <tbody>
                    {verCorrections.map((c) => (
                      <tr key={c.id}>
                        <td>#{c.id}</td>
                        <td>{`#${c.delivery_id}`}</td>
                        <td>{`#${c.original_verification_id} (${c.correction_effect})`}</td>
                        <td>{c.reason}</td>
                        <td>{`file #${c.evidence_file_id}`}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </fieldset>

          <h4>訂正チェーン（supersede）</h4>
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr><th>ID</th><th>rev</th><th>状態</th><th>差し替え元</th><th>文書番号</th></tr>
              </thead>
              <tbody>
                {(detail.chain || []).length === 0 && (
                  <tr><td colSpan={5}>訂正チェーン情報がありません</td></tr>
                )}
                {(detail.chain || []).map((c) => (
                  <tr key={c.id} className="click-row" onClick={() => runAction(() => loadDetail(c.id))}>
                    <td>#{c.id}</td>
                    <td>{`r${c.revision_no}`}</td>
                    <td><span className={pillToneForStatus(c.status)}>{c.status}</span></td>
                    <td>{c.supersedes_instance_id ? `#${c.supersedes_instance_id}` : "-"}</td>
                    <td>{c.doc_number || `${c.business_root_key}#r${c.revision_no}`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <fieldset className="rental-form">
            <legend>イベント追加（POST /deliveries/{`{id}`}/events）</legend>
            <div className="rental-fields">
              <label>
                delivery_id
                <input
                  inputMode="numeric"
                  value={eventForm.delivery_id}
                  onChange={(e) => setEventForm({ ...eventForm, delivery_id: e.target.value })}
                />
              </label>
              <label>
                event_type
                <select
                  value={eventForm.event_type}
                  onChange={(e) => setEventForm({ ...eventForm, event_type: e.target.value })}
                >
                  {DELIVERY_EVENT_TYPES.map((et) => <option key={et} value={et}>{et}</option>)}
                </select>
              </label>
              <label>
                occurred_at
                <input
                  value={eventForm.occurred_at}
                  onChange={(e) => setEventForm({ ...eventForm, occurred_at: e.target.value })}
                />
              </label>
              <label>
                note（任意）
                <input
                  value={eventForm.note}
                  onChange={(e) => setEventForm({ ...eventForm, note: e.target.value })}
                />
              </label>
              <label>
                evidence_file_id（完了イベントには実行証憑が必須）
                <input
                  inputMode="numeric"
                  value={eventForm.evidence_file_id}
                  onChange={(e) => setEventForm({ ...eventForm, evidence_file_id: e.target.value })}
                />
              </label>
              {eventForm.event_type === "CORRECTION" && (
                <label>
                  corrects_event_id
                  <input
                    inputMode="numeric"
                    value={eventForm.corrects_event_id}
                    onChange={(e) => setEventForm({ ...eventForm, corrects_event_id: e.target.value })}
                  />
                </label>
              )}
            </div>
            <div className="rental-controls">
              <button
                type="button"
                className="secondary-btn"
                onClick={() =>
                  runAction(
                    () => {
                      const did = parseIntField(eventForm.delivery_id, "delivery_id");
                      const payload = {
                        event_type: eventForm.event_type,
                        occurred_at: eventForm.occurred_at.trim(),
                        ...(eventForm.note ? { note: eventForm.note } : {}),
                        ...(optIntField(eventForm.evidence_file_id, "evidence_file_id") !== undefined
                          ? { evidence_file_id: optIntField(eventForm.evidence_file_id, "evidence_file_id") }
                          : {}),
                      };
                      if (eventForm.event_type === "CORRECTION") {
                        payload.corrects_event_id = parseIntField(
                          eventForm.corrects_event_id,
                          "corrects_event_id",
                        );
                        payload.correction_effect = "INVALIDATE";
                      }
                      return call("POST", `deliveries/${did}/events`, payload);
                    },
                    "交付イベントを追加しました",
                    () => loadDetail(detail.id),
                  )
                } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                イベント追加
              </button>
            </div>
          </fieldset>
        </div>
      )}

      <div className="panel rental-form">
        <h3>歴史承接登記ウィザード（§8.6 / POST /instances/accept-historical）</h3>
        <div className="rental-fields">
          <label>
            document_type
            <select
              value={histForm.document_type}
              onChange={(e) => setHistForm({ ...histForm, document_type: e.target.value })}
            >
              <option value="CONCLUSION_INITIAL">CONCLUSION_INITIAL</option>
              <option value="CONCLUSION_CHANGE">CONCLUSION_CHANGE</option>
            </select>
          </label>
          <label>
            template_version_id（任意）
            <input
              inputMode="numeric"
              value={histForm.template_version_id}
              onChange={(e) => setHistForm({ ...histForm, template_version_id: e.target.value })}
            />
          </label>
          <label>
            management_contract_id
            <input
              inputMode="numeric"
              value={histForm.management_contract_id}
              onChange={(e) => setHistForm({ ...histForm, management_contract_id: e.target.value })}
            />
          </label>
          <label>
            recipient_party_id
            <input
              inputMode="numeric"
              value={histForm.recipient_party_id}
              onChange={(e) => setHistForm({ ...histForm, recipient_party_id: e.target.value })}
            />
          </label>
          <label>
            business_root_key（任意）
            <input
              value={histForm.business_root_key}
              onChange={(e) => setHistForm({ ...histForm, business_root_key: e.target.value })}
            />
          </label>
          <label>
            file_id（歴史文書ファイル）
            <input
              inputMode="numeric"
              value={histForm.file_id}
              onChange={(e) => setHistForm({ ...histForm, file_id: e.target.value })}
            />
          </label>
          <label>
            source_event_id（任意）
            <input
              value={histForm.source_event_id}
              onChange={(e) => setHistForm({ ...histForm, source_event_id: e.target.value })}
            />
          </label>
          <label>
            applicability_mode
            <select
              value={histForm.applicability_mode}
              onChange={(e) => setHistForm({ ...histForm, applicability_mode: e.target.value })}
            >
              <option value="FULL">FULL</option>
              <option value="DELTA">DELTA</option>
            </select>
          </label>
        </div>
        <fieldset className="rental-form">
          <legend>法定記載事項チェックリスト（11 項目すべて必須）</legend>
          <div className="rental-fields">
            {HISTORICAL_ITEM_KEYS.map((k) => (
              <label key={k}>
                <input
                  type="checkbox"
                  checked={!!histChecks[k]}
                  onChange={(e) => setHistChecks({ ...histChecks, [k]: e.target.checked })}
                />
                {k}
              </label>
            ))}
          </div>
        </fieldset>
        <label>
          content_snapshot (JSON)
          <textarea
            rows={2}
            value={histForm.content_snapshot}
            onChange={(e) => setHistForm({ ...histForm, content_snapshot: e.target.value })}
          />
        </label>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () =>
                  call("POST", "instances/accept-historical", {
                    document_type: histForm.document_type,
                    management_contract_id: parseIntField(histForm.management_contract_id, "management_contract_id"),
                    recipient_party_id: parseIntField(histForm.recipient_party_id, "recipient_party_id"),
                    item_checks: Object.fromEntries(
                      HISTORICAL_ITEM_KEYS.map((k) => [k, !!histChecks[k]]),
                    ),
                    file_id: parseIntField(histForm.file_id, "file_id"),
                    applicability_mode: histForm.applicability_mode,
                    content_snapshot: parseJsonInput(histForm.content_snapshot, "content_snapshot"),
                    ...(optIntField(histForm.template_version_id, "template_version_id") !== undefined
                      ? { template_version_id: optIntField(histForm.template_version_id, "template_version_id") }
                      : {}),
                    ...(histForm.business_root_key.trim()
                      ? { business_root_key: histForm.business_root_key.trim() }
                      : {}),
                    ...(histForm.source_event_id.trim()
                      ? { source_event_id: histForm.source_event_id.trim() }
                      : {}),
                  }),
                "歴史承接を登記しました",
                async (created) => {
                  await loadList();
                  if (created?.id) {
                    setHistConfirmForm((prev) => ({ ...prev, instance_id: String(created.id) }));
                    await loadDetail(created.id);
                  }
                },
              )
            } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
            歴史承接を登記
          </button>
        </div>
        <div className="rental-fields">
          <label>
            確定対象 instance_id
            <input
              inputMode="numeric"
              value={histConfirmForm.instance_id}
              onChange={(e) => setHistConfirmForm({ ...histConfirmForm, instance_id: e.target.value })}
            />
          </label>
          <label>
            historical_issued_date（任意）
            <input
              value={histConfirmForm.historical_issued_date}
              onChange={(e) => setHistConfirmForm({ ...histConfirmForm, historical_issued_date: e.target.value })}
            />
          </label>
          <label>
            delivery_evidence_ref（任意）
            <input
              value={histConfirmForm.delivery_evidence_ref}
              onChange={(e) => setHistConfirmForm({ ...histConfirmForm, delivery_evidence_ref: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="secondary-btn"
            onClick={() =>
              runAction(
                () => {
                  const hid = parseIntField(histConfirmForm.instance_id, "instance_id");
                  return call("POST", `instances/${hid}/accept-historical-confirm`, {
                    ...(histConfirmForm.historical_issued_date.trim()
                      ? { historical_issued_date: histConfirmForm.historical_issued_date.trim() }
                      : {}),
                    ...(histConfirmForm.delivery_evidence_ref.trim()
                      ? { delivery_evidence_ref: histConfirmForm.delivery_evidence_ref.trim() }
                      : {}),
                  });
                },
                "歴史承接を確定しました",
                async () => {
                  await loadList();
                  const hid = histConfirmForm.instance_id.trim();
                  if (hid) await loadDetail(parseIntField(hid, "instance_id"));
                },
              )
            } disabled={!caps.canExecutive} title={caps.canExecutive ? "" : "権限がありません（executive 役割が必要です）"}>
            歴史承接を確定（executive）
          </button>
        </div>
      </div>
    </div>
  );
}

function TemplatesView({ call, runAction, caps }) {
  const [templates, setTemplates] = useState([]);
  const [versions, setVersions] = useState([]);
  const [baselines, setBaselines] = useState([]);
  const [tplForm, setTplForm] = useState({
    document_type: "EXPLANATION_INITIAL",
    template_name: "",
    description: "",
  });
  const [verForm, setVerForm] = useState({
    template_id: "",
    body_definition: '{"sections": [], "checklist": []}',
    legal_source_refs: "[]",
    planned_from: todayJst(),
    planned_to: "",
  });
  const [baseForm, setBaseForm] = useState({
    legal_class: "STATUTORY_EXPLANATION",
    law_source_ref: "",
    version: "1",
    effective_from: todayJst(),
    items: "[]",
  });
  // S5-G7 (COV05-M07): version review / revise / baseline-diff state.
  const [detail, setDetail] = useState(null);
  const [detailBaselineId, setDetailBaselineId] = useState("");
  const [reviewedHash, setReviewedHash] = useState({});
  const [reviseForm, setReviseForm] = useState({
    body_definition: "",
    legal_source_refs: "",
    planned_from: "",
    planned_to: "",
  });

  const loadAll = async () => {
    const [t, v, b] = await Promise.all([
      call("GET", "templates"),
      call("GET", "template-versions"),
      call("GET", "baselines"),
    ]);
    setTemplates(Array.isArray(t) ? t : []);
    setVersions(Array.isArray(v) ? v : []);
    setBaselines(Array.isArray(b) ? b : []);
  };

  useEffect(() => {
    runAction(loadAll);
  }, []);

  // --- S5-G7 helpers: item keys, baseline resolution, diff, review gate ---
  const itemKeyOf = (it) => {
    if (!it || typeof it !== "object") return "";
    return String(it.item_key || it.item || it.name || "");
  };
  const versionItemsOf = (ver) => {
    const items = ver && ver.body_definition ? ver.body_definition.items : null;
    return Array.isArray(items) ? items : [];
  };
  const legalClassOfVersion = (ver) => {
    const tpl = templates.find((t) => t.id === (ver && ver.template_id));
    return tpl ? LEGAL_CLASS_BY_DOC_TYPE[tpl.document_type] || null : null;
  };
  const baselineForVersion = (ver, baselineIdOverride) => {
    if (baselineIdOverride) {
      const chosen = baselines.find((b) => b.id === Number(baselineIdOverride));
      if (chosen) return chosen;
    }
    const refs = ver ? ver.legal_source_refs : null;
    if (refs && !Array.isArray(refs) && refs.baseline_id) {
      const referenced = baselines.find((b) => b.id === Number(refs.baseline_id));
      if (referenced) return referenced;
    }
    const lc = legalClassOfVersion(ver);
    if (!lc) return null;
    const active = baselines
      .filter((b) => b.legal_class === lc && b.status === "ACTIVE")
      .sort((a, b) => (b.version - a.version) || (b.id - a.id));
    return active[0] || null;
  };
  const diffForVersion = (ver, baseline) => {
    const verKeys = versionItemsOf(ver).map(itemKeyOf).filter(Boolean);
    if (!baseline) return { missing: [], extra: verKeys, baselineItems: [] };
    const baseItems = Array.isArray(baseline.items) ? baseline.items : [];
    const baseKeys = baseItems.map(itemKeyOf).filter(Boolean);
    return {
      missing: baseKeys.filter((k) => !verKeys.includes(k)),
      extra: verKeys.filter((k) => !baseKeys.includes(k)),
      baselineItems: baseItems,
    };
  };
  const reviewGate = (ver) => {
    const baseline = baselineForVersion(ver);
    const diff = diffForVersion(ver, baseline);
    const reviewed = reviewedHash[ver.id] === ver.content_hash;
    return { baseline, diff, reviewed, ok: reviewed && diff.missing.length === 0 };
  };
  const loadVersionDetail = async (versionId, markReviewed = true) => {
    const d = await call("GET", `template-versions/${versionId}`);
    setDetail(d);
    setReviseForm({
      body_definition: JSON.stringify(d.body_definition || {}, null, 2),
      legal_source_refs: JSON.stringify(d.legal_source_refs ?? [], null, 2),
      planned_from: d.planned_from || "",
      planned_to: d.planned_to || "",
    });
    const base = baselineForVersion(d);
    setDetailBaselineId(base ? String(base.id) : "");
    if (markReviewed) {
      setReviewedHash((prev) => ({ ...prev, [d.id]: d.content_hash }));
    }
    return d;
  };

  return (
    <div className="rental-stack">
      <div className="panel table-scroll">
        <div className="panel-head">
          <h3>テンプレート一覧</h3>
          <button type="button" className="secondary-btn" onClick={() => runAction(loadAll)}>
            再読込
          </button>
        </div>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>document_type</th>
              <th>テンプレート名</th>
              <th>既定バージョン</th>
              <th>状態</th>
            </tr>
          </thead>
          <tbody>
            {templates.length === 0 && <tr><td colSpan={5}>データがありません</td></tr>}
            {templates.map((t) => (
              <tr key={t.id}>
                <td>#{t.id}</td>
                <td>{t.document_type}</td>
                <td>{t.template_name}</td>
                <td>{t.default_version_id || "-"}</td>
                <td><span className={pillToneForStatus(t.status)}>{t.status}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel rental-form">
        <h3>テンプレート作成</h3>
        <div className="rental-fields">
          <label>
            document_type
            <select
              value={tplForm.document_type}
              onChange={(e) => setTplForm({ ...tplForm, document_type: e.target.value })}
            >
              {DOC_TYPES.map((dt) => <option key={dt} value={dt}>{dt}</option>)}
            </select>
          </label>
          <label>
            template_name
            <input
              value={tplForm.template_name}
              onChange={(e) => setTplForm({ ...tplForm, template_name: e.target.value })}
            />
          </label>
          <label>
            description（任意）
            <input
              value={tplForm.description}
              onChange={(e) => setTplForm({ ...tplForm, description: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () =>
                  call("POST", "templates", {
                    document_type: tplForm.document_type,
                    template_name: tplForm.template_name.trim(),
                    ...(tplForm.description ? { description: tplForm.description } : {}),
                  }),
                "テンプレートを作成しました",
                () => {
                  setTplForm({ ...tplForm, template_name: "", description: "" });
                  return loadAll();
                },
              )
            } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
            テンプレート作成
          </button>
        </div>
      </div>

      <div className="panel table-scroll">
        <h3>テンプレートバージョン一覧</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>テンプレートID</th>
              <th>版数</th>
              <th>予定期間</th>
              <th>状態</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {versions.length === 0 && <tr><td colSpan={6}>データがありません</td></tr>}
            {versions.map((v) => (
              <tr key={v.id}>
                <td>#{v.id}</td>
                <td>{v.template_id}</td>
                <td>{`v${v.version_no}`}</td>
                <td>{`${v.planned_from} 〜 ${v.planned_to || "∞"}`}</td>
                <td><span className={pillToneForStatus(v.status)}>{v.status}</span></td>
                <td>
                  <div className="rental-controls">
                    <button
                      type="button"
                      className="secondary-btn"
                      onClick={() => runAction(() => loadVersionDetail(v.id))}
                    >
                      詳細・審閲
                    </button>
                    {v.status === "DRAFT" && (
                      <button
                        type="button"
                        className="secondary-btn"
                        disabled={!reviewGate(v).ok || !caps.canExecutive}
                        title={reviewGate(v).ok ? "" : "承認には本文の審閲（詳細・審閲）と基線差分の解消が必要です"}
                        onClick={() =>
                          runAction(
                            () => call("POST", `template-versions/${v.id}/approve`, {}),
                            "バージョンを承認しました",
                            loadAll,
                          )
                        }
                      >
                        承認
                      </button>
                    )}
                    {v.status === "APPROVED" && (
                      <button
                        type="button"
                        className="primary-btn"
                        onClick={() =>
                          runAction(
                            () => call("POST", `template-versions/${v.id}/activate`, {}),
                            "バージョンを有効化しました",
                            loadAll,
                          )
                        } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                        有効化
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {detail && (() => {
        const detailBaseline = baselineForVersion(detail, detailBaselineId || undefined);
        const detailDiff = diffForVersion(detail, detailBaseline);
        const gate = reviewGate(detail);
        const detailItems = versionItemsOf(detail);
        const sameClassBaselines = baselines.filter(
          (b) => b.legal_class === legalClassOfVersion(detail),
        );
        return (
          <div className="panel rental-form">
            <div className="panel-head">
              <h3>{`バージョン詳細・審閲 #${detail.id}（v${detail.version_no}）`}</h3>
              <button type="button" className="secondary-btn" onClick={() => setDetail(null)}>
                閉じる
              </button>
            </div>
            <table className="data-table">
              <tbody>
                <tr><th>テンプレートID</th><td>{detail.template_id}</td><th>状態</th><td>{detail.status}</td></tr>
                <tr><th>content_hash</th><td colSpan={3}><code>{detail.content_hash}</code></td></tr>
                <tr>
                  <th>予定期間</th><td>{`${detail.planned_from} 〜 ${detail.planned_to || "∞"}`}</td>
                  <th>実績期間</th><td>{detail.actual_from ? `${detail.actual_from} 〜 ${detail.actual_to || "∞"}` : "-"}</td>
                </tr>
                <tr>
                  <th>承認</th><td>{detail.approved_by ? `${detail.approved_by}（${detail.approved_at || ""}）` : "未承認"}</td>
                  <th>layout_file_id</th><td>{detail.layout_file_id || "-"}</td>
                </tr>
                <tr>
                  <th>審閲状態</th>
                  <td colSpan={3}>
                    {gate.reviewed
                      ? "審閲済（表示中の content_hash と一致）"
                      : "未審閲：承認するには本文を審閲してください"}
                  </td>
                </tr>
              </tbody>
            </table>

            <h4>本文（body_definition）</h4>
            {detail.body_definition && detail.body_definition.title && (
              <p>{`タイトル: ${detail.body_definition.title}`}</p>
            )}
            <table className="data-table">
              <thead>
                <tr><th>item_key</th><th>ラベル</th><th>source_binding</th><th>値状態ルール</th></tr>
              </thead>
              <tbody>
                {detailItems.length === 0 && <tr><td colSpan={4}>差込項がありません</td></tr>}
                {detailItems.map((it, i) => (
                  <tr key={i}>
                    <td>{itemKeyOf(it)}</td>
                    <td>{it.label || it.name || "-"}</td>
                    <td>{it.source_binding || "-"}</td>
                    <td>{it.value_state_rule || it.value_state || "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {Array.isArray(detail.body_definition && detail.body_definition.checklist)
              && detail.body_definition.checklist.length > 0 && (
              <p>{`checklist: ${JSON.stringify(detail.body_definition.checklist)}`}</p>
            )}
            <label>
              body_definition（原文 JSON）
              <textarea rows={6} readOnly value={JSON.stringify(detail.body_definition || {}, null, 2)} />
            </label>
            <label>
              legal_source_refs（原文 JSON）
              <textarea rows={2} readOnly value={JSON.stringify(detail.legal_source_refs ?? [], null, 2)} />
            </label>

            <h4>基線対照パネル（基線差分）</h4>
            <div className="rental-fields">
              <label>
                対照する法定基準
                <select
                  value={detailBaselineId}
                  onChange={(e) => setDetailBaselineId(e.target.value)}
                >
                  <option value="">（自動選択）</option>
                  {sameClassBaselines.map((b) => (
                    <option key={b.id} value={b.id}>
                      {`#${b.id} ${b.legal_class} v${b.version}（${b.status}）`}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {!detailBaseline && <p>対象の法定基準がありません（差分判定なし）。</p>}
            {detailBaseline && (
              <>
                <p>
                  {`対照基準: #${detailBaseline.id} ${detailBaseline.legal_class} v${detailBaseline.version}（${detailBaseline.status}）`}
                  {` ／ 欠落 ${detailDiff.missing.length} 件 ／ 基準外 ${detailDiff.extra.length} 件`}
                </p>
                <table className="data-table">
                  <thead>
                    <tr><th>基線 item_key</th><th>ラベル</th><th>本版の状態</th></tr>
                  </thead>
                  <tbody>
                    {detailDiff.baselineItems.length === 0 && (
                      <tr><td colSpan={3}>基線項目がありません</td></tr>
                    )}
                    {detailDiff.baselineItems.map((it, i) => {
                      const k = itemKeyOf(it);
                      const present = detailItems.map(itemKeyOf).includes(k);
                      return (
                        <tr key={i}>
                          <td>{k}</td>
                          <td>{it.label || it.name || "-"}</td>
                          <td>
                            <span className={present ? "pill pill-green" : "pill pill-red"}>
                              {present ? "含む" : "欠落（未解消）"}
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
                {detailDiff.extra.length > 0 && (
                  <p>{`基準外の差込項: ${detailDiff.extra.join(", ")}`}</p>
                )}
                {detailDiff.missing.length > 0 && (
                  <p role="alert">
                    {`基線差分が未解消です（欠落: ${detailDiff.missing.join(", ")}）。仕様 §3.6 により、差分未解消の間は承認できません。`}
                  </p>
                )}
                {detailDiff.missing.length === 0 && (
                  <p>基線差分は解消済みです（欠落なし）。</p>
                )}
              </>
            )}

            {detail.status === "DRAFT" && (
              <>
                <h4>バージョン編集（revise）</h4>
                <div className="rental-fields">
                  <label>
                    planned_from
                    <input
                      type="date"
                      value={reviseForm.planned_from}
                      onChange={(e) => setReviseForm({ ...reviseForm, planned_from: e.target.value })}
                    />
                  </label>
                  <label>
                    planned_to（任意）
                    <input
                      type="date"
                      value={reviseForm.planned_to}
                      onChange={(e) => setReviseForm({ ...reviseForm, planned_to: e.target.value })}
                    />
                  </label>
                </div>
                <label>
                  body_definition (JSON)
                  <textarea
                    rows={6}
                    value={reviseForm.body_definition}
                    onChange={(e) => setReviseForm({ ...reviseForm, body_definition: e.target.value })}
                  />
                </label>
                <label>
                  legal_source_refs (JSON)
                  <textarea
                    rows={2}
                    value={reviseForm.legal_source_refs}
                    onChange={(e) => setReviseForm({ ...reviseForm, legal_source_refs: e.target.value })}
                  />
                </label>
                <div className="rental-controls">
                  <button
                    type="button"
                    className="secondary-btn"
                    onClick={() =>
                      runAction(
                        () =>
                          call("POST", `template-versions/${detail.id}/revise`, {
                            body_definition: parseJsonInput(reviseForm.body_definition, "body_definition"),
                            legal_source_refs: parseJsonInput(reviseForm.legal_source_refs, "legal_source_refs"),
                            planned_from: reviseForm.planned_from,
                            planned_to: reviseForm.planned_to ? reviseForm.planned_to : null,
                          }),
                        "バージョンを改訂しました（内容が変わったため再審閲が必要です）",
                        async (updated) => {
                          setReviewedHash((prev) => {
                            const next = { ...prev };
                            delete next[detail.id];
                            return next;
                          });
                          await loadAll();
                          if (updated) {
                            setDetail(updated);
                            setReviseForm({
                              body_definition: JSON.stringify(updated.body_definition || {}, null, 2),
                              legal_source_refs: JSON.stringify(updated.legal_source_refs ?? [], null, 2),
                              planned_from: updated.planned_from || "",
                              planned_to: updated.planned_to || "",
                            });
                          }
                        },
                      )
                    } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                    改訂を保存（revise）
                  </button>
                  {!gate.reviewed && (
                    <button
                      type="button"
                      className="secondary-btn"
                      onClick={() => runAction(() => loadVersionDetail(detail.id, true))}
                    >
                      最新本文を再審閲
                    </button>
                  )}
                  <button
                    type="button"
                    className="primary-btn"
                    disabled={!gate.ok || !caps.canExecutive}
                    title={gate.ok ? "" : "承認には本文の審閲と基線差分の解消が必要です"}
                    onClick={() =>
                      runAction(
                        () => call("POST", `template-versions/${detail.id}/approve`, {}),
                        "バージョンを承認しました",
                        async (updated) => {
                          await loadAll();
                          if (updated) setDetail(updated);
                        },
                      )
                    }
                  >
                    承認（第二人）
                  </button>
                </div>
              </>
            )}
          </div>
        );
      })()}

      <div className="panel rental-form">
        <h3>テンプレートバージョン作成</h3>
        <div className="rental-fields">
          <label>
            template_id
            <input
              inputMode="numeric"
              value={verForm.template_id}
              onChange={(e) => setVerForm({ ...verForm, template_id: e.target.value })}
            />
          </label>
          <label>
            planned_from
            <input
              type="date"
              value={verForm.planned_from}
              onChange={(e) => setVerForm({ ...verForm, planned_from: e.target.value })}
            />
          </label>
          <label>
            planned_to（任意）
            <input
              type="date"
              value={verForm.planned_to}
              onChange={(e) => setVerForm({ ...verForm, planned_to: e.target.value })}
            />
          </label>
        </div>
        <label>
          body_definition (JSON)
          <textarea
            rows={3}
            value={verForm.body_definition}
            onChange={(e) => setVerForm({ ...verForm, body_definition: e.target.value })}
          />
        </label>
        <label>
          legal_source_refs (JSON)
          <textarea
            rows={2}
            value={verForm.legal_source_refs}
            onChange={(e) => setVerForm({ ...verForm, legal_source_refs: e.target.value })}
          />
        </label>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () => {
                  const tid = parseIntField(verForm.template_id, "template_id");
                  return call("POST", `templates/${tid}/versions`, {
                    body_definition: parseJsonInput(verForm.body_definition, "body_definition"),
                    legal_source_refs: parseJsonInput(verForm.legal_source_refs, "legal_source_refs"),
                    planned_from: verForm.planned_from,
                    ...(verForm.planned_to ? { planned_to: verForm.planned_to } : {}),
                  });
                },
                "テンプレートバージョンを作成しました",
                loadAll,
              )
            } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
            バージョン作成
          </button>
        </div>
      </div>

      <div className="panel table-scroll">
        <h3>法定基準（Baselines）</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>legal_class</th>
              <th>law_source_ref</th>
              <th>version</th>
              <th>effective_from</th>
              <th>状態 / 確認</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {baselines.length === 0 && <tr><td colSpan={7}>データがありません</td></tr>}
            {baselines.map((b) => (
              <tr key={b.id}>
                <td>#{b.id}</td>
                <td>{b.legal_class}</td>
                <td>{b.law_source_ref}</td>
                <td>{`v${b.version}`}</td>
                <td>{b.effective_from}</td>
                <td>
                  <span className={pillToneForStatus(b.status)}>{b.status}</span>{" "}
                  <small>{b.confirmed_by ? `確認済(${b.confirmed_by})` : "未確認"}</small>
                </td>
                <td>
                  <div className="rental-controls">
                    {b.status === "PENDING" && (
                      <button
                        type="button"
                        className="secondary-btn"
                        onClick={() =>
                          runAction(
                            () => call("POST", `baselines/${b.id}/confirm`, {}),
                            "法定基準を確認しました",
                            loadAll,
                          )
                        } disabled={!caps.canExecutive} title={caps.canExecutive ? "" : "権限がありません（executive 役割が必要です）"}>
                        確認
                      </button>
                    )}
                    {b.status === "ACTIVE" && (
                      <button
                        type="button"
                        className="secondary-btn"
                        onClick={() =>
                          runAction(
                            () => call("POST", `baselines/${b.id}/supersede`, {}),
                            "法定基準を切替（SUPERSEDED）しました",
                            loadAll,
                          )
                        } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                        切替
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel rental-form">
        <h3>法定基準作成</h3>
        <div className="rental-fields">
          <label>
            legal_class
            <select
              value={baseForm.legal_class}
              onChange={(e) => setBaseForm({ ...baseForm, legal_class: e.target.value })}
            >
              {LEGAL_CLASSES.map((lc) => <option key={lc} value={lc}>{lc}</option>)}
            </select>
          </label>
          <label>
            law_source_ref
            <input
              value={baseForm.law_source_ref}
              placeholder="例: 法30条"
              onChange={(e) => setBaseForm({ ...baseForm, law_source_ref: e.target.value })}
            />
          </label>
          <label>
            version
            <input
              inputMode="numeric"
              value={baseForm.version}
              onChange={(e) => setBaseForm({ ...baseForm, version: e.target.value })}
            />
          </label>
          <label>
            effective_from
            <input
              type="date"
              value={baseForm.effective_from}
              onChange={(e) => setBaseForm({ ...baseForm, effective_from: e.target.value })}
            />
          </label>
        </div>
        <label>
          items (JSON配列)
          <textarea
            rows={2}
            value={baseForm.items}
            onChange={(e) => setBaseForm({ ...baseForm, items: e.target.value })}
          />
        </label>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () =>
                  call("POST", "baselines", {
                    legal_class: baseForm.legal_class,
                    law_source_ref: baseForm.law_source_ref.trim(),
                    version: parseIntField(baseForm.version, "version"),
                    effective_from: baseForm.effective_from,
                    items: parseJsonInput(baseForm.items, "items"),
                  }),
                "法定基準を作成しました",
                loadAll,
              )
            } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
            法定基準作成
          </button>
        </div>
      </div>
    </div>
  );
}


// S5-G2 (COV05-M08/M09/M10) pure helpers for the consent screen.
// validateConsentTimes: presentation and consent-obtained times must be
// real facts entered by the user (never auto-filled with the same
// instant) and must satisfy presented_at < consent_obtained_at.
function validateConsentTimes(presentedAt, obtainedAt) {
  const presented = String(presentedAt || "").trim();
  const obtained = String(obtainedAt || "").trim();
  if (!presented || !obtained) {
    return "提示日時と取得日時は実際の事実を両方入力してください（自動入力されません）";
  }
  const p = Date.parse(presented);
  const o = Date.parse(obtained);
  if (Number.isNaN(p) || Number.isNaN(o)) {
    return "提示日時・取得日時の形式が正しくありません（ISO 8601で入力してください）";
  }
  if (!(p < o)) {
    return "時刻順序が不正です：提示日時（presented_at）は取得日時（consent_obtained_at）より前でなければなりません";
  }
  return "";
}

// buildWithdrawPayload: scopeDocumentTypes null/undefined means a full
// withdrawal (no scope_document_types key); a non-empty array means a
// partial withdrawal limited to exactly those document types.
function buildWithdrawPayload(withdrawalChannel, scopeDocumentTypes) {
  const payload = { withdrawal_channel: withdrawalChannel };
  if (Array.isArray(scopeDocumentTypes) && scopeDocumentTypes.length > 0) {
    payload.scope_document_types = [...scopeDocumentTypes];
  }
  return payload;
}

function activeGrantsOf(grants) {
  return (Array.isArray(grants) ? grants : []).filter(
    (g) => g.grant_status === "ACTIVE",
  );
}

function renderActiveGrants(grants) {
  if (!Array.isArray(grants)) return "未取得（詳細で確認）";
  const active = activeGrantsOf(grants);
  const endedCount = grants.length - active.length;
  if (active.length === 0) {
    return `有効なgrantなし（終了済 ${endedCount} 件）`;
  }
  return (
    <>
      {active.map((g) => (
        <div key={g.id}>
          {`${g.document_type} × ${g.method_type}（${g.grant_valid_from || "-"} 〜 ${g.grant_valid_to || "継続中"}）`}
        </div>
      ))}
      {endedCount > 0 && <div>{`終了済 ${endedCount} 件`}</div>}
    </>
  );
}

function ConsentsView({ call, runAction, caps }) {
  const [partyFilter, setPartyFilter] = useState("");
  const [consents, setConsents] = useState([]);
  const [blocks, setBlocks] = useState([]);
  const [withdrawChannel, setWithdrawChannel] = useState("EMAIL");
  const [grantsById, setGrantsById] = useState({});
  const [detail, setDetail] = useState(null);
  const [withdrawScope, setWithdrawScope] = useState([]);
  const [supTarget, setSupTarget] = useState(null);
  const [supForm, setSupForm] = useState({
    scope_type: "ALL_STATUTORY",
    scope_types: "",
    method_types: "",
    record_format: "PDF",
    acquisition_channel: "WEB",
    pres_version: "v1",
    pres_presented_at: "",
    pres_channel: "WEB",
    consent_obtained_at: "",
    confirmer_evidence: "",
    evidence_file_id: "",
  });
  const [consentForm, setConsentForm] = useState({
    party_id: "",
    scope_type: "ALL_STATUTORY",
    scope_types: "EXPLANATION_INITIAL",
    method_types: "EMAIL_SEND",
    record_format: "PDF",
    acquisition_channel: "WEB",
    pres_version: "v1",
    pres_presented_at: "",
    pres_channel: "WEB",
    consent_obtained_at: "",
    confirmer_evidence: "",
    evidence_file_id: "",
  });
  const [blockForm, setBlockForm] = useState({
    party_id: "",
    scope: '{"document_types": [], "method_types": []}',
    received_at: nowIsoUtc(),
    source_note: "",
  });

  const loadAll = async (pid = partyFilter) => {
    const suffix = String(pid).trim() ? `?party_id=${parseIntField(pid, "party_id")}` : "";
    const [c, b] = await Promise.all([
      call("GET", `consents${suffix}`),
      call("GET", `provision-blocks${suffix}`),
    ]);
    const rows = Array.isArray(c) ? c : [];
    setConsents(rows);
    setBlocks(Array.isArray(b) ? b : []);
    // COV05-M09: fetch each consent's grants so the list can show the
    // CURRENTLY EFFECTIVE grants, not only the original scope.
    const grantEntries = await Promise.all(
      rows.map(async (row) => {
        try {
          const d = await call("GET", `consents/${row.id}`);
          return [row.id, Array.isArray(d?.grants) ? d.grants : []];
        } catch {
          return [row.id, []];
        }
      }),
    );
    setGrantsById(Object.fromEntries(grantEntries));
  };

  const loadDetail = async (consentId) => {
    const d = await call("GET", `consents/${consentId}`);
    setDetail(d);
    setWithdrawScope([]);
    return d;
  };

  const toggleWithdrawType = (dt) =>
    setWithdrawScope((prev) =>
      prev.includes(dt) ? prev.filter((x) => x !== dt) : [...prev, dt],
    );

  const openSupersede = (c) => {
    setSupTarget(c);
    setSupForm({
      scope_type: c.scope_type || "ALL_STATUTORY",
      scope_types: (c.scope_types || []).join(","),
      method_types: (c.method_types || []).join(","),
      record_format: c.record_format || "PDF",
      acquisition_channel: c.acquisition_channel || "WEB",
      pres_version: "v1",
      pres_presented_at: "",
      pres_channel: "WEB",
      consent_obtained_at: "",
      confirmer_evidence: "",
      evidence_file_id: "",
    });
  };

  const detailGrants = detail && Array.isArray(detail.grants) ? detail.grants : [];
  const detailActiveTypes = [
    ...new Set(activeGrantsOf(detailGrants).map((g) => g.document_type)),
  ];

  useEffect(() => {
    runAction(() => loadAll(""));
  }, []);

  return (
    <div className="rental-stack">
      <div className="panel rental-form">
        <div className="rental-fields">
          <label>
            当事者ID（party_id で絞込）
            <input
              inputMode="numeric"
              value={partyFilter}
              onChange={(e) => setPartyFilter(e.target.value)}
            />
          </label>
          <label>
            撤回チャネル（撤回操作用）
            <input
              value={withdrawChannel}
              onChange={(e) => setWithdrawChannel(e.target.value)}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button type="button" className="secondary-btn" onClick={() => runAction(() => loadAll(partyFilter))}>
            絞込・再読込
          </button>
        </div>
      </div>

      <div className="panel table-scroll">
        <h3>電子承諾一覧</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>party_id</th>
              <th>原始範囲（scope）</th>
              <th>methods</th>
              <th>形式</th>
              <th>状態</th>
              <th>現在の有効grant</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {consents.length === 0 && <tr><td colSpan={8}>データがありません</td></tr>}
            {consents.map((c) => (
              <tr key={c.id}>
                <td>#{c.id}</td>
                <td>{c.party_id}</td>
                <td>{`${c.scope_type}${c.scope_types ? ` (${c.scope_types.join(",")})` : ""}`}</td>
                <td>{(c.method_types || []).join(", ")}</td>
                <td>{c.record_format}</td>
                <td><span className={pillToneForStatus(c.status)}>{c.status}</span></td>
                <td>{renderActiveGrants(grantsById[c.id])}</td>
                <td>
                  <div className="rental-controls">
                    {c.status === "PENDING_EVIDENCE" && (
                      <button
                        type="button"
                        className="primary-btn"
                        onClick={() =>
                          runAction(
                            () => call("POST", `consents/${c.id}/activate`, {}),
                            "電子承諾を有効化しました",
                            () => loadAll(partyFilter),
                          )
                        } disabled={!caps.canExecutive} title={caps.canExecutive ? "" : "権限がありません（executive 役割が必要です）"}>
                        有効化
                      </button>
                    )}
                    {c.status === "ACTIVE" && (
                      <>
                        <button
                          type="button"
                          className="secondary-btn"
                          onClick={() => runAction(() => loadDetail(c.id))}
                        >
                          grant・撤回範囲
                        </button>
                        <button
                          type="button"
                          className="secondary-btn"
                          onClick={() => openSupersede(c)}
                        >
                          差し替え登録
                        </button>
                      </>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {detail && (
        <div className="panel table-scroll">
          <h3>{`承諾詳細 #${detail.id}（原始範囲と現在のgrant・撤回範囲プレビュー）`}</h3>
          <p className="muted">
            {`原始範囲: ${detail.scope_type}${detail.scope_types ? ` (${detail.scope_types.join(",")})` : ""} / methods: ${(detail.method_types || []).join(", ")} / 状態: ${detail.status}`}
          </p>
          <table className="data-table">
            <thead>
              <tr>
                <th>grant ID</th>
                <th>document_type</th>
                <th>method_type</th>
                <th>grant状態</th>
                <th>有効期間</th>
                <th>終了理由</th>
                <th>撤回時の処置（プレビュー）</th>
              </tr>
            </thead>
            <tbody>
              {detailGrants.length === 0 && (
                <tr><td colSpan={7}>grantがありません</td></tr>
              )}
              {detailGrants.map((g) => (
                <tr key={g.id}>
                  <td>#{g.id}</td>
                  <td>{g.document_type}</td>
                  <td>{g.method_type}</td>
                  <td><span className={pillToneForStatus(g.grant_status)}>{g.grant_status}</span></td>
                  <td>{`${g.grant_valid_from || "-"} 〜 ${g.grant_valid_to || "継続中"}`}</td>
                  <td>{g.end_reason || "-"}</td>
                  <td>
                    {g.grant_status !== "ACTIVE"
                      ? "終了済（処置なし）"
                      : withdrawScope.includes(g.document_type)
                        ? "撤回対象（ENDED / WITHDRAWN になります）"
                        : "維持（有効なまま継続）"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {detail.status === "ACTIVE" && (
            <>
              <h4>撤回登記（範囲選択 → 逐行処置プレビュー → 提出）</h4>
              <div className="rental-fields">
                {detailActiveTypes.map((dt) => (
                  <label key={dt}>
                    <input
                      type="checkbox"
                      checked={withdrawScope.includes(dt)}
                      onChange={() => toggleWithdrawType(dt)}
                    />
                    {` ${dt} を撤回範囲に含める`}
                  </label>
                ))}
              </div>
              <div className="rental-controls">
                <button
                  type="button"
                  className="primary-btn"
                  onClick={() =>
                    runAction(
                      async () => {
                        if (withdrawScope.length === 0) {
                          throw new Error("撤回する document_type を1つ以上選択してください");
                        }
                        return call(
                          "POST",
                          `consents/${detail.id}/withdraw`,
                          buildWithdrawPayload(
                            withdrawChannel.trim() || "EMAIL",
                            withdrawScope,
                          ),
                        );
                      },
                      "選択範囲のgrantを部分撤回しました",
                      async (out) => {
                        await loadAll(partyFilter);
                        if (out) setDetail(out);
                        setWithdrawScope([]);
                      },
                    )
                  } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                  選択範囲を部分撤回
                </button>
                <button
                  type="button"
                  className="secondary-btn"
                  onClick={() =>
                    runAction(
                      () =>
                        call(
                          "POST",
                          `consents/${detail.id}/withdraw`,
                          buildWithdrawPayload(withdrawChannel.trim() || "EMAIL", null),
                        ),
                      "電子承諾を全範囲撤回しました",
                      async (out) => {
                        await loadAll(partyFilter);
                        if (out) setDetail(out);
                        setWithdrawScope([]);
                      },
                    )
                  } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                  全範囲を撤回
                </button>
                <button
                  type="button"
                  className="secondary-btn"
                  onClick={() => setDetail(null)}
                >
                  詳細を閉じる
                </button>
              </div>
            </>
          )}
        </div>
      )}

      {supTarget && (
        <div className="panel rental-form">
          <h3>{`承諾差し替え登録（元承諾 #${supTarget.id}・party_id ${supTarget.party_id}）`}</h3>
          <p className="muted">
            差し替えは新しい承諾として登録され PENDING_EVIDENCE になります。有効化すると旧承諾の対応grantが SUPERSEDED として終了します。提示日時・取得日時は実際の事実を入力してください（提示 ＜ 取得）。
          </p>
          <div className="rental-fields">
            <label>
              scope_type
              <select
                value={supForm.scope_type}
                onChange={(e) => setSupForm({ ...supForm, scope_type: e.target.value })}
              >
                <option value="ALL_STATUTORY">ALL_STATUTORY</option>
                <option value="SPECIFIC">SPECIFIC</option>
              </select>
            </label>
            {supForm.scope_type === "SPECIFIC" && (
              <label>
                scope_types（カンマ区切り）
                <input
                  value={supForm.scope_types}
                  onChange={(e) => setSupForm({ ...supForm, scope_types: e.target.value })}
                />
              </label>
            )}
            <label>
              method_types（カンマ区切り・ポータル不可）
              <input
                value={supForm.method_types}
                onChange={(e) => setSupForm({ ...supForm, method_types: e.target.value })}
              />
            </label>
            <label>
              record_format
              <input
                value={supForm.record_format}
                onChange={(e) => setSupForm({ ...supForm, record_format: e.target.value })}
              />
            </label>
            <label>
              acquisition_channel
              <input
                value={supForm.acquisition_channel}
                onChange={(e) => setSupForm({ ...supForm, acquisition_channel: e.target.value })}
              />
            </label>
            <label>
              提示版 (presentation.version)
              <input
                value={supForm.pres_version}
                onChange={(e) => setSupForm({ ...supForm, pres_version: e.target.value })}
              />
            </label>
            <label>
              提示日時 (presentation.presented_at) ※実際の提示事実（必須）
              <input
                value={supForm.pres_presented_at}
                onChange={(e) => setSupForm({ ...supForm, pres_presented_at: e.target.value })}
              />
            </label>
            <label>
              提示チャネル (presentation.channel)
              <input
                value={supForm.pres_channel}
                onChange={(e) => setSupForm({ ...supForm, pres_channel: e.target.value })}
              />
            </label>
            <label>
              consent_obtained_at（必須・提示日時より後）
              <input
                value={supForm.consent_obtained_at}
                onChange={(e) => setSupForm({ ...supForm, consent_obtained_at: e.target.value })}
              />
            </label>
            <label>
              confirmer_evidence（必須）
              <input
                value={supForm.confirmer_evidence}
                onChange={(e) => setSupForm({ ...supForm, confirmer_evidence: e.target.value })}
              />
            </label>
            <label>
              evidence_file_id（任意）
              <input
                inputMode="numeric"
                value={supForm.evidence_file_id}
                onChange={(e) => setSupForm({ ...supForm, evidence_file_id: e.target.value })}
              />
            </label>
          </div>
          <div className="rental-controls">
            <button
              type="button"
              className="primary-btn"
              onClick={() =>
                runAction(
                  () => {
                    const timeError = validateConsentTimes(
                      supForm.pres_presented_at,
                      supForm.consent_obtained_at,
                    );
                    if (timeError) throw new Error(timeError);
                    if (!supForm.confirmer_evidence.trim()) {
                      throw new Error("confirmer_evidence を入力してください");
                    }
                    const payload = {
                      scope_type: supForm.scope_type,
                      method_types: supForm.method_types
                        .split(",")
                        .map((s) => s.trim())
                        .filter(Boolean),
                      record_format: supForm.record_format.trim(),
                      presentation_snapshot: {
                        version: supForm.pres_version.trim(),
                        presented_at: supForm.pres_presented_at.trim(),
                        channel: supForm.pres_channel.trim(),
                      },
                      acquisition_channel: supForm.acquisition_channel.trim(),
                      confirmer_evidence: supForm.confirmer_evidence.trim(),
                      consent_obtained_at: supForm.consent_obtained_at.trim(),
                      ...(optIntField(supForm.evidence_file_id, "evidence_file_id") !== undefined
                        ? { evidence_file_id: optIntField(supForm.evidence_file_id, "evidence_file_id") }
                        : {}),
                    };
                    if (supForm.scope_type === "SPECIFIC") {
                      payload.scope_types = supForm.scope_types
                        .split(",")
                        .map((s) => s.trim())
                        .filter(Boolean);
                    }
                    return call("POST", `consents/${supTarget.id}/supersede`, payload);
                  },
                  "差し替え承諾を登録しました（PENDING_EVIDENCE）",
                  async () => {
                    setSupTarget(null);
                    await loadAll(partyFilter);
                  },
                )
              } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
              差し替えを登録
            </button>
            <button
              type="button"
              className="secondary-btn"
              onClick={() => setSupTarget(null)}
            >
              キャンセル
            </button>
          </div>
        </div>
      )}

      <div className="panel rental-form">
        <h3>電子承諾登録</h3>
        <p className="muted">
          提示日時と取得日時は実際の事実を入力してください。自動では入力されません。同刻・逆順（提示 ≧ 取得）は登録できません。
        </p>
        <div className="rental-fields">
          <label>
            party_id
            <input
              inputMode="numeric"
              value={consentForm.party_id}
              onChange={(e) => setConsentForm({ ...consentForm, party_id: e.target.value })}
            />
          </label>
          <label>
            scope_type
            <select
              value={consentForm.scope_type}
              onChange={(e) => setConsentForm({ ...consentForm, scope_type: e.target.value })}
            >
              <option value="ALL_STATUTORY">ALL_STATUTORY</option>
              <option value="SPECIFIC">SPECIFIC</option>
            </select>
          </label>
          {consentForm.scope_type === "SPECIFIC" && (
            <label>
              scope_types（カンマ区切り）
              <input
                value={consentForm.scope_types}
                onChange={(e) => setConsentForm({ ...consentForm, scope_types: e.target.value })}
              />
            </label>
          )}
          <label>
            method_types（カンマ区切り・ポータル不可）
            <input
              value={consentForm.method_types}
              onChange={(e) => setConsentForm({ ...consentForm, method_types: e.target.value })}
            />
          </label>
          <label>
            record_format
            <input
              value={consentForm.record_format}
              onChange={(e) => setConsentForm({ ...consentForm, record_format: e.target.value })}
            />
          </label>
          <label>
            acquisition_channel
            <input
              value={consentForm.acquisition_channel}
              onChange={(e) => setConsentForm({ ...consentForm, acquisition_channel: e.target.value })}
            />
          </label>
          <label>
            提示版 (presentation.version)
            <input
              value={consentForm.pres_version}
              onChange={(e) => setConsentForm({ ...consentForm, pres_version: e.target.value })}
            />
          </label>
          <label>
            提示日時 (presentation.presented_at) ※実際の提示事実（必須・自動入力なし）
            <input
              value={consentForm.pres_presented_at}
              onChange={(e) => setConsentForm({ ...consentForm, pres_presented_at: e.target.value })}
            />
          </label>
          <label>
            提示チャネル (presentation.channel)
            <input
              value={consentForm.pres_channel}
              onChange={(e) => setConsentForm({ ...consentForm, pres_channel: e.target.value })}
            />
          </label>
          <label>
            consent_obtained_at（必須・提示日時より後）
            <input
              value={consentForm.consent_obtained_at}
              onChange={(e) => setConsentForm({ ...consentForm, consent_obtained_at: e.target.value })}
            />
          </label>
          <label>
            confirmer_evidence（任意）
            <input
              value={consentForm.confirmer_evidence}
              onChange={(e) => setConsentForm({ ...consentForm, confirmer_evidence: e.target.value })}
            />
          </label>
          <label>
            evidence_file_id（任意）
            <input
              inputMode="numeric"
              value={consentForm.evidence_file_id}
              onChange={(e) => setConsentForm({ ...consentForm, evidence_file_id: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () => {
                  const timeError = validateConsentTimes(
                    consentForm.pres_presented_at,
                    consentForm.consent_obtained_at,
                  );
                  if (timeError) throw new Error(timeError);
                  const methods = consentForm.method_types
                    .split(",")
                    .map((s) => s.trim())
                    .filter(Boolean);
                  const payload = {
                    party_id: parseIntField(consentForm.party_id, "party_id"),
                    scope_type: consentForm.scope_type,
                    method_types: methods,
                    record_format: consentForm.record_format.trim(),
                    acquisition_channel: consentForm.acquisition_channel.trim(),
                    presentation_snapshot: {
                      version: consentForm.pres_version.trim(),
                      presented_at: consentForm.pres_presented_at.trim(),
                      channel: consentForm.pres_channel.trim(),
                    },
                    ...(consentForm.consent_obtained_at.trim()
                      ? { consent_obtained_at: consentForm.consent_obtained_at.trim() }
                      : {}),
                    ...(consentForm.confirmer_evidence.trim()
                      ? { confirmer_evidence: consentForm.confirmer_evidence.trim() }
                      : {}),
                    ...(optIntField(consentForm.evidence_file_id, "evidence_file_id") !== undefined
                      ? { evidence_file_id: optIntField(consentForm.evidence_file_id, "evidence_file_id") }
                      : {}),
                  };
                  if (consentForm.scope_type === "SPECIFIC") {
                    payload.scope_types = consentForm.scope_types
                      .split(",")
                      .map((s) => s.trim())
                      .filter(Boolean);
                  }
                  return call("POST", "consents", payload);
                },
                "電子承諾を登録しました",
                () => loadAll(partyFilter),
              )
            } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
            承諾登録
          </button>
        </div>
      </div>

      <div className="panel table-scroll">
        <h3>提供停止ブロック（Provision Blocks）</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>party_id</th>
              <th>scope</th>
              <th>received_at</th>
              <th>source_note</th>
              <th>状態</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {blocks.length === 0 && <tr><td colSpan={7}>データがありません</td></tr>}
            {blocks.map((b) => (
              <tr key={b.id}>
                <td>#{b.id}</td>
                <td>{b.party_id}</td>
                <td><code>{JSON.stringify(b.scope)}</code></td>
                <td>{b.received_at}</td>
                <td>{b.source_note}</td>
                <td><span className={pillToneForStatus(b.status)}>{b.status}</span></td>
                <td>
                  {b.status === "ACTIVE_BLOCK" && (
                    <div className="rental-controls">
                      <button
                        type="button"
                        className="secondary-btn"
                        onClick={() =>
                          runAction(
                            () => call("POST", `provision-blocks/${b.id}/formalize`, {}),
                            "停止ブロックを正式撤回化しました",
                            () => loadAll(partyFilter),
                          )
                        } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                        正式化
                      </button>
                      <button
                        type="button"
                        className="secondary-btn"
                        onClick={() =>
                          runAction(
                            () => call("POST", `provision-blocks/${b.id}/release`, { confirmed: true }),
                            "停止ブロックを解除しました",
                            () => loadAll(partyFilter),
                          )
                        } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
                        解除
                      </button>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel rental-form">
        <h3>提供停止ブロック登録</h3>
        <div className="rental-fields">
          <label>
            party_id
            <input
              inputMode="numeric"
              value={blockForm.party_id}
              onChange={(e) => setBlockForm({ ...blockForm, party_id: e.target.value })}
            />
          </label>
          <label>
            received_at
            <input
              value={blockForm.received_at}
              onChange={(e) => setBlockForm({ ...blockForm, received_at: e.target.value })}
            />
          </label>
          <label>
            source_note
            <input
              value={blockForm.source_note}
              onChange={(e) => setBlockForm({ ...blockForm, source_note: e.target.value })}
            />
          </label>
        </div>
        <label>
          scope (JSON)
          <textarea
            rows={2}
            value={blockForm.scope}
            onChange={(e) => setBlockForm({ ...blockForm, scope: e.target.value })}
          />
        </label>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () =>
                  call("POST", "provision-blocks", {
                    party_id: parseIntField(blockForm.party_id, "party_id"),
                    scope: parseJsonInput(blockForm.scope, "scope"),
                    received_at: blockForm.received_at.trim(),
                    source_note: blockForm.source_note.trim(),
                  }),
                "提供停止ブロックを登録しました",
                () => loadAll(partyFilter),
              )
            } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
            ブロック登録
          </button>
        </div>
      </div>
    </div>
  );
}

function ExplanationsView({ call, runAction, caps }) {
  const [instanceFilter, setInstanceFilter] = useState("");
  const [explanations, setExplanations] = useState([]);
  const [exemptions, setExemptions] = useState([]);
  const [conclusions, setConclusions] = useState([]);
  const [explForm, setExplForm] = useState({
    instance_id: "",
    party_id: "",
    delivery_id: "",
    method: "IN_PERSON",
    outcome: "COMPLETED",
    understanding_confirmed: false,
    started_at: "",
    ended_at: "",
    materials_content_hash: "",
    materials_evidence_file_id: "",
    incomplete_reason: "",
  });
  const [explConds, setExplConds] = useState({});
  const [dutyForm, setDutyForm] = useState({
    contract_id: "",
    at: "",
    proposed_hash: "",
    conclusion_event_id: "",
  });
  const [dutyResult, setDutyResult] = useState(null);

  // COV05-M13: explanation-duty panel (spec 7.5). Queries the three
  // backend criteria endpoints for the target contract and keeps the
  // queried identity snapshot alongside the verdicts so a stale
  // result can never be mistaken for another contract's verdict.
  const loadDuty = async (overrides = {}) => {
    const form = { ...dutyForm, ...overrides };
    const contractId = parseIntField(form.contract_id, "contract_id");
    const readyQs = [`contract_id=${contractId}`];
    if (form.at.trim()) readyQs.push(`at=${encodeURIComponent(form.at.trim())}`);
    if (form.proposed_hash.trim()) {
      readyQs.push(`proposed_hash=${encodeURIComponent(form.proposed_hash.trim())}`);
    }
    const ready = await call("GET", `criteria/expl-ready?${readyQs.join("&")}`);
    let compliant = null;
    let duty = null;
    if (String(form.conclusion_event_id).trim()) {
      const ceId = parseIntField(form.conclusion_event_id, "conclusion_event_id");
      compliant = await call(
        "GET",
        `criteria/expl-compliant?contract_id=${contractId}&conclusion_event_id=${ceId}`,
      );
      duty = await call("GET", `criteria/conclusion-duty?conclusion_event_id=${ceId}`);
    }
    const snapshot = {
      contract_id: contractId,
      at: form.at.trim() || "（現在時刻）",
      proposed_hash: form.proposed_hash.trim() || "-",
      conclusion_event_id: String(form.conclusion_event_id).trim() || "-",
      ready,
      compliant,
      duty,
    };
    setDutyForm(form);
    setDutyResult(snapshot);
    return snapshot;
  };

  const submitExplanation = async () => {
    validateExplanationSubmission(explForm, explConds);
    return call("POST", "explanations", {
      instance_id: parseIntField(explForm.instance_id, "instance_id"),
      party_id: parseIntField(explForm.party_id, "party_id"),
      ...(optIntField(explForm.delivery_id, "delivery_id") !== undefined
        ? { delivery_id: optIntField(explForm.delivery_id, "delivery_id") }
        : {}),
      method: explForm.method,
      outcome: explForm.outcome,
      understanding_confirmed: explForm.understanding_confirmed,
      method_conditions: buildMethodConditions(explForm.method, explConds),
      ...(explForm.started_at.trim() ? { started_at: explForm.started_at.trim() } : {}),
      ...(explForm.ended_at.trim() ? { ended_at: explForm.ended_at.trim() } : {}),
      ...(explForm.materials_content_hash.trim()
        ? { materials_content_hash: explForm.materials_content_hash.trim() }
        : {}),
      ...(explForm.materials_evidence_file_id.trim()
        ? { materials_evidence_file_id: parseIntField(
            explForm.materials_evidence_file_id, "materials_evidence_file_id",
          ) }
        : {}),
      ...(explForm.incomplete_reason.trim()
        ? { incomplete_reason: explForm.incomplete_reason.trim() }
        : {}),
    });
  };

  const [conclForm, setConclForm] = useState({
    contract_id: "",
    event_kind: "INITIAL",
    fact_at: nowIsoUtc(),
    fact_precision: "DATETIME",
    source: "MANUAL",
    terms_version_id: "",
    source_ref: "",
  });

  const loadAll = async (instId = instanceFilter) => {
    const eSuffix = String(instId).trim()
      ? `?instance_id=${parseIntField(instId, "instance_id")}`
      : "";
    const [ex, exm, ce] = await Promise.all([
      call("GET", `explanations${eSuffix}`),
      call("GET", "exemptions"),
      call("GET", "conclusion-events"),
    ]);
    setExplanations(Array.isArray(ex) ? ex : []);
    setExemptions(Array.isArray(exm) ? exm : []);
    setConclusions(Array.isArray(ce) ? ce : []);
  };

  useEffect(() => {
    runAction(() => loadAll(""));
  }, []);

  return (
    <div className="rental-stack">
      <div className="panel rental-form">
        <div className="rental-fields">
          <label>
            instance_id（説明記録の絞込）
            <input
              inputMode="numeric"
              value={instanceFilter}
              onChange={(e) => setInstanceFilter(e.target.value)}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button type="button" className="secondary-btn" onClick={() => runAction(() => loadAll(instanceFilter))}>
            読込
          </button>
        </div>
      </div>

      <div className="panel rental-form">
        <h3>説明義務パネル（対象契約の判定）</h3>
        <div className="rental-fields">
          <label>
            contract_id（対象契約）
            <input
              inputMode="numeric"
              value={dutyForm.contract_id}
              onChange={(e) => setDutyForm({ ...dutyForm, contract_id: e.target.value })}
            />
          </label>
          <label>
            at（READY 判定時点・任意）
            <input
              value={dutyForm.at}
              onChange={(e) => setDutyForm({ ...dutyForm, at: e.target.value })}
            />
          </label>
          <label>
            proposed_hash（任意）
            <input
              value={dutyForm.proposed_hash}
              onChange={(e) => setDutyForm({ ...dutyForm, proposed_hash: e.target.value })}
            />
          </label>
          <label>
            conclusion_event_id（合規・締結義務判定用）
            <input
              inputMode="numeric"
              value={dutyForm.conclusion_event_id}
              onChange={(e) => setDutyForm({ ...dutyForm, conclusion_event_id: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button type="button" className="primary-btn" onClick={() => runAction(() => loadDuty())}>
            義務判定を実行
          </button>
        </div>
        {dutyResult && (
          <div>
            <p className="muted">
              対象: contract_id={dutyResult.contract_id} / at={dutyResult.at}
              {" / "}proposed_hash={dutyResult.proposed_hash}
              {" / "}conclusion_event_id={dutyResult.conclusion_event_id}
            </p>
            <table className="data-table">
              <thead>
                <tr><th>判据</th><th>状態</th><th>分支</th><th>绑定文书・根拠</th><th>失效原因</th></tr>
              </thead>
              <tbody>
                <tr>
                  <td>説明準備（expl-ready）</td>
                  <td>{dutyResult.ready.ready ? "充足" : "未充足"}</td>
                  <td>{dutyResult.ready.branch || "-"}</td>
                  <td>{dutyResult.ready.instance_id ? `instance #${dutyResult.ready.instance_id}` : "-"}</td>
                  <td>{(dutyResult.ready.reasons || []).join(" / ") || "-"}</td>
                </tr>
                <tr>
                  <td>説明合規（expl-compliant）</td>
                  <td>{dutyResult.compliant ? (dutyResult.compliant.compliant ? "合規" : "不合規") : "未判定（conclusion_event_id 未指定）"}</td>
                  <td>{dutyResult.compliant?.branch || "-"}</td>
                  <td>
                    {dutyResult.compliant?.instance_id
                      ? `instance #${dutyResult.compliant.instance_id}`
                      : dutyResult.compliant?.determination_id
                        ? `determination #${dutyResult.compliant.determination_id}`
                        : "-"}
                  </td>
                  <td>{(dutyResult.compliant?.reasons || []).join(" / ") || "-"}</td>
                </tr>
                <tr>
                  <td>締結時書面義務（conclusion-duty）</td>
                  <td>{dutyResult.duty ? (dutyResult.duty.complete ? "完了" : "未完了") : "未判定（conclusion_event_id 未指定）"}</td>
                  <td>-</td>
                  <td>
                    {dutyResult.duty
                      ? `root=${dutyResult.duty.business_root_key} / 文書=${dutyResult.duty.exists ? "あり" : "なし"} / 発行=${dutyResult.duty.issued ? "済" : "未"} / 交付=${dutyResult.duty.delivered ? "済" : "未"}`
                      : "-"}
                  </td>
                  <td>{dutyResult.duty?.reason || "-"}</td>
                </tr>
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="panel table-scroll">
        <h3>説明記録一覧</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>instance_id</th>
              <th>party_id</th>
              <th>method</th>
              <th>outcome</th>
              <th>理解確認</th>
              <th>終了日時</th>
            </tr>
          </thead>
          <tbody>
            {explanations.length === 0 && <tr><td colSpan={7}>データがありません</td></tr>}
            {explanations.map((r) => (
              <tr key={r.id}>
                <td>#{r.id}</td>
                <td>{r.instance_id}</td>
                <td>{r.party_id}</td>
                <td>{r.method}</td>
                <td><span className={pillToneForStatus(r.outcome)}>{r.outcome}</span></td>
                <td>{r.understanding_confirmed ? "済" : "未"}</td>
                <td>{r.ended_at || r.ended_on || "-"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel rental-form">
        <h3>説明記録登録</h3>
        <div className="rental-fields">
          <label>
            instance_id
            <input
              inputMode="numeric"
              value={explForm.instance_id}
              onChange={(e) => setExplForm({ ...explForm, instance_id: e.target.value })}
            />
          </label>
          <label>
            party_id
            <input
              inputMode="numeric"
              value={explForm.party_id}
              onChange={(e) => setExplForm({ ...explForm, party_id: e.target.value })}
            />
          </label>
          <label>
            delivery_id（任意）
            <input
              inputMode="numeric"
              value={explForm.delivery_id}
              onChange={(e) => setExplForm({ ...explForm, delivery_id: e.target.value })}
            />
          </label>
          <label>
            method
            <select
              value={explForm.method}
              onChange={(e) => setExplForm({ ...explForm, method: e.target.value })}
            >
              {EXPLANATION_METHODS.map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
          </label>
          <label>
            outcome
            <select
              value={explForm.outcome}
              onChange={(e) => setExplForm({ ...explForm, outcome: e.target.value })}
            >
              {EXPLANATION_OUTCOMES.map((o) => <option key={o} value={o}>{o}</option>)}
            </select>
          </label>
          <label className="rental-check">
            <input
              type="checkbox"
              checked={explForm.understanding_confirmed}
              onChange={(e) => setExplForm({ ...explForm, understanding_confirmed: e.target.checked })}
            />
            understanding_confirmed（実際に理解を確認した場合のみチェック・初期値オフ）
          </label>
          <label>
            started_at（任意）
            <input
              value={explForm.started_at}
              onChange={(e) => setExplForm({ ...explForm, started_at: e.target.value })}
            />
          </label>
          <label>
            ended_at（任意）
            <input
              value={explForm.ended_at}
              onChange={(e) => setExplForm({ ...explForm, ended_at: e.target.value })}
            />
          </label>
          <label>
            発行前資料の内容ハッシュ
            <input
              value={explForm.materials_content_hash}
              onChange={(e) => setExplForm({ ...explForm, materials_content_hash: e.target.value })}
            />
          </label>
          <label>
            発行前資料の証憑ファイル ID
            <input
              inputMode="numeric"
              value={explForm.materials_evidence_file_id}
              onChange={(e) => setExplForm({ ...explForm, materials_evidence_file_id: e.target.value })}
            />
          </label>
          <label>
            incomplete_reason（未完・失敗時必須）
            <input
              value={explForm.incomplete_reason}
              onChange={(e) => setExplForm({ ...explForm, incomplete_reason: e.target.value })}
            />
          </label>
        </div>
        <div>
          <p className="muted">
            method_conditions（方法別の必要条件・該当するものだけを実際に確認してチェック。初期値すべてオフ）
          </p>
          {(EXPLANATION_METHOD_CONDITIONS[explForm.method] || []).length === 0 && (
            <p className="muted">この方法に追加の必須条件はありません</p>
          )}
          {(EXPLANATION_METHOD_CONDITIONS[explForm.method] || []).map(([key, label]) => (
            <label key={key} className="rental-check">
              <input
                type="checkbox"
                checked={!!explConds[key]}
                onChange={(e) => setExplConds({ ...explConds, [key]: e.target.checked })}
              />
              {`${key}：${label}`}
            </label>
          ))}
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            disabled={!caps.canExplain}
            title={caps.canExplain ? "" : "権限がありません（advisor／manager／executive 役割が必要です）"}
            onClick={() =>
              runAction(
                submitExplanation,
                "説明記録を登録しました",
                () => loadAll(instanceFilter),
              )
            }
          >
            説明記録を登録
          </button>
        </div>
      </div>

      <div className="panel table-scroll">
        <h3>説明免除一覧</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>party_id</th>
              <th>legal_basis</th>
              <th>有効期間</th>
              <th>状態</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {exemptions.length === 0 && <tr><td colSpan={6}>データがありません</td></tr>}
            {exemptions.map((ex) => (
              <tr key={ex.id}>
                <td>#{ex.id}</td>
                <td>{ex.party_id}</td>
                <td>{ex.legal_basis}</td>
                <td>{`${ex.valid_from || "-"} 〜 ${ex.valid_to || "∞"}`}</td>
                <td><span className={pillToneForStatus(ex.status)}>{ex.status}</span></td>
                <td>
                  {ex.status === "PENDING_CONFIRMATION" && (
                    <button
                      type="button"
                      className="secondary-btn"
                      onClick={() =>
                        runAction(
                          () => call("POST", `exemptions/${ex.id}/confirm`, {}),
                          "免除記録を確認しました",
                          () => loadAll(instanceFilter),
                        )
                      } disabled={!caps.canExecutive} title={caps.canExecutive ? "" : "権限がありません（executive 役割が必要です）"}>
                      確認
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel table-scroll">
        <h3>契約締結事実一覧（Conclusion Events）</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>contract_id</th>
              <th>event_kind</th>
              <th>fact_at</th>
              <th>precision</th>
              <th>source</th>
              <th>source_ref</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {conclusions.length === 0 && <tr><td colSpan={8}>データがありません</td></tr>}
            {conclusions.map((ce) => (
              <tr key={ce.id}>
                <td>#{ce.id}</td>
                <td>{ce.contract_id}</td>
                <td>{ce.event_kind}</td>
                <td>{ce.fact_at}</td>
                <td>{ce.fact_precision}</td>
                <td>{ce.source}</td>
                <td>{ce.source_ref || "-"}</td>
                <td>
                  <button
                    type="button"
                    className="secondary-btn"
                    onClick={() =>
                      runAction(() =>
                        loadDuty({
                          contract_id: String(ce.contract_id),
                          conclusion_event_id: String(ce.id),
                        }),
                      )
                    }
                  >
                    義務判定
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel rental-form">
        <h3>契約締結事実登録</h3>
        <div className="rental-fields">
          <label>
            contract_id
            <input
              inputMode="numeric"
              value={conclForm.contract_id}
              onChange={(e) => setConclForm({ ...conclForm, contract_id: e.target.value })}
            />
          </label>
          <label>
            event_kind
            <select
              value={conclForm.event_kind}
              onChange={(e) => setConclForm({ ...conclForm, event_kind: e.target.value })}
            >
              {CONCLUSION_EVENT_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
          </label>
          <label>
            fact_at
            <input
              value={conclForm.fact_at}
              onChange={(e) => setConclForm({ ...conclForm, fact_at: e.target.value })}
            />
          </label>
          <label>
            fact_precision
            <select
              value={conclForm.fact_precision}
              onChange={(e) => setConclForm({ ...conclForm, fact_precision: e.target.value })}
            >
              <option value="DATETIME">DATETIME</option>
              <option value="DATE">DATE</option>
            </select>
          </label>
          <label>
            source
            <select
              value={conclForm.source}
              onChange={(e) => setConclForm({ ...conclForm, source: e.target.value })}
            >
              {CONCLUSION_SOURCES.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </label>
          <label>
            terms_version_id（任意）
            <input
              inputMode="numeric"
              value={conclForm.terms_version_id}
              onChange={(e) => setConclForm({ ...conclForm, terms_version_id: e.target.value })}
            />
          </label>
          <label>
            source_ref（任意）
            <input
              value={conclForm.source_ref}
              onChange={(e) => setConclForm({ ...conclForm, source_ref: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () =>
                  call("POST", "conclusion-events", {
                    contract_id: parseIntField(conclForm.contract_id, "contract_id"),
                    event_kind: conclForm.event_kind,
                    fact_at: conclForm.fact_at.trim(),
                    fact_precision: conclForm.fact_precision,
                    source: conclForm.source,
                    ...(optIntField(conclForm.terms_version_id, "terms_version_id") !== undefined
                      ? { terms_version_id: optIntField(conclForm.terms_version_id, "terms_version_id") }
                      : {}),
                    ...(conclForm.source_ref.trim() ? { source_ref: conclForm.source_ref.trim() } : {}),
                  }),
                "締結事実を登録しました",
                () => loadAll(instanceFilter),
              )
            } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
            締結事実を登録
          </button>
        </div>
      </div>
    </div>
  );
}

function parseStatutoryItems(raw) {
  if (raw == null) return null;
  if (typeof raw === "object") return raw;
  try {
    return JSON.parse(raw);
  } catch {
    return raw;
  }
}

function BooksView({ call, runAction, accountRole, caps }) {
  const canConfirm = caps ? caps.canExecutive : accountRole === "administrator" || accountRole === "executive";
  const [fiscalYears, setFiscalYears] = useState([]);
  const [entries, setEntries] = useState([]);
  const [gaps, setGaps] = useState([]);
  const [closure, setClosure] = useState(null);
  const [filters, setFilters] = useState({ branch_id: "", fiscal_year: "" });
  const [fyForm, setFyForm] = useState({ fiscal_year: "", start_date: "", end_date: "" });
  const [entryForm, setEntryForm] = useState({
    entry_kind: "ORIGINAL",
    management_contract_id: "",
    owner_party_id: "",
    origin_branch_id: "",
    origin_fiscal_year: "",
    source_event_ref: "",
    statutory_items: "{}",
    terms_version_id: "",
    corrects_entry_id: "",
    correction_reason: "",
    correction_event_ref: "",
    original_fact_date: "",
  });
  const [closureForm, setClosureForm] = useState({ branch_id: "", fiscal_year: "", closure_id: "" });
  // S5-G4 (COV05-M16/M18): entry detail, gap disposition workflow, closure evidence.
  const [selectedEntryId, setSelectedEntryId] = useState(null);
  const [gapForm, setGapForm] = useState({
    closure_id: "", branch_id: "", fiscal_year: "", fact_ref: "", gap_reason: "", supplement_plan: "",
  });
  const [selectedGapId, setSelectedGapId] = useState(null);
  const [supplementEntryId, setSupplementEntryId] = useState("");
  const [finalBasis, setFinalBasis] = useState("");
  const selectedGap = gaps.find((g) => g.id === selectedGapId) || null;
  const selectedEntry = entries.find((e) => e.id === selectedEntryId) || null;

  const refreshClosureDetail = async (cid) => {
    const full = await call("GET", `book-closures/${cid}`);
    setClosure(full);
  };
  const reloadGapsAndClosure = async () => {
    await loadAll();
    if (closure?.id) await refreshClosureDetail(closure.id);
  };
  const selectGap = (g) => {
    setSelectedGapId(g.id);
    setSupplementEntryId(g.supplement_entry_id ? String(g.supplement_entry_id) : "");
    setFinalBasis(g.final_disposition_basis || "");
  };
  const submitGapCreate = () =>
    runAction(
      () => {
        const payload = {
          branch_id: parseIntField(gapForm.branch_id, "branch_id"),
          fiscal_year: parseIntField(gapForm.fiscal_year, "fiscal_year"),
          fact_ref: gapForm.fact_ref.trim(),
          gap_reason: gapForm.gap_reason.trim(),
        };
        const cid = optIntField(gapForm.closure_id, "closure_id");
        if (cid !== undefined) payload.closure_id = cid;
        if (gapForm.supplement_plan.trim()) payload.supplement_plan = gapForm.supplement_plan.trim();
        return call("POST", "gap-dispositions", payload);
      },
      "ギャップ処置を登録しました",
      async (res) => { await loadAll(); if (res?.id) setSelectedGapId(res.id); },
    );
  const submitMarkSupplemented = (entryIdRaw) =>
    runAction(
      () =>
        call("POST", `gap-dispositions/${selectedGap.id}/mark-supplemented`, {
          supplement_entry_id: parseIntField(entryIdRaw, "supplement_entry_id"),
        }),
      "補記エントリをギャップに紐付けました",
      () => reloadGapsAndClosure(),
    );
  const submitGapFinal = () =>
    runAction(
      () =>
        call("POST", `gap-dispositions/${selectedGap.id}/final`, {
          final_disposition_basis: finalBasis.trim(),
        }),
      "ギャップを最終処置しました",
      () => reloadGapsAndClosure(),
    );

  const loadAll = async (f = filters) => {
    const qs = new URLSearchParams();
    if (String(f.branch_id).trim()) qs.set("branch_id", String(parseIntField(f.branch_id, "branch_id")));
    if (String(f.fiscal_year).trim()) qs.set("fiscal_year", String(parseIntField(f.fiscal_year, "fiscal_year")));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const [fy, ent, g] = await Promise.all([
      call("GET", "fiscal-years"),
      call("GET", `book-entries${suffix}`),
      call("GET", `gap-dispositions${suffix}`),
    ]);
    setFiscalYears(Array.isArray(fy) ? fy : []);
    setEntries(Array.isArray(ent) ? ent : []);
    setGaps(Array.isArray(g) ? g : []);
  };

  useEffect(() => {
    runAction(() => loadAll(filters));
  }, []);

  const needsConfirmation = entryForm.entry_kind === "CORRECTION" || entryForm.entry_kind === "SUPPLEMENT";
  const submitEntry = (confirm = false) =>
    runAction(
      () => {
        const payload = {
          entry_kind: entryForm.entry_kind,
          management_contract_id: parseIntField(entryForm.management_contract_id, "management_contract_id"),
          owner_party_id: parseIntField(entryForm.owner_party_id, "owner_party_id"),
          statutory_items: parseJsonInput(entryForm.statutory_items, "statutory_items"),
          source_event_ref: entryForm.source_event_ref.trim(),
        };
        for (const key of ["origin_branch_id", "origin_fiscal_year", "terms_version_id"]) {
          const value = optIntField(entryForm[key], key);
          if (value !== undefined) payload[key] = value;
        }
        if (needsConfirmation) payload.correction_reason = entryForm.correction_reason.trim();
        if (entryForm.entry_kind === "CORRECTION") {
          payload.corrects_entry_id = parseIntField(entryForm.corrects_entry_id, "corrects_entry_id");
          payload.correction_event_ref = entryForm.correction_event_ref.trim();
        }
        if (entryForm.entry_kind === "SUPPLEMENT") {
          payload.supplement_kind = "OMISSION";
          payload.original_fact_date = entryForm.original_fact_date;
        }
        return call("POST", confirm ? "book-entries/confirm" : "book-entries", payload);
      },
      confirm ? "帳簿エントリの内容を役員確認しました" : "帳簿エントリを登録しました",
      confirm ? undefined : () => loadAll(),
    );

  return (
    <div className="rental-stack">
      <div className="panel table-scroll">
        <div className="panel-head">
          <h3>事業年度（Fiscal Years）</h3>
          <button type="button" className="secondary-btn" onClick={() => runAction(() => loadAll())}>
            再読込
          </button>
        </div>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>fiscal_year</th>
              <th>start_date</th>
              <th>end_date</th>
            </tr>
          </thead>
          <tbody>
            {fiscalYears.length === 0 && <tr><td colSpan={4}>データがありません</td></tr>}
            {fiscalYears.map((fy) => (
              <tr key={fy.id}>
                <td>#{fy.id}</td>
                <td>{fy.fiscal_year}</td>
                <td>{fy.start_date}</td>
                <td>{fy.end_date}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel rental-form">
        <h3>事業年度登録</h3>
        <div className="rental-fields">
          <label>
            fiscal_year
            <input
              inputMode="numeric"
              value={fyForm.fiscal_year}
              onChange={(e) => setFyForm({ ...fyForm, fiscal_year: e.target.value })}
            />
          </label>
          <label>
            start_date
            <input
              type="date"
              value={fyForm.start_date}
              onChange={(e) => setFyForm({ ...fyForm, start_date: e.target.value })}
            />
          </label>
          <label>
            end_date
            <input
              type="date"
              value={fyForm.end_date}
              onChange={(e) => setFyForm({ ...fyForm, end_date: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () =>
                  call("POST", "fiscal-years", {
                    fiscal_year: parseIntField(fyForm.fiscal_year, "fiscal_year"),
                    start_date: fyForm.start_date,
                    end_date: fyForm.end_date,
                  }),
                "事業年度を登録しました",
                () => loadAll(),
              )
            } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
            事業年度作成
          </button>
        </div>
      </div>

      <div className="panel rental-form">
        <h3>帳簿エントリ・ギャップ絞込</h3>
        <div className="rental-fields">
          <label>
            branch_id
            <input
              inputMode="numeric"
              value={filters.branch_id}
              onChange={(e) => setFilters({ ...filters, branch_id: e.target.value })}
            />
          </label>
          <label>
            fiscal_year
            <input
              inputMode="numeric"
              value={filters.fiscal_year}
              onChange={(e) => setFilters({ ...filters, fiscal_year: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button type="button" className="secondary-btn" onClick={() => runAction(() => loadAll(filters))}>
            絞込検索
          </button>
        </div>
      </div>

      <div className="panel table-scroll">
        <h3>法定帳簿エントリ一覧</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>種別</th>
              <th>契約 / オーナー</th>
              <th>記録支店 / 年度</th>
              <th>発生支店 / 年度</th>
              <th>source_event_ref</th>
              <th>法定項目（statutory_items）</th>
              <th>詳細</th>
            </tr>
          </thead>
          <tbody>
            {entries.length === 0 && <tr><td colSpan={8}>データがありません</td></tr>}
            {entries.map((e) => {
              const items = parseStatutoryItems(e.statutory_items);
              const itemKeys = items && typeof items === "object" ? Object.keys(items) : [];
              return (
                <React.Fragment key={e.id}>
                  <tr>
                    <td>#{e.id}</td>
                    <td><span className="pill pill-blue">{e.entry_kind}</span></td>
                    <td>{`契約 ${e.management_contract_id} / オーナー ${e.owner_party_id}`}</td>
                    <td>{`支店 ${e.recorded_branch_id} / FY ${e.recorded_fiscal_year}`}</td>
                    <td>{`支店 ${e.origin_branch_id} / FY ${e.origin_fiscal_year}`}</td>
                    <td>{e.source_event_ref}</td>
                    <td>{itemKeys.length ? `${itemKeys.length}項目: ${itemKeys.join(" / ")}` : "（項目なし）"}</td>
                    <td>
                      <button
                        type="button"
                        className="secondary-btn"
                        onClick={() => setSelectedEntryId(selectedEntryId === e.id ? null : e.id)}
                      >
                        {selectedEntryId === e.id ? "詳細を閉じる" : "内容を表示"}
                      </button>
                      {selectedGap && (e.entry_kind === "SUPPLEMENT" || e.entry_kind === "CORRECTION") && (
                        <button
                          type="button"
                          className="secondary-btn"
                          onClick={() => submitMarkSupplemented(String(e.id))}
                        >
                          {`このエントリをギャップ #${selectedGap.id} の補記として紐付け`}
                        </button>
                      )}
                    </td>
                  </tr>
                  {selectedEntryId === e.id && (
                    <tr key={`detail-${e.id}`}>
                      <td colSpan={8}>
                        <p>{`帳簿エントリ #${e.id} の実内容（法定項目・帰属・訂正情報）`}</p>
                        <pre>{JSON.stringify(items, null, 2)}</pre>
                        <p className="muted">
                          {`terms_version_id: ${e.terms_version_id ?? "なし"} | supplement_kind: ${e.supplement_kind ?? "なし"} | original_fact_date: ${e.original_fact_date ?? "なし"} | corrects_entry_id: ${e.corrects_entry_id ?? "なし"} | correction_reason: ${e.correction_reason ?? "なし"} | correction_event_ref: ${e.correction_event_ref ?? "なし"}`}
                        </p>
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="panel rental-form">
        <h3>帳簿エントリ登録</h3>
        <div className="rental-fields">
          <label>
            entry_kind
            <select
              value={entryForm.entry_kind}
              onChange={(e) => setEntryForm({ ...entryForm, entry_kind: e.target.value })}
            >
              {BOOK_ENTRY_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
          </label>
          <label>
            management_contract_id
            <input
              inputMode="numeric"
              value={entryForm.management_contract_id}
              onChange={(e) => setEntryForm({ ...entryForm, management_contract_id: e.target.value })}
            />
          </label>
          <label>
            owner_party_id
            <input
              inputMode="numeric"
              value={entryForm.owner_party_id}
              onChange={(e) => setEntryForm({ ...entryForm, owner_party_id: e.target.value })}
            />
          </label>
          <label>
            origin_branch_id
            <input
              inputMode="numeric"
              value={entryForm.origin_branch_id}
              onChange={(e) => setEntryForm({ ...entryForm, origin_branch_id: e.target.value })}
            />
          </label>
          <label>
            origin_fiscal_year（ORIGINAL/CHANGE必須）
            <input
              inputMode="numeric"
              value={entryForm.origin_fiscal_year}
              onChange={(e) => setEntryForm({ ...entryForm, origin_fiscal_year: e.target.value })}
            />
          </label>
          <label>
            source_event_ref
            <input
              value={entryForm.source_event_ref}
              onChange={(e) => setEntryForm({ ...entryForm, source_event_ref: e.target.value })}
            />
          </label>
          <label>
            terms_version_id
            <input
              inputMode="numeric"
              value={entryForm.terms_version_id}
              onChange={(e) => setEntryForm({ ...entryForm, terms_version_id: e.target.value })}
            />
          </label>
          {needsConfirmation && (
            <label>
              correction_reason
              <input
                value={entryForm.correction_reason}
                onChange={(e) => setEntryForm({ ...entryForm, correction_reason: e.target.value })}
              />
            </label>
          )}
          {entryForm.entry_kind === "CORRECTION" && (
            <>
              <label>
                corrects_entry_id
                <input
                  inputMode="numeric"
                  value={entryForm.corrects_entry_id}
                  onChange={(e) => setEntryForm({ ...entryForm, corrects_entry_id: e.target.value })}
                />
              </label>
              <label>
                correction_event_ref
                <input
                  value={entryForm.correction_event_ref}
                  onChange={(e) => setEntryForm({ ...entryForm, correction_event_ref: e.target.value })}
                />
              </label>
            </>
          )}
          {entryForm.entry_kind === "SUPPLEMENT" && (
            <label>
              original_fact_date
              <input
                type="date"
                value={entryForm.original_fact_date}
                onChange={(e) => setEntryForm({ ...entryForm, original_fact_date: e.target.value })}
              />
            </label>
          )}
        </div>
        <label>
          statutory_items (JSON)
          <textarea
            rows={2}
            value={entryForm.statutory_items}
            onChange={(e) => setEntryForm({ ...entryForm, statutory_items: e.target.value })}
          />
        </label>
        <div className="rental-controls">
          {needsConfirmation && canConfirm && (
            <button type="button" className="secondary-btn" onClick={() => submitEntry(true)}>
              役員確認
            </button>
          )}
          <button type="button" className="primary-btn" disabled={!caps.canFinance} title={caps.canFinance ? "" : "権限がありません（hq_finance／manager／executive 役割が必要です）"} onClick={() => submitEntry()}>
            エントリ登録
          </button>
        </div>
      </div>

      <div className="panel rental-form">
        <h3>帳簿閉鎖（Prepare / Close）</h3>
        <div className="rental-fields">
          <label>
            branch_id
            <input
              inputMode="numeric"
              value={closureForm.branch_id}
              onChange={(e) => setClosureForm({ ...closureForm, branch_id: e.target.value })}
            />
          </label>
          <label>
            fiscal_year
            <input
              inputMode="numeric"
              value={closureForm.fiscal_year}
              onChange={(e) => setClosureForm({ ...closureForm, fiscal_year: e.target.value })}
            />
          </label>
          <label>
            closure_id（直接読込用）
            <input
              inputMode="numeric"
              value={closureForm.closure_id}
              onChange={(e) => setClosureForm({ ...closureForm, closure_id: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="secondary-btn"
            onClick={() =>
              runAction(
                () =>
                  call("POST", "book-closures/prepare", {
                    branch_id: parseIntField(closureForm.branch_id, "branch_id"),
                    fiscal_year: parseIntField(closureForm.fiscal_year, "fiscal_year"),
                  }),
                "閉鎖準備を実行しました",
                async (res) => {
                  if (res?.id) {
                    const full = await call("GET", `book-closures/${res.id}`);
                    setClosure(full);
                    setClosureForm((p) => ({ ...p, closure_id: String(res.id) }));
                  }
                },
              )
            } disabled={!caps.canFinance} title={caps.canFinance ? "" : "権限がありません（hq_finance／manager／executive 役割が必要です）"}>
            閉鎖準備 (Prepare)
          </button>
          <button
            type="button"
            className="secondary-btn"
            onClick={() =>
              runAction(async () => {
                const cid = parseIntField(closureForm.closure_id, "closure_id");
                const full = await call("GET", `book-closures/${cid}`);
                setClosure(full);
              })
            }
          >
            閉鎖状況を読込
          </button>
          {closure && closure.status !== "CLOSED" && (
            <button
              type="button"
              className="primary-btn"
              onClick={() =>
                runAction(
                  () => call("POST", `book-closures/${closure.id}/close`, {}),
                  "帳簿を閉鎖しました",
                  async () => {
                    const full = await call("GET", `book-closures/${closure.id}`);
                    setClosure(full);
                  },
                )
              } disabled={!caps.canExecutive} title={caps.canExecutive ? "" : "権限がありません（executive 役割が必要です）"}>
              帳簿閉鎖 (Close)
            </button>
          )}
        </div>
        {closure && (
          <div className="panel">
            <p>
              {`Closure #${closure.id} | 支店 ${closure.branch_id} / FY ${closure.fiscal_year} | `}
              <span className={pillToneForStatus(closure.status)}>{closure.status}</span>
              {` | 件数: ${closure.entry_count ?? 0} | 未処理ギャップ: ${closure.open_gap_count ?? 0}`}
            </p>
            {closure.retention_until && <p className="muted">{`保存期限: ${closure.retention_until}`}</p>}
            <p className="muted">
              {`閉鎖証拠: original_set_hash: ${closure.original_set_hash ?? "（未閉鎖）"} | export_file_id: ${closure.export_file_id ?? "なし"} | export_hash: ${closure.export_hash ?? "なし"}`}
            </p>
            <p className="muted">
              {`準備: ${closure.prepared_by ?? "なし"} / ${closure.prepared_at ?? "なし"} | 閉鎖: ${closure.closed_by ?? "なし"} / ${closure.closed_at ?? "なし"} | closure_base_date: ${closure.closure_base_date ?? "なし"}`}
            </p>
            <h4>閉鎖集合の内容（対象支店・年度の帳簿エントリ）</h4>
            <table className="data-table">
              <thead>
                <tr><th>ID</th><th>種別</th><th>source_event_ref</th><th>法定項目</th></tr>
              </thead>
              <tbody>
                {entries
                  .filter((e) => e.recorded_branch_id === closure.branch_id && e.recorded_fiscal_year === closure.fiscal_year)
                  .map((e) => (
                    <tr key={e.id}>
                      <td>#{e.id}</td>
                      <td>{e.entry_kind}</td>
                      <td>{e.source_event_ref}</td>
                      <td><pre>{JSON.stringify(parseStatutoryItems(e.statutory_items), null, 2)}</pre></td>
                    </tr>
                  ))}
                {entries.filter((e) => e.recorded_branch_id === closure.branch_id && e.recorded_fiscal_year === closure.fiscal_year).length === 0 && (
                  <tr><td colSpan={4}>対象エントリがありません（一覧の絞込条件を確認してください）</td></tr>
                )}
              </tbody>
            </table>
            {Array.isArray(closure.gaps) && (
              <>
                <h4>この閉鎖に紐づくギャップ処置</h4>
                <table className="data-table">
                  <thead>
                    <tr><th>ID</th><th>fact_ref</th><th>状態</th><th>補記エントリ</th><th>最終処置根拠</th></tr>
                  </thead>
                  <tbody>
                    {closure.gaps.length === 0 && <tr><td colSpan={5}>ギャップ処置がありません</td></tr>}
                    {closure.gaps.map((g) => (
                      <tr key={g.id}>
                        <td>#{g.id}</td>
                        <td>{g.fact_ref}</td>
                        <td><span className={pillToneForStatus(g.disposition_status)}>{g.disposition_status}</span></td>
                        <td>{g.supplement_entry_id ?? "なし"}</td>
                        <td>{g.final_disposition_basis ?? "なし"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
            <div className="rental-controls">
              <button
                type="button"
                className="secondary-btn"
                onClick={() => runAction(() => refreshClosureDetail(closure.id))}
              >
                閉鎖を再検証（証拠を再読込）
              </button>
            </div>
          </div>
        )}
      </div>

      <div className="panel rental-form">
        <h3>ギャップ処置登録（欠落事実の処置作成）</h3>
        <div className="rental-fields">
          <label>
            branch_id
            <input inputMode="numeric" value={gapForm.branch_id} onChange={(e) => setGapForm({ ...gapForm, branch_id: e.target.value })} />
          </label>
          <label>
            fiscal_year
            <input inputMode="numeric" value={gapForm.fiscal_year} onChange={(e) => setGapForm({ ...gapForm, fiscal_year: e.target.value })} />
          </label>
          <label>
            closure_id（任意）
            <input inputMode="numeric" value={gapForm.closure_id} onChange={(e) => setGapForm({ ...gapForm, closure_id: e.target.value })} />
          </label>
          <label>
            fact_ref（CONTRACT:&lt;id&gt; / CONCL:&lt;id&gt; / CONCL-UNKNOWN:&lt;契約&gt;:&lt;イベント&gt; / CARRYOVER:&lt;id&gt;:&lt;年度&gt; / ENTRY:&lt;id&gt;）
            <input value={gapForm.fact_ref} onChange={(e) => setGapForm({ ...gapForm, fact_ref: e.target.value })} />
          </label>
          <label>
            gap_reason
            <input value={gapForm.gap_reason} onChange={(e) => setGapForm({ ...gapForm, gap_reason: e.target.value })} />
          </label>
          <label>
            supplement_plan（任意）
            <input value={gapForm.supplement_plan} onChange={(e) => setGapForm({ ...gapForm, supplement_plan: e.target.value })} />
          </label>
        </div>
        <div className="rental-controls">
          <button type="button" className="primary-btn" onClick={submitGapCreate}>
            ギャップ処置を作成
          </button>
        </div>
        <p className="muted">
          補記登記（§9.8）: 欠落が記帳漏れ（OMISSION）の場合は上の「帳簿エントリ登録」で entry_kind=SUPPLEMENT・supplement_kind=OMISSION として補記を作成し、既存行の誤りは CORRECTION で訂正行を作成してから、下の処置パネルでギャップへ紐付けてください。
        </p>
      </div>

      <div className="panel table-scroll">
        <h3>ギャップ処置一覧（Gap Dispositions）</h3>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>支店 / 年度</th>
              <th>fact_ref</th>
              <th>gap_reason</th>
              <th>補記計画 / 補記エントリ</th>
              <th>最終処置根拠</th>
              <th>状態</th>
              <th>処置</th>
            </tr>
          </thead>
          <tbody>
            {gaps.length === 0 && <tr><td colSpan={8}>データがありません</td></tr>}
            {gaps.map((g) => (
              <tr key={g.id}>
                <td>#{g.id}</td>
                <td>{`支店 ${g.branch_id} / FY ${g.fiscal_year}`}</td>
                <td>{g.fact_ref}</td>
                <td>{g.gap_reason}</td>
                <td>{`${g.supplement_plan ?? "なし"} / ${g.supplement_entry_id ? `エントリ #${g.supplement_entry_id}` : "未紐付"}`}</td>
                <td>{g.final_disposition_basis ?? "なし"}</td>
                <td><span className={pillToneForStatus(g.disposition_status)}>{g.disposition_status}</span></td>
                <td>
                  <button type="button" className="secondary-btn" onClick={() => selectGap(g)}>
                    処置する
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {selectedGap && (
        <div className="panel rental-form">
          <h3>{`ギャップ処置パネル: #${selectedGap.id}（${selectedGap.fact_ref}）`}</h3>
          <p className="muted">
            {`状態: ${selectedGap.disposition_status} | 支店 ${selectedGap.branch_id} / FY ${selectedGap.fiscal_year} | gap_reason: ${selectedGap.gap_reason}`}
          </p>
          <div className="rental-fields">
            <label>
              supplement_entry_id（補記・訂正エントリID）
              <input inputMode="numeric" value={supplementEntryId} onChange={(e) => setSupplementEntryId(e.target.value)} />
            </label>
            <label>
              final_disposition_basis（最終処置根拠）
              <input value={finalBasis} onChange={(e) => setFinalBasis(e.target.value)} />
            </label>
          </div>
          <div className="rental-controls">
            <button type="button" className="secondary-btn" onClick={() => submitMarkSupplemented(supplementEntryId)}>
              補記を紐付け（mark-supplemented）
            </button>
            <button type="button" className="primary-btn" onClick={submitGapFinal}>
              最終処置（final）
            </button>
            <button
              type="button"
              className="secondary-btn"
              onClick={() =>
                runAction(async () => {
                  await loadAll();
                  if (closure?.id) await refreshClosureDetail(closure.id);
                })
              }
            >
              閉鎖復験（処置状態と閉鎖証拠を再読込）
            </button>
          </div>
          <p className="muted">
            紐付けできるのは対象事実と一致する SUPPLEMENT / CORRECTION エントリのみです（不一致はサーバが拒否します）。最終処置の後は「閉鎖復験」で閉鎖詳細の未処理ギャップ数と証拠を再確認してください。
          </p>
        </div>
      )}
    </div>
  );
}

// S5-G5 COV05-M27/M21: every judgement result is rendered with its
// target object, its period and an explicit validity marker. A result
// whose refresh/query failed after it was shown is marked STALE.
function ResultMeta({ target, period, stale }) {
  return (
    <p className="muted">
      {`対象: ${target}`}
      {period ? ` / 期間: ${period}` : ""}
      {" / 有効性: "}
      {stale ? (
        <span className="pill pill-red">期限切れ・要再確認 (STALE)</span>
      ) : (
        <span className="pill pill-green">最新 (CURRENT)</span>
      )}
    </p>
  );
}

function ReportsView({ call, runAction }) {
  const [periodQuery, setPeriodQuery] = useState({ contract_id: "", count: "3", start_date: "" });
  // S5-G5 COV05-M20: periodsResult is bound to the query-time snapshot
  // (contract_id / count / start_date input). Per-period actions read ONLY
  // the snapshot, never the current input fields.
  const [periodsResult, setPeriodsResult] = useState(null);
  const [validInstanceId, setValidInstanceId] = useState("");
  // S5-G5 COV05-M27: validResult carries its target instance, the report
  // period read back from that instance's subject_refs, and a stale flag.
  const [validResult, setValidResult] = useState(null);
  const [completeQuery, setCompleteQuery] = useState({
    contract_id: "",
    period_start: "",
    period_end: "",
  });
  // S5-G5 COV05-M21/M27: completeResult carries the contract + period it
  // was queried with (snapshot), shown independently of current inputs.
  const [completeResult, setCompleteResult] = useState(null);
  // S5-G5 COV05-M03: report generation form inside the report context,
  // with structured period + business-fact (content_snapshot) inputs.
  const [genForm, setGenForm] = useState({
    document_type: "PERIODIC_REPORT",
    template_version_id: "",
    management_contract_id: "",
    recipient_party_id: "",
    business_root_key: "",
    period_start: "",
    period_end: "",
    content_snapshot: "{}",
  });
  const [genResult, setGenResult] = useState(null);
  const [genError, setGenError] = useState("");

  const markPeriodsStale = () => setPeriodsResult((r) => (r ? { ...r, stale: true } : r));
  const markValidStale = () => setValidResult((r) => (r ? { ...r, stale: true } : r));
  const markCompleteStale = () => setCompleteResult((r) => (r ? { ...r, stale: true } : r));

  const checkComplete = (cid, pStart, pEnd) =>
    runAction(
      async () => {
        const parsedCid = parseIntField(cid, "contract_id");
        const qs = new URLSearchParams({
          contract_id: String(parsedCid),
          period_start: pStart,
          period_end: pEnd,
        });
        const res = await call("GET", `criteria/report-complete?${qs.toString()}`);
        setCompleteResult({
          ...res,
          snapshot: { contract_id: parsedCid, period_start: pStart, period_end: pEnd },
          stale: false,
        });
      },
      undefined,
      undefined,
      { onStale: markCompleteStale },
    );

  const generateReport = () => {
    setGenError("");
    if (!genForm.period_start || !genForm.period_end) {
      setGenError("報告書の生成には period_start / period_end（構造化期間）が必須です");
      return;
    }
    if (genForm.period_end < genForm.period_start) {
      setGenError("period_end は period_start 以降である必要があります");
      return;
    }
    runAction(
      () =>
        call("POST", "instances", {
          document_type: genForm.document_type,
          template_version_id: genForm.template_version_id.trim()
            ? parseIntField(genForm.template_version_id, "template_version_id")
            : undefined,
          management_contract_id: parseIntField(genForm.management_contract_id, "management_contract_id"),
          recipient_party_id: parseIntField(genForm.recipient_party_id, "recipient_party_id"),
          business_root_key: genForm.business_root_key.trim(),
          subject_refs: {
            period_start: genForm.period_start,
            period_end: genForm.period_end,
          },
          content_snapshot: parseJsonInput(genForm.content_snapshot, "content_snapshot"),
        }),
      "報告書インスタンスを生成しました",
      async (created) => {
        setGenResult({
          id: created?.id,
          snapshot: {
            contract_id: genForm.management_contract_id,
            period_start: genForm.period_start,
            period_end: genForm.period_end,
          },
          stale: false,
        });
        if (created?.id) setValidInstanceId(String(created.id));
      },
      { onStale: () => setGenResult((r) => (r ? { ...r, stale: true } : r)) },
    );
  };

  return (
    <div className="rental-stack">
      <div className="panel rental-form">
        <h3>報告書生成（POST /instances・構造化期間）</h3>
        <div className="rental-fields">
          <label>
            document_type
            <select
              value={genForm.document_type}
              onChange={(e) => setGenForm({ ...genForm, document_type: e.target.value })}
            >
              <option value="PERIODIC_REPORT">PERIODIC_REPORT</option>
              <option value="FINAL_REPORT">FINAL_REPORT</option>
            </select>
          </label>
          <label>
            template_version_id（省略時は既定の有効版）
            <input
              inputMode="numeric"
              value={genForm.template_version_id}
              onChange={(e) => setGenForm({ ...genForm, template_version_id: e.target.value })}
            />
          </label>
          <label>
            management_contract_id
            <input
              inputMode="numeric"
              value={genForm.management_contract_id}
              onChange={(e) => setGenForm({ ...genForm, management_contract_id: e.target.value })}
            />
          </label>
          <label>
            recipient_party_id
            <input
              inputMode="numeric"
              value={genForm.recipient_party_id}
              onChange={(e) => setGenForm({ ...genForm, recipient_party_id: e.target.value })}
            />
          </label>
          <label>
            business_root_key
            <input
              value={genForm.business_root_key}
              onChange={(e) => setGenForm({ ...genForm, business_root_key: e.target.value })}
            />
          </label>
          <label>
            period_start（対象期間・開始）
            <input
              type="date"
              value={genForm.period_start}
              onChange={(e) => setGenForm({ ...genForm, period_start: e.target.value })}
            />
          </label>
          <label>
            period_end（対象期間・終了）
            <input
              type="date"
              value={genForm.period_end}
              onChange={(e) => setGenForm({ ...genForm, period_end: e.target.value })}
            />
          </label>
        </div>
        <label>
          content_snapshot（業務事実・JSON）
          <textarea
            rows={4}
            value={genForm.content_snapshot}
            onChange={(e) => setGenForm({ ...genForm, content_snapshot: e.target.value })}
          />
        </label>
        {genError && <div className="panel" role="alert">{genError}</div>}
        <div className="rental-controls">
          <button type="button" className="primary-btn" onClick={generateReport}>
            報告書を生成
          </button>
        </div>
        {genResult && (
          <div className="panel">
            <p>{`生成された報告書インスタンス: #${genResult.id}`}</p>
            <ResultMeta
              target={`契約 ${genResult.snapshot.contract_id} / 文書 #${genResult.id}`}
              period={`${genResult.snapshot.period_start} 〜 ${genResult.snapshot.period_end}`}
              stale={genResult.stale}
            />
          </div>
        )}
      </div>

      <div className="panel rental-form">
        <h3>報告期間計算（GET /reports/periods）</h3>
        <div className="rental-fields">
          <label>
            contract_id（または start_date）
            <input
              inputMode="numeric"
              value={periodQuery.contract_id}
              onChange={(e) => setPeriodQuery({ ...periodQuery, contract_id: e.target.value })}
            />
          </label>
          <label>
            start_date（任意）
            <input
              type="date"
              value={periodQuery.start_date}
              onChange={(e) => setPeriodQuery({ ...periodQuery, start_date: e.target.value })}
            />
          </label>
          <label>
            count
            <input
              inputMode="numeric"
              value={periodQuery.count}
              onChange={(e) => setPeriodQuery({ ...periodQuery, count: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                async () => {
                  const qs = new URLSearchParams({
                    count: String(parseIntField(periodQuery.count, "count")),
                  });
                  const snapshot = {
                    contract_id: periodQuery.contract_id.trim()
                      ? parseIntField(periodQuery.contract_id, "contract_id")
                      : null,
                    count: periodQuery.count,
                    start_date_input: periodQuery.start_date || null,
                  };
                  if (snapshot.contract_id) qs.set("contract_id", String(snapshot.contract_id));
                  if (periodQuery.start_date) qs.set("start_date", periodQuery.start_date);
                  const res = await call("GET", `reports/periods?${qs.toString()}`);
                  setPeriodsResult({ ...res, snapshot, stale: false });
                },
                undefined,
                undefined,
                { onStale: markPeriodsStale },
              )
            }
          >
            期間を表示
          </button>
        </div>
        {periodsResult && (
          <div className="table-scroll">
            <ResultMeta
              target={
                periodsResult.snapshot.contract_id
                  ? `契約 ${periodsResult.snapshot.contract_id}`
                  : `start_date ${periodsResult.snapshot.start_date_input || periodsResult.start_date}`
              }
              period={`起算日 ${periodsResult.start_date} / ${periodsResult.snapshot.count} 期`}
              stale={periodsResult.stale}
            />
            <table className="data-table">
              <thead>
                <tr>
                  <th>期</th>
                  <th>period_start</th>
                  <th>period_end</th>
                  <th>充足確認</th>
                </tr>
              </thead>
              <tbody>
                {(periodsResult.periods || []).map((p) => (
                  <tr key={p.period_no}>
                    <td>{`第 ${p.period_no} 期`}</td>
                    <td>{p.period_start}</td>
                    <td>{p.period_end}</td>
                    <td>
                      {periodsResult.snapshot.contract_id && (
                        <button
                          type="button"
                          className="secondary-btn"
                          onClick={() => {
                            // S5-G5 COV05-M20: act on the SNAPSHOT contract
                            // captured at query time, never on the current
                            // periodQuery input fields.
                            const snapCid = periodsResult.snapshot.contract_id;
                            setCompleteQuery({
                              contract_id: String(snapCid),
                              period_start: p.period_start,
                              period_end: p.period_end,
                            });
                            checkComplete(snapCid, p.period_start, p.period_end);
                          }}
                        >
                          完備性を確認
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="panel rental-form">
        <h3>報告書 有効判定（GET /criteria/report-valid）</h3>
        <div className="rental-fields">
          <label>
            instance_id
            <input
              inputMode="numeric"
              value={validInstanceId}
              onChange={(e) => setValidInstanceId(e.target.value)}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="secondary-btn"
            onClick={() =>
              runAction(
                async () => {
                  const iid = parseIntField(validInstanceId, "instance_id");
                  const res = await call("GET", `criteria/report-valid?instance_id=${iid}`);
                  let period = null;
                  let contractId = null;
                  try {
                    const inst = await call("GET", `instances/${iid}`);
                    contractId = inst?.management_contract_id ?? null;
                    const refs = inst?.subject_refs || {};
                    if (refs.period_start && refs.period_end) {
                      period = `${refs.period_start} 〜 ${refs.period_end}`;
                    }
                  } catch {
                    period = null;
                  }
                  setValidResult({
                    ...res,
                    snapshot: { instance_id: iid, contract_id: contractId, period },
                    stale: false,
                  });
                },
                undefined,
                undefined,
                { onStale: markValidStale },
              )
            }
          >
            有効判定を確認
          </button>
        </div>
        {validResult && (
          <div className="panel">
            <ResultMeta
              target={`文書 #${validResult.snapshot.instance_id}${validResult.snapshot.contract_id ? ` / 契約 ${validResult.snapshot.contract_id}` : ""}`}
              period={validResult.snapshot.period || "期間情報なし（subject_refs 未記録）"}
              stale={validResult.stale}
            />
            <p>
              {`文書 #${validResult.instance_id}: `}
              <span className={validResult.valid ? "pill pill-green" : "pill pill-red"}>
                {validResult.valid ? "有効 (VALID)" : "無効 (INVALID)"}
              </span>
            </p>
            {(validResult.reasons || []).length > 0 && (
              <ul>{validResult.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
            )}
          </div>
        )}
      </div>

      <div className="panel rental-form">
        <h3>報告書 期間完備判定（GET /criteria/report-complete）</h3>
        <div className="rental-fields">
          <label>
            contract_id
            <input
              inputMode="numeric"
              value={completeQuery.contract_id}
              onChange={(e) => setCompleteQuery({ ...completeQuery, contract_id: e.target.value })}
            />
          </label>
          <label>
            period_start
            <input
              type="date"
              value={completeQuery.period_start}
              onChange={(e) => setCompleteQuery({ ...completeQuery, period_start: e.target.value })}
            />
          </label>
          <label>
            period_end
            <input
              type="date"
              value={completeQuery.period_end}
              onChange={(e) => setCompleteQuery({ ...completeQuery, period_end: e.target.value })}
            />
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="secondary-btn"
            onClick={() =>
              checkComplete(
                completeQuery.contract_id,
                completeQuery.period_start,
                completeQuery.period_end,
              )
            }
          >
            完備性を確認
          </button>
        </div>
        {completeResult && (
          <div className="panel">
            <ResultMeta
              target={`契約 ${completeResult.snapshot.contract_id}`}
              period={`${completeResult.snapshot.period_start} 〜 ${completeResult.snapshot.period_end}`}
              stale={completeResult.stale}
            />
            <p>
              <span className={completeResult.complete ? "pill pill-green" : "pill pill-red"}>
                {completeResult.complete ? "完備 (COMPLETE)" : "欠落あり (INCOMPLETE)"}
              </span>
              {` 有効報告書ID: ${(completeResult.valid_report_ids || []).join(", ") || "なし"}`}
            </p>
            {(completeResult.gaps || []).length > 0 && (
              <ul>
                {completeResult.gaps.map((g, i) => (
                  <li key={i}>{`未カバー期間: ${g.start} 〜 ${g.end}`}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function ComplaintsView({ call, runAction, caps }) {
  const canWrite = !caps || caps.canWrite;
  const [unassigned, setUnassigned] = useState({ count: 0, complaints: [] });
  const [classifyForm, setClassifyForm] = useState(emptyClassifyForm());
  const [classifyBaseline, setClassifyBaseline] = useState(null);
  const [selectedComplaint, setSelectedComplaint] = useState(null);
  const [classifyResult, setClassifyResult] = useState(null);
  const [actionForm, setActionForm] = useState({
    complaint_id: "",
    action_type: "CONTACT",
    occurred_at: nowIsoUtc(),
    occurred_unknown: false,
    summary: "",
    evidence_ref: "",
    corrects_action_id: "",
  });
  const [actionsData, setActionsData] = useState(null);

  const loadUnassigned = async () => {
    const res = await call("GET", "complaints/unassigned");
    setUnassigned(res || { count: 0, complaints: [] });
  };

  const loadActions = async (cid) => {
    const id = parseIntField(cid, "complaint_id");
    setActionsData(await call("GET", `complaints/${id}/actions`));
  };

  useEffect(() => {
    runAction(loadUnassigned);
  }, []);

  // S5-G6 (COV05-M24): switching the target complaint reloads the form
  // from THAT complaint's actual record and fully resets the action
  // form, so no field from the previous complaint can leak into the
  // next one.
  const selectComplaint = (c) => {
    const form = classifyFormFromComplaint(c);
    setClassifyForm(form);
    setClassifyBaseline(form);
    setSelectedComplaint(c);
    setClassifyResult(null);
    setActionForm({
      complaint_id: String(c.id),
      action_type: "CONTACT",
      occurred_at: nowIsoUtc(),
      occurred_unknown: false,
      summary: "",
      evidence_ref: "",
      corrects_action_id: "",
    });
    setActionsData(null);
    runAction(() => loadActions(c.id));
  };

  // Manually retyping the complaint_id also drops every field carried
  // over from the previously selected record (same M24 isolation).
  const onClassifyIdChange = (value) => {
    if (selectedComplaint && value !== String(selectedComplaint.id)) {
      setClassifyForm({ ...emptyClassifyForm(), complaint_id: value });
      setClassifyBaseline(null);
      setSelectedComplaint(null);
      setClassifyResult(null);
    } else {
      setClassifyForm((p) => ({ ...p, complaint_id: value }));
    }
  };
  const onActionIdChange = (value) => {
    if (selectedComplaint && value !== String(selectedComplaint.id)) {
      setActionForm({
        complaint_id: value,
        action_type: "CONTACT",
        occurred_at: nowIsoUtc(),
        occurred_unknown: false,
        summary: "",
        evidence_ref: "",
        corrects_action_id: "",
      });
      setActionsData(null);
    } else {
      setActionForm((p) => ({ ...p, complaint_id: value }));
    }
  };

  const classifyChanged = classifyFormChanged(classifyForm, classifyBaseline);

  return (
    <div className="rental-stack">
      <div className="panel table-scroll">
        <div className="panel-head">
          <h3>契約未割当の苦情キュー（{unassigned.count ?? 0} 件）</h3>
          <button type="button" className="secondary-btn" onClick={() => runAction(loadUnassigned)}>
            再読込
          </button>
        </div>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>コード</th>
              <th>建物ID</th>
              <th>法定分類</th>
              <th>状態</th>
              <th>内容</th>
            </tr>
          </thead>
          <tbody>
            {(unassigned.complaints || []).length === 0 && (
              <tr><td colSpan={6}>未割当の苦情はありません</td></tr>
            )}
            {(unassigned.complaints || []).map((c) => (
              <tr
                key={c.id}
                className="click-row"
                onClick={() => selectComplaint(c)}
              >
                <td>#{c.id}</td>
                <td>{c.complaint_code}</td>
                <td>{c.building_id ?? "-"}</td>
                <td><span className={pillToneForStatus(c.statutory_class)}>{c.statutory_class}</span></td>
                <td>{c.status}</td>
                <td>{c.description}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel rental-form">
        <h3>苦情分類・契約帰属（POST /complaints/{`{id}`}/classify）</h3>
        {selectedComplaint && (
          <p className="muted">
            {`選択中: 苦情 #${selectedComplaint.id} | 現在の分類: ${selectedComplaint.statutory_class} | 現在の発生日時: ${selectedComplaint.occurred_unknown ? "不明" : selectedComplaint.occurred_at || "未設定"} | 現在の帰属契約: ${selectedComplaint.management_contract_id ?? "未割当"}`}
          </p>
        )}
        {!canWrite && (
          <p role="note">この役割では苦情分類を実行できません（manager／executive 役割が必要です）</p>
        )}
        <div className="rental-fields">
          <label>
            complaint_id
            <input
              inputMode="numeric"
              value={classifyForm.complaint_id}
              onChange={(e) => onClassifyIdChange(e.target.value)}
            />
          </label>
          <label>
            statutory_class
            <select
              value={classifyForm.statutory_class}
              onChange={(e) => setClassifyForm({ ...classifyForm, statutory_class: e.target.value })}
            >
              {COMPLAINT_CLASSES.map((sc) => <option key={sc} value={sc}>{sc}</option>)}
            </select>
          </label>
          <label>
            classification_note
            <input
              value={classifyForm.classification_note}
              onChange={(e) => setClassifyForm({ ...classifyForm, classification_note: e.target.value })}
            />
          </label>
          <label>
            management_contract_id（任意）
            <input
              inputMode="numeric"
              value={classifyForm.management_contract_id}
              onChange={(e) => setClassifyForm({ ...classifyForm, management_contract_id: e.target.value })}
            />
          </label>
          <label>
            reporter_attribute（任意）
            <input
              value={classifyForm.reporter_attribute}
              onChange={(e) => setClassifyForm({ ...classifyForm, reporter_attribute: e.target.value })}
            />
          </label>
          <label>
            発生日時の扱い
            <select
              value={classifyForm.occurrence_mode}
              onChange={(e) => setClassifyForm({ ...classifyForm, occurrence_mode: e.target.value })}
            >
              <option value="UNCHANGED">変更しない（既存の発生日時を保持）</option>
              <option value="SET">発生日時を指定する</option>
              <option value="UNKNOWN">発生時期は不明（既存の発生日時をクリア）</option>
            </select>
          </label>
          {classifyForm.occurrence_mode === "SET" && (
            <label>
              occurred_at
              <input
                value={classifyForm.occurred_at}
                onChange={(e) => setClassifyForm({ ...classifyForm, occurred_at: e.target.value })}
              />
            </label>
          )}
          {classifyForm.occurrence_mode === "UNKNOWN" && (
            <p className="muted">送信時に occurred_unknown=true のみを送り、既存の発生日時をクリアして「不明」にします</p>
          )}
          {classifyForm.occurrence_mode === "UNCHANGED" && (
            <p className="muted">発生日時は送信しません（既存値を保持します）</p>
          )}
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            disabled={!canWrite || !classifyChanged}
            title={
              !canWrite
                ? "権限がありません（manager／executive 役割が必要です）"
                : !classifyChanged
                  ? "変更がありません（未変更のままでは送信しません）"
                  : ""
            }
            onClick={() =>
              runAction(
                () => {
                  const cid = parseIntField(classifyForm.complaint_id, "complaint_id");
                  const payload = buildClassifyPayload(classifyForm);
                  return call("POST", `complaints/${cid}/classify`, payload);
                },
                "苦情分類を登録しました",
                async (res) => {
                  setClassifyResult(res);
                  if (res) {
                    const form = classifyFormFromComplaint(res);
                    setClassifyForm({ ...form, complaint_id: classifyForm.complaint_id });
                    setClassifyBaseline({ ...form, complaint_id: classifyForm.complaint_id });
                    setSelectedComplaint(res);
                  }
                  await loadUnassigned();
                },
              )
            }
          >
            分類を実行
          </button>
        </div>
        {classifyResult?.report_correction_candidate && (
          <p className="pill pill-orange">
            発行済み定期報告書への訂正候補（report_correction_candidate=true）が検出されました
          </p>
        )}
      </div>

      <div className="panel rental-form">
        <h3>苦情対応アクション追記（POST /complaints/{`{id}`}/actions）</h3>
        {!canWrite && (
          <p role="note">この役割では苦情アクションを追記できません（manager／executive 役割が必要です）</p>
        )}
        <div className="rental-fields">
          <label>
            complaint_id
            <input
              inputMode="numeric"
              value={actionForm.complaint_id}
              onChange={(e) => onActionIdChange(e.target.value)}
            />
          </label>
          <label>
            action_type
            <select
              value={actionForm.action_type}
              onChange={(e) => setActionForm({ ...actionForm, action_type: e.target.value })}
            >
              {COMPLAINT_ACTION_TYPES.map((at) => <option key={at} value={at}>{at}</option>)}
            </select>
          </label>
          <label>
            occurred_at
            <input
              value={actionForm.occurred_at}
              onChange={(e) => setActionForm({ ...actionForm, occurred_at: e.target.value })}
            />
          </label>
          <label className="rental-check">
            <input
              type="checkbox"
              checked={actionForm.occurred_unknown}
              onChange={(e) => setActionForm({ ...actionForm, occurred_unknown: e.target.checked })}
            />
            occurred_unknown
          </label>
          <label>
            summary
            <input
              value={actionForm.summary}
              onChange={(e) => setActionForm({ ...actionForm, summary: e.target.value })}
            />
          </label>
          <label>
            evidence_ref（任意）
            <input
              value={actionForm.evidence_ref}
              onChange={(e) => setActionForm({ ...actionForm, evidence_ref: e.target.value })}
            />
          </label>
          {actionForm.action_type === "CORRECTION" && (
            <label>
              corrects_action_id
              <input
                inputMode="numeric"
                value={actionForm.corrects_action_id}
                onChange={(e) => setActionForm({ ...actionForm, corrects_action_id: e.target.value })}
              />
            </label>
          )}
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            disabled={!canWrite}
            title={!canWrite ? "権限がありません（manager／executive 役割が必要です）" : ""}
            onClick={() =>
              runAction(
                () => {
                  const cid = parseIntField(actionForm.complaint_id, "complaint_id");
                  const payload = {
                    action_type: actionForm.action_type,
                    summary: actionForm.summary.trim(),
                    occurred_unknown: actionForm.occurred_unknown,
                    ...(!actionForm.occurred_unknown && actionForm.occurred_at.trim()
                      ? { occurred_at: actionForm.occurred_at.trim() }
                      : {}),
                    ...(actionForm.evidence_ref.trim()
                      ? { evidence_ref: actionForm.evidence_ref.trim() }
                      : {}),
                    ...(actionForm.action_type === "CORRECTION"
                      ? {
                          corrects_action_id: parseIntField(
                            actionForm.corrects_action_id,
                            "corrects_action_id",
                          ),
                        }
                      : {}),
                  };
                  return call("POST", `complaints/${cid}/actions`, payload);
                },
                "苦情アクションを追記しました",
                () => loadActions(actionForm.complaint_id),
              )
            }
          >
            アクション追記
          </button>
          <button
            type="button"
            className="secondary-btn"
            onClick={() => runAction(() => loadActions(actionForm.complaint_id))}
          >
            履歴読込
          </button>
        </div>
        {actionsData && (
          <div className="table-scroll">
            <p>
              {`苦情 #${actionsData.complaint_id} | 派生状態: `}
              <span className={pillToneForStatus(actionsData.derived_status)}>{actionsData.derived_status}</span>
              {` | 最新アクション: ${actionsData.latest_action_type || "-"}`}
            </p>
            <table className="data-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>種別</th>
                  <th>発生日時</th>
                  <th>内容</th>
                </tr>
              </thead>
              <tbody>
                {(actionsData.actions || []).length === 0 && <tr><td colSpan={4}>履歴がありません</td></tr>}
                {(actionsData.actions || []).map((a) => (
                  <tr key={a.id}>
                    <td>#{a.id}</td>
                    <td>{a.action_type}</td>
                    <td>{a.occurred_unknown ? "不明" : a.occurred_at}</td>
                    <td>{a.summary}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

function ReceiptsView({ call, runAction, caps }) {
  const [receipts, setReceipts] = useState([]);
  const [form, setForm] = useState({
    subject_type: "MANAGEMENT_CONTRACT",
    subject_id: "",
    instance_id: "",
    file_id: "",
    service_name: "",
    external_namespace: "",
    external_reference: "",
    obtained_at: nowIsoUtc(),
    signed_at_external: "",
    supersede: false,
  });

  const loadAll = async () => {
    const rows = await call("GET", "receipts");
    setReceipts(Array.isArray(rows) ? rows : []);
  };

  useEffect(() => {
    runAction(loadAll);
  }, []);

  return (
    <div className="rental-stack">
      <div className="panel table-scroll">
        <div className="panel-head">
          <h3>外部回存一覧（External Receipts）</h3>
          <button type="button" className="secondary-btn" onClick={() => runAction(loadAll)}>
            再読込
          </button>
        </div>
        <table className="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>対象</th>
              <th>サービス / 参照</th>
              <th>検証レベル</th>
              <th>状態</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {receipts.length === 0 && <tr><td colSpan={6}>データがありません</td></tr>}
            {receipts.map((r) => (
              <tr key={r.id}>
                <td>#{r.id}</td>
                <td>{`${r.subject_type} #${r.subject_id}${r.instance_id ? ` (inst #${r.instance_id})` : ""}`}</td>
                <td>{`${r.service_name} / ${r.external_namespace}:${r.external_reference}`}</td>
                <td>
                  <span className={pillToneForStatus(r.verification_level)}>{r.verification_level}</span>
                </td>
                <td><span className={pillToneForStatus(r.status)}>{r.status}</span></td>
                <td>
                  {r.status === "ACTIVE" && r.verification_level !== "EXECUTIVE_CONFIRMED" && (
                    <button
                      type="button"
                      className="primary-btn"
                      onClick={() =>
                        runAction(
                          () => call("POST", `receipts/${r.id}/confirm`, {}),
                          "外部回存を確認（EXECUTIVE_CONFIRMED）しました",
                          loadAll,
                        )
                      } disabled={!caps.canExecutive} title={caps.canExecutive ? "" : "権限がありません（executive 役割が必要です）"}>
                      確認
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel rental-form">
        <h3>外部回存登録（POST /receipts）</h3>
        <div className="rental-fields">
          <label>
            subject_type
            <select
              value={form.subject_type}
              onChange={(e) => setForm({ ...form, subject_type: e.target.value })}
            >
              {RECEIPT_SUBJECT_TYPES.map((st) => <option key={st} value={st}>{st}</option>)}
            </select>
          </label>
          <label>
            subject_id
            <input
              inputMode="numeric"
              value={form.subject_id}
              onChange={(e) => setForm({ ...form, subject_id: e.target.value })}
            />
          </label>
          <label>
            instance_id（任意）
            <input
              inputMode="numeric"
              value={form.instance_id}
              onChange={(e) => setForm({ ...form, instance_id: e.target.value })}
            />
          </label>
          <label>
            file_id
            <input
              inputMode="numeric"
              value={form.file_id}
              onChange={(e) => setForm({ ...form, file_id: e.target.value })}
            />
          </label>
          <label>
            service_name
            <input
              value={form.service_name}
              placeholder="例: CloudSign"
              onChange={(e) => setForm({ ...form, service_name: e.target.value })}
            />
          </label>
          <label>
            external_namespace
            <input
              value={form.external_namespace}
              onChange={(e) => setForm({ ...form, external_namespace: e.target.value })}
            />
          </label>
          <label>
            external_reference
            <input
              value={form.external_reference}
              onChange={(e) => setForm({ ...form, external_reference: e.target.value })}
            />
          </label>
          <label>
            obtained_at
            <input
              value={form.obtained_at}
              onChange={(e) => setForm({ ...form, obtained_at: e.target.value })}
            />
          </label>
          <label>
            signed_at_external（任意）
            <input
              value={form.signed_at_external}
              onChange={(e) => setForm({ ...form, signed_at_external: e.target.value })}
            />
          </label>
          <label className="rental-check">
            <input
              type="checkbox"
              checked={form.supersede}
              onChange={(e) => setForm({ ...form, supersede: e.target.checked })}
            />
            supersede
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () =>
                  call("POST", "receipts", {
                    subject_type: form.subject_type,
                    subject_id: parseIntField(form.subject_id, "subject_id"),
                    ...(optIntField(form.instance_id, "instance_id") !== undefined
                      ? { instance_id: optIntField(form.instance_id, "instance_id") }
                      : {}),
                    file_id: parseIntField(form.file_id, "file_id"),
                    service_name: form.service_name.trim(),
                    external_namespace: form.external_namespace.trim(),
                    external_reference: form.external_reference.trim(),
                    obtained_at: form.obtained_at.trim(),
                    ...(form.signed_at_external.trim()
                      ? { signed_at_external: form.signed_at_external.trim() }
                      : {}),
                    ...(form.supersede ? { supersede: true } : {}),
                  }),
                "外部回存を登録しました",
                loadAll,
              )
            } disabled={!caps.canWrite} title={caps.canWrite ? "" : "権限がありません（manager／executive 役割が必要です）"}>
            回存登録
          </button>
        </div>
      </div>
    </div>
  );
}
