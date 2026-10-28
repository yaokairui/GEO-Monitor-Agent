"""Explicit, local-first material parsing and transactional candidate review."""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from urllib.parse import urlparse, urlunparse

from workbench.store import ALIASES, ConflictError, dumps, new_id, now

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_BATCH_BYTES = 25 * 1024 * 1024
MAX_REQUEST_BYTES = 36 * 1024 * 1024
MAX_TEXT_CHARS = 500_000
SUPPORTED = {'.md', '.txt', '.pdf', '.docx'}


def digest(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def safe_path(value):
    value = value.replace('\\', '/')
    path = PurePosixPath(value)
    if not value.strip() or path.is_absolute() or any(p in ('..', '.') for p in value.split('/')) or ':' in value or '\x00' in value:
        raise ValueError('文件路径必须是所选目录内的相对路径')
    return str(path)


def parse_file(path, data):
    suffix = PurePosixPath(path).suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError('不支持该格式；请选择 MD、TXT、PDF 或 DOCX 文件')
    if not data:
        raise ValueError('文件为空')
    if len(data) > MAX_FILE_BYTES:
        raise ValueError('文件超过 10 MB 上限')
    pages = []
    if suffix in {'.md', '.txt'}:
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            raise ValueError('文本不是 UTF-8 编码，请转换后重试') from exc
    elif suffix == '.pdf':
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ValueError('加密 PDF 无法读取，请先提供未加密副本')
        if len(reader.pages) > 500:
            raise ValueError('PDF 超过 500 页上限')
        texts = []
        for number, page in enumerate(reader.pages, 1):
            stream = page.get_contents()
            if stream is not None and len(stream.get_data()) > MAX_FILE_BYTES:
                raise ValueError('PDF 单页解压正文超过 10 MB 上限')
            part = page.extract_text() or ''
            start = sum(t.count('\n') + 1 for t in texts) + 1
            pages.append({'page': number, 'line_start': start, 'line_end': start + part.count('\n')})
            texts.append(part)
            if sum(map(len, texts)) > MAX_TEXT_CHARS:
                raise ValueError('提取正文超过 50 万字符上限')
        text = '\n'.join(texts)
    else:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if len(archive.infolist()) > 2000 or any(item.file_size / max(1, item.compress_size) > 500 for item in archive.infolist()):
                raise ValueError('Word 压缩内容异常，请提供普通文档副本')
            if sum(item.file_size for item in archive.infolist()) > 40 * 1024 * 1024:
                raise ValueError('Word 解压内容超过 40 MB 上限')
        from docx import Document
        document = Document(io.BytesIO(data))
        paragraphs = [p.text for p in document.paragraphs]
        paragraphs.extend(' | '.join(c.text for c in row.cells) for table in document.tables for row in table.rows)
        text = '\n'.join(paragraphs)
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError('提取正文超过 50 万字符上限')
    if not text.strip():
        raise ValueError('未提取到正文；扫描图片 PDF 请提供文字版，本版不支持 OCR')
    return text, {'line_start': 1, 'line_end': len(text.splitlines()), 'pages': pages}


def detail(store, batch_id):
    batch = store.get('material_imports', batch_id)
    if not batch:
        raise ValueError('未找到资料导入批次')
    batch['asset_candidates'] = [store.get('asset_candidates', cid) for cid in batch.get('asset_candidate_ids', [])]
    batch['fact_candidates'] = [store.get('fact_candidates', cid) for cid in batch.get('fact_candidate_ids', [])]
    batch['asset_candidates'] = [c for c in batch['asset_candidates'] if c]
    batch['fact_candidates'] = [c for c in batch['fact_candidates'] if c]
    return batch


def save_batch(store, batch, conn=None):
    values = {k: v for k, v in batch.items() if k not in ('id', 'brand_id', 'source', 'status', 'created_at', 'asset_candidates', 'fact_candidates')}
    if conn is None:
        with store.connect() as transaction:
            save_batch(store, batch, transaction)
    else:
        conn.execute('UPDATE material_imports SET status=?,extra=? WHERE id=?', (batch['status'], dumps(values), batch['id']))


def _new_batch(brand_id, source):
    return {'id': new_id('mi_'), 'brand_id': brand_id, 'source': source, 'status': 'parsed', 'created_at': now(),
            'files': [], 'asset_candidate_ids': [], 'fact_candidate_ids': [], 'errors': [], 'analysis': {'status': 'not_requested'}}


def analysis_segments(source):
    """Expose bounded, selectable passages; never split into automatic calls."""
    text = source['text']
    segments, offset = [], 0
    while offset < len(text):
        end = min(len(text), offset + 10000)
        if end < len(text):
            newline = text.rfind('\n', offset, end)
            if newline > offset:
                end = newline + 1
        part = text[offset:end]
        first = text[:offset].count('\n') + 1
        last = first + part.count('\n')
        location = {'line_start': first, 'line_end': last}
        pages = [p['page'] for p in source.get('location', {}).get('pages', [])
                 if p['line_start'] <= last and p['line_end'] >= first]
        if pages:
            location.update(page_start=min(pages), page_end=max(pages))
        segments.append({'id': f"{source['id']}:part{len(segments) + 1}", 'path': source['path'],
                         'text': part, 'source_hash': digest(part), 'location': location,
                         'status': 'parsed'})
        offset = end
    return segments


def asset_snapshot(asset):
    return digest(json.dumps(asset, ensure_ascii=False, sort_keys=True, default=str)) if asset else None


def _existing_asset(store, brand_id, path, website=False):
    return next((a for a in store.list('assets', brand_id)
                 if (website and a.get('url') and canonical_url(a['url']) == canonical_url(path))
                 or (not website and a.get('source_path') == path)), None)


def _local_facts(store, batch, source, conn):
    from workbench.fact_sources import _factual_claim
    for number, line in enumerate(source['text'].splitlines(), 1):
        claim = _factual_claim(line)
        mentioned = {bid for bid, aliases in ALIASES.items() if any(a.lower() in line.lower() for a in aliases)}
        if claim and (not mentioned or mentioned == {batch['brand_id']}):
            _fact_candidate(store, batch, source, claim, line, number, 'material_rules', conn)


def _fact_candidate(store, batch, document, claim, excerpt, start, source_kind, conn):
    key = digest(document['source_hash'] + '\n' + claim + '\n' + excerpt)
    prior = conn.execute('SELECT id FROM fact_candidates WHERE brand_id=? AND source_hash=?',
                         (batch['brand_id'], key)).fetchone()
    if prior:
        cid = prior['id']
    else:
        end = start + excerpt.count('\n')
        location = dict(document.get('location') or {})
        pages = [p['page'] for p in location.pop('pages', [])
                 if p['line_start'] <= end and p['line_end'] >= start]
        location.update(line_start=start, line_end=end)
        if pages:
            location.update(page_start=min(pages), page_end=max(pages))
        saved = store.insert('fact_candidates', {'brand_id': batch['brand_id'], 'claim': claim,
            'source_path': document['path'], 'source_excerpt': excerpt, 'source_hash': key,
            'line_start': start, 'line_end': start + excerpt.count('\n'), 'source_kind': source_kind,
            'status': 'pending', 'created_at': now(), 'extra': {'import_id': batch['id'],
                'file_hash': document['source_hash'], 'location': location,
                'model': batch.get('analysis', {}).get('model'),
                'prompt_version': batch.get('analysis', {}).get('prompt_version')}}, conn)
        cid = saved['id']
    if cid not in batch['fact_candidate_ids']:
        batch['fact_candidate_ids'].append(cid)


def _candidate(store, batch, source, conn, website=False):
    text, path = source['text'], source['path']
    key = source['source_hash']
    prior = conn.execute('SELECT * FROM asset_candidates WHERE brand_id=? AND source_hash=? AND (source_path=? OR ?=0)',
                         (batch['brand_id'], key, path, int(website))).fetchone()
    existing = _existing_asset(store, batch['brand_id'], path, website)
    if prior:
        if prior['status'] == 'pending':
            existing = existing or _existing_asset(store, batch['brand_id'], prior['source_path'], website)
            extra = json.loads(prior['extra'])
            extra.update(existing_asset_id=existing['id'] if existing else None,
                         previous_body=existing.get('body') if existing else None,
                         existing_snapshot=asset_snapshot(existing))
            conn.execute('UPDATE asset_candidates SET extra=? WHERE id=?', (dumps(extra), prior['id']))
        batch['asset_candidate_ids'].append(prior['id'])
        source['status'] = 'duplicate'
        return
    title = next((line.lstrip('# ').strip() for line in text.splitlines() if line.strip()), PurePosixPath(path).stem)[:300]
    candidate = store.insert('asset_candidates', {'brand_id': batch['brand_id'], 'title': source.get('title') or title,
        'body': text, 'url': source.get('url'), 'kind': 'article', 'status': 'pending',
        'source_path': path, 'source_hash': key, 'source_excerpt': text[:1000], 'created_at': now(),
        'extra': {'import_id': batch['id'], 'location': source['location'], 'existing_asset_id': existing['id'] if existing else None,
                  'previous_body': existing.get('body') if existing else None,
                  'existing_snapshot': asset_snapshot(existing),
                  'classification': source.get('classification', 'article'),
                  'source_kind': 'website' if website else 'local_file', 'publication_status': 'published' if website else 'unknown',
                  'read_at': now(), 'brand_assignment': 'user_selected'}}, conn)
    batch['asset_candidate_ids'].append(candidate['id'])


def import_local(store, brand_id, files):
    store.validate_brand(brand_id)
    if not 1 <= len(files) <= 100:
        raise ValueError('每批请选择 1 至 100 个文件')
    # Reject before decoding/persisting any file if the full request exceeds the batch budget.
    if sum(len(f['content_base64']) for f in files) > (MAX_BATCH_BYTES * 4 // 3 + 400):
        raise ValueError('本批文件超过 25 MB 上限，请分批导入')
    batch = _new_batch(brand_id, 'local')
    total = 0
    seen = set()
    for entry in files:
        source = {'id': new_id('mf_'), 'path': entry['path'], 'status': 'parsed'}
        try:
            path = safe_path(entry['path'])
            if any(part.startswith('.') for part in PurePosixPath(path).parts):
                source.update(path=path, status='skipped', error='已跳过隐藏文件或隐藏目录')
                batch['files'].append(source)
                batch['errors'].append(f'{path}：{source["error"]}')
                continue
            if path in seen:
                raise ValueError('同一批次包含重复路径')
            seen.add(path)
            source['path'] = path
            data = base64.b64decode(entry['content_base64'], validate=True)
            total += len(data)
            if total > MAX_BATCH_BYTES:
                raise ValueError('本批文件超过 25 MB 上限')
            source['text'], source['location'] = parse_file(path, data)
            source['source_hash'] = digest(data)
            source['segments'] = analysis_segments(source)
            source['classification'] = ('material' if re.search(
                r'知识库|资料|资质|说明书|品牌事实|品牌简介|SKILL|AGENTS|brief|README', path, re.IGNORECASE)
                else 'needs_confirmation')
            # A mismatching explicit brand must be reviewed rather than silently assigned.
            mentioned = {bid for bid, aliases in ALIASES.items() if any(a.lower() in source['text'].lower() for a in aliases)}
            if mentioned and brand_id not in mentioned:
                source['status'] = 'needs_brand_confirmation'
                source['error'] = '正文指向其他品牌，请核对所选品牌后重新导入'
        except (ValueError, binascii.Error, zipfile.BadZipFile, OSError, ImportError) as exc:
            source['status'], source['error'] = 'error', str(exc)
        except Exception as exc:  # noqa: BLE001 - third-party document parser boundary, report each failed file
            source['status'], source['error'] = 'error', f'文件解析失败（{type(exc).__name__}），请检查文件是否损坏'
        batch['files'].append(source)
        if source.get('error'):
            batch['errors'].append(f"{source['path']}：{source['error']}")
    with store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        for source in batch['files']:
            if source['status'] == 'parsed':
                _local_facts(store, batch, source, conn)
                if source['classification'] != 'material':
                    _candidate(store, batch, source, conn)
        batch['status'] = 'partial' if batch['errors'] else 'parsed'
        store.insert('material_imports', batch, conn)
    return detail(store, batch['id'])


def canonical_url(value):
    parsed = urlparse(value)
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip('/') or '/', '', parsed.query, ''))


