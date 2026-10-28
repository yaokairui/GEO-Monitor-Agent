"""Read-only discovery of local brand-fact source passages."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

BRAND_SOURCE_FILES = {
    'hepu': (
        'references/entities/赫璞-hepu.md',
        'briefs/赫璞.brief.md',
        'references/赫璞HEPU品牌及专业版产品知识库V1.0.md',
    ),
    'mediste': (
        'references/entities/美华康辰-mediste.md',
        'briefs/美华康辰.brief.md',
        'references/美华康辰基础知识库与QA.md',
    ),
    'hongdetang': (
        'references/entities/弘德堂.md',
        'briefs/弘德堂.brief.md',
    ),
}
SKILL_ROOT = Path.home() / '.codex' / 'skills' / 'geo-article-writer'
KNOWLEDGE_ROOT = Path.home() / 'knowledge_base' / 'MEDISTE'
PRIVATE_NAME = re.compile(r'(^|[._-])(env|secret|credential|token|password|api.?key)([._-]|$)', re.IGNORECASE)
PRIVATE_TEXT = re.compile(r'(?i)(api[_ -]?key|secret|password|authorization)\s*[:=]')
FACT_LABEL = re.compile(r'【(?:已确认|正式快照|已核验)】')
FACT_FIELD = re.compile(r'^(?:企业名称|企业中文名|法定名称|注册主体|品牌名称|品牌中文名|品牌英文名|简称|品牌属性|成立时间|办公地|注册地址|产品名称|产品形式|规格|产品规格|许可证号|生产许可证号|备案号|统一社会信用代码|官网域名)[：:]')
UNVERIFIED_TEXT = re.compile(r'待核|待确认|待补充|需核验|待验证|以.+?为准|写作前|发布前|不得|必须|不能|不要|不应')
SKIP_SECTION = re.compile(r'待核实|待确认|待补充|内容缺口|当前最高优先级|历史日志|选题库|周计划|写作规则|合规红线|发布策略|交付检查|审查记录|发布记录|发布计划')
FACT_CUE = re.compile(r'是|为|位于|成立|注册|产品|品牌|拥有|主营|经营|服务|生产|研发|规格|主体|资质|包括|提供|总部|许可|出品|负责|覆盖|型号|包装|版本')


def _default_files(brand_id: str) -> list[Path]:
    if brand_id not in BRAND_SOURCE_FILES:
        raise ValueError('未知品牌')
    files = [SKILL_ROOT / relative for relative in BRAND_SOURCE_FILES[brand_id]]
    if brand_id == 'hepu':
        files.append(KNOWLEDGE_ROOT / '赫璞' / '赫璞HEPU品牌及专业版产品知识库V1.0.md')
    elif brand_id == 'mediste':
        files.append(KNOWLEDGE_ROOT / '美华康辰_MEDISTE_AI知识库_内部完整版_V2.1.md')
    else:
        # Historical articles and release logs are content assets, not canonical facts.
        canonical = SKILL_ROOT / 'references' / '弘德堂项目知识库' / '_canonical'
        files.extend((canonical / '_reports').glob('*.md'))
        for category in ('instructions', 'regulatory'):
            files.extend((canonical / category).glob('FACT-V1-*.yaml'))
    return files


def _clean_markdown(value: str) -> str:
    value = re.sub(r'!?(\[([^]]+)\])\([^)]*\)', r'\2', value)
    value = re.sub(r'[`*_>#]', '', value)
    value = re.sub(r'\s+', ' ', value).strip(' -\t')
    return value


def _passages(path: Path, text: str):
    subject = path.stem
    section = ''
    block, block_start = [], 1
    fenced = False
    for number, line in enumerate(text.splitlines() + [''], 1):
        if line.strip().startswith('```'):
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = re.match(r'^#{1,3}\s+(.+?)\s*#*$', line)
        if heading:
            section = _clean_markdown(heading.group(1))
            if line.startswith('# '):
                subject = section[:120]
            continue
        if not line.strip():
            if block:
                yield subject, section, block_start, number - 1, '\n'.join(block)
                block = []
            block_start = number + 1
            continue
        if not block:
            block_start = number
        block.append(line.rstrip())


def _factual_claim(raw_line: str) -> str | None:
    line = raw_line.strip()
    if not line or line.startswith('```') or PRIVATE_TEXT.search(line):
        return None
    cells = [_clean_markdown(cell) for cell in line.strip('|').split('|')] if '|' in line else []
    if len(cells) >= 2:
        field, value = cells[0], '；'.join(cells[1:])
        marked = bool(FACT_LABEL.search(value))
        value = FACT_LABEL.sub('', value).strip()
        if marked and field and value:
            claim = f'{field}：{value}'
        else:
            return None
    else:
        cleaned = _clean_markdown(line)
        marked = bool(FACT_LABEL.search(cleaned))
        cleaned = FACT_LABEL.sub('', cleaned).strip()
        if not marked and UNVERIFIED_TEXT.search(cleaned):
            return None
        if marked or FACT_FIELD.match(cleaned):
            claim = cleaned
        else:
            return None
    minimum_length = 6 if FACT_FIELD.match(claim) else 12
    if len(claim) < minimum_length or len(claim) > 1500 or not FACT_CUE.search(claim):
        return None
    return claim


def scan_fact_source_candidates(brand_id: str, source_paths=None) -> dict:
    """Return fact-shaped excerpts for human review; never writes or verifies facts."""
    if brand_id not in BRAND_SOURCE_FILES:
        raise ValueError('未知品牌')
    paths = list(source_paths) if source_paths is not None else _default_files(brand_id)
    candidates, errors, seen = [], [], set()
    allowed_roots = [Path(p).expanduser().resolve() for p in (source_paths or []) if Path(p).expanduser().exists() and Path(p).expanduser().is_dir()]
    for selected in paths:
        path = Path(selected).expanduser()
        try:
            if path.is_dir():
                found = sorted([*path.rglob('*.md'), *path.rglob('*.yaml')])
            else:
                found = [path]
            for candidate_path in found:
                suffix = candidate_path.suffix.lower()
                if candidate_path.name.startswith('.') or PRIVATE_NAME.search(candidate_path.name) or suffix not in ('.md', '.yaml'):
                    continue
                resolved = candidate_path.resolve(strict=True)
                if allowed_roots and not any(resolved.is_relative_to(root) for root in allowed_roots):
                    errors.append(f'跳过越界路径：{candidate_path}')
                    continue
                if resolved.stat().st_size > 2_000_000:
                    errors.append(f'跳过超大文件（超过 2 MB）：{candidate_path}')
                    continue
                text = resolved.read_text(encoding='utf-8')
                if suffix == '.yaml':
                    if '_canonical' not in resolved.parts or 'FACT-V1-' not in resolved.name:
                        continue
                    try:
                        record = json.loads(text)
                    except json.JSONDecodeError as exc:
                        errors.append(f'结构化事实文件不是受支持的 JSON-compatible YAML：{resolved} ({exc})')
                        continue
                    value = str(record.get('value') or '').strip() if isinstance(record, dict) else ''
                    field = str(record.get('field') or '').strip() if isinstance(record, dict) else ''
                    entity = str(record.get('entity_key') or '').strip() if isinstance(record, dict) else ''
                    if not value or not field:
                        continue
                    claim = f'{field}：{value}'
                    excerpt_hash = hashlib.sha256(claim.encode('utf-8')).hexdigest()
                    identity = f'{brand_id}\0{resolved}\0{excerpt_hash}'
                    if identity in seen:
                        continue
                    seen.add(identity)
                    candidates.append({
                        'id': 'fc_' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:24],
                        'brand_id': brand_id, 'subject': entity[:120] or resolved.stem,
                        'claim': claim, 'source_path': str(resolved), 'source_excerpt': text[:2000],
                        'source_hash': excerpt_hash, 'line_start': 1, 'line_end': len(text.splitlines()),
                        'source_kind': 'canonical_fact_record',
                    })
                    continue
                for subject, section, start, _end, raw in _passages(resolved, text):
                    if SKIP_SECTION.search(section):
                        continue
                    for offset, raw_line in enumerate(raw.splitlines()):
                        claim = _factual_claim(raw_line)
                        if not claim:
                            continue
                        excerpt_hash = hashlib.sha256(claim.encode('utf-8')).hexdigest()
                        identity = f'{brand_id}\0{resolved}\0{excerpt_hash}'
                        if identity in seen:
                            continue
                        seen.add(identity)
                        candidates.append({
                            'id': 'fc_' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:24],
                            'brand_id': brand_id, 'subject': subject[:120], 'claim': claim,
                            'source_path': str(resolved), 'source_excerpt': raw_line.strip()[:2000],
                            'source_hash': excerpt_hash, 'line_start': start + offset, 'line_end': start + offset,
                            'source_kind': 'skill' if SKILL_ROOT in resolved.parents else 'knowledge_base',
                        })
        except (OSError, UnicodeError) as exc:
            errors.append(f'无法读取资料文件 {path}: {exc}')
    candidates.sort(key=lambda row: (row['source_path'], row['line_start']))
    return {'candidates': candidates, 'errors': errors}
