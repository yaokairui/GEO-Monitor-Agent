"""Stage C business guards, API contract and concurrency tests (temp DBs only).

No test opens ``data/workbench/geo.db`` or ``data/workbench-demo/geo.db``.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from db_fixture import make_store
from fastapi.testclient import TestClient

from workbench.api import create_app
from workbench.audience_intent_service import (
    AudienceIntentService,
    RecordNotFound,
)
from workbench.store import ConflictError, Store


class RuntimeStub:
    demo = False

    def health(self):
        return {'status': 'ok', 'demo': False, 'worker_alive': False}

    def capabilities(self):
        return {'platforms': [], 'scenes': [], 'questions_count': 0}


@pytest.fixture
def store(tmp_path):
    return make_store(tmp_path / 'stage-c.db')


@pytest.fixture
def service(store):
    return AudienceIntentService(store)


@pytest.fixture
def client(store):
    return TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')


def _audience_payload(**overrides):
    payload = {
        'brand_id': 'hepu',
        'name': '关注成分与日常使用的消费者',
        'definition': '有明确产品选择问题的目标消费者',
        'scenarios': ['购买前比较'],
        'needs': ['成分信息'],
        'source_kind': 'business_hypothesis',
        'source_note': '运营假设，待访谈验证',
        'status': 'draft',
    }
    payload.update(overrides)
    return payload


def _intent_payload(**overrides):
    payload = {
        'brand_id': 'hepu',
        'name': '比较产品是否适合某种使用场景',
        'user_job': '了解差异并做出选择',
        'situation': '用户在购买前进行比较',
        'desired_outcome': '获得有依据的选择建议',
        'audience_ids': [],
        'status': 'draft',
    }
    payload.update(overrides)
    return payload


def _question(store, prompt='赫璞的成分安全吗？', brand_id='hepu'):
    return store.upsert_question({
        'brand_id': brand_id, 'prompt': prompt,
        'platforms': ['Kimi'], 'source': 'stage-c-tests',
    })


# --------------------------------------------------------- source / evidence
def test_business_hypothesis_is_never_presented_as_verified(service):
    audience = service.create_audience(_audience_payload())
    assert audience['source_kind'] == 'business_hypothesis'
    assert audience['evidence_status'] == 'hypothesis'
    assert audience['is_verified'] is False
    assert audience['version'] == 1


def test_interview_source_with_note_can_be_explicitly_verified(service):
    audience = service.create_audience(_audience_payload(
        source_kind='interview', source_note='2026-10 访谈纪要 12 份',
        evidence_status='verified',
    ))
    assert audience['evidence_status'] == 'verified'
    assert audience['is_verified'] is True


@pytest.mark.parametrize('source_kind', ['business_hypothesis', 'other'])
def test_hypothesis_sources_cannot_be_marked_verified(service, source_kind):
    with pytest.raises(ValueError, match='不能标记为已验证'):
        service.create_audience(_audience_payload(
            source_kind=source_kind, evidence_status='verified',
            source_note='有说明也不能冒充调研结论',
        ))
    assert service.list_audiences()['total'] == 0


def test_verified_requires_a_source_note(service):
    with pytest.raises(ValueError, match='source_note'):
        service.create_audience(_audience_payload(
            source_kind='analytics', source_note=None,
            evidence_status='verified',
        ))


def test_database_check_also_blocks_a_hypothesis_marked_verified(store):
    conn = sqlite3.connect(store.path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO target_audiences "
                "(id,brand_id,code,name,description,source_kind,source_note,"
                " evidence_status,status,created_at,updated_at,row_version) "
                "VALUES ('a1','hepu','c1','n','d','business_hypothesis',"
                "'n','verified','draft','t','t',1)"
            )
    finally:
        conn.close()


# -------------------------------------------------------------- brand scope
def test_cross_brand_audience_link_is_rejected(service):
    hepu = service.create_audience(_audience_payload())
    mediste = service.create_audience(_audience_payload(brand_id='mediste', code='m1'))
    with pytest.raises(ValueError, match='同一品牌'):
        service.create_intent(_intent_payload(
            brand_id='hepu', audience_ids=[hepu['id'], mediste['id']],
        ))
    assert service.list_intents()['total'] == 0


def test_composite_foreign_key_blocks_cross_brand_link_at_sql_level(store, service):
    hepu = service.create_audience(_audience_payload())
    intent = service.create_intent(_intent_payload(brand_id='mediste'))
    conn = sqlite3.connect(store.path)
    try:
        conn.execute('PRAGMA foreign_keys=ON')
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                'INSERT INTO intent_audience_links '
                '(brand_id,intent_id,audience_id,relevance,created_at) '
                'VALUES (?,?,?,?,?)',
                ('mediste', intent['id'], hepu['id'], 'secondary', 't'),
            )
    finally:
        conn.close()


def test_mapping_rejects_a_question_from_another_brand(store, service):
    intent = service.create_intent(_intent_payload(brand_id='mediste'))
    question = _question(store, brand_id='hepu')
    with pytest.raises(ValueError, match='品牌'):
        service.link_question(intent['id'], {
            'question_id': question['id'],
            'question_version': question['version'],
            'role': 'primary', 'coverage_note': '跨品牌尝试',
        })


def test_mapping_rejects_an_unknown_question_version(store, service):
    intent = service.create_intent(_intent_payload())
    question = _question(store)
    with pytest.raises(ValueError, match='Version 不存在'):
        service.link_question(intent['id'], {
            'question_id': question['id'], 'question_version': 99,
            'role': 'primary', 'coverage_note': '版本不存在',
        })


# ------------------------------------------------------------------ archiving
def test_archive_keeps_history_and_blocks_further_edits(service):
    audience = service.create_audience(_audience_payload())
    intent = service.create_intent(_intent_payload(audience_ids=[audience['id']]))
    archived = service.update_audience(
        audience['id'], {**_audience_payload(status='archived'),
                         'expected_version': 1},
    )
    assert archived['status'] == 'archived'
    assert archived['archived_at'] is not None
    assert service.get_audience(audience['id'])['id'] == audience['id']
    assert service.get_intent(intent['id'])['audience_ids'] == [audience['id']]
    assert service.list_audiences()['total'] == 0
    with pytest.raises(ValueError, match='已归档客群不可再编辑'):
        service.update_audience(audience['id'], {
            **_audience_payload(), 'expected_version': archived['version'],
        })
    with pytest.raises(ValueError, match='已归档客群不能作为新关联目标'):
        service.create_intent(_intent_payload(audience_ids=[audience['id']]))


def test_archived_intent_cannot_receive_new_mappings(store, service):
    intent = service.create_intent(_intent_payload())
    service.update_intent(intent['id'], {
        **_intent_payload(status='archived'), 'expected_version': 1,
    })
    question = _question(store)
    with pytest.raises(ValueError, match='已归档意图'):
        service.link_question(intent['id'], {
            'question_id': question['id'], 'question_version': question['version'],
            'role': 'primary', 'coverage_note': 'x',
        })


# -------------------------------------------------------------- optimistic lock
def test_stale_expected_version_raises_conflict(service):
    audience = service.create_audience(_audience_payload())
    first = service.update_audience(audience['id'], {
        **_audience_payload(name='第一次修改'), 'expected_version': 1,
    })
    assert first['version'] == 2
    with pytest.raises(ConflictError):
        service.update_audience(audience['id'], {
            **_audience_payload(name='过期修改'), 'expected_version': 1,
        })
    assert service.get_audience(audience['id'])['name'] == '第一次修改'


def test_two_connections_updating_the_same_version_yield_one_conflict(store, service):
    audience = service.create_audience(_audience_payload(code='concurrent'))
    barrier = threading.Barrier(2)
    outcomes = {}

    def worker(key, name):
        local = AudienceIntentService(Store(store.path))
        barrier.wait()
        try:
            local.update_audience(audience['id'], {
                **_audience_payload(name=name), 'expected_version': 1,
            })
            outcomes[key] = 'ok'
        except ConflictError:
            outcomes[key] = 'conflict'

    threads = [
        threading.Thread(target=worker, args=('a', '线程 A 的修改')),
        threading.Thread(target=worker, args=('b', '线程 B 的修改')),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert sorted(outcomes.values()) == ['conflict', 'ok'], outcomes
    assert service.get_audience(audience['id'])['version'] == 2


# ------------------------------------------------------- question versioning
def test_new_question_version_marks_mapping_needs_review_without_rewriting_it(
    store, service,
):
    intent = service.create_intent(_intent_payload())
    question = _question(store)
    service.link_question(intent['id'], {
        'question_id': question['id'], 'question_version': question['version'],
        'role': 'primary', 'coverage_note': '覆盖核心比较需求',
    })
    before = service.get_intent(intent['id'])['question_coverage']['items'][0]
    assert before['stale'] is False and before['mapping_status'] == 'active'

    updated = store.upsert_question({
        'id': question['id'], 'brand_id': 'hepu',
        'prompt': '赫璞的成分安全吗？（修订版）',
        'platforms': ['Kimi'], 'source': 'stage-c-tests',
    })
    after = service.get_intent(intent['id'])['question_coverage']
    item = after['items'][0]
    assert updated['version'] == 2
    assert item['question_version'] == 1, 'mapping version must not be auto-updated'
    assert item['mapping_status'] == 'needs_review'
    assert item['stale'] is True
    assert item['current_version'] == 2
    assert after['needs_review'] == 1 and after['stale_count'] == 1

    conn = sqlite3.connect(store.path)
    try:
        assert conn.execute(
            'SELECT COUNT(*) FROM question_versions WHERE question_id=?',
            (question['id'],),
        ).fetchone()[0] == 2
        # Frozen Discovery / job / observation data is untouched by the trigger.
        for table in ('discovery_windows', 'discovery_slots',
                      'discovery_slot_attempts', 'jobs', 'observations'):
            assert conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0
    finally:
        conn.close()


def test_unlink_never_deletes_questions_versions_or_observations(store, service):
    intent = service.create_intent(_intent_payload())
    question = _question(store)
    service.link_question(intent['id'], {
        'question_id': question['id'], 'question_version': question['version'],
        'role': 'primary', 'coverage_note': '覆盖核心比较需求',
    })
    store.insert('observations', {
        'id': 'obs-1', 'brand_id': 'hepu', 'question_id': question['id'],
        'question_version': question['version'], 'question': question['prompt'],
        'answer': '公开资料', 'status': 'completed', 'created_at': '2026-01-01',
    })
    service.unlink_question(intent['id'], question['id'])
    assert service.get_intent(intent['id'])['question_coverage']['total'] == 0
    conn = sqlite3.connect(store.path)
    try:
        assert conn.execute('SELECT COUNT(*) FROM questions').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM question_versions').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM observations').fetchone()[0] == 1
    finally:
        conn.close()
    with pytest.raises(RecordNotFound):
        service.unlink_question(intent['id'], question['id'])


# -------------------------------------------------------------------- API
def test_api_contract_surface_and_status_codes(client, store):
    created = client.post('/api/audiences', json=_audience_payload())
    assert created.status_code == 201
    audience = created.json()
    assert audience['is_verified'] is False

    assert client.get('/api/audiences?brand_id=hepu').json()['total'] == 1
    page = client.get('/api/audiences?brand_id=hepu&limit=1').json()
    assert set(page) == {'items', 'next_cursor', 'total'}
    assert client.get(f'/api/audiences/{audience["id"]}').status_code == 200
    assert client.get('/api/audiences/missing').status_code == 404

    intent = client.post('/api/intents', json=_intent_payload(
        audience_ids=[audience['id']],
    ))
    assert intent.status_code == 201
    intent_id = intent.json()['id']
    assert client.get(f'/api/intents/{intent_id}').status_code == 200
    assert client.get('/api/intents?brand_id=hepu').json()['total'] == 1

    question = _question(store)
    link = client.post(f'/api/intents/{intent_id}/questions', json={
        'question_id': question['id'], 'question_version': question['version'],
        'role': 'primary', 'coverage_note': '覆盖核心比较需求',
    })
    assert link.status_code == 201
    assert link.json()['question_version'] == question['version']

    conflict = client.patch(f'/api/audiences/{audience["id"]}', json={
        **_audience_payload(), 'expected_version': 99,
    })
    assert conflict.status_code == 409
    assert client.patch(f'/api/intents/{intent_id}', json={
        **_intent_payload(), 'expected_version': 99,
    }).status_code == 409

    assert client.delete(
        f'/api/intents/{intent_id}/questions/{question["id"]}'
    ).status_code == 204
    assert client.delete(
        f'/api/intents/{intent_id}/questions/{question["id"]}'
    ).status_code == 404


def test_api_rejects_invalid_evidence_and_version(client, store):
    assert client.post('/api/audiences', json=_audience_payload(
        source_kind='business_hypothesis', evidence_status='verified',
    )).status_code == 422
    intent = client.post('/api/intents', json=_intent_payload()).json()
    question = _question(store)
    assert client.post(f'/api/intents/{intent["id"]}/questions', json={
        'question_id': question['id'], 'question_version': 99,
        'role': 'primary', 'coverage_note': '版本不存在',
    }).status_code == 422


def test_existing_questions_api_is_unchanged_by_stage_c(client, store):
    question = _question(store)
    before = client.get('/api/questions').json()
    client.post('/api/audiences', json=_audience_payload())
    client.post('/api/intents', json=_intent_payload())
    after = client.get('/api/questions').json()
    assert after == before
    ids = [item['id'] for item in after]
    assert question['id'] in ids


def test_stage_c_tests_use_only_temporary_databases(store, tmp_path):
    """Every Stage C test database lives under the pytest tmp directory."""
    assert store.path.resolve().is_relative_to(tmp_path.resolve())
    root = Path(__file__).resolve().parents[1]
    # Metadata only; these files are never opened with sqlite3 in this suite.
    for relative in ('data/workbench/geo.db', 'data/workbench-demo/geo.db'):
        path = root / relative
        assert path.exists()
        assert path.stat().st_size > 0


# ---------------------------------------------- ITERATION 1: independent review
# P1-1 partial PATCH, P1-2 link history, P1-3 field round-trip, P2 guards.
def _rich_audience(**overrides):
    return _audience_payload(
        name='成分关注者', definition='关注成分与用法',
        scenarios=['购买前比较', '复购决策'], needs=['成分信息', '适用人群'],
        pain_points=['担心刺激'], decision_factors=['价格', '口碑'],
        evidence_summary={'sample': 12}, status='active', **overrides,
    )


def _rich_intent(**overrides):
    return _intent_payload(
        code='INT-ROUNDTRIP', category='comparison', description='比较型意图',
        situation='购买前搜索', context={'channel': 'search'},
        success_criteria={'coverage': 'core'}, priority=4,
        source_type='manual', source_snapshot={'batch': '2026-11'},
        **overrides,
    )


def _links(store, intent_id):
    conn = sqlite3.connect(store.path)
    try:
        return [
            dict(zip(
                ('audience_id', 'relevance', 'rationale', 'created_at'), row,
            ))
            for row in conn.execute(
                'SELECT audience_id,relevance,rationale,created_at '
                'FROM intent_audience_links WHERE intent_id=? ORDER BY audience_id',
                (intent_id,),
            )
        ]
    finally:
        conn.close()


# 1. Audience 部分 PATCH 不改变未提交字段
def test_partial_audience_patch_keeps_every_unsubmitted_field(client):
    created = client.post('/api/audiences', json=_rich_audience()).json()
    response = client.patch(f'/api/audiences/{created["id"]}', json={
        'name': '只改名字', 'expected_version': created['version'],
    })
    assert response.status_code == 200
    body = response.json()
    assert body['name'] == '只改名字'
    for key in ('brand_id', 'code', 'definition', 'scenarios', 'needs',
                'pain_points', 'decision_factors', 'evidence_summary',
                'source_kind', 'source_note', 'evidence_status', 'status',
                'archived_at', 'created_at'):
        assert body[key] == created[key], f'{key} was overwritten by a partial PATCH'
    assert body['version'] == created['version'] + 1


# 2. 已验证 Audience 不会被部分 PATCH 意外降级
def test_verified_audience_is_not_downgraded_by_partial_patch(client):
    created = client.post('/api/audiences', json=_rich_audience(
        source_kind='interview', source_note='2026-10 访谈纪要 12 份',
        evidence_status='verified',
    )).json()
    assert created['is_verified'] is True and created['status'] == 'active'
    body = client.patch(f'/api/audiences/{created["id"]}', json={
        'name': '改名', 'expected_version': created['version'],
    }).json()
    assert body['evidence_status'] == 'verified'
    assert body['is_verified'] is True
    assert body['source_kind'] == 'interview'
    assert body['source_note'] == '2026-10 访谈纪要 12 份'
    assert body['status'] == 'active'
    assert body['scenarios'] == created['scenarios']


# 3. Intent 部分 PATCH 不会清空 audience_ids
def test_partial_intent_patch_does_not_clear_audience_ids(client):
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    intent = client.post('/api/intents', json=_rich_intent(
        audience_ids=[audience['id']],
    )).json()
    assert intent['audience_ids'] == [audience['id']]
    body = client.patch(f'/api/intents/{intent["id"]}', json={
        'name': '只改名字', 'expected_version': intent['version'],
    }).json()
    assert body['audience_ids'] == [audience['id']]
    assert body['code'] == intent['code']
    assert body['priority'] == intent['priority']


# 4. 更新 Intent 其他字段不会重建原有 Audience 关联
def test_unrelated_intent_update_never_rebuilds_existing_links(client, store):
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    intent = client.post('/api/intents', json=_rich_intent(
        audience_ids=[audience['id']],
    )).json()
    # Simulate hand-curated link metadata; a delete+insert would destroy it.
    conn = sqlite3.connect(store.path)
    try:
        conn.execute(
            'UPDATE intent_audience_links SET relevance=?, rationale=?, created_at=? '
            'WHERE intent_id=? AND audience_id=?',
            ('primary', '人工标注：核心客群', '2020-01-01T00:00:00', intent['id'],
             audience['id']),
        )
        conn.commit()
    finally:
        conn.close()
    before = _links(store, intent['id'])

    updated = client.patch(f'/api/intents/{intent["id"]}', json={
        'name': '其他字段更新', 'priority': 2,
        'expected_version': intent['version'],
    })
    assert updated.status_code == 200
    assert _links(store, intent['id']) == before
    assert updated.json()['priority'] == 2


def test_audience_link_diff_only_adds_and_removes_what_was_requested(client, store):
    a1 = client.post('/api/audiences', json=_rich_audience(code='A1')).json()
    a2 = client.post('/api/audiences', json=_rich_audience(code='A2')).json()
    a3 = client.post('/api/audiences', json=_rich_audience(code='A3')).json()
    intent = client.post('/api/intents', json=_rich_intent(
        audience_ids=[a1['id'], a2['id']],
    )).json()
    kept = {row['audience_id']: row for row in _links(store, intent['id'])}

    body = client.patch(f'/api/intents/{intent["id"]}', json={
        'audience_ids': [a1['id'], a3['id']],
        'expected_version': intent['version'],
    }).json()
    assert set(body['audience_ids']) == {a1['id'], a3['id']}
    after = {row['audience_id']: row for row in _links(store, intent['id'])}
    assert after[a1['id']] == kept[a1['id']], 'kept link was rebuilt'
    assert a2['id'] not in after
    assert a3['id'] in after


# 5. 已归档 Audience 的既有关联不阻止 Intent 正常编辑
def test_archived_audience_link_does_not_block_intent_edits(client):
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    intent = client.post('/api/intents', json=_rich_intent(
        audience_ids=[audience['id']],
    )).json()
    archived = client.patch(f'/api/audiences/{audience["id"]}', json={
        'status': 'archived', 'expected_version': audience['version'],
    })
    assert archived.status_code == 200

    edited = client.patch(f'/api/intents/{intent["id"]}', json={
        'name': '归档客群后仍可编辑', 'expected_version': intent['version'],
    })
    assert edited.status_code == 200
    assert edited.json()['audience_ids'] == [audience['id']]

    # An archived audience must not be a *new* link target, but a submitted
    # list that keeps historical links must not delete them either.
    kept = client.patch(f'/api/intents/{intent["id"]}', json={
        'audience_ids': [], 'expected_version': edited.json()['version'],
    })
    assert kept.status_code == 200
    assert kept.json()['audience_ids'] == [audience['id']]


def test_archived_audience_cannot_become_a_new_link_target(store, service):
    audience = service.create_audience(_rich_audience())
    intent = service.create_intent(_rich_intent(audience_ids=[]))
    service.update_audience(audience['id'], {
        'status': 'archived', 'expected_version': audience['version'],
    })
    with pytest.raises(ValueError, match='已归档客群不能作为新关联目标'):
        service.update_intent(intent['id'], {
            'audience_ids': [audience['id']],
            'expected_version': intent['version'],
        })
    assert service.get_intent(intent['id'])['audience_ids'] == []


# 6. 归档 Intent 保留所有历史关联与 Question 映射
def test_archiving_intent_preserves_all_historical_links_and_mappings(client, store):
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    intent = client.post('/api/intents', json=_rich_intent(
        audience_ids=[audience['id']],
    )).json()
    question = _question(store)
    assert client.post(f'/api/intents/{intent["id"]}/questions', json={
        'question_id': question['id'], 'question_version': question['version'],
        'role': 'primary', 'coverage_note': '覆盖核心需求',
    }).status_code == 201

    archived = client.patch(f'/api/intents/{intent["id"]}', json={
        'status': 'archived', 'expected_version': intent['version'],
    })
    assert archived.status_code == 200
    assert archived.json()['status'] == 'archived'
    assert archived.json()['audience_ids'] == [audience['id']]
    assert archived.json()['question_coverage']['total'] == 1
    assert _links(store, intent['id'])


def test_archiving_rejects_an_audience_link_change_instead_of_ignoring_it(client):
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    intent = client.post('/api/intents', json=_rich_intent(
        audience_ids=[audience['id']],
    )).json()
    response = client.patch(f'/api/intents/{intent["id"]}', json={
        'status': 'archived', 'audience_ids': [],
        'expected_version': intent['version'],
    })
    assert response.status_code == 422
    assert '归档' in response.json()['detail']
    assert client.get(f'/api/intents/{intent["id"]}').json()['audience_ids'] == [audience['id']]


# 7. 已归档 Intent 不能通过 DELETE 删除 Question 映射
def test_archived_intent_rejects_deleting_a_historical_mapping(client, store):
    intent = client.post('/api/intents', json=_rich_intent()).json()
    question = _question(store)
    assert client.post(f'/api/intents/{intent["id"]}/questions', json={
        'question_id': question['id'], 'question_version': question['version'],
        'role': 'primary', 'coverage_note': '覆盖核心需求',
    }).status_code == 201
    assert client.patch(f'/api/intents/{intent["id"]}', json={
        'status': 'archived', 'expected_version': intent['version'],
    }).status_code == 200

    response = client.delete(f'/api/intents/{intent["id"]}/questions/{question["id"]}')
    assert response.status_code == 422
    assert '归档' in response.json()['detail']
    assert client.get(f'/api/intents/{intent["id"]}').json()['question_coverage']['total'] == 1


# 8. UserIntent 所有可读写字段完成 API 往返
def test_user_intent_writable_fields_round_trip_and_code_is_immutable(client):
    created = client.post('/api/intents', json=_rich_intent()).json()
    expected = {
        'code': 'INT-ROUNDTRIP', 'category': 'comparison',
        'description': '比较型意图', 'situation': '购买前搜索',
        'context': {'channel': 'search'},
        'success_criteria': {'coverage': 'core'}, 'priority': 4,
        'source_type': 'manual', 'source_snapshot': {'batch': '2026-11'},
    }
    for key, value in expected.items():
        assert created[key] == value, f'{key} missing from the create response'

    fetched = client.get(f'/api/intents/{created["id"]}').json()
    for key, value in expected.items():
        assert fetched[key] == value, f'{key} missing from GET'

    changes = {
        'name': '更新后的意图', 'user_job': '新的用户任务',
        'situation': '复购前搜索', 'desired_outcome': '得到更新的建议',
        'category': 'repurchase', 'description': '更新描述',
        'context': {'channel': 'social'},
        'success_criteria': {'coverage': 'full'}, 'priority': 1,
        'source_type': 'analytics', 'source_snapshot': {'batch': '2026-12'},
    }
    updated = client.patch(f'/api/intents/{created["id"]}', json={
        **changes, 'expected_version': created['version'],
    })
    assert updated.status_code == 200
    assert client.get(f'/api/intents/{created["id"]}').json() == updated.json()
    for key, value in changes.items():
        assert updated.json()[key] == value, f'{key} was not persisted'
    assert updated.json()['code'] == 'INT-ROUNDTRIP'

    # code is immutable: it is not accepted by the PATCH contract at all.
    rejected = client.patch(f'/api/intents/{created["id"]}', json={
        'code': 'CHANGED', 'expected_version': updated.json()['version'],
    })
    assert rejected.status_code == 422
    assert client.get(f'/api/intents/{created["id"]}').json()['code'] == 'INT-ROUNDTRIP'


# 9. 历史 Question Version 映射的状态与 stale 一致
def test_historical_question_version_mapping_is_immediately_stale(client, store):
    intent = client.post('/api/intents', json=_rich_intent()).json()
    question = _question(store)
    store.upsert_question({
        'id': question['id'], 'brand_id': 'hepu',
        'prompt': '赫璞的成分安全吗？（修订版）',
        'platforms': ['Kimi'], 'source': 'stage-c-tests',
    })
    mapping = client.post(f'/api/intents/{intent["id"]}/questions', json={
        'question_id': question['id'], 'question_version': 1,
        'role': 'primary', 'coverage_note': '绑定历史版本',
    })
    assert mapping.status_code == 201
    body = mapping.json()
    assert body['question_version'] == 1
    assert body['mapping_status'] == 'needs_review'
    assert body['stale'] is True
    assert body['review_required_at']

    coverage = client.get(f'/api/intents/{intent["id"]}').json()['question_coverage']
    item = coverage['items'][0]
    assert item['mapping_status'] == 'needs_review'
    assert item['stale'] is True
    assert item['review_required_at']
    assert coverage['needs_review'] == coverage['stale_count'] == 1


def test_version_trigger_maintains_mapping_updated_at(store, service):
    intent = service.create_intent(_rich_intent())
    question = _question(store)
    service.link_question(intent['id'], {
        'question_id': question['id'], 'question_version': question['version'],
        'role': 'primary', 'coverage_note': '核心覆盖',
    })
    conn = sqlite3.connect(store.path)
    try:
        before = conn.execute(
            'SELECT mapping_status, updated_at, review_required_at '
            'FROM user_intent_questions WHERE intent_id=?', (intent['id'],),
        ).fetchone()
    finally:
        conn.close()
    assert before[0] == 'active'

    store.upsert_question({
        'id': question['id'], 'brand_id': 'hepu',
        'prompt': '赫璞的成分安全吗？（修订版）',
        'platforms': ['Kimi'], 'source': 'stage-c-tests',
    })
    conn = sqlite3.connect(store.path)
    try:
        after = conn.execute(
            'SELECT mapping_status, updated_at, review_required_at '
            'FROM user_intent_questions WHERE intent_id=?', (intent['id'],),
        ).fetchone()
    finally:
        conn.close()
    assert after[0] == 'needs_review'
    assert after[2]
    assert after[1] == after[2], 'trigger must maintain updated_at'
    assert after[1] != before[1]


# 10. 非法 brand_id 返回 422
@pytest.mark.parametrize('path', ['/api/audiences', '/api/intents'])
def test_unknown_brand_in_list_scope_returns_422(client, path):
    response = client.get(f'{path}?brand_id=not-a-brand')
    # BrandId | None is enforced by FastAPI's query validation (422) before the
    # service runs; the service keeps validate_brand() as defence in depth.
    assert response.status_code == 422
    assert 'brand_id' in response.json()['detail']
    assert client.get(f'{path}?brand_id=hepu').status_code == 200


@pytest.mark.parametrize('method', ['list_audiences', 'list_intents'])
def test_service_still_rejects_unknown_brand_without_http(service, method):
    """Direct service calls must not rely on FastAPI's query validation."""
    with pytest.raises(ValueError, match='品牌'):
        getattr(service, method)(brand_id='not-a-brand')


