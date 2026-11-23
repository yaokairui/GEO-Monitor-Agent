import pytest

from workbench.content_strategy import (
    _call_model,
    generate_strategy,
    normalize_opportunities,
    semantic_overlap,
)
from workbench.store import Store, now
from db_fixture import make_store


def observation(store, question, answer, platform='Kimi'):
    return store.save_observation({
        'brand_id': 'hepu', 'question': question, 'platform': platform,
        'channel': 'web', 'status': 'completed', 'answer': answer,
        'collected_at': now(),
    }, [{'url': 'https://example.test/source', 'title': '参考页面',
         'kind': 'citation', 'verification_status': 'unverified',
         'quote': '回答中的来源候选'}])


def test_semantic_overlap_detects_same_question_despite_different_titles():
    score = semantic_overlap(
        '敏感肌如何建立温和护肤流程',
        '敏感肌日常护肤步骤与注意事项',
    )
    assert score >= 0.45


def test_normalize_opportunities_rejects_unobserved_sources_and_unverified_facts():
    normalized = normalize_opportunities([{
        'title': '敏感肌护肤流程', 'action_type': 'create_article',
        'priority': 'high', 'source_observation_ids': ['known', 'invented'],
        'fact_ids': ['verified', 'draft'],
        'content_brief': {'main_title': '敏感肌怎么护肤'},
    }], {'known'}, {'verified'}, [])
    assert normalized[0]['source_observation_ids'] == ['known']
    assert normalized[0]['fact_ids'] == ['verified']
    assert normalized[0]['review_state'] == 'pending_review'
    assert normalized[0]['unknowns']


def test_strategy_ai_is_injected_and_one_call_covers_observation_cluster(tmp_path):
    store = make_store(tmp_path / 'strategy.db')
    first = observation(store, '敏感肌日常如何选择护肤产品？', '回答讨论了成分和使用步骤。')
    second = observation(store, '敏感肌日常护肤要注意什么？', '回答讨论了成分和使用步骤。', '豆包')
    calls = []

    def analyzer(payload):
        calls.append(payload)
        return {
            'opportunities': [{
                'title': '敏感肌日常护肤：先看成分，再做局部测试',
                'action_type': 'create_article', 'priority': 'medium',
                'score': 63, 'user_question': '敏感肌如何建立日常护肤流程？',
                'audience': '正在建立护肤流程的敏感肌人群',
                'intent': '了解产品选择与使用顺序',
                'rationale': '两个平台的相近问题都讨论成分和使用步骤。',
                'source_observation_ids': [first['id'], second['id']],
                'asset_ids': [], 'fact_ids': [],
                'content_brief': {
                    'angle': '把成分核对、局部测试和使用顺序组织成可执行流程',
                    'main_title': '敏感肌日常护肤怎么做？从成分核对到使用顺序',
                    'alternate_titles': ['敏感肌护肤流程：购买前和使用前分别检查什么'],
                    'outline': [{'level': 'H2', 'title': '先确认产品适用信息',
                                 'purpose': '解释读者需要查阅的产品标签信息',
                                 'evidence_ids': [], 'needs_material': ['已审核的成分资料']}],
                    'information_gain': '将分散问题整理为逐步检查清单。',
                    'verified_facts': [], 'materials_to_collect': ['品牌确认的产品标签资料'],
                    'channels': [{'name': '官网', 'reason': '可维护完整流程和来源链接',
                                  'version_difference': '主版本，提供完整步骤与参考资料'}],
                    'acceptance': ['逐项标明信息来源', '不作功效承诺'],
                    'retest': {'questions': ['敏感肌如何建立日常护肤流程？'],
                               'platforms': ['Kimi', '豆包']},
                },
            }]
        }

    result = generate_strategy(store, 'hepu', 'brand_awareness', ['官网'], 3,
                               include_mock=False, analyzer=analyzer)
    assert len(calls) == 1
    assert {oid for cluster in calls[0]['question_clusters'] for oid in cluster['observation_ids']} == {first['id'], second['id']}
    assert result['ai_status'] == 'completed'
    assert result['opportunities'][0]['source_observation_ids'] == [first['id'], second['id']]
    assert result['opportunities'][0]['content_brief']['outline']


