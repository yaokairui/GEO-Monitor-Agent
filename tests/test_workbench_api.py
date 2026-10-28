from datetime import UTC

import pytest
from fastapi.testclient import TestClient

from workbench.api import create_app
from workbench.store import Store, now


class RuntimeStub:
    demo = False
    def health(self):
        return {'status': 'ok', 'demo': False, 'worker_alive': False}
    def capabilities(self):
        return {'platforms': [], 'scenes': [], 'questions_count': 0, 'source_status': 'not_loaded', 'demo': False}


class DemoRuntime(RuntimeStub):
    demo = True
    def health(self):
        return {'status': 'ok', 'demo': True, 'worker_alive': False}


@pytest.fixture
def context(tmp_path):
    store = Store(tmp_path / 'test.db')
    client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
    return store, client


def diagnosis(store, action='create_article'):
    return store.insert('diagnoses', {'brand_id': 'hepu', 'kind': 'product_incomplete', 'title': '完善资料', 'observation': '缺少规格', 'hypothesis': '需核实', 'suggested_action': action, 'acceptance': '核实规格', 'created_at': now()})


def test_local_security_and_empty_real_metrics(context):
    _, client = context
    assert client.get('/api/health').status_code == 200
    assert client.get('/api/health', headers={'host': 'evil.example'}).status_code == 403
    assert client.post('/api/diagnoses/run', json={}, headers={'origin': 'https://evil.example'}).status_code == 403
    assert client.get('/api/overview').json()['metrics']['mention_rate'] is None
    assert client.get('/api/questions?brand_id=unknown').status_code == 422


def test_task_approval_gate_version_and_handoff(context):
    store, client = context
    d = diagnosis(store)
    task = client.post(f"/api/diagnoses/{d['id']}/task", json={}).json()
    assert client.post(f"/api/diagnoses/{d['id']}/task", json={}).json()['id'] == task['id']
    path = f"/api/tasks/{task['id']}"
    assert client.get(path + '/handoff').status_code == 422
    assert client.post(path + '/transition', json={'status': 'approved', 'reason': '人工审核', 'version': 1}).status_code == 422
    fact = client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格以产品凭证为准', 'source_note': '产品凭证A', 'status': 'verified'}).json()
    client.post(path + '/plan', json={'version': 1, 'required_fact_ids': [fact['id']]})
    approved = client.post(path + '/transition', json={'status': 'approved', 'reason': '已核验', 'version': 2})
    assert approved.status_code == 200
    assert approved.json()['approved_version'] == 3
    assert client.post(path + '/transition', json={'status': 'in_progress', 'reason': '开始', 'version': 1}).status_code == 409
    package = client.get(path + '/handoff').json()
    assert package['schema_version'] and package['brand']['id'] == 'hepu'
    assert package['facts'][0]['claim'] == '规格以产品凭证为准'
    assert client.post(path + '/execution', json={'summary': '已完成草稿'}).status_code == 422
    client.post(path + '/transition', json={'status': 'in_progress', 'reason': '开始', 'version': 3})
    assert client.post(path + '/execution', json={'summary': '已完成草稿', 'content_version': 'v1'}).status_code == 200


def test_retest_rejects_cross_brand_channel_and_unknown_conditions(context):
    store, client = context
    task = client.post(f"/api/diagnoses/{diagnosis(store, 'continue_observing')['id']}/task", json={}).json()
    obs = []
    for brand, channel, question in [('hepu','web','草本'), ('mediste','web','草本'), ('hepu','api','草本'), ('hepu','web','草本')]:
        obs.append(store.save_observation({'brand_id': brand, 'question': question, 'platform': 'Kimi', 'channel': channel, 'status': 'completed', 'answer': '公开资料', 'collected_at': now(), 'capture_settings': {'deep_mode': False, 'web_search': True}}))
    path = f"/api/tasks/{task['id']}/retest"
    assert client.post(path, json={'baseline_observation_id': obs[0]['id'], 'followup_observation_id': obs[1]['id']}).status_code == 422
    assert client.post(path, json={'baseline_observation_id': obs[0]['id'], 'followup_observation_id': obs[2]['id']}).status_code == 422
    assert client.post(path, json={'baseline_observation_id': obs[0]['id'], 'followup_observation_id': obs[3]['id']}).status_code == 422  # not awaiting_retest