def import_website(store, brand_id, url, scanner=None):
    from workbench.website_seo import analyze_website
    store.validate_brand(brand_id)
    result = (scanner or analyze_website)(url)
    batch = _new_batch(brand_id, 'website')
    scan = store.insert('website_scans', {**result, 'brand_id': brand_id, 'created_at': now()})
    batch['scan_id'], batch['errors'] = scan['id'], result.get('errors', [])
    batch['errors'] += [f"{item['url']}：{item['reason']}" for item in result.get('skipped', [])]
    for page in result.get('pages', []):
        text = page.get('body') or page.get('text') or page.get('body_text') or ''
        if not text.strip():
            batch['errors'].append(f"{page.get('url', url)}：未提取到可导入正文")
            continue
        address = canonical_url(page.get('canonical_normalized') or page.get('canonical') or page['url'])
        if urlparse(address).netloc.lower() != urlparse(result.get('url') or url).netloc.lower():
            address = canonical_url(page['url'])
        batch['files'].append({'id': new_id('mf_'), 'path': address, 'url': address, 'title': page.get('title'),
            'text': text, 'status': 'parsed', 'source_hash': digest((page.get('title') or '') + '\n' + text),
            'location': {'url': page['url']}})
    with store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        for source in batch['files']:
            _candidate(store, batch, source, conn, website=True)
        batch['status'] = 'partial' if batch['errors'] else 'parsed'
        store.insert('material_imports', batch, conn)
    return detail(store, batch['id'])


