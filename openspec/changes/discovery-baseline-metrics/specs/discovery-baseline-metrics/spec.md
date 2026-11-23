## Purpose

为固定基线中的未提示题与品牌提示基准题建立一致、可解释、可追溯的问题集指标；品牌提示控制题和探索题分开报告。系统须让用户看清分子、分母、口径范围和不可比原因。

## ADDED Requirements

### Requirement: Versioned discovery registry is available through a read-only API
The system SHALL keep a versioned static discovery registry in `config/discovery_metrics_registry.json` and expose its validated, normalized contents through `GET /api/discovery/registry`. The initial registry SHALL list every known stable brand ID exactly once. Active geo-core, exploration-queue, or alias version pointers MUST remain `null` until a real immutable version is published; `null` MUST be represented as `not_published` and MUST NOT be interpreted as a zero metric. A non-null pointer MUST include a known version and expected SHA-256 digest and MUST reference an immutable snapshot at `config/discovery_metrics_releases/<brand>/<release-type>/<version>.json`. The referenced snapshot MUST identify the same brand, release type and version, contain a non-empty snapshot object, and match the pointer digest computed over its canonical sorted-key compact UTF-8 JSON envelope. A bare version string MUST NOT count as a published pointer. The loader MUST reject invalid UTF-8/JSON, unsupported schema versions, missing or unexpected fields, duplicate JSON keys, duplicate or unknown brands, an incomplete known-brand list, unsafe version path segments, missing or mismatched snapshots, and invalid digests. Registry loading and the API MUST be read-only: they MUST NOT access or mutate the business database, start runtime workers, trigger collection, or call external services. If the registry or a referenced snapshot is missing or invalid, the API MUST fail explicitly with HTTP 503 and a stable error detail; it MUST NOT silently fall back to invented defaults.

#### Scenario: Valid registry with unpublished versions
- **WHEN** the registry contains the complete known brand set and all active version pointers are null
- **THEN** the API returns a normalized registry with status `not_published` and preserves null pointers

#### Scenario: Invalid registry fails closed
- **WHEN** the registry is missing, malformed, has duplicate keys/brands, contains unknown brands, or violates the schema
- **THEN** the API returns HTTP 503 with detail `discovery registry is unavailable` and does not substitute fallback data

#### Scenario: Registry endpoint has no database or runtime side effects
- **WHEN** a client reads `GET /api/discovery/registry`
- **THEN** the endpoint loads only the static registry and does not access or mutate SQLite, initialize workers, or trigger collection

#### Scenario: Null version is not a zero metric
- **WHEN** a brand's active version pointer is null
- **THEN** the registry represents the version as unpublished and does not report any discovery metric value

#### Scenario: Version string without a snapshot is rejected
- **WHEN** an active version pointer is a bare version string or references a snapshot file that does not exist
- **THEN** the loader rejects the registry and the API returns HTTP 503 rather than treating the version as published

#### Scenario: Snapshot identity and digest must match
- **WHEN** a referenced snapshot belongs to a different brand, release type or version, or its canonical content digest differs from the pointer
- **THEN** the loader rejects the registry and the API fails closed

#### Scenario: Valid snapshot reference is accepted without mutation
- **WHEN** a pointer references an existing snapshot with matching brand, release type, version and SHA-256 digest
- **THEN** the normalized API response preserves that pointer and reading it does not modify the snapshot file

### Requirement: Question types have disjoint reporting scopes
系统 SHALL 将题目标记为四种互斥类型：未提示固定基线题（问题不含目标品牌/产品别名且不预设品牌结论）、品牌提示固定基准题（普通需求明确包含目标品牌/产品）、品牌提示控制题（用于配对校验）或探索题（仅用于独立探索）。固定题集键 SHALL 为 `geo-core`，每个品牌拥有独立不可变的成员清单及版本；清单仅包含固定基线题和其控制题，探索题使用独立探索队列/版本，新增或修改探索题 MUST NOT 改变 `geo-core` 成员或版本。固定基线品牌提及率可覆盖未提示固定基线和品牌提示固定基准题；自然发现率只覆盖未提示固定基线题；品牌提示基准率只覆盖品牌提示固定基准题。令 `M_u/N_u` 为未提示基线的提及数/有效观测数，`M_b/N_b` 为品牌提示基准题的提及数/有效观测数，则综合固定基线品牌提及率 SHALL 为 `(M_u + M_b) / (N_u + N_b)`，未提示自然发现率 SHALL 为 `M_u / N_u`，品牌提示基准率 SHALL 为 `M_b / N_b`。各分母独立；分母为零时对应率未定义。结果 SHALL 分别返回三项指标的分子、分母及题目/平台/题型构成、排除原因，并按每个问题、平台、题型分别报告有效数、提及数和排除原因。综合固定基线率 MUST 明确标注“综合”，MUST NOT 称为自然发现率。控制题 SHALL 通过稳定 `pair_id` 一对一关联同品牌、同题集版本内恰好一条未提示基线题。控制题与探索题不进入三项正式基线率，但 SHALL 按题型报告有效样本数、目标品牌命中数和排除原因。

