## Why

发现机会目前能指出具体问题和证据，但用户还需要手动把它重新录入任务管理，机会与后续行动容易失去关联。C3a 将满足证据条件的机会转换成现有任务流程中的待审核任务，让后续审批、执行和复测继续沿用现有机制。

## What Changes

- 新增从发现机会创建待审核任务的 API；服务端重新计算机会和证据，不信任客户端提供的分子、分母、状态、优先级或观测引用。
- 将机会类型、稳定机会标识、证据范围、来源观测 ID、配置版本、用户选择的行动类型和验收条件保存到任务现有 `extra` 字段。
- 对相同品牌、机会和行动类型的重复请求提供幂等处理；机会变化或失效时拒绝以旧证据创建任务。
- 仅允许当前有效且证据完整的机会进入任务；任务初始为 `pending_review`，继续受现有事实闸门、人工审批、执行和复测规则约束。
- 不自动批准、发布、采集、调用模型或创建外部任务；不新增数据库表或修改物理 schema。

## Capabilities

### New Capabilities

- `discovery-opportunity-task-handoff`: 将重新核验的发现机会及其证据快照接入现有待审核任务生命周期。

### Modified Capabilities

无。

## Impact

- 新增 `POST /api/discovery/opportunities/{opportunity_id}/task` API，复用机会映射、现有 `TaskRequest` 行动类型、任务表、事实闸门和任务状态流转。
- 预期仅修改 `workbench/api.py`，并在现有 `tests/test_workbench_api.py` 增加 API 集成验收；新增本 OpenSpec 变更文档。
- 任务来源快照保存在 SQLite 现有 `tasks.extra` JSON 字段；不修改 `workbench/store.py` schema、不写入观测/事实/来源/诊断记录。
- 既有 C1 缺席机会、C2a 事实/来源机会和 C2b 竞品提及语义维持不变；竞品差异不能被表述为市场优势。
