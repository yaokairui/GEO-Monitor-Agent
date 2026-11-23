# stage-c-audience-intent-mapping Specification

## Purpose
定义 GEO 工作台中"目标客群（TargetAudience）—用户意图（UserIntent）—问题（Question）"的映射能力：用 0007 版本化迁移建立四张领域表，通过 Repository / Service 提供品牌归属、归档语义、乐观锁与版本化关联，并以 10 条 REST 路由及与静态 OpenAPI 一致的运行时契约对外暴露，使后续阶段能够基于真实的客群与意图构建优化目标。本能力仅覆盖数据与契约层，不包含前端页面、不进入 OptimizationUnit。

## Requirements

### Requirement: 领域表必须由 0007 版本化迁移创建

系统 MUST 通过 `MigrationRunner` 的 `0007` 迁移创建 `target_audiences`、`user_intents`、`intent_audience_links`、`user_intent_questions` 四张表及其索引、约束和触发器。系统 MUST NOT 改写 `0001`—`0006` 迁移文件，MUST NOT 由 `Store` / `Runtime` 隐式建表，MUST NOT 修改任何既有业务行。

#### Scenario: 新库初始化包含 Stage C 对象

-   **WHEN** 对临时数据库执行完整初始化
-   **THEN** 四张新表、其索引与触发器 MUST 存在
-   **AND** `schema_migrations` MUST 记录 0007 且 `verify()` 通过
-   **AND** `0001`—`0006` 文件内容与 checksum MUST 不变

#### Scenario: 既有 0006 库应用 0007

-   **WHEN** 对已含 questions / observations / Discovery 数据的 0006 库执行 `apply`
-   **THEN** 四张新表 MUST 为空
-   **AND** 所有既有业务记录 MUST 逐字段保持不变
-   **AND** `preflight` 与 `verify` MUST 仍然通过

### Requirement: TargetAudience 必须区分来源类型与证据状态

系统 MUST 为每条 Audience 保存 `source_kind`（`interview` / `analytics` / `business_hypothesis` / `other`）、`source_note` 与 `evidence_status`（`hypothesis` / `verified`）。`business_hypothesis` 与 `other` 来源 MUST NOT 被标记为 `verified`；业务假设 MUST NOT 在 API 响应中被展示为已验证用户事实。

#### Scenario: 运营假设创建客群

-   **WHEN** 以 `source_kind=business_hypothesis` 创建客群
-   **THEN** 记录的 `evidence_status` MUST 为 `hypothesis`
-   **AND** 响应 MUST 返回 `is_verified=false` 与明确的来源类型

#### Scenario: 试图把假设标记为已验证

-   **WHEN** 请求把 `business_hypothesis` 客群显式设为 `verified`
-   **THEN** 系统 MUST 拒绝请求并返回 4xx
-   **AND** 数据库 MUST NOT 产生该客群记录

### Requirement: UserIntent 必须独立于 Question

系统 MUST 把 `UserIntent` 保存为独立实体，具有自己的稳定 ID、品牌归属、状态与版本。系统 MUST NOT 把 `questions` 改名为意图表，MUST NOT 用 Intent 替代 Question，MUST NOT 修改现有 `/api/questions` 契约与行为。

#### Scenario: 创建意图后问题仍可独立使用

-   **WHEN** 创建一条 UserIntent 并关联既有 Question
-   **THEN** `questions` 表与 `/api/questions` 返回 MUST 与创建意图前一致
-   **AND** UserIntent MUST 拥有独立 `id` 且不以 Question 文本作为主键

### Requirement: Audience 与 Intent 的关联必须同品牌且可归档保留

`intent_audience_links` MUST 通过复合外键保证 `intent`、`audience` 与关联行属于同一品牌。归档 Audience / Intent MUST NOT 物理删除记录或历史关联，归档实体 MUST NOT 被再次编辑或作为新关联目标。

#### Scenario: 跨品牌关联被拒绝

-   **WHEN** 把品牌 A 的 Intent 关联到品牌 B 的 Audience
-   **THEN** 数据库与服务层 MUST 拒绝写入
-   **AND** 关联表 MUST 保持原状

#### Scenario: 归档后历史关联仍可读取

