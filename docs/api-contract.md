# GEO-Monitor-Agent HTTP API Contract

**版本：** Draft v0.1
**基线：** `main` / `e9c98ab` / 2026-11-02 当前工作树
**状态：** 待契约测试验证
**适用范围：** 本地 GEO Monitor Workbench HTTP API

## 1. 文档说明

本文描述当前代码实际实现的 HTTP 接口，而非全部未来设计目标。

主要依据：

- `workbench/api.py`：FastAPI 路由、校验与异常处理
- `workbench/models.py`：Pydantic 请求模型
- `workbench/runtime.py`：监测、批次、覆盖率与采集状态
- `workbench/store.py`：SQLite 数据模型与持久化
- `workbench/discovery_opportunities.py`：机会生成
- `core/discovery_metrics_contract.py`：Discovery JSON 响应
- `core/discovery_metric_aggregation.py`：窗口比较
- `workbench/material_imports.py`：资料导入
- `scripts/workbench.py`：服务启动、停止与 SPA 路由
- `web/src/api.ts`、`types.ts` 及页面组件：前端消费契约

本文件记录当前工作树行为。部分源码未提交，后续变更须同步更新。

本文件不把未显式约束的字段、HTTP 状态、顺序、并发行为或安全属性推断成保证。

## 2. 通用 HTTP 契约

### 2.1 服务位置与路由

默认启动地址：

`http://127.0.0.1:8765`

所有业务 API 使用 `/api` 前缀。

FastAPI 自动注册的文档路由：

- `GET /api/docs`：Swagger UI
- `GET /api/openapi.json`：OpenAPI JSON
- `GET /redoc`：ReDoc UI（FastAPI 默认路由）
- `GET /docs/oauth2-redirect`：Swagger OAuth 回调页（FastAPI 默认路由）

服务入口 `scripts/workbench.py serve` 额外注册：

- `POST /api/control/stop`
- `GET /{path:path}`：前端 SPA 回退路由
- `/assets/*`：仅前端构建资源存在时挂载

业务接口默认接收 JSON 请求体并返回 JSON。

没有统一的业务响应 envelope。不同接口直接返回数组、数据库记录、状态对象或聚合对象。

### 2.2 请求与参数

除特别说明外：

- 查询参数通过 URL 传递。
- POST 请求体使用 JSON。
- 路径 ID 类型为字符串。
- 未指定额外字段限制的 ID 不代表允许任意长度或内容；此处尚无统一 ID 格式契约。
- 所有继承 `Request` 的 Pydantic 模型使用 `extra="forbid"`。
- 请求模型对字符串启用首尾空白清理。
- Pydantic 的类型转换细节以实际运行版本和生成的 OpenAPI 为准，尚未定义统一 strict-mode 策略。
- 不存在统一分页、排序、总记录数和游标规范。
- 列表接口大多返回完整数组；排序以具体实现为准，不推断为全局稳定排序。

### 2.3 HTTP 状态码

| 状态码 | 当前已确认语义 |
| --- | --- |
| `200` | 成功处理 HTTP 请求；可能返回业务不可比较、不可用或数据不足状态 |
| `400` | 已明确捕获的资料上传中断 |
| `403` | Host 无效、非本机 Host 或 Origin 不符合本机同源限制 |
| `404` | 不存在或当前模式不可见的资源，或不存在的 API 路由 |
| `405` | 方法不匹配，由框架处理 |
| `409` | `ConflictError`、部分批次冲突、任务快照变化或并发/版本冲突 |
| `413` | `/api/material-imports*` POST 请求超过 36 MB |
| `422` | Pydantic 请求校验、业务 `ValueError`、显式参数或状态不合法 |
| `503` | SQLite OperationalError 或部分 Discovery 数据源/注册表不可用 |
| `500` | 未捕获异常可能导致；没有统一的公开错误响应规范 |

未发现独立的登录认证流程或标准 `401` 业务契约。

默认接口未显式声明 `201 Created`、`202 Accepted` 或 `204 No Content`。不能把创建成功推断为 `201`。

### 2.4 错误响应

常见形态：

```
{
  "detail": "错误描述"
}
```

当前处理规则：

- `RequestValidationError`：`422`，`detail` 为中文字段路径提示。
- `ValueError`：`422`，`detail` 为异常消息。
- `ConflictError`：`409`，`detail` 为异常消息。
- `sqlite3.OperationalError`：`503`，返回固定的本地数据库不可用提示。
- `HTTPException`：保留具体端点的状态码与 `detail`。
- 未覆盖的异常：响应形状及日志行为待确认。

**非保证：** 错误消息文字不是稳定的机器可读错误码。客户端不可依赖中文消息逐字匹配进行业务分支判断。

### 2.5 本地安全边界

`workbench/api.py` 的 HTTP 中间件执行以下检查：

1. Host 解析后必须属于 `localhost`、`127.0.0.1` 或 `::1`。
2. 存在 `Origin` 时，协议须为 HTTP(S)，主机须为本机，且 Origin 的 netloc 必须与请求 Host 相同。
3. Host/Origin 不合法返回 `403`。
4. 未携带 Origin 的请求不因缺少 Origin 自动拒绝。

`serve` 默认只绑定 `127.0.0.1`。

当前未发现：

- 用户账号登录及角色权限
- Bearer token 或 API key 鉴权
- 独立的 CSRF token 校验
- 全局速率限制
- 通用请求体大小限制
- 多租户权限模型

因此只支持“本机私有工作台”安全假设，**不支持直接公网部署的安全保证**。

### 2.6 Demo 与正式环境

运行参数 `--demo` 使用隔离演示模式。启动器默认采用不同数据库路径：

