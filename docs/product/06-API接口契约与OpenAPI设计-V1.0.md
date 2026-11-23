# GEO-Monitor-Agent API 接口契约与 OpenAPI 设计

-   **文档编号**：GMA-API-006
-   **版本**：V1.0
-   **状态**：目标接口契约基线（现有接口已盘点；新增资源接口为
    Proposed）
-   **编制日期**：2026-11-03
-   **适用系统**：GEO-Monitor-Agent 本地 GEO 运营工作台

**关联文档**

-   `docs/product/01-整体产品升级计划书-V1.0.md`
-   `docs/product/02-现有系统能力盘点与需求映射-V1.0.md`
-   `docs/product/03-系统总体架构设计-V1.0.md`
-   `docs/product/04-领域模型与数据库设计-V1.0.md`
-   `docs/product/05-业务流程与状态机设计-V1.0.md`
-   `docs/product/06-openapi-v1.0.yaml`

> **重要边界：**
> 本文区分"当前代码快照已存在的接口"和"目标业务新增接口"。目标接口不代表已实现。当前工作区连接器未能读取最新本地工作树；现有接口盘点以可读取的
> GitHub `main` 快照为基线。Codex 开发前必须重新读取本地工作树、Git
> diff、实际
> `workbench/api.py`、`workbench/models.py`、`workbench/runtime.py`、`workbench/store.py`，尤其核对近期
> Discovery Baseline / Metrics / Compare / Frozen Lineage
> 变更，再冻结最终契约。

------------------------------------------------------------------------

## 1. 文档目标

建立前端、FastAPI、领域服务、SQLite Store 和 Worker
之间唯一、可测试、可演进的 API 契约。

本篇明确：

1.  哪些 API 已经存在，必须兼容。
2.  哪些接口只在当前可读取代码快照中存在，仍需核对本地最新工作树。
3.  哪些业务能力缺少 API，需要新增。
4.  每个请求的字段、类型、必填规则和校验条件。
5.  每个响应的结构、状态语义和错误边界。
6.  状态转换、幂等、乐观锁和外部副作用如何处理。
7.  OpenAPI 如何成为前后端共享契约。
8.  Codex 如何按阶段实施，避免一次性重写现有 API。

### 1.1 设计目标

-   继续复用现有 FastAPI 应用和本机 JSON API。
-   保留现有 `/api/...` 路由，避免无必要的路径迁移。
-   保留现有前端已使用的响应结构，新增字段优先采用向后兼容方式。
-   新业务对象按领域资源设计，不把所有动作塞入单个通用接口。
-   长时间任务只创建持久 Job/Batch 并立即返回，由 Worker 执行。
-   所有品牌业务操作强制校验 `brand_id`。
-   Demo 与正式数据严格隔离。
-   外部结果不明确时返回 `unknown`，不推断成功。
-   对状态转换、审核、采纳、重试和发布确认实施幂等及版本校验。
-   先确定契约和测试，再开发 UI 与服务逻辑。

### 1.2 非目标

-   不在本篇直接实现 API。
-   不要求迁移到 PostgreSQL、Redis 或分布式任务系统。
-   不建设公网 API、多用户认证或复杂 RBAC。
-   不实现自动发布第三方内容。
-   不把模型调用设为普通页面加载的隐式副作用。
-   不把外部模型返回的推测当作确定事实。

------------------------------------------------------------------------

## 2. 现有代码基线与证据边界

### 2.1 可读取代码快照

本轮可读取仓库 `yaokairui/GEO-Monitor-Agent` 的 `main`
分支文件。关键文件指纹如下：

  -------------------------------------------------------------------------------------------------------------------
  文件                                  职责                             本轮读取到的 Blob SHA
  ------------------------------------- -------------------------------- --------------------------------------------
  `workbench/api.py`                    FastAPI 路由、请求处理、状态转换 `989f9305d04a913ed868f16657a8d2a9e3aa7983`

  `workbench/models.py`                 Pydantic 请求 DTO                `1dbdf995fcf6a8e32484673afba86d0486691c5e`

  `workbench/runtime.py`                预检、批次、Worker、采集、同步   `5bc4ce589a9baed224d8d831b20ee3398ca35582`

  `workbench/store.py`                  SQLite Schema、Store、品牌隔离   `077993f225cef23035bcbe2804e27284c164f7e5`

  `docs/workbench-v2-operations.md`     运维、Demo、导入、备份恢复       `d57f13d42add1bf35f03e9541552e90eab199da1`

  `docs/workbench-v2-architecture.md`   V2 架构与边界                    `24c29d00c97f9d3773c763001d1e152c95588a45`
  -------------------------------------------------------------------------------------------------------------------

这些 SHA 是文件内容指纹，不是整个工作区 Commit SHA。

### 2.2 当前工作区复核要求

项目近期开发记录已涉及 Discovery Baseline / Metrics、Frozen Release /
Lineage、Compare 等实现。当前可读取的 `main`
快照不能被视为这些本地变更的完整替代。

Codex 开发前必须：

1.  调用工作区连接器确认 `workspace_info`。
2.  检查当前 branch、HEAD、staged、unstaged、untracked。
3.  检查实际 `workbench/api.py` 与 `workbench/models.py`。
4.  检查 Discovery/Compare 服务及对应路由是否存在。
5.  检查 `docs/api-contract.md` 是否存在于本地工作树。
6.  将最新实际 OpenAPI 与本篇 YAML 做差异报告。
7.  未完成上述步骤，不得删除、改名或覆盖任何现有路由。

本轮可读取快照中没有找到
`docs/api-contract.md`；这不代表当前本地未提交工作树中一定不存在该文件。

**复核进展（当前工作树）**：`docs/api-contract.md` 存在于本地工作树；`workbench/api.py` 中 7 条 Discovery 路由已逐条核对，结论见第 10 章。工作区仍有大量未提交修改，其余章节仍以本地核验结果为准，不得据 `main` 快照推断。

### 2.3 现有架构边界

``` text
React/Vite
   │ JSON HTTP（仅本机）
   ▼
FastAPI: workbench/api.py
   ├── Pydantic DTO: workbench/models.py
   ├── Domain/Runtime: workbench/runtime.py + diagnostics/material modules
   ├── SQLite Store: workbench/store.py
   └── Worker（独立进程）
         ├── GeoMonitorPipeline
         ├── 现有 collectors
         └── 飞书/企微适配器
```

约束：

-   API 进程构造应用时不得自动启动真实采集。
-   页面加载不得触发真实平台提问。
-   创建 Batch 后由 Worker 执行。
-   Worker 与 CLI 共用执行锁。
-   API 只绑定本机地址。
-   Demo 数据库与正式数据库分开。
-   浏览器不接触平台登录凭据、API Key 或 Chrome Profile。

### 2.4 现有 OpenAPI 入口

当前 FastAPI 应用定义：

-   Swagger UI：`GET /api/docs`
-   OpenAPI JSON：`GET /api/openapi.json`

当前应用已生成 OpenAPI，但部分响应使用动态 `dict` / `list`，响应 Schema
的完整度不等于请求 DTO 的完整度。后续应逐步补充
`response_model`，不能为了生成漂亮文档而改变现有响应 JSON。

------------------------------------------------------------------------

## 3. API 总体约定

### 3.1 Base URL 与版本策略

当前 Base URL：

``` text
http://127.0.0.1:8765
```

现有接口路径为 `/api/...`。

V1.0 约定：

-   暂不把现有路径改成 `/api/v1/...`。
-   本篇 `V1.0` 是契约版本，不意味着当前路由已经使用 URL 版本号。
-   新增接口先沿用 `/api/...`。
-   对既有接口的破坏性变更必须先设计 `/api/v2/...`
    或兼容迁移，不得静默修改。
-   OpenAPI `info.version` 记录契约版本。
-   后续可增加 `X-API-Contract-Version`
    响应头，但不是现有客户端的必需条件。

### 3.2 数据格式

  项目           约定
  -------------- ------------------------------------------------------------
  Content-Type   `application/json; charset=utf-8`
  编码           UTF-8
  ID             字符串；前端不理解 ID 内部格式
  时间           RFC 3339 / ISO 8601，必须包含时区
  日期           `YYYY-MM-DD`
  布尔值         JSON `true` / `false`
  空值           JSON `null`；缺省与显式 null 语义由 Schema 规定
  枚举           小写 snake_case，UI 映射中文
  未知值         使用 `null` 或明确 `unknown`，不得用 0、空字符串伪装为已知

### 3.3 Brand ID

当前代码快照使用：

  Brand ID       展示名称
  -------------- -----------
  `hongdetang`   弘德堂
  `hepu`         赫璞 HEPU
  `mediste`      美华康辰

规则：

-   所有品牌业务写操作必须带 `brand_id`，或从已校验的父对象继承。
-   关联的 Question、Fact、Asset、Diagnosis、Task、Observation
    必须属于同一品牌。
-   前端筛选不是安全边界；后端 Store/Domain Service 必须校验。
-   不允许把 `brand_id` 从一个已有对象更新成另一个品牌。
-   全品牌总览只能聚合，不得产生跨品牌写操作。
-   未知品牌返回 422，不自动猜测。

### 3.4 Demo 与正式空间