-   **WHEN** 归档一个已被 Intent 引用的 Audience
-   **THEN** 该 Audience 与既有 `intent_audience_links` 行 MUST 仍然存在
-   **AND** 后续针对该 Audience 的更新或新关联 MUST 被拒绝

### Requirement: Intent-Question 映射必须绑定真实存在的 Question Version

`user_intent_questions` MUST 同时保存稳定 `question_id` 与 `question_version`。写入时系统 MUST 验证 Question 存在、与映射的品牌一致、且 `question_versions(question_id, version)` 中确实存在该版本。该约束 MUST 在数据库层生效，不能只依赖服务层检查。

#### Scenario: 绑定不存在的版本

-   **WHEN** 以 `question_version=99` 且 `question_versions` 无该行创建映射
-   **THEN** 系统 MUST 拒绝写入
-   **AND** 映射表 MUST 保持原状

#### Scenario: 直接 SQL 绕过服务层写入跨品牌映射

-   **WHEN** 绕过 Service 直接 INSERT 一个 `brand_id` 与目标 Question 品牌不一致的映射
-   **THEN** SQLite 触发器 MUST 中止该写入

### Requirement: Question Version 更新必须触发覆盖复核而不是自动改版

当 `question_versions` 新增更高版本时，系统 MUST 把该 Question 下版本落后且仍为 `active` 的映射标记为 `needs_review`，并允许 API 计算 `stale`。系统 MUST NOT 自动提高映射的 `question_version`，MUST NOT 删除映射，MUST NOT 修改 Discovery 冻结数据、jobs 或 observations。

#### Scenario: 问题内容更新产生新版本

-   **WHEN** 通过 `Store.upsert_question()` 使某 Question 的版本从 1 变为 2
-   **THEN** 指向版本 1 的 `active` 映射 MUST 变为 `needs_review`
-   **AND** 映射的 `question_version` MUST 仍为 1
-   **AND** API 的覆盖信息 MUST 报告 `stale=true`
-   **AND** Discovery / Observation / Job 记录 MUST 保持不变

### Requirement: 实体更新必须使用乐观锁并在冲突时返回 409

Audience 与 Intent MUST 具有 `row_version`。所有更新 MUST 携带 `expected_version`，并以 `WHERE id=? AND row_version=?` 条件更新；版本不匹配 MUST 返回 HTTP 409，且 MUST NOT 修改任何行。

#### Scenario: 两个并发更新使用同一期望版本

-   **WHEN** 两个请求都以 `expected_version=1` 更新同一实体
-   **THEN** 第一个 MUST 成功且版本变为 2
-   **AND** 第二个 MUST 返回 409
-   **AND** 最终内容 MUST 等于第一个请求写入的内容

### Requirement: Stage C API 必须与 OpenAPI 契约一致且保持既有 API 不变

系统 MUST 实现 `/api/audiences`、`/api/intents` 及其详情、更新、映射新增与解除共 10 条路由，字段按第 06 篇 DTO，服务层显式映射到第 04 篇数据库列名。这些路由在 `06-openapi-v1.0.yaml` 中 MUST 标记为 `existing-local-worktree`；静态与运行时路由差异计数 MUST 由契约测试固定。既有业务 API 的请求与响应 MUST 不变。

#### Scenario: 契约测试核对已实现状态

-   **WHEN** 运行 `tests/test_openapi_contract.py` 与 `tests/test_openapi_runtime_diff.py`
-   **THEN** 10 条 Stage C 路由 MUST 全部被识别为已实现
-   **AND** 静态契约中不存在未登记的运行时路由
-   **AND** 差异计数 MUST 等于已复核的新基线

#### Scenario: 解除映射不删除历史

-   **WHEN** 对某 Intent 调用 `DELETE /api/intents/{id}/questions/{question_id}`
-   **THEN** 只删除该映射行并返回 204
-   **AND** `questions`、`question_versions`、`observations`、`evidence` 记录 MUST 全部保留

### Requirement: 所有 Stage C 测试必须使用临时数据库

数据库、业务守卫、API 契约、并发、跨品牌与历史兼容测试 MUST 只使用 `tmp_path` 下的临时数据库。测试 MUST NOT 连接、读取或迁移 `data/workbench/geo.db` 与 `data/workbench-demo/geo.db`。

