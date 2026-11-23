## Context and Current State

本设计依据当前 `GEO-Monitor-Agent` workspace
的只读源码、迁移测试和操作手册核对。调查没有打开正式数据库或 Demo
数据库，也没有执行迁移或测试。

### 已确认的实现事实

1.  `0001_add_schema_migrations.sql` 只建立 `schema_migrations`。
2.  `workbench/store.py` 中的 `SCHEMA`
    仍包含主要业务表、`question_versions`、Discovery 表、索引和触发器。
3.  `Store.TABLES` 是 Store API 的允许访问表集合，不是完整 Schema
    清单；它没有覆盖 `question_versions`，也不包含由 Runtime 单独创建的
    `runtime_state`。
4.  `Store.__init__()` 当前会创建数据库父目录、执行
    `SCHEMA`、按需增加并回填 `questions.is_mock`、更新部分旧 Diagnosis
    状态、插入默认品牌。
5.  `Store.connect()` 会执行 `PRAGMA journal_mode=WAL`；SQLite
    连接本身也可能在路径不存在时创建新文件。
6.  `Runtime.__init__()` 会创建 `runtime_state` 表。
7.  `scripts/workbench.py` 的 `serve`、`worker`、`import`、`status`
    路径会构造 Store/Runtime；`bind_workspace_mode()`
    在首次启动时还会写入工作空间模式标记。
8.  当前迁移器的默认身份表清单不完整，身份快照依赖单列
    `id`，缺失表会被跳过；Schema 摘要不足以证明完整结构等价。
9.  `docs/migration-runbook.md` 明确说明业务 Schema 仍由 Store
    初始化，迁移器只管理后续增量版本。

### 设计目标

-   一个权威的、版本化的 Schema 演进来源。
-   不同数据库状态有不同的显式操作，禁止从"没有版本表"推断"新库"。
-   默认保护所有既有记录内容，而不只是主键集合。
-   应用进程不承担 Schema 初始化或迁移职责。
-   所有状态检查在 SQLite read-only 连接上完成。
-   对没有证据支持的历史结构采取 fail-closed，而不是猜测或自动修复。

## Decisions

### 1. 使用显式 Migration CLI；拒绝 Store/Runtime 自动迁移

  --------------------------------------------------------------------------------------
  方案                                结果
  ----------------------------------- --------------------------------------------------
  `Store.__init__()` 自动迁移         隐式写库；serve、worker、import、status 都可能触发

  每个应用入口各自执行 apply          重复逻辑，容易漏掉入口，应用启动权限过大

  独立迁移 CLI + 应用只读 preflight   迁移与运行职责分离，可单独备份、审查、授权和验收
  --------------------------------------------------------------------------------------

采用第三种方案。迁移命令负责初始化、baseline/adopt、apply
和迁移后验证。应用入口只执行只读 preflight；版本/checksum、Schema
和环境身份均通过后，才构造 Store/Runtime。

### 2. 以版本化 SQL/Python 迁移为 Schema 权威来源

-   保留 `0001_add_schema_migrations.sql` 原样不动。
-   后续完整 Schema DDL 必须来自迁移文件，不得长期保留第二套可独立演进的
    `Store.SCHEMA`。
-   可生成只读 Schema manifest/摘要用于验证，但 manifest
    不得成为另一份手工维护的 DDL 权威定义。
-   新库初始 Schema 必须覆盖当前所有实际受管对象，包括
    `question_versions`、Discovery 表/触发器和 `runtime_state`。
-   `Store.TABLES` 只用于 Store API 访问控制，不能用作迁移器的 Schema
    清单。
-   需要检查现有结构后执行的历史兼容逻辑，可采用受控 Python
    migration；SQL/Python migration 均须有不可变版本号和内容 checksum。
-   不预先指定 Discovery 表的迁移版本号；其归属须先由实际
    DDL、代码历史和兼容测试确定。

### 3. 明确数据库分类

只读 `inspect` 至少返回以下分类：

  ---------------------------------------------------------------------------------------------------
  分类                    判定                                                允许操作
  ----------------------- --------------------------------------------------- -----------------------
  `missing`               数据库文件不存在                                    只允许显式 `init` 创建

  `empty`                 存在但没有应用 Schema/数据的空 SQLite 文件          只允许显式 `init`

  `versioned`             有合法版本记录，版本、checksum 和 Schema 均可验证   只读检查；经批准后
                                                                              apply pending

  `recognized_legacy`     无迁移记录，但 Schema 与已登记历史 profile 完全匹配 备份、复核后显式
                                                                              baseline/adopt

  `unknown_or_drifted`    部分                                                只读报告；拒绝自动
                          Schema、未知对象、列/约束漂移、数据损坏或无法匹配   baseline/apply
                          profile                                             
  ---------------------------------------------------------------------------------------------------

