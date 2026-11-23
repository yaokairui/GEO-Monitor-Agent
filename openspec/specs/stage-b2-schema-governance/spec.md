# stage-b2-schema-governance Specification

## Purpose
为 GEO 工作台的 SQLite 数据库提供唯一的版本化 Schema 治理边界：迁移文件是
唯一 DDL 来源，新库 `init` 与历史库 `baseline` 分离，完整结构指纹与全记录
摘要保护每次迁移，应用入口只做只读 `preflight`，并由库内
`workspace_mode` 标记与 `is_mock` 记录保证正式库与演示库隔离。

## Requirements

### Requirement: Schema 必须由唯一的版本化迁移来源管理

系统 MUST 将所有应用所需的 SQLite Schema
对象纳入有序、前向、不可原位修改的迁移体系。受管对象 MUST
包含当前实际业务表、`question_versions`、Discovery
表及其索引/约束/触发器，以及 `runtime_state`。`Store` 和 `Runtime` MUST
NOT 作为第二套 Schema 创建或升级入口。

#### Scenario: 新数据库初始化

-   **WHEN** 操作员对不存在或经确认为空的数据库执行显式 `init`
-   **THEN** 系统 MUST 按版本顺序创建完整目标 Schema
-   **AND** MUST 写入迁移版本和 checksum
-   **AND** MUST NOT 依赖应用构造函数创建表或补列

#### Scenario: 已发布迁移被修改

-   **WHEN** 任一已应用迁移文件的 checksum 与版本记录不一致
-   **THEN** `check`、`verify` 和 `apply` MUST 报告漂移
-   **AND** `apply` MUST 拒绝继续

### Requirement: 数据库状态必须被只读识别，历史库必须显式认领

系统 MUST 区分 missing、empty、versioned、recognized_legacy 和
unknown_or_drifted。不存在迁移版本表的数据库 MUST NOT
被默认视为新库。历史数据库只有在完整匹配已登记 Schema profile 后才允许
baseline/adopt。

#### Scenario: 检查不存在的数据库

-   **WHEN** 对不存在的数据库执行 `inspect`、`status`、`check`、`verify`
    或 `preflight`
-   **THEN** 操作 MUST 以只读方式报告 `missing`
-   **AND** MUST NOT 创建数据库文件、父目录或版本表

#### Scenario: 未知历史数据库

-   **WHEN** 数据库存在部分业务表、缺少必需对象或不匹配任何已登记历史
    profile
-   **THEN** 系统 MUST 报告具体 Schema 差异
-   **AND** MUST 拒绝自动 baseline、apply 或补齐

#### Scenario: 已知历史数据库认领

-   **WHEN** 数据库完整匹配一个已登记 legacy profile 且完整性检查通过
-   **AND** 操作员显式执行 baseline/adopt
-   **THEN** 系统 MUST 先创建并验证备份
-   **AND** MUST 只登记匹配的既有版本，不重放已有业务 DDL
-   **AND** MUST 在提交后执行完整 verify

### Requirement: verify 必须证明目标 Schema 完整

`verify` MUST 验证目标迁移版本全部已应用、checksum 一致、必需 Schema
对象及定义完整，并通过 SQLite 完整性和外键检查。仅验证
`schema_migrations` 表 MUST NOT 被视为数据库验证成功。

#### Scenario: 缺少业务表或列

-   **WHEN** 数据库缺少任一必需业务表或列
-   **THEN** `verify` MUST 返回失败并指出缺失对象

#### Scenario: 索引、约束或触发器漂移

-   **WHEN** 数据库的索引列顺序/唯一性、外键关系、约束或触发器定义与目标
    Schema 不一致
-   **THEN** `verify` MUST 返回失败
-   **AND** MUST NOT 仅因对象名称仍然存在就判定通过

#### Scenario: 仍有待应用迁移

-   **WHEN** 数据库存在尚未应用的目标迁移
-   **THEN** 完整 `verify` MUST 返回非成功状态
-   **AND** MUST 在报告中区分 pending 与 drift

### Requirement: 迁移必须保护所有既有业务记录内容

迁移 MUST 默认保护全部受管业务表和运行状态表的既有记录内容。保护逻辑
MUST 支持单列主键、复合主键、非 `id` 主键及无主键表；MUST NOT 因缺少
`id` 或表缺失而跳过保护。

#### Scenario: 业务字段被静默修改

-   **WHEN** 迁移保留记录主键和行数，但修改既有业务字段
-   **THEN** 迁移 MUST 在提交前检测到内容摘要变化
-   **AND** MUST 回滚当前版本并保留备份

#### Scenario: 复合主键或非 id 主键