#### Scenario: 回归执行不触碰真实库

-   **WHEN** 运行全部 Stage C 测试
-   **THEN** 正式库与 Demo 库的文件元数据 MUST 与执行前一致
-   **AND** 测试 MUST NOT 创建或改写 `data/` 下任何文件

### Requirement: 更新接口必须是真正的部分 PATCH

Audience 与 Intent 的更新 MUST 使用独立的 PATCH 契约，且只把请求体中显式出现的字段写入数据库。系统 MUST NOT 用 Create 契约的默认值覆盖未提交字段：未提交 `evidence_status` 时 MUST NOT 把已验证事实降级为假设，未提交 `status` 时 MUST NOT 退回 `draft`，未提交画像数组时 MUST NOT 清空，未提交 `audience_ids` 时 MUST NOT 清空或重建关联。系统 MUST 保留 `expected_version` 乐观锁。`code` MUST 为不可变字段；提交 `code` 或任何未登记字段 MUST 被明确拒绝，MUST NOT 被静默忽略。`brand_id` 只能作为不可变更的 scope 断言。

#### Scenario: 只改名字的部分更新

-   **WHEN** 对一条 `evidence_status=verified`、`status=active` 且画像数组非空的客群仅提交 `name` 与 `expected_version`
-   **THEN** 只有 `name`、`updated_at`、`version` MUST 改变
-   **AND** `evidence_status`、`is_verified`、`status`、全部画像数组、`source_note` 与 `code` MUST 保持原值

#### Scenario: 提交不可变字段

-   **WHEN** PATCH 请求提交 `code` 或试图把 `brand_id` 改成另一个品牌
-   **THEN** 系统 MUST 返回 4xx 且不写入任何行
-   **AND** 拒绝原因 MUST 明确指出不可变字段或品牌不可更换

### Requirement: Audience 关联必须差量增删并冻结归档历史

`intent_audience_links` 的更新 MUST 只新增真正新增的关联、只删除明确要求解除且未归档的关联；既有行的 `created_at`、`relevance`、`rationale` MUST NOT 因无关字段更新而丢失。指向已归档 Audience 的既有链接 MUST 作为历史保留，已归档 Audience MUST NOT 成为新关联目标。归档 Intent MUST NOT 删除任何历史 Audience 关联或 Question 映射；归档请求同时要求变更关联 MUST 被明确拒绝；对已归档 Intent 的解除映射请求 MUST 被拒绝。

#### Scenario: 更新无关字段不重建关联

-   **WHEN** 对一条已带有人工标注 `relevance` / `rationale` / `created_at` 的关联，仅更新 Intent 的名字与优先级
-   **THEN** 该关联行的三个元数据字段 MUST 逐字节不变
-   **AND** `audience_ids` MUST 保持不变

#### Scenario: 归档客群与归档意图的历史保护

-   **WHEN** 归档一个已被 Intent 引用的 Audience，随后编辑该 Intent 的普通字段
-   **THEN** 编辑 MUST 成功且历史关联 MUST 仍然存在
-   **AND** 归档该 Intent MUST 保留全部 Audience 关联与 Question 映射
-   **AND** 对已归档 Intent 调用 `DELETE /api/intents/{id}/questions/{question_id}` MUST 返回 4xx 且映射仍在

### Requirement: UserIntent 契约字段必须读写闭环

`priority`、`source_type`、`source_snapshot`、`context`、`success_criteria` MUST 在创建时持久化、在 GET 响应中完整返回、在 PATCH 提交时真正更新。`code` MUST 在创建时可指定但之后不可变。Response DTO MUST 与 `06-openapi-v1.0.yaml` 中 `Intent` 与 `IntentQuestionMapping` schema 的字段一致。

#### Scenario: 字段创建与读取往返

-   **WHEN** 创建一条带全部六个字段的 Intent 并读取详情
-   **THEN** GET 响应 MUST 返回与提交值一致的 `priority`、`source_type`、`source_snapshot`、`context`、`success_criteria` 与 `code`

#### Scenario: 可写字段被持久化

-   **WHEN** PATCH 提交上述五个可写字段的新值并再次读取
-   **THEN** GET 响应 MUST 等于 PATCH 响应且五个字段 MUST 全部为新值
-   **AND** `code` MUST 保持创建时的值

