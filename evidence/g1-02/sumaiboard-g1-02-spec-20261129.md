# SumaiBoard 成品化 G1-02 共同领域模型冻结规格（字段级）V1.0（冻结版）

- 日期：2026-11-29（JST）。状态：**送审稿，未冻结**（V0.9 第一轮 NO FREEZE → V0.10 第二轮 NO FREEZE（定点返工 20 组 R2-01～R2-20）→ V0.11 第三轮 NO FREEZE（残余收敛 10 组 R3-01～R3-10）→ V0.12 第四轮 NO FREEZE（R3 关闭 5／残余收敛 5 组 R4-01～R4-05）→ 本稿 V0.13 按 R4 全项定点修订（用户 2026-11-29 授权第五轮，范围封顶 R4＋直接影响链）→ **V0.13 第五轮 NO FREEZE**（R4-02/04/05 关闭，残余收敛 2 组 R5-01/R5-02，均为 P0；审查记录 §21.5）→ 本稿 **V0.14 按 R5-01/R5-02 定点修订＋两处非阻断同步**（用户 2026-11-29 授权第六轮，范围封顶 R5 两组＋直接影响链＋两处同步；处置与复算见 §22）→ **V0.14 第六轮 NO FREEZE**（R5-01、R5-02①③ 与两处同步关闭，残余收敛 1 组 R6-01（P0，R5-02② 直接影响链：N_new 适用范围过宽＋W_t 付款侧合计上限缺失）；审查记录 §22.5）→ 本稿 **V0.15 按 R6-01 定点修订**（用户 2026-11-29 授权第七轮，范围封顶 R6-01 一组两部分＋直接影响链；处置与复算见 §23）→ **V0.15 第七轮 DESIGN FREEZE：APPROVED**（R6-01 两部分关闭、剩余必修 0，收敛轨迹 36→20→10→5→2→1→**0**；审查记录 §23.5，签署标记 SUMAIBOARD-G1-02-DESIGN-FREEZE-20261129）；本文件按签署口径正式升版 **V1.0（冻结版）**，作为 G1-03～G1-06 共享领域模型基准；G1-03 资金实务核心规格设计启动已放行（仅规格设计，代码施工/合并/迁移/部署须另行审查授权）。
- 性质：**设计关口，非施工批**。只冻结模型与口径，不写产品代码、不部署、不动 UMIDORI 样品站与生产。
- 依据：定案 V2.0（`sumaiboard-productization-gpt-decision-20261128.md`）§4 G1-02 与 §5 资金机制（R06/R07/R08/R09/R10/R14）；一期对账（`sumaiboard-productization-phase1-20261128.md`）；G1-01 规格 V1.3 与验收记录（已部署 V3.1.0 / main 41a87ff2fadc1321e3f540d1f862fe8c40816293）。
- 基线实读（2026-11-29，UMIDORI 克隆 @41a87ff 逐表读回）：`backend/rental.py` 3,777 行（TABLE_DEFINITIONS 22 表）、`backend/main.py` 8,280 行。「现行」一律指该基线代码实读。
- 修订记录：V0.9→V0.10 的逐项处置见 §18.2（M-01～M-49 全表）；V0.10→V0.11 的逐项处置见 §19.1（R2-01～R2-20 全表＋M-41/M-49 非阻断修正），守恒公式汇总 §19.2、R07 四组数字推演 §19.3；V0.11→V0.12 的逐项处置见 §20.1（R3-01～R3-10 全表），新增推演 §20.2、一致性自查 §20.3；V0.12→V0.13 的逐项处置见 §21.1（R4-01～R4-05 全表），新增推演 §21.2、一致性自查 §21.3（含四审注明未独立核验的 §14／§15.1／§10.2④ 相关行全文）。GPT 第五轮按其第四轮 §四 冻结范围复审（R4 闭合＋返工差分＋直接影响链），已关闭事项不重开。V0.13→V0.14 的逐项处置见 §22.1（R5-01/R5-02 全表＋两处非阻断同步），指定反例复算 §22.2、一致性自查 §22.3、同类扫描 §22.4。GPT 第六轮按其第五轮 §五 冻结范围复审（R5 两组闭合＋返工差分＋直接影响链＋两处同步），已关闭事项不重开。V0.14→V0.15 的逐项处置见 §23.1（仅 R6-01 一组两部分），指定反例复算 §23.2、一致性自查 §23.3、同类扫描 §23.4。GPT 第七轮按其第六轮 §四 冻结范围复审（只送 3 项：§7.4 适用范围修订、W_t 付款侧上限、两反例复算），已关闭事项不重开。V0.15→V1.0 为冻结升版：仅版本号、审查记录与非语义性文书整理，模型语义、不变量、字段约束与资金计算规则未动（签署口径，§23.5）。

---

## 0. 审查契约（复核循环规程·试行版 V1.0）

- **审查范围**：§1–§17 的模型冻结内容——实体/字段/约束/状态机/角色矩阵/迁移口径/纸面算例是否足以支撑 G1-03～G1-06 不重开模型施工。
- **NON-GOALS**：①不审 03–07 功能规格（本稿只冻其依赖的模型接口，含 §9.5 的 R09/R10 接口边界）；②不改定案已锁商业裁决（U-01～U-06、13＋2＋5、长期不做）；③不审实现技术选型，只审模型语义与不变量；④不要求本步产出代码/迁移脚本。
- **不变量封闭集合**（冻结后 03–06 不得违反；变更须重开本关口）：
  - INV-01 金额 BIGINT 整数日元；费率 DECIMAL(9,6)；禁止浮点参与金额计算。
  - INV-02 已确认财务记录禁止物理删除、禁止直接覆盖金额；更正只走带符号的冲销/差额/补记并保留原记录关联。状态、派生缓存与经授权的处置字段可在规定状态机内更新，不属金额覆盖（M-01 澄清）。
  - INV-03 預り金可用余额永不为负；任何控除以有资金支持为限，未控除部分结转、不立替垫付。
  - INV-04 敷金永不计入租金收入精算；敷金余额以资金流水与已生效控除为事实（§8.1 公式）。
  - INV-05 财务事实必须可归属到 management_contract（精算主体）；未识别资金契约归属可为空且严格隔离，禁止虚构契约。
  - INV-06 幂等键租户内唯一；重跑任何月次/精算/发生/迁移处理，累计金额不变。
  - INV-07 精算状态与送金状态独立；精算确定后不可变，变更走下一开放期调整或受控补充清算（§9）。
  - INV-08 角色按 §14 矩阵；提交人与审批人不得同一业务身份；系统自动记录的操作者不作为人工审批身份（M-34）。
  - INV-09 租户上下文沿用 G1-01（deployment_context）；全部新表带 tenant_id；多租户同居属 G3，本步不引入。month_closes 沿用平台表为 G1 单租户的明确架构例外（重开条件见 §10.2）。
  - INV-10 样品口径不回流：模拟口座/模拟送金以 is_simulated 显式隔离，产品口径不得把模拟当真实；product 下模拟流水不得成为真实精算/照合/送金事实（M-28）。
  - **INV-11 有效净额约束**（M-01 正式纳入；V0.11 按 R2-01 改定）：同一事实族的**有效净清偿额**不得超过其**当前有效债权额**；每一原始正向事实的累计冲销不得超过该事实金额；冲销不得脱离原始事实单独产生可用额度；债权减少导致已回收超额时，必须形成明确返还义务（§6.4），不得由累计约束静默吞掉。校验在事务＋行锁（或父记录锁）内复算。按历史正向累计封顶的旧表述作废（会误杀「回收→取消→重新回收」的合法重处理）。
- **缺陷分级**：P0＝不变量可破坏或资金错账；P1＝关键场景无模型承接、03–06 必返工；P2＝字段/口径不完整但施工批内可补齐不动骨架；P3＝表述/命名级。
- **批准绑定**：GPT 批准绑定送审版本 V0.15；本文件已按签署升版 V1.0（冻结版），轮次、字数与末尾校验登记于 §18/§19/§20/§21/§22/§23（第七轮见 §23.5）。

---

## 1. 通则

### 1.1 公共字段

现行 `_create_table` 统一附加：`id BIGINT PK`、`tenant_id BIGINT NOT NULL`、`created_at/updated_at DATETIME(6)`。新实体同构并补：

| 字段 | 型 | 必填 | 默认 | 校验/说明 |
|---|---|---|---|---|
| id | BIGINT PK | ○ | 自增 | — |
| tenant_id | BIGINT | ○ | 服务端租户上下文注入 | 客户端指定无效；外键同租户校验 |
| created_at / updated_at | DATETIME(6) | ○ | 当前时刻（UTC 保存、JST 展示） | updated_at 不代表可改金额（INV-02） |
| created_by / updated_by | INT NULL | 新实体○ | 操作者 | **M-37**：与 `created_actor_type` 并存——枚举 USER／SYSTEM／MIGRATION；SYSTEM/MIGRATION 时 created_by 可空或记实际操作者，禁止伪造员工 ID |
| created_actor_type | VARCHAR(16) | 新实体○ | 'USER' | 同上 |
| version | INT | 并发敏感记录○ | 1 | 精算/关闭/审批类必须；乐观锁冲突 409 |

既有表不回填 created_by/actor_type（§15）。

### 1.2 命名与枚举

状态 VARCHAR(24/32) 全大写枚举，后端校验合法迁移；业务编码租户内唯一、一经使用不复用；金额字段后缀 `_amount`；余额类禁止手工直写（流水/计算路径维护、可复算）。

### 1.3 期间语义与双时间轴（M-01／M-22）

- **期间一律左闭右开** `[valid_from, valid_to)`：valid_to 为首个无效日，NULL＝无确定结束。**新实体**（ownership_shares、lease_parties、guarantee_contracts 等）按此定义。
- **现行字段兼容**：management_contract_units.valid_to 等现行字段的既有语义（末日包含）**不直接改义**；跨模型比较时按「现行 valid_to＋1 日＝左闭右开的 valid_to」换算，换算规则在 03 施工规格逐表登记，本关口只冻结「不得静默改义」。
- **四种时间**（财务行必须可区分）：业务发生日（事实发生日）、归属期间 origin_period（事实所属会计月）、记账期间 accounting_month（实际入账的开放会计月）、实际资金日（出入金日）。新财务实体凡涉更正/期初/代偿者，必须同时携带 origin 与 accounting 两轴（具体字段见各章）；已关闭的 origin 期间可被新记录**引用**，不得被新记录**写入**（关闭快照与历史事实不变，§10）。

### 1.4 删除与失效

主数据只许状态失效，有历史关联禁止物理删除；财务事实禁止物理删除（INV-02），样品重置专用服务为唯一例外（产品部署已环境级禁用）。

### 1.5 审计（M-38）

全部财务与权限操作写 **audit_events＋哈希链**（G1-01 已落地的实际表名与口径为准；旧文档中 audit_logs 为同一机制的历史称呼，本规格统一称 audit_events）。外部锚定按 R14 在 G1-06 落地，本模型不新增锚定字段。快照字段写入后不可变；快照是证据，计算所需的结构化版本事实另按 §3.2 保存（M-02）。

---

### 1.6 财务实体时间字段矩阵（R2-14／R3-08 落位改定）

四类时间：origin_period（原属期间）／accounting_month（记账月）／occurred（业务发生时点）／funds_date（真实资金日）。每笔入账事实的 accounting_month 必须有独立确定值，不得一律由原记录推导（更正可落在下一开放期）。**落位通则（R3-08）**：①字段实际名称以各实体字段表为准，矩阵用概念名与字段表不一致时以字段表为准并回改矩阵；②每笔独立生效、更正或清偿事实均有自己的记账期间；③实际资金日期只能继承**直接关联的资金事实**，禁止继承经济性质不同的后续事实（如送金日）；④非现金控除、义务发生、成本确定等无实际资金日的事实，funds_date 明确为**不适用**，不虚构日期。

| 实体 | origin_period | accounting_month | occurred | funds_date |
|---|---|---|---|---|
| management_fee_accruals | period_month 本列（字段表实际名，R3-08 统一） | posted_month 本列（字段表实际名） | accrued_at | —（非资金事实） |
| management_fee_deductions | 继承 root 的 period_month（不可变关联） | 本行 settlement 的 month（经 settlement_id 唯一确定） | created_at | —（非现金控除，不适用；资金日属对应 remittance 事实，禁止继承送金日，R3-08） |
| management_fee_credits | 继承 root | 义务发生记账月本列 occurred_accounting_month（＝生成该义务的更正行 posted_month，R3-08）；清偿记账月经 movements 本行（§6.4） | created_at | 返还经 movements 的 REPAYMENT 分录本列；抵扣无 |
| management_fee_credit_movements | 继承 root（经 credit 关联） | 本行记账月本列 accounting_month（抵扣＝该精算月；返还＝返还入账月；冲销＝冲销入账月，§6.4） | created_at | REPAYMENT 经关联 FUND_ENTRY 继承（直接资金事实）；OFFSET/REVERSAL 无（非现金，R4-04） |
| management_fee_dispositions | 继承 root | 本行记账月本列（处置确定月） | decided_at | 外收经回收分录继承；核销无 |
| expense_items | 费用发生月（incurred_month 本列） | —（成本事实非入账） | incurred_date | — |
| expense_liabilities | 继承 item | —（分配事实） | created_at | — |
| expense_payments | 继承 item/liability | accounting_month 本列 | paid_at | paid_date 本列 |
| liability_fulfillments | 继承 liability | 本行记账月本列 | created_at | 经关联付款/精算继承 |
| advance_refund_obligations | 继承 liability（费用属月） | 义务发生记账月本列 occurred_accounting_month（＝生成该义务的退款事实记账月，§7.4）；清偿记账月经清偿事实侧各行（精算 ADJUSTMENT 行／返还资金分录） | created_at | 实际返还经清偿资金分录继承（直接资金事实）；抵扣无（R4-04） |
| 付款撤回待再支付额（§7.4，非独立表：载体＝退款冲销行＋再付款行） | 继承原付款行 item 属月 | 退款冲销行与再付款行各自本列 accounting_month（expense_payments 本列） | 各行 paid_at／created_at | 各行 paid_date 本列（退款入账日／再付款日，均为直接资金事实，R4-04） |
| expense_reservations / movements | 继承 liability | movement 本行记账月本列 | created_at | 经关联付款继承 |
| deposits | —（持有事实） | 受入记账月以逐笔 fund_ledger_entries 为准 | 逐笔分录时点 | 逐笔以 fund_ledger_entries 为事实（受入/返还各分录自带日期）；deposits.received_date 仅初回受入日缓存，不代表全生命周期（R3-08） |
| deposit_applications | 继承 deposit | 本行记账月本列 | applied_at | 公司持有路径经转换分录本列；房东自管路径无 |
| subrogation_claims/lines | 请款 charge 的属月（经关联） | —（请求事实） | requested_at | — |
| subrogation_allocations | 继承 charge | 本行记账月本列 accounting_month（消込确定月，可与 payment 入金月不同，R3-08） | created_at | 经 allocation 的 payment 继承（直接关联资金事实） |
| subrogation_claim_line_results | 请款 charge 的属月（经 claim_line 关联） | 本行记账月本列 accounting_month（§8.2） | created_at | —（结果事实非资金事实，不虚构日期，R4-04） |
| owner_settlements | REGULAR/FINAL：month 本列；SUPPLEMENTARY：origin_period 本列；OPENING：来源事实原期间 | REGULAR/FINAL：month 本列；SUPPLEMENTARY：accounting_month 本列；OPENING：first_open_month（R3-08 三类分列） | — | **不适用**（精算是非现金确定事实，**禁止继承后续送金日**；实际送金日属 remittance_attempts 的 bank_debit_date 本列，R4-04 改定） |
| remittance_obligations/attempts | 继承 settlement | attempt 记账月本列 | instructed_at | bank_debit_date（结果事实本列） |
| migration_batch_items | 来源事实原期间（payload 内冻结） | 导入记账月本列（＝first_open_month 起） | 来源时点（payload） | 来源证据状态（§11.3） |

## 2. 当事人与权利主体（parties 扩展）

### 2.1 现行与差距

现行 E01 parties 字段齐备（code 租户唯一、状态 ACTIVE/INACTIVE）。差距：权利主体语义层缺位（§2.2 冻结语义解决）；送金先只有自由文本参照（§9.5 受控目的地接口解决）。

### 2.2 冻结口径

- **不新设权利主体表、不建 party_roles 表**（第一轮已认可）：权利主体＝parties 中经 ownership_shares 或 management_contracts.owner_party_id 引用的 party；角色由引用关系表达。
- parties 增补列：

| 字段 | 型 | 必填 | 默认 | 校验/说明 |
|---|---|---|---|---|
| representative_name | VARCHAR(120) | 法人时△ | NULL | **M-26 例外**：新建/变更时 company 且作契约当事人必填；**存量旧资料缺失不阻断读取与既有业务**，仅在编辑保存时要求补齐 |
| invoice_registrant_number | VARCHAR(20) | × | NULL | **M-39**：仅校验 `^T\d{13}$` 格式；**格式通过不构成税务资格有效性证明**，产品文案与画面不得据此宣称适格性 |
| remittance_account_holder | VARCHAR(200) | × | NULL | 送金先口座名義；与 remittance_destination_ref（外部参照）并存 |

- 状态机：ACTIVE→INACTIVE（单向）。**M-26**：INACTIVE 只阻止**新增业务关系**（新契约/新持分/新 lease 引用）；既有义务履行（债权回收、退汇、历史送金处理、敷金返还、代偿处理）不受阻断。有未完契约/未结清财务时 INACTIVE 化须提示 blockers，但履行类操作在 INACTIVE 后仍可达。

### 2.3 显式不做

不在 parties 散存完整银行账号（送金目的地走 §9.5 受控版本接口）；不建当事人名寄せ（INACTIVE＋备注处理，G2 候选）。

### 2.4 lease_parties（模型冻结，施工 G1-05）

新表 `lease_parties`：lease_id○、party_id○、party_role○（LESSEE/CO_OCCUPANT/GUARANTOR/EMERGENCY_CONTACT/CORPORATE_RESIDENT）、is_primary BOOLEAN○（默认 false）、valid_from DATE○、valid_to DATE（左闭右开，§1.3）、notes。约束：UNIQUE(tenant_id, lease_id, party_id, party_role, valid_from)；**M-25**：同一 lease 同一日期必须有且仅有一名有效主借主（LESSEE＋is_primary 的时点唯一性——以父 lease 行锁＋事务校验实现，部分唯一索引口径见 §15.2/M-46）；同 party 同 role 期间不得重叠。主借主/首位保证人变更保留历史行，leases.tenant_party_id/guarantor_party_id 镜像按**当前有效期间**同步。**迁移必须覆盖既有两镜像列生成 lease_parties 行**（M-25），否则新代码只读 lease_parties 会丢失存量当事人。

---

## 3. 契约模型（版本与变更）

### 3.1 现行与差距

现行 E05 management_contracts：owner/principal/payee 三方分离（第一轮已认可）、fee_plan_snapshot＋charge_rule_snapshot、状态 DRAFT→ACTIVE→ENDED（草稿可 CANCELLED）、所有权变更＝旧结束＋新订立（B16）。E08 leases 状态 DRAFT→SIGNED→OCCUPIED→TERMINATION_PENDING→ENDED。差距：变更无结构化版本事实（M-02）、所有权变更与普通变更边界不清（M-03）。

### 3.2 冻结：契约条款版本（新表 contract_terms_versions／lease_terms_versions 同构，M-02）

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| contract_id | BIGINT | ○ | 管理版指向 management_contracts；lease 版指向 leases（两表分开） |
| terms_version | INT | ○ | 契约内版本号，UNIQUE(tenant_id, contract_id, terms_version)，不可复用 |
| terms_snapshot | JSON | ○ | **完整条款快照**（非字段子集）：费率/プラン参照/締め日/送金日/当事者/対象範囲/賃料等该契约全部计算相关条款 |
| effective_from | DATE | ○ | 该版本生效日（左闭右开配 effective_to） |
| effective_to | DATE | × | 下一版本生效日回填，NULL＝现行 |
| source_amendment_id | BIGINT | △ | 产生该版本的 amendment；V1 为 NULL（成立时生成） |
| supersedes_version_id | BIGINT | △ | 被替代版本（R3-01：替代版本必填，指向同契约同 effective_from 的原版本行） |
| version_status | VARCHAR(16) | ○ | EFFECTIVE／SUPERSEDED（派生缓存：被替代时置 SUPERSEDED，版本行与快照内容永不变更，R3-01） |
| created_by / created_actor_type | — | ○ | §1.1 |

- **V1 义务**：契约成立（ACTIVE 化/签署）时必须生成 terms_version=1 的完整快照行；无 V1 的契约不得进入精算/请款计算。
- **历史复算口径**：任一时点的有效条款＝effective 期间包含该业务归属日**且 version_status≠SUPERSEDED** 的版本行；计算只读版本行与精算自身快照，**当前镜像（fee_plan_snapshot 等）只指向当前有效版本**，不指向未生效版本。
- management_contracts/leases 增补 `terms_version INT NOT NULL DEFAULT 1`（＝当前有效版本号镜像）。

### 3.3 冻结：变更记录（management_contract_amendments／lease_amendments 同构，M-02/M-03）

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| contract_id | BIGINT | ○ | 同上 |
| amendment_seq | INT | ○ | 契约内连号，UNIQUE(tenant_id, contract_id, amendment_seq)，不可复用（含 REJECTED） |
| change_type | VARCHAR(32) | ○ | FEE_TERMS／SCHEDULE_TERMS／CONTACT_TERMS（連絡先・代理権限）／DESTINATION（送金先，须联动 §9.5 目的地版本）／UNITS（対象部屋増減）／TERM／RENT_TERMS（lease 版）／OTHER |
| approval_status | VARCHAR(16) | ○ | PENDING→CONFIRMED／REJECTED／CANCELLED；**CONFIRMED 时即产生不可变的新 terms_version（带 effective 期间），版本自其 effective_date 起为真实有效版本**；契约行镜像只是当前版本缓存，不作为生效事实——历史/未来任一日期的有效版本一律按 terms_versions 的 effective 期间判定，不依赖定时任务切换（R2-02） |
| effective_date | DATE | ○ | 不得落在已 CLOSED 期间内（§10）；落在已 FINALIZED 精算月时只许次月起生效或走期间重开 |
| before_snapshot / after_snapshot | JSON | ○ | 变更字段子集快照（证据）；完整条款以 §3.2 版本行为事实 |
| reason | TEXT | ○ | 必填 |
| created_by | INT | ○ | 登记人 |
| confirmed_by | INT | △ | FEE_TERMS/DESTINATION/UNITS 类必填且 ≠created_by |

- **M-03 边界（硬规则）**：amendment **不得变更 owner_party_id／principal_party_id**（所有权与精算主体变更一律走 B16：旧契约 ENDED＋新契约；旧债权、預り金、未送金义务、历史精算保持原归属，禁止转移）。payee 变更只许经 DESTINATION 类且必须指向 §9.5 已确认的目的地版本。联系方式/代理权限变更走 CONTACT_TERMS，不动主体。
- 状态机：契约本体不变（§3.1）；amendment 只许在 ACTIVE（lease 为 SIGNED/OCCUPIED）登记；ENDED 后只许 termination 更正类且 effective_date 不早于结束日。
- **同日多变更与替代版本（R3-01 改定，取代 V0.11 的同日合并口径）**：同一契约同一 effective_date 的多项变更，在首个版本生成前（均未 CONFIRMED）必须合成为一次确认、生成一个 terms_version（before/after 快照一致校验），禁止按登记顺序逐个切换镜像产生中间态；该 effective_date 已有 EFFECTIVE 版本后，**禁止独立追加同日变更**——须生成**完整替代版本**：新行 terms_version 递增、effective_from 相同、terms_snapshot 为合并全部已确认同日变更后的完整条款、supersedes_version_id 指向被替代版本，被替代版本 version_status 置 SUPERSEDED（版本行、快照与 amendment 确认记录全部保留）；同一 (contract, effective_from) 至多一个非 SUPERSEDED 版本（父契约行锁＋事务校验）。有效版本判定＝effective 期间包含判定日**且 version_status≠SUPERSEDED**。
- **早期插入禁则（R3-01）**：新增版本 effective_date 早于既有已确认版本时，只影响自身期间 [effective_from, 次一版本 effective_from)；已确认后续版本的快照与生效日**永不因插入而改变**——完整快照即其期间唯一权威，禁止按变更链重放推导后续版本条款（不存在「静默恢复旧条款」路径）；新版本 after_snapshot 的合成基准＝其 effective_date 时点紧邻前一有效版本。
- **存量迁移版本边界（R2-02）**：迁移合成的 V1 标注 source＝MIGRATION 并登记「历史可复算起点＝迁移基准日」与来源可信范围；不得宣称该快照是基准日之前全部月份的真实条款。基准日前的已 FINALIZED 精算继续以其自身快照为证据，不用 V1 回算。
- management_contract_units 不变量：同一 unit 同一日期至多被一个 ACTIVE 管理契约有效覆盖（父行锁＋事务校验；现行唯一键含 contract_id 的兼容处置见 §15.2 迁移专项）。

### 3.4 显式不做

契约书生成/电签模型（G1-04/G2-05）；定期借家条款差异引擎（G1-05 以 contract_type 承接）。

---

## 4. 持分模型（模型先行、引擎后置）

### 4.1 现行与差距

现行 units.owner_party_id 单一、management_contracts.owner_party_id 单一（对账 #15「なし」）。定案口径：模型先行＋分账引擎后置 G2-01＋导入硬闸门。

### 4.2 冻结：units.share_mode＋ownership_shares（M-04/M-05/M-06/M-40）

- units 增补 `share_mode VARCHAR(16) NOT NULL DEFAULT 'LEGACY_SINGLE'`：LEGACY_SINGLE（无 shares 行、owner_party_id＝100%，兼容存量）／EXPLICIT（以 shares 为准）。**模式单向**：LEGACY_SINGLE→EXPLICIT 须在同一事务内登记完整持分构成（Σ＝1）后切换；EXPLICIT 后**任何时点出现无有效 shares 覆盖即为数据异常并报错，绝不回退 owner 100%**（M-04）。
- 新表 `ownership_shares`：

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| unit_id | BIGINT | ○ | FK units（持分挂房间层，第一轮已认可） |
| party_id | BIGINT | ○ | 权利主体（§2.2） |
| share_numerator | INT | ○ | **M-40**：原始分数表达（约分后保存），>0 |
| share_denominator | INT | ○ | >0；比例＝num/den；显示用 DECIMAL 由分数换算，不作校验依据 |
| valid_from | DATE | ○ | 左闭右开（§1.3） |
| valid_to | DATE | × | NULL＝継続中 |
| acquisition_reason | VARCHAR(32) | ○ | PURCHASE/INHERITANCE/GIFT/TRANSFER/INITIAL/OTHER |
| notes | TEXT | × | — |

- **构成校验**：以全部期间边界切分逐段校验——任一切分段内有效 shares 的分数和恰为 1（精确分数求和）；新增/结束/整组替换在同一事务内完成，事务内先锁 unit 父行再校验跨行约束（M-04）。同 unit＋party 期间不重叠。
- **M-06**：月中收益分配算法**不在本步冻结**（后置 G2-01 裁决）；本步只冻主体/分数/期间/来源模型。V0.9 的「月末构成全额归属」口径**撤回**。
- owner_party_id 镜像：EXPLICIT 模式下＝当前期间的代表权利主体（持分最大者，同额取登记序首位），由写入路径同步，仅作显示/兼容。

