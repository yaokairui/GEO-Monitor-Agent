## Context

`GET /api/discovery/opportunities` 当前不是一个单一读取快照：`_build_discovery_metrics()` 通过 `store.list()` 单独读取观测；准确率证据另用 SQLite 连接读取 observations、diagnoses、facts、evidence；竞品注册表及发布元数据来自 SQLite 以外的静态文件。仅在路由外层加事务不会让这些输入原子一致。机会创建必须在一个 SQLite 写事务中重读全部数据库证据，并从同一连接构造计算输入；静态注册表则通过已发布版本和文件摘要前后校验其稳定性。

## Goals / Non-Goals

**Goals:**

- 将当前仍有效且证据完整的机会转换为有来源快照的待审核任务。
- 以数据库同一连接/事务读取观测、诊断、事实和来源证据，再使用现有纯聚合及机会映射逻辑重算。
- 服务端限定机会类型与行动类型；保存最小、不可变且可验证的审计快照。
- 重放相同请求幂等；来源变化则冲突，不覆盖旧快照。

**Non-Goals:**

- 不新增 UI、任务分配、通知、自动批准、执行、发布、监测或模型调用。
- 不修改 SQLite schema、现有指标算法、机会映射规则或任务状态机。
- 不从竞品相对差异推断优势/劣势，不从不完整证据生成内容策略。

## Decisions

1. **仅在事务内重算机会。** 新增 `POST /api/discovery/opportunities/{opportunity_id}/task`。进入 `BEGIN IMMEDIATE` 后，使用同一 SQLite connection 读取该品牌的 observations、diagnoses、facts、evidence 及其计算所需元数据。对 `_build_discovery_metrics()` 增加仅限 API 内部的窄输入路径：传入已由该事务读取的数据，复用现有聚合逻辑和机会 mapper，不允许调用 `store.list()`、另开连接或使用事务外 GET 响应。若不能证明所有数据库证据来自该连接，fail closed 并返回服务不可用/证据不一致错误，不创建任务。

   竞品注册表和发现发布清单是 SQLite 外部静态文件，不声称它们与 SQLite 具有跨资源原子事务。读取并记录精确的发布版本和规范化文件 SHA-256；计算机会后、插入任务前重新读取版本和摘要。若文件不可读、版本无效或指纹变化，回滚并拒绝创建。任务快照记载所用版本与指纹。此双读只检测处理期间的变更，不声称具备文件系统锁或跨资源线性一致性。

2. **按实际机会类型约束证据和动作。** 请求必须使用现有 `TaskRequest`/`ActionType`，缺失动作或动作超出服务端矩阵时拒绝；客户端不能传入计数、结论、观测引用或验收文本。

   | 机会类型 | 创建前条件 | 允许动作 |
   | --- | --- | --- |
   | `brand_absence` | `complete=true`、分母大于 0、映射完整、无 `needs_review`/`insufficient` 状态 | `continue_observing`、`update_article`、`optimize_faq` |
   | `fact_conflict` | 状态为 `verified_conflict`；当前事实已人工复核；事实指纹仍匹配；`missing_evidence` 为空 | `verify_credentials` |
   | `source_verification_issue` | 状态为 `confirmed_source_issue`；来源状态已人工确认并关联原答案声明 | `supplement_sources` |
   | `competitor_mention` | 关系/发布版本有效，来源身份唯一且无歧义 | `continue_observing` |

   任意类型出现零分母、未知状态、映射不完整、别名/来源歧义、缺失必要版本或 `needs_review`/`insufficient` 一律拒绝。来源 URL 缺失仅是待补来源差距，不得被解释为答案事实错误。竞品提及与相对差异不得转成内容修改动作。

3. **保存 schema v1 的最小快照。** 在 `tasks.extra` 中写入 schema version 1；采用固定字段序的 canonical JSON（UTF-8、紧凑分隔符）计算 SHA-256。字段包含品牌、稳定机会 ID/类型、动作、问题/题集/队列/平台/通道/配置/别名及注册表发布版本、适用范围、观测 ID、证据类型、必要证据摘要与引用、验收条件和摘要。不得复制完整回答正文；只保留完成审核所必需的短摘录及原记录引用。快照记录创建依据，不代表任务后续执行结果或机会仍有效。

4. **事务内幂等写入。** 在同一 `BEGIN IMMEDIATE` 内重算机会、检查来源 key 并插入任务。key 为品牌、机会 ID、动作类型的稳定组合。已有同 key 且快照摘要相同，返回原任务；摘要不同返回 409，不覆盖或重复创建。失败必须回滚全部新增数据。无 schema 唯一约束时，写锁事务内查询并插入可序列化同一数据库的并发创建。

5. **复用人工任务生命周期，隔离事务期序列化。** 创建 `diagnosis_id=null`、`pending_review` 的任务。创建事务内不得调用 `task_result()`、`fact_gate()` 或任何会间接调用 `store.list()` 并另开 SQLite connection 的序列化/闸门路径。事务成功提交后，再按现有 `task_result()` 序列化响应；这样响应期读取发生在写事务结束后，不能被描述为与机会快照同一事务视图。不得复制或弱化事实闸门规则，后续批准、Writer handoff、执行登记和复测继续使用现有流程。实现前检查这些路径对 NULL diagnosis 的实际行为；若任一路径会绕过审批/事实闸门或无法安全处理 NULL，则拒绝创建任务并报告阻塞原因，不扩展范围到状态机/schema。

## Risks / Trade-offs

- 事务内重算增加创建接口读取成本 → 限定单品牌和单次事务，复用纯计算逻辑。
- 静态文件与 SQLite 无跨资源事务 → 前后版本/摘要双读；检测变更后回滚，文档明确其保证边界。
- `diagnosis_id` 可空 → 对任务读取、批准、事实闸门、交接、执行和复测做 API 集成验收；内容动作响应需证明闸门结果正确，事务期没有由序列化触发的额外连接。
- 来源 key 缺少 schema 唯一约束 → 仅在同一 SQLite 写锁事务中检查并插入；不新增兼容层或迁移。

## Migration Plan

无数据库迁移。范围限于 `workbench/api.py` 与现有 `tests/test_workbench_api.py`，以及本变更 OpenSpec 规划文件。失败时移除新端点和快照创建逻辑，无既有记录回填。

## Open Questions

无。本切片采用现有任务类型、SQLite `extra` 和现有生命周期。实现中若事务输入路径或 NULL diagnosis 生命周期不能满足以上边界，应 fail closed 并提交阻塞证据，不扩大文件范围。
