## 0. Change 准备与边界

-   [x] 0.1 审核本 Change 与现有 `stage-b-contract-migration-baseline`
    的职责边界；不覆盖、不重写原 Change。
-   [x] 0.2 确认当前 dirty worktree
    保护清单；实施期间不清理、不暂存、不提交、不推送既有修改。
-   [x] 0.3 再次只读核对当前 `SCHEMA`、Runtime
    DDL、迁移器和测试入口；不连接正式库或 Demo 库。
-   [x] 0.4 建立完整 Schema
    inventory：表、列、主键、索引、唯一约束、外键、CHECK、触发器、视图及来源文件。
-   [x] 0.5
    对每张表分类：业务数据、运行状态、迁移元数据；记录主键形态和数据保护策略。
-   [x] 0.6 全仓搜索所有 `Store(...)`、`Runtime(...)` 和直接 SQLite
    连接入口，形成应用/测试入口清单。
-   [x] 0.7 形成已知历史 Schema profile
    证据表；没有确切证据的历史形态不得登记为自动可认领。

## 1. 建立唯一 Schema 迁移来源

-   [x] 1.1 保持 `0001_add_schema_migrations.sql` 内容和 checksum 不变。
-   [x] 1.2 从当前真实 DDL 提取完整初始 Schema
    migration；覆盖所有现有业务表、`question_versions`、Discovery
    表、索引、约束和触发器。
-   [x] 1.3 将 Runtime 当前创建的 `runtime_state` 纳入受管
    Schema；确认其 `key` 主键及字段定义。
-   [x] 1.4 对初始 Schema migration 使用可检测重复对象/漂移的
    DDL；不得依赖 `CREATE ... IF NOT EXISTS` 静默掩盖部分 Schema。
-   [x] 1.5 将默认品牌 seed 从 `Store.__init__()`
    移至显式、可审计的初始化/数据迁移。
-   [x] 1.6 将 `questions.is_mock` 增列与历史 `extra.is_mock`
    回填移至版本化兼容迁移；仅允许在已登记、精确匹配的历史 profile
    上执行。
-   [x] 1.7 将
    `diagnoses.kind='insufficient_evidence' AND status='open'`
    的状态调整移至显式数据迁移，并声明允许改变的字段、记录谓词和数量/摘要校验。
-   [x] 1.8
    为所有数据迁移声明允许的表、字段、记录范围、预期影响和回滚验证；默认未声明字段不可改变。
-   [x] 1.9 生成 Schema manifest/摘要作为验证产物；manifest 从迁移 DDL
    派生，不另行维护第二份 Schema 权威定义。
-   [x] 1.10 核对迁移版本顺序与仓库真实历史；不得未经证据将 Discovery
    表指定为独立版本。

## 2. MigrationRunner 治理

-   [x] 2.1 新增只读 `inspect`，分类
    missing、empty、versioned、recognized_legacy、unknown_or_drifted。
-   [x] 2.2 确保 `inspect/status/check/verify/preflight`
    使用只读连接，不 mkdir、不创建数据库文件、不设置
    WAL、不写报告到数据库。
-   [x] 2.3 新增显式 `init`，只允许 missing/empty 数据库；创建完整
    Schema、迁移记录和必要环境元数据。
-   [x] 2.4 新增显式 `baseline/adopt`，只允许精确匹配已登记历史
    profile；先备份、验证，再登记历史版本，不重放已有业务 DDL。
-   [x] 2.5 删除 `apply()` 对未知数据库自动 `_bootstrap()`
    版本表的行为；未初始化/未认领数据库必须拒绝。
-   [x] 2.6 扩展 `verify()`：必须要求全部目标迁移已应用、checksum
    一致、必需 Schema 对象完整、无未解释漂移。
-   [x] 2.7 完善 Schema 描述：完整检查表/视图
    SQL、列默认值和主键序位、索引定义及列顺序、外键细节、约束和触发器
    SQL。
-   [x] 2.8 替换不完整的 `DEFAULT_IDENTITY_TABLES`；保护表清单从权威
    Schema 派生。
-   [x] 2.9 实现全记录内容摘要，支持单列主键、复合主键、非 `id`
    主键和无主键表。
-   [x] 2.10 摘要必须覆盖 NULL、SQLite
    类型和值；报告不输出原始业务内容。
-   [x] 2.11
    对声明允许数据变化的迁移执行字段/谓词级差异核验；任何未声明的新增、删除或更新均回滚。
-   [x] 2.12 备份文件名具备碰撞保护；备份通过
    `integrity_check`；失败报告记录备份路径和已提交版本。
