# 数据库迁移与 Schema 治理操作说明

适用于本地 SQLite 工作台数据库（`data/workbench/geo.db`、`data/workbench-demo/geo.db` 以及测试临时库）。

`workbench/migrations/` 是**唯一**允许创建或升级 Schema 的代码路径。`workbench/store.py` 与 `workbench/runtime.py` 不再建表、补列、回填或 seed 数据；应用入口启动前只做只读 preflight。

## 当前版本状态

| 版本 | 文件 | 作用 |
|---|---|---|
| 0001 | `0001_add_schema_migrations.sql` | 创建 `schema_migrations` 版本表 |
| 0002 | `0002_workbench_baseline_schema.sql` | 全部业务表、索引、触发器的基线定义（**不含** `questions.is_mock` 与 `runtime_state`） |
| 0003 | `0003_questions_is_mock.sql` | 增加 `questions.is_mock`，并按 `extra.is_mock` 回填（声明式数据迁移） |
| 0004 | `0004_runtime_state.sql` | 建立 `runtime_state(key PRIMARY KEY, value)` |
| 0005 | `0005_retire_generic_citation_diagnoses.sql` | 把旧 `insufficient_evidence/open` 诊断标记为 `superseded`（声明式数据迁移） |
| 0006 | `0006_seed_default_brands.sql` | 写入三个默认品牌，只插入、不更新（声明式数据迁移） |

`0001` 已发布，内容与校验和不可修改。

## 数据库分类

只读 `inspect` 返回以下分类之一：

| 分类 | 含义 | 允许的操作 |
|---|---|---|
| `missing` | 文件不存在 | 只能 `init` |
| `empty` | 存在但没有任何用户对象（表、视图、索引、触发器都没有） | 只能 `init` |
| `versioned` | 有版本记录，且结构与登记版本一致 | `status` / `verify` / 批准后 `apply` |
| `recognized_legacy` | 无版本记录，但结构与某个历史版本完全一致 | 备份后显式 `baseline` |
| `unknown_or_drifted` | 部分结构、未知对象、列/索引/触发器/外键漂移、checksum 漂移 | 只读报告；拒绝 `apply` / `baseline` |

**没有版本表不代表是新库。** 历史版本 profile 不是手写的第二份 DDL，而是把迁移文件在内存中重放后得到的结果，因此 profile 与迁移定义永远一致。

## 命令

```bash
# 只读：分类数据库并列出与历史 profile 的差异
.venv/bin/python -m workbench.migrations.runner inspect --db <路径>

# 只读：已应用 / 待应用 / checksum 漂移
.venv/bin/python -m workbench.migrations.runner status --db <路径>

# 只读：迁移文件与数据库预检，退出码非 0 表示有问题
.venv/bin/python -m workbench.migrations.runner check --db <路径>

# 只读：证明数据库达到当前迁移目标（结构 + 完整性 + 外键 + 版本）
.venv/bin/python -m workbench.migrations.runner verify --db <路径>

# 只读：应用启动门禁，需要 --mode real|demo
.venv/bin/python -m workbench.migrations.runner preflight --db <路径> --mode real

# 写入：新建数据库（仅 missing / empty）
.venv/bin/python -m workbench.migrations.runner init --db <路径> --mode real

# 写入：认领已精确匹配历史 profile 的旧库（先备份，再登记版本，再补齐后续版本）
.venv/bin/python -m workbench.migrations.runner baseline --db <路径> --mode real

# 写入：对已初始化/已认领的库应用待迁移版本
.venv/bin/python -m workbench.migrations.runner apply --db <路径>
```

产物位置（可用 `--backup-dir`、`--report-dir` 覆盖）：

```text
<数据库目录>/migration_backups/<库名>-<UTC时间戳>-<随机后缀>.bak.db
<数据库目录>/migration_reports/<UTC时间戳>-apply.json
<数据库目录>/migration_reports/latest-apply.json
<数据库目录>/migration_reports/<UTC时间戳>-failed.json
<数据库目录>/migration_reports/latest-failed.json
```

备份文件名带随机后缀，同一秒内的多次备份不会互相覆盖。

## 新库初始化

```bash
.venv/bin/python -m workbench.migrations.runner init --db data/workbench/geo.db --mode real
```

`init` 会（**全部步骤都在启动 gate 内完成**）：

