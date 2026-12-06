import React from "react";
import { useEffect, useState } from "react";
import { apiFetch } from "./api.js";
import { todayJst } from "./jst-date.js";

export const rentalPages = [
  ["dashboard", "ダッシュボード"],
  ["properties", "物件・部屋"],
  ["applications", "申込・契約"],
  ["rent", "家賃収納"],
  ["repairs", "修繕・苦情"],
  ["settlements", "オーナー精算"],
  ["funds", "分別管理"],
  ["g102", "基盤管理"],
  ["g103", "資金実務"],
  ["owner-portal", "オーナーマイページ"],
];

// Unbuilt modules shown as honest "in preparation" pages on the public
// sample / demo deployments only (never in the product profile).
export const sampleExtraPages = [
  ["legal-documents", "法令書類"],
  ["data-exchange", "データ連携"],
];

function ComingSoonPanel({ title, intro, items }) {
  return <div className="rental-stack">
    <div className="panel coming-soon-panel">
      <h2>{title} <span className="coming-soon-badge">準備中</span></h2>
      <p className="muted">{intro}</p>
      <table className="data-table"><tbody>
        {items.map(([name, note]) => <tr key={name}><td>{name}</td><td>{note}</td><td>準備中</td></tr>)}
      </tbody></table>
      <p className="muted">この画面の機能は現在開発中のため、操作できません。完成後に公開します。</p>
    </div>
  </div>;
}

const number = new Intl.NumberFormat("ja-JP");
const yen = new Intl.NumberFormat("ja-JP", { style: "currency", currency: "JPY" });
const percent = new Intl.NumberFormat("ja-JP", { style: "percent", maximumFractionDigits: 1 });
const pageSize = 50;

function useRentalData(apiBase, path) {
  const [result, setResult] = useState(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    apiFetch(`${apiBase}/api/rental/${path}`, { credentials: "include", signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("Rental request failed");
        return response.json();
      })
      .then((data) => {
        if (!controller.signal.aborted) setResult({ path, attempt, data });
      })
      .catch(() => {
        if (!controller.signal.aborted) setResult({ path, attempt, error: true });
      });
    return () => controller.abort();
  }, [apiBase, path, attempt]);
  return {
    ...(result?.path === path && result.attempt === attempt ? result : {}),
    retry: () => setAttempt((current) => current + 1),
  };
}

function RentalResult({ result, children }) {
  if (result.error) return <div className="panel" role="alert">
    データを取得できませんでした。
    <button className="secondary-btn" type="button" onClick={result.retry}>再試行</button>
  </div>;
  if (!result.data) return <p role="status">読み込み中…</p>;
  return children(result.data);
}

function RentalDashboard({ apiBase, onNavigate }) {
  const result = useRentalData(apiBase, "summary");
  return <RentalResult result={result}>{(data) => <div className="rental-stack">
    <p className="muted">集計月 {data.service_month.slice(0, 7)}</p>
    <div className="rental-metrics">
      <button type="button" className="secondary-btn rental-metric rental-metric-action"
        onClick={() => onNavigate("rent", "請求")}>
        <span>当月請求分未収</span>
        <strong>{yen.format(data.outstanding_amount)}</strong>
        <span>{number.format(data.outstanding_charge_count)} 件</span>
      </button>
      <button type="button" className="secondary-btn rental-metric rental-metric-action"
        onClick={() => onNavigate("rent", "入金")}>
        <span>未消込入金</span><strong>{number.format(data.unallocated_payment_count)} 件</strong>
      </button>
      <button type="button" className="secondary-btn rental-metric rental-metric-action"
        onClick={() => onNavigate("settlements")}>
        <span>精算承認待ち</span><strong>{number.format(data.pending_settlement_approval_count)} 件</strong>
      </button>
      <div className="panel rental-metric">
        <span>緊急の修繕・苦情</span>
        <button type="button" className="secondary-btn" onClick={() => onNavigate("repairs", "work-orders")}>
          修繕 {number.format(data.urgent_work_order_count)} 件
        </button>
        <button type="button" className="secondary-btn" onClick={() => onNavigate("repairs", "complaints")}>
          苦情 {number.format(data.urgent_complaint_count)} 件
        </button>
      </div>
    </div>
    <div className="rental-metrics">
      {[
        ["当月請求額", yen.format(data.billed_amount)],
        ["当月請求分消込額", yen.format(data.allocated_amount)],
        ["物件数", `${number.format(data.building_count)} 棟`],
        ["部屋数", `${number.format(data.unit_count)} 室`],
        ["入居率", percent.format(data.occupancy_rate)],
      ].map(([label, value]) => <div className="panel rental-metric" key={label}>
        <span>{label}</span><strong>{value}</strong>
        {label === "入居率" && <small>{data.occupied_unit_count} / {data.managed_unit_count} 管理戸数</small>}
      </div>)}
    </div>
  </div>}</RentalResult>;
}

export default function RentalPage({ page, apiBase, accountRole, userId, view, onNavigate, sampleMode }) {
  const title = (sampleMode ? [...rentalPages, ...sampleExtraPages] : rentalPages).find(([id]) => id === page)?.[1];
  if (!title) return null;
  return <section className="rental-page">
    <h1>{page === "dashboard" ? "管理業務ダッシュボード" : title}</h1>
    {page === "dashboard" ? <RentalDashboard apiBase={apiBase} onNavigate={onNavigate}/>
      : page === "properties" ? <RentalProperties apiBase={apiBase}/>
        : page === "applications" ? <RentalPipeline apiBase={apiBase} sampleMode={sampleMode}/>
          : page === "rent" ? <RentalRent apiBase={apiBase} initialView={view === "入金" ? view : "請求"}/>
            : page === "repairs" ? <RentalRepairs apiBase={apiBase} initialTab={view === "complaints" ? view : "work-orders"}/>
            : page === "settlements" ? <RentalSettlements apiBase={apiBase} accountRole={accountRole} userId={userId}/>
              : page === "funds" ? <RentalFunds apiBase={apiBase}/>
              : page === "g102" ? <G102Admin apiBase={apiBase} accountRole={accountRole}/>
              : page === "g103" ? <G103Admin apiBase={apiBase} accountRole={accountRole}/>
              : page === "legal-documents" ? <ComingSoonPanel title="法令書類" intro="法令で定められた書類の作成・交付・保管に対応する機能です。現在は準備中です。" items={[["重要事項説明書", "賃貸住宅管理業法第13条"], ["契約締結時書面", "賃貸住宅管理業法第14条"], ["管理業務報告書", "賃貸住宅管理業法第20条"]]} />
              : page === "data-exchange" ? <ComingSoonPanel title="データ連携" intro="外部データの取込・出力に対応する機能です。現在は準備中です。" items={[["Excel 一括取込", "物件・契約・入居者データの移行"], ["期初資金移行", "移行時点の資金残高"], ["仕訳データ出力", "弥生・勘定奉行向け"], ["データ返還エクスポート", "解約時の全データ返却"], ["操作マニュアル・ヘルプ", "導入時の案内資料"]]} />
              : accountRole === "owner" ? <OwnerPortal apiBase={apiBase}/> : null}
  </section>;
}


