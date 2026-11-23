"""Traceable local import. Unknown fields remain raw; malformed rows are quarantined."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime

from core.cellvalue import (
    cell_bool,
    cell_number,
    cell_text,
    cell_text_list,
)
from workbench.migrations.environment import (
    import_identity_problems,
    import_is_mock,
    read_marker,
)
from workbench.store import ALIASES, dumps, now


def local_id(source, table, external_id):
    return 'imp_' + hashlib.sha256(f'{source}:{table}:{external_id}'.encode()).hexdigest()[:32]


def relation(value):
    if isinstance(value, list):
        return relation(value[0]) if value else None
    if isinstance(value, dict):
        return relation(value.get('record_ids') or value.get('record_id') or value.get('id') or value.get('text'))
    return str(value) if value is not None else None


def normalize_brand(value):
    text = cell_text(value).lower().replace(' ', '')
    for brand, aliases in ALIASES.items():
        if text == brand or text in {a.lower().replace(' ', '') for a in aliases} or (brand == 'hepu' and text == '赫璞hepu'):
            return brand
    raise ValueError('历史行缺少可唯一识别的品牌')


def timestamp(value):
    value = cell_text(value) if isinstance(value, (list, dict)) else value
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if value is None or value == '':
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > 10**11 else value
        return datetime.fromtimestamp(seconds, UTC).isoformat()
    return cell_text(value) or None


def _identifier(value):
    value = relation(value)
    return (cell_text(value) or None) if value is not None else None


def resolve_parent(store, source, table, ref):
    direct = store.get(table, local_id(source, table, ref))
    if direct:
        return direct
    matches = [r for r in store.list(table, include_mock=True, source=source) if r.get('code') == ref]
    if len(matches) > 1:
        raise ValueError('历史业务编号不唯一，无法安全关联')
    return matches[0] if matches else None


def _target_mode(store):
    """Prove the target database's own identity; never trust a caller flag.

    A CLI ``--demo`` switch is not evidence: the file itself decides which
    environment it belongs to. Reading the marker here also protects direct
    ``import_records`` callers that bypass the CLI entirely.
    """
    with store.read_connection() as conn:
        mode, problems = read_marker(conn)
    if mode is None or problems:
        raise ValueError(
            '数据库没有可用的工作空间标记，不能导入：'
            + '; '.join(str(problem['detail']) for problem in problems)
        )
    return mode


def import_records(store, source, records):
    if source not in ('feishu_v1', 'feishu_v2', 'wecom', 'geo_article_writer', 'geo_writer_distribution', 'local_content_archive'):
        raise ValueError('不支持的历史数据来源')
    if not isinstance(records, dict):
        raise TypeError('records 必须是对象')
    # Environment identity is a property of the *whole payload*, proven before
    # the first business write. Preflight only covers rows already in the DB;
    # judging rows one by one would let a valid row be written before a later
    # mock row is discovered.
    mode = _target_mode(store)
    problems = import_identity_problems(records, mode)
    if problems:
        raise ValueError(
            '导入记录与目标工作空间身份冲突：'
            + '; '.join(str(problem['detail']) for problem in problems)
        )
    result = {'created': 0, 'updated': 0, 'quarantined': 0, 'errors': []}
    for table, record_type in (('questions', 'questions'), ('observations', 'observations'), ('evidence', 'sources'),
                               ('assets', 'assets'), ('assets', 'publications')):
        rows = records.get(record_type, [])
        if not isinstance(rows, list):
            raise TypeError(f'{record_type} 必须是数组')
        for index, raw in enumerate(rows):
            external_id = None
            try:
                if not isinstance(raw, dict):
                    raise TypeError('历史行必须是对象')
                external_id = str(raw.get('record_id') or raw.get('id') or '')
                if not external_id:
                    raise ValueError('历史行缺少稳定 record_id，不能安全去重')
                fields = raw.get('fields', raw.get('values', raw))
                if not isinstance(fields, dict):
                    raise TypeError('fields 必须是对象')
                def value(*keys, _fields=fields):
                    return next((_fields[k] for k in keys if k in _fields), None)
                rid = local_id(source, table, external_id)
                common = {'id': rid, 'source': source, 'external_id': external_id, 'raw_record': raw,
                          'code': cell_text(value('code', '问题编号', '词库编号', '监测编号', '明细编号', '内容编号')) or None}
                if table == 'questions':
                    bid = normalize_brand(value('brand_id', '品牌标识'))
                    prompt = cell_text(value('prompt', '用户问题', '评测Prompt'))
                    if not prompt:
                        raise ValueError('历史问题缺少正文')
                    obj = {**common, 'brand_id': bid, 'prompt': prompt, 'scene': cell_text(value('scene', '适用场景')) or None,
                           'platforms': cell_text_list(value('platforms', '目标测试平台')),
                           'enabled': cell_bool(value('enabled', '启用状态')) if value('enabled', '启用状态') is not None else True,
                           'deep_mode': cell_bool(value('deep_mode', '开启深度思考')), 'web_search': cell_bool(value('web_search', '开启联网搜索')),
                           'is_mock': import_is_mock(fields)}
                    if source == 'geo_article_writer':
                        obj.update({
                            'question_kind': cell_text(value('question_kind', '类型')) or 'historical_topic',
                            'topic_id': cell_text(value('topic_id', '选题编号')) or None,
                            'topic_status': cell_text(value('topic_status', '选题状态')) or None,
                            'source_type': cell_text(value('source_type', '来源类型')) or None,
                            'fact_gate': cell_text(value('fact_gate', '事实门槛')) or None,
                            'intent': cell_text(value('intent', '搜索意图')) or None,
                            'topic_priority': cell_text(value('topic_priority', '优先级')) or None,
                            'demand_confidence': cell_text(value('demand_confidence', '需求信心')) or None,
                            'content_job': cell_text(value('content_job', '内容任务')) or None,
                            'publisher_mode': cell_text(value('publisher_mode', '身份')) or None,
                            'audience': cell_text(value('audience', '受众')) or None,
                            'fact_anchor': cell_text(value('fact_anchor', '事实锚点与差异化')) or None,
                            'missing_materials': cell_text(value('missing_materials', '缺口或门槛')) or None,
                        })
                elif record_type == 'publications':
                    ref = relation(value('asset_id', '内容', '关联内容'))
                    parent_id = local_id(source, 'assets', ref) if ref else None
                    parent = store.get('assets', parent_id) if parent_id else None
                    if not parent and ref:
                        parent = next((item for item in store.list('assets', include_mock=True)
                                       if item.get('source') == source and item.get('external_id') == ref), None)
                    if not parent:
                        raise ValueError('发布记录未关联已导入的内容资产')
                    publication = {
                        'id': external_id,
                        'platform': cell_text(value('platform', '发布平台')) or '未知',
                        'url': cell_text(value('published_url', '发布链接')) or None,
                        'published_at': timestamp(value('published_at', '发布时间')),
                        'status': cell_text(value('publication_status', '发布状态')) or '未知',
                        'version_note': cell_text(value('version_note', '版本/备注')) or None,
                    }
                    publications = list(parent.get('publications') or [])
                    prior = next((p for p in publications if p.get('id') == external_id), None)
                    if prior == publication:
                        continue
                    if prior:
                        versions = list(parent.get('publication_import_versions') or [])
                        versions.append({'record_id': external_id, 'imported_at': now(), 'snapshot': prior})
                        parent['publication_import_versions'] = versions
                        publications[publications.index(prior)] = publication
                        result['updated'] += 1
                    else:
                        publications.append(publication)
                        result['created'] += 1
                    parent['publications'] = publications
                    with store.connect() as conn:
                        row = conn.execute('SELECT extra FROM assets WHERE id=?', (parent['id'],)).fetchone()
                        extra = json.loads(row['extra']) if row else {}
                        extra['publications'] = publications
                        if parent.get('publication_import_versions'):
                            extra['publication_import_versions'] = parent['publication_import_versions']
                        conn.execute('UPDATE assets SET extra=? WHERE id=?', (dumps(extra), parent['id']))
                    continue
                elif table == 'observations':
                    raw_question_ref = relation(value('question_id', '关联词库', '用户问题'))
                    ref = raw_question_ref
                    parent = resolve_parent(store, source, 'questions', ref) if ref else None
                    lineage = {
                        key: _identifier(value(key))
                        for key in ('batch_id', 'job_id', 'slot_id')
                    }
                    if not lineage['job_id'] and (lineage['batch_id'] or lineage['slot_id']):
                        raise ValueError('batch_id 或 slot_id 必须与 job_id 一起提供')
                    job = store.get('jobs', lineage['job_id']) if lineage['job_id'] else None
                    if lineage['job_id'] and not job:
                        raise ValueError('原始 job_id 不存在')
                    brand = value('brand_id', '品牌标识')
                    bid = normalize_brand(brand) if brand else (
                        job['brand_id'] if job else parent['brand_id'] if parent else None
                    )
                    store.validate_brand(bid)
                    if parent and parent['brand_id'] != bid:
                        raise ValueError('历史观测与关联问题品牌不一致')
                    raw_question_version = cell_text(value('question_version')) or None
                    raw_platform = cell_text(value('platform', '测试平台', 'AI平台')) or None
                    if job:
                        if job['brand_id'] != bid:
                            raise ValueError('历史观测与原始 job 品牌不一致')
                        if raw_question_ref and not parent and raw_question_ref != job['question_id']:
                            raise ValueError('历史问题关联无法通过原始 job 验证')
                        if parent and parent['id'] != job['question_id']:
                            raise ValueError('历史观测的问题关联与原始 job 不一致')
                        if (raw_question_version is not None
                                and raw_question_version != str(job['question_version'])):
                            raise ValueError('历史问题版本与原始 job 不一致')
                        if raw_platform is not None and raw_platform != job['platform']:
                            raise ValueError('历史平台与原始 job 不一致')
                        if (lineage['batch_id'] is not None
                                and lineage['batch_id'] != job['batch_id']):
                            raise ValueError('历史 batch_id 与原始 job 不一致')
                        question_id = job['question_id']
                        question_version = job['question_version']
                        platform = job['platform']
                        batch_id = job['batch_id']
                        job_id = job['id']
                    else:
                        question_id = parent['id'] if parent else None
                        # A current question version cannot prove the version used by a legacy observation.
                        question_version = raw_question_version
                        platform = raw_platform
                        batch_id = None
                        job_id = None
                    obj = {**common, 'brand_id': bid, 'question_id': parent['id'] if parent else None,
                           'question_version': question_version,
                           'question': cell_text(value('question', '问题正文')) or (
                               job['question'] if job else parent['prompt'] if parent else None
                           ),
                           'platform': platform,
                           'answer': cell_text(value('answer', 'AI回答内容')) or None,
                           'status': cell_text(value('status', '采集状态')) or 'unknown',
                           'channel': cell_text(value('channel', '采集通道')) or None,
                           'score': cell_number(value('score', '评估得分')),
                           'exposure': cell_text(value('exposure', '品牌露出状态')) or None,
                           'entity_qc': cell_text(value('entity_qc', '实体认知质检')) or None,
                           'collected_at': timestamp(value('collected_at', '评估时间', '监测时间')),
                           'sync_status': cell_text(value('sync_status', '写入状态')) or 'unknown',
                           'batch_id': batch_id, 'job_id': job_id,
                           'is_mock': import_is_mock(fields), 'created_at': now()}
                    obj['question_id'] = question_id
                    for field in ('effective_config_fingerprint', 'actual_alias_version',
                                  'actual_release_version'):
                        raw_identity = value(field)
                        if raw_identity is not None:
                            obj[field] = cell_text(raw_identity) or None
                elif table == 'assets':
                    bid = normalize_brand(value('brand_id', '品牌标识'))
                    kind_value = cell_text(value('kind', '内容类型'))
                    kind = {'文章': 'article', '问答': 'faq', '视频': 'video', '商品页': 'product',
                            '产品页': 'product', '产品': 'product', '常见问答': 'faq'}.get(kind_value, kind_value)
                    if kind not in ('article', 'product', 'faq', 'video'):
                        kind = 'article'
                    status_value = cell_text(value('status', '内容状态'))
                    status = {'已发布': 'active', '下线': 'archived', '草稿': 'draft', '待发布': 'draft'}.get(status_value, status_value)
                    if status not in ('active', 'draft', 'archived'):
                        status = 'active'
                    body = cell_text(value('body', '内容正文/摘要', '正文', '摘要')) or None
                    obj = {**common, 'brand_id': bid,
                           'title': cell_text(value('title', '内容标题')),
                           'url': cell_text(value('url', '内容链接')) or None,
                           'body': body, 'kind': kind, 'status': status,
                           'updated_at': timestamp(value('updated_at', '更新时间')) or now(),
                           'topic': cell_text(value('topic', '主题')) or None,
                           'user_questions': cell_text_list(value('user_questions', '目标用户问题')),
                           'key_information': cell_text_list(value('key_information', '核心信息')),
                           'content_version': cell_text(value('content_version', '内容版本')) or None,
                           'version_group': cell_text(value('version_group', '版本组')) or None,
                           'geo_citable': cell_bool(value('geo_citable', 'GEO可引用')) if value('geo_citable', 'GEO可引用') is not None else None,
                           'reviewed_fact_ids': cell_text_list(value('reviewed_fact_ids', '已核实资料ID'))}
                    if not obj['title']:
                        raise ValueError('内容资产缺少标题')
                else:
                    ref = relation(value('observation_id', '来源评估', 'AI GEO监测', '关联监测记录'))
                    parent = resolve_parent(store, source, 'observations', ref) if ref else None
                    if not parent:
                        raise ValueError('信源未关联已导入的观测')
                    brand = value('brand_id', '品牌标识')
                    if brand and normalize_brand(brand) != parent['brand_id']:
                        raise ValueError('历史信源与观测品牌不一致')
                    obj = {**common, 'brand_id': parent['brand_id'], 'observation_id': parent['id'],
                           'url': cell_text(value('url', '信源链接')) or None,
                           'title': cell_text(value('title', '信源标题')) or None,
                           'quote': cell_text(value('quote', '引用内容')) or None,
                           'kind': 'unknown', 'verification_status': 'unverified',
                           'reported_kind': cell_text(value('kind', '证据类型')) or None,
                           'reported_verification_status': cell_text(value('verification_status')) or None}
                old = store.get(table, rid)
                if old and old['brand_id'] != obj['brand_id']:
                    raise ValueError('历史记录修改品牌须人工核对，不允许覆盖原主体')
                if table == 'observations' and old:
                    if old.get('job_id'):
                        if lineage['job_id'] and lineage['job_id'] != old['job_id']:
                            raise ValueError('历史记录修订不能改变原始 job lineage')
                        if lineage['batch_id'] and lineage['batch_id'] != old.get('batch_id'):
                            raise ValueError('历史记录修订不能改变原始 batch lineage')
                        job = store.get('jobs', old['job_id'])
                        if not job:
                            raise ValueError('原始 job lineage 已不存在')
                        lineage = {
                            'batch_id': old.get('batch_id') or job['batch_id'],
                            'job_id': old['job_id'],
                            'slot_id': lineage['slot_id'],
                        }
                        obj.update({
                            'batch_id': lineage['batch_id'], 'job_id': lineage['job_id'],
                            'question_id': job['question_id'],
                            'question_version': job['question_version'],
                            'platform': job['platform'],
                        })
                    elif old.get('batch_id'):
                        if lineage['job_id'] and lineage['batch_id'] != old['batch_id']:
                            raise ValueError('历史记录修订不能改变原始 batch lineage')
                        if old.get('raw_record') != raw:
                            raise ValueError('只有 batch_id 的历史 lineage 不完整，不能修订其归属')
                    elif (lineage['job_id'] and old.get('raw_record') != raw):
                        raise ValueError('历史记录修订不能新增原始 job lineage')
                if table == 'questions':
                    saved = store.upsert_question(obj)
                    if not old:
                        result['created'] += 1
                    elif saved['version'] != old['version']:
                        result['updated'] += 1
                elif not old:
                    if table == 'observations':
                        if lineage['job_id']:
                            with store.connect() as conn:
                                saved = store.insert(table, obj, conn)
                                store.link_discovery_observation(
                                    conn, lineage['job_id'], saved['id'],
                                    batch_id=lineage['batch_id'], slot_id=lineage['slot_id'],
                                )
                        else:
                            store.save_observation(obj)
                    else:
                        store.insert(table, obj)
                    result['created'] += 1
                elif table == 'observations' and old.get('raw_record') == raw and lineage['job_id']:
                    previous_lineage = (old.get('batch_id'), old.get('job_id'))
                    with store.connect() as conn:
                        updates = {
                            key: obj[key] for key in (
                                'batch_id', 'job_id', 'question_id', 'question_version', 'platform'
                            )
                        }
                        columns = {r['name'] for r in conn.execute('PRAGMA table_info(observations)')}
                        extra = {k: v for k, v in old.items() if k not in columns}
                        extra.update({k: v for k, v in obj.items() if k not in columns})
                        updates['extra'] = dumps(extra)
                        conn.execute(
                            'UPDATE observations SET '
                            + ','.join(f'{key}=?' for key in updates)
                            + ' WHERE id=?',
                            [*updates.values(), rid],
                        )
                        store.link_discovery_observation(
                            conn, lineage['job_id'], rid,
                            batch_id=lineage['batch_id'], slot_id=lineage['slot_id'],
                        )
                    if previous_lineage != (lineage['batch_id'], lineage['job_id']):
                        result['updated'] += 1
                elif old.get('raw_record') != raw:
                    # Preserve original local identity and apply only this source's revised row.
                    with store.connect() as conn:
                        cols = {r['name'] for r in conn.execute(f'PRAGMA table_info({table})')}
                        extra = {k: v for k, v in old.items() if k not in cols}
                        extra.update({k: v for k, v in obj.items() if k not in cols})
                        versions = list(old.get('import_versions', []))
                        versions.append({'version': len(versions) + 1, 'imported_at': now(),
                                         'snapshot': {k: v for k, v in old.items() if k != 'import_versions'}})
                        extra['import_versions'] = versions
                        values = {k: v for k, v in obj.items() if k in cols and k not in ('id', 'created_at')}
                        values['extra'] = dumps(extra)
                        conn.execute(f'UPDATE {table} SET ' + ','.join(f'{k}=?' for k in values) + ' WHERE id=?', [*values.values(), rid])
                        if table == 'observations':
                            if lineage['job_id']:
                                store.link_discovery_observation(
                                    conn, lineage['job_id'], rid,
                                    batch_id=lineage['batch_id'], slot_id=lineage['slot_id'],
                                )
                            store.invalidate_observation_tasks(conn, [rid], '历史原始回答已修订，须重新核验并审核')
                        elif table == 'evidence':
                            store.invalidate_observation_tasks(conn, [old['observation_id'], obj['observation_id']], '历史引用来源已修订，须重新核验并审核')
                        else:
                            store.invalidate_tasks(conn, lambda task, asset_id=rid: asset_id in task.get('related_asset_ids', []),
                                                   '历史内容资产已修订，须重新审核内容方案')
                    result['updated'] += 1
            except (ValueError, TypeError, sqlite3.IntegrityError, OverflowError, OSError) as exc:
                result['quarantined'] += 1
                error = f'{record_type}[{index}] {exc}'
                result['errors'].append(error)
                quarantine_key = external_id or hashlib.sha256(dumps(raw).encode()).hexdigest()
                with store.connect() as conn:
                    conn.execute('INSERT INTO import_quarantine(id,source,record_type,external_id,payload,error,created_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(source,record_type,external_id) DO UPDATE SET payload=excluded.payload,error=excluded.error',
                                 (local_id(source, 'quarantine:' + record_type, quarantine_key), source, record_type, quarantine_key, dumps(raw), error, now()))
    return result