- 正式：`data/workbench/geo.db`
- 演示：`data/workbench-demo/geo.db`

`bind_workspace_mode` 通过 `runtime_state.workspace_mode` 限制数据库模式混用，并检查历史问题、观测的 `is_mock` 标记。

主要业务列表和详情由 `listing()`、`require()` 实施模式过滤。Discovery 窗口与观测查询还使用 `batches.is_mock` 或 `observations.is_mock` 约束。

Demo 下明确拒绝：

- 正式历史导入
- 真实品牌资料的本地导入
- 真实官网资料导入
- 将资料发送真实模型分析
- 真实事实来源扫描

Demo 是数据库与演示数据隔离模式，不是通用网络沙箱。Demo 监测使用模拟采集；代码明确阻止资料导入、资料 AI 分析和正式历史导入，但不能据此推断所有路由都不会访问网络或调用模型。`POST /api/website-seo/scans` 可能抓取外部网站，`POST /api/content-strategy/generate` 在模型配置可用时可能调用模型。对这些入口做测试必须注入网络/模型替身，并禁止真实外部调用。

**限制：** 部分数据表没有 `is_mock` 列，不能仅靠记录字段证明完整隔离。独立数据库路径是关键安全前提。所有接口的跨模式读写仍须经过对抗性测试。

### 2.7 数据和版本规则

支持的品牌 ID：

`hongdetang`、`hepu`、`mediste`

监测模式：

`web`、`api`、`mixed`

Discovery 指标 JSON 使用 `schema_version: 1`。

Discovery 窗口比较不等同于自动化效果归因。复测结果也不能直接证明内容行动导致指标变化。

数据库返回对象可能包含 `extra` 展开后的业务字段。当前大部分响应未声明 Pydantic `response_model`，因此不是严格封闭的字段集合。

## 3. 通用请求模型

以下字段类型及限制由 `workbench/models.py` 确认。

### 3.1 MonitorRequest

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `brand_ids` | `BrandId[]` | 必填，至少 1 项 |
| `platforms` | `string[]` | 必填，至少 1 项 |
| `scene` | `string\|null` | 可选 |
| `mode` | `web\|api\|mixed` | 默认 `web` |
| `sync_remote` | `boolean\|null` | 可选，默认 null |

`sync_remote` 省略时遵循工作区默认策略；显式 `false` 表示不请求远程同步。Demo 强制禁用远程同步。

平台是否实际可用由运行时 preflight 决定，不仅由字符串校验决定。

### 3.2 BatchRequest

继承 `MonitorRequest`，增加：

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `idempotency_key` | string | 必填，1–160 字符 |
| `window_end_at` | datetime\|null | 可选，必须明确时区并晚于创建时间 |

时间解析后归一化为 UTC。

### 3.3 任务模型

`TaskRequest`：

- `action_type`：可选 `ActionType`

`ActionType` 枚举：

`create_article`、`update_article`、`improve_product`、`verify_credentials`、`optimize_faq`、`competitor_diagnosis`、`supplement_sources`、`continue_observing`、`no_action`、`publish_existing`、`organize_topic`、`defer`、`optimize_website`

`TransitionRequest`：

- `status`：必填，任务状态枚举
- `reason`：必填，1–4000 字符
- `version`：必填，整数且至少为 1

任务状态：

`pending_review`、`approved`、`in_progress`、`awaiting_acceptance`、`awaiting_retest`、`closed`、`deferred`、`rejected`、`blocked`

`ExecutionRequest`：

- `summary`：必填，1–20000 字符
- `artifact_path`：可选字符串
- `published_url`：可选 HTTP(S) URL
- `content_version`：可选字符串
- `version_group`：可选字符串

`RetestRequest`：

- `baseline_observation_id`：必填非空字符串
- `followup_observation_id`：必填非空字符串
- `summary`：可选字符串

`TaskPlanRequest`：

- `version`：必填，整数 ≥1
- `required_fact_ids`：字符串数组，默认空
- `publish_query`：可选字符串
- `publisher_mode`：`official` 或 `affiliated_distribution`，可选
- `content_job`：`brand_knowledge`、`consumer_education`、`channel_acquisition`、`manufacturing_service`，可选
- `conversion_owner`：三个品牌 ID 或 `none`，可选
- `information_gain`：可选字符串
- `content_brief`：可选对象，内部结构未由请求模型完全封闭

### 3.4 事实和资产模型

`FactRequest`：

- `brand_id`：必填 BrandId
- `subject`：可选字符串
- `claim`：必填，1–20000 字符
- `source_url`、`source_note`：可选
- `status`：`draft` 或 `verified`，默认 `draft`
- `valid_until`：可选 ISO 日期字符串

`verified` 必须有来源链接或核验凭证。

`FactCandidateScanRequest`：

- `brand_id`：必填 BrandId

`FactCandidateAcceptRequest`：

- `subject`：可选字符串
- `claim`：可选，给定时为 1–20000 字符

`AssetRequest`：

- `brand_id`、`title`、`kind`：必填
- `title`：1–1000 字符
- `kind`：`article`、`product`、`faq`、`video`
- `url`、`body`、`updated_at`、`review_due`、`topic`、`content_version`：可选
- `source_ownership`：`unknown`、`owned`、`third_party`，默认 `unknown`
- `status`：`active`、`draft`、`archived`，默认 `active`
- `user_questions`、`key_information`：可选数组，各最多 30 项
- `reviewed_fact_ids`、`publications`：可选数组，各最多 50 项
- `geo_citable`：可选布尔值

### 3.5 人工核验模型

`ObservationReview`：

- `category_terms`：字符串数组，默认空
- `missing_product_fields`：字符串数组，默认空
- `fact_conflicts`：`Record<string,string>[]`，默认空
- `reason`：必填非空字符串

