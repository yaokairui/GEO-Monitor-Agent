"""Evidence-bound GEO content planning with opt-in model analysis and auditable fallback."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict

from workbench.store import dumps, fact_is_current, new_id, now
from workbench.writer_guidance import get_writer_guidance

PROMPT_VERSION = 'content-strategy-2'
ALLOWED_ACTIONS = {'create_article', 'update_article', 'improve_product', 'optimize_faq',
                   'supplement_sources', 'publish_existing', 'organize_topic', 'defer'}
STOP_CHARS = set(' 的了是和与及在对将及有如何怎么哪些什么吗呢？?！，。；;：:、/|（）()【】[]「」“”\"\'')


def _tokens(value):
    text = re.sub(r'\s+', '', str(value or '')).lower()
    chars = [c for c in text if c not in STOP_CHARS]
    grams = {''.join(chars[i:i + 2]) for i in range(max(0, len(chars) - 1))}
    words = set(re.findall(r'[a-z0-9]+|[\u4e00-\u9fff]{2,}', text))
    concepts = {
        '敏感肌': ('敏感肌', '敏感皮肤', '皮肤敏感'),
        '护肤': ('护肤', '护肤品', '皮肤护理'),
        '流程': ('流程', '步骤', '顺序', '日常护理'),
        '成分': ('成分', '配方', '原料'),
        '名称关系': ('是什么关系', '名称关系', '怎么关系', '英文名', '指向关系', '同一实体', '是美华康辰吗'),
    }
    for canonical, variants in concepts.items():
        if any(term in text for term in variants):
            words.difference_update(variants)
            words.add(canonical)
    return grams | words


def semantic_overlap(left, right):
    """A local candidate detector; it never claims an LLM-grade semantic judgment."""
    a, b = _tokens(left), _tokens(right)
    lexical = len(a & b) / len(a | b) if a and b else 0.0
    concepts = {
        '敏感肌': ('敏感肌', '敏感皮肤', '皮肤敏感'),
        '护肤': ('护肤', '护肤品', '皮肤护理'),
        '流程': ('流程', '步骤', '顺序', '日常护理'),
        '成分': ('成分', '配方', '原料'),
        '名称关系': ('是什么关系', '名称关系', '怎么关系', '英文名', '指向关系', '同一实体', '是美华康辰吗'),
    }
    left_text, right_text = str(left or ''), str(right or '')
    left_concepts = {key for key, values in concepts.items() if any(v in left_text for v in values)}
    right_concepts = {key for key, values in concepts.items() if any(v in right_text for v in values)}
    semantic = len(left_concepts & right_concepts) / len(left_concepts | right_concepts) if left_concepts or right_concepts else 0.0
    return max(lexical, semantic)


def normalize_opportunities(items, observation_ids, fact_ids, assets):
    allowed_obs, allowed_facts = set(observation_ids), set(fact_ids)
    normalized = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not str(item.get('title') or '').strip():
            continue
        action = item.get('action_type')
        if action not in ALLOWED_ACTIONS:
            continue
        obs_ids = list(dict.fromkeys(x for x in item.get('source_observation_ids', []) if x in allowed_obs))
        valid_facts = list(dict.fromkeys(x for x in item.get('fact_ids', []) if x in allowed_facts))
        asset_ids = list(dict.fromkeys(x for x in item.get('asset_ids', []) if x in assets))
        brief = item.get('content_brief') if isinstance(item.get('content_brief'), dict) else {}
        missing = []
        for required in ('angle', 'main_title', 'outline', 'information_gain', 'materials_to_collect',
                         'channels', 'acceptance', 'retest'):
            if not brief.get(required):
                missing.append(required)
        unknowns = list(item.get('unknowns') or [])
        if missing:
            unknowns.append('寫作 Brief 尚缺：' + '、'.join(missing))
        if not obs_ids and not valid_facts and not asset_ids and action != 'supplement_sources':
            continue
        normalized.append({
            'title': str(item['title']).strip()[:300], 'action_type': action,
            'priority': item.get('priority') if item.get('priority') in ('high', 'medium', 'low') else 'medium',
            'rationale': str(item.get('rationale') or '依据不足，需人工补充可核验依据。')[:4000],
            'source_observation_ids': obs_ids, 'related_asset_ids': asset_ids, 'fact_ids': valid_facts,
            'dedupe_status': 'unknown', 'content_brief': brief,
            'review_state': 'pending_review', 'unknowns': list(dict.fromkeys(unknowns)),
        })
    return normalized


def _content_for_asset(asset):
    extra = asset.get('extra') or {}
    if not isinstance(extra, dict):
        extra = {}
    return ' '.join([asset.get('title') or '', extra.get('topic') or '',
                     ' '.join(extra.get('user_questions') or []), (asset.get('body') or '')[:1000]])


def _classify_duplicates(opportunity, assets, historical_topics=()):
    target = ' '.join([opportunity['title'], opportunity['content_brief'].get('main_title') or '',
                       opportunity['content_brief'].get('angle') or ''])
    topic_matches = sorted(((semantic_overlap(target, topic.get('question') or topic.get('prompt') or ''), topic)
                            for topic in historical_topics), key=lambda pair: pair[0], reverse=True)
    topic_score, topic = topic_matches[0] if topic_matches else (0.0, None)
    candidates = sorted(((semantic_overlap(target, _content_for_asset(asset)), asset) for asset in assets),
                        key=lambda pair: pair[0], reverse=True)
    score, asset = candidates[0] if candidates else (0.0, None)
    if asset and score >= 0.72:
        opportunity['dedupe_status'] = 'likely_covered'
        opportunity['related_asset_ids'] = list(dict.fromkeys(opportunity['related_asset_ids'] + [asset['id']]))
        opportunity['action_type'] = 'publish_existing' if asset.get('status') == 'draft' else 'defer'
        opportunity['rationale'] += f" 历史内容“{asset['title']}”与该主题高度重叠（本地文本相似度候选 {score:.2f}），不新建稿件；人工确认覆盖范围后处理已有内容。"
        if topic and topic_score >= 0.72:
            opportunity['related_topic_ids'] = [topic['id']]
        return
    if not asset and topic and topic_score >= 0.72:
        opportunity['dedupe_status'] = 'already_planned'
        opportunity['related_topic_ids'] = [topic['id']]
        if opportunity['action_type'] == 'create_article':
            opportunity['action_type'] = 'defer'
        topic_name = topic.get('topic_id') or topic.get('question') or topic.get('prompt') or '历史选题'
        opportunity['rationale'] += f" 历史选题库已有 {topic_name}（状态：{topic.get('topic_status') or '未知'}），不重复创建选题；应回到原题继续处理。"
        return
    if not assets:
        opportunity['dedupe_status'] = 'index_empty'
        opportunity['unknowns'].append('当前品牌没有可用的历史内容索引，无法确认是否重复；先导入文章和页面。')
        if opportunity['action_type'] == 'create_article':
            opportunity['action_type'] = 'supplement_sources'
        return
    if score >= 0.35:
        opportunity['dedupe_status'] = 'possibly_incomplete'
        opportunity['related_asset_ids'] = list(dict.fromkeys(opportunity['related_asset_ids'] + [asset['id']]))
        if opportunity['action_type'] == 'create_article':
            opportunity['action_type'] = 'update_article'
        opportunity['rationale'] += f" 已有内容“{asset['title']}”与该主题部分重叠（本地文本相似度候选 {score:.2f}）；先审阅并优先补充旧稿。"
    else:
        opportunity['dedupe_status'] = 'no_close_match'


def _read_inputs(store, brand_id, include_mock):
    observations = [o for o in store.list('observations', brand_id, include_mock=include_mock)
                    if o.get('is_mock') == include_mock and o.get('status') in ('completed', 'success') and o.get('answer')]
    observations = observations[:100]
    evidence = {o['id']: store.list('evidence', brand_id, observation_id=o['id']) for o in observations}
    facts = [f for f in store.list('facts', brand_id, include_mock=include_mock) if fact_is_current(f)]
    assets = [a for a in store.list('assets', brand_id) if a.get('status') != 'archived']
    topics = [q for q in store.list('questions', brand_id, include_mock=include_mock,
                                    source='geo_article_writer')
              if q.get('question_kind') == 'historical_topic']
    return observations, evidence, facts, assets, topics


def _context_payload(brand_id, objective, channels, observations, evidence, facts, assets, topics):
    clusters = []
    for observation in observations:
        question = observation.get('question') or ''
        matched = next((cluster for cluster in clusters
                        if semantic_overlap(question, cluster['representative_question']) >= 0.32), None)
        if matched is None:
            matched = {'cluster_id': 'topic-' + str(len(clusters) + 1),
                       'representative_question': question, 'question_variants': [],
                       'observation_ids': [], 'platforms': [], 'samples': []}
            clusters.append(matched)
        if question and question not in matched['question_variants']:
            matched['question_variants'].append(question)
        matched['observation_ids'].append(observation['id'])
        if observation.get('platform') and observation['platform'] not in matched['platforms']:
            matched['platforms'].append(observation['platform'])
        if len(matched['samples']) < 3:
            matched['samples'].append({
                'observation_id': observation['id'], 'platform': observation.get('platform'),
                'collected_at': observation.get('collected_at'),
                'answer_excerpt': (observation.get('answer') or '')[:1800],
                'evidence': [{'id': e['id'], 'url': e.get('url'), 'title': e.get('title'),
                              'quote': (e.get('quote') or '')[:500],
                              'verification_status': e.get('verification_status'), 'kind': e.get('kind')}
                             for e in evidence.get(observation['id'], [])[:5]],
            })
    clusters = clusters[:20]
    for cluster in clusters:
        cluster['question_variants'] = cluster['question_variants'][:8]
        cluster['samples'] = cluster['samples'][:2]
        for sample in cluster['samples']:
            sample['answer_excerpt'] = sample['answer_excerpt'][:700]
            sample['evidence'] = sample['evidence'][:2]
            for citation in sample['evidence']:
                citation['url'] = (citation.get('url') or '')[:250]
                citation['title'] = (citation.get('title') or '')[:120]
                citation['quote'] = (citation.get('quote') or '')[:200]
    return {
        'brand_id': brand_id, 'objective': objective, 'channels': channels,
        'writer_guidance': get_writer_guidance(brand_id),
        'question_clusters': clusters,
        'content_index_summary': {'total_assets': len(assets), 'included_assets': min(30, len(assets)),
                                  'is_partial': len(assets) > 30,
                                  'selection': '最近更新的30项；模型上下文未包含完整正文时不可声称全库已充分覆盖'},
        'verified_facts': [{'id': f['id'], 'subject': f.get('subject'), 'claim': f['claim'][:500],
                            'source_url': (f.get('source_url') or '')[:250],
                            'source_note': (f.get('source_note') or '')[:300]}
                           for f in facts[:60]],
        'content_assets': [{'id': a['id'], 'title': a['title'][:200], 'url': (a.get('url') or '')[:250],
                            'kind': a['kind'], 'status': a.get('status'), 'body': (a.get('body') or '')[:500],
                            'publication_status': a.get('publication_status', 'unknown'),
                            'extra': {key: a.get(key) for key in
                                      ('topic', 'user_questions', 'key_information', 'content_version', 'geo_citable')
                                      if key in a}}
                           for a in sorted(assets, key=lambda asset: asset.get('updated_at') or '', reverse=True)[:30]],
        'historical_topics': [{'id': q['id'], 'topic_id': q.get('topic_id'),
                               'question': q.get('prompt'), 'status': q.get('topic_status'),
                               'source_type': q.get('source_type'), 'fact_gate': q.get('fact_gate'),
                               'intent': q.get('intent'), 'priority': q.get('topic_priority'),
                               'demand_confidence': q.get('demand_confidence'),
                               'content_job': q.get('content_job'), 'publisher_mode': q.get('publisher_mode'),
                               'audience': q.get('audience'), 'fact_anchor': q.get('fact_anchor'),
                               'missing_materials': q.get('missing_materials'),
                               'enabled_for_monitoring': q.get('enabled')}
                              for q in topics[:100]],
    }


def _prompt(payload, max_tasks):
    return (
        '根据给定的真实监测问法与回答、历史内容、已核实资料和 geo-article-writer Skill 规则，提出最多 ' + str(max_tasks) + ' 个可执行内容行动。'
        '输出严格 JSON：{"opportunities":[...]}。只可使用输入中的 observation/fact/asset id。'
        '若只有一次品牌未出现，不得由此推断内容缺口；不得推测模型内部推荐机制。'
        '区分观察事实、原因假设与未知；引用来源候选默认未核验，不能包装成事实。'
        '以原始用户问法为选题起点，注明其来源与需求置信度；不能把 AI 抽样问法改写成真实客户原话。'
        '逐篇只选一个主实体，动态产品或资质信息须在写作前核验；不同发布渠道需有实际信息差异。'
        '先判断历史内容覆盖：covered/incomplete/needs_update/not_covered/unknown；内容索引为空时禁止新建文章，'
        '改为明确的内容盘点补资料任务。内容机会必须给出具体交付物、标题、读者、意图、角度、'
        '至少 H2/H3 章节及证据需求、信息增量、资料来源、渠道和平台差异、验收与复测条件。'
        '没有相对历史内容的信息增量时，优先更新旧稿、发布已有稿或暂不生产。'
        '不得编造品牌事实、资质、参数、功效、评价、搜索量、转化率或推荐概率。\nINPUT:\n' +
        json.dumps(payload, ensure_ascii=False)
    )


def _provider_configuration():
    from config.settings import get_settings
    settings = get_settings()
    if not settings.geo_strategy_ai_enabled:
        return settings, None, None, 'disabled'
    provider = settings.geo_strategy_provider.strip().lower()
    mapping = {
        'deepseek': (settings.deepseek_api_key, settings.deepseek_model, 'https://api.deepseek.com'),
        'doubao': (settings.doubao_api_key, settings.doubao_model, settings.doubao_base_url),
        'kimi': (settings.kimi_api_key, settings.kimi_model, settings.kimi_base_url),
    }
    if provider not in mapping:
        return settings, None, None, 'provider_missing'
    key, model, base_url = mapping[provider]
    if not settings.is_key_configured(key):
        return settings, None, None, 'credentials_missing'
    return settings, (provider, key, base_url), model, 'ready'


def _call_model(payload, max_tasks):
    settings, provider, model, status = _provider_configuration()
    if status != 'ready':
        return None, None, None, None, status
    from openai import OpenAI
    provider_name, key, base_url = provider
    client = OpenAI(api_key=key, base_url=base_url, timeout=settings.llm_timeout_seconds)
    response = client.chat.completions.create(
        model=model,
        messages=[{'role': 'system', 'content': '你是证据约束的内容策略分析器，只输出 JSON，不推断 AI 内部机制。'},
                  {'role': 'user', 'content': _prompt(payload, max_tasks)}],
        temperature=0.2,
        max_tokens=7000,
    )
    content = response.choices[0].message.content or '{}'
    parsed = json.loads(content)
    usage = getattr(response, 'usage', None)
    return parsed, model, provider_name, usage, 'completed'


def _fallback(payload, observations, assets, facts, max_tasks):
    """Produce only auditable inventory/source tasks; never promote one absence to an article."""
    opportunities = []
    if not assets:
        opportunities.append({
            'title': '导入并核对本品牌已发布内容清单', 'action_type': 'supplement_sources',
            'priority': 'high', 'score': 90,
            'rationale': '本品牌内容索引为空，无法安全判断新选题是否重复。',
            'source_observation_ids': [], 'asset_ids': [], 'fact_ids': [],
            'unknowns': ['缺少官网页面、发布文章、稿件和发布记录，覆盖判断待核实。'],
            'content_brief': {
                'angle': '先建立可追溯的内容资产台账，再开展选题判断。',
                'main_title': '交付物：本品牌历史内容资产索引', 'alternate_titles': [],
                'outline': [{'level': 'H2', 'title': '官网文章与产品页清单', 'purpose': '记录标题、URL、更新时间和正文摘要。', 'evidence_ids': [], 'needs_material': ['官网 URL 或导出文件']},
                            {'level': 'H2', 'title': '第三方平台发布记录', 'purpose': '按文章关联平台、发布时间、版本和链接。', 'evidence_ids': [], 'needs_material': ['平台文章 URL 或发布台账']}],
                'information_gain': '形成后续主题聚类、去重和旧稿更新判断的基线。',
                'verified_facts': [], 'materials_to_collect': ['官网页面导出', 'Writer 已生成稿件和任务', '第三方发布链接与日期'],
                'channels': [], 'acceptance': ['三个品牌资产分开记录', '原始 URL 可追溯', '无法确认的字段保留未知'],
                'retest': {'questions': [], 'platforms': []},
            },
        })
    elif observations:
        clusters = defaultdict(list)
        for observation in observations:
            clusters[re.sub(r'\W+', '', observation.get('question') or '').lower()].append(observation)
        repeated = [rows for rows in clusters.values() if len(rows) > 1]
        for rows in repeated[:max_tasks]:
            if len({row.get('platform') for row in rows}) < 2:
                continue
            first = rows[0]
            title = '人工整理并核验重複问题的官方答复素材'
            opportunities.append({
                'title': title, 'action_type': 'supplement_sources', 'priority': 'medium', 'score': 50,
                'rationale': f"同一用户问题在 {len({r.get('platform') for r in rows})} 个平台出现；需先人工确认品牌相关性及可公开资料。",
                'source_observation_ids': [r['id'] for r in rows], 'asset_ids': [], 'fact_ids': [],
                'unknowns': ['当前未启用 AI 语义策划；品牌相关性及是否需要成文待核实。'],
                'content_brief': {
                    'angle': '先补齐能够回答该问题的可核验资料，再决定是否成文。',
                    'main_title': '资料任务：' + (first.get('question') or '确认用户问题'), 'alternate_titles': [],
                    'outline': [{'level': 'H2', 'title': '提取回答中的事实主张', 'purpose': '逐条记录原文与引用候选。', 'evidence_ids': [], 'needs_material': ['可访问原文链接']}],
                    'information_gain': '在写作决策前补全可靠依据，避免重复或无依据的新稿。',
                    'verified_facts': [{'id': f['id'], 'claim': f['claim']} for f in facts],
                    'materials_to_collect': ['人工标注需求意图', '品牌官方资料和可引用来源'],
                    'channels': [], 'acceptance': ['保存来源和核验状态', '完成后决定新建、更新或不生产'],
                    'retest': {'questions': [first.get('question')], 'platforms': sorted({r.get('platform') for r in rows if r.get('platform')})},
                },
            })
    return {'opportunities': opportunities[:max_tasks]}


def generate_strategy(store, brand_id, objective, channels, max_tasks, *, include_mock=False, analyzer=None):
    observations, evidence, facts, assets, topics = _read_inputs(store, brand_id, include_mock)
    payload = _context_payload(brand_id, objective, channels, observations, evidence, facts, assets, topics)
    # The result limit affects the generated plan, so it belongs in the cache key.
    cache_payload = {**payload, 'max_tasks': max_tasks}
    encoded = dumps(cache_payload)
    input_hash = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
    settings, _provider, configured_model, config_status = _provider_configuration() if analyzer is None else (None, None, 'injected-test-model', 'ready')
    model = configured_model if config_status == 'ready' else 'rules-fallback'
    with store.connect() as conn:
        cached = conn.execute('SELECT * FROM strategy_runs WHERE brand_id=? AND input_hash=? AND prompt_version=? AND model=?',
                              (brand_id, input_hash, PROMPT_VERSION, model)).fetchone()
    if cached:
        row = store.decode(cached)
        ideas = store.list('strategy_ideas', brand_id, run_id=row['id'])
        referenced = {oid for idea in ideas for oid in idea.get('source_observation_ids', [])}
        return {'run_id': row['id'], 'ai_status': row['status'], 'model': row.get('model'), 'prompt_version': PROMPT_VERSION,
                'cached': True, 'error': row.get('error'), 'input_tokens': row.get('input_tokens'),
                'output_tokens': row.get('output_tokens'), 'cost_usd': row.get('cost_usd'),
                'index_ready': bool(assets), 'observation_count': len(observations), 'opportunities': ideas,
                'excluded_observations': [o['id'] for o in observations if o['id'] not in referenced]}
    model_name = configured_model
    usage = None
    provider_name = None
    error = None
    if analyzer is not None:
        try:
            output = analyzer(payload)
            status = 'completed'
            usage = output.pop('_usage', None) if isinstance(output, dict) else None
        except Exception as exc:  # noqa: BLE001 - injected analyzer is an external boundary; failure falls back
            error = _safe_error(exc)
            output, status, model_name = None, 'fallback_after_error', None
    elif config_status == 'ready':
        try:
            output, model_name, provider_name, usage, status = _call_model(payload, max_tasks)
        except Exception as exc:  # noqa: BLE001 - provider/JSON failures must preserve data and fall back
            error = _safe_error(exc)
            output, status, model_name = None, 'fallback_after_error', None
    else:
        output, status, model_name = None, 'disabled', None
    if not isinstance(output, dict):
        output = _fallback(payload, observations, assets, facts, max_tasks)
    normalized = normalize_opportunities(output.get('opportunities'),
                                         [o['id'] for o in observations],
                                         [f['id'] for f in facts],
                                         {a['id']: a for a in assets})
    for item in normalized:
        _classify_duplicates(item, assets, topics)
    observation_map = {o['id']: o for o in observations}
    asset_map = {a['id']: a for a in assets}
    fact_map = {f['id']: f for f in facts}
    for item in normalized:
        source_rows = [observation_map[oid] for oid in item['source_observation_ids'] if oid in observation_map]
        channels_seen = {o.get('platform') for o in source_rows if o.get('platform')}
        valid_citations = [e for oid in item['source_observation_ids'] for e in evidence.get(oid, [])
                           if e.get('kind') == 'citation' and e.get('verification_status') == 'verified']
        item['priority'] = ('high' if len(channels_seen) >= 3 and len(item['fact_ids']) >= 2 else
                            'medium' if len(channels_seen) >= 2 or item['action_type'] == 'update_article' else 'low')
        item['priority_basis'] = (f"{len(channels_seen)} 个平台的关联观测；{len(item['fact_ids'])} 条当前已核实事实；"
                                  f"{len(valid_citations)} 条已核验引用。优先级是工作排序，不能解释模型内部原因。")
        item['source_observations'] = [{'id': o['id'], 'question': o.get('question'), 'platform': o.get('platform'),
                                        'collected_at': o.get('collected_at'), 'answer_excerpt': (o.get('answer') or '')[:500]}
                                       for o in source_rows]
        item['supporting_evidence'] = [dict(e) for oid in item['source_observation_ids'] for e in evidence.get(oid, [])]
        item['related_assets'] = [dict(asset_map[aid]) for aid in item['related_asset_ids'] if aid in asset_map]
        item['verified_facts'] = [dict(fact_map[fid]) for fid in item['fact_ids'] if fid in fact_map]
        brief = dict(item['content_brief'])
        brief['writer_guidance'] = payload['writer_guidance']['handoff']
        brief['verified_facts'] = [{'id': f['id'], 'claim': f['claim'], 'source_url': f.get('source_url'),
                                    'source_note': f.get('source_note')} for f in item['verified_facts']]
        brief['supporting_evidence'] = [{'id': e['id'], 'observation_id': e['observation_id'], 'url': e.get('url'),
                                        'title': e.get('title'), 'quote': e.get('quote'),
                                        'verification_status': e.get('verification_status')}
                                       for e in item['supporting_evidence']]
        item['content_brief'] = brief
    normalized.sort(key=lambda item: {'high': 0, 'medium': 1, 'low': 2}[item['priority']])
    normalized = normalized[:max_tasks]
    usage_input = getattr(usage, 'prompt_tokens', None) if usage else None
    usage_output = getattr(usage, 'completion_tokens', None) if usage else None
    if isinstance(usage, dict):
        usage_input = usage.get('prompt_tokens')
        usage_output = usage.get('completion_tokens')
    cost_usd = None
    if usage_input is not None and usage_output is not None and settings is not None:
        in_rate, out_rate = settings.geo_strategy_input_usd_per_1m_tokens, settings.geo_strategy_output_usd_per_1m_tokens
        if in_rate is not None and out_rate is not None:
            cost_usd = (usage_input * in_rate + usage_output * out_rate) / 1_000_000
    run_id = new_id('sr_')
    with store.connect() as conn:
        store.insert('strategy_runs', {
            'id': run_id, 'brand_id': brand_id, 'input_hash': input_hash,
            'prompt_version': PROMPT_VERSION, 'model': model, 'status': status,
            'output': output, 'input_tokens': usage_input, 'output_tokens': usage_output,
            'cost_usd': cost_usd, 'error': error, 'created_at': now(),
        }, conn)
        for item in normalized:
            store.insert('strategy_ideas', {
                **item, 'run_id': run_id, 'brand_id': brand_id, 'created_at': now(),
                'extra': {'provider': provider_name, 'input_hash': input_hash,
                          'cost_status': 'not_reported' if usage else 'not_applicable_or_unavailable'},
            }, conn)
    referenced = {oid for item in normalized for oid in item['source_observation_ids']}
    return {'run_id': run_id, 'ai_status': status, 'model': model_name, 'provider': provider_name,
            'prompt_version': PROMPT_VERSION, 'cached': False, 'error': error,
            'input_tokens': usage_input, 'output_tokens': usage_output, 'cost_usd': cost_usd,
            'index_ready': bool(assets), 'observation_count': len(observations),
            'opportunities': store.list('strategy_ideas', brand_id, run_id=run_id),
            'excluded_observations': [o['id'] for o in observations if o['id'] not in referenced]}


def _safe_error(exc):
    """Avoid persisting provider credentials that may appear in low-level errors."""
    message = re.sub(r'(?i)(sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+)', '[redacted]', str(exc))
    return message[:500]
