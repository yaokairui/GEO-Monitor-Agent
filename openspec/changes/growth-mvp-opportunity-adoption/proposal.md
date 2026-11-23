## Why

工作台已有 Discovery Opportunity、机会转 Task 和 OptimizationUnit，但三个对象尚未形成第一条增长业务闭环。客户端展示的机会可能已过期，且机会 Task 与 OptimizationUnit 需要分两步关联，失败时可能留下不完整业务状态。

## What Changes

- 在现有 Discovery Opportunity 投影上返回稳定的 `projection_digest` 和服务端 `allowed_action_types`。
- 现有 handoff 请求必须提交 `expected_projection_digest`；后端事务内重算后不匹配返回 409。
- handoff 可选提交 `optimization_unit_id`；Task、机会 Snapshot、Unit 关联和 `tasks_linked` 事件共用一个数据库事务。
- 复用既有机会证据规则、动作 allowlist、Task 生命周期、Unit 品牌与环境隔离及事件机制。
- 增加增长机会操作入口、API/OpenAPI 契约及定向负向测试。

## Non-goals

- 不新建独立 Opportunity 表、Stage E `/api/opportunities/{key}/adopt` 路由或 Publication 系统。
- 不改变监测指标口径、机会类型语义、Task 审批/执行规则或 Stage D 未决决策。
- 不连接正式或 Demo 数据库，不执行采集、发布、同步或自动批准。
