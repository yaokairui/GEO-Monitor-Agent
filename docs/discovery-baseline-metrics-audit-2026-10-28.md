# Discovery baseline metrics：只读盘点

日期：2026-10-28  
工作区：`GEO-Monitor-Agent`  
用途：阶段 1 实施准备；不代表业务实现或产品决策已批准。

## 范围与保护

- 通过 `Codex with ChatGPT · GEO-Monitor-Agent` 连接器读取 OpenSpec、代码、测试、Git 状态与文件清单；工作区为 `main`，基线提交 `e9c98ab5e34251abe859d9176472bf2106fdcaa5`，跟踪文件无暂存/未暂存 diff。
- 初始未跟踪内容 `.playwright-cli/`、`.pytest_tmp/`、`.workbuddy/`、`docs/geo-product-ux-review-2026-10-28.md`、`openspec/changes/discovery-baseline-metrics/`、`output/` 均予保留。
- 本地数据库只用 SQLite URI `mode=ro` 打开并执行 `PRAGMA query_only=ON` 与只读查询；未调用 `Store(...)` 初始化器，未读取或输出答案正文、品牌事实或 URL。正式库和演示库分别检查，演示数据不计入正式指标。
- 未连接飞书/企微生产服务，未运行测试、监测、扫描或付费调用。没有勾选 OpenSpec 任务；本轮仅新增本审计报告。

## V2 与 SQLite 字段映射

“存在”说明代码/表结构有字段；“有值”区分代码观察与本地行计数；“语义可证”要求能证明符合新规范的含义。V2 远端记录未读取，不能把适配代码的字段映射当作远端历史覆盖率。

