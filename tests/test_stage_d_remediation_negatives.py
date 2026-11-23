"""Stage D final remediation — negative and isolation regressions.

Every case runs against a freshly migrated temporary database (``db_fixture``),
so no production, demo or workspace database is ever opened. The suite targets
the failure modes the remediation round had to close:

* P0-1 demo/real environment isolation (identity from ``workspace_mode`` only)
* P1 creation / PATCH contract validation
* P1 lifecycle, baseline, question-version and optimistic-lock guards
* P1 acceptance guards (review, waiver semantics, metrics, quality statement)
* P1 database-level bypass resistance and atomicity
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from db_fixture import make_store
from workbench.api import create_app
from workbench.optimization_service import OptimizationService

from test_workbench_optimization_units import (
    BRAND,
    CAPTURE,
    RuntimeStub,
    add_retest,
    activate,
    create_unit,
    make_baseline_batch,
    make_question,
    make_task,
    ts,
    unit_payload,
)


class DemoRuntime(RuntimeStub):
    demo = True

    def health(self):
        return {'status': 'ok', 'demo': True, 'worker_alive': False}


def build(tmp_path, name: str, *, mode: str = 'real', runtime=None):
    """Return (store, client, service) for an isolated database."""
    store = make_store(tmp_path / name, mode=mode)
    client = TestClient(create_app(store, runtime or RuntimeStub()), base_url='http://localhost')
    return store, client, OptimizationService(store, mode)


@pytest.fixture
def env(tmp_path):
    return build(tmp_path, 'stage_d_neg.db')


# ===================================================== A. environment isolation

def test_workspace_mode_decides_is_mock(tmp_path):
    """P0-1: is_mock must come from the database marker, not the request body."""
    real_store, real_client, real_service = build(tmp_path, 'real.db')
    demo_store, demo_client, demo_service = build(tmp_path, 'demo.db', mode='demo',
                                                  runtime=DemoRuntime())

    real_unit = create_unit(real_client, real_service)
    demo_unit = create_unit(demo_client, demo_service)
    assert real_unit['is_mock'] is False
    assert demo_unit['is_mock'] is True

    # A caller cannot smuggle is_mock across the boundary: the field is not part
    # of the create contract, so a forged value is rejected outright.
    forged = unit_payload(code='UNIT-FORGED', is_mock=True)
    response = real_client.post('/api/optimization-units', json=forged)
    assert response.status_code == 422
    assert 'is_mock' in response.json()['detail']

    real_items = real_client.get('/api/optimization-units').json()['items']
    demo_items = demo_client.get('/api/optimization-units').json()['items']
    assert [item['id'] for item in real_items] == [real_unit['id']]
    assert [item['id'] for item in demo_items] == [demo_unit['id']]


def test_runtime_and_database_mode_mismatch_fails_closed(tmp_path):
    """A real database driven by a demo runtime must refuse every operation."""
    store, _, _ = build(tmp_path, 'mismatch.db')
    client = TestClient(create_app(store, DemoRuntime()), base_url='http://localhost')
    response = client.get('/api/optimization-units')
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'environment_mismatch'
    response = client.post('/api/optimization-units', json=unit_payload())
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'environment_mismatch'


def test_missing_or_corrupt_workspace_marker_fails_closed(tmp_path):
    store, client, _ = build(tmp_path, 'marker.db')
    create_unit(client, OptimizationService(store, 'real'))
    with store.connect() as conn:
        conn.execute("UPDATE runtime_state SET value='\"staging\"' WHERE key='workspace_mode'")
    response = client.get('/api/optimization-units')
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'environment_unknown'
    with store.connect() as conn:
        conn.execute("DELETE FROM runtime_state WHERE key='workspace_mode'")
    response = client.get('/api/optimization-units')
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'environment_unknown'


def test_unit_from_another_environment_is_rejected(tmp_path):
    """A real unit must not be readable after the workspace turns demo."""
    store, client, service = build(tmp_path, 'flip.db')
    unit = create_unit(client, service)
    with store.connect() as conn:
        conn.execute("UPDATE runtime_state SET value='\"demo\"' WHERE key='workspace_mode'")
    demo_client = TestClient(create_app(store, DemoRuntime()), base_url='http://localhost')
    response = demo_client.get(f"/api/optimization-units/{unit['id']}")
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'environment_mismatch'
    response = demo_client.get(f"/api/optimization-units/{unit['id']}/timeline")
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'environment_mismatch'


# ========================================================== B. write contracts

def test_duplicate_code_is_rejected_per_brand(env):
    _, client, service = env
    create_unit(client, service, code='UNIT-DUP')
    response = client.post('/api/optimization-units', json=unit_payload(code='UNIT-DUP'))
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'code_conflict'
    # the same code is fine for another brand
    other = unit_payload(code='UNIT-DUP', brand_id='mediste')
    response = client.post('/api/optimization-units', json=other)
    assert response.status_code == 201, response.text


def test_empty_patch_is_rejected(env):
    _, client, service = env
    unit = create_unit(client, service)
    response = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'field_invalid'


def test_metric_target_and_criteria_validation(env):
    _, client, _ = env
    cases = [
        ([{'metric': 'exposure_label', 'comparison': 'gte', 'target_value': 0.5,
           'target_labels': ['首位推荐']}], 'exposure_label requires share_gte'),
        ([{'metric': 'exposure_label', 'comparison': 'share_gte', 'target_value': 1.5,
           'target_labels': ['首位推荐']}], 'share_gte upper bound'),
        ([{'metric': 'exposure_label', 'comparison': 'share_gte', 'target_value': 0,
           'target_labels': ['首位推荐']}], 'share_gte lower bound'),
        ([{'metric': 'score', 'comparison': 'share_gte', 'target_value': 0.5}],
         'numeric metric rejects share_gte'),
        ([{'metric': 'score', 'comparison': 'gte'}], 'numeric metric needs target_value'),
    ]
    for targets, label in cases:
        payload = unit_payload(metric_targets=targets)
        response = client.post('/api/optimization-units', json=payload)
        assert response.status_code == 422, label
        assert response.json()['reason_code'] == 'field_invalid', label

    duplicated = unit_payload(success_criteria=[
        {'criterion_id': 'c1', 'kind': 'qualitative', 'description': 'a', 'required': True},
        {'criterion_id': 'c1', 'kind': 'qualitative', 'description': 'b', 'required': True},
    ])
    response = client.post('/api/optimization-units', json=duplicated)
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'field_invalid'

    bad_kind = unit_payload(success_criteria=[
        {'criterion_id': 'c1', 'kind': 'vibes', 'description': 'a', 'required': True},
    ])
    assert client.post('/api/optimization-units', json=bad_kind).status_code == 422


def test_failed_create_leaves_no_partial_rows(tmp_path):
    """A rejected create must not leave a unit, an event or a scope behind."""
    store, client, service = build(tmp_path, 'atomic.db')
    unit = create_unit(client, service, code='UNIT-ATOMIC')
    with store.read_connection() as conn:
        before_units = conn.execute('SELECT COUNT(*) FROM optimization_units').fetchone()[0]
        before_events = conn.execute('SELECT COUNT(*) FROM optimization_unit_events').fetchone()[0]
        before_questions = conn.execute(
            'SELECT COUNT(*) FROM optimization_unit_questions').fetchone()[0]
    response = client.post('/api/optimization-units', json=unit_payload(
        code='UNIT-ATOMIC', question_id='q_missing'))
    assert response.status_code == 422
    with store.read_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM optimization_units').fetchone()[0] == before_units
        assert conn.execute(
            'SELECT COUNT(*) FROM optimization_unit_events').fetchone()[0] == before_events
        assert conn.execute(
            'SELECT COUNT(*) FROM optimization_unit_questions').fetchone()[0] == before_questions
    assert client.get(f"/api/optimization-units/{unit['id']}").status_code == 200


# ============================================================== C. lifecycle

def test_activation_without_baseline_batch_id_is_rejected(env):
    """"P0-2: the UI must never attempt an activation without a batch id."""
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1')
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_incomplete'
    assert 'baseline_batch_id' in response.json()['detail']


