# G1-03 实现映射（N-03 / RW-6）

冻结概念 → 正本事实表 → 派生缓存/派生值 → 状态语义 → 代码落点。
原则：**正本**是唯一可写事实来源；**派生**一律可由正本复算，缓存与正本不一致时以复算为准（各守恒/双算闸门即按此工作）。代码落点以 `backend/domain_g103.py` 为主，旧入口在 `backend/rental.py`，画面在 `frontend/src/rental.jsx`（G103Admin）。

| # | 冻结概念 | 正本事实表 | 派生缓存 / 派生值 | 状态语义要点 | 代码落点 |
|---|---|---|---|---|---|
| 1 | 银行明细取込 | `bank_statement_files`、`bank_statement_lines` | `bank_statement_line_parses`（解析は行の解釈バージョン、再解析で新行追加） | 文件 HELD 行が残る間 CONFIRMED 不可（EX-13）；行の判定は `bank_transaction_sources` の judge 事実 | domain_g103 取込節（upload/precheck/confirm/judge/reparse）、rental.jsx 取込面板 |
| 2 | 银行取引・証拠 | `bank_transactions`、`bank_transaction_sources`、`bank_evidences` / `bank_evidence_lines` | 行⇔事実の關聯は sources が正本；parse は複合 FK で自 raw 行に限定（RW-6 v12） | classify/convert/isolate/match-out が現金事実化の唯一経路；cutoff 以前行は証拠關聯のみ（EX-27） | domain_g103 银行取引節、match-out は試行照合の入口 |
| 3 | 入金 | `payments` | `payments.management_contract_id` は**派生缓存**（現在帰属の複写、M-22 で全書込経路が同期） | 入金状態（UNALLOCATED/前受/消込済）は `payment_state103` が帰属+消込から派生 | rental.py payments 表、domain_g103 `payment_state103` |
| 4 | 帰属 | `payment_attributions`（現在行＋履歴） | 入金の契約缓存（#3） | basis_kind（OPENING/AUTO/MANUAL…）が根拠；消込有効中は変更不可（EX-07⑤、EX-14） | domain_g103 attributions / sync-opening / clear |
| 5 | 消込 | `payment_allocations`（取消は取消事実で表現、行は消えない） | 請款 status・入金状態は派生 | 冪等キー＋契約整合＋期間ロックが授権経路；候補は fingerprint 付き承認制 | domain_g103 allocations / candidates / auto-run |
| 6 | 管理費計画・条項 | `fee_plans`（版）＋ `contract_terms_versions` の条項スナップショット | ACTIVE 版ポインタは参照用；計算は**スナップショットが正本**（M-27） | 版激活は executive；ACTIVE 版の料率改定不可（旧入口も遮断、M-31） | domain_g103 fee 節、rental.py fee-plans CRUD 遮断 |
| 7 | 管理費発生・差額・返還 | `management_fee_accruals`、`management_fee_credits` / `management_fee_credit_movements`、`management_fee_repayments`、`management_fee_dispositions` | 家族残高 B は発生−回收−W＋L の派生（fee family 復算） | credits は OPEN→SETTLED の状態機械；返還は起票/承認/確認の三段（RW-6 で credit/口座/ledger/movement に FK） | domain_g103 fee 節（recalculate/difference/dispositions/repayments） |
| 8 | 精算 | `owner_settlements`（FINALIZED 行＋calculation_snapshot が正本）＋ `settlement_lines` | payable は明細＋スナップショットから派生；承認ハッシュは来源事実スナップショットを束縛（M-37） | DRAFT→提出→承認→FINALIZED；来源変化で承認失効（EX-20） | domain_g103 settlements 節 |
| 9 | 送金義務 | `remittance_obligations` | `obligation_dimensions`（**純派生・テーブルなし**：試行/証拠/台帳/差額から毎回復算）；行の status は復算結果の缓存 | CONFIRMED ⟺ F＋P_d＝O ∧ H＝0 ∧ D＝0（EX-31）；**UNKNOWN は現金 H と独立した実行未決占用（`unresolved_unknown`）でも保持される（RW-8 M-06）**；守恒の現金恒等式は ARRIVAL_SHORTFALL（未出帳の非現金差額）を両辺から除く（RW-8 M-05）；重複出帳検知で frozen_at 凍結（EX-23） | domain_g103 `obligation_dimensions` / `assert_conservation103`（§8.7） |
| 10 | 送金試行・批次・結果 | `remittance_attempts`、`remittance_batches`、`bank_evidence_lines`（実績の正本） | `batch_status` は行派生（全記録済=RESULT_RECORDED、一部 UNKNOWN=PARTIALLY_UNKNOWN、EX-06） | 試行 result は一度確定したら上書き不可；UNKNOWN は占用保持・再送不可（EX-22/30） | domain_g103 batches / results import 節 |
| 11 | 送金差額 | `remittance_differences` ＋ `remittance_difference_dispositions`（P_d の正本） | D（未処置）/P_d（処置済）は差額行＋処置行から派生 | 処置は executive＋負担者＋証拠必須（EX-05/24/31）；RW-6 で obligation/attempt に FK | domain_g103 differences resolve |
| 12 | 立替・返還義務 | `advance_refund_obligations` ＋ `advance_obligation_reductions`（RW-6 で obligation_id FK） | 残額 L は義務−減額事実の派生 | 精算抵扣/直接返還の双方が同一残額を消費 | domain_g103 settlements / fee 節 |
| 13 | 費用・責任 | `expense_items`、`expense_liabilities` | 数量 C/F/U/Q/N/W_t/T/D は `expense_quantities103` の**純派生**（支払/精算/保留事実から復算、M-25/26） | 確定＝CONFIRMED＋confirmed_at（M-24）；split 異常は NOT_CONSUMABLE | domain_g103 expense 節 |
| 14 | 付款指示・実績 | `expense_payment_instructions` / `…_lines`（授権の正本）、`expense_payments`（現金事実の正本） | 指示可能額は数量−占用（他指示）の派生 | 承認≠起票人；実行は承認額内のみ、銀行実績の乖離は異常事実として登記（EX-16） | domain_g103 instructions / abnormal-executions |
| 15 | 保留・振替源 | `expense_reservations`（Q）、`liability_fulfillments`（W_t pending 事実）、退款行の t_quota | 各残額は消費事実から派生、二重消費は授権経路で遮断（EX-19） | 資金源は当該責任所属の事実のみ有効（M-07） | domain_g103 `validate_instruction_line` |
| 16 | 借主返還 | `tenant_refund_records` | 返還可能残額は 入金−消込純額−承認占用 の派生（M-23 統一門） | 起票（DRAFT）→別 executive 承認（スナップショット束縛）→証拠付き実行（M-33） | domain_g103 tenant-refunds 節 |
| 17 | 振替 | `fund_transfer_instructions` ＋ 両脚の台帳/履行事実 | 振替状態は脚事実から派生 | 跨性質は executive 確認必須；脚の記账は期間ロック内 | domain_g103 transfers 節 |
| 18 | 検針 | `utility_meters`、`meter_readings`（revision 鏈が正本） | `meter_readings.current_key`（生成列＝系列身份：billing_unit_key＋meter_id＋revision、RW-5 指紋口径、RW-6 v12 で検証接続）；`billing_unit_key` は系列粒度の缓存 | 更正は新 revision＋旧 charge 取消のみ（EX-28/30）；系列指紋は検針集合＋料金版＋基本費帰属の全体から生成（基本費のみ系列も固定値でなく実指紋、RW-8 M-11）；有効消込または確定済精算のある charge の直接取消は遮断（RW-7/RW-8 M-11）；基本料は計費単位に月 1 回 | domain_g103 utility 節、rental.py 迁移 v11/v12 |
| 19 | 料金計画 | `utility_tariff_plans`（版） | 月末段版が当月の正本（EX-08 の最低費・税も同口径） | 計画作成は manager、計算は版スナップショット | domain_g103 utility 節 |
| 20 | 月締 | `month_closes`（snapshot_version 鏈、最大版行が現在の正本） | `month_snapshot103` の内容は締め時点事実の凍結複写 | OPEN→PREPARED→CLOSED、cancel は origin（OPEN/REOPENED＋事項清単）へ復元（EX-26）；PREPARED/CLOSED への書込は 423＋scope 限定更正 | domain_g103 close 節、`lock_periods` |
| 21 | 切替 | `system_configs`（cutover_state:{domain}）＋ `g103_cutover_transitions` | 双算照合は派生検証（新モデル精算 vs `legacy_f03_payable`）、結果は遷移記録に保存 | 領域単位の全有全無；契約 READY は標記のみで全局を動かさない（M-10）；不一致は ACTIVATED を 422 で遮断（EX-32 系＝§12.1） | domain_g103 cutover 節 |
| 22 | 期初導入 | `migration_batches` / `migration_batch_items`（Gate G1-B 口径） | 落位先は台帳（OPENING_BALANCE）・帰属・義務等の通常事実（source 種別で区別） | 登記→検証→executive 確認→POSTED の生命週期（M-32）；**cutoff 境界は POSTED 批次のみが定める（未承認批次は境界を拡張しない、RW-8 M-21）**；現金落位は期初残高一箇所のみ（二重計上なし、EX-09） | domain_g103 opening 節、rental.py 期初表 |
| 23 | 照合 | `fund_account_reconciliations` ＋ 未識別処置行 | 水位（watermark）は取込事実から派生；批准は水位＋明細スナップショットを束縛（M-19） | 確定後に対象月へ遅到記账があると処置は INVALIDATED（EX-25） | domain_g103 reconciliations 節 |
| 24 | 帳票 | 生成物は `stored_files`（版履歴の正本）＋帳票リンク行 | PDF/JSON は事実からの派生物（再生成は新版、旧版は履歴に残る、M-29） | 計算書は精算事実、年次集計は bank_value_date 軸（M-28） | domain_g103 reports 節 |
| 25 | 資金台帳 | `fund_ledger_entries`（全現金移動の正本・追加のみ） | 口座残高は台帳の派生（行に残高を持たない） | 出帳/入帳は来源種別＋来源 ID で事実へ逆引き可能（守恒復算の基盤） | rental.py 台帳表、domain_g103 各節が書込 |

## 補記

- **期間ロック**（`lock_periods`）：月締状態を参照する全財務書込の共通門。scope トークンは現在有効行の `origin_scope_ref` 構造化条目との精確一致でのみ授権（M-18）。
- **切替遮断**（rental.py `refuse_if_cutover_activated` 等）：旧入口は G1-03 領域が ACTIVATED の対象に並行書込できない（M-31）。
- **守恒の検証面**：送金は BP-06 三次元（履行/現金/占用）を `obligation_dimensions` と DB 事実の独立復算（RW-6 M-14 套件）で常時照合する。