| 数据项 | V2 / 飞书与企微适配 | Workbench SQLite | 存量覆盖与语义 |
|---|---|---|---|
| 目标品牌与稳定 ID | 监测经 `企业` 关系连接实体；适配器读取实体 `record_id`、实体编号及标准名称。问题库另有品牌标识。V2 指标以实体名称/别名选目标。 | `brands.id` 固定为 `hongdetang/hepu/mediste`；`observations.brand_id` 非空且外键关联。 | 正式库 42/42 条观测有 `brand_id`，但当前库只含本地 runtime 观测；V2 实际记录数未知。实体名到品牌 ID 的稳定映射仍需产品规则确认。 |
| 问题 ID、正文、版本 | 问题 `record_id`、问题编号、用户问题；监测关联问题。未见题目版本字段或问题集版本。 | `questions.id/prompt/version`；`question_versions` 保存逐题快照；观测与 job 有 `question_id/question_version`，job 有 prompt snapshot。 | 正式库 51 个问题、51 条版本快照；42/42 条观测有问题 ID 和逐题版本。逐题版本不能证明它属于哪个固定题集或题集成员集合。 |
| 题型、题集成员 | V2/企微看板映射没有题型、固定基线/控制/探索分类或题集版本。 | 表结构没有规范题型/题集版本列；额外 JSON 可存任意键。导入器对部分内容选题有 `question_kind`，不等于 GEO 基线题型。 | 正式库 42/42 条观测没有可证明的规范题型或题集版本。现有问题版本快照只证明逐题内容历史。 |
| 平台 | 监测表读取实际 AI 平台；问题库保存目标平台集合。 | `observations.platform`、`questions.platforms`、`jobs.platform`、`batches.platforms`。 | 正式库 42/42 条观测有平台；51 个问题中 31 个有非空目标平台列表。平台名称相同本身不能证明通道和配置可比。 |
| 通道、采集配置 | V2/企微看板映射不保存 web/API 通道或有效采集设置。 | 观测和 job 有 `channel`；观测 `extra.capture_settings` 记录 channel、model、requested/effective 模式字段。 | 正式库 42/42 有 channel，40/42 有配置对象和 model；40 个对象的 effective 模式值均非布尔值（未知），所以没有观测能证明完整有效配置。演示库 12/12 有 channel 与配置对象，但 effective 值同样未知。 |
| 采集状态 | V2 监测字段可能带 `采集状态`，但企微 loader 不映射该字段；`build_v2_dataset()` 对缺失值默认 `completed`。 | `observations.status NOT NULL DEFAULT 'unknown'`；runtime 保存 `completed/partial/failed` 等状态。 | 正式库状态分布为 completed 40、failed 2；两条失败记录答案为空。演示库 12 条均 completed。V2 历史状态覆盖未知，默认值不能作为成功证据。 |
| 答案正文、时间、观测 ID | V2 监测字段为 `AI回答内容`、毫秒 `监测时间`、远端 `record_id`/监测编号。V2 计算使用 `answer_body()`。 | 观测有 `answer/collected_at/id`；runtime 另外把 `raw_capture/raw_hash` 放入 `extra`。导入回答可能保留原始格式。 | 正式库 40/42 有非空答案及 raw capture，42/42 有采集时间和本地观测 ID。当前 42 条均无 source/external_id（本地 runtime）；ID 稳定标识本地观测，不自动跨系统去重。 |
| 品牌别名及版本/来源 | V2 在 `core/pipeline.py`、`scripts/dashboard.py` 各有硬编码别名。没有别名来源或别名版本字段。 | `workbench/store.py` 有独立 `ALIASES` 常量；数据库没有规范别名版本字段。 | 两个数据库都无可证明的别名版本；正式库 42/42 条观测缺此口径证据。历史答案不得用当前别名表回算为新口径。 |
| 批次、重试、幂等与导入去重 | V2 dashboard 数据模型没有采集批次、job 重试、幂等请求键。远端记录编号不能证明是一次重试还是新采样。 | `batches.idempotency_key` 唯一；`jobs.attempts/observation_id`；重试创建新批次和 job，并写 `parent_batch_id/retry_of_job_id` 到 extra。观测以 ID 标识；导入通过 source+external_id 和确定性本地 ID 去重。 | 正式库 2 批均有幂等键；42 个 job 均有 attempts 与 prompt snapshot；2 条失败观测已保存。当前 42 条无 source/external_id，所以本次没有导入去重链。相同内容不同 ID 仍可能重复。 |
| 当前有效样本、分子/分母及排除原因 | `_valid_discovery_sample()` 要求 question、answer、entity 和 `capture_status == completed`，但字段缺失默认成功；自然发现率只算未带品牌提示词的问题。品牌露出率等其它率以所有 monitors 为分母。没有缺失原因计数。 | overview 有效样本为 status `completed/success` 且 answer truthy；提及率为有效观测中匹配 ALIASES 的数量/有效观测数。自然发现分母是有效且问题非空、问题不含品牌别名的观测；不要求平台/版本/配置。没有排除原因计数。 | 正式库当前规则为有效 40/42、品牌提及 32/40（80%）、无品牌提示分母 8、自然发现 0/8。该值是旧口径，不能解释为新固定基线结果。严格按 OpenSpec 新规范计，42 条中规范完整观测为 0；至少题集版本、题型、别名版本均缺失，且 40 条有效记录的有效采集配置无法证明。 |

### 本地只读覆盖率汇总

| 数据库 | 观测 | 当前旧口径有效 | 旧口径提及分子/率 | 旧口径自然发现分子/分母 | 新规范完整观测 | 主要缺失 |
|---|---:|---:|---:|---:|---:|---|
| 正式 `data/workbench/geo.db` | 42 | 40 | 32 / 80% | 0 / 8 | 0 | 42 条均无题集版本、规范题型、别名版本；40 条成功观测的 effective 配置不能证明；2 条失败/空答案 |
| 演示 `data/workbench-demo/geo.db` | 12 | 12 | 3 / 25% | 0 / 0（未定义） | 0 | 12 条均无题集版本、规范题型、别名版本；effective 配置不能证明；演示数据不属于正式业务覆盖 |
| V2 远端历史 | 未读取 | 未知 | 未知 | 未知 | 未知 | 本轮禁止访问外部生产服务；本地库 42 条观测均为 runtime，未发现 V2 导入观测 |

排除原因按行可能重叠，不能相加作为互斥总数。正式库 `status` 列是有值的，但 V2 导入缺少状态时会被旧看板默认成 completed；“字段有值”不等于“来源显式证明成功”。有效配置 JSON 中存在模式字段名，但有效值均为 unknown，故不能作为固定队列的配置证据。演示数据仅用于隔离验算，不应作为品牌业务指标。

