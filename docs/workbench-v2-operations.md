# GEO Monitor V2 本地工作台

## 架构与边界

Python 采集器与 `GeoMonitorPipeline` 继续负责真实询问、关键词评估及飞书/企微输出。新增 `workbench/` SQLite 数据层、FastAPI 接口、确定性诊断和审核任务；`web/` 是 React/Vite 本地前端。

API 和 worker 是独立进程。HTTP 创建持久批次后立即返回，页面每两秒读取进度。关闭页面不会取消批次。应用启动不会创建监测；只有用户点击“开始执行”才排队。worker 重启会把意外中断的运行标成中断，不自动重新询问平台。

默认只监听 `127.0.0.1`；Host/Origin 检查拒绝外站调用。无自动发文、付费服务和远程部署功能。不要把端口转发到公共网络。

## 安装与构建

在项目目录执行；所有 Python 依赖放项目虚拟环境，Node 依赖放 `web/node_modules`。

macOS：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix web ci
npm --prefix web run build
.venv/bin/python scripts/workbench.py serve
```

Windows PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix web ci
npm --prefix web run build
.\.venv\Scripts\python.exe scripts\workbench.py serve
```

打开 <http://127.0.0.1:8765>。首次没有正式业务样本时，指标显示无样本，不预置历史回答。现有 `.env` 凭据由现有适配器在用户刷新问题库或开始预检时读取，不传给浏览器。本次升级不修改 `.env`。

## 第一次正式使用

1. 在“开始监测”弹窗点击“刷新远端问题库”，读取当前配置的飞书或企微启用问题。场景完全来自问题数据。
2. 网页模式需先手动启动原有专用 Chrome 并登录目标平台：

```bash
.venv/bin/python scripts/browser.py start
.venv/bin/python scripts/browser.py login deepseek
```

其他登录标识为 `doubao`、`kimi`、`yuanbao`、`qianwen`、`ernie`。Windows 使用 `.\.venv\Scripts\python.exe scripts\browser.py start` 等形式；浏览器选择器与站点登录仍受平台页面变化影响。

3. 选择品牌、平台、问题场景和模式，点击“检查运行条件”。网页预检检查专用 Chrome 与可见输入区/登录状态，不发送问题。API 预检检查该平台是否有实现及本地密钥是否配置；凭据在远端是否有效以实际请求结果为准。
4. 确认计划作业数后点击“开始执行”。网页/API分别记录；混合模式在预检时选择通道，失败后不会暗中换通道。
5. 批次进度中的完整成功和失败/部分作业分别统计。中断请求会等待当前平台调用返回，再停止余下问题；强制关闭进程后下次启动标为中断。

若 worker 停止，前端显示执行器离线。默认 `serve` 自动启动 worker。高级用法可分别运行：

```bash
.venv/bin/python scripts/workbench.py serve --no-worker
.venv/bin/python scripts/workbench.py worker
```

不要同时运行多份 worker。同一数据库使用 worker 锁，原 CLI 与工作台共用 OS 执行锁，防止抢占自动化会话。

## 隔离演示

```bash
.venv/bin/python scripts/workbench.py serve --demo --port 8766
```

打开 <http://127.0.0.1:8766>。该空间只使用模拟采集器，不读真实配置、不连接账号或写表格。模拟问题、观测、诊断、任务显式标记，指标只在演示范围计算；不能混入正式指标，演示空间不允许导入真实历史。

正式数据库默认 `data/workbench/geo.db`，演示数据库默认 `data/workbench-demo/geo.db`。自定义 `--database` 也会绑定空间模式，不能将正式库切成演示或反向切换。

## 停止

终端按 Ctrl+C，或者：

```bash
.venv/bin/python scripts/workbench.py stop --port 8765
```

该命令通过本机 API 关闭服务，不按未经验证的 PID 杀进程。服务停止时终止自己的 worker 并标记未完成批次。原独立 Chrome 登录状态保留。

## 历史导入

“品牌资料”页可选择来源并导入 JSON。命令行等价方式：

```bash
.venv/bin/python scripts/workbench.py import --source feishu_v2 --input /absolute/path/history.json
```

来源可选 `feishu_v1`、`feishu_v2`、`wecom`。JSON 顶层格式：

