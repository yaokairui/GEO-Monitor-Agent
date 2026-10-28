"""品牌露出、实体认知质检与信源提取算法。

本模块为纯函数集合，不包含任何 IO / 网络依赖，便于独立单元测试。
所有枚举的取值与飞书单选选项名一字不差，可直接写入多维表格。
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlparse


def answer_body(text: str | None) -> str:
    """去掉历史引用附录与候选检索附录，避免将来源标题当回答正文。"""
    return re.split(r"【(?:引用|候选)信源】", text or "", maxsplit=1)[0].strip()


class BrandExposure(str, Enum):
    """品牌露出状态（值 = 飞书单选选项名）。"""

    FIRST_RECOMMEND = "首位推荐"
    RECOMMENDED = "包含推荐"
    BACKGROUND = "仅背景提及"
    NOT_MENTIONED = "未提及"


class EntityQC(str, Enum):
    """实体认知质检结论（值 = 飞书单选选项名）。"""

    ACCURATE = "准确识别为出品/子品牌"
    OEM_MISJUDGE = "误判为代工厂/OEM"
    SPELL_ERROR = "英文拼写错误HERBS"
    OTHER = "其他"


class SourceQuality(str, Enum):
    """信源质量分级（值 = 飞书单选选项名）。"""

    HIGH = "高"
    MEDIUM = "中"
    LOW = "低"


# ---------------------------------------------------------------- 品牌关键词

# 品牌词命中任一即可（英文部分忽略大小写）
_BRAND_RE = re.compile(r"(美华康辰|mediste|赫璞|hepu|弘德堂)", re.IGNORECASE)
_TARGET_BRANDS = {
    "美华康辰": ("美华康辰", "mediste"),
    "赫璞HEPU": ("赫璞", "hepu"),
    "弘德堂": ("弘德堂",),
}


def _brand_pattern(brand: str | None) -> re.Pattern:
    if not brand:
        return _BRAND_RE
    names = _TARGET_BRANDS.get(brand, (brand,))
    return re.compile("|".join(re.escape(name) for name in names), re.IGNORECASE)

# 错误英文拼写：HERBS / HERPU / HERBES 等（按词边界匹配，避免误伤普通词）
_SPELL_ERR_RE = re.compile(r"\b(HERBS|HERPU|HERBES|HEPUS)\b", re.IGNORECASE)

# OEM / 代工误判关键词
_OEM_RE = re.compile(r"(代工厂|代工|代生产|代加工|贴牌|源头工厂|OEM|ODM)", re.IGNORECASE)

# 正确实体认知关键词：出品企业 / 母公司 / 子品牌 / 现代东方草本
_ACCURATE_RE = re.compile(
    r"(出品|旗下|子品牌|品牌方|母公司|品牌公司|自有品牌|隶属于|隶属|现代东方草本|"
    r"运营品牌|持有品牌|拥有.{0,12}品牌|品牌.{0,6}(属于|归属))"
)

# 明确推荐语
_RECOMMEND_RE = re.compile(r"(推荐|首选|值得|建议|优选|可以选择|不错的选择|口碑|知名|领先|主打|跻身|位居|名列)")

# 背景提及语
_BACKGROUND_RE = re.compile(r"(此外|另外|背景|值得一提|顺便|补充|附|顺带|同时|另外值得)")

# 有序列表项："1. " "2、" "3）"，以及带圈数字 ①-⑳
_ORDERED_RE = re.compile(r"^\s*(?:(\d{1,2})\s*[.、)）]|([①-⑳]))\s*")
# 无序列表项："- " "• " 等
_BULLET_RE = re.compile(r"^\s*(?:[-–—•·▪●○*+]\s+)\S")

_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]")


# ---------------------------------------------------------------- 品牌露出判定

def _iter_lines(text: str):
    """按行产出 (行文本, 有序列表序号或 None)。"""
    for line in text.splitlines():
        m = _ORDERED_RE.match(line)
        if m:
            if m.group(1):
                yield line, int(m.group(1))
            else:  # 带圈数字 ①=1 ... ⑳=20
                yield line, ord(m.group(2)) - ord("①") + 1
        elif _BULLET_RE.match(line):
            yield line, 1  # 无序列表首个条目视作清单头部
        else:
            yield line, None


def evaluate_brand_exposure(text: str | None, brand: str | None = None) -> BrandExposure:
    """判定品牌在 AI 回答中的露出等级。

    规则（按优先级从高到低）：
    1. 首位推荐：品牌出现在任一推荐清单的第 1 个条目；或开头直接点名并伴随推荐语；
    2. 包含推荐：品牌出现在清单第 2 位及以后；或正文中与明确推荐语同句出现；
    3. 仅背景提及：品牌仅出现在结尾 30% 内容中，或仅伴随背景提示语出现；
    4. 未提及：未命中任何品牌关键词。
    均未命中推荐证据但出现过品牌时，保守判为「仅背景提及」。
    """
    text = answer_body(text)
    target_re = _brand_pattern(brand)
    if not text or not target_re.search(text):
        return BrandExposure.NOT_MENTIONED

    lines = list(_iter_lines(text))
    mention_lines = [(line, idx) for line, idx in lines if target_re.search(line)]
    total_len = max(len(text), 1)

    # 1) 清单首位：任一列表块的第一个条目含品牌
    block_first_seen = False
    prev_is_list = False
    for line, idx in lines:
        if idx is not None:
            if not prev_is_list:
                block_first_seen = True  # 新列表块的第一个条目
            if block_first_seen and target_re.search(line):
                return BrandExposure.FIRST_RECOMMEND
            block_first_seen = False
        else:
            block_first_seen = False
        prev_is_list = idx is not None

    # 2) 回答以品牌词开头（前 2 字符内）直接点名 + 首句含推荐语 → 视同首位推荐
    stripped = text.lstrip()
    head_sentence = _SENTENCE_SPLIT_RE.split(stripped)[0]
    if stripped.find(target_re.search(stripped).group(0)) <= 2 and _RECOMMEND_RE.search(head_sentence):
        return BrandExposure.FIRST_RECOMMEND

    # 3) 清单第 2 位及以后
    if any(idx is not None and idx >= 2 for line, idx in mention_lines):
        return BrandExposure.RECOMMENDED

    # 4) 正文明确推荐（与推荐语同句）
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        if target_re.search(sentence) and _RECOMMEND_RE.search(sentence):
            return BrandExposure.RECOMMENDED

    # 5) 结尾 30% 或伴随背景提示语
    tail_start = total_len * 0.7
    only_in_tail = all(text.find(m.group(0)) >= tail_start for m in (target_re.search(l) for l, _ in mention_lines))
    has_bg_cue = any(_BACKGROUND_RE.search(line) for line, _ in mention_lines)
    if only_in_tail or has_bg_cue:
        return BrandExposure.BACKGROUND

    return BrandExposure.BACKGROUND


# ---------------------------------------------------------------- 实体认知质检

def evaluate_entity_qc(text: str | None, brand: str | None = None) -> EntityQC:
    """质检 AI 对品牌实体的认知是否准确。

    优先级：英文拼写错误 > 误判为代工厂/OEM > 准确识别 > 其他。
    OEM / 准确认知均要求关键词与品牌词同句出现，避免全篇误伤。
    """
    text = answer_body(text)
    if not text:
        return EntityQC.OTHER

    if _SPELL_ERR_RE.search(text) and (not brand or brand == "赫璞HEPU"):
        return EntityQC.SPELL_ERROR

    target_re = _brand_pattern(brand)
    sentences = [s for s in _SENTENCE_SPLIT_RE.split(text) if target_re.search(s)]
    if any(_OEM_RE.search(s) for s in sentences):
        return EntityQC.OEM_MISJUDGE
    if any(_ACCURATE_RE.search(s) for s in sentences):
        return EntityQC.ACCURATE
    return EntityQC.OTHER


# ---------------------------------------------------------------- 信源提取与归类

_DOMAIN_RULES: list[tuple[str, str]] = [
    # 顺序敏感：具体产品域/子域需在泛域名之前匹配（如 baijiahao 先于 baidu）
    ("baijiahao", "百家号"),
    ("zhihu", "知乎"),
    ("weixin.qq.com", "微信公众号"),
    ("toutiao", "今日头条"),
    ("sohu", "搜狐号"),
    ("xiaohongshu", "小红书"),
    ("xhslink", "小红书"),
    ("mediste.com.cn", "官网"),
    ("e-fong.com", "官网"),
    ("tigerbalm.com", "官网"),
    ("purapharm.com", "官网"),
    # 电商（含淘宝系子域、京东、1688）
    ("taobao.com", "淘宝"),
    ("1688.com", "1688"),
    ("jd.com", "京东"),
    # 内容与社区平台
    ("iesdouyin.com", "抖音"),
    ("douyin.com", "抖音"),
    ("csdn.net", "CSDN"),
    ("smzdm.com", "什么值得买"),
    ("foodtalks.cn", "FoodTalks"),
    ("foodaily.com", "Foodaily"),
    ("39.net", "39健康网"),
    ("163.com", "网易号"),
    ("ifeng.com", "凤凰网"),
    ("china.com", "中华网"),
    ("chinadaily.com.cn", "中国日报"),
    ("news.cn", "新华网"),
    ("iqilu.com", "齐鲁网"),
    # B2B / 企业信息 / 行业资讯类站点（AI 引用的高频长尾来源）
    ("11467.com", "顺企网"),
    ("ageclub.net", "AgeClub"),
    ("qiai.cn", "启艾网"),
    ("ldqxn.com", "黔西南热线"),
    ("19lou.com", "19楼"),
    ("winshang.com", "赢商网"),
    ("bohe.cn", "薄荷网"),
    ("xmrc.com.cn", "厦门人才网"),
    ("baidu.com", "百家号"),
]

# 质量分级：官网/自有内容与专业社区为高，主流内容平台为中，其余门户为低
_QUALITY_MAP: dict[str, SourceQuality] = {
    "官网": SourceQuality.HIGH,
    "知乎": SourceQuality.HIGH,
    "39健康网": SourceQuality.HIGH,
    "FoodTalks": SourceQuality.HIGH,
    "Foodaily": SourceQuality.HIGH,
    "微信公众号": SourceQuality.MEDIUM,
    "今日头条": SourceQuality.MEDIUM,
    "搜狐号": SourceQuality.MEDIUM,
    "百家号": SourceQuality.MEDIUM,
    "小红书": SourceQuality.MEDIUM,
    "抖音": SourceQuality.MEDIUM,
    "淘宝": SourceQuality.MEDIUM,
    "京东": SourceQuality.MEDIUM,
    "1688": SourceQuality.MEDIUM,
    "网易号": SourceQuality.MEDIUM,
    "凤凰网": SourceQuality.MEDIUM,
    "什么值得买": SourceQuality.MEDIUM,
    "其他门户": SourceQuality.LOW,
}


def classify_platform(url: str) -> str:
    """按域名将信源 URL 归类为飞书单选选项名。"""
    host = urlparse(url).netloc.lower()
    for keyword, platform in _DOMAIN_RULES:
        if keyword in host:
            return platform
    return "其他门户"


def assess_source_quality(platform: str) -> str:
    """按域名所属平台给出启发式分级；未访问网页，也不验证事实或权威性。"""
    return _QUALITY_MAP.get(platform, SourceQuality.LOW).value


@dataclass
class SourceRef:
    """单条信源引用。"""

    url: str
    platform: str
    title: str
    quote: str
    quality: str
    kind: str = "body_link"
    quality_basis: str = "domain_heuristic"


_MD_LINK_RE = re.compile(r"\[([^\]\n]{1,120})]\((https?://[^)\s]+)\)")
_URL_RE = re.compile(r"https?://[^\s<>\"'）)】」》\]，。；、！？]+")


def _make_quote(clean_text: str, pos: int, url_len: int) -> str:
    """截取 URL 前后的正文片段作为「引用内容」。"""
    start = max(0, pos - 60)
    end = min(len(clean_text), pos + url_len + 80)
    snippet = clean_text[start:pos] + clean_text[pos + url_len : end]
    return re.sub(r"\s+", " ", snippet).strip()[:160]


def extract_sources(text: str | None) -> list[SourceRef]:
    """从 AI 回答中提取全部信源 URL，归一化、去重并附上下文摘要。"""
    if not text:
        return []

    sources: list[SourceRef] = []
    seen: set[str] = set()
    remainder = text

    # 先抓 Markdown 链接（可拿到标题），再抓裸 URL
    for m in _MD_LINK_RE.finditer(text):
        url = m.group(2)
        if url in seen:
            continue
        seen.add(url)
        remainder = remainder.replace(m.group(0), " ")
        sources.append(
            SourceRef(
                url=url,
                platform=classify_platform(url),
                title=m.group(1).strip(),
                quote=_make_quote(text, m.start(), len(m.group(0))),
                quality="",
            )
        )

    for m in _URL_RE.finditer(remainder):
        url = m.group(0)
        if url in seen:
            continue
        seen.add(url)
        sources.append(
            SourceRef(url=url, platform=classify_platform(url), title="", quote="", quality="")
        )

    # 页面附录保留来源层级；历史「引用信源」未证明引用关系，归为 unknown。
    candidate_at = text.find("【候选信源】")
    legacy_at = text.find("【引用信源】")
    for src in sources:
        pos = text.find(src.url)
        if candidate_at >= 0 and pos > candidate_at:
            src.kind = "candidate"
        elif legacy_at >= 0 and pos > legacy_at:
            src.kind = "unknown"

    # 统一补全引用片段（基于去除 markdown 语法的文本）
    plain = _MD_LINK_RE.sub(" ", text)
    for src in sources:
        pos = plain.find(src.url)
        if pos >= 0:
            src.quote = _make_quote(plain, pos, len(src.url))
        src.quality = assess_source_quality(src.platform)
    return sources


def summarize_sources(sources: list[SourceRef]) -> str:
    """生成「信源摘要」：信源总数、平台分布与高质量信源数。"""
    if not sources:
        return "未识别到信源链接"
    counter = Counter(s.platform for s in sources)
    parts = [f"{name}×{count}" for name, count in counter.most_common()]
    high = sum(1 for s in sources if s.quality == SourceQuality.HIGH.value)
    return f"共{len(sources)}个信源（{'、'.join(parts)}），其中域名启发式高分{high}个（未验证内容）"


# ---------------------------------------------------------------- 评估得分

def evaluate_score(exposure: str, entity_qc: str, source_count: int) -> int:
    """综合评估得分（飞书「评估得分」评分字段量程 1~5 星）。

    基础分由品牌露出决定：首位推荐=5、包含推荐=4、仅背景提及=2、未提及=1；
    实体误判（OEM/拼写错误）扣 1 星；信源数量不直接加减分（信息量已体现在明细表）。
    结果裁剪到 [1, 5]。
    """
    base = {
        BrandExposure.FIRST_RECOMMEND.value: 5,
        BrandExposure.RECOMMENDED.value: 4,
        BrandExposure.BACKGROUND.value: 2,
        BrandExposure.NOT_MENTIONED.value: 1,
    }.get(exposure, 1)

    penalty = entity_qc in (EntityQC.OEM_MISJUDGE.value, EntityQC.SPELL_ERROR.value)
    score = base - (1 if penalty else 0)
    return max(1, min(5, score))


# ---------------------------------------------------------------- 调度参数解析

def parse_dispatch_params(raw: str | None) -> dict[str, int | None]:
    """解析词库表「调度参数」自由文本，如「调度间隔30分钟，并发数5」。

    Returns:
        {"interval_minutes": 分钟数或 None, "concurrency": 并发数或 None}
    """
    interval = concurrency = None
    if raw:
        m = re.search(r"间隔\s*(\d+)\s*分钟", raw)
        if m:
            interval = int(m.group(1))
        m = re.search(r"并发数?\s*(\d+)", raw)
        if m:
            concurrency = int(m.group(1))
    return {"interval_minutes": interval, "concurrency": concurrency}
