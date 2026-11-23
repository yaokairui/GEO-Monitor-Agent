## Context

指标服务已有固定队列版本、成员问题集合、题目版本、题型、平台、通道、有效采集配置指纹、别名版本、时间过滤、稳定观测 ID 去重、来源冲突隔离和三项率聚合。`DiscoveryQuery` 的时间范围采用 UTC 半开区间。Runtime 已保存批次、jobs、重试关系和发现元数据快照；但每个批次的 planned 数量只反映实际创建的 jobs，不是根据不可变发布清单独立构造的预期采样集合。聚合器中的逐题 breakdown 主要由实际观测产生，未观察到的成员未必出现。因此当前有效观测分母不能证明预期队列覆盖完整。

C3b-1/C3b-2 记录一对机会基线与复测，并在任务详情呈现单次反馈。该数据用于单观测描述，不等同于某个窗口内固定题集的全量采样，也不应跨任务拼接成队列效果。

## Goals / Non-Goals

**Goals**

- 先证明一个窗口内计划采样范围和每个预期位置的最终状态，再允许其参与完整队列比较。
- 保留失败尝试、未安排位置、未完成位置、重复及来源冲突的独立诊断。
- 按采样位置而不是 job 或 observation 行数统计覆盖；一次成功重试只完成一个预期位置。
- 对前后窗口使用完全一致的固定队列与可比维度，并分别复用现有综合固定基线提及率、未提示自然发现率、品牌提示基准率。
- 保留题目、平台、题型的分子、分母及排除原因；单独报告覆盖分母与指标有效样本分母。
- 保留未知历史状态，不补造历史采样计划、成员、版本或配置。
- 将队列差异描述为观察到的前后变化，不作行动导致变化的因果声明。

**Non-Goals**

- 不重新实现现有三项率、答案正文处理、别名匹配或指标适配器。
- 不用单次机会复测或未关联的任务集合冒充完整队列窗口。
- 不把失败尝试、幂等重放或同一采样位置的额外观测计作新增预期位置或有效分母。
- 不自动启动监测、扫描、内容发布或付费模型调用。
- 不把探索队列并入固定 `geo-core` 题集，不修改旧指标口径，不推断历史元数据。
- 不作因果归因、业务转化归因或无数据支持的提升目标。

## Decisions

### 1. 分两道门实施

C3c-0 先落实采样计划、窗口、位置身份和覆盖判定契约；验证能从运行时 jobs/重试/观测可靠归并到每个预期位置，并能明确表示未安排或失败。C3c-0 未通过独立验收前不得展示完整队列率。C3c-1 才接入前后窗口指标计算及 Overview 展示。首次 C3c-0 规划交付只包含本 change 的 OpenSpec 文档；本文不代表业务实现已完成。

### 2. 采样计划冻结完整发布成员与位置级实际分配

每个计划必须直接引用并枚举同品牌有效 `geo-core` 发布的完整成员清单，不得从 `Runtime._select()` 或当前启用问题列表反向重建/缩小预期范围。计划至少冻结 `brand_id`、`geo_core_version`、成员集合摘要、每个题目 ID/版本/题型和成员适用平台、别名版本、采样规则版本及计划创建时间。生成预期成员时先读取完整、已验证的发布快照，再逐个校验本地问题及版本能否映射到发布成员；映射缺失、版本不符或本地题目停用时，该发布成员仍保留在预期审计中，对应位置标记未安排及具体原因，绝不静默删除。

通道与配置按实际采样分配表达，而不是将全局 `channel_set` 和单个配置指纹与所有平台做笛卡尔积。计划保存 `platform_channel_assignments`；每条分配至少包含 `question_id`、`question_version`、`platform`、实际生效的 `effective_channel` 和该位置的 `effective_config_fingerprint`。每个预期位置冻结自己的成员、平台、通道、配置指纹和别名版本。若分配配置不能从解析后的有效运行配置中证明，则该位置标记 unknown/unavailable，不得使用请求参数或默认值代替。若相同平台不同问题的有效配置不同，应保留各自位置分配。

