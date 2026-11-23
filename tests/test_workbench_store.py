import sqlite3

import pytest
from db_fixture import make_store

from workbench.store import Store


def test_empty_metrics_and_mock_isolation(tmp_path):
    store = make_store(tmp_path / 'test.db')
    assert store.overview()['metrics']['mention_rate'] is None
    store.save_observation({'brand_id': 'hepu', 'question': '推荐草本', 'platform': 'Kimi', 'answer': '赫璞', 'status': 'completed', 'is_mock': True})
    assert store.overview()['metrics']['valid_samples'] == 0
    store.save_observation({'brand_id': 'hongdetang', 'question': '推荐草本', 'platform': 'Kimi', 'answer': '弘德堂', 'status': 'completed'})
    assert store.overview('hepu')['metrics']['valid_samples'] == 0
    assert store.overview('hongdetang')['metrics']['mention_rate'] == 1


def test_question_versions_and_transactions(tmp_path):
    store = make_store(tmp_path / 'test.db')
    first = store.upsert_question({'id': 'q1', 'brand_id': 'hepu', 'prompt': '赫璞是什么'})
    second = store.upsert_question({'id': 'q1', 'brand_id': 'hepu', 'prompt': '赫璞是谁出品'})
    assert first['version'] == 1 and second['version'] == 2
    with store.connect() as conn:
        assert conn.execute('select count(*) from question_versions').fetchone()[0] == 2
    with pytest.raises(ValueError):
        store.save_observation({'brand_id': 'other', 'answer': 'unknown'})


def test_one_active_batch_and_foreign_key_failures_roll_back(tmp_path):
    import sqlite3
    store = make_store(tmp_path / 'test.db')
    store.insert('batches', {'id': 'one', 'created_at': '2026-01-01'})
    with pytest.raises(sqlite3.IntegrityError):
        store.insert('batches', {'id': 'two', 'created_at': '2026-01-01'})
    assert len(store.list('batches')) == 1
    with pytest.raises(sqlite3.IntegrityError):
        store.save_observation({'brand_id': 'hepu', 'batch_id': 'missing'})
    assert store.list('observations') == []


def test_read_connection_is_query_only_and_does_not_create_database(tmp_path):
    import sqlite3

    missing = Store.__new__(Store)
    missing.path = tmp_path / 'absent.db'
    with pytest.raises(sqlite3.OperationalError), missing.read_connection():
        pass
    assert not missing.path.exists()

    store = make_store(tmp_path / 'existing.db')
    with store.read_connection() as conn:
        assert conn.execute('PRAGMA query_only').fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO brands(id,name,color) VALUES('test','Test','#000')")


def test_observation_evidence_brand_cannot_override_parent(tmp_path):
    store = make_store(tmp_path / 'test.db')
    record = store.save_observation({'brand_id': 'hepu', 'status': 'completed', 'answer': '资料'}, [{'brand_id': 'mediste', 'kind': 'citation', 'url': 'https://example.com'}])
    assert store.list('evidence')[0]['brand_id'] == record['brand_id']


def test_concurrent_connections_are_independent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    store = make_store(tmp_path / 'test.db')
    def save(index):
        return store.save_observation({'brand_id': 'hepu', 'answer': f'资料{index}'})['id']
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(save, range(20)))
    assert len(set(ids)) == 20
    assert len(store.list('observations')) == 20


def test_mock_questions_are_not_formal_catalog_and_metadata_versions_update(tmp_path):
    store = make_store(tmp_path / 'test.db')
    store.upsert_question({'id': 'demo_q', 'brand_id': 'hepu', 'prompt': '演示', 'is_mock': True})
    assert store.list('questions') == []
    assert store.list('questions', include_mock=True)[0]['is_mock']
    store.upsert_question({'id': 'q1', 'brand_id': 'hepu', 'prompt': '产品', 'entity_ids': ['old']})
    updated = store.upsert_question({'id': 'q1', 'brand_id': 'hepu', 'prompt': '产品', 'entity_ids': ['new']})
    assert updated['entity_ids'] == ['new'] and updated['version'] == 2


def test_demo_overview_counts_only_demo_not_real_records(tmp_path):
    store = make_store(tmp_path / 'test.db')
    for mock in [True, False]:
        store.save_observation({'brand_id': 'hepu', 'question': '推荐', 'answer': '赫璞', 'status': 'completed', 'is_mock': mock})
    assert store.overview()['metrics']['valid_samples'] == 1
    result = store.overview(include_mock=True)
    assert result['metrics']['valid_samples'] == 1 and result['sample_scope'] == 'demo'