## 问题集与可比队列

### 现有能力

- SQLite `questions.id` 持久稳定；本地新建 ID 是随机生成，导入 ID 从 source/table/external_id 确定性生成；`code`/问题编号只是额外字段，不能作为唯一不可变 ID 的保证。
- `upsert_question()` 修改时递增 `version` 并写 `question_versions` 快照；批次 job 另存问题版本及 prompt snapshot。
- 问题有 scene、enabled、目标平台、deep/web 配置；请求可选择品牌、平台、scene 及 web/API/mixed 模式。
- 尚无固定题集 ID/版本、成员清单、四类 GEO 题型、别名版本及历史队列成员证据。启用状态不能代替题集成员关系。

### 最小管理建议

1. 复用持久化 question ID 和现有 question version；不以可编辑问题文本生成 ID。
2. 建立不可变的固定题集 manifest：稳定题集键 + 递增发布版本 + 成员 `{question_id, question_version, brand_id, question_type, platform_scope}`。新题、改题、成员或类型变化都发布新版本；旧 manifest 保留。
3. 将题型固定为 `baseline_unprompted`、`baseline_branded`、`control_branded`、`exploratory`。品牌提及率可按 OpenSpec 规则汇总前两类；自然发现率只统计第一类；控制与探索单独报告。
4. 新 batch/job 在计划时冻结 manifest 版本、成员题目版本及别名版本；观测保留同一队列身份和实际配置。历史观测只有在采集时的不可变映射/原始字段能证明成员与版本时才可归入队列，否则为 unknown/not-comparable。
5. 首期默认按单平台、channel、effective capture-settings fingerprint 比较。跨平台须显式指定平台集合并固定每个平台的有效配置指纹；配置或平台集合改变时分层。固定问题集是多问题成员集，可汇总总体率，但须同时返回每题/平台的有效数、提及数和排除数；采样构成变动时展示分层和构成提示，不声称效果改善。
6. V2 与 SQLite 的历史数据目前不能仅凭平台名称比较：V2 入口没有可靠的通道、配置、题集/题目版本和别名版本。跨入口只在同一观测或新观测具备相同完整队列元数据时对比；其它旧数据保留 legacy 口径。

以上是建议，不替产品负责人决定题集管理方、平台交集或别名维护责任。

## 匹配、失败与采样语义

- `answer_body()` 在第一个精确标记 `【引用信源】` 或 `【候选信源】` 处截断并 strip；不识别其它来源格式/引用语法，若标记出现在正文中也会截断后文。
- `core/evaluator.py` 匹配不区分大小写但无拉丁词边界；V2 pipeline 使用 casefold 子串；V2 dashboard 与 Workbench store 使用 lower 子串。WorkBench overview 不直接调用 `answer_body()`，虽然新采集 runtime 另存已剥附录的 answer，历史导入不一定剥离。`hepu` 嵌入更长英文/数字词时均可能命中。
- V2 通过关系取一个目标实体，SQLite 每条 observation 只有一个 `brand_id`，并验证其与 question/job 品牌一致；当前目标品牌按显式关联品牌判断，不因答案提及其它品牌扩展观测归属。
- runtime 成功/部分/失败采集都保存 observation；空回答以 failed 记录保存。当前 overview 排除 failed/partial，但不输出原因分类。job attempts 是执行次数，不是独立有效样本数。
- 重复 batch 请求同 idempotency key 返回已存在 batch；采集重试使用新的 key、batch/job/observation ID，并保留 parent/retry_of 链。不同 batch 的重新采集是独立观测。远端同步重试复用原观测的确定性监测编号，不应生成新采样。
- 导入用 source+external_id 与确定性 ID 幂等更新；不同 source/external_id 下的相同内容不会自动去重。导入器为关联观测写入关联问题的当前 version，但不会读取原记录的显式 `question_version`；这不足以证明历史采集时版本。

### 必要的边界测试清单

