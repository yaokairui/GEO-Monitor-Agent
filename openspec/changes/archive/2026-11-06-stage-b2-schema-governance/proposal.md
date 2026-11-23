## Why

Stage B 已交付 SQLite Migration Runner 的基础设施，但数据库 Schema
的实际创建、历史兼容修正和部分初始化仍由应用构造过程隐式执行。迁移版本记录因此不能单独证明数据库已经达到应用所需的完整
Schema 基线。

当前实现存在明确的职责分裂：

-   `workbench/migrations/versions/0001_add_schema_migrations.sql`
    只创建迁移版本表。
-   `workbench/store.py` 的 `SCHEMA` 仍创建主要业务表、Discovery
    表、索引和触发器。
-   `Store.__init__()` 在构造时创建目录、执行 Schema DDL、按需增加
    `questions.is_mock`、回填该字段、更新部分 Diagnosis
    状态并插入默认品牌。
-   `Store.connect()` 每次连接都会执行 `PRAGMA journal_mode=WAL`。
-   `Runtime.__init__()` 还会创建 `runtime_state` 表。
-   `serve`、`worker`、`import`、`status` 等应用入口会构造
    `Store`，因此都可能间接触发 Schema 或数据库初始化写入。

迁移器本身也尚未成为完整的数据库治理边界：

-   `DEFAULT_IDENTITY_TABLES` 只覆盖部分表。
-   `_identity_snapshot()` 假定表有单列
    `id`，且对不存在的表直接跳过；它无法正确覆盖 `question_versions`
    的复合主键或 `runtime_state` 的 `key` 主键。
-   保护摘要主要验证记录数量和 ID 集合，不能发现保留 ID
    但修改业务字段内容的迁移。
-   `_describe_schema()`
    记录了部分结构信息，但没有完整验证索引定义、外键细节、约束和触发器定义。
-   `verify()` 没有证明所有预期迁移均已应用，也没有证明全部业务 Schema
    对象存在。
-   `apply()` 的 `_bootstrap()` 会在没有版本表的数据库中隐式创建
    `schema_migrations`，无法可靠区分新库与尚未认领的历史库。

因此，需要在 Stage C 新业务表开发前完成数据库版本治理：让 Schema
有唯一、可追溯的迁移来源；让新库初始化、历史库认领、增量迁移和应用启动检查成为不同且明确的操作；并在默认情况下保护全部既有业务数据内容。

## What Changes

-   将完整 Workbench Schema
    纳入有序、不可原位修改的迁移体系。迁移基线必须以当前真实 DDL
    为依据，包含现有业务表、`question_versions`、Discovery
    表及其索引/触发器，并将 `runtime_state` 纳入受管 Schema。
-   保留现有
    `0001_add_schema_migrations.sql`，不重写已发布迁移。后续迁移版本及历史
    Schema profile 必须先根据仓库真实定义和可验证历史证据确定，不预设
    Discovery 表属于某个未经证实的独立版本。
-   新增只读数据库识别能力，区分新建/空库、已版本化数据库、与已登记
    Schema profile 完全匹配的历史数据库，以及未知/部分/漂移数据库。
-   新增显式初始化与历史库认领流程：新库只能通过显式初始化创建；历史库只能在精确匹配已登记
    profile、完成备份和验证后显式 baseline/adopt；未知数据库 fail
    closed。
-   强化 Schema 验证，检查完整对象集合和对象定义；`verify`
    必须证明数据库达到当前迁移目标，而不只是迁移版本表本身可读。
-   将迁移前后数据保护从主键摘要升级为全表、全记录内容摘要。支持复合主键、非
    `id`
    主键及无主键表；迁移如确需改变数据，必须逐版本声明允许的表、字段、记录范围和验证条件。
-   将默认品牌初始化、`questions.is_mock` 历史补齐/回填、旧 Diagnosis
    状态调整等现有隐式数据写入迁移到明确、可审计的初始化或版本化数据迁移中。
-   移除 `Store` 和 `Runtime` 构造时的 Schema
    创建/升级行为；数据库不存在或未达到版本要求时明确拒绝，不得自动创建文件或补表。
-   为所有打开业务数据库的应用入口增加只读 preflight。应用启动不得自动
    apply；preflight 不得创建目录/数据库、设置 WAL 或写入
    `runtime_state`。
-   统一数据库环境身份校验。正式、Demo
    和测试数据库必须分别识别；自定义路径不能绕过环境标记和保护规则。
-   更新迁移操作手册和临时数据库测试。所有自动化测试只使用临时数据库；本
    Change 不连接正式库或 Demo 库，不执行真实数据库迁移。

## Capabilities

### New Capabilities

-   `stage-b2-schema-governance`: 规定 SQLite Schema
    的唯一迁移来源、数据库分类与认领、完整结构验证、全记录数据保护、显式迁移边界及应用只读
    preflight。

### Modified Capabilities

无。该 Change 在 Stage B 已有迁移基础设施上补齐治理能力，不改变
Discovery 指标、Task 状态机或 Stage C 领域模型。

## Impact

预期影响：

-   `workbench/migrations/runner.py`
-   `workbench/migrations/versions/`
-   `workbench/store.py`
-   `workbench/runtime.py`
-   `scripts/workbench.py`
-   `tests/test_workbench_migrations.py`
-   `tests/test_workbench_store.py`
-   `tests/test_workbench_operations.py`
-   其他直接构造 `Store` 的测试工厂/fixture（以全仓搜索结果为准）
-   `docs/migration-runbook.md`
-   `openspec/changes/stage-b2-schema-governance/`

非目标：

-   不新增 Audience、Intent、OptimizationUnit 或其他 Stage C/D 业务表。
-   不修改 Discovery Registry、指标计算、冻结快照、Task/Retest
    业务语义或 API 路由。
-   不重写历史 Observation、Evidence、Task 或 Discovery lineage。
-   不连接或检查正式数据库、Demo
    数据库，不根据未读取的真实数据库状态推断其版本。
-   不在本 Change 中执行正式库迁移、切换数据库文件、提交或推送。
-   不清理当前 dirty
    worktree；实施时只修改经批准的文件范围，并保留既有未提交改动。