#### Scenario: 两种固定基线题计算品牌提及率
- **WHEN** 有效观测属于未提示固定基线或品牌提示固定基准题
- **THEN** 观测可进入所选固定基线的品牌提及率分子/分母，并返回题型构成

#### Scenario: 仅未提示题计算自然发现率
- **WHEN** 有效观测属于未提示固定基线题
- **THEN** 观测可进入自然发现率分母；是否进入分子由答案正文目标品牌匹配决定

#### Scenario: 控制题和探索题隔离
- **WHEN** 观测属于品牌提示控制题或探索题
- **THEN** 观测不得进入固定基线品牌提及率或自然发现率，可按题型单独报告

#### Scenario: 控制题和基线配对
- **WHEN** 发布品牌提示控制题
- **THEN** 题目通过稳定 `pair_id` 指向同一品牌、同一题集发布中的未提示固定基线题；无效或缺失配对的控制题不得用于配对分析并报告原因

#### Scenario: 题型分母分别披露
- **WHEN** 系统返回任何发现指标
- **THEN** 综合固定基线、未提示自然发现、品牌提示基准及四种题型均分别披露适用题型、分子、分母、有效数和排除原因；综合固定基线不得标为自然发现率

#### Scenario: 探索题独立于固定题集
- **WHEN** 新增、修改或移除探索题
- **THEN** 该变化只生成探索队列/版本，不改变任何品牌 `geo-core` 固定成员清单、版本或趋势队列

#### Scenario: 题目版本不匹配
- **WHEN** 观测的问题版本不属于所选问题集版本
- **THEN** 系统将其排除出该比较范围并报告不匹配/不可比原因

### Requirement: Valid sample denominator is explicit
系统 SHALL 区分通用观测有效性与范围特定资格。通用有效观测须为一次实际完成的目标品牌 × 问题 × 平台采集，具有显式成功状态、非空答案正文、可识别目标品牌和平台及该范围需要的基础配置。失败、超时、取消、未知状态、空白答案和缺基础字段的观测 MUST NOT 进入对应范围分母，并 SHALL 按原因计数。进入固定基线率还 MUST 具备正确品牌 `geo-core` 发布、问题 ID/版本、题型、别名版本及有效配置。进入控制题独立报告 MUST 具备正确品牌 `geo-core` 发布、问题 ID/版本、题型、别名版本及有效配置；无效配对只排除配对分析，不自动排除满足该独立报告资格的控制观测。进入探索题独立报告 MUST 具备独立探索队列/版本、问题 ID/版本、题型、别名版本及有效配置，不要求 `geo-core` 版本。任何范围所需版本/配置缺失时，系统 MUST 保留原始观测，排除出该范围统计并报告具体原因。相同采集请求的幂等重放按稳定观测 ID 去重；不同批次重新采集属于独立样本。系统 MUST 返回各范围有效分母。

#### Scenario: 完整成功观测进入分母
- **WHEN** 单次观测满足所选规范范围的全部有效样本条件
- **THEN** 系统将其计入对应分母一次

#### Scenario: 失败或状态未知
- **WHEN** 观测失败、超时、取消，或缺少显式采集状态
- **THEN** 系统排除该观测并按失败/未知状态计数，不得把缺失状态推断为成功

#### Scenario: 空白答案或缺少范围信息
- **WHEN** 答案去除空白后为空，或品牌、平台、题型、版本或所选范围必要配置缺失
- **THEN** 系统排除该观测并报告具体排除原因

#### Scenario: 探索题不要求固定题集版本
- **WHEN** 探索观测具备独立探索队列版本、题目/别名版本、必要有效配置和通用有效性，但没有 `geo-core` 版本
- **THEN** 该观测可进入对应探索范围的独立报告，不进入任何固定基线率