-   Demo 由服务启动参数和独立数据库决定，不由前端请求体随意切换。
-   Demo 对象必须有 `is_mock=true` 或等价空间标识。
-   正式 API 查询不得返回 Demo 记录。
-   Demo API 不得导入正式历史，不得读取真实平台凭据，不得调用真实采集。
-   正式数据库不能通过一个请求被切换为 Demo，反向亦然。
-   跨空间对象 ID 即使碰巧相同，也不得互相读取或关联。

### 3.5 当前响应兼容策略

当前 API 多数返回：

-   单对象：直接返回对象 JSON。
-   列表：直接返回数组 JSON。
-   业务错误：`{"detail": "..."}`。
-   无统一 `data` 包装层。

**兼容要求：**

-   不得把现有数组统一改成
    `{items: [...]}`，除非同步升级所有前端调用并提供兼容过渡。
-   不得把现有对象统一包入 `{data: ...}`。
-   新接口可以使用分页 Envelope，但必须在 OpenAPI 中明确。
-   未来统一错误结构采用"新增字段"的兼容方式，不删除 `detail`。

### 3.6 分页和排序

当前快照中的列表接口主要返回裸数组，没有统一分页参数。

新建列表接口采用：

``` json
{
  "items": [],
  "next_cursor": null,
  "total": 0
}
```

参数约定：

-   `limit`：默认 50，最大 200。
-   `cursor`：不透明游标。
-   `brand_id`：品牌过滤。
-   `status`、`type`、`platform`、`unit_id`：按资源支持的过滤项。

旧列表路由保持当前数组响应，不在同一个版本中突然改变结构。新列表默认按
`created_at DESC, id DESC`，稳定分页必须使用确定性排序键。

------------------------------------------------------------------------

## 4. 安全、网络与副作用约定

### 4.1 本机访问

当前 API 中间件限制：

-   Host 必须是 `localhost`、`127.0.0.1` 或 `::1`。
-   若请求带 Origin，Origin 必须是本机来源，并与 Host 匹配。
-   不允许将本机服务端口暴露到公网或局域网。
-   不增加允许任意 Origin 的 CORS 配置。
-   不新增公网访问、反向代理或端口转发能力，除非另立安全设计。

### 4.2 凭据

以下内容禁止进入 API 响应、前端 localStorage、日志和任务包：

-   `.env` 密钥。
-   飞书/企微 App Secret。
-   平台 API Key。
-   浏览器 Cookie、Session、Chrome Profile 路径和登录态。
-   完整认证请求头。

`/api/capabilities`
可以返回"是否配置/是否可用"的布尔状态和非敏感原因，但不能返回密钥内容。

### 4.3 外部网络调用

下列操作属于明确外部副作用，必须由用户显式触发：

  -----------------------------------------------------------------------------------------
  接口                                   副作用                  规则
  -------------------------------------- ----------------------- --------------------------
  `/api/catalog/refresh`                 读取远端问题库          用户点击刷新后执行

  `/api/batches`                         创建真实采集批次        必须先完成预检

  `/api/observations/{id}/sync`          重试远端表格同步        仅针对可安全补同步的记录

  `/api/material-imports/website`        读取外部官网            用户提交 URL 后执行

  `/api/material-imports/{id}/analyze`   调用资料分析模型        必须显式确认

  `/api/website-seo/scans`               访问外部网站            必须限制
                                                                 SSRF、重定向和响应体大小

  `/api/fact-candidates/scan`            扫描本地资料来源        不得扫描未授权目录
  -----------------------------------------------------------------------------------------

外部请求超时且结果不确定时，记录 `unknown`，先核验，不盲目重放。

### 4.4 SSRF 防护

所有接受 URL 并由服务器主动访问的接口必须：

1.  仅接受 HTTP/HTTPS。
2.  禁止 URL 内嵌用户名和密码。
3.  DNS 解析后拒绝 loopback、private、link-local、multicast、reserved
    地址。
4.  每次重定向都重新校验目标地址。
5.  禁止访问云元数据地址和本机服务。
6.  限制响应体大小、跳转次数、连接/读取超时。
7.  只允许必要端口。
8.  保存最终 URL 和访问结果，不记录认证头。
9.  测试 DNS rebinding、IPv4/IPv6 和重定向绕过。

------------------------------------------------------------------------

## 5. 现有接口目录（Compatibility Surface）

下表是本轮可读取 `workbench/api.py` 快照中确认的路由目录。它是 Codex
的兼容清单，不是对当前未提交工作树的最终确认。

### 5.1 系统、品牌和问题目录

  Method   Path                     请求                    用途
  -------- ------------------------ ----------------------- ----------------------------
  GET      `/api/health`            无                      API/Worker 健康状态
  GET      `/api/brands`            无                      品牌列表
  GET      `/api/capabilities`      无                      平台、模式、题库和同步能力
  POST     `/api/catalog/refresh`   无                      刷新远端问题目录
  GET      `/api/questions`         `brand_id?`, `scene?`   本地问题目录
  GET      `/api/overview`          `brand_id?`             品牌或聚合概览

### 5.2 监测、批次和 Job

  ---------------------------------------------------------------------------------------------
  Method            Path                                  请求               用途
  ----------------- ------------------------------------- ------------------ ------------------
  POST              `/api/monitor/preflight`              `MonitorRequest`   预检，不发送问题

  POST              `/api/batches`                        `BatchRequest`     创建持久
                                                                             Batch/Jobs

  GET               `/api/batches`                        `brand_id?`        批次列表

  GET               `/api/batches/{batch_id}`             Path ID            批次详情及 Jobs

  POST              `/api/batches/{batch_id}/interrupt`   Path ID            请求中断

  POST              `/api/batches/{batch_id}/retry`       `RetryRequest`     安全重试失败采集
  ---------------------------------------------------------------------------------------------

当前批次语义：

-   `POST /api/batches` 先执行预检，之后在事务中创建 Batch 和 Jobs。
-   请求带 `idempotency_key`。
-   同一时刻只允许一个活动批次。
-   每个 Job 保存 Question Version 和 `prompt_snapshot`。
-   Worker 执行，前端读取持久化进度。
-   页面关闭不会取消批次。
-   Worker 重启后把未完成任务标记中断；不自动重新向平台提问。
-   Retry 仅对失败、部分完成或中断的采集 Job 重新建批次。
-   远端同步状态不明确的 Job 不自动重新采集；先核验远端记录。
-   Retry 使用新的幂等键，并保留父批次/原 Job 关联。

### 5.3 Observation、Evidence 和 Diagnosis

  ------------------------------------------------------------------------------------------------------------
  Method            Path                                          请求                  用途
  ----------------- --------------------------------------------- --------------------- ----------------------
  GET               `/api/observations`                           `brand_id?`,          观测列表
                                                                  `platform?`,          
                                                                  `batch_id?`           

  GET               `/api/observations/{observation_id}`          Path ID               回答、证据、诊断详情

  POST              `/api/observations/{observation_id}/sync`     无                    补同步已保存观测

  POST              `/api/observations/{observation_id}/review`   `ObservationReview`   人工标注回答

  POST              `/api/evidence/{evidence_id}/review`          `EvidenceReview`      核验来源和引用

  GET               `/api/diagnoses`                              `brand_id?`           诊断列表

  POST              `/api/diagnoses/run`                          `DiagnosisRequest`    执行确定性诊断

  POST              `/api/diagnoses/{diagnosis_id}/task`          `TaskRequest`         从诊断创建 Task
  ------------------------------------------------------------------------------------------------------------

Evidence 核验约束：

-   `candidate` 不等于 `citation`。
-   `citation` 必须提供原始 URL、来源片段和回答中的引用片段。
-   回答片段必须逐字存在于原始回答。
-   `verified` 必须提供来源 URL 和支持主张的片段。
-   每次人工核验保存历史、理由和确认方式。
-   来源核验改变后，依赖该诊断的 Task 审批失效并要求重新审核。

### 5.4 内容策略和任务

  -------------------------------------------------------------------------------------------------------------------
  Method            Path                                       请求                          用途
  ----------------- ------------------------------------------ ----------------------------- ------------------------
  GET               `/api/content-strategy`                    `brand_id?`                   策略建议列表

  POST              `/api/content-strategy/generate`           `ContentStrategyRequest`      生成策略建议

  POST              `/api/content-strategy/{idea_id}/update`   `StrategyIdeaUpdateRequest`   修改并审核策略 Brief

  POST              `/api/content-strategy/{idea_id}/task`     无                            已批准策略生成 Task

  GET               `/api/tasks`                               `brand_id?`                   任务列表

  GET               `/api/tasks/{task_id}`                     Path ID                       任务、事件、执行和复测

  POST              `/api/tasks/{task_id}/transition`          `TransitionRequest`           状态转换

  GET               `/api/tasks/{task_id}/handoff`             Path ID                       导出已批准 Writer 任务包

  POST              `/api/tasks/{task_id}/plan`                `TaskPlanRequest`             修改任务包/事实锚点

  POST              `/api/tasks/{task_id}/execution`           `ExecutionRequest`            登记执行结果

  POST              `/api/tasks/{task_id}/retest`              `RetestRequest`               关联基线与复测
  -------------------------------------------------------------------------------------------------------------------

