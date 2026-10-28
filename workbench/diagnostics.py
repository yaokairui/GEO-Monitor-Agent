"""Deterministic, auditable rules: observations are facts; causes remain hypotheses."""
from __future__ import annotations

import sqlite3
from datetime import date

from workbench.store import ALIASES, dumps, fact_is_current, now


def run_diagnostics(store, brand_id=None, include_mock=False):
    created = 0
    for obs in store.list('observations', brand_id, include_mock=include_mock):
        if obs['is_mock'] != include_mock:
            continue
        if obs['status'] not in ('completed', 'success') or not obs.get('answer'):
            continue
        bid = obs['brand_id']
        question = (obs.get('question') or '').lower()
        answer = obs['answer']
        citations = store.list('evidence', bid, observation_id=obs['id'])
        assets = store.list('assets', bid)
        facts = {f['id']: f for f in store.list('facts', bid) if fact_is_current(f)}
        base = [{'type': 'answer', 'observation_id': obs['id'], 'quote': answer[:1200]}]
        matched = set()

        def emit(kind, title, observation, hypothesis, action, acceptance, evidence=None, priority='medium', unknowns=None, *, matched=matched, bid=bid, obs=obs, base=base):
            nonlocal created
            matched.add(kind)
            existing = next((d for d in store.list('diagnoses', bid, include_mock=True, observation_id=obs['id']) if d['kind'] == kind), None)
            if existing:
                with store.connect() as conn:
                    conn.execute('UPDATE diagnoses SET observation=?,evidence=?,hypothesis=?,unknowns=?,suggested_action=?,acceptance=?,status=? WHERE id=?',
                        (observation, dumps(evidence or base), hypothesis, dumps(unknowns or ['模型内部选择原因未知；需核验来源并在相同条件下复测']), action, acceptance,
                         'open' if existing['status'] == 'superseded' else existing['status'], existing['id']))
                return
            try:
                store.insert('diagnoses', {'brand_id': bid, 'observation_id': obs['id'],
                    'kind': kind, 'title': title, 'observation': observation,
                    'evidence': evidence or base, 'hypothesis': hypothesis,
                    'unknowns': unknowns or ['模型内部选择原因未知；需核验来源并在相同条件下复测'],
                    'suggested_action': action, 'acceptance': acceptance,
                    'priority': priority, 'is_mock': obs['is_mock'], 'created_at': now()})
                created += 1
            except sqlite3.IntegrityError as exc:
                if 'UNIQUE constraint failed' not in str(exc):
                    raise

        if obs.get('entity_qc') in ('误判为代工厂/OEM', '英文拼写错误HERBS'):
            emit('brand_recognition', '品牌认知待核验', f"实体质检标记：{obs['entity_qc']}",
                 '回答可能存在实体关系或名称混淆，质检关键词本身不足以认定事实错误', 'verify_credentials',
                 '人工逐句比对已核验的主体关系资料，保存结论并复测', priority='high')
        mentioned = any(a in answer.lower() for a in ALIASES[bid])
        branded = any(a in question for a in ALIASES[bid])
        if not branded and not mentioned:
            emit('unbranded_absence', '非品牌问题中未出现品牌', '此回答没有出现本品牌名称',
                 '单次缺席只表明本次未被提及，不能推导内容不足或推荐机制', 'continue_observing',
                 '积累同问题、同平台、同通道样本后比较自然发现率及有效样本数')
        category_terms = obs.get('category_terms')
        if category_terms and not any(str(term).lower() in answer.lower() for term in category_terms):
            emit('category_gap', '回答未覆盖指定品类', f'已记录的问题品类词未出现在回答：{category_terms}',
                 '回答与已标注问题意图可能存在偏差，需先复核品类标注', 'optimize_faq',
                 '核验问题品类标注与事实资料；同条件复测检查是否覆盖该品类')
        if obs.get('missing_product_fields'):
            emit('product_incomplete', '产品信息字段待补全', f"记录中标注缺失字段：{obs['missing_product_fields']}",
                 '当前回答缺少已标注字段，尚不确定官网资料是否缺少这些信息', 'improve_product',
                 '先核实字段确属该产品，再对照官网及已验证规格补全并复测')
        conflicts = [c for c in obs.get('fact_conflicts', []) if isinstance(c, dict) and c.get('fact_id') in facts]
        if conflicts:
            proof = base + [{'type': 'verified_fact', 'fact_id': c['fact_id'], 'claim': facts[c['fact_id']]['claim'],
                             'reported_claim': c.get('claim')} for c in conflicts]
            emit('fact_conflict', '回答与核验事实存在冲突标记', '回答被标注与本品牌已核验事实不一致',
                 '冲突可能来自资料版本或主体混淆，应由人工核验标记', 'verify_credentials',
                 '确认事实有效期、原始凭证及冲突句；保留逐条核验结论', proof, 'high')
        bodies = {}
        for asset in assets:
            body = ''.join((asset.get('body') or '').split())
            if body:
                bodies.setdefault(body, []).append(asset)
        duplicates = [group for group in bodies.values() if len(group) > 1]
        if duplicates:
            emit('duplicate_content', '内容索引存在完全重复正文', '多个本品牌内容资产的去空白正文完全相同',
                 '可能是重复登记或重复发布，尚不能判断是否影响平台回答', 'update_article',
                 '人工核对资产链接与版本；合并索引或确定唯一维护版本',
                 [{'type': 'asset', 'asset_id': a['id'], 'title': a['title']} for group in duplicates for a in group])
        stale = [a for a in assets if a.get('review_due') and a['review_due'][:10] < date.today().isoformat()]
        if stale:
            emit('stale_content', '已有资料超过复核期限', '内容索引中存在已超过显式复核日期的资料',
                 '资料需要复核，超过期限不等于其中事实已经错误', 'update_article',
                 '核验原始事实与凭证，记录更新版本或确认继续有效',
                 [{'type': 'asset', 'asset_id': a['id'], 'review_due': a['review_due']} for a in stale])
        bad_sources = [s for s in citations if s['verification_status'] in ('invalid', 'contradicted', 'broken')]
        if bad_sources:
            emit('source_error', '来源存在核验失败记录', '回答关联来源被明确标记为失效或不支持主张',
                 '可能存在引用错误或来源失效；来源域名权威性不能证明主张', 'supplement_sources',
                 '逐条核验URL、引用片段与主张支持关系，保存有效凭证并复测', bad_sources, 'high')
        if branded and not mentioned:
            emit('brand_omission', '品牌问题的回答未出现品牌名称', '问题包含本品牌名称，但回答文本中未发现该品牌别名',
                 '该观测只确认本次回答未提及品牌，尚不能说明原因或稳定性', 'continue_observing',
                 '相同问题、平台与通道重复采样；比较品牌提及情况并人工复核问题意图',
                 base, unknowns=['模型内部选择原因未知', '单次未提及不能证明内容缺口或资料不足'])
        with store.connect() as conn:
            prior = conn.execute('SELECT id,kind FROM diagnoses WHERE observation_id=?', (obs['id'],)).fetchall()
            for item in prior:
                if item['kind'] not in matched:
                    conn.execute("UPDATE diagnoses SET status='superseded' WHERE id=?", (item['id'],))
    return {'created': created}