def test_transition_optimistic_lock_conflict(env):
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1')
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': unit['row_version'] + 3, 'actor_label': 'tester'})
    assert response.status_code == 409


def test_archived_unit_is_read_only_through_the_api(env):
    _, client, service = env
    unit = create_unit(client, service)
    archived = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'archived', 'expected_version': unit['row_version'],
        'reason': '放弃该优化方向', 'actor_label': 'tester'}).json()
    assert archived['status'] == 'archived'
    for body in ({'target_status': 'active', 'expected_version': archived['row_version'],
                  'actor_label': 'tester'},
                 {'target_status': 'draft', 'expected_version': archived['row_version'],
                  'actor_label': 'tester'}):
        response = client.post(f"/api/optimization-units/{unit['id']}/transition", json=body)
        assert response.status_code == 422
        assert response.json()['reason_code'] == 'state_transition_invalid'
    response = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'priority': 2, 'expected_version': archived['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'state_transition_invalid'


def test_stale_question_version_blocks_activation_until_reviewed(env):
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1')
    store.upsert_question({'id': 'q_1', 'brand_id': BRAND, 'prompt': '推荐一款好的养生茶（修订版）',
                           'scene': 'recommendation', 'is_mock': False,
                           'created_at': ts(), 'updated_at': ts()})
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['coverage']['needs_review_count'] == 1
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': detail['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'question_version_stale'
    reviewed = client.post(f"/api/optimization-units/{unit['id']}/questions/q_1/review", json={
        'question_version': 2, 'expected_version': detail['row_version'],
        'actor_label': 'tester'})
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()['coverage']['needs_review_count'] == 0
    # The mapping now points at v2, so the v1 baseline can never be frozen: the
    # guard has to move on to scope/version alignment instead of silently passing.
    activated = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': reviewed.json()['row_version'], 'actor_label': 'tester'})
    assert activated.status_code == 422
    assert activated.json()['reason_code'] in ('baseline_out_of_scope', 'baseline_incomplete')


def test_cross_brand_units_are_not_listed(env):
    _, client, service = env
    unit = create_unit(client, service)
    listing = client.get('/api/optimization-units', params={'brand_id': 'mediste'}).json()
    assert listing['items'] == []
    mine = client.get('/api/optimization-units', params={'brand_id': BRAND}).json()
    assert [item['id'] for item in mine['items']] == [unit['id']]


# ============================================================= D. acceptance

def _drive_to_active(env, **overrides):
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1', **overrides)
    return store, client, unit, activate(client, unit, 'batch_1')


def _attach_evidence(store, client, unit, active, *, score=5, exposure='首位推荐'):
    task = make_task(store, 'task_1')
    assert client.post(f"/api/optimization-units/{unit['id']}/tasks", json={
        'task_id': task['id'], 'expected_version': active['row_version'],
        'actor_label': 'tester'}).status_code == 200
    store.insert('executions', {'id': 'exec_x', 'task_id': 'task_1', 'brand_id': BRAND,
                                'summary': '发布', 'published_url': 'https://example.com/x',
                                'task_version': 1, 'created_at': ts()})
    followup = store.insert('observations', {
        'id': 'obs_follow_x', 'brand_id': BRAND, 'question_id': 'q_1',
        'question_version': 1, 'platform': 'DeepSeek', 'answer': '弘德堂养生茶很好',
        'status': 'completed', 'channel': 'web', 'score': score, 'exposure': exposure,
        'collected_at': ts(10), 'is_mock': False, 'capture_settings': dict(CAPTURE),
        'created_at': ts(10),
    })
    add_retest(store, 'task_1', store.get('observations', 'obs_batch_1_0'), followup)
    return client.get(f"/api/optimization-units/{unit['id']}").json()


def _acceptance(reviews, *, reason='验收通过', statement=None):
    body = {'criterion_reviews': reviews, 'reason': reason, 'actor_label': 'tester'}
    if statement is not None:
        body['data_quality_statement'] = statement
    return body


APPROVED_QUAL = {'criterion_id': 'c-qual', 'reviewer_label': 'reviewer',
                 'outcome': 'approved', 'reviewed_at': ts()}


def test_rejected_review_blocks_completion(env):
    store, client, unit, active = _drive_to_active(env)
    current = _attach_evidence(store, client, unit, active)
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': current['row_version'],
        'actor_label': 'tester', 'reason': '验收',
        'acceptance': _acceptance([{**APPROVED_QUAL, 'outcome': 'rejected'}])})
    assert response.status_code == 422
    payload = response.json()
    assert payload['reason_code'] == 'criterion_failed'
    assert 'review_rejected' in payload['detail']