#### Scenario: 探索题缺少探索队列版本
- **WHEN** 探索观测没有可证明的独立探索队列版本
- **THEN** 保留该观测，但排除出探索规范统计并报告队列版本未知；不得以 `geo-core` 当前版本替代

#### Scenario: 控制观测缺少 geo-core 版本
- **WHEN** 控制题观测缺少可证明的品牌 `geo-core` 发布版本
- **THEN** 保留观测但排除出控制题规范独立报告及配对分析；不得因有 `pair_id` 推断发布版本

#### Scenario: 重放、重试与新批次
- **WHEN** 同一稳定观测被幂等重放、失败尝试重试，或相同问题在新批次再次采集
- **THEN** 幂等重放不得重复计数；失败尝试不进入成功率分母；新批次成功观测作为独立样本计数

#### Scenario: 零有效样本
- **WHEN** 选定范围内没有有效样本
- **THEN** 返回未定义率、分母 0 和排除原因摘要，不得显示为 0% 或 100%

### Requirement: Answer body and brand aliases are consistent
旧 V2 看板和 React 工作台 SHALL 使用同一答案正文规范和同一品牌 ID + 别名版本匹配规则。答案正文须复用 `answer_body()` 的引用/候选信源附录剔除行为；中文别名按字面匹配，拉丁别名大小写不敏感并按词边界匹配。别名版本未知的历史记录 MUST NOT 静默套用当前别名。

#### Scenario: 仅引用或来源附录出现品牌
- **WHEN** 品牌只出现在被 `answer_body()` 排除的引用或候选信源附录
- **THEN** 不视为答案正文提及

#### Scenario: 空白答案
- **WHEN** 答案正文为空或只含空白
- **THEN** 该观测不进入有效分母

#### Scenario: 拉丁别名大小写和边界
- **WHEN** 两个数据适配器处理同一目标品牌观测，文本中包含大小写不同的拉丁别名或其子串
- **THEN** 两端按大小写不敏感的词边界规则得到一致结果，嵌在更长字母/数字词中的子串不命中

#### Scenario: 同一观测跨适配器
- **WHEN** 同一完整范围观测分别经 V2 与 SQLite 适配器处理
- **THEN** 两端产出相同答案正文、品牌命中、有效性和指标归属

#### Scenario: 历史别名版本未知
- **WHEN** 历史观测无法证明所用别名集合/版本
- **THEN** 系统标记别名口径未知并排除出依赖明确别名版本的新指标，不回填当前版本

### Requirement: Brand mention rate has a declared fixed-baseline denominator
系统 SHALL 将综合固定基线品牌提及率定义为 `(M_u + M_b) / (N_u + N_b)`，其中 `M_u/N_u` 为未提示固定基线题的目标品牌提及数/有效观测数，`M_b/N_b` 为品牌提示固定基准题的提及数/有效观测数。该率不含控制题与探索题，且 MUST 明确标注为综合指标。系统 SHALL 另行输出未提示自然发现率 `M_u/N_u` 和品牌提示基准率 `M_b/N_b`，各有独立分子与分母；不得使用其它题型的分母替代。三项率的分母为零时对应率未定义。系统 SHALL 返回三项率分子/分母和题型范围，并按每题、每平台、每题型提供有效数、提及数及排除原因。一个样本最多为目标品牌贡献一次提及。

#### Scenario: 命中关联目标品牌
- **WHEN** 有效固定基线答案正文命中观测关联目标品牌的别名
- **THEN** 对该目标品牌提及分子计一次，且进入有效分母

#### Scenario: 同一答案提及其它品牌
- **WHEN** 答案还提及一个或多个未与该观测关联的品牌
- **THEN** 不因此把该样本计为其它品牌的有效观测或提及

#### Scenario: 控制题与探索题不进入固定基线提及率
- **WHEN** 问题属于品牌提示控制题或探索题
- **THEN** 不得计入固定基线品牌提及率的分子或分母

#### Scenario: 品牌提示基准率独立
- **WHEN** 返回品牌提示基准率
- **THEN** 仅品牌提示固定基准题的有效观测进入其分子与分母，并独立返回指标范围、分母和排除原因

### Requirement: Natural discovery rate excludes brand-prompted questions
系统 SHALL 将自然发现率定义为：所选未提示固定基线有效样本中，答案正文命中观测关联目标品牌的有效样本数，除以该未提示固定基线有效样本数。品牌提示固定基准题、品牌提示控制题和探索题 MUST NOT 进入其分子或分母。系统 SHALL 返回分子、分母和范围；零分母时率值未定义。

