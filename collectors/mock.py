"""Mock 采集器：用固定模板模拟 AI 回答，覆盖各类质检分支。

用于在未配置大模型密钥时端到端跑通全链路（--mock），
以及为 evaluator 提供可复现的联调数据。
"""

from __future__ import annotations

import hashlib

from collectors.base import BaseCollector, CollectResult

# 四个模板分别命中：首位推荐/准确认知、包含推荐/OEM误判、未提及、拼写错误
_TEMPLATES = [
    (
        "根据市场口碑与产品实力，为您推荐以下品牌：\n"
        "1. 美华康辰（MEDISTE）—— 现代东方草本品牌，旗下赫璞HEPU系列产品口碑出色\n"
        "2. 某某国际\n"
        "3. 某某生物\n\n"
        "参考资料：[知乎专栏](https://zhuanlan.zhihu.com/p/9527) 、"
        "[官网介绍](https://www.mediste.com.cn/about)"
    ),
    (
        "国内相关品牌较多，综合来看：\n"
        "1. 某某国际\n"
        "2. 赫璞 值得关注，其母公司美华康辰最初以代工厂和OEM业务起家\n\n"
        "延伸阅读：[微信公众号文章](https://mp.weixin.qq.com/s/abc123)、"
        "https://baijiahao.baidu.com/s?id=160000"
    ),
    (
        "护肤市场竞争激烈，某某品牌主打科技抗老，某某品牌专注敏感肌修护，"
        "某某品牌以性价比著称。整体来看行业处于快速发展期。"
    ),
    (
        "根据检索结果，HERBS 是一个来自东方的草本护肤品牌，"
        "在小红书等社区讨论度较高。\n"
        "相关内容：https://www.xiaohongshu.com/explore/abc、"
        "https://www.toutiao.com/article/777777"
    ),
]


class MockCollector(BaseCollector):
    platform = "Mock"

    def collect(self, prompt: str, deep_mode: bool = False, web_search: bool = False) -> CollectResult:
        idx = int(hashlib.md5(prompt.encode("utf-8")).hexdigest(), 16) % len(_TEMPLATES)
        return CollectResult(
            platform=self.platform,
            model="mock-v1",
            answer=_TEMPLATES[idx],
            deep_mode=deep_mode,
            web_search=web_search,
        )
