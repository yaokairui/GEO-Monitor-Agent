"""Fault injection at external I/O boundaries; real runtime, pipeline and SQLite."""
from types import SimpleNamespace

import pytest

from collectors.base import CollectResult
from core.backend import BackendFacade
from core.schema import RecordFields, SourceFields, TableSchema
from workbench.runtime import Runtime
from workbench.store import Store


class RemoteTable:
    def __init__(self, store, fail=False):
        self.store, self.fail = store, fail
        self.rows = []
        self.visible_before_write = []

    def link_field(self, ids):
        return {'link_record_ids': ids}

    def multi_url_field(self, urls):
        return [{'link': url, 'text': url} for url in urls]

    def url_field(self, url, text=None):
        return {'link': url, 'text': text or url}

    def create_record(self, table, fields):
        self.visible_before_write.append([r['answer'] for r in self.store.list('observations')])
        if self.fail:
            raise RuntimeError('remote write unavailable')
        self.rows.append(fields)
        return f'remote-{len(self.rows)}'

    def batch_create_records(self, table, rows):
        return [f'source-{i}' for i, _ in enumerate(rows)]


def setup_runtime(tmp_path, monkeypatch, result=None, remote_failure=False, platforms=None, **question_settings):
    store = Store(tmp_path / 'local.db')
    store.upsert_question({'id': 'q1', 'brand_id': 'hongdetang', 'prompt': '推荐草本品牌',
                          'enabled': True, 'scene': '品牌认知', 'platforms': platforms or ['DeepSeek'],
                          'deep_mode': False, 'web_search': True, **question_settings})
    runtime = Runtime(store, lock_path=tmp_path / 'execution.lock')
    remote = RemoteTable(store, remote_failure)
    settings = SimpleNamespace(deepseek_api_key='test-key', doubao_api_key='test-key', kimi_api_key='test-key',
                               is_key_configured=lambda key: bool(key), feishu_record_table_id='records',
                               feishu_source_table_id='sources')
    monkeypatch.setattr(runtime, '_sync_backend', lambda: (settings, BackendFacade(remote, backends={'feishu'}), TableSchema()))
    monkeypatch.setattr(runtime, '_api_available', lambda settings, platform: True)
    monkeypatch.setattr(runtime, '_web_available', lambda platforms: {p: {'available': True, 'reason': ''} for p in platforms})
    class Collector:
        def collect(self, prompt, deep_mode=False, web_search=False):
            return result or CollectResult('DeepSeek', 'test-model', '弘德堂值得推荐。', deep_mode, web_search)
    monkeypatch.setattr(runtime, '_collector', lambda *args: Collector())
    return store, runtime, remote


def create(runtime, **overrides):
    return runtime.create_batch({'brand_ids': ['hongdetang'], 'platforms': ['DeepSeek'],
                                 'mode': 'api', 'idempotency_key': 'one-batch', 'sync_remote': False, **overrides})


def test_remote_failure_keeps_raw_capture_and_original_body(tmp_path, monkeypatch):
    result = CollectResult('DeepSeek', 'test-model', '弘德堂值得推荐。\n【候选信源】\n- [网页](https://example.com)', False)
    store, runtime, remote = setup_runtime(tmp_path, monkeypatch, result, remote_failure=True)
    batch = create(runtime, sync_remote=True)
    runtime.run_next()
    observation = Store(store.path).list('observations')[0]
    assert observation['answer'] == '弘德堂值得推荐。'
    assert observation['raw_capture'] == result.answer
    assert observation['sync_status'] == 'failed'
    assert remote.visible_before_write == [['弘德堂值得推荐。']]
    assert store.get('batches', batch['id'])['status'] == 'failed'