-   [x] 2.13 增加基于规范化数据库路径的维护锁；迁移期间拒绝应用/Worker
    并发写入。
-   [x] 2.14 保留 `BEGIN IMMEDIATE` 后重读版本记录的并发保护。
-   [x] 2.15 恢复流程只恢复到新路径；恢复副本通过完整 verify
    后才允许人工切换。

## 3. Store / Runtime 解耦

-   [x] 3.1 移除 `Store.__init__()` 中的
    mkdir、`executescript(SCHEMA)`、ALTER、UPDATE 和默认品牌 INSERT。
-   [x] 3.2 移除或废弃与迁移 DDL 重复的 `Store.SCHEMA`；Store API 表访问
    allowlist 与 Schema manifest 明确分离。
-   [x] 3.3 修改
    `Store.connect()`：目标数据库文件不存在时明确失败，不得由
    `sqlite3.connect()` 静默创建。
-   [x] 3.4 移除每次连接执行 `PRAGMA journal_mode=WAL`；WAL
    设置只允许由显式 init/maintenance 操作完成。
-   [x] 3.5 保留 `read_connection()` 的 URI read-only 和 `query_only`
    行为，并确保 preflight 使用它或等价只读连接。
-   [x] 3.6 移除 `Runtime.__init__()` 创建 `runtime_state` 的 DDL。
-   [x] 3.7 将 `bind_workspace_mode()`
    改为只读身份校验；首次写入模式标记只能通过显式 init/baseline 完成。
-   [x] 3.8 保持正常运行期业务写入语义不变；Demo catalog seed 不得被混入
    Schema migration。

## 4. 应用入口只读 preflight 与环境保护

-   [x] 4.1 `serve` 在构造 Store/Runtime 前执行 preflight。
-   [x] 4.2 独立 `worker` 在构造 Store/Runtime 前执行相同 preflight。
-   [x] 4.3 `import` 在构造 Store 前执行相同 preflight。
-   [x] 4.4 `status` 在构造 Store/Runtime 前执行相同 preflight。
-   [x] 4.5 审核 backup/restore 等直接 SQLite
    入口；需要业务数据库读写时也执行环境/版本检查。
-   [x] 4.6 preflight 必须只读，且失败时不创建数据库、目录、版本表或
    `runtime_state`。
-   [x] 4.7 数据库 real/demo 身份由持久化标记与实际 `is_mock`
    记录共同验证。
-   [x] 4.8 未标记旧库必须先显式 baseline；启动时不得自动写入模式标记。
-   [x] 4.9 自定义数据库路径不能绕过环境身份和保护规则。
-   [x] 4.10 正式库与 Demo 库互相误用时 fail
    closed；不得通过目录名或调用参数覆盖冲突的数据库内身份。

## 5. 测试与回归

-   [x] 5.1 新库 init：完整 Schema、迁移记录、环境元数据正确；重复 init
    明确拒绝或无副作用。
-   [x] 5.2 对 missing/empty 数据库执行
    inspect/status/check/verify/preflight，不创建文件。
-   [x] 5.3 对已版本化数据库验证正常、pending、checksum mismatch
    和缺失迁移文件。
-   [x] 5.4 对精确历史 profile
    baseline：备份成功、原业务记录内容不变、版本记录正确。
-   [x] 5.5
    对未知/部分/多余对象/缺列/错误索引/触发器/外键的数据库拒绝自动
    baseline。
-   [x] 5.6 verify 对缺失任一 required
    table、column、index、constraint、foreign key 或 trigger 返回失败。
-   [x] 5.7 修改 answer/claim/extra
    等业务字段但保留主键时，数据保护必须失败并回滚。
-   [x] 5.8 覆盖 `question_versions` 复合主键、`runtime_state.key`
    主键及所有无 `id` 表。
-   [x] 5.9 对默认品牌 seed、`questions.is_mock` 回填和 Diagnosis
    状态迁移验证允许变更范围之外的数据完全不变。
-   [x] 5.10 两个迁移进程并发时不得重复应用；应用/Worker
    持有使用锁时迁移必须拒绝或等待受控维护窗口。
-   [x] 5.11 Store 构造不存在路径时不创建目录/数据库。
-   [x] 5.12 Store/Runtime 构造时不执行 DDL/DML；已有数据库文件的 Schema
    和内容摘要不变。
-   [x] 5.13 所有应用入口在 preflight 失败时不得构造 Store/Runtime
    或写数据库。
-   [x] 5.14 real/demo/custom path 混用、缺少环境标记和 `is_mock` 冲突均
    fail closed。
