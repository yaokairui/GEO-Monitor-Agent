# GEO-Monitor-Agent 项目总进度与阶段验收台账

**版本：** V1.0  
**统计基准日期：** 2026-11-10  
**工作区：** GEO-Monitor-Agent  
**建议存放路径：** `docs/product/08-GEO-Monitor-Agent-项目总进度与阶段验收台账-V1.0.md`  
**台账性质：** 项目进度总控、阶段验收和开发交接记录

---

## 1. 台账目的与管理原则

本文件是 GEO-Monitor-Agent 整体产品升级的统一进度记录。

它负责回答五个问题：

1. 产品升级计划总共有哪些阶段？
2. 每个阶段实际完成了什么？
3. 哪些能力已经有代码，哪些只是设计？
4. 哪些工作已经通过独立验收？
5. 下一步应该开发什么，哪些事情必须等待负责人批准？

本台账不替代以下文件：

- `01-整体产品升级计划书-V1.0.md`：产品目标和范围。
- `02-现有系统能力盘点与需求映射-V1.0.md`：现状和需求映射。
- `03-系统总体架构设计-V1.0.md`：系统架构。
- `04-领域模型与数据库设计-V1.0.md`：领域模型。
- `05-业务流程与状态机设计-V1.0.md`：业务流程。
- `06-API接口契约与OpenAPI设计-V1.0.md`：接口契约。
- `07-Codex分阶段开发实施任务书-V1.0.md`：具体开发和验收要求。

**管理原则：设计完成不等于代码完成，代码完成不等于验收通过，Demo 测试不等于真实业务上线。**

## 2. 项目整体状态

当前项目处于基础数据能力建设和领域业务模型建设阶段。

| 阶段 | 工作内容 | 当前状态 |
|---|---|---|
| Stage A | 现有系统盘点 | 已完成主要核验，清单待同步 |
| Stage B | 契约与迁移基础设施 | 主体完成 |
| Stage C | Audience / Intent / Question Mapping | 已正式验收并归档（2026-11-10） |
| Stage D | OptimizationUnit | 集中修复完成（2026-11-12），待独立验收与业务决策 |
| Stage E | Opportunity / Task Adoption | 已有部分基础能力，整体待实施 |
| Stage F | Content / Fact Gate / Review | 已有部分基础能力，整体待实施 |
| Stage G | Publication / Retest | 已有部分基础能力，整体待实施 |
| Stage H | 前端运营工作台 | 已有旧功能和局部改进，整体待实施 |
| Stage I | 单品牌真实业务试运行 | 未开始 |
| Stage J | 商业化准备 | 暂缓 |

注：Stage A—J 为第 07 篇任务书的工程阶段，与第 01 篇产品计划中的阶段编号不直接对应。

## 3. 各阶段详细进度

### Stage A：现有系统与产品文档核验

状态：主要核验已完成，正式清单尚待同步。

已开展：
- 工作区身份和 Git 状态核对。
- 现有后端、前端、数据库结构检查。
- Discovery、Metrics、Compare、Frozen Lineage 审查。
- Demo 与正式数据库隔离检查。
- 现有 Task、Retest 和业务状态核对。
- 产品设计和现有实现差异识别。

待补：
- 将完整审查结论归档为正式 Stage A 验收报告。
- 同步第 07 篇 Stage A 检查清单。
- 明确所有遗留风险和 GO / NO-GO 结论。

### Stage B：契约冻结与数据库迁移基础设施

状态：工程主体完成。

已完成：
- API 契约和 OpenAPI 更新。
- 静态与运行时 OpenAPI 差异检查。
- API Contract Test。
- SQLite Migration Runner。
- Schema Version 和 SHA-256 Checksum。
- 数据库备份、完整性检查和恢复流程。
- Store / Runtime 初始化与数据库迁移解耦。
- Demo / 正式环境身份校验。
- 应用入口只读 Preflight。

Stage B2 已于 2026-11-06 归档，主要任务已完成。

保留事项：
- `openspec/changes/stage-b-contract-migration-baseline/tasks.md` 的 4.4。
- 正式数据库首次迁移仍须负责人单独批准。
- 本次升级不自动执行正式库迁移。

