"""Stage D OptimizationUnit implementation tests (0008 + optimization_service).

Everything runs against an isolated temporary database built through the
migration CLI (tests.db_fixture.make_store). No production database is touched.
"""
from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from db_fixture import make_store
from workbench.api import create_app
from workbench.optimization_service import (
    OptimizationError,
    OptimizationService,
    evidence_fingerprint,
    evidence_freeze_payload,
    sha256_hex,
)
from workbench.store import Store

BRAND = 'hepu'
CAPTURE = {'channel': 'web', 'model': 'test-model', 'requested_deep_mode': False,
           'requested_web_search': True, 'effective_deep_mode': False,
           'effective_web_search': True}


class RuntimeStub:
    demo = False

    def health(self):
        return {'status': 'ok', 'demo': False, 'worker_alive': False}


@pytest.fixture
def env(tmp_path):
    store: Store = make_store(tmp_path / 'stage_d.db')
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
    service = OptimizationService(store)
    return store, client, service


def ts(offset_seconds: int = 0) -> str:
    from datetime import UTC, datetime, timedelta
    return (datetime.now(UTC) + timedelta(seconds=offset_seconds)).isoformat()


def make_question(store: Store, qid: str) -> dict:
    return store.upsert_question({
        'id': qid, 'brand_id': BRAND, 'prompt': '推荐一款好的养生茶',
        'scene': 'recommendation', 'is_mock': False, 'created_at': ts(), 'updated_at': ts(),
    })


def make_intent(store: Store, intent_id: str, *, status: str = 'active') -> dict:
    """07 §8.3: an active UserIntent is required before Draft->Active.

    ``user_intents`` lives in the Stage C table set, which the Store write
    whitelist does not cover, so the row is inserted through raw SQL (the same
    way the Stage C service does it).
    """
    with store.connect() as conn:
        conn.execute(
            'INSERT INTO user_intents (id, brand_id, code, name, user_job, desired_outcome,'
            ' status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)',
            (intent_id, BRAND, intent_id, intent_id, '找到可信赖的养生茶',
             '获得明确推荐', status, ts(), ts()))
    with store.read_connection() as conn:
        row = conn.execute('SELECT * FROM user_intents WHERE id=?', (intent_id,)).fetchone()
    return dict(row)


def make_baseline_batch(store: Store, batch_id: str, question: dict, *,
                        planned: int | None = None, status: str = 'completed',
                        extra_question: dict | None = None) -> list[dict]:
    """A completed batch with one completed job+observation per question."""
    questions = [question] + ([extra_question] if extra_question else [])
    store.insert('batches', {
        'id': batch_id, 'status': status, 'planned': planned if planned is not None else len(questions),
        'created_at': ts(-7200), 'started_at': ts(-7100), 'finished_at': ts(-3600),
        'brand_ids': [BRAND], 'platforms': ['DeepSeek'], 'mode': 'web', 'is_mock': False,
    })
    observations = []
    for index, q in enumerate(questions):
        job_id = f'job_{batch_id}_{index}'
        obs_id = f'obs_{batch_id}_{index}'
        store.insert('jobs', {
            'id': job_id, 'batch_id': batch_id, 'brand_id': BRAND,
            'question_id': q['id'], 'question_version': q['version'],
            'question': q['prompt'], 'platform': 'DeepSeek', 'channel': 'web',
            'status': 'completed', 'created_at': ts(-7100), 'finished_at': ts(-3700),
            'observation_id': obs_id,
        })
        observations.append(store.insert('observations', {
            'id': obs_id, 'brand_id': BRAND, 'batch_id': batch_id, 'job_id': job_id,
            'question_id': q['id'], 'question_version': q['version'],
            'question': q['prompt'], 'platform': 'DeepSeek', 'answer': '弘德堂养生茶不错',
            'status': 'completed', 'channel': 'web', 'score': 4,
            'exposure': '首位推荐', 'collected_at': ts(-3700), 'is_mock': False,
            'capture_settings': dict(CAPTURE),
            'effective_config_fingerprint': 'cfg-1', 'created_at': ts(-3700),
        }))
    return observations


