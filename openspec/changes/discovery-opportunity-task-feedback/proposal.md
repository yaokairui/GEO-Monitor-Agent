## Why

机会任务已有来源快照、执行记录和单次复测，但复测结果没有明确说明它对应哪项原始机会、是否仍处于原机会的可比范围。把单条回答变化误读成品牌发现率变化也会夸大证据；现在需要先补齐受限的结果回流契约，为后续队列级验证打下可信基础。

## What Changes

- 在任务详情中将复测结果关联到 C3a 保存的原始机会快照，并报告可比、不可比较或数据不足及原因。
- 只对原机会基线观测、问题/题集版本、平台、通道、有效配置指纹、别名版本和适用的发布版本进行可比性判定。
- 单次复测只呈现 exposure/score 等单观测描述性结果，不计算或声称发现率、提及率变化，也不作因果归因。
- 对缺少机会快照或比较所需元数据的历史记录保留原值，明确标记未知/数据不足，不补造历史信息。
- 复用现有任务、执行、复测记录及 SQLite `retests.result`；不新增表或数据库迁移。

## Capabilities

### New Capabilities

- `discovery-opportunity-task-feedback`: 将任务执行与单次复测结果关联回原始发现机会，解释比较范围、可比性和证据边界。

### Modified Capabilities

无。

## Impact

- API：扩展 `GET /api/tasks/{task_id}` 的只读复测结果表达，并在 `POST /api/tasks/{task_id}/retest` 保存可审计的机会反馈元数据。
- 后端：复用 `workbench/api.py` 的任务快照读取、观测和复测流程及现有 `retests.result` JSON 字段。
- 测试：在 `tests/test_workbench_api.py` 覆盖原机会关联、范围不匹配、缺失历史元数据、重复复测和非因果语义。
- 非目标：全题集/队列前后发现率统计、React 任务详情界面、自动扫描、内容发布、业务转化归因和 schema 迁移。
