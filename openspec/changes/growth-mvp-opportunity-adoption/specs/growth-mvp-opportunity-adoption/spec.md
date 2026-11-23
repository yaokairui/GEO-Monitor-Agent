## ADDED Requirements

### Requirement: Discovery Projection Digest 必须在采纳前重新验证

机会投影 MUST 返回覆盖机会字段、查询范围、published scope 与 registry identity 的 `projection_digest`，并返回服务端允许的行动类型。采纳请求 MUST 提交 `expected_projection_digest`。后端 MUST 在创建任何记录前于同一写事务重新计算机会及摘要；摘要不匹配 MUST 返回 409 且不产生 Task、Snapshot 或关联记录。

#### Scenario: 过期机会拒绝采纳
- **WHEN** 客户端提交的 Digest 与事务内重算结果不同
- **THEN** 返回 409，数据库中的 Task、机会 Snapshot 与 Unit 关联数量均不增加

#### Scenario: 当前机会摘要有效
- **WHEN** 客户端提交当前投影摘要且行动类型合法
- **THEN** 后端继续执行既有证据与行动校验

### Requirement: 机会 Task 与 OptimizationUnit 关联必须原子提交

采纳请求 MAY 指定 `optimization_unit_id`。若指定，Task、`tasks.extra.discovery_opportunity` Snapshot、`task_optimization_unit_links` 关联和 `tasks_linked` Unit 事件 MUST 在同一 SQLite 写事务内创建。事务 MUST 复用 OptimizationService 的品牌、环境、状态和时间线规则。任一写入失败 MUST 回滚此前写入。

#### Scenario: 正常采纳并关联
- **WHEN** 当前机会有效且 Unit 同品牌、同环境并可关联
- **THEN** Task、含 projection digest 的 Snapshot、Unit 关联和 `tasks_linked` 事件同时存在

#### Scenario: 跨品牌或跨环境 Unit
- **WHEN** 机会所属品牌或工作空间环境与 Unit 不匹配
- **THEN** 返回业务错误，且 Task、Snapshot、关联和事件均无新增

### Requirement: 机会采纳幂等必须包含关联选择

重复相同品牌、机会、行动类型的请求 MUST 在当前投影和 Snapshot Digest 完全一致时返回既有 Task。Snapshot Digest MUST 包含可选 OptimizationUnit 身份。同一来源键对应不同摘要 MUST 返回 409，不得新增或改写 Task 与关联。

#### Scenario: 相同请求重放
- **WHEN** 相同机会、行动、Digest 与 Unit 目标被重放
- **THEN** 返回原 Task，且仅存在一条 Unit 关联和一条 `tasks_linked` 事件

#### Scenario: 重放选择不同 Unit
- **WHEN** 同一来源键以不同 Unit 目标再次提交
- **THEN** 返回 409，原 Task 快照与既有 Unit 关联保持不变

### Requirement: 增长机会操作入口必须提交服务端投影身份

前端 MUST 展示当前机会返回的 allowed action 和投影摘要；可选关联的 OptimizationUnit MUST 按当前品牌和环境加载。采纳操作 MUST 提交原始 `projection_digest`，不得在前端重新计算机会或通过客户端摘要判定通过。

#### Scenario: Digest 过期反馈
- **WHEN** 采纳因摘要过期返回 409
- **THEN** 页面提示机会已更新并提供刷新后的投影
