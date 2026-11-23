## Context and Current State

Stage B2 已归档：Schema 由 `workbench/migrations/versions/*.sql` 唯一定义，`MigrationRunner` 负责 init/baseline/apply/verify，`Store` 不再建表。Stage C 只在该边界上追加 `0007`，不引入第二套 DDL 来源。

已核对的实施事实：

1.  `questions` 主键为单列 `id`，`brand_id` 只是普通 FK；**没有** `UNIQUE(brand_id,id)`。因此 04 篇示例里指向 `questions(brand_id,id)` 的复合外键不可直接使用。
2.  `question_versions` 为复合主键 `(question_id, version)`，`Store.upsert_question()` 在问题内容变化时写入新版本行，是版本变更的可观测点。
3.  `Store.TABLES` 是 Store 读写 API 的允许表集合，不是 Schema 清单；新表通过独立 Repository 访问，避免扩大 Store 的通用写入面。
4.  `create_app()` 已注册 `ConflictError -> 409`、`ValueError -> 422`、`HTTPException(404)` 等处理，Stage C 复用它们，不新增异常体系。
5.  `docs/product/06-openapi-v1.0.yaml` 已有 10 条 Stage C 路由与 10 条路由与相关 Schema，状态均为 `proposed`；`tests/test_openapi_runtime_diff.py` 固定运行时 62 条 / 静态 93 条 / 差异 31 条。
6.  `tests/test_openapi_contract.py::PROPOSED_PATHS` 当前把 `/api/audiences`、`/api/intents` 列为"必须保持 proposed"，实现后必须同步该测试，而不是绕过它。

## Goals / Non-Goals

**Goals**：四张表的完整后端能力；版本化且可验证的 Intent-Question 映射；真实跨品牌约束；来源/证据状态分离；乐观锁 409；归档保留历史；API 与 OpenAPI 契约一致。

**Non-Goals**：OptimizationUnit；前端；自动从 Question 聚类生成已确认 Intent；LLM 推断用户属性；修改历史 Question / Observation / Discovery 冻结数据；权限系统。

## 数据模型决策

### 版本化映射与跨品牌约束

`user_intent_questions` 保留稳定 `question_id` 并新增 `question_version`（采纳 07 篇与 OpenAPI，不采纳 04 篇的旧示例）。因为 `questions` 缺少 `UNIQUE(brand_id,id)`，采用两级约束：

-   复合外键 `FOREIGN KEY(brand_id, intent_id) REFERENCES user_intents(brand_id,id)`（新表自带 `UNIQUE(brand_id,id)`，可安全启用）。
-   `BEFORE INSERT` / `BEFORE UPDATE` 触发器校验 `questions.id` 存在且 `questions.brand_id = NEW.brand_id`，并校验 `question_versions(question_id, version)` 存在。触发器在数据库层生效，绕过 Service 的直接 SQL 也无法写入跨品牌或不存在版本的映射。

`intent_audience_links` 两侧都指向新建表，直接使用复合外键 `(brand_id, intent_id)` 与 `(brand_id, audience_id)`，从结构上保证同品牌。

### Audience 来源与证据状态

`source_kind` 取 `interview / analytics / business_hypothesis / other`（06 篇）。新增 `evidence_status` 取 `hypothesis / verified`：

-   `business_hypothesis`、`other` 只能为 `hypothesis`；
-   `interview`、`analytics` 只有显式声明且提供 `source_note` 才能为 `verified`；
-   API DTO 输出 `is_verified` 与 `evidence_status`，不允许把 `source_kind=business_hypothesis` 的记录展示为已验证事实。

### 版本变更与 stale

在 `question_versions` 上建 `AFTER INSERT` 触发器：把同一 `question_id` 下 `question_version < NEW.version` 且 `mapping_status='active'` 的映射改为 `needs_review`。触发器**只**更新 `user_intent_questions.mapping_status`，不修改 `question_version`、不删除映射、不触碰 `discovery_*` / `jobs` / `observations`。Service 读取时另外计算 `stale = question_version < questions.version`，供 API 返回。

