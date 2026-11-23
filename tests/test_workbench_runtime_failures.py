"""Fault injection at external I/O boundaries; real runtime, pipeline and SQLite."""
import hashlib
import json
from types import SimpleNamespace

import pytest

from collectors.base import CollectResult
from core.backend import BackendFacade
from core.discovery_config_fingerprint import fingerprint_effective_config
from core.discovery_metrics import UNPROMPTED_BASELINE
from core.discovery_metrics_adapters import adapt_sqlite_observation
from core.discovery_metrics_registry import (
    DiscoveryMetricsRegistryError,
    load_discovery_metrics_registry,
)
from core.discovery_metrics_service import (
    SQLiteSourceBatch,
    aggregate_discovery_metrics_from_sources,
)
from core.schema import RecordFields, SourceFields, TableSchema
from workbench.runtime import Runtime
from workbench.store import Store
from db_fixture import make_store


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
    store = make_store(tmp_path / 'local.db')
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
    platforms = overrides.pop('platforms', ['DeepSeek'])
    payload = {'brand_ids': ['hongdetang'], 'mode': 'api',
               'idempotency_key': 'one-batch', 'sync_remote': False, **overrides}
    payload['platforms'] = platforms
    return runtime.create_batch(payload)


def _write_published_discovery_registry(
    tmp_path,
    geo_core_version,
    geo_snapshot=None,
    alias_snapshot=None,
    exploration_snapshot=None,
):
    release_root = tmp_path / "discovery_metrics_releases"

    def publish(brand_id, release_type, version, snapshot):
        envelope = {
            "schema_version": 1,
            "brand_id": brand_id,
            "release_type": release_type,
            "version": version,
            "snapshot": snapshot,
        }
        raw = json.dumps(
            envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        path = release_root / brand_id / release_type / f"{version}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return {
            "version": version,
            "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
        }

    brands = []
    for brand_id in ("hongdetang", "hepu", "mediste"):
        brand = {
            "brand_id": brand_id,
            "active_geo_core_version": None,
            "active_exploration_queue_version": None,
            "active_alias_version": None,
        }
        if brand_id == "hongdetang":
            brand["active_geo_core_version"] = publish(
                brand_id,
                "geo_core",
                geo_core_version,
                geo_snapshot
                or {
                    "question_set_id": "geo-core",
                    "members": [
                        {
                            "question_id": "q1",
                            "question_version": "1",
                            "question_type": UNPROMPTED_BASELINE,
                            "scenario": "consumer-needs",
                            "applicable_platforms": ["DeepSeek"],
                            "pair_id": None,
                        }
                    ],
                },
            )
            brand["active_alias_version"] = publish(
                brand_id,
                "alias",
                "alias-v1",
                alias_snapshot
                or {
                    "published_at": "2026-10-01T00:00:00+00:00",
                    "aliases": [
                        {
                            "value": "弘德堂",
                            "source": "brand-approved",
                            "review_status": "approved",
                            "effective_at": "2026-09-01T00:00:00+00:00",
                        }
                    ],
                },
            )
            if exploration_snapshot is not None:
                brand["active_exploration_queue_version"] = publish(
                    brand_id,
                    "exploration_queue",
                    "exploration-queue-v1",
                    exploration_snapshot,
                )
        brands.append(brand)

    registry_path = tmp_path / "discovery_metrics_registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "registry_revision": f"runtime-{geo_core_version}",
                "brands": brands,
            }
        ),
        encoding="utf-8",
    )
    return load_discovery_metrics_registry(registry_path)


def test_remote_failure_keeps_raw_capture_and_original_body(tmp_path, monkeypatch):
    result = CollectResult('DeepSeek', 'test-model', '弘德堂值得推荐。\n【候选信源】\n- [网页](https://example.com)', False,
                           effective_model='deepseek-chat', collector_implementation_id='deepseek-api/v1',
                           effective_deep_mode=False, effective_web_search=True)
    store, runtime, remote = setup_runtime(tmp_path, monkeypatch, result, remote_failure=True)
    batch = create(runtime, sync_remote=True)
    runtime.run_next()
    observation = Store(store.path).list('observations')[0]
    assert observation['answer'] == '弘德堂值得推荐。'
    assert observation['raw_capture'] == result.answer
    assert observation['sync_status'] == 'failed'
    assert observation['effective_config_fingerprint'] == fingerprint_effective_config({
        'effective_model': 'deepseek-chat', 'collector_implementation_id': 'deepseek-api/v1',
        'effective_deep_mode': False, 'effective_web_search': True,
    })
    assert remote.visible_before_write == [['弘德堂值得推荐。']]
    assert store.get('batches', batch['id'])['status'] == 'failed'


def test_successful_capture_persists_effective_config_for_sqlite_adapter(tmp_path, monkeypatch):
    result = CollectResult('DeepSeek', 'requested-model', '弘德堂值得推荐。', False, True,
                           effective_model='deepseek-chat', collector_implementation_id='deepseek-api/v1',
                           effective_deep_mode=False, effective_web_search=True)
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch, result)
    create(runtime)

    runtime.run_next()

    observation = Store(store.path).list('observations')[0]
    expected = fingerprint_effective_config({
        'effective_model': 'deepseek-chat', 'collector_implementation_id': 'deepseek-api/v1',
        'effective_deep_mode': False, 'effective_web_search': True,
    })
    assert observation['effective_model'] == 'deepseek-chat'
    assert observation['collector_implementation_id'] == 'deepseek-api/v1'
    assert observation['effective_config_fingerprint'] == expected
    adapted = adapt_sqlite_observation(
        observation, origin='runtime', canonical_brand_ids=['hongdetang'])
    assert adapted.observation.effective_config_fingerprint == expected


def test_missing_effective_config_evidence_persists_unknown_without_inference(tmp_path, monkeypatch):
    result = CollectResult('DeepSeek', 'requested-model', '弘德堂值得推荐。', True, True)
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch, result)
    create(runtime)

    runtime.run_next()

    observation = store.list('observations')[0]
    assert observation['effective_config_fingerprint'] == 'unknown'
    assert observation['effective_model'] is None
    assert observation['effective_deep_mode'] is None
    assert observation['effective_web_search'] is None
    assert observation["answer"] == result.answer
    assert observation['raw_capture'] == result.answer


@pytest.mark.parametrize(
    ('question', 'platform', 'channel', 'settings'),
    [
        ({'deep_mode': True, 'web_search': False}, '豆包', 'api', SimpleNamespace(doubao_model='m')),
        ({'deep_mode': True, 'web_search': True}, '豆包', 'web', SimpleNamespace(doubao_model='m')),
        ({'deep_mode': True, 'web_search': True}, 'DeepSeek', 'api', SimpleNamespace(doubao_model='m')),
        ({'deep_mode': True, 'web_search': True}, '豆包', 'api', SimpleNamespace()),
    ],
)
def test_expected_discovery_fingerprint_fails_closed_without_complete_plan_evidence(
    tmp_path, question, platform, channel, settings
):
    runtime = Runtime(make_store(tmp_path / 'local.db'))

    assert runtime._expected_discovery_config_fingerprint(
        question, platform, channel, settings
    ) == 'unknown'


@pytest.mark.parametrize(('answer', 'capture_status'), [
    ('生成中的回答', 'partial'),
    ('', 'failed'),
])
def test_incomplete_capture_never_persists_comparable_config(tmp_path, monkeypatch, answer, capture_status):
    result = CollectResult('DeepSeek', 'requested-model', answer, False, True, capture_status=capture_status,
                           effective_model='deepseek-chat', collector_implementation_id='deepseek-api/v1',
                           effective_deep_mode=False, effective_web_search=True)
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch, result)
    create(runtime)

    runtime.run_next()

    observation = store.list('observations')[0]
    assert observation['effective_config_fingerprint'] == 'unknown'
    assert observation['effective_deep_mode'] is None
    assert observation['effective_web_search'] is None
    assert observation['capture_settings']['effective_deep_mode'] is False
    assert observation['capture_settings']['effective_web_search'] is True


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
    assert observations[0]['effective_config_fingerprint'] == 'unknown'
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