def test_unknown_brand_in_create_returns_422(client):
    assert client.post('/api/audiences', json=_rich_audience(
        brand_id='not-a-brand',
    )).status_code == 422


def test_patch_cannot_transfer_an_entity_to_another_brand(client):
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    intent = client.post('/api/intents', json=_rich_intent()).json()
    for path, version in (
        (f'/api/audiences/{audience["id"]}', audience['version']),
        (f'/api/intents/{intent["id"]}', intent['version']),
    ):
        response = client.patch(path, json={
            'brand_id': 'mediste', 'expected_version': version,
        })
        assert response.status_code == 422
        assert '不能更换所属品牌' in response.json()['detail']
        # An explicitly submitted null must be rejected, not silently ignored.
        null_response = client.patch(path, json={
            'brand_id': None, 'expected_version': version,
        })
        assert null_response.status_code == 422
        assert 'brand_id' in null_response.json()['detail']
    assert client.get(f'/api/audiences/{audience["id"]}').json()['brand_id'] == 'hepu'
    assert client.get(f'/api/intents/{intent["id"]}').json()['brand_id'] == 'hepu'


# 11. 数据库直接 SQL 删除被引用 Question Version 必须被拒绝
def test_composite_fk_rejects_deleting_a_referenced_question_version(store, service):
    intent = service.create_intent(_rich_intent())
    question = _question(store)
    service.link_question(intent['id'], {
        'question_id': question['id'], 'question_version': question['version'],
        'role': 'primary', 'coverage_note': '核心覆盖',
    })
    conn = sqlite3.connect(store.path)
    try:
        conn.execute('PRAGMA foreign_keys=ON')
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                'DELETE FROM question_versions WHERE question_id=? AND version=?',
                (question['id'], question['version']),
            )
        assert conn.execute(
            'SELECT COUNT(*) FROM question_versions WHERE question_id=?',
            (question['id'],),
        ).fetchone()[0] == 1
    finally:
        conn.close()


