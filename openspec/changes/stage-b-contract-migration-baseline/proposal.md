## Why

当前工作区已经能算出发现指标、冻结窗口和比较结果，但承载它们的接口长期只存在于代码里：静态 OpenAPI 没有收录 Discovery 路由，运行时导出与静态文件之间没有可执行的一致性检查，数据库也没有版本记录，任何新增表只能靠 `CREATE TABLE IF NOT EXISTS` 悄悄演进。测试基线同样不稳，两条既有失败掩盖了真实缺陷——晚到重试产生的尝试无法回到冻结窗口的覆盖统计。

在这些问题解决之前，Stage C 之后的领域表一旦开始增加，就无法回答“这个库现在是什么版本、改过什么、怎么回退”。

## What Changes

- 冻结当前 API 契约：把 7 条 Discovery 路由按真实 Method、路径、参数、响应和错误码写入静态 OpenAPI，并新增 `existing-local-worktree` 标记，区分只在本地工作树存在的实现。
- 增加契约检查：operationId 唯一、`x-contract-status` 合法、路径参数齐全、请求体为 Schema 引用、所有 `$ref` 可解析、Discovery 路由与代码集合一致、查询参数与函数签名一致、proposed 接口不得被标为已实现。
- 增加运行时与静态差异检查：运行时导出的每条路由都必须已收录；静态多出的每条路由都必须是 `proposed`，并把已复核的差异数量固定为断言。
- 修复重试血缘缺陷：重试会新建批次，旧实现要求任务批次等于窗口批次，导致窗口内成功重试也被判为 `job_scope_mismatch` 而永远不计入覆盖。改为接受“冻结批次或该批次一跳重试”的任务，窗口外观测因此能正确落到 `observation_outside_window`。
- 修复指标 API 回归测试的输入方式：不再替换 `store.list` 桩，而是把不可信来源记录写入临时库，让只读 SQL 路径真实分类它们。
- 新增前向 SQLite 迁移基础设施：版本表、文件命名与版本唯一性、SHA-256 校验和、幂等执行、事务内应用、执行前备份与备份校验、执行后完整性与外键检查、关键表行数与主键摘要核对、报告与失败记录，并默认拒绝 `data/` 下的正式库。
- 补充迁移与恢复操作说明，明确本阶段不对正式数据库执行迁移。

## Capabilities

### New Capabilities

- `stage-b-contract-migration-baseline`: 规定 API 契约冻结、运行时差异检查和前向迁移执行的必须行为。

### Modified Capabilities

无。本文档记录本阶段新建的规范，不改变既有业务能力定义。

## Impact

- 接口契约：`docs/product/06-openapi-v1.0.yaml`、`docs/product/06-API接口契约与OpenAPI设计-V1.0.md`。
- 运行时：`workbench/runtime.py`（重试批次血缘）、`workbench/api.py`（比较路径同一血缘规则）。
- 迁移基础设施：`workbench/migrations/`。
- 测试：`tests/test_openapi_contract.py`、`tests/test_openapi_runtime_diff.py`、`tests/test_workbench_migrations.py`、`tests/test_workbench_api.py`。
- 文档：`docs/migration-runbook.md`。
- 不新增业务表，不修改 Task 状态机，不迁移历史 Observation、Evidence 或 Task ID，不触碰正式数据库。
