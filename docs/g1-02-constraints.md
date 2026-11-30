# G1-02 実装制約・機構選択記録（docs/g1-02-constraints.md）

対象: 凍結仕様 sumaiboard-g1-02-spec-20261129.md V1.0（SHA-256
308a145d29a0a9360ec02e59595d7fa1a8f55c4578dde0256f955fb485b0b00c）。
本書は仕様を変更しない。仕様が機構の選択を委ねた箇所（M-46 等）について、
本パッケージで採用した機構と、その根拠・開示事項を記録する。
（返工 R1 で全面改訂: 首審 NO-GO の M-01〜M-41 への対応を反映。）

## 1. M-46 機構選択（一意性・部分一意の実装方式）

| 対象 | 採用機構 |
|---|---|
| 精算 active_month_key（REGULAR/FINAL × SUBMITTED/APPROVED/FINALIZED の一意） | 生成列 `active_month_key`（該当時のみ `contract_id:YYYY-MM`、他は NULL）+ UNIQUE(tenant_id, active_month_key)。移行前に重複スキャンし、重複があれば移行を停止して報告（自動修復しない）。スキャンの重複判定は生成列と同一の判据（tenant_id + `LEFT(settlement_month,7)`）に統一 |
| 資金口座デフォルト（tenant × account_type × 用途） | 生成列 `default_collect_key` / `default_payout_key`（フラグ=1 の時のみ `account_type:COLLECT|PAYOUT`）+ 各 UNIQUE。デフォルト資格（ACTIVE + CAN_COLLECT/CAN_PAYOUT）は CREATE/PATCH 共通の検証関数で統一判定 |
| 資金口座の銀行識別一意（仕様 5.2） | 生成列 `bank_identity_key`（status<>'CLOSED' かつ bank_code NOT NULL の時のみ `bank_code:branch_code:type:number`、他は NULL）+ UNIQUE(tenant_id, bank_identity_key)。名義はキーに含めない。移行 v5 で生成列表達式自体も検証する |
| 手数料控除 effective_key | 生成列（EFFECTIVE かつ amount>0 の時のみ `settlement_line_id:root_accrual_id`）+ UNIQUE |
| 手数料発生 root_key | 生成列（ORIGINAL のみ `contract_id:YYYY-MM:fee_item`）+ UNIQUE |
| 月次 disposition current_key | 生成列（CONFIRMED の時のみ）+ UNIQUE。INVALIDATED で解放 |
| 移行明細 root_identity_key | 生成列（ROOT のみ source_identity_key）+ UNIQUE。バッチ跨ぎで一意。source_identity_key は `{source_system}:{source_namespace}:{object_category}:{source_record_key}` の4節形式で、各節に ':' を含めない |
| 生成列の月表記 | `LEFT(date, 7)` を使用。`DATE_FORMAT(..., '%Y-%m')` はアプリの DB ラッパ（`?`→`%s` 置換）と pymysql の `%` 書式解釈と衝突するため不採用（実装上の制約であり、キー意味は同一） |
| 送金先の単一 ACTIVE 選定（仕様 5.4） | payee（関係者）行を `FOR UPDATE` でロックしてから確定する直列化機構。前任 ACTIVE は新 ACTIVE の effective_from で RETIRED 化。未来効力の ACTIVE が既にある場合は競合として拒否 |
| 手動振替の冪等性（仕様 5.5） | クライアント申告の `idempotency_key` から決定的に導出する transaction_group_id（`TR-` + SHA-256(key) 先頭32桁）。同一キーの再送は既存記帳を返し、二重記帳しない |
| 条項ゲートの直列化（仕様 4.3） | 対象 unit 行を id 昇順に `FOR UPDATE` ロックしてから判定（デッドロック回避と判定の一貫性） |
| 移行 v5 のスキーマ検証 | 既存列の型・一意インデックスの列構成・生成列表達式・CHECK 句を information_schema と照合し、不一致は移行を中止して明示する。式の比較は MySQL の再描画（バッククォート・文字セット導入子・括弧・空白・大小）を正規化して行うため、v5 の再実行（中断復旧）が自己検証で誤停止しない |

## 2. ゲートとカットオーバーの登録（仕様 4.3 / 15.3）

- `share_settlement_enabled=false` を system_configs に登録（G1 全期間 false）。
- 共有ゲートの進入点: 管理契約の有効化、精算の生成、精算の確定（再検査）。
  いずれも `g102_assert_share_gate` を通る。EXPLICIT な部屋で対象期間に
  持分カバー空白がある場合は代表者 100% へフォールバックせずエラーとする
  （仕様 4.2）。持分判定は期間を境界で分割し、断片ごとに「非空・合法な
  分数・合計=1・単一権利主体」を検証する（fail-closed。0分母等の不正行は
  500 にせず違反として扱う）。
- カットオーバー登録: `cutover:management_fee` / `cutover:expenses` /
  `cutover:remittance` を system_configs に登録（値は未設定=null）。
  実カットオーバーは G1-03 以降。

## 3. 再計算エンドポイントの解釈（仕様原文への準拠、返工 R1 で改訂）

`GET /api/rental/g102/recalc/management-fee`（仕様 6.2）:
- 債権根（root）ごとの as-of 表示（指定月末時点の累積）。根の集合は
  period_month ≤ 指定月、回収事実は精算月 ≤ 指定月、処分は
  accounting_month ≤ 指定月に限定する。
- A = 根ファミリーの発生合計（ORIGINAL + その CORRECTION/REVERSAL、
  符号付き）
- R = EFFECTIVE 控除（精算経由）+ EXTERNAL_RECOVERY 処分
  − 過回収クレジットの決済純額（movements の OFFSET/REPAYMENT と
  MOVEMENT 逆転の符号付き合計。movements が無い根は settled_amount
  キャッシュにフォールバック）
