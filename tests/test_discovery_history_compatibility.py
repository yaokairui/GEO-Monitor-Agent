"""Historical data without any Discovery metadata must stay unknown, not rewritten.

Covers OpenSpec 3.1: a database that only has legacy batches, jobs and
observations (no window, plan, question-set version, alias version or config
fingerprint) must keep those rows untouched and must not gain invented versions
or a fabricated coverage success.
"""

import hashlib
import json

from fastapi.testclient import TestClient

from core.discovery_metrics_registry import load_discovery_metrics_registry
from workbench.api import create_app
from workbench.store import Store
from db_fixture import make_store


class RuntimeStub:
    demo = False

    def health(self):
        return {'status': 'ok', 'demo': False, 'worker_alive': False}

    def capabilities(self):
        return {'platforms': [], 'scenes': [], 'questions_count': 0}


def _published_registry(tmp_path):
    snapshot = {
        'question_set_id': 'geo-core',
        'members': [
            {
                'question_id': 'legacy-q1',
                'question_version': '1',
                'question_type': 'unprompted_baseline',
                'scenario': 'recommendation',
                'applicable_platforms': ['DeepSeek'],
                'pair_id': None,
            }
        ],
    }
    alias_snapshot = {
        'published_at': '2026-10-01T00:00:00+00:00',
        'aliases': [
            {
                'value': 'HEPU',
                'source': 'brand-approved',
                'review_status': 'approved',
                'effective_at': '2026-09-01T00:00:00+00:00',
            }
        ],
    }
    brands = [
        {
            'brand_id': brand_id,
            'active_geo_core_version': None,
            'active_alias_version': None,
            'active_exploration_queue_version': None,
        }
        for brand_id in ('hongdetang', 'hepu', 'mediste')
    ]
    brand = next(item for item in brands if item['brand_id'] == 'hepu')
    for release_type, pointer, payload in (
        ('geo_core', 'active_geo_core_version', snapshot),
        ('alias', 'active_alias_version', alias_snapshot),
    ):
        version = f'{release_type}-v1'
        envelope = {
            'schema_version': 1,
            'brand_id': 'hepu',
            'release_type': release_type,
            'version': version,
            'snapshot': payload,
        }
        encoded = json.dumps(
            envelope, ensure_ascii=False, sort_keys=True, separators=(',', ':')
        ).encode('utf-8')
        path = (
            tmp_path / 'discovery_metrics_releases' / 'hepu'
            / release_type / f'{version}.json'
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encoded)
        brand[pointer] = {
            'version': version,
            'snapshot_sha256': hashlib.sha256(encoded).hexdigest(),
        }
    registry_path = tmp_path / 'registry.json'
    registry_path.write_text(
        json.dumps({
            'schema_version': 1,
            'registry_revision': 'history-compatibility',
            'brands': brands,
        }),
        encoding='utf-8',
    )
    return load_discovery_metrics_registry(registry_path)


def _legacy_store(tmp_path):
    store = make_store(tmp_path / 'legacy.db')
    store.upsert_question({
        'id': 'legacy-q1',
        'brand_id': 'hepu',
        'prompt': '旧问题',
        'platforms': ['DeepSeek'],
        'created_at': '2026-10-01T00:00:00+00:00',
        'updated_at': '2026-10-01T00:00:00+00:00',
    })
    store.insert(
        'batches',
        {
            'id': 'legacy-batch',
            'status': 'completed',
            'planned': 2,
            'completed': 1,
            'failed': 1,
            'created_at': '2026-10-02T00:00:00+00:00',
            'brand_ids': ['hepu'],
            'platforms': ['DeepSeek'],
            'is_mock': False,
        },
    )
    store.insert(
        'jobs',
        {
            'id': 'legacy-job',
            'batch_id': 'legacy-batch',
            'brand_id': 'hepu',
            'question_id': 'legacy-q1',
            'question_version': 1,
            'question': '旧问题',
            'platform': 'DeepSeek',
            'channel': 'api',
            'status': 'completed',
            'created_at': '2026-10-02T00:00:00+00:00',
        },
    )
    store.save_observation({
        'id': 'obs_legacy_success',
        'brand_id': 'hepu',
        'batch_id': 'legacy-batch',
        'job_id': 'legacy-job',
        'question_id': 'legacy-q1',
        'question_version': 1,
        'question': '旧问题',
        'status': 'completed',
        'answer': '旧回答里提到 HEPU',
        'platform': 'DeepSeek',
        'channel': 'api',
        'collected_at': '2026-10-02T00:10:00+00:00',
        'is_mock': False,
        'extra': {
            'discovery_binding_status': 'bound',
            'alias_version': 'alias-v1',
            'geo_core_version': 'geo_core-v1',
        },
    })
    store.save_observation({
        'id': 'obs_legacy_failed',
        'brand_id': 'hepu',
        'batch_id': 'legacy-batch',
        'job_id': 'legacy-job',
        'question_id': 'legacy-q1',
        'question_version': 1,
        'question': '旧问题',
        'status': 'failed',
        'answer': '',
        'error': '采集超时',
        'platform': 'DeepSeek',
        'channel': 'api',
        'collected_at': '2026-10-02T00:20:00+00:00',
        'is_mock': False,
        'extra': {
            'failure_stage': 'capture',
            'error_code': 'timeout',
        },
    })
    return store