### Requirement: 历史 Question Version 映射的状态必须一致

`link_question()` 绑定落后于当前版本的映射时 MUST 直接写入 `mapping_status=needs_review` 与 `review_required_at`。`stale` 判定与 `mapping_status`、`needs_review`、`stale_count` 统计 MUST 使用同一口径。新增 Question Version 的触发器 MUST 同时维护映射行的 `updated_at`。列表接口对非空 `brand_id` MUST 校验品牌合法性，未知品牌 MUST 返回 4xx 而不是空列表。

#### Scenario: 直接绑定历史版本

-   **WHEN** 某 Question 已升级到版本 2，再把它绑定到版本 1
-   **THEN** 映射 MUST 立即为 `needs_review` 且 `review_required_at` 非空
-   **AND** `stale=true`，`needs_review` 与 `stale_count` MUST 同为 1

#### Scenario: 版本变更维护更新时间

-   **WHEN** `Store.upsert_question()` 产生新版本并触发 `needs_review` 状态变更
-   **THEN** 映射行的 `updated_at` MUST 被更新且与 `review_required_at` 一致

#### Scenario: 非法品牌列表查询

-   **WHEN** 以未知 `brand_id` 请求 `/api/audiences` 或 `/api/intents` 列表
-   **THEN** 响应 MUST 为 422
-   **AND** 数据库 MUST NOT 产生任何写入

### Requirement: 被引用的 Question Version 必须不可删除

`user_intent_questions` MUST 通过 `FOREIGN KEY(question_id, question_version) REFERENCES question_versions(question_id, version) ON DELETE RESTRICT` 保护版本身份，使删除被映射引用的历史版本行在数据库层被拒绝。该约束 MUST NOT 改写 `0001`—`0006` 迁移文件。

#### Scenario: 直接 SQL 删除被引用的历史版本

-   **WHEN** 绕过 Service 直接对 `question_versions` 执行删除被映射引用行的 SQL
-   **THEN** SQLite MUST 抛出外键完整性错误
-   **AND** 该 `question_versions` 行 MUST 仍然存在

### Requirement: 集合字段的显式 null MUST NOT 隐式清空数据

Audience 与 Intent 的 PATCH 契约中，声明为 `array` / `object` 的字段 MUST NOT 接受显式 `null`；此类请求 MUST 返回 422 且指出具体字段，数据库 MUST 保持零写入。字段缺失 MUST 保留原值，显式空数组 MUST 清空数组，显式空对象 MUST 清空对象。该规则 MUST 同时适用于创建与 PATCH，且在绕过 HTTP DTO 直接调用 Service 时 MUST 仍然生效。

#### Scenario: audience_ids 显式传 null

-   **WHEN** PATCH 提交 `{"audience_ids": null, "expected_version": 1}`
-   **THEN** 响应 MUST 为 422 且 `detail` 指明 `audience_ids`
-   **AND** 所有未归档 Audience 关联 MUST 仍然存在
-   **AND** `row_version` MUST NOT 被消耗

#### Scenario: 显式空集合是明确清空

-   **WHEN** PATCH 提交 `scenarios=[]` 或 `evidence_summary={}`
-   **THEN** 对应字段 MUST 被清空
-   **AND** 未提交的其他集合字段 MUST 保持原值

### Requirement: 列表接口的运行时品牌 Schema MUST 与静态契约一致

`/api/audiences` 与 `/api/intents` 列表路由的 `brand_id` 查询参数 MUST 使用 `BrandId` 枚举类型，使运行时生成的 OpenAPI 参数 schema 与静态契约的 `BrandId` 枚举一致且保持可选。非法品牌 MUST 返回 422；Service 层 MUST 独立保留品牌校验。

#### Scenario: 运行时与静态枚举比对

-   **WHEN** 生成运行时 OpenAPI 并读取静态 `components.schemas.BrandId`
-   **THEN** 两个列表路由的 `brand_id` 参数 MUST 声明同一组品牌枚举且 `required=false`
-   **AND** 以未知品牌请求列表 MUST 返回 422

### Requirement: 空 PATCH MUST NOT 消耗乐观锁版本