事实冲突项实际业务规则要求 `fact_id`、`claim`，且须对应同品牌有效核验事实，冲突片段必须出现在原回答中。

`EvidenceReview`：

- `kind`：`candidate`、`body_link`、`citation`、`unknown`，可选
- `source_ownership`：`unknown`、`owned`、`third_party`，可选
- `answer_quote`：可选字符串
- `verification_status`：必填，`unverified`、`verified`、`invalid`、`contradicted`、`broken`
- `quote`：可选字符串
- `reason`：必填非空字符串

确认真实引用与已核验来源还需满足 URL、引用正文等服务端条件。

### 3.6 内容策略模型

`DiagnosisRequest`：

- `brand_id`：可选 BrandId

`ContentStrategyRequest`：

- `brand_id`：必填 BrandId
- `objective`：`brand_awareness`、`category_association`、`product_explanation`、`b2b_partnership`、`content_improvement`，默认 `brand_awareness`
- `channels`：字符串数组，最多 8 项
- `max_tasks`：整数 1–10，默认 5

`StrategyIdeaUpdateRequest`：

- `title`：必填，1–300 字符
- `action_type`：必填 ActionType
- `priority`：`high`、`medium`、`low`
- `rationale`：必填，1–4000 字符
- `content_brief`：必填对象
- `review_state`：`pending_review`、`approved`、`rejected`，默认 `pending_review`

批准时，Brief 必须包含非空的角度、标题、提纲、信息增量、资料、渠道、验收及复测条件。

### 3.7 导入与网站模型

`ImportRequest`：

- `source`：必填，`feishu_v1`、`feishu_v2`、`wecom`、`geo_article_writer`、`geo_writer_distribution`、`local_content_archive`
- `records`：对象，默认空；内部记录列表的完整业务结构由导入适配器解释

`WebsiteScanRequest`：

- `brand_id`：必填
- `url`：必填，8–2048 字符
- 未带 HTTP(S) 前缀的字符串自动补 `https://`
- 最终必须是无凭据的 HTTP(S) 地址

`WebsiteTaskRequest`：

- `finding_index`：必填，非负整数

`RetryRequest`：

- `idempotency_key`：必填，1–160 字符

### 3.8 Material Import 模型

`MaterialLocalRequest`：

- `brand_id`：必填 BrandId
- `files`：必填，1–100 个 `MaterialFileRequest`

每项包含：

- `path`：1–1024 字符，相对路径
- `content_base64`：最多 14,000,000 字符

`path` 的长度由请求模型校验；相对路径、目录穿越等语义由导入阶段的 `material_imports.safe_path()` 校验。路径或解析错误可能按文件写入批次 `errors` 并形成部分成功的 HTTP `200` 响应；只看 HTTP 状态码不能判断每个文件是否导入成功。

`MaterialReviewRequest`：

- `asset_ids`：字符串数组，最多 10,000
- `fact_ids`：字符串数组，最多 10,000
- `decision`：`accept` 或 `reject`，必填
- `confirm_updates`：布尔值，默认 false

`MaterialAnalyzeRequest`：

- `confirm`：布尔值，默认 false
- `source_ids`：字符串数组，最多 100

文件解析限制包括：每文件最多 10 MiB、每批最多 25 MiB、HTTP 请求最多 36 MiB；仅支持 MD、TXT、PDF、DOCX，另有解压、页数与提取字符数限制。

## 4. 接口清单

本节每个端点均描述实际请求和响应。没有额外标注时成功状态为 `200`。

### 4.1 服务与基础数据

| 方法 | 路径 | 参数/请求体 | 成功响应 | 主要错误 |
| --- | --- | --- | --- | --- |
| GET | `/api/health` | 无 | `{status,demo,worker_alive}` | DB 不可用、未捕获错误 |
| GET | `/api/brands` | 无 | `Brand[]`，含 `id,name,color` | 通用边界 |
| GET | `/api/capabilities` | 无 | 平台、模式、场景、问题数、数据源与同步配置状态 | 配置读取异常 |
| POST | `/api/catalog/refresh` | 无必填请求体 | 刷新后的 capabilities 对象 | `422`、外部来源/配置异常 |
| GET | `/api/questions` | `brand_id?`, `scene?` | `Question[]` | 无效品牌 `422` |
| GET | `/api/overview` | `brand_id?` | `{metrics,brands,trend,recent_batches,issues,tasks,last_monitored_at?,demo,...}` | `422`、DB 错误 |

`GET /api/overview` 返回的是一般工作台运营指标；Discovery 的版本化固定基线指标使用独立端点。

`POST /api/catalog/refresh` 在正式模式可能访问配置的远程问题库，属于具有外部副作用风险的操作，不应被归类为纯本地只读接口。

### 4.2 监测和批次

| 方法 | 路径 | 参数/请求体 | 成功响应 | 主要错误 |
| --- | --- | --- | --- | --- |
| POST | `/api/monitor/preflight` | `MonitorRequest` | `{ok,question_count,planned,planned_by_platform,errors,warnings,platforms,sync_targets}` | `422` |
| POST | `/api/batches` | `BatchRequest` | 新建或幂等复用的 Batch 对象 | `409`、`422` |
| GET | `/api/batches` | `brand_id?` | `Batch[]` | `422` |
| GET | `/api/batches/{batch_id}` | 路径 ID | Batch 对象，额外 `jobs[]` | `404` |
| POST | `/api/batches/{batch_id}/interrupt` | 路径 ID | 更新后 Batch 对象 | `404`、`422` |
| POST | `/api/batches/{batch_id}/retry` | `RetryRequest` | 新建或复用的 Batch 对象 | `404`、`409`、`422` |