- W = WRITE_OFF 処分の合計
- L = 未決済クレジット残高（movements から算出。PARTIALLY_SETTLED を含む）
- B = A − R − W + L
- 併せて accounting_view（記帳期間ビュー: 指定月に記帳された発生、
  指定月精算で効力を持った控除、指定月に記帳された処分）を返す。

`GET /api/rental/g102/recalc/expense-liability`（仕様 7.4）:
- C = 確定費用額、F = 履行純額（ACTUAL 支払の逆転控除後。OPENING は
  historical_paid_amount を履行として数える）、U = C − F
- Q = 予約残高 = 予約額 − movements の符号付き合計
- N = 未履行のうち予約でカバーされない部分、N_new = N − W_t − T
  （負になる場合は anomaly フラグを立てる）
- W_t = 履行 pending のうち振替（withdrawal）経由の消費を差し引いた
  振替待ち分、T = 返金クォータ残高（Σ t_quota − Σ consumed、行ごと）
- P = COMPANY_FUNDS の ACTUAL 支払純額 + OPENING の
  opening_receivable_amount、R = 立替回収（ADVANCE_RECOVERY 記帳額 +
  TENANT_PAYMENT_ALLOCATED の matched 分 + REVERSAL 記帳額）
- L = 立替未回収残高、D = P − R + L + T

## 4. その他の機構選択

- 変更（amendment）: 変更種別ごとのフィールドホワイトリストで検証し、
  スナップショットは before/after の完全形で保存する。確定時は同一契約・
  同一効力日の PENDING を全て合成して1つの新条項バージョンを作る
  （R3-01。同日既存バージョンがある場合は差し替えとして SUPERSEDED 化）。
  過去日への挿入では後続バージョンの境界のみを再構築し、後続の
  スナップショット内容は変更しない。効力日当日に効力を持つバージョン
  だけが契約ミラーへ反映される。本人性の変更（所有者・借主等）は
  ハードリジェクトし、新契約を案内する。FEE_TERMS の fee_plan_id 変更時は
  バージョンとスナップショットを fee_plans 行から導出する（クライアント
  申告値を信用しない）。CONTACT_TERMS の変更対象は contact_note
  （200字以内、スナップショット内の証跡項目）とする。
- ファイルリンク: link_role / visibility_class は仕様の列挙値のみ許可。
  リンク解除の可否はクライアント申告ではなく実在事実から導出する
  （確定済精算・確定済 disposition のある契約、POSTED 以上の移行バッチ、
  BANK_EVIDENCE、原価確定済の作業指示は解除不可）。ファイル登録は
  実ファイルの SHA-256 とサイズをサーバ側で再計算して照合する。
- 移行バッチ取消: RECONCILED/POSTED から、取消承認参照と、POSTED 明細
  全件を覆う更正証跡（stored_files への実ファイル登録）が揃った場合のみ。
  取消は符号反転した CORRECTION 明細を生成し（ROOT の同一性は解放
  しない）、原明細は REVERSED、バッチは REVERSED とする。
- 資金口座の閉鎖ブロッカー（G1-02 段階の集合）: 残高非ゼロ、
  UNALLOCATED な入金の存在、口座番号で対応付けられる未完了の送金義務。
  送金実行エンジン（G1-03）導入時に義務側の対応付けは拡張される。
  閉鎖と同時にデフォルトフラグを同一トランザクションで解除する。
- 資金口座の銀行識別: 識別キーは（銀行コード・支店コード・預金種別・
  口座番号）の組。名義は識別に含めない。閉鎖済み口座と同一識別の再登録は
  生成列が NULL になるため一意制約に触れず許可される（作成応答で警告）。
  台帳記帳がある口座の識別4項目は変更不可（名義のみの変更は可）。
  銀行項目は ASCII 数字の完全一致正規表現で検証する。
- 口座番号の完全表示は main.py の専用エンドポイント
  （ステップアップ認証＋役員/本部財務＋監査＋no-store）でのみ行い、
  通常の GET は末尾3桁マスク。監査詳細には口座番号の完全形を残さない
  （変更フィールド名とマスク値のみ）。旧来の資金系 GET が口座番号を
  返していないことは走査で確認済み（M-12）。
- 店舗（branches）: 状態は ACTIVE / CLOSED のみ。閉鎖は配下の建物と
  ACTIVE な管理契約が無い場合のみ可（ブロッカー件数を返す）。

## 5. DEFERRED（本パッケージ外として明示）

- DM-11 / DM-12: 月次締め（month_closes）の書込マトリクスは G1-03/G1-05。
  本パッケージでは month_closes を変更しない（読取りのみ）。
- 手数料控除の精算連動・費用支払の実行・送金実行の記帳エンジン: G1-03。
  本パッケージはテーブル・サービス・再計算（読取り）まで。
- 敷金充当の記帳: G1-03。本パッケージは deposits への custodian_party_id
  付与と deposit_applications テーブルまで。
- branch_id の NOT NULL 化: BP-21 の適格性トリガーにより G1-05。
  本パッケージでは NULL 許容 + MAIN バックフィルのみ。
- lease_parties の書込経路（画面/API）: G1-05。本パッケージはテーブルと
  leases ミラーからのバックフィルのみ。
- UNITS 変更（amendment）の management_contract_units への同期: G1-05 の
  ライフサイクルで実施。本パッケージではスナップショット記録まで。
- 条項バージョン・変更の CHECK 制約は、新規インストールでは移行 v5 の
  実行によって付与される（CREATE TABLE 直後に移行が続く構成）。