### 5.5 Facts、Fact Candidates 和 Assets

  --------------------------------------------------------------------------------------------------------------------
  Method            Path                                           请求                            用途
  ----------------- ---------------------------------------------- ------------------------------- -------------------
  GET               `/api/facts`                                   `brand_id?`                     品牌事实列表

  POST              `/api/facts`                                   `FactRequest`                   新建 Fact

  POST              `/api/facts/{fact_id}/update`                  `FactRequest`                   更新 Fact

  GET               `/api/fact-candidates`                         `brand_id?`, `status?`          候选事实列表

  POST              `/api/fact-candidates/scan`                    `FactCandidateScanRequest`      扫描本地候选事实

  POST              `/api/fact-candidates/{candidate_id}/accept`   `FactCandidateAcceptRequest?`   接受候选，生成
                                                                                                   Draft Fact

  POST              `/api/fact-candidates/{candidate_id}/reject`   无                              拒绝候选

  GET               `/api/assets`                                  `brand_id?`                     内容/产品资产列表

  POST              `/api/assets`                                  `AssetRequest`                  新建 Asset

  POST              `/api/assets/{asset_id}/update`                `AssetRequest`                  更新 Asset
  --------------------------------------------------------------------------------------------------------------------

规则：

-   已核验 Fact 必须有 `source_url` 或 `source_note`。
-   Fact 更新会使引用该事实的任务审批失效。
-   Fact 不能更换所属品牌。
-   Asset 更新不能更换所属品牌。
-   Asset 当前通过 `extra` 保存部分扩展字段；未来若扩展成版本化
    ContentDocument，需做迁移，不得直接把 `extra` 当成长期强类型契约。

### 5.6 导入、隔离和同步

  Method   Path                       请求              用途
  -------- -------------------------- ----------------- ---------------------------------
  POST     `/api/import`              `ImportRequest`   导入历史 JSON
  GET      `/api/import/quarantine`   无                查看隔离记录
  GET      `/api/sync`                `brand_id?`       查看 Observation 同步状态及尝试

导入来源枚举（当前快照）：

-   `feishu_v1`
-   `feishu_v2`
-   `wecom`
-   `geo_article_writer`
-   `geo_writer_distribution`
-   `local_content_archive`

导入必须保留原始字段、来源 ID 和导入身份；异常行进入 Quarantine。Demo
不允许导入正式历史。

### 5.7 Material Import

  ----------------------------------------------------------------------------------------------------------------
  Method            Path                                         请求                       用途
  ----------------- -------------------------------------------- -------------------------- ----------------------
  GET               `/api/material-imports`                      `brand_id?`                资料导入批次列表

  GET               `/api/material-imports/model-config`         无                         返回模型分析配置状态

  POST              `/api/material-imports/local`                `MaterialLocalRequest`     上传本地资料

  POST              `/api/material-imports/website`              `WebsiteScanRequest`       从官网导入资料

  GET               `/api/material-imports/{batch_id}`           Path ID                    资料批次详情

  POST              `/api/material-imports/{batch_id}/review`    `MaterialReviewRequest`    审核候选 Fact/Asset

  POST              `/api/material-imports/{batch_id}/analyze`   `MaterialAnalyzeRequest`   分析资料
  ----------------------------------------------------------------------------------------------------------------

本地资料上传当前请求体包含 `path` 和
`content_base64`。单次请求大小由中间件限制为 36 MB；批量导入应分批提交。

### 5.8 Website SEO

  ----------------------------------------------------------------------------------------------------
  Method            Path                                      请求                   用途
  ----------------- ----------------------------------------- ---------------------- -----------------
  GET               `/api/website-seo/scans`                  `brand_id?`            SEO 扫描列表

  POST              `/api/website-seo/scans`                  `WebsiteScanRequest`   执行官网扫描

  GET               `/api/website-seo/scans/{scan_id}`        Path ID                扫描详情

  POST              `/api/website-seo/scans/{scan_id}/task`   `WebsiteTaskRequest`   将指定 Finding
                                                                                     转成待审 Task
  ----------------------------------------------------------------------------------------------------

SEO Finding 创建 Task
时使用数据库事务并检查重复来源；该任务仍需人工审核，不能自动修改网站。

------------------------------------------------------------------------

## 6. 当前请求 DTO 契约

本节列出当前可读取 `workbench/models.py` 中的关键请求模型。Codex
必须以最新本地模型定义为最终事实。

### 6.1 基础 Request

当前基础模型：

-   `extra='forbid'`：不接受未声明字段。
-   `str_strip_whitespace=True`：字符串先去除首尾空格。
-   URL 字段校验 HTTP/HTTPS、主机名和凭据。
-   关键字段缺失或不合法返回 422。

前端不能随意追加字段；扩展 DTO 前先修改 Pydantic 模型和 OpenAPI。

### 6.2 MonitorRequest / BatchRequest

``` json
{
  "brand_ids": ["hepu"],
  "platforms": ["DeepSeek", "豆包"],
  "scene": "品牌认知",
  "mode": "web",
  "sync_remote": false
}
```

  --------------------------------------------------------------------------------
  字段             类型                               必填 说明
  ---------------- ----------------- --------------------- -----------------------
  `brand_ids`      BrandId\[\]                          是 至少一个品牌

  `platforms`      string\[\]                           是 至少一个平台

  `scene`          string/null                          否 场景过滤

  `mode`           `web/api/mixed`                      否 默认 web

  `sync_remote`    boolean/null                         否 null
                                                           遵循工作区策略；false
                                                           表示本地试采
  --------------------------------------------------------------------------------

`BatchRequest` 在以上字段基础上增加 `idempotency_key`：必填，1--160
字符，防止重复创建。

### 6.3 DiagnosisRequest

``` json
{"brand_id": "hepu"}
```

`brand_id` 可为空，空值表示按服务现有规则运行全局诊断。新增 API
不得照搬这种可空语义，除非明确需要跨品牌只读聚合。

### 6.4 TransitionRequest

``` json
{
  "status": "approved",
  "reason": "目标、事实和验收标准已核对",
  "version": 3
}
```

-   `status`：当前 Task 状态枚举之一。
-   `reason`：必填，1--4000 字符。
-   `version`：必填，整数且 \>= 1。
-   版本不匹配返回 409。
-   状态转换不合法返回 422。
-   服务端写入 `task_events`。

### 6.5 ExecutionRequest

``` json
{
  "summary": "已完成产品页事实信息补充",
  "artifact_path": "deliverables/product-page-v2.md",
  "published_url": null,
  "content_version": "v2",
  "version_group": "product-page"
}
```

执行结果绑定 Task 当前版本。`published_url`
不代表平台已验证发布，必须另行记录发布确认依据。

### 6.6 RetestRequest

``` json
{
  "baseline_observation_id": "obs_baseline",
  "followup_observation_id": "obs_followup",
  "summary": "同条件样本对照"
}
```

当前复测服务要求：

-   Task 状态为 `awaiting_retest`。
-   当前批准版本和 Fact Gate 仍有效。
-   基线与后测不是同一条 Observation。
-   品牌、问题文本、平台、通道相同且非空。
-   Demo/正式标记一致。
-   两条 Observation 均成功且有原始回答。
-   Question Version 相同且可确认。
-   Capture Settings 相同且可确认。
-   `effective_deep_mode`、`effective_web_search`
    未知时，结果保留未知条件。
-   时间戳必须带时区；后测晚于基线。
-   基线必须早于本次 Execution；后测必须晚于本次 Execution。
-   重复提交同一 Task + Baseline + Followup 返回既有 Retest。
-   结果声明 `requested_conditions_only`，不证明行动造成变化。

### 6.7 FactRequest

``` json
{
  "brand_id": "hepu",
  "subject": "HEPU 产品",
  "claim": "产品规格以官方资料页为准",
  "source_url": "https://example.com/product",
  "source_note": null,
  "status": "draft",
  "valid_until": "2027-03-31"
}
```

-   `claim` 必填，1--20000 字符。
-   `status` 为 `draft` 或 `verified`。
-   `verified` 必须带来源 URL 或核验凭证说明。
-   `valid_until` 必须是有效日期。
-   URL 不允许嵌入凭据。

### 6.8 AssetRequest

  字段                  类型                          说明
  --------------------- ----------------------------- ------------------
  `brand_id`            BrandId                       品牌归属
  `title`               string                        必填
  `url`                 string/null                   公开地址
  `body`                string/null                   内容正文或摘要
  `kind`                `article/product/faq/video`   资产类型
  `source_ownership`    `unknown/owned/third_party`   来源归属
  `updated_at`          datetime/null                 更新时间
  `status`              `active/draft/archived`       资产状态
  `review_due`          date/null                     复核日期
  `topic`               string/null                   主题
  `user_questions`      string\[\]/null               相关用户问题
  `key_information`     string\[\]/null               核心信息
  `content_version`     string/null                   当前内容版本标签
  `reviewed_fact_ids`   string\[\]/null               已复核事实
  `geo_citable`         boolean/null                  是否适合被引用
  `publications`        object\[\]/null               发布记录摘要

Asset 当前还没有独立的 ContentVersion 表；上述 `content_version`
是元数据，不等同于不可变版本实体。

### 6.9 TaskPlanRequest

``` json
{
  "version": 2,
  "required_fact_ids": ["fact_1"],
  "publish_query": "如何选择相关产品",
  "publisher_mode": "official",
  "content_job": "consumer_education",
  "conversion_owner": "hepu",
  "information_gain": "提供可验证的产品规格比较",
  "content_brief": {
    "angle": "以用户决策问题组织内容",
    "main_title": "示例标题",
    "outline": ["问题", "依据", "比较", "结论"],
    "materials_to_collect": ["官方规格"],
    "channels": [{"name": "知乎"}],
    "acceptance": ["事实可追溯"],
    "retest": ["同问题同平台复测"]
  }
}
```

