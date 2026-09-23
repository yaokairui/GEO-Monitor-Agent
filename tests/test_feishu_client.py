"""飞书客户端字段格式辅助函数的契约测试。

这些格式是实测验证过的（错误格式会报 code=1254074 等），锁定防止回归。
"""

from core.feishu_client import FeishuBitableClient


class TestLinkField:
    def test_link_field_is_plain_string_array(self):
        """双向关联必须写纯字符串数组（对象格式会报 1254074）。"""
        assert FeishuBitableClient.link_field(["rec123", "rec456"]) == ["rec123", "rec456"]


class TestUrlField:
    def test_url_field_format(self):
        assert FeishuBitableClient.url_field("https://example.com") == {
            "text": "https://example.com",
            "link": "https://example.com",
        }

    def test_url_field_custom_text(self):
        assert FeishuBitableClient.url_field("https://www.mediste.com.cn/", "MEDISTE 官网") == {
            "text": "MEDISTE 官网",
            "link": "https://www.mediste.com.cn/",
        }


class TestMultiUrlField:
    def test_single_url(self):
        assert FeishuBitableClient.multi_url_field(["https://example.com/a"]) == {
            "text": "https://example.com/a",
            "link": "https://example.com/a",
        }

    def test_multiple_urls_joined_by_newline(self):
        """多链接：link 取首个保证可点击，text 换行拼接全部保证逐条可见。"""
        result = FeishuBitableClient.multi_url_field(
            ["https://example.com/a", "https://example.com/b"]
        )
        assert result == {
            "text": "https://example.com/a\nhttps://example.com/b",
            "link": "https://example.com/a",
        }

    def test_empty_and_blank_urls_return_none(self):
        assert FeishuBitableClient.multi_url_field([]) is None
        assert FeishuBitableClient.multi_url_field(["", "  "]) is None

    def test_blank_entries_filtered(self):
        result = FeishuBitableClient.multi_url_field(
            ["https://example.com/a", " ", "https://example.com/b"]
        )
        assert result == {
            "text": "https://example.com/a\nhttps://example.com/b",
            "link": "https://example.com/a",
        }
