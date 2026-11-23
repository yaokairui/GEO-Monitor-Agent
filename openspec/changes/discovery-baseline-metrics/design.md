## Context

`core/pipeline.py` 使用 `V2_ENTITY_KEYWORDS` 与 `answer_body()` 判断 V2 自然发现；`scripts/dashboard.py` 的 `build_v2_dataset()` 在采集状态字段缺失时默认写成 `completed`，`_valid_discovery_sample()` 未要求平台可识别。`workbench/store.py` 则独立定义 `ALIASES`，`overview()` 接受 `completed/success` 且答案非空的记录，并直接匹配答案文本。React 工作台消费该 overview API。两入口的状态、正文处理、别名与有效分母口径不同。

工作台逐题版本和观测含 `question_version`、平台、通道、采集配置；当前未发现全局问题集版本、题目用途和别名版本的统一记录。旧 V2 源也没有完整的新范围元数据。

## Goals / Non-Goals

**Goals**
- 形成唯一、可审计的指标契约，并由旧看板和 React API 共用。
- 显式报告分子、分母、范围、排除原因与不可比状态。
- 对历史数据采取保留原始值、未知则未知的兼容策略。

**Non-Goals**
- 不在本变更实现 UI 精简、机会推荐、内容闭环、转化归因或 GEO 总分。
- 不改变其他质量维度，不执行真实扫描、线上写入、发布或破坏性迁移。

## Decisions

1. **题型、题集与指标。** 四类题型互斥：未提示基线题不含目标品牌/产品别名且不预设品牌结论；品牌提示基准题是普通需求中明确包含目标品牌/产品的问题；品牌提示控制题用于配对校验；探索题只进入独立探索队列。固定题集键 `geo-core` 只收录固定基线题与其控制题，探索题不进入该成员清单，其增删不得改变固定基线版本。题集按品牌维护不可变成员清单，每个品牌独立递增版本，冻结问题 ID/版本、题型和平台范围。题集成员或语义变更须发布新版本。每个控制配对以同品牌、同题集发布内的稳定 `pair_id` 唯一关联恰好一条未提示基线题和一条品牌提示控制题。综合固定基线品牌提及率合并未提示基线与品牌提示基准；未提示自然发现率只取未提示基线；品牌提示基准率只取品牌提示基准。设未提示基线提及数/有效数为 `M_u` / `N_u`，品牌提示基准题提及数/有效数为 `M_b` / `N_b`，则三项率分别是 `(M_u + M_b) / (N_u + N_b)`、`M_u / N_u`、`M_b / N_b`；分母为零时对应率未定义。三项指标都返回自己的分子、分母、题目/平台/题型构成及排除原因；控制题与探索题仅单独报告有效数、命中数和排除原因，不进入三项率。综合率必须标为“综合固定基线”，不得称为自然发现率。
2. **通用观测有效性与范围资格分层。** 通用有效观测要求一次实际完成的目标品牌 × 问题 × 平台采集观测，状态显式成功、答案正文非空、目标品牌和平台可识别，且没有该观测范围要求的必要配置缺失。失败、超时、取消、未知状态、空白正文和缺基础字段均排除并分类计数。通用有效不自动等同于可进入任何指标：固定基线统计另要求正确的品牌 `geo-core` 发布、问题 ID/版本、题型、别名版本及有效配置；控制题独立报告要求 `geo-core` 发布及相同的题目/别名/配置证据；探索题独立报告要求独立探索队列/版本及相同的题目/别名/配置证据，不要求 `geo-core` 版本。任一范围所需元数据缺失时保留原观测，排除出该范围统计并说明原因。控制题配对无效仅排除配对分析，不排除满足控制题独立报告资格的观测。失败重试尝试可保留作数据质量记录，但不算成功有效分母；相同采集请求的幂等重放按稳定观测 ID 去重；不同批次重新发起的采集是独立样本。
3. **归属规则。** 每条观测只评估其显式关联的目标品牌。一条回答同时提及多个品牌时，每个品牌只有各自关联的观测才纳入其分子/分母；不得因答案出现其他品牌而转移或扩增样本。一个任务明确关联多个目标品牌时，按品牌拆为独立的品牌观测，需有稳定的品牌观测键避免重复导入。
4. **答案正文与匹配。** 两个入口必须复用 `core/evaluator.py:answer_body()` 的既有附录剔除行为，并在盘点该函数实际行为后补充统一契约：去除空白后为空即无答案；匹配按品牌 ID + 不可变别名版本；中文别名按字面匹配，拉丁别名大小写不敏感且按词边界匹配，不接受其他品牌别名替代目标品牌。别名记录保存来源、审核状态和生效时间；GEO 产品负责人维护，品牌/领域负责人审核后发布。引用/候选信源附录不属于正文。历史记录别名版本未知时不按当前词表重算新指标。
5. **可比队列与观测时间窗分开。** 可比队列标识由目标品牌、问题集发布及固定成员问题 ID/版本集合、题型范围、平台、通道、有效采集配置指纹和别名版本组成；平台、通道、指纹是独立维度。有效采集配置指纹只根据实际生效、经代码确认的字段生成，不以请求配置替代。适配器先规范化允许字段（影响回答的模型标识、采集实现及有效模式等；具体字段名以代码盘点为准），字符串统一 Unicode NFC，按键排序并以紧凑 UTF-8 JSON 稳定序列化，再以 SHA-256 计算，标识形式为 `sha256:v1:<hex>`。密钥、凭据和易变运行字段必须排除；缺失任何必要字段时指纹为 unknown，不得生成默认值或进入规范趋势比较。平台配置不同则分别分层。只有用户显式选择固定多平台集合时才允许给出汇总，且必须同时给出各平台分层结果。指标另行声明观测时间窗、分子与分母。队列任一关键维度变化时分层展示或标记不可比。不同成员题可在固定成员集合上汇总，但必须返回每个问题、平台、题型的分子、有效分母和排除原因，防止组成变化被误读。只陈述描述性差异，不作因果归因。
6. **历史兼容。** 缺失状态不得默认补成成功；缺失平台、题型、问题集/题目版本、目标品牌关系、别名版本或必要采集配置的旧记录不进入新规范指标。若字段完整且语义可证明，可纳入相应范围；否则保留为 `legacy/unknown/not_comparable` 并保留原有历史口径展示，旧率不得与新率混算。不得伪造历史版本或用当前别名替代未知版本。两个看板无可比样本时均显示未定义、分母 0、不可比/排除原因摘要；不得显示为 0%。
7. **持久化与回滚。** 发现指标元数据复用 SQLite 已有 `observations.extra` JSON 扩展字段，不增加物理列或执行 schema migration；未知字段和缺失历史值按可空/unknown 保存，不回填。只有后续证明确有索引或约束需求时才评估物理 schema 变更。升级/回滚只切换代码读写路径，不覆盖观测或删除扩展键。旧路径应继续读取既有物理字段，并把 `extra` 作为不透明 JSON 保留；回滚验证须证明旧字段、原始采集正文和新增元数据仍可读取。