关键规则：

-   `schema_migrations` 不存在不代表数据库是新库。
-   不能因为 Store 有 `CREATE TABLE IF NOT EXISTS`
    就把部分旧库当作可安全升级。
-   历史 profile 只能来自可验证的历史 DDL/提交版本或经批准的脱敏
    fixture；不能根据没有读取过的正式库/Demo 库猜测。
-   当前代码明确兼容 `questions.is_mock`
    缺失的历史形态，但只有在证明其他对象完全匹配后，才能登记为可认领
    profile。
-   未登记的历史形态一律拒绝自动认领。

### 4. 显式命令边界

  --------------------------------------------------------------------------------------------------------
  命令                    读写                    行为
  ----------------------- ----------------------- --------------------------------------------------------
  `inspect`               只读                    分类数据库，输出 Schema/版本/环境差异

  `status`                只读                    显示已应用、待应用和 checksum 漂移

  `check`                 只读                    迁移文件、版本顺序、Schema 与 profile 预检

  `verify`                只读                    验证完整目标版本、Schema、完整性和外键

  `preflight`             只读                    应用启动门禁；不创建文件或目录

  `init`                  写入                    仅对 missing/empty 数据库创建完整新库

  `baseline`              写入                    仅对精确匹配的历史库备份后登记既有基线；不重放已有业务
                                                  DDL

  `apply`                 写入                    仅对已初始化/已认领的版本化数据库应用后续迁移
  --------------------------------------------------------------------------------------------------------

`apply` 不得再隐式 `_bootstrap()` 版本表来掩盖未知历史库。`init` 与
`baseline` 必须是可见、单独授权的操作。

### 5. Baseline/adopt 是严格认领，不是自动修复

`baseline` 顺序：

1.  使用只读连接执行 `inspect`。
2.  要求数据库与一个已登记 profile 的完整 Schema 指纹精确匹配。
3.  检查 `integrity_check` 和 `foreign_key_check`。
4.  取得数据库级维护锁，确认应用/Worker 已停止写入。
5.  使用 SQLite Backup API 创建唯一备份并验证。
6.  在受控事务中创建/验证 `schema_migrations`，登记 profile
    对应的历史版本记录。
7.  写入 real/demo 环境标记前，核对现有 `is_mock`
    数据与请求模式；冲突时拒绝。
8.  提交后执行完整只读 verify。

Baseline 不得重建业务表、补列、重写数据或删除未知对象。需要改变
Schema/数据时，必须走有明确 checksum 的后续迁移。

### 6. Schema 完整验证

Schema 指纹至少覆盖：

-   用户表、视图及其 SQL 定义；
-   `PRAGMA table_xinfo`：列名、类型、默认值、NOT
    NULL、主键序位、隐藏/生成列；
-   索引定义及 `index_list` / `index_xinfo`
    的唯一性、列顺序、排序/表达式信息；
-   完整外键关系：引用表、列映射、ON UPDATE/DELETE、MATCH；
-   CHECK/UNIQUE 等约束（结合原始 DDL 定义）；
-   触发器名称和完整 SQL 定义；
-   必需对象缺失、对象定义漂移和未登记对象。

不能只比较索引名称、外键数量或触发器名称。`verify()` 必须在 required
migration 未应用、checksum
漂移、必需对象缺失/定义不符、未知结构漂移、`integrity_check` 或
`foreign_key_check` 失败时返回失败。

### 7. 全记录数据保护

迁移默认不得改变任何迁移开始前已经存在的业务记录内容。

数据快照至少覆盖所有受管业务表及
`runtime_state`，仅排除迁移器自身预期变化的 `schema_migrations`
元数据。表清单须从权威 Schema manifest 派生，不得继续依赖不完整的
`DEFAULT_IDENTITY_TABLES`。

主键处理： - 单列主键：按该列识别记录。 -
复合主键：按完整主键列集合识别，例如 `question_versions`。 - 非 `id`
主键：按实际主键识别，例如 `runtime_state.key`。 -
无主键表：使用类型敏感、稳定排序的全行多重集摘要，不能丢失重复行语义。

摘要内容必须覆盖每列的 SQLite 类型和值，包括
NULL、文本、整数、浮点、BLOB 和 JSON
原始存储文本；报告只输出计数和摘要，不输出业务原文。

如某个迁移确实需要改变既有数据，必须在该版本中显式声明： -
允许修改的表和字段； - 允许修改的记录谓词/范围； -
预期新增、更新、删除数量或可验证条件； - 转换前后摘要与业务不变量； -
失败回滚行为。

未声明的变化一律拒绝。默认品牌 seed、`questions.is_mock` 回填和
Diagnosis 状态修正均应成为可审计的显式初始化/迁移行为，不能留在 Store
构造函数中。

### 8. 备份、事务与并发