Batch 的主要字段包括：

`id,status,planned,completed,failed,current_platform,error,created_at,started_at,finished_at,brand_ids,platforms,mode,is_mock,sync_status`

并可能包含：

`parent_batch_id,sync_remote,sync_targets,jobs` 及其他扩展字段。

业务规则：

1. 同一 `idempotency_key` 可返回已有批次，而非总创建新批次。
2. 同一数据库通常只允许一个 queued/running 活动批次。
3. 重试仅适用于特定失败、部分成功或中断状态。
4. `window_end_at` 用于创建冻结 Discovery 计划窗口；不表示保证执行完成。
5. Preflight 的 `ok=false` 是正常 JSON 业务结果，通常不以 HTTP 4xx 表示。
6. 存在显式窗口结束时间时，创建批次对某些 preflight 失败采取保留失败批次/冻结窗口的逻辑，不能把 `200` 等同于已安排实际采集。
7. 批次创建成功只是持久化与排队，不代表采集完成或远程同步成功。

状态码边界：已有 `idempotency_key` 的重放通常返回 `200` 并复用已有 Batch；存在其他 queued/running 批次但使用新幂等键创建时，Runtime 抛出 `ValueError` 并返回 `422`；请求字段校验失败也为 `422`。API 捕获 `RuntimeError` 或 `sqlite3.IntegrityError` 时返回 `409`，因此不能把“重复/冲突批次”一概写成 `409`。Retry 的业务状态不允许同样返回 `422`。

### 4.3 观测与同步

| 方法 | 路径 | 参数/请求体 | 成功响应 | 主要错误 |
| --- | --- | --- | --- | --- |
| GET | `/api/observations` | `brand_id?`, `platform?`, `batch_id?` | `Observation[]` | `422` |
| GET | `/api/observations/{observation_id}` | 路径 ID | Observation，附 `evidence[]`,`diagnoses[]` | `404` |
| POST | `/api/observations/{observation_id}/sync` | 路径 ID | Runtime 补同步结果 | `404`、`422`、外部同步失败 |
| POST | `/api/observations/{observation_id}/review` | `ObservationReview` | 更新后的 Observation 详情 | `404`、`422` |
| POST | `/api/evidence/{evidence_id}/review` | `EvidenceReview` | 更新后的 Evidence | `404`、`422` |
| GET | `/api/sync` | `brand_id?` | `{id,brand_id,sync_status,sync_error,attempts[]}[]` | `422` |

Observation 主要字段：

`id,brand_id,question,question_id,question_version,platform,channel,answer,status,collected_at,is_mock,score,exposure,sync_status`

可能包含：

`batch_id,job_id,requested_model,effective_model,requested_deep_mode,effective_deep_mode,requested_web_search,effective_web_search,capture_settings,effective_config_fingerprint,alias_version,geo_core_version,raw_record`。

人工核验会保留 review history，并可能使引用事实的任务重新进入审核流程。

补同步可能访问远程表格，不能在无替身环境执行。

### 4.4 诊断与内容策略

| 方法 | 路径 | 参数/请求体 | 成功响应 | 主要错误 |
| --- | --- | --- | --- | --- |
| GET | `/api/diagnoses` | `brand_id?` | Diagnosis[]，补充 `platform,question` | `422` |
| POST | `/api/diagnoses/run` | `DiagnosisRequest` | 诊断服务结果 | `422`、DB 错误 |
| POST | `/api/diagnoses/{diagnosis_id}/task` | `TaskRequest` | Task 对象 | `404`、`422`、冲突 |
| GET | `/api/content-strategy` | `brand_id?` | `ContentStrategyIdea[]` | `422` |
| POST | `/api/content-strategy/generate` | `ContentStrategyRequest` | `ContentStrategyRun` 对象 | `422`、AI/配置相关错误 |
| POST | `/api/content-strategy/{idea_id}/update` | `StrategyIdeaUpdateRequest` | 更新后 Idea 对象 | `404`、`422` |
| POST | `/api/content-strategy/{idea_id}/task` | 无必填请求体 | Task 对象 | `404`、`422` |

`ContentStrategyRun` 主要字段：

`run_id,ai_status,model,provider,prompt_version,cached,index_ready,observation_count,opportunities,excluded_observations`

可能包含 `input_tokens,output_tokens,cost_usd,error`。

没有完成请求和响应模型封闭的动态内容，保留为服务实现契约；不得自动推断为固定 JSON Schema。

在 Demo 模式下，该入口仍可能在模型配置可用时调用外部模型；Demo 隔离不等于网络隔离。测试时必须注入模型替身。

生成策略可能调用模型服务并产生费用，测试必须使用替身。

### 4.5 任务工作流

| 方法 | 路径 | 参数/请求体 | 成功响应 | 主要错误 |
| --- | --- | --- | --- | --- |
| GET | `/api/tasks` | `brand_id?` | `Task[]` | `422` |
| GET | `/api/tasks/{task_id}` | 路径 ID | Task，附 events/executions/retests 和可能的 opportunity_feedback | `404` |
| POST | `/api/tasks/{task_id}/plan` | `TaskPlanRequest` | 更新后的 Task | `404`,`409`,`422` |
| POST | `/api/tasks/{task_id}/transition` | `TransitionRequest` | 更新后的 Task | `404`,`409`,`422` |
| GET | `/api/tasks/{task_id}/handoff` | 路径 ID | Writer handoff 对象 | `404`,`422` |
| POST | `/api/tasks/{task_id}/execution` | `ExecutionRequest` | Execution 对象 | `404`,`422` |
| POST | `/api/tasks/{task_id}/retest` | `RetestRequest` | Retest 对象 | `404`,`409`,`422` |

Task 主要字段：

