## Why

Stage C 已完成客群 / 意图 / 意图-问题映射的落地，但工作台仍缺少"以优化单元为单位"的改进闭环：基线冻结、复测资格判定、验收结论与生命周期事件都散落在监测记录和任务里，无法回答"这轮优化是否有效、依据哪个基线、证据是否被篡改"。

Stage D 迭代 1—8 已把 V9 设计稿（`stage-d-design-v9.md`）评审到 `V9_READY_FOR_INDEPENDENT_REVIEW`，本 Change 把该设计落地为工程实现：0008 迁移、OptimizationService、11 条 API、契约翻转与新增、前端页面与完整测试。D-01 / D-02 / D-03 三项业务决策保持 `DECISION_REQUIRED`，相关能力按条件隔离，不在本 Change 内擅自启用。

## What Changes

-   新增 `0008_stage_d_optimization_units.sql` 迁移，创建 `optimization_units`、`optimization_unit_intents`、`optimization_unit_questions`、`task_optimization_unit_links`、`optimization_unit_events` 五张表及 12 条索引语句、27 个触发器；不改写 `0001`—`0007`。
-   `optimization_units` 采用状态机 + 事件配对：每次状态转换 MUST 同时写入状态与事件（含延迟复合外键保证跨表配对一致），`completed → active` 新周期 MUST 递增 `cycle_no` 并要求更换基线批次。
-   Draft→Active 冻结基线快照；证据（identity / capture_settings / content）在冻结、Retest 创建、完成验收三个时点 MUST 通过 canonical JSON 指纹比对，缺失或漂移一律 fail-closed。
-   Retest 资格判定实现 V9 U1—U20 防线；`exposure_label` 采用 `share_gte` 占比门槛（0 < target_value ≤ 1），一次命中不再直接通过。
-   激活→完成 MUST 携带 `AcceptanceResult`（指标标准逐条核验 + 定性复核 + 豁免上限 + executions 证据守卫）。
-   实现 `workbench/optimization_models.py` 与 `workbench/optimization_service.py`，并在 `workbench/api.py` 提供 11 条路由；Brand Scope、`row_version` 乐观锁（409）与显式 null 422 语义与既有 Stage C 保持一致。
-   OpenAPI：5 条 `proposed` 路由翻转为 `existing-local-worktree`，新增 5 条契约（review / intents POST+DELETE / tasks POST+DELETE）；运行时 83 条、静态 98 条、差异 15 条并 pin 进契约测试。
-   前端新增"优化单元"页面：列表 / 详情 / 生命周期操作 / 问题范围复核 / 时间线，乐观锁冲突给出刷新提示。
-   新增 25 个 Stage D 测试（数据库、生命周期、Timeline、基线与 Retest、验收、API 六组），全部使用隔离临时数据库。

## Capabilities

### New Capabilities

-   `stage-d-optimization-units`：OptimizationUnit 的持久化、状态机与事件配对、基线冻结与证据指纹、Retest 资格、验收闭环与 HTTP 契约。

### Modified Capabilities

-   无。既有 capability（含 `stage-c-audience-intent-mapping`、`stage-b2-schema-governance`）不修改；Retest 创建路径仅增量附加 `evidence_freeze` 字段。

## Impact

-   数据库：新增 5 张表、索引与触发器；`schema_migrations` 新增 0008 记录。既有业务表数据不变。
-   代码：新增 `workbench/optimization_models.py`、`workbench/optimization_service.py`；修改 `workbench/api.py`、`workbench/migrations/versions/0008_*.sql`（新增）。
-   契约：`docs/product/06-openapi-v1.0.yaml`、`tests/test_openapi_contract.py`、`tests/test_openapi_runtime_diff.py`。
-   前端：新增 `web/src/OptimizationUnits.tsx`；修改 `web/src/App.tsx`、`web/src/api.ts`、`web/src/types.ts`。
-   测试：新增 `tests/test_workbench_optimization_units.py`。
-   显式不做：不批准 D-01（替代验收）/ D-02（高优 Task 完成守卫）/ D-03（修改 `environment.py` 表清单），相关能力按条件隔离；不提交 Git、不连接或迁移正式库与 Demo 库、不修改 `0001`—`0007` 迁移。

## 验收边界

本 Change 的技术实现与测试已完成；业务决策（D-01 / D-02 / D-03）与生产发布仍需人工批准后才能进入下一阶段。