def test_strategy_includes_writer_skill_guidance_and_handoff_metadata(tmp_path, monkeypatch):
    import workbench.content_strategy as strategy_module
    store = make_store(tmp_path / 'strategy.db')
    obs = observation(store, '赫璞舒络油是什么剂型？', '回答称包装为滚珠瓶。')
    monkeypatch.setattr(strategy_module, 'get_writer_guidance', lambda brand_id: {
        'available': True, 'version': 'skill-test-v1', 'sources': ['references/entities/赫璞-hepu.md'],
        'references_text': '动态产品信息写作前核对；不得声称治疗功效。',
        'errors': [], 'handoff': {'version': 'skill-test-v1', 'sources': ['references/entities/赫璞-hepu.md'], 'rules': ['逐项核对产品标签']},
    })
    payloads = []

    result = generate_strategy(store, 'hepu', 'product_explanation', ['官网'], 2,
        analyzer=lambda payload: (payloads.append(payload) or {'opportunities': [{
            'title': '赫璞舒络油产品页信息核对', 'action_type': 'improve_product', 'priority': 'medium',
            'rationale': '监测问题涉及产品剂型。', 'source_observation_ids': [obs['id']], 'asset_ids': [], 'fact_ids': [],
            'content_brief': _brief('赫璞舒络油是什么剂型？', '核对当前产品页面与标签信息。', obs['question']),
        }]})
    )

    assert '不得声称治疗功效' in payloads[0]['writer_guidance']['references_text']
    assert result['opportunities'][0]['content_brief']['writer_guidance']['version'] == 'skill-test-v1'


def test_strategy_does_not_claim_single_brand_absence_is_content_opportunity(tmp_path):
    store = make_store(tmp_path / 'strategy.db')
    observation(store, '适合日常使用的草本产品有哪些？', '回答介绍了若干产品，但没有目标品牌。')
    result = generate_strategy(store, 'hepu', 'brand_awareness', ['官网'], 3,
                               include_mock=False, analyzer=lambda _: {'opportunities': []})
    assert result['opportunities'] == []
    assert result['excluded_observations']


def test_strategy_cache_reuses_identical_input_without_second_model_call(tmp_path):
    store = make_store(tmp_path / 'strategy.db')
    observation(store, '敏感肌日常如何选择护肤产品？', '回答讨论了成分和使用步骤。')
    calls = []

    def analyzer(_):
        calls.append(1)
        return {'opportunities': []}

    first = generate_strategy(store, 'hepu', 'brand_awareness', ['官网'], 3,
                              include_mock=False, analyzer=analyzer)
    second = generate_strategy(store, 'hepu', 'brand_awareness', ['官网'], 3,
                               include_mock=False, analyzer=analyzer)
    assert len(calls) == 1
    assert second['cached'] is True
    assert second['run_id'] == first['run_id']


def test_task_limit_is_part_of_strategy_cache_key(tmp_path):
    store = make_store(tmp_path / 'strategy.db')
    observation(store, '敏感肌护理有哪些需要核实的字段？', '回答提到产品信息字段。')
    calls = []

    def analyzer(_):
        calls.append(1)
        return {'opportunities': []}

    generate_strategy(store, 'hepu', 'brand_awareness', ['官网'], 1,
                      include_mock=False, analyzer=analyzer)
    result = generate_strategy(store, 'hepu', 'brand_awareness', ['官网'], 4,
                               include_mock=False, analyzer=analyzer)
    assert len(calls) == 2
    assert result['cached'] is False


def test_model_failure_falls_back_and_redacts_bearer_token(tmp_path):
    store = make_store(tmp_path / 'strategy.db')
    observation(store, '用户如何查看赫璞的产品说明？', '回答未给出官方说明链接。')

    def failed(_):
        raise RuntimeError('request failed Bearer supersecretcredential')

    result = generate_strategy(store, 'hepu', 'brand_awareness', ['官网'], 2,
                               include_mock=False, analyzer=failed)
    assert result['ai_status'] == 'fallback_after_error'
    assert 'supersecretcredential' not in result['error']
    assert result['opportunities']