### 3. 窗口及位置身份

窗口具有稳定 `window_id`、同一采样计划快照、UTC `start_at` / `end_at` 和明确半开边界 `[start_at, end_at)`，并具有 `window_status`：`planned` 表示范围已冻结且尚未开放采样；`open` 表示允许窗口内采样和重试；`closed` 表示窗口已结束且最终覆盖状态已冻结。窗口只能在 `end_at` 到达后关闭；关闭时未安排、失败或未完成的位置保留各自终态。关闭后的迟到结果仅保留为审计尝试，不改写该窗口的位置终态或覆盖状态。计划创建后成员、适用平台及每位置的通道/期望配置不可变；变更须建立新计划/窗口身份。首版每个发布成员 × 适用平台分配仅有一个预期位置。如未来要求重复采样，必须显式添加 `sample_ordinal` 并发布新采样规则版本；不得将额外运行隐式解释为更多预期样本。

每个预期位置有稳定 ID，并保留其品牌、固定发布、成员问题和版本、题型、适用平台、实际通道、位置级有效配置指纹、别名版本及窗口身份。计划成员到作业的映射必须覆盖完整发布清单；所有未映射成员仍可见并报告未安排原因。实际 job、重试 lineage、batch、observation、采集时间、状态、实际配置指纹、别名版本和来源发布快照均关联到该位置。幂等 replay 使用稳定 observation ID 去重。对每个位置只能归并出一个唯一最终成功观测；首次失败后重试成功仍只完成一个位置。一个位置出现多条不等价成功观测时须标记重复/歧义，不静默挑选一条。跨品牌或外部来源身份冲突同样不能被静默归并。

### 4. 失败和窗口归属

失败、超时、取消、未知状态、空答案、无观测、未创建 job 和不适用位置分别保留覆盖状态/原因。失败尝试不进入提及率分母，但在覆盖审计中计数。采样位置最终成功结果须有显式成功状态、非空答案正文、可识别目标品牌与平台，且实际通道、位置级配置指纹、别名版本、发布成员身份与预期一致，采集时间落在该窗口 UTC 半开范围内；窗口外完成的重试不能回填该窗口的完整覆盖。窗口关闭时冻结覆盖结论；关闭后收到的迟到 observation/retry 仍作为审计尝试保留，但不得改写关闭窗口的位置终态或 `coverage_complete`，也不得用于该窗口指标。每个成功位置还冻结原始答案正文的 SHA-256 摘要（不复制答案正文）；比较时校验实时观测正文摘要，若答案缺失、摘要缺失或发生修订则 fail closed，防止历史率随原始观测编辑改变。重试不得改写原计划、采样位置身份或该位置的预期分母。

### 5. 覆盖完整性与指标样本量分开

覆盖字段至少包括 `expected_slots`、`scheduled_slots`、`successful_slots`、`failed_slots`、`missing_slots`、`duplicate_slots`、`unknown_slots` 及 `coverage_complete`。`scheduled_slots` 只表示预期位置已映射到批次 job，不代表该位置已具备比较资格；配置、版本等资格问题必须通过最终状态及独立原因码报告，保留已创建 job 的尝试 lineage。完整性按“所有预期位置恰有一个唯一、可核验的成功结果”判断，覆盖率为 `successful_slots / expected_slots`。预期位置为零时窗口不得视为完整，不产生 0% 队列指标。若存在身份重复/冲突、配置或版本未知、未安排位置、失败或未完成位置，覆盖不完整并返回独立、稳定的原因码。