## Test Strategy

覆盖三项指标各自公式/分母、零分母、逐题/平台/题型输出，成功/失败/未知状态、空白正文、缺失范围元数据、固定题型隔离和探索题队列隔离、稳定一对一配对及无效配对原因、同批幂等重放、跨批独立采样、重复导入、多品牌归属、正文引用剔除、中文与拉丁别名边界/大小写、未知别名版本、两适配器映射和有效配置指纹一致、指纹配置变化/缺字段、历史数据不可比展示，以及非破坏性升级/回滚。本轮只定稿验收策略，不编写测试或业务实现。

## Static Registry API Slice

The first implementation slice adds a versioned static registry at `config/discovery_metrics_registry.json`, a strict read-only loader in `core/discovery_metrics_registry.py`, and `GET /api/discovery/registry` in `workbench/api.py`. The initial registry lists only the known stable brand IDs `hongdetang`, `hepu`, and `mediste`; geo-core, exploration-queue, and alias version pointers remain `null` until real immutable releases exist. A null pointer means `not_published`, not zero observations or a zero rate.

The loader validates UTF-8 JSON, schema version, registry revision, exact keys, unique and complete known brand IDs, and active version pointers. A non-null pointer is an object containing a known version and its expected SHA-256 digest; a bare version string is invalid. The corresponding immutable release file is resolved under `config/discovery_metrics_releases/<brand>/<release-type>/<version>.json`. The loader requires the release file's brand, release type, version, schema, and canonical content digest to match the pointer. Release files have exact envelope fields and a non-empty snapshot object. Version path segments are restricted to safe characters, and resolved paths may not escape the release directory. The digest is computed over the full release envelope using sorted-key, compact, UTF-8 JSON. Missing, malformed, mismatched, or modified snapshots fail closed.