def test_overview_groups_open_diagnoses_without_losing_original_ids(tmp_path):
    store = make_store(tmp_path / 'test.db')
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


def test_legacy_generic_citation_diagnoses_are_retired_by_the_migration(tmp_path):
    """The retirement is a versioned data migration, not a Store side effect."""
    from db_fixture import adopt_legacy, create_legacy_database

    database = create_legacy_database(tmp_path / 'legacy.db')
    with sqlite3.connect(database) as conn:
        conn.execute(
            "INSERT INTO brands VALUES('hongdetang','弘德堂','#3976e8')"
        )
        conn.execute(
            "INSERT INTO observations(id,brand_id,question,answer,status,created_at)"
            " VALUES('obs1','hongdetang','弘德堂','弘德堂','completed','2026-10-27')"
        )
        conn.execute(
            "INSERT INTO diagnoses(id,brand_id,observation_id,kind,title,observation,"
            "hypothesis,suggested_action,acceptance,created_at)"
            " VALUES('d1','hongdetang','obs1','insufficient_evidence','缺少引用',"
            "'回答提及品牌','待核实','supplement_sources','复测','2026-10-27')"
        )
        conn.commit()

    adopt_legacy(database)

    store = Store(database)
    assert store.get('diagnoses', 'd1')['status'] == 'superseded'
    # Reopening must not rewrite anything: the migration is the only writer.
    assert Store(database).get('diagnoses', 'd1')['status'] == 'superseded'


def test_trend_requires_five_samples_per_day_and_matching_question_scope(tmp_path):
    store = make_store(tmp_path / 'test.db')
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
    store = make_store(tmp_path / 'test.db')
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
    store = make_store(tmp_path / 'test.db')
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


def test_discovery_metadata_in_extra_preserves_legacy_observations_across_reopen(
    tmp_path,
):
    import json

    database = tmp_path / "compatibility.db"
    store = make_store(database)
    legacy = store.save_observation(
        {
            "id": "legacy-observation",
            "brand_id": "hepu",
            "question": "旧版问题",
            "platform": "Kimi",
            "answer": "旧版原始回答",
            "status": "completed",
            "source": "legacy-import",
            "external_id": "legacy-source-1",
            "raw_capture": "旧版完整采集内容",
        }
    )
    assert legacy["raw_capture"] == "旧版完整采集内容"
    assert legacy.get("question_set_version") is None

    current = store.save_observation(
        {
            "id": "versioned-observation",
            "brand_id": "hepu",
            "question": "版本化问题",
            "platform": "Kimi",
            "answer": "版本化回答",
            "status": "completed",
            "source": "runtime",
            "external_id": "runtime-source-1",
            "raw_capture": "版本化完整采集内容",
            "question_set_version": "geo-core/hepu/v1",
            "alias_version": "hepu-aliases/v1",
            "effective_config_fingerprint": "unknown",
        }
    )
    assert current["question_set_version"] == "geo-core/hepu/v1"
    assert current["alias_version"] == "hepu-aliases/v1"
    assert current["effective_config_fingerprint"] == "unknown"

    # A previous reader can keep extra as opaque JSON while reading known columns.
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT id, answer, extra FROM observations ORDER BY id"
        ).fetchall()
    raw_rows = {row["id"]: dict(row) for row in rows}
    legacy_extra = json.loads(raw_rows["legacy-observation"]["extra"])
    current_extra = json.loads(raw_rows["versioned-observation"]["extra"])
    assert raw_rows["legacy-observation"]["answer"] == "旧版原始回答"
    assert legacy_extra["raw_capture"] == "旧版完整采集内容"
    assert raw_rows["versioned-observation"]["answer"] == "版本化回答"
    assert current_extra["raw_capture"] == "版本化完整采集内容"
    assert current_extra["question_set_version"] == "geo-core/hepu/v1"
    assert current_extra["alias_version"] == "hepu-aliases/v1"
    assert current_extra["effective_config_fingerprint"] == "unknown"

    reopened = Store(database)
    assert (
        reopened.get("observations", "legacy-observation")["raw_capture"]
        == "旧版完整采集内容"
    )
    assert (
        reopened.get("observations", "versioned-observation")["alias_version"]
        == "hepu-aliases/v1"
    )
    assert len(reopened.list('observations')) == 2