1. 取得启动 gate 与维护锁；
2. **在锁内**重新分类，确认仍是 `missing` 或 `empty`，否则拒绝；
3. 用 `O_CREAT|O_EXCL` 排他创建文件（文件已存在则拒绝，绝不接管别人的文件）；
4. 按版本顺序执行全部迁移；
5. 只在这里设置一次 `journal_mode=WAL`；
6. 在 `runtime_state` 写入 `workspace_mode`；
7. 执行完整 `verify`。

并发安全：两个进程同时 `init` 同一个缺失库时，只有一个能取得 gate 并创建成功；另一个在锁内重新分类时看到已初始化的库并拒绝，**不会**删除对方的结果。

任一步失败时不会留下半初始化的库，也不会破坏原有文件：文件身份取自**创建时的文件描述符**（`os.fstat`，而不是关闭后再按路径 `stat`），清理前重新比对 `st_dev/st_ino`；只有确认目标仍属于本次操作才删除文件与 `-wal`/`-shm`。原本存在的空文件同样记录身份并按**原始字节**恢复。若所有权无法证明，清理会停止并报告，交由人工处理，绝不覆盖未知文件。可以直接重试 `init`。只有"没有任何用户对象"的库才算 `empty`；只含视图的文件会被判为 `unknown_or_drifted` 并拒绝 `init`。

## 历史库认领（baseline）

```bash
# 1. 先看分类与差异（只读）
.venv/bin/python -m workbench.migrations.runner inspect --db <路径>

# 2. 只有 recognized_legacy 才能继续
.venv/bin/python -m workbench.migrations.runner baseline --db <路径> --mode real
```

`baseline` 会：

1. 要求结构**完全**匹配某个历史版本（忽略 `schema_migrations` 表本身，因为旧库没有它）；
2. 校验 `integrity_check` 与 `foreign_key_check`；
3. **在写入任何东西之前**校验环境身份：已有的 `workspace_mode` 必须与请求一致，`is_mock` 记录必须与模式一致。若数据库是 v2 形态（`questions` 还没有 `is_mock` 列），会解析 `questions.extra.is_mock` 作为环境证据——0003 正是用它回填；非法 JSON、非 0/1 值、demo 记录申请 real、real 记录申请 demo，全部在写入前拒绝；
4. 取得启动 gate 与维护锁，确认启动器与独立 Worker 都没有占用该库，并在锁内**再次**校验环境身份、**重新证明**结构仍精确匹配同一个 profile；
5. 在写事务内**第三次**校验环境身份并**第三次**证明结构匹配（续做时则校验已登记版本的 checksum 与当前结构是否仍等于该版本的 manifest）；
6. 以上检查全部通过后（续做时还包括"版本表结构合法"与"版本记录无缺口"），**仍在同一写事务内、尚未做任何 DDL/DML 之前**执行备份并校验备份；首次认领时 `schema_migrations` 的创建也放在备份之后，备份前不再有重复建表；
7. 创建 `schema_migrations`（精确结构 manifest 校验：列集合/类型/NOT NULL/DEFAULT、`version` 为**唯一**主键、无复合主键或额外索引）并登记匹配到的历史版本（取**最低**匹配版本，使后续声明式数据迁移仍会执行且幂等）；
8. 应用后续待迁移版本；
9. 写入 `workspace_mode`（标记缺失时按现有 `is_mock` 记录判定，冲突则拒绝）；
10. 执行完整 `verify`。

环境身份冲突时，第 3 步就会中止：不会创建 `schema_migrations`、不会 seed 品牌、不会产生备份或报告，数据库与操作前逐字节一致。若冲突被第 5 步（写事务内）发现，同样不会产生备份文件——备份正是在该检查之后才创建。

### 中断的 baseline 可以续做

`baseline` 由三部分组成：登记历史版本、应用后续迁移、写入 `workspace_mode`。任何一步失败，数据库都处于"已版本化但未认领"的状态。此时：

- `apply` 明确拒绝并提示 `baseline was interrupted`，不会假装成功；
- 重新执行 `baseline --mode …` 会识别该状态并**续做**（返回 `resumed: true`），只补缺失的迁移和标记，不会重复登记版本；
- 续做前必须在写事务内证明**版本记录是迁移文件序列的完整前缀**：存在 `0001/0002/0004/0005/0006` 这类中间缺口的库一律拒绝，因为无法证明 `0003` 的回填等数据迁移真的执行过。基线**不会**把缺失版本补登记成"已应用"；
- 处理方式：修好导致失败的迁移或数据后重跑 `baseline`，再用 `verify` / `preflight` 确认。

`baseline` 不会重建业务表、补列、重写数据或删除未知对象。任何不匹配一律拒绝，不猜测。