The initial registry contains no release files and all active pointers remain null. This slice creates no real releases. It performs no writes and opens no database. The API returns the normalized registry on success; loader failures produce HTTP 503 with the stable detail `discovery registry is unavailable`. The endpoint must not initialize the runtime, start workers, or access SQLite. The versioned snapshot files are append-only release artifacts; changing content requires a new version and pointer digest.

At batch creation, the runtime reads the validated registry once and binds each new job to an exact same-brand published membership matching `question_id`, `question_version`, and platform applicability. The job's `discovery_snapshot` records the question type, stable pair ID, applicable release version, alias version, binding status, and issue codes. A missing or invalid registry does not block capture: the job is marked `registry_unavailable`; missing membership, version mismatch, platform mismatch, or ambiguous membership remain explicitly unbound. Retries copy the original job snapshot and never consult the current registry. Historical jobs without a snapshot remain unknown. Successful and failed observations copy the same job snapshot into the existing SQLite `extra` fields; no physical columns, API shape, or historical rows change.

Each referenced release is type-validated before its version is trusted. An invalid geo-core or exploration payload leaves membership metadata unbound with a stable release-specific issue while capture continues. An invalid alias payload leaves `alias_version` null and records `alias_release_invalid`; independently validated question membership may remain bound, but the missing alias evidence keeps the observation out of a comparable cohort.

Validation covers strict loader failures, missing release references, brand/type/version mismatch, digest mismatch, safe path handling, valid immutable references, null-version status, stable normalized response, and an API call that leaves SQLite schema and row counts unchanged. No business metric calculation or UI integration is included.

## Risks / Trade-offs

- 历史元数据不完整会降低新指标覆盖率；明确报告未知/不可比，避免假精确。
- `answer_body()` 目前只剔除 `【引用信源】` 和 `【候选信源】` 后缀；若其它数据源正文/附录格式不同，适配前需盘点并用固定规则规范化。
- 拉丁别名词边界需要兼顾标点、连字符和中文混排；须以边界用例固定行为。
- 口径统一可能改变显示数值；应标示新口径版本、范围和历史数据覆盖率。
- 实际采集配置字段和具体平台名须在实施时按现有代码/配置确认；不得从请求配置推定生效配置，也不得补造历史元数据。

## Product Decisions Confirmed

- 固定题集键采用 `geo-core`，仅包含固定基线题和控制题；探索题采用独立探索队列/版本。成员清单按品牌隔离。GEO 产品负责人维护题集，品牌/领域负责人审核后发布；品牌题集版本按品牌独立递增且不可变。
- 控制题与未提示基线题按同品牌、同一题集发布内的 `pair_id` 一对一配对，每个有效 pair 恰含一题。新增/修改固定题目或题目用途都发布新题集版本，不追溯改写旧发布；探索题变更不改变 `geo-core` 版本。
- 别名采用品牌隔离的不可变版本，由 GEO 产品负责人维护，品牌/领域负责人审核；记录来源、生效时间及审核状态。未知版本历史记录不重算新指标。
- 默认按相同平台、通道和有效采集配置指纹比较；跨平台汇总必须显式指定平台集合并强制同时展示平台分层。汇总以有效观测数加权，始终披露题目/平台/题型分层、各自分母和排除原因。
- 有效采集配置指纹按代码确认的实际生效配置白名单生成，经 Unicode NFC、键排序、紧凑 UTF-8 JSON 稳定序列化并使用 SHA-256 v1；缺失必需配置时为 unknown，不参加趋势比较。
- 综合固定基线品牌提及率、未提示自然发现率、品牌提示基准率分别输出；四类题型均报告分子、分母、有效数及排除数/原因。

## Typed Release Snapshot Contract

Release envelopes retain the existing exact fields (`schema_version`, `brand_id`, `release_type`, `version`, `snapshot`) and digest rules. The registry loader validates envelope identity and digest while preserving its metadata-only API contract. The internal release accessor validates the payload by release type before exposing it to aggregation; `DiscoveryMetricsRegistry.to_dict()` and `GET /api/discovery/registry` keep their existing response shape. Thus an envelope accepted by the registry endpoint is not automatically trusted as a metric manifest.