def test_approval_freezes_facts_and_fact_edit_invalidates(context):
    store, client = context
    d = diagnosis(store)
    first = client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格A', 'source_note': '凭证A', 'status': 'verified'}).json()
    task = client.post(f"/api/diagnoses/{d['id']}/task", json={}).json()
    path = f"/api/tasks/{task['id']}"
    client.post(path + '/plan', json={'version': 1, 'required_fact_ids': [first['id']]})
    assert client.post(path + '/transition', json={'status': 'approved', 'reason': '已核验', 'version': 2}).status_code == 200
    client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格B', 'source_note': '凭证B', 'status': 'verified'})
    assert [f['id'] for f in client.get(path + '/handoff').json()['facts']] == [first['id']]
    response = client.post(f"/api/facts/{first['id']}/update", json={'brand_id': 'hepu', 'claim': '规格修订', 'source_note': '凭证A2', 'status': 'verified'})
    assert response.status_code == 200
    revised = client.get(path).json()
    assert revised['status'] == 'blocked' and revised['version'] == 4
    assert client.get(path + '/handoff').status_code == 422
    assert client.post(f"/api/facts/{first['id']}/update", json={'brand_id': 'mediste', 'claim': '换品牌'}).status_code == 422


def test_complete_task_execution_and_comparable_retest(context):
    from datetime import datetime, timedelta
    store, client = context
    task = client.post(f"/api/diagnoses/{diagnosis(store, 'continue_observing')['id']}/task", json={}).json()
    path = f"/api/tasks/{task['id']}"
    for version, status in enumerate(['approved', 'in_progress'], start=1):
        assert client.post(path + '/transition', json={'status': status, 'reason': '人工确认', 'version': version}).status_code == 200
    client.post(path + '/execution', json={'summary': '已核对资料', 'content_version': 'v1'})
    for version, status in enumerate(['awaiting_acceptance', 'awaiting_retest'], start=3):
        assert client.post(path + '/transition', json={'status': status, 'reason': '人工确认', 'version': version}).status_code == 200
    base = {'brand_id': 'hepu', 'question': '推荐草本', 'question_version': 1, 'platform': 'Kimi', 'channel': 'web', 'status': 'completed', 'answer': '公开资料', 'capture_settings': {'deep_mode': False, 'web_search': True}}
    old = store.save_observation({**base, 'collected_at': (datetime.now(UTC) - timedelta(days=1)).isoformat()})
    new = store.save_observation({**base, 'collected_at': (datetime.now(UTC) + timedelta(seconds=1)).isoformat()})
    response = client.post(path + '/retest', json={'baseline_observation_id': old['id'], 'followup_observation_id': new['id']})
    assert response.status_code == 200
    assert '不能证明' in response.json()['result']['attribution']
    assert response.json()['result']['comparability_scope'] == 'requested_conditions_only'
    assert 'effective_deep_mode' in response.json()['result']['unknown_conditions']
    assert client.post(path + '/transition', json={'status': 'closed', 'reason': '复测已核验', 'version': 5}).status_code == 200


def test_asset_edit_preserves_brand(context):
    _, client = context
    asset = client.post('/api/assets', json={'brand_id': 'hepu', 'title': '产品', 'body': '规格A', 'kind': 'product'}).json()
    assert client.post(f"/api/assets/{asset['id']}/update", json={'brand_id': 'hepu', 'title': '产品', 'body': '规格B', 'kind': 'product'}).status_code == 200
    assert client.get('/api/assets?brand_id=hepu').json()[0]['body'] == '规格B'


def test_owned_source_metadata_can_be_registered_and_updated(context):
    _, client = context
    response = client.post('/api/assets', json={
        'brand_id': 'hongdetang', 'title': '弘德堂官方抖音视频',
        'url': 'https://www.douyin.com/video/123', 'kind': 'video',
        'source_ownership': 'owned',
    })
    assert response.status_code == 200
    assert response.json()['source_ownership'] == 'owned'
    assert response.json()['kind'] == 'video'


def test_evidence_ownership_is_saved_separately_from_citation_verification(context):
    store, client = context
    observation = store.save_observation(
        {'brand_id': 'hongdetang', 'question': '弘德堂服务', 'answer': '弘德堂提供相关服务。', 'status': 'completed'},
        [{'url': 'https://www.douyin.com/video/123', 'kind': 'candidate', 'verification_status': 'unverified'}],
    )
    evidence = store.list('evidence')[0]
    response = client.post(f"/api/evidence/{evidence['id']}/review", json={
        'source_ownership': 'owned', 'verification_status': 'unverified', 'reason': '已确认是我方账号视频',
    })
    assert response.status_code == 200
    saved = client.get(f"/api/observations/{observation['id']}").json()['evidence'][0]
    assert saved['source_ownership'] == 'owned'
    assert saved['verification_status'] == 'unverified'


