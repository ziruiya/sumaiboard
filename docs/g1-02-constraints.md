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
  スナップショットは before/after とも「変更されたフィールドの部分集合」
  のみを保存する（R4 / M-03-R1-R1: 完全形スナップショットは変更差分の
  証跡にならないため GPT 第3ラウンド裁決で部分集合意味論に統一）。確定時は同一契約・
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

## 6. 返工 R4 の機構選択（GPT 第3ラウンド残余 24 件への対応）

- 条項の消費入口（M-01-R1-R1）: 精算計算（calculate_settlement）が唯一の
  消費入口であり、精算月時点で効力を持つ条項バージョンを版連鎖から
  解決してそのスナップショットで計算する。将来バージョンの確定は
  ミラーを切り替えず、対象月の精算生成時に自動で新条項が適用される。
- DESTINATION の payee 変更（M-03-R1-R1）: payee_party_id は DESTINATION
  変更でのみ変更でき、新 payee について ACTIVE な送金先バージョンとの
  同時指定（ペア検証）を必須とする。他 payee の送金先との組合せは拒否。
- FINALIZED 月ゲート（M-04-R1-R1）: 管理費精算が FINALIZED の月内に
  効力日を持つ amendment は、登録時と確定時の双方で拒否する
  （amendment 書込経路のみに適用する狭いゲート）。
- 持分ゲートのロック順序（M-06-R1-R1）: 契約行 → unit 行（id 順）→
  割当て行の順に FOR UPDATE を取得し、割当て集合はロック取得後に
  読む。replace_shares / 精算生成・確定 / 契約有効化は同一順序に従う。
- 持分期間の内部切断（M-07-R1-R1）: 既存期間の内部に新期間を置く場合、
  左区間は切断、右区間は複製して存続させる。右区間の静默な消失は禁止。
- 性質変換の統一事実プールと二名制御（M-10-R1-R1）: SETTLEMENT /
  DEDUCTION は同一の root 控除プール＋精算プールで合算検証する
  （SETTLEMENT 変換はその精算の EFFECTIVE 控除へ按分して root プールに
  帰属させる）。ACCRUAL は「回收済み資金」を証明しないため変換来源に
  できない。異種別変換は hq_finance が登記（監査表への指紋付き記録のみ、
  台帳は作らない）し、executive（登记者と別人）が同一ペイロードで
  確認した時点で初めて台帳ペアを生成する。冪等キーの指紋は金額・口座・
  日付・理由・business_ref・management_contract_id・fund_category の
  全体に束縛される。
- 口座閉鎖の帰属別検証（M-11-R1-R1）: 閉鎖可否は口座全体の純額ではなく
  （契約×資金区分）帰属ごとの残高と、契約帰属の無い分録（未照合）の
  有無で判定し、ブロッカーは帰属単位で列挙する。
- 移行の目標事実認領（M-13-R1-R1）: 同一の landed fact を指す POSTED
  ROOT は1件のみ（記帳トランザクション内で検証）。CORRECTION の検証は
  登記メタデータではなく実在の領域更正事実による（M-14-R1-R1）:
  ACCRUAL root なら original_accrual_id が root の target を指し金額が
  一致する accrual REVERSAL 行、FUND_ENTRY root なら reversal_of_id が
  root の target を指し金額が一致する台帳行。累計冲销は root の
  posted_amount を上限とする。検証できない CORRECTION は POSTED に
  ならず、したがって REVERSED の根拠にもならない。
- disposition の再検証（M-16-R1-R1）: 証跡は「対象月以前の全ての未清
  root」を含む。CONFIRMED 済み SKIPPED は、その後の事実追加で前提が
  崩れた場合に revalidate 経路で INVALIDATED に遷移する。
- 来源使用量の純額化（M-17-R1-R1）: REVERSAL movement は reversal_of_id
  を辿って原 movement の来源に帰属させ、金額で差し引く。全来源（契約
  横断）で合算し、異常は当該来源に触れた root の再計算でのみ報告する。