function G102Admin({ apiBase, accountRole }) {
  const [section, setSection] = useState("branches");
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [unitId, setUnitId] = useState("");
  const [contractId, setContractId] = useState("");
  const [versionData, setVersionData] = useState(null);
  const [branchForm, setBranchForm] = useState({ branch_code: "", branch_name: "" });
  const canWriteBranch = accountRole === "administrator" || accountRole === "executive";
  const load = async (target) => {
    setError(""); setData(null); setVersionData(null);
    const paths = {
      branches: "g102/branches",
      accounts: "g102/fund-accounts",
      destinations: "g102/remittance-destinations",
      batches: "g102/migration-batches",
    };
    try {
      let path = paths[target];
      if (target === "shares") {
        if (!unitId) { setError("部屋IDを入力してください"); return; }
        path = `g102/units/${Number(unitId)}/shares`;
      }
      if (target === "versions") {
        if (!contractId) { setError("管理契約IDを入力してください"); return; }
        // M-35: versions AND their change records (amendments) are shown
        // together; a version list alone hides why each version exists.
        const [vRes, aRes] = await Promise.all([
          apiFetch(`${apiBase}/api/rental/g102/management-contracts/${Number(contractId)}/terms-versions`, { credentials: "include" }),
          apiFetch(`${apiBase}/api/rental/g102/management-contracts/${Number(contractId)}/amendments`, { credentials: "include" }),
        ]);
        const vBody = await vRes.json().catch(() => null);
        const aBody = await aRes.json().catch(() => null);
        if (!vRes.ok) throw new Error(vBody?.detail || `HTTP ${vRes.status}`);
        if (!aRes.ok) throw new Error(aBody?.detail || `HTTP ${aRes.status}`);
        setVersionData({ versions: Array.isArray(vBody) ? vBody : [],
                         amendments: Array.isArray(aBody) ? aBody : [] });
        setData(null);
        return;
      }
      const response = await apiFetch(`${apiBase}/api/rental/${path}`, { credentials: "include" });
      const body = await response.json().catch(() => null);
      if (!response.ok) throw new Error(body?.detail || `HTTP ${response.status}`);
      setData(Array.isArray(body) ? body : body?.items || body?.batch ? [body.batch || body] : []);
      if (target === "batches" && body && !Array.isArray(body)) setData([]);
    } catch (e) { setError(String(e.message || e)); }
  };
  useEffect(() => { load(section); }, [section]);
  const createBranch = async () => {
    setError(""); setNotice("");
    try {
      const response = await apiFetch(`${apiBase}/api/rental/g102/branches`, {
        method: "POST", credentials: "include",
        headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
        body: JSON.stringify(branchForm),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) throw new Error(body?.detail || `HTTP ${response.status}`);
      setNotice(`店舗 ${body.branch_code} を登録しました`);
      setBranchForm({ branch_code: "", branch_name: "" });
      load("branches");
    } catch (e) { setError(String(e.message || e)); }
  };
  const tabs = [["branches", "店舗"], ["accounts", "資金口座"], ["destinations", "送金先"],
    ["shares", "共有持分"], ["versions", "条項バージョン・変更"], ["batches", "移行バッチ"]];
  return <div className="rental-stack">
    <p className="muted">基盤管理：店舗・資金口座・送金先・共有持分・条項バージョン・移行バッチを管理します（操作できる範囲は役割により異なります）</p>
    <div className="trend-controls">
      {tabs.map(([id, label]) => <button type="button" key={id}
        className={`secondary-btn view-tab${section === id ? " is-active" : ""}`}
        aria-pressed={section === id} onClick={() => setSection(id)}>{label}</button>)}
    </div>
    {section === "shares" && <div className="panel">
      <label>部屋ID <input value={unitId} onChange={(e) => setUnitId(e.target.value)} inputMode="numeric"/></label>
      <button type="button" className="secondary-btn" onClick={() => load("shares")}>持分を表示</button>
    </div>}
    {section === "versions" && <div className="panel">
      <label>管理契約ID <input value={contractId} onChange={(e) => setContractId(e.target.value)} inputMode="numeric"/></label>
      <button type="button" className="secondary-btn" onClick={() => load("versions")}>条項バージョンを表示</button>
    </div>}
    {section === "branches" && canWriteBranch && <div className="panel">
      <h3>店舗を登録</h3>
      <label>店舗コード <input value={branchForm.branch_code} maxLength={40}
        onChange={(e) => setBranchForm({ ...branchForm, branch_code: e.target.value })}/></label>
      <label>店舗名 <input value={branchForm.branch_name} maxLength={120}
        onChange={(e) => setBranchForm({ ...branchForm, branch_name: e.target.value })}/></label>
      <button type="button" className="primary-btn" onClick={createBranch}
        disabled={!branchForm.branch_code || !branchForm.branch_name}>登録</button>
    </div>}
    {notice && <p role="status">{notice}</p>}
    {error && <div className="panel" role="alert">{error}</div>}
    {section === "shares" && data && <div className="panel"><table className="data-table"><tbody>
      {data.length === 0 && <tr><td>データがありません</td></tr>}
      {data.map((row, i) => <tr key={row.id || i}>
        <td>{`当事者 #${row.party_id}`}</td>
        <td>{`持分 ${row.share_numerator}/${row.share_denominator}`}</td>
        <td>{`${row.valid_from} 〜 ${row.valid_to || "∞"}`}</td>
        <td>{row.acquisition_reason || ""}</td>
      </tr>)}
    </tbody></table></div>}
    {section === "versions" && versionData && <div className="panel">
      <h3>条項バージョン</h3>
      <table className="data-table"><tbody>
        {versionData.versions.length === 0 && <tr><td>データがありません</td></tr>}
        {versionData.versions.map((row) => <tr key={row.id}>
          <td>{`V${row.terms_version}`}</td>
          <td>{row.version_status || ""}</td>
          <td>{`${row.effective_from} 〜 ${row.effective_to || "∞"}`}</td>
          <td><details><summary>条項内容</summary><pre>{typeof row.terms_snapshot === "string" ? row.terms_snapshot : JSON.stringify(row.terms_snapshot, null, 2)}</pre></details></td>
        </tr>)}
      </tbody></table>
      <h3>変更記録</h3>
      <table className="data-table"><tbody>
        {versionData.amendments.length === 0 && <tr><td>データがありません</td></tr>}
        {versionData.amendments.map((row) => <tr key={row.id}>
          <td>{row.change_type || ""}</td>
          <td>{row.approval_status || ""}</td>
          <td>{row.effective_date || ""}</td>
          <td>{row.reason || ""}</td>
        </tr>)}
      </tbody></table>
    </div>}
    {section !== "shares" && section !== "versions" && data && <div className="panel"><table className="data-table"><tbody>
      {data.length === 0 && <tr><td>データがありません</td></tr>}
      {data.map((row, i) => <tr key={row.id || i}>
        <td>{row.branch_code || row.account_code || row.batch_code || `#${row.id}`}</td>
        <td>{row.branch_name || row.account_name || row.bank_account_holder || row.source_description || ""}</td>
        <td>{row.status || (row.terms_version ? `V${row.terms_version}` : "") || ""}</td>
        <td>{row.bank_account_number || row.account_type || row.migration_kind || ""}</td>
      </tr>)}
    </tbody></table></div>}
  </div>;
}

function G103Admin({ apiBase, accountRole }) {
  const [section, setSection] = useState("accounts");
  const [accounts, setAccounts] = useState([]);
  const [selected, setSelected] = useState(null);
  const [recons, setRecons] = useState([]);
  const [transfers, setTransfers] = useState([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [blockers, setBlockers] = useState([]);
  const [period, setPeriod] = useState(null);
  const [accountForm, setAccountForm] = useState({
    account_code: "", account_name: "", account_type: "OWNER_FUNDS",
    bank_code: "", branch_code: "", bank_account_type: "ORDINARY",
    bank_account_number: "", bank_account_holder: "", remitter_code: "",
  });
  const [reconForm, setReconForm] = useState({
    fund_account_id: "", period_month: "", statement_balance: "",
    statement_evidence_file_id: "",
  });
  const [transferForm, setTransferForm] = useState({
    from_account_id: "", to_account_id: "", amount: "",
    management_contract_id: "", business_ref: "", reason: "",
  });
  const [legForm, setLegForm] = useState({ leg: "OUT", funds_date: "", bank_transaction_id: "", evidence_file_id: "" });
  const canExecutive = accountRole === "administrator" || accountRole === "executive";
  const canFinance = canExecutive || accountRole === "hq_staff" || accountRole === "finance";
  const month = todayJst().slice(0, 7);
  const call = async (method, path, payload) => {
    const response = await apiFetch(`${apiBase}/api/rental/g103/${path}`, {
      method, credentials: "include",
      headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
      body: payload ? JSON.stringify(payload) : undefined,
    });
    const body = await response.json().catch(() => null);
    if (!response.ok) {
      const detail = body?.detail;
      if (detail && Array.isArray(detail.blockers)) setBlockers(detail.blockers);
      throw new Error(typeof detail === "string" ? detail : `HTTP ${response.status}`);
    }
    setBlockers([]);
    return body;
  };
  const load = async () => {
    setError("");
    try {
      const [acc, rec, tr, per] = await Promise.all([
        call("GET", "fund-accounts"),
        canFinance ? call("GET", "reconciliations") : Promise.resolve([]),
        canFinance ? call("GET", "transfers") : Promise.resolve([]),
        call("GET", `period-status?month=${month}`),
      ]);
      setAccounts(Array.isArray(acc) ? acc : []);
      setRecons(Array.isArray(rec) ? rec : []);
      setTransfers(Array.isArray(tr) ? tr : []);
      setPeriod(per);
      if (canFinance) {
        const [imp, upl, ref] = await Promise.all([
          call("GET", "bank-imports"), call("GET", "unidentified-payments"),
          call("GET", "tenant-refunds")]);
        setImports(imp.items || []); setPool(upl.items || []);
        setRefunds(ref.items || []);
        const [fee, cred, exp, ins, stl, dual] = await Promise.all([
          call("GET", "management-fees"), call("GET", "management-fee-credits"),
          call("GET", "expenses"), call("GET", "payment-instructions"),
          call("GET", "settlements"), call("GET", "settlements-obligations-pending")]);
        setFees(fee.items || []); setCredits(cred.items || []);
        setExpenses(exp.items || []); setInstructions(ins.items || []);
        setSettlements(stl.items || []); setObligPending(dual.items || []);
        const [obl, bat, exc, met, rdg] = await Promise.all([
          call("GET", "remittance-obligations"), call("GET", "remittance-batches"),
          call("GET", "remittance-results/exceptions"),
          call("GET", "utility-meters"), call("GET", "meter-readings")]);
        setObligations(obl.items || []); setBatches(bat.items || []);
        setExceptions(exc); setMeters(met.items || []); setReadings(rdg.items || []);
        setFreshness(imp.generated_at || upl.generated_at || "");
        const [txnL, planL, dispL, cutL] = await Promise.all([
          call("GET", "bank-transactions"), call("GET", "fee-plans"),
          call("GET", "management-fee-dispositions"),
          call("GET", "cutover")]);
        setTxns(txnL.items || []); setFeePlans(planL.items || planL || []);
        setDispositions(dispL.items || []); setCutoverItems(cutL.items || []);
      }
    } catch (e) { setError(String(e.message || e)); }
  };
  useEffect(() => { load(); }, []);
  const writable = !period || period.writable;
  const act = async (fn, message) => {
    setError(""); setNotice("");
    try { await fn(); setNotice(message); await load(); }
    catch (e) { setError(String(e.message || e)); }
  };
  const [imports, setImports] = useState([]);
  const [pool, setPool] = useState([]);
  const [refunds, setRefunds] = useState([]);
  const [freshness, setFreshness] = useState("");
  const [profileForm, setProfileForm] = useState({ bank_code: "", profile_name: "", encoding: "UTF-8", date_format: "%Y/%m/%d", amount_sign_rule: "IN_OUT_COLUMNS", mapping: "", format: "CSV" });
  const [uploadForm, setUploadForm] = useState({ fund_account_id: "", profile_id: "", filename: "", csv_text: "" });
  const [allocForm, setAllocForm] = useState({ payment_id: "", charge_id: "", amount: "" });
  // M-23: one request identity per allocation intent -- a network
  // retry of the same submission reuses it (server returns the
  // original allocation); editing any field starts a new intent.
  const [allocKey, setAllocKey] = useState(() => `ui-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`);
  const editAlloc = (patch) => { setAllocForm({ ...allocForm, ...patch }); setAllocKey(`ui-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`); };
  const [refundForm, setRefundForm] = useState({ source_payment_id: "", amount: "", payee: "" });
  const [fees, setFees] = useState([]);
  const [credits, setCredits] = useState([]);
  const [expenses, setExpenses] = useState([]);
  const [instructions, setInstructions] = useState([]);
  const [settlements, setSettlements] = useState([]);
  const [obligPending, setObligPending] = useState([]);
  const [obligations, setObligations] = useState([]);
  const [batches, setBatches] = useState([]);
  const [exceptions, setExceptions] = useState(null);
  const [meters, setMeters] = useState([]);
  const [readings, setReadings] = useState([]);
  // RW-6 (M-35): operation-closure state for the remaining domains.
  const [txns, setTxns] = useState([]);
  const [feePlans, setFeePlans] = useState([]);
  const [dispositions, setDispositions] = useState([]);
  const [cutoverItems, setCutoverItems] = useState([]);
  const [importDetail, setImportDetail] = useState(null);
  const [judgeForm, setJudgeForm] = useState({ decision: "REAL_TRANSACTION", note: "" });
  const [txnForm, setTxnForm] = useState({ nature_kind: "RENT_COLLECTION", fact_type: "EXPENSE_PAYMENT", fact_id: "" });
  const [candidates, setCandidates] = useState([]);
  const [payState, setPayState] = useState(null);
  const [attrForm, setAttrForm] = useState({ management_contract_id: "", reason: "画面からの更正" });
  const [feeOpForm, setFeeOpForm] = useState({ root_id: "", amount: "", account_id: "", evidence_ref: "", kind: "DIFFERENCE", disposition_type: "WRITE_OFF", reason: "" });
  const [lastRepayment, setLastRepayment] = useState(null);
  const [lastCorrection, setLastCorrection] = useState(null);
  const [expenseForm, setExpenseForm] = useState({ management_contract_id: "", description: "", amount: "", tax_amount: "", source_reference: "" });
  const [liabForm, setLiabForm] = useState({ expense_id: "", liabilities: "" });
  const [insForm, setInsForm] = useState({ instruction_code: "", payee_party_id: "", payer_fund_source: "COMPANY_FUNDS", fund_account_id: "", scheduled_date: "", lines: "" });
  const [bankResultForm, setBankResultForm] = useState({ result: "SUCCEEDED", evidence_ref: "" });
  const [refundExecForm, setRefundExecForm] = useState({ evidence_bank_transaction_id: "" });
  const [batchSel, setBatchSel] = useState([]);
  const [batchForm, setBatchForm] = useState({ transfer_date: "", bank_reference: "" });
  const [resendForm, setResendForm] = useState({ amount: "", transfer_date: "" });
  const [resultForm, setResultForm] = useState({ lines: "" });
  const [diffForm, setDiffForm] = useState({ bearer: "COMPANY", disposition_kind: "COMPANY_ABSORPTION", evidence_file_id: "", note: "" });
  const [meterForm, setMeterForm] = useState({ building_id: "", meter_type: "WATER", base_fee: "", unit_price: "", meter_code: "", unit_id: "", serial_number: "", lease_id: "", reading_date: "", previous_value: "", current_value: "", service_month: "" });
  const [cutForm, setCutForm] = useState({ state: "PREPARING", first_month: "", reason: "", contract_id: "", period_month: "" });
  const [dualView, setDualView] = useState(null);
  const [openingForm, setOpeningForm] = useState({ batch_code: "", cutoff_date: "", items: "" });
  const [openingBatch, setOpeningBatch] = useState(null);
  const [reportForm, setReportForm] = useState({ settlement_id: "", contract_id: "", year: "2026" });
  const [reportFiles, setReportFiles] = useState([]);
  const [reportView, setReportView] = useState(null);
  const [closeForm, setCloseForm] = useState({ month: "" });
  const [monthClose, setMonthClose] = useState(null);
  const [feeForm, setFeeForm] = useState({ period_month: "", management_contract_id: "" });
  const [settleForm, setSettleForm] = useState({ period_month: "", management_contract_id: "" });
  const [execForm, setExecForm] = useState({ amount: "", paid_date: "", bank_evidence_ref: "" });
  const tabs = [["accounts", "口座"], ["reconciliations", "口座照合"], ["transfers", "振替"], ["imports", "明細取込"], ["allocations", "帰属・消込"], ["refunds", "借主返還"], ["fees", "管理費"], ["expenses", "費用・支払指示"], ["settlements", "精算"], ["remittance", "送金・月締め・検針"], ["cutover", "切替・期初"], ["reports", "帳票"]];
  return <div className="rental-stack">
    <p className="muted">資金実務：実銀行口座の管理、口座照合、手動振替、性質の異なる資金の変換を行います。残高は台帳から算出した表示です。</p>
    {period && <p className="muted">対象月 {period.period}：期間状態 {({ OPEN: "未締め", PREPARED: "準備中", CLOSED: "締め済み" })[period.status] || period.status}
      {!writable && "（準備中・締め済みの月には書き込みできません。訂正は、対象月が開いている月に記帳してください）"}</p>}
    <div className="trend-controls">
      {tabs.map(([id, label]) => <button type="button" key={id}
        className={`secondary-btn view-tab${section === id ? " is-active" : ""}`}
        aria-pressed={section === id} onClick={() => setSection(id)}>{label}</button>)}
    </div>
    {notice && <p role="status">{notice}</p>}
    {error && <div className="panel" role="alert">{error}</div>}
    {blockers.length > 0 && <div className="panel" role="alert"><h3>処理できない事由</h3>
      <ul>{blockers.map((b, i) => <li key={i}>{b}</li>)}</ul></div>}
    {section === "accounts" && <div className="panel">
      <table className="data-table"><tbody>
        {accounts.length === 0 && <tr><td>データがありません</td></tr>}
        {accounts.map((row) => <tr key={row.id}>
          <td>{row.account_code}</td><td>{row.account_name}</td>
          <td>{{ OWNER_FUNDS: "オーナー資金", COMPANY_FUNDS: "自社資金" }[row.account_type] || row.account_type}</td>
          <td>{(row.capabilities || []).map((cap) => ({ CAN_COLLECT: "収納", CAN_PAYOUT: "送金", CAN_INTERNAL: "内部振替" }[cap] || cap)).join("・")}</td>
          <td>{row.is_default_collect ? "収納の既定口座 " : ""}{row.is_default_payout ? "送金の既定口座" : ""}</td>
          <td>{row.bank_account_number || ""}</td>
          <td>{{ ACTIVE: "有効", INACTIVE: "無効", SUSPENDED: "停止中", CLOSED: "閉鎖済み" }[row.status] || row.status}</td>
          <td>{typeof row.ledger_balance === "number" ? yen.format(row.ledger_balance) : ""}</td>
          <td>{`未照合 ${row.unreconciled_count ?? 0} 件`}</td>
          <td>{row.identity_duplicate_warning ? "同一口座情報の重複警告" : ""}</td>
          <td><button type="button" className="secondary-btn"
            onClick={() => act(async () => setSelected(await call("GET", `fund-accounts/${row.id}`)), "口座詳細を表示しました")}>詳細</button></td>
        </tr>)}
      </tbody></table>
      {selected && <div className="panel"><h3>{`口座詳細 ${selected.account_code}`}</h3>
        <p>{`台帳残高 ${yen.format(selected.ledger_balance || 0)}`}</p>
        <table className="data-table"><tbody>
          {(selected.balance_by_contract || []).map((g, i) => <tr key={i}>
            <td>{`契約 ${g.management_contract_id ?? "未識別"}`}</td><td>{yen.format(g.balance)}</td></tr>)}
          {(selected.balance_by_category || []).map((g, i) => <tr key={`c${i}`}>
            <td>{g.fund_category}</td><td>{yen.format(g.balance)}</td></tr>)}
        </tbody></table>
        {canExecutive && selected.status === "ACTIVE" && <div className="trend-controls">
          <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `fund-accounts/${selected.id}/set-default`, { purpose: "COLLECT" }), "収納の既定口座に指定しました")}>収納の既定口座に指定</button>
          <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `fund-accounts/${selected.id}/set-default`, { purpose: "PAYOUT" }), "送金の既定口座に指定しました")}>送金の既定口座に指定</button>
          <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `fund-accounts/${selected.id}/close`, { version: selected.version }), "口座を閉鎖しました")}>閉鎖</button>
        </div>}
      </div>}
      {canExecutive && <div className="panel"><h3>実口座を登録</h3>
        {[["account_code", "口座コード"], ["account_name", "口座名"], ["bank_code", "銀行コード"], ["branch_code", "支店コード"], ["bank_account_number", "口座番号"], ["bank_account_holder", "口座名義"], ["remitter_code", "依頼人コード"]].map(([key, label]) =>
          <label key={key}>{label} <input value={accountForm[key]}
            onChange={(e) => setAccountForm({ ...accountForm, [key]: e.target.value })}/></label>)}
        <label>口座区分 <select value={accountForm.account_type}
          onChange={(e) => setAccountForm({ ...accountForm, account_type: e.target.value })}>
          <option value="OWNER_FUNDS">オーナー資金</option><option value="COMPANY_FUNDS">自社資金</option></select></label>
        <label>預金種目 <select value={accountForm.bank_account_type}
          onChange={(e) => setAccountForm({ ...accountForm, bank_account_type: e.target.value })}>
          <option value="ORDINARY">普通</option><option value="CURRENT">当座</option></select></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "fund-accounts", {
            ...accountForm, is_simulated: false,
            capabilities: ["CAN_COLLECT", "CAN_PAYOUT", "CAN_INTERNAL"],
            remitter_code: accountForm.remitter_code || undefined,
          }), "口座を登録しました")}>登録</button>
      </div>}
    </div>}
    {section === "reconciliations" && <div className="panel">
      <table className="data-table"><tbody>
        {recons.length === 0 && <tr><td>データがありません</td></tr>}
        {recons.map((row) => <tr key={row.id}>
          <td>{`口座 ${row.fund_account_id}`}</td>
          <td>{String(row.period_month).slice(0, 7)}</td>
          <td>{`rev ${row.revision}`}</td><td>{row.status}</td>
          <td>{row.statement_balance == null ? "残高未確定" : yen.format(row.statement_balance)}</td>
          <td>{yen.format(row.ledger_balance)}</td>
          <td>{yen.format(row.difference_amount)}</td>
          <td>{row.status === "DRAFT" && canFinance && <button type="button" className="secondary-btn"
            disabled={!writable}
            onClick={() => act(() => call("POST", `reconciliations/${row.id}/confirm`, { bridge_items: [] }), "照合を確定しました")}>確定</button>}</td>
        </tr>)}
      </tbody></table>
      {canFinance && <div className="panel"><h3>照合 DRAFT を生成</h3>
        <label>口座ID <input value={reconForm.fund_account_id} inputMode="numeric"
          onChange={(e) => setReconForm({ ...reconForm, fund_account_id: e.target.value })}/></label>
        <label>対象月（YYYY-MM-01） <input value={reconForm.period_month}
          onChange={(e) => setReconForm({ ...reconForm, period_month: e.target.value })}/></label>
        <label>月末銀行残高（手動登記時のみ・証拠ファイルID必須） <input value={reconForm.statement_balance} inputMode="numeric"
          onChange={(e) => setReconForm({ ...reconForm, statement_balance: e.target.value })}/></label>
        <label>証拠ファイルID <input value={reconForm.statement_evidence_file_id} inputMode="numeric"
          onChange={(e) => setReconForm({ ...reconForm, statement_evidence_file_id: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "reconciliations/generate", {
            fund_account_id: Number(reconForm.fund_account_id),
            period_month: reconForm.period_month,
            ...(reconForm.statement_balance ? {
              statement_balance: Number(reconForm.statement_balance),
              statement_evidence_file_id: Number(reconForm.statement_evidence_file_id),
            } : {}),
          }), "照合 DRAFT を生成しました")}>生成</button>
      </div>}
    </div>}
    {section === "imports" && <div className="panel">
      <p className="muted">{`集計カットオフ（鮮度）: ${freshness}`}</p>
      <table className="data-table"><tbody>
        {imports.length === 0 && <tr><td>データがありません</td></tr>}
        {imports.map((f) => <tr key={f.id}>
          <td>{f.id}</td><td>{f.file_hash.slice(0, 8)}</td><td>{f.status}</td>
          <td>{`${f.period_from} 〜 ${f.period_to}`}</td>
          <td>{JSON.stringify(f.classification_counts || {})}</td>
          <td>{f.continuity_warning ? "残高継続性に警告" : ""}</td>
          <td><button type="button" className="secondary-btn"
              onClick={() => act(async () => setImportDetail(await call("GET", `bank-imports/${f.id}`)), "明細行を表示しました")}>行詳細</button></td>
          <td>{canFinance && f.status !== "CONFIRMED" && <>
            <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `bank-imports/${f.id}/precheck`, {}), "预检しました")}>预检</button>
            <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `bank-imports/${f.id}/reprecheck`, {}), "再解析しました（判定は新版で再実施）")}>再解析</button>
            <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `bank-imports/${f.id}/confirm`, {}), "取込を確定しました")}>確定</button>
            <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `bank-imports/${f.id}/cancel`, { reason: "画面から取消" }), "取消しました")}>取消</button></>}
          </td></tr>)}
      </tbody></table>
      {importDetail && <div className="panel"><h3>{`取込ファイル ${importDetail.id} の行判定（行ごとの手動判定・衝突処置）`}</h3>
        <table className="data-table"><tbody>
          {(importDetail.lines || []).map((l) => <tr key={l.line_id}>
            <td>{`行 ${l.row_seq}`}</td><td>{l.transaction_date || ""}</td>
            <td>{l.direction || ""}</td><td>{l.amount != null ? yen.format(l.amount) : ""}</td>
            <td>{l.counterparty_name || ""}</td><td>{l.classification || l.parse_status || ""}</td>
            <td>{l.judged_by ? `判定者 ${l.judged_by}` : "未判定"}</td>
            <td>{canFinance && l.parse_id && <span>
              <select value={judgeForm.decision} onChange={(e) => setJudgeForm({ ...judgeForm, decision: e.target.value })}>
                <option value="REAL_TRANSACTION">別取引（実在双筆）</option>
                <option value="CONFIRMED_DUPLICATE">真重複として確定</option>
                <option value="CONCLUDE_LINK">衝突を関連付けて結論</option>
                <option value="CONFIRM_NEEDS">要確認を承認</option></select>
              <input placeholder="根拠メモ（判定により必須）" value={judgeForm.note}
                onChange={(e) => setJudgeForm({ ...judgeForm, note: e.target.value })}/>
              <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", `bank-imports/parses/${l.parse_id}/judge`, { decision: judgeForm.decision, note: judgeForm.note }), "行判定を登記しました")}>判定</button></span>}
            </td></tr>)}
        </tbody></table>
        <p className="muted">ファイルの確定（入金化）は全行が終態になってから可能です。HELD 行が残る間は確定できません。</p>
      </div>}
      <div className="panel"><h3>銀行取引（分類・關聯・入金化）</h3>
        <table className="data-table"><tbody>
          {txns.length === 0 && <tr><td>取引がありません</td></tr>}
          {txns.slice(0, 30).map((t) => <tr key={t.id}>
            <td>{t.id}</td><td>{t.transaction_date}</td><td>{t.direction}</td>
            <td>{yen.format(t.amount)}</td><td>{t.counterparty_name || ""}</td>
            <td>{t.nature_kind || "未分類"}</td><td>{t.status}</td>
            <td>{canFinance && <span>
              <select value={txnForm.nature_kind} onChange={(e) => setTxnForm({ ...txnForm, nature_kind: e.target.value })}>
                <option value="RENT_COLLECTION">RENT_COLLECTION</option>
                <option value="DEPOSIT">DEPOSIT</option>
                <option value="OWNER_OTHER">OWNER_OTHER</option>
                <option value="UNIDENTIFIED">UNIDENTIFIED</option>
                <option value="UNCLASSIFIED">UNCLASSIFIED</option></select>
              <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", `bank-transactions/${t.id}/classify`, { nature_kind: txnForm.nature_kind }), "分類しました")}>分類</button>
              {t.direction === "IN" && <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", `bank-transactions/${t.id}/convert`, {}), "入金化しました")}>入金化</button>}
              {t.direction === "IN" && <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", `bank-transactions/${t.id}/isolate`, { reason: "画面から隔離" }), "隔離しました")}>隔離</button>}
              {t.direction === "OUT" && <span>
                <select value={txnForm.fact_type} onChange={(e) => setTxnForm({ ...txnForm, fact_type: e.target.value })}>
                  <option value="EXPENSE_PAYMENT">EXPENSE_PAYMENT</option>
                  <option value="TRANSFER">TRANSFER</option>
                  <option value="REMITTANCE">REMITTANCE</option>
                  <option value="FEE">FEE</option>
                  <option value="TENANT_REFUND">TENANT_REFUND</option></select>
                <input placeholder="事実ID" value={txnForm.fact_id} inputMode="numeric"
                  onChange={(e) => setTxnForm({ ...txnForm, fact_id: e.target.value })}/>
                <button type="button" className="secondary-btn" disabled={!writable}
                  onClick={() => act(() => call("POST", `bank-transactions/${t.id}/match-out`, { fact_type: txnForm.fact_type, fact_id: Number(txnForm.fact_id) }), "出金を關聯付けました")}>關聯</button></span>}
            </span>}</td></tr>)}
        </tbody></table>
      </div>
      {canFinance && <div className="panel"><h3>CSV プロファイル作成（版行不変・変更は新版）</h3>
        {["bank_code", "profile_name"].map((key) =>
          <label key={key}>{key} <input value={profileForm[key]}
            onChange={(e) => setProfileForm({ ...profileForm, [key]: e.target.value })}/></label>)}
        <label>column_mapping（JSON） <input value={profileForm.mapping}
          onChange={(e) => setProfileForm({ ...profileForm, mapping: e.target.value })}/></label>
        <label>形式（プロファイルが決める・既定 CSV） <select value={profileForm.format}
          onChange={(e) => setProfileForm({ ...profileForm, format: e.target.value })}>
          <option value="CSV">CSV</option>
          <option value="ZENGIN_FIXED">全銀固定長</option>
        </select></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "bank-csv-profiles", {
            bank_code: profileForm.bank_code, profile_name: profileForm.profile_name,
            encoding: profileForm.format === "ZENGIN_FIXED" ? "Shift_JIS" : profileForm.encoding,
            date_format: profileForm.date_format,
            amount_sign_rule: profileForm.format === "ZENGIN_FIXED" ? "ZENGIN_FIXED" : profileForm.amount_sign_rule,
            header_row_index: 0,
            column_mapping: { ...JSON.parse(profileForm.mapping || "{}"),
              ...(profileForm.format === "ZENGIN_FIXED" ? { format: "ZENGIN_FIXED" } : {}) },
          }), "プロファイルを作成しました")}>作成</button>
      </div>}
      {canFinance && <div className="panel"><h3>明細ファイルを取込</h3>
        <label>口座ID <input value={uploadForm.fund_account_id} inputMode="numeric"
          onChange={(e) => setUploadForm({ ...uploadForm, fund_account_id: e.target.value })}/></label>
        <label>プロファイルID <input value={uploadForm.profile_id} inputMode="numeric"
          onChange={(e) => setUploadForm({ ...uploadForm, profile_id: e.target.value })}/></label>
        <label>ファイル名 <input value={uploadForm.filename}
          onChange={(e) => setUploadForm({ ...uploadForm, filename: e.target.value })}/></label>
        <label>CSV 本文 <textarea value={uploadForm.csv_text} rows={6} cols={60}
          onChange={(e) => setUploadForm({ ...uploadForm, csv_text: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "bank-imports", {
            fund_account_id: Number(uploadForm.fund_account_id),
            profile_id: Number(uploadForm.profile_id),
            filename: uploadForm.filename || "statement.csv",
            content_base64: btoa(unescape(encodeURIComponent(uploadForm.csv_text))),
          }), "ファイルを取り込みました")}>取込</button>
      </div>}
    </div>}
    {section === "allocations" && <div className="panel">
      <p className="muted">{`集計カットオフ（鮮度）: ${freshness}`}</p>
      <h3>未識別プール（厳格隔離：精算資格なし・送金原資外）</h3>
      <table className="data-table"><tbody>
        {pool.length === 0 && <tr><td>未識別入金はありません</td></tr>}
        {pool.map((p) => <tr key={p.id}>
          <td>{p.payment_code}</td><td>{p.payer_name}</td>
          <td>{yen.format(p.amount)}</td>
          <td>{p.state ? `${p.state.state}（当期 ${yen.format(p.state.current_amount)}／前受 ${yen.format(p.state.advance_amount)}／未消込 ${yen.format(p.state.unallocated_amount)}）` : ""}</td>
        </tr>)}
      </tbody></table>
      {canFinance && <div className="panel"><h3>手動消込（同一検証入口・INV-11 双側上限）</h3>
        <label>入金ID <input value={allocForm.payment_id} inputMode="numeric"
          onChange={(e) => editAlloc({ payment_id: e.target.value })}/></label>
        <label>請求ID <input value={allocForm.charge_id} inputMode="numeric"
          onChange={(e) => editAlloc({ charge_id: e.target.value })}/></label>
        <label>金額 <input value={allocForm.amount} inputMode="numeric"
          onChange={(e) => editAlloc({ amount: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", `payments/${allocForm.payment_id}/allocations`, {
            charge_id: Number(allocForm.charge_id), amount: Number(allocForm.amount),
            idempotency_key: allocKey,
          }), "消込しました")}>消込</button>
        <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", `payments/${allocForm.payment_id}/allocations/auto-run`, {}), "自動消込を実行しました")}>自動消込</button>
        <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(async () => {
            const body = await call("GET", `payments/${allocForm.payment_id}/allocation-candidates`);
            setCandidates(body.candidates || []);
            const st = await call("GET", `payments/${allocForm.payment_id}/state`);
            setPayState(st);
          }, "候補と入金状態を表示しました")}>候補キュー表示</button>
      </div>}
      {payState && <div className="panel"><h3>{`入金 ${payState.payment_id} の状態: ${payState.state}`}</h3>
        <p>{`消込済 ${yen.format(payState.allocated_amount)}／前受 ${yen.format(payState.advance_amount)}／未消込 ${yen.format(payState.unallocated_amount)}`}</p>
        <p>{payState.attribution ? `現在帰属: 契約 ${payState.attribution.management_contract_id}（${payState.attribution.basis_kind}）` : "帰属なし（未識別）"}</p>
      </div>}
      {candidates.length > 0 && <div className="panel"><h3>消込候補（承認／拒否）</h3>
        <table className="data-table"><tbody>
          {candidates.map((c, i) => <tr key={i}>
            <td>{`請求 ${c.charge_id}`}</td><td>{yen.format(c.amount)}</td>
            <td>{c.basis_kind}</td><td>{c.strength || ""}</td>
            <td>{canFinance && <span>
              <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", "allocation-candidates/approve", { payment_id: Number(allocForm.payment_id), charge_id: c.charge_id, fingerprint: c.fingerprint }), "候補を承認し消込しました")}>承認</button>
              <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", "allocation-candidates/reject", { payment_id: Number(allocForm.payment_id), charge_id: c.charge_id, fingerprint: c.fingerprint }), "候補を拒否しました")}>拒否</button></span>}
            </td></tr>)}
        </tbody></table>
      </div>}
      {canFinance && <div className="panel"><h3>帰属の登記・更正（消込がある間は変更不可）</h3>
        <label>入金ID <input value={allocForm.payment_id} inputMode="numeric"
          onChange={(e) => editAlloc({ payment_id: e.target.value })}/></label>
        <label>帰属先契約ID <input value={attrForm.management_contract_id} inputMode="numeric"
          onChange={(e) => setAttrForm({ ...attrForm, management_contract_id: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", `payments/${allocForm.payment_id}/attributions`, {
            management_contract_id: Number(attrForm.management_contract_id),
            basis_kind: "MANUAL", basis_detail: { note: "画面からの帰属" },
          }), "帰属を登記しました")}>帰属</button>
        <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", `payments/${allocForm.payment_id}/attributions/clear`, { reason: attrForm.reason }), "帰属を解除しました")}>帰属解除（更正）</button>
      </div>}
      {canFinance && <div className="panel"><h3>消込の取消（更正は取消→再帰属の順序）</h3>
        <label>消込ID <input id="alloc-reverse-id" inputMode="numeric"/></label>
        <label>取消理由 <input id="alloc-reverse-reason"/></label>
        <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", `allocations/${document.getElementById("alloc-reverse-id").value}/reverse`, { reason: document.getElementById("alloc-reverse-reason").value || "画面からの取消" }), "消込を取り消しました")}>取消</button>
      </div>}
    </div>}
    {section === "fees" && <div className="panel">
      <h3>管理費（発生・内訳・過収納の義務・処置）</h3>
      {freshness && <p className="muted">{`集計カットオフ ${freshness}`}</p>}
      <table className="data-table"><tbody>
        {fees.length === 0 && <tr><td>データがありません</td></tr>}
        {fees.map((row) => <tr key={row.id}>
          <td>{`契約 ${row.management_contract_id}`}</td>
          <td>{String(row.period_month).slice(0, 7)}</td>
          <td>{row.basis_type}</td>
          <td>{`A ${yen.format(row.A)}`}</td>
          <td>{`B 残額 ${yen.format(row.B)}`}</td>
          <td>{`L ${yen.format(row.L)}`}</td>
          <td>{row.status}</td>
          <td>{canFinance && <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `management-fees/${row.id}/recalculate`, {}), "管理費を再計算しました")}>再計算</button>}</td>
        </tr>)}
      </tbody></table>
      <h3>管理費プラン版（有効化は executive）</h3>
      <table className="data-table"><tbody>
        {feePlans.length === 0 && <tr><td>プランがありません</td></tr>}
        {feePlans.map((pl) => <tr key={pl.id}>
          <td>{pl.plan_code}</td><td>{`版 ${pl.plan_version}`}</td>
          <td>{pl.calculation_basis}</td><td>{pl.status}</td>
          <td>{`${pl.effective_from} 〜 ${pl.effective_to || ""}`}</td>
          <td>{canExecutive && pl.status !== "ACTIVE" && <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `fee-plans/${pl.id}/activate`, {}), "プラン版を有効化しました")}>有効化</button>}</td>
        </tr>)}
      </tbody></table>
      {canFinance && <div className="panel"><h3>差額・更正／処置／返還（対象は上の発生行・過収納の行の ID）</h3>
        <label>発生ルートID <input value={feeOpForm.root_id} inputMode="numeric"
          onChange={(e) => setFeeOpForm({ ...feeOpForm, root_id: e.target.value })}/></label>
        <label>金額 <input value={feeOpForm.amount} inputMode="numeric"
          onChange={(e) => setFeeOpForm({ ...feeOpForm, amount: e.target.value })}/></label>
        <label>更正種別 <select value={feeOpForm.kind} onChange={(e) => setFeeOpForm({ ...feeOpForm, kind: e.target.value })}>
          <option value="DIFFERENCE">DIFFERENCE（差額）</option><option value="REVERSAL">REVERSAL（冲销）</option></select></label>
        <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(async () => {
            const b = await call("POST", "management-fee-corrections", {
              root_accrual_id: Number(feeOpForm.root_id), accrual_kind: feeOpForm.kind,
              amount: Number(feeOpForm.amount), reason: "画面からの更正",
              idempotency_key: `ui-fee-${Date.now()}` });
            setLastCorrection(b);
          }, "更正を起票しました（承認は executive）")}>更正起票</button>
        {lastCorrection && canExecutive && <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", `management-fee-corrections/${lastCorrection.id}/approve`, {}), "更正を承認しました")}>{`更正 ${lastCorrection.id} を承認`}</button>}
        <label>処置種別 <select value={feeOpForm.disposition_type} onChange={(e) => setFeeOpForm({ ...feeOpForm, disposition_type: e.target.value })}>
          <option value="WRITE_OFF">WRITE_OFF</option><option value="EXTERNAL_RECOVERY">EXTERNAL_RECOVERY</option></select></label>
        <label>証拠参照（EXTERNAL_RECOVERY 時） <input value={feeOpForm.evidence_ref}
          onChange={(e) => setFeeOpForm({ ...feeOpForm, evidence_ref: e.target.value })}/></label>
        <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "management-fee-dispositions", {
            root_accrual_id: Number(feeOpForm.root_id), disposition_type: feeOpForm.disposition_type,
            amount: Number(feeOpForm.amount), evidence_ref: feeOpForm.evidence_ref || undefined,
            reason: "画面からの処置", idempotency_key: `ui-disp-${Date.now()}`,
          }), "処置を起票しました")}>処置起票</button>
      </div>}
      <h3>終了処置（承認／取消）</h3>
      <table className="data-table"><tbody>
        {dispositions.length === 0 && <tr><td>処置がありません</td></tr>}
        {dispositions.map((d) => <tr key={d.id}>
          <td>{`root ${d.root_accrual_id}`}</td><td>{d.disposition_type}</td>
          <td>{yen.format(d.amount)}</td><td>{d.status || ""}</td>
          <td>{canExecutive && !d.approved_by && <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `management-fee-dispositions/${d.id}/approve`, {}), "処置を承認しました")}>承認</button>}
            {canExecutive && d.approved_by && <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `management-fee-dispositions/${d.id}/reverse`, { reason: "画面からの取消" }), "処置を取り消しました")}>取消</button>}</td>
        </tr>)}
      </tbody></table>
      <h3>過収納の義務</h3>
      <table className="data-table"><tbody>
        {credits.length === 0 && <tr><td>未清償の義務はありません</td></tr>}
        {credits.map((row) => <tr key={row.id}>
          <td>{`root ${row.root_accrual_id}`}</td>
          <td>{`発生 ${yen.format(row.amount)}`}</td>
          <td>{`残額 ${yen.format(row.open_amount)}`}</td>
          <td>{row.derived_status}</td>
          <td>{canFinance && row.open_amount > 0 && <span>
            <input placeholder="返還額" value={feeOpForm.amount} inputMode="numeric"
              onChange={(e) => setFeeOpForm({ ...feeOpForm, amount: e.target.value })}/>
            <select value={feeOpForm.account_id} onChange={(e) => setFeeOpForm({ ...feeOpForm, account_id: e.target.value })}>
              <option value="">口座を選択</option>
              {accounts.map((a) => <option key={a.id} value={a.id}>{a.account_code}</option>)}</select>
            <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(async () => {
                const b = await call("POST", `management-fee-credits/${row.id}/repay`, {
                  amount: Number(feeOpForm.amount), fund_account_id: Number(feeOpForm.account_id),
                  idempotency_key: `ui-repay-${Date.now()}` });
                setLastRepayment(b);
              }, "返還を発起しました（承認は executive・別人）")}>返還発起</button></span>}
          </td></tr>)}
      </tbody></table>
      {lastRepayment && <div className="panel"><h3>{`返還 ${lastRepayment.id}: ${lastRepayment.status}`}</h3>
        {canExecutive && lastRepayment.status === "INITIATED" && <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(async () => setLastRepayment(await call("POST", `management-fee-repayments/${lastRepayment.id}/approve`, {})), "返還を承認しました")}>承認（発起人以外）</button>}
        {canFinance && lastRepayment.status === "APPROVED" && <span>
          <input placeholder="銀行事実参照 banktxn:{id}" value={feeOpForm.evidence_ref}
            onChange={(e) => setFeeOpForm({ ...feeOpForm, evidence_ref: e.target.value })}/>
          <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(async () => setLastRepayment(await call("POST", `management-fee-repayments/${lastRepayment.id}/confirm`, { evidence_ref: feeOpForm.evidence_ref })), "返還実績を確認しました")}>実績確認</button></span>}
      </div>}
      {canFinance && <div className="panel"><h3>月次発生を実行</h3>
        <label>対象月（YYYY-MM-01） <input value={feeForm.period_month}
          onChange={(e) => setFeeForm({ ...feeForm, period_month: e.target.value })}/></label>
        <label>契約ID（空欄で全有効契約） <input value={feeForm.management_contract_id} inputMode="numeric"
          onChange={(e) => setFeeForm({ ...feeForm, management_contract_id: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "management-fees/generate", {
            period_month: feeForm.period_month,
            management_contract_id: feeForm.management_contract_id ? Number(feeForm.management_contract_id) : undefined,
          }), "管理費の発生バッチを実行しました（契約別結果は一覧で確認）")}>発生</button>
      </div>}
    </div>}
    {section === "expenses" && <div className="panel">
      <h3>費用・支払指示（起票・承認・実行・行状態）</h3>
      <table className="data-table"><tbody>
        {expenses.length === 0 && <tr><td>データがありません</td></tr>}
        {expenses.map((row) => <tr key={row.id}>
          <td>{row.description}</td><td>{yen.format(row.amount)}</td><td>{row.status}</td>
          <td>{(row.liabilities || []).map((l) => `C ${yen.format(l.quantities.C_confirmed)} / U ${yen.format(l.quantities.U_unfulfilled)} / Q ${yen.format(l.quantities.Q_reserved)} / D ${yen.format(l.quantities.D_advance)}`).join("・")}</td>
          <td>{canFinance && <span>
            <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `expenses/${row.id}/confirm`, {}), "費用を確定しました")}>確定</button>
            <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `expenses/${row.id}/cancel`, { reason: "画面から取消" }), "費用を取り消しました")}>取消</button>
            <button type="button" className="secondary-btn"
              onClick={() => setLiabForm({ ...liabForm, expense_id: String(row.id) })}>責任分配の対象に選択</button></span>}
          </td></tr>)}
      </tbody></table>
      {canFinance && <div className="panel"><h3>費用の起票（MANUAL）</h3>
        <label>契約ID <input value={expenseForm.management_contract_id} inputMode="numeric"
          onChange={(e) => setExpenseForm({ ...expenseForm, management_contract_id: e.target.value })}/></label>
        <label>内容 <input value={expenseForm.description}
          onChange={(e) => setExpenseForm({ ...expenseForm, description: e.target.value })}/></label>
        <label>金額 <input value={expenseForm.amount} inputMode="numeric"
          onChange={(e) => setExpenseForm({ ...expenseForm, amount: e.target.value })}/></label>
        <label>税額 <input value={expenseForm.tax_amount} inputMode="numeric"
          onChange={(e) => setExpenseForm({ ...expenseForm, tax_amount: e.target.value })}/></label>
        <label>参照元 <input value={expenseForm.source_reference}
          onChange={(e) => setExpenseForm({ ...expenseForm, source_reference: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "expenses", {
            management_contract_id: Number(expenseForm.management_contract_id),
            source_type: "MANUAL", source_reference: expenseForm.source_reference,
            description: expenseForm.description, amount: Number(expenseForm.amount),
            tax_amount: Number(expenseForm.tax_amount),
          }), "費用を起票しました")}>起票</button>
      </div>}
      {canFinance && <div className="panel"><h3>責任分配（費用行を選択してから登記）</h3>
        <label>費用ID <input value={liabForm.expense_id} inputMode="numeric"
          onChange={(e) => setLiabForm({ ...liabForm, expense_id: e.target.value })}/></label>
        <label>分配（JSON: cost_bearer_type/cost_bearer_party_id/amount の配列） <textarea value={liabForm.liabilities} rows={3} cols={60}
          onChange={(e) => setLiabForm({ ...liabForm, liabilities: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", `expenses/${liabForm.expense_id}/liabilities`, {
            liabilities: JSON.parse(liabForm.liabilities || "[]"),
          }), "責任分配を登記しました")}>分配を登記</button>
      </div>}
      <h3>支払指示</h3>
      <table className="data-table"><tbody>
        {instructions.length === 0 && <tr><td>データがありません</td></tr>}
        {instructions.map((row) => <tr key={row.id}>
          <td>{row.instruction_code}</td>
          <td>{yen.format(row.total_amount)}</td>
          <td>{row.status}</td>
          <td>{(row.lines || []).map((l) => `${l.fund_source_kind} ${yen.format(l.amount)} ${l.status}`).join("・")}</td>
          <td>
            {row.status === "DRAFT" && canFinance && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `payment-instructions/${row.id}/submit`, {}), "指示を提出しました")}>提出</button>}
            {row.status === "SUBMITTED" && canExecutive && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `payment-instructions/${row.id}/approve`, {}), "指示を承認しました")}>承認</button>}
            {(row.status === "DRAFT" || row.status === "SUBMITTED") && canFinance && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `payment-instructions/${row.id}/cancel`, { reason: "画面から取消" }), "指示を取り消しました")}>取消</button>}
            {row.status === "SUBMITTED" && canExecutive && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `payment-instructions/${row.id}/reject`, { reason: "画面から差戻し" }), "指示を差し戻しました")}>差戻し</button>}
            {(row.status === "APPROVED" || row.status === "PARTIALLY_EXECUTED") && canFinance && (row.lines || []).filter((l) => l.status === "PENDING").map((l) => <span key={`sb${l.id}`}>
              <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", `payment-instructions/${row.id}/lines/${l.id}/submit-to-bank`, {}), "銀行へ提出しました")}>銀行提出</button></span>)}
            {(row.status === "APPROVED" || row.status === "PARTIALLY_EXECUTED") && canFinance && (row.lines || []).filter((l) => l.status === "PENDING" || l.status === "PARTIALLY_EXECUTED" || l.status === "SUBMITTED_TO_BANK").map((l) => <span key={l.id}>
              <input placeholder="実行額" value={execForm.amount} inputMode="numeric"
                onChange={(e) => setExecForm({ ...execForm, amount: e.target.value })}/>
              <input placeholder="支払日" value={execForm.paid_date}
                onChange={(e) => setExecForm({ ...execForm, paid_date: e.target.value })}/>
              <input placeholder="銀行証拠 banktxn:{id}" value={execForm.bank_evidence_ref}
                onChange={(e) => setExecForm({ ...execForm, bank_evidence_ref: e.target.value })}/>
              <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", `payment-instructions/${row.id}/lines/${l.id}/execute`, {
                  amount: Number(execForm.amount), paid_date: execForm.paid_date,
                  bank_evidence_ref: execForm.bank_evidence_ref,
                }), "指示行を実行しました")}>実行</button></span>)}
          </td>
        </tr>)}
      </tbody></table>
      <p className="muted">承認前の指示には実行ボタンは表示されません（EX-12）。銀行実績が授権と乖離した場合は異常実績として別途登記します。</p>
      {canFinance && <div className="panel"><h3>銀行結果の登記（提出済み行）</h3>
        <label>結果 <select value={bankResultForm.result} onChange={(e) => setBankResultForm({ ...bankResultForm, result: e.target.value })}>
          <option value="FAILED_CONFIRMED">FAILED_CONFIRMED</option><option value="UNKNOWN">UNKNOWN</option></select></label>
        <label>銀行証拠参照 banktxn:{`{id}`} <input value={bankResultForm.evidence_ref}
          onChange={(e) => setBankResultForm({ ...bankResultForm, evidence_ref: e.target.value })}/></label>
        {instructions.filter((r) => r.status === "APPROVED" || r.status === "PARTIALLY_EXECUTED").map((row) => (row.lines || []).filter((l) => l.status === "SUBMITTED_TO_BANK").map((l) => <span key={`br${l.id}`}>
          <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `payment-instructions/${row.id}/lines/${l.id}/bank-result`, { result: bankResultForm.result, evidence_ref: bankResultForm.evidence_ref }), "銀行結果を登記しました")}>{`行 ${l.id} の結果登記`}</button></span>))}
      </div>}
      {canFinance && <div className="panel"><h3>支払指示を作成（証拠登記は実行時に銀行事実で必須）</h3>
        <label>指示コード <input value={insForm.instruction_code}
          onChange={(e) => setInsForm({ ...insForm, instruction_code: e.target.value })}/></label>
        <label>支払先関係者ID <input value={insForm.payee_party_id} inputMode="numeric"
          onChange={(e) => setInsForm({ ...insForm, payee_party_id: e.target.value })}/></label>
        <label>資金源 <select value={insForm.payer_fund_source} onChange={(e) => setInsForm({ ...insForm, payer_fund_source: e.target.value })}>
          <option value="COMPANY_FUNDS">COMPANY_FUNDS</option><option value="OWNER_DEPOSIT">OWNER_DEPOSIT</option></select></label>
        <label>口座 <select value={insForm.fund_account_id} onChange={(e) => setInsForm({ ...insForm, fund_account_id: e.target.value })}>
          <option value="">口座を選択</option>
          {accounts.map((a) => <option key={a.id} value={a.id}>{a.account_code}</option>)}</select></label>
        <label>予定日 <input value={insForm.scheduled_date}
          onChange={(e) => setInsForm({ ...insForm, scheduled_date: e.target.value })}/></label>
        <label>行（JSON: liability_id/amount/fund_source_kind/reservation_id の配列） <textarea value={insForm.lines} rows={3} cols={60}
          onChange={(e) => setInsForm({ ...insForm, lines: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "payment-instructions", {
            instruction_code: insForm.instruction_code, payee_party_id: Number(insForm.payee_party_id),
            payer_fund_source: insForm.payer_fund_source, fund_account_id: Number(insForm.fund_account_id),
            scheduled_date: insForm.scheduled_date, idempotency_key: `ui-ins-${Date.now()}`,
            lines: JSON.parse(insForm.lines || "[]"),
          }), "支払指示を作成しました")}>作成</button>
      </div>}
    </div>}
    {section === "settlements" && <div className="panel">
      <h3>精算（生成・提出・承認・確定）</h3>
      <table className="data-table"><tbody>
        {settlements.length === 0 && <tr><td>データがありません</td></tr>}
        {settlements.map((row) => <tr key={row.id}>
          <td>{row.settlement_code}</td>
          <td>{row.settlement_kind}</td>
          <td>{String(row.settlement_month).slice(0, 7)}</td>
          <td>{`payable ${yen.format(row.payable_amount)}`}</td>
          <td>{row.status}</td>
          <td>{row.remittance_obligation_pending ? "送金義務未生成（B5 以前の暫定確定分のみ・診断一覧で確認）" : ""}</td>
          <td>
            {row.status === "DRAFT" && canFinance && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `settlements/${row.id}/submit`, {}), "精算を提出しました")}>提出</button>}
            {row.status === "SUBMITTED" && (canExecutive || accountRole === "store_manager" || accountRole === "manager") && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `settlements/${row.id}/approve`, {}), "精算を承認しました")}>承認</button>}
            {row.status === "APPROVED" && canFinance && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `settlements/${row.id}/finalize`, {}), "精算を確定しました")}>確定</button>}
          </td>
        </tr>)}
      </tbody></table>
      {obligPending.length > 0 && <p className="muted">{`送金義務未生成の確定済み精算 ${obligPending.length} 件（一覧で明示する暫定口径）`}</p>}
      {canFinance && <div className="panel"><h3>精算ドラフトを生成</h3>
        <label>契約ID <input value={settleForm.management_contract_id} inputMode="numeric"
          onChange={(e) => setSettleForm({ ...settleForm, management_contract_id: e.target.value })}/></label>
        <label>対象月（YYYY-MM-01） <input value={settleForm.period_month}
          onChange={(e) => setSettleForm({ ...settleForm, period_month: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "settlements/generate", {
            management_contract_id: Number(settleForm.management_contract_id),
            period_month: settleForm.period_month,
          }), "精算ドラフトを生成しました")}>生成</button>
      </div>}
    </div>}
    {section === "remittance" && <div className="panel">
      <h3>送金義務（§8：三次元モデルで履行を派生）</h3>
      <table className="data-table"><tbody>
        {obligations.length === 0 && <tr><td>データがありません</td></tr>}
        {obligations.map((row) => <tr key={row.id}>
          <td>{canFinance && <input type="checkbox" checked={batchSel.includes(row.id)}
            onChange={(e) => setBatchSel(e.target.checked ? [...batchSel, row.id] : batchSel.filter((x) => x !== row.id))}/>}{`義務 ${row.id}`}</td><td>{`精算 ${row.settlement_id}`}</td>
          <td>{yen.format(row.amount)}</td><td>{row.status}</td>
          <td>{row.dimensions ? `履行 ${yen.format(row.dimensions.fulfilled)}／未確定 ${yen.format(row.dimensions.held_unknown)}／差額 ${yen.format(row.dimensions.difference_open)}／再送可能 ${yen.format(row.dimensions.executable_remaining)}` : ""}</td>
          <td>{canFinance && (row.status === "OPEN" || row.status === "FAILED") && <span>
            <input placeholder="再送額" value={resendForm.amount} inputMode="numeric"
              onChange={(e) => setResendForm({ ...resendForm, amount: e.target.value })}/>
            <input placeholder="振込日" value={resendForm.transfer_date}
              onChange={(e) => setResendForm({ ...resendForm, transfer_date: e.target.value })}/>
            <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `remittance-obligations/${row.id}/resend`, { amount: Number(resendForm.amount), transfer_date: resendForm.transfer_date }), "再送 attempt を生成しました")}>合法再送</button></span>}
          </td></tr>)}
      </tbody></table>
      {canFinance && <div className="panel"><h3>送金批次を生成（選択した義務から）</h3>
        <label>送金口座 <select value={batchForm.fund_account_id || ""} onChange={(e) => setBatchForm({ ...batchForm, fund_account_id: e.target.value })}>
          <option value="">口座を選択</option>
          {accounts.map((a) => <option key={a.id} value={a.id}>{a.account_code}</option>)}</select></label>
        <label>振込日 <input value={batchForm.transfer_date}
          onChange={(e) => setBatchForm({ ...batchForm, transfer_date: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable || batchSel.length === 0}
          onClick={() => act(() => call("POST", "remittance-batches/draft", {
            fund_account_id: Number(batchForm.fund_account_id),
            transfer_date: batchForm.transfer_date, obligation_ids: batchSel,
          }), "批次ドラフトを生成しました")}>{`ドラフト生成（${batchSel.length} 件選択）`}</button>
      </div>}
      <h3>送金批次（総合振込）</h3>
      <table className="data-table"><tbody>
        {batches.length === 0 && <tr><td>データがありません</td></tr>}
        {batches.map((row) => <tr key={row.id}>
          <td>{row.batch_code || `批次 ${row.id}`}</td>
          <td>{yen.format(row.total_amount)}</td><td>{`${row.row_count} 件`}</td>
          <td>{row.batch_status || ""}</td>
          <td>{row.exposed_at ? "交付済み" : ""}</td>
          <td><span>
            {canExecutive && row.batch_status === "DRAFT" && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `remittance-batches/${row.id}/approve`, {}), "批次を承認しました")}>承認</button>}
            {canFinance && row.batch_status === "APPROVED" && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `remittance-batches/${row.id}/generate-file`, {}), "総合振込ファイルを生成しました")}>ファイル生成</button>}
            {canFinance && row.file_id && <button type="button" className="secondary-btn"
              onClick={() => act(async () => {
                const dl = await call("GET", `remittance-batches/${row.id}/file`);
                const bin = atob(dl.content_base64); const bytes = new Uint8Array(bin.length);
                for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
                const url = URL.createObjectURL(new Blob([bytes]));
                const a = document.createElement("a"); a.href = url;
                a.download = dl.filename || `batch-${row.id}.txt`; a.click();
                URL.revokeObjectURL(url);
              }, "ファイルを交付（ダウンロード）しました。暴露が記録されます")}>交付・ダウンロード</button>}
            {canFinance && (row.batch_status === "GENERATED" || row.batch_status === "APPROVED") && <span>
              <input placeholder="銀行参照" value={batchForm.bank_reference}
                onChange={(e) => setBatchForm({ ...batchForm, bank_reference: e.target.value })}/>
              <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", `remittance-batches/${row.id}/submit`, { bank_reference: batchForm.bank_reference }), "提出を登記しました")}>提出登記</button></span>}
            {canFinance && row.batch_status !== "SUBMITTED" && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `remittance-batches/${row.id}/cancel`, { reason: "画面から取消" }), "批次を取り消しました")}>取消</button>}
          </span></td></tr>)}
      </tbody></table>
      {canFinance && <div className="panel"><h3>結果ファイル取込</h3>
        <label>結果行（JSON 配列: attempt_id/result/actual_amount/debit_confirmed/bank_value_date） <textarea value={resultForm.lines} rows={4} cols={70}
          onChange={(e) => setResultForm({ lines: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "remittance-results/import", {
            evidence_type: "BANK_RESULT_FILE", lines: JSON.parse(resultForm.lines || "[]"),
          }), "結果を取り込みました")}>取込</button>
      </div>}
      {exceptions && (exceptions.open_differences || []).length > 0 && <div className="panel"><h3>未処置差額（処置＝負担者決定＋証拠）</h3>
        <label>負担者 <input value={diffForm.bearer} onChange={(e) => setDiffForm({ ...diffForm, bearer: e.target.value })}/></label>
        <label>処置種別 <select value={diffForm.disposition_kind} onChange={(e) => setDiffForm({ ...diffForm, disposition_kind: e.target.value })}>
          <option value="COMPANY_ABSORPTION">COMPANY_ABSORPTION</option>
          <option value="BANK_FEE_WAIVER">BANK_FEE_WAIVER</option>
          <option value="OWNER_WAIVER">OWNER_WAIVER</option>
          <option value="SUPPLEMENTARY_SETTLEMENT">SUPPLEMENTARY_SETTLEMENT</option></select></label>
        <label>証拠ファイルID <input value={diffForm.evidence_file_id} inputMode="numeric"
          onChange={(e) => setDiffForm({ ...diffForm, evidence_file_id: e.target.value })}/></label>
        <table className="data-table"><tbody>
          {(exceptions.open_differences || []).map((d) => <tr key={d.id}>
            <td>{`差額 ${d.id}`}</td><td>{`義務 ${d.obligation_id}`}</td>
            <td>{yen.format(d.amount)}</td><td>{d.kind}</td>
            <td>{canExecutive && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `remittance-differences/${d.id}/resolve`, {
                bearer: diffForm.bearer, disposition_kind: diffForm.disposition_kind,
                evidence_file_id: diffForm.evidence_file_id ? Number(diffForm.evidence_file_id) : undefined,
                note: "画面からの処置",
              }), "差額を処置しました")}>処置確定</button>}</td></tr>)}
        </tbody></table>
      </div>}
      {exceptions && <p className="muted">{`照合異常キュー：結果不明 ${(exceptions.unknown_attempts || []).length} 件／未処置差額 ${(exceptions.open_differences || []).length} 件（自動再送はしません）`}</p>}
      <h3>月締め</h3>
      <label>対象月（YYYY-MM） <input value={closeForm.month}
        onChange={(e) => setCloseForm({ month: e.target.value })}/></label>
      <div className="trend-controls">
        <button type="button" className="secondary-btn"
          onClick={() => act(async () => setMonthClose(await call("GET", `month-closes/${closeForm.month}`)), "月締め状態を表示しました")}>状態</button>
        {canFinance && <button type="button" className="secondary-btn"
          onClick={() => act(() => call("POST", `month-closes/${closeForm.month}/prepare`, {}), "締め準備をしました")}>締め準備</button>}
        {canFinance && <button type="button" className="secondary-btn"
          onClick={() => act(() => call("POST", `month-closes/${closeForm.month}/cancel-prepare`, { reason: "画面からの取消" }), "準備を取り消し、元の状態に戻しました")}>準備を取消</button>}
        {canExecutive && <button type="button" className="secondary-btn"
          onClick={() => act(() => call("POST", `month-closes/${closeForm.month}/close`, {}), "月を締めました")}>月を締める</button>}
      </div>
      {monthClose && <p>{`状態 ${({ OPEN: "未締め", PREPARED: "準備済み", CLOSED: "締め済み" })[monthClose.status] || monthClose.status}（元の期間状態：${({ OPEN: "未締め", PREPARED: "準備済み", CLOSED: "締め済み" })[monthClose.origin_period_status] || monthClose.origin_period_status || "—"}）`}</p>}
      <h3>検針</h3>
      <table className="data-table"><tbody>
        {meters.length === 0 && <tr><td>メーターがありません</td></tr>}
        {meters.map((row) => <tr key={row.id}>
          <td>{row.meter_code}</td><td>{row.meter_type}</td><td>{`部屋 ${row.unit_id}`}</td><td>{row.status}</td>
        </tr>)}
      </tbody></table>
      <table className="data-table"><tbody>
        {readings.map((row) => <tr key={row.id}>
          <td>{`検針 ${row.id}`}</td><td>{String(row.service_month).slice(0, 7)}</td>
          <td>{`${row.previous_value} → ${row.current_value}`}</td>
          <td>{`使用量 ${row.usage_amount}`}</td><td>{row.status}</td>
          <td>{row.charge_amount != null ? yen.format(row.charge_amount) : ""}</td>
          <td>{canFinance && <span>
            {row.status === "DRAFT" && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `meter-readings/${row.id}/confirm`, {}), "検針を確定しました")}>確定</button>}
            {row.status === "DRAFT" && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `meter-readings/${row.id}/edit`, { current_value: Number(meterForm.current_value) }), "検針値を更正しました")}>更正</button>}
            {row.status !== "DRAFT" && <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `meter-readings/${row.id}/revise`, { current_value: Number(meterForm.current_value) }), "新 revision を作成しました")}>訂正（新版）</button>}
          </span>}</td></tr>)}
      </tbody></table>
      {canFinance && <div className="panel"><h3>料金プラン・メーター・検針の登記と月次請求生成</h3>
        <label>建物ID <input value={meterForm.building_id} inputMode="numeric"
          onChange={(e) => setMeterForm({ ...meterForm, building_id: e.target.value })}/></label>
        <label>種別 <input value={meterForm.meter_type}
          onChange={(e) => setMeterForm({ ...meterForm, meter_type: e.target.value })}/></label>
        <label>基本料 <input value={meterForm.base_fee} inputMode="numeric"
          onChange={(e) => setMeterForm({ ...meterForm, base_fee: e.target.value })}/></label>
        <label>単価 <input value={meterForm.unit_price} inputMode="numeric"
          onChange={(e) => setMeterForm({ ...meterForm, unit_price: e.target.value })}/></label>
        <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "utility-tariff-plans", {
            building_id: meterForm.building_id ? Number(meterForm.building_id) : undefined, meter_type: meterForm.meter_type,
            basic_fee_amount: Number(meterForm.base_fee), unit_price: meterForm.unit_price,
            rounding_rule: "FLOOR", effective_from: "2026-01-01",
          }), "料金プランを作成しました")}>料金プラン作成</button>
        <label>メーターコード <input value={meterForm.meter_code}
          onChange={(e) => setMeterForm({ ...meterForm, meter_code: e.target.value })}/></label>
        <label>部屋ID <input value={meterForm.unit_id} inputMode="numeric"
          onChange={(e) => setMeterForm({ ...meterForm, unit_id: e.target.value })}/></label>
        <label>製造番号 <input value={meterForm.serial_number}
          onChange={(e) => setMeterForm({ ...meterForm, serial_number: e.target.value })}/></label>
        <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "utility-meters", {
            meter_code: meterForm.meter_code, unit_id: Number(meterForm.unit_id),
            meter_type: meterForm.meter_type, serial_number: meterForm.serial_number || undefined,
            installed_from: "2026-01-01",
          }), "メーターを登記しました")}>メーター登記</button>
        <label>メーター <select value={meterForm.meter_id || ""} onChange={(e) => setMeterForm({ ...meterForm, meter_id: e.target.value })}>
          <option value="">メーターを選択</option>
          {meters.map((m) => <option key={m.id} value={m.id}>{m.meter_code}</option>)}</select></label>
        <label>賃貸借ID <input value={meterForm.lease_id} inputMode="numeric"
          onChange={(e) => setMeterForm({ ...meterForm, lease_id: e.target.value })}/></label>
        <label>検針日 <input value={meterForm.reading_date}
          onChange={(e) => setMeterForm({ ...meterForm, reading_date: e.target.value })}/></label>
        <label>前回値 <input value={meterForm.previous_value} inputMode="numeric"
          onChange={(e) => setMeterForm({ ...meterForm, previous_value: e.target.value })}/></label>
        <label>今回値 <input value={meterForm.current_value} inputMode="numeric"
          onChange={(e) => setMeterForm({ ...meterForm, current_value: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "meter-readings", {
            meter_id: Number(meterForm.meter_id), lease_id: Number(meterForm.lease_id),
            reading_date: meterForm.reading_date, service_month: meterForm.service_month,
            previous_value: Number(meterForm.previous_value),
            current_value: Number(meterForm.current_value),
            idempotency_key: `ui-meter-${Date.now()}`,
          }), "検針を登記しました")}>検針登記</button>
        <label>対象月（YYYY-MM-01） <input value={meterForm.service_month}
          onChange={(e) => setMeterForm({ ...meterForm, service_month: e.target.value })}/></label>
        <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "utility/finalize-month", {
            unit_id: Number(meterForm.unit_id), meter_type: meterForm.meter_type,
            service_month: meterForm.service_month,
          }), "月次請求を生成しました")}>請求生成（月次確定）</button>
      </div>}
    </div>}
    {section === "refunds" && <div className="panel">
      <p className="muted">{`集計カットオフ（鮮度）: ${freshness}`}</p>
      <table className="data-table"><tbody>
        {refunds.length === 0 && <tr><td>返還登記はありません</td></tr>}
        {refunds.map((r) => <tr key={r.id}>
          <td>{r.id}</td><td>{`入金 ${r.source_payment_id}`}</td>
          <td>{yen.format(r.amount)}</td><td>{r.status}</td>
          <td>{r.evidence_ref || ""}</td>
          <td>{r.approved_by ? `承認者 ${r.approved_by}` : ""}</td>
          <td>{canExecutive && r.status === "DRAFT" && <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `tenant-refunds/${r.id}/approve`, {}), "返還を承認しました")}>承認</button>}
            {canFinance && r.status === "APPROVED" && <span>
            <input placeholder="証拠銀行取引ID" value={refundExecForm.evidence_bank_transaction_id} inputMode="numeric"
              onChange={(e) => setRefundExecForm({ evidence_bank_transaction_id: e.target.value })}/>
            <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `tenant-refunds/${r.id}/execute`, { evidence_bank_transaction_id: Number(refundExecForm.evidence_bank_transaction_id) }), "返還を実行し証拠を登記しました")}>実行（証拠登記）</button></span>}
            {canFinance && (r.status === "DRAFT" || r.status === "APPROVED") && <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `tenant-refunds/${r.id}/cancel`, { reason: "画面から取消" }), "返還登記を取消しました")}>取消</button>}</td>
        </tr>)}
      </tbody></table>
      {canFinance && <div className="panel"><h3>借主返還の起票（DRAFT・承認は executive 本人が別途実行）</h3>
        <label>入金ID <input value={refundForm.source_payment_id} inputMode="numeric"
          onChange={(e) => setRefundForm({ ...refundForm, source_payment_id: e.target.value })}/></label>
        <label>金額 <input value={refundForm.amount} inputMode="numeric"
          onChange={(e) => setRefundForm({ ...refundForm, amount: e.target.value })}/></label>
        <label>返還先名義 <input value={refundForm.payee}
          onChange={(e) => setRefundForm({ ...refundForm, payee: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "tenant-refunds", {
            source_payment_id: Number(refundForm.source_payment_id),
            amount: Number(refundForm.amount),
            payee_snapshot: { name: refundForm.payee },
          }), "返還の起票（DRAFT）を作成しました")}>起票</button>
      </div>}
    </div>}
    {section === "transfers" && <div className="panel">
      <table className="data-table"><tbody>
        {transfers.length === 0 && <tr><td>データがありません</td></tr>}
        {transfers.map((row) => <tr key={row.id}>
          <td>{row.instruction_code}</td>
          <td>{`${row.from_account_id} → ${row.to_account_id}`}</td>
          <td>{yen.format(row.amount)}</td>
          <td>{row.cross_nature ? "性質変更" : "同性質"}</td>
          <td>{row.status}</td>
          <td>{row.business_ref || ""}</td>
          <td>{canExecutive && row.cross_nature && row.status === "INSTRUCTED" &&
            <button type="button" className="secondary-btn" disabled={!writable}
              onClick={() => act(() => call("POST", `transfers/${row.id}/confirm`, {}), "性質変更振替を承認しました")}>性質変更確認</button>}
          {canFinance && (row.status === "INSTRUCTED" || row.status === "CONFIRMED" || row.status === "IN_TRANSIT") &&
            <span>
              <select value={legForm.leg} onChange={(e) => setLegForm({ ...legForm, leg: e.target.value })}>
                <option value="OUT">OUT腿</option><option value="IN">IN腿</option></select>
              <input placeholder="資金日" value={legForm.funds_date}
                onChange={(e) => setLegForm({ ...legForm, funds_date: e.target.value })}/>
              <input placeholder="銀行取引ID" value={legForm.bank_transaction_id} inputMode="numeric"
                onChange={(e) => setLegForm({ ...legForm, bank_transaction_id: e.target.value })}/>
              <input placeholder="証拠ファイルID" value={legForm.evidence_file_id} inputMode="numeric"
                onChange={(e) => setLegForm({ ...legForm, evidence_file_id: e.target.value })}/>
              <button type="button" className="secondary-btn" disabled={!writable}
                onClick={() => act(() => call("POST", `transfers/${row.id}/legs`, {
                  leg: legForm.leg, funds_date: legForm.funds_date,
                  ...(legForm.bank_transaction_id ? { bank_transaction_id: Number(legForm.bank_transaction_id) } : {}),
                  ...(legForm.evidence_file_id ? { evidence_file_id: Number(legForm.evidence_file_id) } : {}),
                }), "発生を登記しました")}>発生登記</button>
            </span>}</td>
        </tr>)}
      </tbody></table>
      {canFinance && <div className="panel"><h3>振替指示を起票（仕訳は生成されません）</h3>
        <label>出口座ID <input value={transferForm.from_account_id} inputMode="numeric"
          onChange={(e) => setTransferForm({ ...transferForm, from_account_id: e.target.value })}/></label>
        <label>入口座ID <input value={transferForm.to_account_id} inputMode="numeric"
          onChange={(e) => setTransferForm({ ...transferForm, to_account_id: e.target.value })}/></label>
        <label>金額 <input value={transferForm.amount} inputMode="numeric"
          onChange={(e) => setTransferForm({ ...transferForm, amount: e.target.value })}/></label>
        <label>契約ID（同性質時必須） <input value={transferForm.management_contract_id} inputMode="numeric"
          onChange={(e) => setTransferForm({ ...transferForm, management_contract_id: e.target.value })}/></label>
        <label>業務事実（性質変更時は必須。形式：SETTLEMENT:精算ID） <input value={transferForm.business_ref}
          onChange={(e) => setTransferForm({ ...transferForm, business_ref: e.target.value })}/></label>
        <label>事由 <input value={transferForm.reason}
          onChange={(e) => setTransferForm({ ...transferForm, reason: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "transfers", {
            from_account_id: Number(transferForm.from_account_id),
            to_account_id: Number(transferForm.to_account_id),
            amount: Number(transferForm.amount),
            ...(transferForm.management_contract_id ? { management_contract_id: Number(transferForm.management_contract_id) } : {}),
            ...(transferForm.business_ref ? { business_ref: transferForm.business_ref } : {}),
            reason: transferForm.reason,
            idempotency_key: `ui-${Date.now()}`,
          }), "振替指示を起票しました")}>起票</button>
      </div>}
    </div>}
    {section === "cutover" && <div className="panel">
      <h3>領域別切替（状態遷移・二重計算防止）</h3>
      <table className="data-table"><tbody>
        {cutoverItems.map((c) => <tr key={c.domain}>
          <td>{c.domain}</td><td>{c.state}</td><td>{c.first_month || ""}</td></tr>)}
      </tbody></table>
      {canExecutive && <div className="panel"><h3>状態遷移（有効化は双算照合が解消してから）</h3>
        <label>対象状態 <select value={cutForm.state} onChange={(e) => setCutForm({ ...cutForm, state: e.target.value })}>
          <option value="PREPARING">PREPARING</option><option value="READY">READY</option>
          <option value="ACTIVATED">ACTIVATED</option><option value="FAILED">FAILED</option></select></label>
        <label>切替首月 <input value={cutForm.first_month}
          onChange={(e) => setCutForm({ ...cutForm, first_month: e.target.value })}/></label>
        <label>理由 <input value={cutForm.reason}
          onChange={(e) => setCutForm({ ...cutForm, reason: e.target.value })}/></label>
        <label>契约ID（契约単位の照合時） <input value={cutForm.contract_id} inputMode="numeric"
          onChange={(e) => setCutForm({ ...cutForm, contract_id: e.target.value })}/></label>
        <label>対象月 <input value={cutForm.period_month}
          onChange={(e) => setCutForm({ ...cutForm, period_month: e.target.value })}/></label>
        {cutoverItems.map((c) => <button key={c.domain} type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", `cutover/${c.domain}/state`, {
            state: cutForm.state, first_month: cutForm.first_month || undefined,
            reason: cutForm.reason || undefined,
            management_contract_id: cutForm.contract_id ? Number(cutForm.contract_id) : undefined,
            period_month: cutForm.period_month || undefined,
          }), `${c.domain} を ${cutForm.state} へ遷移しました`)}>{`${c.domain} に適用`}</button>)}
        <button type="button" className="secondary-btn"
          onClick={() => act(async () => setDualView(await call("GET", `settlements-dual-check?management_contract_id=${cutForm.contract_id}&period_month=${cutForm.period_month}`)), "双算照合を表示しました")}>双算照合を表示</button>
        {dualView && <p>{`新モデル payable ${yen.format(dualView.new_model.payable)}／旧直算 ${dualView.legacy_f03 ? yen.format(dualView.legacy_f03.payable) : "取得不可"}／差異 ${dualView.difference != null ? yen.format(dualView.difference) : "—"}／一致 ${dualView.match ? "はい" : "いいえ（有効化は阻断されます）"}`}</p>}
      </div>}
      <h3>期初導入（登記→検証→別人確認で原子過帳）</h3>
      {canFinance && <div className="panel">
        <label>批次コード <input value={openingForm.batch_code}
          onChange={(e) => setOpeningForm({ ...openingForm, batch_code: e.target.value })}/></label>
        <label>カットオフ日 <input value={openingForm.cutoff_date}
          onChange={(e) => setOpeningForm({ ...openingForm, cutoff_date: e.target.value })}/></label>
        <label>項目（JSON 配列: source_identity_key/object_category/amount/…） <textarea value={openingForm.items} rows={4} cols={70}
          onChange={(e) => setOpeningForm({ ...openingForm, items: e.target.value })}/></label>
        <button type="button" className="primary-btn" disabled={!writable}
          onClick={() => act(async () => {
            const items = JSON.parse(openingForm.items || "[]");
            const b = await call("POST", "opening-imports", {
              batch_code: openingForm.batch_code, cutoff_date: openingForm.cutoff_date,
              items, control_totals: { count: items.length, amount: items.reduce((a, i) => a + Number(i.amount || 0), 0) },
            });
            setOpeningBatch(b);
          }, "期初批次を登記しました（DRAFT）")}>登記</button>
        {openingBatch && openingBatch.batch_id && <span>
          <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `opening-imports/${openingBatch.batch_id}/validate`, {}), "全量検証しました")}>検証</button>
          {canExecutive && <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `opening-imports/${openingBatch.batch_id}/confirm`, {}), "確認し原子過帳しました（登記者本人は確認不可）")}>確認・過帳</button>}
          <button type="button" className="secondary-btn" disabled={!writable}
            onClick={() => act(() => call("POST", `opening-imports/${openingBatch.batch_id}/corrections`, { source_identity_key: (JSON.parse(openingForm.items || "[]")[0] || {}).source_identity_key, reason: "画面からの更正" }), "更正行を登記しました")}>更正登記（POSTED 後・先頭項目の根）</button>
        </span>}
        <p className="muted">検証で阻断された批次は DRAFT のまま残り、阻断事由は上の阻断事由欄に表示されます（部分過帳はしません）。</p>
      </div>}
    </div>}
    {section === "reports" && <div className="panel">
      <h3>帳票（生成・閲覧・ダウンロード・版本履歴）</h3>
      <label>精算ID <input value={reportForm.settlement_id} inputMode="numeric"
        onChange={(e) => setReportForm({ ...reportForm, settlement_id: e.target.value })}/></label>
      <label>契約ID <input value={reportForm.contract_id} inputMode="numeric"
        onChange={(e) => setReportForm({ ...reportForm, contract_id: e.target.value })}/></label>
      <label>年度 <input value={reportForm.year} inputMode="numeric"
        onChange={(e) => setReportForm({ ...reportForm, year: e.target.value })}/></label>
      <div className="trend-controls">
        {canFinance && <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "reports/remittance-statement/generate", { settlement_id: Number(reportForm.settlement_id) }), "送金明細書 PDF を生成しました")}>明細書 PDF 生成</button>}
        {canFinance && <button type="button" className="secondary-btn" disabled={!writable}
          onClick={() => act(() => call("POST", "reports/annual-summary/generate", { management_contract_id: Number(reportForm.contract_id), year: Number(reportForm.year) }), "年間収支一覧 PDF を生成しました")}>年報 PDF 生成</button>}
        <button type="button" className="secondary-btn"
          onClick={() => act(async () => setReportView(await call("GET", `reports/remittance-statement?settlement_id=${reportForm.settlement_id}`)), "明細書を表示しました")}>明細書を表示</button>
        <button type="button" className="secondary-btn"
          onClick={() => act(async () => {
            const files = await call("GET", `reports/files?entity_type=SETTLEMENT&entity_id=${reportForm.settlement_id}`);
            setReportFiles(files.items || []);
          }, "版本履歴を表示しました")}>版本履歴（精算）</button>
        <button type="button" className="secondary-btn"
          onClick={() => act(async () => {
            const files = await call("GET", `reports/files?entity_type=MANAGEMENT_CONTRACT&entity_id=${reportForm.contract_id}`);
            setReportFiles(files.items || []);
          }, "版本履歴を表示しました")}>版本履歴（契約）</button>
        {reportView && <button type="button" className="secondary-btn"
          onClick={() => {
            const blob = new Blob([JSON.stringify(reportView, null, 2)], { type: "application/json" });
            const url = URL.createObjectURL(blob);
            const a = document.createElement("a"); a.href = url;
            a.download = `remittance-statement-${reportForm.settlement_id}.json`; a.click();
            URL.revokeObjectURL(url);
          }}>表示中帳票をダウンロード</button>}
      </div>
      {reportView && <pre style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(reportView.facts || reportView, null, 2)}</pre>}
      <table className="data-table"><tbody>
        {reportFiles.map((f) => <tr key={f.file_id}>
          <td>{`ファイル ${f.file_id}`}</td><td>{f.original_name}</td>
          <td>{String(f.sha256 || "").slice(0, 12)}</td><td>{f.created_at}</td></tr>)}
      </tbody></table>
      <p className="muted">再生成は既存ファイルを置き換えず、新しい版本として履歴に積みます。</p>
    </div>}
  </div>;
}