- 缺失/unknown/failed/partial/completed 状态、空白答案、平台/题集版本/题型/别名版本/通道/有效配置缺失；所有排除原因独立计数，分母为零返回未定义。
- `answer_body()` 无标记、每种标记、两种标记先后、标记出现在正文、空白结果；明确其它引用格式的处理。
- 中文字面匹配、拉丁别名大小写、英文/数字邻接词边界、标点/连字符/中英混排、别名版本未知；来源附录唯一命中不算正文提及。
- 同一答案多品牌但 observation 只关联一个目标品牌；V2 多实体关系缺失/多个时不得静默选错目标。
- 同 idempotency key 重放不产生新样本；失败尝试被保存但排除；重试新 batch 与新 observation 计为新采样；同步重试不复制观测；同 source/external_id 重复导入幂等，不同 ID 重复内容有明确处理。
- 多成员题集按相同 manifest 汇总；逐题版本/成员、平台集合、channel、配置指纹、别名版本变化时分层/不可比；两适配器同观测结果一致；相同队列不同时间窗可作描述性比较。

## 最小实施顺序

| 顺序 / 文件 | 依赖 | 风险 | 测试与验收 |
|---|---|---|---|
| 1. 领域有效性与排除原因：新增纯函数模块（建议 `core/discovery_metrics.py`），复用 `core/evaluator.py` | 产品确认有效状态枚举、题型定义 | 把同步失败误作采集失败，或把缺失值补成成功 | 纯函数覆盖每种状态/缺字段/零分母；分子分母和排除原因可重算 |
| 2. 正文与版本化别名：`core/evaluator.py`、`core/pipeline.py`、`workbench/store.py`、`scripts/dashboard.py` | 先检查 `answer_body()` 与 alias 来源 | 修改露出评估会影响其它评分；词边界改变历史数值 | 同一输入经 V2/SQLite 适配后正文和目标品牌命中一致；旧失败行为有回归用例 |
| 3. 固定题集与队列契约：`workbench/store.py`、`workbench/runtime.py`、`workbench/models.py` | 产品确认题集 owner、稳定键、发布/审批职责 | 题集发布后成员漂移；迁移时把历史猜成有版本 | manifest 不可变；batch/job/observation 可追踪题集、成员题目版本、题型、alias version 与配置 |
| 4. V2/SQLite 适配：`scripts/dashboard.py`、`workbench/store.py`、`workbench/importer.py` | 统一领域 DTO 与历史 raw 字段策略 | V2 缺状态默认成功；importer 将当前题目版本误配历史观测 | 旧记录缺元数据分类为 unknown；相同观测跨适配器分类/命中一致 |
| 5. 指标与 API：领域模块、`workbench/store.py`、`workbench/api.py`、`workbench/models.py`、`web/src/types.ts` | 适配器输出已规范化观测 | denominator 变化造成 UI 数值跳变 | API 返回 queue/window、题型构成、per-question/platform counts、numerator/denominator 和排除原因；零样本为 null |
| 6. 看板：`scripts/dashboard.py`、`web/src/Overview.tsx` 及 React 类型/测试 | API 契约稳定 | 旧看板/React 分层展示不同 | 同一数据集两入口一致；未知历史与新口径清楚分开；采样构成变化有提示 |
| 7. 非破坏性升级与回滚：`workbench/store.py` 迁移入口、运维备份/恢复路径 | 完整迁移方案和只读覆盖率评估 | SQLite WAL/备份遗漏、启动时意外写库 | 可空 additive schema 升级、备份副本演练、回滚旧展示但保留原始字段；测试升级前后数据行数/摘要一致 |

## 待产品负责人确认

1. 固定核心题集由谁维护、谁批准发布，稳定题集键和版本如何发放？
2. 四种题型的纳入规则与品牌提示基准题和品牌提示控制题如何区分？
3. V2 和 SQLite 的比较范围是严格平台交集还是按显式平台集合分层？每个平台哪些实际配置字段构成 fingerprint？
4. 品牌/产品别名由谁提供和审核，版本生效时间及来源凭证如何管理？
5. 总体多问题率是否默认保留按观测数加权，同时强制提供逐题与平台分层、样本构成变化提示？

OpenSpec `tasks.md` 的 1.1–1.4 在产品决策与 V2 历史覆盖率未完全核实前保持未勾选。本报告未修改 OpenSpec；阶段 1 业务实现未开始。