def test_successful_runtime_retry_persists_but_remains_uncomparable_in_discovery_metrics(
    tmp_path, monkeypatch
):
    release_root = tmp_path / "discovery_metrics_releases"

    def publish(brand_id, release_type, version, snapshot):
        envelope = {
            "schema_version": 1,
            "brand_id": brand_id,
            "release_type": release_type,
            "version": version,
            "snapshot": snapshot,
        }
        raw = json.dumps(
            envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        path = release_root / brand_id / release_type / f"{version}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return {"version": version, "snapshot_sha256": hashlib.sha256(raw).hexdigest()}

    brands = []
    for brand_id in ("hongdetang", "hepu", "mediste"):
        brand = {
            "brand_id": brand_id,
            "active_geo_core_version": None,
            "active_exploration_queue_version": None,
            "active_alias_version": None,
        }
        if brand_id == "hongdetang":
            brand["active_geo_core_version"] = publish(
                brand_id,
                "geo_core",
                "geo-core-v1",
                {
                    "question_set_id": "geo-core",
                    "members": [
                        {
                            "question_id": "q1",
                            "question_version": "1",
                            "question_type": UNPROMPTED_BASELINE,
                            "scenario": "consumer-needs",
                            "applicable_platforms": ["DeepSeek"],
                            "pair_id": None,
                        }
                    ],
                },
            )
            brand["active_alias_version"] = publish(
                brand_id,
                "alias",
                "alias-v1",
                {
                    "published_at": "2026-10-01T00:00:00+00:00",
                    "aliases": [
                        {
                            "value": "弘德堂",
                            "source": "brand-approved",
                            "review_status": "approved",
                            "effective_at": "2026-09-01T00:00:00+00:00",
                        }
                    ],
                },
            )
        brands.append(brand)
    registry_path = tmp_path / "discovery_metrics_registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "registry_revision": "runtime-retry-test",
                "brands": brands,
            }
        ),
        encoding="utf-8",
    )
    registry = load_discovery_metrics_registry(registry_path)

    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)
    calls = []

    class RetryCollector:
        def collect(self, prompt, **kwargs):
            calls.append(prompt)
            if len(calls) == 1:
                raise RuntimeError("temporary capture failure")
            return CollectResult(
                "DeepSeek",
                "requested-model",
                "弘德堂值得推荐。",
                False,
                True,
                effective_model="deepseek-chat",
                collector_implementation_id="deepseek-api/v1",
                effective_deep_mode=False,
                effective_web_search=True,
            )

    monkeypatch.setattr(runtime, "_collector", lambda *args: RetryCollector())
    first_batch = create(runtime)
    runtime.run_next()
    retry_batch = runtime.retry_batch(first_batch["id"], "runtime-retry-success")
    runtime.run_next()

    persisted_rows = Store(store.path).list("observations")
    assert len(persisted_rows) == 2
    by_status = {row["status"]: row for row in persisted_rows}
    failed = by_status["failed"]
    completed = by_status["completed"]
    assert failed["effective_config_fingerprint"] == "unknown"
    assert completed["answer"] == "弘德堂值得推荐。"
    assert completed["effective_config_fingerprint"].startswith("sha256:v1:")
    assert completed["batch_id"] == retry_batch["id"]
    assert retry_batch["parent_batch_id"] == first_batch["id"]
    retry_job = store.list("jobs", batch_id=retry_batch["id"])[0]
    assert (
        retry_job["retry_of_job_id"]
        == store.list("jobs", batch_id=first_batch["id"])[0]["id"]
    )
    assert len(calls) == 2

    result = aggregate_discovery_metrics_from_sources(
        registry=registry,
        brand_id="hongdetang",
        sources=(SQLiteSourceBatch(rows=tuple(persisted_rows), origin="runtime"),),
    )

    assert len(result.adapted_observations) == 2
    assert {item.provenance.source_kind for item in result.adapted_observations} == {
        "sqlite_runtime"
    }
    assert {item.provenance.batch_id for item in result.adapted_observations} == {
        first_batch["id"],
        retry_batch["id"],
    }
    assert result.aggregation.cohorts == ()
    exclusions = dict(result.aggregation.unassigned_exclusions)
    assert exclusions["question_type_missing_or_invalid"] == 2
    assert exclusions["question_type_missing"] == 2
    assert exclusions["alias_version_missing"] == 2
    assert exclusions["status_failed"] == 1
    assert persisted_rows == Store(store.path).list("observations")


def test_runtime_retry_freezes_published_discovery_metadata_for_metrics(
    tmp_path, monkeypatch
):
    first_registry = _write_published_discovery_registry(
        tmp_path / "first", "geo-core-v1"
    )
    second_registry = _write_published_discovery_registry(
        tmp_path / "second", "geo-core-v2"
    )
    active_registry = first_registry
    monkeypatch.setattr(
        "workbench.runtime.load_discovery_metrics_registry",
        lambda: active_registry,
        raising=False,
    )
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)
    calls = []

    class RetryCollector:
        def collect(self, prompt, **kwargs):
            calls.append(prompt)
            if len(calls) == 1:
                raise RuntimeError("temporary capture failure")
            return CollectResult(
                "DeepSeek",
                "requested-model",
                "弘德堂值得推荐。",
                False,
                True,
                effective_model="deepseek-chat",
                collector_implementation_id="deepseek-api/v1",
                effective_deep_mode=False,
                effective_web_search=True,
            )

    monkeypatch.setattr(runtime, "_collector", lambda *args: RetryCollector())
    first_batch = create(runtime)
    first_job = store.list("jobs", batch_id=first_batch["id"])[0]
    assert first_job["discovery_snapshot"] == {
        "question_type": UNPROMPTED_BASELINE,
        "geo_core_version": "geo-core-v1",
        "exploration_queue_id": None,
        "exploration_queue_version": None,
        "pair_id": None,
        "alias_version": "alias-v1",
        "discovery_binding_status": "bound",
        "discovery_binding_issues": [],
    }

    runtime.run_next()
    active_registry = second_registry
    retry_batch = runtime.retry_batch(first_batch["id"], "retry-with-frozen-release")
    retry_job = store.list("jobs", batch_id=retry_batch["id"])[0]
    assert retry_job["discovery_snapshot"] == first_job["discovery_snapshot"]
    runtime.run_next()

    persisted_rows = Store(store.path).list("observations")
    assert len(persisted_rows) == 2
    assert {row["status"] for row in persisted_rows} == {"failed", "completed"}
    assert all(
        row["question_type"] == UNPROMPTED_BASELINE
        and row["geo_core_version"] == "geo-core-v1"
        and row["alias_version"] == "alias-v1"
        and row["discovery_binding_status"] == "bound"
        for row in persisted_rows
    )
    assert {row["batch_id"] for row in persisted_rows} == {
        first_batch["id"],
        retry_batch["id"],
    }
    assert len(calls) == 2

    result = aggregate_discovery_metrics_from_sources(
        registry=first_registry,
        brand_id="hongdetang",
        sources=(SQLiteSourceBatch(rows=tuple(persisted_rows), origin="runtime"),),
    )

    natural = [cohort.unprompted_natural_discovery for cohort in result.aggregation.cohorts]
    assert sum(metric.numerator for metric in natural) == 1
    assert sum(metric.denominator for metric in natural) == 1
    assert {reason: sum(dict(metric.exclusions).get(reason, 0) for metric in natural)
            for reason in {key for metric in natural for key in dict(metric.exclusions)}} == {
                "status_failed": 1,
                "answer_empty": 1,
                "config_fingerprint_unknown": 1,
            }


def test_runtime_capture_continues_when_discovery_registry_is_unavailable(
    tmp_path, monkeypatch
):
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)

    def unavailable_registry():
        raise DiscoveryMetricsRegistryError("registry unavailable")

    monkeypatch.setattr(
        "workbench.runtime.load_discovery_metrics_registry", unavailable_registry
    )
    batch = create(runtime)
    (job,) = store.list("jobs", batch_id=batch["id"])
    assert job["discovery_snapshot"]["question_type"] is None
    assert (
        job["discovery_snapshot"]["discovery_binding_status"] == "registry_unavailable"
    )
    assert job["discovery_snapshot"]["discovery_binding_issues"] == [
        "registry_unavailable"
    ]

    runtime.run_next()

    (observation,) = store.list("observations", batch_id=batch["id"])
    assert observation["status"] == "completed"
    assert observation["discovery_binding_status"] == "registry_unavailable"
    assert observation["discovery_binding_issues"] == ["registry_unavailable"]