完整覆盖分母 `expected_slots` 与每项 GEO 率的有效观测分母 `N_u`、`N_b` 分开报告。只有状态为 `closed` 且 `coverage_complete=true` 的窗口可参与队列比较；`planned`/`open` 窗口即使当前所有可见 jobs 都成功，也不得提前显示为完整或计算前后差值。覆盖不完整的关闭窗口可提供采样诊断，但不得作为完整队列行动前后率的窗口。即便覆盖完整，三项指标各自仍按既有有效样本及互斥题型口径计算；零率分母返回 `null` 与数据不足，绝不显示为 0%。

### 6. 前后窗口可比性

窗口比较使用稳定 cohort 身份，至少包含同一 `brand_id`、`geo_core_version`、成员集合摘要、成员 question ID + question version + question type、平台集合、每个成员/平台对应的实际通道分配、别名版本、采样计划/纳入规则版本及每位置一次的采样规则。前后两个窗口均须状态为 `closed` 且独立 `coverage_complete=true`。有效配置按位置/平台保存与校验；比较前后时要求同一可比位置上的配置指纹一致，不要求不同平台之间的指纹相同。相同平台内若题目配置确有差异，按相同位置逐项匹配。不同平台的采集器或模型配置可各自不同，但必须保留平台分层。同一采样计划身份不能掩盖实际 job 的配置、通道、别名或发布快照偏离；每个实际位置都须与预期证据一致。

任一必需身份/版本/成员/适用范围/通道/有效配置/别名/采样规则不同或未知时，结果返回 `not_comparable` 或分别分层，不合并。平台默认分别分层；用户显式选择固定平台集合时才允许汇总，并强制附带每个平台各自的分子、分母和率。探索队列独立展示，不进入固定 `geo-core` 指标。固定控制题的配对关系沿用既有同品牌、同发布、一对一 `pair_id` 验证。

### 7. 率、差值与解释

对每个合格完整窗口，复用现有指标计算：综合固定基线品牌提及率 `(M_u + M_b) / (N_u + N_b)`，未提示自然发现率 `M_u / N_u`，品牌提示基准率 `M_b / N_b`。前后窗口每项分别返回分子、分母和 rate；仅当前后 rate 均有定义且 cohort 完全相同时返回百分点差值 `after - before`。分母为零返回 null rate、null delta 及数据不足原因。

窗口比较响应附带两个窗口的覆盖审计、预期/成功/缺失/失败/重复/未知位置数、成员集合、时间范围、队列/题目/别名/配置/采样规则版本、逐题/平台/题型 breakdown、每指标分子分母及分离的排除原因。指标样本排除、窗口覆盖缺口、适配器诊断、身份冲突分别报告，不能收敛成模糊数据质量标签。文案只表示描述性前后差异，不得暗示行动导致该差异。

建议结果状态为 `ready`、`insufficient_data`、`not_comparable`、`not_published`。只有两个完整可比窗口且至少有一项可计算指标时为 `ready`；缺少预期位置或有效样本为 `insufficient_data`；关键 cohort 维度不匹配为 `not_comparable`；固定题集未发布为 `not_published`。

### 8. 历史兼容与持久化

历史观测或任务未保存采样计划/窗口/位置快照时必须为 unknown/not_comparable。不得根据当前活动题集、当前通道、请求参数或当前别名回填历史计划或窗口元数据。实现持久化时优先评估 SQLite 现有 `extra` JSON；只有需要唯一性、查询或事务保证且证明扩展字段不够时，才提出可空、非破坏性 schema 迁移及回滚方案。任何迁移不得删除、重写或批量推断既有观测。API 必须为只读查询且不能启动采集运行时；应以临时数据库行数/状态前后不变验证。

## Test Strategy