- 費用数量の純額口径（M-18-R1-R1）: 部分冲销は金額で差し引く（行単位の
  除外はしない）。W_t の振替は ADVANCE_RECOVERY＋source_kind=ALLOCATION
  の行が payment_id で実際の支払行を指す場合にのみ成立し、支払行の
  実効額と割当ての pending 残額の双方で上限を掛ける。L の清償は
  settlement_lines の ADJUSTMENT 事実（ADVANCE_REFUND_OBLIGATION）と
  ADVANCE_REFUND_OBLIGATION_CORRECTION の OUT 分録（義務の減額事実）を
  読む。義務金額の直接 UPDATE を証跡にすることは禁止。
- 参照関係マトリクス（M-23-R1-R1-R1、返工 R5 で機械生成化）: 全参照列の
  逐表・逐列マトリクスは `docs/g1-02-reference-matrix.md` に置く。
  `scripts/generate_reference_matrix.py` が information_schema の
  KEY_COLUMN_USAGE から DB 外部キー列を全量列挙し（生成時の実測:
  DB_FK 320 行 = information_schema 参照列数 320 と一致）、
  RELATIONSHIPS 登録との突合せで欠落を検出する。多態参照
  （source_id / target_entity_id / entity_id）は APP_GUARD として
  守衛コードを根拠に列挙し、本パッケージで書込を禁止した参照は
  WRITE_PROHIBITED として列挙する（合計 330 行）。再生成可能であり、
  行数不一致は生成スクリプトが異常終了して検出する。
- CHECK の実効性と生成列の全量照合（M-24-R1-R1）: 起動時検証は
  CHECK_CONSTRAINTS の ENFORCED='YES' まで確認し、NOT ENFORCED は
  起動拒否する。新規表の生成列は G102_GENERATED_COLUMN_SPECS で
  全量を正本化し、式まで照合する。
- 二重冲销モードの禁止（M-34-R1-R1）: 控除の冲销は負額の EFFECTIVE 行
  のみで表現し、management_fee_deductions の状態に REVERSED は存在
  しない（DB CHECK で排除）。accrual の REVERSAL は負額必須、
  credit movement は種別ごとの符号を DB CHECK で強制する。

## 7. 返工 R5 の機構選択（GPT 第4ラウンド残余 13 件への対応、方案2）

- 資金性質変換の入口閉鎖（M-10-R1-R1-R1）: manual_transfer は
  source/target の account_type が異なる振替（cross_type）を、
  fact_resolution・登記監査書込・台帳書込のいずれよりも前に 422 で
  明示拒否する（文言「資金性質変換は本バッチでは無効です
  （G1-03 で再設計）」）。hq_finance の登記步・executive の確認步は
  双方とも到達不能。既存の変換事実は読み取り専用で保持し改変しない。
  fact_resolution / conversion_usage / check_cumulative のコードは
  G1-03 承接のため残置するが、本 API からは到達不能（不可達の登記）。
  同性質振替は継続利用可能であり、冪等リプレイの指紋に OUT 行の
  reason と提出 reason の逐字一致を追加した。同性質振替の残高判定は
  帰属行を FOR UPDATE で読むロック読みとし、並行する2件の振替が
  同一帰属残高を二重に消費しないことを保証する。
- 移行更正（CORRECTION）の計上入口閉鎖（M-14-R1-R1-R1）:
  migration の post 遷移は、PENDING 明細に item_role='CORRECTION' が
  含まれる場合、何も書く前に 422 で明示拒否する（期初更正の計上は
  G1-03 へ繰延）。明細は未計上のまま残り、部分書込は生じない。
  既存の POSTED 更正は変更しない。verified_posted_amount の
  CORRECTION 検証コードは残置するが、計上入口からは到達不能であり
  （不可達の登記）、照合（reconcile）時の既存 POSTED 行の再検証にのみ
  残る。ROOT 明細の計上は影響を受けない。
