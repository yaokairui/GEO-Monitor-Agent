## Context

当前 `POST /api/discovery/opportunities/{opportunity_id}/task` 已在 `BEGIN IMMEDIATE` 内重算机会并创建待审核 Task，OptimizationService 已提供带品牌/环境校验和 timeline 事件的 Task 关联路径，但该路径自行打开连接。必须复用其领域校验和事件语义，同时让调用方连接拥有完整写事务。

## Decisions

1. `projection_digest` 对 canonical JSON 的机会对象、查询范围、当前 published scope 和 registry identity 计算 SHA-256，使用 `sha256:<64 lowercase hex>` 格式。响应含服务端 action allowlist；客户端只能选择其中动作，服务端仍重新校验。
2. handoff 要求 `expected_projection_digest`。事务内的动态机会重算与 Digest 不一致返回 409，不写 Task、Snapshot 或关系。
3. 选填 `optimization_unit_id` 不参与投影 Digest，但参与不可变 Snapshot Digest 和已有来源键的幂等比较。重复请求只有机会 Snapshot 与关联目标均一致才返回原 Task。
4. `OptimizationService.link_task_in_transaction` 接受调用者 connection，复用环境、品牌、状态校验，创建关系、推进 row_version 并追加 `tasks_linked` 事件。正常 Stage D API 继续由服务自身开启事务并调用该路径。
5. 关联校验失败由外层 SQLite 上下文整体回滚；机会 Task 的 `is_mock` 从 workspace mode 推导，以确保 Demo/real 隔离。
6. 页面读取现有 Discovery 投影和同品牌 OptimizationUnit 列表；Task 仍初始 `pending_review`，不自动审批、执行或发布。

## Risks

- Digest 随输入证据或发布配置变化而变化，客户端应在 409 后刷新机会。
- `tasks.extra` 仍是既有快照存储位置，不增加数据库级不可变约束。
- 页面端 allowlist 仅用于呈现，实际权限仍由服务端权威校验。
