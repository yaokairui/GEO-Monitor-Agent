# Workbench Schema Inventory（Stage B2 盘点）

本文件是 Stage B2 开始时的只读盘点结论。数据来自仓库内真实 DDL（迁移文件 `0002`–`0006`）在内存库中重放后的结构，以及全仓 `Store(` / `Runtime(` / SQLite 连接搜索结果。**没有连接任何正式库或 Demo 库。**

Dump 时间：2026-11-05。

## 1. 受管对象清单

共 27 张表（含 `schema_migrations`），4 个显式索引、9 个触发器，无视图。

| 表 | 列数 | 主键 | 外键 | 显式索引 | 触发器 |
|---|---|---|---|---|---|
| `asset_candidates` | 13 | id | 2 | 0 | 0 |
| `assets` | 9 | id | 1 | 0 | 0 |
| `batches` | 19 | id | 0 | 1 | 0 |
| `brands` | 3 | id | 0 | 0 | 0 |
| `diagnoses` | 16 | id | 2 | 0 | 0 |
| `discovery_slot_attempts` | 15 | id | 3 | 1 | 2 |
| `discovery_slots` | 14 | id | 1 | 1 | 4 |
| `discovery_windows` | 17 | id | 2 | 1 | 3 |
| `evidence` | 11 | id | 2 | 0 | 0 |
| `executions` | 9 | id | 2 | 0 | 0 |
| `fact_candidates` | 15 | id | 2 | 0 | 0 |
| `facts` | 10 | id | 1 | 0 | 0 |
| `import_quarantine` | 7 | id | 0 | 0 | 0 |
| `jobs` | 16 | id | 3 | 0 | 0 |
| `material_imports` | 6 | id | 1 | 0 | 0 |
| `observations` | 23 | id | 4 | 0 | 0 |
| `question_versions` | 4 | question_id, version | 1 | 0 | 0 |
| `questions` | 15 | id | 1 | 0 | 0 |
| `retests` | 8 | id | 4 | 0 | 0 |
| `runtime_state` | 2 | key | 0 | 0 | 0 |
| `schema_migrations` | 5 | version | 0 | 0 | 0 |
| `strategy_ideas` | 16 | id | 2 | 0 | 0 |
| `strategy_runs` | 12 | id | 1 | 0 | 0 |
| `sync_attempts` | 6 | id | 1 | 0 | 0 |
| `task_events` | 7 | id | 1 | 0 | 0 |
| `tasks` | 15 | id | 2 | 0 | 0 |
| `website_scans` | 11 | id | 1 | 0 | 0 |

显式索引：`one_active_batch`（batches 唯一部分索引）、`discovery_windows_due`、`discovery_slots_window`、`discovery_attempts_slot`。

触发器（9 个，全部属于 Discovery 冻结身份保护）：`discovery_window_identity_update`、`discovery_slot_identity_update`、`discovery_window_closed_update`、`discovery_window_closed_delete`、`discovery_slot_closed_insert`、`discovery_slot_closed_update`、`discovery_slot_closed_delete`、`discovery_attempt_identity_insert`、`discovery_attempt_identity_update`。

唯一约束、CHECK 约束（`discovery_windows` 的 status/时间/闭合条件、`discovery_slot_attempts` 的 job/observation 二选一）由表定义承载，全部参与结构指纹比对。

## 2. 分类与保护策略

| 分类 | 表 | 主键形态 | 保护策略 |
|---|---|---|---|
| 业务数据 | brands, questions, batches, jobs, observations, evidence, diagnoses, tasks, task_events, executions, retests, facts, fact_candidates, assets, import_quarantine, sync_attempts, strategy_runs, strategy_ideas, material_imports, asset_candidates, website_scans | 单列 `id` | 全记录内容摘要，按 `id` 识别；除声明范围外不得变化 |
| 业务数据（题集版本） | question_versions | 复合主键 `(question_id, version)` | 全记录内容摘要，按复合主键识别 |
| Discovery 数据 | discovery_windows, discovery_slots, discovery_slot_attempts | 单列 `id` | 全记录内容摘要 + 既有不可变触发器 |
| 运行状态 | runtime_state | 非 `id` 主键 `key` | 全记录内容摘要，按 `key` 识别 |
| 迁移元数据 | schema_migrations | `version` | 不参与业务内容保护，由迁移器独占写入；`verify` / `preflight` / `baseline` 另按独立精确结构 manifest 校验（`version` 必须是唯一主键，不接受复合主键或额外索引） |

无主键表：当前没有。保护逻辑已实现多集摘要（按稳定排序的全行摘要比对），一旦未来出现无主键表，任何内容变化都会被拒绝。

## 3. 应用 / 测试入口清单

生产入口（`scripts/workbench.py`）：

| 入口 | 是否构造 Store/Runtime | preflight |
|---|---|---|
| `serve` | 是 | 是（构造前） |
| `worker` | 是 | 是（构造前） |
| `import` | 是（仅 Store） | 是（构造前） |
| `status` | 是 | 是（构造前） |
| `backup` / `restore` | 否（直接 SQLite） | `restore` 要求副本通过 `verify` |

测试入口：`tests/` 下 14 个文件曾直接 `Store(tmp_path / ...)` 依赖隐式建库，已全部改为 `tests/db_fixture.py::make_store`（内部走 `MigrationRunner.init`）。

