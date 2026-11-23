## ADDED Requirements

### Requirement: 领域表必须由 0008 版本化迁移创建

系统 MUST 通过 `MigrationRunner` 的 `0008` 迁移创建 `optimization_units`、`optimization_unit_intents`、`optimization_unit_questions`、`task_optimization_unit_links`、`optimization_unit_events` 五张表及其索引、约束和触发器。系统 MUST NOT 改写 `0001`—`0007` 迁移文件，MUST NOT 由 `Store` / `Runtime` 隐式建表，MUST NOT 修改任何既有业务行。

#### Scenario: 新库初始化包含 Stage D 对象

-   **WHEN** 对临时数据库执行完整初始化
-   **THEN** 五张新表、12 条索引语句与 27 个触发器 MUST 存在
-   **AND** `schema_migrations` MUST 记录 0008 且 `verify()`、`foreign_key_check` 通过
-   **AND** `0001`—`0007` 文件内容与 checksum MUST 不变

#### Scenario: 事件表 append-only

-   **WHEN** 尝试 UPDATE 或 DELETE `optimization_unit_events` 任意行
-   **THEN** 数据库触发器 MUST 拒绝该操作

### Requirement: 状态与事件必须原子配对

每次生命周期状态转换 MUST 同时写入 `optimization_units.status` 与一条 `optimization_unit_events` 记录，并通过延迟复合外键 `(last_transition_event_id, id) REFERENCES optimization_unit_events(id, optimization_unit_id) DEFERRABLE INITIALLY DEFERRED` 保证跨表配对一致。事件表 MUST 依据 T-E1 规则校验 `from_status` / `to_status` 合法性。

#### Scenario: 合法转换生成配对事件

-   **WHEN** 对 active 单元执行 `paused` 转换
-   **THEN** 单元状态 MUST 变为 paused 且事件表 MUST 新增一条 `from_status=active, to_status=paused` 的事件

#### Scenario: 非法转换被拒绝

-   **WHEN** 对 draft 单元直接提交 `completed` 转换
-   **THEN** 系统 MUST 返回 422 `state_transition_invalid`
-   **AND** 状态与事件表 MUST 均无变更

### Requirement: completed 到 active 必须开启新周期

`completed → active` 转换 MUST 使用与上一周期不同的基线批次，MUST 递增 `cycle_no` 并写入新的 `cycle_started_at`。同批次重冻结 MUST 被服务层守卫拒绝（`baseline_batch_reused`）。

#### Scenario: 换批重开周期

-   **WHEN** 提交携带新 `baseline_batch_id` 的 `active` 转换
-   **THEN** `cycle_no` MUST 加一，新基线快照 MUST 重新冻结

#### Scenario: 复用旧批次被拒绝

-   **WHEN** 提交与上一周期相同的 `baseline_batch_id`
-   **THEN** 系统 MUST 返回 422，`cycle_no` 与快照 MUST 不变

### Requirement: 基线冻结与证据指纹不可变

Draft→Active MUST 冻结范围、指标目标、验收策略与基线快照；快照 MUST 包含 identity / capture_settings / content 三段 canonical JSON digest 合成的 `evidence_digest`。归档单元 MUST 只读，快照与指纹 MUST NOT 被改写。

#### Scenario: 缺失证据 fail-closed

-   **WHEN** 参与冻结的证据记录缺少指纹所需字段
-   **THEN** 激活 MUST 失败（fail-closed），系统 MUST NOT 补写指纹

#### Scenario: 证据漂移使复测资格失效

-   **WHEN** Retest 记录的证据与冻结指纹不一致
-   **THEN** 该复测对 MUST NOT 计入有效复测资格，并给出 `evidence_changed` 类 reason code

### Requirement: Retest 资格判定实现 U1 到 U20 防线

复测资格判定 MUST 实现 V9 U1—U20：planned 状态、scope 匹配、基线批次一致、证据指纹一致、冻结字段存在等；`exposure_label` 指标 MUST 采用 `share_gte` 占比门槛（0 < target_value ≤ 1）。资格响应 MUST 包含 `qualifying_pairs`、`reason_codes` 与完整性标志。

#### Scenario: scope 之外的任务不计入

-   **WHEN** Retest 关联的 Job 超出单元 scope
-   **THEN** 该对 MUST 被排除并给出对应 reason code

#### Scenario: 无冻结不计入

-   **WHEN** Retest 响应缺少 `evidence_freeze`
-   **THEN** 该对 MUST NOT 计入 `qualifying_pairs`

### Requirement: 激活到完成必须携带有效验收材料

`active → completed` 转换 MUST 携带 `AcceptanceResult`：逐条指标标准核验、定性复核、豁免不超过 `max_waivers`、executions 证据守卫。缺材料或 `overall != passed` MUST 拒绝完成。

#### Scenario: 缺验收材料被拒绝