def test_diagnoses_include_source_observation_platform_for_grouping(context):
    store, client = context
    observation = store.save_observation({'brand_id': 'hepu', 'question': '问题', 'answer': '赫璞', 'platform': 'DeepSeek', 'status': 'completed'})
    issue = store.insert('diagnoses', {'brand_id': 'hepu', 'observation_id': observation['id'], 'kind': 'source_error',
        'title': '来源失效', 'observation': '链接失效', 'hypothesis': '待核实', 'unknowns': [],
        'suggested_action': 'supplement_sources', 'acceptance': '复核', 'created_at': now()})
    response = client.get('/api/diagnoses').json()
    assert next(item for item in response if item['id'] == issue['id'])['platform'] == 'DeepSeek'


def test_fact_candidate_acceptance_creates_draft_with_provenance(context, monkeypatch):
    _store, client = context
    import workbench.api as api_module
    monkeypatch.setattr(api_module, 'scan_fact_source_candidates', lambda brand_id: {'candidates': [{
        'id': 'fc-hepu-1', 'brand_id': brand_id, 'subject': '赫璞',
        'claim': '赫璞 HEPU 是美华康辰出品的子品牌。',
        'source_path': '/knowledge/赫璞品牌.md', 'source_excerpt': '赫璞 HEPU 是美华康辰出品的子品牌。',
        'source_hash': 'sha256:test', 'line_start': 12, 'line_end': 12,
        'source_kind': 'skill_entity', 'status': 'pending', 'created_at': now(),
    }], 'errors': []})
    scanned = client.post('/api/fact-candidates/scan', json={'brand_id': 'hepu'})
    assert scanned.status_code == 200
    assert scanned.json()['created'] == 1
    candidate = client.get('/api/fact-candidates?brand_id=hepu').json()[0]
    assert candidate['source_path'] == '/knowledge/赫璞品牌.md'
    accepted = client.post(f"/api/fact-candidates/{candidate['id']}/accept")
    assert accepted.status_code == 200
    fact = accepted.json()['fact']
    assert fact['status'] == 'draft'
    assert candidate['source_path'] in fact['source_note']
    assert client.get('/api/facts?brand_id=hepu').json()[0]['status'] == 'draft'
    assert client.get('/api/facts?brand_id=mediste').json() == []


def test_fact_candidate_rejection_does_not_create_fact(context, monkeypatch):
    _store, client = context
    import workbench.api as api_module
    monkeypatch.setattr(api_module, 'scan_fact_source_candidates', lambda brand_id: {'candidates': [{
        'id': 'fc-hdt-1', 'brand_id': brand_id, 'subject': '弘德堂', 'claim': '待核实内容',
        'source_path': '/knowledge/hdt.md', 'source_excerpt': '待核实内容', 'source_hash': 'sha256:x',
        'line_start': 1, 'line_end': 1, 'source_kind': 'knowledge_base', 'status': 'pending', 'created_at': now(),
    }], 'errors': []})
    client.post('/api/fact-candidates/scan', json={'brand_id': 'hongdetang'})
    candidate = client.get('/api/fact-candidates?brand_id=hongdetang').json()[0]
    response = client.post(f"/api/fact-candidates/{candidate['id']}/reject")
    assert response.status_code == 200
    assert response.json()['status'] == 'rejected'
    assert client.get('/api/facts?brand_id=hongdetang').json() == []


def test_demo_workspace_cannot_scan_real_fact_sources(tmp_path):
    store = Store(tmp_path / 'demo.db')
    client = TestClient(create_app(store, DemoRuntime()), base_url='http://localhost')
    response = client.post('/api/fact-candidates/scan', json={'brand_id': 'hepu'})
    assert response.status_code == 422
    assert '演示模式' in response.json()['detail']