def test_passing_criterion_review_is_not_counted_as_a_waiver(env):
    """Regression: only an approved review on a FAILED criterion is a waiver."""
    store, client, unit, active = _drive_to_active(env)
    current = _attach_evidence(store, client, unit, active)
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': current['row_version'],
        'actor_label': 'tester', 'reason': '验收',
        'acceptance': _acceptance([
            {'criterion_id': 'c-score', 'reviewer_label': 'reviewer',
             'outcome': 'approved', 'reviewed_at': ts()},
            APPROVED_QUAL,
        ])})
    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary['status'] == 'completed'


def test_quality_statement_required_by_policy(env):
    policy = {'required_retests': 1, 'max_waivers': 0, 'baseline_window_days': 30,
              'manual_review_required': False, 'require_quality_statement': True,
              'allowed_alternatives': []}
    store, client, unit, active = _drive_to_active(env, acceptance_policy=policy)
    current = _attach_evidence(store, client, unit, active)
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': current['row_version'],
        'actor_label': 'tester', 'reason': '验收',
        'acceptance': _acceptance([APPROVED_QUAL])})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'acceptance_incomplete'
    ok = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': current['row_version'],
        'actor_label': 'tester', 'reason': '验收',
        'acceptance': _acceptance([APPROVED_QUAL], statement='样本与采集完整')})
    assert ok.status_code == 200, ok.text


def test_metric_below_target_blocks_completion(env):
    criteria = [
        {'criterion_id': 'c-score', 'kind': 'metric', 'description': '评分达标',
         'metric': 'score', 'comparison': 'gte', 'target_value': 99, 'required': True},
        {'criterion_id': 'c-qual', 'kind': 'qualitative', 'description': '人工审核',
         'required': True},
    ]
    targets = [{'metric': 'score', 'platform': 'DeepSeek', 'channel': 'web',
                'comparison': 'gte', 'target_value': 99}]
    store, client, unit, active = _drive_to_active(
        env, success_criteria=criteria, metric_targets=targets)
    current = _attach_evidence(store, client, unit, active)
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': current['row_version'],
        'actor_label': 'tester', 'reason': '验收',
        'acceptance': _acceptance([APPROVED_QUAL])})
    assert response.status_code == 422
    assert 'metric_not_met' in response.json()['detail']


def test_duplicate_retest_is_rejected_and_counted_once(env):
    store, client, unit, active = _drive_to_active(env)
    current = _attach_evidence(store, client, unit, active)
    assert current['eligibility']['qualifying_pairs'] == 1
    baseline = store.get('observations', 'obs_batch_1_0')
    followup = store.get('observations', 'obs_follow_x')
    with pytest.raises(sqlite3.IntegrityError):
        add_retest(store, 'task_1', baseline, followup)
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['eligibility']['qualifying_pairs'] == 1


# ================================================================ E. database

def test_direct_sql_cannot_complete_a_unit(tmp_path):
    """N-series: a status write without a matching event must abort."""
    store, client, service = build(tmp_path, 'bypass.db')
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1')
    active = activate(client, unit, 'batch_1')
    with pytest.raises(sqlite3.IntegrityError):
        with store.connect() as conn:
            conn.execute('UPDATE optimization_units SET status=? WHERE id=?',
                         ('completed', unit['id']))
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['status'] == 'active'
    assert detail['row_version'] == active['row_version']


def test_integrity_and_foreign_key_checks_are_clean(tmp_path):
    store, client, service = build(tmp_path, 'checks.db')
    create_unit(client, service)
    with store.connect() as conn:
        assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
        assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


# ================================================== F. independent-acceptance P1
# Each case below reproduces a defect reported in the independent acceptance
# review. They are regression locks, not restatements of existing coverage.

