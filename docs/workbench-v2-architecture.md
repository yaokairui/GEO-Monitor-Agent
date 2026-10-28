# GEO Monitor V2 架构与实施审计

更新日期：2026-10-25。审计基于工作区源码、README 与现有配置契约；`.env`、浏览器 profile 和远端业务表数据未读取。

## 现状与复用边界

项目原有运行时是 Python CLI：`run.py` 读飞书或企微问题库，按问题 × 平台调度网页/API collector，经 `GeoMonitorPipeline` 采集、评估，再写飞书、企微或双写；`scripts/browser.py` 管理本机 Chrome CDP；`scripts/dashboard.py` 读取表格并生成静态 ECharts HTML。平台包括 DeepSeek、豆包、Kimi、元宝、千问、文心一言。题库过滤、品牌、场景、深度思考/联网请求选项、实体质检与来源抽取都在原契约内。

现有主数据仍在飞书/企微表格，工作树内另有 V1/V2 schema、迁移工具及 HTML 报表。仓库没有原生关系数据库、HTTP API 或 SPA；新增层使用 FastAPI、SQLite、React/Vite/TypeScript。旧 Pipeline、Collector、V2 字段契约和静态报表继续作为正式采集及远端写回的执行核心。

原表可通过已配置字段契约查看：问题库含品牌、问题、场景、平台、启用、请求选项；监测记录含平台、回答、评估、同步状态；信源明细通过监测关联记录 URL、标题、引用内容及域名等级。可配置知识、内容、发布表也已在 `core/base_v2_schema.py` 描述。旧记录字段不能可靠证明实际采集通道、批次、模型、有效回答片段或引用核验状态；导入不补造这些值。

## V2 运行架构

```text
React/Vite 静态页面
        │ 本机 JSON API
FastAPI ───── SQLite (WAL; 品牌、问题版本、批次、作业、回答、证据、诊断、任务、事实、资产、同步、复测)
        │                                ▲
        └──── 持久 worker ── GeoMonitorPipeline / 现有 collectors / 飞书与企微适配器
```

应用启动只启动本机 HTTP 服务和 worker，不触发真实采集。用户点击后先预检并将批次与作业写入 SQLite，再由独立 worker 执行。页面轮询已保存状态；异常重启标记中断但不自动重新询问。跨进程运行锁防止工作台 worker 与原 CLI 同时占用 Chrome。浏览器、API 与表格适配器构造/预检均不提交真实问题。

## 能力范围与证据边界

首版已有总览、监测记录/批次、诊断、审核任务、品牌事实/资产五页；原始回答与来源可追踪，历史 JSON 可导入，异常行隔离。诊断由可重复规则产生：当前包括无已核验引用、人工标注的品类/产品缺项、核验事实冲突、实体质检信号、重复内容资产及到期复核。每条假设保留观察、证据与未知项；不把正文链接或候选链接算作引用，不从域名等级推断主张成立，也不推断模型内部原因。

内容任务必须关联本品牌、带凭证且在有效期内的事实，审核时冻结依据版本；事实变更使批准失效。任务只有在有执行记录和条件可比的后续观测时才可关闭。复测记录说明它只比较已记录条件，不提供因果归因。Writer 交接输出版本化 JSON 契约，不调用付费 Dageno API、不自动写文章、不自动发布。

首版的“任务中心”承担可执行 backlog：建议有优先级、状态、去重到来源诊断、验收条件和审批版本；工作流先保留每个监测问题的证据链，暂不自动合并不同观测。跨观测重复归并、编辑角色/栏目计划和日历排期作为后续阶段，待人工验证后再加入，避免错误合并不同品牌或问题版本。

## 数据模型与边界

| 数据域 | 关键实体 | 约束 |
| --- | --- | --- |
| 品牌与题库 | brands, questions, question_versions | 固定三品牌 ID；问题修改保留历史版本和原始字段 |
| 采集 | batches, jobs, observations | 批次幂等、单活动批次、问题版本/平台/通道快照；原始回答先落盘 |
| 来源 | evidence | candidate、body_link、citation、unknown 分开；默认未核验，人工核验需理由和匹配片段 |
| 诊断与行动 | diagnoses, tasks, task_events | 诊断有证据/未知项/验收条件；任务版本乐观锁、明确状态转换、人工理由 |
| 品牌知识 | facts, assets | 按 brand_id 隔离；核验事实需 URL 或凭证，事实有有效期；内容有更新与复核日期 |
| 追踪 | executions, retests, sync_attempts | 执行、复测和每个远端目标独立留痕；导入异常进入 import_quarantine |

主要模块：`workbench/store.py` 数据库与品牌边界；`models.py` 请求契约；`diagnostics.py` 确定性规则；`importer.py` 历史字段规范化；`runtime.py` 预检、worker、Pipeline 桥接、重试与同步状态；`api.py` 本机 HTTP 与人工状态机；`scripts/workbench.py` serve/worker/stop/backup/restore/import/status；`web/src/` 五页 SPA。

## 页面和交互