### 4.3 硬闸门（M-05，冻结覆盖面）

系统配置 `share_settlement_enabled=false`（G1 恒 false，分账引擎未启用）时，下列入口凡检出「対象期間内に共有期间存在（月中曾共有亦算，不只月末）」即**拒绝并明确报错**，禁止静默按代表者计算：

| 入口 | 闸门动作 |
|---|---|
| 首客迁移导入（§11） | 拒绝该契约导入并列明 unit/权利主体 |
| 新管理契约激活 | 拒绝激活涉共有 unit 的契约 |
| 所有权/持分变更登记 | 拒绝使运行中契约进入不可计算状态的变更 |
| 精算生成与确定（FINALIZED 前） | 按整个相关会计期间再验证归属，异常即阻断 |
| 送金义务生成（§9.5） | 归属异常未解决不得生成 |

共有资料本身可登记（EXPLICIT 模式＋shares），但不得据此开放收费/精算/送金处理。

### 4.4 角色

看：executive/manager/hq_finance；owner 只见自身行。改：manager（整组事务登记）。

### 4.5 显式不做

分账计算引擎/尾差/持分间送金/共有精算书（G2-01）；建物一括登记工具（G2-16）。

---

## 5. 资金口座模型（fund_accounts 扩展）

### 5.1 现行与差距

现行 E13 fund_accounts：account_code/account_name/**account_type**/currency/is_simulated/status；种子两模拟口座。第一轮迁移专项确认：现行 account_type 值域为 **OWNER_FUNDS／COMPANY_FUNDS**（资金性质）——V0.9 拟以四种 account_role 覆盖之，被裁决否决（M-07）。

### 5.2 冻结：双维度（M-07）＋字段增补

- **资金性质**：沿用 `account_type`＝OWNER_FUNDS（預り金性质）／COMPANY_FUNDS（自社资金性质），语义与现行种子值不变、不改义。性质决定资金归属，**与用途无关**：OWNER_FUNDS 口座的资金永不因可送金而变自社资金。
- **使用能力**：增补 `capabilities JSON NOT NULL DEFAULT '[]'`，值域元素：CAN_COLLECT（可作入金先）／CAN_PAYOUT（可作送金・付款出帐）／CAN_INTERNAL（可作内部振替对方）。一口座可多能力。
- **默认指定（R2-03 改定／R3-02 唯一键改定）**：废除单值 `default_for`；增补 `is_default_collect TINYINT NOT NULL DEFAULT 0`、`is_default_payout TINYINT NOT NULL DEFAULT 0` 两独立标记——同一口座可同时为默认収納与默认送金；**默认唯一性＝tenant_id × account_type × 用途**：即 is_default_collect 在同 (tenant, account_type) 内至多一个、is_default_payout 在同 (tenant, account_type) 内至多一个（生成列＋UNIQUE 口径，M-46）——房东送金（OWNER_FUNDS）与自社付款（COMPANY_FUNDS）因此可各有其 PAYOUT 默认，不再被「每用途至多一个」误杀；保留双标记方案，不新增实体。默认口座必须 ACTIVE 且具对应能力；**关闭时同步撤销默认**（M-28）。用途×资金性质允许组合冻结：COLLECT 默认只许 OWNER_FUNDS（預り金収納）或 COMPANY_FUNDS（自社入金）按业务登记，二者不得互为替代默认；PAYOUT 默认按送金资金性质分别指定（房东送金＝OWNER_FUNDS、自社付款＝COMPANY_FUNDS），禁止以 COMPANY_FUNDS 口座作房东送金默认。
- 银行字段增补（is_simulated=false 时必填、true 时必须全 NULL）：

| 字段 | 型 | 校验（M-41） |
|---|---|---|
| bank_code | VARCHAR(4) | `^\d{4}$` |
| branch_code | VARCHAR(3) | `^\d{3}$` |
| bank_account_type | VARCHAR(16) | ORDINARY／CURRENT |
| bank_account_number | VARCHAR(7) | 字符串保留前导零；完整值仅 executive/hq_finance 经 step-up 经 reveal 查看，一般 GET 末 2 位掩码；**敏感字段不得进明文审计/日志**（审计只记字段名与掩码） |
| bank_account_holder | VARCHAR(200) | 名義（カナ），实口座必填 |

- **重复登记检查（M-41 补齐／R3-02 身份键改定）**：**银行账户身份键＝bank_code＋branch_code＋bank_account_type＋normalized_account_number**（normalized＝左补零 7 位后的账号）；同 tenant 内身份键不得在两个 ACTIVE 口座重复（应用层校验＋登记时扫描，含 CLOSED 口座提示）。**名義（bank_account_holder）不属于身份键**——名義可能变更、录入方式可不同，不得因名義差异把同一账户识别为两份资金口座；名義仅作一致性核验字段：登记时身份键命中而名義不一致的，提示核对、不另建口座。ゆうちょ等记号番号体系不在本步值域（登记时拒绝并提示）。
- **余额口径**：余额永不落库为可写字段；＝fund_ledger_entries 按口座×契约×fund_category×保留状态（§7.5 reservations 占用）派生。fund_category 现行值域承接不变。
- **人工振替（M-07／R2-03）**：口座间实际已发生的人工振替必须可登记——以同一 transaction_group_id 的一对 fund_ledger_entries（出/入，金额相等、fund_account 不同）表达，不新设表；**同性质振替必须保持契约与资金类别归属不变**；跨性质转换（OWNER→COMPANY 等）必须引用已生效的合法业务事实（精算确定行/管理费回收/deductions 等，source_type＋source 关联登记事由），并在同一 transaction_group 内金额配平；无业务事实引用的跨性质振替禁止登记。不提供自动振替功能。

### 5.3 口座身份不可变（M-28）

- 口座一旦有资金事实，银行身份四字段（bank_code/branch_code/bank_account_type/bank_account_number）**不可变更**；换银行账户＝新建口座＋旧口座 CLOSED。名義等非身份字段可受控修改并审计。
- is_simulated 一旦有流水不可转换；模拟口座不得被真实业务引用（INV-10）。
- status：ACTIVE→CLOSED；关闭前置＝余额为 0 或已全额振替登记、无未完义务/未照合差异/默认指定（逐项列 blockers）。

### 5.4 期初余额

实口座启用以 §11 期初模型登记 OPENING 台帐分录，禁止直写余额。

### 5.5 角色（与 §14 对齐，M-34）

看：executive/hq_finance（掩码规则）；manager 只见名称/性质/能力。改：**executive 专属**（新建/关闭/默认/字段）；hq_finance 无写权（V0.9 §5.3 的部分可改口径撤回，统一 §14）。

### 5.6 显式不做

银行 API/自动取込（G2-03）；自动振替；余额快照表。

---

## 6. 管理费模型（R06 落地，M-08～M-12 修订）

### 6.1 现行与差距

现行：fee_plans.calculation_basis 模型有 CONTRACT_RENT 值但 API 只放行 CASH_COLLECTED；管理费在精算时按 F01 即时计算，无独立应收实体。第一轮裁决：accruals 为唯一债权事实的方向 PASS，但符号/幂等/负向更正/终止处置/复算依据五处必修。

### 6.2 冻结：management_fee_accruals（债权族模型，M-08/M-12）

以 ORIGINAL 行为**债权根（root）**；REVERSAL/DIFFERENCE 行经 original_accrual_id 归属同族。字段：

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| management_contract_id | BIGINT | ○ | FK |
| period_month | DATE | ○ | origin 归属月（当月 1 日） |
| posted_month | DATE | ○ | accounting 记账月（§1.3 双轴）；ORIGINAL 通常＝period_month，更正行记入实际开放月 |
| fee_item | VARCHAR(40) | ○ | 默认 'MANAGEMENT_FEE' |
| accrual_kind | VARCHAR(16) | ○ | ORIGINAL／REVERSAL／DIFFERENCE |
| original_accrual_id | BIGINT | △ | 更正行必填，指向 root |
| basis_type | VARCHAR(24) | ○ | CASH_COLLECTED／CONTRACT_RENT（由契约版本快照确定，写入后不变） |
| basis_amount | BIGINT | ○ | 计算基数（带符号：更正行记基数变动量） |
| basis_detail | JSON | ○ | **M-12**：基数构成明细——各来源记录引用（lease/charge/allocation id 集）与金额小计，可逐项复算 |
| contract_terms_version | INT | ○ | **M-12**：发生依据的契约条款版本（§3.2） |
| fee_plan_id / fee_plan_version | BIGINT/INT | ○ | **M-12** |
| rate_snapshot | DECIMAL(9,6) | ○ | 快照 |
| tax_rate_snapshot | DECIMAL(9,6) | ○ | **M-12**（现行 fee_plans 已有 tax_rate） |
| tax_inclusive_snapshot | BOOLEAN | ○ | 快照 |
| included_charge_types_snapshot | JSON | ○ | **M-12** |
| rounding_snapshot / minimum_fee_snapshot | VARCHAR(24)/BIGINT | ○ | 快照 |
| accrued_amount | BIGINT | ○ | **带符号金额**：ORIGINAL **≥0**（R3-04 与正文统一）；DIFFERENCE 可正负（为净变动）；REVERSAL 恒为负 |
| tax_amount | BIGINT | ○ | 带符号，内税（F01 式） |
| idempotency_key | VARCHAR(120) | ○ | 租户唯一；ORIGINAL 键＝`mgmtfee:{contract}:{period}:{fee_item}`（R06-02）；更正行键含 root id＋族内序号 |
| approved_by | INT | △ | 手工更正行（REVERSAL/DIFFERENCE 人工登记）的审批人（≠登记人，R2-19）；系统自动行空 |
| notes | TEXT | × | — |

UNIQUE(tenant_id, idempotency_key)。

- **债权族守恒公式（R2-04 改定，统一净额）**：A＝族有效发生净额（Σ族内全部行 accrued_amount 带符号求和，冲销不再二次取负）；R＝实际有效回收净额（Σ有效控除 §6.3 ＋ Σ有效外部回收 §6.5 − 已生效返还/抵扣 §6.4 − 回收冲销）；W＝有效核销净额（Σ§6.5 dispositions 全部行 amount **带符号**求和：处置行正、冲销行负，R3-03 统一）；L＝未清偿超收返还义务（§6.4 credits 有效残额，经 movements 复算）；**B＝A − R − W ＋ L**。B、L 均不得为负，且同一族不得同时保有 B>0 与 L>0。推演锚点：发生 4,250→全额回收（A=4,250,R=4,250,B=0）→负向更正至 3,000（A=3,000,R=4,250,L=1,250,B=0）→返还 1,250（R=3,000,L=0,B=0）。核销后债权再减少时，先冲销核销（W 减少）再形成 L，不得把未实际收到的钱当超收返还。
- **计算函数 F 冻结（R2-06／R3-04 计算式定版；基线公式证据＝现行 F01 实读）**：现行 F01（基线 `backend/rental.py` `calculate_settlement` @41a87ff）实读口径：`rounded_fee＝floor(fee_base × rate)`（整数比 floor）；`minimum_applied＝fee_base≠0 且 rounded_fee＜minimum_fee` 时 plan_fee＝minimum_fee；`vacancy_exempt 且 fee_base＝0` 时最低费不适用、plan_fee＝0；税额 `tax_inclusive` 时 `tax＝floor(plan_fee × tax_rate／(1＋tax_rate))`、`fee＝plan_fee`（内税抽出）；非含税时 `tax＝floor(plan_fee × tax_rate)`、`fee＝plan_fee＋tax`。本规格不改此单版本口径，只作**多版本最小扩展**（日割基数逐 lease、乘率取整按相同条款归组，月次单次比较/计税，R4-02），公式如下，任何实现不得以「与现行 compute 一致」代替公式本身：
  - **分段定义**：以 （lease × 条款版本 effective 期间 × fee_plan 版本有效期间） 三者的期间交集切分当月为段 i；每段有且仅有一个适用费率 r_i。**月次规则版本口径（R4-02 落文）**：同月内 fee_plan 版本切换时，月次单次运算所用的规则快照——tax_inclusive／tax_rate、minimum_fee、vacancy_exempt——**一律取月末段的 fee_plan 版本**并在 basis_detail 注明（税处理与最低费/免除判定均为月次单次运算，不分段）。basis_detail 逐段登记 （lease_id、terms_version、fee_plan_version、r_i、段日数、段基数 B_i）＋逐组登记（组键、ΣB、r_g、s_g，见下条），行级 fee_plan_version／rate_snapshot 仅记月初段值作索引，**复算以 basis_detail 为准**。
  - **段基数 B_i**：CONTRACT_RENT＝该段内该 lease 约定賃料中属 included_charge_types 的费目额，月中入退去/賃料改定按日割（当月实日数、円未満切捨て）逐段计算；CASH_COLLECTED＝归属该段的有效消込额（消込的 service_month 与其对应条款/プラン版本归属段，截止时点记入 basis_detail）。
  - **段费与月费额（归组取整，R4-02 改定）**：段基数 B_i 仍逐段（逐 lease）计算，但**乘率与取整在归组后进行**：组 g＝费率 r 与 fee_plan 版本（即相同有效计算条款）均相同的段的集合；`s_g＝floor(r_g × Σ_{i∈g} B_i)`；`rounded_fee＝Σ_g s_g`；`fee_base＝Σ B_i`。单版本时全月只有一个组，本式退化为 F01 的 `floor(fee_base × rate)`，**单版本基线结果不回退**（反例复算见 §21.2b：双 lease 同版本 B 各 10,010、r＝5% → floor（20,020×5%）＝1,001＝F01，逐 lease 取整的 1,000 为错误口径、撤回）。禁止逐段/逐 lease 先 floor 再合计。
  - **最低费与免除（月次单次，与 F01 同构）**：`vacancy_exempt 且 fee_base＝0` → plan_fee＝0（免除优先于最低费）；否则 `fee_base≠0 且 rounded_fee＜minimum_fee` → plan_fee＝minimum_fee；其余 plan_fee＝rounded_fee。最低费只按月比较一次，禁止分段比较。此处 minimum_fee 与 vacancy_exempt 均取**月末段 fee_plan 版本**的快照（R4-02 月次规则版本口径，月中版本变化不分段适用两套月次规则）。minimum_fee 的税基准与该プラン tax_inclusive 快照（同为月末段版本）一致（含税プラン的 minimum_fee 为税込额）。
  - **税额与应收（两条明确计算式）**：tax_inclusive＝true：`tax_amount＝floor(plan_fee × tax_rate／(1＋tax_rate))`，`accrued_amount＝plan_fee`；tax_inclusive＝false：`tax_amount＝floor(plan_fee × tax_rate)`，`accrued_amount＝plan_fee＋tax_amount`。取整顺序冻结：段基数日割切捨て → 归组汇总基数 → 组费 floor → 月次最低费比较 → 税额 floor，不许变更顺序。
  - **整月重算差额法**：任何输入变化（含 CASH_COLLECTED 后续消込变动、版本替代）的更正额＝F（当前全部有效输入） − 此前已有效发生净额；**税额同法**：tax 差额＝重算 tax_amount − 此前有效 tax 净额；accrued 差额与 tax 差额同行登记于 DIFFERENCE/REVERSAL 行（记入变化入账月 posted_month）；禁止按增量基数单独乘费率（会破坏最低费与取整）。
  - ORIGINAL 的 accrued_amount 必须 ≥0；负金额只许 REVERSAL/DIFFERENCE 更正行。
- status 为派生缓存：ACCRUED／PARTIALLY_DEDUCTED／DEDUCTED／SETTLED_FINAL（终止处置完毕），复算口径同 B。

### 6.3 冻结：management_fee_deductions（M-09 补齐）

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| root_accrual_id | BIGINT | ○ | 债权根（控除只对 root 记账，族内更正不产生独立可控除额度） |
| settlement_id / settlement_line_id | BIGINT | ○ | 精算与对应行 |
| amount | BIGINT | ○ | 带符号：正式控除为正，控除冲销为负 |
| reversal_of_id | BIGINT | △ | 冲销指向原控除行 |
| idempotency_key | VARCHAR(120) | ○ | 租户唯一 |
| effective_status | VARCHAR(16) | ○ | CANDIDATE（精算草稿候选，不减余额）／EFFECTIVE（精算 FINALIZED 时同事务转正）／REVERSED |

- **并发与累计（M-09/INV-11）**：精算确定事务内锁 root accrual 行＋资金归属行，复算 B 后才许转 EFFECTIVE；Σ有效控除 ≤ A（族净额）。草稿精算只记 CANDIDATE，不占额度但画面提示「候选」；两份草稿争抢同债权时，先 FINALIZED 者得，后者在确定时被余额校验阻断并要求重算（DM-04）。
- **冲销生命周期（R2-05）**：①唯一有效关联：同一 (settlement_line_id, root_accrual_id) 至多一行 EFFECTIVE 正向控除（生成列＋UNIQUE 口径）；②冲销只采**负额 EFFECTIVE 冲销行**一种模式（reversal_of_id 指向原行），原行不改状态、不退出净额计算——有效控除额＝Σ全部 EFFECTIVE 行 amount（带符号）；禁止「原行标 REVERSED 退出＋再记负额行」的双重冲销；③同一原行可多次部分冲销，累计冲销绝对值 ≤ 原行金额（INV-11 净额口径）；④草稿重算：幂等键命中既有 CANDIDATE 时按草稿新金额**更新该候选行**（草稿非已确认事实），不新建行、不算冲销；精算 FINALIZED 后其控除行不可变，更正只走新冲销行。

### 6.4 冻结：management_fee_credits（超收义务，M-10）

负向更正使 A − R − W < 0 时，超出部分生成本表行（L 的载体）：root_accrual_id○、amount BIGINT○（正，义务生成额，不可变）、**occurred_accounting_month DATE○（义务发生记账月＝生成该义务的更正行 posted_month，R3-08）**、**来源引用二选一（R4-01 改定）**：精算控除来源时 origin_settlement_id○（原控除所在精算）＋origin_deduction_id○必填；超收来自终止处置外部回收（§6.5 EXTERNAL_RECOVERY 的回收额超过当时 B）时 origin_disposition_id○必填（指向该处置行）、origin_settlement_id／origin_deduction_id 为空——不得为外收来源虚构不存在的控除引用；两组来源不得同时填写。status（OPEN／PARTIALLY_SETTLED／SETTLED／REVERSED，**派生缓存**，按 movements 复算）、settled_amount BIGINT○ DEFAULT 0（**派生缓存**＝movements 清偿净额，禁止手工直写）、idempotency_key○。V0.11 的单值 settlement_mode／settled_settlement_id／repayment_entry_id 三列**撤回**——单值字段无法表达多笔部分清偿，清偿事实一律由下表逐笔承接。
- **逐笔变动事实（R3-03，新表 `management_fee_credit_movements`）**：

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| credit_id | BIGINT | ○ | 对应超收义务行 |
| movement_type | VARCHAR(16) | ○ | OFFSET（精算抵扣）／REPAYMENT（实际返还）／REVERSAL（冲销） |
| amount | BIGINT | ○ | **带符号**：OFFSET/REPAYMENT 为正（清偿额）；REVERSAL 为负 |
| source_kind / source_id | VARCHAR(24)/BIGINT | ○ | OFFSET→SETTLEMENT_LINE（精算 ADJUSTMENT 行）；REPAYMENT→FUND_ENTRY（实际返还资金分录）；REVERSAL→MOVEMENT 或 ACCRUAL_CORRECTION（见下） |
| reversal_of_id | BIGINT | △ | REVERSAL 必填：冲销清偿时指向原 movement；义务本身消减时指向生成该义务的更正 accrual 行（source_kind＝ACCRUAL_CORRECTION） |
| accounting_month | DATE | ○ | 本笔实际记账月（抵扣＝该精算月；返还＝返还入账月；冲销＝冲销入账月） |
| idempotency_key | VARCHAR(120) | ○ | 租户内唯一 |
| approval_ref | VARCHAR(120) | ○ | 对应已确认审批事实（精算审批／单独返还的 executive 批准，§14） |

- **派生口径**：清偿净额 settled_net＝Σ（OFFSET＋REPAYMENT 的 amount）＋Σ（指向 movement 的 REVERSAL amount，负）；义务消减额 reduction＝−Σ（source_kind＝ACCRUAL_CORRECTION 的 REVERSAL amount，负→正值）；有效义务额＝amount − reduction；**L_credit＝有效义务额 − settled_net ≥ 0**；status：L_credit＝0 且 settled_net＞0→SETTLED；L_credit＝0 且 settled_net＝0→REVERSED；settled_net＞0 且 L_credit＞0→PARTIALLY_SETTLED；其余→OPEN。L＝Σ各 credit 的 L_credit。
- **逐笔累计边界（R4-01，父 credit 行锁内校验，INV-11 同类口径）**：①任一时点 settled_net ≥ 0 且 settled_net ≤ 有效义务额——OFFSET／REPAYMENT 登记时若使 settled_net 超过有效义务额则拒绝（累计清偿不得超过有效义务额）；②指向 movement 的 REVERSAL 累计绝对值 ≤ 该原 movement 的 amount（逐原行上限），冲销后 settled_net 不得为负；③义务消减（ACCRUAL_CORRECTION 型 REVERSAL）累计 ≤ amount 且使 L_credit 恰达目标（见生成差额法跨行分配），不得使有效义务额小于已清偿净额；④**来源唯一性与跨 credit 累计上限（R5-01 改定，采方案 B：允许拆分）**：同一实际清偿事实（同一 source_kind＋source_id）对同一 credit 至多有效计入一次——重复登记由幂等键与（credit_id, source_kind, source_id）有效清偿唯一校验拒绝，冲销后以新行重登的除外（原行已被 REVERSAL 抵销）；**且跨全部 credits 累计受限**：归属同一实际清偿事实的全部有效清偿 movement（OFFSET＋REPAYMENT，扣除指向其的 REVERSAL 后取净额）合计 ≤ 该来源事实的有效金额（OFFSET→对应精算 ADJUSTMENT 行金额；REPAYMENT→对应 FUND_ENTRY 金额）——同一来源可拆分清偿多笔 credit，但各笔合计不得超过来源本身金额（反例复算见 §22.2a：来源 500 被两 credit 合计用 950 必须拒绝）。校验在**来源事实行锁**（或等效稳定锁）内复算 Σ 后登记，禁止两笔清偿并发各自通过单 credit 校验而合计超额；合法 REVERSAL 冲销后释放对应额度、可重新分配，但任何时点有效合计不得超过来源有效金额。V0.13 的单 credit 唯一性口径只能防同义务内重复、不能防跨义务重复使用，本款取代之。
- **生成差额法（R3-03）**：每次重算先落实全部已生效更正并复算 A／R／W——**核销调整（dispositions 冲销使 W 变化）必须先行登记，再计算 credits**；目标 L_target＝max（0, −（A−R−W））（per root）；Δ＝L_target − 当前 L：Δ＞0 才新建 credit 行（amount＝Δ，幂等键含 root＋族内生成序号）；Δ＜0 时**跨行分配消减（R4-01 改定，取代 V0.12「只消减最近一笔」口径）**：按 credit 生成序号**逆序（最近优先）**遍历全部 L_credit＞0 的 credit（**含 PARTIALLY_SETTLED**，不限 OPEN），逐笔消减额＝min（剩余 |Δ|，该行 L_credit），每笔登记一笔 ACCRUAL_CORRECTION 型 REVERSAL movement（金额＝−该笔消减额），直至 Σ消减＝|Δ|；任一行 L_credit 不得因消减为负（反例复算见 §21.2a）；Δ＝0 不登记任何行。已有 L 时禁止按 A−R−W 全额重复生成。
- **清偿方式冻结（R2-04 承接）**：部分返还、部分抵扣均可，逐笔 movement 承接且每笔必须有事实链接（见 source_kind）；**REPAYMENT 的语义是公司欠房东的钱随精算向房东返还（增加房东应收/单独返还），V0.10「随送金减额」表述错误、撤回**。义务未清偿前，该契约精算画面与月締め前置必须可见提示。**禁止把超收静默归零或计作新管理费收入**。

### 6.5 冻结：management_fee_dispositions（终止处置明细，M-11）

契约终止后残余债权（B>0）的处置逐笔登记：root_accrual_id○、disposition_type○（EXTERNAL_RECOVERY／WRITE_OFF）、amount○（**带符号：处置行正、冲销行负**，R3-03 统一——禁止「金额恒正」与「负额复算」并存）、accounting_month○、evidence_ref△（外部回收事实：入金参照/证据文件 link；WRITE_OFF 时为审批证据）、submitted_by○、approved_by○（≠submitted_by）、reason○、reversal_of_id△（冲销行必填，指向原处置行；同一原行累计冲销绝对值 ≤ 原行金额）、idempotency_key○。核销只减应收余额、不产生资金事实；外部回收必须有实际回收事实引用。W/R 净额＝Σ全部行 amount 带符号求和；有效处置累计（净额）≤ B；处置完毕且 B＝0 时 root 转 SETTLED_FINAL。V0.9 的单一 final_disposition 枚举**撤回**。

### 6.6 fee_plans 冻结

calculation_basis 枚举二值（CASH_COLLECTED/CONTRACT_RENT）；CONTRACT_RENT 的 API 放行属 G1-03。vacancy_exempt 在两基准下的语义按 §6.2 计算规则②。

### 6.7 与现行差异与切换

现行精算直算管理费。切换口径（与 M-36 联动）：自切换月起精算路径改走 accrual→deductions；历史 FINALIZED 精算不回溯；切换时未扣管理费结转以 OPENING accrual 落位（§11，key 前缀 `opening:`，basis_detail 注明来源精算）。

### 6.8 角色（§14 对齐）

看：hq_finance/executive/manager。手工更正（DIFFERENCE/REVERSAL）：hq_finance 发起、executive 审批。credits 抵扣随精算审批。dispositions：hq_finance 提交、executive 批准。

### 6.9 显式不做

管理费对外请款书/发票（控除型债权）；管理费滞纳金/利息（无定案依据）。

---

## 7. 费用明细×责任主体与立替（R07 落地，M-13～M-15 修订）

### 7.1 现行与差距

现行 work_orders 单一 cost_bearer＋三金额；费用以 work_order 为单位进精算。第一轮裁决：责任/付款/回收分离方向 PASS，但须建原始成本与责任分配两层（M-13）、统一清偿关系（M-14）、独立资金保留（M-15）。

### 7.2 冻结：expense_items（原始成本行，M-13 推荐案）

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| work_order_id | BIGINT | △ | 来源工事；非工事费用可空，此时 source_type/source_reference 必填（M-31 补列） |
| source_type | VARCHAR(32) | ○ | WORK_ORDER／MANUAL |
| source_reference | VARCHAR(120) | △ | MANUAL 时必填 |
| management_contract_id | BIGINT | ○ | 归属契约 |
| unit_id | BIGINT | △ | 共用部可空 |
| description | VARCHAR(255) | ○ | 原始费用内容（业者请款行粒度） |
| amount | BIGINT | ○ | 原始确定额 |
| tax_amount | BIGINT | ○ | 原始内税额 |
| confirmed_at / confirmed_by | DATETIME(6)/INT | ○ | 费用确定（检收联动）后才可分配/进精算 |
| branch_terms_version_id | BIGINT | △ | **R4-04**：费用确定时点营业所归属推导所依据的 management contract terms_version 行 ID（§13.2）；确定落定时必填、其后不可变；期初迁移历史无法确认时可空并按 §13.2 标注来源＝MIGRATION |
| status | VARCHAR(24) | ○ | CONFIRMED／CANCELLED（冲销更正，不物理删） |
| cancellation_reason | TEXT | △ | CANCELLED 必填 |