## apply 的执行顺序

每个迁移版本使用**独立事务**；不存在"所有待应用版本共用一个整体事务"的行为。

1. `inspect` 必须为 `versioned`，否则 `apply` 拒绝执行；`checksum` / 文件漂移同样拒绝。
2. 取得**启动 gate**（`startup.lock`）与库路径维护锁，再检查 `server.lock`（启动器）与 `worker.lock`（独立 Worker）。三者都通过项目已有的 `ExecutionLock` 判定（POSIX `flock` / Windows `msvcrt`），迁移包内不再直接依赖 `fcntl`。

   **锁顺序固定为：启动 gate → 维护锁 → 运行时锁。** 应用启动在 gate 内完成 preflight、构造 Store/Runtime 并取得运行时锁，因此"preflight 通过"和"取得运行时锁"之间不存在迁移插入的窗口；迁移在 gate 内检查运行时锁，也不会与正在启动的应用交错。

   参与方与锁的对应关系：

   | 命令 | gate | 运行时锁 |
   |---|---|---|
   | `serve` | 是（启动窗口内） | 取得 `server.lock` 并持有到退出 |
   | `worker` | 是（启动窗口内） | 取得 `worker.lock` 并持有到退出 |
   | `import` | 是（全程） | 探测并拒绝 `server.lock` / `worker.lock`，随后持有 `worker.lock` |
   | `init` / `baseline` / `apply` | 是（全程） | 检查并拒绝已占用的 `server.lock` / `worker.lock` |
   | `status` / `inspect` / `verify` / `preflight` | 否 | 否（纯只读） |

   `import` 会改写 questions / observations / evidence / assets，属于维护性写入，必须独占：

   - **`serve --no-worker` 不是只读的**。`POST /api/batches`、`/api/facts`、`/api/assets` 及其 update 变体都会写库，所以 CLI `import` 也会探测 `server.lock`。
   - 服务或 Worker 运行时，CLI `import` 直接拒绝并提示先停止；不会排队等待。
   - HTTP `POST /api/import` 在服务进程内无法取得维护互斥（该进程自己持有 `server.lock`），因此**始终返回 409**，提示改用 CLI。
   - 失败时锁立即释放，不会留下部分导入可被继续写入的状态。

   **Import 的环境身份边界（先于任何业务写入）：**

   - `scripts/workbench.py import --demo` 在取得任何 gate / 运行时锁、读取 Demo 库之前直接拒绝；历史记录属于正式数据，不得重放到隔离演示库。
   - `workbench/importer.py::import_records()` 从目标库自己的 `runtime_state.workspace_mode` 判定环境（不信任调用参数），再由 `environment.import_identity_problems()` 对**整个 payload** 做一次校验：正式库拒绝显式 `is_mock=1` 的问题/观测（对全部记录类型生效），也拒绝无法判定为 0/1 的 `is_mock` 值。
   - **`is_mock` 的产品语义严格区分「字段缺失」与「字段存在」**：键缺失 → 按正式数据（0）处理，保留历史导入行为；键存在 → 必须能明确证明为 0/1（含 `0`/`1`/布尔/`"0"`/`"1"` 及 CellValue 文本包装）。显式 `null`、`""`、`[]`、`{}`、空 CellValue 或未知取值一律 **fail closed 拒绝**，绝不静默转 `False`。`environment.import_is_mock()` 是唯一判定入口，预检与实际写行共用，保证「被判定的值」就是「被写入的值」。
   - 校验在任何业务行、版本记录或 `import_quarantine` 写入之前完成，因此被拒绝的导入是零写入；preflight 只证明库内**已有**记录，不能替代这一步。
   - 成功导入后再次执行 `preflight` 仍应通过；不得出现"一次成功导入使数据库下次无法启动"的状态。
   - 被拒绝时 `ExecutionLock` 用 `open('a+b')` 创建并在释放后保留协调锁文件：Demo 拒绝发生在任何 gate 之前，不新增任何文件；正式模式拒绝发生在 `startup_gate` / `maintenance_write` 之后，允许新增并保留 `worker.lock`。这些是进程协调产物，不是业务写入；测试已固定该差异。

3. 用 SQLite Backup API 生成唯一备份，并对备份执行 `PRAGMA integrity_check`。
4. 进入某个版本的写事务：`BEGIN IMMEDIATE` 取得写锁后，**在事务内**重新查询 `schema_migrations`。
   - 已被其他进程应用且校验和一致：回滚并跳过该版本。
   - 已被应用但校验和不一致：拒绝执行。
