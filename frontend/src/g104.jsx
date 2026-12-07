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
const EXPLANATION_METHODS = ["IN_PERSON", "IT_REMOTE", "PHONE"];
const EXPLANATION_OUTCOMES = ["COMPLETED", "INCOMPLETE", "FAILED"];
const CONCLUSION_EVENT_KINDS = ["INITIAL", "RENEWAL", "CHANGE"];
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

export default function G104Admin({ apiBase, accountRole }) {
  const [section, setSection] = useState("instances");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [blockers, setBlockers] = useState([]);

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

  const runAction = async (fn, successMsg, reloadFn) => {
    setError("");
    setNotice("");
    try {
      const out = await fn();
      if (successMsg) setNotice(successMsg);
      if (reloadFn) await reloadFn(out);
      return out;
    } catch (e) {
      setError(String(e.message || e));
      return null;
    }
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
      {section === "instances" && <InstancesView call={call} runAction={runAction} />}
      {section === "templates" && <TemplatesView call={call} runAction={runAction} />}
      {section === "consents" && <ConsentsView call={call} runAction={runAction} />}
      {section === "explanations" && <ExplanationsView call={call} runAction={runAction} />}
      {section === "books" && <BooksView call={call} runAction={runAction} accountRole={accountRole} />}
      {section === "reports" && <ReportsView call={call} runAction={runAction} />}
      {section === "complaints" && <ComplaintsView call={call} runAction={runAction} />}
      {section === "receipts" && <ReceiptsView call={call} runAction={runAction} />}
    </div>
  );
}

function InstancesView({ call, runAction }) {
  const [items, setItems] = useState([]);
  const [filters, setFilters] = useState({ document_type: "", status: "" });
  const [showCreate, setShowCreate] = useState(false);
  const [form, setForm] = useState({
    document_type: "EXPLANATION_INITIAL",
    template_version_id: "",
    management_contract_id: "",
    recipient_party_id: "",
    business_root_key: "",
    conclusion_event_id: "",
    amendment_ref: "",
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
    const firstAttempt = (ds?.attempts || [])[0];
    if (firstAttempt) {
      setEventForm((prev) => ({ ...prev, delivery_id: String(firstAttempt.id) }));
    }
    setDelivForm((prev) => ({
      ...prev,
      destination_snapshot: JSON.stringify({ party_id: inst.recipient_party_id }),
      execution_idempotency_key: `deliv-${id}-${Date.now()}`,
    }));
  };

  useEffect(() => {
    runAction(() => loadList(filters));
  }, []);

  const createInstance = () =>
    runAction(
      () =>
        call("POST", "instances", {
          document_type: form.document_type,
          template_version_id: form.template_version_id.trim()
            ? parseIntField(form.template_version_id, "template_version_id")
            : undefined,
          management_contract_id: parseIntField(form.management_contract_id, "management_contract_id"),
          recipient_party_id: parseIntField(form.recipient_party_id, "recipient_party_id"),
          business_root_key: form.business_root_key.trim(),
          ...(form.document_type.startsWith("CONCLUSION_") && form.conclusion_event_id.trim()
            ? { source_event_id: String(parseIntField(form.conclusion_event_id, "conclusion_event_id")) }
            : {}),
          ...(form.document_type.startsWith("EXPLANATION_") && form.conclusion_event_id.trim()
            ? { subject_refs: { conclusion_event_id: parseIntField(form.conclusion_event_id, "conclusion_event_id") } }
            : form.document_type.startsWith("EXPLANATION_") && form.amendment_ref.trim()
              ? { subject_refs: { amendment_ref: form.amendment_ref.trim() } }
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
          <div className="rental-controls">
            <button type="button" className="primary-btn" onClick={createInstance}>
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
              }
            >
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
              }
            >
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
                            </div>
                          ))}
                    </td>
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
                }
              >
                イベント追加
              </button>
            </div>
          </fieldset>
        </div>
      )}
    </div>
  );
}

function TemplatesView({ call, runAction }) {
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
            }
          >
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
                    {v.status === "DRAFT" && (
                      <button
                        type="button"
                        className="secondary-btn"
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
                        }
                      >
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
            }
          >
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
                        }
                      >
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
                        }
                      >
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
            }
          >
            法定基準作成
          </button>
        </div>
      </div>
    </div>
  );
}