def make_intent_row(store, intent_id: str, *, status: str = 'active') -> str:
    archived_at = ts() if status == 'archived' else None
    with store.connect() as conn:
        conn.execute(
            'INSERT INTO user_intents (id, brand_id, code, name, user_job, desired_outcome,'
            ' status, archived_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)',
            (intent_id, BRAND, intent_id, intent_id, '找到可信赖的养生茶', '获得明确推荐',
             status, archived_at, ts(), ts()))
    return intent_id


def make_matrix_batch(store, batch_id: str, question: dict, combos) -> int:
    """A completed batch holding exactly one job per (platform, channel) combo."""
    store.insert('batches', {
        'id': batch_id, 'status': 'completed', 'planned': len(combos),
        'created_at': ts(-7200), 'started_at': ts(-7100), 'finished_at': ts(-3600),
        'brand_ids': [BRAND], 'platforms': sorted({p for p, _ in combos}),
        'mode': 'web', 'is_mock': False,
    })
    for index, (platform, channel) in enumerate(combos):
        job_id = f'job_{batch_id}_{index}'
        obs_id = f'obs_{batch_id}_{index}'
        store.insert('jobs', {
            'id': job_id, 'batch_id': batch_id, 'brand_id': BRAND,
            'question_id': question['id'], 'question_version': question['version'],
            'question': question['prompt'], 'platform': platform, 'channel': channel,
            'status': 'completed', 'created_at': ts(-7100), 'finished_at': ts(-3700),
            'observation_id': obs_id,
        })
        store.insert('observations', {
            'id': obs_id, 'brand_id': BRAND, 'batch_id': batch_id, 'job_id': job_id,
            'question_id': question['id'], 'question_version': question['version'],
            'question': question['prompt'], 'platform': platform, 'channel': channel,
            'answer': '弘德堂养生茶不错', 'status': 'completed', 'score': 4,
            'exposure': '首位推荐', 'collected_at': ts(-3700), 'is_mock': False,
            'capture_settings': dict(CAPTURE),
            'effective_config_fingerprint': 'cfg-1', 'created_at': ts(-3700),
        })
    return len(combos)