def _snapshot(store):
    with store.read_connection() as conn:
        observations = {
            row['id']: (
                row['status'],
                row['answer'],
                json.loads(row['extra']),
            )
            for row in conn.execute(
                'SELECT id,status,answer,extra FROM observations ORDER BY id'
            )
        }
        batches = {
            row['id']: row['status']
            for row in conn.execute('SELECT id,status FROM batches ORDER BY id')
        }
        jobs = {
            row['id']: row['status']
            for row in conn.execute('SELECT id,status FROM jobs ORDER BY id')
        }
        windows = conn.execute('SELECT COUNT(*) FROM discovery_windows').fetchone()[0]
        slots = conn.execute('SELECT COUNT(*) FROM discovery_slots').fetchone()[0]
        questions = conn.execute('SELECT COUNT(*) FROM questions').fetchone()[0]
    return {
        'observations': observations,
        'batches': batches,
        'jobs': jobs,
        'windows': windows,
        'slots': slots,
        'questions': questions,
    }


def test_legacy_records_without_discovery_metadata_stay_unknown(tmp_path, monkeypatch):
    import workbench.api as api_module

    registry = _published_registry(tmp_path)
    monkeypatch.setattr(
        api_module, 'load_discovery_metrics_registry', lambda: registry
    )
    store = _legacy_store(tmp_path)
    before = _snapshot(store)
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')

    response = client.get('/api/discovery/metrics', params={'brand_id': 'hepu'})
    assert response.status_code == 200
    payload = response.json()

    # No frozen release identity on the legacy rows: never reported as ready.
    assert payload['status'] in {'not_comparable', 'insufficient_data', 'not_published'}
    assert payload['status'] != 'ready'
    if payload['metrics'] is not None:
        for metric in payload['metrics'].values():
            assert metric['rate'] is None
    missing_identity = {
        'question_type_missing',
        'geo_core_version_missing',
        'alias_version_missing',
        'config_fingerprint_missing',
        'source_identity_unknown',
        'question_type_missing_or_invalid',
    }
    assert missing_identity & set(payload['data_quality']['reason_codes']), (
        payload['data_quality']
    )

    # No window was invented for historical rows and nothing is credited.
    windows = client.get('/api/discovery/windows', params={'brand_id': 'hepu'}).json()
    assert windows['items'] == []
    coverage = client.get('/api/discovery/windows/legacy-batch/coverage')
    assert coverage.status_code == 404

    after = _snapshot(store)
    assert after['observations'] == before['observations']
    assert after['batches'] == before['batches']
    assert after['jobs'] == before['jobs']
    assert after['windows'] == 0
    assert after['slots'] == 0
    assert after['questions'] == before['questions']
    assert after['observations']['obs_legacy_failed'] == (
        'failed',
        '',
        {'failure_stage': 'capture', 'error_code': 'timeout'},
    )
    assert after['observations']['obs_legacy_success'][1] == '旧回答里提到 HEPU'
    assert after['observations']['obs_legacy_success'][2] == {
        'discovery_binding_status': 'bound',
        'alias_version': 'alias-v1',
        'geo_core_version': 'geo_core-v1',
    }


def test_legacy_overview_endpoint_still_reports_counts(tmp_path):
    store = _legacy_store(tmp_path)
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')

    response = client.get('/api/overview', params={'brand_id': 'hepu'})

    assert response.status_code == 200
    payload = response.json()
    assert payload['demo'] is False
    assert payload['metrics']['valid_samples'] == 1
    assert payload['metrics']['mention_rate'] == 1.0