def test_invalid_typed_question_release_does_not_block_capture(tmp_path, monkeypatch):
    registry = _write_published_discovery_registry(
        tmp_path / "registry",
        "geo-core-invalid",
        geo_snapshot={
            "question_set_id": "geo-core",
            "members": [{"question_id": "q1"}],
        },
    )
    monkeypatch.setattr(
        "workbench.runtime.load_discovery_metrics_registry", lambda: registry
    )
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)

    batch = create(runtime)
    (job,) = store.list("jobs", batch_id=batch["id"])
    assert job["discovery_snapshot"]["question_type"] is None
    assert job["discovery_snapshot"]["geo_core_version"] is None
    assert (
        job["discovery_snapshot"]["discovery_binding_status"] == "registry_unavailable"
    )
    assert job["discovery_snapshot"]["discovery_binding_issues"] == [
        "geo_core_release_invalid"
    ]

    runtime.run_next()

    (observation,) = store.list("observations", batch_id=batch["id"])
    assert observation["status"] == "completed"
    assert observation["question_type"] is None
    assert observation["discovery_binding_issues"] == ["geo_core_release_invalid"]


def test_invalid_typed_alias_release_is_not_bound_and_capture_continues(
    tmp_path, monkeypatch
):
    registry = _write_published_discovery_registry(
        tmp_path / "registry",
        "geo-core-v1",
        alias_snapshot={"published_at": "2026-10-01T00:00:00+00:00", "aliases": []},
    )
    monkeypatch.setattr(
        "workbench.runtime.load_discovery_metrics_registry", lambda: registry
    )
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)

    batch = create(runtime)
    (job,) = store.list("jobs", batch_id=batch["id"])
    assert job["discovery_snapshot"]["question_type"] == UNPROMPTED_BASELINE
    assert job["discovery_snapshot"]["geo_core_version"] == "geo-core-v1"
    assert job["discovery_snapshot"]["alias_version"] is None
    assert job["discovery_snapshot"]["discovery_binding_status"] == "bound"
    assert job["discovery_snapshot"]["discovery_binding_issues"] == [
        "alias_release_invalid"
    ]

    runtime.run_next()

    (observation,) = store.list("observations", batch_id=batch["id"])
    assert observation["status"] == "completed"
    assert observation["alias_version"] is None
    assert observation["discovery_binding_issues"] == ["alias_release_invalid"]


def test_invalid_typed_exploration_release_does_not_block_capture(
    tmp_path, monkeypatch
):
    registry = _write_published_discovery_registry(
        tmp_path / "registry",
        "geo-core-v1",
        geo_snapshot={
            "question_set_id": "geo-core",
            "members": [
                {
                    "question_id": "another-question",
                    "question_version": "1",
                    "question_type": UNPROMPTED_BASELINE,
                    "scenario": "consumer-needs",
                    "applicable_platforms": ["DeepSeek"],
                    "pair_id": None,
                }
            ],
        },
        exploration_snapshot={
            "queue_id": "research-queue",
            "members": [{"question_id": "q1"}],
        },
    )
    monkeypatch.setattr(
        "workbench.runtime.load_discovery_metrics_registry", lambda: registry
    )
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)

    batch = create(runtime)
    (job,) = store.list("jobs", batch_id=batch["id"])
    snapshot = job["discovery_snapshot"]
    assert snapshot["question_type"] is None
    assert snapshot["geo_core_version"] is None
    assert snapshot["exploration_queue_id"] is None
    assert snapshot["exploration_queue_version"] is None
    assert snapshot["discovery_binding_status"] == "registry_unavailable"
    assert snapshot["discovery_binding_issues"] == ["exploration_queue_release_invalid"]

    runtime.run_next()

    (observation,) = store.list("observations", batch_id=batch["id"])
    assert observation["status"] == "completed"
    assert observation["exploration_queue_id"] is None
    assert observation["exploration_queue_version"] is None
    assert observation["geo_core_version"] is None
    assert observation["discovery_binding_issues"] == [
        "exploration_queue_release_invalid"
    ]


def test_overdue_discovery_window_closes_once_and_freezes_coverage(tmp_path):
    from datetime import UTC, datetime, timedelta

    store = make_store(tmp_path / 'window.db')
    batch_id = 'window-batch'
    start = datetime.now(UTC) - timedelta(hours=2)
    end = datetime.now(UTC) - timedelta(hours=1)
    store.insert('batches', {'id': batch_id, 'created_at': start.isoformat(),
                             'brand_ids': ['hongdetang']})
    with store.connect() as conn:
        conn.execute(
            """INSERT INTO discovery_windows
               (id,batch_id,brand_id,sampling_rule_version,start_at,end_at,status,
                plan_status,plan_snapshot,created_at)
               VALUES('window-1',?,'hongdetang','c3c0-v1',?,?,'planned','available','{}',?)""",
            (batch_id, start.isoformat(), end.isoformat(), start.isoformat()),
        )
        conn.execute(
            """INSERT INTO discovery_slots
               (id,window_id,slot_key,question_id,question_version,question_type,platform,
                status,reason_code,created_at)
               VALUES('slot-1','window-1','q1:1:DeepSeek:0','q1','1',
                      'unprompted_baseline','DeepSeek','unscheduled','test_unavailable',?)""",
            (start.isoformat(),),
        )

    runtime = Runtime(store, lock_path=tmp_path / 'execution.lock')
    assert runtime.close_overdue_discovery_windows()[0] == 'window-1'
    with store.read_connection() as conn:
        window = Store.decode(conn.execute(
            "SELECT * FROM discovery_windows WHERE id='window-1'"
        ).fetchone())
        slot = Store.decode(conn.execute(
            "SELECT * FROM discovery_slots WHERE id='slot-1'"
        ).fetchone())
    assert window['status'] == 'closed'
    assert window['coverage_snapshot']['unscheduled_slots'] == 1
    assert window['coverage_digest'] == hashlib.sha256(
        json.dumps(window['coverage_snapshot'], ensure_ascii=False, sort_keys=True,
                   separators=(',', ':'), default=str).encode('utf-8')
    ).hexdigest()
    assert slot['status'] == 'unscheduled'
    assert runtime.close_overdue_discovery_windows() == []
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError, match='closed discovery window is immutable'), store.connect() as conn:
        conn.execute("UPDATE discovery_windows SET reason_code='changed' WHERE id='window-1'")


def test_retry_batch_reuses_the_original_discovery_slot(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    registry = _write_published_discovery_registry(tmp_path, 'geo-core-v1')
    monkeypatch.setattr('workbench.runtime.load_discovery_metrics_registry', lambda: registry)
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch)
    end_at = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    original = create(runtime, window_end_at=end_at)
    with store.connect() as conn:
        conn.execute("UPDATE jobs SET status='failed' WHERE batch_id=?", (original['id'],))
        conn.execute("UPDATE batches SET status='failed' WHERE id=?", (original['id'],))

    retried = runtime.retry_batch(original['id'], 'retry-window')
    original_job = store.list('jobs', batch_id=original['id'])[0]
    retry_job = store.list('jobs', batch_id=retried['id'])[0]
    with store.read_connection() as conn:
        original_attempt = conn.execute(
            'SELECT slot_id FROM discovery_slot_attempts WHERE job_id=?', (original_job['id'],)
        ).fetchone()
        retry_attempt = conn.execute(
            'SELECT slot_id FROM discovery_slot_attempts WHERE job_id=?', (retry_job['id'],)
        ).fetchone()
    assert retry_job['retry_of_job_id'] == original_job['id']
    assert retry_attempt['slot_id'] == original_attempt['slot_id']


