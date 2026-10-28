# GEO Monitor V2 实施计划

用户批准目标与安全边界见 2026-10-24 附件 pasted-text-1.txt。当前增量实施不重置用户工作区，不修改 .env/CI，不提交、不推送、不部署、不触发真实采集与发布。

## 基线

原有 39 项状态已核对。代码快照、SHA256 与 tracked diff 保存于 /tmp/geo-monitor-v2-baseline-20261024。开发依赖只安装到 .venv 和 web/node_modules。

## 模块所有权

- 后端：workbench/store.py、models.py、diagnostics.py、api.py、importer.py、tests/test_workbench_*.py（runtime 测试除外）。
- 前端：web/，React/Vite/TypeScript，五页、监测弹窗、详情、任务审核与 Writer 交接。
- 采集稳定性：collectors/、core/backend.py、core/evaluator.py、scripts/dashboard.py 与对应原有测试、requirements.txt。
- 主代理：workbench/runtime.py、scripts/workbench.py、CLI 集成与运行锁、文档、集成测试、浏览器验收及汇总。

## 阶段与门禁

1. 基线测试；关键缺陷先写失败用例再修复。
2. SQLite 与诊断/API：品牌隔离、历史导入、审批版本、模拟隔离、任务状态测试。
3. 持久 worker 对接现有 Pipeline，预检、去重、进度、同步状态、重启恢复；用模拟采集与故障注入验证。
4. React 工作台接真实 API；模式能力与场景取自后端，不伪造业务数据。
5. Writer 版本化任务包、执行结果、复测；端到端验证并截图四个页面。
6. 全部 Python 测试、lint、前端类型/构建、真实浏览器交互、备份恢复检查。逐项核对用户 15 项验收标准。

## API 契约 v1

JSON API 前缀 /api；列表返回 JSON 数组，详情返回对象；错误 detail 是可读字符串。所有业务对象有 id、brand_id；brand_id 可选查询参数过滤，空表示全部。三个品牌 id: hongdetang / hepu / mediste。

- GET /api/health → {status, demo, worker_alive}
- GET /api/brands → [{id,name,color}]
- GET /api/capabilities → {platforms:[{name,modes:[web,api],available?,reason?}],scenes:[string],questions_count,source_status,source_error?,demo}
- POST /api/catalog/refresh → 刷新远端问题库到本地（只读远端，用户显式动作）；返回 capabilities。
- GET /api/questions?brand_id&scene → [{id,brand_id,prompt,scene,platforms,deep_mode,web_search,...}]
- GET /api/overview?brand_id → {metrics:{pending_issues,suggested_actions,pending_retests,valid_samples,mention_rate,unbranded_samples,natural_discovery_rate},brands:[...],trend:[{date,brand_id,rate,samples}],recent_batches:[...],issues:[...],tasks:[...],last_monitored_at,demo}
- POST /api/monitor/preflight {brand_ids:[],platforms:[],scene?:string,mode:web|api|mixed} → {ok,planned,warnings:[],errors:[],platforms:[]}
- POST /api/batches 同上 + idempotency_key:string → batch；有活动批次返回409；用户点击才执行。
- GET /api/batches?brand_id → [{id,status,planned,completed,failed,current_platform,error,created_at,started_at,finished_at,brand_ids,platforms,mode,is_mock,...}]
- GET /api/batches/{id} → batch + jobs:[...]
- POST /api/batches/{id}/interrupt → batch
- GET /api/observations?brand_id&platform&batch_id → [{id,brand_id,batch_id,question,platform,answer,status,channel,score,exposure,collected_at,is_mock,sync_status,...}]
- GET /api/observations/{id} → observation + evidence:[{id,url,title,kind,verification_status,quote,...}],diagnoses:[...]
- GET /api/diagnoses?brand_id → [{id,brand_id,observation_id,kind,title,observation,evidence:[],hypothesis,unknowns:[],suggested_action,acceptance,priority,status,...}]
- POST /api/diagnoses/{id}/task {action_type?:string} → task（去重）
- POST /api/diagnoses/run {brand_id?:string} → {created:int}
- GET /api/tasks?brand_id → [{id,brand_id,diagnosis_id,title,action_type,status,priority,acceptance,version,fact_gate,created_at,...}]
- GET /api/tasks/{id} → task + events:[],executions:[],retests:[]
- POST /api/tasks/{id}/transition {status,reason,version} → task（版本冲突409，非法状态422）
- GET /api/tasks/{id}/handoff → JSON任务包（未批准/事实阻塞拒绝）
- POST /api/tasks/{id}/execution {summary,artifact_path?,published_url?,content_version?} → execution
- POST /api/tasks/{id}/retest {baseline_observation_id,followup_observation_id,summary?} → retest（同品牌同问题同平台同通道校验）
- GET /api/facts?brand_id → facts[]
- POST /api/facts {brand_id,subject?,claim,source_url?,source_note?,status:draft|verified,valid_until?} → fact
- GET /api/assets?brand_id → assets[]
- POST /api/assets {brand_id,title,url?,body?,kind:article|product|faq,updated_at?,status?} → asset
- POST /api/import {source:feishu_v1|feishu_v2|wecom,records:{questions:[],observations:[],sources:[]}} → {created,updated,quarantined,errors:[]}; 导入真实记录不伪造批次/模型。

任务状态：pending_review → approved → in_progress → awaiting_acceptance → awaiting_retest → closed；另 deferred/rejected/blocked；审批绑定 version。采集状态 queued/running/completed/partial/failed/interrupted。

Runtime 接口：Runtime(store,demo=False); capabilities(); refresh_catalog(); preflight(payload); create_batch(payload); interrupt(batch_id); worker_loop(stop_event); recover(); health(). API 通过构造注入 runtime，API自身不启动采集线程。Store 由后端代理提供线程安全 SQLite 操作，runtime 可用 store.connect() 上下文执行 SQL；共用 schema 以实际 store.py 为准。