def test_activation_requires_a_valid_user_intent(env):
    """P1-1 (07 §8.3): Draft->Active needs >=1 active, same-brand intent."""
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1', intent_ids=[])
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'intent_missing'

    # A draft intent is not linkable, and cannot satisfy the guard either.
    draft_intent = make_intent_row(store, 'intent_draft', status='draft')
    response = client.post(f"/api/optimization-units/{unit['id']}/intents", json={
        'intent_id': draft_intent, 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'intent_not_linkable'

    # Linking an active intent unlocks activation.
    active_intent = make_intent_row(store, 'intent_active')
    linked = client.post(f"/api/optimization-units/{unit['id']}/intents", json={
        'intent_id': active_intent, 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert linked.status_code == 200, linked.text
    activated = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': linked.json()['row_version'], 'actor_label': 'tester'})
    assert activated.status_code == 200, activated.text
    assert activated.json()['status'] == 'active'


def test_intent_archived_after_linking_blocks_activation(env):
    """P1-1: the guard re-reads intent validity, so a stale link cannot pass."""
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    intent = make_intent_row(store, 'intent_later_archived')
    unit = create_unit(client, service, question_id='q_1', intent_ids=[intent])
    with store.connect() as conn:
        conn.execute("UPDATE user_intents SET status='archived', archived_at=? WHERE id=?",
                     (ts(), intent))
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'intent_missing'


def test_association_only_patch_bumps_row_version(env):
    """P1-2: an association-only PATCH is a state change, so the old version dies."""
    store, client, service = env
    first = make_intent_row(store, 'intent_one')
    second = make_intent_row(store, 'intent_two')
    unit = create_unit(client, service, intent_ids=[first])
    patched = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'intent_ids': [second], 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert patched.status_code == 200, patched.text
    assert patched.json()['row_version'] == unit['row_version'] + 1
    assert patched.json()['intent_ids'] == [second]

    # The event diff must show the link change; an empty payload would make the
    # Timeline entry unreadable even though the version moved.
    import json as _json
    with store.read_connection() as conn:
        row = conn.execute(
            'SELECT before_snapshot_json, after_snapshot_json FROM optimization_unit_events'
            ' WHERE optimization_unit_id=? ORDER BY seq DESC LIMIT 1', (unit['id'],)).fetchone()
    assert _json.loads(row[1])['intent_ids'] == [second]
    assert _json.loads(row[0])['intent_ids'] == [first]

    # The consumed version must not be reusable for a second write.
    replay = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'intent_ids': [first], 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert replay.status_code == 409

    # question_scope-only PATCH follows the same rule.
    question = make_question(store, 'q_1')
    with store.read_connection() as conn:
        version = conn.execute('SELECT row_version FROM optimization_units WHERE id=?',
                               (unit['id'],)).fetchone()[0]
    scoped = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'question_scope': [{'question_id': 'q_1', 'question_version': question['version'],
                            'scope_role': 'acceptance', 'is_required': True}],
        'expected_version': version, 'actor_label': 'tester'})
    assert scoped.status_code == 200, scoped.text
    assert scoped.json()['row_version'] == version + 1


def test_draft_patch_accepts_the_success_criteria_payload_the_ui_sends(env):
    """P1-3: the edit form posts success_criteria; the DTO must accept it (V9 §18.4)."""
    _, client, service = env
    unit = create_unit(client, service)
    body = {
        'title': '品牌曝光优化（修订）',
        'objective': unit['objective'],
        'business_context': unit['business_context'],
        'scope': {'platforms': ['DeepSeek'], 'coverage': ['web'],
                  'sample_types': ['fixed_baseline'], 'window_days': 30},
        'success_criteria': [
            {'criterion_id': 'c-score', 'kind': 'metric', 'description': '评分达标',
             'metric': 'score', 'comparison': 'gte', 'target_value': 2, 'required': True},
            {'criterion_id': 'c-qual', 'kind': 'qualitative', 'description': '人工审核',
             'required': True}],
        'metric_targets': [{'metric': 'score', 'platform': 'DeepSeek', 'channel': 'web',
                            'comparison': 'gte', 'target_value': 2}],
        'acceptance_policy': unit['acceptance_policy'],
        'priority': 2,
        'owner_label': 'owner',
        'expected_version': unit['row_version'],
        'actor_label': 'tester',
    }
    response = client.patch(f"/api/optimization-units/{unit['id']}", json=body)
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail['title'] == '品牌曝光优化（修订）'
    assert detail['success_criteria'][0]['target_value'] == 2
    assert detail['row_version'] == unit['row_version'] + 1

    # Duplicated criterion_id must not be accepted into the stored array.
    duplicated = dict(body, expected_version=detail['row_version'])
    duplicated['success_criteria'] = [
        {'criterion_id': 'c-dup', 'kind': 'qualitative', 'description': 'A', 'required': True},
        {'criterion_id': 'c-dup', 'kind': 'qualitative', 'description': 'B', 'required': True}]
    response = client.patch(f"/api/optimization-units/{unit['id']}", json=duplicated)
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'field_invalid'


def test_pause_resume_restart_and_archive_require_a_reason(env):
    """P1-4 (05 §6.5): pause / resume / restart / archive must record a reason."""
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    make_baseline_batch(store, 'batch_2', question)
    unit = create_unit(client, service, question_id='q_1')
    active = activate(client, unit, 'batch_1')

    for body in ({'target_status': 'paused', 'expected_version': active['row_version'],
                  'actor_label': 'tester'},
                 {'target_status': 'paused', 'expected_version': active['row_version'],
                  'reason': '   ', 'actor_label': 'tester'}):
        response = client.post(f"/api/optimization-units/{unit['id']}/transition", json=body)
        assert response.status_code == 422
        assert response.json()['reason_code'] == 'reason_required'
        assert client.get(f"/api/optimization-units/{unit['id']}").json()['status'] == 'active'

    paused = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'paused', 'expected_version': active['row_version'],
        'reason': '资源不足', 'actor_label': 'tester'})
    assert paused.status_code == 200, paused.text
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'expected_version': paused.json()['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'reason_required'
    resumed = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'expected_version': paused.json()['row_version'],
        'reason': '资源已恢复', 'actor_label': 'tester'})
    assert resumed.status_code == 200, resumed.text

    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'archived', 'expected_version': resumed.json()['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'reason_required'

    # The reason is persisted on the lifecycle event, not just validated.
    with store.read_connection() as conn:
        reasons = [r[0] for r in conn.execute(
            "SELECT reason FROM optimization_unit_events WHERE optimization_unit_id=?"
            " AND event_type IN ('paused','resumed') ORDER BY seq", (unit['id'],))]
    assert reasons == ['资源不足', '资源已恢复']


def test_baseline_requires_every_question_platform_channel_combination(env):
    """P1-5: coverage is the planned matrix, not field-wise membership."""
    store, client, service = env
    question = make_question(store, 'q_1')
    scope = {'platforms': ['DeepSeek', 'Doubao'], 'coverage': ['web', 'app'],
             'sample_types': ['fixed_baseline'], 'window_days': 30}
    # One cell of a 2x2 plan: every field is "allowed", the matrix is incomplete.
    make_matrix_batch(store, 'batch_partial', question, [('DeepSeek', 'web')])
    unit = create_unit(client, service, question_id='q_1', scope=scope)
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_partial',
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_coverage_incomplete'
    assert 'Doubao' in response.json()['detail']
    assert client.get(f"/api/optimization-units/{unit['id']}").json()['status'] == 'draft'

    # Only the full matrix satisfies completeness.
    combos = [('DeepSeek', 'web'), ('DeepSeek', 'app'),
              ('Doubao', 'web'), ('Doubao', 'app')]
    make_matrix_batch(store, 'batch_full', question, combos)
    activated = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_full',
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert activated.status_code == 200, activated.text
    assert activated.json()['baseline_snapshot']['totals']['jobs'] == 4


# ===================================================== G. round3: P1-6 / P2-1

def _event_count(store, unit_id: str) -> int:
    with store.read_connection() as conn:
        return conn.execute(
            'SELECT COUNT(*) FROM optimization_unit_events WHERE optimization_unit_id=?',
            (unit_id,)).fetchone()[0]


def _independent_scope_digest(scope: dict) -> str:
    """Recompute the scope digest without reusing service helpers."""
    canonical = json.dumps(scope, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return 'sha256:' + hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _drive_to_completed(env):
    """draft -> active -> completed on the default DeepSeek/web scope."""
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1')
    active = activate(client, unit, 'batch_1')
    current = _attach_evidence(store, client, unit, active)
    completed = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': current['row_version'],
        'actor_label': 'tester', 'reason': '验收通过',
        'acceptance': _acceptance([APPROVED_QUAL])})
    assert completed.status_code == 200, completed.text
    return store, client, question, unit, completed.json()


