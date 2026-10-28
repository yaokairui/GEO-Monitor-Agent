# 美华康辰 & 赫璞 HEPU 品牌 GEO 与 AI 搜索表现自动化监控引擎

自动从飞书多维表格读取评测词库（Prompt），调度主流大模型（DeepSeek、豆包、Kimi、元宝、千问、文心一言，共 6 平台）
采集 AI 回答，对回答进行**品牌露出判定**、**实体认知质检**、**信源提取归类**，并把结果回写飞书刷新可视化看板。

```
飞书·评测词库表 ──读取──▶ 调度采集器 ──▶ 质检评估引擎 ──回写──▶ AI搜索评估记录表
  (Prompt/品牌/平台)     6大AI平台(网页优先)   露出·质检·信源        │ 双向关联
                                                                        ▼
                                                              信源引用明细表
```

## V2 本地 GEO 运营工作台

V2 在保留原 CLI、Python collectors、Pipeline、飞书/企微输出和静态 HTML 看板的基础上，新增本机 Web 工作台：本地 SQLite 保存批次、原始回答、证据、诊断、审核任务和复测；启动服务不会自动监测，只有在工作台点击开始后才执行。

首次构建前端并启动隔离演示环境（只用模拟采集，不连接平台账号或表格）：

```bash
npm --prefix web ci
npm --prefix web run build
.venv/bin/python scripts/workbench.py serve --demo --port 8766
```

打开 <http://127.0.0.1:8766>。正式模式使用独立数据库 `data/workbench/geo.db`，操作前请阅读 [工作台运维手册](docs/workbench-v2-operations.md)；系统架构、数据兼容、诊断边界与开源参考见 [V2 架构与实施审计](docs/workbench-v2-architecture.md)。默认服务只绑定本机地址，正式监测会使用 `.env` 中已配置的真实采集与表格适配器。

## 快速开始

```bash
# 1. 安装依赖（Python 3.11+）
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. 配置 .env（飞书凭证已填好；至少配置一个大模型 API Key）
vim .env

# 3. 跑通验证（Mock 数据 + 真实读表，不调大模型、不写表）
.venv/bin/python run.py --mock --dry-run

# 4. 正式全量跑测
.venv/bin/python run.py
```

### .env 必填项

| 变量 | 说明 |
|---|---|
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | 飞书自建应用凭证 |
| `FEISHU_APP_TOKEN` | 多维表格 app_token（浏览器地址栏 `/base/` 后的字符串） |
| `FEISHU_PROMPT_TABLE_ID` / `FEISHU_RECORD_TABLE_ID` / `FEISHU_SOURCE_TABLE_ID` | 三张子表的 table_id |
| `DEEPSEEK_API_KEY` / `DOUBAO_API_KEY` / `KIMI_API_KEY` | 可选，仅 API 回落模式需要 |

网页采集模式（默认）不消耗任何 API 费用，无需配置大模型密钥；
密钥未配置的平台自动跳过并打警告，不影响其他平台。

## 命令行用法

```bash
python run.py                        # 全量：所有启用词库 × 词库指定的已配置平台
python run.py --platform DeepSeek    # 只测指定平台（DeepSeek / 豆包 / Kimi）
python run.py --brand 赫璞HEPU       # 只测指定品牌
python run.py --prompt-id recXXX     # 只测某条词库
python run.py --limit 3              # 最多处理 3 条词库
python run.py --concurrency 5        # 覆盖并发数（默认读词库「调度参数」）
python run.py --dry-run              # 只采集评估，不回写飞书
python run.py --mock                 # 用模拟回答跑全链路（验证表结构/规则用）
```

并发数与调度间隔自动从词库表「调度参数」解析（如 `调度间隔30分钟，并发数5`）。

### 定时调度（crontab 示例，每 30 分钟一轮）

```cron
*/30 * * * * cd /path/to/GEO-Monitor-Agent && .venv/bin/python run.py >> logs/cron.log 2>&1
```

## 评估规则（core/evaluator.py，纯函数可单测）

### 品牌露出（命中关键词：美华康辰 / MEDISTE / 赫璞 / HEPU / 弘德堂，英文忽略大小写）

| 结论 | 判定 |
|---|---|
| 首位推荐 | 品牌出现在任一推荐清单第 1 条；或回答以品牌开头且首句含推荐语 |
| 包含推荐 | 清单第 2 位及以后；或正文中与「推荐/首选/值得」等推荐语同句出现 |
| 仅背景提及 | 仅出现在结尾 30% 内容、或伴随「此外/另外/背景」等提示语 |
| 未提及 | 未命中任何品牌关键词 |

