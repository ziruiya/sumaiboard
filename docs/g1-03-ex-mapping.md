# G1-03 断言级对账总表（M-16 / RW-6 收口）

对账对象：冻结规格 §15 验收算例 EX-01～EX-33（`sumaiboard-g1-03-spec-20261129.md` §15 表）。
对账方法（禁止事项的反面）：逐项以冻结场景的**前置事实与预期金额**为锚，在实际测试代码中定位执行该场景的断言（文件/函数段/行号），核对断言的数值与冻结预期一致；仅有 EX 标签字样而无对应场景执行的，不计覆盖（reply-17 首审 M-16 原始指摘）。行号以 RW-6 提交时点的测试文件为准。

记号：●＝冻结场景与金额均有直接断言；◐＝场景由多断言组合覆盖（含跨套件）；⚠＝原编号错位（见 §3 归正表），覆盖以实际场景为准。

## 1. EX-01～EX-33 逐项映射

| EX | 冻结场景 / 预期（要点） | 实际断言（文件:行 起） | 判定 |
|---|---|---|---|
| EX-01 | 标准精算链：家賃 85,000、費率 5%、修繕 12,000 → A=4,250、payable=68,750、義務 68,750 | test_g103_fee.py F01（A=4250）、F04（payable=68750）、F05（EFFECTIVE 控除・B=0・義務生成） | ● |
| EX-02 | R06 三月：発生 4,250×3、控除 3,000/9,750 → 累計 A=R=12,750、B 4,250→5,500→0、再実行不変 | test_g103_fee.py F06/F07/F08/F09 | ● |
| EX-03 | R07 四组：分月回收不超額／部分立替＋直接支払共存／重複回收拒否／取消退款更正 | test_g103_expense.py E01–E11（四组逐项）＋ RW-6 強化 E06（無台帳の実証）/E29b（basis 事実 ID の DB 照合） | ● |
| EX-04 | 超收返還：負向更正 1,250 → credits OPEN 1,250、返還 500 → 残 750、抵扣 750 → SETTLED・B=0 | test_g103_fee.py F12/F16 及同節 F13–F15 | ● |
| EX-05 | 組戻し：義務 68,750 送金後、実到着 60,000 → 到着範囲のみ占用回復、差額 8,750 は負担者付き独立記账、原額自動回復なし | test_g103_remit.py EX-21/31（F=0・D=8750・R=60000）＋ EX-11a（部分到着）＋ EX-11b（負担者処置で P_d 化）⚠ remit 内 EX-05a–e は §8.2 義務生成の別物（§3） | ◐ |
| EX-06 | 三行混在バッチ：A 68,750 成功／B 120,000 未実行／C 90,000 未知 → A CONFIRMED、B FAILED（再試行可）、C UNKNOWN（占用保持・新試行拒否）、バッチは行派生「一部不明」 | **RW-6 新規** test_g103_rework_rw6.py:811 RW6-M16a（PARTIALLY_UNKNOWN 派生）＋ RW6-M16b（三行の独立結着） | ●（RW-6 補） |
| EX-07 | R09 六項：双筆双方取込／未識別資金は精算・送金に不算入／自動消込再実行不変／合算一致は人工確認／帰属更正の順序強制／期間重複は新規行のみ | test_g103_import.py I 系（①⑥）＋ test_g103_alloc.py A31（③）/A32（④）/A18（⑤）＋ 未識別不算入は settle/fee の候補定界（M-08、RW-5 RW5-M08a–d で双方向定界を確定） | ◐ |
| EX-08 | 月中変更：費率 5%→6%（16 日生效、賃料 300,000、30 日）→ 分段 7,500＋9,000=16,500；送金先変更は旧義務旧 snapshot・新規義務新版参照 | test_g103_fee.py F17（16,500 分段）＋ test_g103_remit.py EX-05c（目的地 snapshot 凍結）⚠ remit EX-05c の番号は §8.2 側 | ◐ |
| EX-09 | 期初接管：実口座期初 1,000,000（未消込 85,000・敷金占用 300,000）、未回收立替（単純例 12,000／部分回收例 historical 20,000・未回收 5,000）、已精算未送金 68,750、処理中 90,000 UNVERIFIABLE → 現金落位一箇所のみ、P は未回收分のみ、UNVERIFIABLE 契约 fail-closed、Gate 零差額 | test_g103_cutover.py EX-33a–d（期初落位・分離）＋ B5-13（UNVERIFIABLE 凍結）⚠ cutover 内 EX-33* は §12.2 期初の番号（§3） | ◐ |
| EX-10 | 月締完整月次：全流程 → 前置充足で CLOSED、PREPARED 中書込 423、CLOSED 後更正は origin=当月・accounting=翌開放月、当月快照不変 | test_g103_close.py 本体流程（2027-01 を実 CLOSED 化、EX-23f で永続状態確認）＋ EX-24a–f（blockers）＋ EX-26（CLOSED 書込 423）＋ **RW8-M16c**（CLOSED 月精算への補充精算を翌開放月で記账し、当月 snapshot_sha256 が不変であることを DB 実測）＋ EX-23d–f（RW-5 M-30 訂正：CLOSED から prepare 拒否） ⚠ close 内番号は §3 帰正 | ◐ |
| EX-11 | 検針：100.0→112.5、基本料 1,000、単価 250、FLOOR → 使用量 12.5、金額 4,125、同月再登記は冪等拒否 | test_g103_meter.py EX-11（4,125）＋ **RW-6 新規** RW6-M16g/h（test_g103_rework_rw6.py:907 起、同 meter・同月の重複登記拒否、現行行は 1 件のみ） | ●（RW-6 補） |
| EX-12 | 付款指示：未付責任 12,000（保留消費 5,000 伴う）→ 承認（≠起票人）→実行で payments＋台帳 OUT＋CONSUME 同事務、承認前実行経路なし | test_g103_expense.py E12（承認前実行拒否）/E13（同事務生成） | ● |
| EX-13 | 期間重複＋実在双筆：参照一致行は既存關聯（新規事実ゼロ）、双筆は人工確認で双方取込、真重複は CONFIRMED_DUPLICATE、HELD 残存中は文件 CONFIRMED 不可・入金化不可 | test_g103_import.py I07（HELD gate）/I12（REF_MATCH/REF_CONFLICT）＋ judge 系 I 節各断言 | ● |
| EX-14 | 帰属→前受→消込→取消の現金不変性：各段階で口座現金総額不変、取消で再分類全逆転・派生差額/W_t 連動冲销 | test_g103_alloc.py A06/A11/A17/A25/A27（段階別現金不変） | ● |
| EX-15 | 消込並行競争：同一入金 50,000 に自動 40,000 と手動 30,000 同時 → 一方のみ成功、有効消込累計 ≤50,000 常時 | test_g103_alloc.py A08/A09（B4 実スレッド）＋ **RW-6** RW6-M15-1（確定性編排の再証） | ● |
| EX-16 | 承認額と実行額の乖離：承認 12,000 に対し 120,000 実行 → 授権経路で拒否；銀行実払は異常実績として登記・照合異常キュー、EXECUTED に偽装しない | test_g103_expense.py E14/E15/E16/E17 | ● |
| EX-17 | 同一負債への競合指示：U=20,000 に A 15,000（承認済）＋B 10,000 → B は指示可能額 5,000 で検証され超過阻断 | test_g103_expense.py E18 | ● |
| EX-18 | Available=0・有効保留 Q=12,000 → RESERVATION_Q 行は 12,000 まで実行可、FRESH_FUNDS 行は 0 で阻断 | test_g103_expense.py E19/E20 | ● |
| EX-19 | Q・W_t・T の非二重消費：組合わせ実行後も各資金は一度だけ消費、R/L_target/D/N_new は再計算と一致 | test_g103_expense.py E21–E24 | ● |
| EX-20 | 陳腐化した承認の失効：精算承認後に消込取消 → 確定事務の再検証で承認失効・確定不可、再計算経路提示 | test_g103_settle.py S09（EX-20） | ● |
| EX-21 | ダウンロード済・未提出の取消不可（RESULT_PENDING）；占有解放は確かな証拠＋executive 確認がある場合のみ | test_g103_remit.py EX-21a（exposed は取消不可）＋ RW-2 RW2-M21 系（証拠なし解放拒否・証拠付き解放） | ◐ |
| EX-22 | 出帳確認済・結果不明：attempt は UNKNOWN のまま、再試行不可、出帳分は残高から除外表示 | test_g103_remit.py EX-22a/22b/22c/22d | ● |
| EX-23 | 同一 attempt の二重出帳：実出帳 2 件とも現金事実として登記、義務・契约は即時凍結、重複分は返還請求対象として追跡 | test_g103_rework_rw2.py RW2-M05k–n（同一事実の再報拒否／別実出帳は事実登記＋attempt_overrun＋frozen_at＋再送拒否） | ● |
| EX-24 | 一部組戻し後の再送：義務 68,750、組戻し 60,000、差額 8,750 未処置 → 義務 OPEN、D=8,750 隔離（F 不算入）、executable=60,000、新 attempt ≤60,000、原額再送拒否 | test_g103_remit.py EX-21/31＋EX-24a（原額再送拒否）＋EX-10b（上限検証）⚠ remit EX-10* は本 EX の実装（§3） | ◐ |
| EX-25 | 照合確定後の資金変動：CONFIRMED 対象月へ遅到入金 → 照合は自動 INVALIDATED、新 revision 再確定が必要、close は水位不一致を blockers で拒否 | test_g103_accounts.py A42–A50（照合の生成・確定・橋接紀律）＋ **RW8-M16a**（CONFIRMED 照合の再生成で新 revision が旧 revision を SUPERSEDED にする実状態機械）＋ test_g103_close.py EX-24d（水位 blocker）＋ EX-25a–f（処置側の同事務 INVALIDATED は関連証拠として併記、本行の主証拠は照合 revision 側） | ◐ |
| EX-26 | prepare 後の blocker 回復：元 REOPENED（事項清単付き）の月は prepare 取消で REOPENED（清単付き）へ復元、OPEN にならない；PREPARED 中書込 423 | test_g103_close.py EX-23a–c（origin 復元）＋ EX-23g/h（REOPENED scope 保存・取消の executive 承認）＋ EX-24f ⚠ close 内 EX-23* は本 EX の実装（§3） | ◐ |
| EX-27 | 期初後の歴史ファイル再取込：cutoff 以前の行は証拠關聯/HELD のみで新規現金なし、以後は通常分類、期初残高と二重計上なし | test_g103_import.py I38（EX-27） | ● |
| EX-28 | 検針の交換・交代・更正：月中交換（旧 150→200／新 0→30）→ 使用量 80 を区間事実で構成、計費単位で charge 1 件・基本料 1 回；交代後は新 lease へ；更正は新 revision＋旧 charge 取消＋新 charge | test_g103_meter.py EX-28（2 メーター 1 単位：基本料 1 回・合算使用量）＋ EX-30a–e（更正 revision）＋ RW-5 RW5-M11a–d（系列一 charge・修訂更正）/M12a–b（帰属分離） | ◐ |
| EX-29 | 送金守恒①：義務 68,750 正常成功 → N_out=68,750=O、F=68,750、H=0、D=0、executable=0、CONFIRMED | test_g103_remit.py EX-29 ＋ **RW-6** RW6-M14a/b（DB 事実独立復算で同値） | ● |
| EX-30 | 送金守恒②：出帳済・結果 UNKNOWN → A=68,750、H=68,750、F=0、D=0、executable=0（再送禁止）、出帳事実は一度だけ | test_g103_remit.py EX-22a–c ＋ **RW-6** RW6-M14c/d（DB 復算） ⚠ meter 内 EX-30* は検針更正の別物（§3） | ◐ |
| EX-31 | 送金守恒③：成功後組戻し 60,000、差額 8,750 未処置 → N_out=8,750＝F0＋H0＋D8,750、executable=60,000、OPEN；再送 60,000 成功でも F=60,000 のまま CONFIRMED にならず、処置で P_d=8,750 となって初めて CONFIRMED | test_g103_remit.py EX-21/31＋EX-31a/31b ＋ **RW-6** RW6-M14e–l（DB 復算で全段階照合） | ● |
| EX-32 | 送金守恒④：全額返還後の承認済再送成功（歴史出帳 2 回・各 68,750、返還 68,750）→ N_out=68,750 ≤ O で重複誤判定なし、F=68,750、D=0、executable=0、CONFIRMED | **RW-6 新規** RW6-M16d/e/f（test_g103_rework_rw6.py:850 起、全額返還→再送→DB 復算で N_out=O・凍結なし・CONFIRMED） ⚠ cutover 内 EX-32* は §12.1 切替の別物（§3） | ●（RW-6 補） |
| EX-33 | 検針・月末空室：lease 1–20 日、21–31 日空室、引継検針値あり、使用量 8.0 → 金額 3,000、基本料は帰属順序②で当月最後の有効 lease（終了済）に帰属し charge 生成、未消込なら未収保持 | test_g103_meter.py EX-29/33（最後の有効 lease へ 3,000）＋ EX-31/31b（欠測は blocker・推定なし） ⚠ cutover 内 EX-33* は §12.2 期初の別物（§3） | ◐ |