# ---------------------------------------------- ITERATION 2: second review
# P2-1 explicit null, P2-2 BrandId alignment, P2-3 empty PATCH.
AUDIENCE_COLLECTION_FIELDS = (
    'scenarios', 'needs', 'pain_points', 'decision_factors', 'evidence_summary',
)
INTENT_COLLECTION_FIELDS = (
    'audience_ids', 'context', 'success_criteria', 'source_snapshot',
)


@pytest.mark.parametrize('field', AUDIENCE_COLLECTION_FIELDS)
def test_explicit_null_audience_collection_is_rejected_without_clearing(client, field):
    """P2-1: an OpenAPI array/object is not nullable; null must not erase data."""
    created = client.post('/api/audiences', json=_rich_audience()).json()
    response = client.patch(f'/api/audiences/{created["id"]}', json={
        field: None, 'expected_version': created['version'],
    })
    assert response.status_code == 422
    assert field in response.json()['detail']
    unchanged = client.get(f'/api/audiences/{created["id"]}').json()
    assert unchanged[field] == created[field], f'{field} was silently cleared'
    assert unchanged['version'] == created['version'], 'version must not be consumed'


@pytest.mark.parametrize('field', INTENT_COLLECTION_FIELDS)
def test_explicit_null_intent_collection_is_rejected_without_clearing(client, field):
    """P2-1: audience_ids=null must not delete every live Audience link."""
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    created = client.post('/api/intents', json=_rich_intent(
        audience_ids=[audience['id']],
    )).json()
    response = client.patch(f'/api/intents/{created["id"]}', json={
        field: None, 'expected_version': created['version'],
    })
    assert response.status_code == 422
    assert field in response.json()['detail']
    unchanged = client.get(f'/api/intents/{created["id"]}').json()
    assert unchanged[field] == created[field], f'{field} was silently cleared'
    assert unchanged['audience_ids'] == [audience['id']]
    assert unchanged['version'] == created['version']


