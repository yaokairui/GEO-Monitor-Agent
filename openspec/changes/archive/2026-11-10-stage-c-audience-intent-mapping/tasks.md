## 1. Stage C OpenSpec 与契约基线

-   [x] 1.1 建立 `openspec/changes/stage-c-audience-intent-mapping/`，含 proposal、design、tasks 与 spec delta。
-   [x] 1.2 在 design 中记录 04/06/07 篇字段冲突、`questions` 缺少 `UNIQUE(brand_id,id)` 的约束决策与服务层字段映射表。
-   [x] 1.3 明确不进入 Stage D、不修改前端、不碰正式库/Demo 库的边界。

## 2. 0007 迁移与四张领域表

-   [x] 2.1 新增 `0007_stage_c_audience_intent_mapping.sql`，不改写 0001—0006。
-   [x] 2.2 创建 `target_audiences`：品牌归属、`UNIQUE(brand_id,code)`、`source_kind` / `source_note` / `evidence_status`、状态、归档时间、`row_version`。
-   [x] 2.3 创建 `user_intents`：独立稳定 ID、品牌归属、分类可配置、状态、来源、`row_version`。
-   [x] 2.4 创建 `intent_audience_links`：复合主键与两侧复合外键，保证同品牌。
-   [x] 2.5 创建 `user_intent_questions`：`question_id` + `question_version`、`relation_type`、覆盖状态、版本变更触发器。
-   [x] 2.6 用数据库触发器实施真实跨品牌与版本存在性约束（不依赖 `questions` 复合唯一键）。
-   [x] 2.7 在 `question_versions` 新增版本时把落后映射标记为 `needs_review`，不自动改版、不触碰 Discovery 冻结数据。
-   [x] 2.8 验证 `init` / `apply` / `verify` / `preflight` 全部通过，且既有业务行不变。
-   [x] 2.9 更新 `docs/schema-inventory.md` 的 Stage C Schema 差异。

## 3. Repository 与 Service

-   [x] 3.1 实现 Audience / Intent 的增删改查与 `row_version` 条件更新。
-   [x] 3.2 实现 Audience-Intent 关联的替换与查询（同品牌、归档实体不可作新目标）。
-   [x] 3.3 实现 Intent-Question 映射的新增、解除与覆盖聚合（计算 `stale`）。
-   [x] 3.4 服务层强制来源类型与证据状态规则，假设不得展示为已验证事实。
-   [x] 3.5 服务层强制 Brand Scope、归档语义、版本存在性与乐观锁冲突映射。
-   [x] 3.6 API 字段到数据库列的显式映射，既有 `/api/questions` 等 API 不变。

## 4. API 与 OpenAPI 契约

-   [x] 4.1 在 `workbench/models.py` 增加 Stage C 请求 DTO，字段与 06 篇一致。
-   [x] 4.2 实现 10 条路由：audiences 列表/创建/详情/更新，intents 列表/创建/详情/更新，映射新增/解除。
-   [x] 4.3 状态码与 DTO 按静态契约（201 / 204 / 409 / 422），分页返回 `{items, next_cursor, total}`。
-   [x] 4.4 将 `06-openapi-v1.0.yaml` 中 10 条路由标记为 `existing-local-worktree` 并补齐响应字段。
-   [x] 4.5 同步 `tests/test_openapi_contract.py` 的 PROPOSED_PATHS 与已实现断言。
-   [x] 4.6 同步 `tests/test_openapi_runtime_diff.py` 的运行时/静态/差异计数。

## 5. 测试与回归

-   [x] 5.1 迁移测试：新库四表结构、索引、触发器、FK 与 `verify()`。
-   [x] 5.2 历史兼容测试：0006 库应用 0007 后既有 questions / observations / Discovery 记录不变。
-   [x] 5.3 业务守卫测试：来源/证据状态、同品牌关联、跨品牌拒绝、版本存在性、归档语义。
-   [x] 5.4 乐观锁与并发测试：同一 `expected_version` 的第二个更新返回 409。
-   [x] 5.5 版本变更测试：新 Question Version 后映射变为 `needs_review`、`stale=true`、版本不自动更新、冻结数据不变。
-   [x] 5.6 API 契约测试：10 条路由、状态码、DTO 字段、解除映射不删历史。
-   [x] 5.7 全量 Python 回归、Ruff、git diff --check、OpenSpec strict/all、前端 typecheck/lint/build/test（不改前端）。
-   [x] 5.8 确认正式库与 Demo 库文件元数据未变、无 git 写操作。

## 6. 交付与复核

-   [x] 6.1 汇总修改文件、真实测试退出码、Schema 差异、API 契约变化、剩余风险与 Git 状态。
-   [x] 6.2 最终独立只读复审已完成，负责人于 2026-11-10 正式批准 Stage C 关闭（原条款保留：「未完成项不勾选；完成后停止，交给 ChatGPT 集中独立复核，不自行进入 Stage D」）。

