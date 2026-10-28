"""Small, versioned excerpts from the installed geo-article-writer Skill."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

GUIDANCE_VERSION = 'geo-article-writer-local-skill-v1'
BRAND_FILES = {
    'hepu': ('赫璞-hepu.md', '赫璞.brief.md'),
    'hongdetang': ('弘德堂.md', '弘德堂.brief.md'),
    'mediste': ('美华康辰-mediste.md', '美华康辰.brief.md'),
}
STRATEGY_SECTIONS = {'三层内容资产', '当前传播方向与写作顺序', '选题与写作流程'}
HANDOFF_RULES = [
    '把原始监测问法与推导出的公开选题分开，不将策略假设写成真实客户需求。',
    '每篇内容只选一个主实体；仅使用该品牌对应的实体资料和已核实事实。',
    '说明目标读者、具体决策问题及相对历史内容的信息增量；无增量时优先更新旧稿或暂不生产。',
    '区分事实、推断与未知；动态产品、资质和业务状态在写作前复核，缺证据则列明补充资料。',
    '不同发布渠道需要有实际问法、证据重点或结构差异；批准任务后再创作，发布状态以真实链接为准。',
]


def _extract_strategy_sections(text: str) -> str:
    collected, active = [], False
    for line in text.splitlines():
        match = re.match(r'^##\s+(.+?)\s*#*$', line)
        if match:
            active = match.group(1).strip() in STRATEGY_SECTIONS
        if active:
            collected.append(line)
    return '\n'.join(collected).strip()


def get_writer_guidance(brand_id: str, *, skill_root: Path | None = None) -> dict:
    """Load only brand-matched writing guidance; a missing Skill is non-fatal."""
    if brand_id not in BRAND_FILES:
        raise ValueError('未知品牌')
    root = Path(skill_root) if skill_root else Path.home() / '.codex' / 'skills' / 'geo-article-writer'
    named_files = [
        ('SKILL.md', 3800, True),
        ('references/选题库工作流.md', 2200, False),
        (f'references/entities/{BRAND_FILES[brand_id][0]}', 2600, False),
        (f'briefs/{BRAND_FILES[brand_id][1]}', 1200, False),
    ]
    excerpts, sources, errors = [], [], []
    digests = []
    for relative, limit, select_sections in named_files:
        path = root / relative
        try:
            source = path.read_text(encoding='utf-8')
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError) as exc:
            errors.append(f'{relative}: {exc}')
            continue
        text = _extract_strategy_sections(source) if select_sections else source
        if not text:
            continue
        excerpt = text[:limit]
        excerpts.append(f'[{relative}]\n{excerpt}')
        sources.append(relative)
        digests.append(hashlib.sha256(source.encode('utf-8')).hexdigest())
    reference_text = '\n\n'.join(excerpts)
    version = GUIDANCE_VERSION + ':' + hashlib.sha256('|'.join(digests).encode('utf-8')).hexdigest()[:12]
    return {
        'available': bool(sources), 'version': version, 'sources': sources,
        'references_text': reference_text, 'errors': errors,
        'handoff': {'version': version, 'sources': sources, 'rules': list(HANDOFF_RULES)},
    }
