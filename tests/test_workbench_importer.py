from workbench.importer import import_records
from workbench.store import Store


def test_import_is_idempotent_preserves_unknown_and_quarantines(tmp_path):
    store = Store(tmp_path / 'test.db')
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
    store = Store(tmp_path / 'test.db')
    records = {'questions': [{'id': 'q', 'brand_id': 'hepu', 'prompt': '赫璞'}], 'observations': [{'id': 'o', 'brand_id': 'mediste', 'question_id': 'q', 'answer': '资料'}]}
    result = import_records(store, 'wecom', records)
    assert result['created'] == 1 and result['quarantined'] == 1


def test_changed_historical_rows_update_without_losing_unknown_fields(tmp_path):
    store = Store(tmp_path / 'test.db')
    first = {'observations': [{'id': 'o', 'brand_id': 'hepu', 'answer': '第一版', 'old_field': '历史'}]}
    assert import_records(store, 'wecom', first)['created'] == 1
    second = {'observations': [{'id': 'o', 'brand_id': 'hepu', 'answer': '修正版', 'old_field': '历史'}]}
    assert import_records(store, 'wecom', second)['updated'] == 1
    assert len(store.list('observations')) == 1
    assert store.list('observations')[0]['raw_record']['old_field'] == '历史'
    assert store.list('observations')[0]['answer'] == '修正版'


def test_wecom_values_business_code_relations_and_revision_history(tmp_path):
    store = Store(tmp_path / 'test.db')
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
    store = Store(tmp_path / 'test.db')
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
    store = Store(tmp_path / 'test.db')
    result = import_records(store, 'wecom', {'assets': [{'record_id': 'hdt-douyin-1', 'fields': {
        '品牌标识': '弘德堂', '内容标题': '弘德堂官方视频', '内容类型': '视频',
        '内容链接': 'https://www.douyin.com/video/123', '内容状态': '已发布',
    }}]})
    assert result['created'] == 1
    assert store.list('assets', 'hongdetang')[0]['kind'] == 'video'


def test_import_geo_article_writer_source_preserves_versions_and_draft_status(tmp_path):
    store = Store(tmp_path / 'test.db')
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
    store = Store(tmp_path / 'test.db')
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
    store = Store(tmp_path / 'test.db')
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
    store = Store(tmp_path / 'test.db')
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