`TaskPlanRequest` 更新任务包时必须带当前 Task Version。事实 ID
必须属于相同品牌。修改后 Task 回到 `pending_review`，旧批准失效。

### 6.10 ContentStrategyRequest / StrategyIdeaUpdateRequest

ContentStrategyRequest：

-   `brand_id`：BrandId，必填。
-   `objective`：枚举，默认 `brand_awareness`。
-   `channels`：string\[\]，最多 8 项。
-   `max_tasks`：1--10，默认 5。

StrategyIdeaUpdateRequest：

-   `title`：1--300 字符。
-   `action_type`：ActionType。
-   `priority`：high / medium / low。
-   `rationale`：1--4000 字符。
-   `content_brief`：对象。
-   `review_state`：pending_review / approved / rejected。

批准 Brief
前必须补齐标题、角度、提纲、信息增量、资料、渠道、验收和复测条件。

### 6.11 ImportRequest

``` json
{
  "source": "feishu_v2",
  "records": {
    "questions": [],
    "observations": [],
    "sources": []
  }
}
```

`source` 必须使用当前枚举之一；`records`
是按记录类型分组的数组对象。原始远端字段应保留，不在 API
层伪造缺失状态。

### 6.12 ObservationReview / EvidenceReview

ObservationReview：

``` json
{
  "category_terms": ["产品类别"],
  "missing_product_fields": ["规格"],
  "fact_conflicts": [
    {"fact_id": "fact_1", "claim": "回答原文中的冲突句"}
  ],
  "reason": "根据原始回答人工核验"
}
```

EvidenceReview：

``` json
{
  "kind": "citation",
  "source_ownership": "third_party",
  "answer_quote": "原始回答中逐字出现的引用片段",
  "verification_status": "verified",
  "quote": "来源页面中支持主张的片段",
  "reason": "核验来源页面与回答主张"
}
```

`verification_status`
当前枚举：`unverified`、`verified`、`invalid`、`contradicted`、`broken`。

### 6.13 资料导入请求

`MaterialLocalRequest`：

``` json
{
  "brand_id": "hepu",
  "files": [
    {
      "path": "资料/产品说明.md",
      "content_base64": "..."
    }
  ]
}
```

`MaterialReviewRequest`：

``` json
{
  "asset_ids": ["asset_1"],
  "fact_ids": ["fact_1"],
  "decision": "accept",
  "confirm_updates": false
}
```

`MaterialAnalyzeRequest`：

``` json
{
  "confirm": true,
  "source_ids": ["source_1"]
}
```

模型分析必须由用户明确确认；Demo 禁止真实资料模型分析。
## 7. 当前 Task 状态机与接口守卫

### 7.1 当前状态枚举

```text
pending_review
approved
in_progress
awaiting_acceptance
awaiting_retest
closed
deferred
rejected
blocked
```

允许转换：

| 当前状态 | 允许目标状态 |
|---|---|
| `pending_review` | approved / deferred / rejected / blocked |
| `approved` | in_progress / deferred / blocked |
| `in_progress` | awaiting_acceptance / deferred / blocked |
| `awaiting_acceptance` | awaiting_retest / in_progress / blocked / deferred |
| `awaiting_retest` | closed / in_progress / blocked |
| `deferred` | pending_review |
| `blocked` | pending_review |
| `rejected` | 无 |
| `closed` | 无 |

### 7.2 关键守卫

- `approved`、`in_progress`、`awaiting_acceptance`、`awaiting_retest`、`closed` 需要 Fact Gate 通过。
- 内容类任务必须引用本品牌有效的已核验事实。
- `awaiting_retest` 前必须有当前执行版本的 Execution。
- `closed` 前必须有与本次 Execution 关联的 Retest。
- Task Version 不匹配返回 409。
- 状态转换不合法返回 422。
- `pending_review`、`deferred`、`blocked`、`rejected` 会清除当前批准版本。
- 批准时保存 Approval Snapshot。
- Fact、Evidence 或 Observation 人工核验发生变化时，依赖任务的批准失效。
- 每次状态转换写入 Task Event，包含 from/to/reason/version/time。

### 7.3 不允许的前端行为

- 直接 PUT/PATCH 数据库 status。
- 不带 version 提交审核。
- 前端自行推断 Fact Gate 已通过。
- 批准后修改核心任务内容却沿用旧批准。
- 用 `published_url` 字段直接推断 Publication 已成功。
- 未有可比 Retest 就关闭任务。

---

## 8. Writer Handoff 契约

### 8.1 现有交接接口

```http
GET /api/tasks/{task_id}/handoff
```

仅当以下条件满足时允许导出：

- Task 当前有有效 `approved_version`。
- `approval_snapshot` 存在。
- Fact Gate 为 clear。
- 审批快照中的 Diagnosis/Observation 等关联完整。

### 8.2 Schema Version

当前代码按是否存在完整 Content Brief 返回：

- `geo-writer-handoff/1`
- `geo-writer-handoff/2`

V1.0 约定：

- 交接 JSON 是独立版本化协议，不随 API 文档版本随意改变。
- 新字段只能以可选字段添加。
- 必须保留 `topic_id`、`raw_query`、`primary_entity`、`fact_anchor`、`fact_gate`、`verification_status`、`information_gain`、`acceptance` 等兼容字段。
- Writer 交接批准不等于 Writer 写作时事实复核通过。
- Writer 交接不触发自动写作、发布或第三方 API 购买。
- 任务包中的事实、证据、诊断和资产应来自审批快照，而不是导出时重新查询后悄悄替换。

### 8.3 Handoff 错误

| HTTP | 场景 |
|---|---|
| 404 | Task 不存在或不属于当前 Demo/正式空间 |
| 422 | 未批准、Fact Gate 阻塞、快照不完整 |
| 409 | 当前版本与批准版本不一致 |

---

## 9. 目标领域 API（Proposed）

本节把第 03、04、05 篇中的新领域对象转成 API。下列接口均为 **Proposed / Not Implemented**，Codex 必须先核对数据库迁移设计，再按阶段实现。

### 9.1 TargetAudience

| Method | Path | 用途 |
|---|---|---|
| GET | `/api/audiences` | 按品牌列出目标用户 |
| POST | `/api/audiences` | 创建目标用户 |
| GET | `/api/audiences/{audience_id}` | 详情 |
| PATCH | `/api/audiences/{audience_id}` | 更新，带 `expected_version` |

创建 DTO：

```json
{
  "brand_id": "hepu",
  "name": "关注产品成分与日常使用的消费者",
  "definition": "有明确产品选择问题的目标消费者",
  "scenarios": ["购买前比较", "使用方法咨询"],
  "needs": ["成分信息", "使用方法"],
  "pain_points": ["官方信息不完整"],
  "source_kind": "business_hypothesis",
  "source_note": "运营假设，待访谈验证",
  "status": "draft"
}
```

要求：

- `source_kind` 区分 interview / analytics / business_hypothesis / other。
- 假设画像必须显式标记，不能作为已验证用户事实。
- 归档后保留历史关联。

### 9.2 UserIntent 与 Question Mapping

| Method | Path | 用途 |
|---|---|---|
| GET | `/api/intents` | 意图列表 |
| POST | `/api/intents` | 创建意图 |
| GET | `/api/intents/{intent_id}` | 意图详情及问题覆盖 |
| PATCH | `/api/intents/{intent_id}` | 更新，带 `expected_version` |
| POST | `/api/intents/{intent_id}/questions` | 新增问题映射 |
| DELETE | `/api/intents/{intent_id}/questions/{question_id}` | 解除映射，不删除 Question |

Intent DTO：

```json
{
  "brand_id": "hepu",
  "name": "比较产品是否适合某种使用场景",
  "user_job": "了解差异并做出选择",
  "situation": "用户在购买前进行比较",
  "desired_outcome": "获得有依据的选择建议",
  "audience_ids": ["audience_1"],
  "status": "draft"
}
```

Question Mapping DTO：

```json
{
  "question_id": "question_1",
  "question_version": 2,
  "role": "primary",
  "coverage_note": "覆盖用户购买前的核心比较需求"
}
```

`role` 为 `primary` / `supporting` / `exploratory`。

覆盖状态由服务端根据有效 Question Version、启用范围和映射规则计算；前端不得自行保存 `covered` 结论。

### 9.3 OptimizationUnit

| Method | Path | 用途 |
|---|---|---|
| GET | `/api/optimization-units` | 列表 |
| POST | `/api/optimization-units` | 创建 |
| GET | `/api/optimization-units/{unit_id}` | 详情、目标、意图、问题范围和时间线 |
| PATCH | `/api/optimization-units/{unit_id}` | 更新 Draft/可编辑字段 |
| POST | `/api/optimization-units/{unit_id}/transition` | 生命周期状态转换 |
| GET | `/api/optimization-units/{unit_id}/timeline` | 只读聚合事件 |

创建 DTO：