`id,brand_id,diagnosis_id,title,action_type,status,priority,acceptance,version,approved_version,fact_gate,created_at,updated_at`

扩展字段包括事实锚点、内容 Brief、审批快照、机会快照及关联信息。

状态机允许的转换：

| 当前状态 | 允许的目标 |
| --- | --- |
| `pending_review` | `approved`,`deferred`,`rejected`,`blocked` |
| `approved` | `in_progress`,`deferred`,`blocked` |
| `in_progress` | `awaiting_acceptance`,`deferred`,`blocked` |
| `awaiting_acceptance` | `awaiting_retest`,`in_progress`,`blocked`,`deferred` |
| `awaiting_retest` | `closed`,`in_progress`,`blocked` |
| `deferred` | `pending_review` |
| `blocked` | `pending_review` |
| `rejected` | 无 |
| `closed` | 无 |

业务规则：

- Transition 使用任务版本进行乐观并发校验，版本不符返回 `409`。
- 内容类型任务需要满足有效核验事实闸门。
- 进入 `awaiting_retest` 必须具有本轮执行记录。
- 关闭任务必须关联本轮执行的复测记录。
- 任务包变更将增加版本并清除原有审批有效性。
- Writer handoff 仅允许当前版本已批准且事实闸门通过的任务。
- Handoff `schema_version` 当前可能为 `geo-writer-handoff/1` 或 `/2`。
- `GET /handoff` 实现中使用写事务锁，尚不能承诺完全无数据库锁副作用。

复测校验：

- 基线与后续观测不能相同。
- 必须同品牌、同问题、同平台、同通道。
- 必须是成功且存在回答正文的观测。
- 问题版本和采集参数必须匹配。
- 采集时间必须可核验、带时区。
- 基线必须早于执行，后续观测必须晚于执行。
- 允许记录未知条件，但不能将未知推断成已验证。

成功 Retest 记录的 `result` 可包含：

`execution_id,approved_version,baseline_exposure,followup_exposure,baseline_score,followup_score,comparability_scope,unknown_conditions,attribution,opportunity_feedback?`

其中 `attribution` 明确不构成因果证明。

### 4.6 事实、事实候选与内容资产

| 方法 | 路径 | 参数/请求体 | 成功响应 | 主要错误 |
| --- | --- | --- | --- | --- |
| GET | `/api/facts` | `brand_id?` | Fact[] | `422` |
| POST | `/api/facts` | `FactRequest` | Fact | `422` |
| POST | `/api/facts/{fact_id}/update` | `FactRequest` | Fact | `404`,`422` |
| GET | `/api/fact-candidates` | `brand_id?`, `status?` | FactCandidate[] | `422` |
| POST | `/api/fact-candidates/scan` | `FactCandidateScanRequest` | `{created,candidates,errors}` | `422` |
| POST | `/api/fact-candidates/{candidate_id}/accept` | 可选 `FactCandidateAcceptRequest` | `{candidate,fact}` | `404`,`422` |
| POST | `/api/fact-candidates/{candidate_id}/reject` | 无必填请求体 | FactCandidate | `404`,`422` |
| GET | `/api/assets` | `brand_id?` | Asset[] | `422` |
| POST | `/api/assets` | `AssetRequest` | Asset | `422` |
| POST | `/api/assets/{asset_id}/update` | `AssetRequest` | Asset | `404`,`422` |

`/api/fact-candidates` 的 status 允许：

`pending`（默认）、`accepted`、`rejected`、`all`。

已接受候选会生成草稿事实；重复接受可返回已有结果。已拒绝候选重复拒绝可返回已有记录。

正式扫描的事实资料来源可能包含本地知识库和 Skill 资料；Demo 禁止这项扫描。

事实或相关核验记录被修改后，依赖该事实的任务可能被失效并要求重新审核。

### 4.7 历史导入

| 方法 | 路径 | 参数/请求体 | 成功响应 | 主要错误 |
| --- | --- | --- | --- | --- |
| POST | `/api/import` | `ImportRequest` | `{created,updated,quarantined,errors}` | `422`、数据库错误 |
| GET | `/api/import/quarantine` | 无 | Quarantine[] | 数据库错误 |

历史导入支持多种来源，保留来源标识并执行去重、关联与隔离记录处理。

对单行异常数据可能进行隔离，而不是整体拒绝。

Demo 不允许真实历史导入。

完整 `records` 嵌套格式尚未由独立 Pydantic Schema 约束，应以导入适配器为依据，待补充规范示例。

### 4.8 资料导入与人工审核

| 方法 | 路径 | 参数/请求体 | 成功响应 | 主要错误 |
| --- | --- | --- | --- | --- |
| GET | `/api/material-imports` | `brand_id?` | 批次摘要数组 | `422` |
| GET | `/api/material-imports/model-config` | 无 | 模型可用状态、模型、费用参数及限制 | 配置异常以数据状态呈现 |
| POST | `/api/material-imports/local` | `MaterialLocalRequest` | MaterialBatch 详情 | `413`,`422` |
| POST | `/api/material-imports/website` | `WebsiteScanRequest` | MaterialBatch 详情 | `413`,`422` |
| GET | `/api/material-imports/{batch_id}` | 路径 ID | 批次及候选详情 | `404` |
| POST | `/api/material-imports/{batch_id}/review` | `MaterialReviewRequest` | 更新后的批次详情 | `404`,`409`,`422` |
| POST | `/api/material-imports/{batch_id}/analyze` | `MaterialAnalyzeRequest` | 更新后的批次详情 | `404`,`409`,`422` |

MaterialBatch 主要字段：

`id,brand_id,source,status,created_at,files,asset_candidate_ids,fact_candidate_ids,asset_candidates,fact_candidates,errors,analysis`