-   **WHEN** 提交不带 `acceptance` 的 `completed` 转换
-   **THEN** 系统 MUST 返回 422 且状态不变

#### Scenario: executions 证据守卫

-   **WHEN** 验收声明无对应 executions 记录支撑
-   **THEN** 验收 MUST 失败并给出对应 reason code

### Requirement: 问题范围复核必须确认版本

过期问题映射 MUST 通过 `POST /optimization-units/{unit_id}/questions/{question_id}/review` 以显式 `question_version` 确认为当前版本；复核 MUST 写事件并推进 `last_reviewed_at`，MUST NOT 自动改写版本。

#### Scenario: 复核过期映射

-   **WHEN** 以当前版本号提交复核
-   **THEN** 映射 MUST 转为已确认，覆盖统计 MUST 更新

#### Scenario: 版本号不符被拒绝

-   **WHEN** 提交的 `question_version` 不是当前版本
-   **THEN** 系统 MUST 返回 422

### Requirement: API 契约与既有语义保持一致

系统 MUST 提供 11 条 `/api/optimization-units*` 路由；5 条既有 `proposed` 路由 MUST 翻转为 `existing-local-worktree` 并新增 5 条契约路由。Brand Scope、`row_version` 乐观锁（409）、显式 null 422、`MetricTarget.channel` 唯一 null 例外 MUST 与 Stage C 语义一致。静态契约与运行时差异 MUST 收敛到 15 条并 pin 进契约测试。

#### Scenario: 跨品牌访问被拒绝

-   **WHEN** 以 A 品牌身份读取 B 品牌单元
-   **THEN** 系统 MUST 返回 422 `identity_mismatch` 类错误

#### Scenario: 乐观锁冲突

-   **WHEN** 以过期 `expected_version` 提交 PATCH 或 transition
-   **THEN** 系统 MUST 返回 409，数据 MUST 不变

### Requirement: 激活与生命周期守卫必须 fail-closed

系统 MUST 在 Draft 进入 Active 前校验品牌、目标、至少一个有效（`active`）UserIntent、题目范围、平台/覆盖范围与成功标准，任一项缺失 MUST 拒绝且状态、`row_version`、事件数均不变。系统 MUST 要求暂停、恢复、重启与归档携带非空原因。基线冻结 MUST 按「题目 × 平台 × 通道」的完整组合校验覆盖，逐字段属于允许集合不构成覆盖。任何被接受的 PATCH（包括仅修改 `intent_ids` 或 `question_scope` 的关联变更）MUST 递增 `row_version`。

#### Scenario: 无有效意图不可激活

-   **WHEN** Unit 未关联任何 `active` UserIntent（或关联的意图已被归档）并请求 `draft → active`
-   **THEN** 系统 MUST 返回 422 `intent_missing`，且 MUST NOT 冻结基线或改变状态

#### Scenario: 暂停与恢复必须记录原因

-   **WHEN** `active → paused` 或 `paused → active` 的请求缺少 `reason` 或仅含空白字符
-   **THEN** 系统 MUST 返回 422 `reason_required`，且 MUST NOT 写入生命周期事件

#### Scenario: 基线组合覆盖不完整

-   **WHEN** 监测范围声明 2 个平台 × 2 个通道，而基线批次只含其中一个组合
-   **THEN** 系统 MUST 返回 422 `baseline_coverage_incomplete` 并列出缺失组合

#### Scenario: MetricTarget 超出当前 Scope 不可激活

-   **WHEN** 激活路径（Draft → Active 或 Completed → Active）最终目标状态中任一 MetricTarget 的具体 `platform` 不在 `scope.platforms` 内，或非 null 的 `channel` 不在 `scope.coverage` 内（含新周期只改 Scope 而沿用旧周期 Target 的情形）
-   **THEN** 系统 MUST 在冻结基线前返回 422 `field_invalid`，且状态、`cycle_no`、`row_version`、事件数均不变

#### Scenario: 仅关联变更也推进乐观锁

-   **WHEN** 一次 PATCH 只提交 `intent_ids` 或 `question_scope`
-   **THEN** 系统 MUST 递增 `row_version`，复用旧 `expected_version` 的后续写入 MUST 返回 409

### Requirement: 未决决策能力必须条件隔离

D-01（替代验收是否允许不满足 `required_retests`）、D-02（高优先级 Task 是否作为完成守卫）与 D-03（是否允许修改 `environment.py` 的 `ENVIRONMENT_TABLES`）保持 `DECISION_REQUIRED`，编号与含义以 V9 §23 决策登记表为唯一权威。D-01 的 B 方案包含 `acceptance_deviation` 事件，该事件属于 D-01 的批准范围，不是独立决策项。在决策批准前，系统 MUST NOT 实现或启用对应行为。

#### Scenario: 0008 迁移不含未决对象

-   **WHEN** 检查 0008 迁移内容
-   **THEN** MUST NOT 存在 `acceptance_deviation` 事件类型或替代验收路径