5. **在事务内**对所有受管表记录全记录内容摘要（每行按列名排序、带 SQLite 类型标记），作为该版本的基线。摘要固定使用基线时的列集合，因此新增列本身不会被误判为数据变更；列被删除则直接失败。
6. 在事务内逐条执行迁移语句，并运行该版本的校验函数。
7. **提交前**在同一事务内依次执行：
   - `PRAGMA integrity_check`
   - `PRAGMA foreign_key_check`
   - 全记录内容比对：受保护表必须继续存在；除该版本显式声明的表/字段/谓词外，任何新增、删除、更新都拒绝。
8. 新表允许创建；若迁移同时插入记录，必须逐条声明主键与期望字段值（见下节），未声明的主键、额外的记录、期望值不符都会回滚。
9. 全部通过后才写入 `schema_migrations` 并 `COMMIT`。
10. 提交后只做只读采集，用于报告。

失败只回滚**当前版本**：同一次运行中此前已成功提交的版本保留，其 `schema_migrations` 记录不会撤销。失败报告中的 `applied` 列出已提交版本，`failed_stage` / `failed_version` 指出失败位置。

## 声明式数据迁移

默认规则：迁移不得改变任何迁移开始前已存在的记录内容。

确实需要改数据时，在 `workbench/migrations/runner.py` 的 `MUTATIONS` 中为该版本声明：

- `table` / `columns`：允许修改的表与列；
- `predicate`：选取记录范围的 SQL 谓词（在**迁移前**状态上求值）；
- `insert_ids`：允许插入的主键（如 seed）；
- `expect_after`：谓词选中的记录在迁移后必须满足的 SQL 条件；
- `expect_inserted`：本次新增记录的期望列值。对**新表**而言这是完整行断言，必须覆盖全部非主键列（NULL 也要显式写出）；
- `max_changed`：允许变化的记录数上限。

> 不存在"允许新表带数据"的整表开关。新表的每一条记录都必须单独声明，且必须是完整行。

校验时：谓词范围外的记录必须完全一致；范围内的记录只有声明列可以变化（其余列用掩码摘要比对）；未声明的插入、删除一律失败；`expect_*` 不满足也失败。报告只记录数量与摘要，不输出业务原文。

**新表的完整行断言**（比修改既有表更严格）：

1. `insert_ids` 必须与实际新增主键集合**完全相等**——既不能多插，也不能声明了却没插；
2. `expect_inserted` 必须与 `insert_ids` 一一对应，不能重复、不能给非插入记录写期望值；
3. 每条记录必须声明**全部非主键列**，漏一列即拒绝（避免未声明字段携带任意内容）；
4. 实际行的所有字段必须与声明值逐列相等，主键也参与比对。

当前声明：

| 版本 | 表 | 允许列 | 范围 | 迁移后断言 |
|---|---|---|---|---|
| 0003 | questions | is_mock | `extra.is_mock = 1` | `is_mock=1` |
| 0005 | diagnoses | status | `kind='insufficient_evidence' AND status='open'` | `status='superseded'` |
| 0006 | brands | 仅插入 | 三个固定 id | 新增行的 name/color 必须等于默认值 |

新表规则示例（测试中演示）：`CREATE TABLE new_config (id, value, secret)` + `INSERT` 必须给出 `insert_ids=('cfg',)` 与 `expect_inserted=(('cfg', (('value','on'), ('secret', None))),)`。只写 `insert_ids`、少写 `secret`、或 `secret` 实际值与声明不符，都会被回滚。

当前声明的版本：`0003`（questions.is_mock）、`0005`（diagnoses.status）、`0006`（brands 插入）。

## 应用启动 preflight

`serve`、`worker`、`import`、`status` 在构造 `Store` / `Runtime` **之前**执行 `workbench.migrations.preflight.preflight_database()`。要求：

- 数据库存在、分类为 `versioned`；
- 无待迁移版本、无 checksum 漂移、结构等于目标 Schema；`schema_migrations` 另按独立的精确结构 manifest 校验（业务 Schema 比对会排除该表，因此必须单独证明 `version INTEGER PRIMARY KEY` 的唯一性）；
- `integrity_check` / `foreign_key_check` 通过；
- `runtime_state.workspace_mode` 存在且等于请求模式；
- 记录中的 `is_mock` 与模式一致（demo 不得含正式记录，real 不得含演示记录）。