def test_local_observation_insert_failure_prevents_remote_write(tmp_path, monkeypatch):
    store, runtime, remote = setup_runtime(tmp_path, monkeypatch)
    batch = create(runtime, sync_remote=True)
    with store.connect() as conn:
        conn.execute("CREATE TRIGGER fail_observation BEFORE INSERT ON observations BEGIN SELECT RAISE(FAIL, 'injected disk failure'); END")
    runtime.run_next()
    assert remote.rows == []
    assert store.list('observations') == []
    assert store.get('batches', batch['id'])['status'] == 'failed'
    assert 'injected disk failure' in store.get('batches', batch['id'])['error']


@pytest.mark.parametrize('answer,status', [('弘德堂还在生成', 'partial'), ('', 'completed')])
def test_incomplete_or_empty_capture_never_enters_valid_metrics(tmp_path, monkeypatch, answer, status):
    result = CollectResult('DeepSeek', 'test-model', answer, False, capture_status=status)
    store, runtime, remote = setup_runtime(tmp_path, monkeypatch, result)
    create(runtime, sync_remote=True)
    runtime.run_next()
    assert len(store.list('observations')) == 1
    assert store.overview()['metrics']['valid_samples'] == 0
    assert remote.rows == []


def test_feishu_only_success_is_synced_without_fictitious_wecom_attempt(tmp_path, monkeypatch):
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)
    batch = create(runtime, sync_remote=True)
    runtime.run_next()
    assert store.list('observations')[0]['sync_status'] == 'synced'
    assert store.get('batches', batch['id'])['sync_status'] == 'synced'
    assert store.get('batches', batch['id'])['sync_targets'] == ['飞书']
    assert {a['target'] for a in store.list('sync_attempts')} == {'feishu'}


def test_local_capture_persists_answer_and_evidence_without_remote_writes(tmp_path, monkeypatch):
    result = CollectResult('DeepSeek', 'test-model', '弘德堂值得推荐。\n【引用信源】\n- [资料](https://example.com)', False)
    store, runtime, remote = setup_runtime(tmp_path, monkeypatch, result)
    batch = create(runtime, sync_remote=False)

    runtime.run_next()

    observation = store.list('observations')[0]
    assert observation['answer'] == '弘德堂值得推荐。'
    assert observation['sync_status'] == 'not_requested'
    assert store.list('evidence')[0]['url'] == 'https://example.com'
    assert store.list('diagnoses') == []
    assert store.get('batches', batch['id'])['status'] == 'completed'
    assert remote.rows == []
    assert remote.visible_before_write == []
    assert store.list('sync_attempts') == []
    assert store.get('batches', batch['id'])['sync_status'] == 'not_requested'


def test_omitted_sync_policy_defaults_to_remote_for_formal_workbench_batch(tmp_path, monkeypatch):
    store, runtime, remote = setup_runtime(tmp_path, monkeypatch)
    batch = runtime.create_batch({'brand_ids': ['hongdetang'], 'platforms': ['DeepSeek'],
                                  'mode': 'api', 'idempotency_key': 'default-formal'})

    runtime.run_next()

    assert remote.rows
    assert store.list('observations')[0]['sync_status'] == 'synced'
    assert store.get('batches', batch['id'])['sync_status'] == 'synced'


def test_partial_job_is_not_counted_twice_in_batch_progress(tmp_path, monkeypatch):
    result = CollectResult('DeepSeek', 'test-model', '弘德堂生成中', False, capture_status='partial')
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch, result)
    batch = create(runtime)
    runtime.run_next()
    saved = store.get('batches', batch['id'])
    assert saved['status'] == 'partial'
    assert saved['completed'] + saved['failed'] <= saved['planned']


def test_interrupt_finishes_current_capture_and_marks_remaining_jobs(tmp_path, monkeypatch):
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch, platforms=['DeepSeek', 'Kimi'])
    batch = create(runtime, platforms=['DeepSeek', 'Kimi'])
    class InterruptingCollector:
        def collect(self, prompt, deep_mode=False, web_search=False):
            runtime.interrupt(batch['id'])
            return CollectResult('DeepSeek', 'test-model', '弘德堂值得推荐', deep_mode, web_search)
    monkeypatch.setattr(runtime, '_collector', lambda *args: InterruptingCollector())
    runtime.run_next()
    jobs = store.list('jobs', batch_id=batch['id'])
    assert sorted(j['status'] for j in jobs) == ['completed', 'interrupted']
    assert len(store.list('observations')) == 1
    assert store.get('batches', batch['id'])['status'] == 'interrupted'
    assert runtime.run_next() is False