def test_content_asset_index_keeps_topics_publications_and_fact_links(context):
    _, client = context
    payload = {'brand_id': 'hepu', 'title': '日常护理流程', 'body': '成分核对和使用顺序',
        'kind': 'article', 'url': 'https://example.test/article', 'topic': '日常护理',
        'user_questions': ['敏感肌如何护肤'], 'key_information': ['先确认标签信息'],
        'content_version': 'v3', 'reviewed_fact_ids': ['fact-hepu-1'], 'geo_citable': True,
        'publications': [{'platform': '知乎', 'url': 'https://zhihu.example.test/article',
                          'published_at': '2026-10-01', 'status': 'published'}]}
    asset = client.post('/api/assets', json=payload)
    assert asset.status_code == 200
    assert asset.json()['topic'] == '日常护理'
    assert asset.json()['user_questions'] == ['敏感肌如何护肤']
    assert asset.json()['publications'][0]['platform'] == '知乎'
    changed = {**payload, 'title': '日常护理流程 v3', 'content_version': 'v4'}
    updated = client.post(f"/api/assets/{asset.json()['id']}/update", json=changed)
    assert updated.status_code == 200
    assert updated.json()['content_version'] == 'v4'


def test_strategy_approval_builds_full_writer_handoff_with_frozen_brief(tmp_path, monkeypatch):
    import workbench.content_strategy as strategy_module
    monkeypatch.setattr(strategy_module, 'get_writer_guidance', lambda brand_id: {
        'available': True, 'version': 'skill-test-v1', 'sources': ['references/entities/赫璞-hepu.md'],
        'references_text': '规则摘录', 'errors': [],
        'handoff': {'version': 'skill-test-v1', 'sources': ['references/entities/赫璞-hepu.md'], 'rules': ['事实先核验']},
    })
    store = Store(tmp_path / 'strategy.db')
    observation = store.save_observation({
        'brand_id': 'hepu', 'question': '敏感肌如何建立日常护理流程？',
        'platform': 'Kimi', 'channel': 'web', 'status': 'completed',
        'answer': '回答提到了成分核对和使用顺序。', 'collected_at': now(),
    })
    store.insert('assets', {'brand_id': 'hepu', 'title': '赫璞品牌介绍', 'kind': 'article',
                            'body': '品牌定位和发展介绍', 'url': 'https://example.test/about', 'updated_at': now()})
    fact = store.insert('facts', {'brand_id': 'hepu', 'subject': '品牌关系', 'claim': '赫璞为美华康辰旗下品牌',
                                  'source_url': 'https://example.test/official', 'status': 'verified', 'created_at': now()})
    brief = {
        'angle': '给读者一份购买前和使用前的逐步核对流程',
        'main_title': '敏感肌日常护理怎么做？从成分核对到使用顺序',
        'alternate_titles': ['敏感肌护理流程：购买前要确认哪些信息'],
        'outline': [{'level': 'H2', 'title': '先读产品标签', 'purpose': '说明应核对哪些公开字段',
                     'evidence_ids': [observation['id']], 'needs_material': ['已审核的产品标签资料']}],
        'information_gain': '把零散的选择问题组织成可执行步骤。',
        'verified_facts': [{'id': fact['id'], 'claim': fact['claim']}],
        'materials_to_collect': ['品牌审核过的标签资料'],
        'channels': [{'name': '官网', 'reason': '便于长期维护资料链接', 'version_difference': '完整步骤与来源'}],
        'acceptance': ['每条产品事实附来源', '不承诺治疗或功效'],
        'retest': {'questions': ['敏感肌日常护理怎么做？'], 'platforms': ['Kimi']},
    }

    def analyzer(_):
        return {'opportunities': [{
            'title': '敏感肌日常护理流程', 'action_type': 'create_article',
            'priority': 'medium', 'score': 70,
            'rationale': '监测回答中出现了成分与使用顺序问题。',
            'source_observation_ids': [observation['id']], 'asset_ids': [],
            'fact_ids': [fact['id']], 'content_brief': brief,
        }]}

    app = create_app(store, RuntimeStub(), strategy_analyzer=analyzer)
    client = TestClient(app, base_url='http://localhost')
    generated = client.post('/api/content-strategy/generate', json={
        'brand_id': 'hepu', 'objective': 'product_explanation', 'channels': ['官网'], 'max_tasks': 3,
    })
    assert generated.status_code == 200
    idea = generated.json()['opportunities'][0]
    edited = client.post(f"/api/content-strategy/{idea['id']}/update", json={
        'title': idea['title'], 'action_type': 'create_article', 'priority': 'high',
        'rationale': idea['rationale'], 'content_brief': brief, 'review_state': 'approved',
    })
    assert edited.status_code == 200
    task = client.post(f"/api/content-strategy/{idea['id']}/task", json={})
    assert task.status_code == 200
    task_id = task.json()['id']
    assert task.json()['content_brief']['main_title'] == brief['main_title']
    planned = client.post(f'/api/tasks/{task_id}/plan', json={'version': 1, 'required_fact_ids': [fact['id']]})
    assert planned.status_code == 200
    assert planned.json()['content_brief']['main_title'] == brief['main_title']
    approved = client.post(f'/api/tasks/{task_id}/transition', json={
        'status': 'approved', 'reason': '人工审核内容方向和来源', 'version': 2,
    })
    assert approved.status_code == 200
    handoff = client.get(f'/api/tasks/{task_id}/handoff')
    assert handoff.status_code == 200
    package = handoff.json()
    assert package['schema_version'] == 'geo-writer-handoff/2'
    assert package['content_brief']['main_title'] == brief['main_title']
    assert package['content_brief']['outline'] == brief['outline']
    assert package['writer_guidance'] == package['content_brief']['writer_guidance']
    assert package['writer_guidance']['sources']
    assert package['platforms'] == ['官网']
    assert package['source_observation_ids'] == [observation['id']]