def test_window_keeps_unrequested_platform_and_records_execution_release_identity(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    registry = _write_published_discovery_registry(
        tmp_path,
        'geo-core-v1',
        geo_snapshot={
            'question_set_id': 'geo-core',
            'members': [{
                'question_id': 'q1', 'question_version': '1',
                'question_type': UNPROMPTED_BASELINE, 'scenario': 'consumer-needs',
                'applicable_platforms': ['豆包', 'Kimi'], 'pair_id': None,
            }],
        },
    )
    monkeypatch.setattr('workbench.runtime.load_discovery_metrics_registry', lambda: registry)
    monkeypatch.setattr(
        'config.settings.get_settings',
        lambda: SimpleNamespace(doubao_model='test-model'),
    )
    result = CollectResult('豆包', 'test-model', '弘德堂值得推荐。', True, True)
    result.effective_model = 'test-model'
    result.collector_implementation_id = 'doubao-api/v1'
    result.effective_deep_mode = True
    result.effective_web_search = True
    store, runtime, _ = setup_runtime(
        tmp_path, monkeypatch, result=result, platforms=['豆包'],
        deep_mode=True, web_search=True,
    )
    end_at = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    batch = create(runtime, platforms=['豆包'], window_end_at=end_at)

    expected_fingerprint = fingerprint_effective_config({
        'effective_model': 'test-model',
        'collector_implementation_id': 'doubao-api/v1',
        'effective_deep_mode': True,
        'effective_web_search': True,
    })

    with store.read_connection() as conn:
        slots = conn.execute(
            "SELECT platform,status,reason_code FROM discovery_slots WHERE window_id=(SELECT id FROM discovery_windows WHERE batch_id=?) ORDER BY platform",
            (batch['id'],),
        ).fetchall()
    assert {(row['platform'], row['status'], row['reason_code']) for row in slots} == {
        ('豆包', 'scheduled', None),
        ('Kimi', 'unscheduled', 'platform_not_requested'),
    }
    with store.read_connection() as conn:
        planned_fingerprint = conn.execute(
            "SELECT expected_config_fingerprint FROM discovery_slots WHERE window_id=(SELECT id FROM discovery_windows WHERE batch_id=?) AND platform='豆包'",
            (batch['id'],),
        ).fetchone()[0]
    assert planned_fingerprint == expected_fingerprint
    with store.read_connection() as conn:
        frozen_window = Store.decode(conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone())
        frozen_slots = conn.execute(
            'SELECT * FROM discovery_slots WHERE window_id=? ORDER BY slot_key',
            (frozen_window['id'],),
        ).fetchall()
    assignments = {
        assignment['platform']: assignment
        for assignment in frozen_window['plan_snapshot']['platform_channel_assignments']
    }
    assert assignments['豆包'] == {
        'question_id': 'q1', 'question_version': '1', 'question_type': UNPROMPTED_BASELINE,
        'platform': '豆包', 'channel': 'api',
        'expected_config_fingerprint': expected_fingerprint,
    }
    assert assignments['Kimi']['channel'] is None
    assert assignments['Kimi']['expected_config_fingerprint'] == 'unknown'
    from workbench.runtime import _frozen_position_identity_valid
    assert _frozen_position_identity_valid(
        frozen_window, frozen_window['plan_snapshot'], frozen_slots
    )
    corrupted_slot = dict(frozen_slots[0])
    corrupted_slot['expected_config_fingerprint'] = 'sha256:v1:' + '0' * 64
    assert not _frozen_position_identity_valid(
        frozen_window, frozen_window['plan_snapshot'], [corrupted_slot, frozen_slots[1]]
    )

    runtime.run_next()
    with store.read_connection() as conn:
        attempt = conn.execute(
            """SELECT a.actual_alias_version,a.actual_release_version,s.alias_version,
                      w.geo_core_version,w.member_set_digest,w.plan_snapshot
               FROM discovery_slot_attempts a JOIN discovery_slots s ON s.id=a.slot_id
               JOIN discovery_windows w ON w.id=s.window_id WHERE a.job_id IS NOT NULL"""
        ).fetchone()
    plan = json.loads(attempt['plan_snapshot'])
    assert attempt['actual_alias_version'] == f"{attempt['alias_version']}:{plan['alias_digest']}"
    assert attempt['actual_release_version'] == (
        f"{attempt['geo_core_version']}:{attempt['member_set_digest']}"
    )
    from workbench.runtime import _discovery_coverage, _discovery_execution_identity

    with store.read_connection() as conn:
        window = conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone()
        coverage = _discovery_coverage(conn, window)
        assert coverage['successful_slots'] == 1
    assert coverage['unscheduled_slots'] == 1

    assignments = frozen_window['plan_snapshot']['platform_channel_assignments']
    for corrupted_assignments in (
        assignments[:-1],
        assignments * 2,
        assignments + [{**assignments[0], 'platform': 'DeepSeek'}],
        [{**assignments[0], 'channel': 'web'}, assignments[1]],
        [{**assignments[0], 'expected_config_fingerprint': 'sha256:v1:' + '0' * 64}, assignments[1]],
    ):
        corrupted_window = dict(frozen_window)
        corrupted_window['plan_snapshot'] = {
            **frozen_window['plan_snapshot'],
            'platform_channel_assignments': corrupted_assignments,
        }
        with store.read_connection() as conn:
            invalid_coverage = _discovery_coverage(conn, corrupted_window)
        scheduled = next(slot for slot in invalid_coverage['slots'] if slot['platform'] == '豆包')
        assert scheduled['status'] == 'unknown'
        assert scheduled['reason_code'] == 'frozen_position_identity_mismatch'


    with store.connect() as conn:
        conn.execute(
            "UPDATE discovery_slot_attempts SET actual_config_fingerprint='sha256:v1:unexpected' WHERE job_id IS NOT NULL"
        )
    with store.read_connection() as conn:
        window = conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone()
        coverage = _discovery_coverage(conn, window)
    assert coverage['unknown_slots'] == 1
    assert next(slot for slot in coverage['slots'] if slot['platform'] == '豆包')['reason_code'] == (
        'effective_config_mismatch'
    )

    with store.connect() as conn:
        conn.execute(
            "UPDATE discovery_slot_attempts SET actual_config_fingerprint=? WHERE job_id IS NOT NULL",
            (expected_fingerprint,),
        )

    with store.connect() as conn:
        conn.execute(
            "UPDATE discovery_slot_attempts SET actual_alias_version=NULL WHERE job_id IS NOT NULL"
        )
    with store.read_connection() as conn:
        window = conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone()
        coverage = _discovery_coverage(conn, window)
    assert coverage['unknown_slots'] == 1
    assert next(slot for slot in coverage['slots'] if slot['platform'] == '豆包')['reason_code'] == (
        'actual_alias_version_missing_or_mismatched'
    )

    with store.connect() as conn:
        conn.execute(
            "UPDATE discovery_slot_attempts SET actual_alias_version=? WHERE job_id IS NOT NULL",
            (attempt['actual_alias_version'],),
        )
        conn.execute(
            "UPDATE discovery_slot_attempts SET actual_alias_version='tampered' WHERE job_id IS NOT NULL"
        )
    with store.read_connection() as conn:
        window = conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone()
        coverage = _discovery_coverage(conn, window)
    assert next(slot for slot in coverage['slots'] if slot['platform'] == '豆包')['reason_code'] == (
        'actual_alias_version_missing_or_mismatched'
    )

    with store.connect() as conn:
        conn.execute(
            "UPDATE discovery_slot_attempts SET actual_alias_version=? WHERE job_id IS NOT NULL",
            (attempt['actual_alias_version'],),
        )
        conn.execute(
            "UPDATE discovery_slot_attempts SET actual_release_version=NULL WHERE job_id IS NOT NULL"
        )
    with store.read_connection() as conn:
        window = conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone()
        coverage = _discovery_coverage(conn, window)
    assert next(slot for slot in coverage['slots'] if slot['platform'] == '豆包')['reason_code'] == (
        'actual_release_version_missing_or_mismatched'
    )

    with store.connect() as conn:
        conn.execute(
            "UPDATE discovery_slot_attempts SET actual_release_version='tampered' WHERE job_id IS NOT NULL"
        )
    with store.read_connection() as conn:
        window = conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone()
        coverage = _discovery_coverage(conn, window)
    assert next(slot for slot in coverage['slots'] if slot['platform'] == '豆包')['reason_code'] == (
        'actual_release_version_missing_or_mismatched'
    )

    job = store.list('jobs', batch_id=batch['id'])[0]
    with store.read_connection() as conn:
        window_row = conn.execute(
            'SELECT id,plan_snapshot FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone()
    original_plan = json.loads(window_row['plan_snapshot'])
    # Exercise runtime validation against out-of-band tampering. Store-level
    # identity protection is covered independently in test_workbench_store.py.
    with store.connect() as conn:
        conn.execute('DROP TRIGGER discovery_window_identity_update')
    for field in ('geo_core_version', 'member_set_digest', 'alias_version', 'alias_digest'):
        corrupted_plan = {**original_plan, field: 'tampered'}
        with store.connect() as conn:
            conn.execute(
                'UPDATE discovery_windows SET plan_snapshot=? WHERE id=?',
                (json.dumps(corrupted_plan), window_row['id']),
            )
        assert _discovery_execution_identity(store, job) is None
        with store.read_connection() as readonly:
            window = readonly.execute(
                'SELECT * FROM discovery_windows WHERE id=?', (window_row['id'],)
            ).fetchone()
            invalid_coverage = _discovery_coverage(readonly, window)
        assert next(
            slot for slot in invalid_coverage['slots'] if slot['platform'] == '豆包'
        )['reason_code'] == 'frozen_release_snapshot_mismatch'


@pytest.mark.parametrize('scenario', ['missing', 'failed', 'running'])
def test_invalid_frozen_release_precedes_slot_observation_outcomes(
    tmp_path, monkeypatch, scenario
):
    from datetime import UTC, datetime, timedelta

    registry = _write_published_discovery_registry(tmp_path, 'geo-core-v1')
    monkeypatch.setattr('workbench.runtime.load_discovery_metrics_registry', lambda: registry)
    result = CollectResult('DeepSeek', 'test-model', '弘德堂值得推荐。', False, True)
    result.effective_model = 'test-model'
    result.collector_implementation_id = 'deepseek-api/v1'
    result.effective_deep_mode = False
    result.effective_web_search = True
    store, runtime, _ = setup_runtime(tmp_path, monkeypatch, result=result)
    batch = create(runtime, window_end_at=(datetime.now(UTC) + timedelta(hours=2)).isoformat())

    if scenario == 'failed':
        runtime.run_next()
    with store.connect() as conn:
        job = conn.execute('SELECT * FROM jobs WHERE batch_id=?', (batch['id'],)).fetchone()
        if scenario == 'failed':
            conn.execute("UPDATE observations SET status='failed' WHERE id=?", (job['observation_id'],))
            conn.execute("UPDATE jobs SET status='failed' WHERE id=?", (job['id'],))
        elif scenario == 'running':
            conn.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
        window = conn.execute(
            'SELECT id,plan_snapshot FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone()
        plan = json.loads(window['plan_snapshot'])
        plan['geo_core_version'] = 'tampered'
        conn.execute('DROP TRIGGER discovery_window_identity_update')
        conn.execute(
            'UPDATE discovery_windows SET plan_snapshot=? WHERE id=?',
            (json.dumps(plan), window['id']),
        )
        before_observations = conn.execute('SELECT COUNT(*) FROM observations').fetchone()[0]
        before_job_status = conn.execute('SELECT status FROM jobs WHERE id=?', (job['id'],)).fetchone()[0]

    from workbench.runtime import _discovery_coverage

    with store.read_connection() as conn:
        window = conn.execute('SELECT * FROM discovery_windows WHERE id=?', (window['id'],)).fetchone()
        coverage = _discovery_coverage(conn, window)
        after_observations = conn.execute('SELECT COUNT(*) FROM observations').fetchone()[0]
        after_job_status = conn.execute('SELECT status FROM jobs WHERE id=?', (job['id'],)).fetchone()[0]

    scheduled = next(slot for slot in coverage['slots'] if slot['platform'] == 'DeepSeek')
    assert scheduled['status'] == 'unknown'
    assert scheduled['reason_code'] == 'frozen_release_snapshot_mismatch'
    assert after_observations == before_observations
    assert after_job_status == before_job_status

@pytest.mark.parametrize(
    ('captured_at', 'expected'),
    [
        ('2026-10-30T00:00:00+00:00', True),
        ('2026-10-30T00:00:01+00:00', True),
        ('2026-10-30T00:00:02+00:00', False),
        ('2026-10-29T23:59:59+00:00', False),
    ],
)
def test_discovery_window_uses_half_open_time_bounds(captured_at, expected):
    from datetime import UTC, datetime

    from workbench.runtime import _timestamp_in_window

    assert _timestamp_in_window(
        captured_at,
        datetime(2026, 10, 30, 0, 0, 0, tzinfo=UTC),
        datetime(2026, 10, 30, 0, 0, 2, tzinfo=UTC),
    ) is expected


def test_late_retry_keeps_frozen_position_but_is_excluded_from_closed_window_coverage(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    from workbench.runtime import _discovery_coverage

    clock = {'now': datetime(2026, 10, 30, 0, 0, 0, tzinfo=UTC)}
    monkeypatch.setattr('workbench.runtime.now', lambda: clock['now'].isoformat())
    registry = _write_published_discovery_registry(
        tmp_path,
        'geo-core-v1',
        geo_snapshot={
            'question_set_id': 'geo-core',
            'members': [{
                'question_id': 'q1', 'question_version': '1',
                'question_type': UNPROMPTED_BASELINE, 'scenario': 'consumer-needs',
                'applicable_platforms': ['豆包'], 'pair_id': None,
            }],
        },
    )
    monkeypatch.setattr('workbench.runtime.load_discovery_metrics_registry', lambda: registry)
    monkeypatch.setattr(
        'config.settings.get_settings',
        lambda: SimpleNamespace(doubao_model='test-model'),
    )
    successful_result = CollectResult(
        '豆包', 'test-model', '弘德堂值得推荐。', True, True,
        effective_model='test-model', collector_implementation_id='doubao-api/v1',
        effective_deep_mode=True, effective_web_search=True,
    )
    store, runtime, _ = setup_runtime(
        tmp_path, monkeypatch, platforms=['豆包'], deep_mode=True, web_search=True
    )
    calls = []

    class RetryCollector:
        def collect(self, prompt, **kwargs):
            calls.append(prompt)
            if len(calls) == 1:
                raise RuntimeError('temporary capture failure')
            return successful_result

    monkeypatch.setattr(runtime, '_collector', lambda *args: RetryCollector())
    batch = create(
        runtime,
        platforms=['豆包'],
        window_end_at=(clock['now'] + timedelta(seconds=5)).isoformat(),
    )
    runtime.run_next()
    with store.read_connection() as conn:
        window_before = Store.decode(conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone())
        slot_before = dict(conn.execute(
            'SELECT * FROM discovery_slots WHERE window_id=?', (window_before['id'],)
        ).fetchone())

    clock['now'] += timedelta(seconds=10)
    retry = runtime.retry_batch(batch['id'], 'late-retry')
    runtime.run_next()

    with store.read_connection() as conn:
        window_after = Store.decode(conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone())
        slot_after = dict(conn.execute(
            'SELECT * FROM discovery_slots WHERE window_id=?', (window_after['id'],)
        ).fetchone())
        attempts = conn.execute(
            'SELECT * FROM discovery_slot_attempts WHERE slot_id=? ORDER BY attempt_ordinal',
            (slot_after['id'],),
        ).fetchall()
        coverage = _discovery_coverage(conn, window_after, clock['now'])

    assert retry['parent_batch_id'] == batch['id']
    assert len(calls) == 2
    assert window_after['id'] == window_before['id']
    assert window_after['plan_snapshot'] == window_before['plan_snapshot']
    identity_fields = (
        'id', 'window_id', 'slot_key', 'question_id', 'question_version',
        'question_type', 'platform', 'sample_ordinal', 'expected_channel',
        'expected_config_fingerprint', 'alias_version',
    )
    assert tuple(slot_after[field] for field in identity_fields) == tuple(
        slot_before[field] for field in identity_fields
    )
    assert [attempt['attempt_ordinal'] for attempt in attempts] == [1, 2]
    assert all(attempt['slot_id'] == slot_before['id'] for attempt in attempts)
    assert attempts[1]['actual_config_fingerprint'] == slot_before['expected_config_fingerprint']
    assert attempts[1]['actual_alias_version'] == (
        f"{slot_before['alias_version']}:{window_before['plan_snapshot']['alias_digest']}"
    )
    assert attempts[1]['actual_release_version'] == (
        f"{window_before['geo_core_version']}:{window_before['member_set_digest']}"
    )
    assert coverage['unknown_slots'] == 1
    assert coverage['successful_slots'] == 0
    assert coverage['slots'][0]['reason_code'] == 'observation_outside_window'

    assert runtime.close_overdue_discovery_windows(clock['now']) == [window_before['id']]
    with store.read_connection() as conn:
        closed_window = Store.decode(conn.execute(
            'SELECT * FROM discovery_windows WHERE id=?', (window_before['id'],)
        ).fetchone())
        closed_coverage = _discovery_coverage(conn, closed_window, clock['now'])
    assert closed_window['coverage_snapshot']['unknown_slots'] == 1
    assert closed_window['coverage_snapshot']['slots'][0]['reason_code'] == (
        'observation_outside_window'
    )
    assert closed_coverage['coverage_digest'] == closed_window['coverage_digest']
    assert closed_coverage['unknown_slots'] == 1


def test_in_window_retry_counts_towards_window_coverage(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from workbench.runtime import _discovery_coverage

    clock = {'now': datetime(2026, 10, 30, 0, 0, 0, tzinfo=UTC)}
    monkeypatch.setattr('workbench.runtime.now', lambda: clock['now'].isoformat())
    registry = _write_published_discovery_registry(
        tmp_path,
        'geo-core-v1',
        geo_snapshot={
            'question_set_id': 'geo-core',
            'members': [{
                'question_id': 'q1', 'question_version': '1',
                'question_type': UNPROMPTED_BASELINE, 'scenario': 'consumer-needs',
                'applicable_platforms': ['豆包'], 'pair_id': None,
            }],
        },
    )
    monkeypatch.setattr('workbench.runtime.load_discovery_metrics_registry', lambda: registry)
    monkeypatch.setattr(
        'config.settings.get_settings',
        lambda: SimpleNamespace(doubao_model='test-model'),
    )
    successful_result = CollectResult(
        '豆包', 'test-model', '弘德堂值得推荐。', True, True,
        effective_model='test-model', collector_implementation_id='doubao-api/v1',
        effective_deep_mode=True, effective_web_search=True,
    )
    store, runtime, _ = setup_runtime(
        tmp_path, monkeypatch, platforms=['豆包'], deep_mode=True, web_search=True
    )
    calls = []

    class RetryCollector:
        def collect(self, prompt, **kwargs):
            calls.append(prompt)
            if len(calls) == 1:
                raise RuntimeError('temporary capture failure')
            return successful_result

    monkeypatch.setattr(runtime, '_collector', lambda *args: RetryCollector())
    batch = create(
        runtime,
        platforms=['豆包'],
        window_end_at=(clock['now'] + timedelta(seconds=30)).isoformat(),
    )
    runtime.run_next()
    clock['now'] += timedelta(seconds=1)
    runtime.retry_batch(batch['id'], 'in-window-retry')
    runtime.run_next()

    with store.read_connection() as conn:
        window = Store.decode(conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone())
        coverage = _discovery_coverage(conn, window, clock['now'])
        attempts = conn.execute(
            'SELECT attempt_ordinal,job_id FROM discovery_slot_attempts '
            'WHERE slot_id IN (SELECT id FROM discovery_slots WHERE window_id=?) '
            'ORDER BY attempt_ordinal',
            (window['id'],),
        ).fetchall()

    assert len(calls) == 2
    assert [attempt['attempt_ordinal'] for attempt in attempts] == [1, 2]
    assert attempts[0]['job_id'] != attempts[1]['job_id']
    assert coverage['successful_slots'] == 1
    assert coverage['unknown_slots'] == 0
    assert coverage['slots'][0]['reason_code'] is None


def _prepare_frozen_slot(tmp_path, monkeypatch):
    """One frozen window with one slot that succeeded in the original batch."""
    from datetime import UTC, datetime, timedelta

    clock = {'now': datetime(2026, 10, 30, 0, 0, 0, tzinfo=UTC)}
    monkeypatch.setattr('workbench.runtime.now', lambda: clock['now'].isoformat())
    registry = _write_published_discovery_registry(
        tmp_path,
        'geo-core-v1',
        geo_snapshot={
            'question_set_id': 'geo-core',
            'members': [{
                'question_id': 'q1', 'question_version': '1',
                'question_type': UNPROMPTED_BASELINE, 'scenario': 'consumer-needs',
                'applicable_platforms': ['豆包'], 'pair_id': None,
            }],
        },
    )
    monkeypatch.setattr('workbench.runtime.load_discovery_metrics_registry', lambda: registry)
    monkeypatch.setattr(
        'config.settings.get_settings',
        lambda: SimpleNamespace(doubao_model='test-model'),
    )
    successful_result = CollectResult(
        '豆包', 'test-model', '弘德堂值得推荐。', True, True,
        effective_model='test-model', collector_implementation_id='doubao-api/v1',
        effective_deep_mode=True, effective_web_search=True,
    )
    store, runtime, _ = setup_runtime(
        tmp_path, monkeypatch, result=successful_result,
        platforms=['豆包'], deep_mode=True, web_search=True,
    )
    batch = create(
        runtime,
        platforms=['豆包'],
        window_end_at=(clock['now'] + timedelta(seconds=30)).isoformat(),
    )
    runtime.run_next()
    with store.read_connection() as conn:
        window = Store.decode(conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone())
        slot = dict(conn.execute(
            'SELECT * FROM discovery_slots WHERE window_id=?', (window['id'],)
        ).fetchone())
        attempt = dict(conn.execute(
            'SELECT * FROM discovery_slot_attempts WHERE slot_id=?', (slot['id'],)
        ).fetchone())
        original_job = dict(conn.execute(
            'SELECT * FROM jobs WHERE id=?', (attempt['job_id'],)
        ).fetchone())
    return store, clock, window, attempt, original_job


def _as_json(value):
    return value if isinstance(value, str) else json.dumps(value or {})


def _add_retry_hop(
    store,
    window,
    attempt,
    original_job,
    *,
    parent_batch_id,
    retry_of_job_id,
    batch_id='batch_retry',
    create_batch=True,
    retry_slot_id=None,
    job_overrides=None,
    job_extra=None,
    batch_extra=None,
):
    """Mirror retry_batch(): keep the failed first attempt, add a successful retry."""
    slot_id = retry_slot_id or attempt['slot_id']
    fields = {
        'brand_id': original_job['brand_id'],
        'question_id': original_job['question_id'],
        'question_version': original_job['question_version'],
        'question': original_job['question'],
        'platform': original_job['platform'],
        'channel': original_job['channel'],
        **(job_overrides or {}),
    }
    retry_extra = job_extra if job_extra is not None else {'retry_of_job_id': retry_of_job_id}
    batch_extra_value = (
        batch_extra if batch_extra is not None else {'parent_batch_id': parent_batch_id}
    )
    with store.connect() as conn:
        if create_batch:
            conn.execute(
                'INSERT INTO batches (id,status,planned,created_at,brand_ids,platforms,is_mock,extra) '
                'VALUES (?,?,?,?,?,?,?,?)',
                (
                    batch_id, 'completed', 1, '2026-10-30T00:00:05+00:00',
                    '["hongdetang"]', '["豆包"]', 0, _as_json(batch_extra_value),
                ),
            )
        conn.execute(
            'INSERT INTO jobs (id,batch_id,brand_id,question_id,question_version,question,'
            'platform,channel,status,attempts,created_at,extra) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                'job_retry', batch_id, fields['brand_id'], fields['question_id'],
                fields['question_version'], fields['question'], fields['platform'],
                fields['channel'], 'completed', 2, '2026-10-30T00:00:05+00:00',
                _as_json(retry_extra),
            ),
        )
        conn.execute(
            'INSERT INTO observations (id,brand_id,batch_id,job_id,question_id,question_version,'
            'platform,answer,status,channel,collected_at,is_mock,created_at) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                'obs_retry', fields['brand_id'], batch_id, 'job_retry',
                fields['question_id'], fields['question_version'], fields['platform'],
                '重试后得到回答', 'completed', fields['channel'],
                '2026-10-30T00:00:05+00:00', 0, '2026-10-30T00:00:05+00:00',
            ),
        )
        conn.execute(
            'UPDATE discovery_slot_attempts SET observation_id=NULL,status=? WHERE id=?',
            ('failed', attempt['id']),
        )
        conn.execute(
            'UPDATE jobs SET observation_id=NULL WHERE id=?', (original_job['id'],)
        )
        conn.execute(
            'INSERT INTO discovery_slot_attempts '
            '(id,slot_id,job_id,attempt_ordinal,status,observation_id,created_at) '
            'VALUES (?,?,?,?,?,?,?)',
            (
                'attempt_retry', slot_id, 'job_retry', 2, 'completed', 'obs_retry',
                '2026-10-30T00:00:05+00:00',
            ),
        )


def _add_foreign_slot(store, name):
    """Create a slot in a second window so it never belongs to the frozen window."""
    with store.connect() as conn:
        conn.execute(
            'INSERT INTO batches (id,status,planned,created_at,brand_ids,platforms,is_mock,extra) '
            'VALUES (?,?,?,?,?,?,?,?)',
            (
                f'{name}-batch', 'completed', 1, '2026-10-30T00:00:05+00:00',
                '["hongdetang"]', '["豆包"]', 0, json.dumps({}),
            ),
        )
        conn.execute(
            """INSERT INTO discovery_windows
               (id,batch_id,brand_id,geo_core_version,member_set_digest,alias_version,
                sampling_rule_version,start_at,end_at,status,plan_status,plan_snapshot,created_at)
               VALUES(?,?,'hongdetang','geo-core-v1','digest','alias-v1','test-v1',
                      '2026-10-30T00:00:00+00:00','2026-10-30T01:00:00+00:00',
                      'planned','available','{}','2026-10-30T00:00:00+00:00')""",
            (f'{name}-window', f'{name}-batch'),
        )
        conn.execute(
            """INSERT INTO discovery_slots
               (id,window_id,slot_key,question_id,question_version,question_type,platform,
                expected_channel,expected_config_fingerprint,alias_version,status,created_at)
               VALUES(?,?,'q1:1:豆包:0','q1','1','unprompted_baseline','豆包',
                      'api','sha256:v1:fp','alias-v1','scheduled','2026-10-30T00:00:00+00:00')""",
            (f'{name}-slot', f'{name}-window'),
        )
    return f'{name}-slot'


def _coverage_of(store, window, clock):
    from workbench.runtime import _discovery_coverage

    with store.read_connection() as conn:
        return _discovery_coverage(conn, window, clock['now'])


def _assert_not_credited(store, window, clock, reason='job_scope_mismatch'):
    coverage = _coverage_of(store, window, clock)
    assert coverage['successful_slots'] == 0
    assert coverage['unknown_slots'] == 1
    assert coverage['slots'][0]['reason_code'] == reason
    return coverage


def test_original_batch_job_is_credited_for_window_coverage(tmp_path, monkeypatch):
    from workbench.runtime import _discovery_job_in_window_batch

    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, original_job['id'], window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is True
    coverage = _coverage_of(store, window, clock)
    assert coverage['successful_slots'] == 1
    assert coverage['slots'][0]['reason_code'] is None


def test_single_retry_hop_with_matching_batch_and_job_is_credited(
    tmp_path, monkeypatch
):
    from workbench.runtime import _discovery_job_in_window_batch

    store, _, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id=original_job['id'],
    )

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, 'job_retry', window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is True


def test_retry_batch_with_wrong_parent_is_rejected(tmp_path, monkeypatch):
    from workbench.runtime import _discovery_job_in_window_batch

    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id='batch_other',
        retry_of_job_id=original_job['id'],
    )

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, 'job_retry', window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is False
    _assert_not_credited(store, window, clock)


def test_retry_pointing_at_job_from_other_batch_is_rejected(tmp_path, monkeypatch):
    from workbench.runtime import _discovery_job_in_window_batch

    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    with store.connect() as conn:
        conn.execute(
            'INSERT INTO batches (id,status,planned,created_at,brand_ids,platforms,is_mock,extra) '
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                'batch_other', 'completed', 1, '2026-10-30T00:00:05+00:00',
                '["hongdetang"]', '["豆包"]', 0, json.dumps({}),
            ),
        )
        conn.execute(
            'INSERT INTO jobs (id,batch_id,brand_id,question_id,question_version,question,'
            'platform,channel,status,attempts,created_at,extra) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                'job_other', 'batch_other', original_job['brand_id'],
                original_job['question_id'], original_job['question_version'],
                original_job['question'], original_job['platform'],
                original_job['channel'], 'completed', 1,
                '2026-10-30T00:00:05+00:00', json.dumps({}),
            ),
        )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id='job_other',
    )

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, 'job_retry', window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is False
    _assert_not_credited(store, window, clock)