- 有効純額の是正（M-18-R1-R1-R1）:
  (1) 単件支払の実効額 payment_effective は、その支払を指す冲销行
  （reversal_of_id = 当該支払 id）の金額を差し引いて算出し、W_t の
  転入 room 等の単件消費はこの実効額を用いる。チェーン合計は従来
  通り冲销行自身を一度だけ負額として数える（二重控除なし）。
  (2) obligation_settled_fact の ADJUSTMENT は、所属 settlement が
  FINALIZED の場合にのみ算入する（as_of / 非 as_of 両分岐）。
  (3) net_split の比例推算を廃止した。冲销行が当該 key の分割金額を
  持たない場合、その量は帰属不能であり、expense_quantities は
  Split_anomaly を立て quantities_status='NOT_CONSUMABLE_ANOMALY' を
  返す。disposition 証跡は anomaly な liability の数値を消費せず
  expense_quantities_anomaly として明示する。再計算エンドポイントの
  応答にも同状態が現れる。
  (4) 資金分録型の義務減額を廃止した。obligation_reduction_fact は
  fund_ledger_entries（ADVANCE_REFUND_OBLIGATION_CORRECTION）を
  減額事実の来源としない（常時 0）。仕様 7.4 の合法な清償事実は
  settlement ADJUSTMENT 行と実際の返還資金分録であり
  （obligation_settled_fact が担う）、義務そのものの L_target への
  減額には現スキーマに非資金の事実担体が無いため、L_target 自動
  調整の消費は G1-03 へ繰延する（繰延の登記）。再計算結果では
  L_reduction_status='DEFERRED_G1_03' と明示し、資金分録による
  減額を静默に読み替えることはしない。
- SKIPPED の自動失効（M-16-R1-R1-R1）: revalidate_confirmed_skipped の
  守衛を本パッケージ既存の事実書込入口へ接続した。移行 post・手動
  振替（domain 側）は revalidate_all_confirmed_skipped を同一
  トランザクション内で呼び、精算生成・請求生成（rental 側）は
  対象の契約×月について g102_invalidate_skipped_month を呼ぶ。
  事実が増えた CONFIRMED SKIPPED は人手の revalidate 呼び出しなしに
  INVALIDATED となり、有効資格として消費されない。公開 revalidate
  エンドポイントは資格ロール（hq_finance / manager / executive）に
  限定し、監査は実行者の実 ID で記録する。
- 条項消費のハード拒否（M-01-R1-R1-R1）: calculate_settlement は
  精算月の全日を覆う有効バージョンが無い場合に契約ミラーへ
  フォールバックせず 422 で拒否する。月に複数のバージョンが跨る
  場合は単一バージョン計算で静默に計算せず、理由を明示して
  ブロックする（区間別管理費計算は G1-03）。賃貸請求生成
  （charges/generate）も実サービス日で lease 条項バージョンを解決し、
  同じく欠落は全体拒否・跨ぎは明示ブロックとする。
- 送金先の効力日検証（M-03-R1-R1-R1）: validate_change_fields は
  登記時・確定時の双方で、amendment の effective_date 時点で送金先
  バージョンが既に効力を持つこと（effective_from <= effective_date）
  を検証する。変更の基準スナップショットは登記時も effective_date
  時点で有効な条項バージョンから取る。
- ロック読みの統一（M-06 / M-32-R1-R1-R1）: share ゲートは unit 集合
  自体を FOR UPDATE で読み、判定集合 = ロック集合とする。
  replace_shares の持分行・確定精算/締め月判定もロック読みに統一。
  link_target_is_confirmed は lock=True 時、ロックした settlement /
  disposition 行自身の状態から判定し、後続の通常 COUNT を使わない。
  unlink のロック順序は「対象行 → リンク行」に統一した（計上側の
  「バッチ行 → 明細行」と同順）。移行バッチについては VALIDATED が
  封印点であり、検証はその時点で紐づく証跡集合に対して行われた
  以上、証跡リンクは VALIDATED 以降凍結する（解除は DRAFT の間のみ）。
  これにより post と unlink の競合結果は一意に定まる（計上が勝ち、
  解除は 422）。
- G1-03 へ繰延する機構の一覧（本節の総括）: ①資金性質変換の正規
  エンジン（M-10）、②期初更正の計上（M-14）、③L_target 自動調整の
  消費（M-18 (4)）、④区間別（跨バージョン）管理費・賃料計算
  （M-01）。いずれも本パッケージでは入口を閉鎖するか明示状態で
  返し、静默な近似計算は行わない。