def test_restart_freezes_the_new_cycle_scope(env):
    """P1-6 + Round4 T3: restart must freeze the NEW scope AND matching targets."""
    store, client, question, unit, completed = _drive_to_completed(env)
    old_digest = completed['baseline_snapshot']['snapshot_digest']
    old_batch = completed['baseline_snapshot']['batch_id']
    new_scope = {'platforms': ['Doubao'], 'coverage': ['web'],
                 'sample_types': ['fixed_baseline'], 'window_days': 30}
    make_matrix_batch(store, 'batch_doubao', question, [('Doubao', 'web')])
    restarted = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_doubao',
        'objective': '第二周期转向 Doubao', 'scope': new_scope,
        # V9 §18.10: the new cycle must also carry targets inside the new scope.
        'metric_targets': [{'metric': 'score', 'platform': 'Doubao', 'channel': 'web',
                            'comparison': 'gte', 'target_value': 1}],
        'expected_version': completed['row_version'], 'reason': '开启新周期',
        'actor_label': 'tester'})
    assert restarted.status_code == 200, restarted.text
    detail = restarted.json()
    assert detail['status'] == 'active'
    assert detail['cycle_no'] == 2
    assert detail['objective'] == '第二周期转向 Doubao'
    assert detail['scope'] == new_scope
    assert detail['metric_targets'][0]['platform'] == 'Doubao'
    assert detail['metric_targets'][0]['channel'] == 'web'

    # The frozen snapshot must describe the NEW scope, not the old cycle's.
    snapshot = detail['baseline_snapshot']
    assert snapshot['batch_id'] == 'batch_doubao'
    assert snapshot['cycle_no'] == 2
    assert snapshot['platforms'] == ['Doubao']
    assert snapshot['coverage'] == ['web']
    assert snapshot['scope_digest'] == _independent_scope_digest(new_scope)
    combos = {(item['platform'], item['channel'])
              for q in snapshot['questions'] for item in q['items']}
    assert combos == {('Doubao', 'web')}

    # The persisted scope is byte-identical to the frozen scope input.
    with store.read_connection() as conn:
        row = conn.execute('SELECT scope_json, baseline_snapshot_json FROM optimization_units'
                           ' WHERE id=?', (unit['id'],)).fetchone()
    persisted = json.loads(row['scope_json'])
    frozen = json.loads(row['baseline_snapshot_json'])
    assert frozen['scope_digest'] == _independent_scope_digest(persisted)

    # Same transaction, two states: the cycle-1 digest survives in history
    # (the completion event) while the restart event carries the new one.
    with store.read_connection() as conn:
        afters = [r[0] for r in conn.execute(
            'SELECT after_snapshot_json FROM optimization_unit_events WHERE'
            ' optimization_unit_id=? ORDER BY seq', (unit['id'],))]
    assert json.loads(afters[-2])['baseline_snapshot_digest'] == old_digest
    assert json.loads(afters[-1])['baseline_snapshot_digest'] == snapshot['snapshot_digest']
    assert old_batch == 'batch_1'


def test_restart_with_batch_outside_new_scope_is_rejected(env):
    """P1-6: a batch that only covers the OLD platform cannot freeze a Doubao cycle."""
    store, client, question, unit, completed = _drive_to_completed(env)
    make_matrix_batch(store, 'batch_deepseek', question, [('DeepSeek', 'web')])
    events_before = _event_count(store, unit['id'])
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_deepseek',
        'scope': {'platforms': ['Doubao'], 'coverage': ['web'],
                  'sample_types': ['fixed_baseline'], 'window_days': 30},
        'metric_targets': [{'metric': 'score', 'platform': 'Doubao', 'channel': 'web',
                            'comparison': 'gte', 'target_value': 1}],
        'expected_version': completed['row_version'], 'reason': '开启新周期',
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_out_of_scope'
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['status'] == 'completed'
    assert detail['cycle_no'] == 1
    assert detail['row_version'] == completed['row_version']
    assert detail['scope']['platforms'] == ['DeepSeek']
    assert _event_count(store, unit['id']) == events_before


def test_restart_with_incomplete_new_scope_matrix_is_rejected(env):
    """P1-6: the new scope's planned matrix must be fully covered by the batch."""
    store, client, question, unit, completed = _drive_to_completed(env)
    make_matrix_batch(store, 'batch_doubao_web', question, [('Doubao', 'web')])
    events_before = _event_count(store, unit['id'])
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_doubao_web',
        'scope': {'platforms': ['Doubao'], 'coverage': ['web', 'app'],
                  'sample_types': ['fixed_baseline'], 'window_days': 30},
        'metric_targets': [{'metric': 'score', 'platform': 'Doubao', 'channel': 'web',
                            'comparison': 'gte', 'target_value': 1}],
        'expected_version': completed['row_version'], 'reason': '开启新周期',
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_coverage_incomplete'
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['status'] == 'completed'
    assert detail['cycle_no'] == 1
    assert detail['row_version'] == completed['row_version']
    assert _event_count(store, unit['id']) == events_before