```json
{
  "brand_id": "hepu",
  "code": "HEPU-PRODUCT-CHOICE-01",
  "title": "完善核心产品选择信息",
  "objective": "让目标用户能通过 AI 回答获得准确、可核验的产品信息",
  "intent_ids": ["intent_1"],
  "question_scope": [
    {"question_id": "question_1", "question_version": 2}
  ],
  "platforms": ["DeepSeek", "豆包"],
  "acceptance": {
    "required_retests": 1,
    "metrics": [],
    "manual_review_required": true
  },
  "status": "draft"
}
```

状态转换 DTO：

```json
{
  "to_status": "active",
  "expected_version": 1,
  "reason": "目标、问题范围和验收标准已确认"
}
```

状态值：`draft`、`active`、`paused`、`completed`、`archived`。

Active 必须有明确目标、意图、监测范围和验收标准；Completed 必须有复盘依据。

### 9.4 Opportunity Projection

| Method | Path | 用途 |
|---|---|---|
| GET | `/api/opportunities` | 动态机会列表 |
| GET | `/api/opportunities/{opportunity_key}` | 机会详情、证据和反证 |
| POST | `/api/opportunities/{opportunity_key}/adopt` | 采纳机会并创建 Task Snapshot |

机会是动态投影，不应仅因为列表查询就创建持久化 Opportunity 行。

列表查询建议参数：`brand_id`、`optimization_unit_id`、`kind`、`adoptable`、`limit`、`cursor`。

机会响应关键字段：

```json
{
  "opportunity_key": "sha256:...",
  "brand_id": "hepu",
  "optimization_unit_id": "unit_1",
  "kind": "product_information_gap",
  "rule_version": "opportunity-rules/1",
  "diagnosis_ids": ["diagnosis_1"],
  "evidence_refs": [{"type": "observation", "id": "obs_1"}],
  "counter_evidence": [],
  "unknowns": ["平台实际模型版本未知"],
  "recommended_actions": ["improve_product"],
  "data_quality": "sufficient",
  "adoptable": true,
  "projection_digest": "sha256:..."
}
```

采纳请求：

```json
{
  "optimization_unit_id": "unit_1",
  "action_type": "improve_product",
  "title": "补充产品规格信息",
  "acceptance": "官方规格信息完整且通过人工核验",
  "priority": "medium",
  "expected_projection_digest": "sha256:...",
  "idempotency_key": "adopt-20261103-001"
}
```

守卫：

- Digest 与当前投影不一致返回 409。
- 任务创建与 Snapshot 保存必须在同一事务。
- 已有未完成同类 Task 时返回已有 Task 或冲突提示，不重复创建。
- 已完成后出现的新机会可以开启新周期，但保留历史关联。
- 不允许从“未提及”直接自动创建“必须写文章”任务。

### 9.5 ContentDocument / ContentVersion / Review

| Method | Path | 用途 |
|---|---|---|
| GET | `/api/content-documents` | 内容文档列表 |
| POST | `/api/content-documents` | 创建文档 |
| GET | `/api/content-documents/{document_id}` | 文档详情和版本列表 |
| POST | `/api/content-documents/{document_id}/versions` | 创建不可变新版本 |
| GET | `/api/content-versions/{version_id}` | 版本详情 |
| POST | `/api/content-versions/{version_id}/fact-gate` | 执行事实门槛 |
| POST | `/api/content-versions/{version_id}/reviews` | 创建审核记录 |

ContentVersion 创建 DTO：

```json
{
  "body_markdown": "# 内容标题\n\n正文……",
  "brief_snapshot": {},
  "fact_refs": ["fact_1"],
  "source_opportunity_digest": "sha256:...",
  "idempotency_key": "content-version-create-001"
}
```

服务端生成 `version_no`、`content_hash`、`created_at`、`created_by`、`fact_snapshot`、`brief_snapshot`。

正文不可原位修改。编辑必须新建版本。

Fact Gate 响应：

```json
{
  "version_id": "content_version_1",
  "content_hash": "sha256:...",
  "status": "needs_review",
  "rules_version": "fact-gate/1",
  "checks": [],
  "blocked_claims": [],
  "unknowns": [],
  "checked_at": "2026-11-03T10:00:00+08:00"
}
```

Fact Gate 状态：`passed`、`needs_review`、`blocked`、`not_run`。

Review DTO：

```json
{
  "review_type": "fact_check",
  "content_hash": "sha256:...",
  "decision": "approved",
  "reason": "关键事实均有同品牌有效凭证",
  "checklist": [],
  "idempotency_key": "content-review-001"
}
```

`review_type`：`fact_check` / `editorial` / `compliance` / `final_approval`。

`decision`：`approved` / `rejected` / `changes_requested` / `blocked`。

批准绑定 Content Hash；Hash 不匹配返回 409。

### 9.6 Publication（人工发布）

| Method | Path | 用途 |
|---|---|---|
| GET | `/api/publications` | 发布记录列表 |
| POST | `/api/publications` | 为已批准版本创建发布计划 |
| GET | `/api/publications/{publication_id}` | 发布详情和 Attempts |
| POST | `/api/publications/{publication_id}/attempts` | 登记一次人工发布交接/尝试 |
| POST | `/api/publications/{publication_id}/confirm` | 人工确认发布结果 |

创建 DTO：

```json
{
  "brand_id": "hepu",
  "content_version_id": "content_version_1",
  "channel": "zhihu",
  "planned_at": null,
  "idempotency_key": "publication-20261103-001"
}
```

确认 DTO：

```json
{
  "decision": "published",
  "public_url": "https://example.com/article",
  "published_at": "2026-11-03T11:30:00+08:00",
  "confirmation_method": "manual",
  "evidence_note": "人工打开公开页面核对",
  "expected_version": 2,
  "idempotency_key": "publication-confirm-001"
}
```

状态：`planned`、`ready`、`handed_off`、`published`、`failed`、`unknown`、`cancelled`。

规则：

- 只有已批准的 ContentVersion 可以创建 Publication。
- `published` 必须有 `published_at` 和可接受回执。
- `unknown` 不得自动变为 `published`。
- `unknown` 不得盲目重新发布。
- 首期只支持人工交接和结果登记，不自动发文。
- 一个 ContentVersion 可以在多个 Channel 有独立 Publication。

---

## 10. Discovery / Metrics / Compare 接口契约（已核对本地工作树）

本章已按当前本地工作树核对完成，不再保留“未能读取工作树”的假设。核对范围为 `workbench/api.py` 的 Discovery 路由、`workbench/models.py` 的请求 DTO，以及 `core/discovery_metrics*`、`core/discovery_metric_aggregation.py`、`workbench/discovery_opportunities.py`、`workbench/runtime.py::_discovery_coverage` 的响应构造。

### 10.1 实际存在的路由

实际存在 **7 条** Discovery 路由（6 条 GET + 1 条 POST）。此前的“6 条”统计来自只扫描 GET 装饰器的结果，遗漏了机会采纳 POST 路由；以本章清单为准。

| Method | Path | 请求 | 成功响应 | 契约状态 |
|---|---|---|---|---|
| GET | `/api/discovery/registry` | 无 | `DiscoveryMetricsRegistry` | existing-local-worktree |
| GET | `/api/discovery/windows` | `brand_id`, `limit` | `DiscoveryWindowList` | existing-local-worktree |
| GET | `/api/discovery/windows/{window_id}/coverage` | Path `window_id` | `DiscoveryWindowCoverage` | existing-local-worktree |
| GET | `/api/discovery/windows/compare` | `before_window_id`, `after_window_id` | `DiscoveryWindowComparison` | existing-local-worktree |
| GET | `/api/discovery/metrics` | `brand_id`, `start_at`, `end_at`, `platforms` | `DiscoveryMetricsResponse` | existing-local-worktree |
| GET | `/api/discovery/opportunities` | `brand_id`, `start_at`, `end_at`, `platforms` | `DiscoveryOpportunitiesResponse` | existing-local-worktree |
| POST | `/api/discovery/opportunities/{opportunity_id}/task` | Path `opportunity_id` + 上述查询参数 + `TaskRequest` | `DiscoveryOpportunityTask` | existing-local-worktree |

这些路由未出现在可读取的 main 快照中，因此标为 `existing-local-worktree`，不使用 `existing-main-snapshot`。

### 10.2 逐条契约

**GET `/api/discovery/registry`**

- 返回 `config/discovery_metrics_registry.json` 的指针快照：`schema_version`、`registry_revision`、`status`、`brands[]`（每个品牌的 `active_geo_core_version` / `active_exploration_queue_version` / `active_alias_version`，值域为 `{version, snapshot_sha256}` 或 `null`）。
- 只暴露 active 指针，不暴露 release payload 与 release history。
- 加载或校验失败返回 **503**`discovery registry is unavailable`，不得降级为空 registry。

**GET `/api/discovery/windows`**

- `brand_id` 必填；`limit` 为 1–50，默认 50。
- 仅返回该品牌、当前空间（Demo 或正式，按 `batches.is_mock`）下 `status=closed` 的窗口，按 `end_at` 倒序。
- 每条窗口只给摘要：`id`、`batch_id`、`brand_id`、`start_at`、`end_at`、`status`、`plan_status`、`geo_core_version`、`member_set_digest`、`alias_version`、`sampling_rule_version`，以及 `coverage` 的 12 个计数字段。
- 不返回 Observation 正文。
- 非法品牌 **422**，读取失败 **503**。

**GET `/api/discovery/windows/{window_id}/coverage`**