#### Scenario: 未提示问题答案命中目标品牌
- **WHEN** 有效未提示固定基线问题不含目标品牌别名，且答案正文命中关联目标品牌别名
- **THEN** 样本计入自然发现率分子与分母

#### Scenario: 未提示问题答案未命中
- **WHEN** 有效未提示固定基线问题不含目标品牌别名，答案正文未命中关联目标品牌
- **THEN** 样本只计入自然发现率分母

#### Scenario: 品牌提示题不进入自然发现率
- **WHEN** 问题属于品牌提示固定基准题或品牌提示控制题
- **THEN** 样本不得进入自然发现率分子或分母

### Requirement: Historical data remains traceable and comparable only with evidence
系统 SHALL 保留原始历史观测。缺少显式状态、目标品牌、平台、题型、问题集/问题版本、别名版本或所选范围必要元数据的记录 MUST NOT 被静默补值或纳入规范指标；可保留在明确标记的 legacy/unknown/not-comparable 旧口径视图中。只有字段完整且语义可证明的历史记录才可纳入匹配的新范围。旧口径和新口径 MUST NOT 混算。新增发现指标元数据 SHALL 先复用 SQLite 既有 `observations.extra` 扩展字段，作为可空/可缺省数据保存；缺失键保持 unknown，不回填历史值。非破坏性升级须可回滚，且不得覆盖原始数据或删除已有扩展键。

#### Scenario: V2 缺失状态或平台
- **WHEN** 旧 V2 记录没有显式状态或平台值
- **THEN** 不得默认标为成功，也不得计入新口径分母；保留旧记录并报告未知/不可比

#### Scenario: 旧记录缺少问题集或别名版本
- **WHEN** 旧记录不能证明其问题集/题目版本或别名版本
- **THEN** 保留记录及既有旧口径，但不伪造版本、不纳入新口径比较

#### Scenario: 两个看板无可比样本
- **WHEN** V2 看板或 React 工作台所选范围没有合格新口径样本
- **THEN** 两者均显示未定义率、零分母和数据不足/不可比原因，不显示成 0%

#### Scenario: 升级与回滚
- **WHEN** 数据库元数据升级失败或需回滚
- **THEN** 旧记录和旧字段仍可读取，回滚不删除新增元数据或原始观测

#### Scenario: 旧记录与新元数据共存
- **WHEN** 旧观测没有发现指标元数据，而新观测将其写入既有扩展字段
- **THEN** 旧值保持不变且元数据仍可读取；任何缺失版本继续为 unknown，不补造历史口径

### Requirement: Metric comparisons declare their scope
每项指标 SHALL 返回可比队列标识、观测时间窗、分子和分母。可比队列由目标品牌、固定问题集版本及其品牌隔离的成员问题 ID/版本集合、题型范围、平台、通道、有效采集配置指纹和别名版本组成；平台、通道和指纹是独立维度，观测时间窗不属于队列标识。指纹 MUST 仅基于实际生效配置，不得用请求配置代替；由 V2 与 SQLite 共用规范化过程：对实现前经代码确认的必要配置字段作字段白名单，字符串采用 Unicode NFC，键排序后紧凑序列化为 UTF-8 JSON，并计算 SHA-256，输出版本化标识 `sha256:v1:<hex>`。具体字段名须经代码盘点，不得猜测；密钥、凭据及易变运行字段 MUST 排除。缺失必要有效配置字段时指纹为 unknown，观测不得进入规范趋势比较。默认仅在相同平台、通道及指纹下比较。跨平台汇总 MUST 由用户显式指定固定平台集合，并同时返回各平台分层结果。基线率可在固定成员问题集合上按有效观测数汇总，不要求每条观测来自同一道题，并 SHALL 返回成员集合及每个问题、平台、题型的有效数、提及数和排除原因。只有可比队列一致的指标可跨不同时间窗做描述性比较。问题组成、问题/题集版本、平台集合、通道、配置或别名版本变化时，系统 MUST 分层展示或标记不可比，不得呈现为同一趋势。系统 MUST 同时呈现分子/分母。

#### Scenario: 相同队列的不同时间窗比较
- **WHEN** 两个指标的目标品牌、固定问题成员及版本、题型范围、平台集合、通道、采集配置和别名版本相同，但观测时间窗不同
- **THEN** 系统允许做描述性比较，并分别返回各时间窗、分子和分母