-   每次写迁移和 baseline 前创建唯一备份，避免相同时间戳覆盖。
-   备份通过 SQLite Backup API 生成，并在使用前通过 `integrity_check`。
-   迁移每个版本使用独立事务；当前版本失败回滚，已提交的前序版本保持记录并在报告中明确列出。
-   迁移期间取得数据库级维护锁，避免应用/Worker
    同时写入；锁必须基于规范化数据库路径，不能只依赖一个全局锁。
-   `BEGIN IMMEDIATE` 后重新读取版本记录，保留现有并发重复应用保护。
-   迁移后验证完整 Schema、数据摘要、`integrity_check` 和
    `foreign_key_check`。
-   恢复到新路径，验证后再由负责人决定切换；不直接覆盖原库，不依赖 Down
    Migration。

### 9. Store/Runtime 与应用入口

`Store`： - `__init__()` 不 mkdir、不创建数据库、不执行 DDL/DML、不 seed
默认品牌。 - `connect()`
在连接前确认数据库文件存在；不存在时明确失败，不允许 SQLite 静默创建。 -
移除每次连接执行 `PRAGMA journal_mode=WAL`；WAL
配置由显式初始化/迁移操作管理。 - `read_connection()` 继续保持 URI
`mode=ro` 和 `query_only`。

`Runtime`： - `__init__()` 不创建 `runtime_state`。 - `runtime_state`
表由受管 Schema 创建。 - 工作空间模式标记必须在显式 init/baseline
时建立；运行时 `bind_workspace_mode` 改为只读校验，不能首次启动时写入。

应用入口： - `serve`、`worker`、`import`、`status` 在构造 Store/Runtime
前运行只读 preflight。 -
自定义数据库路径同样必须校验环境标记，不能因为路径不在 `data/`
下就自动视为安全。 - preflight 不得执行
`PRAGMA journal_mode`、mkdir、DDL、DML、backup 或 apply。 -
正常应用运行期间的业务写入不属于 Schema migration；Demo 业务数据 seed
也不得被误认为 Schema 迁移。若调整其启动时机，必须单独说明兼容影响。

### 10. 环境与安全边界

-   数据库的 real/demo
    身份必须由持久化标记与实际记录共同验证，不能只看目录名。
-   real 库不能以 `--demo` 启动，demo 库不能以 real 模式启动。
-   未标记的历史库不能在应用启动时自动补标记；必须通过显式 baseline
    并核对记录后认领。
-   `--allow-protected` 仍不能替代负责人批准；任何正式库操作都不属于本
    Change 的执行范围。
-   自动化测试只操作 `tmp_path` 下的数据库。测试必须断言不会连接
    `data/workbench/` 或 `data/workbench-demo/`。

## Migration and Compatibility Strategy

1.  先从当前 `SCHEMA`、Runtime DDL、索引、触发器和全部 Store
    读写路径构建真实 Schema inventory。
2.  再确定完整初始 Schema migration 与可验证的历史
    profile；不得先假定版本号或 Discovery 表的历史归属。
3.  将隐式数据初始化/修正拆成声明了数据影响范围的迁移。
4.  新库通过 `init` 从零创建。
5.  已知旧库通过 `baseline` 认领，再按版本应用后续迁移。
6.  未知旧库停止并报告差异，不自动补齐。
7.  所有应用入口在 Store/Runtime 构造前执行只读 preflight。

## Risks and Mitigations

  -------------------------------------------------------------------------------------
  风险                                缓解
  ----------------------------------- -------------------------------------------------
  历史数据库 Schema 变体未被登记      只接受精确 profile；未知形态停止，不猜测

  旧测试依赖 `Store(path)`            提供显式临时库初始化
  自动创建数据库                      fixture，并更新所有直接构造路径

  全记录摘要在大库上耗时              流式读取/摘要；输出耗时和行数；不得退化为只检查
                                      ID

  SQLite DDL 的索引/触发器细节被漏检  同时比较 PRAGMA 结构和 `sqlite_master.sql`

  应用/Worker 与迁移并发              数据库级维护锁 + `BEGIN IMMEDIATE` 二次校验

  自定义路径绕过正式/Demo 保护        以 DB 内持久化环境标记为主、路径保护为辅

  既有未提交工作被覆盖                不清理 dirty
                                      worktree；新增文件与修改范围白名单；先检查 Git
                                      diff
  -------------------------------------------------------------------------------------

## Out of Scope

-   Audience/Intent/OptimizationUnit 表及 API。
-   API/OpenAPI 契约变化。
-   Discovery 指标、机会投影、Compare、Frozen Lineage 和 Task/Retest
    语义变化。
-   正式库/Demo 库的首次 baseline 或实际迁移。
-   数据库文件切换、删除或清理。
-   全仓代码风格重构。