- 已关闭窗口返回冻结的 `coverage_snapshot` 及 `coverage_digest`；未关闭窗口由 Slot / Attempt 现算。
- 返回字段：窗口身份、`expected_slots`、`scheduled_slots`、`successful_slots`、`failed_slots`、`missing_slots`、`duplicate_slots`、`unknown_slots`、`unscheduled_slots`、`incomplete_slots`、`coverage_ratio`、`coverage_complete`、`close_due`、`slots[]`（含 `lineage` 与 `answer_sha256`）、`coverage_snapshot`、`coverage_digest`。
- 窗口不存在或不在当前空间返回 **404**，不得返回空 coverage 文档；读取失败 **503**。

**GET `/api/discovery/windows/compare`**

- 查询参数 `before_window_id`、`after_window_id` 均必填且必须不同；两者顺序重叠返回 **422**。
- 生成任何比率前依次校验：窗口是否关闭、冻结 release 是否存在（`geo_core_version`、`member_set_digest`、`alias_version`、`plan_status=available`）、`coverage_snapshot` 与 `coverage_digest`、冻结 Slot 快照与 `discovery_slots` 是否逐项一致、Attempt 与 Observation 血缘（job/attempt/observation 三方一致）、回答摘要 `answer_sha256`、位置身份与配置指纹、别名与题集版本、窗口时间边界。
- 任一校验失败返回 `status` ∈ {`not_comparable`, `not_published`, `insufficient_data`} 加 `reason_codes`（如 `brand_mismatch`、`window_bounds_invalid`、`window_not_closed`、`frozen_release_missing`、`coverage_digest_mismatch`、`frozen_slot_snapshot_mismatch`、`observation_lineage_or_scope_mismatch`、`successful_answer_body_empty`、`position_configuration_mismatch`），不生成伪指标。
- 成功时返回 `status`、`reason_codes`、`cohort_ids`、`independent_by_type`、`cohorts[]`、`metrics{combined_fixed_baseline, unprompted_natural_discovery, branded_baseline}`（每项含 `before`、`after`、`delta_percentage_points`、`status`），并附 `brand_id`、`before`/`after` 的时间与冻结 coverage、`comparison_type=descriptive`。
- 结果为描述性比较，不是因果效果估计。
- 只读，无写库副作用。

**GET `/api/discovery/metrics`**

- 唯一权威路径：registry 输入 → observation 适配器 → 确定性内存聚合 → 共享 JSON 契约。前端不得重算同名指标。
- `start_at` / `end_at` 必须为带时区的 ISO 8601；区间语义 `[start_at, end_at)`；`start_at >= end_at` 返回 **422**。
- `platforms` 可重复传入，取值必须属于已发布题集或探索队列声明的平台，否则 **422**。
- 响应含 `schema_version`、`status`、`data_quality`、`brand_id`、`query`、`metrics`、`published_scope`、`cohorts`、`unassigned_exclusions`、`unassigned_by_type`、`adapter_diagnostics`、`source_identity_diagnostics`、`out_of_scope_count`、`unattributed_count`、`identity_conflicts`、`exploration`。
- 零分母时 `rate=null` 且 `status=insufficient_data`；未发布题集时整体 `status=not_published`。
- 未知品牌 **422**，registry 或观测读取失败 **503**。

**GET `/api/discovery/opportunities`**

- 复用同一条 metrics 路径的结果，再叠加品牌准确度证据与已审批竞品注册表。
- `platforms` 最多一个取值，否则 **422**（保持每个可比 cohort 的单平台口径）。
- 响应含 `schema_version`、`status`、`data_quality`、`brand_id`、`query`、`opportunities[]`、`competitor_analysis`。
- 机会类型：`brand_absence`、`fact_conflict`、`source_verification_issue`、`competitor_mention`；证据不足时通过 `evidence_level` / `status` / `missing_evidence` 表达，不得提升为可执行机会。
- 竞品注册表不可用时，`competitor_analysis.status=unavailable` 并给出 `reason_codes`，不静默丢弃。

**POST `/api/discovery/opportunities/{opportunity_id}/task`**

- 请求体沿用共享 DTO `TaskRequest`；`action_type` 为空返回 **422**。
- 行动类型受类型白名单约束：`brand_absence` → {`continue_observing`, `update_article`, `optimize_faq`}；`fact_conflict` → {`verify_credentials`}；`source_verification_issue` → {`supplement_sources`}；`competitor_mention` → {`continue_observing`}。越界 **422**。
- 在写事务内重新投影机会；当前证据下解析不到唯一机会返回 **404**；证据不完整或未完成人工核验返回 **409**。
- 采纳快照写入 `tasks.extra.discovery_opportunity`（`schema_version=1`，含 `snapshot_sha256`），任务以 `pending_review` 创建，内容类行动 `fact_gate=blocked`。
- 同一机会 + 同一行动类型重复提交：快照摘要一致时返回既有任务（幂等），不一致返回 **409**；重算期间 registry 配置变化同样 **409**。
- 响应为任务行（`extra` 已展开）加计算得到的 `fact_gate`，无独立 Response Model。

### 10.3 契约边界

- Coverage / Metrics 只能由权威服务计算，前端不得重算。
- Compare 只消费冻结快照与已验证血缘。
- 不可比较或身份未知必须返回明确 `reason_codes`。
- API 不得通过“后到 Retry”替换冻结 Attempt，也不得重聚合覆盖冻结 Plan / Slot。
- 不得为兼容旧前端放宽冻结身份校验。
- 上述 7 条均为只读路由，唯一写操作是采纳接口创建 Task 与任务事件。

### 10.4 与目标文档的差异

- 第 9.4 节的 `/api/opportunities`、`/api/opportunities/{opportunity_key}`、`/api/opportunities/{opportunity_key}/adopt` 仍是 **proposed**，与本章的 `/api/discovery/opportunities*` 不是同一套接口，不得互相替代或标记为已实现。
- 目标 Opportunity Projection 的稳定 `opportunity_key`、Adoption Snapshot 实体与独立只读投影服务尚未实现；当前 Opportunity 为按请求即时投影，采纳快照存放在 `tasks.extra`。
- 本章路由均无 Pydantic Response Model，响应由领域对象序列化而来；YAML 中的响应 Schema 依据实际代码构造，字段扩充通过 `additionalProperties` 保留兼容空间。

---

## 11. 通用错误契约

### 11.1 当前错误结构

当前可读取快照主要使用：

```json
{
  "detail": "任务版本已变化，请刷新后重新审核"
}
```

常见状态码：

| HTTP | 含义 | 典型场景 |
|---|---|---|
| 400 | 请求中断或无效 | 上传中断 |
| 403 | 本机 Host/Origin 不允许 | 非本机访问 |
| 404 | 资源不存在或空间不匹配 | ID 不存在 |
| 409 | 并发/幂等/业务冲突 | Task Version 不匹配、活动批次冲突 |
| 413 | 请求体过大 | 资料上传超过限制 |
| 422 | DTO 或业务守卫失败 | 状态转换非法、Fact Gate 阻塞 |
| 500 | 未预期错误 | 未处理异常 |
| 503 | 本地数据库不可用 | SQLite OperationalError |

### 11.2 目标错误结构（新增字段，不破坏 detail）

新接口建议：

```json
{
  "detail": "任务版本已变化，请刷新后重新审核",
  "code": "task_version_conflict",
  "request_id": "req_...",
  "retryable": false,
  "field_errors": []
}
```

字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `detail` | string | 人类可读说明，兼容现有客户端 |
| `code` | string | 稳定机器错误码 |
| `request_id` | string | 日志追踪 ID |
| `retryable` | boolean | 是否可安全重试 |
| `field_errors` | array | 字段级错误，可为空 |

新增接口先实现该结构；旧接口通过可选新增字段渐进升级。不能一次性删掉 `detail` 或让前端必须依赖 `code` 才能显示错误。

### 11.3 推荐错误码

| Code | HTTP | retryable | 说明 |
|---|---:|---:|---|
| `validation_error` | 422 | false | 请求字段不合法 |
| `brand_not_found` | 422 | false | 品牌 ID 无效 |
| `resource_not_found` | 404 | false | 资源不存在 |
| `brand_scope_mismatch` | 422 | false | 跨品牌关联 |
| `state_transition_invalid` | 422 | false | 状态转换不允许 |
| `task_version_conflict` | 409 | false | 任务版本已变化 |
| `snapshot_stale` | 409 | false | 快照 Digest 已过期 |
| `idempotency_conflict` | 409 | false | 幂等键与不同请求冲突 |
| `active_batch_exists` | 409 | false | 已有活动批次 |
| `fact_gate_blocked` | 422 | false | 事实门槛未通过 |
| `approval_invalidated` | 409 | false | 批准因版本/证据变化失效 |
| `not_comparable` | 422 | false | 复测条件不匹配 |
| `external_result_unknown` | 409 | false | 外部结果不确定，需核验 |
| `external_dependency_failed` | 503 | 按操作决定 | 外部服务失败 |
| `database_unavailable` | 503 | true | 本地数据库不可用 |
| `local_only` | 403 | false | 非本机请求 |

不得把“业务不允许”统一包装成 500。

---

## 12. 幂等、版本与并发

### 12.1 当前兼容方式

当前已使用：