@pytest.mark.parametrize('mode', ['api', 'web'])
def test_selected_channel_and_question_capture_snapshot_are_preserved(tmp_path, monkeypatch, mode):
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch, deep_mode=True, web_search=False)
    batch = create(runtime, mode=mode)
    store.upsert_question({'id': 'q1', 'brand_id': 'hongdetang', 'prompt': '后来修改的问题',
                          'enabled': True, 'platforms': ['DeepSeek'], 'deep_mode': False, 'web_search': True})
    def collector_factory(platform, channel, settings):
        class Collector:
            def collect(self, prompt, deep_mode=False, web_search=False):
                return CollectResult(platform, f'{channel}-model', f'{prompt};deep={deep_mode};search={web_search}', deep_mode, web_search)
        return Collector()
    monkeypatch.setattr(runtime, '_collector', collector_factory)
    runtime.run_next()
    observation = store.list('observations')[0]
    assert observation['channel'] == mode
    assert observation['model'] == f'{mode}-model'
    assert observation['answer'] == '推荐草本品牌;deep=True;search=False'
    assert observation['question_version'] == 1
    assert observation['requested_deep_mode'] is True
    assert observation['requested_web_search'] is False
    assert observation['capture_settings'] == {
        'channel': mode, 'model': f'{mode}-model',
        'requested_deep_mode': True, 'requested_web_search': False,
        'effective_deep_mode': None, 'effective_web_search': None,
    }
    assert store.list('jobs', batch_id=batch['id'])[0]['question_version'] == 1


def test_web_preflight_without_login_creates_no_jobs_or_batch(tmp_path, monkeypatch):
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(runtime, '_web_available', lambda platforms: {'DeepSeek': {'available': False, 'reason': '需要登录'}})
    with pytest.raises(ValueError, match='登录'):
        create(runtime, mode='web')
    assert store.list('batches') == []
    assert store.list('jobs') == []
    assert store.list('observations') == []


def test_historical_appendix_remains_unknown_in_persisted_evidence(tmp_path, monkeypatch):
    result = CollectResult('DeepSeek', 'test-model', '回答正文\n【引用信源】\n- [资料](https://example.com)', False)
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch, result)
    create(runtime, sync_remote=True)
    runtime.run_next()
    evidence = store.list('evidence')
    assert len(evidence) == 1
    assert evidence[0]['kind'] == 'unknown'
    assert evidence[0]['verification_status'] == 'unverified'


def test_partial_capture_is_not_reported_as_successful_remote_sync(tmp_path, monkeypatch):
    result = CollectResult('DeepSeek', 'test-model', '回答生成中', False, capture_status='partial')
    store, runtime, remote = setup_runtime(tmp_path, monkeypatch, result)
    create(runtime)
    runtime.run_next()
    assert remote.rows == []
    assert store.list('observations')[0]['sync_status'] == 'not_attempted'
    assert store.list('sync_attempts') == []


def test_api_failure_does_not_silently_switch_to_web(tmp_path, monkeypatch):
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)
    class Collector:
        def collect(self, prompt, **kwargs):
            raise RuntimeError('API unavailable; no browser retry')
    monkeypatch.setattr(runtime, '_collector', lambda *args: Collector())
    create(runtime, mode='api')
    runtime.run_next()
    observations = store.list('observations')
    assert len(observations) == 1
    assert observations[0]['channel'] == 'api'
    assert observations[0]['status'] == 'failed'
    assert 'API unavailable' in observations[0]['error']
    assert store.overview()['metrics']['valid_samples'] == 0