function ConsentsView({ call, runAction }) {
  const [partyFilter, setPartyFilter] = useState("");
  const [consents, setConsents] = useState([]);
  const [blocks, setBlocks] = useState([]);
  const [withdrawChannel, setWithdrawChannel] = useState("EMAIL");
  const [consentForm, setConsentForm] = useState({
    party_id: "",
    scope_type: "ALL_STATUTORY",
    scope_types: "EXPLANATION_INITIAL",
    method_types: "EMAIL_SEND",
    record_format: "PDF",
    acquisition_channel: "WEB",
    pres_version: "v1",
    pres_presented_at: nowIsoUtc(),
    pres_channel: "WEB",
    consent_obtained_at: nowIsoUtc(),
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
    setConsents(Array.isArray(c) ? c : []);
    setBlocks(Array.isArray(b) ? b : []);
  };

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
              <th>scope</th>
              <th>methods</th>
              <th>形式</th>
              <th>状態</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {consents.length === 0 && <tr><td colSpan={7}>データがありません</td></tr>}
            {consents.map((c) => (
              <tr key={c.id}>
                <td>#{c.id}</td>
                <td>{c.party_id}</td>
                <td>{`${c.scope_type}${c.scope_types ? ` (${c.scope_types.join(",")})` : ""}`}</td>
                <td>{(c.method_types || []).join(", ")}</td>
                <td>{c.record_format}</td>
                <td><span className={pillToneForStatus(c.status)}>{c.status}</span></td>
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
                        }
                      >
                        有効化
                      </button>
                    )}
                    {c.status === "ACTIVE" && (
                      <button
                        type="button"
                        className="secondary-btn"
                        onClick={() =>
                          runAction(
                            () =>
                              call("POST", `consents/${c.id}/withdraw`, {
                                withdrawal_channel: withdrawChannel.trim() || "EMAIL",
                              }),
                            "電子承諾を撤回しました",
                            () => loadAll(partyFilter),
                          )
                        }
                      >
                        撤回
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
        <h3>電子承諾登録</h3>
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
            提示日時 (presentation.presented_at)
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
            consent_obtained_at（任意）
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
            }
          >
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
                        }
                      >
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
                        }
                      >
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
            }
          >
            ブロック登録
          </button>
        </div>
      </div>
    </div>
  );
}

function ExplanationsView({ call, runAction }) {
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
    understanding_confirmed: true,
    method_conditions: "{}",
    started_at: "",
    ended_at: "",
    materials_content_hash: "",
    materials_evidence_file_id: "",
    incomplete_reason: "",
  });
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
            understanding_confirmed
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
        <label>
          method_conditions (JSON)
          <textarea
            rows={2}
            value={explForm.method_conditions}
            onChange={(e) => setExplForm({ ...explForm, method_conditions: e.target.value })}
          />
        </label>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () =>
                  call("POST", "explanations", {
                    instance_id: parseIntField(explForm.instance_id, "instance_id"),
                    party_id: parseIntField(explForm.party_id, "party_id"),
                    ...(optIntField(explForm.delivery_id, "delivery_id") !== undefined
                      ? { delivery_id: optIntField(explForm.delivery_id, "delivery_id") }
                      : {}),
                    method: explForm.method,
                    outcome: explForm.outcome,
                    understanding_confirmed: explForm.understanding_confirmed,
                    method_conditions: parseJsonInput(explForm.method_conditions, "method_conditions"),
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
                  }),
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
                      }
                    >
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
            </tr>
          </thead>
          <tbody>
            {conclusions.length === 0 && <tr><td colSpan={7}>データがありません</td></tr>}
            {conclusions.map((ce) => (
              <tr key={ce.id}>
                <td>#{ce.id}</td>
                <td>{ce.contract_id}</td>
                <td>{ce.event_kind}</td>
                <td>{ce.fact_at}</td>
                <td>{ce.fact_precision}</td>
                <td>{ce.source}</td>
                <td>{ce.source_ref || "-"}</td>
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
            }
          >
            締結事実を登録
          </button>
        </div>
      </div>
    </div>
  );
}