> 本项保留未勾选：Stage C 尚待 ChatGPT 集中独立复核，交付方不代为确认、不启动 Stage D。
> 其余 1.1—6.1 均已在本轮实现并通过验证（967 Python 测试、Web 四项、Ruff、diff check、OpenSpec strict/all）。

## 7. ITERATION 1 — 第一轮独立复核定向修复（2026-11-09）

> 本节为 ChatGPT 第一轮独立只读复审（`NOT APPROVED`，P1×3 + P2×3）之后的定向修复记录。
> 上方第 1—6 节是 ITERATION 0 的完整记录，**保留原样**；本节不重做架构、不进入 Stage D。

-   [x] 7.1 P1-1：把 `AudienceUpdate` / `IntentUpdate` 改为独立 PATCH DTO，不再继承 Create DTO；API 层用 `model_dump(exclude_unset=True)` 只传显式提交字段；Service 用 `model_fields_set` 等价的提交键集合构建写入列，未提交字段从当前行合并后仅用于校验、绝不写回。
-   [x] 7.2 P1-1：消除默认值污染——部分 PATCH 不降级 `evidence_status`、不退回 `draft`、不清空画像数组、不清空 `audience_ids`。
-   [x] 7.3 P1-1：明确 `code` 为不可变字段，从两个 Update 契约移除；`extra='forbid'` 与 Service 白名单双重明确拒绝，不静默忽略。`brand_id` 明确为不可变更的 scope 断言，跨品牌 PATCH 返回 422。
-   [x] 7.4 P1-2：用 `sync_audience_links()` 差量增删替换 `replace_audience_links()` 全删重建；保留既有行的 `created_at` / `relevance` / `rationale`。
-   [x] 7.5 P1-2：已归档 Audience 的既有链接作为历史保留；已归档 Audience 不得成为新关联目标；归档 Intent 冻结全部 Audience 链接与 Question 映射；提交变更关联时明确拒绝而非静默忽略。
-   [x] 7.6 P1-2：`unlink_question()` 拒绝对已归档 Intent 解除历史映射（422）。
-   [x] 7.7 P1-3：`priority` / `source_type` / `source_snapshot` / `context` / `success_criteria` 完成创建→GET→PATCH→GET 读写闭环并真正持久化；Response DTO 与 `06-openapi-v1.0.yaml` 的 `Intent` / `IntentQuestionMapping` 对齐。
-   [x] 7.8 P2-4：`link_question()` 绑定历史 Question Version 时直接写 `needs_review` 与 `review_required_at`；`stale` 与 `mapping_status`、`needs_review` / `stale_count` 统计使用同一判定。
-   [x] 7.9 P2-5：列表 API 对 `brand_id` 做合法品牌校验，未知品牌返回 422 而非 200 空列表。
-   [x] 7.10 P2-6：`user_intent_questions` 增加 `FOREIGN KEY(question_id, question_version) REFERENCES question_versions(question_id, version) ON DELETE RESTRICT`；直接 SQL 删除被引用的历史版本必须被拒；`stage_c_uiq_needs_review_on_new_version` 同时维护 `updated_at`。0001—0006 未改，0007 在本 Change 关闭前修正。
-   [x] 7.11 新增负向测试：部分 PATCH 保持未提交字段、已验证客群不降级、Intent 关联不清空/不重建、归档客群不阻止编辑、归档 Intent 保留历史、归档 Intent 拒绝 DELETE 映射、字段往返与 `code` 不可变、历史版本 stale 一致、非法品牌 422、复合 FK 删除拒绝、触发器 `updated_at`。
-   [x] 7.12 同步 `docs/schema-inventory.md`、`docs/product/06-openapi-v1.0.yaml` 与 OpenSpec design / spec delta；保留 ITERATION 0 全部记录。

> 6.2 仍保持未勾选：本轮为复核修复，最终放行仍待 ChatGPT 第二轮独立复核。
> 未进入 Stage D；未连接正式库 / Demo 库；未执行 git add / commit / push / reset。

## 8. ITERATION 2 — 第二轮独立复核定向修复（2026-11-09）

> 本节为 ChatGPT 第二轮独立只读复审（P1=0，P2×3，暂不批准关闭）之后的定向修复记录。
> 第 1—6 节（ITERATION 0）与第 7 节（ITERATION 1）**完整保留**；本节不重做架构、不改 0001—0006、不碰前端、不进入 Stage D。