- `geo_core`: payload fields are exactly `question_set_id` and `members`; `question_set_id` is `geo-core`. Each member contains exactly `question_id`, `question_version`, `question_type`, `scenario`, `applicable_platforms`, and `pair_id`. Fixed question types are `unprompted_baseline`, `branded_baseline`, and `branded_control`. IDs, versions, and scenario are known non-empty strings. `applicable_platforms` is a non-empty array of unique known non-empty platform names. `pair_id` is null or a known non-empty string; every branded control requires a pair ID. Brand and `geo_core_version` are derived from the envelope and cannot be overridden by members.
- `exploration_queue`: payload fields are exactly `queue_id` and `members`; `queue_id` is a known non-empty string. Members use the same exact fields and validation as fixed members, but `question_type` must be `exploration` and `pair_id` must be null. Their domain `geo_core_version` is always null; exploration remains independently versioned.
- `alias`: payload fields are exactly `published_at` and `aliases`. `published_at` is a timezone-aware ISO 8601 timestamp. Each alias record contains exactly `value`, `source`, `review_status`, and `effective_at`; value/source are known non-empty strings, status is `approved`, and effective_at is a timezone-aware ISO 8601 timestamp no later than published_at. The immutable published alias values map to `BrandAliasSet`; audit metadata is validated before mapping.

`PairMember` carries `scenario` and `applicable_platforms`. Aggregation matches the observation to its published member, then checks that the observation platform belongs to that member's allowed platform set before denominator eligibility. A mismatch is excluded with `question_platform_not_applicable`; it is not reclassified as a question-type mismatch. Missing or malformed manifest fields fail closed and are never filled from current configuration or historical observations.

Integration tests build temporary registries and release snapshots with canonical digests. They prove release-to-domain mapping and aggregation, exploration with no geo-core release, fixed observations excluded when geo-core is unpublished, unpublished-only brands not yielding invented zero rates, platform-scope exclusions, alias publication-time validation, strict schema failures, and unchanged public registry serialization. Production release pointers remain null and no production snapshot is created.

## Historical Release Catalog and Temporal Comparability

`config/discovery_metrics_release_history.json` is an internal, read-only index with the exact top-level shape `{ "schema_version": 1, "releases": [] }`. Each entry contains exactly `brand_id`, `release_type`, `version`, `path`, and `snapshot_sha256`. The release identity is `(brand_id, release_type, version)` and is unique across the catalog. `path` is a normalized relative POSIX path beneath `config/discovery_metrics_releases`; absolute paths, parent traversal, and resolved symlinks outside that root are rejected. The shipped catalog starts empty and does not create or imply a real release.

The active registry pointers and the history catalog populate one verified release set. Both use the same exact release envelope, canonical JSON serialization (UTF-8, sorted keys, compact separators, non-ASCII preserved), and SHA-256 over the full envelope. The verified set is indexed by the full release identity and supports exact `release_snapshot(brand_id, release_type, version)` lookup. A lookup without a version resolves only the active pointer. Repeated catalog identities, active/history digest conflicts, envelope identity mismatch, missing or unreadable files, invalid JSON/schema, digest mismatch, or path escape fail closed. A missing catalog beside a custom registry is treated as empty history for existing active-only test/config callers; the repository configuration ships an explicit empty catalog. Empty history with all active pointers null is a valid unpublished state. An invalid non-null active pointer is still an error and is never replaced by another historical version.

The catalog is a reviewed Git artifact. This slice does not add CI immutability enforcement or cryptographic signatures. Runtime checks prove only that the current manifest and snapshot agree; a party able to rewrite both and recompute the digest can alter history. Git review and protected-branch governance remain the trust boundary.

Metric inputs contain every verified release for the requested brand. Fixed observations resolve only against the exact `geo_core_version` they carry; exploration observations resolve only against their exact queue ID/version; alias matching resolves only against the exact alias version. Missing historical releases never fall back to the active release. SQLite source mappings include every verified member ID across releases, while V2 keeps its explicit relationship-based identity resolution. Both source paths pass the observation's original version metadata to the same service and aggregator.

The cohort identity continues to exclude the reporting time window and includes brand, queue ID/version, member question ID/version set, selected platform set, channel, effective configuration fingerprint, and alias version. Requests for separate half-open time windows can therefore compare descriptions only when the cohort identity and member composition match. Explicit multi-platform requests remain a weighted aggregate with mandatory per-platform numerators and denominators. Distinct release versions or any other cohort dimension stay separate; results do not imply causality. The existing registry API retains its response shape and continues to describe active pointers only; metric responses also expose verified historical versions and cohort membership. No observation rows are rewritten and no database migration is introduced.

Acceptance tests exercise exact version lookup and conflicts, empty history/unpublished state, missing/invalid releases, both API/SQLite and Dashboard/V2 entry points, history-only releases with null active pointers, no fallback for unknown versions, cross-source parity, stable cohort identity across windows, and distinct cohorts when membership or comparability inputs change. Rollback is a code rollback that retains the history file and snapshots; deletion of historical artifacts is out of scope.