const statuses = {
  ACTIVE: "有効", INACTIVE: "無効", DRAFT: "下書き", RETIRED: "廃止", ENDED: "終了", CANCELLED: "取消",
  VACANT: "空室", APPLYING: "申込中", CONTRACTING: "契約手続中", OCCUPIED: "入居中",
  TERMINATION_PENDING: "解約予定", MANAGED: "管理中", UNMANAGED: "管理対象外",
  RECEIVED: "受付", SCREENING: "審査中", APPROVED: "承認", CONTRACTED: "契約作成済み",
  REJECTED: "却下", WITHDRAWN: "取下げ", SIGNED: "署名記録済み", PENDING: "未確定",
  NOT_STARTED_SAMPLE: "未着手（サンプル）", IN_PROGRESS_SAMPLE: "手続き中（サンプル）",
  RECORDED_SAMPLE: "記録済み（サンプル）", CASH_COLLECTED: "実収納基準",
  FLOOR: "切捨て", ACTUAL_DAYS_FLOOR: "当月の実日数・円未満切捨て",
  OWN_SALE: "自社売買", OTHER_PURCHASE: "他社購入", INHERITANCE: "相続",
  MANAGEMENT_TRANSFER: "管理移管", OTHER: "その他", COMPANY: "管理会社", OWNER: "オーナー",
  individual: "個人", company: "法人", STANDARD: "普通借家", FIXED_TERM: "定期借家",
  APARTMENT: "共同住宅", HOUSE: "戸建て", SAMPLE: "サンプル受付",
  RENT: "家賃", COMMON_FEE: "共益費", KEY_MONEY: "礼金", DEPOSIT: "敷金",
  RENEWAL: "更新料", RENEWAL_ADMIN: "更新事務手数料", BROKERAGE: "仲介手数料",
  MANAGEMENT: "管理料", REPAIR: "修繕費",
  ESTIMATED: "見積済み", ARRANGED: "手配済み", COMPLETED: "作業完了", INSPECTED: "検収済み",
  COST_CONFIRMED: "費用確定", CLOSED: "終了", OPEN: "受付", IN_PROGRESS: "対応中", RESOLVED: "解決済み",
  URGENT: "緊急", HIGH: "高", NORMAL: "通常", LOW: "低", TENANT: "入居者",
  EQUIPMENT: "設備", NOISE: "騒音", REPAIR_ACCEPTANCE: "修繕検収", ROUTINE: "通常点検",
  PASS: "合格", FAIL: "要対応",
};