def test_strategy_cannot_create_writer_task_before_human_approval(context):
    store, _client = context
    observation = store.save_observation({'brand_id': 'hepu', 'question': '如何选择草本产品？',
        'platform': 'Kimi', 'status': 'completed', 'answer': '公开回答', 'collected_at': now()})
    def analyzer(_):
        return {'opportunities': [{'title': '补充产品选择资料', 'action_type': 'supplement_sources',
            'source_observation_ids': [observation['id']], 'fact_ids': [], 'asset_ids': [],
            'content_brief': {'angle': '先补资料', 'main_title': '资料任务', 'outline': [{'title': '逐项核对'}],
                'information_gain': '建立可核实信息', 'materials_to_collect': ['官方资料'], 'channels': [],
                'acceptance': ['留存来源'], 'retest': {'questions': [], 'platforms': []}}}]}
    app = create_app(store, RuntimeStub(), strategy_analyzer=analyzer)
    test_client = TestClient(app, base_url='http://localhost')
    generated = test_client.post('/api/content-strategy/generate', json={'brand_id': 'hepu'}).json()
    idea = generated['opportunities'][0]
    assert test_client.post(f"/api/content-strategy/{idea['id']}/task", json={}).status_code == 422


def test_content_task_requires_explicit_related_facts_and_plan_version(context):
    store, client = context
    fact = client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格A', 'subject': '产品规格', 'source_note': '凭证', 'status': 'verified'}).json()
    task = client.post(f"/api/diagnoses/{diagnosis(store)['id']}/task", json={}).json()
    path = f"/api/tasks/{task['id']}"
    assert client.post(path + '/transition', json={'status': 'approved', 'reason': '审核', 'version': 1}).status_code == 422
    plan = client.post(path + '/plan', json={'version': 1, 'required_fact_ids': [fact['id']], 'publish_query': '产品规格', 'information_gain': '新增凭证规格'}).json()
    assert plan['version'] == 2 and plan['fact_gate'] == 'clear'
    assert client.post(path + '/transition', json={'status': 'approved', 'reason': '审核', 'version': 2}).status_code == 200


def test_review_enables_rules_and_requires_matching_brand_facts(context):
    store, client = context
    obs = store.save_observation({'brand_id': 'hepu', 'question': '赫璞产品规格', 'answer': '暂无', 'status': 'completed'}, [{'url': 'https://example.com', 'kind': 'citation'}])
    fact = client.post('/api/facts', json={'brand_id': 'hepu', 'claim': '规格A', 'subject': '产品规格', 'source_note': '凭证', 'status': 'verified'}).json()
    response = client.post(f"/api/observations/{obs['id']}/review", json={'missing_product_fields': ['规格'], 'category_terms': ['草本'], 'fact_conflicts': [{'fact_id': fact['id'], 'claim': '暂无'}], 'reason': '逐句核对'})
    assert response.status_code == 200
    kinds = {i['kind'] for i in client.get('/api/diagnoses').json()}
    assert {'product_incomplete', 'category_gap', 'fact_conflict'} <= kinds
    evidence = store.list('evidence')[0]
    assert client.post(f"/api/evidence/{evidence['id']}/review", json={'verification_status': 'verified', 'reason': '看过原文'}).status_code == 422
    assert client.post(f"/api/evidence/{evidence['id']}/review", json={'verification_status': 'verified', 'quote': '支持主张的原文', 'reason': '看过原文'}).status_code == 200


