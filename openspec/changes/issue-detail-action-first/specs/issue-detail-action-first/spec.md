## ADDED Requirements

### Requirement: Action-first issue details

问题详情 MUST 在主要阅读路径中呈现问题标题、观察事实、建议行动和验收方式，用户不需要先展开完整证据即可理解建议。

#### Scenario: Open an issue with a diagnosis

- **WHEN** 用户打开一条已加载的问题详情
- **THEN** 品牌、问题状态、优先级、观察事实、建议行动和验收方式均可见
- **AND** 创建待审核任务的入口位于完整证据之前

### Requirement: Progressive disclosure of source material

问题详情 MUST 以可键盘操作的原生折叠控件提供完整观测回答与诊断依据，不得以摘要或截断文本替代原始内容。

#### Scenario: Expand original observation

- **WHEN** 用户展开原始回答区域
- **THEN** 界面显示来自原始观测记录的完整回答正文
- **AND** 原始问题、平台、通道、采集时间和查看批次入口保持可用

#### Scenario: Expand diagnosis evidence

- **WHEN** 用户展开诊断依据区域
- **THEN** 界面显示现有诊断假设、全部证据来源与引用片段、核验状态及未知项
- **AND** 不改变任何证据数据或核验状态

#### Scenario: Observation has no answer body

- **WHEN** 原始观测记录没有回答正文
- **THEN** 界面明确说明无回答正文
- **AND** 不把问题摘要或诊断观察描述为完整回答

### Requirement: Preserve existing issue actions and errors

信息层级调整 MUST 保留现有加载、错误重试、批次导航、返回及创建待审核任务行为。

#### Scenario: Observation request fails

- **WHEN** 读取原始观测失败
- **THEN** 界面显示可读错误和现有重试入口
- **AND** 问题详情中的行动与验收内容仍可访问

#### Scenario: Disclosure interaction

- **WHEN** 用户展开或折叠回答或诊断依据
- **THEN** 仅改变显示状态
- **AND** 不触发监测、不写入数据、不创建任务