#### Scenario: 多问题固定基线汇总
- **WHEN** 多条观测属于同一固定问题集版本及其成员问题/版本集合和其它相同队列范围
- **THEN** 系统可在成员问题集合上汇总，并返回成员集合、题型构成、分子和分母

#### Scenario: 混合范围无法归一
- **WHEN** 多个版本或采集范围不能归一且用户未选定单一范围
- **THEN** 分层展示或标记不可直接比较，不合并为单一趋势

#### Scenario: 固定问题集成员或版本变化
- **WHEN** 两个时间窗的问题集成员集合或任一成员题目版本不同
- **THEN** 系统分层展示或标记不可比，不得直接合并为同一趋势

#### Scenario: 平台或口径配置变化
- **WHEN** 两个时间窗的平台集合、通道、采集配置或别名版本不同
- **THEN** 系统分层展示或标记不可比，不得直接合并为同一趋势

#### Scenario: 跨平台集合汇总
- **WHEN** 用户显式选择多个平台组成汇总范围
- **THEN** 返回平台集合及其他配置范围，仅与同一集合和配置比较，并同时提供各平台自己的分子、分母和指标率

#### Scenario: 有效配置指纹可复现
- **WHEN** V2 与 SQLite 适配器读取相同的、具备全部必要字段的实际生效配置
- **THEN** 使用同一字段白名单、NFC 规范化、键排序、UTF-8 JSON 序列化和 `sha256:v1` 算法得到相同指纹

#### Scenario: 有效配置发生变化
- **WHEN** 影响回答的必要生效配置字段值变化
- **THEN** 新配置得到不同指纹，进入不同可比队列

#### Scenario: 有效配置缺字段
- **WHEN** 影响回答的必要有效配置字段缺失或无法证明
- **THEN** 指纹为 unknown，该观测标记不可比较，不生成默认指纹

#### Scenario: 前后数值差异
- **WHEN** 两个时期指标不同但没有受控实验或其它因果识别设计
- **THEN** 只报告描述性差异，不表述为运营动作导致的因果提升

### Requirement: Brand question sets and alias versions are immutable
每个品牌 SHALL 拥有隔离的 `geo-core` 成员清单及不可变题集发布版本。该清单仅包含未提示基线、品牌提示基准及品牌提示控制题；探索题 MUST 关联独立的探索队列 ID 和不可变版本，探索题变化 MUST NOT 改变 `geo-core`。每个固定题成员至少记录稳定问题 ID、问题版本、题型、场景和适用平台范围；控制题须记录稳定 `pair_id`。发布快照中的品牌和题集/队列版本由 envelope 提供，成员不得覆盖。固定题集快照须声明 `question_set_id: geo-core`，探索队列快照须声明独立 `queue_id`。每个成员的 `applicable_platforms` SHALL 为非空且无重复的平台名集合；成员场景及问题 ID/版本 SHALL 为非空已知值。探索成员的题型必须为 `exploration` 且 `pair_id` 必须为 null；固定控制成员必须具有非空 `pair_id`。观测平台不在成员适用范围内时 MUST 从相应分母排除并报告 `question_platform_not_applicable`。GEO 产品负责人维护成员与发布版本，品牌/领域负责人审核后发布。新增/修改固定成员或改变其题型后 MUST 发布新版本，不得原位改写既有发布。品牌别名 SHALL 使用不可变版本，并记录别名来源、审核状态、生效时间；发布快照中的别名仅在来源非空、审核状态为 `approved` 且生效时间不晚于快照发布时间时有效。GEO 产品负责人维护，品牌/领域负责人审核发布。来源或审核未达发布要求、版本未知的别名 MUST NOT 被静默用于规范历史指标。

#### Scenario: 品牌隔离的题集发布
- **WHEN** 创建或发布 `geo-core` 题集
- **THEN** 题集标识包含品牌身份和不可变版本，成员清单不得与其他品牌共享或被静默覆盖

#### Scenario: 修改题集成员
- **WHEN** 新增、移除问题或修改问题文本/题型
- **THEN** 创建新的该品牌题集版本，历史发布的成员及版本保持不变

#### Scenario: 探索队列版本独立
- **WHEN** 创建探索题并发布到探索队列
- **THEN** 记录独立的探索队列 ID 和不可变版本；该记录不要求 `geo-core` 发布版本

