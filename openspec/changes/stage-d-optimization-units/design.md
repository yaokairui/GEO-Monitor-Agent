## Context

Stage D 迭代 1—8 产出 V9 设计稿（`.workbuddy/stage-d/stage-d-design-v9.md`，SHA-256 `88258bf2…e116c0`），本 Change 按该设计实施。V9 相对 V8 的三项 P1 修订：

1.  **P1-1 状态机双向闭环**：`completed → active` 必须换用不同基线批次、`cycle_no + 1`、生成新 `cycle_started_at`；状态与事件通过触发器 + 延迟复合外键保证原子配对。
2.  **P1-2 证据指纹**：对 identity / capture_settings / content 三段做 canonical JSON digest，基线快照存 `evidence_digest`；Retest 响应附加 `evidence_freeze` 双侧冻结；缺失或漂移 fail-closed，不补写。
3.  **P1-3 占比门槛**：`exposure_label` 指标改用 `share_gte`（0 < target_value ≤ 1），一次命中不再通过。

## Goals / Non-Goals

-   Goals：0008 迁移、Service / DTO / API 三层、契约翻转与新增、前端页面、25 个测试、OpenSpec change。
-   Non-Goals：不实现 B 方案替代验收及其 `acceptance_deviation` 事件（D-01 未决）、不实现 A 方案高优守卫（D-02 未决）、不修改 `environment.py`（D-03 未决）；不提交 Git；不触碰正式库 / Demo 库。

## Decisions

### D1. 迁移采用方案 A 基线

0008 DDL 逐字落地 V9 §4—§6（不含任何依赖 D-01/D-02/D-03 的条件对象）。未决决策所需的表结构变更留待决策批准后的 0009+ 迁移。

### D2. 完成转换收敛到 `/transition`

`active → completed` 的验收材料通过 `UnitTransition.acceptance` 携带，而不是独立 `/complete` 路由，使运行时路由集合（11 条）与静态契约完全对齐。

### D3. 服务层守卫强于触发器

T-U2「新周期必须换基线批次」在服务层再强化一次（N82）：同批次重冻结会因 `frozen_at` 不同产生不同 digest，仅靠数据库约束无法识别，必须比较批次 ID。

### D4. criterion 与 target 匹配规则

验收核验时，未指定 platform 的 criterion 匹配任意同指标 target；指定字段必须相等才参与匹配。避免 DeepSeek-only target 被无平台 criterion 漏配。

### D5. 显式 null 语义

PATCH 请求中显式 `null` 一律 422（`field_invalid`），唯一例外 `MetricTarget.channel`：omitted 与 null 都表示"该平台全部渠道"。与 Stage C 的 PATCH 契约语义一致。

### D6. 前端完成验收走 API

UI 提供「完成验收需携带验收材料」提示，验收材料提交保留给 API 调用方；避免在 UI 里伪造 criterion_reviews。

## Risks / Trade-offs

-   延迟复合外键依赖 `foreign_keys=ON` 与事务包裹，三处连接点已统一开启；runner 事务内 `PRAGMA foreign_key_check` 兜底。
-   契约差异计数从 21 收敛到 15（V9 设计稿核算时为 15，与实现一致；迭代 8 复审记录中 16 为笔误，以实现后 pinned 值为准）。
-   Retest 创建路径在既有服务上增量附加 `evidence_freeze`，未改动 14 项既有防线。

## Decision Register

三项决策的编号与含义以 `.workbuddy/stage-d/stage-d-design-v9.md` §23 为唯一权威；本 Change 此前把
D-03 写成了 `acceptance_deviation` 事件，与 tasks.md 和 V9 §23 冲突，现统一如下（2026-11-12 更正）：

| 编号 | 含义 | 状态 | 批准前禁止 |
| --- | --- | --- | --- |
| D-01 | 替代验收是否允许不满足 `required_retests`（B 方案含 `acceptance_deviation` 事件） | `DECISION_REQUIRED` | 替代验收入口、`alternative_evidence` 字段、`acceptance_deviation` 事件与索引 |
| D-02 | 高优先级 Task 是否作为 Unit 完成守卫（A 方案） | `DECISION_REQUIRED` | 任何 blocking 判定、`open_high_priority_tasks` reason code |
| D-03 | 是否允许修改 `environment.py` 的 `ENVIRONMENT_TABLES`（加入 `optimization_units`） | `DECISION_REQUIRED` | 对 `environment.py` 的任何编辑 |

D-03 未批期间 `ENVIRONMENT_TABLES` 保持 5 表，环境身份由 Service 从 `runtime_state.workspace_mode`
推导并与 Runtime 上下文交叉核对；该实现不依赖 D-03，也不等同于批准 D-03。

## Open Questions

-   D-01 / D-02 / D-03：保持 `DECISION_REQUIRED`，批准后另行立项实现。