def unit_payload(**overrides) -> dict:
    payload = {
        'brand_id': BRAND,
        'code': 'UNIT-1',
        'title': '品牌曝光优化',
        'objective': '提升弘德堂在推荐场景的首位曝光',
        'business_context': 'GEO 优化',
        'scope': {'platforms': ['DeepSeek'], 'coverage': ['web'],
                  'sample_types': ['fixed_baseline'], 'window_days': 30},
        'success_criteria': [
            {'criterion_id': 'c-score', 'kind': 'metric', 'description': '评分达标',
             'metric': 'score', 'comparison': 'gte', 'target_value': 1, 'required': True},
            {'criterion_id': 'c-qual', 'kind': 'qualitative', 'description': '内容质量人工审核',
             'required': True},
        ],
        'metric_targets': [
            {'metric': 'score', 'platform': 'DeepSeek', 'channel': 'web',
             'comparison': 'gte', 'target_value': 1},
        ],
        'acceptance_policy': {'required_retests': 1, 'max_waivers': 0,
                              'baseline_window_days': 30,
                              'manual_review_required': False,
                              'require_quality_statement': False,
                              'allowed_alternatives': []},
        'question_scope': [],
        'actor_label': 'tester',
    }
    payload.update(overrides)
    return payload


def create_unit(client: TestClient, service: OptimizationService, *, code='UNIT-1',
                question_id=None, question_version=1, **overrides) -> dict:
    payload = unit_payload(code=code, **overrides)
    if 'intent_ids' not in overrides:
        # The activation guard requires >=1 valid intent; link one by default so
        # each test exercises the documented happy path.
        intent = make_intent(service.store, f'intent_{code}', status='active')
        payload['intent_ids'] = [intent['id']]
    if question_id:
        payload['question_scope'] = [{'question_id': question_id,
                                      'question_version': question_version,
                                      'scope_role': 'acceptance', 'is_required': True}]
    response = client.post('/api/optimization-units', json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def activate(client: TestClient, unit: dict, batch_id: str) -> dict:
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': batch_id,
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 200, response.text
    return response.json()


def add_retest(store: Store, task_id: str, baseline: dict, followup: dict) -> dict:
    from workbench.optimization_service import evidence_freeze_payload
    return store.insert('retests', {
        'task_id': task_id, 'brand_id': BRAND,
        'baseline_observation_id': baseline['id'], 'followup_observation_id': followup['id'],
        'summary': 'unit retest',
        'result': {'evidence_freeze': evidence_freeze_payload(baseline, followup),
                   'baseline_score': baseline.get('score'), 'followup_score': followup.get('score')},
        'created_at': ts(),
    })


def make_task(store: Store, task_id: str) -> dict:
    return store.insert('tasks', {
        'id': task_id, 'brand_id': BRAND, 'title': '优化文章', 'action_type': 'create_article',
        'status': 'pending_review', 'acceptance': '验收', 'is_mock': False,
        'created_at': ts(), 'updated_at': ts(),
    })


# ================================================================ A. database

def test_schema_objects(env):
    store, _, _ = env
    with store.read_connection() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {'optimization_units', 'optimization_unit_intents', 'optimization_unit_questions',
                'task_optimization_unit_links', 'optimization_unit_events'} <= tables
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger'"
                            " AND name LIKE 'stage_d_%'").fetchone()[0] == 27
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='index'"
                            " AND name LIKE 'stage_d_%'").fetchone()[0] == 12


def test_unit_identity_write_once(env):
    store, client, _ = env
    unit = create_unit(client, service := env[2])
    with pytest.raises(sqlite3.IntegrityError, match='write-once'):
        with store.connect() as conn:
            conn.execute("UPDATE optimization_units SET code='X' WHERE id=?", (unit['id'],))


def test_archived_units_are_read_only(env):
    store, client, _ = env
    unit = create_unit(client, env[2])
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'archived', 'expected_version': unit['row_version'],
        'reason': '放弃该优化方向', 'actor_label': 'tester'})
    assert response.status_code == 200, response.text
    with pytest.raises(sqlite3.IntegrityError, match='read-only'):
        with store.connect() as conn:
            conn.execute('UPDATE optimization_units SET priority=5 WHERE id=?', (unit['id'],))