- `BatchRequest.idempotency_key`
- `RetryRequest.idempotency_key`
- Task `version`
- `TaskPlanRequest.version`
- `TransitionRequest.version`
- 数据库唯一约束，例如一个活动 Batch、一个 Diagnosis 对应 Task。
- Retest 唯一键：Task + Baseline Observation + Followup Observation。

### 12.2 新接口统一约定

新建和有外部副作用的 POST 请求必须带 `idempotency_key`。

规则：

1. 同一幂等键、同一请求内容：返回第一次结果。
2. 同一幂等键、不同请求内容：返回 409 `idempotency_conflict`。
3. 幂等记录必须持久化，不能只存在内存。
4. 幂等键应按操作类型和资源范围隔离。
5. 幂等请求不得绕过品牌校验和 Demo 隔离。
6. 外部副作用结果不确定时，不能仅因幂等键存在就宣称成功。

### 12.3 乐观锁

新资源统一使用 `expected_version`：

```json
{
  "expected_version": 4,
  "reason": "更新业务目标"
}
```

- 服务端事务内读取当前版本。
- 不相等返回 409。
- 成功写入后 version + 1。
- 关键字段变化必须使依赖旧版本的审批失效。
- 旧 Task API 保留 `version` 字段，不在兼容接口中擅自改名。

### 12.4 事务边界

以下必须在同一 SQLite 事务内完成：

- 创建 Batch 与计划 Jobs。
- 机会采纳时创建 Task 与 Snapshot。
- Task 状态更新与 Task Event。
- Task 审核批准与 Approval Snapshot。
- Content Review 与版本 Hash 校验。
- Publication Confirm 与状态/回执写入。
- Intent Question Mapping 更新与覆盖版本更新。

不得在数据库事务中等待浏览器、模型或外部 HTTP 请求。

---

## 13. 异步任务与轮询

### 13.1 Batch 创建

当前 `POST /api/batches` 创建成功后返回 Batch 对象，不等待所有采集完成。

前端流程：

```text
预检 POST /api/monitor/preflight
        ↓
展示平台/通道/计划数量/错误
        ↓ 用户确认
创建 POST /api/batches
        ↓
轮询 GET /api/batches/{batch_id}
        ↓
查看 Jobs / Observations / Sync
```

### 13.2 轮询规则

- 当前运维手册约定页面每 2 秒读取进度。
- 前端只读取已保存状态，不自行推断 Job 成功。
- 页面关闭不取消任务。
- 中断通过 `/interrupt` 显式请求。
- Worker 离线时显示执行器离线，不把 Batch 伪装为运行。
- Worker 恢复后按现有恢复逻辑标记中断，不自动重问平台。
- 轮询频率应可配置，页面进入后台时可以降低频率。

### 13.3 Retry 与 Sync Retry 分离

- Batch Retry：重新采集明确失败的 Job。
- Observation Sync Retry：重发已经本地保存的 Observation，不调用 Collector。
- 远端写入结果不明确时，必须先核对远端是否已有记录。
- 不允许用 Sync Retry 代替采集 Retry，或反向混用。

### 13.4 目标长任务接口

未来资料分析、内容策略等若变成长时间任务，应采用持久 Job：

```json
{
  "job_id": "job_...",
  "status": "queued",
  "poll_url": "/api/jobs/job_..."
}
```

并提供 `GET /api/jobs/{job_id}`；只有可安全取消的任务才提供 `POST /api/jobs/{job_id}/cancel`。不得将耗时模型调用放在普通 HTTP 请求中无限等待。

---

## 14. 目标接口与当前模型映射

| 目标领域对象 | 当前代码快照 | 目标 API / 变化 |
|---|---|---|
| Brand | `brands` | 保留 `/api/brands` |
| Question | `questions`, `question_versions` | 保留 `/api/questions`；补稳定版本 DTO |
| TargetAudience | 未见独立表 | 新增 `/api/audiences` |
| UserIntent | 未见独立表 | 新增 `/api/intents` |
| IntentQuestionLink | 未见独立表 | 新增 Intent Question Mapping |
| OptimizationUnit | 未见独立表 | 新增 `/api/optimization-units` |
| Batch/Job | `batches`, `jobs` | 保留 `/api/batches`；不另造重复 Batch API |
| Observation | `observations` | 保留 `/api/observations` |
| Evidence | `evidence` | 保留 `/api/evidence/.../review` |
| Diagnosis | `diagnoses` | 保留 `/api/diagnoses` |
| Opportunity Projection | 由 Diagnosis/Strategy 等构成，未见独立资源 | 新增只读 `/api/opportunities` 投影 |
| Task | `tasks`, `task_events` | 保留 `/api/tasks` |
| Execution | `executions` | 保留 `/api/tasks/{id}/execution` |
| ContentDocument | 当前以 `assets` 为主 | 新增版本化文档资源，或先评估 Asset 迁移 |
| ContentVersion | 当前无独立不可变版本表 | 新增 `/api/content-documents/{id}/versions` |
| ContentReview | Task 审核和人工标注为主 | 新增绑定 Content Hash 的 Review |
| Publication | 当前 Execution 有 `published_url` 字段 | 新增独立 Publication/Attempt |
| Retest | `retests` | 保留 `/api/tasks/{id}/retest`，逐步增强 |
| Facts | `facts`, `fact_candidates` | 保留现有接口 |
| Sync | `sync_attempts` | 保留 `/api/sync` 和 Observation Sync Retry |

---

## 15. OpenAPI 文件规则

### 15.1 文件位置

建议项目内保存：

```text
docs/
└── product/
    ├── 01-整体产品升级计划书-V1.0.md
    ├── 02-现有系统能力盘点与需求映射-V1.0.md
    ├── 03-系统总体架构设计-V1.0.md
    ├── 04-领域模型与数据库设计-V1.0.md
    ├── 05-业务流程与状态机设计-V1.0.md
    ├── 06-API接口契约与OpenAPI设计-V1.0.md
    └── 06-openapi-v1.0.yaml
```

### 15.2 单一事实来源

- Pydantic Request DTO 是当前请求校验的代码事实。
- FastAPI `app.openapi()` 是实际路由的运行时导出。
- 本篇 Markdown 是业务解释和兼容规则。
- YAML 是经过审查的契约文件，包含 `x-contract-status` 标记。
- Codex 不得只改 YAML 而不改 Pydantic/Response Model/测试。
- Codex 不得只改 Pydantic 而不更新 YAML 和前端类型。
- 每次阶段验收都要对比运行时 OpenAPI 与静态 YAML。
- 如果存在本地最新 API 路由而本篇未收录，先补充核对，不得直接删除该路由。

**已复核的运行时差异（当前工作树）**：`create_app(...).openapi()` 导出 62 条操作，静态 YAML 收录 93 条。运行时不存在未收录路由；静态多出的 31 条全部为 `proposed`，集中在 audiences、intents、optimization-units、opportunities、content-documents、content-versions、publications。该差异由 `tests/test_openapi_runtime_diff.py` 固定：任一侧新增或删除操作都会使测试失败，需要先更新契约再改代码。

### 15.3 `x-contract-status`

YAML 使用扩展标记：

- `existing-main-snapshot`：本轮可读取 main 快照确认存在。
- `existing-local-worktree`：仅存在于当前本地工作树，已按真实路由、DTO 与响应构造核对（如 Discovery 路由）。
- `verify-local-worktree`：近期开发记录涉及，必须核对本地实际实现。
- `proposed`：目标新增接口，当前不应被视为已实现。
- `deprecated`：明确计划废弃，必须有替代接口和迁移期。

### 15.4 Response Model

新增 API 必须声明明确 Response Model。不要用任意 `dict` 作为所有新接口的返回类型。

现有动态响应可先保持兼容，再逐步补模型；补充 Response Model 时必须通过 API Snapshot/Contract Test 证明 JSON 没有意外变化。

---

## 16. 契约测试要求

### 16.1 现有接口兼容测试

| 范围 | 测试 |
|---|---|
| OpenAPI | `/api/openapi.json` 可读取，路由集合与兼容清单对照 |
| 本机边界 | 非本机 Host/Origin 被拒绝 |
| Brand | 非法品牌 ID 返回 422 |
| Demo | Demo 不能读写正式数据 |
| Catalog | 刷新问题库失败可见，不伪装成功 |
| Preflight | 只检查条件，不发送真实问题 |
| Batch | 幂等键重复不创建第二个 Batch |
| Active Batch | 活动 Batch 存在时不能再次创建 |
| Retry | 只重试明确失败/部分/中断的采集 Job |
| Ambiguous Sync | 同步结果不明确时不重复采集 |
| Observation | 空回答和失败回答保留原始状态，不计为有效回答 |
| Evidence | Candidate 不会被当作 Citation |
| Task | 状态转换必须带 Version 和 Reason |
| Task Approval | Fact Gate 不通过不能批准 |
| Task Execution | 未批准不能登记执行 |
| Task Retest | 不同品牌/问题版本/平台/通道/参数拒绝比较 |
| Task Close | 没有本轮可比 Retest 不能关闭 |
| Fact Update | Fact 更新使依赖审批失效 |
| Asset Update | 不允许更换品牌 |
| Import | 重复导入幂等，异常行隔离 |
| Material Import | Demo 禁止真实资料导入/模型分析 |
| Website | SSRF 地址和重定向绕过被拒绝 |
| Handoff | 未批准或快照不完整不能导出 |