### 实体认知质检（按优先级）

1. `HERBS / HERPU / HERBES / HEPUS` 等错误拼写 → **英文拼写错误HERBS**
2. 与品牌同句出现「代工厂/贴牌/源头工厂/OEM/ODM」→ **误判为代工厂/OEM**
3. 与品牌同句出现「出品/旗下/子品牌/品牌方/现代东方草本」等 → **准确识别为出品/子品牌**
4. 其他 → **其他**

### 信源归类（域名 → 单选选项）

`zhihu.com`→知乎；`baijiahao`/`baidu.com`→百家号；`weixin.qq.com`→微信公众号；`toutiao.com`→今日头条；`sohu.com`→搜狐号；`xiaohongshu.com`→小红书；`taobao.com`→淘宝；`1688.com`→1688；`jd.com`→京东；`iesdouyin.com`→抖音；`csdn.net`→CSDN；`smzdm.com`→什么值得买；`foodtalks.cn`→FoodTalks；`foodaily.com`→Foodaily；`39.net`→39健康网；`163.com`→网易号；`ifeng.com`→凤凰网；`china.com`→中华网；`chinadaily.com.cn`→中国日报；`news.cn`→新华网；`iqilu.com`→齐鲁网；`mediste.com.cn`/`e-fong.com`/`tigerbalm.com`/`purapharm.com`→官网；其余垂直站点（顺企网、AgeClub、启艾网、黔西南热线、19楼、赢商网、薄荷网、厦门人才网等）按同名选项归类；其余→其他门户。完整规则见 `core/evaluator.py` 的 `_DOMAIN_RULES`。

信源质量：官网/知乎/39健康网/FoodTalks/Foodaily→**高**；微信公众号/今日头条/搜狐号/百家号/小红书/抖音/淘宝/京东/1688/网易号/凤凰网/什么值得买→**中**；其他门户→**低**。

### 评估得分（1~5 星，自动回填）

基础分 = 品牌露出：首位推荐 5 / 包含推荐 4 / 仅背景提及 2 / 未提及 1；
实体质检为「误判为代工厂/OEM」或「英文拼写错误HERBS」时扣 1 星，下限 1 星。

### 各平台信源口径（重要预期管理）

- **DeepSeek（网页采集）**：开启「智能搜索」（跟随词库「开启联网搜索」勾选）后具备联网能力，
  会检索网页并在右侧「搜索结果」面板列出全部引用来源，采集器已自动抓取该面板进信源明细；
  关闭联网或纯知识作答时无信源属正常现象。DeepSeek API 无联网，API 模式恒为空。
- **Kimi（网页采集 kimi-k3）**：联网档服务端搜索后，自动追加一轮追问让模型吐出参考链接（追加在回答末尾「【引用信源】」段），从而提取信源；未联网档与 DeepSeek 同理为空。免费档限速 3 次/分钟，采集器已自动限速。
- **豆包（网页采集）**：真实 Chrome 里像正常用户一样对话，回答内嵌引用 `<a>` 链接时自动抓取进信源明细；只有豆包实际触发联网检索时才有引用，纯知识回答为空是正常现象。
- **元宝（网页采集）**：默认联网检索。回答末尾「源」按钮展开「引用来源」侧栏，采集器自动点开并抓取全部引用卡片（URL 在卡片 `data-url` 属性）。
- **千问（网页采集，qianwen.com）**：默认自主联网检索，引用以「N 篇来源」圆角卡片附在回答尾部，采集器自动抓取；深度思考/联网开关为页面动态类名暂不可控，跟随页面默认行为。
- **文心一言（网页采集，wenxin.baidu.com AI 搜索）**：默认联网的 AI 搜索形态，引用无 `<a>` 标签，URL 藏在引用条目 `data-long-press-ext-info` 属性 JSON 中，采集器已自动解析；深度思考/联网开关暂不可控。

## 网页采集模式（默认，零 API 费用）

采集策略：**优先网页采集**（用你真实 Chrome 的登录态对话，不花 API 钱），
网页不可用时自动回落到 API 采集器（需密钥）。
已接入网页采集：**豆包、DeepSeek、Kimi、元宝、千问、文心一言**（全部 6 平台可用；
元宝/千问/文心一言仅网页模式，无 API 回落）。

