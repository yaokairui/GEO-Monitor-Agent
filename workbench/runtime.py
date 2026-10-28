"""Durable monitoring execution. No browser, network or collection on construction."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from rich.console import Console

from collectors import SUPPORTED_PLATFORMS
from collectors.base import CollectResult
from config.settings import PROJECT_ROOT
from core.execution_lock import ExecutionBusy, ExecutionLock
from core.pipeline import GeoMonitorPipeline, PromptRecord
from workbench.store import Store, dumps, new_id, now

API_PLATFORMS = ('DeepSeek', '豆包', 'Kimi')
BRAND_NAMES = {'hongdetang': '弘德堂', 'hepu': '赫璞HEPU', 'mediste': '美华康辰'}
DEFAULT_DATABASE = PROJECT_ROOT / 'data' / 'workbench' / 'geo.db'


def _source_url_key(url):
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            return None
        host = parsed.hostname.lower()
        if parsed.port:
            host = f'{host}:{parsed.port}'
        path = parsed.path.rstrip('/') or '/'
        return urlunsplit((parsed.scheme.lower(), host, path, '', ''))
    except ValueError:
        return None


def source_ownership_for_url(url, assets):
    """Match a returned URL to a registered content URL without claiming its whole host."""
    key = _source_url_key(url)
    if not key:
        return 'unknown'
    matches = set()
    for asset in assets:
        ownership = asset.get('source_ownership', 'unknown')
        if ownership not in ('owned', 'third_party'):
            continue
        candidates = [asset.get('url')]
        candidates.extend((item or {}).get('url') for item in (asset.get('publications') or []) if isinstance(item, dict))
        if any(_source_url_key(candidate) == key for candidate in candidates):
            matches.add(ownership)
    return matches.pop() if len(matches) == 1 else 'unknown'


def _login_button_visible(page) -> bool:
    """Detect common login buttons without embedding text in a selector string."""
    for label in ('登录', '立即登录', '登录/注册'):
        buttons = page.get_by_role('button', name=label, exact=True)
        if buttons.count() and buttons.first.is_visible():
            return True
    return False


def safe_error(exc: Exception | str) -> str:
    """Errors are user visible; strip URL credentials and configuration values."""
    if hasattr(exc, 'errors'):
        return '本地配置未完成：' + '、'.join('.'.join(map(str, e['loc'])) for e in exc.errors())
    message = str(exc)
    message = re.sub(r'(https?://[^\s?]+)\?[^\s]+', r'\1?[已隐藏参数]', message)
    message = re.sub(r'(?i)(bearer\s+|(?:token|secret|api_key|access_token|key)[=:]\s*)[^\s,;]+', r'\1[已隐藏]', message)
    return message[:1200] or type(exc).__name__


class Runtime:
    def __init__(self, store: Store, demo: bool = False, lock_path: Path | None = None):
        self.store, self.demo = store, demo
        self.lock_path = lock_path or (store.path.parent / 'execution.lock' if demo else PROJECT_ROOT / 'logs' / 'monitor-execution.lock')
        self._catalog_lock = threading.Lock()
        self._preflight_cache = {}
        with self.store.connect() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS runtime_state(key TEXT PRIMARY KEY,value TEXT NOT NULL)')

    def set_state(self, key, value):
        with self.store.connect() as conn:
            conn.execute('INSERT INTO runtime_state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, dumps(value)))

    def get_state(self, key, default=None):
        with self.store.connect() as conn:
            row = conn.execute('SELECT value FROM runtime_state WHERE key=?', (key,)).fetchone()
        return json.loads(row['value']) if row else default

    def health(self):
        heartbeat = self.get_state('heartbeat', 0)
        return {'status': 'ok', 'demo': self.demo, 'worker_alive': time.time() - heartbeat < 12}

    def capabilities(self):
        questions = self.store.list('questions', include_mock=self.demo)
        state = self.get_state('catalog', {})
        targets = []
        sync_target = None
        if not self.demo:
            from config.settings import get_settings
            from core.wecom_client import load_field_map
            settings = get_settings()
            try:
                cfg = load_field_map(PROJECT_ROOT / settings.wecom_fields_file)
                sync_target = {'system': '企业微信', 'document': cfg.get('doc_name') or '已配置文档',
                               'record_table': cfg.get('record_sheet') or 'AI GEO监测库',
                               'source_table': cfg.get('source_sheet') or 'AI GEO监测信源明细',
                               'configured': bool(cfg.get('docid') and (cfg.get('sheet_by_role') or {}).get('RECORD')
                                                  and (cfg.get('sheet_by_role') or {}).get('SOURCE'))}
                targets = ['企微']
            except (OSError, ValueError, TypeError):
                sync_target = {'system': '企业微信', 'configured': False}
        return {
            'platforms': [{'name': p, 'modes': ['web', 'api'] if p in API_PLATFORMS else ['web']} for p in SUPPORTED_PLATFORMS],
            'scenes': sorted({q['scene'] for q in questions if q.get('scene') and q['enabled']}),
            'questions_count': sum(q['enabled'] for q in questions),
            'source_status': state.get('status', 'not_loaded'), 'source_error': state.get('error'),
            'demo': self.demo, 'sync_targets': targets, 'sync_default': not self.demo,
            'sync_target': sync_target,
        }

    def _sync_requested(self, payload):
        if self.demo:
            return False
        requested = payload.get('sync_remote')
        return bool(requested) if requested is not None else True

    def _backend(self):
        """Reuse current adapters without the legacy mutating preflight."""
        from config.settings import get_settings
        from core.feishu_client import FeishuBitableClient
        from core.schema import TableSchema
        from core.wecom_client import build_wecom_reader, load_field_map
        from run import build_backend, run_v2_preflight, run_v2_preflight_wecom

        settings = get_settings()
        client = FeishuBitableClient(settings.feishu_app_id, settings.feishu_app_secret, settings.feishu_app_token, settings.feishu_max_retry)
        reader = None
        if settings.parse_read_source() == 'wecom':
            cfg = load_field_map(PROJECT_ROOT / settings.wecom_fields_file)
            reader = build_wecom_reader(corpid=settings.wecom_corpid, corpsecret=settings.wecom_corpsecret,
                                        fields_file=PROJECT_ROOT / settings.wecom_fields_file)
            if reader is None or not reader.is_configured():
                raise ValueError('企微问题库读取未配置完整，请检查本地凭据与字段映射')
            schema, _ = run_v2_preflight_wecom(reader, cfg)
        else:
            names = {t['name'] for t in client.list_tables()}
            if '用户问题库' in names:
                schema, _ = run_v2_preflight(client)
            else:
                schema = TableSchema(table_prompt=settings.feishu_prompt_table_id,
                                     table_record=settings.feishu_record_table_id, table_source=settings.feishu_source_table_id)
        backend = build_backend(settings, client, Console(file=StringIO()), schema=schema, reader=reader)
        # Configured output must never silently become a different target.
        wanted = settings.parse_backends()
        active = ({'feishu'} if backend.use_feishu else set()) | ({'wecom'} if backend.use_wecom else set())
        if active != wanted:
            raise ValueError('配置的表格输出后端不可用，请检查字段契约与凭据；没有自动改用其他后端')
        return settings, backend, schema

    def _sync_backend(self):
        """Worktable output is always the configured WeCom V2 document."""
        from config.settings import get_settings
        from core.feishu_client import FeishuBitableClient
        from core.schema import PromptFields, RecordFields, SourceFields, TableSchema
        from core.wecom_client import load_field_map
        from run import build_backend

        settings = get_settings()
        cfg = load_field_map(PROJECT_ROOT / settings.wecom_fields_file)
        roles = cfg.get('sheet_by_role') or {}
        if not all(roles.get(role) for role in ('PROMPT', 'RECORD', 'SOURCE')):
            raise ValueError('企微 V2 目标表未配置完整')
        schema = TableSchema(prompt=PromptFields(code='问题编号', prompt='用户问题'),
                             record=RecordFields(time='监测时间', platform='AI平台', link_prompt='用户问题'),
                             source=SourceFields(link_eval='AI GEO监测'), table_prompt=roles['PROMPT'],
                             table_record=roles['RECORD'], table_source=roles['SOURCE'])
        client = FeishuBitableClient(settings.feishu_app_id, settings.feishu_app_secret,
                                     settings.feishu_app_token, settings.feishu_max_retry)
        backend = build_backend(settings, client, Console(file=StringIO()), backend_override='wecom',
                                schema=schema, read_source_override='feishu')
        if not backend.use_wecom or backend.use_feishu:
            raise ValueError('工作台配置的企微表格不可用；没有自动改写到飞书')
        if not getattr(backend.wecom, 'supports_update', False):
            raise ValueError('工作台补同步要求企微官方 API 写入端；当前 Webhook 写入端无法保证幂等')
        return settings, backend, schema

    def refresh_catalog(self):
        with self._catalog_lock:
            try:
                if self.demo:
                    # These are explicitly sandbox examples, never business observations.
                    for bid, name in BRAND_NAMES.items():
                        for i, scene in enumerate(('品牌认知', '产品信息', '活动促销')):
                            self.store.upsert_question({'id': f'demo_{bid}_{i}', 'brand_id': bid,
                                'prompt': f'请介绍{name}' if not i else f'{name}的{scene}有哪些待核实信息？',
                                'scene': scene, 'platforms': list(SUPPORTED_PLATFORMS), 'enabled': True,
                                'deep_mode': False, 'web_search': True, 'source': 'demo', 'is_mock': True})
                    self.set_state('catalog', {'status': 'demo', 'updated_at': now()})
                else:
                    settings, backend, schema = self._backend()
                    pipeline = GeoMonitorPipeline(settings, backend, {}, Console(file=StringIO()), schema=schema)
                    prompts = pipeline.fetch_prompts()
                    source = settings.parse_read_source()
                    scope = source + ':' + str(schema.table_prompt)
                    saved_ids, unknown = [], 0
                    for p in prompts:
                        bid = next((bid for bid, name in BRAND_NAMES.items() if p.brand == name), None)
                        if bid is None:
                            unknown += 1
                            continue
                        qid = 'q_' + hashlib.sha256((scope + ':' + p.record_id).encode()).hexdigest()[:24]
                        self.store.upsert_question({'id': qid, 'brand_id': bid, 'prompt': p.prompt,
                            'scene': p.scene, 'platforms': p.platforms, 'enabled': p.enabled,
                            'deep_mode': p.deep_mode, 'web_search': p.web_search,
                            'source': scope, 'external_id': p.record_id, 'entity_ids': p.entity_ids, 'code': p.code})
                        saved_ids.append(qid)
                    with self.store.connect() as conn:
                        old = conn.execute('SELECT id FROM questions WHERE source=?', (scope,)).fetchall()
                        for row in old:
                            if row['id'] not in saved_ids:
                                conn.execute('UPDATE questions SET enabled=0 WHERE id=?', (row['id'],))
                    self.set_state('catalog', {'status': 'ready', 'updated_at': now(), 'unmapped_questions': unknown})
            except Exception as exc:
                message = safe_error(exc)
                self.set_state('catalog', {'status': 'error', 'error': message, 'updated_at': now()})
                raise ValueError(message) from exc
        return self.capabilities()

    def _select(self, payload):
        brands = payload.get('brand_ids') or list(BRAND_NAMES)
        if any(b not in BRAND_NAMES for b in brands):
            raise ValueError('未知品牌范围')
        platforms = payload.get('platforms') or []
        if not platforms or len(platforms) != len(set(platforms)) or any(p not in SUPPORTED_PLATFORMS for p in platforms):
            raise ValueError('请选择真实支持且不重复的平台')
        if payload.get('mode', 'web') not in ('web', 'api', 'mixed'):
            raise ValueError('未知采集模式')
        scene = payload.get('scene')
        questions = [q for q in self.store.list('questions', include_mock=self.demo) if q['enabled'] and q['brand_id'] in brands
                     and (not scene or q.get('scene') == scene)]
        return [(q, p) for q in questions for p in platforms if p in q['platforms']]

    def _api_available(self, settings, platform):
        key = {'DeepSeek': settings.deepseek_api_key, '豆包': settings.doubao_api_key, 'Kimi': settings.kimi_api_key}.get(platform, '')
        return settings.is_key_configured(key)

    def _web_available(self, platforms):
        import requests
        from playwright.sync_api import sync_playwright

        from scripts.browser import CDP_URL, attach_playwright
        classes = self._web_classes()
        output = {}
        try:
            response = requests.get(CDP_URL + '/json/version', timeout=2, proxies={'http': None, 'https': None})
            response.raise_for_status()
            with ExecutionLock(self.lock_path):  # noqa: SIM117 - browser and execution lifetimes are explicit
                with sync_playwright() as pw:
                    browser = attach_playwright(pw, timeout=5000)
                    if not browser.contexts:
                        raise ValueError('Chrome 没有可用的自动化上下文')
                    for platform in platforms:
                        page = browser.contexts[0].new_page()
                        try:
                            collector = classes[platform]()
                            page.goto(collector.home_url, wait_until='domcontentloaded', timeout=15000)
                            page.locator(collector.COMPOSER).first.wait_for(state='visible', timeout=8000)
                            if _login_button_visible(page):
                                raise ValueError('需要在专用 Chrome 登录后重试')
                            output[platform] = {'available': True, 'reason': ''}
                        except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
                            output[platform] = {'available': False, 'reason': '未确认登录或页面不可用：' + safe_error(exc)}
                        finally:
                            page.close()
        except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
            for p in platforms:
                output[p] = {'available': False, 'reason': '专用 Chrome 不可用：' + safe_error(exc)}
        return output

    @staticmethod
    def _web_classes():
        from collectors.deepseek_web import DeepSeekWebCollector
        from collectors.doubao_web import DoubaoWebCollector
        from collectors.ernie_web import ErnieWebCollector
        from collectors.kimi_web import KimiWebCollector
        from collectors.qianwen_web import QianwenWebCollector
        from collectors.yuanbao_web import YuanbaoWebCollector
        return dict(zip(SUPPORTED_PLATFORMS, (DeepSeekWebCollector, DoubaoWebCollector, KimiWebCollector,
                                             YuanbaoWebCollector, QianwenWebCollector, ErnieWebCollector)))

    def preflight(self, payload):
        errors, warnings, selected, sync_targets = [], [], [], []
        try:
            jobs = self._select(payload)
        except ValueError as exc:
            return {'ok': False, 'question_count': 0, 'planned': 0, 'errors': [str(exc)], 'warnings': [], 'platforms': []}
        if not jobs:
            errors.append('问题库没有匹配的启用问题；请先刷新问题库，再核对品牌、场景及问题的目标平台')
        mode = payload.get('mode', 'web')
        platforms = list(dict.fromkeys(p for _, p in jobs))
        planned_by_platform = {p: sum(job_platform == p for _, job_platform in jobs) for p in platforms}
        for p in payload.get('platforms', []):
            if p not in platforms:
                warnings.append(f'{p} 没有匹配问题，不会创建作业')
        if self.demo:
            for p in platforms:
                available = mode != 'api' or p in API_PLATFORMS
                selected.append({'name': p, 'available': available, 'channel': 'api' if mode == 'api' else 'web', 'planned': planned_by_platform[p], 'reason': '' if available else '该平台没有API采集器'})
                if not available:
                    errors.append(f'{p} 不支持 API 采集')
            warnings.append('当前为隔离演示模式：只调用模拟采集器，不连接真实账号或表格')
        else:
            try:
                if self._sync_requested(payload):
                    settings, backend, _ = self._sync_backend()
                    sync_targets = [name for key, name in (('feishu', '飞书'), ('wecom', '企微'))
                                    if getattr(backend, 'use_' + key, False)]
                else:
                    from config.settings import get_settings
                    settings = get_settings()
                web = self._web_available(platforms) if mode != 'api' else {}
                for p in platforms:
                    api = p in API_PLATFORMS and self._api_available(settings, p)
                    web_ok = web.get(p, {}).get('available', False)
                    channel = 'api' if mode == 'api' or (mode == 'mixed' and not web_ok and api) else 'web'
                    available = api if channel == 'api' else web_ok
                    reason = '' if available else (f'{p} 未配置可用API密钥或不支持API' if channel == 'api' else web.get(p, {}).get('reason', '网页不可用'))
                    selected.append({'name': p, 'available': available, 'channel': channel, 'planned': planned_by_platform[p], 'reason': reason})
                    if not available:
                        errors.append(reason)
                    if mode == 'mixed' and channel == 'api':
                        warnings.append(f'{p} 本次将使用 API，结果与网页口径分开记录')
            except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
                errors.append(safe_error(exc))
        return {'ok': not errors, 'question_count': len({question['id'] for question, _ in jobs}),
                'planned': len(jobs), 'planned_by_platform': planned_by_platform,
                'errors': errors, 'warnings': warnings, 'platforms': selected, 'sync_targets': sync_targets}

    def create_batch(self, payload):
        key = payload.get('idempotency_key')
        with self.store.connect() as conn:
            if key:
                old = conn.execute('SELECT * FROM batches WHERE idempotency_key=?', (key,)).fetchone()
                if old:
                    return self.store.decode(old)
            if conn.execute("SELECT 1 FROM batches WHERE status IN ('queued','running')").fetchone():
                raise ValueError('已有批次等待执行或运行中，请勿重复启动')
        check = self.preflight(payload)
        if not check['ok']:
            raise ValueError('；'.join(check['errors']))
        channels = {p['name']: p['channel'] for p in check['platforms']}
        jobs = self._select(payload)
        try:
            with self.store.connect() as conn:
                batch = self.store.insert('batches', {'id': new_id('batch_'), 'status': 'queued', 'planned': len(jobs),
                    'created_at': now(), 'brand_ids': sorted({q['brand_id'] for q, _ in jobs}),
                    'platforms': payload['platforms'], 'scene': payload.get('scene'), 'mode': payload.get('mode', 'web'),
                    'is_mock': self.demo, 'idempotency_key': key,
                    'sync_remote': self._sync_requested(payload) and not self.demo,
                    'sync_targets': check.get('sync_targets', []),
                    'sync_status': 'not_applicable' if self.demo else 'pending' if self._sync_requested(payload) else 'not_requested'}, conn)
                for q, p in jobs:
                    self.store.insert('jobs', {'id': new_id('job_'), 'batch_id': batch['id'], 'brand_id': q['brand_id'],
                        'question_id': q['id'], 'question_version': q['version'], 'question': q['prompt'], 'platform': p,
                        'channel': channels[p], 'created_at': now(), 'prompt_snapshot': q}, conn)
                return batch
        except sqlite3.IntegrityError as exc:
            raise ValueError('已有活动批次或重复请求，请刷新批次列表') from exc

    def interrupt(self, batch_id):
        batch = self.store.get('batches', batch_id)
        if not batch:
            raise ValueError('批次不存在')
        if batch['status'] in ('queued', 'running'):
            with self.store.connect() as conn:
                conn.execute('UPDATE batches SET interrupt_requested=1 WHERE id=?', (batch_id,))
                if batch['status'] == 'queued':
                    conn.execute("UPDATE batches SET status='interrupted',finished_at=? WHERE id=?", (now(), batch_id))
                    conn.execute("UPDATE jobs SET status='interrupted',error='用户中断',finished_at=? WHERE batch_id=? AND status='queued'", (now(), batch_id))
        return self.store.get('batches', batch_id)

    def retry_batch(self, batch_id, idempotency_key):
        """Explicitly retry failed captures, never an ambiguous remote write."""
        if not idempotency_key:
            raise ValueError('重试请求缺少幂等标识')
        with self.store.connect() as conn:
            previous = conn.execute('SELECT * FROM batches WHERE idempotency_key=?', (idempotency_key,)).fetchone()
            if previous:
                return self.store.decode(previous)
        original = self.store.get('batches', batch_id)
        if not original or bool(original['is_mock']) != self.demo:
            raise ValueError('没有可重试的本工作空间批次')
        if original['status'] not in ('failed', 'partial', 'interrupted'):
            raise ValueError('仅失败、部分完成或中断批次可重试')
        jobs = [j for j in self.store.list('jobs', batch_id=batch_id) if j['status'] in ('failed', 'partial', 'interrupted')]
        eligible, ambiguous = [], []
        for job in jobs:
            observation = self.store.get('observations', job['observation_id']) if job.get('observation_id') else None
            if observation and observation['status'] == 'completed' and observation['sync_status'] in ('failed', 'partial'):
                ambiguous.append(job['id'])
                continue
            question = self.store.get('questions', job['question_id'])
            if not question or question['version'] != job['question_version']:
                raise ValueError('问题已修改，请按新问题版本重新发起监测，不能复用旧重试')
            eligible.append(job)
        if not eligible:
            raise ValueError('仅有远端同步状态不明确的作业；请先核对远端记录，避免重复写入' if ambiguous else '没有可安全重试的采集作业')
        if not self.demo:
            settings, _, _ = self._sync_backend()
            web_platforms = sorted({j['platform'] for j in eligible if j['channel'] == 'web'})
            availability = self._web_available(web_platforms) if web_platforms else {}
            for job in eligible:
                if job['channel'] == 'api' and not self._api_available(settings, job['platform']):
                    raise ValueError(job['platform'] + ' API配置不可用，请先修复后重试')
                if job['channel'] == 'web' and not availability.get(job['platform'], {}).get('available'):
                    raise ValueError(job['platform'] + ' ' + availability.get(job['platform'], {}).get('reason', '网页不可用'))
        try:
            with self.store.connect() as conn:
                batch = self.store.insert('batches', {'id': new_id('batch_'), 'planned': len(eligible),
                    'created_at': now(), 'brand_ids': sorted({j['brand_id'] for j in eligible}),
                    'platforms': sorted({j['platform'] for j in eligible}), 'scene': original['scene'], 'mode': original['mode'],
                    'is_mock': self.demo, 'idempotency_key': idempotency_key, 'parent_batch_id': batch_id,
                    'skipped_ambiguous_sync_jobs': ambiguous, 'sync_remote': bool(original.get('sync_remote', False)) and not self.demo,
                    'sync_targets': original.get('sync_targets', []),
                    'sync_status': 'not_applicable' if self.demo else 'pending' if original.get('sync_remote', False) else 'not_requested'}, conn)
                for job in eligible:
                    self.store.insert('jobs', {'id': new_id('job_'), 'batch_id': batch['id'], 'brand_id': job['brand_id'],
                        'question_id': job['question_id'], 'question_version': job['question_version'], 'question': job['question'],
                        'platform': job['platform'], 'channel': job['channel'], 'created_at': now(), 'attempts': job['attempts'],
                        'prompt_snapshot': job.get('prompt_snapshot'), 'retry_of_job_id': job['id']}, conn)
                return batch
        except sqlite3.IntegrityError as exc:
            raise ValueError('已有活动批次或重复重试请求，请刷新状态') from exc

    def retry_sync(self, observation_id):
        """Idempotently re-send a saved observation without invoking a collector."""
        if self.demo:
            raise ValueError('演示样本不支持远端补同步')
        with ExecutionLock(self.lock_path):
            observation = self.store.get('observations', observation_id)
            if not observation or observation.get('is_mock'):
                raise ValueError('未找到正式监测记录')
            if observation.get('sync_status') not in ('failed', 'partial'):
                raise ValueError('仅同步失败或部分成功的正式记录可补同步')
            job = self.store.get('jobs', observation.get('job_id')) if observation.get('job_id') else None
            if not job:
                raise ValueError('监测记录缺少原始采集任务，无法安全补同步')
            snapshot = job.get('prompt_snapshot') or self.store.get('questions', job['question_id']) or {}
            prompt = PromptRecord(record_id=snapshot.get('external_id') or snapshot.get('id') or job['question_id'],
                prompt=job['question'], brand=BRAND_NAMES[observation['brand_id']], scene=snapshot.get('scene', ''),
                platforms=[observation['platform']], enabled=True, deep_mode=observation.get('deep_mode', False),
                web_search=observation.get('web_search', True), code=snapshot.get('code', ''),
                entity_ids=snapshot.get('entity_ids', []))
            settings, backend, schema = self._sync_backend()
            if hasattr(backend, 'register_prompt'):
                backend.register_prompt(prompt.record_id, prompt.code, prompt.brand, prompt.entity_ids)
            raw_answer = observation.get('raw_capture') or observation.get('answer') or ''
            result = CollectResult(observation['platform'], observation.get('model') or '', raw_answer,
                                   bool(observation.get('deep_mode')), bool(observation.get('web_search')),
                                   body_answer=observation.get('answer') or raw_answer)
            record_code = observation.get('sync_record_code') or 'GEO-' + hashlib.sha256(('workbench:' + observation_id).encode()).hexdigest()[:24]
            from core.evaluator import extract_sources
            sources = extract_sources(raw_answer)
            source_codes = observation.get('sync_source_codes') or [
                'SRC-' + hashlib.sha256(f'{observation_id}:{index}:{source.url}'.encode()).hexdigest()[:24]
                for index, source in enumerate(sources)]
            result.sync_record_code, result.sync_source_codes, result.sync_retry_existing = record_code, source_codes, True
            with self.store.connect() as conn:
                conn.execute('UPDATE observations SET sync_status=? WHERE id=?', ('pending', observation_id))
                self.store.insert('sync_attempts', {'observation_id': observation_id, 'target': 'wecom',
                    'status': 'pending', 'error': None, 'created_at': now()}, conn)
                conn.execute('UPDATE observations SET extra=json_set(extra,\'$.sync_record_code\',?,\'$.sync_source_codes\',?) WHERE id=?',
                             (record_code, dumps(source_codes), observation_id))
            try:
                class SavedCollector:
                    def collect(self, *_args, **_kwargs):
                        return result
                pipeline = GeoMonitorPipeline(settings, backend, {observation['platform']: SavedCollector()},
                    Console(file=StringIO()), dry_run=False, schema=schema)
                outcome = pipeline.process_job(prompt, observation['platform'])
                report = backend.sync_report()
                sync_status = 'synced' if outcome.status == 'success' and report.get('status') == 'synced' else report.get('status', 'failed')
                error = '' if sync_status == 'synced' else '；'.join(safe_error(item.get('error', '同步失败')) for item in report.get('errors', [])) or outcome.message
            except Exception as exc:  # noqa: BLE001 - preserve the observation and make retry failure visible
                report = backend.sync_report() if hasattr(backend, 'sync_report') else {}
                sync_status = report.get('status') if report.get('status') in ('partial', 'failed') else 'failed'
                error = safe_error(exc)
            with self.store.connect() as conn:
                conn.execute('UPDATE observations SET sync_status=?,sync_error=? WHERE id=?', (sync_status, error or None, observation_id))
                conn.execute('UPDATE sync_attempts SET status=?,error=? WHERE observation_id=? AND target=? AND status=?',
                             (sync_status, error or None, observation_id, 'wecom', 'pending'))
                if observation.get('batch_id'):
                    statuses = [r[0] for r in conn.execute('SELECT sync_status FROM observations WHERE batch_id=?', (observation['batch_id'],))]
                    batch_status = 'synced' if statuses and all(value == 'synced' for value in statuses) else (
                        'partial' if 'synced' in statuses or 'partial' in statuses else 'failed')
                    conn.execute('UPDATE batches SET sync_status=? WHERE id=?', (batch_status, observation['batch_id']))
            return self.store.get('observations', observation_id)

    def recover(self):
        with self.store.connect() as conn:
            ids = [r['id'] for r in conn.execute("SELECT id FROM batches WHERE status='running'")]
            for bid in ids:
                conn.execute("UPDATE batches SET status='interrupted',error='执行进程中断；未自动重放真实采集',finished_at=? WHERE id=?", (now(), bid))
                conn.execute("UPDATE jobs SET status='interrupted',error='执行进程中断',finished_at=? WHERE batch_id=? AND status IN ('running','queued')", (now(), bid))
            conn.execute("UPDATE observations SET sync_status='failed',sync_error='执行进程中断；远端状态待幂等核验' WHERE sync_status='pending' AND is_mock=0")
            conn.execute("UPDATE sync_attempts SET status='failed',error='执行进程中断；远端状态待幂等核验' WHERE status='pending'")

    def _collector(self, platform, channel, settings):
        if self.demo:
            from collectors.mock import MockCollector
            return MockCollector('', 'mock-v1')
        if channel == 'web':
            return self._web_classes()[platform]()
        if platform == 'DeepSeek':
            from collectors.deepseek import DeepSeekCollector
            return DeepSeekCollector(settings.deepseek_api_key, settings.deepseek_model, settings.llm_timeout_seconds)
        if platform == '豆包':
            from collectors.doubao import DoubaoCollector
            return DoubaoCollector(settings.doubao_api_key, settings.doubao_model, settings.doubao_base_url, settings.llm_timeout_seconds)
        from collectors.kimi import KimiCollector
        return KimiCollector(settings.kimi_api_key, settings.kimi_model, settings.kimi_base_url, settings.llm_timeout_seconds)

    def _run_job(self, batch, job, settings, backend, schema):
        from core.evaluator import (
            answer_body,
            evaluate_brand_exposure,
            evaluate_entity_qc,
            evaluate_score,
            extract_sources,
        )
        q = job.get('prompt_snapshot') or self.store.get('questions', job['question_id'])
        prompt = PromptRecord(record_id=q.get('external_id') or q['id'], prompt=job['question'],
            brand=BRAND_NAMES[job['brand_id']], scene=q.get('scene', ''), platforms=[job['platform']], enabled=True,
            deep_mode=q.get('deep_mode', False), web_search=q.get('web_search', True),
            code=q.get('code', ''), entity_ids=q.get('entity_ids', []))
        source_assets = self.store.list('assets', job['brand_id'])
        if backend and hasattr(backend, 'register_prompt'):
            backend.register_prompt(prompt.record_id, prompt.code, prompt.brand, prompt.entity_ids)
        saved = []
        def capture(_prompt, platform, result: CollectResult):
            body = result.body_answer if getattr(result, 'body_answer', None) is not None else answer_body(result.answer)
            status = getattr(result, 'capture_status', 'completed') if body.strip() else 'failed'
            exposure = evaluate_brand_exposure(body, prompt.brand).value
            qc = evaluate_entity_qc(body, prompt.brand).value
            structured = getattr(result, 'sources', [])
            evidence = [{'url': s.url, 'title': s.title, 'kind': s.kind, 'verification_status': 'unverified',
                         'source_ownership': source_ownership_for_url(s.url, source_assets)} for s in structured]
            if not evidence:
                evidence = [{'url': s.url, 'title': s.title, 'quote': s.quote, 'kind': getattr(s, 'kind', 'unknown'),
                             'verification_status': 'unverified', 'source_ownership': source_ownership_for_url(s.url, source_assets),
                             'domain_heuristic': s.quality} for s in extract_sources(result.answer)]
            observation_id = new_id('obs_')
            parsed_sources = extract_sources(result.answer)
            record_code = 'GEO-' + hashlib.sha256(('workbench:' + observation_id).encode()).hexdigest()[:24]
            source_codes = ['SRC-' + hashlib.sha256(f'{observation_id}:{index}:{source.url}'.encode()).hexdigest()[:24]
                            for index, source in enumerate(parsed_sources)]
            result.sync_record_code = record_code
            result.sync_source_codes = source_codes
            record = self.store.save_observation({'id': observation_id, 'brand_id': job['brand_id'], 'batch_id': batch['id'],
                'job_id': job['id'], 'question_id': job['question_id'], 'question_version': job['question_version'],
                'question': job['question'], 'platform': platform, 'answer': body, 'status': status,
                'channel': job['channel'], 'score': evaluate_score(exposure, qc, len(evidence)), 'exposure': exposure,
                'entity_qc': qc, 'collected_at': now(), 'is_mock': self.demo, 'sync_status': 'not_applicable' if self.demo else 'pending',
                'error': getattr(result, 'capture_error', ''), 'raw_capture': result.answer, 'model': result.model,
                'deep_mode': q.get('deep_mode'), 'web_search': q.get('web_search'),
                'requested_deep_mode': getattr(result, 'requested_deep_mode', q.get('deep_mode')),
                'requested_web_search': getattr(result, 'requested_web_search', q.get('web_search')),
                'effective_deep_mode': getattr(result, 'effective_deep_mode', None),
                'effective_web_search': getattr(result, 'effective_web_search', None),
                'capture_settings': {'channel': job['channel'], 'model': result.model,
                    'requested_deep_mode': q.get('deep_mode'), 'requested_web_search': q.get('web_search'),
                    'effective_deep_mode': getattr(result, 'effective_deep_mode', None),
                    'effective_web_search': getattr(result, 'effective_web_search', None)},
                'conversation_url': result.conversation_url,
                'sync_record_code': record_code, 'sync_source_codes': source_codes,
                'raw_hash': hashlib.sha256(result.answer.encode()).hexdigest()}, evidence)
            saved.append(record['id'])
            with self.store.connect() as conn:
                conn.execute('UPDATE jobs SET observation_id=? WHERE id=?', (record['id'], job['id']))
        try:
            collector = self._collector(job['platform'], job['channel'], settings)
            sync_requested = bool(batch.get('sync_remote')) and not self.demo
            pipeline = GeoMonitorPipeline(settings, backend, {job['platform']: collector}, Console(file=StringIO()),
                dry_run=not sync_requested, schema=schema, capture_observer=capture)
            result = pipeline.process_job(prompt, job['platform'])
            status = 'completed' if result.status in ('success', 'dry-run') else result.status
            report = backend.sync_report() if sync_requested and backend and hasattr(backend, 'sync_report') else None
            sync_status = 'not_applicable' if self.demo else 'not_requested' if not sync_requested else ('synced' if not report else report['status'])
            if report and report['status'] == 'not_requested' and getattr(backend, 'use_feishu', False):
                sync_status = 'synced'
            if not self.demo and result.status in ('partial', 'failed'):
                sync_status = 'not_attempted'
            # A partial remote output means the overall job is partial too.
            if sync_status in ('partial', 'failed') and status == 'completed':
                status = 'partial'
            sync_error = '；'.join(safe_error(e.get('error', '同步失败')) for e in report.get('errors', [])) if report else ''
            error = result.message or sync_error
            self._finish_job(job, saved, status, error, sync_status, report, backend)
        except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
            message = safe_error(exc)
            if not saved:
                record = self.store.save_observation({'id': new_id('obs_'), 'brand_id': job['brand_id'], 'batch_id': batch['id'],
                    'job_id': job['id'], 'question_id': job['question_id'], 'question_version': job['question_version'],
                    'question': job['question'], 'platform': job['platform'], 'answer': '', 'status': 'failed',
                    'channel': job['channel'], 'error': message, 'is_mock': self.demo,
                    'sync_status': 'not_applicable' if self.demo else 'not_attempted', 'collected_at': now()})
                saved.append(record['id'])
            report = backend.sync_report() if backend and hasattr(backend, 'sync_report') else None
            attempted = bool(saved and self.store.get('observations', saved[0])['status'] == 'completed')
            reported_status = report.get('status') if report else None
            sync_status = 'not_applicable' if self.demo else 'not_requested' if not batch.get('sync_remote') else (
                reported_status if reported_status in ('partial', 'failed') else 'failed' if attempted else 'not_attempted')
            self._finish_job(job, saved, 'failed', message, sync_status, report, backend)

    def _finish_job(self, job, saved, status, error, sync_status, report, backend=None):
        if status not in ('completed', 'partial', 'failed', 'interrupted'):
            status = 'failed'
        with self.store.connect() as conn:
            conn.execute('UPDATE jobs SET status=?,error=?,finished_at=?,observation_id=? WHERE id=?',
                         (status, error or None, now(), saved[0] if saved else None, job['id']))
            for oid in saved:
                sync_error = dumps(report) if report else (error if sync_status in ('failed', 'partial') else None)
                conn.execute('UPDATE observations SET sync_status=?,sync_error=? WHERE id=?',
                             (sync_status, sync_error, oid))
                if not self.demo and sync_status not in ('not_attempted', 'not_requested'):
                    targets = report.get('stats', {}) if report else {}
                    for target in ('feishu', 'wecom'):
                        if not getattr(backend, 'use_' + target, False):
                            continue
                        relevant = {k: v for k, v in targets.items() if target in k}
                        target_status = sync_status
                        if target == 'wecom' and report:
                            target_status = report.get('status') if report.get('status') in ('synced', 'partial', 'failed') else (
                                'synced' if any(relevant.values()) else 'not_attempted')
                        if target == 'feishu' and sync_status == 'partial':
                            target_status = 'synced'
                        # Keep the complete per-job report, never imply atomic dual writes.
                        self.store.insert('sync_attempts', {'observation_id': oid, 'target': target,
                            'status': target_status, 'error': dumps({'stats': relevant, 'report': report}), 'created_at': now()}, conn)

    def run_next(self):
        with ExecutionLock(self.lock_path):
            with self.store.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                row = conn.execute("SELECT * FROM batches WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
                if row is None:
                    return False
                batch = self.store.decode(row)
                conn.execute("UPDATE batches SET status='running',started_at=? WHERE id=?", (now(), batch['id']))
            try:
                if self.demo:
                    settings = type('DemoSettings', (), {'feishu_record_table_id': '', 'feishu_source_table_id': ''})()
                    backend, schema = None, None
                elif batch.get('sync_remote'):
                    settings, backend, schema = self._sync_backend()
                else:
                    from config.settings import get_settings
                    from core.schema import TableSchema
                    settings, backend, schema = get_settings(), None, TableSchema()
                jobs = self.store.list('jobs', include_mock=True, batch_id=batch['id'])
                for job in jobs:
                    if self.store.get('batches', batch['id'])['interrupt_requested']:
                        break
                    with self.store.connect() as conn:
                        conn.execute("UPDATE jobs SET status='running',started_at=?,attempts=attempts+1 WHERE id=?", (now(), job['id']))
                        conn.execute('UPDATE batches SET current_platform=? WHERE id=?', (job['platform'], batch['id']))
                    # A separate backend per job keeps sync outcomes local to that observation.
                    if not self.demo and batch.get('sync_remote'):
                        settings, backend, schema = self._sync_backend()
                    self._run_job(batch, job, settings, backend, schema)
                    self._update_progress(batch['id'])
                self._update_progress(batch['id'], finish=True)
                try:
                    from workbench.diagnostics import run_diagnostics
                    run_diagnostics(self.store, include_mock=self.demo)
                except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
                    self.set_state('diagnostic_error', safe_error(exc))
            except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
                with self.store.connect() as conn:
                    conn.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE batch_id=? AND status IN ('queued','running')", (safe_error(exc), now(), batch['id']))
                    conn.execute('UPDATE batches SET error=? WHERE id=?', (safe_error(exc), batch['id']))
                self._update_progress(batch['id'], finish=True)
            return True

    def _update_progress(self, batch_id, finish=False):
        with self.store.connect() as conn:
            rows = conn.execute('SELECT status,error FROM jobs WHERE batch_id=?', (batch_id,)).fetchall()
            completed = sum(r['status'] == 'completed' for r in rows)
            partial = sum(r['status'] == 'partial' for r in rows)
            failed = sum(r['status'] in ('failed', 'partial') for r in rows)
            conn.execute('UPDATE batches SET completed=?,failed=? WHERE id=?', (completed, failed, batch_id))
            if finish:
                interrupted = conn.execute('SELECT interrupt_requested FROM batches WHERE id=?', (batch_id,)).fetchone()[0]
                status = 'interrupted' if interrupted else ('completed' if completed == len(rows) else 'partial' if completed or partial else 'failed')
                errors = list(dict.fromkeys(r['error'] for r in rows if r['error']))
                conn.execute('UPDATE batches SET status=?,error=?,finished_at=?,current_platform=NULL WHERE id=?', (status, '；'.join(errors) or None, now(), batch_id))
                if interrupted:
                    conn.execute("UPDATE jobs SET status='interrupted',error='用户中断，未执行',finished_at=? WHERE batch_id=? AND status='queued'", (now(), batch_id))
                syncs = [r[0] for r in conn.execute('SELECT sync_status FROM observations WHERE batch_id=?', (batch_id,))]
                batch = conn.execute('SELECT extra FROM batches WHERE id=?', (batch_id,)).fetchone()
                requested = bool(json.loads(batch['extra']).get('sync_remote')) if batch else False
                if self.demo:
                    sync = 'not_applicable'
                elif not requested:
                    sync = 'not_requested'
                elif syncs and all(s == 'synced' for s in syncs):
                    sync = 'synced'
                elif 'synced' in syncs or 'partial' in syncs:
                    sync = 'partial'
                elif 'failed' in syncs:
                    sync = 'failed'
                else:
                    sync = 'not_attempted'
                conn.execute('UPDATE batches SET sync_status=? WHERE id=?', (sync, batch_id))

    def worker_loop(self, stop_event):
        # Only the process holding worker.lock is allowed to recover stale runs.
        with ExecutionLock(self.store.path.parent / 'worker.lock'):
            heartbeat_stop = threading.Event()
            def heartbeat():
                while not heartbeat_stop.is_set():
                    self.set_state('heartbeat', time.time())
                    heartbeat_stop.wait(2)
            thread = threading.Thread(target=heartbeat, daemon=True)
            thread.start()
            try:
                recovered = False
                while not stop_event.is_set():
                    try:
                        if not recovered:
                            with ExecutionLock(self.lock_path):
                                self.recover()
                            recovered = True
                        worked = self.run_next()
                    except ExecutionBusy:
                        worked = False
                    except (OSError, sqlite3.Error) as exc:
                        self.set_state('worker_error', safe_error(exc))
                        worked = False
                    if not worked:
                        stop_event.wait(1)
            finally:
                heartbeat_stop.set()
                thread.join(timeout=3)
                self.set_state('heartbeat', 0)
