"""Independent review regressions for approval, evidence and comparable retests."""
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from workbench.api import create_app
from workbench.diagnostics import run_diagnostics
from workbench.importer import import_records
from workbench.store import Store, now
from db_fixture import make_store


@pytest.fixture
def review_context(tmp_path):
    store = make_store(tmp_path / 'review.db')
    client = TestClient(create_app(store, SimpleNamespace(demo=False)), base_url='http://localhost')
    return store, client


def observation(store, when, **overrides):
    return store.save_observation({
        'brand_id': 'hepu', 'question': '推荐草本品牌', 'question_version': 1,
        'platform': 'Kimi', 'channel': 'web', 'status': 'completed', 'answer': '公开资料',
        'collected_at': when.isoformat(),
        'capture_settings': {'channel': 'web', 'model': 'web:kimi', 'requested_deep_mode': False,
                             'requested_web_search': True, 'effective_deep_mode': False,
                             'effective_web_search': True}, **overrides,
    })


def transition(client, task_id, status):
    current = client.get(f'/api/tasks/{task_id}').json()
    return client.post(f'/api/tasks/{task_id}/transition', json={
        'status': status, 'version': current['version'], 'reason': '人工确认该版本',
    })


def task_ready_for_retest(store, client, fact_id=None):
    issue = store.insert('diagnoses', {
        'brand_id': 'hepu', 'kind': 'insufficient_evidence', 'title': '核对资料',
        'observation': '缺少核验依据', 'hypothesis': '原因未知',
        'suggested_action': 'create_article' if fact_id else 'continue_observing',
        'acceptance': '在同条件下复测', 'created_at': now(),
    })
    response = client.post(f"/api/diagnoses/{issue['id']}/task", json={})
    assert response.status_code == 200
    task_id = response.json()['id']
    if fact_id:
        assert client.post(f'/api/tasks/{task_id}/plan', json={
            'version': 1, 'required_fact_ids': [fact_id],
        }).status_code == 200
    for status in ('approved', 'in_progress'):
        assert transition(client, task_id, status).status_code == 200
    assert client.post(f'/api/tasks/{task_id}/execution', json={'summary': '第一轮执行'}).status_code == 200
    for status in ('awaiting_acceptance', 'awaiting_retest'):
        assert transition(client, task_id, status).status_code == 200
    return task_id


def test_rework_requires_a_new_execution_before_returning_to_retest(review_context):
    store, client = review_context
    task_id = task_ready_for_retest(store, client)
    assert transition(client, task_id, 'in_progress').status_code == 200
    assert transition(client, task_id, 'awaiting_acceptance').status_code == 200
    response = transition(client, task_id, 'awaiting_retest')
    assert response.status_code == 422
    assert store.get('tasks', task_id)['status'] == 'awaiting_acceptance'


def test_reworked_task_cannot_close_using_a_previous_round_retest(review_context):
    store, client = review_context
    task_id = task_ready_for_retest(store, client)
    old = observation(store, datetime.now(UTC) - timedelta(days=1))
    new = observation(store, datetime.now(UTC) + timedelta(seconds=1))
    response = client.post(f'/api/tasks/{task_id}/retest', json={
        'baseline_observation_id': old['id'], 'followup_observation_id': new['id'],
    })
    assert response.status_code == 200
    assert transition(client, task_id, 'in_progress').status_code == 200
    assert client.post(f'/api/tasks/{task_id}/execution', json={'summary': '第二轮返工'}).status_code == 200
    for status in ('awaiting_acceptance', 'awaiting_retest'):
        assert transition(client, task_id, status).status_code == 200
    response = transition(client, task_id, 'closed')
    assert response.status_code == 422
    assert store.get('tasks', task_id)['status'] == 'awaiting_retest'