### 7.3 冻结：expense_liabilities（责任分配，M-13）

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| expense_item_id | BIGINT | ○ | FK 原始成本行 |
| cost_bearer_type | VARCHAR(24) | ○ | OWNER／COMPANY／TENANT／GUARANTOR |
| cost_bearer_party_id | BIGINT | △ | TENANT/GUARANTOR 必填；OWNER 由契约推导可空；COMPANY 空 |
| amount | BIGINT | ○ | 该主体负担额 |
| tax_amount | BIGINT | ○ | 该主体分担内税额 |

约束（INV-11）：同一 item 的有效 liabilities：Σamount 恰＝item.amount、Σtax_amount 恰＝item.tax_amount（**未分配齐不得进入正式费用确定/精算**；部分分配只许草稿态）；一税额不得多主体重复承担（由合计等式保证）。

### 7.4 冻结：付款、清偿与立替（expense_payments／liability_fulfillments，M-14）

`expense_payments`（实际付款事实）：expense_item_id○（付款针对原始成本行）、paid_date○、paid_amount○、payer_fund_source○（COMPANY_FUNDS／OWNER_DEPOSIT／DIRECT_PARTY）、fund_account_id△（前二必填且能力/性质匹配：COMPANY_FUNDS→COMPANY_FUNDS 性质口座，OWNER_DEPOSIT→OWNER_FUNDS 口座；R2-03 名称统一）、payee_party_id○、fund_ledger_entry_id△（DIRECT_PARTY 时空）、entry_kind○（ACTUAL／OPENING_TAKEN_OVER——期初接管的历史付款不生成新台帐分录，fund_ledger_entry_id 必空，M-23/M-31）、payment_group_id△（一笔业者付款覆盖多个责任项时拆行共用同组，R2-07）、idempotency_key○、reversal_of_id△、**withdrawal_refund_id△（R4-03：PAYMENT_WITHDRAWAL 退款后的再付款行必填，指向原退款冲销行；其余行为空）**、**t_quota_amount BIGINT△（R5-02：PAYMENT_WITHDRAWAL 退款冲销行必填——本行生成的待再支付额度，不可变，口径见退款两性质②；其余行为空）**、**t_consumed_amount BIGINT△（R5-02：withdrawal_refund_id 非空的再付款行必填——本行消耗的待再支付额；其余行空）**。**全部付款必须逐笔指定 liability_id**（expense_payments 增补 `liability_id BIGINT`：ACTUAL 付款必填——含 OWNER_DEPOSIT 与 DIRECT_PARTY，杜绝多责任主体下的归属歧义，R2-07）。
- **期初接管双金额字段（R4-05）**：entry_kind＝OPENING_TAKEN_OVER 的行增补两独立金额列：`historical_paid_amount BIGINT`（历史实际有效付款额——用于业者未付与 F 的付款侧）与 `opening_receivable_amount BIGINT`（迁移时点未回收立替净余额——用于 D 的本金侧 P），两列对 OPENING 行**必填**、对 ACTUAL 行**必须为空**；OPENING 行 paid_amount 登记为与 historical_paid_amount 同值（兼容非空口径），但一切公式复算以两新字段为准、paid_amount 不参与 OPENING 行计算。两金额必须各有可信来源（迁移 payload 与来源证据，§11.3 分别对账）：historical_paid_amount 证明「业者已收多少」，opening_receivable_amount 证明「公司还剩多少没回收」，**不得由一金额推导另一金额**（迁移前历史回收额不另行落位、更不得重演）。

`liability_fulfillments`（统一清偿关系，M-14；**语义按 R2-07 分离**）：liability_id○、fulfillment_type○、amount○（带符号）、source_ref○（settlement_line_id／charge_id＋allocation_id／payment_id 等多态引用＋source_kind 枚举）、idempotency_key○、created_actor_type。类型语义冻结：

| 类型 | 经济含义 | 影响的余额 |
|---|---|---|
| ADVANCE_RECOVERY | 精算控除**回收已实际立替**的资金 | 计入 R（减 D）；**不减 U、不计入 F**（履行已由原立替付款行计入 F，R3-05） |
| EXPENSE_RESERVATION | 精算控除**保留未付费用**的房东资金（公司尚未付款） | 生成 §7.5 保留：**增 Q、减 N；不减 U、不减 D**（R3-05） |
| TENANT_CHARGE_ISSUED | 请款已生成——仅请求、非回收 | 无 |
| TENANT_PAYMENT_ALLOCATED | 租户实付消込 | **不计入 F、不减 U（R4-03 改定）**：与未回收立替匹配的部分计入 R（减 D）；尚无立替可匹配的部分为租户待支付资金 W_t（见余额模型），后续业者付款行计入 F 时同事务转入 R。租户偿还公司是立替回收、不是第二次业者付款 |
| DIRECT_PAYMENT | 责任主体直接付款（对应 DIRECT_PARTY 付款行） | 经付款行计入 F，减 U |
| SETTLEMENT_PAYMENT | 預り金直付业者（对应 OWNER_DEPOSIT 付款行） | 经付款行计入 F，减 U；有保留时同步消耗 Q（movement CONSUME） |
| REVERSAL | 上述任一的冲销（reversal_of 指向原行） | 逆向恢复对应余额 |

精算控除一行 settlement_line 对费用只能归类为 ADVANCE_RECOVERY 或 EXPENSE_RESERVATION 之一（按控除时点该 liability 是否已有实际立替判定并登记），禁止同额双记（R07 组3）。

- **余额四量模型（R3-05 改定，取代 V0.11 三余额口径；R4-03 修正 F 与立替债权口径）**：per liability 定义：**C**＝有效责任额（liability.amount 经更正后的有效值）；**F**＝有效实际履行额＝Σ归属该 liability 的 ACTUAL 付款行有效净额（COMPANY_FUNDS＋OWNER_DEPOSIT＋DIRECT_PARTY 三来源，带符号含冲销；OPENING_TAKEN_OVER 按 **historical_paid_amount** 计入，R4-05）。**F 只计实际付款事实**：一切 fulfillment 行（ADVANCE_RECOVERY／EXPENSE_RESERVATION／TENANT_PAYMENT_ALLOCATED 等）本身都不是履行、不得计入 F（R4-03——V0.12「F 含租户消込」口径撤回：租户偿还公司属立替回收，计入 F 会使 F 双计、U 为负，反例复算见 §21.2c）；**U＝C − F**（责任未履行额）；**Q**＝尚未消耗的有效资金保留（§7.5 movements 复算）；**N＝U − Q**（尚需筹措或控除的责任额）。恒须 U≥0、Q≥0、N≥0、Q≤U。**实际新增筹措上限 N_new＝N − W_t − T（R5-02 落位，下限 0）**：N 的定义与四量模型不变；但 W_t（租户已付待支付资金）与 T（已回收待再支付额）均为已筹措在公司手的专款，同一金额不得再次筹措。**两类额度适用范围分开（R6-01 改定，取代 V0.14「新增回收判定一律以 N_new 为有效上限」口径；N_new 公式本身不变、不改）**：N_new 只限制**尚未履行费用的新增筹措**——新增 EXPENSE_RESERVATION（含精算控除归类为保留的筹措）以 N_new 为有效上限（保留额 ≤ 当时 N_new，并受 §9.2 可用资金约束）；租户消込中尚无立替可匹配的新增待支付资金 W_t（allocation 行 pending 部分的登记判定）以 N_new 为上限（pending 部分 ≤ 登记时点计入本行前的 N_new，超出部分不属本 liability 的 W_t、不得登记为本 liability 的 pending）。**已经实际发生的立替债权回收不受 N_new 限制**——ADVANCE_RECOVERY 以 **D** 为有效上限（并受 §9.2 可用资金约束），TENANT_PAYMENT_ALLOCATED 中与既有立替匹配的部分（matched 部分）以 **D** 为上限。同一笔租户消込同时含回收与待支付两部分时，matched 部分按 D 判定、pending 部分按 N_new 判定，分别校验、互不占用对方额度。**D 限制已经发生的债权回收，N_new 限制尚未履行费用的新增筹措，两者不能互相替代**：D＞0 而 N_new＝0 时既有立替回收照常放行（R07 组1，复算见 §23.2a）；N_new＞0 而 D＝0 时不得以筹措额度冒充回收（§19.3 组3 ③的阻断结论不变）。Q、W_t、T 三者互斥：Q 只源于精算控除保留（房东资金）、W_t 只源于租户消込未匹配部分（租户资金）、T 只源于付款撤回退款中的已回收部分（已回收资金），来源事实互不重叠，同一金额至多落入一类；复算 N_new＜0 即口径异常、阻断入账并报警（不得静默钳零放行）。本款不改变 §9.2 契约可用资金公式，仅明确 W_t、T 同 Q 一样属专款占用、不计入自社可用资金（W_t/T 的定义见下文立替债权与退款两性质）。**同一笔金额只计一次**：保留发生只增 Q（不动 F/U）；使用保留付款时 F 增、Q 减（U 随 F 减）。
- **立替债权等效式（R4-03 冻结，取代 V0.12 未回收立替直算式）**：per liability 定义：**P**＝有效立替本金＝ΣCOMPANY_FUNDS ACTUAL 付款净额（带符号含冲销）＋ΣOPENING_TAKEN_OVER 的 **opening_receivable_amount**（接管净余额本身即本金，**不得再扣迁移前历史回收**，R3-09／R4-05）；**R**＝有效回收净额＝Σ有效 ADVANCE_RECOVERY＋Σ有效 TENANT_PAYMENT_ALLOCATED 中已与立替匹配计入的部分（见 W_t）**−Σ已实际返还或抵扣额**（返还义务清偿使 R 同额减少）；**L**＝尚未清偿的超回收返还义务（advance_refund_obligations 有效残额，逐笔事实复算）；**T**＝付款撤回待再支付余额（见退款两性质②，逐退款冲销行复算）；**D＝P − R ＋ L ＋ T**＝公司尚可回收的立替债权（原「自社未回收立替额」统一改称 D）。恒须 D≥0：任一事实使复算 D＜0 时，超出部分必须先按其性质转为 L（可返还超回收）或 T（撤回待再支付）后方可入账，不得静默为负。**租户待支付资金 W_t（派生，非新表）**：租户消込先与当前 D 匹配计入 R；无立替可匹配的超出部分记 W_t（由 allocation 行与后续付款行的匹配复算），该资金在业者付款发生前属**待支付资金**（公司持有、专款待付），不是已完成履行；对应业者付款行生成时，W_t 中等额部分同事务转入 R、W_t 相应减少。**W_t 匹配事实口径（R5-02 补齐）**：每笔 TENANT_PAYMENT_ALLOCATED 行登记时即拆分并固化两额——matched_amount（与当时有效立替匹配、计入 R 的部分）与 pending_amount（未匹配、计入 W_t 的部分），两额之和＝该行 amount，登记后不可变（更正走冲销行并按同口径拆分）；W_t（per liability）＝Σ有效 allocation 行 pending_amount − Σ转入额。转入只以业者付款行为事实载体：付款行生成时逐笔指明其消耗的 allocation 行与转入额（付款行↔allocation 行关联登记），单笔转入 ≤ 该 allocation 的 pending 剩余额且 ≤ 付款行金额，per liability 累计转入 ≤ Σpending_amount（付款行锁内校验）；**付款侧合计上限（R6-01 落位，与 R5-01 跨 credit 累计上限同构）**：同一付款行的有效转入额合计 Σ ≤ 该付款行有效付款金额（＝该行 paid_amount − Σ指向该行的有效冲销金额）——逐 allocation 单笔约束与 per liability 累计约束之外另立此付款侧累计约束，校验在付款事实行与各 allocation 行的稳定锁内同时复算付款行剩余可转入额度与 allocation 的 pending 剩余额度后登记；付款行冲销时同事务冲销其转入（W_t 与 R 逆向恢复），被冲销的转入按原关联**释放**付款侧额度与该 allocation 的 pending 剩余额度，释放后可重新转入、任何时点合计仍不得超上限（复算见 §23.2b）。禁止仅凭时点余额推断历史匹配——匹配、转入、冲销均须逐笔事实关联可复算（复算见 §22.2c）。D 与各分量在义务生成、部分/全部清偿、再次更正时均须可逐步复算（生命周期复算见 §21.2c）。
- **业者未付额（per expense_item，R4-03 改定）**＝**有效成本净额** − ΣACTUAL 业者付款：有效成本净额＝该 item 的有效成本额（原始 amount 经 CANCELLED／更正后的有效值，与 Σ有效 liabilities 的 C 恒等，§7.3 约束）；付款侧**三来源全含 DIRECT_PARTY**，逐笔归属 item，带符号含冲销；OPENING_TAKEN_OVER 按 **historical_paid_amount** 计入（已付清业者的历史费用迁移后不得重现应付，R3-09／R4-05）。费用减额后必须以有效成本净额复算，禁止以原始成本重现已消减的应付。
- **累计约束（INV-11 净额，R3-05 改定）**：任一 liability 的 F ≤ C（付款登记时父行锁内校验）；D ≥ 0（复算为负时先按性质转 L／T，见立替债权等效式）；新 EXPENSE_RESERVATION 只许在 N_new＞0 范围内生成（保留额 ≤ 当时 N_new，R5-02 改定——V0.13「保留额 ≤ 当时 N」未排除 W_t/T 已筹措专款，撤回）；回收类判定（ADVANCE_RECOVERY、TENANT_PAYMENT_ALLOCATED 的 matched 部分）以 D 为累计上限、不受 N_new 约束（R6-01 适用范围改定，见四量模型款）；生成 TENANT 请款不减少任何余额（DM-10）；精算控除以 FINALIZED 转 EFFECTIVE 的 settlement_lines 为事实（与 §6.3 同模式：草稿候选不占额度）。
- **业者退款两性质与返还义务（R3-05 新增）**：业者退款必须登记 `refund_kind` 并关联原付款行与对应成本/责任事实，两性质严格区分：①**COST_REDUCTION（费用减额退款）**——原费用责任同步减少：经成本更正事实减 C（及 item 有效额），原付款以冲销行减 F 与 P；若已回收额超过消减后的有效立替净额，超出部分生成**公司对责任主体的返还义务**（新表 `advance_refund_obligations`：liability_id○、origin_payment_id○（被退款付款行）、amount○（正，义务额）、**occurred_accounting_month○（义务发生记账月＝退款事实记账月，R4-04）**、settled_amount（派生缓存）、status（OPEN／PARTIALLY_SETTLED／SETTLED，派生缓存）、idempotency_key○；**清偿不设单值方式列**（与 R3-03 同类口径）：逐笔清偿事实由事实侧关联本行——抵扣经 settlement_lines 的 ADJUSTMENT 行以 source_kind/source_id 指向本义务、实际返还经资金分录以 source 指向本义务，settled_amount 为其净额复算；**清偿守 R4-01 同类规则（R4-03）**：逐笔累计清偿 ≤ 义务额、清偿净额不得为负、同一清偿事实不得重复关联两笔义务（来源唯一性）、义务的冲销/再计算只走带符号更正事实；未清偿前精算画面与月締め前置可见提示）。义务生成与清偿在 D 公式中的联动：生成时 L 同额增、实际返还/抵扣清偿时 R 与 L 同额减，D 全程不变（生命周期复算见 §21.2c）。**返还义务再更正目标余额（R5-02 落位）**：per liability 定义 **L_target＝max（0, R − P − T）**；凡影响 P／R／T 的事实（成本恢复、实际补付、回收增减、撤回退款、COST_REDUCTION 退款）登记后，先按 L_target 与当前有效 L 的差额调整义务、再计算 D：差额＞0 生成新义务行（amount＝差额，生成规则同①）；差额＜0 按义务生成序号**逆序（最近优先）**逐笔消减（逐笔消减额＝min（剩余差额，该行未清偿残额），以带符号更正事实关联该义务行登记，任一行残额不得为负），直至 Σ消减＝差额绝对值；差额＝0 不登记。清偿使 R 与 L 同额减、L_target 同步同额减，不触发差额调整。**未清偿 L 不得直接转换成新立替债权**：成本恢复＋实际补付时先消减 L 至 L_target，剩余补付额才经 P 形成 D（反例复算见 §22.2d：L＝3,000 未清偿时补付 2,000 → L→1,000、D＝0）。本目标式与 §6.4 credits 的生成差额法同构，不建通用债权引擎。②**PAYMENT_WITHDRAWAL（付款撤回退款）**——原费用责任**仍然存在**：只冲销原付款（F、P 减，U 与业者未付同额恢复），不减 C、不生成返还义务；已回收超过净立替的差额为**待再支付额 T（R4-03 落位、R5-02 生成额改定）**：**事实载体**＝原退款冲销行本身，不建新表；**逐冲销行三额区分（登记时固化、不可变）**：实际退款额 refund_amount＝|该冲销行金额|；待再支付生成额 **t_quota_amount＝min（refund_amount, max（0, R_退款时点 − P_退款后））**——只取退款中「已回收超过退款后净立替」的部分，尚未回收的退款部分只是立替本金的减少、永不生成 T；未回收部分＝refund_amount − t_quota_amount（派生，不落列）。逐行余额 T_row＝t_quota_amount − Σ关联再付款的 t_consumed_amount，T＝Σ各 T_row ≥ 0。再付款行以 withdrawal_refund_id 指向该冲销行并逐笔登记 t_consumed_amount：实际再付款增 P 与 F，其中属已回收资金的部分消耗 T（t_consumed_amount ≤ 该行 T_row 剩余额且 ≤ 本行 paid_amount），超出部分为新立替、经 D 形成新债权；**累计上限以原始额度为比较基准**：同一冲销行的 Σt_consumed_amount ≤ t_quota_amount（原付款行锁内校验，不得以不断减少的 T_row 残额与历史累计直接比较），再付款总额本身另受业者未付（U）上限约束、只许针对**同一 expense_item**。V0.13「T_row＝退款全额 − 再付款净额」与「再付款累计 ≤ T_row」两口径已被五审反例证伪（部分回收时 T 虚增，见 §22.2b），本款取代之；**资金占用语义冻结**：T 对应资金已回收在公司手、专款待付业者——不得计入自社可用资金、不得以抵扣/返还方式清偿（与 L 严格区分）、不得就同额再向责任主体回收（D 公式中 T 为加项正表达此占用：它抵减可回收额而非形成新债权）。**禁止**仅冲销 ADVANCE_RECOVERY 把退款变成对房东的新立替债权（V0.11 组4 口径撤回）；退款性质未判明前不得登记退款事实。
- work_orders.cost_bearer 降为兼容镜像（单主体时与唯一 liability 一致；多主体时取金额最大者；新代码以 liabilities 为准，§15 切换）。

### 7.5 冻结：expense_reservations（待支付资金保留，M-15/R07-03）

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| liability_id | BIGINT | ○ | 对应责任项 |
| settlement_id / settlement_line_id | BIGINT | △ | 对应已生效精算控除；期初来源时为空、改填 migration_item_id（R2-15） |
| migration_item_id | BIGINT | △ | 期初接管来源（与 settlement 二选一必填） |
| reserved_amount | BIGINT | ○ | 原始保留额 |
| status | VARCHAR(16) | ○ | ACTIVE→EXHAUSTED／RELEASED（由 movements 复算的派生缓存） |

**变动事实（R2-08／R3-06 闭合改定）**：新增 `expense_reservation_movements`：reservation_id○、movement_type○（CONSUME／RELEASE／REVERSAL）、amount○（**带符号：CONSUME/RELEASE 为正，REVERSAL 为负**）、payment_id△（CONSUME 必填，对应实际付款行）、**release_basis_kind／release_basis_id△（RELEASE 必填：SETTLEMENT_DEDUCTION_REVERSAL＝原精算控除冲销行／LIABILITY_ADJUSTMENT＝责任调整事实，无依据不得解除）**、reversal_of_id△（**REVERSAL 必填，指向原 movement；同一原行累计冲销绝对值 ≤ 原行金额**）、accounting_month○、idempotency_key○。保留余额 **Q＝reserved_amount − Σ全部 movements 的 amount（带符号求和）**，恒 ≥0。**跨 reservation 消耗上限**：同一 payment_id 分配给全部 reservations 的有效 CONSUME 净额合计 ≤ 该付款行 paid_amount（付款行锁内校验，禁止一笔付款被多份保留重复消耗）。**来源唯一性**：同一精算控除（settlement_line_id）至多生成一笔 reservation（UNIQUE（tenant_id, settlement_line_id），期初来源同理 UNIQUE（tenant_id, migration_item_id），二选一口径 §7.5 表），禁止针对同一控除重复生成。消耗必须对应实际付款，解除必须对应合法更正，禁止只改 status 写余额。部分控除→部分保留、部分支付→部分 CONSUME、部分解除→部分 RELEASE，均逐笔 movement 承接。
资金语义：保留额仍属契约預り金，**不属可送金余额、不属自社可用资金**（§9.2 扣除）。禁止以 expense 状态字段代替本表（V0.9 的 SETTLED 派生口径撤回；expense_items.status 只表达原始成本行生命周期）。

### 7.6 角色（§14 对齐）

看：manager/hq_finance/executive。费用确定：manager；责任分配登记：manager，hq_finance 复核（画面口径，系统不设复核状态）；付款事实登记：hq_finance（**登记≠支出授权**——支出授权走付款审批流，属 G1-03 功能，本模型只记事实与操作者，M-34）；立替回收随精算审批。

### 7.7 显式不做

比例自动分摊引擎（G2-02，分配靠人工登记明细）；业者请款书生成（G1-04）。

---

## 8. 敷金与保证代偿（M-16/M-17/M-42/M-43 修订）

### 8.1 敷金（deposits 扩展）

现行 E15：agreed/received/refunded/transferred 金额列＋状态机，custodian_type 现行种子值 **COMPANY**（迁移专项实读）。冻结：

- deposits 增补：`custodian_party_id BIGINT NULL`（保管主体：管理公司保管时＝自社登记 party；房东保管时＝owner party）、`applied_amount BIGINT NOT NULL DEFAULT 0`（已生效控除累计，派生缓存，M-16）。
- **custodian_type 兼容映射（不直接改义）**：现行值 COMPANY 登记为「管理会社保管」语义，与目标枚举映射 COMPANY→MANAGER；目标枚举冻为 OWNER／MANAGER／OTHER，新写入用目标值，存量值按映射读（§15.2）。
- **保管资金隔离（M-42）**：custodian_party_id 的来源＝parties 中登记的自社行（部署初始化时以 company_settings 对应登记，幂等）或 owner party；**管理会社实际持有的敷金必须位于 OWNER_FUNDS（預り金性质）口座**，与房东自行保管的敷金（不进本系统资金）严格区分——后者 deposits 只记契约额与保管者，不产生台帐分录（fund 事实以 custodian 判定：MANAGER 保管才有 DEPOSIT 台帐）。
- **余额公式（M-16）**：敷金余额＝received − refunded − transferred − applied ＋ 各逆向更正（带符号分录复算为准，金额列为缓存）。applied 的事实载体为新表 `deposit_applications`：deposit_id○、application_path○（COMPANY_HELD／OWNER_HELD，R2-09）、applied_to_kind○（UNPAID_CHARGE／EXPENSE_LIABILITY）、applied_to_id○、amount○、allocation_id△（COMPANY_HELD 必填：对应请款/责任项的唯一清偿事实 payment_allocation 或 fulfillment）、fund_conversion_entry_id△（COMPANY_HELD 必填；OWNER_HELD 必须为空）、external_evidence_ref△（OWNER_HELD 必填：房东侧控除的可信依据）、settlement_ref△（退去精算引用，G1-05 生成）、**branch_terms_version_id△（R4-04：控除确定时点营业所归属推导所依据的 management contract terms_version 行 ID，落定不可变；迁移历史无法确认时可空＋MIGRATION 标注）**、reversal_of_id△、idempotency_key○。
- **控除清偿链（R2-09）**：管理公司实际持有敷金时，控除生效＝三事实同事务：①deposit_applications 登记；②对应请款/责任项的清偿事实（allocation/fulfillment）生成——只改台帐类别而不清偿请款**禁止**（否则租户被重复督促/消込）；③资金性质转换分录（DEPOSIT→OWNER_RENT 等，同一 transaction_group 成对）。任一步失败全部回滚。房东自行保管时只登记 OWNER_HELD 外部控除与清偿事实，不制造管理公司银行/台帐流水。
- **性质转换口径（M-16）**：敷金本金永不直接列租金收入；控除清偿家賃时经转换分录将该额转为 OWNER_RENT 性质后按普通收纳承接精算；清偿费用时转入对应费用清偿链。转换只在控除**生效**时发生（退去精算确定时点）。
- 退去精算构成（施工 G1-05）：控除上限＝各对象**有效未清偿额**（非原始确定额，R2-09）；余额 −（TENANT 负担 expense_liabilities 未履行额）−（未収 charges 余额）＝返還額（负为追收）；控除行引用完整性与累计约束按 INV-11 净额口径。

### 8.2 保证代偿（guarantee_contracts／subrogation 结构化，M-17/M-43）

`guarantee_contracts`：lease_id○、guarantor_party_id○、contract_number△、coverage_scope JSON○、coverage_limit_amount△、guarantee_fee_charge_type_id△、start_date○、end_date△、status（ACTIVE→ENDED/CANCELLED）。**M-43 重叠规则**：同一 lease 同一费目（coverage_scope 元素）在同一期间只许一份 ACTIVE 保证契约承接代偿（父 lease 行锁＋事务校验）；多份并存时以 start_date 在先者为该费目承接者，后者只承接未覆盖费目，代偿请求必须逐请款指定唯一 guarantee_contract。

`subrogation_claims`（请求头）：guarantee_contract_id○、claim_month○（origin）、claimed_at○、status（由明细金额派生，见下）、resolved_at△。
`subrogation_claim_lines`（请求明细，M-17／R2-10／R3-07）：claim_id○、charge_id○、claimed_amount○（≤该请款未清偿额）、rejected_amount BIGINT○ DEFAULT 0（**派生缓存**＝结果事实 REJECTED 净额）、cancelled_amount BIGINT○ DEFAULT 0（**派生缓存**＝结果事实 CANCELLED 净额）。**结果事实（R3-07，新表 `subrogation_claim_line_results`）**：claim_line_id○、result_type○（REJECTED／CANCELLED／REVERSAL）、amount○（带符号：REJECTED/CANCELLED 正、REVERSAL 负）、evidence_ref○（拒付/取消/更正证据必填）、reversal_of_id△（REVERSAL 必填指向原结果行；累计冲销 ≤ 原行金额）、accounting_month○、idempotency_key○——拒付/取消不得只改缓存列，必须有结果事实；更正只走 REVERSAL 结果行。**明细累计边界（R3-07，父 claim 行锁内校验）**：每条明细的有效代偿（Σsubrogation_allocations.allocated_amount 净额）＋rejected 净额＋cancelled 净额 **≤ claimed_amount**，恒须成立；待处理额＝claimed − 代偿 − rejected − cancelled ≥ 0。后续实际代偿与既有拒付结果冲突时，**先以 REVERSAL 结果行受控更正拒付事实，再登记代偿关联**，禁止直接叠加冲破边界。头状态由明细汇总派生（可明确区分）：仍有待处理额 → CLAIMED/PARTIALLY_PAID；待处理额全零且代偿＝请求 → PAID；待处理额全零且代偿＞0（或代偿与拒付/取消并存）→ CLOSED_PARTIAL；待处理额全零且代偿＝0、全额拒付 → **CLOSED_REJECTED**；全额取消 → **CLOSED_CANCELLED**（R3-07 新增两终态）。
**实际代偿清偿事实＝payment_allocations**（payments.payment_source=GUARANTOR_COMPANY 的入金向 charges 的消込为唯一事实）；claim_lines 经新表 `subrogation_allocations` 关联（claim_line_id○、allocation_id○、allocated_amount○（本关联计入额）、**accounting_month○（本行记账月＝消込确定月，可与 payment 入金月不同，R3-08）**）表达对应，禁止以 JSON 集合作为清偿依据（V0.9 的 covered_charge_ids 降为证据快照，可空）。**allocation 唯一归属（R2-10）**：allocation 必须与对应 charge、保证契约及付款来源一致；同一 allocation 向多条 claim_lines 分配时 Σallocated_amount ≤ allocation 金额（父行锁校验），禁止整额重复计入多条请求。
- 状态派生：代偿入金被冲销时状态回退重算。督促抽出只排除**实际有效消込**部分（按 allocations 金额），不按请求额整笔排除（M-17）。
- 个人连带保证人与保证会社两套关系不合并（承接不变）。本产品不提供敷金利息计算（M-48 表述口径：产品范围决定，不作法律结论）。