const unitStates = [["management_status", "管理状態"], ["occupancy_status", "入居状態"]];
const cancelLease = ["cancel", "契約を取り消す", [["cancellation_reason", "取消理由"]]];
const occupation = ["VACANT", "APPLYING", "CONTRACTING", "OCCUPIED", "TERMINATION_PENDING"];
const outside = ["NOT_STARTED_SAMPLE", "IN_PROGRESS_SAMPLE", "RECORDED_SAMPLE"];
const disclaimer = "本画面は外部サービスの利用を想定したデモです。実際のAPI連携・電子署名は行っていません。";
const resources = {
  buildings: {
    label: "建物", name: (row) => row.building_name, summary: (row) => row.address,
    fields: [
      ["building_code", "物件コード"], ["building_name", "建物名"], ["address", "住所"],
      ["building_type", "建物種別", ["APARTMENT", "HOUSE", "OTHER"]], ["postal_code", "郵便番号", "optional"],
      ["structure_type", "構造", "optional"], ["construction_month", "建築年月", "month"],
      ["floor_count", "階数", "optionalInteger"], ["management_start_date", "管理開始日", "optionalDate"],
      ["status", "状態", ["ACTIVE", "INACTIVE"]], ["notes", "備考", "notes"],
    ],
  },
  units: {
    label: "部屋", name: (row) => `${row.building_name || ""} ${row.unit_number}号室`.trim(),
    summary: (row) => yen.format(row.advertised_rent),
    fields: [
      ["building_id", "建物", "@buildings"], ["unit_number", "部屋番号"], ["owner_party_id", "オーナー", "@parties"],
      ["advertised_rent", "募集家賃（円）", "integer"], ["advertised_common_fee", "募集共益費（円）", "integer"],
      ["floor_number", "階", "optionalInteger"], ["floor_area", "面積（㎡）", "decimal"],
      ["layout_type", "間取り", "optional"], ["notes", "備考", "notes"],
    ],
  },
  parties: {
    label: "オーナー", name: (row) => row.display_name, summary: (row) => row.party_code,
    fields: [
      ["party_type", "区分", ["individual", "company"]], ["display_name", "氏名・名称"],
      ["name_kana", "フリガナ", "optional"], ["postal_code", "郵便番号", "optional"],
      ["address", "住所", "optional"], ["phone", "電話番号", "optional"], ["email", "メールアドレス", "optional"],
      ["contact_person", "担当者", "optional"], ["remittance_destination_ref", "送金先参照", "optional"], ["notes", "備考", "notes"],
    ],
  },
  "management-contracts": {
    label: "管理契約", name: (row) => row.contract_code, summary: (row) => row.display_name,
    fields: [
      ["contract_code", "管理契約コード"], ["owner_party_id", "オーナー", "@parties"],
      ["principal_party_id", "委託者", "@parties"], ["payee_party_id", "送金先関係者", "@parties"],
      ["acquisition_channel", "受託経路", ["OWN_SALE", "OTHER_PURCHASE", "INHERITANCE", "MANAGEMENT_TRANSFER", "OTHER"]],
      ["accepted_date", "受託日", "date"], ["acquired_date", "取得日", "optionalDate"],
      ["start_date", "開始日", "date"], ["end_date", "終了日", "optionalDate"],
      ["previous_manager_name", "前管理会社", "optional"], ["assigned_user_id", "担当者", "@staff"],
      ["remittance_day", "送金日", "integer"], ["deposit_custodian", "敷金保管者", ["COMPANY", "OWNER", "OTHER"]],
      ["fee_plan_id", "管理料プラン", "@fee-plans"], ["notes", "備考", "notes"],
    ],
  },
  "fee-plans": {
    label: "管理料プラン", name: (row) => row.plan_name,
    summary: (row) => `${row.plan_code} · ${percent.format(row.rate)}`,
    fields: [
      ["plan_code", "プランコード"], ["plan_name", "プラン名"], ["plan_version", "プラン版", "integer"],
      ["rate", "管理料率（5% は 0.05）", "decimal"], ["calculation_basis", "計算基準", ["CASH_COLLECTED"]],
      ["included_charge_types", "対象費目", "charges"], ["tax_inclusive", "税込", "boolean"],
      ["tax_rate", "消費税率（10% は 0.10）", "decimal"], ["vacancy_exempt", "空室免除", "boolean"],
      ["rounding_rule", "端数処理", ["FLOOR"]], ["minimum_fee", "最低管理料（円）", "integer"],
      ["effective_from", "適用開始日", "date"], ["effective_to", "適用終了日", "optionalDate"],
    ],
  },
  applications: {
    label: "申込", name: (row) => row.application_code,
    summary: (row) => `${row.display_name} · ${row.building_name} ${row.unit_number}号室`,
    fields: [
      ["application_code", "申込コード"], ["unit_id", "部屋", "@units"], ["applicant_party_id", "申込者", "@parties"],
      ["application_date", "受付日", "date"], ["application_channel", "受付経路"],
      ["desired_move_in_date", "入居希望日", "date"], ["proposed_rent", "申込家賃（円）", "integer"],
      ["proposed_common_fee", "申込共益費（円）", "integer"], ["assigned_user_id", "担当者", "@staff"],
      ["external_procedure_status", "外部手続きの状況", outside], ["external_reference", "外部参照", "optional"],
      ["notes", "備考", "notes"],
    ],
  },
  leases: {
    label: "賃貸借契約", name: (row) => row.lease_code,
    summary: (row) => `${row.display_name} · ${row.building_name} ${row.unit_number}号室`,
    fields: [
      ["lease_code", "賃貸借契約コード"], ["unit_id", "部屋", "@units"], ["tenant_party_id", "入居者", "@parties"],
      ["guarantor_party_id", "保証人・保証会社", "@parties?"], ["contract_type", "契約種別", ["STANDARD", "FIXED_TERM", "OTHER"]],
      ["start_date", "開始日", "date"], ["scheduled_end_date", "満了予定日", "optionalDate"],
      ["rent_amount", "家賃（円）", "integer"], ["common_fee_amount", "共益費（円）", "integer"],
      ["deposit_amount", "敷金（円）", "integer"], ["key_money_amount", "礼金（円）", "integer"],
      ["payment_due_day", "支払日", "integer"], ["proration_rule", "日割", ["ACTUAL_DAYS_FLOOR"]],
      ["external_signature_status", "外部署名手続きの状況", outside],
    ],
  },
  staff: { name: (row) => row.display_name },
};