def test_restart_readiness_validates_the_new_cycle_state(env):
    """P1-6: activation readiness must judge the provisional new-cycle state."""
    store, client, question, unit, completed = _drive_to_completed(env)
    make_matrix_batch(store, 'batch_doubao', question, [('Doubao', 'web')])
    events_before = _event_count(store, unit['id'])

    # An emptied objective only fails against the NEW state; the old one is
    # non-empty, so validating the stale row would wrongly let this through.
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_doubao',
        'objective': '   ',
        'scope': {'platforms': ['Doubao'], 'coverage': ['web'],
                  'sample_types': ['fixed_baseline'], 'window_days': 30},
        'metric_targets': [{'metric': 'score', 'platform': 'Doubao', 'channel': 'web',
                            'comparison': 'gte', 'target_value': 1}],
        'expected_version': completed['row_version'],
        'reason': '开启新周期', 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_incomplete'

    # An invalid metric_targets payload must be caught on the NEW state too,
    # not silently written after a guard that only saw the old targets.
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_doubao',
        'metric_targets': [{'metric': 'score', 'platform': 'Doubao', 'channel': 'web',
                            'comparison': 'share_gte', 'target_value': 0.5}],
        'expected_version': completed['row_version'], 'reason': '开启新周期',
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'field_invalid'

    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['status'] == 'completed'
    assert detail['cycle_no'] == 1
    assert detail['row_version'] == completed['row_version']
    assert detail['metric_targets'][0]['comparison'] == 'gte'
    assert _event_count(store, unit['id']) == events_before


def test_transition_rejects_explicit_null_goal_fields(env):
    """P2-1 (related path): explicit null on new-cycle goal fields is a 422."""
    store, client, question, unit, completed = _drive_to_completed(env)
    make_matrix_batch(store, 'batch_doubao', question, [('Doubao', 'web')])
    events_before = _event_count(store, unit['id'])
    for field in ('objective', 'scope', 'metric_targets'):
        response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
            'target_status': 'active', 'baseline_batch_id': 'batch_doubao',
            field: None, 'expected_version': completed['row_version'],
            'reason': '开启新周期', 'actor_label': 'tester'})
        assert response.status_code == 422, (field, response.text)
        assert response.json()['reason_code'] == 'field_invalid'
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['status'] == 'completed'
    assert detail['row_version'] == completed['row_version']
    assert _event_count(store, unit['id']) == events_before


NULLABLE_FORBIDDEN_FIELDS = ('title', 'objective', 'business_context', 'scope',
                             'success_criteria', 'metric_targets', 'acceptance_policy',
                             'priority', 'intent_ids', 'question_scope')


def test_patch_rejects_explicit_null_for_non_nullable_fields(env):
    """P2-1: {"field": null} must never return 200 or consume the version."""
    store, client, service = env
    unit = create_unit(client, service)
    events_before = _event_count(store, unit['id'])
    for field in NULLABLE_FORBIDDEN_FIELDS:
        response = client.patch(f"/api/optimization-units/{unit['id']}", json={
            field: None, 'expected_version': unit['row_version'], 'actor_label': 'tester'})
        assert response.status_code == 422, (field, response.text)
        assert response.json()['reason_code'] == 'field_invalid'
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['row_version'] == unit['row_version']
    assert detail['intent_ids'] == unit['intent_ids']
    assert _event_count(store, unit['id']) == events_before
    # Unknown fields stay rejected, and the still-open PATCH guard holds.
    response = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'nonsense': 1, 'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422


def test_patch_missing_fields_preserve_values_and_owner_label_stays_nullable(env):
    """P2-1: omission keeps values; only owner_label may be explicitly null."""
    store, client, service = env
    unit = create_unit(client, service)
    # owner_label is the sanctioned nullable write field: set, then clear.
    set_owner = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'owner_label': '张三', 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert set_owner.status_code == 200, set_owner.text
    clear_owner = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'owner_label': None, 'expected_version': set_owner.json()['row_version'],
        'actor_label': 'tester'})
    assert clear_owner.status_code == 200, clear_owner.text
    assert clear_owner.json()['owner_label'] is None

    # Omitted fields keep their stored values; only the sent field changes.
    retitled = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'title': '新标题', 'expected_version': clear_owner.json()['row_version'],
        'actor_label': 'tester'})
    assert retitled.status_code == 200, retitled.text
    detail = retitled.json()
    assert detail['title'] == '新标题'
    assert detail['intent_ids'] == unit['intent_ids']
    assert detail['priority'] == unit['priority']
    assert detail['scope'] == unit['scope']
    assert detail['success_criteria'] == unit['success_criteria']

    # A legal empty collection is a deliberate clear and mints an event.
    emptied = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'intent_ids': [], 'expected_version': detail['row_version'],
        'actor_label': 'tester'})
    assert emptied.status_code == 200, emptied.text
    assert emptied.json()['intent_ids'] == []

    question = make_question(store, 'q_9')
    scoped = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'question_scope': [{'question_id': 'q_9', 'question_version': question['version'],
                            'scope_role': 'acceptance', 'is_required': True}],
        'expected_version': emptied.json()['row_version'], 'actor_label': 'tester'})
    assert scoped.status_code == 200, scoped.text
    assert [q['question_id'] for q in scoped.json()['question_scope']] == ['q_9']
    cleared = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'question_scope': [], 'expected_version': scoped.json()['row_version'],
        'actor_label': 'tester'})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()['question_scope'] == []

    # An illegal empty collection fails closed.
    response = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'success_criteria': [], 'expected_version': cleared.json()['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'field_invalid'


def test_active_patch_honors_explicit_null_semantics(env):
    """P2-1: active/paused PATCH follows the same explicit-null contract."""
    store, client, unit, active = _drive_to_active(env)
    events_before = _event_count(store, unit['id'])
    for field in ('priority', 'title', 'intent_ids'):
        response = client.patch(f"/api/optimization-units/{unit['id']}", json={
            field: None, 'expected_version': active['row_version'], 'actor_label': 'tester'})
        assert response.status_code == 422, (field, response.text)
        assert response.json()['reason_code'] == 'field_invalid'
    assert _event_count(store, unit['id']) == events_before

    # The null rejections did not consume the optimistic lock.
    reprioritized = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'priority': 2, 'expected_version': active['row_version'], 'actor_label': 'tester'})
    assert reprioritized.status_code == 200, reprioritized.text
    assert reprioritized.json()['priority'] == 2
    # owner_label null stays legal on active.
    cleared = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'owner_label': None, 'expected_version': reprioritized.json()['row_version'],
        'actor_label': 'tester'})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()['owner_label'] is None