preflight 只读：不建目录、不建库、不写 `runtime_state`、不设 WAL、不迁移。失败时启动中止，并提示先执行 `inspect` / `init` / `baseline` / `apply`。

三个命令的成功语义是包含关系：`verify` 通过 ⇐ `preflight` 通过。`verify` 按库内自己记录的 `workspace_mode` 校验结构与数据一致性；`preflight` 在此基础上再要求"请求的模式等于记录的模式"。`restore` 复用 `preflight`，因此恢复副本必须同时满足版本、结构、完整性和环境身份。

## 环境隔离

- 环境身份以数据库内的 `workspace_mode` 为准，不看目录名，也不看 `--database` 指向哪里。
- 自定义路径的旧库没有标记时，启动直接拒绝；必须先 `inspect` + `baseline`。
- 正式库以 `--demo` 打开、演示库以正式模式打开都会被拒绝，不能靠换路径绕过。
- 记录级校验覆盖 `batches`、`questions`、`observations`、`diagnoses`、`tasks` 五张表的 `is_mock`；任意值不属于 `0/1`（含 NULL）即 fail closed。
- 只有 `questions.is_mock` 允许在**精确匹配 v2 profile 的认领场景**中缺列，且缺失时改用 `questions.extra.is_mock` 判定；其余四张表缺列一律拒绝（preflight/verify 也一样）。
- 标记与请求一致**不会**跳过记录校验：标记说明库自称是什么，记录说明它实际是什么。
- `--allow-protected` 只解除"`data/` 下禁止写入"的护栏，不能替代负责人批准。

## 失败处理

1. 打开 `migration_reports/latest-failed.json`，确认 `error`、`failed_stage`、`failed_version`、`backup_path` 与已提交的 `applied` 列表。
2. 不要修改已应用的迁移文件；校验和变化会被拒绝。
3. 修正迁移定义后重新执行；失败版本尚未记录，可以重跑。
4. 若数据已部分写入且无法靠重跑收敛，进入下面的恢复流程。

## 恢复流程

只恢复到**新路径**，验证通过后再由负责人决定是否切换，不覆盖原库。

```bash
# 1. 恢复到新文件
cp <backup>/xxx.bak.db /tmp/geo-restore-$(date +%Y%m%d%H%M%S).db

# 2. 完整校验恢复副本（结构、版本、完整性、外键）
.venv/bin/python -m workbench.migrations.runner verify --db /tmp/geo-restore-<时间戳>.db

# 3. 对照失败报告中的 identity.before 确认内容摘要一致

# 4. 负责人确认后再切换文件名，并保留原库与备份
```

`python scripts/workbench.py restore` 同样只写新文件：先读取副本内自带的 `workspace_mode`，再跑完整 `preflight`（版本 + 结构 + 完整性 + 环境身份），全部通过才提示可切换；副本没有标记则直接拒绝。

## 安全边界

- `data/` 下的数据库默认被拒绝写入，需显式 `--allow-protected`，且必须由项目负责人单独批准；本阶段未对正式库或 Demo 库执行任何迁移。
- 自动化测试只使用 `tmp_path` 下的临时数据库。
- 迁移文件不得自带 `BEGIN` / `COMMIT`，事务边界由迁移器控制。
- 维护锁按规范化数据库路径区分，两个迁移进程不会并发写同一个库。

## 已知限制

- 没有自动 Down Migration；回退依靠备份恢复。
- 列顺序不参与结构指纹：SQLite 的 `ALTER TABLE ADD COLUMN` 会重写 `CREATE TABLE` 文本，历史库与新库的列顺序可能合法地不同。参与比对的是：每列的完整定义文本（覆盖 COLLATE、AUTOINCREMENT、GENERATED、ON CONFLICT 等修饰符）、列名/类型/NOT NULL/默认值/主键位/隐藏标志、表级约束（PRIMARY KEY / UNIQUE / CHECK / FOREIGN KEY / 命名 CONSTRAINT）、表选项（`STRICT`、`WITHOUT ROWID`、`AUTOINCREMENT`）、索引唯一性与列序（按 `index_xinfo.seqno`）、外键分组与列顺序、触发器与视图 SQL。`schema_migrations` 自身的列类型与 NOT NULL 也单独校验。
- 早于 Discovery 表存在的历史库（缺少 `discovery_windows` / `discovery_slots` / `discovery_slot_attempts`）不会被自动认领，`inspect` 会列出缺失对象；需要单独的、经批准的迁移方案。
- Demo 库与正式库的 `schema_migrations` 各自独立，不共享版本号。