- **首页**：品牌筛选、开始监测、待处理数、可见度趋势、重点问题和最近批次；样本为零时使用明确空状态。
- **监测记录**：按问题/回答搜索、品牌/平台/批次筛选，显示采集通道/状态/同步状态；详情提供完整回答、参数和来源核验。
- **问题与建议**：展示观察事实、假设、证据、未知项、建议、优先级及验收办法；可运行诊断、人工审查并创建待审任务。
- **任务管理**：队列筛选、版本化任务包、事实门禁、人工批准、Writer JSON 交接、执行记录和复测。
- **品牌资料**：分别管理三品牌事实与内容索引，并支持历史 JSON 导入和隔离记录查看。

视觉以用户提供的截图为参考：白色面板、浅灰背景、蓝色主操作、桌面优先、响应式收缩；表格及示例结果都显式标识为隔离演示数据。

## 历史数据兼容

导入入口支持 `feishu_v1`、`feishu_v2`、`wecom` JSON 导出，保留原始行和导入版本；支持企微 CellValue 以及可识别的业务编号关联。已知品牌别名才映射三品牌，品牌不明或字段结构不明的行进入隔离表。回答、平台、题目关联等确有原值时规范化保存；通道、模型、批次、采集时间、成功状态或引用身份缺失时留空/unknown，来源不因 URL 存在而升级为 citation。导入只更新本机 SQLite，不调用远端写接口。正式工作区拒绝演示记录，演示工作区拒绝正式历史导入。

## 参考开源设计

本次以 GitHub README、流程说明与 schema 为设计参考（2026-10-25 访问），未复制源代码：

- [GEOFlow](https://github.com/yaojingang/GEOFlow)：统一知识、内容质量门禁、人工审核、发布执行和分析反馈；官方仓库标注 AGPL-3.0。适合借鉴任务状态、质量门禁、人工放行、执行回执和审计记录的概念。本项目用本地事实快照、审核事件、执行和复测实现对应的小范围流程，避免引用其代码，也不迁移到 Laravel/PostgreSQL/Redis 或搭建发布平台。
- [GEO Content Writer](https://github.com/dageno-agents/geo-content-writer)：MIT；先把真实机会整理为 backlog row，再标注重复/合并、排序、分配 cluster role，选单条生成 editorial brief、draft contract、review contract 和最终发布门禁。这里保留一条诊断到任务的可追溯关系、优先级、状态和验收条件，并以版本化 JSON 松耦合交接。上游数据对象是 Dageno fanout，本工作台改用自己的监测证据和人工审核，不需要 Dageno API。后续可加跨批次内容簇/重复合并，但不会据模型单次回答自动认定内容机会。
- [SEO GEO Content Engine](https://github.com/dageno-agents/seo-geo-content-engine)：MIT；关键词 backlog → 研究/SERP 意图 → 内容结构 → 草稿 → metadata/FAQ/GEO 包。可借鉴“不跳过研究和内容缺口验证”的阶段顺序。工作台只交接经人工批准的题目与事实，不承接完整长文写作、SERP 抓取或发布。

设计参考来源：GEOFlow [README](https://github.com/yaojingang/GEOFlow/blob/main/README.md)；GEO Content Writer [README](https://github.com/dageno-agents/geo-content-writer/blob/main/README.md)、[pipeline spec](https://github.com/dageno-agents/geo-content-writer/blob/main/references/pipeline-spec.md)、[backlog schema](https://github.com/dageno-agents/geo-content-writer/blob/main/schemas/fanout_backlog_schema.json)；SEO GEO Content Engine [README](https://github.com/dageno-agents/seo-geo-content-engine/blob/main/README.md)、[writer workflow](https://github.com/dageno-agents/seo-geo-content-engine/blob/main/skills/programmatic-seo-writer.md)。

## 阶段计划、验收与风险

1. **兼容和存储**（已实现）：原有采集代码与原有 39 项工作区变更先留档并继续保留；新增 SQLite 与隔离导入。验收：全量原测试继续通过、导入幂等/异常隔离/品牌边界通过。
2. **采集可靠性**（已实现）：预检、持久批次、worker、原子锁、失败/中断/显式安全重试、远端分目标同步。验收：mock 和故障注入覆盖空回答、部分回答、同步不明、退出恢复和重复点击。
3. **诊断和任务闭环**（已实现）：证据区分、人工审查、事实门禁、版本化批准、Writer 交接、执行与可比复测。验收：任务绕不过审批/事实/基线要求，来源不能因域名升级。
4. **工作台与运维**（已实现）：五页本地 UI、启动/停止、备份/恢复、桌面浏览器验收。正式数据及已登录真实平台的人工验收属于使用者下一步，未在本轮执行。
5. **后续扩展**：在真实运营样本积累后评估 backlog 聚类、人工编辑队列、历史自动同步只读导出；先定义错误合并回滚与审计需求再动数据结构。

首要风险是远端写成功但响应丢失；因此不自动重放，先记录 sync 不确定状态并提示人工核对。平台页面变化由预检与明确失败暴露；不静默切换通道。SQLite 使用本机磁盘和一致性备份，恢复到新路径且拒绝覆盖。更新回滚通过停服务、保留数据库/日志并切回升级前代码完成；不自动删除或覆盖任何历史数据。真实采集、远端同步、发布和部署应由使用者在本地正式工作区单独发起。

操作命令、测试门禁及逐步恢复见 [工作台运维手册](workbench-v2-operations.md)；产品/界面基线见 [PRODUCT.md](../PRODUCT.md) 与 [DESIGN.md](../DESIGN.md)。