```json
{
  "questions": [{"record_id": "原问题ID", "fields": {"品牌标识": "弘德堂", "用户问题": "原问题", "目标测试平台": ["DeepSeek"], "启用状态": true}}],
  "observations": [{"record_id": "原监测ID", "fields": {"用户问题": ["原问题ID"], "AI平台": "DeepSeek", "AI回答内容": "原始回答"}}],
  "sources": [{"record_id": "原信源ID", "fields": {"AI GEO监测": ["原监测ID"], "信源链接": "https://example.com", "信源标题": "原标题"}}]
}
```

保留稳定 record_id 才能幂等导入。原始字段保存到 raw_record，未知采集状态、批次、通道、模型不补造，历史混合信源不升级为真实引用。记录变更保存导入版本；异常行进入隔离清单，不静默丢弃。企微原生 CellValue 和 Q-/GEO- 业务编号关联也支持。

导入只写本地 SQLite，不改变远端表格。正式监测的新结果才按现有输出配置同步远端。复测仅接受条件明确且可比的有效样本，历史未知通道样本不能强行参与。

## 诊断、审核与 Writer

“问题与建议”显示观察、证据、假设、未知项、行动和验收方法。先运行确定性规则，AI 分析服务不是监测的前置依赖。回答详情可人工标注品类、缺失字段、与已核验事实冲突的原句，并核验来源；人工结论留有理由和历史。

未出现品牌默认建议继续观察，不自动要求发文章。域名质量不代表支持主张；候选链接与未经核实来源不得当作引用效果。

从问题创建行动后先处于待审核。内容任务需要在任务包中选择相关且有效的已核验事实，补充公开问法、发布身份、内容任务、承接主体和信息增量。用户批准后才可进入执行；版本冲突要求重新审阅。引用事实或证据改变会使原批准失效。

Writer 交接导出 `geo-writer-handoff/1` JSON，保持 geo-article-writer 的 topic_id、primary_entity、fact_gate、verification_status 等字段。交接批准不代替 Writer 的写作时核验和发布批准；系统不会自动调用 Writer 或发布。

任务执行后登记摘要、产物路径、内容版本和实际公开链接。写稿完成不等于发布完成。验收后关联原诊断基线与行动后的复测：品牌、问题版本、平台、通道、采集设置必须一致，时间必须可核验。结果只报告同条件观察，不声称因果改善。

## 本地保存与远端同步

原始捕获先在本地事务保存，成功后才写远端。磁盘或数据库写入失败会阻断远端写入。空回答和部分回答保留但不进入有效样本，不同步不完整回答。

飞书/企微分别记录同步尝试。双写不是分布式事务，任一目标失败批次不能显示全成功。远端响应不明确时不要直接重复整轮，应先核对远端是否已有记录，避免重复。日志位于数据库旁的 `worker.log`，同步详情位于观测记录及 `/api/sync`。

## 一致性备份与恢复

运行中备份使用 SQLite backup API，包含已提交的 WAL 内容，不直接复制单个 `.db` 文件：

```bash
.venv/bin/python scripts/workbench.py backup --output /absolute/path/geo-backup-20261024.db
```

演示备份增加 `--demo`。恢复只写一个尚不存在的新文件，拒绝覆盖已有数据库：

```bash
.venv/bin/python scripts/workbench.py restore --input /absolute/path/geo-backup-20261024.db --output /absolute/path/geo-restored.db
.venv/bin/python scripts/workbench.py stop
.venv/bin/python scripts/workbench.py serve --database /absolute/path/geo-restored.db
```

恢复后核对品牌、监测数、原始回答和任务事件，再继续操作。不要把数据库放网络共享盘。回滚时停止新服务，保留新数据库和日志，使用升级前代码快照与原CLI；不删除旧表、历史数据或浏览器 profile。

## 验证命令

```bash
.venv/bin/python -m pytest tests/ -q
.venv/bin/ruff check workbench core/execution_lock.py core/pipeline.py run.py scripts/workbench.py
npm --prefix web run test
npm --prefix web run typecheck
npm --prefix web run lint
npm --prefix web run build
```

开发测试仅使用模拟采集与外部 I/O 替身，不对真实平台发起批量测试，不调用真实发布服务。六个页面与详情的浏览器验收截图位于 `output/playwright/`，均明确属于演示空间。优化变更、截图对照与用户小范围真实试采清单见 [验收记录](workbench-v2-acceptance.md)。