解析失败可以产生 `partial` 批次，不保证每个文件成功。

接收正式资料不意味着自动批准候选事实或资产。

人工接受已存在资产的更新要求明确 `confirm_updates=true`，并对原资产快照进行冲突校验。

AI 分析要求：

- `confirm=true`
- `source_ids` 对应当前批次已解析资料
- 受模型调用数量、文本长度、输出限制约束
- 可复用相同选择的已完成分析
- 并发执行受到状态锁约束

AI 模型结果仅形成待人工审核候选，不直接成为已核验事实。

### 4.9 网站 SEO

| 方法 | 路径 | 参数/请求体 | 成功响应 | 主要错误 |
| --- | --- | --- | --- | --- |
| GET | `/api/website-seo/scans` | `brand_id?` | WebsiteScan[] | `422` |
| POST | `/api/website-seo/scans` | `WebsiteScanRequest` | WebsiteScan | `422`、网络/扫描异常 |
| GET | `/api/website-seo/scans/{scan_id}` | 路径 ID | WebsiteScan | `404` |
| POST | `/api/website-seo/scans/{scan_id}/task` | `WebsiteTaskRequest` | Task | `404`,`422` |

WebsiteScan 主要字段：

`id,brand_id,url,scores,findings,pages,errors,pages_checked,sitemap_urls,created_at`

通过 `finding_index` 创建官网优化任务。

扫描可能涉及网站请求、robots.txt、sitemap 与网页抓取；不能认定为纯本地操作。Demo 模式不构成此路由的通用网络拦截，测试时须注入扫描器/HTTP 替身并阻止真实网络访问。

扫描任务不自动修改官网，任务扩展字段当前包含 `manual_review_required=true` 和 `auto_modify_website=false`。

### 4.10 Discovery 配置和指标

#### GET `/api/discovery/registry`

读取当前 Discovery Metrics Registry。

成功响应：注册表序列化对象，包含注册表版本、品牌配置和发布信息；具体嵌套结构由 `core/discovery_metrics_registry.py` 定义。

错误：

- Registry 不可用：`503`，`discovery registry is unavailable`

该接口不发布、不修正配置。

#### GET `/api/discovery/metrics`

必填查询参数：

`brand_id: string`

可选：

- `start_at: string`
- `end_at: string`
- `platforms: string[]`，允许重复参数名传入多个平台

时间必须为带时区的 ISO 8601 时间。范围语义为半开区间：

`[start_at, end_at)`

若两者均指定，必须 `start_at < end_at`。

响应顶层结构：

```
{
  "schema_version": 1,
  "status": "insufficient_data",
  "brand_id": "hepu",
  "data_quality": {
    "comparable": false,
    "reason_codes": [],
    "cohort_count": 0,
    "valid_cohort_count": 0
  },
  "query": {
    "start_at": null,
    "end_at": null,
    "platforms": null,
    "window_semantics": "[start_at, end_at)"
  },
  "metrics": null,
  "published_scope": {},
  "cohorts": [],
  "unassigned_exclusions": [],
  "unassigned_by_type": [],
  "adapter_diagnostics": [],
  "source_identity_diagnostics": [],
  "out_of_scope_count": 0,
  "unattributed_count": 0,
  "identity_conflicts": [],
  "exploration": {}
}
```

以上为结构示意，不代表任意运行状态下这些值必然一致。

顶层 status 枚举：

`not_published`、`insufficient_data`、`not_comparable`、`ready`

三个固定基线指标：

- `combined_fixed_baseline`
- `unprompted_natural_discovery`
- `branded_baseline`

指标常见字段：

`name,numerator,denominator,rate,status,question_types,exclusions,by_question,by_platform,by_question_type`

`rate` 在分母为 0 时为 null，而非 0。

`metrics` 可能是 null、空指标对象或单一可比 cohort 的指标汇总，不能无条件当作完整可比较数据。

Cohort 主要字段：

`cohort_id,brand_id,queue_id,queue_version,platforms,channel,effective_config_fingerprint,alias_version,observation_window,member_questions,adapter_diagnostics,metrics,independent_by_type,pair_validation`

`exploration` 单独包含：

`status,data_quality,published_queues,metric,cohorts,unassigned_exclusions`

探索队列统计不与固定基线混成同一个指标。

错误：

- 缺少 brand_id：`422`
- 未知品牌：`422`
- 无效时间、反序范围：`422`
- 未知平台：`422`
- Registry 或观测源不可用：`503`

数据不存在、未发布、无法比较通常是 `200` 搭配业务 status，而不是 `404`。

### 4.11 Discovery 冻结窗口

#### GET `/api/discovery/windows`

参数：

- `brand_id`：必填，有效品牌 ID
- `limit`：整数 1–50，默认 50

响应：

```
{
  "brand_id": "hepu",
  "items": []
}
```

`items[]` 包含：

`id,batch_id,brand_id,start_at,end_at,status,plan_status,geo_core_version,member_set_digest,alias_version,sampling_rule_version,coverage`

仅列出当前环境对应的已关闭窗口。

Coverage 摘要主要字段：

`expected_slots,scheduled_slots,successful_slots,failed_slots,missing_slots,duplicate_slots,unknown_slots,unscheduled_slots,incomplete_slots,coverage_ratio,coverage_complete`

错误：

- 无效品牌或 limit：`422`
- 读取失败：`503`

#### GET `/api/discovery/windows/{window_id}/coverage`

路径参数：

`window_id`

返回详细 Coverage 对象，包括：

- 窗口和冻结版本身份
- 时间范围与计划状态
- 各类 slot 计数
- coverage ratio
- `coverage_complete`
- `close_due`
- `slots[]` 及具体原因
- 可能存在的 `coverage_snapshot`
- `coverage_digest`