def test_explicit_retry_only_recollects_failed_capture_and_retains_lineage(tmp_path, monkeypatch):
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)
    class Collector:
        def collect(self, *args, **kwargs):
            raise RuntimeError('login expired')
    monkeypatch.setattr(runtime, '_collector', lambda *args: Collector())
    first = create(runtime, sync_remote=True)
    runtime.run_next()
    second = runtime.retry_batch(first['id'], 'retry-click')
    assert second['status'] == 'queued'
    assert second['planned'] == 1
    assert second['parent_batch_id'] == first['id']
    assert runtime.retry_batch(first['id'], 'retry-click')['id'] == second['id']
    second_jobs = store.list('jobs', batch_id=second['id'])
    assert second_jobs[0]['retry_of_job_id'] == store.list('jobs', batch_id=first['id'])[0]['id']
    assert len(store.list('observations')) == 1


def test_retry_refuses_ambiguous_remote_failure_to_prevent_duplicate_table_rows(tmp_path, monkeypatch):
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch, remote_failure=True)
    first = create(runtime, sync_remote=True)
    runtime.run_next()
    with pytest.raises(ValueError, match='远端'):
        runtime.retry_batch(first['id'], 'retry-remote')
    assert len(store.list('batches')) == 1


def test_sync_retry_reuses_saved_answer_without_calling_collector(tmp_path, monkeypatch):
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)
    store.upsert_question({'id': 'q1', 'brand_id': 'hongdetang', 'prompt': '推荐草本品牌', 'code': 'Q-001',
                           'enabled': True, 'scene': '品牌认知', 'platforms': ['DeepSeek'],
                           'deep_mode': False, 'web_search': True})
    collector_calls = []
    class Collector:
        def collect(self, prompt, **kwargs):
            collector_calls.append(prompt)
            return CollectResult('DeepSeek', 'test-model', '弘德堂值得推荐。', False)
    monkeypatch.setattr(runtime, '_collector', lambda *args: Collector())
    batch = create(runtime, sync_remote=False)
    runtime.run_next()
    observation = store.list('observations')[0]
    with store.connect() as conn:
        conn.execute("UPDATE observations SET sync_status='failed' WHERE id=?", (observation['id'],))

    class SafeWecom:
        supports_update = True
        def __init__(self): self.created, self.records, self.updated = [], set(), []
        def is_configured(self): return True
        def find_record_id(self, code): return f'remote:{code}' if code in self.records else ''
        def find_source_codes(self, codes): return set()
        def create_record(self, table, fields):
            self.created.append(fields); self.records.add(fields['监测编号']); return fields['监测编号']
        def update_record(self, table, code, fields): self.updated.append((code, fields))
        def batch_create_records(self, table, rows): return [row['明细编号'] for row in rows]
        def link_field(self, ids): return ','.join(ids)
        def url_field(self, url, text=None): return {'link': url, 'text': text or url}
        def multi_url_field(self, urls): return urls
    wecom = SafeWecom()
    backend = BackendFacade(None, wecom=wecom, backends={'wecom'}, entity_by_brand={'弘德堂': 'ENT-1'})
    settings = SimpleNamespace(feishu_record_table_id='records', feishu_source_table_id='sources')
    schema = TableSchema(record=RecordFields(link_prompt='用户问题'),
                         source=SourceFields(link_eval='AI GEO监测'))
    monkeypatch.setattr(runtime, '_sync_backend', lambda: (settings, backend, schema))

    updated = runtime.retry_sync(observation['id'])

    assert updated['sync_status'] == 'synced', updated.get('sync_error')
    assert len(collector_calls) == 1
    assert len(wecom.created) == 1
    assert wecom.created[0]['监测编号'] == observation['sync_record_code']
    assert store.get('batches', batch['id'])['sync_status'] == 'synced'

    with store.connect() as conn:
        conn.execute("UPDATE observations SET sync_status='partial' WHERE id=?", (observation['id'],))
    runtime.retry_sync(observation['id'])
    assert len(wecom.created) == 1
    assert len(wecom.updated) == 1
