from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from collectors.base import CollectResult
from core.pipeline import GeoMonitorPipeline, PromptRecord
from workbench.store import Store, now
from db_fixture import make_store


def test_source_ownership_matches_registered_content_url_without_claiming_whole_platform():
    from workbench.runtime import source_ownership_for_url

    assets = [{'source_ownership': 'owned', 'url': 'https://www.douyin.com/video/123'}]

    assert source_ownership_for_url('https://www.douyin.com/video/123?from=share', assets) == 'owned'
    assert source_ownership_for_url('https://www.douyin.com/video/456', assets) == 'unknown'


def test_runtime_capture_marks_only_the_registered_owned_source(tmp_path, monkeypatch):
    from collectors.base import CollectResult
    from workbench.runtime import Runtime

    store = make_store(tmp_path / 'local.db')
    question = seed_question(store)
    store.insert('assets', {'brand_id': 'hongdetang', 'title': '弘德堂抖音视频',
        'url': 'https://www.douyin.com/video/123', 'kind': 'article', 'source_ownership': 'owned', 'updated_at': now()})
    batch = store.insert('batches', {'id': 'batch-owned-source', 'created_at': now(), 'planned': 1,
        'brand_ids': ['hongdetang'], 'platforms': ['DeepSeek'], 'mode': 'web', 'sync_remote': False,
        'is_mock': False, 'sync_status': 'not_requested'})
    job = store.insert('jobs', {'id': 'job-owned-source', 'batch_id': batch['id'], 'brand_id': 'hongdetang',
        'question_id': question['id'], 'question_version': question['version'], 'question': question['prompt'],
        'platform': 'DeepSeek', 'channel': 'web', 'created_at': now(), 'prompt_snapshot': question})

    class Pipeline:
        def __init__(self, *args, capture_observer, **kwargs):
            self.capture_observer = capture_observer

        def process_job(self, prompt, platform):
            sources = [
                SimpleNamespace(url='https://www.douyin.com/video/123?share=1', title='自有视频', kind='candidate', quote='自有片段'),
                SimpleNamespace(url='https://www.douyin.com/video/456', title='其他视频', kind='candidate', quote='其他片段'),
            ]
            result = CollectResult(platform, 'test-model', '弘德堂视频回答', False, sources=sources,
                                   body_answer='弘德堂视频回答')
            self.capture_observer(prompt, platform, result)
            return SimpleNamespace(status='success', message='')

    import workbench.runtime as runtime_module
    monkeypatch.setattr(runtime_module, 'GeoMonitorPipeline', Pipeline)
    runtime = Runtime(store, lock_path=tmp_path / 'runtime.lock')
    monkeypatch.setattr(runtime, '_collector', lambda *_args: object())

    runtime._run_job(batch, job, SimpleNamespace(), None, None)

    evidence = store.list('evidence', 'hongdetang')
    assert len(evidence) == 2, [(item.get('error'), item.get('answer'), item.get('status')) for item in store.list('observations', include_mock=True)]
    ownership = {item['url']: item['source_ownership'] for item in evidence}
    assert ownership['https://www.douyin.com/video/123?share=1'] == 'owned'
    assert ownership['https://www.douyin.com/video/456'] == 'unknown'


def test_pipeline_saves_capture_before_remote_failure():
    saved = []
    class Collector:
        def collect(self, *args, **kwargs):
            return CollectResult('DeepSeek', 'test', '完整回答', False)
    class Backend:
        def link_field(self, ids):
            return ids
        def create_record(self, *args):
            assert saved == ['完整回答']
            raise RuntimeError('remote unavailable')
    pipeline = GeoMonitorPipeline(
        SimpleNamespace(feishu_record_table_id='r'), Backend(), {'DeepSeek': Collector()},
        console=Console(file=StringIO()),
        capture_observer=lambda prompt, platform, result: saved.append(result.answer),
    )
    with pytest.raises(RuntimeError, match='remote unavailable'):
        pipeline.process_job(PromptRecord('q', '问题', brand='弘德堂'), 'DeepSeek')
    assert saved == ['完整回答']


def test_execution_lock_excludes_other_handle(tmp_path):
    from core.execution_lock import ExecutionBusy, ExecutionLock
    with ExecutionLock(tmp_path / 'run.lock'), pytest.raises(ExecutionBusy), ExecutionLock(tmp_path / 'run.lock'):
        pytest.fail('second runner entered')
    with ExecutionLock(tmp_path / 'run.lock'):
        pass


def seed_question(store, **overrides):
    return store.upsert_question({
        'id': 'q1', 'brand_id': 'hongdetang', 'prompt': '介绍弘德堂',
        'scene': '品牌认知', 'platforms': ['DeepSeek'], 'enabled': True,
        **overrides,
    })


def test_create_batch_is_durable_and_does_not_collect(tmp_path):
    from workbench.runtime import Runtime
    store = make_store(tmp_path / 'local.db')
    seed_question(store)
    runtime = Runtime(store, demo=True)
    payload = {'brand_ids': ['hongdetang'], 'platforms': ['DeepSeek'], 'mode': 'web', 'idempotency_key': 'click-1'}
    batch = runtime.create_batch(payload)
    assert batch['status'] == 'queued'
    assert store.list('observations', include_mock=True) == []
    assert runtime.create_batch(payload)['id'] == batch['id']
    with pytest.raises(ValueError):
        runtime.create_batch({**payload, 'idempotency_key': 'click-2'})