-   [x] 5.15 将依赖 `Store(path)` 隐式初始化的测试改为显式临时库
    fixture；不连接 `data/` 下数据库。
-   [x] 5.16 执行迁移测试、Store 测试、Runtime/API/operations
    相关回归及全量测试；报告准确列出命令、通过/失败和跳过项。

## 6. 文档与验收

-   [x] 6.1 更新 `docs/migration-runbook.md`：新库 init、旧库
    inspect/baseline、apply、verify、备份和恢复。
-   [x] 6.2 明确正式库首次 baseline/apply 需要项目负责人单独批准；本
    Change 不执行该操作。
-   [x] 6.3 明确 Demo 与正式库独立认领；自定义路径也必须有环境标记。
-   [x] 6.4 更新 OpenSpec capability
    与任务状态；未实现/未验证项不得勾选完成。
-   [x] 6.5 检查 `git diff` 和 `git status`，确认没有覆盖或清理本 Change
    以外的既有 dirty 文件。
-   [x] 6.6 Stage B2 全部测试和只读 preflight
    验收通过后，提交给项目负责人审查；未经批准不进入 Stage C。
-   [x] 6.7 不连接正式数据库或 Demo
    数据库，不执行真实库迁移，不切换数据库文件，不提交、不推送。

## 验收证据（2026-11-05）

- 迁移链：`0001`（未改动）+ `0002` 基线 DDL + `0003` is_mock + `0004` runtime_state + `0005` 诊断状态 + `0006` 品牌 seed。
- 数据库生命周期：`inspect` / `status` / `check` / `verify` / `preflight` 只读；`init` 只接受 missing/empty；`baseline` 只接受精确匹配的历史 profile；`apply` 只接受已初始化的 versioned 库。
- 数据保护：全记录内容摘要（含 NULL/类型/BLOB），支持单列主键、复合主键、非 `id` 主键与无主键多集；未声明变化一律回滚。
- 结构验证：列、类型、NOT NULL、默认值、主键位、CHECK、索引定义与列序、外键、触发器 SQL、视图全部参与指纹比对；列顺序不参与（`ALTER TABLE ADD COLUMN` 会重写建表文本）。
- Store / Runtime：不再建目录、建库、执行 DDL/DML、补 `is_mock`、改诊断状态或 seed 品牌；`connect()` 不再设置 WAL；缺库明确失败。
- 应用入口：`serve` / `worker` / `import` / `status` 在构造 Store/Runtime 前执行只读 preflight；`restore` 要求恢复副本通过 `verify`。
- 测试：见交付报告中的分批命令与结果统计。

## 独立复审后补强（ITERATION 1）

- 环境身份校验抽为 `workbench/migrations/environment.py`，preflight / baseline / restore 共用；覆盖 `batches`、`questions`、`observations`、`diagnoses`、`tasks`，非 0/1 值 fail closed，标记一致也不跳过记录校验。
- `baseline` 在任何写入前、维护锁内、写事务内三次校验环境身份；冲突时无版本记录、无 seed、无备份、无报告，数据库逐字节不变。
- 维护锁同时检测 `server.lock` 与 `worker.lock`，统一使用 `core.execution_lock.ExecutionLock`；新增独立 Worker 锁与真实多进程锁测试。
- 数据保护摘要固定使用基线列集合，`ALTER TABLE ADD COLUMN` 不再把既有行判为变更；删除列直接失败。v2 profile + 既有 questions 记录的 baseline 已验证 `is_mock` 回填与其余字段不变。
- 新表允许空表创建，带记录必须声明；`report.ok` 与 `validation` 结果一致。
- 结构指纹补齐 `index_xinfo.seqno` 顺序、复合外键分组与列序、列级 COLLATE、表级约束、`schema_migrations` 的 NOT NULL。
- `ChangeRule` 增加 `expect_after` / `expect_inserted` / `max_changed`，0003/0005/0006 均声明了迁移后断言。（当时的 `allow_new_table_rows` 整表开关已在 ITERATION 2 移除。）
- `init` 失败不再留下半初始化库；`restore` 读取副本 `workspace_mode` 并跑完整 preflight；`Store.connect()` 使用 `mode=rw`，不会静默重建被删除的库。

## 第二轮复审后补强（ITERATION 2）