-   **WHEN** 受保护表使用复合主键或非 `id` 主键
-   **THEN** 数据快照 MUST 使用实际主键列集合识别记录
-   **AND** MUST 比较完整记录内容

#### Scenario: 合法数据迁移

-   **WHEN** 某个版本需要改变既有业务记录
-   **THEN** 该版本 MUST 显式声明允许变化的表、字段、记录范围和验证条件
-   **AND** 声明范围之外的任何数据变化 MUST 导致迁移回滚

### Requirement: Store 和 Runtime 构造不得隐式创建或升级 Schema

`Store.__init__()` 和 `Runtime.__init__()` MUST NOT
创建目录、创建数据库、执行 Schema DDL、补列、回填数据或 seed
默认业务数据。`Store.connect()` MUST NOT 因路径不存在而创建新数据库，也
MUST NOT 在每次连接时修改 journal mode。

#### Scenario: 构造不存在路径的 Store

-   **WHEN** 调用方将 Store 指向不存在的数据库路径
-   **THEN** Store MUST 明确失败
-   **AND** MUST NOT 创建数据库文件或父目录

#### Scenario: 构造已有数据库的 Store/Runtime

-   **WHEN** 调用方构造 Store 或 Runtime
-   **THEN** 数据库 Schema 和业务数据 MUST 保持不变
-   **AND** 未就绪或未知版本 MUST 由调用方的 preflight 明确拒绝

### Requirement: 所有应用数据库入口必须执行只读 preflight

所有会打开业务数据库的应用入口 MUST 在构造 Store/Runtime 前执行只读
preflight。应用入口 MUST NOT 自动执行迁移或 baseline。preflight MUST NOT
创建文件/目录、写入模式标记、设置 WAL 或修改业务数据。

#### Scenario: 启动数据库版本落后

-   **WHEN** serve、worker、import 或 status 指向存在 pending migration
    的数据库
-   **THEN** preflight MUST 返回非成功状态并指出待迁移版本
-   **AND** MUST NOT 自动 apply

#### Scenario: 启动数据库 Schema 漂移

-   **WHEN** 数据库缺少必需对象或与迁移定义不一致
-   **THEN** preflight MUST fail closed
-   **AND** MUST NOT 构造 Store/Runtime 或写入数据库

#### Scenario: 启动不存在的数据库

-   **WHEN** 应用入口指向不存在的数据库
-   **THEN** preflight MUST 拒绝启动
-   **AND** MUST NOT 创建空数据库

### Requirement: real、Demo 和自定义数据库路径必须保持环境隔离

系统 MUST
验证数据库持久化环境身份与调用方请求模式一致。数据库路径位于默认目录之外
MUST NOT 自动绕过环境校验。未标记历史数据库 MUST 通过显式 init/baseline
建立环境身份。

#### Scenario: real 数据库以 Demo 模式打开

-   **WHEN** 数据库内环境标记为 real，但调用方请求 Demo 模式
-   **THEN** preflight MUST 拒绝打开

#### Scenario: Demo 数据库以 real 模式打开

-   **WHEN** 数据库内环境标记为 demo，但调用方请求 real 模式
-   **THEN** preflight MUST 拒绝打开

#### Scenario: 自定义路径没有环境标记

-   **WHEN** 自定义路径指向一个未标记的既有数据库
-   **THEN** 应用启动 MUST 拒绝自动认领
-   **AND** MUST 要求显式 inspect/baseline 流程

### Requirement: 写迁移必须具备备份、事务、维护锁和可恢复报告

每次 baseline 或 apply MUST 在写入前生成唯一备份并验证备份完整性。迁移
MUST 使用事务和数据库级维护锁；失败时当前版本 MUST 回滚，备份和失败报告
MUST 保留。恢复 MUST 到新路径进行验证，不得直接覆盖原库。

#### Scenario: 迁移中途失败

-   **WHEN** 某个迁移版本执行失败或数据保护校验失败
-   **THEN** 当前版本 MUST 回滚
-   **AND** MUST 保留迁移前备份和失败报告
-   **AND** 报告 MUST 区分此前已提交版本与失败版本

#### Scenario: 应用仍在使用数据库

-   **WHEN** serve/worker 持有数据库使用锁时执行维护迁移
-   **THEN** 迁移 MUST 拒绝并提示先停止应用，或等待明确配置的维护窗口
-   **AND** MUST NOT 与应用并发修改 Schema

#### Scenario: 恢复备份

-   **WHEN** 操作员需要恢复迁移前备份
-   **THEN** 系统 MUST 恢复到一个新数据库路径
-   **AND** MUST 在人工切换前执行完整 verify