const actionSpec = {
  parties: { ACTIVE: [["inactivate", "無効化"]] },
  "fee-plans": { DRAFT: [["activate", "有効化"]], ACTIVE: [["retire", "廃止"]] },
  "management-contracts": {
    DRAFT: [["activate", "有効化"], ["cancel", "下書き取消"]],
    ACTIVE: [["end", "契約を終了", [["end_date", "終了日", "optionalDate"], ["termination_reason", "終了理由"]]]],
  },
  applications: {
    RECEIVED: [["screen", "審査を開始", [["notes", "審査記録", "notes"]]], ["withdraw", "取下げ", [["cancellation_reason", "取下げ理由"]]]],
    SCREENING: [["approve", "承認", [["notes", "審査記録", "notes"]]], ["reject", "却下", [["cancellation_reason", "却下理由"]]],
      ["withdraw", "取下げ", [["cancellation_reason", "取下げ理由"]]]],
    APPROVED: [["create-lease", "契約を作成"], ["withdraw", "取下げ", [["cancellation_reason", "取下げ理由"]]]],
  },
  leases: {
    DRAFT: [["sign", "署名日を記録", [["signed_date", "署名日", "optionalDate"]]], cancelLease],
    SIGNED: [["move-in", "入居を記録", [["actual_move_in_date", "入居日", "optionalDate"]]], cancelLease],
    OCCUPIED: [["notice", "解約予告を記録", [
      ["termination_notice_date", "解約予告日", "optionalDate"], ["scheduled_move_out_date", "退去予定日", "date"],
      ["termination_reason", "解約理由", "optional"],
    ]]],
    TERMINATION_PENDING: [["move-out", "退去を記録", [["actual_move_out_date", "退去日", "optionalDate"]]]],
  },
};
const snapshotLabels = [
  ["plan_code", "プランコード"], ["plan_version", "プラン版"], ["rate", "管理料率", "rate"],
  ["calculation_basis", "計算基準"], ["tax_inclusive", "税込"], ["tax_rate", "消費税率", "rate"],
  ["vacancy_exempt", "空室免除"], ["rounding_rule", "端数処理"], ["minimum_fee", "最低管理料", "money"],
  ["included_charge_types", "対象費目"],
];
const assignmentFields = [["unit_id", "部屋", "@units"], ["valid_from", "割当開始日", "date"], ["valid_to", "割当終了日", "optionalDate"]];
const copiedLeaseFields = ["unit_id", "tenant_party_id", "start_date", "rent_amount", "common_fee_amount"];

function showValue(value, kind) {
  if (value == null || value === "") return "—";
  if (kind === "rate") return percent.format(value);
  if (kind === "money") return yen.format(value);
  if (Array.isArray(value)) return value.map((item) => statuses[item] || item).join("、");
  if (typeof value === "boolean") return value ? "あり" : "なし";
  return statuses[value] || value;
}

function RecordValues({ row, fields }) {
  return <dl className="rental-values">{fields.map(([key, label, kind]) =>
    <div key={key}><dt>{label}</dt><dd>{showValue(row[key], kind)}</dd></div>)}</dl>;
}

function Pager({ offset, count, setOffset }) {
  if (!offset && count < pageSize) return null;
  return <div className="rental-controls">
    <button type="button" className="secondary-btn" disabled={offset === 0}
      onClick={() => setOffset(offset - pageSize)}>前へ</button>
    <button type="button" className="secondary-btn" disabled={count < pageSize}
      onClick={() => setOffset(offset + pageSize)}>次へ</button>
  </div>;
}

function ReferenceField({ apiBase, label, resource, value, setValue, optional, buildingId }) {
  const [offset, setOffset] = useState(0);
  const [selectedLabel, setSelectedLabel] = useState("");
  const filter = resource === "fee-plans" ? "&status=ACTIVE"
    : resource === "units" && buildingId ? `&building_id=${buildingId}` : "";
  const result = useRentalData(apiBase, `${resource}?limit=${pageSize}&offset=${offset}${filter}`);
  const rows = result.data || [];
  return <div>
    <label>{label}<select value={value ?? ""} required={!optional} onChange={(event) => {
      const selected = rows.find(({ id }) => id === Number(event.target.value));
      setSelectedLabel(selected ? resources[resource].name(selected) : "");
      setValue(event.target.value ? Number(event.target.value) : null);
    }}>
      <option value="">選択してください</option>
      {value && !rows.some(({ id }) => id === value) &&
        <option value={value}>{selectedLabel || `登録済み（ID ${value}）`}</option>}
      {rows.map((row) => <option key={row.id} value={row.id}>{resources[resource].name(row)}</option>)}
    </select></label>
    {result.error ? <button className="secondary-btn" type="button" onClick={result.retry}>候補の取得を再試行</button>
      : !result.data && <small role="status">候補を読み込み中…</small>}
    <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
  </div>;
}

function ChargeSelection({ apiBase, value = [], setValue }) {
  const result = useRentalData(apiBase, "charge-types");
  return <RentalResult result={result}>{(rows) => <fieldset>
    <legend>対象費目</legend>
    {rows.length === 0 && <p>対象費目が登録されていません。</p>}
    {rows.map(({ charge_code: code, charge_name: name }) => <label className="rental-check" key={code}>
      <input type="checkbox" checked={value.includes(code)}
        onChange={(e) => setValue(e.target.checked ? [...value, code] : value.filter((item) => item !== code))}/>
      {name}
    </label>)}
  </fieldset>}</RentalResult>;
}

function RentalField({ apiBase, field, value, setValue, buildingId }) {
  const [, label, kind] = field;
  if (Array.isArray(kind)) return <label>{label}<select required value={value ?? ""} onChange={(e) => setValue(e.target.value)}>
    <option value="">選択してください</option>
    {value && !kind.includes(value) && <option value={value}>{showValue(value)}</option>}
    {kind.map((choice) => <option key={choice} value={choice}>{showValue(choice)}</option>)}
  </select></label>;
  if (kind?.startsWith("@")) return <ReferenceField apiBase={apiBase} label={label} resource={kind.slice(1).replace("?", "")}
    optional={kind.endsWith("?")} value={value} setValue={setValue} buildingId={buildingId}/>;
  if (kind === "charges") return <ChargeSelection apiBase={apiBase} value={value} setValue={setValue}/>;
  if (kind === "notes" || kind === "requiredNotes") return <label>{label}<textarea required={kind === "requiredNotes"} value={value ?? ""} onChange={(e) => setValue(e.target.value || null)}/></label>;
  if (kind === "boolean") return <label className="rental-check">
    <input type="checkbox" checked={Boolean(value)} onChange={(e) => setValue(e.target.checked)}/>{label}
  </label>;
  const integer = kind === "integer" || kind === "optionalInteger";
  const type = integer ? "number" : kind === "date" || kind === "optionalDate" ? "date" : kind === "month" ? "month" : kind === "datetime" ? "datetime-local" : "text";
  const required = !kind?.startsWith("optional") && kind !== "month" && (kind !== "decimal" || field[0] !== "floor_area");
  return <label>{label}<input type={type} inputMode={kind === "decimal" ? "decimal" : undefined}
    required={required} value={kind === "month" ? value?.slice(0, 7) ?? "" : value ?? ""}
    onChange={(e) => {
      const next = e.target.value;
      setValue(next ? (integer ? Number(next) : kind === "month" ? `${next}-01` : next) : null);
    }}/></label>;
}

function PlanPreview({ apiBase, planId, snapshot }) {
  if (snapshot) return <div><h3>契約に保存された管理料ルール</h3><RecordValues row={snapshot} fields={snapshotLabels}/></div>;
  if (!planId) return null;
  return <SelectedPlan apiBase={apiBase} planId={planId}/>;
}

function SelectedPlan({ apiBase, planId }) {
  const result = useRentalData(apiBase, `fee-plans/${planId}`);
  return <RentalResult result={result}>{(plan) => <div>
    <h3>契約に保存する管理料ルール</h3>
    <RecordValues row={plan} fields={snapshotLabels}/>
  </div>}</RentalResult>;
}

const newDefaults = {
  buildings: { status: "ACTIVE" },
  parties: { party_type: "individual" },
  units: { management_status: "UNMANAGED", occupancy_status: "VACANT", advertised_common_fee: 0 },
  "fee-plans": { plan_version: 1, calculation_basis: "CASH_COLLECTED", rounding_rule: "FLOOR",
    tax_inclusive: true, tax_rate: "0.10", vacancy_exempt: false, minimum_fee: 0, included_charge_types: [] },
  applications: { external_procedure_status: outside[0], proposed_common_fee: 0 },
  leases: { contract_type: "STANDARD", proration_rule: "ACTUAL_DAYS_FLOOR",
    external_signature_status: outside[0], deposit_amount: 0, key_money_amount: 0 },
};

function formFields(resource, record, action) {
  if (action) {
    if (action[0] === "create-lease") return resources.leases.fields.filter(([key]) => !copiedLeaseFields.includes(key));
    return action[2] || [];
  }
  return resources[resource].fields.filter(([key]) => {
    if (!record) return true;
    if (resource === "fee-plans") return key !== "plan_version";
    if (resource === "management-contracts") return key !== "fee_plan_id"
      && (record.status !== "ACTIVE" || !["owner_party_id", "principal_party_id", "payee_party_id", "start_date"].includes(key));
    if (resource === "applications") return ["CONTRACTED", "WITHDRAWN", "REJECTED"].includes(record.status)
      ? ["external_procedure_status", "external_reference", "notes"].includes(key)
      : !["unit_id", "applicant_party_id"].includes(key);
    if (resource === "leases") {
      if (record.status !== "DRAFT") return key === "external_signature_status";
      return key !== "unit_id" && (!record.application_id || key !== "tenant_party_id");
    }
    return true;
  });
}

