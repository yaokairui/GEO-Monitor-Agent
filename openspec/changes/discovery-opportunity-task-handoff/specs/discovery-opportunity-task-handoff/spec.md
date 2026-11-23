## Purpose

将仍有效且证据完整的品牌发现机会转为可审核任务，并保留来源与计算范围快照。任务继续使用现有审批、事实闸门、执行登记和复测流程，不自动执行外部行动。

## ADDED Requirements

### Requirement: 创建任务必须基于同一数据库事务中的服务端重算

系统 SHALL 在 `BEGIN IMMEDIATE` 事务内通过同一 SQLite connection 读取 observations、diagnoses、facts、evidence 和计算所需数据库元数据，再调用现有纯聚合及机会映射逻辑。该路径 SHALL NOT 使用事务外 GET 结果、`store.list()` 的独立连接或任何额外 SQLite 连接。若不能证明证据来源于该事务，系统 SHALL fail closed 且不写任务。

#### Scenario: 事务内机会仍有效
- **WHEN** 请求机会 ID 和允许动作，事务内重算得到完整有效机会
- **THEN** 系统可继续执行来源与动作校验

#### Scenario: 事务外读取或输入完整性无法证明
- **WHEN** 机会计算路径需另开连接、无法取得必要字段或输入与同一事务快照关系不明确
- **THEN** 系统拒绝创建，回滚事务并返回明确错误

#### Scenario: 静态发布文件处理期间变化
- **WHEN** 竞品注册表或发现发布清单的版本或 SHA-256 在重算后、插入前发生变化
- **THEN** 系统回滚并拒绝创建；快照不得声称跨 SQLite 与文件具有原子事务保证

### Requirement: 机会类型决定必要证据及允许行动

系统 SHALL 仅接受服务端矩阵明确允许的现有 `ActionType`。客户端 SHALL NOT 提供可覆盖机会状态、分子/分母、证据引用或验收条件的字段。任何 `needs_review`、`insufficient`、未知状态、来源/别名歧义、零分母、映射不完整或必要版本缺失 SHALL 阻止创建。

#### Scenario: 品牌缺席机会
- **WHEN** `brand_absence` 的 `complete=true`、分母大于零且映射完整
- **THEN** 只允许 `continue_observing`、`update_article`、`optimize_faq`

#### Scenario: 已核验事实冲突
- **WHEN** `fact_conflict` 为 `verified_conflict`、当前事实已人工复核、事实指纹匹配且 `missing_evidence` 为空
- **THEN** 只允许 `verify_credentials`，不得由冲突自动推导内容修改动作

#### Scenario: 已确认来源核验问题
- **WHEN** `source_verification_issue` 为 `confirmed_source_issue`，且人工确认的来源状态关联到原答案声明
- **THEN** 只允许 `supplement_sources`；缺失 URL 表示来源待补，不表示回答事实错误

#### Scenario: 竞品提及机会
- **WHEN** `competitor_mention` 的关系和发布版本有效、来源身份唯一
- **THEN** 只允许 `continue_observing`，不得从相对提及差异推出市场优劣或内容修改建议

#### Scenario: 客户端提交未允许字段或动作
- **WHEN** 请求含机会计数/证据引用/验收文本，或动作不属于对应机会 allowlist
- **THEN** 返回输入错误且不写入任务

### Requirement: 来源快照采用版本化最小记录

每个机会任务 SHALL 在 `tasks.extra` 保存 schema version 1 的服务端快照，包含品牌、机会 ID/类型、动作、问题/题集/队列/平台/通道/配置/别名及发布版本、适用范围、观测 ID、证据类型、必要摘要与引用、验收条件及 canonical JSON 的 SHA-256。快照 SHALL NOT 复制完整答案正文，且不得被表示为机会持续有效或业务效果已发生的证明。

#### Scenario: 快照序列化
- **WHEN** 任务快照生成
- **THEN** 使用 UTF-8、固定键序和紧凑分隔符计算摘要，并将摘要与同一快照保存在 `extra`

#### Scenario: 证据摘录控制
- **WHEN** 审核任务需要回答上下文
- **THEN** 仅保存必要短摘录和原记录引用，不复制整条回答及无关记录

### Requirement: 来源 key 在同一写事务中幂等

系统 SHALL 在机会重算和任务新增期间维持同一 `BEGIN IMMEDIATE` 事务。来源 key 由品牌、机会 ID 和动作构成。事务失败 SHALL 回滚所有新增；同 key 同摘要 SHALL 返回原任务；同 key 不同摘要 SHALL 返回 409 且不覆盖或重复创建。

#### Scenario: 相同来源重放
- **WHEN** 同一品牌、机会和动作再次请求，重算快照摘要与既有任务一致
- **THEN** 返回原任务且任务数量不增加

#### Scenario: 同一来源依据变化
- **WHEN** key 相同但最新快照摘要不同
- **THEN** 返回冲突，保留既有任务及其快照

### Requirement: NULL diagnosis 任务遵循既有人工生命周期且不在事务内打开额外连接

新任务 SHALL 使用 `diagnosis_id=null` 且状态 `pending_review`。创建事务期间 SHALL NOT 调用 `task_result()`、`fact_gate()` 或其他会通过 `store.list()` 打开额外 SQLite connection 的响应序列化/事实闸门路径。事务提交成功后，系统 MAY 使用现有 `task_result()` 生成响应；响应期事实读取不得被宣称为创建事务的一部分。系统 SHALL 验证现有任务读取、事实闸门、批准、Writer handoff、执行登记和复测路径可安全处理 NULL diagnosis；不得因无诊断而绕过审批或事实要求。若无法证明，则 SHALL 拒绝创建。

#### Scenario: 人工闸门保持有效
- **WHEN** 任务由机会创建并进入现有审批/执行生命周期
- **THEN** 仍需满足现有批准快照和事实闸门，未通过时 handoff 或执行继续被阻止

#### Scenario: 创建事务不触发序列化额外连接
- **WHEN** 内容动作机会任务在创建事务中被验证并插入
- **THEN** 事务期间不调用会另开连接的 `task_result()`/`fact_gate()`；事务提交后响应中的闸门状态仍由现有规则计算，且未改变批准要求

### Requirement: 转任务不改写机会及采集证据

转任务操作 SHALL 只在首次成功时新增任务，不修改 observations、diagnoses、facts、evidence、发现发布配置或机会计算结果，也不调用监测、外部模型或发布服务。

#### Scenario: 创建或重放
- **WHEN** 用户首次创建或重放来源任务
- **THEN** 仅首次成功允许新增一条任务；所有机会来源数据保持不变