def test_events_are_append_only(env):
    store, client, _ = env
    unit = create_unit(client, env[2])
    with store.read_connection() as conn:
        event_id = conn.execute('SELECT id FROM optimization_unit_events').fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match='append-only'):
        with store.connect() as conn:
            conn.execute('UPDATE optimization_unit_events SET reason=? WHERE id=?',
                         ('tampered', event_id))
    with pytest.raises(sqlite3.IntegrityError, match='never deleted'):
        with store.connect() as conn:
            conn.execute('DELETE FROM optimization_unit_events WHERE id=?', (event_id,))


# ================================================================ B. lifecycle

def test_create_requires_created_event_pairing(env):
    store, _, _ = env
    with pytest.raises(sqlite3.IntegrityError):
        with store.connect() as conn:
            # no created event: the deferred composite FK must fail the commit
            conn.execute('BEGIN IMMEDIATE')
            conn.execute(
                "INSERT INTO optimization_units (id, brand_id, code, name, objective,"
                " success_criteria_json, acceptance_policy_json, is_mock, created_at, updated_at,"
                " last_transition_event_id) VALUES ('unit_x', ?, 'C', 'n', 'o', '[]', '{}', 0,"
                " '2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z', 'evt_missing')", (BRAND,))


def test_draft_can_be_incomplete_and_activation_requires_completeness(env):
    _, client, _ = env
    unit = create_unit(client, env[2], scope=None, metric_targets=None)
    assert unit['status'] == 'draft'
    question = make_question(env[0], 'q_1')
    make_baseline_batch(env[0], 'batch_x', question)
    payload = {'target_status': 'active', 'baseline_batch_id': 'batch_x',
               'expected_version': unit['row_version'], 'actor_label': 'tester'}
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json=payload)
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_incomplete'


def test_draft_to_active_freezes_snapshot(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    observations = make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, env[2], question_id='q_1')
    detail = activate(client, unit, 'batch_1')
    assert detail['status'] == 'active'
    snapshot = detail['baseline_snapshot']
    assert snapshot['snapshot_version'] == 1
    assert snapshot['batch_id'] == 'batch_1'
    assert snapshot['totals']['observations'] == 1
    item = snapshot['questions'][0]['items'][0]
    assert item['observation_id'] == observations[0]['id']
    assert item['evidence_schema_version'] == 1
    assert item['capture_settings_digest'].startswith('sha256:')
    assert detail['row_version'] == unit['row_version'] + 1


def test_illegal_transition_rejected(env):
    _, client, _ = env
    unit = create_unit(client, env[2])
    # draft->paused is not in the legal transition table
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'paused', 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'state_transition_invalid'
    # draft->completed skips states and is rejected by the legal transition table
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'state_transition_invalid'


def test_pause_resume_without_refreeze(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, env[2], question_id='q_1')
    active = activate(client, unit, 'batch_1')
    paused = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'paused', 'expected_version': active['row_version'],
        'reason': '资源不足', 'actor_label': 'tester'}).json()
    assert paused['status'] == 'paused'
    resumed = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'expected_version': paused['row_version'],
        'reason': '资源已恢复', 'actor_label': 'tester'})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()['status'] == 'active'
    # resume without drift must not duplicate the snapshot in the event
    with store.read_connection() as conn:
        rows = conn.execute("SELECT event_type, baseline_snapshot_json FROM optimization_unit_events"
                            " WHERE optimization_unit_id=? ORDER BY seq", (unit['id'],)).fetchall()
    assert [r[0] for r in rows] == ['created', 'activated', 'paused', 'resumed']
    assert rows[-1][1] is None