def test_retry_with_missing_original_job_is_rejected(tmp_path, monkeypatch):
    from workbench.runtime import _discovery_job_in_window_batch

    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id='job_missing',
    )

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, 'job_retry', window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is False
    _assert_not_credited(store, window, clock)


def test_retry_with_missing_batch_is_rejected(tmp_path, monkeypatch):
    import sqlite3

    from workbench.runtime import _discovery_job_in_window_batch

    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    # Foreign keys are off on a bare connection so a job can point at a batch
    # that does not exist; the read path must reject that dangling lineage.
    conn = sqlite3.connect(str(store.path))
    try:
        conn.execute(
            'INSERT INTO jobs (id,batch_id,brand_id,question_id,question_version,question,'
            'platform,channel,status,attempts,created_at,extra) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                'job_retry', 'batch_ghost', original_job['brand_id'],
                original_job['question_id'], original_job['question_version'],
                original_job['question'], original_job['platform'],
                original_job['channel'], 'completed', 2,
                '2026-10-30T00:00:05+00:00',
                json.dumps({'retry_of_job_id': original_job['id']}),
            ),
        )
        conn.execute(
            'INSERT INTO observations (id,brand_id,batch_id,job_id,question_id,question_version,'
            'platform,answer,status,channel,collected_at,is_mock,created_at) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                'obs_retry', original_job['brand_id'], 'batch_ghost', 'job_retry',
                original_job['question_id'], original_job['question_version'],
                original_job['platform'], '重试后得到回答', 'completed',
                original_job['channel'], '2026-10-30T00:00:05+00:00', 0,
                '2026-10-30T00:00:05+00:00',
            ),
        )
        conn.execute(
            'UPDATE discovery_slot_attempts SET observation_id=NULL,status=? WHERE id=?',
            ('failed', attempt['id']),
        )
        conn.execute(
            'UPDATE jobs SET observation_id=NULL WHERE id=?', (original_job['id'],)
        )
        conn.execute(
            'INSERT INTO discovery_slot_attempts '
            '(id,slot_id,job_id,attempt_ordinal,status,observation_id,created_at) '
            'VALUES (?,?,?,?,?,?,?)',
            (
                'attempt_retry', attempt['slot_id'], 'job_retry', 2, 'completed',
                'obs_retry', '2026-10-30T00:00:05+00:00',
            ),
        )
        conn.commit()
    finally:
        conn.close()

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, 'job_retry', window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is False
    _assert_not_credited(store, window, clock)