## 8. 返工 R6 の最小修正（GPT 第5ラウンド残余 7 件、-R1-R1-R1-R1）

- 請求生成の全期間カバレッジ（M-01）: charges/generate は精算側
  （calculate_settlement）と同一の完全カバレッジ守衛を賃貸サービス
  期間 [first, last] に適用する。lease 条項の effective_to は
  ここでは包含式（その日まで有効）として扱い、交差するバージョンが
  あっても期間の一部しか覆わない場合は全体を 422 で拒否し何も
  書かない。区間別計算は引き続き G1-03 繰延。
- 変更基準の先行解決（M-03）: create_amendment は effective_date
  時点で有効な条項バージョン（base_snapshot）を先に解決し、
  validate_change_fields はそのスナップショットの payee を基準に
  送金先の帰属を検証する（契約ミラーは使わない）。confirm_amendment
  も確定時に解決した base_snapshot を渡して再検証する。これにより
  未来の確定バージョンで payee が A→B に移った後、B の期間では
  B の送金先のみが受理され、A の送金先は登記・確定の双方で拒否
  される。最終合成スナップショットの payee と destination の
  一致はこの検証で担保される。
- 持分守衛の分流前統一（M-06）: replace_shares は、対象期間に
  FINALIZED 精算月または CLOSED 月が含まれる場合の守衛を、履歴/
  未来の分流より前に統一して実行する。existing 持分行が無い
  首次登記経路でも同じ守衛が走る。守衛が守るのは確定済み事実が
  消費した持有人構成であり、影響月の持有人集合を完全に従来通り
  に保つ登記（例: LEGACY_SINGLE の現代表者を単独持有人として
  初めて登記する無変更の登記）は従来通り可能で、持有人を変える
  登記のみが拒否される。
- SKIPPED の共通契約ロック（M-16）: 確定側（confirm_disposition）、
  domain 側の全量 revalidate（revalidate_confirmed_skipped /
  revalidate_all_confirmed_skipped）、rental 側の月次失効
  （g102_invalidate_skipped_month）は、いずれも同一の契約行ロック
  （management_contracts FOR UPDATE）を取り、その内側で CONFIRMED
  集合を FOR UPDATE の最新読みで再取得してから失効/確定する。
  どの交錯順序でも「事実が変わったのに消費可能な CONFIRMED
  SKIPPED」は残らない。
- 繰延量の消費資格（M-18）: expense_quantities は、立替義務が
  未消滅（L_advance_open > 0）かつ元本が回収額を上回る（D_advance
  > 0）ために L_target への義務減額調整が実際に必要な場合、
  quantities_status='NOT_CONSUMABLE_DEFERRED' を返す（数値自体は
  修正しない）。この形状の負の N_new_raw は当該調整の欠落自体が
  症状であるため DEFERRED が優先し、分割/W_t/T の事実チェーン
  異常は引き続き NOT_CONSUMABLE_ANOMALY が優先する。
  disposition_evidence は状態が OK でない liability の金額を
  一切消費せず、資格状態（anomaly フラグ）のみを証跡に残す。
- 移行バッチ封印の実装追随（M-32）: §7 で登記した VALIDATED
  封印意味を実装が満たした。link_file は MIGRATION_BATCH への
  新規リンクについて、unlink と同じ対象行ロックの下で封印状態を
  判定し、VALIDATED 以降の追加を 422 で拒否する。解除も従来通り
  422。DRAFT の間の追加・解除は引き続き可能。
- 破壊的テスト環境ゲートの完全化（M-39）: ゲートを共有モジュール
  tests/live/g102_env_gate.py に切り出し、test_g102_migration.py
  は破壊的操作の前に両 compose ファイルへ適用する。検証には
  app の実 DB_HOST / DB_PORT が隔離 mysql サービス
  （127.0.0.1:13307）を指すこと、および全ボリュームの driver /
  driver_opts / external の拒否（名前が白リスト通りでも local
  driver の bind で別ディレクトリへ転送する構成は拒否）が
  含まれる。拒否は引き続き明示的な RuntimeError（assert 不使用）。