### 乐观锁与归档

两张主表都有 `row_version INTEGER NOT NULL DEFAULT 1`。更新使用 `UPDATE ... WHERE id=? AND row_version=? AND status!='archived'`；`rowcount == 0` 时区分"不存在 / 已归档 / 版本冲突"并抛出 `ConflictError`（409）或 422。归档为状态迁移（`status='archived'` + `archived_at`），不物理删除；归档实体的历史关联保持可读，但不能再被编辑或作为新映射目标。

### 服务层字段映射

| API（06 篇） | DB（04 篇） |
|---|---|
| `definition` | `description` |
| `scenarios` / `needs` / `pain_points` | `scenarios_json` / `needs_json` / `pain_points_json` |
| `role` | `relation_type` |
| `version` | `row_version` |
| `situation` | `situation`（保留，不推断为 `context_json`） |
| `question_coverage` | 由映射聚合并计算，不落库 |

映射只在 Service 边界发生，既有 `/api/questions` 等 API 的字段与行为不变。

## API 决策

实现 10 条已在静态契约中定义的路由，状态码沿用契约（POST 201、DELETE 204、PATCH 409）。列表返回 `PageAudience` / `PageIntent` 的 `{items, next_cursor, total}`。由于静态契约的列表操作声明了 `Limit` / `Cursor` 参数，实现接受 `limit` / `cursor` 查询参数并返回 `next_cursor`（无更多时为 `null`）。

## 迁移与测试策略

-   `0007` 为纯 DDL（CREATE TABLE / INDEX / TRIGGER），不改任何既有行，因此 `MUTATIONS` 不需要新声明；`_validate_before_commit()` 的新表完整行断言对空表成立。
-   所有新表与迁移测试只通过 `tests/db_fixture.py` 的临时库（内部走 `MigrationRunner.init` / `apply`），不连接 `data/` 下正式库或 Demo 库。
-   历史兼容测试：构造只到 0006 的临时库并写入既有 questions / observations，应用 0007 后逐项验证原记录与 Schema 其余部分不变。

## ITERATION 1：第一轮独立复核定向修复决策（2026-11-09）

以下决策只修正复核指出的数据完整性与 API 契约缺陷，不改变 ITERATION 0 的架构与路由集合。

**PATCH 是差量更新，不是全量覆盖。** `AudienceUpdate` / `IntentUpdate` 是独立 DTO（不再继承 Create），所有字段默认 `None`；API 层用 `model_dump(exclude_unset=True)` 只把请求体中真实出现的键交给 Service。Service 用该提交键集合构造写入列，同时把「当前行 + 提交值」合并后用于联动校验（例如 `source_kind` 与 `evidence_status` 的组合合法性），但**合并结果绝不整体写回**。这样未提交的 `evidence_status` 不会降级为 `hypothesis`，`status` 不会退回 `draft`，画像数组与 `audience_ids` 都不会被清空。`code` 是不可变业务编码，从 Update 契约移除，Pydantic `extra='forbid'` 与 Service 白名单双重明确拒绝；`brand_id` 保留为不可变更的 scope 断言。任何出现在 PATCH 白名单之外的键都返回 422，不静默忽略。

**关联是历史，只能差量增删。** `sync_audience_links(add_ids, remove_ids)` 取代全删重建：只 INSERT 真正新增的 audience，只 DELETE 明确解除且未归档的关联；已存在行的 `created_at` / `relevance` / `rationale` 完全不动。指向已归档 Audience 的既有链接作为历史证据保留，即使提交列表不含它也不删除；已归档 Audience 不得作为新关联目标。归档 Intent 冻结全部 Audience 链接与 Question 映射：若归档请求同时要求变更 `audience_ids`，明确拒绝（422）而不是默默丢弃；`unlink_question()` 对已归档 Intent 返回 422。