不存在或不属于当前 Demo/正式环境：`404`。

读取失败：`503`。

已关闭窗口读取冻结快照；未关闭窗口按当前 slot/attempt 计算覆盖状态。

#### GET `/api/discovery/windows/compare`

必填：

- `before_window_id`
- `after_window_id`

前后窗口必须不同、按时间排序且不重叠。

响应可能包含：

`status,reason_codes,before_window_id,after_window_id,brand_id,comparison_type,before,after,metrics,independent_by_type,cohorts,cohort_ids`

成功比较的 `comparison_type` 为 `descriptive`。

每项指标可能包含：

`before,after,delta_percentage_points,status`

其中 delta 为百分比点数，而不是相对变化率。

当前比较要求：

- 相同品牌
- 完整的冻结发布身份
- 可验证的 plan/coverage 快照及摘要
- 完整覆盖的预期位置
- 完整且匹配的 job/observation lineage
- 回答正文可用并且摘要未变化
- 相同 cohort 和位置配置
- 有效采集配置指纹
- 时间范围、问题版本、别名及题集版本匹配

不满足条件时，通常返回 `200` + `not_comparable`、`not_published` 或 `insufficient_data`，并提供 `reason_codes`。

未知窗口：`404`。

无效窗口关系或相同窗口：`422`。

读取异常：`503`。

比较不能证明 SEO、内容发布或其他行动造成效果变化。

### 4.12 Discovery 机会闭环

#### GET `/api/discovery/opportunities`

参数：

- `brand_id`：必填
- `start_at`、`end_at`：可选，带时区
- `platforms`：可选数组，但当前机会接口只支持至多一个不同的平台

响应主要结构：

```
{
  "schema_version": 1,
  "status": "insufficient_data",
  "data_quality": {},
  "brand_id": "hepu",
  "query": {},
  "opportunities": [],
  "competitor_analysis": {
    "status": "not_configured",
    "reason_codes": [],
    "competitor_set_version": null,
    "competitors": [],
    "opportunities": [],
    "comparisons": []
  }
}
```

`opportunities[]` 支持的主要类型：

- `brand_absence`
- `fact_conflict`
- `source_verification_issue`
- `competitor_mention`

实际机会对象包含稳定 ID、证据、范围、状态及对应行动建议。完整的嵌套字段目前由机会生成器定义，尚无独立响应 Schema。

竞品分析可能出现：

`unavailable`、`not_configured`、`configured_empty`、`ready`、`insufficient_data`、`not_comparable` 等业务状态。

配置缺失不代表必须返回 HTTP 错误；部分缺失由业务状态表示。

#### POST `/api/discovery/opportunities/{opportunity_id}/task`

路径参数：

`opportunity_id`

查询参数与 GET opportunities 一致：

`brand_id` 必填，`start_at`、`end_at`、`platforms` 可选。

请求体：

```
{
  "action_type": "continue_observing",
  "expected_projection_digest": "sha256:<64 lowercase hex characters>",
  "optimization_unit_id": "unit-123"
}
```

`expected_projection_digest` 必填，取自机会对象。投影摘要包含当前机会、查询范围、发布范围和发现注册表身份；后端在事务内重算后比较，过期返回 `409`。`optimization_unit_id` 可省略；提供时，Task、机会快照及 Unit 关联和 `tasks_linked` 时间线事件在同一事务提交。

机会对象会返回 `allowed_action_types` 与 `projection_digest`。前者仅用于界面展示选择项，后端仍会独立执行行动 allowlist 校验。

各机会类型允许的 action_type：

| 机会类型 | 允许行动 |
| --- | --- |
| `brand_absence` | `continue_observing`, `update_article`, `optimize_faq` |
| `fact_conflict` | `verify_credentials` |
| `source_verification_issue` | `supplement_sources` |
| `competitor_mention` | `continue_observing` |

成功响应：Task 对象。创建任务时会保存原机会证据快照及 `snapshot_sha256` 完整性摘要，后续流程会校验摘要；当前实现未提供数据库级不可变约束，不能承诺快照在物理存储层不可修改。

创建时重新计算当前机会并校验：

- 机会 ID 和品牌
- 机会证据完整性
- 可执行行动类型
- 当前事实/来源核验状态
- 竞品发布范围与版本
- 来源观测可追溯性
- 当前注册表发布身份
- 客户端 `expected_projection_digest` 与事务内重算结果一致
- 机会快照 SHA-256
- 可选 OptimizationUnit 的品牌、环境和可关联状态
- 已有同源任务的幂等性

错误：

- 不存在或无法重新定位机会：`404`
- 投影 Digest 过期：`409`
- 行动类型非法：`422`
- 证据不完整、发布版本漂移或已有任务快照不一致：`409`
- 注册表不可用：`503`
- 数据库不可用：`503`

Task 的 `is_mock` 由当前工作空间环境推导；可选 Unit 关联还会在服务端校验品牌与环境一致性。

### 4.13 Discovery Opportunity Feedback

机会反馈不是独立 HTTP 端点。

通过：

- `POST /api/tasks/{task_id}/retest`
- `GET /api/tasks/{task_id}`

保存及读取。

主要反馈结构：

`opportunity_id,execution_id,status,reason_codes,reasons,compared_fields,comparability_scope,attribution`

状态包含：

- `comparable`
- `not_comparable`
- `insufficient_data`

Task 详情中的 `opportunity_feedback` 可能包含：

`opportunity_id,retest_count,results[]`

对于历史复测缺失快照或原快照摘要不合法的情况，接口保留不足数据状态，不能自动补造成功效果。

### 4.14 本地服务控制及前端