def test_baseline_keeps_legacy_observations_and_accepts_new_metadata(tmp_path):
    """Adopting a legacy database must not rewrite a single existing row."""
    import json

    from db_fixture import adopt_legacy, create_legacy_database

    database = create_legacy_database(tmp_path / 'head-schema.db')
    legacy_extra = json.dumps(
        {"raw_capture": "旧版原始采集内容", "custom_key": {"v": 1}},
        ensure_ascii=False,
    )
    with sqlite3.connect(database) as writer:
        writer.execute("INSERT INTO brands VALUES('hepu','赫璞 HEPU','#49a58b')")
        writer.execute(
            "INSERT INTO observations"
            " (id,brand_id,question,platform,answer,status,source,external_id,"
            "  created_at,extra)"
            " VALUES('pre-discovery-row','hepu','旧版固定问题','Kimi','旧版原始回答',"
            "        'completed','legacy-import','legacy-1',"
            "        '2026-10-01T00:00:00+00:00',?)",
            (legacy_extra,),
        )
        writer.commit()
        before_schema = tuple(tuple(row) for row in writer.execute(
            "PRAGMA table_info(observations)"
        ))
        before_row = tuple(writer.execute(
            "SELECT id, answer, status, extra FROM observations"
        ).fetchone())

    adopt_legacy(database)

    reader = Store(database)
    with reader.connect() as conn:
        after_schema = tuple(tuple(row) for row in conn.execute(
            "PRAGMA table_info(observations)"
        ))
        after_row = tuple(conn.execute(
            "SELECT id, answer, status, extra FROM observations"
        ).fetchone())
    assert after_schema == before_schema
    assert after_row == before_row
    assert reader.get("observations", "pre-discovery-row")["raw_capture"] == (
        "旧版原始采集内容"
    )

    reader.save_observation(
        {
            "id": "post-discovery-row",
            "brand_id": "hepu",
            "question": "新口径问题",
            "platform": "Kimi",
            "answer": "新版原始回答",
            "status": "completed",
            "geo_core_version": "geo-core/hepu/v1",
            "alias_version": "hepu-aliases/v1",
            "effective_config_fingerprint": "unknown",
        }
    )

    reopened = Store(database)
    assert reopened.get("observations", "pre-discovery-row")["answer"] == (
        "旧版原始回答"
    )
    assert reopened.get("observations", "pre-discovery-row")["custom_key"] == {"v": 1}
    assert reopened.get("observations", "post-discovery-row")[
        "effective_config_fingerprint"
    ] == "unknown"
    with reopened.connect() as conn:
        assert tuple(tuple(row) for row in conn.execute(
            "PRAGMA table_info(observations)"
        )) == before_schema


def test_discovery_metadata_rollback_keeps_legacy_rows_and_schema_unchanged(tmp_path):
    import json
    import sqlite3

    database = tmp_path / "rollback-compatibility.db"
    store = make_store(database)
    legacy = store.save_observation(
        {
            "id": "legacy-before-upgrade",
            "brand_id": "hepu",
            "question": "旧版固定问题",
            "answer": "旧版原始回答",
            "platform": "Kimi",
            "status": "completed",
            "raw_capture": {"text": "旧版完整采集正文"},
            "legacy_extension": {"preserve": True},
        }
    )
    assert legacy["raw_capture"] == {"text": "旧版完整采集正文"}

    with store.connect() as conn:
        original_columns = tuple(
            row["name"] for row in conn.execute("PRAGMA table_info(observations)")
        )

    current = store.save_observation(
        {
            "id": "versioned-metadata",
            "brand_id": "hepu",
            "question": "版本化固定问题",
            "answer": "版本化原始回答",
            "platform": "Kimi",
            "status": "completed",
            "raw_capture": {"text": "保留原始回答"},
            "geo_core_version": "geo-core/hepu/v1",
            "alias_version": "hepu-aliases/v1",
            "effective_config_fingerprint": "unknown",
        }
    )
    assert current["effective_config_fingerprint"] == "unknown"

    with pytest.raises(sqlite3.IntegrityError):
        store.save_observation(
            {
                "id": "failed-metadata-write",
                "brand_id": "hepu",
                "question": "失败的写入",
                "answer": "不得留下半写入",
                "platform": "Kimi",
                "status": "completed",
                "geo_core_version": "geo-core/hepu/v2",
            },
            evidence=[{"id": "invalid-evidence", "kind": None}],
        )

    with store.connect() as conn:
        after_columns = tuple(
            row["name"] for row in conn.execute("PRAGMA table_info(observations)")
        )
        rows = conn.execute(
            "SELECT id, answer, extra FROM observations ORDER BY id"
        ).fetchall()
    assert after_columns == original_columns
    assert [row["id"] for row in rows] == [
        "legacy-before-upgrade",
        "versioned-metadata",
    ]
    decoded_extra = {row["id"]: json.loads(row["extra"]) for row in rows}
    assert decoded_extra["legacy-before-upgrade"]["raw_capture"] == {
        "text": "旧版完整采集正文"
    }
    assert decoded_extra["legacy-before-upgrade"]["legacy_extension"] == {
        "preserve": True
    }
    assert decoded_extra["versioned-metadata"]["raw_capture"] == {
        "text": "保留原始回答"
    }
    assert decoded_extra["versioned-metadata"]["geo_core_version"] == (
        "geo-core/hepu/v1"
    )

    # A reader that treats extra as opaque JSON can still read the original columns.
    with sqlite3.connect(database) as legacy_reader:
        legacy_answer, opaque_extra = legacy_reader.execute(
            "SELECT answer, extra FROM observations WHERE id='versioned-metadata'"
        ).fetchone()
    assert legacy_answer == "版本化原始回答"
    assert json.loads(opaque_extra)["alias_version"] == "hepu-aliases/v1"

    Store(database)
    Store(database)
    reopened = Store(database)
    assert reopened.get("observations", "legacy-before-upgrade")["raw_capture"] == {
        "text": "旧版完整采集正文"
    }
    assert reopened.get("observations", "versioned-metadata")[
        "effective_config_fingerprint"
    ] == "unknown"
    with reopened.connect() as conn:
        assert tuple(
            row["name"] for row in conn.execute("PRAGMA table_info(observations)")
        ) == original_columns


