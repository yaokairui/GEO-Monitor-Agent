import sqlite3
from pathlib import Path

import pytest
from db_fixture import make_store

from workbench.importer import import_records, local_id
from workbench.migrations.preflight import preflight_database


def _row_counts(path):
    conn = sqlite3.connect(f'{Path(path).resolve().as_uri()}?mode=ro', uri=True)
    try:
        tables = [
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        return {
            table: conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            for table in tables
        }
    finally:
        conn.close()


def test_import_is_idempotent_preserves_unknown_and_quarantines(tmp_path):
    store = make_store(tmp_path / 'test.db')
    payload = {'questions': [{'record_id': 'q1', 'fields': {'品牌标识': '赫璞HEPU', '用户问题': '赫璞是什么', '启用状态': '0'}}], 'observations': [
        {'record_id': 'o1', 'fields': {'关联词库': [{'record_ids': ['q1']}], 'AI回答内容': '赫璞资料', '测试平台': 'Kimi', '旧字段': '保留'}},
        {'record_id': 'bad', 'fields': {'AI回答内容': '无品牌'}}], 'sources': [{'record_id': 's1', 'fields': {'来源评估': ['o1'], '信源链接': 'https://example.com', '引用内容': '资料'}}]}
    result = import_records(store, 'feishu_v1', payload)
    assert result['created'] == 3 and result['quarantined'] == 1
    obs = store.list('observations')[0]
    assert obs['channel'] is None and obs['status'] == 'unknown' and obs['batch_id'] is None
    assert obs['raw_record']['fields']['旧字段'] == '保留'
    assert not store.list('questions')[0]['enabled']
    assert store.list('evidence')[0]['kind'] == 'unknown'
    assert import_records(store, 'feishu_v1', payload)['created'] == 0
    assert len(store.list('import_quarantine')) == 1


def test_cross_brand_relation_is_quarantined(tmp_path):
    store = make_store(tmp_path / 'test.db')
    records = {'questions': [{'id': 'q', 'brand_id': 'hepu', 'prompt': '赫璞'}], 'observations': [{'id': 'o', 'brand_id': 'mediste', 'question_id': 'q', 'answer': '资料'}]}
    result = import_records(store, 'wecom', records)
    assert result['created'] == 1 and result['quarantined'] == 1


def test_changed_historical_rows_update_without_losing_unknown_fields(tmp_path):
    store = make_store(tmp_path / 'test.db')
    first = {'observations': [{'id': 'o', 'brand_id': 'hepu', 'answer': '第一版', 'old_field': '历史'}]}
    assert import_records(store, 'wecom', first)['created'] == 1
    second = {'observations': [{'id': 'o', 'brand_id': 'hepu', 'answer': '修正版', 'old_field': '历史'}]}
    assert import_records(store, 'wecom', second)['updated'] == 1
    assert len(store.list('observations')) == 1
    assert store.list('observations')[0]['raw_record']['old_field'] == '历史'
    assert store.list('observations')[0]['answer'] == '修正版'


def test_wecom_values_business_code_relations_and_revision_history(tmp_path):
    store = make_store(tmp_path / 'test.db')
    records = {
        'questions': [{'record_id': 'rw_prompt', 'values': {'问题编号': [{'type': 'text', 'text': 'Q-001'}], '品牌标识': [{'type': 'text', 'text': '赫璞HEPU'}], '用户问题': [{'type': 'text', 'text': '赫璞是什么'}]}}],
        'observations': [{'record_id': 'rw_eval', 'values': {'监测编号': [{'type': 'text', 'text': 'GEO-0189'}], '用户问题': [{'type': 'text', 'text': 'Q-001'}], 'AI回答内容': [{'type': 'text', 'text': '第一版回答'}], '监测时间': [{'type': 'text', 'text': '1792800000000'}]}}],
        'sources': [{'record_id': 'rw_source', 'values': {'AI GEO监测': [{'type': 'text', 'text': 'GEO-0189'}], '信源链接': [{'type': 'text', 'text': 'https://example.com'}]}}]}
    assert import_records(store, 'wecom', records)['created'] == 3
    assert store.list('observations')[0]['collected_at'].startswith('2026-')
    assert import_records(store, 'wecom', records)['updated'] == 0
    records['observations'][0]['values']['AI回答内容'][0]['text'] = '修正版回答'
    assert import_records(store, 'wecom', records)['updated'] == 1
    obs = store.list('observations')[0]
    assert obs['import_versions'][0]['snapshot']['answer'] == '第一版回答'
    assert obs['answer'] == '修正版回答'


def test_import_assets_and_publications_into_brand_content_index(tmp_path):
    store = make_store(tmp_path / 'test.db')
    records = {
        'assets': [{'record_id': 'content-7', 'fields': {
            '品牌标识': '赫璞HEPU', '内容标题': '日常护肤流程说明', '内容类型': '文章',
            '内容正文/摘要': '成分核对与日常护理步骤', '内容链接': 'https://example.test/hepu/article',
            '内容状态': '已发布', '主题': '日常护肤', '目标用户问题': ['敏感肌如何护肤'],
            '内容版本': 'v2',
        }}],
        'publications': [{'record_id': 'publication-7', 'fields': {
            '内容': [{'record_ids': ['content-7']}], '发布平台': '知乎',
            '发布链接': 'https://zhihu.example.test/hepu/article', '发布时间': '2026-10-01',
            '发布状态': '已发布', '版本/备注': 'v2 原文改写版',
        }}],
    }
    result = import_records(store, 'wecom', records)
    assert result['created'] == 2 and result['quarantined'] == 0
    asset = store.list('assets', 'hepu')[0]
    assert asset['title'] == '日常护肤流程说明'
    assert asset['topic'] == '日常护肤'
    assert asset['user_questions'] == ['敏感肌如何护肤']
    assert asset['content_version'] == 'v2'
    assert asset['publications'][0]['platform'] == '知乎'
    assert asset['publications'][0]['published_at'] == '2026-10-01'
    assert import_records(store, 'wecom', records)['created'] == 0


def test_import_video_assets_as_video_not_article(tmp_path):
    store = make_store(tmp_path / 'test.db')
    result = import_records(store, 'wecom', {'assets': [{'record_id': 'hdt-douyin-1', 'fields': {
        '品牌标识': '弘德堂', '内容标题': '弘德堂官方视频', '内容类型': '视频',
        '内容链接': 'https://www.douyin.com/video/123', '内容状态': '已发布',
    }}]})
    assert result['created'] == 1
    assert store.list('assets', 'hongdetang')[0]['kind'] == 'video'


def test_import_geo_article_writer_source_preserves_versions_and_draft_status(tmp_path):
    store = make_store(tmp_path / 'test.db')
    records = {
        'assets': [{'record_id': 'articles/article-a.md', 'fields': {
            '品牌标识': 'mediste', '内容标题': '美华康辰是什么样的公司', '内容正文/摘要': '完整公开正文',
            '内容类型': '文章', '内容状态': '草稿', '主题': 'T-001 企业认知',
            '目标用户问题': ['美华康辰是一家什么样的公司？'], '内容版本': '2026-09-20-audit-approved',
            '版本组': 'geo-article-writer:T-001',
        }}],
        'publications': [{'record_id': 'articles/article-a.md:platform:wechat', 'fields': {
            '内容': [{'record_ids': ['articles/article-a.md']}], '发布平台': '公众号',
            '发布状态': '待发布', '版本/备注': '审稿通过但无公开 URL，不视为已发布',
        }}],
    }
    result = import_records(store, 'geo_article_writer', records)
    assert result['created'] == 2 and result['quarantined'] == 0
    asset = store.list('assets', 'mediste')[0]
    assert asset['source'] == 'geo_article_writer'
    assert asset['external_id'] == 'articles/article-a.md'
    assert asset['content_version'] == '2026-09-20-audit-approved'
    assert asset['version_group'] == 'geo-article-writer:T-001'
    assert asset['publications'][0]['status'] == '待发布'
    assert asset['publications'][0]['url'] is None
    again = import_records(store, 'geo_article_writer', records)
    assert again['created'] == 0 and again['updated'] == 0


def test_import_local_content_archive_preserves_publication_status_and_source_identity(tmp_path):
    store = make_store(tmp_path / 'test.db')
    records = {
        'assets': [{'record_id': 'hepu-articles:article.md', 'fields': {
            '品牌标识': '赫璞 HEPU', '内容标题': '油剂与滚珠瓶怎么选',
            '正文': '完整正文', '内容状态': '已发布', '主题': '产品形式',
            '内容版本': 'archive:article.md',
        }}],
        'publications': [{'record_id': 'hepu-articles:article.md:sohu', 'fields': {
            '内容': [{'record_ids': ['hepu-articles:article.md']}], '发布平台': '搜狐号',
            '发布链接': 'https://example.test/article', '发布状态': '已发布（来源记录；待在线复核）',
        }}],
    }
    result = import_records(store, 'local_content_archive', records)
    assert result['created'] == 2 and result['quarantined'] == 0
    asset = store.list('assets', 'hepu')[0]
    assert asset['source'] == 'local_content_archive'
    assert asset['external_id'] == 'hepu-articles:article.md'
    assert asset['publications'][0]['status'] == '已发布（来源记录；待在线复核）'
    assert import_records(store, 'local_content_archive', records)['created'] == 0


def test_unassigned_geowriter_distribution_history_is_quarantined_idempotently(tmp_path):
    store = make_store(tmp_path / 'test.db')
    records = {
        'assets': [{'record_id': 'geowriter-db:article:2', 'fields': {
            '内容标题': '为什么天天补觉喝咖啡还是累？', '内容正文/摘要': '文章提及多个品牌但未标注主实体',
        }}],
        'publications': [{'record_id': 'geowriter-db:task:1', 'fields': {
            '内容': [{'record_ids': ['geowriter-db:article:2']}], '发布平台': '知乎',
            '发布状态': '草稿已保存', '版本/备注': '非公开发布记录',
        }}],
    }
    result = import_records(store, 'geo_writer_distribution', records)
    assert result['created'] == 0 and result['quarantined'] == 2
    assert store.list('assets') == []
    assert {row['record_type'] for row in store.list('import_quarantine')} == {'assets', 'publications'}
    again = import_records(store, 'geo_writer_distribution', records)
    assert again['quarantined'] == 2  # report repeated quarantines in this import run
    assert len(store.list('import_quarantine')) == 2


def test_geowriter_topics_import_as_disabled_historical_questions(tmp_path):
    store = make_store(tmp_path / 'test.db')
    records = {'questions': [{'record_id': 'topic:T-001', 'fields': {
        '品牌标识': 'mediste', '用户问题': '美华康辰是一家什么样的公司？',
        '目标测试平台': ['公众号', '搜狐'], '启用状态': False,
        '类型': 'historical_topic', '选题编号': 'T-001', '选题状态': '已完成',
        '来源类型': 'entity_fact_gap', '事实门槛': 'ready',
        '需求信心': 'medium', '内容任务': 'brand_knowledge', '受众': '潜在合作方',
    }}]}
    result = import_records(store, 'geo_article_writer', records)
    assert result['created'] == 1
    item = store.list('questions', 'mediste')[0]
    assert item['prompt'] == '美华康辰是一家什么样的公司？'
    assert item['enabled'] is False
    assert item['question_kind'] == 'historical_topic'
    assert item['topic_id'] == 'T-001'
    assert item['topic_status'] == '已完成'
    assert item['demand_confidence'] == 'medium'
    assert item['audience'] == '潜在合作方'
    assert import_records(store, 'geo_article_writer', records)['created'] == 0


def _create_original_discovery_job(store, with_attempt=True):
    from workbench.store import now

    created_at = now()
    question = store.upsert_question({
        'id': 'lineage-question', 'brand_id': 'hepu', 'prompt': '赫璞是什么？',
        'platforms': ['Kimi'], 'source': 'runtime',
    })
    store.insert('batches', {
        'id': 'lineage-batch', 'status': 'failed', 'created_at': created_at,
        'brand_ids': ['hepu'], 'platforms': ['Kimi'],
    })
    with store.connect() as conn:
        job = store.insert('jobs', {
            'id': 'lineage-job', 'batch_id': 'lineage-batch', 'brand_id': 'hepu',
            'question_id': question['id'], 'question_version': question['version'],
            'question': question['prompt'], 'platform': 'Kimi', 'channel': 'api',
            'status': 'failed', 'created_at': created_at,
        }, conn)
        conn.execute(
            """INSERT INTO discovery_windows
               (id,batch_id,brand_id,sampling_rule_version,start_at,end_at,status,
                plan_status,plan_snapshot,created_at)
               VALUES('lineage-window','lineage-batch','hepu','c3c0-v1',?,?,?,?,?,?)""",
            (created_at, '2099-01-01T00:00:00+00:00', 'open', 'available', '{}', created_at),
        )
        conn.execute(
            """INSERT INTO discovery_slots
               (id,window_id,slot_key,question_id,question_version,question_type,
                platform,sample_ordinal,expected_channel,expected_config_fingerprint,
                status,created_at)
               VALUES('lineage-slot','lineage-window','lineage-question:1:Kimi:0',?,?,'unprompted_baseline',
                      'Kimi',0,'api','unknown','scheduled',?)""",
            (question['id'], str(question['version']), created_at),
        )
        if with_attempt:
            conn.execute(
                """INSERT INTO discovery_slot_attempts
                   (id,slot_id,job_id,attempt_ordinal,status,created_at)
                   VALUES('lineage-attempt','lineage-slot','lineage-job',0,'failed',?)""",
                (created_at,),
            )
    return job


def _lineaged_observation(job, record_id='replay-1', **overrides):
    fields = {
        'brand_id': 'hepu', 'job_id': job['id'], 'answer': '赫璞公开资料',
        'status': 'completed', 'platform': job['platform'],
    }
    fields.update(overrides)
    return {'record_id': record_id, 'fields': fields}


def test_job_only_replay_reuses_original_attempt_idempotently(tmp_path):
    store = make_store(tmp_path / 'lineage.db')
    job = _create_original_discovery_job(store)
    raw = _lineaged_observation(
        job, question_id='lineage-question',
        effective_config_fingerprint='unknown',
    )

    result = import_records(store, 'wecom', {'observations': [raw]})
    assert result['created'] == 1 and result['quarantined'] == 0
    observation = store.list('observations')[0]
    assert observation['job_id'] == 'lineage-job'
    assert observation['batch_id'] == 'lineage-batch'
    assert observation['question_id'] == 'lineage-question'
    assert observation['question_version'] == 1
    assert observation['effective_config_fingerprint'] == 'unknown'
    with store.read_connection() as conn:
        attempts = conn.execute(
            'SELECT id,slot_id,observation_id,actual_config_fingerprint,actual_alias_version,actual_release_version '
            'FROM discovery_slot_attempts'
        ).fetchall()
    assert len(attempts) == 1
    assert tuple(attempts[0]) == (
        'lineage-attempt', 'lineage-slot', observation['id'], 'unknown', None, None,
    )

    repeated = import_records(store, 'wecom', {'observations': [raw]})
    assert repeated['created'] == 0 and repeated['updated'] == 0
    with store.read_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM discovery_slot_attempts').fetchone()[0] == 1


@pytest.mark.parametrize(
    'lineage_overrides',
    [
        {'batch_id': 'wrong-batch'},
        {'slot_id': 'wrong-slot'},
        {'brand_id': 'mediste'},
        {'question_id': 'missing-question'},
        {'question_version': '2'},
        {'platform': 'DeepSeek'},
    ],
)
def test_conflicting_replay_lineage_is_quarantined_without_association(
    tmp_path, lineage_overrides
):
    store = make_store(tmp_path / 'lineage-conflict.db')
    job = _create_original_discovery_job(store)
    raw = _lineaged_observation(job, **lineage_overrides)

    result = import_records(store, 'wecom', {'observations': [raw]})

    assert result['created'] == 0 and result['quarantined'] == 1
    assert store.list('observations') == []
    with store.read_connection() as conn:
        assert conn.execute(
            'SELECT observation_id FROM discovery_slot_attempts WHERE id=?',
            ('lineage-attempt',),
        ).fetchone()[0] is None
    assert len(store.list('import_quarantine')) == 1


def test_partial_or_unknown_lineage_is_quarantined(tmp_path):
    store = make_store(tmp_path / 'partial-lineage.db')
    job = _create_original_discovery_job(store)
    records = {
        'observations': [
            {'record_id': 'partial-batch', 'fields': {'brand_id': 'hepu', 'batch_id': 'lineage-batch'}},
            {'record_id': 'partial-slot', 'fields': {'brand_id': 'hepu', 'slot_id': 'lineage-slot'}},
            _lineaged_observation(job, 'unknown-job', job_id='missing-job'),
        ]
    }

    result = import_records(store, 'wecom', records)

    assert result['created'] == 0 and result['quarantined'] == 3
    assert store.list('observations') == []
    assert len(store.list('import_quarantine')) == 3


def test_job_without_original_slot_attempt_is_not_given_a_new_attempt(tmp_path):
    store = make_store(tmp_path / 'missing-attempt.db')
    job = _create_original_discovery_job(store, with_attempt=False)

    result = import_records(
        store, 'wecom', {'observations': [_lineaged_observation(job)]}
    )

    assert result['created'] == 0 and result['quarantined'] == 1
    assert store.list('observations') == []
    with store.read_connection() as conn:
        assert conn.execute('SELECT COUNT(*) FROM discovery_slot_attempts').fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM discovery_slots').fetchone()[0] == 1


def test_observation_without_lineage_stays_historical_and_does_not_infer_version(tmp_path):
    store = make_store(tmp_path / 'legacy-lineage.db')
    _create_original_discovery_job(store)
    question_id = local_id('wecom', 'questions', 'legacy-question')
    store.upsert_question({
        'id': question_id, 'brand_id': 'hepu', 'prompt': '第一版',
        'source': 'wecom', 'external_id': 'legacy-question',
    })
    current = store.upsert_question({
        'id': question_id, 'brand_id': 'hepu', 'prompt': '当前版本',
        'source': 'wecom', 'external_id': 'legacy-question',
    })
    raw = {'record_id': 'legacy-observation', 'fields': {
        'brand_id': 'hepu', 'question_id': 'legacy-question',
        'AI回答内容': '历史回答', '测试平台': 'Kimi', '采集状态': 'completed',
    }}
    versioned_raw = {'record_id': 'versioned-legacy-observation', 'fields': {
        'brand_id': 'hepu', 'question_id': 'legacy-question', 'question_version': '1',
        'AI回答内容': '有原始版本的历史回答', '测试平台': 'Kimi', '采集状态': 'completed',
    }}

    result = import_records(store, 'wecom', {'observations': [raw, versioned_raw]})

    assert result['created'] == 2 and result['quarantined'] == 0
    observations = {row['external_id']: row for row in store.list('observations')}
    observation = observations['legacy-observation']
    assert current['version'] == 2
    assert observation['question_id'] == question_id
    assert observation['question_version'] is None
    assert observation['batch_id'] is None and observation['job_id'] is None
    assert observations['versioned-legacy-observation']['question_version'] == 1
    with store.read_connection() as conn:
        assert conn.execute(
            'SELECT COUNT(*) FROM discovery_slot_attempts WHERE observation_id=?',
            (observation['id'],),
        ).fetchone()[0] == 0


def test_revised_observation_cannot_change_original_lineage(tmp_path):
    store = make_store(tmp_path / 'lineage-revision.db')
    job = _create_original_discovery_job(store)
    first = _lineaged_observation(job, answer='原始回答')
    assert import_records(store, 'wecom', {'observations': [first]})['created'] == 1
    changed = _lineaged_observation(job, answer='修订回答', job_id='different-job')

    result = import_records(store, 'wecom', {'observations': [changed]})

    assert result['updated'] == 0 and result['quarantined'] == 1
    observation = store.list('observations')[0]
    assert observation['answer'] == '原始回答'
    assert observation['job_id'] == 'lineage-job'
    with store.read_connection() as conn:
        assert tuple(conn.execute(
            'SELECT id,observation_id FROM discovery_slot_attempts'
        ).fetchone()) == ('lineage-attempt', observation['id'])


def test_lineage_link_failure_rolls_back_observation_insert(tmp_path, monkeypatch):
    store = make_store(tmp_path / 'lineage-rollback.db')
    job = _create_original_discovery_job(store)

    def fail_link(*args, **kwargs):
        raise ValueError('injected lineage conflict')

    monkeypatch.setattr(store, 'link_discovery_observation', fail_link)
    result = import_records(
        store, 'wecom', {'observations': [_lineaged_observation(job)]}
    )

    assert result['created'] == 0 and result['quarantined'] == 1
    assert store.list('observations') == []
    with store.read_connection() as conn:
        assert conn.execute(
            'SELECT observation_id FROM discovery_slot_attempts WHERE id=?',
            ('lineage-attempt',),
        ).fetchone()[0] is None


# ------------------------------------------- import environment identity (iter 5)


def _formal_question(record_id='q1', **fields):
    return {
        'record_id': record_id,
        'fields': {'brand_id': 'hepu', 'prompt': '赫璞是什么', **fields},
    }


def test_demo_database_rejects_historical_import_before_any_write(tmp_path):
    """A direct import_records call cannot replay formal history into a demo DB."""
    store = make_store(tmp_path / 'demo.db', mode='demo')
    before = _row_counts(store.path)
    payload = {
        'questions': [_formal_question()],
        'observations': [
            {'record_id': 'o1', 'fields': {
                'brand_id': 'hepu', 'question_id': 'q1', 'answer': '公开资料',
            }}
        ],
    }

    with pytest.raises(ValueError, match='演示模式不允许导入正式历史'):
        import_records(store, 'wecom', payload)

    assert _row_counts(store.path) == before
    assert store.list('questions') == []
    assert store.list('import_quarantine') == []


def test_real_import_rejects_explicit_mock_rows_before_any_write(tmp_path):
    """The payload is judged as a whole: a valid row first must not be written."""
    store = make_store(tmp_path / 'real.db')
    before = _row_counts(store.path)
    payload = {
        'questions': [
            _formal_question('valid-q'),
            _formal_question('mock-q', is_mock=1),
        ],
        'observations': [
            {'record_id': 'mock-o', 'fields': {
                'brand_id': 'hepu', 'question_id': 'valid-q',
                'answer': '模拟回答', 'is_mock': 'true',
            }}
        ],
    }

    with pytest.raises(ValueError, match='模拟记录'):
        import_records(store, 'wecom', payload)

    assert _row_counts(store.path) == before
    assert store.list('questions') == []
    assert store.list('observations') == []
    assert store.list('import_quarantine') == []


def test_real_import_rejects_ambiguous_is_mock_values(tmp_path):
    """cell_bool would coerce '2' to True; an environment flag must fail closed."""
    store = make_store(tmp_path / 'ambiguous.db')
    before = _row_counts(store.path)

    with pytest.raises(ValueError, match='无法判定为 0 或 1'):
        import_records(store, 'wecom', {
            'questions': [_formal_question('ambiguous-q', is_mock='2')]
        })

    assert _row_counts(store.path) == before
    assert store.list('import_quarantine') == []


def test_missing_is_mock_is_imported_as_formal_data_and_stays_startable(tmp_path):
    """Missing is_mock means formal (0); a successful import must pass preflight."""
    store = make_store(tmp_path / 'formal.db')
    payload = {
        'questions': [
            _formal_question('q1'),
            _formal_question('q2', is_mock=0),
        ],
        'observations': [
            {'record_id': 'o1', 'fields': {
                'brand_id': 'hepu', 'question_id': 'q1', 'answer': '公开资料',
            }}
        ],
    }

    result = import_records(store, 'wecom', payload)

    assert result['created'] == 3 and result['quarantined'] == 0
    assert all(not item['is_mock'] for item in store.list('questions'))
    assert all(not item['is_mock'] for item in store.list('observations'))
    assert preflight_database(store.path, mode='real')['ok'] is True
    assert preflight_database(store.path, mode='demo')['ok'] is False


# ---------------------------------- explicit is_mock identity (P1, iter 6)


def test_import_is_mock_distinguishes_missing_from_explicit_null():
    """Product semantics: absent = formal (0); explicit null/empty = refuse."""
    from workbench.migrations.environment import import_is_mock

    assert import_is_mock({'brand_id': 'hepu'}) is False
    assert import_is_mock({'is_mock': 0}) is False
    assert import_is_mock({'is_mock': 1}) is True
    for unproven in (None, '', [], {}, {'text': ''}, [{'type': 'text', 'text': ''}]):
        with pytest.raises(ValueError):
            import_is_mock({'is_mock': unproven})


def test_explicit_null_is_mock_in_questions_is_refused_with_zero_writes(tmp_path):
    """A valid row placed first must not be written before the null is judged."""
    store = make_store(tmp_path / 'null-question.db')
    before = _row_counts(store.path)
    payload = {'questions': [
        _formal_question('valid-q'),
        _formal_question('null-q', is_mock=None),
    ]}

    with pytest.raises(ValueError, match='显式为 null'):
        import_records(store, 'wecom', payload)

    assert _row_counts(store.path) == before
    assert store.list('questions') == []
    assert store.list('import_quarantine') == []


def test_explicit_null_is_mock_in_observations_is_refused_with_zero_writes(tmp_path):
    """The observations path uses the same proven flag as questions."""
    store = make_store(tmp_path / 'null-observation.db')
    before = _row_counts(store.path)
    payload = {'observations': [
        {'record_id': 'valid-o', 'fields': {
            'brand_id': 'hepu', 'answer': '公开资料',
        }},
        {'record_id': 'null-o', 'fields': {
            'brand_id': 'hepu', 'answer': '公开资料', 'is_mock': None,
        }},
    ]}

    with pytest.raises(ValueError, match='显式为 null'):
        import_records(store, 'wecom', payload)

    assert _row_counts(store.path) == before
    assert store.list('observations') == []
    assert store.list('import_quarantine') == []


@pytest.mark.parametrize(
    'empty_value, reason',
    [
        (None, '显式为 null'),
        ('', '空字符串'),
        ([], '空数组'),
        ({}, '空对象'),
        ({'text': ''}, '空字符串'),
        ({'type': 'text', 'text': ''}, '空字符串'),
        ([{'type': 'text', 'text': ''}], '空字符串'),
    ],
    ids=[
        'null', 'empty-string', 'empty-array', 'empty-object',
        'cellvalue-empty-text', 'cellvalue-typed-empty', 'cellvalue-empty-list',
    ],
)
def test_empty_is_mock_representations_fail_closed(tmp_path, empty_value, reason):
    """No empty CellValue shape may be silently relabelled as formal data."""
    store = make_store(tmp_path / 'empty.db')
    before = _row_counts(store.path)

    with pytest.raises(ValueError, match=reason):
        import_records(store, 'wecom', {
            'questions': [_formal_question('q', is_mock=empty_value)]
        })

    assert _row_counts(store.path) == before
    assert store.list('import_quarantine') == []


@pytest.mark.parametrize(
    'formal_value',
    [0, False, '0', {'text': '0'}, [{'type': 'text', 'text': '0'}]],
    ids=['int', 'bool', 'text', 'cellvalue-text', 'cellvalue-list'],
)
def test_explicit_zero_is_mock_is_accepted_as_formal(tmp_path, formal_value):
    """Explicit 0 in every supported shape stays formal and passes preflight."""
    store = make_store(tmp_path / 'explicit-zero.db')

    result = import_records(store, 'wecom', {
        'questions': [_formal_question('q', is_mock=formal_value)]
    })

    assert result['created'] == 1 and result['quarantined'] == 0
    assert store.list('questions')[0]['is_mock'] is False
    assert preflight_database(store.path, mode='real')['ok'] is True


@pytest.mark.parametrize(
    'mock_value',
    [1, True, '1', {'text': '1'}, [{'type': 'text', 'text': '1'}]],
    ids=['int', 'bool', 'text', 'cellvalue-text', 'cellvalue-list'],
)
def test_explicit_one_is_mock_in_any_shape_is_refused(tmp_path, mock_value):
    store = make_store(tmp_path / 'explicit-one.db')
    before = _row_counts(store.path)

    with pytest.raises(ValueError, match='模拟记录'):
        import_records(store, 'wecom', {
            'questions': [_formal_question('q', is_mock=mock_value)]
        })

    assert _row_counts(store.path) == before
    assert store.list('import_quarantine') == []


# ------------------------------- multi-element is_mock ambiguity (P1, iter 7)


@pytest.mark.parametrize(
    'ambiguous',
    [[0, 1], [1, 0], [0, 0], [1, 1]],
    ids=['0-1', '1-0', '0-0', '1-1'],
)
def test_multi_element_is_mock_array_is_refused_with_zero_writes(
    tmp_path, ambiguous
):
    """[0, 1] must not be read as its first element and enter a real database."""
    store = make_store(tmp_path / 'ambiguous-array.db')
    before = _row_counts(store.path)
    payload = {'questions': [
        _formal_question('valid-q'),  # valid row first: refusal precedes any write
        _formal_question('ambiguous-q', is_mock=ambiguous),
    ]}

    with pytest.raises(ValueError, match='多元素数组'):
        import_records(store, 'wecom', payload)

    assert _row_counts(store.path) == before
    assert store.list('questions') == []
    assert store.list('import_quarantine') == []


def test_multi_element_is_mock_array_in_observations_is_refused(tmp_path):
    """The observation path uses the same pre-write payload proof."""
    store = make_store(tmp_path / 'ambiguous-observation.db')
    before = _row_counts(store.path)
    payload = {'observations': [
        {'record_id': 'valid-o', 'fields': {
            'brand_id': 'hepu', 'answer': '公开资料',
        }},
        {'record_id': 'ambiguous-o', 'fields': {
            'brand_id': 'hepu', 'answer': '公开资料', 'is_mock': [0, 1],
        }},
    ]}

    with pytest.raises(ValueError, match='多元素数组'):
        import_records(store, 'wecom', payload)

    assert _row_counts(store.path) == before
    assert store.list('observations') == []
    assert store.list('import_quarantine') == []


def test_cell_bool_strict_keeps_single_cell_wrappers_but_rejects_multi_element():
    """Only one CellValue element is unambiguous; tuples follow the same rule."""
    from core.cellvalue import cell_bool_strict

    assert cell_bool_strict([0]) is False
    assert cell_bool_strict((0,)) is False
    assert cell_bool_strict([{'type': 'text', 'text': '1'}]) is True
    for ambiguous in ([0, 1], [1, 0], [0, 0], [1, 1], (0, 1), (1, 0)):
        with pytest.raises(ValueError, match='多元素数组'):
            cell_bool_strict(ambiguous)