def review(store, batch_id, asset_ids, fact_ids, decision, confirm_updates=False):
    batch = detail(store, batch_id)
    if not asset_ids and not fact_ids:
        raise ValueError('请至少选择一个候选')
    if not set(asset_ids) <= set(batch.get('asset_candidate_ids', [])) or not set(fact_ids) <= set(batch.get('fact_candidate_ids', [])):
        raise ValueError('候选不属于当前导入批次')
    with store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        for table, ids in [('asset_candidates', asset_ids), ('fact_candidates', fact_ids)]:
            for cid in dict.fromkeys(ids):
                c = store.decode(conn.execute(f'SELECT * FROM {table} WHERE id=?', (cid,)).fetchone())
                if not c or c['brand_id'] != batch['brand_id']:
                    raise ValueError('候选品牌不匹配')
                target_status = 'accepted' if decision == 'accept' else 'rejected'
                if c['status'] == target_status:
                    continue
                if c['status'] != 'pending':
                    raise ConflictError('已审核候选不能更改审核结论')
                if decision == 'reject':
                    conn.execute(f"UPDATE {table} SET status='rejected' WHERE id=?", (cid,))
                    continue
                if table == 'asset_candidates':
                    old = store.decode(conn.execute('SELECT * FROM assets WHERE id=?', (c.get('existing_asset_id'),)).fetchone())
                    if not old:
                        old = _existing_asset(store, batch['brand_id'], c['source_path'], c.get('source_kind') == 'website')
                    meta = {'source_path': c['source_path'], 'source_hash': c['source_hash'], 'source_candidate_id': cid,
                            'source_kind': c.get('source_kind'), 'source_excerpt': c['source_excerpt'], 'location': c.get('location'),
                            'publication_status': c.get('publication_status', 'unknown'), 'read_at': c.get('read_at')}
                    if c.get('source_kind') == 'website':
                        meta['source_ownership'] = 'owned'
                        publications = list(old.get('publications', [])) if old else []
                        record = {'platform': '官网', 'url': c['url'], 'status': 'published', 'verified_at': c.get('read_at')}
                        match = next((i for i, p in enumerate(publications)
                                      if p.get('platform') == '官网' and p.get('url') == c['url']), None)
                        if match is None:
                            publications.append(record)
                        else:
                            publications[match] = {**publications[match], **record}
                        meta['publications'] = publications
                    if old:
                        if not confirm_updates:
                            raise ConflictError('已有资产存在内容变化；请查看原文差异并明确确认更新')
                        if asset_snapshot(old) != c.get('existing_snapshot'):
                            raise ConflictError('资产已被编辑，请重新导入以获取最新差异，当前内容未覆盖')
                        previous_extra = json.loads(conn.execute('SELECT extra FROM assets WHERE id=?', (old['id'],)).fetchone()['extra'])
                        versions = previous_extra.get('import_versions', [])
                        versions.append({'body': old.get('body'), 'title': old['title'], 'updated_at': old['updated_at']})
                        conn.execute('UPDATE assets SET title=?,body=?,url=?,updated_at=?,extra=? WHERE id=?',
                            (c['title'], c['body'], c['url'], now(), dumps({**previous_extra, **meta, 'import_versions': versions}), old['id']))
                        result_id = old['id']
                    else:
                        asset = store.insert('assets', {'brand_id': c['brand_id'], 'title': c['title'], 'body': c['body'], 'url': c['url'],
                            'kind': c['kind'], 'status': 'active' if c.get('source_kind') == 'website' else 'draft',
                            'updated_at': now(), 'extra': meta}, conn)
                        result_id = asset['id']
                    conn.execute("UPDATE asset_candidates SET status='accepted',result_asset_id=? WHERE id=?", (result_id, cid))
                else:
                    fact = store.decode(conn.execute('SELECT * FROM facts WHERE brand_id=? AND claim=?',
                                                     (c['brand_id'], c['claim'])).fetchone())
                    if not fact:
                        fact = store.insert('facts', {'brand_id': c['brand_id'], 'subject': c.get('subject'), 'claim': c['claim'], 'status': 'draft',
                        'source_note': f"本地资料：{c['source_path']}（第 {c['line_start']}-{c['line_end']} 行），待人工核实",
                        'created_at': now(), 'extra': {'source_candidate_id': cid, 'source_path': c['source_path'], 'source_excerpt': c['source_excerpt'],
                            'source_hash': c['source_hash'], 'location': c.get('location')}}, conn)
                    conn.execute("UPDATE fact_candidates SET status='accepted',result_fact_id=?,reviewed_at=? WHERE id=?", (fact['id'], now(), cid))
    return detail(store, batch_id)