def test_explicit_empty_collections_are_a_valid_clear(client):
    """P2-1: explicit [] / {} really clears; only null is forbidden."""
    created = client.post('/api/audiences', json=_rich_audience()).json()
    cleared = client.patch(f'/api/audiences/{created["id"]}', json={
        'scenarios': [], 'needs': [], 'evidence_summary': {},
        'expected_version': created['version'],
    })
    assert cleared.status_code == 200
    body = cleared.json()
    assert body['scenarios'] == [] and body['needs'] == []
    assert body['evidence_summary'] == {}
    assert body['pain_points'] == created['pain_points']


def test_explicit_empty_audience_ids_releases_live_links(client):
    """P2-1: an explicitly submitted [] still means a deliberate release."""
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    intent = client.post('/api/intents', json=_rich_intent(
        audience_ids=[audience['id']],
    )).json()
    cleared = client.patch(f'/api/intents/{intent["id"]}', json={
        'audience_ids': [], 'expected_version': intent['version'],
    })
    assert cleared.status_code == 200
    assert cleared.json()['audience_ids'] == []


def test_service_layer_also_rejects_explicit_null(service):
    """P2-1 defence in depth: callers bypassing the DTO get the same guard."""
    audience = service.create_audience(_rich_audience())
    intent = service.create_intent(_rich_intent())
    with pytest.raises(ValueError, match='null'):
        service.update_audience(audience['id'], {
            'scenarios': None, 'expected_version': audience['version'],
        })
    with pytest.raises(ValueError, match='null'):
        service.update_intent(intent['id'], {
            'context': None, 'expected_version': intent['version'],
        })
    assert service.get_audience(audience['id'])['scenarios'] == audience['scenarios']
    assert service.get_intent(intent['id'])['version'] == intent['version']


