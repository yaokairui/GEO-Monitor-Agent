## ADDED Requirements

### Requirement: 已实现的接口必须存在于静态契约

系统 MUST 保证 `workbench/api.py` 中注册的每条路由都出现在 `docs/product/06-openapi-v1.0.yaml`，且 Method 与路径完全一致。

#### Scenario: 新增路由未更新契约
- **WHEN** 代码新增一条 `/api/` 路由但没有写入静态 YAML
- **THEN** 契约测试失败并指出缺失的 Method 与路径

#### Scenario: 静态契约多出未实现接口
- **WHEN** 静态 YAML 中存在运行时没有的路由
- **THEN** 该路由 MUST 标记为 `x-contract-status: proposed`
- **AND** 契约中已实现的路由 MUST 标记为 `existing-main-snapshot` 或 `existing-local-worktree`

### Requirement: 契约字段必须自洽

系统 MUST 校验静态契约的结构完整性，任何一项不满足都视为契约无效。

#### Scenario: 契约结构校验
- **WHEN** 运行契约测试
- **THEN** 每个操作都有唯一 `operationId`、合法 `x-contract-status`、已声明 tag 和成功响应
- **AND** 路径模板中的每个占位符都有 `in: path` 且 `required: true` 的参数
- **AND** 每个 `requestBody` 引用 Schema 而不是内联匿名对象
- **AND** 文档内所有 `$ref` 都能解析到 components

#### Scenario: Discovery 查询参数与路由签名一致
- **WHEN** 校验 Discovery 路由
- **THEN** 每个路由的查询参数集合与必填性 MUST 与 FastAPI 函数签名一致
- **AND** `/api/discovery/opportunities/{opportunity_id}/task` 的请求体 MUST 复用共享 `TaskRequest`

### Requirement: 运行时与静态契约的差异必须可解释

系统 MUST 用可执行断言固定静态与运行时 OpenAPI 的差异，而不是依赖人工比对。

#### Scenario: 差异集合被固定
- **WHEN** 比较 `create_app(...).openapi()` 与静态 YAML
- **THEN** 运行时不存在未收录路由
- **AND** 静态多出的路由全部为 `proposed`
- **AND** 已复核的操作总数与差异数量作为断言固定，发生漂移时测试失败

### Requirement: 重试必须能回到冻结窗口的覆盖统计

系统 MUST 允许冻结批次及其一跳重试产生的任务参与该窗口的覆盖判定，同时保持冻结位置身份和其余血缘校验不变。

#### Scenario: 窗口内重试成功
- **WHEN** 某采样位首次采集失败，重试在同一窗口内完成且血缘一致
- **THEN** 该位 MUST 计为 `successful`
- **AND** 窗口覆盖可以因此达到完整

#### Scenario: 窗口外重试完成
- **WHEN** 重试在窗口结束后才完成
- **THEN** 该位 MUST 计为 `unknown`，原因码为 `observation_outside_window`
- **AND** 该观测 MUST NOT 进入指标分母

#### Scenario: 非重试血缘的跨批次任务
- **WHEN** 任务所属批次既不是冻结批次，也不是其 `retry_of_job_id` 指向冻结批次任务的重试
- **THEN** 该位 MUST 计为 `unknown`，原因码为 `job_scope_mismatch`

### Requirement: 迁移必须可重复、可校验、可回退

系统 MUST 使用带版本记录的前向迁移器管理 SQLite Schema 变更。

#### Scenario: 首次应用
- **WHEN** 对没有版本记录的库执行 apply
- **THEN** 迁移按 4 位版本号升序逐个应用
- **AND** `schema_migrations` 记录版本、名称、SHA-256 校验和、时间与耗时

#### Scenario: 重复执行
- **WHEN** 对已应用全部迁移的库再次执行 apply
- **THEN** 不重复执行任何迁移，不产生第二条版本记录

#### Scenario: 已应用迁移被修改
- **WHEN** 已应用迁移文件的校验和发生变化
- **THEN** plan 报告 `checksum_mismatch`
- **AND** apply MUST 拒绝执行

#### Scenario: 迁移失败
- **WHEN** 某条迁移语句执行失败
- **THEN** 该次迁移 MUST 在一个事务内回滚，不留下半成品表
- **AND** 迁移前备份 MUST 保留
- **AND** MUST 写出失败报告，包含错误信息与备份路径

#### Scenario: 执行前后校验
- **WHEN** 迁移成功执行
- **THEN** 备份 MUST 通过 `PRAGMA integrity_check`
- **AND** 迁移后 MUST 通过 `PRAGMA integrity_check` 且 `PRAGMA foreign_key_check` 无违规
- **AND** 迁移前已存在的关键表行数与主键摘要 MUST 保持不变
- **AND** MUST 写出包含表、列、索引、触发器与外键数量摘要的报告

### Requirement: 正式数据库默认不可迁移

系统 MUST 拒绝在 `data/` 目录下的数据库上执行迁移，除非调用方显式传入 `allow_protected=True`。

#### Scenario: 指向正式库
- **WHEN** 迁移目标位于 `data/workbench/` 或 `data/workbench-demo/`
- **THEN** 默认调用 MUST 抛出错误且不写入任何内容
- **AND** 本阶段任何自动化测试 MUST NOT 连接正式数据库
