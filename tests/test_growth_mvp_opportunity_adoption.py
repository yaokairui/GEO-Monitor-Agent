"""First growth slice: projection freshness and atomic Unit adoption."""
from __future__ import annotations

from db_fixture import make_store
from fastapi.testclient import TestClient
from test_workbench_api import (
    DemoRuntime,
    RuntimeStub,
    _add_discovery_task_observation,
    _prepare_discovery_task_client,
    _write_metrics_registry,
)
from test_workbench_optimization_units import create_unit

import workbench.api as api_module
from core.discovery_metrics_registry import load_discovery_metrics_registry
from workbench.api import create_app
from workbench.optimization_service import OptimizationService


def _brand_absence(client):
    response = client.get('/api/discovery/opportunities', params={'brand_id': 'hepu'})
    assert response.status_code == 200, response.text
    opportunity = next((item for item in response.json()['opportunities']
                        if item['type'] == 'brand_absence'), None)
    assert opportunity is not None, response.json()
    return opportunity


def test_projection_digest_is_published_and_rejects_expired_adoption(monkeypatch, tmp_path):
    store, client = _prepare_discovery_task_client(monkeypatch, tmp_path)
    _add_discovery_task_observation(store, 'obs_growth_digest', '回答没有提及目标品牌。')

    opportunity = _brand_absence(client)
    assert opportunity['projection_digest'].startswith('sha256:')
    assert len(opportunity['projection_digest']) == 71
    _add_discovery_task_observation(
        store, 'obs_growth_digest_changed', '这是新增样本，投影证据随之变化。'
    )

    response = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={
            'action_type': 'continue_observing',
            'expected_projection_digest': opportunity['projection_digest'],
        },
    )

    assert response.status_code == 409
    assert store.list('tasks', 'hepu') == []


def test_adoption_requires_a_well_formed_projection_digest(monkeypatch, tmp_path):
    store, client = _prepare_discovery_task_client(monkeypatch, tmp_path)
    _add_discovery_task_observation(store, 'obs_growth_digest_required', '回答没有提及目标品牌。')
    opportunity = _brand_absence(client)

    response = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={'action_type': 'continue_observing'},
    )

    assert response.status_code == 422
    assert store.list('tasks', 'hepu') == []


def test_cross_brand_unit_rejects_adoption_without_partial_task_or_snapshot(
    monkeypatch, tmp_path
):
    store, client = _prepare_discovery_task_client(monkeypatch, tmp_path)
    _add_discovery_task_observation(store, 'obs_growth_cross_brand', '回答没有提及目标品牌。')
    opportunity = _brand_absence(client)
    unit = create_unit(
        client,
        OptimizationService(store, 'real'),
        code='OTHER-BRAND-UNIT',
        brand_id='mediste',
        intent_ids=[],
    )

    response = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={
            'action_type': 'continue_observing',
            'expected_projection_digest': opportunity['projection_digest'],
            'optimization_unit_id': unit['id'],
        },
    )

    assert response.status_code == 422
    assert response.json()['reason_code'] == 'identity_mismatch'
    assert store.list('tasks', 'hepu') == []
    with store.read_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM task_optimization_unit_links').fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM optimization_unit_events WHERE event_type='tasks_linked'").fetchone()[0] == 0


def test_association_write_failure_rolls_back_task_snapshot_and_event(
    monkeypatch, tmp_path
):
    store, client = _prepare_discovery_task_client(monkeypatch, tmp_path)
    _add_discovery_task_observation(store, 'obs_growth_rollback', '回答没有提及目标品牌。')
    opportunity = _brand_absence(client)
    unit = create_unit(
        client, OptimizationService(store, 'real'), code='ROLLBACK-UNIT'
    )
    with store.connect() as conn:
        conn.execute(
            "CREATE TRIGGER reject_growth_link BEFORE INSERT ON task_optimization_unit_links "
            "BEGIN SELECT RAISE(ABORT, 'simulated link write failure'); END"
        )

    response = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={
            'action_type': 'continue_observing',
            'expected_projection_digest': opportunity['projection_digest'],
            'optimization_unit_id': unit['id'],
        },
    )

    assert response.status_code == 503
    assert store.list('tasks', 'hepu') == []
    with store.read_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM task_optimization_unit_links').fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM optimization_unit_events WHERE event_type='tasks_linked'"
        ).fetchone()[0] == 0


