import pytest

from workbench.store import Store


def test_empty_metrics_and_mock_isolation(tmp_path):
    store = Store(tmp_path / 'test.db')
    assert store.overview()['metrics']['mention_rate'] is None
    store.save_observation({'brand_id': 'hepu', 'question': '推荐草本', 'platform': 'Kimi', 'answer': '赫璞', 'status': 'completed', 'is_mock': True})
    assert store.overview()['metrics']['valid_samples'] == 0
    store.save_observation({'brand_id': 'hongdetang', 'question': '推荐草本', 'platform': 'Kimi', 'answer': '弘德堂', 'status': 'completed'})
    assert store.overview('hepu')['metrics']['valid_samples'] == 0
    assert store.overview('hongdetang')['metrics']['mention_rate'] == 1


def test_question_versions_and_transactions(tmp_path):
    store = Store(tmp_path / 'test.db')
    first = store.upsert_question({'id': 'q1', 'brand_id': 'hepu', 'prompt': '赫璞是什么'})
    second = store.upsert_question({'id': 'q1', 'brand_id': 'hepu', 'prompt': '赫璞是谁出品'})
    assert first['version'] == 1 and second['version'] == 2
    with store.connect() as conn:
        assert conn.execute('select count(*) from question_versions').fetchone()[0] == 2
    with pytest.raises(ValueError):
        store.save_observation({'brand_id': 'other', 'answer': 'unknown'})


def test_one_active_batch_and_foreign_key_failures_roll_back(tmp_path):
    import sqlite3
    store = Store(tmp_path / 'test.db')
    store.insert('batches', {'id': 'one', 'created_at': '2026-01-01'})
    with pytest.raises(sqlite3.IntegrityError):
        store.insert('batches', {'id': 'two', 'created_at': '2026-01-01'})
    assert len(store.list('batches')) == 1
    with pytest.raises(sqlite3.IntegrityError):
        store.save_observation({'brand_id': 'hepu', 'batch_id': 'missing'})
    assert store.list('observations') == []


def test_observation_evidence_brand_cannot_override_parent(tmp_path):
    store = Store(tmp_path / 'test.db')
    record = store.save_observation({'brand_id': 'hepu', 'status': 'completed', 'answer': '资料'}, [{'brand_id': 'mediste', 'kind': 'citation', 'url': 'https://example.com'}])
    assert store.list('evidence')[0]['brand_id'] == record['brand_id']


def test_concurrent_connections_are_independent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    store = Store(tmp_path / 'test.db')
    def save(index):
        return store.save_observation({'brand_id': 'hepu', 'answer': f'资料{index}'})['id']
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(save, range(20)))
    assert len(set(ids)) == 20
    assert len(store.list('observations')) == 20


def test_mock_questions_are_not_formal_catalog_and_metadata_versions_update(tmp_path):
    store = Store(tmp_path / 'test.db')
    store.upsert_question({'id': 'demo_q', 'brand_id': 'hepu', 'prompt': '演示', 'is_mock': True})
    assert store.list('questions') == []
    assert store.list('questions', include_mock=True)[0]['is_mock']
    store.upsert_question({'id': 'q1', 'brand_id': 'hepu', 'prompt': '产品', 'entity_ids': ['old']})
    updated = store.upsert_question({'id': 'q1', 'brand_id': 'hepu', 'prompt': '产品', 'entity_ids': ['new']})
    assert updated['entity_ids'] == ['new'] and updated['version'] == 2


def test_demo_overview_counts_only_demo_not_real_records(tmp_path):
    store = Store(tmp_path / 'test.db')
    for mock in [True, False]:
        store.save_observation({'brand_id': 'hepu', 'question': '推荐', 'answer': '赫璞', 'status': 'completed', 'is_mock': mock})
    assert store.overview()['metrics']['valid_samples'] == 1
    result = store.overview(include_mock=True)
    assert result['metrics']['valid_samples'] == 1 and result['sample_scope'] == 'demo'