### Stage C：TargetAudience / UserIntent / Question Mapping

状态：**已验收通过并归档（2026-11-10）**。（此前长期状态为"实现完成，等待最终独立验收"，该历史状态保留在下方记录中。）

已完成：
- 四张领域表及 0007 迁移。
- Audience / Intent Repository。
- Service 层 Brand Scope、归档和乐观锁。
- Intent-Question 版本化关联。
- 10 条 API 路由。
- 静态与运行时 OpenAPI 契约同步。
- 数据库、业务守卫、并发和 API 测试。
- 多轮独立复核后的定向修复。
- PATCH 请求体与列表查询参数的运行时契约闭合（ITERATION 3 / 4）。

最新记录：
- ITERATION 1：修复 P1 和 P2。
- ITERATION 2：修复显式 null 和空 PATCH。
- ITERATION 3：修复运行时 JSON Schema。
- ITERATION 4：修复列表查询参数契约。
- ITERATION 5（最终独立验收）：负责人授权后执行完整只读验收，全部检查通过。

主要文件：
- `workbench/audience_intent_repository.py`
- `workbench/audience_intent_service.py`
- `workbench/models.py`
- `workbench/api.py`
- `workbench/migrations/versions/0007_stage_c_audience_intent_mapping.sql`
- 归档目录：`openspec/changes/archive/2026-11-10-stage-c-audience-intent-mapping/`
- 正式 Capability：`openspec/specs/stage-c-audience-intent-mapping/spec.md`

验收证据（历史记录，非重新执行）：
- Stage C 任务书记录了 967 项 Python 测试通过，以及前端 typecheck、lint、build、test 和 OpenSpec 检查通过（ITERATION 0 口径）。
- 后续迭代增加了针对性负向测试。
- 上述数字属于任务执行记录，不代表本台账建立时重新运行了全部测试。

#### Stage C 最终验收结论（2026-11-10）

最终独立验收在关闭前冻结工作树上执行（Python 3.11.16、pytest 9.1.1、Ruff 0.17.2、Node v22.22.2、openspec 1.12.0），结果如下：

| 项目 | 结果 |
|---|---:|
| Stage C 定向测试 | 169 passed |
| Python 全量（49 文件 / 3 批次） | 1022 passed |
| 独立二次复跑（全新临时目录） | 1022 passed |
| Web 测试 | 36 passed |
| Runtime Schema（PATCH + 查询参数） | 20 passed |
| OpenSpec strict / all strict | 14 passed |
| SHA-256 冻结清单 | 176 / 176 OK |

- 失败 0 项、跳过 0 项、未执行 0 项。
- 真实数据库未被触碰：`data/workbench/geo.db` 与 `data/workbench-demo/geo.db` 及其 wal / shm 共 6 个文件的 mtime / size 验收前后完全一致。
- 工作区零漂移：HEAD `e9c98ab`、branch `main`、105 项状态（37 M + 68 ??）、staged 0、conflicts 0，验收前后一致。
- 收敛结论：`tasks.md` 6.2 已于 2026-11-10 勾选；OpenSpec Change 已按官方 `openspec archive` 流程归档，Capability 已同步到 `openspec/specs/stage-c-audience-intent-mapping/spec.md`。

**存量技术债：** `workbench/api.py:115` 的 Ruff `TRY004`（Prefer `TypeError` for invalid type）经交叉验证属工作树既有未提交内容，HEAD 版本 `api.py` 检查为 EXIT=0。负责人已明确接受其为**独立存量技术债**，不属于 Stage C 阻塞缺陷，后续单独跟踪，本次关闭不修复。

**验收报告定位：** `.workbuddy/stage-c-independent-acceptance-report.md`；证据日志 21 份位于 `.workbuddy/stage-c-acceptance-evidence-20261110/`；原始执行目录 `/tmp/stage-c-independent-acceptance-20261110/`；冻结清单 `.workbuddy/stage-c-acceptance-sha256-manifest.txt`（176 项，只覆盖关闭前工作树，不覆盖关闭动作引入的 tasks.md、台账与归档变更）。