## 2. reply-17「断言不足 12 処」の処置

| # | 指摘（reply-17） | 処置 |
|---|---|---|
| 1 | schema の `def check(...)` 自体を断言に計数（451 条清单の水増し） | 本表の対账は定義行を数えない。清单は check( 呼出点ベースで再生成（RW-6 時点で g103 全套件 645 呼出点、うち実行時 PASS 数は套件別に終跑ログで確定） |
| 2 | alloc A46 `legacy_payment == 0 or …` の逃逸 | **RW-6 書き換え**（test_g103_alloc.py:553）：決定的夹具（帰属なし入金を実挿入）→ sync が当該行に OPENING 帰属を付けること＋再実行 created=0 を無条件に断言 |
| 3 | cutover EX-32e の OR 構造 | RW-6 RW6-M13a/b（test_g103_rework_rw6.py:406/428）が一致・不一致を別夹具で決定的に構成し個別断言。EX-32e は候補発見の補助として残置（覆蓋の根拠は RW-6 側） |
| 4 | cutover EX-32f の条件付き skip | RW-6 RW6-M13c（test_g103_rework_rw6.py:441）が不一致契约の ACTIVATED 拒否（422＋blocker 明示）を実行。RW-6 時点では全領域が ACTIVATED（終端状態）で API からは到達不能なため、套件内で remittance 領域を夹具書込で一時 READY に戻し、実 API で闸門を検証後に ACTIVATED へ復元する決定的手順を採る |
| 5 | expense E29 が basis のラベル文字列のみ照合 | **RW-6 強化**：E29b（test_g103_expense.py:782）を追加し、basis が名指す settlement/payment ID が実在の FINALIZED 精算／当該責任の reversal 支払であることを DB で照合。数量自体の事実復算は RW-4 RW4-M26 系が担う |
| 6 | expense E06 が 201 のみ | **RW-6 強化**：E06 に台帳行数不変（no ledger の実証）を追加、F のみの数量効果は E07 が断言 |
| 7 | close EX-23d–f が CLOSED でも prepare できる前提（欠陥の符号化） | RW-5 で訂正済（prepare 409・新行なし・CLOSED 保持）。§4 訂正登記参照 |
| 8 | accounts A52 が承認者 ID の手入力を前提 | RW-4 で A52a に書換（第二 executive の実承認フロー）。借主返還側は RW-3 M-33 で実承認化 |
| 9 | remit EX-11b/EX-31b が CONFIRMED のみで処置事実を見ない | RW-2 で処置事実（dispositions 行＋P_d 復算）を追加済。RW-6 M-14 が DB 事実から P_d を独立復算し API と照合 |
| 10 | 帳票は JSON ハッシュのみで PDF 実体なし | RW-5 M-29 で %PDF 実バイト・版履歴まで断言済。RW-6 M-35 で画面からの生成/閲覧/ダウンロード経路を追加 |
| 11 | meter EX-28 が 2 メーター合算のみで交換・更正に触れない | RW-5 M-11（系列一 charge・修訂更正）/M-12（帰属分離）で補完済。本表 EX-28 行に統合 |
| 12 | 期初 B5 は正常系件数のみで混合失敗の回滚なし | RW-5 M-32（過账阻断で整批回滚 RW5-M32j）＋ RW-6 RW6-M15-5（混合批次：validate 422・零 POSTED）で補完 |

## 3. 番号錯位の帰正表（ラベル ≠ 凍結 EX の箇所）

| 套件内ラベル | 実体 | 凍結 EX の正しい対応先 |
|---|---|---|
| remit EX-05a–e | §8.2 精算確定→義務生成・snapshot 凍結 | EX-01 系の後段（義務生成）／EX-08 の snapshot 部 |
| remit EX-09a–e | §8.3 銀行ファイル生成・形式・冪等 | （§15 外の仕様検証）凍結 EX-09 は cutover EX-33a–d＋B5-13 |
| remit EX-10a–d | 未実行解放・残額再送・上限検証 | EX-06 の B 行／EX-24 |
| remit EX-27a–c | §8.5 送金計算書・年次集計 | （§15 外）凍結 EX-27 は import I38 |
| close EX-23a–c, g, h | prepare/cancel の origin 復元 | EX-26 |
| close EX-23d–f | CLOSED から prepare 拒否（RW-5 M-30 訂正） | EX-10 の状態紀律側 |
| close EX-24a–f | close 前置 blockers | EX-10 |
| close EX-26 | CLOSED 月への直接書込 423 | EX-10 |
| meter EX-30a–e | 検針更正 revision 紀律 | EX-28 の更正部／EX-11 の確定後 |
| meter EX-31/31b | 欠測 blocker（推定禁止） | EX-33 の前提（E-03） |
| cutover EX-32a–h | §12.1 切替状態機械・双算闸门 | （§15 外の §12 検証）凍結 EX-32 は RW6-M16d–f |
| cutover EX-33a–e2 | §12.2 期初導入の落位・生命週期 | EX-09／EX-27 の前提 |

## 4. RW-1～RW-5 の M-16 訂正登記（各批 worklog より逐項収編）

- **RW-1**：close EX-23c 夹具——scope の置き場を reopen_reason（自由文本）から origin_scope_ref 列へ（M-18 の構造化授権への追随、期望は不変）。cutover EX-32g——「単契约通過→全局 ACTIVATED」という欠陥行為そのものを断言していた期望を、裁决口径「契約 READY 標記＋全局不変」に訂正し EX-32h を新設（M-10）。
- **RW-2**：remit EX-09d（下載前 step_up_at を夹具で用意）、EX-11b/EX-31b（resolve に disposition_kind＋実在 evidence_file_id を必須化＝M-06 の処置事実化に追随）、EX-22d（UNKNOWN 定性は executive＋bank_reference で実施）。rw1 M09k/l の resolve 入力も同口径に統一。schema 表数 135→136（新表追加の通常口径）。
- **RW-3**：alloc A38–A41——返還の二段フロー化（M-33）に伴い A39 を「起票者不可自批 422」、A40 を A40a（DRAFT・approved_by 空）＋A40（実承認→APPROVED・承認者束縛）に分割、A41 を「承認占用計入後の容量拒否」に訂正。schema 迁移集 {1..8}→{1..9}。g102 側 R2C13–15/R5-14 も CORRECTION の正式過账口径へ訂正（G1-02 側の同種符号化欠陥）。
- **RW-4**：accounts A51——「executive_confirmed_by を渡せば通る」前提を「渡した時点で 422」に反転（M-19）。A52→A52a（実承認フロー、純増 1）。expense E13/E15/E21/E27・fee F03/F15・settle S14/S21——証拠参照を実在の銀行事実（banktxn:{id}）へ差替え（M-20/M-40 の証拠必須化に追随、断言の結論は不変）。schema {1..9}→{1..10}。
- **RW-5**：close EX-23d/e/f——「CLOSED 可 prepare・cancel で CLOSED 復元」という M-30 欠陥の符号化を「prepare 409・新行なし・CLOSED 保持」に訂正（条数は不変 3）。cutover EX-33e——「未知類別でも POSTED 可」の期望を「DRAFT 登記のみ」に訂正し EX-33e2（validate 422・零 POSTED）を新設（純増 1、M-32）。期初の 7 呼出点を opening_import() 生命週期ドライバへ移行。schema {1..10}→{1..11}。
- **RW-6（本批）**：alloc A46（§2 #2）、expense E06/E29b（§2 #5/#6）、schema {1..11}→{1..12}＋S17/S18（M-34 の fresh/upgrade 双路）、cutover EX-32e/f の覆蓋根拠を RW6-M13 へ移管（§2 #3/#4）。

## 5. 残存ギャップ（明示）

- EX-07②（未識別資金が精算・送金に算入されない）は **RW8-M16b** で独立の反例夹具を設けた：帰属なし入金（424,242）のみを持つ契约で精算生成→ collected_income=0・payable_amount=0 を実測（R2-RW7 の M-16 裁定により「等価担保」判断を撤回し専用断言化）。
- EX-21 の「口頭申告のみでは解放されない」は RW-2 の証拠必須化（証拠なし解放の拒否断言）で覆う。executive 確認が証拠の代替にならない点は、解放入力に evidence 必須＋確認者記録の双方を要求する実装で担保。