def test_model_request_uses_existing_provider_and_bounded_token_budget(monkeypatch):
    from types import SimpleNamespace

    import openai

    import workbench.content_strategy as strategy

    captured = {}
    class FakeClient:
        def __init__(self, **kwargs):
            captured['client'] = kwargs
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        @staticmethod
        def create(**kwargs):
            captured['request'] = kwargs
            message = SimpleNamespace(content='{"opportunities": []}')
            choice = SimpleNamespace(message=message)
            usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20)
            return SimpleNamespace(choices=[choice], usage=usage)

    settings = SimpleNamespace(llm_timeout_seconds=3)
    monkeypatch.setattr(openai, 'OpenAI', FakeClient)
    monkeypatch.setattr(strategy, '_provider_configuration', lambda: (
        settings, ('deepseek', 'test-key-never-sent', 'https://api.example.test/v1'),
        'configured-model-id', 'ready'))
    parsed, model, provider, usage, status = _call_model({'brand_id': 'hepu'}, 3)
    assert parsed == {'opportunities': []}
    assert (model, provider, status) == ('configured-model-id', 'deepseek', 'completed')
    assert usage.prompt_tokens == 100 and usage.completion_tokens == 20
    assert captured['request']['model'] == 'configured-model-id'
    assert captured['request']['max_tokens'] == 7000
    assert captured['request']['temperature'] == 0.2
    assert 'test-key-never-sent' not in str(captured['request'])


def test_model_token_cost_is_calculated_from_usage_and_configured_rates(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import openai

    import workbench.content_strategy as strategy

    class FakeClient:
        def __init__(self, **_):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **_: SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"opportunities": []}'))],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20))))

    settings = SimpleNamespace(llm_timeout_seconds=3, geo_strategy_input_usd_per_1m_tokens=0.15,
                               geo_strategy_output_usd_per_1m_tokens=0.60)
    monkeypatch.setattr(openai, 'OpenAI', FakeClient)
    monkeypatch.setattr(strategy, '_provider_configuration', lambda: (
        settings, ('deepseek', 'test-key', 'https://api.example.test/v1'), 'configured-model-id', 'ready'))
    store = make_store(tmp_path / 'strategy.db')
    observation(store, '真实问题示例', '本地测试数据')
    result = generate_strategy(store, 'hepu', 'brand_awareness', ['官网'], 1)
    assert result['input_tokens'] == 100 and result['output_tokens'] == 20
    assert result['cost_usd'] == pytest.approx(0.000027)


def test_already_planned_writer_topic_blocks_duplicate_article_creation(tmp_path):
    store = make_store(tmp_path / 'strategy.db')
    obs = store.save_observation({'brand_id': 'mediste', 'question': '美华康辰是谁？',
        'platform': 'Kimi', 'channel': 'web', 'status': 'completed', 'answer': '监测测试回答',
        'collected_at': now()})
    store.upsert_question({'id': 'topic-t002', 'brand_id': 'mediste',
        'prompt': 'MEDISTE 和美华康辰是什么关系？', 'enabled': False, 'is_mock': False,
        'source': 'geo_article_writer', 'external_id': 'topic:T-002',
        'question_kind': 'historical_topic', 'topic_id': 'T-002', 'topic_status': '已批准'})
    result = generate_strategy(store, 'mediste', 'brand_awareness', ['官网'], 2,
        analyzer=lambda _: {'opportunities': [{'title': 'MEDISTE 与美华康辰的名称关系',
            'action_type': 'create_article', 'rationale': '候选方向。',
            'source_observation_ids': [obs['id']], 'asset_ids': [], 'fact_ids': [],
            'content_brief': _brief('MEDISTE 是美华康辰吗？', '解释二者指向关系。', 'MEDISTE 和美华康辰是什么关系？')}]})
    idea = result['opportunities'][0]
    assert idea['action_type'] == 'defer'
    assert idea['dedupe_status'] == 'already_planned'
    assert idea['related_topic_ids'] == ['topic-t002']