-   [x] 8.1 P2-1：新增 `StageCPatch` 共享基类，用字段级 `field_validator(mode='before')` 明确拒绝集合字段的显式 `null`（422 且携带字段名）；DTO 与 Service 双层防护，绕过 DTO 直接调用也不得用 `or []` 隐式清空。
-   [x] 8.2 P2-1：统一语义——字段缺失保留原值、显式 `[]` / `{}` 是明确清空、不允许 null 的字段显式传 null 返回 422；覆盖 Audience 的 `scenarios` / `needs` / `pain_points` / `decision_factors` / `evidence_summary` 与 Intent 的 `audience_ids` / `context` / `success_criteria` / `source_snapshot`，创建与 PATCH 一致。
-   [x] 8.3 P2-2：两个列表路由的 `brand_id` 由 `str | None` 统一为 `BrandId | None`，运行时生成的 OpenAPI 参数携带与静态契约一致的 `BrandId` 枚举且保持可选；Service 的 `validate_brand()` 保留为纵深防御。
-   [x] 8.4 P2-2：新增运行时 Schema 测试，比对运行时 `brand_id` 枚举与静态 `components.schemas.BrandId`；新增静态契约测试，锁定两个 PATCH schema 的集合字段非 nullable、`code` 不可变、`additionalProperties=false`。
-   [x] 8.5 P2-3：空 PATCH（仅 `expected_version`，或仅 `expected_version` + `brand_id`）在事务内、`_scoped_brand()` 之后、任何写入之前返回 422；不调用 `update_with_version()`，不消耗 `row_version`、不改写 `updated_at`。
-   [x] 8.6 同步 `06-openapi-v1.0.yaml` 的 `AudienceUpdate` / `IntentUpdate` 描述，写明 null 规则与空 PATCH 规则；同步 OpenSpec design / spec delta。
-   [x] 8.7 新增 ITERATION 2 负向与对照测试：9 组显式 null 零写入、显式空集合清空、Service 层直调防护、创建期 null、空 PATCH 版本不变且后续合法更新可用、brand_id-only 空 PATCH、运行时/静态 BrandId schema 一致性。

> 6.2 仍保持未勾选：本轮完成后停止，等待 ChatGPT 集中复核决定是否正式关闭 Stage C。
> 未进入 Stage D；未连接正式库 / Demo 库；未执行 git add / commit / push / reset。

## 9. ITERATION 3 — 运行时 OpenAPI Schema 契约闭合（2026-11-09）

> 本节为 ChatGPT 第二轮复核后的追加发现（P2-4：运行时 Schema 仍声明 nullable）之定向修复。
> 第 1—6 / 7 / 8 节（ITERATION 0/1/2）**完整保留**。本轮只闭合文档契约，不改任何已验证的业务行为，不改迁移、历史数据、前端，不进入 Stage D。

-   [x] 9.1 诊断：`models.py` 中 PATCH 字段用 `T | None = None` 表达"可省略"，Pydantic 因此生成 `anyOf[T, null]` 与 `default: null`，与静态契约及 HTTP 实际拒绝 null 的行为不一致；字段级 validator 不改变 JSON Schema。
-   [x] 9.2 `StageCPatch.__get_pydantic_json_schema__()` 统一后处理：移除 `default: null` 注解；对除 `NULLABLE_FIELDS` 之外的属性把 `anyOf[T, null]` 折叠为纯 `T`，保留 `minLength` / `enum` / `items` 等全部约束。
-   [x] 9.3 九个集合字段改用 `PatchStringArray` / `PatchObject` 别名（`WithJsonSchema` 覆盖文档 Schema），`brand_id` 改用 `PatchBrandId`；运行时 Schema 只改文档，验证逻辑、validator、`exclude_unset` 全部不变。
-   [x] 9.4 两个列表路由的 `brand_id` 查询参数用 `Annotated[BrandId | None, WithJsonSchema(BRAND_ID_JSON_SCHEMA)]` 对齐静态 `$ref BrandId`；"可选"由 `required: false` 表达，不再用 null 分支。
-   [x] 9.5 静态契约中确为 `[string, "null"]` 的 5 个字段（`source_note` / `situation` / `category` / `description` / `source_type`）保持 nullable，运行时与静态一致。
-   [x] 9.6 新增运行时请求体 Schema 测试（不再只检查静态 YAML）：9 个集合字段 + PATCH `brand_id` 非 nullable、无 null 分支、无 `default: null`、枚举与静态一致；逐字段比对运行时与静态的 nullability 与具体类型；比对 PATCH 请求体 `$ref` 指向同名 schema；新增"Schema 与真实 HTTP 422 一致"的绑定测试。
-   [x] 9.7 同步 `06-openapi-v1.0.yaml` 的两个 Update 描述、OpenSpec design / spec delta；保留 ITERATION 0/1/2 全部记录。
-   [x] 9.8 澄清 Ruff 报告口径：给出含/不含 `api.py` 的精确命令与退出码；`api.py` 的 `TRY004` 属于既有 dirty worktree 内容（HEAD 版本无该代码），本轮未引入。