> 历史门槛记录（保留）：`tasks.md` 第 6.2 项在 2026-11-09 的 ITERATION 1—4 期间一直保持未勾选，须由 ChatGPT 独立最终复审；该门槛已于 2026-11-10 满足并由负责人批准关闭。

### Stage D：OptimizationUnit

状态：**技术实现完成（2026-11-12），等待独立复审与业务决策批准；D-01 / D-02 / D-03 保持 DECISION_REQUIRED，生产发布未授权。**

目标：
- 建立长期 GEO 优化目标。
- 关联 Brand、Intent、Question、Task。
- 实现生命周期和状态转换。
- 保存目标版本和历史。
- 建立 Timeline。
- 使用服务端守卫管理激活、暂停、完成和归档。

前置条件：
Stage C 正式验收通过（已于 2026-11-10 满足）。

本次已完成（`geo_stage_d_full_implementation`）：
- 迭代 8 设计闭环：V9 设计稿（T-U2 双向闭环、U17—U20 证据防线、`share_gte` 占比门槛、N81—N83）+ V8→V9 changelog + 复审记录，状态 `V9_READY_FOR_INDEPENDENT_REVIEW`。
- `0008_stage_d_optimization_units.sql`：5 表、12 条索引语句、27 触发器、延迟复合外键；0001—0007 未改动；隔离库 0001→0008 一次通过。
- `workbench/optimization_models.py`（22 个 DTO）与 `workbench/optimization_service.py`（生命周期 / 冻结 / 证据指纹 / U1—U20 资格判定 / 验收核验 / Timeline）。
- 11 条 API 路由；Retest 创建路径增量附加 `evidence_freeze`。
- OpenAPI：5 条 proposed 翻转为 `existing-local-worktree`、新增 5 条契约路由；runtime 83 / static 98 / gap 15 pinned。
- 前端"优化单元"页面（列表 / 详情 / 生命周期 / 问题复核 / 时间线，乐观锁冲突提示）。
- OpenSpec change `stage-d-optimization-units`（proposal / design / spec delta / tasks）通过 `validate --changes`。
- 测试：新增 25 个 Stage D 用例；完整回归 1047 passed / 0 failed。

本轮集中修复（`c2c_stage_d_final_remediation_acceptance`，2026-11-12）：
- P0-1 环境隔离：`create_unit()` 不再硬编码 `is_mock=0`，改由 `runtime_state.workspace_mode` 在事务内推导并与 Runtime 上下文交叉核对，缺失 / 非法 / 冲突一律 `environment_unknown` / `environment_mismatch` 失败关闭；列表、详情、时间线均按环境过滤。
- P0-2 激活闭环：前端补 `baseline_batch_id` 输入与前置校验，缺失范围 / 指标目标 / 题目范围时禁用激活并列出缺失项；`reason_code` 经 `ApiError.reasonCode` 透出为可读提示；409 冲突提示并自动刷新。
- P0-3 前端业务闭环：新增创建表单、草稿编辑、验收与完成面板、意图/任务关联、问题按最新版本复核、Timeline；单元状态使用独立词表（进行中 / 已完成），不再复用 Stage C 的"已入库"。
- P1 服务端：新增 `validate_metric_targets` / `validate_criteria`（`share_gte` 必须 0<值≤1、数值指标必须带 target_value、criterion_id 唯一）、空 PATCH 拒绝、同品牌 `code` 冲突 `code_conflict`、U16 复测身份（品牌 / 环境 / 题目版本）校验、豁免语义修正（仅"已批准且实际失败"才算豁免）。
- P1 测试：新增 `tests/test_stage_d_remediation_negatives.py` 20 个负向用例；前端新增 `web/src/OptimizationUnits.test.tsx` 12 个用例。
- 完整回归：1067 passed / 0 failed；前端 vitest 48 passed、`tsc --noEmit`、`eslint`、`npm run build` 通过；`openspec validate --changes` 12 passed。
- 契约同步：`06-openapi-v1.0.yaml` 补 `ApiError.reason_code` 词表、列表 `status` / `offset` 参数与 422 响应。