function RentalForm({ apiBase, resource, record, action, preset, onSaved, onCancel, onReload }) {
  const fields = formFields(resource, record, action);
  const [values, setValues] = useState(() => action?.[0] === "create-lease"
    ? { ...newDefaults.leases, lease_code: `LEASE-${record.id}` }
    : action ? Object.fromEntries(fields.filter(([key]) => record[key] != null).map(([key]) => [key, record[key]]))
      : record || { ...newDefaults[resource], ...preset });
  const [assignments, setAssignments] = useState(() => (record?.units || []).filter((row) => !row.valid_to || row.valid_to >= row.valid_from).map((row) => ({
    key: row.id, unit_id: row.unit_id, valid_from: row.valid_from, valid_to: row.valid_to,
  })));
  const [failure, setFailure] = useState(null);
  const [busy, setBusy] = useState(false);
  const editingAssignments = resource === "management-contracts" && !action;
  const title = action?.[1] || `${resources[resource].label}を${record ? "編集" : "登録"}`;

  async function save(event) {
    event.preventDefault();
    setFailure(null);
    setBusy(true);
    const payload = Object.fromEntries(fields.filter(([key]) => values[key] !== undefined).map(([key]) => [key, values[key]]));
    if (record) payload.version = record.version;
    if (editingAssignments) payload.units = assignments.map(({ unit_id, valid_from, valid_to }) => ({ unit_id, valid_from, valid_to }));
    const path = record ? `${resource}/${record.id}${action ? `/${action[0]}` : ""}` : resource;
    try {
      const response = await apiFetch(`${apiBase}/api/rental/${path}`, {
        method: record && !action ? "PUT" : "POST", credentials: "include",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const data = await response.json();
      if (!response.ok) {
        setFailure({ status: response.status, message: typeof data.detail === "string" ? data.detail : "入力内容を確認してください。" });
        return;
      }
      onSaved(data, action?.[0] === "create-lease" ? "leases" : action?.[0] === "create-work-order" ? "work-orders" : resource);
    } catch {
      setFailure({ message: "保存できませんでした。通信状況を確認してください。" });
    } finally {
      setBusy(false);
    }
  }

  return <form className="panel rental-form" onSubmit={save}>
    <h2>{title}</h2>
    {resource === "units" && <RecordValues row={values} fields={unitStates}/>}
    {action?.[0] === "create-lease" && <RecordValues row={record} fields={[
      ["desired_move_in_date", "契約開始日"], ["proposed_rent", "家賃", "money"], ["proposed_common_fee", "共益費", "money"],
    ]}/>}
    <div className="rental-fields">{fields.map((field) => {
      const [key] = field;
      const caseUnit = key === "unit_id" && resource in caseResources;
      if (caseUnit && !values.building_id) return null;
      return <RentalField key={caseUnit ? `unit-${values.building_id}` : key} apiBase={apiBase} field={field}
        buildingId={caseUnit ? values.building_id : undefined} value={values[key]}
        setValue={(value) => setValues((current) => ({
          ...current, ...(key === "building_id" && resource in caseResources ? { unit_id: null } : {}), [key]: value,
        }))}/>;
    })}</div>
    {editingAssignments && <>
      <PlanPreview apiBase={apiBase} planId={values.fee_plan_id} snapshot={record?.fee_plan_snapshot}/>
      <fieldset><legend>部屋の割当</legend>
        {assignments.length === 0 && <p>割当はありません。</p>}
        {assignments.map((row) => <div className="rental-fields rental-assignment" key={row.key}>
          {assignmentFields.map((field) => <RentalField key={field[0]} apiBase={apiBase} field={field}
            value={row[field[0]]} setValue={(value) => setAssignments((current) => current.map((item) =>
              item.key === row.key ? { ...item, [field[0]]: value } : item))}/>)}
          <button type="button" className="secondary-btn" onClick={() =>
            setAssignments((current) => current.filter(({ key }) => key !== row.key))}>この割当を外す</button>
        </div>)}
        <button type="button" className="secondary-btn" disabled={assignments.length >= 100}
          onClick={() => setAssignments((current) => [...current, { key: globalThis.crypto.randomUUID(), valid_from: values.start_date }])}>
          部屋を追加
        </button>
      </fieldset>
    </>}
    {failure && <div role="alert" className="rental-error">{failure.message}
      {failure.status === 409 && record &&
        <button type="button" className="secondary-btn" onClick={onReload}>最新のデータを読み込む</button>}
    </div>}
    <div className="rental-controls">
      <button type="submit" className="primary-btn" disabled={busy}>{busy ? "保存中…" : action?.[1] || "保存"}</button>
      <button type="button" className="secondary-btn" disabled={busy} onClick={onCancel}>戻る</button>
    </div>
  </form>;
}

function RoomMatrix({ apiBase, buildingId, open }) {
  const [offset, setOffset] = useState(0);
  const result = useRentalData(apiBase, `units?building_id=${buildingId}&limit=${pageSize}&offset=${offset}`);
  return <RentalResult result={result}>{(rows) => <>
    {rows.length === 0 ? <p>表示できる部屋がありません。</p> : <div className="rental-room-grid">
      {rows.map((row) => <button type="button" key={row.id} className="rental-room"
        data-state={row.occupancy_status} onClick={() => open("units", row.id)}>
        <strong>{row.unit_number}号室</strong><span>{showValue(row.occupancy_status)}</span>
      </button>)}
    </div>}
    <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
  </>}</RentalResult>;
}

function RecordDetail({ apiBase, resource, row, open, create }) {
  const general = resources[resource].fields.filter(([key]) =>
    !["external_procedure_status", "external_reference", "external_signature_status", "notes"].includes(key))
    .map(([key, label, kind]) => [key, label.replace("（円）", ""),
      label.endsWith("（円）") ? "money" : key === "rate" || key === "tax_rate" ? "rate" : kind]);
  return <>
    <div className="panel">
      <h2>{resources[resource].name(row)}</h2>
      <RecordValues row={row} fields={resource === "units" ? [...general, ...unitStates] : general}/>
      {row.notes && resource !== "applications" && <p>{row.notes}</p>}
    </div>
    {resource === "buildings" && <div className="panel">
      <div className="rental-controls"><h3>部屋一覧（{row.unit_count}室）</h3>
        <button type="button" className="secondary-btn" onClick={() => create("units", { building_id: row.id })}>部屋を登録</button></div>
      <RecordValues row={row.occupancy_counts} fields={occupation.map((state) => [state, statuses[state]])}/>
      <RoomMatrix apiBase={apiBase} buildingId={row.id} open={open}/>
    </div>}
    {resource === "units" && <>
      <div className="panel"><h3>現在の管理契約</h3>
        {row.current_management_contract ? <>
          <button className="secondary-btn" type="button" onClick={() => open("management-contracts", row.current_management_contract.id)}>
            {row.current_management_contract.contract_code}
          </button>
          <RecordValues row={row.current_management_contract} fields={[["status", "状態"], ["start_date", "開始日"], ["end_date", "終了日"]]}/>
        </> : <p>現在有効な管理契約はありません。</p>}
      </div>
      <div className="panel"><h3>現在の賃貸借契約</h3>
        {row.current_lease ? <>
          <button className="secondary-btn" type="button" onClick={() => open("leases", row.current_lease.id)}>{row.current_lease.lease_code}</button>
          <RecordValues row={row.current_lease} fields={[["status", "状態"], ["start_date", "開始日"], ["rent_amount", "家賃", "money"]]}/>
        </> : <p>現在の賃貸借契約はありません。</p>}
      </div>
      <div className="panel"><h3>直近の修繕履歴</h3>
        {row.recent_repairs.length ? <ul>{row.recent_repairs.map((item) => <li key={item.id}>
          {item.received_date}　{item.work_order_code}　{item.description}
        </li>)}</ul> : <p>修繕履歴はありません。</p>}
      </div>
    </>}
    {resource === "management-contracts" && <div className="panel">
      <PlanPreview apiBase={apiBase} snapshot={row.fee_plan_snapshot}/>
      <h3>部屋の割当</h3>
      {row.units.length ? <ul>{row.units.map((item) => <li key={item.id}>
        <button type="button" className="secondary-btn" onClick={() => open("units", item.unit_id)}>{resources.units.name(item)}</button>
        {" "}{item.valid_to && item.valid_to < item.valid_from ? "有効期間なし" : `${item.valid_from} ～ ${item.valid_to || "期限なし"}`}
      </li>)}</ul> : <p>割当はありません。</p>}
      {row.termination_reason && <RecordValues row={row} fields={[["termination_reason", "終了理由"]]}/>}
    </div>}
    {resource === "applications" && <>
      <div className="panel"><h3>審査記録</h3>
        <RecordValues row={row} fields={[["screening_result", "審査結果"], ["notes", "記録"], ["cancellation_reason", "却下・取下げ理由"]]}/>
      </div>
      <div className="panel"><h3>外部手続き記録</h3>
        <RecordValues row={row} fields={[["external_procedure_status", "手続きの状況"], ["external_reference", "外部参照"]]}/>
      </div>
      {row.lease && <button type="button" className="secondary-btn"
        onClick={() => open("leases", row.lease.id)}>{row.lease.lease_code} を開く</button>}
    </>}
    {resource === "leases" && <>
      <div className="panel"><h3>契約履行記録</h3>
        <RecordValues row={row} fields={[
          ["signed_date", "署名日"], ["actual_move_in_date", "入居日"], ["termination_notice_date", "解約予告日"],
          ["scheduled_move_out_date", "退去予定日"], ["actual_move_out_date", "退去日"], ["termination_reason", row.status === "CANCELLED" ? "取消理由" : "解約理由"],
        ]}/>
      </div>
      <div className="panel"><h3>外部手続き記録</h3>
        <RecordValues row={row} fields={[["external_signature_status", "署名手続きの状況"]]}/>
      </div>
      {row.application_id && <button type="button" className="secondary-btn" onClick={() => open("applications", row.application_id)}>元の申込を開く</button>}
    </>}
  </>;
}

function RentalDetail({ apiBase, view, onSaved, open, create }) {
  const { resource, id } = view;
  const result = useRentalData(apiBase, `${resource}/${id}`);
  const [form, setForm] = useState(null);
  return <RentalResult result={result}>{(row) => form ? <RentalForm apiBase={apiBase} resource={resource}
    record={row} action={form.action} onSaved={(...args) => { setForm(null); result.retry(); onSaved(...args); }}
    onCancel={() => setForm(null)} onReload={() => { setForm(null); result.retry(); }}/>
    : <div className="rental-stack">
      <div className="rental-controls">
        {row.status && <strong>{showValue(row.status)}</strong>}
        {!(resource === "management-contracts" && ["ENDED", "CANCELLED"].includes(row.status)) &&
          <button type="button" className="secondary-btn" onClick={() => setForm({})}>編集</button>}
        {(actionSpec[resource]?.[row.status] || []).map((action) => <button key={action[0]} type="button"
          className="secondary-btn" onClick={() => setForm({ action })}>{action[1]}</button>)}
      </div>
      <RecordDetail apiBase={apiBase} resource={resource} row={row} open={open} create={create}/>
    </div>}</RentalResult>;
}

const pipelineStates = {
  applications: ["RECEIVED", "SCREENING", "APPROVED", "CONTRACTED", "REJECTED", "WITHDRAWN"],
  leases: ["DRAFT", "SIGNED", "OCCUPIED", "TERMINATION_PENDING", "ENDED"],
};

function RentalList({ apiBase, resource, open, create, createApplicant }) {
  const [offset, setOffset] = useState(0);
  const [state, setState] = useState("");
  const filters = resource === "units" ? occupation : pipelineStates[resource];
  const query = new URLSearchParams({ limit: pageSize, offset });
  if (state) query.set(resource === "units" ? "occupancy_status" : "status", state);
  if (resource === "parties") query.set("owner_only", "true");
  const result = useRentalData(apiBase, `${resource}?${query}`);
  const config = resources[resource];
  return <div className="rental-stack">
    <div className="rental-controls">
      <button type="button" className="primary-btn" onClick={() => create(resource)}>{config.label}を登録</button>
      {resource === "applications" && <button type="button" className="secondary-btn" onClick={createApplicant}>申込者を登録</button>}
      {filters && <label>状態 <select value={state} onChange={(e) => { setState(e.target.value); setOffset(0); }}>
        <option value="">すべて</option>{filters.map((status) =>
          <option key={status} value={status}>{showValue(status)}</option>)}
      </select></label>}
    </div>
    <RentalResult result={result}>{(rows) => <>
      {rows.length ? <ul className="panel rental-list">{rows.map((row) => <li key={row.id}>
        <button type="button" className="rental-list-button" onClick={() => open(resource, row.id)}>
          <span><strong>{config.name(row)}</strong><small>{config.summary(row)}</small></span>
          <span>{showValue(row.occupancy_status || row.status)}</span>
        </button>
      </li>)}</ul> : <p>表示できるデータがありません。</p>}
      <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
    </>}</RentalResult>
  </div>;
}

function RentalWorkspace({ apiBase, tabs, pipeline, sampleNote }) {
  const [tab, setTab] = useState(tabs[0]);
  const [history, setHistory] = useState([]);
  const view = history.at(-1);
  const open = (resource, id) => setHistory((current) => [...current, { resource, id }]);
  const create = (resource, preset) => setHistory((current) => [...current, { resource, preset }]);
  const back = () => setHistory((current) => current.slice(0, -1));
  const saved = (row, resource) => setHistory((current) => {
    if (current.at(-1)?.applicant) {
      return [...current.slice(0, -1), { resource: "applications", preset: { applicant_party_id: row.id } }];
    }
    if (current.at(-1)?.id && current.at(-1)?.resource !== resource) return [...current, { resource, id: row.id }];
    return [...current.slice(0, -1), { resource, id: row.id }];
  });
  return <div className="rental-stack">
    {(pipeline || pipelineStates[view?.resource]) && <p className="panel rental-disclaimer">{disclaimer}</p>}
    {sampleNote && <p className="panel rental-disclaimer">{sampleNote}</p>}
    <nav className="rental-controls" aria-label="表示対象">{tabs.map((resource) =>
      <button className="secondary-btn" type="button" key={resource} aria-pressed={!view && resource === tab}
        onClick={() => { setTab(resource); setHistory([]); }}>{resources[resource].label}</button>)}</nav>
    {view?.id && <div><button className="secondary-btn" type="button" onClick={back}>戻る</button></div>}
    {view ? view.id ? <RentalDetail key={`${view.resource}:${view.id}`} apiBase={apiBase}
      view={view} onSaved={saved} open={open} create={create}/>
      : <RentalForm key={view.resource} apiBase={apiBase} resource={view.resource} preset={view.preset}
        onSaved={saved} onCancel={back}/>
      : <RentalList key={tab} apiBase={apiBase} resource={tab} open={open} create={create}
        createApplicant={() => setHistory([{ resource: "parties", applicant: true }])}/>}
  </div>;
}

function RentalProperties({ apiBase }) {
  return <RentalWorkspace apiBase={apiBase} tabs={["buildings", "units", "parties", "management-contracts", "fee-plans"]}/>;
}

function RentalPipeline({ apiBase, sampleMode }) {
  return <RentalWorkspace apiBase={apiBase} tabs={["applications", "leases"]} pipeline
    sampleNote={sampleMode ? "準備中：更新手続き・退去手続きは今後のアップデートで拡充予定です。申込から契約までの一覧と状態遷移はご覧いただけます。" : null}/>;
}

const moneyStatuses = {
  UNPAID: "未収", PARTIALLY_PAID: "一部入金", PAID: "入金済み", CANCELLED: "取消済み",
  UNALLOCATED: "未消込", PARTIALLY_ALLOCATED: "一部消込", ALLOCATED: "消込済み", REVERSED: "取消済み",
};

const fundCategoryNames = {
  OWNER_RENT: "オーナー家賃", OWNER_OTHER: "オーナーその他収入", DEPOSIT: "敷金預り",
  UNALLOCATED: "未消込", UNIDENTIFIED: "未識別", COMPANY_FUNDS: "自社資金",
};

function useMoneyAction(apiBase) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(path, payload, done) {
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch(`${apiBase}/api/rental/${path}`, {
        method: "POST", credentials: "include",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const data = await response.json();
      if (!response.ok) {
        setError(typeof data.detail === "string" ? data.detail : "入力内容を確認してください。");
        return;
      }
      done(data);
    } catch {
      setError("通信状況を確認して再試行してください。");
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, submit };
}

function MoneyError({ action, refresh }) {
  if (!action.error) return null;
  return <p role="alert" className="rental-error">{action.error}
    {refresh && <button type="button" className="secondary-btn" onClick={refresh}>再読み込み</button>}
  </p>;
}

function MoneyList({ rows, render, empty = "表示できるデータがありません。" }) {
  return rows.length ? <ul className="panel rental-list">{rows.map((row) =>
    <li key={row.id ?? row.lease_id}>{render(row)}</li>)}</ul> : <p>{empty}</p>;
}

function MoneyRow({ title, description, balance, onClick, selected, actionLabel }) {
  const contents = <>
    <span><strong>{title}</strong><small>{description}</small></span><span>{balance}{onClick && actionLabel && <small>{actionLabel}</small>}</span>
  </>;
  return onClick
    ? <button type="button" className="rental-list-button" onClick={onClick} aria-pressed={selected}>{contents}</button>
    : <div className="rental-money-row">{contents}</div>;
}

function MoneyReasonForm({ apiBase, path, title, versions, saved, close, refresh, idempotent = false }) {
  const action = useMoneyAction(apiBase);
  const [reason, setReason] = useState("");
  const [retry, setRetry] = useState(null);
  return <form className="panel rental-form" onSubmit={(event) => {
    event.preventDefault();
    const payload = { ...versions, reason: reason.trim() };
    if (idempotent) {
      const key = retry?.reason === payload.reason ? retry.key : crypto.randomUUID();
      setRetry({ reason: payload.reason, key });
      payload.idempotency_key = key;
    }
    action.submit(path, payload, saved);
  }}>
    <h3>{title}</h3>
    <div className="rental-fields">
      <label>取消理由<input required value={reason} onChange={(event) => setReason(event.target.value)}/></label>
    </div>
    <MoneyError action={action} refresh={refresh}/>
    <div className="rental-controls">
      <button className="primary-btn" disabled={action.busy || !reason.trim()}>取消を確定</button>
      <button type="button" className="secondary-btn" disabled={action.busy} onClick={close}>戻る</button>
    </div>
  </form>;
}

function RentCharges({ apiBase }) {
  const [month, setMonth] = useState(() => todayJst().slice(0, 7));
  const [offset, setOffset] = useState(0);
  const [generated, setGenerated] = useState(null);
  const [cancel, setCancel] = useState(null);
  const action = useMoneyAction(apiBase);
  const data = useRentalData(apiBase, `charges?month=${month}&offset=${offset}`);
  return <div className="rental-stack">
    <div className="rental-controls">
      <label>所属月 <input type="month" value={month} onChange={(event) => {
        setMonth(event.target.value);
        setOffset(0);
        setGenerated(null);
        setCancel(null);
      }}/></label>
      <button type="button" className="primary-btn" disabled={!month || action.busy}
        onClick={() => action.submit("charges/generate", { service_month: month }, (result) => {
          setGenerated(result);
          data.retry();
        })}>月次請求を生成</button>
    </div>
    {generated?.service_month.slice(0, 7) === month && <p role="status">
      {generated.generated_count} 件生成・{generated.skipped_count} 件スキップ
      {generated.leases_without_management_contract > 0 && `（管理契約のない賃貸借契約 ${generated.leases_without_management_contract} 件）`}
      {generated.skip_reasons.MANAGEMENT_CHANGED_MIDMONTH > 0 &&
        `（月中に管理契約が変更 ${generated.skip_reasons.MANAGEMENT_CHANGED_MIDMONTH} 件）`}
      {generated.skip_reasons.PARTIAL_MANAGEMENT_COVERAGE > 0 &&
        `（管理期間が一部のみ ${generated.skip_reasons.PARTIAL_MANAGEMENT_COVERAGE} 件）`}
    </p>}
    <MoneyError action={action}/>
    {cancel && <MoneyReasonForm key={cancel.id} apiBase={apiBase}
      path={`charges/${cancel.id}/cancel`} title={`請求取消 ${cancel.charge_code}`}
      versions={{ version: cancel.version }} close={() => setCancel(null)}
      refresh={() => { setCancel(null); data.retry(); }}
      saved={() => { setCancel(null); data.retry(); }}/>}
    {month && <RentalResult result={data}>{(rows) => <>
      <MoneyList rows={rows} render={(row) => <MoneyRow
        title={`${row.tenant_name} · ${row.charge_name}`}
        description={`${row.lease_code} · 期限 ${row.due_date} · 請求 ${yen.format(row.amount)} · ${moneyStatuses[row.status]}`}
        balance={row.remaining_amount > 0 ? `未収 ${yen.format(row.remaining_amount)}` : (moneyStatuses[row.status] || "未収 ¥0")}
        onClick={!row.allocated_amount && row.status === "UNPAID" ? () => setCancel(row) : undefined}
        selected={cancel?.id === row.id}
        actionLabel="請求を取り消す"
      />}/>
      <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
    </>}</RentalResult>}
  </div>;
}

function RentPaymentRegistration({ apiBase, saved }) {
  const funds = useRentalData(apiBase, "funds/summary");
  const action = useMoneyAction(apiBase);
  const [contract, setContract] = useState(null);
  const [retry, setRetry] = useState(null);
  return <RentalResult result={funds}>{({ accounts }) => <form className="panel rental-form" onSubmit={(event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    const payload = { ...values, amount: Number(values.amount), fund_account_id: Number(values.fund_account_id),
      management_contract_id: contract };
    const signature = JSON.stringify(payload);
    const key = retry?.signature === signature ? retry.key : crypto.randomUUID();
    setRetry({ signature, key });
    action.submit("payments", { ...payload, idempotency_key: key }, (payment) => {
      setRetry(null);
      setContract(null);
      form.reset();
      saved(payment);
    });
  }}>
    <h2>入金登録</h2>
    <div className="rental-fields">
      <label>入金日<input type="date" name="received_date" required defaultValue={todayJst()}/></label>
      <label>入金額（円）<input type="number" name="amount" min="1" max={Number.MAX_SAFE_INTEGER} required/></label>
      <label>支払者<input name="payer_name" maxLength="200" required/></label>
      <label>入金元<select name="payment_source">
        <option value="TENANT">入居者</option><option value="GUARANTOR_COMPANY">保証会社</option><option value="OTHER">その他</option>
      </select></label>
      <label>入金口座<select name="fund_account_id" required
        defaultValue={accounts.find((account) => account.account_code === "ESCROW")?.id}>
        {accounts.filter((account) => account.status === "ACTIVE" && account.account_code === "ESCROW").map((account) =>
          <option key={account.id} value={account.id}>{account.account_name}</option>)}
      </select></label>
      <ReferenceField apiBase={apiBase} label="管理契約（未識別の場合は空欄）" resource="management-contracts"
        optional value={contract} setValue={setContract}/>
    </div>
    <MoneyError action={action}/>
    <button className="primary-btn" disabled={action.busy}>入金を登録</button>
  </form>}</RentalResult>;
}

function RentPayments({ apiBase, selected, select }) {
  const [offset, setOffset] = useState(0);
  const [registered, setRegistered] = useState(null);
  const result = useRentalData(apiBase, `payments?offset=${offset}`);
  return <div className="rental-stack">
    {!select && <RentPaymentRegistration apiBase={apiBase} saved={(row) => {
      setRegistered(row);
      setOffset(0);
      result.retry();
    }}/>}
    {registered && <p role="status">{registered.payer_name}の入金 {yen.format(registered.amount)} を登録しました。</p>}
    <RentalResult result={result}>{(rows) => <>
      <MoneyList rows={rows} render={(row) => <MoneyRow title={row.payer_name}
        description={`${row.received_date} · ${yen.format(row.amount)} · ${moneyStatuses[row.status]}`}
        balance={`未消込 ${yen.format(row.remaining_amount)}`}
        onClick={select ? () => select(row.id) : undefined} selected={selected === row.id}/>}/>
      <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
    </>}</RentalResult>
  </div>;
}

function RentAllocationForm({ apiBase, payment, charge, saved }) {
  const action = useMoneyAction(apiBase);
  const [retry, setRetry] = useState(null);
  const cap = Math.min(payment.remaining_amount, charge.remaining_amount, Number.MAX_SAFE_INTEGER);
  return <form className="panel rental-form" onSubmit={(event) => {
    event.preventDefault();
    const amount = Number(new FormData(event.currentTarget).get("amount"));
    const key = retry?.amount === amount ? retry.key : crypto.randomUUID();
    setRetry({ amount, key });
    action.submit(`payments/${payment.id}/allocate`, { charge_id: charge.id, amount, idempotency_key: key,
      payment_version: payment.version, charge_version: charge.version }, saved);
  }}>
    <h3>{charge.tenant_name} · {charge.charge_name}</h3>
    <p>入金の未消込 {yen.format(payment.remaining_amount)} · 請求の未収 {yen.format(charge.remaining_amount)}</p>
    <div className="rental-fields">
      <label>消込額（円）<input name="amount" type="number" required min="1" max={cap}/></label>
    </div>
    <MoneyError action={action} refresh={saved}/>
    <button className="primary-btn" disabled={action.busy || cap <= 0}>消込を登録</button>
  </form>;
}

function RentAllocationDetail({ apiBase, paymentId, close }) {
  const [offset, setOffset] = useState(0);
  const [charge, setCharge] = useState(null);
  const [reversal, setReversal] = useState(null);
  const payment = useRentalData(apiBase, `payments/${paymentId}`);
  const charges = useRentalData(apiBase, `charges?payment_id=${paymentId}&offset=${offset}`);
  function refresh() {
    setCharge(null);
    setReversal(null);
    payment.retry();
    charges.retry();
  }
  return <RentalResult result={payment}>{(row) => <div className="rental-stack">
    <button type="button" className="secondary-btn" onClick={close}>入金一覧に戻る</button>
    <div className="panel">
      <h2>{row.payer_name}</h2>
      <p>{row.received_date} · {moneyStatuses[row.status]} · 未消込 <strong>{yen.format(row.remaining_amount)}</strong></p>
    </div>
    {row.remaining_amount > 0 && <>
      <h3>消込可能な請求</h3>
      <RentalResult result={charges}>{(rows) => <>
        <MoneyList rows={rows} empty="消込可能な請求がありません。" render={(item) => <MoneyRow
          title={`${item.tenant_name} · ${item.charge_name}`}
          description={`${item.lease_code} · ${item.service_month.slice(0, 7)} · 期限 ${item.due_date}`}
          balance={`未収 ${yen.format(item.remaining_amount)}`}
          onClick={() => { setCharge(item); setReversal(null); }} selected={charge?.id === item.id}/>}/>
        <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
      </>}</RentalResult>
    </>}
    {charge && <RentAllocationForm key={charge.id} apiBase={apiBase} payment={row} charge={charge} saved={refresh}/>}
    <h3>消込履歴</h3>
    <MoneyList rows={row.allocations} empty="消込履歴がありません。" render={(item) => <MoneyRow title={item.charge_code}
      description={`${item.allocation_date} · ${item.reversal_of_id ? "取消記録" : item.reversed_by_id ? "取消済み" : "消込済み"}`}
      balance={yen.format(item.reversal_of_id ? -item.amount : item.amount)}
      onClick={!item.reversal_of_id && !item.reversed_by_id ? () => { setReversal(item); setCharge(null); } : undefined}
      selected={reversal?.id === item.id}/>}/>
    {row.status === "UNALLOCATED" && <button type="button" className="secondary-btn"
      onClick={() => { setReversal(row); setCharge(null); }}>入金を取り消す</button>}
    {reversal && <MoneyReasonForm key={reversal.charge_id ? reversal.id : "payment"} apiBase={apiBase}
      path={!reversal.charge_id ? `payments/${row.id}/reverse`
        : `payment_allocations/${reversal.id}/reverse`}
      title={reversal.charge_id ? "消込取消" : "入金取消"}
      idempotent={Boolean(reversal.charge_id)}
      versions={reversal.charge_id ? { allocation_version: reversal.version, payment_version: row.version,
        charge_version: reversal.charge_version } : { version: row.version }}
      saved={refresh} refresh={refresh} close={() => setReversal(null)}/>}
  </div>}</RentalResult>;
}

function RentAllocation({ apiBase }) {
  const [paymentId, setPaymentId] = useState(null);
  return paymentId === null ? <RentPayments apiBase={apiBase} select={setPaymentId}/>
    : <RentAllocationDetail key={paymentId} apiBase={apiBase} paymentId={paymentId} close={() => setPaymentId(null)}/>;
}

function RentOverdue({ apiBase }) {
  const [offset, setOffset] = useState(0);
  const result = useRentalData(apiBase, `charges/overdue?offset=${offset}`);
  return <RentalResult result={result}>{(rows) => <>
    <MoneyList rows={rows} empty="期限超過の未収請求はありません。" render={(row) => <MoneyRow
      title={`${row.tenant_name} · ${row.lease_code}`}
      description={`最も古い期限から ${row.overdue_days} 日超過 · ${row.charge_count} 件`}
      balance={yen.format(row.remaining_amount)}/>}/>
    <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
  </>}</RentalResult>;
}

const depositStatuses = {
  EXPECTED: "受領待ち", PARTIALLY_HELD: "一部受領", HELD: "預り中",
  PARTIALLY_RETURNED: "一部返還", CLOSED: "完了",
};

const depositCustodians = { COMPANY: "自社", OWNER: "オーナー", OTHER: "その他" };

function DepositEventForm({ apiBase, row, receive, cap, saved, close }) {
  const action = useMoneyAction(apiBase);
  const label = receive ? "受領" : "返還";
  const dateField = receive ? "received_date" : "refunded_date";
  const noteField = receive ? "payer_name" : "reason";
  const latestDate = row.ledger_entries.reduce((latest, entry) =>
    entry.posting_date > latest ? entry.posting_date : latest, "");
  return <form className="panel rental-form" onSubmit={(event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget));
    action.submit(`deposits/${row.id}/${receive ? "receive" : "refund"}`, {
      ...values, amount: Number(values.amount), version: row.version,
    }, saved);
  }}>
    <h3>敷金{label}</h3>
    <div className="rental-fields">
      <label>{label}日<input type="date" name={dateField} required defaultValue={todayJst()}
        min={latestDate || undefined} max={todayJst()}/></label>
      <label>{label}額（円）<input type="number" name="amount" min="1" max={cap} required/></label>
      <label>{receive ? "支払者" : "返還理由"}<input name={noteField} required/></label>
    </div>
    <MoneyError action={action} refresh={saved}/>
    <div className="rental-controls">
      <button className="primary-btn" disabled={action.busy}>{label}を登録</button>
      <button type="button" className="secondary-btn" onClick={close} disabled={action.busy}>戻る</button>
    </div>
  </form>;
}

function RentDepositDetail({ apiBase, depositId, close }) {
  const result = useRentalData(apiBase, `deposits/${depositId}`);
  const [event, setEvent] = useState(null);
  return <div className="rental-stack">
    <div><button type="button" className="secondary-btn" onClick={close}>敷金一覧に戻る</button></div>
    <RentalResult result={result}>{(row) => {
      const balance = row.received_amount - row.refunded_amount - row.transferred_amount;
      const canReceive = row.custodian_type === "COMPANY" && row.lease_status !== "CANCELLED" &&
        ["EXPECTED", "PARTIALLY_HELD"].includes(row.status) && row.agreed_amount > row.received_amount;
      const canRefund = row.custodian_type === "COMPANY" && balance > 0;
      return <>
        <div className="panel">
          <h2>敷金 · {row.lease_code}</h2>
          <p>{depositStatuses[row.status]} · 保管者 {depositCustodians[row.custodian_type]}</p>
          <RecordValues row={{ ...row, balance }} fields={[
            ["agreed_amount", "約定額", "money"], ["received_amount", "受領額", "money"],
            ["refunded_amount", "返還額", "money"], ["balance", "預り残高", "money"],
          ]}/>
        </div>
        <div className="rental-controls">
          {canReceive && <button type="button" className="secondary-btn" onClick={() => setEvent("receive")}>受領する</button>}
          {canRefund && <button type="button" className="secondary-btn" onClick={() => setEvent("refund")}>返還する</button>}
        </div>
        {(event === "receive" ? canReceive : event === "refund" && canRefund) &&
          <DepositEventForm key={event} apiBase={apiBase} row={row} receive={event === "receive"}
            cap={Math.min(event === "receive" ? row.agreed_amount - row.received_amount : balance, Number.MAX_SAFE_INTEGER)}
            close={() => setEvent(null)} saved={() => { setEvent(null); result.retry(); }}/>}
        <h3>台帳履歴</h3>
        <MoneyList rows={[...row.ledger_entries].reverse()} empty="台帳履歴がありません。" render={(entry) =>
          <MoneyRow title={entry.direction === "IN" ? "受領" : "返還"}
            description={[entry.posting_date, entry.reason].filter(Boolean).join(" · ")}
            balance={yen.format(entry.direction === "IN" ? entry.amount : -entry.amount)}/>}/>
      </>;
    }}</RentalResult>
  </div>;
}

function RentDeposits({ apiBase }) {
  const [offset, setOffset] = useState(0);
  const [depositId, setDepositId] = useState(null);
  const result = useRentalData(apiBase, `deposits?offset=${offset}`);
  if (depositId !== null) return <RentDepositDetail key={depositId} apiBase={apiBase} depositId={depositId}
    close={() => { setDepositId(null); result.retry(); }}/>;
  return <RentalResult result={result}>{(rows) => <>
    <MoneyList rows={rows} empty="敷金の記録がありません。" render={(row) => <MoneyRow
      title={row.lease_code} description={`${depositStatuses[row.status]} · 保管者 ${depositCustodians[row.custodian_type]}`}
      balance={yen.format(row.agreed_amount)} onClick={() => setDepositId(row.id)} actionLabel="敷金詳細"/>}/>
    <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
  </>}</RentalResult>;
}

function RentalRent({ apiBase, initialView }) {
  const [view, setView] = useState(initialView);
  const views = { "請求": RentCharges, "入金": RentPayments, "消込": RentAllocation, "滞納": RentOverdue, "敷金": RentDeposits };
  const View = views[view];
  return <div className="rental-stack">
    <nav className="rental-controls" aria-label="家賃収納の表示対象">
      {Object.keys(views).map((label) => <button type="button" className="secondary-btn"
        key={label} aria-pressed={view === label} onClick={() => setView(label)}>{label}</button>)}
    </nav>
    <View apiBase={apiBase}/>
  </div>;
}

const settlementStatuses = {
  DRAFT: "下書き", SUBMITTED: "承認待ち", APPROVED: "承認済み", FINALIZED: "確定済み", CANCELLED: "取消済み",
};
const settlementLineLabels = {
  OPENING: "期首残高の収納", INCOME: "収納", MANAGEMENT_FEE: "管理料", REPAIR: "修繕控除", ADJUSTMENT: "調整",
};
const settlementActions = {
  DRAFT: [["submit", "提出"], ["cancel", "取消"]],
  SUBMITTED: [["approve", "承認"], ["reject", "差戻し"], ["cancel", "取消"]],
  APPROVED: [["finalize", "確定"], ["cancel", "取消"]],
};
const remittanceStatuses = {
  SCHEDULED: "予定", SIMULATED_REMITTED: "模擬送金済み", FAILED: "失敗", CANCELLED: "取消済み",
};

function SettlementSource({ apiBase, source, back, openSettlement }) {
  const path = { payment_allocation: "payment_allocations", settlement_line: "settlement-lines" }[source.type];
  const result = useRentalData(apiBase, `${path}/${source.id}`);
  return <div className="rental-stack">
    <button type="button" className="secondary-btn" onClick={back}>精算明細に戻る</button>
    <RentalResult result={result}>{(row) => <div className="panel">
      <h2>{source.type === "payment_allocation" ? "消込記録" : "訂正元の精算明細"}</h2>
      <RecordValues row={row} fields={source.type === "payment_allocation"
        ? [["payment_code", "入金コード"], ["charge_code", "請求コード"], ["allocation_date", "消込日"], ["amount", "消込額", "money"]]
        : [["description", "内容"], ["source_month", "所属月"], ["amount", "金額", "money"]]}/>
      {row.settlement_id && <button type="button" className="secondary-btn" onClick={() => openSettlement(row.settlement_id)}>
        元の精算を開く
      </button>}
    </div>}</RentalResult>
  </div>;
}

const settlementFinanceRoles = ["finance", "executive", "administrator"];
const settlementApprovalRoles = ["executive", "store_manager", "administrator"];

function SettlementDetails({ apiBase, id, back, openSettlement, onChange, accountRole, userId }) {
  const canFinance = settlementFinanceRoles.includes(accountRole);
  const canApprove = settlementApprovalRoles.includes(accountRole);
  const result = useRentalData(apiBase, `settlements/${id}`);
  const action = useMoneyAction(apiBase);
  const [source, setSource] = useState(null);
  const [scheduled, setScheduled] = useState(todayJst());
  if (source?.type === "work_order") return <CaseDetails apiBase={apiBase} resource="work-orders" id={source.id}
    back={() => setSource(null)} open={(resource, sourceId) => setSource({ type: resource, id: sourceId })}/>;
  if (source?.type === "inspections" || source?.type === "complaints") return <CaseDetails apiBase={apiBase}
    resource={source.type} id={source.id} back={() => setSource(null)}
    open={(resource, sourceId) => setSource({ type: resource === "work-orders" ? "work_order" : resource, id: sourceId })}/>;
  if (source) return <SettlementSource apiBase={apiBase} source={source} back={() => setSource(null)}
    openSettlement={openSettlement}/>;
  function submit(operation, data) {
    action.submit(`settlements/${id}/${operation}`, data, () => {
      result.retry();
      onChange();
    });
  }
  return <div className="rental-stack">
    <button type="button" className="secondary-btn" onClick={back}>精算一覧に戻る</button>
    <MoneyError action={action} refresh={result.retry}/>
    <RentalResult result={result}>{(row) => {
      const remitted = row.remittances.find((item) => item.status === "SIMULATED_REMITTED");
      const pending = row.remittances.find((item) => item.status === "SCHEDULED");
      const { carry_in: carryIn } = row.calculation_snapshot;
      const carryOut = row.carry_out;
      return <>
        <div className="panel">
          <h2>{row.contract_code} · {row.settlement_month.slice(0, 7)}</h2>
          <p>{settlementStatuses[row.status]}</p>
          <RecordValues row={{ ...row, actual: remitted?.actual_amount, fee_due: row.calculation_snapshot.fee.amount }}
            fields={[
              ["opening_available_balance", "期首残高", "money"], ["collected_income", "収納額", "money"],
              ["fee_due", "当月管理料（税込）", "money"], ["management_fee", "管理料控除", "money"],
              ["approved_expenses", "修繕控除", "money"], ["outstanding_expense_balance", "繰越未控除額", "money"],
              ["adjustment_amount", "調整（正は控除）", "money"], ["payable_amount", "模擬送金予定額", "money"],
              ["actual", "模擬送金実績", "money"], ["closing_available_balance", "期末残高", "money"],
            ]}/>
          <div className="rental-controls">{(settlementActions[row.status] || [])
            .filter(([operation]) => ["approve", "reject"].includes(operation)
              ? canApprove && row.submitted_by !== userId : canFinance)
            .map(([operation, label]) =>
            <button key={operation} type="button" className="secondary-btn" disabled={action.busy}
              onClick={() => submit(operation, { version: row.version })}>{label}</button>)}</div>
        </div>
        {(carryIn || carryOut) && <div className="panel rental-stack">
          <h3>模擬送金の繰越</h3>
          {carryIn && <div>
            前回からの繰越 {yen.format(carryIn.amount)}　
            <button type="button" className="secondary-btn" onClick={() => openSettlement(carryIn.settlement_id)}>繰越元の精算</button>
          </div>}
          {carryOut && <div>
            当初予定額 {yen.format(carryOut.original_scheduled_amount)} · 繰越額 {yen.format(carryOut.amount)}　
            <button type="button" className="secondary-btn" onClick={() => openSettlement(carryOut.settlement_id)}>繰越先の精算</button>
          </div>}
        </div>}
        <h3>精算明細</h3>
        <MoneyList rows={row.lines} empty="明細がありません。" render={(line) => {
          const linked = ["payment_allocation", "work_order", "settlement_line"].includes(line.source_type);
          return <MoneyRow title={`${settlementLineLabels[line.line_type]} · ${line.description}`}
            description={[`明細 ID ${line.id}`, line.source_month?.slice(0, 7),
              line.rule_snapshot?.carried ? "繰越分" : null].filter(Boolean).join(" · ")}
            balance={yen.format(line.amount)}
            onClick={linked ? () => setSource({ type: line.source_type, id: line.source_id }) : undefined}
            actionLabel={line.adjustment_of_id ? "訂正元を開く" : "原始記録を開く"}/>;
        }}/>
        <h3>繰越未控除</h3>
        <MoneyList rows={row.calculation_snapshot.outstanding.map((item) => ({ ...item, id: `${item.source_type}-${item.source_id}` }))}
          empty="繰越未控除はありません。" render={(item) => <MoneyRow title={item.description}
            description={item.source_month.slice(0, 7)} balance={yen.format(item.amount)}
            onClick={item.source_type === "work_order" ? () => setSource({ type: item.source_type, id: item.source_id }) : undefined}/>}/>
        {canFinance && row.status === "DRAFT" && <form className="panel rental-stack" onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          const original = form.get("original");
          submit("adjustments", { version: row.version, amount: Number(form.get("amount")), description: form.get("description"),
            adjustment_of_id: Number(original) });
        }}>
          <h3>調整を追加</h3>
          <label>調整額（円、収納の訂正は正、控除の訂正は負）<input name="amount" type="number" step="1" required/></label>
          <label>理由<input name="description" required maxLength={255}/></label>
          <label>訂正元の精算明細 ID<input name="original" type="number" min="1" required/></label>
          <button className="secondary-btn" disabled={action.busy}>調整を登録</button>
        </form>}
        <h3>模擬送金</h3>
        <MoneyList rows={row.remittances} empty="模擬送金の記録はありません。" render={(item) =>
          <MoneyRow title={`模擬送金 · ${item.carried_forward ? "後続精算へ繰越" : remittanceStatuses[item.status]}`}
            description={`予定日 ${item.scheduled_date}${item.remitted_date ? ` · 実行日 ${item.remitted_date}` : ""}`}
            balance={yen.format(item.actual_amount ?? item.scheduled_amount)}/>}/>
        {canFinance && row.status === "FINALIZED" && !remitted && !carryOut && <form className="panel rental-stack" onSubmit={(event) => {
          event.preventDefault();
          submit("remit", { version: row.version, scheduled_date: pending?.scheduled_date ?? scheduled });
        }}>
          <label>模擬送金予定日<input type="date" value={pending?.scheduled_date ?? scheduled} required
            disabled={!!pending} onChange={(event) => setScheduled(event.target.value)}/></label>
          <div className="rental-controls">
            <button className="primary-btn" disabled={action.busy}>模擬送金を実行</button>
            {pending ? <button type="button" className="secondary-btn" disabled={action.busy}
              onClick={() => submit(`remittances/${pending.id}/cancel`, { version: pending.version })}>模擬送金予定を取消</button>
              : <button type="button" className="secondary-btn" disabled={action.busy || !scheduled}
                onClick={() => submit("remittances", { version: row.version, scheduled_date: scheduled })}>模擬送金を予定</button>}
          </div>
        </form>}
      </>;
    }}</RentalResult>
  </div>;
}

