"""Local-only HTTP boundary. Construction never starts a collector or worker."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from workbench import material_imports
from workbench.content_strategy import generate_strategy
from workbench.diagnostics import run_diagnostics
from workbench.fact_sources import scan_fact_source_candidates
from workbench.importer import import_records
from workbench.models import (
    AssetRequest,
    BatchRequest,
    ContentStrategyRequest,
    DiagnosisRequest,
    EvidenceReview,
    ExecutionRequest,
    FactCandidateAcceptRequest,
    FactCandidateScanRequest,
    FactRequest,
    ImportRequest,
    MaterialAnalyzeRequest,
    MaterialLocalRequest,
    MaterialReviewRequest,
    MonitorRequest,
    ObservationReview,
    RetestRequest,
    RetryRequest,
    StrategyIdeaUpdateRequest,
    TaskPlanRequest,
    TaskRequest,
    TransitionRequest,
    WebsiteScanRequest,
    WebsiteTaskRequest,
)
from workbench.store import BRANDS, ConflictError, dumps, fact_is_current, now
from workbench.website_seo import analyze_website

TRANSITIONS = {
    'pending_review': {'approved', 'deferred', 'rejected', 'blocked'},
    'approved': {'in_progress', 'deferred', 'blocked'},
    'in_progress': {'awaiting_acceptance', 'deferred', 'blocked'},
    'awaiting_acceptance': {'awaiting_retest', 'in_progress', 'blocked', 'deferred'},
    'awaiting_retest': {'closed', 'in_progress', 'blocked'},
    'deferred': {'pending_review'}, 'blocked': {'pending_review'},
    'rejected': set(), 'closed': set(),
}
CONTENT_ACTIONS = {'create_article', 'update_article', 'improve_product', 'optimize_faq'}
LOCAL_HOSTS = {'localhost', '127.0.0.1', '::1'}


def verified_facts(store, brand_id):
    return [f for f in store.list('facts', brand_id) if fact_is_current(f, date.today())]


def selected_facts(store, task):
    available = {f['id']: f for f in verified_facts(store, task['brand_id'])}
    selected = task.get('required_fact_ids', [])
    return [available[fid] for fid in selected if fid in available]


def fact_gate(store, task):
    if task['action_type'] not in CONTENT_ACTIONS:
        return 'clear'
    ids = task.get('required_fact_ids', [])
    return 'clear' if ids and len(selected_facts(store, task)) == len(ids) else 'blocked'


def create_app(store, runtime, strategy_analyzer=None, material_analyzer=None):
    app = FastAPI(title='GEO Monitor', docs_url='/api/docs', openapi_url='/api/openapi.json')
    app.state.store, app.state.runtime = store, runtime
    demo = bool(getattr(runtime, 'demo', False))

    @app.middleware('http')
    async def localhost_only(request: Request, call_next):
        try:
            host = urlparse('http://' + request.headers.get('host', '')).hostname
        except ValueError:
            return JSONResponse({'detail': '无效的本机 Host'}, status_code=403)
        origin = request.headers.get('origin')
        if host not in LOCAL_HOSTS:
            return JSONResponse({'detail': '工作台仅接受本机 Host'}, status_code=403)
        if origin:
            parsed = urlparse(origin)
            if parsed.scheme not in ('http', 'https') or parsed.hostname not in LOCAL_HOSTS or parsed.netloc != request.headers.get('host'):
                return JSONResponse({'detail': '不允许跨来源访问本地工作台'}, status_code=403)
        if request.url.path.startswith('/api/material-imports') and request.method == 'POST':
            chunks = []
            count = 0
            try:
                async for chunk in request.stream():
                    count += len(chunk)
                    if count > material_imports.MAX_REQUEST_BYTES:
                        return JSONResponse({'detail': '资料上传请求超过 36 MB 上限，请分批导入'}, status_code=413)
                    chunks.append(chunk)
            except (ClientDisconnect, OSError):
                return JSONResponse({'detail': '资料上传中断，请重试'}, status_code=400)
            request._body = b''.join(chunks)
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def request_handler(request, exc):
        fields = '、'.join('.'.join(map(str, err['loc'])) for err in exc.errors())
        return JSONResponse({'detail': '请求字段无效或缺失：' + fields}, status_code=422)

    @app.exception_handler(ConflictError)
    async def conflict_handler(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=409)

    @app.exception_handler(ValueError)
    async def value_handler(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=422)

    @app.exception_handler(sqlite3.OperationalError)
    async def database_handler(request, exc):
        return JSONResponse({'detail': '本地数据库暂不可用，请检查数据库路径、磁盘空间或写入锁'}, status_code=503)

    def require(table, record_id):
        obj = store.get(table, record_id)
        if not obj or ('is_mock' in obj and obj['is_mock'] != demo):
            raise HTTPException(404, '未找到记录')
        return obj

    def listing(table, brand_id=None, **filters):
        rows = store.list(table, brand_id, include_mock=demo, **filters)
        return [r for r in rows if 'is_mock' not in r or r['is_mock'] == demo]

    def task_result(task):
        return {**task, 'fact_gate': fact_gate(store, task)}

    def valid_content_brief(brief):
        required = ('angle', 'main_title', 'outline', 'information_gain',
                    'materials_to_collect', 'channels', 'acceptance', 'retest')
        return isinstance(brief, dict) and all(brief.get(key) for key in required)

    @app.get('/api/material-imports')
    def material_batches(brand_id: str | None = None):
        if brand_id:
            store.validate_brand(brand_id)
        with store.connect() as conn:
            sql = 'SELECT id,brand_id,source,status,created_at FROM material_imports'
            if brand_id:
                sql += ' WHERE brand_id=?'
            return [dict(row) for row in conn.execute(sql + ' ORDER BY created_at DESC,id DESC',
                                                     (brand_id,) if brand_id else ())]

    @app.get('/api/material-imports/model-config')
    def material_model_config():
        from workbench.material_analysis import configuration
        return configuration()

    @app.post('/api/material-imports/local')
    def material_local(payload: MaterialLocalRequest):
        if demo:
            raise ValueError('演示模式不允许导入真实品牌资料')
        return material_imports.import_local(store, payload.brand_id, [f.model_dump() for f in payload.files])

    @app.post('/api/material-imports/website')
    def material_website(payload: WebsiteScanRequest):
        if demo:
            raise ValueError('演示模式不允许读取真实官网资料')
        return material_imports.import_website(store, payload.brand_id, payload.url)

    @app.get('/api/material-imports/{batch_id}')
    def material_detail(batch_id: str):
        require('material_imports', batch_id)
        return material_imports.detail(store, batch_id)

    @app.post('/api/material-imports/{batch_id}/review')
    def material_review(batch_id: str, payload: MaterialReviewRequest):
        require('material_imports', batch_id)
        return material_imports.review(store, batch_id, payload.asset_ids, payload.fact_ids, payload.decision, payload.confirm_updates)

    @app.post('/api/material-imports/{batch_id}/analyze')
    def material_analyze(batch_id: str, payload: MaterialAnalyzeRequest):
        require('material_imports', batch_id)
        if demo:
            raise ValueError('演示模式不允许发送真实资料到模型')
        return material_imports.analyze_batch(store, batch_id, payload.confirm, payload.source_ids, analyzer=material_analyzer)

    @app.get('/api/website-seo/scans')
    def website_scans(brand_id: str | None = None):
        return listing('website_scans', brand_id)

    @app.post('/api/website-seo/scans')
    def create_website_scan(payload: WebsiteScanRequest):
        result = analyze_website(payload.url)
        return store.insert('website_scans', {**result, 'brand_id': payload.brand_id, 'created_at': now()})

    @app.get('/api/website-seo/scans/{scan_id}')
    def website_scan(scan_id: str):
        return require('website_scans', scan_id)

    @app.post('/api/website-seo/scans/{scan_id}/task')
    def website_scan_task(scan_id: str, payload: WebsiteTaskRequest):
        scan = require('website_scans', scan_id)
        findings = scan.get('findings') or []
        if payload.finding_index >= len(findings):
            raise ValueError('该扫描结果不存在，请刷新后重试')
        finding = findings[payload.finding_index]
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            existing = conn.execute(
                "SELECT * FROM tasks WHERE json_extract(extra,'$.website_scan_id')=? AND json_extract(extra,'$.finding_index')=? ORDER BY created_at LIMIT 1",
                (scan_id, payload.finding_index),
            ).fetchone()
            if existing:
                return task_result(store.decode(existing))
            task = store.insert('tasks', {
                'brand_id': scan['brand_id'], 'diagnosis_id': None,
                'title': finding['title'] + '：' + urlparse(finding.get('url') or scan['url']).path,
                'action_type': 'optimize_website', 'status': 'pending_review',
                'priority': finding.get('severity', 'medium'),
                'acceptance': finding.get('recommendation', '人工复核并完成官网优化建议'),
                'fact_gate': 'clear', 'created_at': now(), 'updated_at': now(),
                'extra': {'source': 'website_seo', 'website_scan_id': scan_id,
                          'finding_index': payload.finding_index, 'finding': finding,
                          'website_url': scan['url'], 'manual_review_required': True,
                          'auto_modify_website': False},
            }, conn)
            return task_result(task)

    @app.get('/api/health')
    def health():
        return runtime.health()

    @app.get('/api/brands')
    def brands():
        return BRANDS

    @app.get('/api/capabilities')
    def capabilities():
        return runtime.capabilities()

    @app.post('/api/catalog/refresh')
    def refresh_catalog():
        return runtime.refresh_catalog()

    @app.get('/api/questions')
    def questions(brand_id: str | None = None, scene: str | None = None):
        return listing('questions', brand_id, scene=scene)

    @app.get('/api/overview')
    def overview(brand_id: str | None = None):
        result = store.overview(brand_id, include_mock=demo)
        # Demo observations never become formal business metrics.
        result['demo'] = demo
        return result

    @app.post('/api/monitor/preflight')
    def preflight(payload: MonitorRequest):
        return runtime.preflight(payload.model_dump())

    @app.post('/api/batches')
    def create_batch(payload: BatchRequest):
        try:
            return runtime.create_batch(payload.model_dump())
        except (RuntimeError, sqlite3.IntegrityError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get('/api/batches')
    def batches(brand_id: str | None = None):
        rows = listing('batches')
        if brand_id:
            store.validate_brand(brand_id)
            rows = [r for r in rows if brand_id in r['brand_ids']]
        return rows

    @app.get('/api/batches/{batch_id}')
    def batch(batch_id: str):
        result = require('batches', batch_id)
        result['jobs'] = listing('jobs', batch_id=batch_id)
        return result

    @app.post('/api/batches/{batch_id}/interrupt')
    def interrupt(batch_id: str):
        require('batches', batch_id)
        return runtime.interrupt(batch_id)

    @app.post('/api/batches/{batch_id}/retry')
    def retry_batch(batch_id: str, payload: RetryRequest):
        require('batches', batch_id)
        try:
            return runtime.retry_batch(batch_id, payload.idempotency_key)
        except (RuntimeError, sqlite3.IntegrityError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get('/api/observations')
    def observations(brand_id: str | None = None, platform: str | None = None, batch_id: str | None = None):
        return listing('observations', brand_id, platform=platform, batch_id=batch_id)

    @app.get('/api/observations/{observation_id}')
    def observation(observation_id: str):
        obj = require('observations', observation_id)
        return {**obj, 'evidence': listing('evidence', obj['brand_id'], observation_id=observation_id),
                'diagnoses': listing('diagnoses', obj['brand_id'], observation_id=observation_id)}

    @app.post('/api/observations/{observation_id}/sync')
    def retry_observation_sync(observation_id: str):
        require('observations', observation_id)
        return runtime.retry_sync(observation_id)

    @app.get('/api/diagnoses')
    def diagnoses(brand_id: str | None = None):
        rows = listing('diagnoses', brand_id)
        observations = {item['id']: item for item in listing('observations', brand_id)}
        return [{**item,
                 'platform': (observations.get(item.get('observation_id')) or {}).get('platform'),
                 'question': (observations.get(item.get('observation_id')) or {}).get('question')}
                for item in rows]

    @app.post('/api/diagnoses/run')
    def diagnose(payload: DiagnosisRequest):
        return run_diagnostics(store, payload.brand_id, include_mock=demo)

    @app.get('/api/content-strategy')
    def content_strategies(brand_id: str | None = None):
        return listing('strategy_ideas', brand_id)

    @app.post('/api/content-strategy/generate')
    def generate_content_strategy(payload: ContentStrategyRequest):
        return generate_strategy(store, payload.brand_id, payload.objective, payload.channels,
                                 payload.max_tasks, include_mock=demo, analyzer=strategy_analyzer)

    @app.post('/api/content-strategy/{idea_id}/update')
    def update_content_strategy(idea_id: str, payload: StrategyIdeaUpdateRequest):
        idea = require('strategy_ideas', idea_id)
        if idea.get('task_id'):
            raise ValueError('该选题已生成任务，请在任务管理中编辑 Brief')
        if payload.review_state == 'approved' and not valid_content_brief(payload.content_brief):
            raise ValueError('批准前必须补齐标题、角度、提纲、信息增量、资料、渠道、验收和复测条件')
        content_brief = dict(payload.content_brief)
        prior_guidance = (idea.get('content_brief') or {}).get('writer_guidance')
        if prior_guidance and not content_brief.get('writer_guidance'):
            content_brief['writer_guidance'] = prior_guidance
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = store.decode(conn.execute('SELECT * FROM strategy_ideas WHERE id=?', (idea_id,)).fetchone())
            obj = payload.model_dump()
            obj['content_brief'] = content_brief
            conn.execute('UPDATE strategy_ideas SET title=?,action_type=?,priority=?,rationale=?,content_brief=?,review_state=? WHERE id=?',
                         (obj['title'], obj['action_type'], obj['priority'], obj['rationale'],
                          dumps(obj['content_brief']), obj['review_state'], idea_id))
            return store.decode(conn.execute('SELECT * FROM strategy_ideas WHERE id=?', (current['id'],)).fetchone())

    @app.post('/api/content-strategy/{idea_id}/task')
    def create_strategy_task(idea_id: str):
        idea = require('strategy_ideas', idea_id)
        if idea.get('review_state') != 'approved':
            raise ValueError('请先人工批准并保存该内容方案')
        if not valid_content_brief(idea.get('content_brief')):
            raise ValueError('内容方案 Brief 不完整，不能创建 Writer 任务')
        if idea.get('task_id'):
            return task_result(require('tasks', idea['task_id']))
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            obj = {'brand_id': idea['brand_id'], 'diagnosis_id': None, 'title': idea['title'],
                   'action_type': idea['action_type'], 'priority': idea['priority'],
                   'acceptance': '；'.join(idea['content_brief'].get('acceptance') or ['完成已审核内容 Brief']),
                   'required_fact_ids': idea.get('fact_ids') or [],
                   'content_brief': idea['content_brief'], 'strategy_id': idea['id'],
                   'source_observation_ids': idea.get('source_observation_ids') or [],
                   'related_asset_ids': idea.get('related_asset_ids') or [],
                   'fact_gate': 'clear', 'is_mock': demo, 'created_at': now(), 'updated_at': now()}
            obj['fact_gate'] = fact_gate(store, obj)
            task = store.insert('tasks', obj, conn)
            conn.execute('UPDATE strategy_ideas SET task_id=? WHERE id=?', (task['id'], idea_id))
            return task_result(task)

    @app.post('/api/diagnoses/{diagnosis_id}/task')
    def create_task(diagnosis_id: str, payload: TaskRequest):
        issue = require('diagnoses', diagnosis_id)
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            existing = conn.execute('SELECT * FROM tasks WHERE diagnosis_id=?', (diagnosis_id,)).fetchone()
            if existing:
                return task_result(store.decode(existing))
            obj = {'brand_id': issue['brand_id'], 'diagnosis_id': diagnosis_id, 'title': issue['title'],
                   'action_type': payload.action_type or issue['suggested_action'], 'priority': issue['priority'],
                   'acceptance': issue['acceptance'], 'is_mock': issue['is_mock'], 'created_at': now(), 'updated_at': now()}
            obj['fact_gate'] = fact_gate(store, obj)
            return store.insert('tasks', obj, conn)

    @app.get('/api/tasks')
    def tasks(brand_id: str | None = None):
        return [task_result(t) for t in listing('tasks', brand_id)]

    @app.get('/api/tasks/{task_id}')
    def task(task_id: str):
        obj = task_result(require('tasks', task_id))
        return {**obj, 'events': listing('task_events', task_id=task_id),
                'executions': listing('executions', task_id=task_id), 'retests': listing('retests', task_id=task_id)}

    @app.post('/api/tasks/{task_id}/transition')
    def transition(task_id: str, payload: TransitionRequest):
        require('tasks', task_id)
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = store.decode(conn.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())
            if payload.version != current['version']:
                raise ConflictError('任务版本已变化，请刷新后重新审核')
            if payload.status not in TRANSITIONS[current['status']]:
                raise ValueError('不允许的任务状态转换')
            gate = fact_gate(store, current)
            if payload.status in ('approved', 'in_progress', 'awaiting_acceptance', 'awaiting_retest', 'closed') and gate != 'clear':
                raise ValueError('事实闸门阻塞：请先录入本品牌有效、带凭证的核验事实')
            execution_row = conn.execute('SELECT * FROM executions WHERE task_id=? AND task_version>=? ORDER BY created_at DESC LIMIT 1',
                (task_id, current.get('execution_started_version', current['version']))).fetchone()
            if payload.status == 'awaiting_retest' and not execution_row:
                raise ValueError('请先记录本轮执行结果再进入复测')
            if payload.status == 'closed':
                retests = [store.decode(r) for r in conn.execute('SELECT * FROM retests WHERE task_id=?', (task_id,))]
                if not execution_row or not any(r['result'].get('execution_id') == execution_row['id'] for r in retests):
                    raise ValueError('请先关联本轮执行的可比复测再关闭任务')
            version = current['version'] + 1
            approved = version if payload.status == 'approved' else current['approved_version']
            if payload.status in ('pending_review', 'deferred', 'blocked', 'rejected'):
                approved = None
            extra = dict(conn.execute('SELECT extra FROM tasks WHERE id=?', (task_id,)).fetchone())
            import json
            extra = json.loads(extra['extra'])
            if payload.status == 'in_progress':
                extra['execution_started_version'] = version
            if payload.status == 'approved':
                issue = store.get('diagnoses', current['diagnosis_id']) if current['diagnosis_id'] else None
                observation_id = issue.get('observation_id') if issue else None
                strategy = store.get('strategy_ideas', current.get('strategy_id')) if current.get('strategy_id') else None
                extra['approval_snapshot'] = {'version': version, 'facts': selected_facts(store, current),
                    'assets': listing('assets', current['brand_id']), 'diagnosis': issue,
                    'observation': store.get('observations', observation_id) if observation_id else None,
                    'evidence': listing('evidence', current['brand_id'], observation_id=observation_id) if observation_id else [],
                    'content_brief': current.get('content_brief'), 'strategy': strategy,
                    'source_observation_ids': current.get('source_observation_ids', []),
                    'related_asset_ids': current.get('related_asset_ids', [])}
            if approved is None:
                extra.pop('approval_snapshot', None)
            conn.execute('UPDATE tasks SET status=?,version=?,approved_version=?,fact_gate=?,updated_at=?,extra=? WHERE id=?',
                         (payload.status, version, approved, gate, now(), dumps(extra), task_id))
            store.insert('task_events', {'task_id': task_id, 'from_status': current['status'], 'to_status': payload.status,
                         'reason': payload.reason, 'version': version, 'created_at': now()}, conn)
            if current['diagnosis_id']:
                conn.execute('UPDATE diagnoses SET status=? WHERE id=?', ('resolved' if payload.status == 'closed' else 'in_progress', current['diagnosis_id']))
            return store.decode(conn.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())

    @app.get('/api/tasks/{task_id}/handoff')
    def handoff(task_id: str):
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            obj = require('tasks', task_id)
            if obj['status'] not in ('approved', 'in_progress', 'awaiting_acceptance', 'awaiting_retest') or not obj['approved_version'] or not obj.get('approval_snapshot'):
                raise ValueError('任务尚未获得当前版本的人工批准')
            if fact_gate(store, obj) != 'clear':
                raise ValueError('事实闸门阻塞，不能交接 Writer')
            issue = obj['approval_snapshot']['diagnosis']
            if issue and issue.get('observation_id') and 'observation' not in obj['approval_snapshot']:
                raise ValueError('审批快照不完整，请重新审核任务')
            obs = obj['approval_snapshot'].get('observation')
            brief = obj['approval_snapshot'].get('content_brief') or {}
            return {'schema_version': 'geo-writer-handoff/2' if brief else 'geo-writer-handoff/1', 'generated_at': now(),
                    'task': task_result(obj), 'approved_version': obj['approved_version'],
                    'brand': next(b for b in BRANDS if b['id'] == obj['brand_id']),
                    'diagnosis': issue, 'observation': obs,
                    'facts': obj['approval_snapshot']['facts'], 'assets': obj['approval_snapshot']['assets'],
                    'evidence': obj['approval_snapshot']['evidence'],
                    'content_brief': brief or None,
                    'writer_guidance': brief.get('writer_guidance'),
                    'source_observation_ids': obj['approval_snapshot'].get('source_observation_ids', []),
                    'related_asset_ids': obj['approval_snapshot'].get('related_asset_ids', []),
                    'topic_id': 'geo-' + obj['id'], 'raw_query': (brief.get('user_question') if brief else None) or (obs.get('question') if obs else 'none'),
                    'query_source': 'ai_monitor' if obs else 'manual_diagnosis',
                    'source_type': 'ai_gap' if obs else 'entity_fact_gap', 'demand_confidence': 'low',
                    'priority': {'high': 'P0', 'medium': 'P1', 'low': 'P2'}.get(obj['priority'], 'P2'),
                    'status': '已批准', 'platforms': [c.get('name') for c in brief.get('channels', []) if c.get('name')],
                    'audience': brief.get('audience'), 'situation': brief.get('situation'),
                    'decision_need': brief.get('decision_need'), 'intent': brief.get('intent'),
                    'publish_query': obj.get('publish_query'), 'primary_entity': obj['brand_id'],
                    'publisher_mode': obj.get('publisher_mode'), 'content_job': obj.get('content_job'),
                    'conversion_owner': obj.get('conversion_owner'),
                    'fact_anchor': [{'fact_id': f['id'], 'claim': f['claim'], 'source_url': f['source_url'], 'source_note': f['source_note']} for f in obj['approval_snapshot']['facts']],
                    'fact_gate': 'verify_at_write' if obj['approval_snapshot']['facts'] else 'blocked',
                    'verification_status': 'pending',
                    'verification_evidence': [{'fact_id': f['id'], 'source_url': f['source_url'], 'source_note': f['source_note']} for f in obj['approval_snapshot']['facts']],
                    'information_gain': brief.get('information_gain') or obj.get('information_gain'),
                    'missing_info': [key for key in ('publish_query', 'publisher_mode', 'content_job', 'conversion_owner', 'information_gain') if not obj.get(key)],
                    'constraints': ['仅使用已核验且有效的事实', '不得编造功效、资质、评价或引用', '人工审核后由用户决定发布'],
                    'acceptance': obj['acceptance']}

    @app.post('/api/tasks/{task_id}/execution')
    def execution(task_id: str, payload: ExecutionRequest):
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            obj = require('tasks', task_id)
            if obj['status'] not in ('in_progress', 'awaiting_acceptance') or not obj['approved_version']:
                raise ValueError('仅已批准且执行中的任务可记录执行结果')
            if fact_gate(store, obj) != 'clear':
                raise ValueError('事实闸门阻塞，需重新核验事实')
            return store.insert('executions', {**payload.model_dump(), 'task_id': task_id, 'brand_id': obj['brand_id'],
                                'task_version': obj['version'], 'created_at': now()}, conn)

    @app.post('/api/tasks/{task_id}/retest')
    def retest(task_id: str, payload: RetestRequest):
        obj = require('tasks', task_id)
        if obj['status'] != 'awaiting_retest':
            raise ValueError('任务须先完成人工验收并进入待复测状态')
        if not obj['approved_version'] or not obj.get('approval_snapshot') or fact_gate(store, obj) != 'clear':
            raise ValueError('审批或事实闸门已失效，请重新核验后审核')
        baseline = require('observations', payload.baseline_observation_id)
        issue = require('diagnoses', obj['diagnosis_id']) if obj['diagnosis_id'] else None
        if issue and issue.get('observation_id') and baseline['id'] != issue['observation_id']:
            raise ValueError('复测必须使用该问题的原始诊断基线')
        followup = require('observations', payload.followup_observation_id)
        if baseline['id'] == followup['id']:
            raise ValueError('基线和复测不能是同一条记录')
        for key in ('brand_id', 'question', 'platform', 'channel'):
            if not baseline.get(key) or baseline[key] != followup.get(key):
                raise ValueError(f'复测条件不一致或未知：{key}')
        if baseline['brand_id'] != obj['brand_id'] or baseline['is_mock'] != followup['is_mock'] or baseline['is_mock'] != obj['is_mock']:
            raise ValueError('复测品牌或模拟标记不一致')
        if baseline['status'] not in ('completed', 'success') or followup['status'] not in ('completed', 'success'):
            raise ValueError('仅成功的有效观测可参与复测')
        if not baseline.get('answer') or not followup.get('answer'):
            raise ValueError('复测缺少原始回答')
        if not baseline.get('question_version') or baseline.get('question_version') != followup.get('question_version'):
            raise ValueError('问题版本不一致，不能直接比较')
        settings_before, settings_after = baseline.get('capture_settings'), followup.get('capture_settings')
        if not settings_before or not settings_after or settings_before != settings_after:
            raise ValueError('采集参数未知或不一致，不能直接比较')
        unknown_conditions = [key for key in ('effective_deep_mode', 'effective_web_search')
                             if settings_before.get(key) is None or settings_after.get(key) is None]
        def comparable_time(value):
            if not value:
                raise ValueError('复测时间未知')
            try:
                parsed = datetime.fromisoformat(value)
            except (ValueError, TypeError) as exc:
                raise ValueError('复测时间格式无法核验') from exc
            if parsed.tzinfo is None:
                raise ValueError('复测时间缺少时区，不能确定先后关系')
            return parsed
        baseline_time = comparable_time(baseline.get('collected_at'))
        followup_time = comparable_time(followup.get('collected_at'))
        if followup_time <= baseline_time:
            raise ValueError('复测时间须明确且晚于基线')
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = conn.execute('SELECT status,version FROM tasks WHERE id=?', (task_id,)).fetchone()
            if current['status'] != 'awaiting_retest' or current['version'] != obj['version']:
                raise ConflictError('任务状态已变化，请刷新后重新关联复测')
            execution_row = conn.execute('SELECT * FROM executions WHERE task_id=? AND task_version>=? ORDER BY created_at DESC LIMIT 1', (task_id, obj.get('execution_started_version', obj['version']))).fetchone()
            if not execution_row or followup_time <= comparable_time(execution_row['created_at']):
                raise ValueError('复测须发生在本次执行之后')
            if baseline_time >= comparable_time(execution_row['created_at']):
                raise ValueError('诊断基线须发生在本次执行之前')
            prior = conn.execute('SELECT * FROM retests WHERE task_id=? AND baseline_observation_id=? AND followup_observation_id=?',
                                 (task_id, baseline['id'], followup['id'])).fetchone()
            if prior:
                return store.decode(prior)
            return store.insert('retests', {**payload.model_dump(), 'task_id': task_id, 'brand_id': obj['brand_id'],
                                'result': {'execution_id': execution_row['id'], 'approved_version': obj['approved_version'], 'baseline_exposure': baseline['exposure'], 'followup_exposure': followup['exposure'],
                                           'baseline_score': baseline['score'], 'followup_score': followup['score'],
                                           'comparability_scope': 'requested_conditions_only',
                                           'unknown_conditions': unknown_conditions,
                                           'attribution': '同条件单次对照，不能证明行动导致变化'}, 'created_at': now()}, conn)

    @app.get('/api/facts')
    def facts(brand_id: str | None = None):
        return listing('facts', brand_id)

    @app.get('/api/fact-candidates')
    def fact_candidates(brand_id: str | None = None, status: str = 'pending'):
        if status not in ('pending', 'accepted', 'rejected', 'all'):
            raise ValueError('事实候选状态无效')
        rows = listing('fact_candidates', brand_id)
        return rows if status == 'all' else [row for row in rows if row['status'] == status]

    @app.post('/api/fact-candidates/scan')
    def scan_fact_candidates(payload: FactCandidateScanRequest):
        if demo:
            raise ValueError('演示模式不允许扫描真实知识库或 Skill 资料')
        result = scan_fact_source_candidates(payload.brand_id)
        created = 0
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            for candidate in result['candidates']:
                saved = conn.execute(
                    'INSERT OR IGNORE INTO fact_candidates '
                    '(id,brand_id,subject,claim,source_path,source_excerpt,source_hash,line_start,line_end,source_kind,status,created_at,extra) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (candidate['id'], candidate['brand_id'], candidate.get('subject'), candidate['claim'],
                     candidate['source_path'], candidate['source_excerpt'], candidate['source_hash'],
                     candidate['line_start'], candidate['line_end'], candidate['source_kind'], 'pending', now(), '{}'),
                )
                created += saved.rowcount
        return {'created': created, 'candidates': len(result['candidates']), 'errors': result['errors']}

    @app.post('/api/fact-candidates/{candidate_id}/accept')
    def accept_fact_candidate(candidate_id: str, payload: FactCandidateAcceptRequest | None = None):
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = store.decode(conn.execute('SELECT * FROM fact_candidates WHERE id=?', (candidate_id,)).fetchone())
            if not row:
                raise HTTPException(404, '未找到事实候选')
            if row['status'] == 'accepted' and row.get('result_fact_id'):
                return {'candidate': row, 'fact': store.decode(conn.execute('SELECT * FROM facts WHERE id=?', (row['result_fact_id'],)).fetchone())}
            if row['status'] != 'pending':
                raise ValueError('仅待审核的事实候选可以接受')
            values = payload.model_dump(exclude_none=True) if payload else {}
            claim = (values.get('claim') or row['claim']).strip()
            if not claim:
                raise ValueError('事实陈述不能为空')
            source_note = f"本地资料：{row['source_path']}（第 {row['line_start']}-{row['line_end']} 行）；请对照原文核验。"
            fact = store.insert('facts', {
                'brand_id': row['brand_id'], 'subject': values.get('subject', row.get('subject')),
                'claim': claim, 'source_note': source_note, 'status': 'draft', 'created_at': now(),
                'extra': {'source_candidate_id': row['id'], 'source_path': row['source_path'],
                          'source_excerpt': row['source_excerpt'], 'source_hash': row['source_hash'],
                          'line_start': row['line_start'], 'line_end': row['line_end'],
                          'source_kind': row['source_kind']},
            }, conn)
            conn.execute("UPDATE fact_candidates SET status='accepted',reviewed_at=?,result_fact_id=? WHERE id=? AND status='pending'",
                         (now(), fact['id'], candidate_id))
            candidate = store.decode(conn.execute('SELECT * FROM fact_candidates WHERE id=?', (candidate_id,)).fetchone())
            return {'candidate': candidate, 'fact': fact}

    @app.post('/api/fact-candidates/{candidate_id}/reject')
    def reject_fact_candidate(candidate_id: str):
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = store.decode(conn.execute('SELECT * FROM fact_candidates WHERE id=?', (candidate_id,)).fetchone())
            if not row:
                raise HTTPException(404, '未找到事实候选')
            if row['status'] == 'rejected':
                return row
            if row['status'] != 'pending':
                raise ValueError('仅待审核的事实候选可以拒绝')
            conn.execute("UPDATE fact_candidates SET status='rejected',reviewed_at=? WHERE id=? AND status='pending'",
                         (now(), candidate_id))
            return store.decode(conn.execute('SELECT * FROM fact_candidates WHERE id=?', (candidate_id,)).fetchone())

    @app.post('/api/facts')
    def create_fact(payload: FactRequest):
        if payload.status == 'verified' and not (payload.source_url or payload.source_note):
            raise ValueError('已核验事实必须带来源链接或核验凭证说明')
        return store.insert('facts', {**payload.model_dump(), 'created_at': now()})

    @app.get('/api/assets')
    def assets(brand_id: str | None = None):
        return listing('assets', brand_id)

    @app.post('/api/assets')
    def create_asset(payload: AssetRequest):
        obj = payload.model_dump()
        obj['updated_at'] = obj['updated_at'] or now()
        return store.insert('assets', obj)

    @app.post('/api/import')
    def import_history(payload: ImportRequest):
        if demo:
            raise ValueError('演示模式不允许导入正式历史；请在正式工作台导入真实导出文件')
        return import_records(store, payload.source, payload.records)

    @app.get('/api/import/quarantine')
    def quarantine():
        return listing('import_quarantine')

    @app.get('/api/sync')
    def sync(brand_id: str | None = None):
        rows = listing('observations', brand_id)
        return [{'id': r['id'], 'brand_id': r['brand_id'], 'sync_status': r['sync_status'], 'sync_error': r['sync_error'],
                 'attempts': listing('sync_attempts', observation_id=r['id'])} for r in rows]

    def update_record(conn, table, record_id, fields, extra=None):
        values = dict(fields)
        if extra is not None:
            values['extra'] = dumps(extra)
        conn.execute(f'UPDATE {table} SET ' + ','.join(f'{key}=?' for key in values) + ' WHERE id=?', [*values.values(), record_id])
        return store.decode(conn.execute(f'SELECT * FROM {table} WHERE id=?', (record_id,)).fetchone())

    def invalidate(conn, predicate, reason):
        store.invalidate_tasks(conn, predicate, reason)

    @app.post('/api/tasks/{task_id}/plan')
    def plan_task(task_id: str, payload: TaskPlanRequest):
        require('tasks', task_id)
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            obj = store.decode(conn.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())
            if obj['version'] != payload.version:
                raise ConflictError('任务版本已变化，请刷新后重新编辑')
            if obj['status'] not in ('pending_review', 'blocked', 'deferred'):
                raise ValueError('仅待审核或已阻塞任务可修改任务包')
            for fid in payload.required_fact_ids:
                fact = require('facts', fid)
                if fact['brand_id'] != obj['brand_id']:
                    raise ValueError('任务事实必须属于同一品牌')
            import json
            extra = json.loads(conn.execute('SELECT extra FROM tasks WHERE id=?', (task_id,)).fetchone()['extra'])
            # Partial plan edits must retain the content Brief created from an approved strategy.
            extra.update(payload.model_dump(exclude={'version'}, exclude_none=True))
            extra.pop('approval_snapshot', None)
            merged = {**obj, **extra}
            version = obj['version'] + 1
            result = update_record(conn, 'tasks', task_id, {'status': 'pending_review', 'approved_version': None,
                        'version': version, 'updated_at': now(), 'fact_gate': fact_gate(store, merged)}, extra)
            store.insert('task_events', {'task_id': task_id, 'from_status': obj['status'], 'to_status': 'pending_review',
                         'reason': '更新任务事实锚点与 Writer 计划，需按新版本审核', 'version': version, 'created_at': now()}, conn)
            return result

    @app.post('/api/facts/{fact_id}/update')
    def update_fact(fact_id: str, payload: FactRequest):
        old = require('facts', fact_id)
        if old['brand_id'] != payload.brand_id:
            raise ValueError('事实不能更换所属品牌')
        if payload.status == 'verified' and not (payload.source_url or payload.source_note):
            raise ValueError('已核验事实必须带凭证')
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            result = update_record(conn, 'facts', fact_id, payload.model_dump())
            invalidate(conn, lambda t: fact_id in t.get('required_fact_ids', []), '任务引用的事实已修改，须重新核验并审核')
            return result

    @app.post('/api/assets/{asset_id}/update')
    def update_asset(asset_id: str, payload: AssetRequest):
        old = require('assets', asset_id)
        if old['brand_id'] != payload.brand_id:
            raise ValueError('内容资产不能更换所属品牌')
        obj = payload.model_dump()
        obj['updated_at'] = obj['updated_at'] or now()
        review_due = obj.pop('review_due')
        metadata = {key: value for key, value in payload.model_dump(exclude_unset=True).items()
                    if key in {'topic', 'user_questions', 'key_information', 'content_version', 'source_ownership',
                               'version_group', 'reviewed_fact_ids', 'geo_citable', 'publications'}}
        for key in ('topic', 'user_questions', 'key_information', 'content_version', 'source_ownership',
                    'version_group', 'reviewed_fact_ids', 'geo_citable', 'publications'):
            obj.pop(key, None)
        with store.connect() as conn:
            import json
            extra = json.loads(conn.execute('SELECT extra FROM assets WHERE id=?', (asset_id,)).fetchone()['extra'])
            extra['review_due'] = review_due
            extra.update(metadata)
            return update_record(conn, 'assets', asset_id, obj, extra)

    @app.post('/api/observations/{observation_id}/review')
    def review_observation(observation_id: str, payload: ObservationReview):
        obs = require('observations', observation_id)
        for conflict in payload.fact_conflicts:
            if not conflict.get('fact_id') or not conflict.get('claim'):
                raise ValueError('事实冲突必须包含 fact_id 和回答中的冲突 claim')
            fact = require('facts', conflict['fact_id'])
            if fact['brand_id'] != obs['brand_id'] or not fact_is_current(fact):
                raise ValueError('冲突依据必须是同品牌已核验事实')
            if conflict['claim'] not in (obs.get('answer') or ''):
                raise ValueError('冲突句必须来自该观测原始回答')
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            import json
            extra = json.loads(conn.execute('SELECT extra FROM observations WHERE id=?', (observation_id,)).fetchone()['extra'])
            extra.update(payload.model_dump(exclude={'reason'}))
            extra.setdefault('review_history', []).append({**payload.model_dump(), 'reviewed_at': now()})
            update_record(conn, 'observations', observation_id, {}, extra)
            ids = {row['id'] for row in conn.execute('SELECT id FROM diagnoses WHERE observation_id=?', (observation_id,))}
            invalidate(conn, lambda t: t['diagnosis_id'] in ids, '原始观测的人工核验标记已更新，需重新审核')
        run_diagnostics(store, obs['brand_id'], include_mock=demo)
        return observation(observation_id)

    @app.post('/api/evidence/{evidence_id}/review')
    def review_evidence(evidence_id: str, payload: EvidenceReview):
        item = require('evidence', evidence_id)
        obs = require('observations', item['observation_id'])
        quote = payload.quote if payload.quote is not None else item.get('quote')
        if payload.answer_quote and payload.answer_quote not in (obs.get('answer') or ''):
            raise ValueError('回答引用片段必须逐字出现在原始回答中')
        if payload.kind == 'citation' and (not payload.answer_quote or not quote or not item.get('url')):
            raise ValueError('确认真实引用须同时记录原始URL、来源片段和回答中的引用片段')
        if payload.verification_status == 'verified' and (not quote or not item.get('url')):
            raise ValueError('已核验来源须提供原始链接及支持主张的引用片段')
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            import json
            extra = json.loads(conn.execute('SELECT extra FROM evidence WHERE id=?', (evidence_id,)).fetchone()['extra'])
            extra.setdefault('review_history', []).append({**payload.model_dump(), 'reviewed_at': now(), 'confirmation_method': 'manual'})
            if payload.source_ownership is not None:
                extra['source_ownership'] = payload.source_ownership
            if payload.answer_quote:
                extra['answer_quote'] = payload.answer_quote
            extra['confirmation_method'] = 'manual'
            result = update_record(conn, 'evidence', evidence_id, {'verification_status': payload.verification_status, 'quote': quote, 'kind': payload.kind or item['kind']}, extra)
            ids = {row['id'] for row in conn.execute('SELECT id FROM diagnoses WHERE observation_id=?', (item['observation_id'],))}
            invalidate(conn, lambda t: t['diagnosis_id'] in ids, '来源核验结果已更新，需重新审核')
        run_diagnostics(store, obs['brand_id'], include_mock=demo)
        return result

    return app