def test_runtime_environment_mismatch_rolls_back_demo_opportunity_adoption(
    monkeypatch, tmp_path
):
    registry_path = _write_metrics_registry(tmp_path, published=True)
    monkeypatch.setattr(
        api_module,
        'load_discovery_metrics_registry',
        lambda: load_discovery_metrics_registry(registry_path),
    )
    store = make_store(tmp_path / 'real-workspace.db', mode='real')
    store.upsert_question({
        'id': 'q-u', 'brand_id': 'hepu', 'prompt': '消费者如何选择产品？',
        'platforms': ['DeepSeek'], 'is_mock': True,
        'created_at': '2026-10-01T00:00:00+00:00',
        'updated_at': '2026-10-01T00:00:00+00:00',
    })
    store.save_observation({
        'id': 'obs_growth_demo_scope', 'brand_id': 'hepu', 'question_id': 'q-u',
        'question': '消费者如何选择产品？', 'question_version': '1',
        'question_type': 'unprompted_baseline', 'status': 'completed',
        'answer': '回答没有提及目标品牌。', 'platform': 'DeepSeek', 'channel': 'api',
        'geo_core_version': 'geo_core-v1', 'alias_version': 'alias-v1',
        'effective_config_fingerprint': 'sha256:v1:' + 'a' * 64,
        'capture_settings': {'mode': 'api', 'web_search': False},
        'collected_at': '2026-10-29T00:00:00+00:00', 'is_mock': True,
    })
    real_client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
    unit = create_unit(
        real_client, OptimizationService(store, 'real'), code='REAL-UNIT'
    )
    demo_opportunity = {
        'id': 'growth-demo-opportunity',
        'type': 'brand_absence',
        'brand_id': 'hepu',
        'title': '模拟样本机会',
        'evidence_level': 'verified',
        'priority': 'medium',
        'scope': {},
        'evidence': {
            'complete': True,
            'mapping_status': 'complete',
            'denominator': 1,
            'observation_ids': ['obs_growth_demo_scope'],
        },
        'acceptance': {'method': '复测后核验'},
    }
    monkeypatch.setattr(
        api_module,
        'build_brand_absence_opportunities',
        lambda **kwargs: {'opportunities': [dict(demo_opportunity)]},
    )
    demo_client = TestClient(create_app(store, DemoRuntime()), base_url='http://localhost')
    opportunity = _brand_absence(demo_client)

    response = demo_client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={
            'action_type': 'continue_observing',
            'expected_projection_digest': opportunity['projection_digest'],
            'optimization_unit_id': unit['id'],
        },
    )

    assert response.status_code == 422
    assert response.json()['reason_code'] == 'environment_mismatch'
    assert store.list('tasks', 'hepu', include_mock=True) == []
    with store.read_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM task_optimization_unit_links').fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM optimization_unit_events WHERE event_type='tasks_linked'"
        ).fetchone()[0] == 0


def test_opportunity_task_and_unit_link_commit_as_one_replayable_operation(
    monkeypatch, tmp_path
):
    store, client = _prepare_discovery_task_client(monkeypatch, tmp_path)
    _add_discovery_task_observation(store, 'obs_growth_link', '回答没有提及目标品牌。')
    opportunity = _brand_absence(client)
    service = OptimizationService(store, 'real')
    unit = create_unit(client, service, code='GROWTH-MVP-UNIT')
    body = {
        'action_type': 'continue_observing',
        'expected_projection_digest': opportunity['projection_digest'],
        'optimization_unit_id': unit['id'],
    }

    response = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json=body,
    )

    assert response.status_code == 200, response.text
    task = response.json()
    assert task['discovery_opportunity']['projection_digest'] == opportunity['projection_digest']
    with store.read_connection() as conn:
        link = conn.execute(
            'SELECT brand_id,task_id,optimization_unit_id FROM task_optimization_unit_links'
        ).fetchone()
        events = conn.execute(
            "SELECT event_type FROM optimization_unit_events WHERE optimization_unit_id=?",
            (unit['id'],),
        ).fetchall()
        assert dict(link) == {
            'brand_id': 'hepu', 'task_id': task['id'], 'optimization_unit_id': unit['id']
        }
        assert [row['event_type'] for row in events] == ['created', 'tasks_linked']

    other_unit = create_unit(
        client, service, code='ALTERNATE-GROWTH-UNIT'
    )
    changed_target = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json={**body, 'optimization_unit_id': other_unit['id']},
    )
    assert changed_target.status_code == 409
    assert len(store.list('tasks', 'hepu')) == 1
    with store.read_connection() as conn:
        assert conn.execute(
            'SELECT optimization_unit_id FROM task_optimization_unit_links WHERE task_id=?',
            (task['id'],),
        ).fetchone()['optimization_unit_id'] == unit['id']

    replay = client.post(
        f"/api/discovery/opportunities/{opportunity['id']}/task",
        params={'brand_id': 'hepu'},
        json=body,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()['id'] == task['id']
    assert len(store.list('tasks', 'hepu')) == 1
    with store.read_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM task_optimization_unit_links').fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM optimization_unit_events WHERE event_type='tasks_linked'"
        ).fetchone()[0] == 1