def analyze_batch(store, batch_id, confirm=False, source_ids=None, analyzer=None):
    if not confirm:
        raise ValueError('须明确确认将所选文件正文发送给已配置模型')
    batch = detail(store, batch_id)
    selected = source_ids or []
    available = {}
    for file in batch['files']:
        if file.get('text') and file['status'] in ('parsed', 'duplicate'):
            available.update({segment['id']: segment for segment in file.get('segments', [file])})
    if not selected or not set(selected) <= set(available):
        raise ValueError('请选择当前批次中成功解析的资料')
    documents = [available[sid] for sid in dict.fromkeys(selected)]
    fingerprint = digest(dumps([{'path': d['path'], 'source_hash': d['source_hash']} for d in documents]))
    if batch.get('analysis', {}).get('status') == 'completed' and batch['analysis'].get('selection_hash') == fingerprint:
        return batch
    # Cross-process claim prevents a repeated click from paying for concurrent requests.
    with store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        current = store.decode(conn.execute('SELECT * FROM material_imports WHERE id=?', (batch_id,)).fetchone())
        running = current.get('analysis', {})
        if running.get('status') == 'running' and running.get('expires_at', now()) > now():
            raise ConflictError('此批资料正在分析，请稍后查看结果')
        if running.get('status') == 'completed' and running.get('selection_hash') == fingerprint:
            return detail(store, batch_id)
        from workbench.material_analysis import configuration
        timeout = configuration().get('timeout_seconds', 180)
        batch['analysis'] = {'status': 'running', 'selection_hash': fingerprint, 'started_at': now(),
                             'expires_at': (datetime.now(UTC) + timedelta(seconds=timeout + 60)).isoformat()}
        save_batch(store, batch, conn)
    try:
        from workbench.material_analysis import analyze_materials
        result = analyze_materials(documents, batch['brand_id'], analyzer=analyzer)
    except Exception as exc:  # noqa: BLE001 - model boundary; preserve parsed data and report failure
        result = {'status': 'failed', 'facts': [], 'error': f'资料分析失败（{type(exc).__name__}）；本地解析内容已保留'}
    batch['analysis'] = {k: v for k, v in result.items() if k != 'facts'}
    batch['analysis']['selection_hash'] = fingerprint
    facts = result.get('facts', []) if result.get('status') == 'completed' else []
    # Validate the entire result before persisting any candidate.
    validated = []
    for fact in facts:
        document = available.get(fact.get('source_id'))
        excerpt = fact.get('source_excerpt', '')
        if (not document or document['id'] not in selected or not excerpt.strip() or excerpt not in document['text']
                or fact.get('brand_id') != batch['brand_id'] or not fact.get('claim', '').strip()):
            batch['analysis'].update(status='invalid_output', error='模型候选缺少可定位原文或品牌不符，未导入任何事实')
            validated = []
            break
        validated.append((fact, document))
    with store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        for fact, document in validated:
            excerpt = fact['source_excerpt']
            start = document.get('location', {}).get('line_start', 1) + document['text'][:document['text'].index(excerpt)].count('\n')
            _fact_candidate(store, batch, document, fact['claim'], excerpt, start, 'material_ai', conn)
        save_batch(store, batch, conn)
    return detail(store, batch_id)