## 8. 返工 R6 の最小修正（GPT 第5ラウンド残余 7 件、-R1-R1-R1-R1）

- 請求生成の全期間カバレッジ（M-01）: charges/generate は精算側
  （calculate_settlement）と同一の完全カバレッジ守衛を賃貸サービス
  期間 [first, last] に適用する。lease 条項の effective_to は
  ここでは包含式（その日まで有効）として扱い、交差するバージョンが
  あっても期間の一部しか覆わない場合は全体を 422 で拒否し何も
  書かない。区間別計算は引き続き G1-03 繰延。
- 変更基準の先行解決（M-03）: create_amendment は effective_date
  時点で有効な条項バージョン（base_snapshot）を先に解決し、
  validate_change_fields はそのスナップショットの payee を基準に
  送金先の帰属を検証する（契約ミラーは使わない）。confirm_amendment
  も確定時に解決した base_snapshot を渡して再検証する。これにより
  未来の確定バージョンで payee が A→B に移った後、B の期間では
  B の送金先のみが受理され、A の送金先は登記・確定の双方で拒否
  される。最終合成スナップショットの payee と destination の
  一致はこの検証で担保される。
- 持分守衛の分流前統一（M-06）: replace_shares は、対象期間に
  FINALIZED 精算月または CLOSED 月が含まれる場合の守衛を、履歴/
  未来の分流より前に統一して実行する。existing 持分行が無い
  首次登記経路でも同じ守衛が走る。守衛が守るのは確定済み事実が
  消費した持有人構成であり、影響月の持有人集合を完全に従来通り
  に保つ登記（例: LEGACY_SINGLE の現代表者を単独持有人として
  初めて登記する無変更の登記）は従来通り可能で、持有人を変える
  登記のみが拒否される。
- SKIPPED の共通契約ロック（M-16）: 確定側（confirm_disposition）、
  domain 側の全量 revalidate（revalidate_confirmed_skipped /
  revalidate_all_confirmed_skipped）、rental 側の月次失効
  （g102_invalidate_skipped_month）は、いずれも同一の契約行ロック
  （management_contracts FOR UPDATE）を取り、その内側で CONFIRMED
  集合を FOR UPDATE の最新読みで再取得してから失効/確定する。
  どの交錯順序でも「事実が変わったのに消費可能な CONFIRMED
  SKIPPED」は残らない。
- 繰延量の消費資格（M-18）: expense_quantities は、立替義務が
  未消滅（L_advance_open > 0）かつ元本が回収額を上回る（D_advance
  > 0）ために L_target への義務減額調整が実際に必要な場合、
  quantities_status='NOT_CONSUMABLE_DEFERRED' を返す（数値自体は
  修正しない）。この形状の負の N_new_raw は当該調整の欠落自体が
  症状であるため DEFERRED が優先し、分割/W_t/T の事実チェーン
  異常は引き続き NOT_CONSUMABLE_ANOMALY が優先する。
  disposition_evidence は状態が OK でない liability の金額を
  一切消費せず、資格状態（anomaly フラグ）のみを証跡に残す。
- 移行バッチ封印の実装追随（M-32）: §7 で登記した VALIDATED
  封印意味を実装が満たした。link_file は MIGRATION_BATCH への
  新規リンクについて、unlink と同じ対象行ロックの下で封印状態を
  判定し、VALIDATED 以降の追加を 422 で拒否する。解除も従来通り
  422。DRAFT の間の追加・解除は引き続き可能。
- 破壊的テスト環境ゲートの完全化（M-39）: ゲートを共有モジュール
  tests/live/g102_env_gate.py に切り出し、test_g102_migration.py
  は破壊的操作の前に両 compose ファイルへ適用する。検証には
  app の実 DB_HOST / DB_PORT が隔離 mysql サービス
  （127.0.0.1:13307）を指すこと、および全ボリュームの driver /
  driver_opts / external の拒否（名前が白リスト通りでも local
  driver の bind で別ディレクトリへ転送する構成は拒否）が
  含まれる。拒否は引き続き明示的な RuntimeError（assert 不使用）。