## 4. 历史 Schema profile 证据

历史 profile **不是手写 DDL**，而是把迁移文件在内存库中按版本重放后得到的结构；因此 profile 与迁移定义不会漂移。

| 版本点 | 结构特征 | 证据 |
|---|---|---|
| 1 | 只有 `schema_migrations` | `0001` 文件 |
| 2 | 全部业务表、索引、触发器；`questions` 无 `is_mock`；无 `runtime_state` | `0002` 文件 |
| 3 | 追加 `questions.is_mock`（ALTER 追加到列尾） | `0003` 文件 |
| 4 | 追加 `runtime_state` | `0004` 文件 |
| 5 / 6 | 结构同 4，仅数据迁移 | `0005` / `0006` 文件 |

旧版 `Store.SCHEMA` 创建的库，其结构等价于版本 4（`is_mock` 内联在 `questions` 定义中，列顺序不同，其余一致）。结构指纹**不比较列顺序**，因此这类库可被识别为 `recognized_legacy` 并认领到版本 4，随后由 `0005` / `0006` 完成数据补齐。

**没有证据支持的历史形态不登记。** 特别是早于 Discovery 三张表存在的旧库（`git show HEAD:workbench/store.py` 中的 DDL 就没有这三张表），无法匹配任何已登记 profile，`inspect` 会列出缺失对象并拒绝自动认领，必须走单独批准的迁移方案。

## 5. 与既有 change 的边界

`openspec/changes/stage-b-contract-migration-baseline/` 只覆盖"契约冻结、测试基线、迁移基础设施"，其任务已全部完成并保留原样。本 change 在其之上补齐 Schema 治理：迁移来源统一、数据库分类与认领、完整结构验证、全记录保护、Store/Runtime 解耦、启动 preflight、环境隔离。两者不重叠、不互相改写。

## 6. Stage C 增量（0007，2026-11-06）

以上第 1—5 节是 Stage B2 归档时的只读盘点结论，**保留原样**。以下是 Stage C 追加的结构差异，不改写历史盘点数据。

`0007_stage_c_audience_intent_mapping.sql` 为纯 DDL，新增 4 张表（31 张表）、4 个显式索引、3 个触发器；`0001`—`0006` 文件字节不变（`tests/test_stage_c_migrations.py` 锁定其 SHA-256）。表数由 27 增至 31，显式索引由 4 增至 8，触发器由 9 增至 12。

| 表 | 主键 | 关键列 | 外键 | 显式索引 | 触发器 |
|---|---|---|---|---|---|
| `target_audiences` | id | `brand_id`、`code`、`source_kind`、`source_note`、`evidence_status`、`status`、`archived_at`、`row_version` | brands | `stage_c_audiences_brand_status` | 0 |
| `user_intents` | id | `brand_id`、`code`、`category`、`user_job`、`desired_outcome`、`status`、`row_version` | brands | `stage_c_intents_brand_status` | 0 |
| `intent_audience_links` | (intent_id, audience_id) | `brand_id`、`relevance` | 2 个复合 FK 指向新建表的 `(brand_id,id)` | `stage_c_ial_brand_audience` | 0 |
| `user_intent_questions` | (intent_id, question_id) | `brand_id`、`question_version`、`relation_type`、`mapping_status`、`review_required_at` | 2 个复合 FK：`user_intents(brand_id,id)` 与 `question_versions(question_id,version)`，均 `ON DELETE RESTRICT` | `stage_c_uiq_brand_question` | 2 |

另有 1 个触发器挂在既有 `question_versions` 表上：`stage_c_uiq_needs_review_on_new_version`。因此 `question_versions` 的触发器数由 0 变为 1；该表结构与列不变。

**为什么不把复合外键指向 `questions`**：`questions` 只有 `PRIMARY KEY(id)`，没有 `UNIQUE(brand_id,id)`（第 1 节表格中主键为 `id`）。文档第 04 篇 12.1 的示例注释也要求先验证该唯一键。因此映射表的跨品牌与版本存在性由 `stage_c_uiq_insert_guard` / `stage_c_uiq_update_guard` 两个 `BEFORE` 触发器在数据库层实施，并由 `tests/test_stage_c_migrations.py` 用直接 SQL 绕过服务层验证。

**版本身份的复合外键（ITERATION 1 补强）**：`question_versions` 本身有 `PRIMARY KEY(question_id,version)`，因此 `user_intent_questions` 额外增加 `FOREIGN KEY(question_id, question_version) REFERENCES question_versions(question_id, version) ON DELETE RESTRICT`。触发器只能阻止"写入不存在的版本"，无法阻止"事后删除被引用的历史版本行"；该外键补上这个缺口，`tests/test_stage_c_audience_intents.py` 用直接 SQL `DELETE` 验证被拒。同时 `stage_c_uiq_needs_review_on_new_version` 现在会维护 `updated_at`，避免状态变更却没有更新时间。

**Stage C 表不在 `Store.TABLES` 中**：它们只经 `workbench/audience_intent_repository.py` 访问，避免通用 `store.insert` / `store.list` 绕过品牌与证据守卫。`Store` 与 `Runtime` 仍不创建任何 DDL。