`POST /api/control/stop`

仅由 `scripts/workbench.py serve` 增加。

无必填请求体。

成功：

```
{
  "status": "stopping"
}
```

触发当前服务退出，属于有副作用操作。

其他：

- `GET /api/docs`：交互式 API 文档
- `GET /api/openapi.json`：生成的 OpenAPI 规范
- `GET /{path:path}`：前端 SPA 回退，非业务 API
- `/assets/*`：已构建的前端静态资源

未知 `/api/*` 不回退到前端页面。

前端未构建时，SPA 回退可能返回 `503`。

## 5. 前端调用契约

`web/src/api.ts` 的 `api<T>` 实现具有以下行为：

- 未传入 body 时自动 GET。
- 传入 body（包括 `{}`）时自动 POST。
- 总是发送 `Content-Type: application/json`。
- 使用相对路径 `/api${path}`。
- 无独立身份认证头。
- 服务器非 2xx 时，将字符串 `detail` 转换为 `ApiError`。
- 网络失败转换为统一连接错误。
- JSON 解析失败转换为 API 错误。
- AbortError 继续抛出，不替换为普通连接错误。

`query()` 使用 URLSearchParams 生成查询字符串，空值不写入 URL。

当前主要页面依赖：

| 页面 | 核心 API |
| --- | --- |
| App | brands、overview、batches |
| MonitorDialog | capabilities、preflight、batches、catalog/refresh |
| Overview | overview、discovery/metrics、discovery/windows、discovery/windows/compare |
| Records | batches、observations、observation review/sync |
| Issues | diagnoses、diagnoses/run、diagnosis task |
| Tasks | tasks、facts、plan、transition、handoff、execution、retest |
| Brands | facts、assets、fact-candidates |
| ContentStrategy | content-strategy、generate、update、task |
| MaterialImport | material-imports 列表/详情/导入/审核/分析 |
| WebsiteSEO | website-seo/scans 和扫描转任务 |
| HistoryImport | import、import/quarantine |

当前 Discovery UI 会分别处理数据不足与不可比较情况。窗口选择发生变化时，会取消旧请求并避免旧结果覆盖新品牌视图。

**待验证：** 所有前端页面是否都对业务 status、空对象、空数组、空 rate、过期响应及错误状态进行完整防御。

## 6. 重要边界语义

1. `200` 仅代表接口成功返回，不代表业务任务、监测、比较、策略或同步成功。
2. Discovery 不同题集版本、通道、配置指纹和别名版本的数据不能未经核验混合比较。
3. `rate=null` 代表无法计算；不得在 UI 展示为 `0%`。
4. `not_published` 不等于 `insufficient_data`。
5. 缺失来源身份不得自动补齐为有效观测。
6. Demo 记录不得进入正式业务指标或正式任务。
7. 正式同步是否执行由显式配置及运行策略决定。
8. 导入、扫描和 AI 分析具有不同的信任边界。
9. 任务状态转换、内容事实核验和执行复测存在严格前置条件。
10. 生成机会和生成任务是不同操作；前者应为业务只读投影。
11. 后续复测的可比性不等于行动效果的因果归因。
12. 既有已关闭 Discovery 窗口不得被当前发布配置重新解释。
13. 正式运行与演示运行应使用独立数据库。
14. 对外发布或付费调用不属于 HTTP 200 的隐含含义。

## 7. 未确定和待补充项

下列内容尚不能确认为完整、稳定的对外保证：

| 项目 | 当前状态 |
| --- | --- |
| OpenAPI 与运行时 JSON 的完全一致性 | 待隔离测试验证 |
| 所有响应的封闭 JSON Schema | 未实现统一 response_model |
| 完整业务错误码枚举 | 未统一定义 |
| 所有未捕获异常的 HTTP 映射 | 待验证 |
| 非资料接口的统一请求体大小限制 | 未确认 |
| 请求速率限制及防滥用配额 | 未确认 |
| 登录鉴权、角色权限和多用户隔离 | 未实现统一机制 |
| 严格 CSRF 防护 | 未确认独立 token 机制 |
| 代理转发、DNS rebinding 下的部署安全 | 待威胁建模 |
| 所有写入操作的事务级原子性 | 待测试 |
| 所有业务 ID 的最大长度与格式 | 未统一约束 |
| 全部动态 `extra` 字段的响应稳定性 | 未提供封闭模型 |
| 历史导入 records 的完整 Schema | 待适配器级规范 |
| Discovery 机会响应的完整 Schema | 待正式模型化 |
| 资料和官网扫描的全部边界错误 | 待端到端契约测试 |
| Demo 下所有资源读取与写入的隔离证明 | 待对抗测试 |
| 前端在并发、失败和响应结构变化时的完整行为 | 待验证 |
| API 兼容性版本与废弃策略 | 未形成独立版本策略 |

这些项目不能因为测试未覆盖或前端当前未调用就默认安全。

## 8. 契约维护与验收规则

1. 新增或更改路由时同步修改本文件。
2. 修改 Pydantic 模型时补充正常、缺失、非法和多余字段测试。
3. 修改返回结构时更新前端 TypeScript 类型及契约测试。
4. Discovery 状态和 reason_codes 变化需有兼容性评估。
5. 任何涉及来源、发布版本、机会证据、任务审批与复测身份的修改需执行负向对抗测试。
6. 任何网络/付费接口的测试必须使用替身。
7. Demo 与正式环境隔离测试是发布前阻塞项。
8. 未确认项不能直接转写为正式保证。
9. 验收须记录命令、退出码、测试结果、失败原因和环境隔离证据。
10. 只有在实际执行并取得证据之后，才能将本草案标记为已验证。

**文档状态：Draft — implementation-derived, verification pending.**