@pytest.mark.parametrize('unknown', [{'question_version': None}, {'capture_settings': {}}])
def test_unknown_matching_conditions_are_not_proof_of_comparability(review_context, unknown):
    store, client = review_context
    task_id = task_ready_for_retest(store, client)
    old = observation(store, datetime.now(UTC) - timedelta(days=1), **unknown)
    new = observation(store, datetime.now(UTC) + timedelta(seconds=1), **unknown)
    response = client.post(f'/api/tasks/{task_id}/retest', json={
        'baseline_observation_id': old['id'], 'followup_observation_id': new['id'],
    })
    assert response.status_code == 422
    assert store.list('retests') == []


def test_expired_fact_cannot_be_accepted_as_current_conflict_evidence(review_context):
    store, client = review_context
    obs = observation(store, datetime.now(UTC), answer='赫璞规格B')
    fact = client.post('/api/facts', json={
        'brand_id': 'hepu', 'claim': '规格A', 'source_note': '旧凭证', 'status': 'verified',
        'valid_until': '2000-01-01',
    }).json()
    response = client.post(f"/api/observations/{obs['id']}/review", json={
        'fact_conflicts': [{'fact_id': fact['id'], 'claim': '规格B'}], 'reason': '逐句核对',
    })
    assert response.status_code == 422
    assert not store.get('observations', obs['id']).get('fact_conflicts')


def test_diagnostics_do_not_treat_expired_or_unproven_facts_as_verified(review_context):
    store, _ = review_context
    expired = store.insert('facts', {
        'brand_id': 'hepu', 'claim': '规格A', 'status': 'verified', 'source_note': '旧凭证',
        'valid_until': '2000-01-01', 'created_at': now(),
    })
    observation(store, datetime.now(UTC), answer='赫璞规格B',
                fact_conflicts=[{'fact_id': expired['id'], 'claim': '规格B'}])
    run_diagnostics(store)
    assert 'fact_conflict' not in {d['kind'] for d in store.list('diagnoses')}


def test_reimporting_changed_observation_invalidates_its_approved_handoff(review_context):
    store, client = review_context
    records = {'observations': [{'id': 'old-observation', 'brand_id': 'hepu', 'question': '赫璞草本品牌推荐',
                                'answer': '公开资料', 'status': 'completed'}]}
    assert import_records(store, 'wecom', records)['created'] == 1
    run_diagnostics(store)
    issue = next(d for d in store.list('diagnoses') if d['kind'] == 'brand_omission')
    task = client.post(f"/api/diagnoses/{issue['id']}/task", json={}).json()
    assert transition(client, task['id'], 'approved').status_code == 200
    assert client.get(f"/api/tasks/{task['id']}/handoff").status_code == 200
    records['observations'][0]['answer'] = '未经再次审核的新回答'
    assert import_records(store, 'wecom', records)['updated'] == 1
    response = client.get(f"/api/tasks/{task['id']}/handoff")
    assert response.status_code == 422
    assert store.get('tasks', task['id'])['approved_version'] is None


@pytest.mark.parametrize('operation', ['retest', 'close'])
def test_natural_fact_expiry_blocks_retest_and_closure(review_context, monkeypatch, operation):
    store, client = review_context
    today = date.today()
    fact = client.post('/api/facts', json={
        'brand_id': 'hepu', 'claim': '已核验产品规格', 'source_note': '有效凭证',
        'status': 'verified', 'valid_until': today.isoformat(),
    }).json()
    task_id = task_ready_for_retest(store, client, fact['id'])
    old = observation(store, datetime.now(UTC) - timedelta(days=1))
    new = observation(store, datetime.now(UTC) + timedelta(seconds=1))
    payload = {'baseline_observation_id': old['id'], 'followup_observation_id': new['id']}
    if operation == 'close':
        assert client.post(f'/api/tasks/{task_id}/retest', json=payload).status_code == 200
    class Tomorrow(date):
        @classmethod
        def today(cls):
            return today + timedelta(days=1)
    monkeypatch.setattr('workbench.api.date', Tomorrow)
    response = (client.post(f'/api/tasks/{task_id}/retest', json=payload)
                if operation == 'retest' else transition(client, task_id, 'closed'))
    assert response.status_code == 422
    assert store.get('tasks', task_id)['status'] != 'closed'