- 固定题集每个成员 × 适用平台的已冻结实际分配生成预期位置；通道和配置是该位置的属性，不做全局通道笛卡尔积；同一计划重放产生稳定身份。
- 未安排 job、无 observation、各类失败、空答案、未知状态、窗口外完成均导致窗口不完整，且有区分原因。
- 首次失败后成功重试只完成一个位置；相同 observation ID replay 只计一次；不同成功观测落在同一位置时判为重复/歧义。
- 实际发布/题目/题型/平台/通道/配置/别名与计划不一致或缺失时 fail closed；不从当前配置回填。
- 预期位置为零不产生完整窗口或零百分比；窗口覆盖分母与指标有效样本分母独立返回。
- 完整可比窗口复用三项率公式；各自零分母为 null；题目、平台和题型 breakdown 与总量一致。
- 前后任一窗口不完整、固定发布或成员摘要不同、题目版本变化、平台/通道/配置/别名/采样规则变化时，不生成合并差值。
- 显式跨平台汇总仍返回平台分层；探索题变化不改变固定队列；控制题一对一关联继续验证。
- 旧历史数据和未知版本保持 unknown/not_comparable，不回填；API 重复读取无数据库写入，schema/行数/任务状态保持不变。
- UI 对 `ready`、`insufficient_data`、`not_comparable`、`not_published` 显示明确说明、前后分母、覆盖缺口和非因果提示；不会把单次任务复测当作队列窗口。

## Risks / Trade-offs

- 新增不可变采样计划/窗口位置会增加持久化和运行时关联复杂度；先以 C3c-0 单独验证样本位置身份及 retry 归并，再开发比较 UI。
- 旧批次的 planned 数量不足以重建预期完整队列；历史队列结果会保持 unknown，短期可比较数据量有限。
- 有效配置指纹可能因平台/通道而异；默认保留独立 cohort 分层，不做隐式跨平台合并。
- 重试跨越窗口边界时会保留尝试链但不能倒填原窗口；需要明确报告窗口外结果。
- 部分采集、重复成功或未知来源会令窗口不完整，降低可用性但避免虚假的完整队列结论。
- SQLite `extra` 可以存简单元数据，但无法天然保证采样位置唯一约束；实现阶段应优先证明稳定幂等写入/事务是否足够，不能在设计未验证前贸然增加复杂表或物理迁移。

## Open Questions

无待用户决策。本阶段采用已接受的默认值：按品牌隔离固定队列、每成员 × 适用平台的已冻结实际分配每窗口一个位置、重试归并到原位置、UTC 半开时间窗、平台默认分层、未知不推断、只做描述性比较。未来重复采样须显式增加 `sample_ordinal`，不通过复制通道或配置分配隐式扩充预期位置。实现前若代码审查证明现有 SQLite `extra` 无法安全表达位置唯一性，应在具体实施计划中给出最小非破坏性存储方案并经独立审查。

## C3c-1 window discovery and Overview selection

The comparison workflow uses the existing closed-window records and existing comparison API. Add `GET /api/discovery/windows?brand_id={brand_id}&limit=50` as a read-only discovery surface. It joins `discovery_windows` to `batches`, filters by the requested valid brand, `status='closed'`, and the current runtime's `batches.is_mock` environment, orders by end time newest first, and caps the response at 50. The response contains stable window and batch IDs, UTC bounds, release and sampling-rule identities, plan status, and aggregate coverage counts only. It does not expose snapshots, answers, observations, or attempt rows. Incomplete closed windows remain listed so the operator can diagnose them; the existing comparison endpoint determines eligibility.

Overview loads the list whenever the selected brand changes and presents before/after selectors. Each option summarizes the date range, batch, successful/expected slots, coverage completeness, and fixed-set version. The selected IDs are distinct and always belong to the current brand. Brand changes clear both selections and results; aborted or stale requests cannot repopulate another brand's view. The comparison request continues to use `GET /api/discovery/windows/compare`, and the result keeps coverage and eligible metric denominators separate, shows the three fixed metrics and independent question-type summaries, and states that observed differences are descriptive rather than causal.

The endpoint has no schema migration or write path. Query failures return an explicit service-unavailable response; invalid brand and out-of-range limits fail validation before a database query. Tests verify brand/environment/lifecycle isolation, bounded metadata-only output, inclusion of incomplete closed windows, empty results, and no database mutation or monitoring execution.