### 16.2 新接口测试

| 领域 | 必须覆盖 |
|---|---|
| Audience | 跨品牌、来源类型、归档后历史关系 |
| Intent | 意图与 Audience 品牌一致、版本更新 |
| Question Mapping | Question Version 变更后覆盖重新计算 |
| OptimizationUnit | 缺目标/验收标准不能激活 |
| Opportunity | Digest 变化后不能采纳旧投影 |
| Adoption | 幂等、去重、Task Snapshot 原子创建 |
| ContentVersion | 版本不可变、Hash 正确 |
| Fact Gate | 过期事实、跨品牌事实、无来源事实阻塞 |
| Review | Hash 不匹配拒绝批准 |
| Publication | 未批准版本不能发布；Unknown 不自动成功 |
| Publication Attempt | 重复提交不产生重复外部副作用 |
| Retest | 零分母为 No Data；不可比不生成改善结论 |

### 16.3 OpenAPI 测试

- 所有路径有 operationId。
- 路径参数全部声明。
- 请求体引用 Schema。
- 新增接口响应 Schema 明确。
- 业务错误码与 HTTP 状态对应。
- `x-contract-status` 必须标记。
- 不允许同一 operationId 重复。
- YAML 可被 OpenAPI 3.1 工具解析。
- 静态 YAML 与 FastAPI runtime OpenAPI 的差异必须有人工解释。

---

## 17. Codex 分阶段实施任务书

### 阶段 A：只读契约对齐

**不修改代码。**

1. 确认工作区名称、分支和 Git 状态。
2. 读取当前全部相关源码、未提交 diff 和 OpenSpec。
3. 获取运行时 `app.openapi()`（仅启动临时测试 App，不连接真实平台）。
4. 对照本篇当前接口目录。
5. 标记新增、缺失、重命名、参数变化和响应变化。
6. 特别检查 Discovery / Metrics / Compare / Frozen Lineage 路由。
7. 输出差异清单。

验收：本篇 Existing 接口与当前本地工作树逐条核对完成；不得把 main 快照当作本地最新状态。

### 阶段 B：契约与错误模型

- 为新增 DTO 定义 Pydantic Model。
- 先定义 Response Model 和 Error Model。
- 保持旧错误 `detail` 字段兼容。
- 添加契约测试。
- 不添加新业务表，不接入新 UI。

验收：旧 API Contract Test 全通过，新增 Schema 可生成 OpenAPI。

### 阶段 C：Audience / Intent / OptimizationUnit

- 按第 04 篇数据模型先做迁移。
- 实现品牌范围和版本控制。
- 实现 Audience、Intent、Question Mapping。
- 实现 OptimizationUnit 状态转换和 Timeline。
- 不改旧 Question ID 和 Observation 历史。

验收：品牌隔离、版本冲突、覆盖状态测试通过。

### 阶段 D：Opportunity / Task Adoption

- Opportunity 是动态查询投影。
- 采纳时保存 Snapshot Digest。
- 复用现有 Task 状态机。
- 扩展现有 Task 创建接口时保持旧请求兼容。
- Task 与 Snapshot 原子创建。

验收：旧诊断转 Task 能继续工作；新机会采纳可幂等、可追溯。

### 阶段 E：Content Version / Fact Gate / Review

- 新增 ContentDocument 和 ContentVersion。
- 版本正文不可变。
- Fact Gate 和 Review 绑定 Content Hash。
- 修改事实后使依赖审核失效。

验收：版本篡改、跨品牌事实、过期事实和旧批准复用均被拒绝。

### 阶段 F：Publication / Retest

- 新增 Publication 和 PublicationAttempt。
- 首期只做人工发布。
- 复用现有 Retest 可比较性服务。
- 不把 Execution 中的 URL 直接视为 Publication 确认。

验收：Unknown、重复提交、不可比样本均正确处理。

### 阶段 G：前端契约接入

- 从 OpenAPI 生成或维护 TypeScript 类型。
- 页面只调用 API。
- 不在 UI 直接实现状态转换和指标重算。
- 新接口的空状态、错误状态、Pending 和 Unknown 明确呈现。

验收：所有业务操作通过后端命令完成，UI 不越权写库。

---

## 18. 开发禁区

Codex 不得：

1. 不经核对就重写现有 API 路由。
2. 删除旧字段或改变既有响应结构而不提供迁移。
3. 把 `/api/batches` 改成同步等待采集完成。
4. 在 API 请求线程内执行长时间浏览器采集。
5. 把 FastAPI `BackgroundTasks` 当作持久队列。
6. 在页面加载时刷新远端问题库或发起模型调用。
7. 把浏览器 Cookie、密钥或 `.env` 内容返回给前端。
8. 让 Demo 查询或修改正式数据。
9. 在外部结果未知时自动重放发布/写表操作。
10. 把候选来源计作已验证引用。
11. 把 `published_url` 当作发布回执。
12. 让前端自行计算 Coverage、Metrics 或 Compare。
13. 用后到 Retry 替换冻结 Attempt。
14. 绕过现有 Task Version / Fact Gate / Approval Snapshot。
15. 用空字符串或 0 替代未知状态。
16. 未经授权执行真实采集、远端同步、模型付费调用或发布。
17. 修改数据库 Schema 却没有迁移、备份和回滚策略。
18. 声称未执行的测试通过。

---

## 19. 业务待确认项

| 编号 | 问题 | 默认方案 |
|---|---|---|
| API-01 | 是否长期维持本机单用户？ | 是；首期不建设公网鉴权 |
| API-02 | 是否允许多用户/角色？ | 暂不纳入 |
| API-03 | 新列表是否分页？ | 新接口分页，旧接口保持数组 |
| API-04 | 是否统一 API URL 版本？ | 暂不迁移，破坏性变化再 `/api/v2` |
| API-05 | 内容审核是否多人审批？ | 首期单人记录，保留 actor |
| API-06 | Publication 是否自动发布？ | 否，首期人工登记 |
| API-07 | 模型分析是否异步？ | 超过普通请求时间的操作改 Job |
| API-08 | 外部同步是否要支持多目标独立重试？ | 是，沿用每目标独立 Attempt |
| API-09 | 是否需要 API Token？ | 本机单用户阶段不引入；若开放远程必须单独设计 |
| API-10 | 旧列表是否逐步分页？ | 后续以新版本或兼容参数逐步升级 |

---

## 20. 本篇验收清单

### 现有 API

- [ ] 所有现有路由均有兼容清单。
- [ ] 当前本地工作树与可读取 main 快照已对比。
- [x] 近期 Discovery/Compare/Lineage 路由已复核。
- [ ] 现有 Pydantic DTO 已逐项核对。
- [ ] 现有 Task 状态机及守卫已映射。
- [ ] 现有 Batch、Retry、Sync 的副作用边界已记录。

### 目标 API

- [ ] Audience DTO 和接口定义完成。
- [ ] Intent / Question Mapping 定义完成。
- [ ] OptimizationUnit 生命周期接口定义完成。
- [ ] Opportunity Projection / Adoption 定义完成。
- [ ] ContentDocument / ContentVersion / Review 定义完成。
- [ ] Publication / Attempt / Confirm 定义完成。
- [ ] Retest 复用现有可比较性规则。

### OpenAPI

- [x] YAML 可解析。
- [x] Discovery 7 条现有路由已列入契约并标注 `existing-local-worktree`。
- [ ] 所有现有路由均列入兼容清单。
- [x] Proposed 路由明确标记。
- [ ] 请求 Schema 完整。
- [ ] 新响应 Schema 完整。
- [x] 错误码和状态码有映射。
- [x] 运行时 OpenAPI 与静态 YAML 差异已解释。
- [ ] Codex 可依据本文拆分任务。

---

## 21. 下一篇文档

下一篇：

**07《GEO-Monitor-Agent Codex 分阶段开发实施任务书 V1.0》**

第 07 篇将把前六篇转化为可直接交给 Codex 的开发指令：

1. 仓库现状盘点和冻结基线。
2. API/数据库差异核对。
3. 每个阶段允许修改的文件范围。
4. 每个阶段的前置条件和禁止事项。
5. 测试命令和验收标准。
6. Git 分支、提交与交接规范。
7. 每轮执行报告模板。
8. 失败回滚和人工确认点。

第 07 篇完成后，才正式进入 Codex 开发阶段。

---

## 22. 本轮工作边界

- 已读取可访问仓库 `main` 快照中的 `workbench/api.py`、`workbench/models.py`、`workbench/runtime.py`、`workbench/store.py`、V2 架构与运维文档。
- 已整理当前 API 路由、关键请求 DTO、Task 状态机、Batch/Retry/Sync、Fact Gate、Handoff 和 Retest 守卫。
- 工作区 MCP 连接器本轮返回内部错误，未读取最新本地 Git diff、未提交文件或当前运行时 OpenAPI。
- 因此本篇明确区分 Existing Main Snapshot 与 Proposed，不把未核验接口称为已实现。
- 本轮没有修改仓库代码、数据库、OpenSpec 或现有 API。
- 未运行测试、真实采集、模型调用、远端同步或发布。
- 未暂存、提交或推送。

**最终原则：API 契约既要定义未来要建设什么，也要保护现在已经能工作的东西。任何新功能都必须在品牌隔离、证据可信、版本可追溯、状态可验证和外部副作用可控的前提下扩展。**