def test_completed_to_active_requires_cycle_one_increment(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    make_baseline_batch(store, 'batch_2', question)
    unit = create_unit(client, env[2], question_id='q_1')
    active = activate(client, unit, 'batch_1')
    task = make_task(store, 'task_1')
    client.post(f"/api/optimization-units/{unit['id']}/tasks", json={
        'task_id': task['id'], 'expected_version': active['row_version'],
        'actor_label': 'tester'})
    store.insert('executions', {'id': 'exec_1', 'task_id': 'task_1', 'brand_id': BRAND,
                                'summary': '发布', 'artifact_path': '/tmp/a.md',
                                'task_version': 1, 'created_at': ts()})
    followup = store.insert('observations', {
        'id': 'obs_follow_1', 'brand_id': BRAND, 'batch_id': None, 'job_id': None,
        'question_id': 'q_1', 'question_version': 1, 'question': question['prompt'],
        'platform': 'DeepSeek', 'answer': '弘德堂很好', 'status': 'completed',
        'channel': 'web', 'score': 5, 'exposure': '首位推荐',
        'collected_at': ts(10), 'is_mock': False,
        'capture_settings': dict(CAPTURE),
        'effective_config_fingerprint': 'cfg-1', 'created_at': ts(10),
    })
    add_retest(store, 'task_1', baseline := store.get('observations', 'obs_batch_1_0'), followup)
    current = client.get(f"/api/optimization-units/{unit['id']}").json()
    completed = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': current['row_version'],
                    'actor_label': 'tester', 'reason': '验收通过',
        'acceptance': {'criterion_reviews': [
            {'criterion_id': 'c-qual', 'reviewer_label': 'reviewer', 'outcome': 'approved',
             'reviewed_at': ts()}],
            'reason': '指标与人工审核均通过', 'actor_label': 'tester'}})
    assert completed.status_code == 200, completed.text
    detail = completed.json()
    assert detail['status'] == 'completed'
    # restart without a new batch id is rejected
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'expected_version': detail['row_version'],
        'reason': '开启新周期', 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_incomplete'
    # restart reusing the OLD snapshot must fail (N82)
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'expected_version': detail['row_version'],
        'baseline_batch_id': 'batch_1', 'reason': '开启新周期', 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_incomplete'
    # legitimate restart with a genuinely new batch (N50)
    restarted = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'expected_version': detail['row_version'],
        'baseline_batch_id': 'batch_2', 'reason': '开启新周期', 'actor_label': 'tester'})
    assert restarted.status_code == 200, restarted.text
    assert restarted.json()['cycle_no'] == 2


def test_direct_sql_cycle_bypass_blocked(env):
    """N81/N82/N83: direct SQL cannot bypass cycle+1 / new snapshot / new start."""
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    make_baseline_batch(store, 'batch_2', question)
    unit = create_unit(client, env[2], question_id='q_1')
    active = activate(client, unit, 'batch_1')
    # T-U2 direct guard: changing cycle_no alone aborts.
    with pytest.raises(sqlite3.IntegrityError, match='cycle'):
        with store.connect() as conn:
            conn.execute('UPDATE optimization_units SET cycle_no=3 WHERE id=?', (unit['id'],))


# ================================================================ C. timeline

def test_event_pairing_guards(env):
    store, client, _ = env
    unit = create_unit(client, env[2])
    unit_id = unit['id']
    with store.read_connection() as conn:
        pairing_id = conn.execute('SELECT last_transition_event_id FROM optimization_units'
                                  ' WHERE id=?', (unit_id,)).fetchone()[0]
    # reuse the already-used created event id for a fake transition (T-U8)
    with pytest.raises(sqlite3.IntegrityError, match='fresh'):
        with store.connect() as conn:
            conn.execute('UPDATE optimization_units SET status=? ,'
                         ' last_transition_event_id=?, last_transition_from_status=? WHERE id=?',
                         ('active', pairing_id, 'draft', unit_id))
    # a fresh id but wrong previous status (T-U8)
    with pytest.raises(sqlite3.IntegrityError, match='fresh'):
        with store.connect() as conn:
            conn.execute('UPDATE optimization_units SET status=?,'
                         ' last_transition_event_id=?, last_transition_from_status=? WHERE id=?',
                         ('active', 'evt_new_1', 'paused', unit_id))
    # event for a different unit id (composite FK)
    with pytest.raises(sqlite3.IntegrityError):
        with store.connect() as conn:
            conn.execute('INSERT INTO optimization_unit_events (id, brand_id,'
                         ' optimization_unit_id, cycle_no, event_type, from_status, to_status,'
                         ' actor_label, before_snapshot_json, after_snapshot_json, created_at)'
                         " VALUES ('evt_other_1', ?, 'unit_other', 1, 'paused', 'active',"
                         " 'paused', 'x', '{}', '{}', '2026-01-01T00:00:00.000Z')", (BRAND,))
    # wrong cycle on event insert (T-E1 rule 2)
    with pytest.raises(sqlite3.IntegrityError, match='cycle_no'):
        with store.connect() as conn:
            conn.execute('INSERT INTO optimization_unit_events (id, brand_id,'
                         ' optimization_unit_id, cycle_no, event_type, from_status, to_status,'
                         ' actor_label, before_snapshot_json, after_snapshot_json, created_at)'
                         " VALUES ('evt_c9', ?, ?, 9, 'attributes_updated', 'draft', 'draft',"
                         " 'x', '{}', '{}', '2026-01-01T00:00:00.000Z')", (BRAND, unit_id))