#### Scenario: 题目平台范围限制分母
- **WHEN** 一条观测的平台不属于其不可变题集成员的 `applicable_platforms`
- **THEN** 该观测保留在原始数据中，但不得进入该题目的任何指标分母，并报告 `question_platform_not_applicable`

#### Scenario: 发布快照必需元数据
- **WHEN** 加载固定题集、探索队列或别名发布快照
- **THEN** 系统严格校验各发布类型的成员字段、场景、平台范围、题型、配对与别名审核/生效元数据；缺失或非法字段不得从当前配置或历史数据补值

#### Scenario: 未审核别名
- **WHEN** 别名没有来源、审核状态或生效时间，或别名版本未发布
- **THEN** 不将其应用于规范发现指标，并返回别名元数据缺失/未发布排除原因

#### Scenario: pair_id 唯一配对
- **WHEN** 发布固定题集中的控制题配对
- **THEN** 每个 `pair_id` 在同一品牌、同一题集版本内恰关联一条未提示基线题和一条品牌提示控制题

#### Scenario: pair_id 无效但观测存在
- **WHEN** pair 缺失一端、有重复端点，或跨品牌/题集版本
- **THEN** 该配对不得参与配对分析并报告具体排除原因；原始问题和控制题观测仍保留，可继续按控制题类型独立报告

### Requirement: Discovery metrics API makes data availability explicit
`GET /api/discovery/metrics` SHALL distinguish `not_published`, `not_comparable`, `insufficient_data`, and `ready` without changing the legacy `/api/overview` field meanings or calculations. The response SHALL include `data_quality` with `comparable`, deterministic sorted unique `reason_codes`, `cohort_count`, and `valid_cohort_count`. A valid cohort has at least one formal metric with denominator greater than zero. `comparable` is true only when exactly one cohort is returned and it has at least one valid formal metric; it does not claim every metric or source record is valid. Reason codes SHALL retain the domain exclusion, adapter, and source-identity diagnostics; an empty query scope SHALL report `no_observations_in_scope`, and an unpublished fixed set SHALL report `fixed_question_set_not_published`.

The top-level `metrics` object SHALL represent only one formal fixed-baseline cohort. With exactly one valid fixed cohort it SHALL copy that cohort's three metrics without recomputation; each metric SHALL have status `ready` when its own denominator is positive and `insufficient_data` otherwise. A metric with denominator zero SHALL have numerator 0 and rate null; a metric with a positive denominator and zero mentions SHALL have rate 0. Multiple fixed cohorts SHALL remain separate in `cohorts`; top-level `metrics` SHALL be null and SHALL NOT combine their values. A single fixed cohort with no valid formal metric SHALL remain available with its per-metric denominator and exclusions, while top-level `metrics` is null. For an unpublished fixed set or a query with no fixed cohorts, the API SHALL preserve the three-metric empty response shape with numerator and denominator 0 and rate null. The top-level `status` SHALL describe the fixed-baseline domain: `ready` when at least one fixed cohort has a valid formal metric, `not_comparable` when none do and explicit fixed-scope comparability exclusions exist, `insufficient_data` when the fixed set is published but no valid fixed sample exists, and `not_published` when `geo-core` is unpublished.

The response SHALL include an independent `exploration` domain with its own status, data quality, published queue identities, cohort breakdowns, and metric. Exploration statistics MUST only use published exploration queues and MUST NOT enter top-level fixed metrics or fixed `cohorts`. Exploration status SHALL be `not_published` when no exploration queue is published, `ready` when at least one exploration cohort has a valid sample, `not_comparable` when explicit exploration comparability evidence exists but no valid sample exists, and otherwise `insufficient_data`. Exploration cohorts SHALL remain stratified; a single exploration metric MAY be copied to `exploration.metric` only when exactly one exploration cohort exists. A missing or unknown alias release SHALL NOT be filled from defaults.

If neither `geo-core` nor an exploration queue is published, the API SHALL return the fixed-baseline empty response and exploration `not_published` without reading observations. If `geo-core` is unpublished but an exploration queue is published, the API MAY read observations solely to calculate the independent exploration domain; the top-level fixed status SHALL remain `not_published`, its three rates SHALL remain null with denominator 0, and no fixed cohort SHALL be synthesized.

#### Scenario: Fixed question set is not published
- **WHEN** the requested brand has no active `geo-core` release
- **THEN** the API returns fixed status `not_published`, three empty metric objects with zero denominators and null rates, and fixed reason `fixed_question_set_not_published`