```bash
# 1. 启动常驻自动化浏览器（有头窗口，保持开启、可最小化）
.venv/bin/python scripts/browser.py start

# 2. 首次登录各平台（窗口里扫码/验证码登录，成功后自动保存）
.venv/bin/python scripts/browser.py login doubao
.venv/bin/python scripts/browser.py login deepseek
.venv/bin/python scripts/browser.py login kimi
.venv/bin/python scripts/browser.py login yuanbao
.venv/bin/python scripts/browser.py login qianwen
.venv/bin/python scripts/browser.py login ernie

# 3. 检查浏览器与登录态状态
.venv/bin/python scripts/browser.py status

# 4. 正常跑评测（命令与 API 模式完全一致）
.venv/bin/python run.py                # 词库「目标测试平台」全量
.venv/bin/python run.py --platform 元宝
```

注意事项：
- 浏览器窗口关闭 = 常驻浏览器停止，网页采集会明确报错，重新 `start` 即可（登录态保留）。
- 平台改版导致选择器失效时，采集会明确报错（不会静默写空数据），需重新勘察选择器。
- Kimi 网页版会自主决定是否联网，命中联网时回答自带引用链接，自动进信源明细表。
- DeepSeek 网页版由代码控制「深度思考 / 智能搜索」两个开关，跟随词库勾选框。
- 元宝 / 千问 / 文心一言的深度思考与联网开关暂不可代码控制，跟随页面默认行为（三者默认均联网检索）。
- 豆包没有显式联网开关，是否检索由其自判：同一个问题措辞差一两个字（如「调养…礼盒」vs「调理…礼物」）
  就可能一个触发检索（回答顶部出现「搜索 N 个关键词，参考 M 篇资料」面板，采集器会自动展开并抓取全部信源链接），
  一个纯知识作答（无信源）。想让豆包稳定出信源，可在词库 Prompt 里带上时效/产品/品牌类措辞提高检索触发率。

## 全链路流程

```
┌─────────────┐  1.读词库   ┌──────────────┐  2.采集   ┌──────────────┐
│ 飞书·评测词库 │ ─────────▶ │ 任务拆分与并发 │ ────────▶ │ 网页/API 采集器 │
│ 表(人工维护) │  过滤启用项  │ (ThreadPool)  │          │ 6大AI平台     │
└─────────────┘            └──────────────┘          └──────┬───────┘
                                                            │ 3.AI回答文本+引用链接
┌─────────────┐  5.先写评估记录 ┌──────────────┐  4.纯函数评估 ┌──────────────┐
│ 飞书·AI搜索  │ ◀──────────── │ 记录 record_id│ ◀────────── | 品牌露出/实体质检 │
│ 评估记录表   │  6.再写信源明细 │ (飞书回写)    │   信源提取/打分 │ 信源归类/星级   │
└──────┬──────┘                └──────────────┘             └──────────────┘
       │ 双向关联
       ▼
┌──────────────┐      ┌────────────────────┐
│ 信源引用明细表 │ ───▶ │ scripts/dashboard.py │
│ (每条引用一行) │  读取  │ reports/dashboard.html│
└──────────────┘      └────────────────────┘
```

单条词库的完整生命周期：

1. **读词库**（`core/pipeline.py: fetch_prompts`）：拉取飞书「评测词库表」，过滤启用状态、
   品牌与平台筛选；每条词库携带「开启深度思考」「开启联网搜索」勾选与「调度参数」（间隔/并发）。
2. **任务拆分**：每条词库 × 其「目标测试平台」展开为独立任务，ThreadPoolExecutor 并发执行
   （并发数取 CLI > 词库「调度参数」> .env 默认值），单任务异常隔离不互相影响。
3. **采集**：按平台选择采集器（网页优先、API 回落）。网页模式通过 CDP 附身常驻 Chrome 开新标签页
   发问，等待回答流式渲染完毕（文本静默 6~8 秒），抽取正文与引用链接。
4. **评估**（`core/evaluator.py` 纯函数）：品牌露出四档判定 → 实体认知质检 → 按域名归类信源并
   评质量等级 → 计算 1~5 星得分。
5. **回写**（顺序严格）：先写「AI搜索评估记录表」拿到 record_id，再携带该 ID 批量写「信源引用明细表」，
   双向关联字段自动打通。命中品牌露出（≠未提及）或实体质检异常（≠其他）时，回答引用的全部信源 URL
   会以换行拼接写入评估记录的「命中品牌信源网址」超链接字段，未命中则该字段留空。