def test_overview_groups_open_diagnoses_without_losing_original_ids(tmp_path):
    store = Store(tmp_path / 'test.db')
    ids = []
    for index in range(2):
        obs = store.save_observation({'brand_id': 'hepu', 'question': '赫璞介绍', 'answer': '赫璞', 'status': 'completed', 'platform': 'DeepSeek' if index == 0 else '豆包'})
        issue = store.insert('diagnoses', {'brand_id': 'hepu', 'observation_id': obs['id'], 'kind': 'insufficient_evidence',
            'title': '回答来源待核对', 'observation': '无核验引用', 'evidence': [{'type': 'answer', 'verification_status': 'unknown'}] if index == 0 else [{'type': 'citation', 'verification_status': 'unverified'}],
            'hypothesis': '待核实', 'unknowns': ['未知'], 'suggested_action': 'supplement_sources', 'acceptance': '复测', 'created_at': '2026-01-01'})
        ids.append(issue['id'])
    result = store.overview()
    assert result['metrics']['pending_issues'] == 1
    assert result['metrics']['pending_observations'] == 2
    assert result['issues'][0]['count'] == 2
    assert set(result['issues'][0]['diagnosis_ids']) == set(ids)
    assert set(result['issues'][0]['platforms']) == {'DeepSeek', '豆包'}


def test_legacy_generic_citation_diagnoses_are_retired_on_store_open(tmp_path):
    database = tmp_path / 'test.db'
    store = Store(database)
    observation = store.save_observation({'brand_id': 'hongdetang', 'question': '弘德堂', 'answer': '弘德堂', 'status': 'completed'})
    issue = store.insert('diagnoses', {'brand_id': 'hongdetang', 'observation_id': observation['id'],
        'kind': 'insufficient_evidence', 'title': '缺少已核验的引用依据', 'observation': '回答提及品牌',
        'hypothesis': '待核实', 'unknowns': [], 'suggested_action': 'supplement_sources',
        'acceptance': '复测', 'created_at': '2026-10-27'})

    Store(database)

    assert store.get('diagnoses', issue['id'])['status'] == 'superseded'


def test_trend_requires_five_samples_per_day_and_matching_question_scope(tmp_path):
    store = Store(tmp_path / 'test.db')
    for day in ('2026-10-20', '2026-10-21'):
        for index in range(5):
            store.save_observation({'brand_id': 'hepu', 'question': '赫璞是什么', 'question_version': 1,
                'platform': 'Kimi', 'channel': 'web', 'answer': '赫璞公开资料', 'status': 'completed',
                'capture_settings': {'model': 'test-model', 'effective_deep_mode': False, 'effective_web_search': True},
                'collected_at': f'{day}T12:00:00+00:00'})
    result = store.overview()
    assert len(result['trend']) == 2
    assert all(point['samples'] == 5 for point in result['trend'])
    assert result['trend_note'].startswith('每个品牌')


def test_trend_hides_when_multiple_question_cohorts_could_form_one_brand_line(tmp_path):
    store = Store(tmp_path / 'test.db')
    for question in ('问题一', '问题二'):
        for day in ('2026-10-20', '2026-10-21'):
            for _ in range(5):
                store.save_observation({'brand_id': 'hepu', 'question': question, 'question_version': 1,
                    'platform': 'Kimi', 'channel': 'web', 'answer': '赫璞公开资料', 'status': 'completed',
                'capture_settings': {'model': 'test-model', 'effective_deep_mode': False, 'effective_web_search': True},
                    'collected_at': f'{day}T12:00:00+00:00'})
    result = store.overview()
    assert result['trend'] == []
    assert '多个满足样本门槛' in result['trend_note']


def test_trend_excludes_unknown_and_changed_capture_settings(tmp_path):
    store = Store(tmp_path / 'test.db')
    for day, search in (('2026-10-20', False), ('2026-10-21', True)):
        for _ in range(5):
            store.save_observation({'brand_id': 'hepu', 'question': '同一问题', 'question_version': 1,
                'platform': 'Kimi', 'channel': 'web', 'answer': '赫璞', 'status': 'completed',
                'capture_settings': {'model': 'test-model', 'effective_deep_mode': False, 'effective_web_search': search},
                'collected_at': f'{day}T12:00:00+00:00'})
    assert store.overview()['trend'] == []
    with store.connect() as conn:
        conn.execute("UPDATE observations SET extra='{}'")
    assert store.overview()['trend'] == []