只提交 `expected_version`（或仅附加 `brand_id` scope 断言）而未提交任何实际更新字段的 PATCH MUST 被拒绝并返回 422。系统 MUST NOT 调用条件更新，MUST NOT 改写 `updated_at` 或增加 `row_version`，客户端 MUST 仍能使用原版本发起后续合法更新。

#### Scenario: 只提交期望版本

-   **WHEN** PATCH 请求体只有 `expected_version`
-   **THEN** 响应 MUST 为 422 且说明未提交待更新字段
-   **AND** 实体的 `version` 与 `updated_at` MUST 与请求前完全一致
-   **AND** 随后以同一 `expected_version` 提交一个真实字段 MUST 成功且版本加一

### Requirement: 运行时生成的 OpenAPI MUST 如实描述 PATCH 的非 nullable 契约

系统 MUST 保证 `app.openapi()` 生成的 `AudienceUpdate` / `IntentUpdate` 请求体 Schema 与 `06-openapi-v1.0.yaml` 逐字段一致：九个集合字段、PATCH `brand_id` 以及所有静态契约声明为非 nullable 的属性 MUST 使用纯类型，MUST NOT 出现 `null` 分支或 `default: null`；只有静态契约声明为 `[string, "null"]` 的五个字段 MAY 保持 nullable。两个列表路由的 `brand_id` 查询参数 MUST 为纯 `BrandId` 枚举且 `required=false`。运行时 Schema 的修正 MUST NOT 改变已验证的 null 拒绝、空集合清空、品牌校验与空 PATCH 行为。

#### Scenario: 运行时请求体 Schema 与静态契约比对

-   **WHEN** 生成运行时 OpenAPI 并读取静态 `AudienceUpdate` / `IntentUpdate`
-   **THEN** 两份文档的属性集合、每个属性的 nullability 与具体类型 MUST 一致
-   **AND** 九个集合字段与 `brand_id` 运行时 MUST 为纯 array / object / string，无 null 分支、无 `default: null`
-   **AND** `$ref` 解析后的 `BrandId` 枚举 MUST 与运行时枚举一致

#### Scenario: 文档与端点行为绑定

-   **WHEN** 运行时 Schema 声明某字段非 nullable，且客户端对该字段显式提交 `null`
-   **THEN** 端点 MUST 返回 422
-   **AND** 存储值 MUST 保持不变，不被隐式清空

#### Scenario: 查询参数的 optional 语义

-   **WHEN** 检查两个列表路由运行时生成的 `brand_id` 参数
-   **THEN** 参数 MUST 为 `BrandId` 枚举、`required=false`，且 MUST NOT 含 null 分支
-   **AND** 省略该参数 MUST 合法，未知品牌 MUST 返回 422

### Requirement: 两个列表路由的全部查询参数 MUST 与静态契约一致

`/api/audiences` 与 `/api/intents` 的三个查询参数 MUST 分别解析到静态 `components/parameters/BrandId`、`Limit`、`Cursor`，且运行时 Schema MUST 与静态目标逐键一致：`limit` MUST 声明 `type=integer`、`minimum=1`、`maximum=200`、`default=50`；`cursor` MUST 为纯非 nullable `string`，MUST NOT 含 null 分支或 `default: null`；`brand_id` MUST 为非 nullable `BrandId` 枚举且 MUST NOT 残留 `default: null`。三者 MUST 均为 `required=false`，省略时 MUST 使用各自默认值。该对齐 MUST NOT 改变 Service 的范围校验、分页逻辑或参数缺省行为。

#### Scenario: 三个参数逐项比对

-   **WHEN** 生成运行时 OpenAPI 并解析静态参数 `$ref`
-   **THEN** 两个路由 MUST 声明同一组三个参数，顺序与名称一致
-   **AND** 每个参数的 `in`、`required` 与 Schema 的每一个键 MUST 与静态目标相等
-   **AND** `limit` MUST 含 1 / 200 的上下界与默认值 50，`cursor` MUST 非 nullable，`brand_id` MUST 无 `default: null`

#### Scenario: 查询参数 Schema 与端点行为绑定

-   **WHEN** 省略全部可选参数，或提交 `limit=1`、`cursor=0`
-   **THEN** 端点 MUST 返回 200
-   **AND** 提交 `limit=0`、`limit=201` 或未知 `brand_id` MUST 返回 422