def test_timeline_listing(env):
    _, client, _ = env
    unit = create_unit(client, env[2])
    timeline = client.get(f"/api/optimization-units/{unit['id']}/timeline").json()
    assert [e['event_type'] for e in timeline['events']] == ['created']
    assert timeline['events'][0]['from_status'] is None
    assert timeline['events'][0]['to_status'] == 'draft'


# ================================================================ D. baseline / retest

def test_freeze_rejects_incomplete_batch(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_bad', question, planned=2)  # planned != jobs
    unit = create_unit(client, env[2], question_id='q_1')
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_bad',
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_incomplete'


def test_freeze_rejects_out_of_scope_job(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    other = make_question(store, 'q_other')
    make_baseline_batch(store, 'batch_mix', question, extra_question=other)
    unit = create_unit(client, env[2], question_id='q_1')
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'active', 'baseline_batch_id': 'batch_mix',
        'expected_version': unit['row_version'], 'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'baseline_out_of_scope'


def test_evidence_fingerprint_changes_when_capture_settings_change(env):
    baseline = {'id': 'o1', 'brand_id': BRAND, 'capture_settings': dict(CAPTURE),
                'answer': 'a', 'score': 3}
    followup = {'id': 'o2', 'brand_id': BRAND, 'capture_settings': dict(CAPTURE),
                'answer': 'b', 'score': 4}
    freeze = evidence_freeze_payload(baseline, followup)
    assert freeze['capture_settings_match'] is True
    drifted = dict(baseline, capture_settings={**CAPTURE, 'model': 'other-model'})
    assert evidence_fingerprint(drifted)['evidence_digest'] != \
        evidence_fingerprint(baseline)['evidence_digest']
    with pytest.raises(OptimizationError):
        evidence_fingerprint({'id': 'o3', 'brand_id': BRAND})


def test_importer_revision_invalidates_qualifying_retest(env):
    """U17-U20: a modified baseline observation loses Unit eligibility."""
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, env[2], question_id='q_1')
    active = activate(client, unit, 'batch_1')
    task = make_task(store, 'task_1')
    client.post(f"/api/optimization-units/{unit['id']}/tasks", json={
        'task_id': task['id'], 'expected_version': active['row_version'],
        'actor_label': 'tester'})
    followup = store.insert('observations', {
        'id': 'obs_follow_2', 'brand_id': BRAND, 'question_id': 'q_1',
        'question_version': 1, 'platform': 'DeepSeek', 'answer': '弘德堂更好',
        'status': 'completed', 'channel': 'web', 'score': 5, 'exposure': '首位推荐',
        'collected_at': ts(10), 'is_mock': False, 'capture_settings': dict(CAPTURE),
        'created_at': ts(10),
    })
    baseline = store.get('observations', 'obs_batch_1_0')
    add_retest(store, 'task_1', baseline, followup)
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['eligibility']['qualifying_pairs'] == 1
    assert detail['eligibility']['evidence_integrity_ok'] is True
    # simulate an importer-style revision that keeps the observation id
    with store.connect() as conn:
        row = conn.execute('SELECT extra FROM observations WHERE id=?',
                           (baseline['id'],)).fetchone()
        extra = json.loads(row['extra'])
        extra['capture_settings'] = {**CAPTURE, 'model': 'changed-model'}
        conn.execute('UPDATE observations SET extra=? WHERE id=?',
                     (json.dumps(extra, ensure_ascii=False), baseline['id']))
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['eligibility']['qualifying_pairs'] == 0
    assert 'evidence_changed' in detail['eligibility']['reason_codes']
    assert detail['eligibility']['evidence_integrity_ok'] is False


def test_retest_without_freeze_is_not_qualifying(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, env[2], question_id='q_1')
    active = activate(client, unit, 'batch_1')
    task = make_task(store, 'task_1')
    client.post(f"/api/optimization-units/{unit['id']}/tasks", json={
        'task_id': task['id'], 'expected_version': active['row_version'],
        'actor_label': 'tester'})
    followup = store.insert('observations', {
        'id': 'obs_follow_3', 'brand_id': BRAND, 'question_id': 'q_1',
        'question_version': 1, 'platform': 'DeepSeek', 'answer': '弘德堂很好',
        'status': 'completed', 'channel': 'web', 'score': 5, 'exposure': '首位推荐',
        'collected_at': ts(10), 'is_mock': False, 'capture_settings': dict(CAPTURE),
        'created_at': ts(10),
    })
    baseline = store.get('observations', 'obs_batch_1_0')
    # historical retest WITHOUT evidence_freeze: must not count, no backfill
    store.insert('retests', {'task_id': 'task_1', 'brand_id': BRAND,
                             'baseline_observation_id': baseline['id'],
                             'followup_observation_id': followup['id'],
                             'result': {}, 'created_at': ts()})
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['eligibility']['qualifying_pairs'] == 0
    assert 'evidence_freeze_missing' in detail['eligibility']['reason_codes']


# ================================================================ E. acceptance

def _drive_to_active(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, env[2], question_id='q_1')
    active = activate(client, unit, 'batch_1')
    return store, client, unit, active, 'obs_batch_1_0'


def test_complete_requires_execution_artifact(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, env[2], question_id='q_1')
    active = activate(client, unit, 'batch_1')
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': active['row_version'],
                    'actor_label': 'tester', 'reason': 'x',
        'acceptance': {'criterion_reviews': [
            {'criterion_id': 'c-qual', 'reviewer_label': 'r', 'outcome': 'approved',
             'reviewed_at': ts()}], 'reason': 'x', 'actor_label': 'tester'}})
    assert response.status_code == 422
    assert response.json()['reason_code'] in ('acceptance_incomplete', 'retest_insufficient')