- v2 认领的环境证据改为解析 `questions.extra.is_mock`（0003 的回填来源）：非法 JSON、非 0/1、demo 数据申请 real、real 数据申请 demo 均在第一次写入前拒绝；`allowed_missing` 收窄为仅 `("questions","is_mock")`。
- `empty` 的定义改为"没有任何用户对象"（表/视图/索引/触发器）；view-only 库归为 `unknown_or_drifted` 并拒绝 `init`；`init` 失败按原始字节恢复文件，不再删除。
- 新表插值必须逐条声明：`insert_ids` + 每个主键的 `expect_inserted`，未声明的主键、额外记录、期望值不符都会回滚；移除 `allow_new_table_rows`。
- 新增启动 gate（`startup.lock`）：应用启动在 gate 内完成 preflight、构造 Store/Runtime 并取得运行时锁；迁移在 gate 内检查运行时锁。锁顺序固定 gate → 维护锁 → 运行时锁。
- `baseline` 可续做：登记版本后中断的数据库由 `baseline` 识别并补完，`apply` 对无标记的 versioned 库明确拒绝；事务内再次证明 profile 匹配。
- 维护锁改用 `core.execution_lock.ExecutionLock`，迁移包内不再直接 `import fcntl`；`_connect` 只以 `mode=rw` 打开，建库由 `init` 显式执行。
- 结构指纹补 `STRICT` / `WITHOUT ROWID` / `AUTOINCREMENT` 与每列完整定义文本。

## 第三轮复审后补强（ITERATION 3）

- `init` 的启动 gate 前移到**分类之前**：锁内重新分类、`O_CREAT|O_EXCL` 排他创建、失败清理按 `st_dev/st_ino` 确认文件所有权；并发 init 不再可能删除另一进程已建成的库。新增两个真实多进程测试（缺失库、空文件）。
- 新表插入改为**完整行断言**：`insert_ids` 与实际主键集合双向相等、`expect_inserted` 与之一一对应、必须覆盖全部非主键列、逐列比对实际值。新增未声明字段篡改、漏插、漏列三个负向测试。
- `baseline` 续做（resume）也必须在 `BEGIN IMMEDIATE` 内重新校验已登记版本的 checksum 与当前结构等于该版本 manifest；漂移时不得写入 `workspace_mode`。新增 resumed 漂移负向测试。
- `import` 在 gate 内取得 `worker.lock`，与任何 Worker（含 `serve` 启动的 Worker）互斥；文档给出各命令的锁对应表。
- `baseline` 的备份改到写事务内、所有预写检查之后，被拒绝的认领不再留下备份文件。
- 表选项解析改为词法边界匹配，覆盖 `STRICT, WITHOUT ROWID` 与 `WITHOUT ROWID, STRICT`。
- 手册删除 `allow_new_table_rows` 说明，补 `init` 并发语义、`import` 锁策略与备份顺序。

## 第四轮复审后补强（ITERATION 4）

- 迁移历史完整性：`_prove_recorded_structure()` 要求已登记版本是迁移文件序列的**完整前缀**，并校验 `name`；resume 不再可能把缺失版本（如 0003 的回填）补登记为已应用。新增"删除 0003 记录 + 保持 0006 结构"的负向测试。
- `baseline` 的版本表结构校验前移到 `_backup()` 之前，版本表漂移时不再产生备份；新增对应负向测试。
- Import 维护互斥统一：`gate.maintenance_write()` 探测 `server.lock` 与 `worker.lock` 并持有 `worker.lock`；CLI `import` 使用它；`POST /api/import` 在服务进程内无法取得互斥，改为明确返回 409 并提示使用 CLI。新增 CLI（server 锁）、API（409）、失败释放锁三例。
- `init` 文件身份取自 `os.fstat`（创建时的描述符），预存空文件同样记录 inode；清理前重新比对，所有权无法证明时停止并报告，不再盲写/盲删。
- 既有表声明插入增加存在性约束（`insert_ids` 中迁移前不存在的主键，迁移后必须存在），补齐 0006 漏插品牌的负向测试。
- 并发 init 测试扩展为三进程。

## 第五轮复审后补强（ITERATION 5）