def test_null_on_create_is_rejected_too(client):
    """P2-1: the rule is uniform for create and PATCH."""
    assert client.post('/api/audiences', json={
        **_rich_audience(), 'scenarios': None,
    }).status_code == 422
    assert client.post('/api/intents', json={
        **_rich_intent(), 'context': None,
    }).status_code == 422


def test_empty_patch_is_rejected_without_consuming_a_version(client):
    """P2-3: expected_version alone must not bump row_version / updated_at."""
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    intent = client.post('/api/intents', json=_rich_intent()).json()
    for path, record in (
        (f'/api/audiences/{audience["id"]}', audience),
        (f'/api/intents/{intent["id"]}', intent),
    ):
        response = client.patch(path, json={'expected_version': record['version']})
        assert response.status_code == 422
        assert '未提交任何待更新字段' in response.json()['detail']
        after = client.get(path).json()
        assert after['version'] == record['version']
        assert after['updated_at'] == record['updated_at']

        # A subsequent legitimate update with the still-current version works.
        body = {'name': '合法的后续更新', 'expected_version': record['version']}
        assert client.patch(path, json=body).status_code == 200
        assert client.get(path).json()['version'] == record['version'] + 1


def test_brand_id_only_patch_is_also_a_noop(client):
    """P2-3: a scope assertion alone is not an update field."""
    audience = client.post('/api/audiences', json=_rich_audience()).json()
    response = client.patch(f'/api/audiences/{audience["id"]}', json={
        'brand_id': 'hepu', 'expected_version': audience['version'],
    })
    assert response.status_code == 422
    assert '未提交任何待更新字段' in response.json()['detail']
    assert client.get(f'/api/audiences/{audience["id"]}').json()['version'] == audience['version']