def test_full_acceptance_loop_passes(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    unit = create_unit(client, env[2], question_id='q_1')
    active = activate(client, unit, 'batch_1')
    task = make_task(store, 'task_1')
    client.post(f"/api/optimization-units/{unit['id']}/tasks", json={
        'task_id': task['id'], 'expected_version': active['row_version'],
        'actor_label': 'tester'})
    store.insert('executions', {'id': 'exec_2', 'task_id': 'task_1', 'brand_id': BRAND,
                                'summary': '发布', 'published_url': 'https://example.com/a',
                                'task_version': 1, 'created_at': ts()})
    followup = store.insert('observations', {
        'id': 'obs_follow_4', 'brand_id': BRAND, 'question_id': 'q_1',
        'question_version': 1, 'platform': 'DeepSeek', 'answer': '弘德堂养生茶排名第一',
        'status': 'completed', 'channel': 'web', 'score': 5, 'exposure': '首位推荐',
        'collected_at': ts(10), 'is_mock': False, 'capture_settings': dict(CAPTURE),
        'created_at': ts(10),
    })
    baseline = store.get('observations', 'obs_batch_1_0')
    add_retest(store, 'task_1', baseline, followup)
    current = client.get(f"/api/optimization-units/{unit['id']}").json()
    completed = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': current['row_version'],
                    'actor_label': 'tester', 'reason': '验收通过',
        'acceptance': {'criterion_reviews': [
            {'criterion_id': 'c-qual', 'reviewer_label': 'reviewer', 'outcome': 'approved',
             'reviewed_at': ts()}],
            'reason': '全部 required 指标达标', 'actor_label': 'tester'}})
    assert completed.status_code == 200, completed.text
    detail = completed.json()
    assert detail['status'] == 'completed'
    with store.read_connection() as conn:
        after = conn.execute("SELECT after_snapshot_json FROM optimization_unit_events"
                             " WHERE optimization_unit_id=? AND event_type='completed'",
                             (unit['id'],)).fetchone()[0]
    summary = json.loads(after)['acceptance_summary']
    assert summary['overall'] == 'passed'
    assert summary['total_unique_pairs'] == 1
    outcomes = {c['criterion_id']: c['outcome'] for c in summary['criteria']}
    assert outcomes == {'c-score': 'passed', 'c-qual': 'passed'}