**字段读写闭环。** `priority`、`source_type`、`source_snapshot`、`context`、`success_criteria` 均由 Create 写入、GET 返回、PATCH 持久化；JSON 列在 Service 边界显式 `dumps` / `loads`。`code` 只在 Create 时可指定，之后不可变。Response DTO 与 `06-openapi-v1.0.yaml` 的 `Intent`、`IntentQuestionMapping` schema 一一对应。

**历史版本映射状态一致。** 绑定落后于当前版本的映射时，直接落 `mapping_status='needs_review'` 与 `review_required_at`，不等待下一次版本变更。`stale`、`needs_review`、`stale_count` 使用同一判定（`版本落后 OR needs_review`）。新增 Question Version 的触发器除状态与复核时间外，还维护 `updated_at`。

**列表 Brand Scope。** `list_audiences` / `list_intents` 在 `brand_id` 非空时调用 `Store.validate_brand()`，未知品牌抛 `ValueError` → HTTP 422，不再返回 200 空列表。

**版本身份的数据库级完整性。** `question_versions` 有 `PRIMARY KEY(question_id,version)`，因此可以给映射表加真正的复合外键 `FOREIGN KEY(question_id, question_version) REFERENCES question_versions(question_id, version) ON DELETE RESTRICT`。BEFORE INSERT/UPDATE 触发器只能阻止「写入不存在的版本」，无法阻止事后删除被引用的历史版本行；该外键补上此缺口。跨品牌仍由触发器负责，因为 `questions` 缺少 `UNIQUE(brand_id,id)`。0007 在本 Change 关闭前修正，0001—0006 字节不变（`tests/test_stage_c_migrations.py` 锁定 SHA-256）。

## ITERATION 2：第二轮独立复核定向修复决策（2026-11-09）

以下只修第二轮复核提出的三个 P2，不改表结构、不改 0001—0006、不碰前端。

**显式 null 不得隐式清空（P2-1）。** 静态契约中集合字段是纯 `array` / `object`，不含 `null`；DTO 里用 `T | None = None` 只是为了让字段可省略。若放任 `null` 进入 Service，`payload[key] or []` / `dumps(value or {})` 会把它变成空集合，静默删除所有未归档 Audience 关联或画像数据。新增 `StageCPatch` 基类，对九个集合字段注册 `field_validator(mode='before')`：显式 `null` 抛 `ValueError` → 422 且错误位置指向具体字段；字段缺失不触发（API 层 `exclude_unset=True`）；显式 `[]` / `{}` 正常通过并成为明确的清空操作。Service 层另加 `_reject_null_collections()`，保证绕过 DTO 的直接调用也 fail closed。创建与 PATCH 使用同一规则。

**运行时 BrandId 与静态契约对齐（P2-2）。** 两个列表路由原先声明 `brand_id: str | None`，运行时生成的 OpenAPI 是无约束字符串，与静态 `$ref BrandId` 不符。改为 `BrandId | None` 后，FastAPI 在参数校验层就以枚举拒绝非法品牌（仍为 422），运行时参数 schema 变为 `anyOf[BrandId enum, null]`。Service 的 `validate_brand()` 保留，防止非 HTTP 调用绕过。新增测试比对运行时枚举与静态 `components.schemas.BrandId`，并锁定 PATCH schema 的集合字段非 nullable。

**空 PATCH 不消耗版本（P2-3）。** 只提交 `expected_version`（或再加一个 `brand_id` scope 断言）时，`submitted` 为空。在事务内、`_scoped_brand()` 之后、调用 `update_with_version()` 之前直接抛 `ValueError` → 422，事务回滚；`row_version` 与 `updated_at` 均不变，客户端仍可用原版本发起合法更新。检查放在品牌校验之后，确保跨品牌 PATCH 仍返回原来的「不能更换所属品牌」原因。

## ITERATION 3：运行时 OpenAPI Schema 契约闭合（2026-11-09）

第二轮复核发现：静态契约、HTTP 行为、DTO validator 三者一致，但**运行时 `app.openapi()` 仍把 PATCH 字段描述成 nullable**。原因是 Pydantic 用 `T | None = None` 表达"可省略"，会生成 `anyOf[T, null]` 与 `default: null`；字段级 validator 只影响验证，不改变 JSON Schema。测试覆盖也存在盲区：静态测试查 YAML，运行时测试只查列表参数枚举，没有查 PATCH 请求体。