#### Scenario: Neither fixed set nor exploration queue is published
- **WHEN** the requested brand has no active `geo-core` release and no active exploration queue
- **THEN** the API returns both domains as `not_published` and does not read the observation store

#### Scenario: Exploration queue is published without a fixed question set
- **WHEN** an exploration queue and approved alias release are active but the requested brand has no active `geo-core` release
- **THEN** the API keeps fixed status `not_published` and three empty fixed metrics, while returning eligible exploration metrics and cohorts only under `exploration`

#### Scenario: Exploration alias release is missing
- **WHEN** an exploration queue is published but the required approved alias release is missing
- **THEN** the exploration domain returns a null rate and the concrete alias exclusion; it does not infer an alias version

#### Scenario: No observations exist in the requested scope
- **WHEN** the fixed question set is published but the query yields no observations or cohorts
- **THEN** the API returns `insufficient_data`, zero denominators, null rates, and reason `no_observations_in_scope`

#### Scenario: All observations are excluded for sample quality
- **WHEN** observations are in scope but all fail, have unknown status, or have empty answer bodies
- **THEN** the API returns `insufficient_data` and includes the applicable concrete exclusion reasons; it does not convert null rates to zero

#### Scenario: Records cannot form a comparable cohort
- **WHEN** observations are present but required question, platform, alias, version, source, or effective configuration evidence is missing or invalid
- **THEN** the API returns `not_comparable`, null rates and zero denominators, and the concrete domain or adapter reason codes without inventing metadata

#### Scenario: A single cohort has partial metric availability
- **WHEN** exactly one cohort has valid observations for at least one metric but another metric has denominator zero
- **THEN** the top-level status is `ready`, the top-level metrics copy the cohort metrics, the empty metric has status `insufficient_data` and rate null, and the non-empty metric retains its independently calculated rate

#### Scenario: Multiple cohorts remain stratified
- **WHEN** the query produces more than one cohort because platform, channel, configuration, alias version, or other cohort identity differs
- **THEN** each cohort retains its own metrics; top-level `metrics` is null; no cohort values are merged; `data_quality` reports `multiple_cohorts` and the actual cohort counts

#### Scenario: Legacy overview remains semantically unchanged
- **WHEN** a client reads `/api/overview`
- **THEN** its existing fields and legacy rate calculations retain their existing meanings and are not relabeled or mixed with the fixed-baseline discovery metrics

### Requirement: Historical discovery releases remain resolvable by immutable identity
The system SHALL load the active registry and `config/discovery_metrics_release_history.json` into one verified internal release set indexed uniquely by `(brand_id, release_type, version)`. The history catalog SHALL use schema version `1` and an array of entries containing exactly `brand_id`, `release_type`, `version`, `path`, and `snapshot_sha256`; its initial repository value SHALL contain an empty `releases` array and SHALL NOT imply that a release exists. The loader SHALL provide exact-version release lookup. Active pointer lookup SHALL resolve through that same verified set. Both active and historical entries SHALL hash the canonical UTF-8 JSON representation of the complete release envelope using sorted keys, compact separators, and non-ASCII preservation. Paths SHALL be relative normalized POSIX paths under the release root and SHALL NOT resolve outside it. Duplicate identities, conflicting active/history digests, envelope identity mismatch, missing or unreadable snapshots, invalid JSON/schema, digest mismatch, and path escape MUST fail closed. Empty history with all active pointers null SHALL mean a valid unpublished state; a non-null invalid active pointer MUST remain an error. Unknown historical versions MUST remain not comparable and MUST NOT fall back to an active version. Metric inputs SHALL resolve each observation against its own recorded release versions. SQLite mappings SHALL include verified members from all releases; V2 relationship resolution SHALL retain the same original observation version metadata. The public active registry response shape SHALL remain unchanged. No historical observation SHALL be rewritten, and no database migration SHALL be introduced.

#### Scenario: Multiple versions of one release type are available
- **WHEN** the history catalog contains distinct versions for the same brand and release type
- **THEN** both remain addressable by exact version and observations enter only the cohort for their recorded version

#### Scenario: Active pointer and catalog disagree on one version
- **WHEN** the active pointer and history entry use the same brand, release type, and version but declare different SHA-256 digests
- **THEN** registry loading fails closed rather than choosing either snapshot