6. **看板**：`scripts/dashboard.py` 只读拉取两张表生成 ECharts HTML，或直接看飞书仪表盘。

## 项目结构

```
├── config/settings.py        # Pydantic 配置（.env 加载与校验）
├── core/
│   ├── schema.py             # 表契约中心：字段名/选项名/表角色唯一定义处 + 配置表覆盖
│   ├── preflight.py          # 启动预检：配置表加载、字段校验 fail-fast、选项自动补建
│   ├── feishu_client.py      # tenant_token 缓存刷新、tenacity 重试、多维表格读写与字段管理
│   ├── evaluator.py          # 品牌露出 / 实体质检 / 信源提取算法（纯函数）
│   └── pipeline.py           # 主流水线：读词库 → 采集 → 评估 → 回写（先记录后信源）
├── collectors/
│   ├── base.py               # 采集器抽象基类
│   ├── web_base.py           # 网页采集基类（CDP 附身常驻 Chrome）
│   ├── deepseek.py           # deepseek-v4-flash/pro，thinking 参数切换思考模式
│   ├── doubao.py             # 火山方舟，enable_search 联网 + thinking
│   ├── kimi.py               # Moonshot，$web_search 内置联网
│   ├── *_web.py              # 网页采集器：豆包/DeepSeek/Kimi/元宝/千问/文心一言（全部可用）
│   └── mock.py               # 模拟采集器（端到端联调用）
├── scripts/
│   ├── browser.py            # 常驻自动化浏览器管理（start / login / status）
│   ├── inspect_bitable.py    # 查看多维表格结构与记录
│   ├── backfill_quality.py   # 按最新域名规则重算回填存量信源质量
│   ├── backfill_brand_urls.py # 按命中条件为存量评估记录回填「命中品牌信源网址」
│   └── dashboard.py          # 生成 ECharts 数据看板 HTML（reports/dashboard.html）
├── tests/                    # 76 个单元测试（pytest）
├── run.py                    # CLI 入口
└── requirements.txt
```

## 数据看板

```bash
.venv/bin/python scripts/dashboard.py            # 全量数据 → reports/dashboard.html
.venv/bin/python scripts/dashboard.py --days 30  # 只统计最近 30 天
```

浏览器打开 `reports/dashboard.html` 即可（ECharts 已内嵌，离线可用）。内容：
- **扇形图组**：每个 AI 平台一张环形图，展示其引用信源的平台分布（用于针对性内容投放）；
- **趋势图**：每日评估次数、信源总数（柱状）+ 平均得分、品牌露出率（折线）；
- **每日明细表** 与顶部日期筛选（近 7 天 / 近 30 天 / 全部）。

## 字段排错指南

### `91402 NOTEXIST`（整个 Base 不可见）

1. **应用未加为表格协作者**：多维表格右上角「…」→「添加文档应用」→ 搜索应用名 → 添加。
2. **app_token 抄错**：以浏览器地址栏 `/base/` 后面的字符串为准。
   实际案例：`O9jlbKEwFap0DgsEr0XcIBTencF`（错）vs `O9jlbKEwFap0DgsEr0XcI8TenoF`（对），仅尾部 `B↔8`、`c↔o` 之差，肉眼极易看漏。

### `91403 Forbidden`

「文档应用」权限是**可阅读**，写入被拒。改为**可编辑**即可（读取不需要）。

### `1254074 The parameters of Duplex Link field are invalid`

双向关联字段格式不匹配。本项目实测该 Base 要求**纯字符串数组** `["recXXX"]`（`core/feishu_client.py` 的 `link_field`）；若你的 Base 要求对象格式 `{"link_record_ids": ["recXXX"]}`，改 `link_field` 返回值即可（官方文档示例为对象格式，两版接口并存）。

### 单选选项不存在（`FieldNameNotFound` / `InvalidOption`）

启动预检会自动把契约中的缺失选项补建进表内（如新增平台名），正常无需手工处理。
若仍报错，说明写入值不在 `core/schema.py` 的选项契约中，对照修改即可：
`评估时间` 为毫秒时间戳；`信源链接` 为 `{"text": 展示文本, "link": url}`；`关联词库`/`来源评估` 为 record_id 数组。

### 其他