**只改文档生成，不改行为。** `StageCPatch.__get_pydantic_json_schema__()` 统一后处理：删除 `default: null` 注解；对非 `NULLABLE_FIELDS` 的属性把 `anyOf[T, null]` 折叠成纯 `T`（保留 `minLength` / `maxLength` / `enum` / `items` 等约束）。九个集合字段与 `brand_id` 另用 `WithJsonSchema` 覆盖（分别指向纯 array/object 与 `BRAND_ID_JSON_SCHEMA`）。验证逻辑、字段 validator、Service 双层防护、`model_dump(exclude_unset=True)` 完全不动，所以显式 null 仍 422、显式 `[]` / `{}` 仍清空、空 PATCH 仍拒绝。

**查询参数对齐。** 两个列表路由改用 `Annotated[BrandId | None, WithJsonSchema(BRAND_ID_JSON_SCHEMA)]`，运行时参数变成纯 `BrandId` 枚举。此前 ITERATION 2 的测试把"可选"错误地绑定到 null 分支，本轮修正：可选由 `required: false` 表达，静态 `$ref BrandId` 本就非 nullable。

**精确对应。** 静态契约里只有 `source_note`、`situation`、`category`、`description`、`source_type` 五个字段声明为 `[string, "null"]`；它们保留 nullable，其余运行时属性全部非 nullable。新增运行时请求体测试逐字段比对两份文档的 nullability 与具体类型，并用一条测试把 Schema 断言与真实 HTTP 422 绑定，防止"文档修好但端点又接受 null"或反向漂移。

## ITERATION 4：列表查询参数契约闭合（2026-11-09）

第三轮复核发现 ITERATION 3 只对齐了 `brand_id`，遗漏了两个列表接口另外两个查询参数：`limit: int = 50` 生成的运行时 Schema 没有 `minimum` / `maximum`，`cursor: str | None = None` 生成 `anyOf[string, null]`。Service 的 `_limit()` 与 `_offset()` 虽会校验，但不能替代运行时 OpenAPI 的约束声明。

**仍只改文档生成。** 与 ITERATION 3 同一手法：新增 `LIMIT_JSON_SCHEMA`（`integer` / `minimum=1` / `maximum=200` / `default=50`）与 `CURSOR_JSON_SCHEMA`（纯 `string`），两个列表路由分别用 `Annotated[int, WithJsonSchema(...)] = 50` 与 `Annotated[str | None, WithJsonSchema(...)] = None`。Python 类型与默认值不变，因此缺省行为、Service 校验、分页逻辑零变化。静态契约的 `Limit` / `Cursor` / `BrandId` 参数值未改，仅补充运行时对齐说明。

**逐参数闭合。** 新增测试对两个路由的三个参数逐一解析静态 `$ref` 并与运行时 Schema 逐键比对，固定 `limit` 的范围与默认值、`cursor` 非 nullable、`brand_id` 枚举且无 `default: null`，并把 Schema 约束与真实端点行为绑定（缺省合法、`limit` 越界 422、非法品牌 422）。另修正 ITERATION 3 一处注释：显式 `brand_id=null` 由 Service 的 `_scoped_brand()` 拒绝，并非被忽略。

## Risks

-   触发器参与结构指纹，新迁移会改变目标 Schema；需在测试中验证 `verify()` 仍通过。
-   静态契约从 93 条中把 10 条改为已实现，运行时差异计数由 31 变为 21；契约测试必须同步，否则回归失败。
-   `Store.TABLES` 不新增这四张表，避免通用 `store.list/insert` 绕过业务守卫；若其他模块需要访问，必须经 Repository。
-   `code` 不可变意味着误建编码只能新建实体并归档旧实体；当前没有编码改名接口。
-   归档 Audience 的既有链接被永久保留，只能通过归档整个 Intent 冻结，暂不提供单独解除历史链接的接口。