def test_open_discovery_window_and_slot_identity_are_immutable(tmp_path):
    import sqlite3

    store = make_store(tmp_path / 'discovery-identity.db')
    store.insert('batches', {'id': 'identity-batch', 'created_at': '2026-10-30T00:00:00+00:00'})
    with store.connect() as conn:
        conn.execute(
            """INSERT INTO discovery_windows
               (id,batch_id,brand_id,sampling_rule_version,start_at,end_at,status,
                plan_status,plan_snapshot,created_at)
               VALUES('identity-window','identity-batch','hepu','c3c0-v1',
                      '2026-10-30T00:00:00+00:00','2026-10-31T00:00:00+00:00',
                      'planned','available','{}','2026-10-30T00:00:00+00:00')"""
        )
        conn.execute(
            """INSERT INTO discovery_slots
               (id,window_id,slot_key,question_id,question_version,question_type,
                platform,sample_ordinal,expected_channel,expected_config_fingerprint,
                alias_version,status,created_at)
               VALUES('identity-slot','identity-window','q1:1:Kimi:0','q1','1',
                      'unprompted_baseline','Kimi',0,'web','unknown',NULL,'planned',
                      '2026-10-30T00:00:00+00:00')"""
        )
        conn.execute(
            "UPDATE discovery_windows SET status='open',reason_code='running' WHERE id='identity-window'"
        )
        conn.execute(
            "UPDATE discovery_slots SET status='scheduled',reason_code='ready' WHERE id='identity-slot'"
        )

        with pytest.raises(sqlite3.IntegrityError, match='discovery window identity is immutable'):
            conn.execute(
                'UPDATE discovery_windows SET plan_snapshot=? WHERE id=?',
                ('{"changed":true}', 'identity-window'),
            )
        with pytest.raises(sqlite3.IntegrityError, match='discovery window identity is immutable'):
            conn.execute(
                "UPDATE discovery_windows SET end_at='2026-11-01T00:00:00+00:00' WHERE id='identity-window'"
            )
        with pytest.raises(sqlite3.IntegrityError, match='discovery slot identity is immutable'):
            conn.execute(
                "UPDATE discovery_slots SET expected_channel='api' WHERE id='identity-slot'"
            )
        with pytest.raises(sqlite3.IntegrityError, match='discovery slot identity is immutable'):
            conn.execute(
                "UPDATE discovery_slots SET expected_config_fingerprint='sha256:v1:changed' WHERE id='identity-slot'"
            )
        with pytest.raises(sqlite3.IntegrityError, match='discovery slot identity is immutable'):
            conn.execute(
                "UPDATE discovery_slots SET question_version='2' WHERE id='identity-slot'"
            )
        with pytest.raises(sqlite3.IntegrityError, match='discovery slot identity is immutable'):
            conn.execute(
                "UPDATE discovery_slots SET platform='DeepSeek' WHERE id='identity-slot'"
            )

        assert tuple(conn.execute(
            "SELECT plan_snapshot,end_at FROM discovery_windows WHERE id='identity-window'"
        ).fetchone()) == ('{}', '2026-10-31T00:00:00+00:00')
        assert tuple(conn.execute(
            "SELECT expected_channel,expected_config_fingerprint,question_version,platform,status,reason_code "
            "FROM discovery_slots WHERE id='identity-slot'"
        ).fetchone()) == ('web', 'unknown', '1', 'Kimi', 'scheduled', 'ready')


