# G1-02 実装制約・機構選択記録（docs/g1-02-constraints.md）

対象: 凍結仕様 sumaiboard-g1-02-spec-20261129.md V1.0（SHA-256
308a145d29a0a9360ec02e59595d7fa1a8f55c4578dde0256f955fb485b0b00c）。
本書は仕様を変更しない。仕様が機構の選択を委ねた箇所（M-46 等）について、
本パッケージで採用した機構と、その根拠・開示事項を記録する。

## 1. M-46 機構選択（一意性・部分一意の実装方式）

| 対象 | 採用機構 |
|---|---|
| 精算 active_month_key（REGULAR/FINAL × SUBMITTED/APPROVED/FINALIZED の一意） | 生成列 `active_month_key`（該当時のみ `contract_id:YYYY-MM`、他は NULL）+ UNIQUE(tenant_id, active_month_key)。移行前に重複スキャンし、重複があれば移行を停止して報告（自動修復しない） |
| 資金口座デフォルト（tenant × account_type × 用途） | 生成列 `default_collect_key` / `default_payout_key`（フラグ=1 の時のみ `account_type:COLLECT|PAYOUT`）+ 各 UNIQUE |
| 手数料控除 effective_key | 生成列（EFFECTIVE かつ amount>0 の時のみ `settlement_line_id:root_accrual_id`）+ UNIQUE |
| 手数料発生 root_key | 生成列（ORIGINAL のみ `contract_id:YYYY-MM:fee_item`）+ UNIQUE |
| 月次 disposition current_key | 生成列（CONFIRMED の時のみ）+ UNIQUE。INVALIDATED で解放 |
| 移行明細 root_identity_key | 生成列（ROOT のみ source_identity_key）+ UNIQUE。バッチ跨ぎで一意 |
| 生成列の月表記 | `LEFT(date, 7)` を使用。`DATE_FORMAT(..., '%Y-%m')` はアプリの DB ラッパ（`?`→`%s` 置換）と pymysql の `%` 書式解釈と衝突するため不採用（実装上の制約であり、キー意味は同一） |

## 2. ゲートとカットオーバーの登録（仕様 4.3 / 15.3）

- `share_settlement_enabled=false` を system_configs に登録（G1 全期間 false）。
- 共有ゲートの進入点: 管理契約の有効化、精算の生成、精算の確定（再検査）。
  いずれも `g102_assert_share_gate` を通る。EXPLICIT な部屋で対象期間に
  持分カバー空白がある場合は代表者 100% へフォールバックせずエラーとする
  （仕様 4.2）。
- カットオーバー登録: `cutover:management_fee` / `cutover:expenses` /
  `cutover:remittance` を system_configs に登録（値は未設定=null）。
  実カットオーバーは G1-03 以降。

## 3. 再計算エンドポイントの解釈（開示事項）

`GET /api/rental/g102/recalc/management-fee`（仕様 6.2）:
- A = 発生（accruals）の符号付き合計（ORIGINAL+CORRECTION+REVERSAL、
  CANCELLED 除外）
- R = EFFECTIVE 控除の合計（精算経由の回収）
- W = disposition_type='WRITE_OFF' の処分合計
- L = WRITE_OFF 以外の処分合計
- B = A − R − W − L
- DM-03 アンカー（10,000 = 外部回収 6,000 + 償却 4,000 → B=0）と整合する
  解釈として、R は控除（精算回収）、W は償却処分を担う。クレジット残高は
  `credits_open` として別掲し、B には含めない。

`GET /api/rental/g102/recalc/expense-liability`（仕様 7.4）:
- C=確定額、F=履行合計、U=C−F、Q=ACTIVE 予約合計、P=支払合計
  （反転行・返金行を除く）、R=COST_REDUCTION 返金、W_t=履行の
  pending_amount 合計（TENANT_PAYMENT_ALLOCATED の振替待ち）、
  T=t_consumed_amount 合計、L=立替返金義務の未決済残高、
  D = P − R + L + T。
- W_t の支払単位の内訳紐付けは G1-03（支払実行エンジン）で確定する。
  本パッケージでは総額のみを再計算対象とする。

## 4. その他の機構選択

- 変更（amendment）: 変更内容は `after_snapshot`（変更後の条項スナップ
  ショット全体）として保存し、確定時にそのまま新条項バージョンとする。
  before との差分が変更明細を兼ねる。所有者・本人（管理契約）／借主
  （賃貸借）の変更は M-03 によりハードリジェクトし、新契約を案内する。
- ファイルリンク: 確定事実リンクは link_role='CONFIRMED_FACT' で表し、
  解除不可とする。それ以外のリンクは解除可能。
- 移行バッチ取消: POSTED からのみ全量取消。各明細に符号反転した
  REVERSAL 明細（correction_item_id で原明細にリンク）を生成し、
  バッチは REVERSED、承認参照（reversal_approval_ref）必須、
  計上者≠取消者・照合者。
- 資金口座の銀行識別: 識別キーは（銀行コード・支店コード・預金種別・
  口座番号）の組。名義は識別に含めない。閉鎖済み口座と同一識別の再登録は
  警告付きで許可。台帳記帳がある口座の識別項目は変更不可。
- 口座番号の完全表示は main.py の専用エンドポイント
  （ステップアップ認証＋役員/本部財務＋監査＋no-store）でのみ行い、
  通常の GET は末尾3桁マスク。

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