#### Scenario: Duplicate or invalid history entry
- **WHEN** the catalog repeats a release identity, contains an invalid envelope/schema/digest/path, or references a missing snapshot
- **THEN** the catalog is rejected and no affected metric is calculated from an unverified release

#### Scenario: Empty history and unpublished active pointers
- **WHEN** the history catalog is empty and every active release pointer is null
- **THEN** the registry loads successfully as unpublished and no release or zero-valued metric is synthesized

#### Scenario: Historical release without an active pointer
- **WHEN** a valid historical release exists while that release type's active pointer is null
- **THEN** observations citing that exact history version remain eligible for their own cohort

#### Scenario: Unknown historical release is not replaced
- **WHEN** an observation cites a version absent from both the active pointer and verified history catalog
- **THEN** it remains excluded with an explicit not-comparable reason and is not remapped to the current active version

#### Scenario: API/SQLite historical member mapping
- **WHEN** SQLite observations cite members from multiple verified fixed-set versions
- **THEN** the API supplies all verified source question mappings and returns separate versioned cohorts with correct members, counts, and exclusions

#### Scenario: Dashboard/V2 historical version resolution
- **WHEN** V2 observations reference a verified historical member through their source relationships
- **THEN** the legacy dashboard sends them through the shared service into the exact corresponding cohort, including when no active pointer exists

#### Scenario: Equivalent V2 and SQLite history observations
- **WHEN** V2 and SQLite batches represent semantically equivalent observations with the same historical versions
- **THEN** both produce the same cohort identity, member composition, rates, denominators, and exclusion diagnostics

#### Scenario: Same cohort across reporting windows
- **WHEN** two API requests use different half-open time windows but the same brand, release/member set, platform set, channel, effective configuration fingerprint, and alias version
- **THEN** each returns an independent numerator and denominator under the same stable cohort identity for descriptive comparison

#### Scenario: Cohort dimensions change between windows
- **WHEN** release/member composition, selected platforms, channel, effective configuration fingerprint, or alias version differs
- **THEN** the results remain in separate cohorts or are explicitly marked not comparable; they are not combined into one trend

### Requirement: Runtime observations retain frozen published discovery metadata
新建作业 SHALL 在创建时基于严格校验的注册表，将问题 ID、问题版本及目标平台精确匹配到同品牌已发布题集成员。作业快照 SHALL 保存题型、配对标识、对应固定题集版本或探索队列 ID/版本、别名版本、绑定状态及排除问题码。注册表不可用时 MUST 继续采集并记录 `registry_unavailable`；无匹配成员、版本不符、平台不适用或多重匹配 MUST 明确记录，且不得从当前问题配置或其他品牌推断元数据。重试作业 MUST 复制原作业快照，不得按重试时活动版本重新绑定。成功和失败观测 MUST 保留同一作业快照。历史作业缺少快照时 MUST 保持未知。该元数据 SHALL 复用 SQLite `observations.extra`，不得为此增加物理列或回填历史数据。

#### Scenario: Published membership is bound once and preserved on retry
- **WHEN** 同品牌、同问题 ID/版本及适用平台存在唯一已发布成员，且作业第一次采集失败后重试
- **THEN** 原作业、重试作业及两条观测都保留首次创建时的题型、题集/队列版本、别名版本和配对标识，即使活动注册表已变化

#### Scenario: Registry unavailable does not stop capture
- **WHEN** 新建作业时注册表缺失或校验失败
- **THEN** 作业与观测记录 `registry_unavailable` 和空的规范版本元数据，采集按原流程继续

#### Scenario: Unknown or ambiguous membership remains unbound
- **WHEN** 问题版本不匹配、平台不适用、没有已发布成员或同一问题匹配多个已发布成员
- **THEN** 系统记录明确绑定状态/问题码，不推断题型或版本，也不将观测纳入规范指标

#### Scenario: Invalid typed question release does not block capture
- **WHEN** 注册表与快照摘要有效，但 geo-core 或探索队列 payload 未通过对应类型 schema 校验
- **THEN** 相关成员版本和题型不绑定，记录稳定的发布校验问题码，采集仍可继续并保留观测

#### Scenario: Invalid alias release is not treated as trusted
- **WHEN** 问题成员快照有效，但别名 payload 未通过类型 schema 校验
- **THEN** 系统保留已验证的问题成员元数据，将 `alias_version` 置空并记录 `alias_release_invalid`，采集继续，观测不可进入要求别名版本的可比队列