- **Kimi 免费额度用尽**：报 `429 insufficient balance / account suspended`——Moonshot 新账号赠送额度耗尽，需在 platform.kimi.com 充值（K3 输出 ¥100/M tokens，一轮 12 条约 1~2 元）。
- **Token 失效**：客户端自动缓存并提前 5 分钟刷新；遇到 `99991663` 等失效码自动刷新重试一次。
- **限流**：429/5xx 由 tenacity 指数退避重试（2s→4s→8s）；Kimi 免费档组织级 3 RPM，采集器内置 21 秒最小间隔串行限速。
- **Kimi 请求偶发 400 tokenization failed**：服务端瞬时故障，采集器已自动重试。
- **DeepSeek 无联网**：DeepSeek 官方 API 不提供联网搜索，深度思考档仅切换思考模式，反映模型固有认知。
- **网页采集要求**：`scripts/browser.py start` 启动的常驻 Chrome 必须保持运行（可最小化）；豆包偶发发送失败会自动重试 3 次。
- **词库里出现不支持的平台**：运行时明确提示「暂不支持」并跳过；按 `collectors/base.py` 基类新增一个采集器并在 `collectors/__init__.py` 注册即可。
- **飞书告警卡片**：使用说明（`使用说明.md`）中描述的误判告警机器人卡片尚未实现，当前结果以评估记录表与看板为准。

## 表结构变更与解耦（重要）

脚本与多维表格之间的全部字段名、选项名、表 ID 契约集中在 **`core/schema.py`**，
并支持 **Base 内「系统配置表」自描述覆盖**——不改代码即可适配表结构变化：

```
默认契约(core/schema.py)  ←  覆盖  ←  Base 内「系统配置表」(key=value)
```

### 「系统配置表」用法

在 Base 中建一张「系统配置表」（两列文本：`配置项` / `配置值`，每行一条）：

| 配置项 | 配置值 | 作用 |
|---|---|---|
| `TABLE_RECORD` | `tblXXXX` | 覆盖评估记录表的 table_id（如重建了 Base/表） |
| `TABLE_PROMPT` / `TABLE_SOURCE` | `tblXXXX` | 同理覆盖另外两张表 |
| `RECORD.测试平台` | `平台` | 评估记录表「测试平台」字段改名为「平台」 |
| `SOURCE.信源链接` | `链接地址` | 信源明细表字段改名 |

角色前缀只有三种：`PROMPT.`（评测词库表）/ `RECORD.`（评估记录表）/ `SOURCE.`（信源明细表），
点号后填**旧字段名或代码属性名**，值填新字段名。

### 启动预检（fail-fast + 自愈）

每轮 `run.py` 开始时自动预检（可用 `--skip-preflight` 跳过）：

1. **字段校验**：三张表逐字段核对存在性与类型，缺失/被改名/类型不符 → 直接报错退出，
   不启动采集（避免采集几分钟最后写表才炸）；
2. **选项自愈**：单选字段缺选项（如新增平台名）→ 自动补建，无需手工加；
3. **配置表兜底**：「系统配置表」不存在时尝试自动创建（需应用有建表权限，失败仅告警）。

典型报错与处置：
- `缺少字段: XXX` → 你在飞书里改了字段名？在「系统配置表」加一行 `RECORD.旧名=新名`；误删则恢复字段。
- `无法读取XX表` → app_token 错误或应用未被加为表格协作者（需可编辑）。

### 部分写入标记

评估记录写入成功但信源明细写入失败时，该评估记录的「写入状态」单选会被标记为
「信源写入失败」（成功轮次该字段留空），便于在飞书里筛出半成品数据。
「写入状态」与「命中品牌信源网址」为可降级字段：表里暂未建该字段时预检仅告警不阻塞，
对应能力（失败标记 / URL 回填）自动停用。



```bash
.venv/bin/python -m pytest tests/ -v
```
# Jev 语义判断层

项目可选接入 TypeSafe AI Jev（System One）作为网页采集 Computer Use 步骤之间的结构化判断层。默认关闭，不影响现有流程。

在 `.env` 中配置 `TYPESAFE_API_KEY`，并显式设置 `JEV_ENABLED=true` 后启用；可用 `JEV_MODEL` 覆盖默认模型。Jev 只接收脱敏的结构化状态，不接收截图，也不能绕过删除、发布、发送等高风险动作的代码硬规则。置信度阈值集中在 `core/jev.py`，统一入口为 `jev_evaluate(state, questions)`。