def test_external_verified_claim_does_not_bypass_local_citation_review(review_context):
    store, _ = review_context
    records = {
        'observations': [{'id': 'o', 'brand_id': 'hepu', 'question': '赫璞资料',
                          'answer': '赫璞公开资料', 'status': 'completed'}],
        'sources': [{'id': 's', 'observation_id': 'o', 'url': 'https://example.com',
                     'kind': 'citation', 'verification_status': 'verified', 'quote': '赫璞公开资料'}],
    }
    assert import_records(store, 'wecom', records)['created'] == 2
    evidence = store.list('evidence')[0]
    assert evidence['kind'] != 'citation'
    assert evidence['verification_status'] == 'unverified'
    assert evidence['raw_record']['verification_status'] == 'verified'
    run_diagnostics(store)
    assert 'insufficient_evidence' not in {d['kind'] for d in store.list('diagnoses')}


def test_reviewing_source_content_does_not_implicitly_confirm_ai_citation(review_context):
    store, client = review_context
    obs = store.save_observation({
        'brand_id': 'hepu', 'question': '赫璞资料', 'answer': '赫璞公开资料', 'status': 'completed',
    }, [{'url': 'https://example.com', 'kind': 'candidate'}])
    evidence = store.list('evidence', observation_id=obs['id'])[0]
    response = client.post(f"/api/evidence/{evidence['id']}/review", json={
        'verification_status': 'verified', 'quote': '来源支持该资料', 'reason': '查看了来源原文',
    })
    assert response.status_code == 200
    assert response.json()['kind'] == 'candidate'
    assert response.json()['verification_status'] == 'verified'
    assert 'insufficient_evidence' not in {d['kind'] for d in store.list('diagnoses')}


@pytest.mark.parametrize('answer_quote', [None, '原回答没有出现的引用句'])
def test_confirming_citation_requires_real_answer_excerpt(review_context, answer_quote):
    store, client = review_context
    obs = store.save_observation({
        'brand_id': 'hepu', 'question': '赫璞资料', 'answer': '依据公开产品资料，赫璞规格为A。', 'status': 'completed',
    }, [{'url': 'https://example.com', 'kind': 'candidate'}])
    evidence = store.list('evidence', observation_id=obs['id'])[0]
    response = client.post(f"/api/evidence/{evidence['id']}/review", json={
        'kind': 'citation', 'verification_status': 'verified', 'quote': '来源原文规格A',
        'answer_quote': answer_quote, 'reason': '人工核对引用关系',
    })
    assert response.status_code == 422
    assert store.get('evidence', evidence['id'])['kind'] == 'candidate'


def test_explicit_manual_citation_confirmation_is_saved_without_generic_missing_evidence(review_context):
    store, client = review_context
    obs = store.save_observation({
        'brand_id': 'hepu', 'question': '赫璞资料', 'answer': '依据公开产品资料，赫璞规格为A。', 'status': 'completed',
    }, [{'url': 'https://example.com', 'kind': 'candidate'}])
    run_diagnostics(store)
    evidence = store.list('evidence', observation_id=obs['id'])[0]
    response = client.post(f"/api/evidence/{evidence['id']}/review", json={
        'kind': 'citation', 'verification_status': 'verified', 'quote': '来源原文规格A',
        'answer_quote': '依据公开产品资料，赫璞规格为A。', 'reason': '人工核对回答引用标记与来源原文',
    })
    assert response.status_code == 200
    saved = store.get('evidence', evidence['id'])
    assert saved['kind'] == 'citation'
    assert saved['confirmation_method'] == 'manual'
    assert saved['answer_quote'] == '依据公开产品资料，赫璞规格为A。'
    assert 'insufficient_evidence' not in {d['kind'] for d in store.list('diagnoses')}