独立复核收尾（2026-11-12，结论 `STAGE_D_INDEPENDENT_ACCEPTANCE: NOT_PASSED` → 定点修复）：
- P1-1 激活守卫缺失：新增 `_validate_activation_readiness`，每次冻结前校验「至少一个 `active` 且同品牌 UserIntent」，缺失返回 422 `intent_missing`（07 §8.3 / 05 §6.5）。
- P1-2 关联 PATCH 不推进乐观锁：任何被接受的 PATCH（含仅 `intent_ids` / `question_scope`）都递增 `row_version`，旧版本复用返回 409。
- P1-3 草稿编辑契约不兼容：`OptimizationUnitUpdate` 补 `success_criteria`（V9 §18.4 列明可 PATCH）；新增前端真实请求体打到真实 DTO/API 的集成用例，不再只依赖 mock fetch。
- P1-4 暂停/恢复无原因守卫：暂停、恢复、重启、归档缺 `reason` 或仅空白返回 422 `reason_required`，原因随事件落库（05 §6.5）。
- P1-5 基线覆盖误判：冻结改为按「题目 × 平台 × 通道」完整组合校验，缺失返回 422 `baseline_coverage_incomplete`。
- 契约同步：`06-openapi-v1.0.yaml` 重写 Stage D Create / Update / Detail / Transition schema（`target_status`、`success_criteria`、条件性 `reason`），补 3 个 reason code；OpenSpec 新增「激活与生命周期守卫必须 fail-closed」需求与 4 个场景。
- 回归（WorkBuddy 自跑，非独立验收）：1073 passed / 0 failed；前端 vitest 52 passed（含 2 条真实后端集成）、`tsc --noEmit`、`eslint`、`npm run build`、`openspec validate --changes` 12 passed。

待决与未做：
- D-01（替代验收，B 方案含 `acceptance_deviation` 事件）、D-02（高优 Task 完成守卫）、D-03（是否修改 `environment.py` 的 `ENVIRONMENT_TABLES`）：保持 DECISION_REQUIRED，未实现。D-01/D-02/D-03 的编号与含义已按 V9 §23 统一，OpenSpec 原先把 D-03 写成 `acceptance_deviation` 事件的错误归属已更正。D-03 未批期间 `ENVIRONMENT_TABLES` 保持 5 表不变，属于 BLOCKED 项；环境身份已由 Service 侧等价实现，不依赖该决策。
- 生产库 / Demo 库迁移、Git 提交：未执行，等负责人授权。
- Stage D 独立集中复审（对标 Stage C 的 ChatGPT 复审流程）尚未进行。

详细设计与实施记录：`.workbuddy/stage-d/final-acceptance-report.md`、`.workbuddy/stage-d/final-remediation-execution-log.md`、`.workbuddy/stage-d/stage-d-design-v9.md`、`.workbuddy/stage-d/stage-d-v8-to-v9-changelog.md`、`.workbuddy/stage-d/stage-d-iteration8-review-report.md`、`.workbuddy/stage-d/execution-log.md`。

### Stage E：Opportunity Projection 与 Task Adoption

状态：已有部分基础能力，完整阶段尚未验收。

已有相关实现：
- Discovery Opportunity。
- 事实与证据核验。
- Opportunity Task Handoff。
- Task Feedback。
- Retest 关联。
- 机会反馈 UI。

相关 OpenSpec：
- `brand-discovery-opportunities`
- `brand-discovery-opportunities-c2a`
- `brand-discovery-opportunities-c2b`
- `discovery-opportunity-task-handoff`
- `discovery-opportunity-task-feedback`
- `discovery-opportunity-feedback-ui`

尚需按照正式 Stage E 规格确认：
- OptimizationUnit 关联。
- 动态 Projection。
- Projection Digest。
- 不可变 Opportunity Snapshot。
- 过期 Digest 拒绝采纳。
- Task 创建幂等和去重。
- 机会、证据和 Task 的完整追溯。

不能因为已有 Opportunity 和 Task 功能，就直接认定 Stage E 已完成。

### Stage F：Content / Fact Gate / Review

状态：已有内容策略及事实管理基础，目标模型尚未完整实现。

目标：
- ContentDocument。
- 不可变 ContentVersion。
- Content Hash。
- Fact / Evidence 关联。
- Fact Gate。
- ContentReview。
- 版本级审批。
- 事实变化后的依赖复核。