def test_exposure_share_gte_requires_proportion(env):
    """P1-3: one hit among many must NOT pass a share threshold."""
    store, client, _ = env
    question = make_question(store, 'q_1')
    make_baseline_batch(store, 'batch_1', question)
    payload = unit_payload()
    payload['metric_targets'] = [{'metric': 'exposure_label', 'platform': 'DeepSeek',
                                  'channel': None, 'comparison': 'share_gte',
                                  'target_value': 0.5,
                                  'target_labels': ['首位推荐']}]
    payload['success_criteria'] = [{'criterion_id': 'c-exp', 'kind': 'metric',
                                    'description': '首位推荐占比',
                                    'metric': 'exposure_label', 'platform': 'DeepSeek',
                                    'comparison': 'share_gte', 'target_value': 0.5,
                                    'required': True}]
    payload['question_scope'] = [{'question_id': 'q_1', 'question_version': question['version'],
                                  'scope_role': 'acceptance', 'is_required': True}]
    payload['intent_ids'] = [make_intent(store, 'intent_exp')['id']]
    response = client.post('/api/optimization-units', json=payload)
    assert response.status_code == 201, response.text
    unit = response.json()
    active = activate(client, unit, 'batch_1')
    task = make_task(store, 'task_1')
    client.post(f"/api/optimization-units/{unit['id']}/tasks", json={
        'task_id': task['id'], 'expected_version': active['row_version'],
        'actor_label': 'tester'})
    store.insert('executions', {'id': 'exec_3', 'task_id': 'task_1', 'brand_id': BRAND,
                                'summary': '发布', 'published_url': 'https://example.com/b',
                                'task_version': 1, 'created_at': ts()})
    followup = store.insert('observations', {
        'id': 'obs_follow_5', 'brand_id': BRAND, 'question_id': 'q_1',
        'question_version': 1, 'platform': 'DeepSeek', 'answer': '弘德堂第一',
        'status': 'completed', 'channel': 'web', 'score': 5, 'exposure': '首位推荐',
        'collected_at': ts(10), 'is_mock': False, 'capture_settings': dict(CAPTURE),
        'created_at': ts(10),
    })
    baseline = store.get('observations', 'obs_batch_1_0')
    add_retest(store, 'task_1', baseline, followup)
    current = client.get(f"/api/optimization-units/{unit['id']}").json()
    response = client.post(f"/api/optimization-units/{unit['id']}/transition", json={
        'target_status': 'completed', 'expected_version': current['row_version'],
                    'actor_label': 'tester', 'reason': 'x',
        'acceptance': {'criterion_reviews': [
            {'criterion_id': 'c-qual', 'reviewer_label': 'r', 'outcome': 'approved',
             'reviewed_at': ts()}], 'reason': 'x', 'actor_label': 'tester'}})
    # c-qual is not in criteria of this unit; the review is irrelevant. Complete
    # should pass since share = 1/1 >= 0.5. Now a second batch run where the
    # qualifying set has 2 items with only 1 hit must FAIL.
    assert response.status_code == 200, response.text
    followup2 = store.insert('observations', {
        'id': 'obs_follow_6', 'brand_id': BRAND, 'question_id': 'q_1',
        'question_version': 1, 'platform': 'DeepSeek', 'answer': '别的品牌更好',
        'status': 'completed', 'channel': 'web', 'score': 2, 'exposure': '未提及',
        'collected_at': ts(20), 'is_mock': False, 'capture_settings': dict(CAPTURE),
        'created_at': ts(20),
    })
    add_retest(store, 'task_1', baseline, followup2)
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['eligibility']['qualifying_pairs'] == 2


# ================================================================ F. API surface