def test_demo_execution_is_excluded_from_business_metrics(tmp_path):
    from workbench.runtime import Runtime
    store = make_store(tmp_path / 'local.db')
    seed_question(store)
    runtime = Runtime(store, demo=True)
    batch = runtime.create_batch({'brand_ids': ['hongdetang'], 'platforms': ['DeepSeek'], 'mode': 'web', 'idempotency_key': 'demo'})
    assert runtime.run_next() is True
    result = store.get('batches', batch['id'])
    assert result['status'] == 'completed'
    assert result['completed'] == 1
    assert store.list('observations') == []
    assert store.list('observations', include_mock=True)[0]['sync_status'] == 'not_applicable'
    assert store.overview()['metrics']['valid_samples'] == 0


def test_restart_marks_running_jobs_interrupted_and_never_replays(tmp_path):
    from workbench.runtime import Runtime
    store = make_store(tmp_path / 'local.db')
    seed_question(store)
    runtime = Runtime(store, demo=True)
    batch = runtime.create_batch({'brand_ids': ['hongdetang'], 'platforms': ['DeepSeek'], 'mode': 'web'})
    with store.connect() as conn:
        conn.execute("UPDATE batches SET status='running' WHERE id=?", (batch['id'],))
        conn.execute("UPDATE jobs SET status='running' WHERE batch_id=?", (batch['id'],))
    runtime.recover()
    assert store.get('batches', batch['id'])['status'] == 'interrupted'
    assert runtime.run_next() is False


def test_api_only_rejects_platform_without_api_support(tmp_path):
    from workbench.runtime import Runtime
    store = make_store(tmp_path / 'local.db')
    seed_question(store, platforms=['元宝'])
    runtime = Runtime(store, demo=True)
    result = runtime.preflight({'brand_ids': ['hongdetang'], 'platforms': ['元宝'], 'mode': 'api'})
    assert result['ok'] is False
    assert result['errors']


def test_login_button_detection_uses_exact_names_without_regex_selector():
    from workbench.runtime import _login_button_visible

    calls = []

    class Locator:
        def __init__(self, visible):
            self.visible = visible
            self.first = self

        def count(self):
            return int(self.visible)

        def is_visible(self):
            return self.visible

    class Page:
        def get_by_role(self, role, *, name, exact):
            calls.append((role, name, exact))
            return Locator(name == '登录/注册')

    assert _login_button_visible(Page()) is True
    assert calls == [
        ('button', '登录', True),
        ('button', '立即登录', True),
        ('button', '登录/注册', True),
    ]


def test_formal_workspace_defaults_sync_on_and_demo_defaults_off(tmp_path):
    from workbench.models import MonitorRequest
    from workbench.runtime import Runtime
    store = make_store(tmp_path / 'local.db')
    formal = Runtime(store, demo=False, lock_path=tmp_path / 'formal.lock')
    demo = Runtime(store, demo=True, lock_path=tmp_path / 'demo.lock')
    assert MonitorRequest(brand_ids=['hongdetang'], platforms=['DeepSeek']).sync_remote is None
    assert formal._sync_requested({'sync_remote': None}) is True
    assert formal._sync_requested({'sync_remote': False}) is False
    assert demo._sync_requested({'sync_remote': None}) is False
    assert demo._sync_requested({'sync_remote': True}) is False


def test_workbench_sync_backend_forces_wecom_without_changing_cli_setting(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import config.settings
    import core.wecom_client
    import run
    from core.backend import BackendFacade
    from workbench.runtime import Runtime

    store = make_store(tmp_path / 'local.db')
    runtime = Runtime(store, lock_path=tmp_path / 'formal.lock')
    settings = SimpleNamespace(wecom_fields_file='config/wecom_fields.json', write_backend='feishu',
        feishu_app_id='', feishu_app_secret='', feishu_app_token='', feishu_max_retry=1)
    target = SimpleNamespace(supports_update=True, is_configured=lambda: True)
    backend = BackendFacade(None, wecom=target, backends={'wecom'})
    monkeypatch.setattr(config.settings, 'get_settings', lambda: settings)
    monkeypatch.setattr(core.wecom_client, 'load_field_map', lambda _path: {
        'sheet_by_role': {'PROMPT': 'p', 'RECORD': 'r', 'SOURCE': 's'}})
    calls = {}
    def build(_settings, _client, _console, **kwargs):
        calls.update(kwargs)
        return backend
    monkeypatch.setattr(run, 'build_backend', build)

    _, actual, schema = runtime._sync_backend()

    assert actual is backend
    assert calls['backend_override'] == 'wecom'
    assert calls['read_source_override'] == 'feishu'
    assert settings.write_backend == 'feishu'
    assert schema.record.link_prompt == '用户问题'
    assert schema.source.link_eval == 'AI GEO监测'
