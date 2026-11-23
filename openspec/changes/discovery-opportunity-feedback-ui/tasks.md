## 1. 任务反馈呈现

- [x] 1.1 在任务详情为任务反馈与单条复测声明局部类型，并按 `retest_id` 使用 API 已判定的状态、原因及原始 exposure/score；用前端测试验证完整反馈关联与未知值呈现。
- [x] 1.2 在「效果复测」页签逐条展示三态中文说明、原机会关联、关键观测值和可展开的比较依据；用测试验证历史缺失与无反馈兼容。
- [x] 1.3 加入始终可见的单观测/非因果边界提示，并保留多条复测独立展示；用测试验证多条结果及不出现率表述。

## 2. 集成验收

- [x] 2.1 在现有 `Tasks.test.tsx` 覆盖 comparable、not_comparable、insufficient_data、缺失快照、历史反馈缺失、空数值、多次复测和原有空状态。
- [x] 2.2 运行 `npm --prefix web run test`、`npm --prefix web run typecheck`、`npm --prefix web run lint`、`npm --prefix web run build`，并运行 `openspec validate discovery-opportunity-feedback-ui --strict` 与 `git diff --check`；记录每条命令的真实退出状态。
- [x] 2.3 核对最终 diff 和 Git 状态，确认本 change 的 `.openspec.yaml`、四份规划文档、`web/src/Tasks.tsx` 与 `web/src/Tasks.test.tsx` 均在范围内，且工作区既有 dirty/untracked、无关页面、API 与数据均未被改动。
