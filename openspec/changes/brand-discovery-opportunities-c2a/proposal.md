## Why

品牌缺席机会已能从可比监测队列生成，但运营者还需要区分“回答与已核实事实冲突”和“来源核验异常”。现有人工核验记录已包含这类证据，C2a 将其只读投影为不同类型的可复核机会，避免来源失效被误报为答案错误。

## What Changes

- 新增只读的准确性证据机会映射，分别呈现经人工确认的事实冲突和来源核验异常。
- 仅将当前有效、同品牌且有凭证的已核实事实，与原始回答中经人工标注的冲突主张配对后，视为已核实事实冲突。
- 将 `invalid`、`broken`、`contradicted` 来源保持为独立信号；来源异常不自动推断为回答事实错误。
- 对自动诊断、过期事实、缺少原回答或核验关联不完整的记录返回需复核/证据不足状态。
- 在既有观察人工复核记录中保存被核验事实的内容指纹；若当前事实内容与复核时不同，机会降为待复核。历史记录没有指纹时不补造，保持待复核。
- 复用 C1 机会 API 与现有核验记录，不新增数据库表、不改变人工核验步骤、不创建任务。

## Capabilities

### New Capabilities

- `brand-accuracy-opportunities`: 将人工核验的事实冲突和来源核验异常分别投影为可追溯的只读机会。

### Modified Capabilities

无。

## Impact

- 扩展 `workbench/discovery_opportunities.py` 与 `/api/discovery/opportunities` 的只读响应。
- 读取现有 observations、diagnoses、facts 和 evidence；只在既有 observation 人工复核写入路径中附加事实内容指纹。不修改 `workbench/diagnostics.py`、来源核验流程或数据库 schema。
- 不涉及竞品识别、回答推荐判断、首页展示、任务创建、模型调用或外部服务。