- **Import 环境身份（P1）**：CLI `import --demo` 在取得任何 gate / 运行时锁、读取 Demo 库之前直接拒绝；`import_records()` 从目标库自己的 `workspace_mode` 判定环境，并由 `environment.import_identity_problems()` 在**第一条业务写入之前**对整个 payload 校验：正式库拒绝显式 `is_mock=1`（覆盖全部记录类型）及无法判定为 0/1 的值，缺失 `is_mock` 按正式数据（0）处理。`core.cellvalue.cell_bool_strict()` 使环境标志不再被 `cell_bool` 的非空字符串真值语义误判。
- **零写入负向测试**：Demo CLI Import、Real CLI Import 含模拟记录各一例，验证数据库内容摘要/字节不变、无隔离行写入、无新增锁文件；另有 importer 层的 Demo 拒绝、显式模拟记录拒绝、歧义值拒绝、缺失 `is_mock` 导入成功后仍通过 preflight 四例。
- **版本表精确结构证明（P2-1）**：`_verify_schema_migrations()` 增加"非 version 列 pk 必须为 0、`version` 为唯一主键"以及独立的精确结构 manifest 比对（含列定义、表级约束、索引）；`verify()` / `preflight()` 也调用它，补上业务 Schema 比对排除该表的漏洞。新增复合主键漂移负向测试。
- **Baseline 备份前 DDL（P2-2）**：删除首次认领时备份前的 `_create_version_table()`，版本表只在备份之后创建一次，"backup before the first write" 与代码一致。
- **init 文件身份（P2-3）**：预存空文件的 inode 身份与原始字节取自同一个打开的描述符；`_release_target_file()` 先在描述符上重新证明所有权再触碰 WAL sidecar，并通过同一描述符回写原始字节。新增"非协作进程替换文件后拒绝清理"与"同一描述符"边界测试（路径 unlink 的残余竞争已在代码注释中明确）。
- 6.6 仍未勾选；Change 未归档；未进入 Stage C；正式库与 Demo 库未连接、未迁移；未暂存、未提交、未推送。

> **更正（ITERATION 6）**：上一条"零写入负向测试"中"无新增锁文件"的表述仅对 Demo CLI 拒绝成立。正式模式拒绝发生在 `startup_gate` / `maintenance_write` 之后，`ExecutionLock` 会创建并在释放后保留 `worker.lock`。已补充目录文件集合断言固定该真实行为；两种拒绝的数据库业务写入均为零。

## 第六轮复审后补强（ITERATION 6）

- **显式 `is_mock` 空值 fail closed（P1 收尾）**：`cell_bool_strict()` 不再把 `None` / `""` / `[]` / `{}` / 空 CellValue 判定为 `False`，改为抛 `ValueError`；明确该函数只解析「显式存在」的值。
- **缺失与显式的产品语义**：新增 `environment.import_is_mock(fields)` 作为唯一判定入口 —— 键缺失按正式数据（0）处理，键存在必须能证明为 0/1；显式 `null`、空字符串、空数组、空对象、空 CellValue 包装一律拒绝，不静默转 `False`。`import_identity_problems()` 与 `import_records()` 的 questions / observations 写行共用该函数，避免预检与写入采用不同规则。
- **零写入负向测试**：questions / observations 两类显式 `null` 各一例（合法行置于首位，验证拒绝发生在第一条业务写入之前）；CLI 层 JSON `"is_mock": null` 一例；空表示 7 例、显式 0 允许 5 例、显式 1 拒绝 5 例的参数化对照；以及 `import_is_mock` 的缺失 vs 显式空值单元断言。
- **交付表述更正**：Real CLI 拒绝测试补充目录文件集合验证，固定 `worker.lock` 为协调产物（非业务写入）；手册同步该差异。
- P2-1（版本表精确 manifest）、P2-2（baseline 备份顺序）经第六轮只读复核确认通过并关闭；P2-3 描述符检查与路径 unlink 之间的非原子窗口作为已披露的接受风险保留。
- 6.6 仍未勾选；Change 未归档；未进入 Stage C；正式库与 Demo 库未连接、未迁移；未暂存、未提交、未推送。

## 第七轮复审后补强（ITERATION 7）

- **多元素环境标志歧义（P1）**：`core/cellvalue.py::cell_bool_strict()` 原先对多元素 `list` / `tuple` 只递归取第一个元素，导致显式 `is_mock: [0, 1]` 被判为 `False` 并可能进入正式库。现在空数组继续拒绝、单元素 CellValue 包装继续兼容、多元素数组与元组一律抛 `ValueError`（`is_mock 是多元素数组，无法证明唯一环境身份`），整批预检在写入前拒绝。
- 未改变 `environment.import_is_mock()` 的产品语义，也未修改其他模块；改动仅限 `core/cellvalue.py` 的数组分支及其 docstring。
- **负向测试**（`tests/test_workbench_importer.py`）：`[0,1]` / `[1,0]` / `[0,0]` / `[1,1]` 四例 questions 零写入（合法行置于首位，证明拒绝先于第一条业务写入）、observations 的 `[0,1]` 一例、以及 `cell_bool_strict` 单元素包装兼容与多元素 list/tuple 拒绝的单元断言一例，共 6 例。
- 6.6 仍未勾选；Change 未归档；未进入 Stage C；正式库与 Demo 库未连接、未迁移；未暂存、未提交、未推送。