def test_discovery_import_link_reuses_the_existing_job_attempt(tmp_path):
    store = make_store(tmp_path / 'discovery-import-link.db')
    question = store.upsert_question({
        'id': 'linked-question', 'brand_id': 'hepu', 'prompt': '赫璞是什么？',
    })
    store.insert('batches', {
        'id': 'linked-batch', 'status': 'failed', 'created_at': '2026-10-30T00:00:00+00:00',
    })
    with store.connect() as conn:
        store.insert('jobs', {
            'id': 'linked-job', 'batch_id': 'linked-batch', 'brand_id': 'hepu',
            'question_id': question['id'], 'question_version': question['version'],
            'question': question['prompt'], 'platform': 'Kimi', 'channel': 'api',
            'status': 'failed', 'created_at': '2026-10-30T00:00:00+00:00',
        }, conn)
        conn.execute(
            """INSERT INTO discovery_windows
               (id,batch_id,brand_id,sampling_rule_version,start_at,end_at,status,
                plan_status,plan_snapshot,created_at)
               VALUES('linked-window','linked-batch','hepu','c3c0-v1',
                      '2026-10-30T00:00:00+00:00','2099-01-01T00:00:00+00:00',
                      'open','available','{}','2026-10-30T00:00:00+00:00')"""
        )
        conn.execute(
            """INSERT INTO discovery_slots
               (id,window_id,slot_key,question_id,question_version,question_type,
                platform,expected_channel,expected_config_fingerprint,status,created_at)
               VALUES('linked-slot','linked-window','linked-question:1:Kimi:0',?,?,'unprompted_baseline',
                      'Kimi','api','unknown','scheduled','2026-10-30T00:00:00+00:00')""",
            (question['id'], str(question['version'])),
        )
        conn.execute(
            """INSERT INTO discovery_slot_attempts
               (id,slot_id,job_id,attempt_ordinal,status,created_at)
               VALUES('linked-attempt','linked-slot','linked-job',0,'failed','2026-10-30T00:00:00+00:00')"""
        )
        observation = store.insert('observations', {
            'id': 'linked-observation', 'brand_id': 'hepu', 'batch_id': 'linked-batch',
            'job_id': 'linked-job', 'question_id': question['id'],
            'question_version': question['version'], 'question': question['prompt'],
            'platform': 'Kimi', 'status': 'completed', 'answer': '赫璞公开资料',
            'effective_config_fingerprint': 'unknown',
            'created_at': '2026-10-30T00:00:00+00:00',
        }, conn)
        attempt_id = store.link_discovery_observation(
            conn, 'linked-job', observation['id'],
            batch_id='linked-batch', slot_id='linked-slot',
        )
        assert attempt_id == 'linked-attempt'

    with store.connect() as conn:
        assert store.link_discovery_observation(
            conn, 'linked-job', 'linked-observation',
            batch_id='linked-batch', slot_id='linked-slot',
        ) == 'linked-attempt'
        assert conn.execute('SELECT COUNT(*) FROM discovery_slot_attempts').fetchone()[0] == 1
        assert tuple(conn.execute(
            'SELECT observation_id,actual_config_fingerprint FROM discovery_slot_attempts'
        ).fetchone()) == ('linked-observation', 'unknown')

    with pytest.raises(ValueError, match='原始 attempt 已关联其他观测'), store.connect() as conn:
        store.insert('observations', {
            'id': 'second-linked-observation', 'brand_id': 'hepu',
            'batch_id': 'linked-batch', 'job_id': 'linked-job',
            'question_id': question['id'], 'question_version': question['version'],
            'platform': 'Kimi', 'status': 'completed', 'answer': '另一条回答',
            'created_at': '2026-10-30T00:00:00+00:00',
        }, conn)
        store.link_discovery_observation(
            conn, 'linked-job', 'second-linked-observation',
        )
    with store.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM observations WHERE id='second-linked-observation'"
        ).fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM discovery_slot_attempts').fetchone()[0] == 1