function RentalPeriod({ apiBase, month, accountRole, userId }) {
  const result = useRentalData(apiBase, `periods/${month}`);
  const action = useMoneyAction(apiBase);
  const canPrepare = settlementFinanceRoles.includes(accountRole);
  const canClose = canPrepare || settlementApprovalRoles.includes(accountRole);
  const labels = { OPEN: "未締め", PREPARED: "準備済み", CLOSED: "締め済み",
    REOPEN_REQUESTED: "締め済み", REOPENED: "未締め" };
  return <section className="panel rental-stack">
    <h2>賃貸月次締め</h2>
    <MoneyError action={action} refresh={result.retry}/>
    <RentalResult result={result}>{(row) => <>
      <p>{labels[row.status]}</p>
      {row.snapshot && <dl>{Object.entries({
        charges: "請求", payments: "入金", allocations: "消込", settlements: "精算",
      }).map(([key, label]) => <div key={key}>
        <dt>{label}</dt><dd>{number.format(row.snapshot[key].count)} 件 · {yen.format(row.snapshot[key].amount)}</dd>
      </div>)}</dl>}
      <div className="rental-controls">
        {canPrepare && ["OPEN", "PREPARED", "REOPENED"].includes(row.status) &&
          <button type="button" className="secondary-btn" disabled={action.busy}
            onClick={() => action.submit(`periods/${month}/prepare`, undefined, result.retry)}>
            {row.status === "PREPARED" ? "締めを再準備" : "締めを準備"}
          </button>}
        {canClose && row.status === "PREPARED" && row.snapshot && row.prepared_by !== userId &&
          <button type="button" className="primary-btn" disabled={action.busy}
            onClick={() => action.submit(`periods/${month}/close`, { id: row.id, version: row.version }, result.retry)}>締めを確定</button>}
        {row.status === "PREPARED" && row.snapshot && row.prepared_by === userId && <small>別のユーザーによる確定待ち</small>}
      </div>
    </>}</RentalResult>
  </section>;
}

function RentalSettlements({ apiBase, accountRole, userId }) {
  const canFinance = settlementFinanceRoles.includes(accountRole);
  const [month, setMonth] = useState(todayJst().slice(0, 7));
  const [contract, setContract] = useState(null);
  const [offset, setOffset] = useState(0);
  const [id, setId] = useState(null);
  const data = useRentalData(apiBase, `settlements?month=${month}&offset=${offset}`);
  const action = useMoneyAction(apiBase);
  if (id) return <SettlementDetails key={id} apiBase={apiBase} id={id} back={() => setId(null)}
    openSettlement={setId} onChange={data.retry} accountRole={accountRole} userId={userId}/>;
  return <div className="rental-stack">
    <form className="panel rental-stack" onSubmit={(event) => {
      event.preventDefault();
      action.submit("settlements/generate", { settlement_month: month, management_contract_id: contract }, (row) => {
        data.retry();
        setId(row.id);
      });
    }}>
      <label>精算月<input type="month" required value={month} onChange={(event) => {
        setMonth(event.target.value);
        setOffset(0);
      }}/></label>
      {canFinance && <>
        <ReferenceField apiBase={apiBase} label="生成する管理契約" resource="management-contracts"
          value={contract} setValue={setContract}/>
        <button className="primary-btn" disabled={action.busy || !contract}>精算を生成</button>
      </>}
    </form>
    {month && <RentalPeriod key={month} apiBase={apiBase} month={month} accountRole={accountRole} userId={userId}/>}
    <MoneyError action={action} refresh={data.retry}/>
    {month && <RentalResult result={data}>{(rows) => <>
      <MoneyList rows={rows} empty="この月の精算はありません。" render={(row) => <MoneyRow title={row.contract_code}
        description={settlementStatuses[row.status]} balance={`模擬送金予定 ${yen.format(row.payable_amount)}`}
        onClick={() => setId(row.id)}/>}/>
      <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
    </>}</RentalResult>}
  </div>;
}

