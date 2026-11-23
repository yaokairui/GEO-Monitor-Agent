## Context

C3a 通过 `tasks.extra.discovery_opportunity` 保存不可变的原机会、scope、观测来源及发布身份快照。SQLite 的 `retests` 行按任务、基线观测和复测观测唯一；其 `result` 是 JSON 扩展字段，当前保存 execution ID、审批版本、exposure/score、条件范围、未知条件及非因果说明。任务详情已有 executions 与 retests 列表。当前复测入口只确认问题文本/版本、品牌、平台、通道、状态、答案、采集参数和时间顺序，尚未把两条观测与 C3a 快照中的稳定问题、题集/队列、别名及有效配置指纹作完整核对。

本切片只补“机会任务 → 执行 → 单次复测”的可信关联。单观测对没有队列级分母，不能产生自然发现率或品牌提及率变化；完整队列复测属于后续独立 change。

## Goals / Non-Goals

**Goals:**

- 在新复测结果中记录原机会 ID、执行 ID、观测对及可比性状态/原因。
- 将实际观测与任务快照的 `observation_scope`、`scope` 及适用发布版本逐项核对。
- 缺少证明时返回 `insufficient_data`，已知范围冲突时返回 `not_comparable`；只在证据完整一致时标记 `comparable`。
- 在 `GET /api/tasks/{task_id}` 的既有 retests 结果中暴露反馈，不改变任务状态机或旧记录。
- 保持现有幂等规则和非因果声明，不新增数据库 schema。

**Non-Goals:**

- 不计算前后自然发现率、提及率、队列覆盖率或竞品差异。
- 不新增题集发布、别名治理或采样能力；不回填历史快照。
- 不增加 React UI、自动复测、监测、发布、模型调用或外部写入。
- 不改变现有任务审批、事实闸门、关闭条件、执行或复测生命周期。

## Decisions

1. **沿用现有持久化边界。** 新反馈写入创建时的 `retests.result.opportunity_feedback` JSON 子对象，不加列/表/迁移；机会 ID 从已保存的任务来源快照读取，不信任客户端输入。旧 retest JSON 保持原样，读取侧为缺失子对象提供只读的 `insufficient_data` 解释。

2. **比较原机会成员，而非相似文本。** C3a 快照含 `observation_scope`、机会 `scope` 和 SHA-256 摘要。摘要校验通过后，基线 ID 必须出现在快照引用中；快照的 question ID/version/type、核心题集或探索队列 ID/version、平台/通道、有效配置指纹和别名版本必须与观测一致。复测还须与该基线同范围，并满足当前成功、非模拟和经答案正文处理后非空的有效样本条件。竞品机会另核对竞品集合版本。匹配只基于稳定 ID 和版本字段，不以问题文本替代缺失身份。

3. **三态结果并保留原因。** 比较结论使用 `comparable`、`not_comparable`、`insufficient_data`。范围字段已知且冲突时为 `not_comparable`；必要来源或元数据未知时为 `insufficient_data`。每个原因使用稳定机器码，并保留有限的人类可读说明；不得把 unknown 当成一致。

4. **只存单观测描述性结果。** 基线和复测原有 `exposure`、`score` 可继续返回，但不计算率、不合并其他观测、不生成正负提升结论。结果保留 `requested_conditions_only` 与“单次观察不能证明行动导致变化”的归因边界。

5. **兼容与幂等。** 新建 retest 才生成机会反馈；同一观测对重放返回原行。已有历史任务或 retest 缺快照时不更新旧数据，读取解释为数据不足。不同复测保持独立行。

## Data Flow

`POST /api/tasks/{task_id}/retest` 读取任务、C3a 来源快照、基线/复测观测和本轮 execution → 执行原有生命周期/时间校验 → 新增稳定范围比较 → 将 opportunity ID、execution ID、状态、原因、比较字段和单观测结果写入 `retests.result` → 现有 `GET /api/tasks/{task_id}` 返回所有独立 retests。

API 不读取或触发发现扫描，不改 `observations`、任务快照、发布注册表或机会计算结果。

## Risks / Trade-offs

- [聚合范围被误当作完整队列结果] → 反馈只描述单个观测对，明确不计算任何队列率。
- [旧 JSON、非对象或 malformed 快照导致异常] → 读取分支校验类型并以 `insufficient_data` 降级，不得提升为成功比较。
- [API 文件含既有未提交改动] → 只改任务详情与 retest 附近的逻辑，提交前逐文件核对差异并保留已有内容。
- [快照缺少规范字段] → 记录稳定缺失原因并降级，不回填历史，也不扩展修改 C3a 快照。

## Migration Plan

无 schema 迁移。新增反馈仅写入新 retest 的 JSON `result`；旧数据原样保留并由只读序列化显示缺失状态。回滚时可移除新增关联逻辑，已有 JSON 扩展字段不影响旧读取路径。

## Verification

- 在 `tests/test_workbench_api.py` 使用临时数据库覆盖可比/不可比/不足、历史任务、基线不在机会成员中、同问题文本不同稳定版本、重复重放、多次复测及无 rate/因果结论。
- 执行 API/Store 定向测试、定向 Ruff、Python compileall、`openspec validate discovery-opportunity-task-feedback --strict` 和 `git diff --check`。
- 核验业务表行数：复测请求仅写 retests，不改 observations、tasks 来源快照或 registry 文件。

## Open Questions

无。本切片已明确为单观测回流，不包含队列率或 UI。