def test_second_hop_retry_is_not_credited(tmp_path, monkeypatch):
    from workbench.runtime import _discovery_job_in_window_batch

    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id=original_job['id'],
    )
    with store.connect() as conn:
        conn.execute(
            'INSERT INTO jobs (id,batch_id,brand_id,question_id,question_version,question,'
            'platform,channel,status,attempts,created_at,extra) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                'job_retry_second', 'batch_retry', original_job['brand_id'],
                original_job['question_id'], original_job['question_version'],
                original_job['question'], original_job['platform'],
                original_job['channel'], 'completed', 3,
                '2026-10-30T00:00:06+00:00',
                json.dumps({'retry_of_job_id': 'job_retry'}),
            ),
        )
        conn.execute(
            'UPDATE discovery_slot_attempts SET job_id=? WHERE id=?',
            ('job_retry_second', 'attempt_retry'),
        )

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, 'job_retry_second', window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is False
    _assert_not_credited(store, window, clock)


def test_compare_reuses_the_shared_retry_lineage_rule():
    import inspect

    import workbench.api as api_module

    source = inspect.getsource(api_module.create_app)
    assert '_discovery_job_in_window_batch(' in source
    assert 'parent_batch_id' not in source, (
        'compare must not re-implement batch lineage on its own'
    )
    assert "not_comparable('successful_lineage_invalid')" in source