def _brief(title, angle, question, channel='官网'):
    return {
        'user_question': question, 'audience': '正在比较相关方案的读者',
        'intent': '了解可核实的信息并完成选择', 'angle': angle, 'main_title': title,
        'alternate_titles': [],
        'outline': [{'level': 'H2', 'title': '需要核实的信息', 'purpose': '逐项回答用户问题',
                     'evidence_ids': [], 'needs_material': ['产品或服务官方资料']}],
        'information_gain': '将监测中的问题转成有来源的决策步骤。',
        'materials_to_collect': ['经审核的官方资料'],
        'channels': [{'name': channel, 'reason': '可承载完整解释和来源', 'version_difference': '完整主版本'}],
        'acceptance': ['事实均能追溯到来源', '未确认信息标记待核实'],
        'retest': {'questions': [question], 'platforms': ['Kimi', '豆包']},
    }


def _asset(store, asset_id, brand_id, title, url, body, kind='article'):
    return store.insert('assets', {'id': asset_id, 'brand_id': brand_id, 'title': title,
        'kind': kind, 'status': 'active', 'url': url, 'body': body, 'updated_at': now()})


def test_isolated_acceptance_scenarios_cover_new_topic_duplicate_product_gap_and_b2b(tmp_path):
    """Scenario data is synthetic and isolated; it must never touch the workspace DB."""
    store = make_store(tmp_path / 'acceptance.db')

    hepu_obs = [
        observation(store, '敏感肌如何核对护肤产品标签信息？', '回答列出应查看包装标签的项目。', 'Kimi'),
        observation(store, '敏感肌购买护肤产品前需要看什么？', '回答提到标签字段和使用说明。', '豆包'),
    ]
    _asset(store, 'asset-hepu', 'hepu', '赫璞产品基础介绍', 'https://hepu.example.test/product',
           '品牌与产品基本信息。', 'product')
    hepu_plan = generate_strategy(store, 'hepu', 'product_explanation', ['官网', '知乎'], 3,
        analyzer=lambda _: {'opportunities': [{
            'title': '敏感肌购买前如何核对护肤产品标签', 'action_type': 'create_article', 'priority': 'medium',
            'rationale': '两个平台的问题都关注购买前的信息核对；索引中没有相同主题。',
            'source_observation_ids': [row['id'] for row in hepu_obs], 'asset_ids': ['asset-hepu'], 'fact_ids': [],
            'content_brief': _brief('敏感肌购买前如何核对护肤产品标签？',
                '用标签字段核对清单回答购买前的信息需求，不推断功效。',
                '敏感肌购买护肤产品前需要看什么？', '官网')}]})
    hepu_idea = hepu_plan['opportunities'][0]
    assert hepu_idea['action_type'] == 'create_article'
    assert hepu_idea['dedupe_status'] == 'no_close_match'
    assert len(hepu_idea['source_observations']) == 2

    duplicate_obs = observation(store, '敏感肌日常护理流程应怎样安排？', '回答提到护理步骤。', 'Kimi')
    _asset(store, 'asset-duplicate', 'hepu', '敏感肌日常护理流程与步骤',
           'https://hepu.example.test/skincare-routine', '敏感肌日常护理流程：清洁、保湿和防晒的顺序。')
    duplicate = generate_strategy(store, 'hepu', 'content_improvement', ['官网'], 2,
        analyzer=lambda _: {'opportunities': [{
            'title': '敏感肌日常护理流程与步骤', 'action_type': 'create_article', 'priority': 'high',
            'rationale': '用户问题出现。', 'source_observation_ids': [duplicate_obs['id']],
            'asset_ids': ['asset-duplicate'], 'fact_ids': [],
            'content_brief': _brief('敏感肌日常护理流程与步骤', '说明护理步骤。', duplicate_obs['question'])}]})
    duplicate_idea = duplicate['opportunities'][0]
    assert duplicate_idea['action_type'] == 'defer'
    assert duplicate_idea['dedupe_status'] == 'likely_covered'
    assert 'asset-duplicate' in duplicate_idea['related_asset_ids']

    hdt_obs = store.save_observation({
        'brand_id': 'hongdetang', 'question': '弘德堂某产品的规格和使用信息在哪里查看？',
        'platform': 'Kimi', 'channel': 'web', 'status': 'completed',
        'answer': '回答找不到产品规格字段。', 'collected_at': now(),
    })
    _asset(store, 'asset-hdt-product', 'hongdetang', '弘德堂产品页面',
           'https://hdt.example.test/product-a', '产品介绍页。', 'product')
    fact = store.insert('facts', {'id': 'fact-hdt', 'brand_id': 'hongdetang', 'subject': '产品A',
            'claim': '产品A包装标示规格为 30 ml。', 'source_url': 'https://hdt.example.test/product-a/label',
            'source_note': '经审核的包装标签记录', 'status': 'verified', 'valid_until': None,
            'created_at': now(), 'extra': {}})
    hdt = generate_strategy(store, 'hongdetang', 'product_explanation', ['官网'], 2,
        analyzer=lambda _: {'opportunities': [{
            'title': '补齐弘德堂产品A页面的规格与使用字段', 'action_type': 'improve_product', 'priority': 'medium',
            'rationale': '监测回答未找到页面字段；具体字段有已核实包装标签来源。',
            'source_observation_ids': [hdt_obs['id']], 'asset_ids': ['asset-hdt-product'], 'fact_ids': [fact['id']],
            'content_brief': _brief('弘德堂产品A：规格与使用信息', '更新现有产品页的规格字段并链接标签来源。',
                                    hdt_obs['question'])}]})
    hdt_idea = hdt['opportunities'][0]
    assert hdt_idea['action_type'] == 'improve_product'
    assert hdt_idea['related_assets'][0]['url'] == 'https://hdt.example.test/product-a'
    assert hdt_idea['content_brief']['verified_facts'][0]['id'] == fact['id']

    mediste_obs = store.save_observation({
        'brand_id': 'mediste', 'question': '医疗器械企业如何评估 OEM 合作方的质量体系？',
        'platform': '豆包', 'channel': 'web', 'status': 'completed',
        'answer': '回答涉及合作方质量体系和交付流程。', 'collected_at': now(),
    })
    _asset(store, 'asset-mediste', 'mediste', '美华康辰企业服务简介',
           'https://mediste.example.test/oem', 'OEM 和 ODM 服务范围简介。')
    mediste = generate_strategy(store, 'mediste', 'b2b_partnership', ['官网', '知乎'], 2,
        analyzer=lambda _: {'opportunities': [{
            'title': '医疗器械 OEM 合作前的质量体系核验清单', 'action_type': 'update_article', 'priority': 'medium',
            'rationale': '监测问题明确指向 B2B 合作方评估；应围绕质量和交付流程说明。',
            'source_observation_ids': [mediste_obs['id']], 'asset_ids': ['asset-mediste'], 'fact_ids': [],
            'content_brief': {**_brief('医疗器械 OEM 合作前的质量体系核验清单',
                '面向采购与研发负责人，列出合作洽谈时需逐项核实的体系、职责和交付文件。',
                mediste_obs['question']), 'audience': '医疗器械企业采购、研发与质量负责人',
                'intent': '筛选 OEM 合作方并准备尽调问题',
                'materials_to_collect': ['经授权公开的服务范围', '质量体系与交付流程材料'],
                'channels': [{'name': '官网', 'reason': '承载企业服务和资料下载', 'version_difference': '事实完整的主版本'},
                             {'name': '知乎', 'reason': '适合回答合作方评估问题', 'version_difference': '以尽调清单组织，不复制官网文案'}]}}]})
    mediste_idea = mediste['opportunities'][0]
    assert mediste_idea['action_type'] == 'update_article'
    assert mediste_idea['content_brief']['audience'] == '医疗器械企业采购、研发与质量负责人'
    assert len(mediste_idea['content_brief']['channels']) == 2