必须保证正文变更不会继承旧版本的批准。

### Stage G：Publication / Retest

状态：已有部分执行和复测能力，完整发布闭环尚未实现。

目标：
- 独立 Publication 对象。
- 人工发布交接。
- Publication Attempt。
- Published URL 和确认依据。
- Unknown 状态保护。
- 复用现有 Retest / Compare。
- 不可比较数据不得生成效果结论。

特别注意：现有 `executions.published_url` 不等于正式 Publication。

### Stage H：前端运营工作台

状态：现有工作台持续迭代中，完整运营闭环页面尚未验收。

计划顺序：
1. 品牌资料和目标客群。
2. 用户意图和问题覆盖。
3. OptimizationUnit。
4. Opportunity。
5. Task。
6. 内容与审核。
7. 发布管理。
8. Retest。
9. 总览和导航整合。

前端必须消费后端已验收 API，不允许自行计算指标、审核事实或判定业务状态。

### Stage I：单品牌真实业务试运行

状态：未开始。

2026-11-02 已有 Demo 隔离环境验收记录：

- 两轮 DeepSeek 模拟网页监测。
- 每轮 9/9 作业完成。
- 执行了任务批准、执行和复测关联流程。
- 最终由于有效采集配置未知，结果为数据不足，不能判断。

该记录只能证明部分 Demo 流程可运行，不能作为真实平台采集或真实品牌端到端验收。

正式试运行仍需要：
- 项目负责人选择品牌。
- 核验品牌事实。
- 建立真实 Audience 和 Intent。
- 完成真实监测。
- 人工审核机会和任务。
- 完成内容审核和人工发布。
- 执行 Follow-up 和 Retest。
- 形成完整复盘。

真实采集、模型付费调用、外部同步和发布均须单独授权。

### Stage J：商业化准备

状态：暂缓。

本轮不实施：
- 多租户。
- 客户自助注册。
- RBAC。
- 计费。
- SaaS 公网部署。
- 商业化运维体系。

只有内部版本稳定后再单独启动。

## 4. OpenSpec 辅助工作进度

2026-11-10 关闭 Stage C 后重新核查 `openspec/changes/**/tasks.md`（不含 `archive/`），现存未勾选任务仅剩一项：

| Change | 未完成事项 | 处理方式 |
|---|---|---|
| stage-b-contract-migration-baseline | 4.4 正式库首次迁移 | 等待负责人单独授权，本次关闭不顺带完成 |

Stage C 的 6.2 已于 2026-11-10 勾选并随 Change 归档，不再列入待完成任务；其历史状态（2026-11-09 期间长期未勾选）保留在归档后的 `tasks.md` 中。

其他辅助 Change 的任务清单目前未发现未勾选项，但部分仍处于 `openspec/changes/`，不能仅凭勾选状态认定其已经正式归档。

已归档：
- `2026-11-05-discovery-opportunity-cohort-comparison`
- `2026-11-06-stage-b2-schema-governance`
- `2026-11-10-stage-c-audience-intent-mapping`（本次新增）

## 5. 当前工作区基线与保护事项

2026-11-10 核验：

- Workspace：GEO-Monitor-Agent
- Branch：main
- HEAD：e9c98ab
- Upstream：origin/main
- Ahead / Behind：0 / 0
- Unstaged modified：37
- Untracked：68
- Staged：0
- Conflicted：0

保护要求：

1. 不清理已有未跟踪文件。
2. 不覆盖已有 dirty 文件。
3. 不执行 git reset、clean 或未经授权的暂存、提交、推送。
4. 不连接正式数据库或 Demo 数据库执行迁移。
5. 不触发真实采集、模型调用、外部同步和发布。
6. 每次开发必须明确允许修改的文件范围。

本台账本身的新增和后续版本更新也应遵守以上保护要求。

### 5.1 Stage C 关闭前（冻结验收基线）

以上数字即 Stage C 最终独立验收所绑定的冻结基线，对应的 176 项 SHA-256 清单为 `.workbuddy/stage-c-acceptance-sha256-manifest.txt`。该清单只覆盖关闭前工作树，**不覆盖**关闭动作本身引入的 `tasks.md`、本台账与归档变更，不得为让其重新通过而回滚关闭操作。