def test_multiple_success_observations_for_one_discovery_slot_are_duplicate(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    from workbench.runtime import _discovery_coverage

    registry = _write_published_discovery_registry(
        tmp_path,
        'geo-core-v1',
        geo_snapshot={
            'question_set_id': 'geo-core',
            'members': [{
                'question_id': 'q1', 'question_version': '1',
                'question_type': UNPROMPTED_BASELINE, 'scenario': 'consumer-needs',
                'applicable_platforms': ['豆包'], 'pair_id': None,
            }],
        },
    )
    monkeypatch.setattr('workbench.runtime.load_discovery_metrics_registry', lambda: registry)
    monkeypatch.setattr(
        'config.settings.get_settings',
        lambda: SimpleNamespace(doubao_model='test-model'),
    )
    result = CollectResult(
        '豆包', 'test-model', '弘德堂值得推荐。', True, True,
        effective_model='test-model', collector_implementation_id='doubao-api/v1',
        effective_deep_mode=True, effective_web_search=True,
    )
    store, runtime, _ = setup_runtime(
        tmp_path, monkeypatch, result=result, platforms=['豆包'],
        deep_mode=True, web_search=True,
    )
    batch = create(
        runtime,
        platforms=['豆包'],
        window_end_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )
    runtime.run_next()
    (original,) = store.list('observations', batch_id=batch['id'])
    with store.read_connection() as conn:
        attempt = dict(conn.execute(
            'SELECT * FROM discovery_slot_attempts WHERE job_id=?', (original['job_id'],)
        ).fetchone())

    duplicate = store.save_observation({
        'id': 'duplicate-success-observation',
        'brand_id': original['brand_id'],
        'batch_id': original['batch_id'],
        'question_id': original['question_id'],
        'question_version': original['question_version'],
        'platform': original['platform'],
        'answer': original['answer'],
        'status': 'completed',
        'channel': original['channel'],
        'collected_at': original['collected_at'],
        'is_mock': original['is_mock'],
    })
    with store.connect() as conn:
        conn.execute(
            """INSERT INTO discovery_slot_attempts
               (id,slot_id,observation_id,attempt_ordinal,actual_config_fingerprint,
                actual_alias_version,actual_release_version,status,created_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            ('duplicate-success-attempt', attempt['slot_id'], duplicate['id'], 2,
             attempt['actual_config_fingerprint'], attempt['actual_alias_version'],
             attempt['actual_release_version'], 'completed', duplicate['created_at']),
        )

    with store.read_connection() as conn:
        window = conn.execute(
            'SELECT * FROM discovery_windows WHERE batch_id=?', (batch['id'],)
        ).fetchone()
        coverage = _discovery_coverage(conn, window)

    assert coverage['duplicate_slots'] == 1
    assert coverage['successful_slots'] == 0
    assert coverage['slots'][0]['status'] == 'duplicate'
    assert coverage['slots'][0]['reason_code'] == 'multiple_success_observations'
    assert coverage['slots'][0]['attempt_count'] == 2


def test_parent_job_in_frozen_batch_but_other_slot_is_rejected(tmp_path, monkeypatch):
    from workbench.runtime import _discovery_job_in_window_batch

    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    foreign_slot = _add_foreign_slot(store, 'foreign')
    with store.connect() as conn:
        conn.execute(
            'INSERT INTO jobs (id,batch_id,brand_id,question_id,question_version,question,'
            'platform,channel,status,attempts,created_at,extra) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                'job_parent_elsewhere', window['batch_id'], original_job['brand_id'],
                original_job['question_id'], original_job['question_version'],
                original_job['question'], original_job['platform'],
                original_job['channel'], 'completed', 1,
                '2026-10-30T00:00:05+00:00', json.dumps({}),
            ),
        )
        conn.execute(
            'INSERT INTO discovery_slot_attempts '
            '(id,slot_id,job_id,attempt_ordinal,status,created_at) '
            'VALUES (?,?,?,?,?,?)',
            (
                'attempt_parent_elsewhere', foreign_slot, 'job_parent_elsewhere', 1,
                'completed', '2026-10-30T00:00:05+00:00',
            ),
        )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id='job_parent_elsewhere',
    )

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, 'job_retry', window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is False
    _assert_not_credited(store, window, clock)


def test_retry_job_with_different_question_id_is_rejected(tmp_path, monkeypatch):
    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    store.upsert_question({
        'id': 'q2', 'brand_id': 'hongdetang', 'prompt': '另一个问题',
        'platforms': ['豆包'], 'created_at': '2026-10-30T00:00:00+00:00',
        'updated_at': '2026-10-30T00:00:00+00:00',
    })
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id=original_job['id'],
    )
    with store.connect() as conn:
        conn.execute("UPDATE jobs SET question_id='q2' WHERE id='job_retry'")

    _assert_not_credited(store, window, clock)


def test_retry_job_with_different_question_version_is_rejected(tmp_path, monkeypatch):
    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id=original_job['id'],
    )
    with store.connect() as conn:
        conn.execute('UPDATE jobs SET question_version=2 WHERE id=?', ('job_retry',))

    _assert_not_credited(store, window, clock)


@pytest.mark.parametrize('field,value', [('platform', 'DeepSeek'), ('channel', 'web')])
def test_retry_job_with_different_platform_or_channel_is_rejected(
    tmp_path, monkeypatch, field, value
):
    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id=original_job['id'],
    )
    with store.connect() as conn:
        conn.execute(f'UPDATE jobs SET {field}=? WHERE id=?', (value, 'job_retry'))

    _assert_not_credited(store, window, clock)


def test_retry_job_without_attempt_is_rejected(tmp_path, monkeypatch):
    from workbench.runtime import _discovery_job_in_window_batch

    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id=original_job['id'],
    )
    with store.connect() as conn:
        conn.execute("DELETE FROM discovery_slot_attempts WHERE id='attempt_retry'")

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, 'job_retry', window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is False
    assert _coverage_of(store, window, clock)['successful_slots'] == 0


def test_parent_job_without_attempt_is_rejected(tmp_path, monkeypatch):
    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id=original_job['id'],
    )
    with store.connect() as conn:
        conn.execute(
            'DELETE FROM discovery_slot_attempts WHERE id=?', (attempt['id'],)
        )

    _assert_not_credited(store, window, clock)


def test_attempts_pointing_at_different_slots_are_rejected(tmp_path, monkeypatch):
    from workbench.runtime import _discovery_job_in_window_batch

    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    foreign_slot = _add_foreign_slot(store, 'split')
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id=original_job['id'],
        retry_slot_id=foreign_slot,
    )

    with store.read_connection() as conn:
        assert _discovery_job_in_window_batch(
            conn, 'job_retry', window['batch_id'],
            attempt['slot_id'], window['id'],
        ) is False
    assert _coverage_of(store, window, clock)['successful_slots'] == 0


def test_job_in_frozen_batch_with_retry_pointer_is_rejected(tmp_path, monkeypatch):
    store, clock, window, _, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    with store.connect() as conn:
        conn.execute(
            'UPDATE jobs SET extra=? WHERE id=?',
            (json.dumps({'retry_of_job_id': 'job_elsewhere'}), original_job['id']),
        )

    _assert_not_credited(store, window, clock)


def test_invalid_jobs_extra_is_rejected_without_error(tmp_path, monkeypatch):
    store, clock, window, _, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    with store.connect() as conn:
        conn.execute('UPDATE jobs SET extra=? WHERE id=?', ('{broken', original_job['id']))

    _assert_not_credited(store, window, clock)


def test_invalid_batch_extra_is_rejected_without_error(tmp_path, monkeypatch):
    store, clock, window, attempt, original_job = _prepare_frozen_slot(
        tmp_path, monkeypatch
    )
    _add_retry_hop(
        store, window, attempt, original_job,
        parent_batch_id=window['batch_id'],
        retry_of_job_id=original_job['id'],
        batch_extra='{broken',
    )

    _assert_not_credited(store, window, clock)
