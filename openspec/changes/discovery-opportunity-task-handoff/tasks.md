## 1. 事务内机会校验与任务来源契约

- [x] 1.1 检查并实现 API 内部窄输入路径：同一 `BEGIN IMMEDIATE` connection 读取重算所需的所有 SQLite 证据，复用纯聚合/mapper；证明不调用 `store.list()`、额外 connection 或事务外 GET 结果，否则 fail closed。
- [x] 1.2 对外部静态发布文件记录版本和 SHA-256，并在插入前复核；变化或不可验证时回滚。
- [x] 1.3 按 `brand_absence`、`fact_conflict`、`source_verification_issue`、`competitor_mention` 矩阵验证状态、完整性、人工核验与动作 allowlist。
- [x] 1.4 保存 schema v1 的最小 canonical 快照和来源引用；不复制完整答案。

## 2. 幂等性、失败语义与生命周期验收

- [x] 2.1 在同一写事务内按品牌/机会/动作幂等；相同摘要复用，变化返回冲突，事务失败完全回滚。
- [x] 2.2 验证 NULL diagnosis 任务的序列化、审批、事实闸门、Writer handoff、执行登记和复测；创建事务内不得调用经 `store.list()` 打开额外连接的 `task_result()`/`fact_gate()`，事务提交后响应仍须使用现有闸门规则；任一路径不安全则 fail closed。
- [x] 2.3 在既有 `tests/test_workbench_api.py` 覆盖四类机会、失效/不完整证据、跨品牌、非法动作、输入字段篡改、静态文件变化、事务回滚、重复/并发、内容动作事实闸门、事务期间无额外 SQLite 连接、完整任务生命周期和无外部副作用。
- [x] 2.4 运行 `pytest -q tests/test_workbench_api.py tests/test_workbench_store.py`、定向 Ruff、compileall、`openspec validate discovery-opportunity-task-handoff --strict` 和 `git diff --check`；记录真实退出状态并核对仅显式创建新增任务。