function ContractFunds({ apiBase, contract }) {
  const [month, setMonth] = useState(todayJst().slice(0, 7));
  const result = useRentalData(apiBase, `funds/by-contract?month=${month || todayJst().slice(0, 7)}&management_contract_id=${contract}`);
  return <>
    <h3>オーナー資金の月次残高</h3>
    <label>所属月<input type="month" value={month} onChange={(event) => setMonth(event.target.value)}/></label>
    {month && <RentalResult result={result}>{({ items }) => items.length
      ? <RecordValues row={items[0]} fields={[
        ["opening_balance", "期首", "money"], ["monthly_in", "入金", "money"], ["monthly_out", "出金", "money"],
        ["closing_balance", "期末", "money"],
      ]}/>
      : <p>この月の資金記録はありません。</p>}</RentalResult>}
  </>;
}

function RentalFunds({ apiBase }) {
  const [contract, setContract] = useState("");
  const result = useRentalData(apiBase, "funds/summary");
  return <RentalResult result={result}>{(data) => {
    const checks = {
      unallocated: "未消込", deposit: "敷金", owner_allocation: "オーナー費目消込",
      settlement_fee_escrow: "管理料（預り金口座 OUT）", settlement_fee_company: "管理料（自社資金口座 IN）",
      settlement_repair: "修繕控除（預り金口座 OUT）", settlement_adjustment: "精算調整（預り金口座）",
      settlement_remittance: "模擬送金（預り金口座 OUT）", settlement_adjustment_company: "精算調整（自社資金口座）",
    };
    const selected = data.business_reconciliation.find((row) => String(row.management_contract_id) === contract);
    const differences = data.business_reconciliation.flatMap((row) =>
      Object.entries(checks).filter(([key]) => row[key].difference !== 0).map(([key, label]) => ({
        id: `${row.management_contract_id}-${key}`, contractId: row.management_contract_id,
        label, amount: row[key].difference,
      })));
    const independentChecks = { unidentified: "未識別資金", company_funds: "自社資金" };
    for (const [key, label] of Object.entries(independentChecks)) {
      const { difference } = data.independent_reconciliation[key];
      if (difference !== 0) differences.push({ id: key, label, amount: difference });
    }
    return <div className="rental-stack">
      <div className="rental-metrics">
        {data.accounts.map((account) => <div className="panel rental-metric" key={account.id}>
          <span>{account.account_name}</span><strong>{yen.format(account.balance)}</strong>
        </div>)}
        <div className={`panel rental-metric${data.reconciliation_difference ? " rental-error" : ""}`}
          role={data.reconciliation_difference ? "alert" : undefined}>
          <span>照合差額</span><strong>{yen.format(data.reconciliation_difference)}</strong>
        </div>
      </div>
      {data.accounts.map((account) => {
        const categoryFields = Object.entries(fundCategoryNames)
          .filter(([key]) => key in account.categories)
          .map(([key, label]) => [key, label, "money"]);
        return <div className="panel" key={account.id}>
          <h2>{account.account_name}の内訳</h2>
          {categoryFields.length
            ? <RecordValues row={account.categories} fields={categoryFields}/>
            : <p className="muted">内訳はありません</p>}
        </div>;
      })}
      <div className="panel">
        <h2>業務データとの照合</h2>
        <label>管理契約<select value={contract} onChange={(event) => setContract(event.target.value)}>
          <option value="">契約を選択</option>
          {data.business_reconciliation.map((row) => <option key={row.management_contract_id} value={row.management_contract_id}>
            {row.contract_code}
          </option>)}
        </select></label>
        {selected && <>
          <ContractFunds apiBase={apiBase} contract={contract}/>
          <MoneyList rows={Object.entries(checks).map(([id, label]) => ({ id, label, ...selected[id] }))}
          render={(check) => <MoneyRow title={check.label}
            description={`業務 ${yen.format(check.business_amount)} · 台帳 ${yen.format(check.ledger_amount)}`}
            balance={`差額 ${yen.format(check.difference)}`}/>}/>
        </>}
        {differences.length ? <ul className="rental-error" role="alert">{differences.map((row) =>
          <li key={row.id}>{row.contractId && `管理契約 ID ${row.contractId} · `}{row.label}の差額 {yen.format(row.amount)}</li>)}</ul>
          : <p>全 {data.business_reconciliation.length} 契約・未識別資金・自社資金の照合差額 {yen.format(0)}</p>}
      </div>
    </div>;
  }}</RentalResult>;
}

const cancellableRepairStates = ["RECEIVED", "ESTIMATED", "APPROVED", "ARRANGED"];
const repairStates = [...cancellableRepairStates, "COMPLETED", "INSPECTED", "COST_CONFIRMED", "CLOSED", "CANCELLED"];
const complaintStates = ["OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED"];
const urgencies = ["URGENT", "HIGH", "NORMAL", "LOW"];
const bearers = ["OWNER", "COMPANY", "TENANT"];
const placeFields = [["building_id", "建物", "@buildings"], ["unit_id", "部屋", "@units?"]];
const caseFields = [
  ["category", "分類", ["EQUIPMENT", "NOISE", "OTHER"]], ["urgency", "緊急度", urgencies],
  ["description", "内容", "requiredNotes"], ["assigned_user_id", "担当者", "@staff"],
];
const inspectionFields = [
  ["inspection_type", "点検種別", ["ROUTINE", "OTHER"]], ["inspection_date", "点検日", "date"],
  ["result", "判定", ["PASS", "FAIL"]],
  ["findings", "所見", "notes"], ["next_inspection_date", "次回点検日", "optionalDate"],
];
const caseResources = {
  "work-orders": {
    label: "修繕", name: (row) => row.work_order_code,
    fields: [...placeFields, ["received_date", "受付日", "date"], ...caseFields],
  },
  complaints: {
    label: "苦情", name: (row) => row.complaint_code,
    fields: [...placeFields, ["reporter_party_id", "申出者", "@parties?"],
      ["received_at", "受付日時（日本時間）", "datetime"], ...caseFields],
  },
  inspections: {
    label: "点検", name: (row) => showValue(row.inspection_type),
    fields: [...placeFields, ...inspectionFields],
  },
};
Object.assign(resources, caseResources);

const reapproveRepair = ["reapprove", "再承認", [["approved_amount", "再承認額（円）", "integer"]]];
const cancelRepair = ["cancel", "修繕を取り消す", [["cancellation_reason", "取消理由", "requiredNotes"]]];
const repairActions = {
  RECEIVED: [["estimate", "見積を記録", [["estimated_amount", "見積額（円）", "integer"], ["cost_bearer", "費用負担者", bearers]]]],
  ESTIMATED: [["approve", "承認", [["approved_amount", "承認額（円）", "integer"]]]],
  APPROVED: [["arrange", "手配", [["contractor_party_id", "協力会社", "@parties"], ["scheduled_date", "作業予定日", "date"]]]],
  ARRANGED: [["complete", "作業完了", [["completed_date", "完了日", "date"], ["actual_amount", "暫定実費（円）", "integer"]]]],
  COMPLETED: [["inspect", "検収", [["inspected_date", "検収日", "date"], ["findings", "所見", "notes"]]], reapproveRepair],
  INSPECTED: [["confirm-cost", "費用確定", [["actual_amount", "実費（円）", "integer"]]], reapproveRepair],
  COST_CONFIRMED: [["close", "修繕を終了", []]],
};
const convertComplaint = ["create-work-order", "修繕化", []];
const complaintActions = {
  OPEN: [["start", "対応開始", []]],
  IN_PROGRESS: [["resolve", "解決", [["resolution_summary", "対応結果", "requiredNotes"]]]],
  RESOLVED: [["close", "苦情を終了", []]],
};

const formatJstTimestamp = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo", dateStyle: "medium", timeStyle: "short",
});
function caseTimestamp(value) {
  return value ? formatJstTimestamp.format(new Date(/(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? value : value + "Z")) : null;
}
function casePlace(row) {
  return [row.building_name, row.unit_number && `${row.unit_number}号室`].filter(Boolean).join(" ");
}

function CaseList({ apiBase, tab, open, create }) {
  const [filters, setFilters] = useState({});
  const [offset, setOffset] = useState(0);
  const query = new URLSearchParams({ offset, ...filters });
  const result = useRentalData(apiBase, `${tab}?${query}`);
  const resource = caseResources[tab];
  const states = tab === "work-orders" ? repairStates : complaintStates;

  function filter(key, value) {
    setFilters((current) => {
      const next = { ...current };
      if (value) next[key] = value;
      else delete next[key];
      return next;
    });
    setOffset(0);
  }

  return <>
    <div className="panel rental-form">
      <div className="rental-fields">
        {tab !== "inspections" && [
          ["urgency", "緊急度", urgencies], ["status", "状態", states],
        ].map(([key, label, options]) => <label key={key}>{label}
          <select value={filters[key] || ""} onChange={(event) => filter(key, event.target.value)}>
            <option value="">すべて</option>
            {options.map((option) => <option key={option} value={option}>{showValue(option)}</option>)}
          </select>
        </label>)}
        <ReferenceField apiBase={apiBase} label="建物" resource="buildings" optional
          value={filters.building_id} setValue={(value) => filter("building_id", value)}/>
      </div>
      <div className="rental-controls">
        <button type="button" className="primary-btn" onClick={create}>{resource.label}を登録</button>
      </div>
    </div>
    <RentalResult result={result}>{(rows) => <>
      <MoneyList rows={rows} render={(row) => {
        const urgent = tab === "work-orders" && row.urgency === "URGENT" &&
          cancellableRepairStates.includes(row.status);
        const days = urgent ? Math.max(0, (Date.parse(todayJst()) - Date.parse(row.received_date)) / 86400000) : null;
        return <button type="button" className="rental-list-button" onClick={() => open(tab, row.id)}>
          <strong>{resource.name(row)}</strong>
          <small>{[casePlace(row), row.description, row.inspection_date, row.urgency && showValue(row.urgency),
            (row.status || row.result) && showValue(row.status || row.result)].filter(Boolean).join(" · ")}</small>
          {urgent && <strong className="rental-error">緊急 · 受付から {days} 日</strong>}
        </button>;
      }}/>
      <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
    </>}</RentalResult>
  </>;
}

function CaseDetails({ apiBase, resource, id, back, open }) {
  const result = useRentalData(apiBase, `${resource}/${id}`);
  return <>
    <div className="rental-controls">
      <button type="button" className="secondary-btn" onClick={back}>戻る</button>
    </div>
    <RentalResult result={result}>{(row) => <CaseRecord key={`${id}:${row.version}`}
      apiBase={apiBase} resource={resource} row={row} reload={result.retry} open={open}/>}</RentalResult>
  </>;
}

function CaseRecord({ apiBase, resource, row, reload, open }) {
  const [action, setAction] = useState(null);
  const repair = resource === "work-orders";
  const complaint = resource === "complaints";
  const actions = [...((repair ? repairActions : complaintActions)[row.status] || [])];
  if (repair && cancellableRepairStates.includes(row.status)) actions.push(cancelRepair);
  if (complaint && !row.work_order && ["OPEN", "IN_PROGRESS"].includes(row.status)) actions.push(convertComplaint);
  if (action) return <RentalForm apiBase={apiBase} resource={resource} record={row} action={action}
    onCancel={() => setAction(null)} onReload={reload}
    onSaved={(saved, target) => {
      if (target === resource) reload();
      else open(target, saved.id);
    }}/>;

  const details = repair ? [
    ["received_date", "受付日"], ["estimated_amount", "見積額", "money"], ["approved_amount", "承認額", "money"],
    ["actual_amount", row.cost_confirmed_at ? "確定実費" : "暫定実費", "money"],
    ["cost_bearer", "費用負担者"], ["settlement_eligibility", "精算参加可否"], ["settlement_state", "精算参加状況"],
    ["cost_confirmed_at", "費用確定日時"], ["approved_by", "承認者 ID"], ["contractor_party_id", "協力会社 ID"],
    ["scheduled_date", "作業予定日"], ["completed_date", "完了日"], ["inspected_date", "検収日"],
    ["inspected_by", "検収者 ID"], ["management_contract_id", "管理契約 ID"],
  ] : complaint ? [
    ["received_at", "受付日時"], ["reporter_party_id", "申出者 ID"], ["resolved_at", "解決日時"],
    ["resolution_summary", "対応結果"],
  ] : [...inspectionFields.map(([key, label]) => [key, label]), ["inspected_by", "点検者 ID"]];

  return <div className="panel rental-form">
    <h2>{caseResources[resource].name(row)}</h2>
    <RecordValues row={{
      ...row, location: casePlace(row), received_at: caseTimestamp(row.received_at),
      resolved_at: caseTimestamp(row.resolved_at), cost_confirmed_at: caseTimestamp(row.cost_confirmed_at),
      settlement_eligibility: row.settlement_eligible ? "対象" : "対象外",
      settlement_state: row.settlement_participated ? "参加済み" : "未精算",
    }} fields={[
      ["location", "建物・部屋"], ...(repair || complaint ? [
        ["status", "状態"], ["urgency", "緊急度"], ["category", "分類"], ["description", "内容"],
        ["assigned_user_id", "担当者 ID"],
      ] : []), ...details,
    ]}/>
    <div className="rental-controls">
      {actions.map((item) => <button type="button" key={item[0]} className="secondary-btn"
        onClick={() => setAction(item)}>{item[1]}</button>)}
      {row.complaint && <button type="button" className="secondary-btn" onClick={() => open("complaints", row.complaint.id)}>
        苦情 {row.complaint.complaint_code}
      </button>}
      {(row.work_order || row.work_order_id) && <button type="button" className="secondary-btn"
        onClick={() => open("work-orders", row.work_order?.id ?? row.work_order_id)}>
        修繕 {row.work_order?.work_order_code ?? row.work_order_id}
      </button>}
    </div>
    {repair && <div>
      <h3>検収記録</h3>
      <MoneyList rows={row.inspections} empty="検収記録はありません。" render={(inspection) =>
        <MoneyRow title={showValue(inspection.inspection_type)}
          description={`${inspection.inspection_date} · ${showValue(inspection.result)}`}
          onClick={() => open("inspections", inspection.id)}/>}/>
    </div>}
  </div>;
}

function RentalRepairs({ apiBase, initialTab }) {
  const [tab, setTab] = useState(initialTab);
  const [history, setHistory] = useState([]);
  const view = history.at(-1);
  const open = (resource, id) => setHistory((current) => [...current, { resource, id }]);
  const back = () => setHistory((current) => current.slice(0, -1));
  return <>
    <div className="rental-controls">
      {Object.entries(caseResources).map(([key, resource]) =>
        <button type="button" key={key} className="secondary-btn" aria-pressed={tab === key} onClick={() => {
          setTab(key);
          setHistory([]);
        }}>{resource.label}</button>)}
    </div>
    {view?.id ? <CaseDetails key={`${view.resource}:${view.id}`} apiBase={apiBase}
      resource={view.resource} id={view.id} back={back} open={open}/>
      : view ? <RentalForm apiBase={apiBase} resource={view.resource} onCancel={back}
        preset={{ received_date: todayJst(), inspection_date: todayJst(), urgency: "NORMAL" }}
        onSaved={(row, resource) => setHistory([{ resource, id: row.id }])}/>
        : <CaseList key={tab} apiBase={apiBase} tab={tab} open={open}
          create={() => setHistory([{ resource: tab }])}/>}
  </>;
}

function OwnerSummary({ apiBase }) {
  const result = useRentalData(apiBase, "owner/summary");
  return <RentalResult result={result}>{(data) => {
    const actual = data.latest_actual_remittance;
    const scheduled = data.latest_scheduled_remittance;
    return <section aria-labelledby="owner-summary">
      <h2 id="owner-summary">今月の模擬送金（{data.month.slice(0, 7)}）</h2>
      <div className="rental-metrics">
        <div className="panel rental-metric"><span>最新の模擬送金実績</span>
          <strong>{actual ? yen.format(actual.actual_amount) : "実績なし"}</strong>
          {actual && <small>{actual.remitted_date}</small>}
        </div>
        <div className="panel rental-metric"><span>最新の模擬送金予定</span>
          <strong>{scheduled ? yen.format(scheduled.scheduled_amount) : "予定なし"}</strong>
          {scheduled && <small>{scheduled.scheduled_date}</small>}
        </div>
        <div className="panel rental-metric"><span>年間累計の模擬送金額</span>
          <strong>{yen.format(data.annual_remitted_amount)}</strong>
        </div>
        <div className="panel rental-metric"><span>{data.cumulative_balance_label}</span>
          <strong>{yen.format(data.cumulative_balance)}</strong><small>{data.cumulative_balance_note}</small>
        </div>
        <div className="panel rental-metric"><span>管理戸数・入居率</span>
          <strong>{number.format(data.managed_unit_count)} 戸 · {percent.format(data.occupancy_rate)}</strong>
          <small>入居 {number.format(data.occupied_unit_count)} 戸</small>
        </div>
      </div>
    </section>;
  }}</RentalResult>;
}

function OwnerList({ apiBase, resource, render, empty }) {
  const [offset, setOffset] = useState(0);
  const separator = resource.includes("?") ? "&" : "?";
  const result = useRentalData(apiBase, `owner/${resource}${separator}offset=${offset}`);
  return <RentalResult result={result}>{(rows) => <>
    <MoneyList rows={rows} render={render} empty={empty}/>
    <Pager offset={offset} count={rows.length} setOffset={setOffset}/>
  </>}</RentalResult>;
}

function OwnerSettlement({ apiBase, id, openSettlement }) {
  const result = useRentalData(apiBase, `owner/settlements/${id}`);
  return <RentalResult result={result}>{(row) => <>
    <div className="panel rental-metric">
      <h3>{row.settlement_month.slice(0, 7)} · {row.contract_code}</h3>
      <RecordValues row={{
        ...row, management_fee: 0 - row.management_fee, approved_expenses: 0 - row.approved_expenses,
        adjustment_amount: 0 - row.adjustment_amount,
      }} fields={[
        ["opening_available_balance", "期首残高", "money"],
        ["collected_income", "収納額", "money"], ["management_fee", "管理料", "money"],
        ["approved_expenses", "修繕控除", "money"], ["adjustment_amount", "調整額", "money"],
        ["payable_amount", row.carry_out ? "確定時の送金可能額" : "模擬送金予定額", "money"], ["closing_available_balance", "期末残高", "money"],
        ["outstanding_expense_balance", "未控除費用", "money"],
      ]}/>
    </div>
    {row.carry_out && <MoneyRow title="後続精算へ繰越" balance={yen.format(row.carry_out.amount)}
      onClick={() => openSettlement(row.carry_out.settlement_id)} actionLabel="繰越先の精算を開く"/>}
    <h3>精算明細</h3>
    <MoneyList rows={row.lines} empty="精算明細はありません。" render={(line) => <MoneyRow
      title={settlementLineLabels[line.line_type] || line.line_type}
      description={[line.description, line.source_month?.slice(0, 7)].filter(Boolean).join(" · ")}
      balance={yen.format(["MANAGEMENT_FEE", "REPAIR", "ADJUSTMENT"].includes(line.line_type)
        ? 0 - line.amount : line.amount)}/>}/>
    <h3>模擬送金履歴</h3>
    <MoneyList rows={row.remittances} empty="模擬送金の記録はありません。" render={(item) => <MoneyRow
      title={item.carried_forward ? "後続精算へ繰越" : remittanceStatuses[item.status]} description={item.remitted_date || item.scheduled_date}
      balance={yen.format(item.carried_forward ? row.carry_out.amount : item.actual_amount ?? item.scheduled_amount)}/>}/>
  </>}</RentalResult>;
}

function OwnerPortal({ apiBase }) {
  const [settlementId, setSettlementId] = useState(null);
  const [showHistory, setShowHistory] = useState(false);
  return <div className="rental-stack owner-portal">
    <p className="rental-disclaimer">共有サンプル環境です。表示データは架空で、送金はすべて模擬送金です。</p>
    <OwnerSummary apiBase={apiBase}/>
    <section aria-labelledby="owner-properties">
      <h2 id="owner-properties">物件・入居状況</h2>
      <OwnerList apiBase={apiBase} resource="properties" empty="現在所有する部屋はありません。"
        render={(row) => <MoneyRow title={`${row.building_name} ${row.unit_number}`}
          description={statuses[row.occupancy_status]}
          balance={row.rent_amount == null ? "賃料 —" : `賃料 ${yen.format(row.rent_amount)}`}/>}/>
      <button type="button" className="secondary-btn" aria-expanded={showHistory}
        onClick={() => setShowHistory(!showHistory)}>管理契約の履歴</button>
      {showHistory && <OwnerList apiBase={apiBase} resource="properties?history=true" empty="管理契約の履歴はありません。"
        render={(row) => <MoneyRow title={`${row.building_name} ${row.unit_number}`}
          description={row.contract_code} balance={`${row.valid_from} 〜 ${row.valid_to || "—"}`}/>}/>}
    </section>
    <section aria-labelledby="owner-settlements">
      <h2 id="owner-settlements">確定済みの精算</h2>
      <div hidden={settlementId !== null}>
        <OwnerList apiBase={apiBase} resource="settlements" empty="確定済みの精算はありません。"
          render={(row) => <MoneyRow title={`${row.settlement_month.slice(0, 7)} · ${row.contract_code}`}
            description={row.settlement_code} balance={row.carry_out ? `後続精算へ繰越 ${yen.format(row.carry_out.amount)}`
              : `模擬送金予定 ${yen.format(row.payable_amount)}`}
            onClick={() => setSettlementId(row.id)} actionLabel="精算詳細"/>}/>
      </div>
      {settlementId !== null && <div className="rental-stack">
        <div className="rental-controls"><button type="button" className="secondary-btn"
          onClick={() => setSettlementId(null)}>精算一覧に戻る</button></div>
        <OwnerSettlement key={settlementId} apiBase={apiBase} id={settlementId} openSettlement={setSettlementId}/>
      </div>}
    </section>
    <section aria-labelledby="owner-repairs">
      <h2 id="owner-repairs">修繕履歴</h2>
      <OwnerList apiBase={apiBase} resource="repairs" empty="修繕履歴はありません。"
        render={(row) => <div className="owner-repair rental-metric">
          <strong>{row.building_name} {row.unit_number}</strong>
          <small>{statuses[row.category]} · {statuses[row.status]}</small>
          <RecordValues row={row} fields={[
            ["cost_bearer", "費用負担"], ["estimated_amount", "見積額", "money"],
            ["approved_amount", "承認額", "money"], ["actual_amount", "実費", "money"],
            ["completed_date", "完了日"],
          ]}/>
        </div>}/>
    </section>
  </div>;
}