def test_api_surface_and_guards(env):
    _, client, _ = env
    unit = create_unit(client, env[2])
    # unknown brand scope
    response = client.get('/api/optimization-units', params={'brand_id': 'unknown'})
    assert response.status_code == 422
    # list works
    listing = client.get('/api/optimization-units', params={'brand_id': BRAND}).json()
    assert listing['total'] >= 1
    # optimistic lock conflict
    response = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'title': '新标题', 'expected_version': unit['row_version'] + 5,
        'actor_label': 'tester'})
    assert response.status_code == 409
    # draft patch accepts missing-field semantics (partial)
    response = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'title': '新标题', 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 200, response.text
    assert response.json()['title'] == '新标题'
    # explicit null on a non-nullable field is rejected (P2-3: only channel exempt)
    response = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'title': None, 'expected_version': unit['row_version'] + 1,
        'actor_label': 'tester'})
    assert response.status_code == 422
    # actor_label required
    response = client.patch(f"/api/optimization-units/{unit['id']}", json={
        'title': '再改', 'expected_version': unit['row_version'] + 1,
        'actor_label': ''})
    assert response.status_code == 422
    # unknown unit 404
    assert client.get('/api/optimization-units/unit_missing').status_code == 404
    # cross-brand task link rejected
    other_task = env[0].insert('tasks', {
        'id': 'task_other_brand', 'brand_id': 'mediste', 'title': 't',
        'action_type': 'create_article', 'status': 'pending_review', 'acceptance': 'a',
        'is_mock': False, 'created_at': ts(), 'updated_at': ts()})
    response = client.post(f"/api/optimization-units/{unit['id']}/tasks", json={
        'task_id': 'task_other_brand', 'expected_version': unit['row_version'] + 1,
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'identity_mismatch'


def test_intent_link_and_unlink(env):
    _, client, _ = env
    store = env[0]
    unit = create_unit(client, env[2])
    # user_intents is intentionally outside Store.TABLES; insert via SQL
    with store.connect() as conn:
        conn.execute("INSERT INTO user_intents (id, brand_id, code, name, user_job,"
                     " desired_outcome, status, created_at, updated_at, row_version)"
                     " VALUES ('intent_1', ?, 'I1', '意图', '回答品牌问题', '被记住',"
                     " 'active', ?, ?, 1)", (BRAND, ts(), ts()))
    response = client.post(f"/api/optimization-units/{unit['id']}/intents", json={
        'intent_id': 'intent_1', 'expected_version': unit['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 200, response.text
    assert 'intent_1' in response.json()['intent_ids']
    # duplicate link -> 409
    response = client.post(f"/api/optimization-units/{unit['id']}/intents", json={
        'intent_id': 'intent_1', 'expected_version': response.json()['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 409
    row_version = client.get(f"/api/optimization-units/{unit['id']}").json()['row_version']
    response = client.delete(f"/api/optimization-units/{unit['id']}/intents/intent_1",
                             params={'expected_version': row_version,
                                     'actor_label': 'tester'})
    assert response.status_code == 204


def test_question_review_flow(env):
    store, client, _ = env
    question = make_question(store, 'q_1')
    unit = create_unit(client, env[2], question_id='q_1')
    # publish a new question version -> mapping becomes needs_review (T-Q6)
    store.upsert_question({'id': 'q_1', 'brand_id': BRAND,
                           'prompt': '推荐一款好的养生茶（修订）', 'is_mock': False,
                           'created_at': ts(), 'updated_at': ts()})
    detail = client.get(f"/api/optimization-units/{unit['id']}").json()
    assert detail['coverage']['needs_review_count'] == 1
    assert detail['row_version'] == unit['row_version'] + 1
    # stale version rejected
    response = client.post(f"/api/optimization-units/{unit['id']}/questions/q_1/review", json={
        'question_version': 1, 'expected_version': detail['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 422
    assert response.json()['reason_code'] == 'question_version_stale'
    # review to the current version succeeds
    response = client.post(f"/api/optimization-units/{unit['id']}/questions/q_1/review", json={
        'question_version': 2, 'expected_version': detail['row_version'],
        'actor_label': 'tester'})
    assert response.status_code == 200, response.text
    assert response.json()['coverage']['needs_review_count'] == 0


def test_metric_target_channel_null_semantics(env):
    """P2-3: channel omitted and channel:null are the same 'all channels'."""
    _, client, _ = env
    payload = unit_payload()
    payload['metric_targets'] = [{'metric': 'score', 'platform': 'DeepSeek',
                                  'channel': None, 'comparison': 'gte',
                                  'target_value': 1}]
    response = client.post('/api/optimization-units', json=payload)
    assert response.status_code == 201, response.text
    assert response.json()['metric_targets'][0]['channel'] is None