### 8.3 角色（§14 对齐）

敷金：看 管理侧＋owner（自身）；返还 hq_finance 发起、executive 审批。保证：manager 登记契约，hq_finance 登记代偿请求与结果。

---

## 9. 精算主体与送金接口

### 9.1 现行与差距

现行 E16/E17/E18 已验收（主体＝契约×月、双人审批、状态机、F03）。第一轮裁决：主体 PASS；可用资金定义（M-18）、同月唯一性（M-19）、FINAL 后事实（M-20）、R09/R10 接口（M-35）必修。

### 9.2 冻结：契约可用资金与精算公式（M-18）

- **契约可用资金（时点定义，R2-11 改定）**：Available＝EligibleBalance − ExpenseHolds − RemittanceHolds − OtherHolds。①**EligibleBalance**＝该契约 OWNER_FUNDS 台帐有效分录（IN−OUT）中**已满足房东精算资格**的部分：未识别资金、未消込资金、前受金、敷金（DEPOSIT 类别单列永不计入）、自社资金一律不计入；②**ExpenseHolds**＝Σ有效 reservations 待支付额（§7.5）；③**RemittanceHolds**＝Σ义务额中**仍在实际资金余额内但已承诺不得再用**的部分：OPEN 与 INSTRUCTED（已指示未确认出帐）全额占用；UNKNOWN 分两种——已由台帐确认实际出帐的金额已离开余额、**不得再扣**，未确认出帐的仍占用；期初导入的 **UNVERIFIABLE**（debit_evidence_status＝UNVERIFIABLE，§11.3）**不进本公式猜测**：金额是否仍在实际余额内不可知时，对受影响契约实施 **fail-closed 冻结**——该契约 Available 冻结（不得生成新送金义务、不得新增 reservations 等资金占用、不得继续送金），直至取得银行证据完成对账定性（转 DEBIT_CONFIRMED／DEBIT_NOT_CONFIRMED 后按本条既有口径处理）；禁止为满足非负余额伪造出帐或解除占用（R3-09）；④**OtherHolds**＝冻结登记的其他占用（期初接管占用 §11.3 等）。**本次精算自身的控除与本次生成的义务不重复扣减**：available 在精算计算时点以「控除前」口径复算，精算行内的控除是 available 的分配而非二次占用。opening_available 的语义冻结为**期间开始时点**的 available 快照值（精算行落库），本期 collected 只记本期新增收纳，二者不得重复累计（M-18）。
- 精算 payable＝min（opening_available＋collected−fee−expenses−advance_recovery±adjustment 所得， 同公式计算的期末 available），且 ≥0；每一步控除仍受各自累计约束与资金支持校验（下限 0 不代替逐项校验）。
- owner_settlements 增补：`settlement_kind VARCHAR(16) NOT NULL DEFAULT 'REGULAR'`（REGULAR／FINAL／**SUPPLEMENTARY**——M-20 终止后补充清算，original_settlement_id 指向 FINAL 行，增补 supplementary_seq／origin_period／accounting_month 三列／**OPENING**——期初导入精算，§11.3）、`branch_id_snapshot BIGINT NULL`（§13.2，确定时点的营业所归属快照）、`branch_terms_version_id BIGINT NULL`（R4-04：FINALIZED 时点归属推导所依据的 management contract terms_version 行 ID，与快照同时落定、不可变）。

### 9.3 冻结：同契约同月唯一有效精算（M-19）

- **两类唯一性分离（R2-12 改定）**：①**周期精算**（REGULAR／FINAL）：同一 (tenant, contract, settlement_month) 至多一份有效精算（状态 ∈ SUBMITTED/APPROVED/FINALIZED 的非取消行）；生成列 `active_month_key` 只对周期精算的有效行生成（＝contract_id:month），其余 kind 为 NULL，＋UNIQUE(tenant_id, active_month_key)。②**非周期清算**（SUPPLEMENTARY／OPENING）：不占周期键；以来源身份唯一——SUPPLEMENTARY 唯一键 (original_settlement_id, supplementary_seq)，OPENING 唯一键 (migration 来源身份，§11.2)。禁止靠改记账月规避唯一键。
- FINAL 与 REGULAR 关系冻结：契约终止月的唯一有效周期精算即 FINAL（该月不得另存 REGULAR 有效行）；FINAL 之后的新事实走 SUPPLEMENTARY：必须关联 original FINAL、带自身稳定 ID、origin_period（＝FINAL 所在月）、accounting_month（记账月）、supplementary_seq（同 original 内递增）；其控除的原始来源累计约束仍跨全部精算类型生效（INV-11）。

### 9.4 FINAL 后迟到事实（M-20）

FINAL＝正常周期终结，**不冻结该契约的一切后续财务事实**：迟到入金、银行退汇、修缮退款、管理费更正、敷金差异等以 SUPPLEMENTARY 精算（或对应领域更正行）承接，全程受期间锁（记账月须开放）、双人审批、INV-11 约束；未完送金义务/待支付保留/敷金・保证责任不因 FINAL 自动解除；旧债权禁止转新契约（M-03）。

### 9.5 冻结：R09/R10 共享接口（M-35／M-24／M-27）

本步只冻**接口与事实所有权**，功能规格（CSV 格式、状态机全图）在 G1-03。

**R09 四层身份**（事实所有权冻结）：①银行交易层 `bank_transactions`（接口占位：来源文件/行、银行参照、金额、日期、名义）；②payments（归属后入金事实，现行）；③归属（独立 attribution 事实承接：归属确定与更正以 attribution 记录/版本化关联表达，**不得只改 payments.management_contract_id 就宣称四层幂等**，R2-20）；④payment_allocations（清偿事实，现行）。四层各自幂等，层间只引用不复制金额事实。**交易身份分层（R2-20）**：银行提供的可信交易唯一身份（银行交易 ID 等，有则必填）／文件内部行身份（文件哈希＋行序，只证明该文件该行已处理）／跨文件疑似重复候选（系统提示）／人工确认结果（登记人＋依据）四者分离冻结：不得因金额/日期/名义一致自动合并，也不得因换文件行身份变化就重复入账。
**入金五状态**（派生口径冻结）：未識別（management_contract_id 空）／識別済未消込／前受（消込対象为未来月）／一部消込／消込済——由 payments.status＋allocations 累计派生，禁止单字段混存。
**R10 送金四实体接口**：`remittance_obligations`（settlement_id○、payee_destination_id○（§下）、amount○、status：OPEN→INSTRUCTED→CONFIRMED／FAILED／UNKNOWN（结果不明，冻结）／CANCELLED）——FINALIZED 精算生成独立义务，与精算状态分离（INV-07）；**义务独立性（R2-20）**：义务由精算确定唯一生成，重新生成送金文件不得重复产生义务（obligation 对 settlement 唯一）；`remittance_attempts`（obligation_id○、attempt_seq○（义务内唯一连号、稳定身份）、batch_id△、submitted_at、result、evidence_id△）——UNKNOWN 时禁止新尝试；FAILED 恢复可重发只许两种证据：可信证据证明未发生出帐，或已实际退汇并完成确认登记；`remittance_batches`（file_hash、total_amount、row_count、generated_at、生成后不可变）与 attempt 行级对应可追溯（batch 行 ↔ attempt 关联）；银行结果部分成功时**按义务行核对**，批次状态由行结果派生，不设批次级笼统成功；**出帐事实与银行确认事实分别承接**（实际出帐＝台帐/口座分录事实，确认＝bank_evidences），生成文件或提交文件不等同支付成功。现行 owner_remittances（模拟）保留为样品/模拟实现，**其 SIMULATED_REMITTED 成功唯一约束不得复用为真实送金安全保证**（迁移专项裁决）；真实义务以 obligations 为准，模拟与真实以 is_simulated 维度隔离（INV-10）。
**送金目的地版本接口（M-27）**：新表 `remittance_destinations`：payee_party_id○、destination_version INT○（payee 内连号唯一）、bank_code/branch_code/bank_account_type/bank_account_number/bank_account_holder（受控保存，掩码与 step-up 口径同 §5.2；或 external_ref 指向经验证的外部保管，二选一在 03 定版，本步冻字段并存）、status（PENDING_CONFIRMATION→ACTIVE→RETIRED）、confirmed_by○（≠登记人）、evidence_file_id△（§12）、effective_from○。送金义务生成时把目的地全字段抄入 obligation 的 destination_snapshot（不可变）；目的地变更只新建版本，不改历史义务。
**未知结果义务（M-24）**：期初导入与运行期同口径——UNKNOWN 义务保持资金占用（§9.2 公式已含），不得再次发送，直至银行证据对账定性。

### 9.6 角色（§14 对齐）

精算生成/提交：hq_finance；审批：executive/manager（≠提交人）；义务生成随精算 FINALIZED 自动（SYSTEM）；送金尝试登记：hq_finance。

---

## 10. 月締め模型（M-21/M-29 修订）

### 10.1 现行

平台 month_closes（period/snapshot_version/status/snapshot＋sha256/prepared_by/closed_by/reopen 字段/version）＋month_close_period_locks；rental 已联动（T12 实测 423）。

### 10.2 冻结口径

- 主体＝部署租户×period（YYYY-MM）；**沿用 month_closes 不加 tenant_id**（第一轮明确认可的架构例外）。**重开本模型的条件**（任一成立必须重开）：G3 多租户同库／同库多独立会计主体／营业所独立月締め／跨部署合并或共享期间锁。
- 状态机：OPEN→PREPARED→CLOSED→REOPEN_REQUESTED→REOPENED→（再）PREPARED/CLOSED；snapshot_version 递增、历史快照不可变。
- **期间写入权限矩阵（M-21）**：

| 期间状态 | 财务写入 | 更正路径 |
|---|---|---|
| OPEN | 允许（记账月＝该月） | 直接更正行（origin＝accounting＝该月） |
| PREPARED | **阻断影响关闭快照的财务写入**（请款生成/消込/台帐/accrual/精算推进一律拒绝） | 先撤销 prepare（回 OPEN，作废本次快照）→更正→重新 prepare |
| CLOSED | 全面拒绝（423 口径推广全财务路径） | 次一开放期更正行（origin＝原月、accounting＝开放月）；或 REOPEN 流程 |
| REOPENED | 只许与重开理由相关的更正写入，全程审计 | 完成后重新 prepare/close（新 snapshot_version） |

- **prepare 原子性（M-21）**：prepare、期间锁建立（period_locks 落行）、关闭快照保存须同一事务完成；close 时**重新验证**快照时效与前置条件（不直接信任旧 prepare 结果），验证不过回 PREPARED 失效处置。
- **共享期间互斥（R2-13）**：全部影响期间快照的财务写入事务，必须与 prepare/close/reopen 使用**同一个期间互斥机制**：以 month_close_period_locks 行（period 唯一）为期间资源——写入事务先确保该行存在（INSERT 幂等）再 SELECT FOR UPDATE 持锁，并在**持锁事务内重新检查期间状态**后才许写入；禁止「先查 OPEN、后无锁写入」（prepare 可在间隙提交造成快照与数据不一致）。OPEN 且尚无 month_closes 行时同样以该锁行为稳定资源，不因查不到锁行放行。
- **prepare 撤销与重开范围（R2-13）**：PREPARED→撤销准备→OPEN 为正式状态迁移（登记操作者与理由，本次快照作废标记）；REOPEN_REQUESTED 期间维持关闭锁（一切写入拒绝）；重开批准后 REOPENED 的可写范围与重开理由的事项清单绑定（清单外写入拒绝）；close 验证失败→本次快照失效并回到可重新 prepare 的路径（登记失效原因），不得带失效快照强行关闭。
- 关闭前置条件（close 校验，任一不满足拒绝并列清单）：①该月全部契约精算 FINALIZED 或有 §10.3 的处置登记；②银行照合差异已处理（03 前以未消込/未识别清单确认替代，接口登记）；③无 PREPARED 未决精算（SUBMITTED/APPROVED 未 FINALIZED 先行处置）；④无未清偿的管理费超收义务（§6.4：**以复算 L＞0 判定**——含 PARTIALLY_SETTLED，不得只检查 status＝OPEN，R4-01 改定）与立替返还义务（§7.4 advance_refund_obligations：**未清偿残额＞0** 判定，口径同前），且无未解决共有闸门异常（§4.3）与未定性 UNVERIFIABLE 期初义务（§11.3）。
- REOPENED 不授权直接覆盖 FINALIZED 精算（更正仍走不可变记录＋版本化证据链，M-22）。

### 10.3 冻结：契约月次处理结果（M-29，新表 contract_month_dispositions）

| 字段 | 型 | 必填 | 说明 |
|---|---|---|---|
| management_contract_id | BIGINT | ○ | — |
| period_month | DATE | ○ | 稳定身份组成（tenant＋contract＋period）；唯一性按 revision 口径（下行，R3-10） |
| revision | INT | ○ | 身份内连号（自 1）；UNIQUE(tenant_id, contract_id, period_month, revision)；同一身份至多一个当前有效行：生成列 current_key（status＝CONFIRMED 时＝`contract_id:period_month`、否则 NULL）＋UNIQUE(tenant_id, current_key)（M-46 口径，R3-10） |
| result | VARCHAR(16) | ○ | SETTLED（有精算并 FINALIZED，自动登记）／SKIPPED（无精算处理） |
| reason | TEXT | △ | SKIPPED 必填 |
| evidence_snapshot | JSON | ○ | 登记时点的校验快照（未回收 accrual 数、未付 reservations、未送 obligations、未消込额、未控除有效费用额、待处理更正数） |
| registered_by | INT | △ | SKIPPED 必填（hq_finance，人工登记）；SETTLED 为系统自动登记（created_actor_type＝SYSTEM，registered_by 空，审批证据继承该精算的 FINALIZED 审批事实——不伪造人工身份，R2-16） |
| confirmed_by | INT | △ | SKIPPED 必填（executive/manager，≠registered_by）；SETTLED 空（同上） |
| settlement_id | BIGINT | △ | SETTLED 必填（引用实际 FINALIZED 精算） |
| status | VARCHAR(16) | ○ | CONFIRMED／INVALIDATED（登记后出现应处理事项时由系统置失效；失效保留历史行与原确认记录，重新确认以 revision 递增的新行登记，不无痕覆盖，R2-16／R3-10） |

SKIPPED 合法条件：evidence_snapshot 显示该月无收纳、无 accrual 未清偿、无 reservations、无未送义务、无未消込、**无未控除的已确认有效费用、无待处理更正**——任一非零不得 SKIP（系统校验，非人工声明）。参加当月关闭判定的契约范围＝该月有任何业务责任（有效契约/未结清余额/当月事实）的契约；已结束且无未结清的历史契约不永久登记 SKIP。

### 10.4 角色（§14 对齐）

prepare：hq_finance；close：executive（≠prepare）；reopen 申请：hq_finance/executive；批准：executive（≠申请者）。

### 10.5 显式不做

年度关闭独立状态机（G1-04 帐簿承接）；期间自动关闭。

---

## 11. 期初迁移数据模型（#86／R08，M-23/M-24/M-30/M-31 修订）

### 11.1 原则（M-23）

**期初迁移不是重演历史资金动作**：历史已发生但未结清的债权/义务以 OPENING 期初事实建立，不重新生成历史付款、银行出帐或消込。期初对象按性质区分（资金资产／应收债权／自社应收／已承诺义务／待支付保留／待核实义务），**禁止把债权与义务当作银行现金流水重复叠加**：預り金期初余额只由实际银行期初余额一处落位，各债权/义务是该余额的归属与占用说明，不另行增加现金。

### 11.2 冻结：migration_batches＋migration_batch_items（M-30）

`migration_batches`：batch_code○（租户唯一）、migration_kind○（INITIAL_ONBOARDING／OPENING_ADJUSTMENT）、source_description○、**cutoff_date DATE○**（期初截止日）＋**first_open_month DATE○**（首次开放会计月，M-31：期初事实的 accounting_month 一律＝first_open_month，origin 为各自真实所属，禁止虚构月份/日期填必填）、status（DRAFT→VALIDATED→POSTED→RECONCILED；POSTED 后不得转 REJECTED——须整批冲销走 `REVERSED` 状态并保留原始登记，M-30；**整批 REVERSED 必须逐项生成对应已登记事实的合法冲销关系并经审批**（reversed_by＋审批引用），只改批次状态不算冲销，R2-17）、validated_by/posted_by/reconciled_by（posted≠reconciled）、control_totals JSON○。
`migration_batch_items`：batch_id○、source_system○、source_namespace○（来源命名空间）、source_record_key○（来源记录唯一标识）、object_category○、source_payload_hash CHAR(64)○（原始数据摘要）、target_entity_type○／target_entity_id△、source_amount○／posted_amount○、result（PENDING/POSTED/FAILED/REVERSED）、failure_reason△、item_role○（ROOT／CORRECTION，R3-10）、root_item_id△（CORRECTION 必填）、correction_seq△（CORRECTION 必填）、correction_item_id△、follow_up_due DATE△＋follow_up_status△（UNRESOLVED 项必填，R2-15）。**来源事实身份（R2-17／R3-10 双层唯一改定）**：`source_identity_key`＝`{source_system}:{source_namespace}:{object_category}:{source_record_key}`，**独立于 batch_code**。明细行分两层：**根登记行**（item_role＝ROOT）——生成列 root_identity_key（item_role＝ROOT 时＝source_identity_key、否则 NULL）＋UNIQUE(tenant_id, root_identity_key)，即来源身份租户内只登记一次，同一来源记录跨批重复导入被唯一键拒绝或返回既有结果（DM-13 跨批口径）；**更正行**（item_role＝CORRECTION）——增补 root_item_id○（指向根登记行）＋correction_seq○（根内连号），UNIQUE(tenant_id, root_item_id, correction_seq)，各次更正独立幂等、原事实保留；根行 correction_item_id 指向最新更正行。同一来源记录内容变化（payload_hash 不同）不得作为新根事实再登记，必须走更正行处理——原始来源的重复导入与合法更正由此同时成立。

### 11.3 期初对象落位映射（R08 全项逐项，M-24/M-31）

各目标行统一带 `migration_batch_id`（增补列清单：fund_ledger_entries、rent_charges、payments、deposits、expense_items、expense_payments、management_fee_accruals、owner_settlements、remittance_obligations——§15.1 登记全量）与来源标记：

| 期初对象 | 性质 | 落位 | 金额语义 |
|---|---|---|---|
| 实际银行期初余额（按口座） | 资金资产 | fund_ledger_entries（source_type=OPENING_BALANCE，按契约归属分录；未识别部分归属空） | 唯一现金落位 |
| 未消込入金 | 待归属资金 | payments（source_type 增补值 OPENING，status=UNALLOCATED）逐笔与期初余额分录建立归属关联；后续归属确定/消込时只生成 attribution 与 allocation 事实，**不重复入账现金**（R2-15） | 归属说明 |
| 未収家賃 | 应收债权 | rent_charges（source_type=OPENING_RECEIVABLE，origin＝真实所属月） | 债权 |
| 敷金（未返还） | 保管义务 | deposits（行）＋DEPOSIT 台帐归属（在期初余额内作归属，不另增现金） | 占用说明 |
| 未回收立替 | 自社应收 | expense_items＋liabilities＋expense_payments（entry_kind=OPENING_TAKEN_OVER，无新台帐分录）；**双金额落位（R4-05）**：接管行登记 historical_paid_amount（历史实际付款额）与 opening_receivable_amount（未回收净余额）两独立字段、各有来源证据；**统一公式（R3-09／R4-03）**：D 的本金侧 P＝ΣACTUAL 立替付款净额＋Σopening_receivable_amount——接管净余额本身即本金，**不得再扣迁移前已发生的历史回收**（接管的是余额、不是毛额）；接管行按 historical_paid_amount 计入业者未付与 F 的付款侧，已付清业者的历史费用迁移后不重现应付；**对账分立**：Σhistorical_paid_amount 与来源费用已付证据核对、Σopening_receivable_amount 与来源未回收余额核对，两组控制总数分别登记于 control_totals，禁止合并为一个接管总额对账；后续经 ADVANCE_RECOVERY/TENANT_PAYMENT_ALLOCATED 正常消化，不生成新资金付款（R2-15／R3-09／R4-05） | 债权 |
| 未扣管理费结转 | 应收 | management_fee_accruals（ORIGINAL，posted_month＝first_open_month）；**债权根唯一关系**：期初根与正常 ORIGINAL 共用根身份唯一键 (contract, period_month, fee_item)——同契约同月同费目只许一个根，期初导入命中既有根时拒绝/走 correction，不形成双根（R2-15） | 债权 |
| 已确认未付修缮费（未控除） | 应付未保留 | expense_items＋liabilities（**不生成 reservation**——尚未控除就没有被占用的房东资金，R2-15） | 应付 |
| 已控除未付修缮费 | 待支付保留 | expense_items＋liabilities＋expense_reservations（migration_item_id 指向来源明细，settlement 二列为空——§7.5 二选一口径）；**责任余额按 R3-05 四量模型同步承接**：该 reservation 计入 Q、其责任 U 以接管付款/余额口径复算，迁移后首期精算**不得再次生成同一控除或 reservation**（migration_item_id 唯一键防重，R3-06／R3-09） | 占用 |
| 已精算未送金 | 已承诺义务 | owner_settlements（settlement_kind 增补值 **OPENING**——M-31：期初精算以独立 kind 表达，不冒充 REGULAR/FINAL；status=FINALIZED，snapshot 注明迁移；唯一性按 §9.3 非周期口径，不占周期键，R2-15/R2-12）＋remittance_obligations（OPEN） | 义务 |
| 送金处理中未确认款 | 待核实义务 | remittance_obligations（UNKNOWN，冻结）＋attempts 历史行（entry 注明来源）＋**debit_evidence_status○（DEBIT_CONFIRMED／DEBIT_NOT_CONFIRMED／UNVERIFIABLE）**：只有金额仍在实际资金余额内时才占用（§9.2 RemittanceHolds 口径），已确认出帐的不重复占用；定性前禁止重发（R2-15）；**UNVERIFIABLE 时不猜测资金归属——受影响契约按 §9.2 fail-closed 冻结（停新送金义务/新占用/继续送金），直至取得证据完成对账定性，禁止伪造出帐或解除占用（R3-09）** | 义务＋（条件）占用／UNVERIFIABLE 时契约冻结 |
| 未完调整/异常事项 | 待处理 | migration_batch_items（object_category=UNRESOLVED）逐项登记＋处置期限；不得静默丢弃，不得虚构契约/金额落位 | 清单 |

- 对账（Gate G1-B）：RECONCILED 条件＝control_totals 与落位复算逐类一致；預り金总账＝银行期初余额，且 Σ契约归属＋未识别池＝总额；债权/义务类只核件数与金额一致性，不与现金相加；**并须证明资金占用无重复归属**（同一金额不得同时计入敷金占用、reservation 与送金占用两处以上，逐契约交叉复算，R2-15）。零差额前首月业务闸门（06 实现，本步冻口径）。

### 11.4 角色（§14 对齐）

登记 hq_finance；校验 manager；对账确认 executive（≠登记人）。

### 11.5 显式不做

迁移解析器/Excel 模板（G1-06）；他系统专用适配（G2-16）。

---

## 12. 统一文件模型（M-32/M-44 修订）

### 12.1 冻结：stored_files／file_links

`stored_files`：storage_key○（G1-01 规则，租户唯一）、original_name○、mime_type○（服务端判定）、size_bytes○、sha256 CHAR(64)○、uploaded_by○、status（ACTIVE→DELETED 逻辑删）。**确认后不可变**：内容/sha256/size/storage_key 写入后不得变更（换文件＝新行）。
`file_links`：file_id○、entity_type○、entity_id○、link_role○（PHOTO/ESTIMATE/REPORT/EVIDENCE/OTHER）、**visibility_class VARCHAR(16) NOT NULL DEFAULT 'INTERNAL'**（INTERNAL／OWNER_VISIBLE／TENANT_VISIBLE，M-32）、linked_by○。UNIQUE(tenant_id, file_id, entity_type, entity_id, link_role)。
- **entity_type 封闭登记（M-44）**：值域为本规格登记表（BUILDING/UNIT/MANAGEMENT_CONTRACT/LEASE/WORK_ORDER/INSPECTION/BANK_EVIDENCE/DOCUMENT_INSTANCE/COMPLAINT/MIGRATION_BATCH），新增类型须规格级修订；写入事务内校验目标实体存在且同租户。
- **授权隔离（M-32）**：文件可见性以 link 的 visibility_class 为准，**不因挂接对象可见而自动可见**；门户访问只许经 OWNER_VISIBLE/TENANT_VISIBLE 的 link；已确认财务事实/审批/银行证据/正式文书的 link **不可解除或替换**（解除只许在对象未确定前）；逻辑删除不得破坏保留义务内的历史关联；物理删除前全量检查关联与保留条件。

### 12.2 衔接

G1-04 文书实体以本模型为底座，不得另建平行文件本体表（第一轮已认可）。

### 12.3 角色

上传/挂接：对象可改角色；逻辑删：executive；读：按 visibility_class＋对象权限双判。

### 12.4 显式不做

文件版本管理（04 文书层）；OCR；病毒扫描引擎（06 运维候选）。

---

## 13. 多营业所归属（#102，M-33/M-45 修订）

### 13.1 冻结

新表 `branches`：branch_code○（租户唯一）/branch_name○/address/phone/status（ACTIVE→CLOSED）。默认营业所初始化**幂等**（M-45）：以 branch_code='MAIN' 唯一键 insert-if-absent，重复启动不重复建。
buildings.branch_id、management_contracts.branch_id 增补（两段式收紧见 §15.2）。

### 13.2 历史时点归属（M-33）