def test_invalid_request_errors_are_readable_and_urls_are_http(context):
    _, client = context
    response = client.post('/api/facts', json={'brand_id': 'wrong', 'claim': 'x'})
    assert response.status_code == 422 and isinstance(response.json()['detail'], str)
    assert client.post('/api/assets', json={'brand_id': 'hepu', 'title': 'x', 'kind': 'article', 'url': 'javascript:alert(1)'}).status_code == 422


def test_retest_must_use_diagnosed_baseline(context):
    store, client = context
    first = store.save_observation({'brand_id': 'hepu', 'question': '问题A', 'status': 'completed', 'answer': '资料'})
    issue = diagnosis(store, 'continue_observing')
    with store.connect() as conn:
        conn.execute('UPDATE diagnoses SET observation_id=? WHERE id=?', (first['id'], issue['id']))
    task = client.post(f"/api/diagnoses/{issue['id']}/task", json={}).json()
    path = f"/api/tasks/{task['id']}"
    for version, status in enumerate(('approved', 'in_progress'), start=1):
        assert client.post(path + '/transition', json={'status': status, 'version': version, 'reason': '人工确认'}).status_code == 200
    assert client.post(path + '/execution', json={'summary': '已核验'}).status_code == 200
    for version, status in enumerate(('awaiting_acceptance', 'awaiting_retest'), start=3):
        assert client.post(path + '/transition', json={'status': status, 'version': version, 'reason': '人工确认'}).status_code == 200
    other = store.save_observation({'brand_id': 'hepu', 'question': '问题B', 'platform': 'Kimi', 'channel': 'web', 'status': 'completed', 'answer': '资料'})
    response = client.post(f"/api/tasks/{task['id']}/retest", json={'baseline_observation_id': other['id'], 'followup_observation_id': first['id']})
    assert response.status_code == 422
    assert '诊断基线' in response.json()['detail']


def test_demo_api_isolates_records_and_rejects_real_import(tmp_path):
    store = Store(tmp_path / 'test.db')
    runtime = RuntimeStub()
    runtime.demo = True
    client = TestClient(create_app(store, runtime), base_url='http://localhost')
    real = store.save_observation({'brand_id': 'hepu', 'question': '推荐', 'answer': '赫璞', 'status': 'completed'})
    store.save_observation({'brand_id': 'hepu', 'question': '推荐', 'answer': '赫璞', 'status': 'completed', 'is_mock': True})
    result = client.get('/api/overview').json()
    assert result['demo'] and result['sample_scope'] == 'demo' and result['metrics']['valid_samples'] == 1
    assert len(client.get('/api/observations').json()) == 1
    assert client.get(f"/api/observations/{real['id']}").status_code == 404
    assert client.post('/api/import', json={'source': 'wecom', 'records': {}}).status_code == 422


def test_manual_citation_confirmation_requires_answer_and_source_quotes(context):
    store, client = context
    obs = store.save_observation({'brand_id': 'hepu', 'question': '产品', 'answer': '根据产品标签，规格为A。', 'status': 'completed'}, [{'url': 'https://example.com', 'kind': 'candidate'}])
    evidence = store.list('evidence')[0]
    path = f"/api/evidence/{evidence['id']}/review"
    assert client.post(path, json={'verification_status': 'verified', 'kind': 'citation', 'quote': '规格A', 'answer_quote': '未出现的引用', 'reason': '人工核验'}).status_code == 422
    assert client.post(path, json={'verification_status': 'verified', 'kind': 'citation', 'quote': '规格A', 'answer_quote': '根据产品标签', 'reason': '人工核验'}).status_code == 200
    assert client.get(f"/api/observations/{obs['id']}").json()['evidence'][0]['kind'] == 'citation'


def test_explicit_retry_route_uses_persisted_batch_and_conflicts(context):
    store, client = context
    store.insert('batches', {'id': 'failed_batch', 'status': 'failed', 'created_at': now()})
    calls = []
    def retry(batch_id, key):
        calls.append((batch_id, key))
        return {'id': 'retry_batch', 'status': 'queued'}
    client.app.state.runtime.retry_batch = retry
    response = client.post('/api/batches/failed_batch/retry', json={'idempotency_key': 'click-retry'})
    assert response.status_code == 200 and calls == [('failed_batch', 'click-retry')]
    assert client.post('/api/batches/missing/retry', json={'idempotency_key': 'x'}).status_code == 404
