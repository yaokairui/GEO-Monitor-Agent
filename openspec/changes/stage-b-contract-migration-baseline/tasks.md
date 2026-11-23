## 1. API 契约冻结

- [x] 1.1 核实 Discovery 实际路由为 7 条（6 GET + 1 POST），并区分 `existing-local-worktree` 与 `proposed`。
- [x] 1.2 将 7 条路由的 Method、路径、参数、响应 Schema 与错误码写入 `06-openapi-v1.0.yaml`。
- [x] 1.3 在第 06 篇第 10 章记录逐条契约、fail-closed 原因码与幂等语义。
- [x] 1.4 增加静态契约测试：operationId 唯一、状态标记合法、路径参数齐全、请求体为引用、`$ref` 可解析。
- [x] 1.5 增加 Discovery 路由集合与查询参数同代码签名的一致性断言。
- [x] 1.6 增加运行时与静态 OpenAPI 差异检查，固定 62 条实现路由与 31 条 proposed 差异。

## 2. 测试基线

- [x] 2.1 记录全量基线：迁移前 746 通过、2 失败（指标 API 注入方式、晚到重试原因码）。
- [x] 2.2 将不可信来源记录的注入方式改为真实写入临时库，恢复 5 项数据质量原因码断言。
- [x] 2.3 定位晚到重试失败的根因：重试新建批次导致 `job_scope_mismatch` 先于时间窗判定。
- [x] 2.4 修复重试血缘：接受冻结批次或其一跳重试的任务，窗口外重试回到 `observation_outside_window`。
- [x] 2.5 为窗口内重试成功计入覆盖补充回归验证。

## 3. SQLite 迁移基础设施

- [x] 3.1 新增 `workbench/migrations/runner.py` 与 `versions/0001_add_schema_migrations.sql`。
- [x] 3.2 实现版本严格递增、重复版本拒绝、文件名格式校验与 SHA-256 校验和。
- [x] 3.3 实现已应用迁移不可修改：校验和不一致时 plan 报告漂移且 apply 拒绝执行。
- [x] 3.4 实现幂等 apply 与事务内逐条执行，失败回滚。
- [x] 3.5 实现执行前 SQLite Backup API 备份与备份 `integrity_check`。
- [x] 3.6 实现执行后 `integrity_check`、`foreign_key_check` 与关键表行数/主键摘要核对。
- [x] 3.7 实现表、列、索引、触发器与外键摘要的迁移报告，以及失败报告。
- [x] 3.8 默认拒绝 `data/` 下正式数据库，并支持 `status`、`check`、`apply`、`verify` 四种命令。

## 4. 测试与文档

- [x] 4.1 新增 `tests/test_workbench_migrations.py`，覆盖首次应用、幂等、漂移、备份、失败回滚、正式库拒绝与既有库兼容。
- [x] 4.2 新增 `tests/test_openapi_contract.py` 与 `tests/test_openapi_runtime_diff.py`。
- [x] 4.3 编写 `docs/migration-runbook.md`，说明备份、校验与恢复流程。
- [ ] 4.4 待负责人确认后，方可对正式数据库执行首次迁移（本阶段不做）。