- 帐簿归属以 management_contracts.branch_id 为准（定案 8-4）；契约营业所变更走 §3.3 amendment（change_type 增补 BRANCH）并产生新 terms_version——历史月份归属按当月有效契约版本判定。**归属推导二元组（R3-08 改定）**：归属的输入恒为「**时点锚＋该时点有效 terms_version 行**」，推导结果引用具体 terms_version 行 ID；禁止以契约当前 branch_id 或「当前有效版本」反推历史。各实体的时点锚冻结如下：owner_settlements＝FINALIZED 时点（落 branch_id_snapshot＋来源 terms_version）；management_fee_accruals＝posted_month 所属时点；**expense_items＝费用确定时点 confirmed_at**（成本事实无记账月，§1.6，不再称记账时点）；deposit_applications＝控除确定时点；remittance_attempts／银行证据＝尝试提交时点。
- **正式财务记录归属承接（R2-18 补齐／R3-08）**：owner_settlements.branch_id_snapshot（§9.2 已冻）在 FINALIZED 时落定；其余正式财务事实（management_fee_accruals、expense_items、deposit_applications、remittance_attempts/银行证据）不另加冗余列，一律经上款二元组唯一推导 branch，历史报表按推导口径读取、禁止读当前 branch_id。迁移前历史归属无法确认的，标注来源＝MIGRATION 与可信范围，**不得把当前 MAIN 营业所标记为已证实的历史归属**。
- **归属版本引用持久化（R4-04 改定）**：二元组推导所依据的 terms_version 行必须在各事实**确定时点持久化引用**，事后不得仅凭时点重推导（后来插入/替代版本会改变重推导结果）：①owner_settlements——branch_id_snapshot＋branch_terms_version_id 双落（§9.2）；②expense_items——branch_terms_version_id（§7.2，费用确定时落定）；③deposit_applications——branch_terms_version_id（§8.1，控除确定时落定）；④management_fee_accruals——既有 contract_terms_version（版本号）＋management_contract_id 唯一确定版本行（§3.2 UNIQUE（tenant, contract, terms_version）），为等效持久化引用，不另加列；⑤remittance_attempts／银行证据——经其 obligation→settlement 的 branch_id_snapshot 承接（快照不可变），为等效关系，不另加列。历史报表归属读取以各事实落定的版本引用为准。
- branches CLOSED 后历史帐簿仍可访问；未处理义务不因营业所关闭消失（履行路径同 §2.2 M-26 口径）。

### 13.3 显式不做

营业所权限隔离/独立締め（G2-15；触发 §10.2 重开条件）；营业所别 company_settings。

---

## 14. 角色矩阵汇总（唯一权限真值，M-34）

角色＝G1-01 规范化口径。正文各章权限一律以本表为准（第一轮指出的三处冲突已按本表回改：§5.5 资金口座改 executive 专属、§6.8 核销走 dispositions 双人、§7.6 付款登记与授权分离）。owner 只读自身归属范围（服务端校验）。「发起/登记」与「审批/确认」分列；SYSTEM 自动记录不占人工身份。

| 对象 | 看 | 登记/发起 | 审批/确认 |
|---|---|---|---|
| parties | 管理侧全角色；owner 自身 | manager | INACTIVE 化：manager（提示 blockers） |
| ownership_shares | executive/manager/hq_finance；owner 自身行 | manager | — |
| management_contracts/amendments/terms | 管理侧全角色；owner 自身契约 | manager | FEE_TERMS/DESTINATION/UNITS 变更确认：executive 或 manager 第二人 |
| leases/lease_parties | 管理侧全角色 | manager | — |
| fund_accounts | executive/hq_finance（掩码）；manager 只名义 | **executive 专属** | 关闭：executive |
| fee_plans | 管理侧全角色 | executive | 新版本生效：executive |
| management_fee_accruals | hq_finance/executive/manager | 系统自动；手工更正 hq_finance | 更正审批：executive |
| management_fee_credits | hq_finance/executive | 系统自动 | 抵扣随精算审批 |
| management_fee_dispositions | hq_finance/executive | hq_finance 提交 | executive 批准（≠提交人） |
| expense_items/liabilities | manager/hq_finance/executive | 确定：manager；分配：manager | — |
| expense_payments（事实登记） | manager/hq_finance/executive | hq_finance | 支出授权属 03 付款审批流（本模型不冒充） |
| deposits/deposit_applications | 管理侧；owner 自身 | hq_finance | 返还：executive |
| guarantee/subrogation | manager/hq_finance/executive | manager（契约）；hq_finance（代偿） | — |
| owner_settlements | hq_finance/executive/manager；owner 见 FINALIZED 自身 | 生成/提交：hq_finance | 审批：executive/manager（≠提交人） |
| remittance_destinations | hq_finance/executive | hq_finance 登记 | 确认：executive（≠登记人） |
| month_closes | hq_finance/executive/manager | prepare：hq_finance | close：executive（≠prepare）；reopen 批准：executive（≠申请者） |
| contract_month_dispositions | hq_finance/executive/manager | hq_finance | executive/manager（≠登记人） |
| migration_batches/items | hq_finance/executive/manager | 登记：hq_finance；校验：manager | 对账确认：executive（≠登记人） |
| stored_files/file_links | 按 §12 双判 | 对象可改角色 | 逻辑删：executive |
| branches | 管理侧全角色 | executive | — |
| management_fee_credits 单独返还（R2-19） | hq_finance/executive | hq_finance 发起（repayment 分录登记） | executive 批准（≠发起人）；审批事实逐笔记入清偿 movement 的 approval_ref（R5 非阻断同步——统一承接位置；V0.13「记入 credits 行（approved_by）」表述撤回，credits 行不设 approved_by） |
| dispositions 冲销（R2-19） | hq_finance/executive | hq_finance 提交 | executive 批准（≠原处置批准人亦可，但≠提交人） |
| deposit_applications 控除确定（R2-19） | 管理侧；owner 自身 | hq_finance 登记 | executive 确认（退去精算内控除随精算审批链，单独控除须本确认） |
| migration POSTED／整批 REVERSED（R2-19） | hq_finance/executive/manager | hq_finance 登记 | POSTED：executive（≠登记人）；REVERSED：executive 批准逐项冲销关系 |
| 人工振替登记（R2-19） | executive/hq_finance | hq_finance | 跨性质转换：executive 确认（业务事实引用必填） |
| 送金尝试提交／UNKNOWN 定性确认（R2-19） | hq_finance/executive | hq_finance 提交尝试 | UNKNOWN 定性（出帐证据判定）：executive 确认；FAILED 恢复可重发：executive 批准 |
| management_fee_accruals 手工更正（R2-19） | hq_finance/executive/manager | hq_finance 登记更正行 | executive 批准；更正行带 approved_by 字段承接审批事实（accruals 增补 approved_by△，CORRECTION 类必填） |
| advance_refund_obligations（R3-05） | hq_finance/executive | 系统自动生成（退款事实触发）；单独返还 hq_finance 发起 | 抵扣随精算审批；单独返还 executive 批准（≠发起人） |

---

## 15. 差异总表、迁移口径与切换规则

### 15.1 逐实体差异（41a87ff → 冻结目标）

| 对象 | 处置 |
|---|---|
| parties | 增补 3 列（§2.2） |
| lease_parties | 新表；存量由 leases 两镜像列生成行（§2.4） |
| management_contracts / leases | 增补 terms_version；management_contracts 再增 branch_id |
| contract_terms_versions / lease_terms_versions | 新表×2；存量契约回填 V1 快照（以现行快照字段合成，来源注明 MIGRATION）；含 supersedes_version_id／version_status（R3-01） |
| amendments×2 | 新表 |
| units | 增补 share_mode；branch_id 只加 buildings 与 management_contracts（units 不加——R2-18 清理，既定模型无第三处冗余） |
| ownership_shares | 新表（分数表达） |
| fund_accounts | 增补 capabilities/双默认标记（is_default_collect、is_default_payout）/银行 5 字段；account_type 语义不变 |
| management_fee_accruals / deductions / credits / dispositions | 新表×4；credits 另增 occurred_accounting_month、撤回单值清偿三列（R3-08/R3-03）、来源引用二选一（精算控除来源 origin_settlement_id＋origin_deduction_id／外部回收来源 origin_disposition_id，两组不得同填，R4-01／R5 非阻断同步登记） |
| management_fee_credit_movements | 新表（R3-03，credits 逐笔清偿事实） |
| advance_refund_obligations | 新表（R3-05，立替超回收返还义务）；含 occurred_accounting_month（R4-04） |
| subrogation_claim_line_results | 新表（R3-07，拒付/取消结果事实）；subrogation_allocations 增补 accounting_month（R3-08） |
| expense_items / expense_liabilities / expense_payments / liability_fulfillments / expense_reservations | 新表×5；expense_items 增 branch_terms_version_id（R4-04）；expense_payments 增 withdrawal_refund_id（R4-03）与 OPENING 双金额字段 historical_paid_amount／opening_receivable_amount（R4-05）、退款冲销行 t_quota_amount 与再付款行 t_consumed_amount（R5-02） |
| deposits | 增补 custodian_party_id、applied_amount |
| deposit_applications | 新表；含 branch_terms_version_id（R4-04） |
| guarantee_contracts / subrogation_claims / subrogation_claim_lines / subrogation_allocations | 新表×4 |
| owner_settlements | 增补 settlement_kind（值域 REGULAR/FINAL/SUPPLEMENTARY/OPENING）、branch_id_snapshot、branch_terms_version_id（R4-04）、active_month_key 生成列＋唯一键 |
| owner_remittances | 保留为模拟实现；真实义务走 remittance_obligations/attempts/batches/bank_evidences（新表×4，接口 §9.5） |
| remittance_destinations | 新表 |
| month_closes | 不加列；口径按 §10（PREPARED 锁与权限矩阵在 03/05 落点） |
| contract_month_dispositions | 新表；增补 revision＋current_key 生成列唯一口径（R3-10） |

| payments | 增补 source_type（默认 'NORMAL'，值域 NORMAL/OPENING） |
| migration_batches / migration_batch_items | 新表×2；migration_batch_id 增补列目标表全量：fund_ledger_entries、rent_charges、payments、deposits、expense_items、expense_payments、management_fee_accruals、owner_settlements、remittance_obligations；items 含 item_role／root_item_id／correction_seq（R3-10） |
| stored_files / file_links | 新表×2 |
| branches | 新表 |
| 全部新表 | 公共字段 §1.1 |

### 15.2 迁移专项（第一轮 §五复核逐项落位）

| 实读差异 | 处置 |
|---|---|
| fund_accounts.account_type＝OWNER_FUNDS/COMPANY_FUNDS | 保留原语义（§5.2），capabilities 为独立新维度，不覆盖 |
| fee_plans 已有 tax_rate | accrual 补 tax_rate_snapshot（§6.2，M-12） |
| deposits.custodian_type 种子值 COMPANY | 兼容映射 COMPANY→MANAGER（§8.1），不直接改义；新写入用目标枚举 |
| management_contract_units 唯一键含 contract_id | 加强约束前先全量扫描历史冲突（同 unit 期间重叠）并逐项处置登记，再落父行锁校验；不直接加唯一键了事 |
| owner_settlements 无同月有效唯一键 | 生成列 active_month_key＋唯一键（§9.3） |
| owner_remittances 成功唯一约束针对 SIMULATED_REMITTED | 不复用为真实送金保证（§9.5） |
| fund_ledger_entries 已有 posting_date/accounting_month | 保留语义；新实体双轴口径与之对齐（§1.3） |
| 部分唯一索引的 MySQL 实现（M-46） | 一律用「生成列＋UNIQUE」或「父记录锁＋事务校验」二选一并在施工规格登记所选；不假定原生部分索引 |

### 15.3 分批切换防重复（M-36）

- 每领域设**切换点**（系统配置键 `cutover:{domain}`＝切换首月）：management_fee（accrual 路径）、expenses（items/liabilities 路径）、remittance（obligations 路径）分别登记。
- 切换规则：①切换前已确定事实保持原样（旧表/旧路径只读）；②存量未结清事实建唯一映射（§11 期初或专项映射行），映射后旧路径不得再生成同类新事实；③兼容镜像（leases 两列、work_orders.cost_bearer、units.owner_party_id）只许由唯一事实写入路径同步；④任一领域迁移失败＝该领域整体不启用新模型（不部分启用）；⑤管理费 outstanding（旧）与 accruals、work_orders 费用与 expense_items 两组重点防双轨（切换校验查询登记于 03 规格）。

### 15.4 迁移纪律

向后兼容增量 only（新表/新列/新索引）；不删列、不改义、不重写既有数据含义；迁移幂等可重入；branch_id 两段式（可空＋回填 MAIN→后续批收紧 NOT NULL 并明示）；样品回归（基线 20 棟/200 室/4,680 請求、F03）在迁移后原样通过；新表同步更新 G1-01 字面量基线与约束清单（03 施工时）。

---

## 16. 一期对账逐项处置表（更新版）

| 一期项/定案项 | 处置 | 落点 |
|---|---|---|
| #8/#9/#10 台帳・管理契约・料率快照 | 承接＋版本模型 | §2/§3 |
| #15 持分 なし | 进规格（模型先行） | §4；引擎 G2-01 |
| #16 所有权变更 | 承接（B16 硬边界） | §3.3 M-03 |
| #19 保証 不足 | 进规格 | §8.2；API 连携 G2-07 |
| #26 当事者粒度 不足 | 进规格（模型） | §2.4；施工 G1-05 |
| #31 入金消込 | 承接＋接口冻结 | §9.5 R09；功能 G1-03 |
| #36 分別管理 | 承接 | §5/§9.2/§11 |
| #37 実口座 不足 | 进规格 | §5 |
| #38/#39 管理料两基准 | 进规格 | §6 |
| #40a/#40b 精算 | 承接＋唯一性/可用资金/接口 | §9 |
| #41 立替 なし | 进规格 | §7 |
| #44 帐票 | 不在本步（03/04/06） | 模型数据已支撑 |
| P1-10 共有分账 | 模型进、引擎后置 | §4 |
| P1-11 复杂分摊 | 明细分配进、自动引擎后置 | §7（G2-02） |
| P1-12 約定賃料 | 进规格 | §6 |
| P1-14 立替 | 进规格 | §7 |
| P1-15 共同修繕精算 | 模型进、按分精算后置 | §7/§4（G2-01/02） |
| #86 期初 | 进规格 | §11 |
| #94 | 登记 | 随 G1-06 导入核查 |
| #99 审计锚定 | 登记 | §1.5，落地 G1-06 |
| #102 多营业所 | 进规格（模型先行） | §13 |
| #104 期初关联 | 进规格 | §11.3（未识别归属可空） |
| 统一文件模型 | 进规格（模型层） | §12；文书六实体 G1-04 |
| 契约版本与变更 | 进规格 | §3 |
| 敷金/保证代偿 | 进规格 | §8 |

**不做分类（M-49；V0.11 按 R2/M-49 残余修正）**：G1 内后置（仍属 G1 阶段、非本步）——文书六实体（G1-04）、银行 CSV/送金状态机功能（G1-03）、迁移工具（G1-06）；**G2 承接/候选**——持分分账引擎（G2-01 承接，已定）、比例自动分摊、名寄せ、银行 API、保证 API、营业所权限隔离、建物一括登记；长期不做——当事人散存完整账号、契约电签自建基盘、管理费对外请款与滞纳金、敷金利息计算、余额快照表、期间自动关闭。（修正说明：V0.10 把 G2-01 误列「G1 后置」、个别候选项误入长期不做，本版按三分类归位。）

---

## 17. 纸面验收算例（设计层，施工验收在 03–05 复现）

R06 三月算例：accrual ORIGINAL 各月 4,250（族 A 累计 12,750）；deductions EFFECTIVE：2月 3,000、3月 9,750（累计 12,750）；逐月余额 4,250→5,500→0；重跑幂等不变（§6.2/§6.3）。R07 四组与 F03（85,000−4,250−12,000＝68,750）按定案口径由本模型实体承接（§7/§9.2 公式复算一致）。

| 编号 | 场景 | 必须结果（本模型推演） |
|---|---|---|
| DM-01 | 管理费发生、部分回收后重跑 | 幂等键命中既有行，发生/控除不重复（INV-06） |
| DM-02 | 全额回收后负向更正 1,250 | 生成 management_fee_credits OPEN 1,250，不出现负族余额（§6.4） |
| DM-03 | 终止残余 10,000：外收 6,000＋核销 4,000 | dispositions 两行，B 归零，核销无资金事实（§6.5） |
| DM-04 | 两草稿精算争抢同债权 | 先 FINALIZED 者 EFFECTIVE，后者在确定事务被余额校验阻断（§6.3） |
| DM-05 | 单一房东运行中转共有 | 变更登记被 §4.3 闸门拒绝，不按代表者静默计算 |
| DM-06 | EXPLICIT 模式当前期间无有效 shares | 报错并阻断相关处理，不回退 100%（§4.2） |
| DM-07 | 修缮 12,000 三主体分担 | liabilities Σ＝12,000 且税额 Σ 一致，未分齐不得确定（§7.3） |
| DM-08 | 部分立替＋部分直付＋部分待支付 | fulfillments 分别记账不重复；待支付额经 reservations 可见（§7.4/§7.5） |
| DM-09 | 敷金 100,000、控除 30,000、返还 70,000 | applied 落账后余额＝0（§8.1 公式） |
| DM-10 | 代偿部分覆盖后租户再付款 | 只消込未清偿部分；已代偿消込不重复（§8.2） |
| DM-11 | 月締め prepare 后并发财务写入 | PREPARED 矩阵阻断；须撤销 prepare 重建快照（§10.2） |
| DM-12 | CLOSED 月合法差额更正 | origin＝原月、accounting＝开放月入账；原月快照不变（§1.3/§10.2） |
| DM-13 | 同来源期初重复导入 | migration idempotency_key 拒绝/返回既有，累计不变（§11.2） |
| DM-14 | 已精算未送金＋结果未知一并导入 | obligations OPEN＋UNKNOWN 各一行，资金占用不重复、UNKNOWN 不可重发（§11.3/§9.5） |
| DM-15 | 契约营业所变更后查历史帐簿 | 按 branch_id_snapshot 显示原归属（§13.2） |

「第一天」自检（V0.9 §15.4 七场景）在本模型下复核全通，另加：月中所有权变更被闸门明确拒绝并给出理由（非静默）。

---

## 18. 审查记录（GPT 固定对话「SumaiBoard 成品化定案」）

### 18.1 第一轮（V0.9，2026-11-29）

- 送审：规格全文分 5 条发送（§0 契约＋逐节），GPT 合并阅读后回复；回复中途因连接中断截于 M-40，经同轮续接请求补完 M-40～M-49 与收尾。
- **提取完整性**：主回复 DOM 提取 14,028 字（停止按钮消失＋末段长度连续 ≥3 次轮询不变后落盘；中段截断系生成中断，已以续接补齐并核对衔接点 M-40 原文一致）；续接回复 4,870 字，同口径落盘，末尾为完整签署段（「正式裁决：G1-02 V0.9 — NO FREEZE，返工后复审。…本条续接完毕，M-40～M-49 及全部收尾内容已补齐。」），非半句截断。两段合计 18,898 字。全文存档：`sumaiboard-g1-02-gpt-round1-20261129.txt`。backend-api 复核提取本轮不可用（该客户端构建对页面内 fetch 返回 conversation_inaccessible），已如实登记，改以 DOM 三关＋续接衔接点核对替代。
- **裁决：NO FREEZE，返工后复审**。49 项（P0 24／P1 12／P2 10／P3 3），冻结前必修 36（P0+P1）。架构方向 18 项明确认可 PASS（§18.2 末注）。三问结论：①accrual 架构正确、约束不足；②持分模型先行可、闸门覆盖不足；③month_closes 不加 tenant_id **接受**（G1 例外，重开条件明确）。另附：迁移专项复核 7 项、纸面反例 DM-01～DM-15、未决五议题的推荐定案（明示 Muse 认可即可纳入改稿、无须提交用户）。
- 末段内容引用为据（证明读至末尾）：续接段第九节给出复审提交要求（送审版本须为 V0.10 不提前升 V1.0、逐项处置表、DM 算例、同类扫描），第十节正式裁决绑定「下一版送审版本 V0.10／G1-03 施工授权暂不批准」——本稿即按此提交。

### 18.2 M-01～M-49 逐项处置表（V0.10）

处置总则：**49 项全部采纳，无驳回**。其中五议题按 GPT 推荐定案落稿（M-06 分配算法后置、M-13 原始成本＋责任分配两层、M-11 独立处置明细、M-07 双维度、M-20 补充清算）。

| 编号 | 级 | 处置 | 落点 |
|---|---|---|---|
| M-01 | P0 | 采纳：期间左闭右开＋现行字段不改义换算；INV-11 正式纳入；四时间区分 | §0、§1.3 |
| M-02 | P0 | 采纳：新增 terms_versions（完整 V1 快照＋审批状态＋镜像只指当前有效版本） | §3.2/§3.3 |
| M-03 | P0 | 采纳：amendment 禁改 owner/principal；主体变更走 B16；payee 经目的地版本 | §3.3 |
| M-04 | P0 | 采纳：share_mode 单向显式模式；逐段校验；整组事务＋父行锁；不回退 | §4.2 |
| M-05 | P0 | 采纳：闸门扩至五入口（含精算确定再验证、月中曾共有亦阻断） | §4.3 |
| M-06 | P0 | 采纳（推荐定案）：月中分配算法后置 G2-01，撤回月末全额归属口径 | §4.2 |
| M-07 | P0 | 采纳（推荐定案）：性质（account_type 原值）×能力双维度；默认按用途；人工振替成对分录 | §5.2 |
| M-08 | P0 | 采纳：带符号求和修正公式（V0.9 公式确有二次取负错误）；债权族余额定义 | §6.2 |
| M-09 | P0 | 采纳：deductions 补幂等键/root 关联/有效状态/确定事务锁 root 复算 | §6.3 |
| M-10 | P0 | 采纳：新表 management_fee_credits 承接超收义务，禁静默归零 | §6.4 |
| M-11 | P0 | 采纳（推荐定案）：新表 dispositions 逐笔处置（外收/核销分离、双人、证据） | §6.5 |
| M-12 | P0 | 采纳：accrual 补税率/费目集合/契约版本/基数明细；日割与空室・最低费顺序冻结 | §6.2 |
| M-13 | P0 | 采纳（推荐案一）：expense_items 原始成本＋expense_liabilities 责任分配，合计等式 | §7.2/§7.3 |
| M-14 | P0 | 采纳：liability_fulfillments 统一清偿关系；请款生成≠回收；付款逐笔指定 liability | §7.4 |
| M-15 | P0 | 采纳：新表 expense_reservations 独立保留，撤回以状态派生口径 | §7.5 |
| M-16 | P0 | 采纳：敷金余额公式增 applied；deposit_applications＋性质转换分录 | §8.1 |
| M-17 | P0 | 采纳：claim_lines 结构化＋allocations 为唯一清偿事实＋状态派生（含 PARTIALLY_PAID） | §8.2 |
| M-18 | P0 | 采纳：契约可用资金统一定义（扣保留/义务/敷金）；opening 语义冻结 | §9.2 |
| M-19 | P0 | 采纳：同月唯一有效精算（生成列唯一键）；FINAL 与 REGULAR 关系冻结 | §9.3 |
| M-20 | P0 | 采纳（推荐定案）：SUPPLEMENTARY 补充清算承接 FINAL 后事实 | §9.4 |
| M-21 | P0 | 采纳：期间写入权限矩阵；prepare 与锁/快照同事务；close 再验证 | §10.2 |
| M-22 | P0 | 采纳：origin/accounting 双轴成文（§1.3）并贯穿各章 | §1.3、§10.2 |
| M-23 | P0 | 采纳：期初非重演原则；对象性质分类；现金只一处落位 | §11.1/§11.3 |
| M-24 | P0 | 采纳：R08 逐项落位表；UNKNOWN 义务冻结口径（§9.5） | §11.3 |
| M-25 | P1 | 采纳：主借主时点唯一；镜像按当前期间同步；存量迁移覆盖两镜像列 | §2.4 |
| M-26 | P1 | 采纳：INACTIVE 只阻新关系不阻履行；代表者必填存量例外 | §2.2 |
| M-27 | P1 | 采纳：remittance_destinations 受控版本接口（版本/确认/证据/快照绑定） | §9.5 |
| M-28 | P1 | 采纳：口座身份不可变、换账户新建、模拟不可转换、默认随关闭撤销 | §5.3 |
| M-29 | P1 | 采纳：新表 contract_month_dispositions 承接 SKIP（系统校验快照＋失效机制） | §10.3 |
| M-30 | P1 | 采纳：migration_batch_items 明细＋幂等键；POSTED 后走 REVERSED 不转 REJECTED | §11.2 |
| M-31 | P1 | 采纳：枚举冲突逐项消解（payments.source_type、settlement_kind 增 OPENING、expense source_reference 补列、cutoff/first_open_month） | §7.2、§11.2/§11.3 |
| M-32 | P1 | 采纳：visibility_class 默认 INTERNAL；已确定事实 link 不可解除；文件本体不可变 | §12.1 |
| M-33 | P1 | 采纳：营业所归属入契约版本＋精算 branch_id_snapshot；CLOSED 后历史可达 | §13.2 |
| M-34 | P1 | 采纳：§14 为唯一真值，三处冲突回改（§5.5/§6.8/§7.6）；发起/审批/事实登记分列 | §14 |
| M-35 | P1 | 采纳：§9.5 冻 R09 四层身份/五状态派生与 R10 四实体接口（只冻接口不展开功能） | §9.5 |
| M-36 | P1 | 采纳：分领域切换点＋五条切换规则＋双轨重点校验 | §15.3 |
| M-37 | P2 | 采纳：created_actor_type（USER/SYSTEM/MIGRATION），禁伪造员工 ID | §1.1 |
| M-38 | P2 | 采纳：统一 audit_events 口径 | §1.5 |
| M-39 | P2 | 采纳：登録番号仅格式校验、不构成资格证明，明文写入 | §2.2 |
| M-40 | P2 | 采纳（推荐案）：持分原始分数 num/den 表达，禁静默凑整 | §4.2 |
| M-41 | P2 | 采纳：账号格式/名義必填/重复登记检查/敏感字段不入明文审计 | §5.2 |
| M-42 | P2 | 采纳：custodian 来源定义；会社保管敷金须入預り金性质口座、与房东自管隔离 | §8.1 |
| M-43 | P2 | 采纳：保证重叠承接规则（同费目同时期唯一承接者） | §8.2 |
| M-44 | P2 | 采纳：entity_type 封闭登记表＋事务内存在性/同租户校验 | §12.1 |
| M-45 | P2 | 采纳：MAIN 营业所唯一键幂等初始化 | §13.1 |
| M-46 | P2 | 采纳：部分唯一实现口径二选一成文（生成列唯一键/父行锁） | §15.2 |
| M-47 | P3 | 采纳：交叉引用修正（审查记录为 §18；§15 章节引用已核正） | §0、§15 |
| M-48 | P3 | 采纳：「敷金无息」改产品范围表述 | §8.2 |
| M-49 | P3 | 采纳：不做清单三分（G1 后置/G2 候选/长期不做） | §16 |

同类缺陷扫描（V1.0 规程）：以本轮缺陷类别回扫全稿——①「派生状态冒充事实」类：已排查 deposits 金额列、accrual status、claim status，均已改公式＋事实载体双写口径；②「单值枚举表达复合处置」类：排查 settlement_kind、final disposition、account_role，均已拆分或增补；③「期间语义未定」类：全部 valid 期间已统一 §1.3；④「草稿占额度」类：deductions 与 fulfillments 均已采 CANDIDATE/EFFECTIVE 分离。未发现新的同类未处置项。

### 18.3 第二轮（V0.10，2026-11-29）

