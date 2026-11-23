## Why

任务复测 API 已保存原机会关联、单观测可比性、原因和非因果说明，但任务详情只显示观测 ID 与时间，运营者难以判断复测结论及其证据是否足够。将已存在的反馈清楚呈现出来，能补齐“发现—行动—复测”的可读闭环，而不制造新的指标结论。

## What Changes

- 在任务详情的「效果复测」页签展示每条复测的机会反馈、可比性状态、基线/复测 exposure 与 score、比较范围及说明。
- 将 `comparable`、`not_comparable` 和 `insufficient_data` 映射为清晰中文；展示具体原因、缺失值和固定的非因果边界。
- 保留所有复测记录及当前无复测空状态；历史任务没有机会快照时明确显示无法确认机会来源。
- 不计算队列指标，不改变 API、数据库或复测规则。

## Capabilities

### New Capabilities
- `discovery-opportunity-feedback-ui`: 任务详情对机会复测反馈的只读、逐条呈现。

### Modified Capabilities
- 无。

## Impact

- 前端：`web/src/Tasks.tsx`、`web/src/Tasks.test.tsx`。
- 规范：新增本 change 的 Proposal、Design、Spec 和 Tasks。
- API 响应保持 C3b-1 现状；不修改 Store、SQLite schema、全局类型、指标服务或其他页面。