### 5.2 Stage C 关闭后（2026-11-10 关闭动作完成后实测）

关闭动作（勾选 6.2、`openspec archive`、同步正式 Capability、更新本台账）之后的真实状态：

- Branch：main
- HEAD：e9c98ab（未变）
- Upstream：origin/main，Ahead / Behind：0 / 0
- Unstaged modified：37（未变）
- Untracked：69（关闭前 68，+1：Stage C 活动 Change 目录消失，新增归档目录与正式 Capability 目录）
- git status 总行数：106
- Staged：0
- Conflicted：0
- 代码、测试、SQL、前端文件：**零修改**（37 项 modified 与关闭前为同一集合）

关闭动作仅涉及 4 个文件/目录的变化：`openspec/changes/stage-c-audience-intent-mapping/tasks.md`（勾选 6.2 并追加第 11 节）、`openspec/changes/archive/2026-11-10-stage-c-audience-intent-mapping/`（新增）、`openspec/specs/stage-c-audience-intent-mapping/spec.md`（新增并补写 Purpose）、本台账。全部处于关闭授权的文件范围内。

## 6. 后续开发与验收顺序

| 优先级 | 工作 | 放行条件 |
|---|---|---|
| 已完成 | Stage C 最终独立复审 | 已通过（2026-11-10，无阻塞缺陷） |
| 已完成 | 更新项目阶段状态与归档 | 已完成（台账、6.2、OpenSpec 归档） |
| P1 | Stage D OptimizationUnit（下一阶段候选） | 须另行提交 proposal / design / tasks、文件范围并获负责人授权 |
| P1 | Stage E Opportunity / Task | Stage D 验收 |
| P1 | Stage F Content / Review | Stage E 验收 |
| P1 | Stage G Publication / Retest | Stage F 验收 |
| P1 | Stage H 前端整合 | 后端接口通过验收 |
| P1 | Stage I 单品牌试运行 | 全链路及授权通过 |
| P2 | Stage J 商业化 | 负责人另行启动 |

不允许 Codex 越过阶段验收自行进入下一阶段。**Stage C 关闭不等于 Stage D 启动**：Stage D 目前仍为"未开始"，须等待上述设计、范围与授权。

## 7. 统一验收规则

每个阶段必须保存：

- OpenSpec proposal / design / tasks。
- 允许修改的文件清单。
- 实际修改文件清单。
- 数据库和 API 变更。
- 真实测试命令及退出码。
- 测试失败和跳过情况。
- 独立审查发现及修复记录。
- 最终验收结论。
- 剩余风险和负责人批准事项。

状态定义：

- **未开始**：没有正式实施。
- **进行中**：已经开始，但未完成阶段目标。
- **实现完成**：代码和阶段任务完成，但验收尚未通过。
- **验收通过**：独立复审和必要测试通过。
- **已归档**：阶段验收通过，OpenSpec 变更正式归档。
- **阻塞 / 待授权**：必须等待负责人决定。

只有独立验收通过后才能标记阶段完成。

## 8. 下一次更新记录

Stage C 关闭（2026-11-10）后，下一次台账更新必须优先完成：

1. 记录负责人对 Stage D 的设计、范围与授权决定；未获授权前保持 Stage D"未开始"。
2. 更新 07 任务书与实际进度之间的差异（Stage C 已完成，Stage D 未启动）。
3. 记录最新 Git 基线与测试证据（关闭后基线为 106 项：37 M + 69 ??）。
4. 跟踪 `workbench/api.py:115` TRY004 存量技术债的处置结论。
5. 若负责人批准 Stage B 4.4，记录正式库首次迁移的执行与备份证据。

台账后续版本使用追加式更新，保留历史记录，不覆盖既往验收结论。

---

**项目总控原则：**

先确认真实现状，再冻结契约；先保护数据，再增加能力；先完成业务基础，再建立运营闭环；先通过内部品牌真实试运行，再考虑商业化。

**当前明确的下一道门槛：Stage D 的设计、范围与授权（Stage D 当前未启动）。**

> 历史记录：Stage C 曾长期是"当前明确的下一道验收门槛"，该门槛已于 2026-11-10 通过并归档。