- 送审材料：本规格 V0.10 全文（分 6 条发送）＋§18.2 处置表＋DM-01～DM-15（§17）。复审范围按 GPT 第一轮 §9.3 冻结。
- **提取完整性**：主回复 DOM 提取 10,090 字，生成中途中断于 R2-13 第 1 点（与第一轮同型中断）；续接回复 7,899 字，同三关口径落盘，末尾为完整签署段（「正式裁决：SumaiBoard G1-02 V0.10 — NO FREEZE，定点返工后复审。第三轮返工范围封顶为 R2-01～R2-20……待 V0.11 完成上述修正并通过第三轮复审后，方可签署 G1-02 DESIGN FREEZE，升版 V1.0」＋「本条续接完毕」），非半句截断。两段合计 17,989 字（存档合并 18,012 字含衔接标记行）。全文存档：`sumaiboard-g1-02-gpt-round2-20261129.txt`。
- **裁决：NO FREEZE，定点返工后复审**。第一轮 49 项核销：正式关闭 23／未关闭 24／部分通过（非阻断）2（M-41、M-49）；24 项残余合并收敛为 **20 组 R2-01～R2-20（P0 17／P1 3）**。五项模型选择确认收敛不重开；18 项架构方向维持 PASS；month_closes 例外维持；R06 正常三月算例 PASS（反向路径未关闭）；R07 四组未完全通过（须第三轮数字推演）；DM 通过 4（04/05/06/07）、正向通过未完全关闭 3（03/09/10）、部分通过 1（15）、未关闭 7（01/02/08/11/12/13/14）。第三轮范围已冻结（§19 送审按其 §5.1 六类材料）。
- 末段内容引用为据：续接段第五节定版第三轮送审六类材料与 V0.11 版本号、第六节正式裁决表绑定「G1-03 施工授权暂不批准」——本稿即按此提交。

---

## 19. 第三轮送审包（V0.11）

### 19.1 R2-01～R2-20 逐项处置表

处置总则：**20 组全部采纳，无驳回**；M-41/M-49 非阻断残余同步修正（§5.2 账号长度/重复键补齐、§16 三分类归位）。

| 编号 | 级 | 处置 | 落点 |
|---|---|---|---|
| R2-01 | P0 | 采纳：INV-11 改有效净额（净清偿 ≤ 当前有效债权；逐事实冲销上限；超额成返还义务） | §0、§6.3 |
| R2-02 | P0 | 采纳：CONFIRMED 即成未来有效不可变版本、镜像仅缓存；同日合并成一版；存量 V1 标注可复算起点与可信范围 | §3.3 |
| R2-03 | P0 | 采纳：默认改双标记（収納/送金独立）＋用途×性质组合冻结；§7.4 COMPANY_OPERATING→COMPANY_FUNDS；同性质振替保持归属、跨性质须引用业务事实同组配平 | §5.2、§7.4 |
| R2-04 | P0 | 采纳：统一守恒 B＝A−R−W＋L（B、L 非负不同时为正）；核销先行调整规则；credits 支持部分清偿＋事实链接；「随送金减额」错误撤回改返还语义；dispositions 补 reversal_of_id | §6.2、§6.4、§6.5 |
| R2-05 | P0 | 采纳：唯一有效关联键；冲销单模式（负额 EFFECTIVE 行，原行不退出）；逐行部分冲销上限；草稿 CANDIDATE 命中更新、FINALIZED 不可变 | §6.3 |
| R2-06 | P0 | 采纳：计算函数 F 整体冻结（分段基数、空室免除优先于最低费、最低费比税抜、整月重算差额法、ORIGINAL 非负） | §6.2 |
| R2-07 | P0 | 采纳：fulfillment 语义分离（ADVANCE_RECOVERY 与 EXPENSE_RESERVATION 互斥归类）；全部付款逐笔指定 liability＋付款组；三余额分离冻结 | §7.4 |
| R2-08 | P0 | 采纳：新增 expense_reservation_movements 事实表，Q 公式与部分变动逐笔承接；reservation 来源二选一（精算/期初） | §7.5 |
| R2-09 | P0 | 采纳：控除三事实同事务清偿链（登记＋清偿＋性质转换）；OWNER_HELD 路径（无转换分录、外部证据必填）；上限改有效未清偿额 | §8.1 |
| R2-10 | P0 | 采纳：claim_lines 补 rejected/cancelled＋证据，头状态金额派生（含 CLOSED_PARTIAL）；allocations 补 allocated_amount 与唯一归属累计约束 | §8.2 |
| R2-11 | P0 | 采纳：Available＝EligibleBalance−ExpenseHolds−RemittanceHolds−OtherHolds；资格资金定义；INSTRUCTED 占用、UNKNOWN 已出帐不重复扣；本次精算自身不二次扣 | §9.2 |
| R2-12 | P0 | 采纳：周期/非周期唯一性分离（active_month_key 只管 REGULAR/FINAL；SUPPLEMENTARY 以 (original, seq) 唯一、OPENING 以来源身份唯一） | §9.3、§9.2 |
| R2-13 | P0 | 采纳：共享期间互斥（period_locks 行锁＋持锁内复检状态）；prepare 撤销正式迁移；REOPEN_REQUESTED 维持锁；重开范围绑理由清单；close 失败快照失效路径 | §10.2 |
| R2-14 | P0 | 采纳：新增 §1.6 财务实体时间字段矩阵（逐实体四时间落位） | §1.6 |
| R2-15 | P0 | 采纳：期初立替接管额进未回收公式；管理费期初根与正常根共用唯一键；未控除未付不建 reservation、已控除以 migration_item_id 承接；UNKNOWN 补 debit_evidence_status 条件占用；UNRESOLVED 补处置期限字段；未消込逐笔关联、后消込不重复入账；对账增占用无重复归属证明 | §11.2、§11.3、§7.5 |
| R2-16 | P1 | 采纳：SETTLED 系统登记（actor SYSTEM、证据继承精算审批）；SKIPPED 人工双人＋检查项补未控除费用/待处理更正；INVALIDATED 留痕新行重确认；参加判定契约范围冻结 | §10.3 |
| R2-17 | P0 | 采纳：source_identity_key 独立于 batch_code；内容变化走 correction；整批 REVERSED 须逐项冲销关系＋审批 | §11.2 |
| R2-18 | P1 | 采纳：财务事实归属经不可变条款版本推导（精算另有快照）；变更当月以记账时点版本为准；迁移历史不冒充 MAIN；§15.1 删除 units.branch_id 冗余 | §13.2、§15.1 |
| R2-19 | P1 | 采纳：§14 补 7 类高风险动作（credits 返还、disposition 冲销、敷金控除确定、期初 POSTED/REVERSED、人工振替、送金尝试/UNKNOWN 定性、accrual 手工更正审批字段） | §14、§6.2（approved_by） |
| R2-20 | P0 | 采纳：R09 交易身份四分（银行唯一 ID/文件行身份/疑似重复候选/人工确认）＋归属独立 attribution 事实；R10 义务唯一生成、attempt 连号稳定身份、FAILED 恢复两证据、行级核对派生批次状态、出帐与确认事实分离 | §9.5 |

同类缺陷扫描（限本轮修正类别）：①「派生/缓存冒充事实」——reservations consumed/released 已改 movements 事实、credits settled 改累计＋链接、claim 头状态改金额派生；②「单键表达多类唯一性」——精算唯一键已分离，迁移幂等已改来源身份，管理费根唯一已统一；③「公式只算正向路径」——§19.2 六组公式均含冲销/更正项；未发现新的同类未处置项。

### 19.2 资金守恒公式汇总

| 对象 | 公式（有效净额口径，冲销带符号计入） |
|---|---|
| 管理费债权族 | B＝A−R−W＋L（§6.2）；B≥0、L≥0、不同时为正 |
| 自社未回收立替债权 D（per liability，R4-03 等效式） | D＝P−R＋L＋T：P＝ΣCOMPANY_FUNDS ACTUAL 付款净额＋ΣOPENING 的 opening_receivable_amount（净余额，不再扣历史回收）；R＝ΣADVANCE_RECOVERY＋ΣTENANT_PAYMENT_ALLOCATED 已匹配部分−Σ已实际返还/抵扣；L＝返还义务未清偿残额（再更正按目标余额 L_target＝max（0, R−P−T）差额法调整，R5-02）；T＝付款撤回待再支付余额（逐冲销行 t_quota 只取已回收超额部分、消耗以原始额度为累计基准，R5-02）；未匹配租户消込＝待支付资金 W_t（§7.4／R3-09／R4-03／R4-05） |
| 业者未付（per item） | **有效成本净额** − ΣACTUAL 业者付款（**三来源含 DIRECT_PARTY**，逐笔归属，带符号；OPENING_TAKEN_OVER 按 historical_paid_amount 计入）（§7.4／R4-03／R4-05） |
| 责任未履行 U／尚需控除 N（per liability） | F＝ΣACTUAL 付款净额（三来源；OPENING 按 historical_paid_amount）；U＝C−F；N＝U−Q；实际新增筹措上限 N_new＝N−W_t−T（下限 0；Q/W_t/T 来源互斥；适用范围 R6-01 改定：新增保留与新增 W_t 以 N_new 为准，既有立替回收（ADVANCE_RECOVERY／消込 matched 部分）以 D 为上限、不受 N_new 限制，R5-02／R6-01）；一切 fulfillment 行（含 TENANT_PAYMENT_ALLOCATED）不计入 F（§7.4／R4-03） |
| 费用保留 | Q＝reserved_amount − Σmovements.amount（带符号：CONSUME/RELEASE 正、REVERSAL 负）≥ 0（§7.5／R3-06） |
| 敷金 | received − refunded − transferred − applied（applied 以清偿链事实为准，§8.1） |
| 契约可用资金 | EligibleBalance − ExpenseHolds − RemittanceHolds − OtherHolds（§9.2） |

### 19.3 R07 四组数字推演（第三轮要求补齐）

**组1 分两月回收不超额**：OWNER liability 12,000，公司 ACTUAL 立替 12,000（未回收立替＝12,000）。1月精算控除 EFFECTIVE 7,000（ADVANCE_RECOVERY）→未回收 5,000；2月控除 5,000→未回收 0；再提 1,000 控除被 INV-11 净额校验阻断（净清偿 12,000＝债权额）。取消 2月控除（冲销 −5,000）后可合法再处理 5,000（净额口径，不受历史累计误杀，R2-01）。

**组2 部分立替＋直接支付共存（R3-05 公式逐步代入）**：成本 12,000（OWNER liability，C＝12,000）。①公司立替付款 4,000（COMPANY_FUNDS ACTUAL）→F＝4,000、U＝12,000−4,000＝8,000、未回收立替＝4,000、业者未付＝12,000−4,000＝8,000。②房东直付业者 5,000（DIRECT_PARTY ACTUAL）→F＝9,000、U＝3,000、业者未付＝12,000−4,000−5,000＝**3,000**（正文公式含 DIRECT_PARTY，与预期一致）、未回收立替不变 4,000。③精算控除 4,000（ADVANCE_RECOVERY）→未回收立替＝0；F/U/业者未付不变（回收不是履行）。终态：F＝9,000、U＝3,000、N＝U−Q＝3,000、业者未付 3,000、未回收立替 0。剩余 3,000 由房东后续直付或次期以 EXPENSE_RESERVATION 控除（无立替可回收，不混算）。

**组3 已扣费用后付款（R3-05 公式逐步代入）**：成本 12,000（OWNER，C＝12,000），公司**尚未付款**：F＝0、U＝12,000、Q＝0、N＝12,000。①精算控除 8,000 归类 EXPENSE_RESERVATION→Q＝8,000、N＝U−Q＝4,000（F/U 不变，未回收立替仍 0；保留只占用资金、不是履行）。②公司以 OWNER_DEPOSIT 付业者 8,000（SETTLEMENT_PAYMENT＋movement CONSUME 8,000）→F＝8,000、Q＝0、U＝12,000−8,000＝**4,000**、N＝4,000、业者未付＝4,000——同一笔 8,000 只经 F 计一次履行，保留同步消耗，不再出现 12,000−8,000−8,000＝−4,000 的重复计入。③若再以同 8,000 登记 ADVANCE_RECOVERY：未回收立替＝0，回收将使其为负，INV-11 阻断。

**组4 退款方向（R3-05 改定，V0.11 推演作废）**：公司立替 12,000（F＝12,000、U＝0、未回收立替＝12,000），已全额 ADVANCE_RECOVERY 回收 12,000（未回收立替＝0）。业者退款 3,000 入自社口座，按性质分两路：
- **4a 费用减额退款（COST_REDUCTION）**：成本更正 C＝12,000→9,000、item 有效额同减；原付款冲销 −3,000→F＝9,000、U＝9,000−9,000＝0；有效立替净额＝9,000，已回收 12,000 超出 **3,000** →生成 advance_refund_obligations **OPEN 3,000（公司对房东的返还义务）**；公司对房东剩余债权＝**0**、公司应向房东返还＝**3,000**（与三审 §四正确结果表一致）。返还义务经后续精算抵扣或实际返还分录逐笔清偿。
- **4b 付款撤回退款（PAYMENT_WITHDRAWAL）**：原费用责任仍在（C＝12,000 不变）；原付款冲销 −3,000→F＝9,000、U＝3,000、业者未付恢复 3,000；已回收 12,000 与净立替 9,000 的差额 3,000 标记**待再支付额**（非返还义务）；公司再付业者 3,000（关联原退款冲销行）→F＝12,000、U＝0、待再支付额 0，闭合。
- **组4 的 D 等效式全生命周期复算（R4-03）**：4a/4b 在 D＝P−R＋L＋T 下的逐步复算（含 4a 部分返还与再次更正、4b 部分再付款与上限阻断、租户消込双计反例）见 §21.2c；本节方向性结论不变。

R06 反向路径（R2-04 锚点）：§6.2 三阶段推演（4,250 全额回收→更正 3,000 形成 L=1,250→返还后 R=3,000、L=0、B=0）已写入正文；正常三月路径数字不变（4,250×3、期末 0、3月送金 75,250）。

### 19.4 未关闭 DM 复核（V0.12 口径）

DM-01 净额＋草稿生命周期（R2-01/05）闭合；DM-02 守恒公式（R2-04）＋超收逐笔清偿/再更正事实（R3-03）闭合（推演 §20.2）；DM-03 dispositions 带符号冲销统一（R3-03）闭合；DM-08 四量模型＋保留 movements 来源唯一性（R3-05/06）闭合（§19.3 组2/组3）；DM-09 控除清偿链（R2-09）闭合；DM-10 拒付与 allocation 归属（R2-10）＋请求明细累计边界（R3-07）闭合；DM-11 共享期间锁（R2-13）闭合；DM-12 时间矩阵字段落位（R3-08）闭合；DM-13 来源身份跨批去重（R2-17）＋合法更正双层唯一（R3-10）闭合；DM-14 占用口径（R2-11/15/20）＋UNVERIFIABLE fail-closed 闸门（R3-09）闭合；DM-15 条款版本二元组推导归属（R3-08）闭合。DM-04～07 第二轮已通过，不重开。

### 19.5 第三轮审查记录

- 送审：V0.11 修订章节（分 6 条）＋本节送审包，范围按 GPT 第二轮 §5.2 冻结。
- **提取完整性**：回复一次完整提取 11,302 字（三关口径落盘，无中途中断），末尾为完整签署段（「正式裁决：SumaiBoard G1-02 V0.11 — NO FREEZE，定点返工后复审。第四轮审查范围封顶为 R3-01～R3-10……待上述10组问题闭合后，方可签署 G1-02 DESIGN FREEZE，升版 V1.0」＋「第三轮复审正文完整结束。」），非半句截断。全文存档：`sumaiboard-g1-02-gpt-round3-20261129.txt`。
- **裁决：NO FREEZE，继续定点返工**。R2-01～R2-20 核销：关闭 8／残余 12，合并为 **10 组 R3-01～R3-10（P0 7／P1 3）**。已通过不重开：管理费守恒公式、费用保留 Q 公式、契约可用资金公式、R06 正常＋超收反向算例、R07 组1、M-49 正式关闭、DM-01/09/11 关闭。未关闭核心：R3-05（R07 组2～4 与正文公式矛盾，其中组4 退款方向经复核确认为我方错误——业者退款后应形成公司对房东的返还义务而非新债权）、R3-03（credits 逐笔变动事实）、R3-04（F 多版本费率与税込/税別计算式）、R3-08（时间矩阵字段落位）、R3-09（期初接管公式与 UNVERIFIABLE fail-closed 闸门）、R3-01/02/06/07/10。
- **处置状态（V0.12 更新）**：第三轮后曾按收敛预算 ESCALATE；**用户 2026-11-29 亲自授权第四轮定点返工**，本稿 V0.12 已按 R3-01～R3-10 全项修订，处置表与新增推演见 §20；GPT 已明示第四轮范围封顶 R3-01～R3-10 及直接影响链、已关闭事项不重开。
- 末段内容引用为据：回复第九节正式裁决表绑定「剩余必修 10 组（P0 7／P1 3）／下一版 V0.12／G1-03 施工授权暂不批准」，第八节定版第四轮送审材料清单（不重送全表）——与本节登记一致。

---

## 20. 第四轮送审包（V0.12）

送审范围（按三审 §八）：R3-01～R3-10 逐项处置及修订正文（已并入上文对应章节，本节为索引与新增推演）；管理费完整计算式（§6.2）、超收多笔清偿与再更正推演（§20.2a）；R07 组2～4 修正推演（§19.3 已按新公式逐步代入改写）；时间字段矩阵（§1.6）、期初落位（§11.3）及唯一约束修正表（§20.1 落点列）；§14/§15/§19 同步差分（已并入）；同类缺陷扫描（§20.4）。不重送 M/R2 全表与已通过 DM 算例。

### 20.1 R3-01～R3-10 逐项处置表

处置总则：**10 组全部采纳，无驳回**；已通过且不重开部分（18 项架构方向、五项模型选择、管理费守恒式、保留 Q 公式、可用资金公式、R06 全算例、R07 组1、M-49）未作任何改动。

| 编号 | 级 | 处置 | 落点 |
|---|---|---|---|
| R3-01 | P1 | 采纳（取最小修正第二案）：确认前同日合并；已有 EFFECTIVE 版本后禁止独立追加同日变更，改走完整替代版本（supersedes_version_id＋version_status=SUPERSEDED，历史行与确认记录保留，同 effective_from 至多一个非 SUPERSEDED）；早期插入禁则（完整快照即期间唯一权威，禁止重放推导后续版本） | §3.2、§3.3、§15.1 |
| R3-02 | P1 | 采纳：默认唯一性改 tenant_id × account_type × 用途（双标记保留，不新增实体）；银行身份键改 bank_code＋branch_code＋bank_account_type＋normalized_account_number，名義降为一致性核验字段 | §5.2 |
| R3-03 | P0 | 采纳：新表 management_fee_credit_movements 逐笔承接（OFFSET/REPAYMENT/REVERSAL 带符号＋source 多态＋approval_ref）；credits 的 settled_amount/status 降为派生缓存、单值清偿三列撤回；生成改差额法（核销调整先行、Δ＞0 才新建、Δ＜0 走 ACCRUAL_CORRECTION 冲销）；dispositions 金额统一带符号 | §6.2、§6.4、§6.5、§1.6 |
| R3-04 | P0 | 采纳：以现行 F01 实读为基线公式证据（`rental.py calculate_settlement` @41a87ff 原式登记于 §6.2）；多版本最小扩展定版——段＝lease×条款版本×プラン版本期间交集、段费逐段 floor 后合计、最低费月次单次比较、税额月次单次计算；税込式 `floor(plan_fee×rate/(1+rate))`／税別式 `floor(plan_fee×rate)`＋应收＝plan_fee＋tax，两式与取整顺序明示；更正按整月应收差额＋整月税额差额同行登记；字段表 ORIGINAL 改 ≥0 | §6.2、§20.2b |
| R3-05 | P0 | 采纳：余额改四量模型 C/F/U/Q/N（F 只计实际付款三来源＋租户消込；保留只动 Q、回收只动未回收立替，同一笔只计一次）；业者未付公式补 DIRECT_PARTY；退款分 COST_REDUCTION／PAYMENT_WITHDRAWAL 两性质，减额退款超回收生成 advance_refund_obligations 返还义务，撤回退款恢复 U 并标待再支付额；禁止冲销回收反造债权（V0.11 组4 口径撤回）；§19.3 组2～4 按新公式逐步重算 | §7.4、§9.2（ExpenseHolds 不变）、§10.2④、§14、§15.1、§19.2、§19.3 |
| R3-06 | P0 | 采纳：RELEASE 增 release_basis_kind/id 必填依据；同一 payment 全部 reservations 的 CONSUME 净额 ≤ 付款额（付款行锁校验）；movements 金额改带符号（REVERSAL 负、必填 reversal_of_id、逐原行冲销上限）；reservation 来源唯一键（settlement_line_id／migration_item_id 各自 UNIQUE） | §7.5 |
| R3-07 | P0 | 采纳：明细累计边界（有效代偿＋拒付＋取消 ≤ 请求额，父行锁校验）；新表 subrogation_claim_line_results 承接拒付/取消结果事实与 REVERSAL 更正，rejected/cancelled 降为派生缓存；冲突时先更正拒付再登记代偿；头状态新增 CLOSED_REJECTED／CLOSED_CANCELLED 与部分支付关闭可区分 | §8.2、§15.1 |
| R3-08 | P0 | 采纳：矩阵落位通则（字段表实际名为准、独立记账期间、资金日只继承直接资金事实、非现金事实不虚构日期）；accruals 字段名统一 period_month/posted_month；credits 增 occurred_accounting_month；deductions funds_date 改不适用；allocations 记账月改本列（消込确定月）；deposits 逐笔日期以台帐分录为事实；settlements 三类（REGULAR/FINAL、SUPPLEMENTARY、OPENING）时间字段分列；营业所归属改「时点锚＋terms_version 行」二元组（expense_items 锚＝confirmed_at） | §1.6、§6.4、§8.2、§13.2、§15.1 |
| R3-09 | P0 | 采纳：期初立替统一公式（ACTUAL 净额＋接管未回收净余额，不再扣历史回收；接管行计入业者未付/F 付款侧，已付清费用不重现应付）；UNVERIFIABLE 契约级 fail-closed 冻结（停新义务/新占用/继续送金，定性后解除，禁止伪造出帐或解除占用）；期初 reservation 的责任余额按四量模型承接且不得再控除 | §7.4、§9.2、§10.2④、§11.3 |
| R3-10 | P1 | 采纳：contract_month_dispositions 改稳定身份＋revision（UNIQUE 身份＋revision；current_key 生成列保证至多一个当前有效行）；migration 改根登记＋更正双层唯一（root_identity_key 生成列只约束 ROOT 行；更正行 UNIQUE（root_item_id, correction_seq），原事实保留、更正独立幂等） | §10.3、§11.2、§15.1 |

### 20.2 新增推演

**（a）管理费超收多笔清偿＋重复重算＋再更正（R3-03）**：root 族 A＝4,250 已全额回收（R＝4,250、B＝0）。负向更正 A→3,000：先复算 W＝0（无核销调整），L_target＝−（3,000−4,250−0）＝1,250，当前 L＝0，Δ＝＋1,250 → 新建 credit#1（amount＝1,250，occurred_accounting_month＝更正行 posted_month）。同输入重跑：L_target＝1,250＝当前 L，Δ＝0，不重复生成。逐笔清偿：OFFSET 500（精算 S1 ADJUSTMENT 行）→ settled_net＝500、L＝750、PARTIALLY_SETTLED（此时 R＝4,250−500＝3,750，L_target＝750＝当前 L，Δ＝0）；REPAYMENT 300（实际返还分录）→ settled_net＝800、L＝450（R＝3,450，L_target＝450 ✓）；再更正 A→3,200：L_target＝−（3,200−3,450）＝250，Δ＝250−450＝−200 → 对 credit#1 登记 ACCRUAL_CORRECTION 型 REVERSAL movement −200（有效义务额 1,250→1,050，settled_net 不变 800，L＝250 ✓）；OFFSET 250（精算 S2）→ settled_net＝1,050＝有效义务额，L＝0，status＝SETTLED（R＝3,200，B＝3,200−3,200−0＋0＝0 ✓）。三笔清偿（500＋300＋450 构成中的 500/300/250 分笔）全程逐笔可复算，单值字段时代无法表达的形态已闭合。

**（b）F 多版本费率与税込/税別算例（R3-04）**：CONTRACT_RENT、30 日月、单 lease 賃料 100,000、プラン版本月中切换（16 日起费率 5%→6%）、minimum_fee＝3,000、tax_rate＝10%。段 A（1–15 日，5%）：B_A＝floor（100,000×15/30）＝50,000，s_A＝floor（50,000×0.05）＝2,500。段 B（16–30 日，6%）：B_B＝50,000，s_B＝floor（50,000×0.06）＝3,000。rounded_fee＝5,500，fee_base＝100,000≠0 且 5,500≥3,000 → plan_fee＝5,500。税込：tax＝floor（5,500×0.10/1.10）＝500，accrued＝**5,500**。税別（同输入）：tax＝floor（5,500×0.10）＝550，accrued＝**6,050**。最低费例：賃料 30,000 单版本 5% → s＝1,500＜3,000 且 base≠0 → plan_fee＝3,000；税込 tax＝floor（3,000/11）＝272、accrued＝3,000。空室免除例：fee_base＝0 且 vacancy_exempt → plan_fee＝0、tax＝0、accrued＝0（最低费不适用）。**F03 锚点复核**：85,000×5%＝4,250（种子プラン tax_inclusive＝true），tax＝floor（4,250/11）＝386，accrued＝4,250；精算 85,000−4,250−12,000＝**68,750** ✓ 与永久基准一致。

### 20.3 一致性自查（施工方自查，第四轮送审前）

- **算例复算**：R06 正常三月——accruals 4,250×3＝12,750，deductions 3,000＋9,750＝12,750，逐月 B：4,250→5,500→0，3 月送金 85,000−9,750＝75,250 ✓（公式未动，结果不变）。R06 超收反向——见 §20.2a（守恒式未动，事实层补齐后全程闭合）。R07 组1——新模型下付款 12,000 计入 F（U＝0）、未回收立替 12,000，回收 7,000/5,000 只动未回收立替、超额回收被 ≥0 约束阻断、冲销后可再处理 ✓ 结论不变。R07 组2～4——已按正文新公式逐步代入（§19.3），预期值均可由公式直接推出（组2 业者未付 3,000、组3 履行 8,000/剩余 4,000、组4a 返还义务 3,000/剩余债权 0、组4b U 恢复 3,000 后再付闭合）✓。F03——§20.2b 复核 ✓。
- **字段一致性**：全文检索旧口径残留——「每用途同 tenant 至多一个默认」已消除（§5.2 改三维唯一）；名義已退出身份键（§5.2，§5.3 身份四字段与新键一致）；credits 单值清偿三列已在 §6.4 撤回、§1.6 与 §15.1 同步；accruals 时间字段名 period_month/posted_month 已在 §1.6 与 §6.2 字段表统一；settlements 三类时间字段 §1.6／§9.2／§9.3 口径一致。
- **唯一键一致性**：逐个核对全文 UNIQUE——terms_versions（contract, terms_version）版本递增模型不冲突；amendments（contract, seq）含 REJECTED 占号已注明；accruals idempotency_key 与根唯一键（contract, period, fee_item）分工已在 §11.3 注明；deductions 唯一有效关联为生成列口径；§10.3 与 §11.2 两处「保留历史行撞原唯一键」已分别以 revision／双层唯一解除；owner_settlements active_month_key 对非周期行为 NULL 不占键 ✓。
- **状态机一致性**：credits status 改派生后与 §10.2④ 关闭前置（OPEN 义务）口径衔接；claim 头状态新增两终态与 §8.2 督促抽出口径（只按实际消込排除）不冲突；reservations status 派生口径未动（movements 复算）且与新带符号 Q 公式一致；terms version_status 与 §3.2 历史复算口径已同步加「非 SUPERSEDED」条件。