function BooksView({ call, runAction, accountRole }) {
  const canConfirm = accountRole === "administrator" || accountRole === "executive";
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
            }
          >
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
            </tr>
          </thead>
          <tbody>
            {entries.length === 0 && <tr><td colSpan={6}>データがありません</td></tr>}
            {entries.map((e) => (
              <tr key={e.id}>
                <td>#{e.id}</td>
                <td><span className="pill pill-blue">{e.entry_kind}</span></td>
                <td>{`契約 ${e.management_contract_id} / オーナー ${e.owner_party_id}`}</td>
                <td>{`支店 ${e.recorded_branch_id} / FY ${e.recorded_fiscal_year}`}</td>
                <td>{`支店 ${e.origin_branch_id} / FY ${e.origin_fiscal_year}`}</td>
                <td>{e.source_event_ref}</td>
              </tr>
            ))}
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
          <button type="button" className="primary-btn" onClick={() => submitEntry()}>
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
            }
          >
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
              }
            >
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
          </div>
        )}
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
              <th>状態</th>
            </tr>
          </thead>
          <tbody>
            {gaps.length === 0 && <tr><td colSpan={5}>データがありません</td></tr>}
            {gaps.map((g) => (
              <tr key={g.id}>
                <td>#{g.id}</td>
                <td>{`支店 ${g.branch_id} / FY ${g.fiscal_year}`}</td>
                <td>{g.fact_ref}</td>
                <td>{g.gap_reason}</td>
                <td><span className={pillToneForStatus(g.disposition_status)}>{g.disposition_status}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function ReportsView({ call, runAction }) {
  const [periodQuery, setPeriodQuery] = useState({ contract_id: "", count: "3", start_date: "" });
  const [periodsResult, setPeriodsResult] = useState(null);
  const [validInstanceId, setValidInstanceId] = useState("");
  const [validResult, setValidResult] = useState(null);
  const [completeQuery, setCompleteQuery] = useState({
    contract_id: "",
    period_start: "",
    period_end: "",
  });
  const [completeResult, setCompleteResult] = useState(null);

  const checkComplete = (cid, pStart, pEnd) =>
    runAction(async () => {
      const qs = new URLSearchParams({
        contract_id: String(parseIntField(cid, "contract_id")),
        period_start: pStart,
        period_end: pEnd,
      });
      setCompleteResult(await call("GET", `criteria/report-complete?${qs.toString()}`));
    });

  return (
    <div className="rental-stack">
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
              runAction(async () => {
                const qs = new URLSearchParams({
                  count: String(parseIntField(periodQuery.count, "count")),
                });
                if (periodQuery.contract_id.trim()) {
                  qs.set("contract_id", String(parseIntField(periodQuery.contract_id, "contract_id")));
                }
                if (periodQuery.start_date) qs.set("start_date", periodQuery.start_date);
                setPeriodsResult(await call("GET", `reports/periods?${qs.toString()}`));
              })
            }
          >
            期間を表示
          </button>
        </div>
        {periodsResult && (
          <div className="table-scroll">
            <p className="muted">{`起算日: ${periodsResult.start_date}`}</p>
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
                      {periodQuery.contract_id.trim() && (
                        <button
                          type="button"
                          className="secondary-btn"
                          onClick={() => {
                            setCompleteQuery({
                              contract_id: periodQuery.contract_id,
                              period_start: p.period_start,
                              period_end: p.period_end,
                            });
                            checkComplete(periodQuery.contract_id, p.period_start, p.period_end);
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
              runAction(async () => {
                const iid = parseIntField(validInstanceId, "instance_id");
                setValidResult(await call("GET", `criteria/report-valid?instance_id=${iid}`));
              })
            }
          >
            有効判定を確認
          </button>
        </div>
        {validResult && (
          <div className="panel">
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

function ComplaintsView({ call, runAction }) {
  const [unassigned, setUnassigned] = useState({ count: 0, complaints: [] });
  const [classifyForm, setClassifyForm] = useState({
    complaint_id: "",
    statutory_class: "STATUTORY_TENANT",
    classification_note: "",
    management_contract_id: "",
    reporter_attribute: "",
    occurred_at: "",
    occurred_unknown: false,
  });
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
                onClick={() => {
                  setClassifyForm((p) => ({ ...p, complaint_id: String(c.id) }));
                  setActionForm((p) => ({ ...p, complaint_id: String(c.id) }));
                  runAction(() => loadActions(c.id));
                }}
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
        <div className="rental-fields">
          <label>
            complaint_id
            <input
              inputMode="numeric"
              value={classifyForm.complaint_id}
              onChange={(e) => setClassifyForm({ ...classifyForm, complaint_id: e.target.value })}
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
            occurred_at（任意）
            <input
              value={classifyForm.occurred_at}
              onChange={(e) => setClassifyForm({ ...classifyForm, occurred_at: e.target.value })}
            />
          </label>
          <label className="rental-check">
            <input
              type="checkbox"
              checked={classifyForm.occurred_unknown}
              onChange={(e) => setClassifyForm({ ...classifyForm, occurred_unknown: e.target.checked })}
            />
            occurred_unknown
          </label>
        </div>
        <div className="rental-controls">
          <button
            type="button"
            className="primary-btn"
            onClick={() =>
              runAction(
                () => {
                  const cid = parseIntField(classifyForm.complaint_id, "complaint_id");
                  const payload = {
                    statutory_class: classifyForm.statutory_class,
                    classification_note: classifyForm.classification_note.trim(),
                    occurred_unknown: classifyForm.occurred_unknown,
                    ...(optIntField(classifyForm.management_contract_id, "management_contract_id") !== undefined
                      ? {
                          management_contract_id: optIntField(
                            classifyForm.management_contract_id,
                            "management_contract_id",
                          ),
                        }
                      : {}),
                    ...(classifyForm.reporter_attribute.trim()
                      ? { reporter_attribute: classifyForm.reporter_attribute.trim() }
                      : {}),
                    ...(classifyForm.occurred_at.trim() && !classifyForm.occurred_unknown
                      ? { occurred_at: classifyForm.occurred_at.trim() }
                      : {}),
                  };
                  return call("POST", `complaints/${cid}/classify`, payload);
                },
                "苦情分類を登録しました",
                async (res) => {
                  setClassifyResult(res);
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
        <div className="rental-fields">
          <label>
            complaint_id
            <input
              inputMode="numeric"
              value={actionForm.complaint_id}
              onChange={(e) => setActionForm({ ...actionForm, complaint_id: e.target.value })}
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

function ReceiptsView({ call, runAction }) {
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
                      }
                    >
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
            }
          >
            回存登録
          </button>
        </div>
      </div>
    </div>
  );
}