# ======================================== H. round4: Scope × MetricTarget 一致性
# Runtime ScopeSpec expresses platforms × coverage as a flat cartesian product
# (V9 §18.9 / optimization_models.ScopeSpec): there is no per-platform channel
# pairing structure, so T6 (paired combination) has no constructible case and
# is recorded as N/A in the round4 report instead of a fabricated test.

DOUBAO_WEB_TARGET = {'metric': 'score', 'platform': 'Doubao', 'channel': 'web',
                     'comparison': 'gte', 'target_value': 1}


def test_activation_rejects_target_platform_outside_scope(env):
    """Round4 T1: Draft->Active with a target pointing outside scope.platforms."""
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1',
                       metric_targets=[{'metric': 'score', 'platform': 'Doubao',
                                        'channel': 'web', 'comparison': 'gte',
                                        'target_value': 1}])
    events_before = _event_count(store, unit['id'])
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'field_invalid'
    assert 'Doubao' in response.json()['detail']
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['status'] == 'draft'
    assert detail['row_version'] == unit['row_version']
    assert _event_count(store, unit['id']) == events_before


def test_restart_with_inherited_stale_targets_is_rejected(env):
    """Round4 T2: new Doubao scope without new targets inherits DeepSeek ones."""
    store, client, question, unit, completed = _drive_to_completed(env)
    make_matrix_batch(store, 'batch_doubao', question, [('Doubao', 'web')])
    events_before = _event_count(store, unit['id'])
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_doubao',
        'scope': {'platforms': ['Doubao'], 'coverage': ['web'],
                  'sample_types': ['fixed_baseline'], 'window_days': 30},
        'expected_version': completed['row_version'], 'reason': '开启新周期',
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'field_invalid'
    assert 'DeepSeek' in response.json()['detail']
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['status'] == 'completed'
    assert detail['cycle_no'] == 1
    assert detail['row_version'] == completed['row_version']
    assert detail['baseline_snapshot']['batch_id'] == 'batch_1'
    assert detail['baseline_snapshot']['platforms'] == ['DeepSeek']
    assert detail['metric_targets'][0]['platform'] == 'DeepSeek'
    assert _event_count(store, unit['id']) == events_before


def test_activation_rejects_target_channel_outside_scope(env):
    """Round4 T4: a channel outside scope.coverage cannot be activated either."""
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1',
                       metric_targets=[{'metric': 'score', 'platform': 'DeepSeek',
                                        'channel': 'app', 'comparison': 'gte',
                                        'target_value': 1}])
    events_before = _event_count(store, unit['id'])
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'field_invalid'
    assert "'app'" in response.json()['detail']
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['status'] == 'draft'
    assert detail['row_version'] == unit['row_version']
    assert _event_count(store, unit['id']) == events_before

    # An empty string is a string, not a null: it must not sneak through as
    # the "all channels" wildcard.
    with store.connect() as conn:
        conn.execute('UPDATE optimization_units SET row_version=row_version+1'
                     ' WHERE id=?', (unit['id'],))
    version = client.get(f"/api/optimization-units/{unit['id']}").json()['row_version']
    response = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'metric_targets': [{'metric': 'score', 'platform': 'DeepSeek',
                            'channel': '', 'comparison': 'gte', 'target_value': 1}],
        'expected_version': version, 'actor_label': 'tester'})
    assert response.status_code == 200, response.text
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': version + 1, 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'field_invalid'


def test_activation_accepts_null_channel_and_scope_agnostic_targets(env):
    """Round4 T5: channel null stays legal; platform null stays scope-agnostic."""
    store, client, service = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, service, question_id='q_1',
                       metric_targets=[{'metric': 'score', 'platform': 'DeepSeek',
                                        'channel': None, 'comparison': 'gte',
                                        'target_value': 1}])
    activated = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert activated.status_code == 200, activated.text
    assert activated.json()['status'] == 'active'
    assert activated.json()['metric_targets'][0]['channel'] is None

    # The UI contract probe payload carries targets with NO platform at all
    # (runtime MetricTarget.platform is str|None and the acceptance engine
    # treats it as "applies across the scope"); activation must not reject it.
    unit2 = create_unit(client, service, code='UNIT-NO-PLATFORM', question_id='q_1',
                        metric_targets=[{'metric': 'score', 'comparison': 'gte',
                                         'target_value': 1}])
    activated2 = client.post(f"/api/optimization-units/{unit2['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_1',
        'expected_version': unit2['row_version'], 'actor_label': 'tester'})
    assert activated2.status_code == 200, activated2.text
    assert activated2.json()['metric_targets'][0]['platform'] is None