### 20.4 本轮直接影响链同类缺陷扫描

按三审指出的缺陷类别回扫全稿：①**公式与算例双口径**类——逐项核对 §19.2 七组公式与正文：管理费（公式 PASS、事实层 R3-03 补齐）、立替/业者未付/U・N（R3-05 改定并重算）、Q（R3-06 改定）、敷金（received−refunded−transferred−applied，applied 以清偿链为事实，无重复计入，未动）、可用资金（PASS，R3-09 只加 UNVERIFIABLE 闸门不改公式）——无第二处双口径残留。②**单值字段表达多笔事实**类——credits（已改 movements）、dispositions（逐行＋带符号）、claim rejected/cancelled（已改结果事实）、reservations（已 movements）、SUPPLEMENTARY seq（逐行）、本轮新表 advance_refund_obligations（已按逐笔事实关联设计、未设单值清偿列）——无残留。③**唯一键与历史保留冲突**类——全文 UNIQUE 已逐个核对（§20.3），两处冲突已修，无第三处。④**时间字段错误继承**类——§1.6 全行复核：funds_date 的继承仅剩直接资金事实（deposit_applications 转换分录、subrogation_allocations 的 payment、remittance 的 bank_debit_date 本列），精算/送金类间接继承已清除。⑤**已关闭事项防回退**——18 项架构方向、五项模型选择、守恒式 B＝A−R−W＋L、Q 公式结构、可用资金公式、R06、R07 组1、M-49 经 diff 核对未被本轮改动。

### 20.5 第四轮审查记录

- **送审**：2026-11-29，用户授权第四轮（10:33）后同日送审。固定对话「SumaiBoard 成品化定案」五条材料（处置表／管理费／费用立替／R3-01・02・07 正文／R3-08・09・10 正文＋自查＋同类扫描＋裁决请求），前四条 GPT 逐条确认收齐无缺漏后第五条统一复审。
- **提取完整性（双路对账）**：DOM 三关提取 6,564 字与 backend-api 对话 JSON 全文 7,532 字尾段一致但总数不符（DOM 渲染丢失约 968 字格式/分段）——按提取守则以 backend-api 全文为准归档 `sumaiboard-g1-02-gpt-round4-20261129.txt`（7,532 字）；末尾 200 字以「**正式裁决：SumaiBoard G1-02 V0.12 — NO FREEZE，五组定点返工后复审。**……**第四轮复审正文完整结束。**」收束，非半句截断。
- **裁决：NO FREEZE（绑定 V0.12）**。R3 核销：关闭 5（R3-01/02/06/07/10）／残余 5 组 **R4-01～R4-05（P0 4／P1 1）**，全部源于本轮返工差分自身的直接反例（合法来源 A/B/C），无扩围、无新业务模块要求。新增正式关闭：**R07 组2、组3 PASS**（第五轮不再重写）、M-41 随 R3-02 关闭；R07 组4a/4b 经济方向 PASS、余额生命周期待闭合。GPT 末段承诺：五组全部闭合后即具备签署 DESIGN FREEZE、升版 V1.0 并启动 G1-03 规格设计的条件；第五轮范围封顶 R4-01～R4-05 及直接影响链、下一版 V0.13、只送五组差分＋受影响章节全文行（§14/§15.1/§10.2④ 本轮仅凭自查声明、未独立核验，下轮随差分补齐）。
- **残余要点**：R4-01 超收义务跨行消减与逐笔累计边界（含 §10.2④ 关闭前置改 L＞0 判定、EXTERNAL_RECOVERY 来源引用）；R4-02 管理费按相同有效条款归组汇总后取整（单版本基线不回退）＋月中版本变化时 minimum/vacancy 的月次版本口径落文；R4-03 F 不得计入租户消込的立替回收部分、未回收债权公式改 D＝P−R＋L＋T 等效式（含返还义务与待再支付额）、业者未付改有效成本净额、待再支付额须有事实载体与累计上限及资金占用语义；R4-04 新增三类事实补进 §1.6 时间矩阵、营业所归属版本 ID 持久化落位、owner_settlements funds_date 不继承送金日；R4-05 OPENING_TAKEN_OVER 双金额字段（historical_paid_amount／opening_receivable_amount）。
- **处置状态**：审查已达四轮，按派单口径与 V1.0 收敛预算，R4-01～R4-05 作为未决项 **ESCALATE 回报主会话裁决**（是否授权 V0.13 第五轮定点返工）；本步不自行开第五轮。收敛轨迹：36→20→10→5。

---

## 21. 第五轮送审包（V0.13）

送审范围（按四审 §四）：R4-01～R4-05 五组修订正文（已并入上文对应章节，本节为索引）、四审全部反例的逐步复算（§21.2）、§14／§15.1／§10.2④ 相关行全文（§21.3，四审注明上轮仅凭自查声明、本轮随差分补齐供独立核验）、同类缺陷扫描（§21.4）。不重送完整规格、历史处置表与已通过算例（R07 组2/组3、R06、管理费守恒式、保留 Q、可用资金公式、F03 均维持原裁决、不重开）。

### 21.1 R4-01～R4-05 逐项处置表

处置总则：**5 组全部采纳，无驳回**；已通过且不重开部分（18 项架构方向、五项模型选择、管理费守恒式 B＝A−R−W＋L、保留 Q 公式、可用资金公式、R06 全算例、R07 组1～3、M-41/M-49）经 diff 核对未作任何改动。

| 编号 | 级 | 处置 | 落点 |
|---|---|---|---|
| R4-01 | P0 | 采纳：Δ＜0 消减改**跨行分配**（生成序号逆序、逐行上限＝该行 L_credit、含 PARTIALLY_SETTLED、Σ消减＝\|Δ\|、任何行不得为负）；movements 逐笔累计边界成套落文（settled_net ∈ [0, 有效义务额]、逐原行 REVERSAL 上限、清偿净额不得为负）；来源唯一性（同一清偿事实对同一 credit 只计一次）；credits 来源改二选一（精算控除来源／EXTERNAL_RECOVERY 处置来源 origin_disposition_id，不虚构控除引用）；§10.2④ 关闭前置改 **L＞0 复算判定**（返还义务同口径残额＞0） | §6.4、§10.2、§21.2a |
| R4-02 | P0 | 采纳：乘率取整改**归组汇总后 floor**（组＝相同费率×相同 fee_plan 版本；s_g＝floor（r_g×ΣB_i）；rounded_fee＝Σs_g；单版本退化为 F01 原式、基线不回退）；日割基数仍逐 lease；月次规则版本口径落文（minimum_fee／vacancy_exempt／税快照一律取**月末段** fee_plan 版本） | §6.2、§21.2b |
| R4-03 | P0 | 采纳：**F 剔除租户消込**（F 只计 ACTUAL 付款行；一切 fulfillment 行不计入 F；租户消込计入 R 或记待支付资金 W_t，W_t 随业者付款转入 R）；未回收立替改 **D＝P−R＋L＋T 等效式**冻结（P/R/L/T/W_t 定义与 D≥0 转换规则成套落文）；业者未付改**有效成本净额**；待再支付额 T 落位（载体＝退款冲销行＋withdrawal_refund_id 再付款关联、逐行累计上限、专款占用语义、与 L 严格区分，不建新表）；返还义务清偿守 R4-01 同类规则（逐笔上限/净额非负/来源唯一） | §7.4、§19.2、§19.3 组4 引用、§21.2c |
| R4-04 | P1 | 采纳：§1.6 补 4 行（credit_movements 独立行、advance_refund_obligations、subrogation_claim_line_results、待再支付额载体行）；owner_settlements funds_date 改**不适用**（禁止继承送金日）；营业所归属**版本引用持久化**成套落文（settlements 双落 snapshot＋version_id、expense_items／deposit_applications 各增 branch_terms_version_id、accruals 以版本号＋契约唯一确定为等效引用、attempts 经 obligation→settlement 快照等效承接） | §1.6、§7.2、§8.1、§9.2、§13.2、§15.1 |
| R4-05 | P0 | 采纳：OPENING_TAKEN_OVER 增**双金额字段** historical_paid_amount（业者未付/F 侧）／opening_receivable_amount（D 的 P 侧），OPENING 必填、ACTUAL 必须为空，两额各有来源证据、禁止互相推导；paid_amount 对 OPENING 行不参与公式；§11.3 对账改双组控制总数分立核对 | §7.4、§11.3、§19.2、§21.2d |

### 21.2 新增推演（四审反例逐项逐步复算）

**（a）管理费超收跨行消减（R4-01）**：root 族现有两笔 credit：#1 amount＝800、settled_net＝0 → L_#1＝800（OPEN）；#2 amount＝1,000、已 REPAYMENT 清偿 550 → settled_net＝550、L_#2＝450（PARTIALLY_SETTLED）。当前 L＝1,250。再次更正后 L_target＝500，Δ＝500−1,250＝−750。按新规则（生成序号逆序、逐行上限＝该行 L_credit）：先 #2：消减 min（750, 450）＝450 → 登记 ACCRUAL_CORRECTION REVERSAL −450 于 #2：有效义务额 1,000−450＝550、settled_net 不变 550、L_#2＝0 → status＝SETTLED（L＝0 且 settled_net＞0）；剩余 750−450＝300 → #1：消减 min（300, 800）＝300 → REVERSAL −300 于 #1：有效义务额 800−300＝500、L_#1＝500（OPEN）。Σ消减＝450＋300＝750＝|Δ| ✓；终局 L＝500＋0＝500＝L_target ✓；**任何行 L_credit 均未为负**（旧口径只消 #2 将得 450−750＝−300 ✗，已证伪并撤回）。累计边界附验：对 #1 登记 OFFSET 600 → settled_net 将达 600＞有效义务额 500，拒绝；#1 已有 OFFSET 500 时登记 REVERSAL −200 → settled_net＝300 ≥0 ✓；再登记 REVERSAL −400 → settled_net＝−100，拒绝（逐原行冲销上限与净额非负双重阻断）。

**（b）管理费归组取整（R4-02）**：（i）四审反例：双 lease 同一プラン版本、r＝5%、B_1＝B_2＝10,010、最低费不触发。同组 ΣB＝20,020 → s＝floor（20,020×5%）＝**1,001**，与 F01 合并基数口径一致 ✓（V0.12 逐 lease floor 合计 500＋500＝1,000 ✗，差 1 円已消除）。（ii）混合组：lease A/B 同上（组 g1：ΣB＝20,020、s_1＝1,001）；lease C 段 B＝7,777、r＝6%（组 g2：s_2＝floor（7,777×6%）＝floor（466.62）＝466）；rounded_fee＝1,001＋466＝**1,467**（逐段旧法 500＋500＋466＝1,466，差 1 円同样消除）。（iii）月中版本变化的月次规则：プラン V1（1–15 日）minimum_fee＝3,000、vacancy_exempt＝false；V2（16 日–）minimum_fee＝5,000、vacancy_exempt＝true。月末段版本＝V2 主导月次规则：情形甲 fee_base≠0、归组 rounded_fee＝4,200 → 与 **V2 的 minimum_fee 5,000** 比较 → plan_fee＝5,000（不取 V1 的 3,000）；情形乙 fee_base＝0 → **V2 的 vacancy_exempt＝true** → plan_fee＝0、tax＝0。§20.2b 既有算例（单 lease 两段异费率）每段各成一组，s＝2,500＋3,000＝5,500、税込 5,500／税別 6,050 **不变** ✓；F03 锚点（单版本单组）4,250／税 386／送金 68,750 **不变** ✓。

**（c）费用四量与 D 等效式（R4-03）**：（i）租户消込双计反例复算：TENANT liability C＝12,000。公司立替付款 12,000（COMPANY_FUNDS ACTUAL）→ F＝12,000、U＝0、P＝12,000、D＝12,000。租户偿还公司 12,000（TENANT_PAYMENT_ALLOCATED）→ **F 不变 12,000**（旧口径 24,000 ✗）、U＝0、R＝12,000、D＝12,000−12,000＋0＋0＝**0** ✓。（ii）租户先行付款路径：租户先付公司 12,000（尚无立替）→ F＝0、U＝12,000、W_t＝12,000、R＝0、D＝0（待支付资金，非履行）；公司随后付业者 12,000 → F＝12,000、U＝0、P＝12,000、W_t→R 转入 12,000、D＝0 ✓ 全程无负值、无双计。（iii）组4a 全生命周期（D 公式逐步）：初始 P＝12,000、R＝12,000、L＝0、T＝0、D＝0。COST_REDUCTION 退款 3,000：C→9,000、付款冲销 −3,000 → P＝9,000、F＝9,000、U＝0；超回收 R−P＝3,000 → 生成返还义务 L＝3,000；D＝9,000−12,000＋3,000＋0＝**0** ✓。部分返还 1,000 → R＝11,000、L＝2,000、D＝9,000−11,000＋2,000＝**0** ✓。返还余 2,000 → R＝9,000、L＝0、D＝**0** ✓。再次更正：成本恢复 +2,000（C＝11,000）且公司实际补付业者 2,000 → P＝11,000、F＝11,000、U＝0、D＝11,000−9,000＝**2,000**（公司可再回收 2,000，与新立替一致）✓。（iv）组4b 全生命周期：初始 P＝12,000、R＝12,000、D＝0。PAYMENT_WITHDRAWAL 退款 3,000：付款冲销 −3,000 → P＝9,000、F＝9,000、U＝3,000、业者未付＝有效成本净额 12,000−9,000＝3,000；T_row＝3,000（载体＝该冲销行）、T＝3,000；D＝9,000−12,000＋0＋3,000＝**0** ✓。部分再付款 1,000（withdrawal_refund_id 指向冲销行）→ P＝10,000、F＝10,000、U＝2,000、T＝2,000、D＝10,000−12,000＋2,000＝**0** ✓。再付余 2,000 → P＝12,000、T＝0、D＝**0** ✓。上限附验：T_row＝3,000 时登记再付款 3,500 → 累计超 T_row，拒绝。

**（d）期初立替双金额（R4-05）**：四审算例：原修缮成本 12,000、公司历史已付业者 12,000、迁移前已向房东回收 7,000、期初未回收 5,000。接管行登记 historical_paid_amount＝12,000、opening_receivable_amount＝5,000（两额分别以来源证据对账，7,000 不落位、不重演）。复算：业者未付＝有效成本净额 12,000 − historical 12,000＝**0** ✓；F＝12,000 → U＝C−F＝**0** ✓；D 的 P＝opening_receivable 5,000 → D＝**5,000** ✓（不从 12,000 再扣 7,000、也不以 5,000 充 F）。三项预期同时成立，V0.12 单 paid_amount 口径下二者不可兼得的问题消除。

### 21.3 一致性自查（施工方自查，第五轮送审前）

- **反例复算**：四审全部反例已按新规则逐步复算并证明闭合（§21.2a 跨行消减无负余额、§21.2b 差 1 円消除＋单版本退化 F01、§21.2c U＝−12,000 消除＋组4a/4b 全生命周期 D 恒闭合、§21.2d 双金额三预期同立）。已通过算例回归：§20.2a（守恒式与 credits 生成差额法未动，Δ 分配规则变化不影响单 credit 算例）、§20.2b、R06、R07 组1～3、F03 数字复核不变。
- **§14 相关行全文（供四审所注未独立核验项复核）**：`advance_refund_obligations（R3-05）｜看：hq_finance/executive｜登记/发起：系统自动生成（退款事实触发）；单独返还 hq_finance 发起｜审批/确认：抵扣随精算审批；单独返还 executive 批准（≠发起人）`；`management_fee_credits｜看：hq_finance/executive｜登记/发起：系统自动｜审批/确认：抵扣随精算审批`；`management_fee_credits 单独返还（R2-19）｜看：hq_finance/executive｜登记/发起：hq_finance 发起（repayment 分录登记）｜审批/确认：executive 批准（≠发起人）；审批事实记入 credits 行（approved_by）`。本轮 R4 修订未改动 §14 任何行（五组均不涉角色口径变化）。
- **§15.1 相关行全文（同上）**：`management_fee_accruals / deductions / credits / dispositions｜新表×4；credits 另增 occurred_accounting_month、撤回单值清偿三列（R3-08/R3-03）`；`management_fee_credit_movements｜新表（R3-03，credits 逐笔清偿事实）`；`advance_refund_obligations｜新表（R3-05，立替超回收返还义务）；含 occurred_accounting_month（R4-04）`；`expense_items / expense_liabilities / expense_payments / liability_fulfillments / expense_reservations｜新表×5；expense_items 增 branch_terms_version_id（R4-04）；expense_payments 增 withdrawal_refund_id（R4-03）与 OPENING 双金额字段 historical_paid_amount／opening_receivable_amount（R4-05）`；`owner_settlements｜增补 settlement_kind（值域 REGULAR/FINAL/SUPPLEMENTARY/OPENING）、branch_id_snapshot、branch_terms_version_id（R4-04）、active_month_key 生成列＋唯一键`；`deposit_applications｜新表；含 branch_terms_version_id（R4-04）`。
- **§10.2④ 全文（同上，本轮已改定）**：「④无未清偿的管理费超收义务（§6.4：以复算 L＞0 判定——含 PARTIALLY_SETTLED，不得只检查 status＝OPEN，R4-01 改定）与立替返还义务（§7.4 advance_refund_obligations：未清偿残额＞0 判定，口径同前），且无未解决共有闸门异常（§4.3）与未定性 UNVERIFIABLE 期初义务（§11.3）。」§9.2 与 §14 中引用 §10.2④ 的关闭前置表述（R3-05 落点登记）与本口径一致，无第二处「只查 OPEN」残留（全文检索「无 OPEN 的管理费」已消除）。
- **字段/唯一键一致性**：新增字段已同步 §1.6／§7.2／§7.4／§8.1／§9.2／§13.2／§15.1 七处落位互洽；withdrawal_refund_id 与 reversal_of_id 语义分离（前者＝撤回退款后的再付款关联、后者＝冲销关联），无混用；OPENING 双金额的必填/为空约束与 entry_kind 值域不冲突。

### 21.4 本轮直接影响链同类缺陷扫描

按四审指出的四类缺陷逐类全规格回扫：①**取整归组类**——全文 floor/取整点逐一核对：管理费（已改归组，§6.2）、税额（月次单次、对象为 plan_fee 单值，无归组问题）、段基数日割（逐 lease 切捨て为 F01 既有口径且为归组前输入，不产生跨 lease 取整差）、敷金/精算金额（整数加减、无乘率取整）——无第二处「逐笔取整破坏合并基线」残留。②**跨行消减类**——凡「差额法生成＋逐行载体」的结构逐一核对：credits（已改跨行分配，§6.4）、advance_refund_obligations（义务逐 liability 独立生成、无跨行消减结构；其再计算只在同一 liability 内以 D 公式联动 L，不存在「只减最近一笔」路径）、expense_reservation_movements（逐 reservation 本行内变动，Q 为本行复算，无跨行差额分配）、dispositions（逐 root 本族内带符号求和，无跨行消减）——无同类残留。③**双计回收类**——凡「履行 F」与「回收 R」两侧逐一核对：F 的来源只剩 ACTUAL 付款行一类（§7.4）；deposit_applications 控除清偿链（清偿事实只计一次，§8.1 三事实同事务）、subrogation_allocations（allocation 唯一归属＋Σallocated ≤ allocation 额，§8.2）、management_fee_deductions（唯一有效关联，§6.3）均已在前轮以唯一性/清偿链口径隔离——无第二处「回收再计履行」残留。④**时间矩阵落位类**——§1.6 全行复核：本轮新增 4 行后，全部财务实体（含 movements/results/义务/待再支付载体）均有独立行；funds_date 的继承只剩直接资金事实（REPAYMENT 的 FUND_ENTRY、allocations 的 payment、attempts 的 bank_debit_date 本列、待再支付各行 paid_date 本列），owner_settlements 的间接继承已清除——无未落位实体残留。⑤**已关闭事项防回退**——守恒式、Q 公式、可用资金公式、R06、R07 组1～3、F03、M-41/M-49 经 diff 核对未动；§20.2b 算例在归组口径下数字不变（§21.2b 附验）。

### 21.5 第五轮审查记录

- **送审**：2026-11-29，用户授权第五轮（10:55）后同日送审。固定对话「SumaiBoard 成品化定案」五条材料（R4-01 正文＋§10.2④＋复算／R4-02 正文＋复算／R4-03 正文＋公式汇总＋复算／R4-04・05 正文＋复算／处置表＋自查＋同类扫描＋裁决请求），前四条 GPT 逐条确认收齐无缺漏后第五条统一复审。
- **提取完整性（双路对账）**：DOM 三关提取 6,562 字（停止按钮消失＋末段连续 3 次轮询不变，truncation_suspect＝false）与 backend-api 对话 JSON 全文 **7,953 字**尾段一致但总数不符（DOM 渲染丢失约 1,391 字卡片/格式内容）——按提取守则以 backend-api 全文为准归档 `sumaiboard-g1-02-gpt-round5-20261129.txt`（7,953 字）；末尾 200 字以「两组剩余资金反例闭合后，即按此前承诺签署 G1-02 DESIGN FREEZE，批准升版 V1.0，并放行 G1-03 资金实务核心规格设计启动。**第五轮复审正文完整结束。**」收束，非半句截断。
- **裁决：NO FREEZE（绑定 V0.13）**。R4 核销：关闭 3（R4-02 归组取整、R4-04 时间矩阵/归属持久化、R4-05 期初双金额）／残余 2 组 **R5-01、R5-02（均 P0）**，全部源于本轮返工差分自身的直接反例（合法来源 A/B/C），无扩围、无新业务模块要求。四审所注未独立核验项本轮已取得实际文本核验：§14（立替返还义务 PASS；管理费超收审批权限 PASS）、§15.1（基本 PASS）、§10.2④（PASS）、§1.6（PASS）、§13.2（PASS）；另有两处**非阻断**同步修正（§14 credits 审批事实承接统一指向 movements.approval_ref；§15.1 credits 增补清单同步登记 origin_disposition_id 及来源二选一），随下一版同步、不设独立必修编号。§21.2 全部反例经 GPT 独立复算：数值全 PASS（R5-01/02 为规则完备性问题，非已提交算例数值错误）。GPT 末段承诺：两组闭合后即签署 DESIGN FREEZE、升版 V1.0 并放行 G1-03 规格设计；第六轮范围封顶 R5-01/R5-02 及直接影响链、下一版 V0.14、只送两组差分＋指定反例复算＋两处非阻断同步。
- **残余要点**：R5-01 同一清偿来源跨 credit 累计上限（现唯一校验含 credit_id，只能防同义务内重复；银行返还分录 500 被两 credit 合计用 950 的反例成立；GPT 推荐方案 B：允许拆分、跨全部 credits 的有效净清偿 Σ ≤ 来源有效金额，来源事实行锁内校验，冲销后可再分配但不超原额）。R5-02 三子项：①T 生成额只取已回收超额部分（现 T_row＝退款全额−再付款，与「已回收超过净立替的差额」口径不等价；部分回收反例：P＝12,000、R＝10,000、退款 3,000 时正确 T＝1,000 而非 3,000；须在退款冲销行区分退款额/待再支付额/未回收部分并以原始 T 额度为累计比较基准）；②W_t 与 T 未接入筹措约束（N＝U−Q 未排除已筹措专款，应立 N_new＝N−W_t−T 或等效式，且 Q/W_t/T 互斥；W_t 匹配须有明确关联金额、累计上限与冲销规则，不得只凭余额推断）；③未清偿 L 的再更正缺目标余额规则（P＝9,000、R＝12,000、L＝3,000 时成本恢复＋补付 2,000 的正确结果是 L→1,000、D＝0，现规则会得出 D＝2,000；应立 L_target＝max（0, R−P−T）差额法，先调义务再算 D，多笔义务按确定顺序逐笔处理）。
- **处置状态**：审查已达五轮，按派单口径与 V1.0 收敛预算，R5-01/R5-02 作为未决项 **ESCALATE 回报主会话裁决**（是否授权 V0.14 第六轮定点返工）；本步不自行开第六轮。收敛轨迹：36→20→10→5→**2**。

---

## 22. 第六轮送审包（V0.14）

送审范围（按五审 §五）：R5-01、R5-02 修订正文（已并入上文对应章节，本节为索引）、五审指定反例的逐步复算（§22.2）、两处非阻断同步（§22.1 末两行）。只送两组差分＋指定反例复算＋两处同步，不重送完整规格、历史核销表与已通过算例（管理费守恒式、D 等效式、四量模型与 Q 定义、可用资金公式、R06/R07 组1～3、§21.2 全部已验数值均维持原裁决、不重开）。

### 22.1 R5-01／R5-02 逐项处置表

处置总则：**两组全部采纳，无驳回**；R5-01 采 GPT 推荐的方案 B（允许拆分＋跨 credit 累计上限）。本轮只补规则完备性五处（来源累计上限、T 生成额、筹措上限接入、W_t 匹配事实、L 目标余额），已通过的公式与模型定义经核对未改动。

| 编号 | 级 | 处置 | 落点 |
|---|---|---|---|
| R5-01 | P0 | 采纳方案 B：逐 credit 来源唯一性保留，并新增**跨全部 credits 累计上限**——归属同一实际清偿事实（source_kind＋source_id）的有效净清偿 Σ ≤ 来源有效金额（OFFSET→精算 ADJUSTMENT 行金额；REPAYMENT→FUND_ENTRY 金额）；校验在来源事实行锁内复算 Σ 后登记；REVERSAL 释放额度可再分配、任何时点合计不超原额 | §6.4④、§22.2a |
| R5-02① | P0 | 采纳：退款冲销行**三额区分并固化**（refund_amount＝行金额绝对值／t_quota_amount＝min（退款额, max（0, R_退款时点 − P_退款后））／未回收部分＝差额派生）；T_row＝t_quota − Σt_consumed；再付款逐笔登记 t_consumed_amount，**累计消耗以原始 t_quota 为比较基准**（原付款行锁内校验）；再付款总额另受业者未付 U 上限约束——取代 V0.13「T_row＝退款全额−再付款」与「再付款累计 ≤ T_row」两口径 | §7.4 付款字段（新增 t_quota_amount／t_consumed_amount 两列）、§7.4 退款两性质②、§15.1、§19.2、§22.2b |
| R5-02② | P0 | 采纳：立 **N_new＝N − W_t − T**（下限 0）为实际新增筹措上限，新增保留/控除筹措/回收判定以 N_new 为准（N 定义与四量模型、Q 定义均不变）；Q/W_t/T 来源互斥成文；**W_t 匹配事实口径补齐**（allocation 行登记时固化 matched_amount／pending_amount 两额、转入以付款行为载体逐笔关联登记、累计上限、付款冲销同事务逆转、禁止凭余额推断历史匹配） | §7.4 四量模型、§7.4 累计约束、§7.4 立替债权（W_t）、§19.2、§22.2c |
| R5-02③ | P0 | 采纳：立 **L_target＝max（0, R − P − T）** 目标余额＋差额法（先调义务再算 D；多笔义务按生成序号逆序逐笔消减、逐行残额不为负）；未清偿 L 禁止直接转换成新立替债权成文 | §7.4 退款两性质①、§19.2、§22.2d |
| 同步-1（非阻断） | — | §14 credits 单独返还行：审批事实承接统一指向逐笔清偿 movement 的 approval_ref，撤回「记入 credits 行（approved_by）」表述（credits 行不设 approved_by） | §14 |
| 同步-2（非阻断） | — | §15.1 credits 增补清单同步登记来源引用二选一（origin_settlement_id＋origin_deduction_id／origin_disposition_id，两组不得同填） | §15.1 |