> 6.2 仍保持未勾选：完成后停止，等待 ChatGPT 最终只读独立复审决定是否批准 Stage C 正式关闭。
> 未进入 Stage D；未连接正式库 / Demo 库；未执行 git add / commit / push / reset。

## 10. ITERATION 4 — 列表查询参数契约闭合（2026-11-09）

> 本节为 ChatGPT 第三轮独立只读复审（P2-4 通过、P2-5 待修，`NOT APPROVED`）之后的定向修复。
> 第 1—6 / 7 / 8 / 9 节（ITERATION 0/1/2/3）**完整保留**。只改两个列表路由的参数 Schema 与一处注释，不动 Service、数据库、迁移、前端，不进入 Stage D。

-   [x] 10.1 P2-5：两个列表路由的 `limit` 改用 `Annotated[int, WithJsonSchema(LIMIT_JSON_SCHEMA)] = 50`，运行时 Schema 明确表达 `type: integer` / `minimum: 1` / `maximum: 200` / `default: 50`，与静态 `components/parameters/Limit` 一致；Service 的 `_limit()` 校验保留不变。
-   [x] 10.2 P2-5：`cursor` 改用 `Annotated[str | None, WithJsonSchema(CURSOR_JSON_SCHEMA)] = None`，运行时为纯非 nullable `string`、无 `anyOf` 的 null 分支、无 `default: null`，同时保留参数缺省（不传时 `None`）行为。
-   [x] 10.3 核验 `brand_id` 查询参数无残留 `default: null`，三个参数 `required: false` 与静态一致。
-   [x] 10.4 新增运行时查询参数测试：两个路由、三个参数逐一解析静态 `$ref` 并与运行时 Schema 逐键比对；固定 `limit` 范围/默认值、`cursor` 非 nullable、`brand_id` 枚举；并绑定真实端点行为（缺省合法、`limit` 越界 422、非法品牌 422）。
-   [x] 10.5 修正 `StageCPatch.__get_pydantic_json_schema__()` 注释：显式 `brand_id=null` 由 Service 的 scope guard 拒绝，不是"被忽略"。
-   [x] 10.6 同步 `06-openapi-v1.0.yaml` 说明、OpenSpec design / spec delta；提供真实测试命令与完整退出码，如实报告 `api.py` 既有 `TRY004`（含 api.py 的 Ruff 退出码为 1）。

> 6.2 仍保持未勾选：完成后停止，等待 ChatGPT 最终验收决定是否批准 Stage C 正式关闭。
> 未进入 Stage D；未连接正式库 / Demo 库；未执行 git add / commit / push / reset。

## 11. STAGE C 最终关闭记录（2026-11-10）

> 本节为 Stage C 正式关闭记录。第 1—6 / 7 / 8 / 9 / 10 节（ITERATION 0/1/2/3/4）**完整保留**，其中的历次复核状态与"未勾选"表述均为当时历史事实，不改写、不删除。

-   [x] 11.1 ChatGPT 已完成最终独立只读复审，Stage C 未发现阻塞缺陷。
-   [x] 11.2 负责人于 2026-11-10 正式批准 Stage C 关闭，并接受 `workbench/api.py:115` 的 Ruff `TRY004` 为既有独立存量技术债（后续单独跟踪，本任务不修复）。
-   [x] 11.3 独立验收执行证据（关闭前冻结工作树，Python 3.11.16）：
    -   报告：`.workbuddy/stage-c-independent-acceptance-report.md`
    -   证据日志（21 份）：`.workbuddy/stage-c-acceptance-evidence-20261110/`
    -   原始执行目录：`/tmp/stage-c-independent-acceptance-20261110/`
    -   冻结基线哈希清单（176 项）：`.workbuddy/stage-c-acceptance-sha256-manifest.txt`
-   [x] 11.4 最终验收结果：Stage C 定向 169 passed；Python 全量 1022 passed；独立二次复跑 1022 passed；Web 36 passed；Runtime Schema 20 passed；OpenSpec strict/all 14 passed；SHA-256 176/176 OK；真实库未触碰；验收前后工作区零漂移。
-   [x] 11.5 上述证据为**关闭前**冻结工作树的历史记录，不代表关闭后的新一轮测试；关闭动作本身修改了 tasks.md、台账并产生归档目录，旧 176 项 manifest 不再覆盖关闭后的工作树，且不得为通过校验而回滚关闭操作或覆盖历史证据。
-   [x] 11.6 本次正式关闭**不代表启动 Stage D**；Stage D 须另行提交设计、范围与授权。
