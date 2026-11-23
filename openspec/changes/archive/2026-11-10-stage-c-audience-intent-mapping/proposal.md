## Why

Stage B2 已把 SQLite Schema 收敛到唯一版本化迁移来源并完成归档，但工作台仍只管理 Prompt，不管理"谁有需求"和"用户想完成什么"。`TargetAudience`、`UserIntent`、`Intent-Question Mapping` 目前只存在于第 04/06/07 篇文档与 OpenAPI 的 proposed 契约中，没有表、Repository、Service 或 API。

同时文档之间存在已识别契约冲突：第 04 篇 `user_intent_questions` 示例缺 `question_version`，第 06/07 篇与 OpenAPI 明确要求版本化映射；第 04 篇 Audience 表缺 `source_kind` / `source_note`；现有 `questions` 表没有 `UNIQUE(brand_id,id)`，不能直接套用文档示例里的复合外键。

因此需要一个独立的 Stage C Change，在既有迁移体系上补齐四张领域表与完整后端能力，并把 proposed 契约转成已实现契约，同时不改动 Discovery、Compare、Frozen Lineage 与 Task 状态机。

## What Changes

-   新增 `0007` 迁移，创建 `target_audiences`、`user_intents`、`intent_audience_links`、`user_intent_questions` 四张表；不改写 `0001`—`0006`。
-   Audience 补齐 `source_kind` / `source_note` / `evidence_status`，业务假设 MUST NOT 被展示为已验证事实。
-   `UserIntent` 作为独立实体，不改名、不替代 `Question`。
-   Intent-Question 映射保存稳定 `question_id` 与 `question_version`，并验证该版本确实存在于 `question_versions`；跨品牌约束由数据库触发器真实实施（不依赖不存在的复合唯一键）。
-   Question Version 更新时，旧映射被标记为 `needs_review`（并计算 `stale`），不自动改写版本，不触碰 Discovery 冻结数据。
-   实现 Repository / Service / API 三层，含 Brand Scope、归档语义与 `row_version` 乐观锁；并发版本冲突返回 409。
-   服务层把第 06 篇 API 字段显式映射到第 04 篇数据库列，保持既有业务 API 不变。
-   把 OpenAPI 中 10 条 Stage C 路由从 `proposed` 转为 `existing-local-worktree`，同步契约测试与运行时差异计数。
-   新增数据库、业务守卫、API 契约、并发、跨品牌与历史兼容测试，全部使用临时数据库。

## Capabilities

### New Capabilities

-   `stage-c-audience-intent-mapping`：TargetAudience / UserIntent / Audience-Intent / Intent-Question Mapping 的持久化、业务守卫、版本化映射与 HTTP 契约。

### Modified Capabilities

-   无。既有 capability（含 `stage-b2-schema-governance`）不修改。

## Impact

-   数据库：新增 4 张表、索引与触发器；`schema_migrations` 新增 0007 记录。既有业务表数据不变。
-   代码：新增 `workbench/audience_intent_repository.py`、`workbench/audience_intent_service.py`；修改 `workbench/models.py`、`workbench/api.py`。
-   契约：`docs/product/06-openapi-v1.0.yaml`、`tests/test_openapi_contract.py`、`tests/test_openapi_runtime_diff.py`。
-   测试：新增 `tests/test_stage_c_*.py`。
-   显式不做：OptimizationUnit（Stage D）、`web/src` 前端、Discovery / Compare / Frozen Lineage / Task 状态机、历史数据重写、正式库与 Demo 库连接或迁移、git 写操作。

## 验收边界

本 Change 完成后仍须由 ChatGPT 做一次集中独立复核；`tasks.md` 未完成项不得勾选，不自行进入 Stage D。