### 22.2 新增推演（五审指定反例逐项逐步复算）

**（a）R5-01 跨 credit 来源累计上限**：银行返还分录 E1（FUND_ENTRY，有效金额 500）。credit#1 L_credit＝800、credit#2 L_credit＝450。
- 步骤 1：#1 登记 REPAYMENT（来源 E1）500 → 来源累计 Σ＝500 ≤ 500 ✓ 放行；#1 settled_net＝500、L_#1＝300。
- 步骤 2：#2 登记 REPAYMENT（来源 E1）450 → Σ 将达 950 ＞ 500 ✗ **拒绝**（五审反例闭合：系统确认清偿不得达 950，房东 450 债权不被错误消除）。
- 拆分变体：#1 用 E1 清偿 300（Σ＝300 ✓、L_#1＝500）；#2 用 E1 清偿 200（Σ＝500 ✓、L_#2＝250）；#2 再用 E1 清偿 1 → Σ＝501 ＞ 500 ✗ 拒绝。
- 冲销再分配：冲销 #1 的 300（REVERSAL −300）→ Σ 回落 200，释放的 300 可再分配予 #1/#2，但任何时点 Σ ≤ 500 不变。
- OFFSET 同口径附验：精算 ADJUSTMENT 行（金额 700）作来源时同理，跨 credit 的 OFFSET 净额 Σ ≤ 700。

**（b）R5-02① 部分回收后的付款撤回**：liability 有效立替 P＝12,000、R＝0、D＝12,000。
- 回收 10,000 → R＝10,000、D＝2,000。
- PAYMENT_WITHDRAWAL 退款 3,000：冲销行 refund_amount＝3,000；P_退款后＝9,000；**t_quota＝min（3,000, max（0, 10,000 − 9,000））＝1,000**；未回收部分＝2,000（仅减本金、永不生成 T）。T＝1,000。D＝9,000 − 10,000 ＋ 0 ＋ 1,000＝**0** ✓（V0.13 口径 T＝3,000 → D＝2,000 ✗ 已消除）。
- 后续再付款 3,000（业者未付 U 已恢复 3,000，在未付上限内）：t_consumed＝min（3,000, T 剩余 1,000）＝1,000 → T＝0；P＝12,000；D＝12,000 − 10,000 ＋ 0 ＋ 0＝**2,000**＝新立替部分（3,000 − 1,000）✓。累计附验：Σt_consumed＝1,000 ≤ t_quota＝1,000 ✓；同一冲销行其后再付款的 t_consumed 只许 0。
- 回归附验（全额回收场景 §21.2c(iv) 不变）：R＝12,000 时退款 3,000 → t_quota＝min（3,000, 12,000 − 9,000）＝3,000，与 V0.13 T_row 同值，其后 T：3,000→2,000→0、D 恒 0 的既有复算不变；V0.13 附验「再付款 3,500 超 T_row 拒绝」由新口径取代依据——再付款上限改为业者未付 U（该场景 U＝3,000，3,500 仍被拒，结论不变、依据改为 F ≤ C）。

**（c）R5-02② 专款防重复筹措**：
- W_t 场景（沿用 §21.2c(ii) 付款前时点）：C＝12,000、租户预付 12,000（allocation 行固化 matched＝0／pending＝12,000）、F＝0、U＝12,000、Q＝0、W_t＝12,000、T＝0。N＝U − Q＝12,000；**N_new＝12,000 − 12,000 − 0＝0** ✓ 不再筹措。其后业者付款 12,000 经付款行关联该 allocation 转入 12,000（≤ pending 12,000 且 ≤ 付款额）→ W_t＝0、R＝12,000、D＝0，与 §21.2c(ii) 既有终态一致 ✓。
- T 场景（§21.2c(iv) 撤回后时点）：U＝3,000、Q＝0、W_t＝0、T＝3,000。N＝3,000；**N_new＝3,000 − 0 − 3,000＝0** ✓ 已回收资金在手待再支付，不再向房东筹措同额。
- 互斥附验：同一 liability 同一金额的来源事实只能是精算控除保留（Q）／租户消込未匹配部分（W_t）／撤回退款已回收部分（T）之一，三者登记路径互不相同、金额不重叠，N_new 不重复扣减同一笔资金。

**（d）R5-02③ 未清偿 L 再更正**：P＝9,000、R＝12,000、单笔返还义务 L＝3,000、T＝0、D＝9,000 − 12,000 ＋ 3,000＝0。
- 成本恢复 2,000 且公司实际补付 2,000 → P＝11,000。先算 **L_target＝max（0, 12,000 − 11,000 − 0）＝1,000**；差额＝1,000 − 3,000＝−2,000 → 消减义务 2,000 → L＝1,000。再算 D＝11,000 − 12,000 ＋ 1,000 ＋ 0＝**0** ✓（V0.13 口径不调 L 将得 D＝2,000 ✗ 已消除：公司不再一边欠房东、一边就同额追收）。
- 多笔义务附验：义务 A（先生成）残额 2,000、义务 B（后生成）残额 1,000，合计 L＝3,000，同需消减 2,000：逆序先 B 消减 min（2,000, 1,000）＝1,000 → B 残额 0；再 A 消减 1,000 → A 残额 1,000；Σ消减＝2,000 ✓ 任一行不为负，终局 L＝1,000 与单笔场景一致。
- 回归附验（§21.2c(iii) 终局不变）：全部返还后 L＝0、R＝9,000、P＝9,000；成本恢复＋补付 2,000 → L_target＝max（0, 9,000 − 11,000 − 0）＝0、无调整；D＝11,000 − 9,000＝2,000 ✓ 与五审 PASS 的既有结果一致。

### 22.3 一致性自查（施工方自查，第六轮送审前）

- **反例复算**：五审指定四组反例（950 重复使用／T＝1,000／W_t・T 防重复筹措／L_target）已按新规则逐步复算并证明闭合（§22.2a–d）；已通过算例回归：§21.2a–d、§20.2、R06、R07 组1～3、F03 数字复核不变（T/L 新口径在全额回收、全返还场景与旧口径同值，见 §22.2b/d 回归附验）。
- **字段/口径一致性**：新增 t_quota_amount／t_consumed_amount 已同步 §7.4 付款字段与 §15.1；N_new、L_target 已同步 §19.2 公式汇总；§6.4④ 跨 credit 累计上限与 §7.5 既有「跨 reservation 消耗上限」（同构的来源侧累计上限、付款行锁校验）口径一致、无冲突；advance_refund_obligations 清偿的「同一清偿事实不得重复关联两笔义务」（不拆分）严于 credits 方案 B，两口径并存不矛盾（§22.4①）。
- **口径取代登记**：V0.13 三处旧表述已被本轮取代并在正文标注撤回——§6.4④ 单 credit 唯一性（→跨 credit 累计上限）、§7.4「再付款累计 ≤ T_row」（→U 上限＋t_quota 消耗基准）、§7.4 累计约束「保留额 ≤ 当时 N」（→N_new）。§21 为第五轮送审记录，其内旧口径表述（如 §21.2c(iv) 附验）属历史送审事实、不回改，取代关系以本节登记为准。

### 22.4 本轮直接影响链同类缺陷扫描

按五审残余的三类缺陷逐类全规格回扫：
- ①**跨实体重复使用来源类**——凡「同一资金/清偿事实可被多对象引用」处逐一核对：credits movements（本轮已立跨 credit 累计上限，§6.4④）；advance_refund_obligations 清偿（§7.4 既有「同一清偿事实不得重复关联两笔义务」为更严的不拆分口径，与方案 B 不冲突、维持）；expense_reservations 消耗（§7.5 既有跨 reservation 付款累计上限，同构已闭合）；dispositions 外部回收（逐 root 带符号求和＋有效处置累计 ≤ B，来源事实随处置行唯一登记）；subrogation_allocations（allocation 唯一归属＋Σ ≤ 额，§8.2）；deposit_applications 清偿链（§8.1 三事实同事务、只计一次）——无第二处「跨对象重复使用同一来源」残留。
- ②**额度累计基准类**——凡「累计上限与余额比较」处逐一核对：T 消耗（本轮改以原始 t_quota 为基准）；credits 逐笔累计（以有效义务额为基准，§6.4 逐笔累计边界①②）；movements／dispositions／reservation movements 的 REVERSAL（均以逐原行金额为基准）——其余各处均以原始事实额为基准，无「以递减残额比历史累计」第二例。
- ③**约束互斥接入类**——凡「派生余额须进入其他约束」处逐一核对：N_new 已接入新增保留/控除筹措/回收判定（§7.4）；Q 已接入 §9.2 可用资金扣除（ExpenseHolds）；T/W_t 专款占用已在 §7.4 明示不计入自社可用资金（§9.2 公式本身不动，按五审口径）；L 已接入 §10.2④ 月締め前置（L＞0 复算判定）与 D 公式；D 已接入回收判定上限——无「已定义余额未接入其约束」残留。

### 22.5 第六轮审查记录

- **送审**：2026-11-29，用户授权第六轮（11:19）后同日送审。固定对话「SumaiBoard 成品化定案」三条材料（材料 1：R5-01 正文＋§22.2a 复算／材料 2：R5-02 三子项正文＋§22.2b–d 复算／材料 3：两处同步＋§22.1 处置表＋§22.3 自查＋§22.4 同类扫描＋裁决请求），GPT 逐条确认收齐无缺漏后统一裁决。
- **提取完整性（双路对账）**：DOM 三关提取 3,357 字（停止按钮消失＋末段连续 3 次轮询不变，truncation_suspect＝false）与 backend-api 对话 JSON 全文 **3,951 字**尾段一致但总数不符（DOM 渲染丢失约 594 字卡片/格式内容）——按提取守则以 backend-api 全文为准归档 `sumaiboard-g1-02-gpt-round6-20261129.txt`（3,951 字）；末尾 200 字以「本轮核验依据 V0.14 三条修订材料及此前规格，并完成纸面复算；未新增源码实读、数据库验证或实机测试。施工方关于未送审章节的全文 diff 自查仍属于施工方报告。**第六轮复审正文完整结束。**」收束，非半句截断。
- **裁决：NO FREEZE（绑定 V0.14）**。核销：**R5-01 关闭、R5-02① 关闭、R5-02③ 关闭、同步-1/同步-2 关闭**；§22.2 指定四组反例经 GPT 独立复算**数值全部 PASS**。残余 1 组 **R6-01（P0，对应 R5-02②，合法来源 B/C——本轮修订直接引入的约束冲突及已通过算例反证）**：①**N_new 适用范围过宽**——V0.14「新增回收判定一律以 N_new 为有效上限」会阻断正常立替回收（R07 组1 反证：C＝12,000、F＝12,000、U＝0、N_new＝0、D＝12,000 时正金额回收将被拒）；最小修正＝分开两类额度适用范围：ADVANCE_RECOVERY 与 TENANT_PAYMENT_ALLOCATED 匹配既有立替以 **D** 为上限（并受可用资金约束），新增 EXPENSE_RESERVATION 与尚无立替的新增 W_t 以 **N_new** 为上限，同一笔消込含两部分时分别判定（N_new 公式本身通过、不改）。②**W_t 转入缺付款侧合计上限**——现稿只有逐 allocation 与逐付款行单笔约束，同一付款行向多笔 allocation 的转入合计可超过付款额（反例：付款 4,000、向 A/B 各转入 4,000，合计 8,000）；最小修正＝立「同一付款行的有效转入额 Σ ≤ 该付款行有效付款金额」（付款事实与 allocation 对应的稳定锁内校验双方剩余额度，冲销后按原关联释放），直接复用 R5-01 跨实体来源累计约束思想。GPT 给定的 §22.5 登记原文（审查绑定版本 V0.14、逐项 CLOSED/NOT CLOSED、剩余必修 R6-01、下一版 V0.15 范围封顶 R6-01 及直接影响链）已随本节登记；GPT 重申 R6-01 闭合后即按此前承诺签署 DESIGN FREEZE、升版 V1.0 并放行 G1-03 规格设计启动。
- **处置状态**：审查已达六轮，按派单口径与 V1.0 收敛预算，R6-01 作为未决项 **ESCALATE 回报主会话裁决**（是否授权 V0.15 第七轮定点返工）；本步不自行开第七轮。收敛轨迹：36→20→10→5→2→**1**。

## 23. 第七轮送审包（V0.15）

送审范围（按六审 §四最小送审要求）：只送 3 项——①§7.4 中 D 与 N_new 的适用范围修订；②W_t 付款侧累计上限及并发校验规则；③两个指定反例的复算。另附逐项关闭对照（§23.1）。不重送完整规格、历史处置表与已通过算例；R07 组1 只作为本次防回退验证，不重开其业务设计。已关闭事项（R5-01、R5-02①③、同步-1/2 及此前全部）不重开；N_new 公式本身经六审通过、本轮未改。

### 23.1 R6-01 逐项处置表（关闭对照）

处置总则：**一组两部分全部采纳，无驳回**，均按 GPT 六审给定的最小修正落文。本轮只改两类额度的适用范围与一条累计约束，不改任何公式（N_new、D、四量模型定义均未动）、不新增字段。

| 编号 | 级 | 处置 | 落点 |
|---|---|---|---|
| R6-01① | P0 | 采纳：**两类额度适用范围分开**——ADVANCE_RECOVERY 以 **D** 为上限（并受 §9.2 可用资金约束）、TENANT_PAYMENT_ALLOCATED 的 matched 部分以 **D** 为上限；新增 EXPENSE_RESERVATION 与尚无立替的新增 W_t（pending 部分登记判定）以 **N_new** 为上限；同一笔消込含两部分时分别按对应额度判定、互不占用；明文「D 限制已经发生的债权回收，N_new 限制尚未履行费用的新增筹措，两者不能互相替代」。撤回 V0.14「新增回收判定一律以 N_new 为有效上限」表述 | §7.4 四量模型、§7.4 累计约束、§19.2、§23.2a |
| R6-01② | P0 | 采纳：立 **W_t 付款侧合计上限**——同一付款行的有效转入额 Σ ≤ 该付款行有效付款金额（＝paid_amount − Σ指向该行的有效冲销金额）；在付款事实行与各 allocation 行的稳定锁内同时校验付款行剩余额度与 allocation pending 剩余额度；冲销后按原关联释放额度、释放后可重新转入但合计不超上限。复用 R5-01 跨实体来源累计约束同构口径（来源侧累计 ≤ 来源有效金额、来源行锁内校验、冲销释放可再分配） | §7.4 立替债权（W_t 匹配事实口径）、§23.2b |

### 23.2 新增推演（六审指定两反例逐项逐步复算）

**（a）R6-01① R07 组1 防回退（N_new 不得阻断既有立替回收）**：OWNER liability C＝12,000；公司 ACTUAL 立替付款 12,000 → F＝12,000、U＝0、P＝12,000、R＝0、Q＝0、W_t＝0、T＝0、L＝0。派生：N＝U − Q＝0；**N_new＝0 − 0 − 0＝0**；**D＝12,000 − 0 ＋ 0 ＋ 0＝12,000**。
- V0.14 口径复现缺陷：1 月精算控除 ADVANCE_RECOVERY 7,000 属「新增回收判定」，须 ≤ N_new＝0 → **被拒** ✗（与已通过的组1 分月回收路径直接冲突，六审反证成立）。
- V0.15 口径逐步验证：ADVANCE_RECOVERY 按 **D** 判定——1 月控除 7,000 ≤ D＝12,000 ✓（并受可用资金约束）→ R＝7,000、D＝5,000；2 月控除 5,000 ≤ D＝5,000 ✓ → R＝12,000、D＝0；再提 1,000 ＞ D＝0 → 由 D 上限／INV-11 阻断 ✓。与 §19.3 组1 既有结论（7,000＋5,000 分月回收、再提 1,000 阻断、取消 2 月控除后可再处理 5,000）**逐值一致、数值不变**。
- 混合消込附验（分别判定）：另一 liability：C＝12,000、F＝5,000（COMPANY_FUNDS 立替）、U＝7,000、P＝5,000、R＝0、Q＝0、W_t＝0、T＝0 → N＝7,000、N_new＝7,000、D＝5,000。租户一笔消込 9,000 登记 allocation：matched＝5,000 按 D 判定（5,000 ≤ 5,000 ✓）、pending＝4,000 按登记时点 N_new 判定（4,000 ≤ 7,000 ✓）→ 登记成立：R＝5,000、D＝0、W_t＝4,000。两额度分别校验、互不占用 ✓。

**（b）R6-01② W_t 付款侧合计上限**：同一 liability 两笔 allocation：A 的 pending 余额 4,000、B 的 pending 余额 4,000（Σpending＝8,000，W_t＝8,000）；公司实际业者付款行 1 笔 4,000（有效付款金额 4,000）。
- 步骤 1：向 A 登记转入 4,000——单笔 ≤ A pending 剩余额 4,000 ✓、≤ 付款行金额 4,000 ✓、per liability 累计转入 4,000 ≤ Σpending 8,000 ✓、**付款侧 Σ＝4,000 ≤ 4,000 ✓** → 放行（W_t＝4,000、R 相应 ＋4,000）。
- 步骤 2：向 B 登记转入 4,000——单笔 ≤ B pending 4,000 ✓、per liability 累计将达 8,000 ≤ 8,000 ✓，但**付款侧 Σ 将达 8,000 ＞ 有效付款金额 4,000 ✗ 拒绝**（六审反例闭合：实付 4,000 不得转出 8,000 待支付资金）。B 的 4,000 仍为 W_t，待后续业者付款行生成时再转入。
- 冲销释放附验：冲销该付款行 → 其转入 A 的 4,000 按原关联同事务冲销（W_t 与 R 逆向恢复：W_t 回 8,000、R 回落）、付款侧已用额度释放至 0、A 的 pending 剩余额度恢复 4,000；其后以新付款行 4,000 向 B 转入 4,000：付款侧 Σ＝4,000 ≤ 4,000 ✓ 放行。释放后可再分配、合计不超原付款额，与 R5-01 同构 ✓。

### 23.3 一致性自查（施工方自查，第七轮送审前）

- **反例复算**：六审指定两反例已按新规则逐步复算并证明闭合（§23.2a/b）。
- **已通过算例回归（逐项复核、数值不变）**：R06 管理费链（本轮未触及 §6，守恒式与三月路径不变）；R07 组1（§23.2a 逐值复现）；组2（ADVANCE_RECOVERY 4,000 按 D＝4,000 判定 ✓，终态 F＝9,000、U＝3,000、N＝3,000、业者未付 3,000 不变）；组3（EXPENSE_RESERVATION 8,000 ≤ N_new＝12,000 ✓、付款后 Q＝0/U＝4,000 不变、③ 再登记 ADVANCE_RECOVERY 8,000 因 D＝0 阻断不变）；组4a/4b（无回收上限与 W_t 转入路径介入，D 全生命周期数值不变，§21.2c 复算维持）；§21.2a–d（(a) credits 不变；(b) 费率归组不变；(c)(i) 租户消込 12,000 的 matched 部分按 D＝12,000 判定 ✓、D＝0 终态不变；(c)(ii) 租户预付 pending 12,000 按登记时点 N_new＝12,000 判定 ✓、其后付款行转入 12,000 的付款侧 Σ＝12,000 ≤ 付款额 12,000 ✓、终态 W_t＝0/R＝12,000/D＝0 不变；(d) 期初双金额不变）；§22.2a–d（(a) 跨 credit 累计不变；(b) T 三额与再付款数值不变；(c) W_t 场景 pending 12,000 按登记时点（计入本行前）N_new＝12,000 判定 ✓、计入后 N_new＝0「不再筹措」结论不变、转入 12,000 付款侧 Σ 校验 ✓；T 场景不变；(d) L_target 数值不变）；F03（精算基线不经 §7.4 上限路径，数字不变）。
- **字段/口径一致性**：本轮不新增字段、不改公式；§19.2 公式汇总已同步适用范围表述；§7.5 既有「跨 reservation 消耗上限」（同一 payment_id 的 CONSUME Σ ≤ paid_amount）与本轮付款侧转入上限同构并存不冲突——前者管保留消耗（OWNER_DEPOSIT 付款不生成 P、无 W_t 转入对象），后者管 W_t 转入（以 COMPANY_FUNDS 立替付款行为载体），作用事实不同、不构成同一付款额的双重使用通道。
- **口径取代登记**：V0.14 的三处表述已被本轮取代并在正文标注改定——§7.4 四量模型「新增回收判定一律以 N_new 为有效上限」（→两类额度分开）、§7.4 累计约束（补回收类以 D 为上限）、§19.2 汇总行「新增保留/控除/回收以 N_new 为准」（→分开表述）。§22.4 ③中「N_new 已接入……回收判定」的 V0.14 自查表述属第六轮送审记录、不回改，取代关系以本节登记为准。

### 23.4 本轮直接影响链同类缺陷扫描

按本轮两类缺陷逐类全规格回扫：
- ①**上限适用范围类**——凡「以某派生余额/额度为上限的判定」逐一核对上限对象与判定对象是否同族：§6.4 credits 清偿（逐笔以义务额、跨笔以来源有效金额为上限，清偿对象与上限同族 ✓）；§6.3 deductions（累计以 root 债权净额为界，同族 ✓）；§7.4（本轮已分开 D／N_new）；§7.5 reservation 生成（新增筹措，以 N_new 为上限，归类正确 ✓）；§8.2 代偿（Σallocations＋rejected＋cancelled ≤ claimed_amount，同对象 ✓）；§9.2 精算控除（以契约可用资金为上限——资金侧约束，与 D/N_new 并行、互不替代，正文已明示 ✓）；§10.2④ L＞0 为关闭前置判定、非金额上限（不属本类）——无第二处「上限覆盖错误对象」残留。
- ②**跨行转入合计类**——凡「一行事实向多目标分配/转入/消耗」逐一核对来源侧合计：W_t 转入（本轮已立付款侧 Σ 上限）；§7.5 reservation 消耗（既有同一 payment_id 的 CONSUME Σ ≤ paid_amount，已闭合）；§6.4 credits 来源（跨 credit Σ ≤ 来源有效金额，R5-01 已闭合）；§6.5 dispositions（逐 root 带符号求和＋有效处置累计 ≤ B，已立）；§8.2 allocations（唯一归属＋Σ ≤ claimed，已立）；expense_payments 的 payment_group_id 拆行（一笔业者付款覆盖多 liability 时逐行登记各自 paid_amount 与 liability_id、各 liability 以 F ≤ C 父行锁校验，组总额即各行之和、无共享额度可超）——无第二处「逐笔合规但合计超来源」残留。

### 23.5 第七轮审查记录

- **送审**：2026-11-29，用户授权第七轮（11:32）后同日送审。固定对话「SumaiBoard 成品化定案」三条材料（材料 1：R6-01① 修订正文＋§23.2a 复算／材料 2：R6-01② 修订正文＋§23.2b 复算／材料 3：§23.1 处置表＋§23.3 自查＋§23.4 同类扫描＋裁决请求），GPT 逐条确认收齐（材料 1/2 回复均明示无缺漏、暂不核销、待材料 3 后统一裁决）。
- **提取完整性（双路对账）**：DOM 三关提取 3,494 字（停止按钮消失＋末段连续 3 次轮询不变；尾行完成标记无句读触发守卫 truncation_suspect，经 backend-api 对照确认系回复真实结尾格式、非截断）与 backend-api 对话 JSON 全文 **5,494 字**尾段一致、DOM 渲染丢失约 2,000 字卡片标记内容——按提取守则以 backend-api 全文为准归档 `sumaiboard-g1-02-gpt-round7-20261129.txt`（5,494 字）；末尾 200 字以「…G1-03 规格设计 GO…**第七轮复审完整结束。** **SUMAIBOARD-G1-02-V0.15-FREEZE-COMPLETE**」完整收束。
- **裁决：DESIGN FREEZE — APPROVED（绑定 V0.15，批准升版 V1.0）**。核销：**R6-01① 关闭、R6-01② 关闭**、直接影响链 PASS、本轮限定类别同类缺陷扫描 PASS、剩余必修 **0**（P0＝0、P1＝0）；不需要第八轮规格复审；**G1-03 资金实务核心规格设计启动 APPROVED**（仅规格设计；代码施工、合并 main、迁移执行、生产部署须另行审查授权）。GPT 给定的 §23.5 签署原文已逐字登记如下。
- **处置状态**：G1-02 设计审查阶段正式结案；本文件已按签署口径升版 V1.0（冻结版）。收敛轨迹：36→20→10→5→2→1→**0**。

### 23.5 第七轮独立复审裁决与最终设计冻结签署

**审查标记：SUMAIBOARD-G1-02-DESIGN-FREEZE-20261129**

**审查日期：**2026-11-29
**审查绑定版本：**G1-02 V0.15
**冻结批准版本：**G1-02 V1.0
**审查性质：**共享领域模型最终规格复审。

#### 一、审查范围

依据《GPT 复核循环规程·试行版 V1.0》及第六轮冻结范围，仅复审 R6-01①②、V0.14→V0.15 返工差分与直接影响链。此前已关闭事项不重新开启。

#### 二、逐项核销

- R6-01①（P0）：CLOSED。D 与 N_new 适用范围分离，既有立替回收以 D 为上限，新增费用筹措以 N_new 为上限。R07 组1 防回退及混合消込算例通过。
- R6-01②（P0）：CLOSED。W_t 付款侧有效累计上限、双侧稳定锁校验、冲销及额度释放机制成立。指定反例通过。
- 直接影响链：PASS。
- 本轮限定类别同类缺陷扫描：PASS。
- 剩余必修项：0（P0＝0，P1＝0）。

第一轮 M-01～M-49 及后续返工影响链全部完成核销。此前认可的18项架构方向、五项模型选择、资金守恒公式与纸面验收裁决继续有效。

#### 三、最终裁决

**G1-02 V0.15 — DESIGN FREEZE：APPROVED。**

批准将本次送审规格 V0.15 正式升版为 V1.0，并作为 G1-03～G1-06 共享领域模型的冻结基准。

冻结升版仅允许版本号、审查记录及必要的非语义性文书整理，不得借升版修改已批准的模型语义、不变量、字段约束或资金计算规则。

无需进行第八轮规格复审。

#### 四、下一阶段授权

**G1-03 资金实务核心规格设计启动：APPROVED。**

允许在 G1-02 V1.0 冻结模型基础上启动 G1-03 详细功能规格设计，承接 R06、R07、R08、R09、R10 及相关资金安全约束。

本授权仅限规格设计，不构成 G1-03 代码施工、合并 main、迁移执行或生产部署授权。上述行为仍须依复核循环规程通过相应关口。

#### 五、证据及完整性登记

- 本轮送审材料：3/3，全部收齐。
- 审查依据：V0.15 修订正文、处置对照、指定反例及直接影响链。
- 审查方式：独立规格复核及纸面数字复算。
- 审查回复字数：由 Muse 完整提取回复后据实登记，不预填估算值。（登记：backend-api 全文 5,494 字，见本节首部提取完整性条。）
- 完整性校验：确认回复生成结束、正文长度稳定、首尾连续、最终签署内容及末尾标记完整。
- 末尾校验标记：SUMAIBOARD-G1-02-V0.15-FREEZE-COMPLETE。
- 本次签署不等同于源码审查、数据库实测或生产验收。

**最终签署：G1-02 DESIGN FREEZE — APPROVED。V1.0 升版批准。G1-03 资金实务核心规格设计启动批准。**
