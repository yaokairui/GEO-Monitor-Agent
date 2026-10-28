"""企微双写链路测试：不触网，验证门面把飞书格式正确翻译成企微可写格式。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.backend import BackendFacade, wecom_compatible
from core.schema import PromptFields, RecordFields, SourceFields, TableSchema
from core.wecom_client import SeqAllocator, WecomWebhookClient

MONITOR_FIELDS = {
    "监测编号": "f140j1", "监测时间": "f2fZu7", "AI平台": "f3oOEg",
    "AI回答内容": "f6DxnE", "评估得分": "f76trc", "品牌露出状态": "fAVK1d",
    "实体认知质检": "fEEKwW", "信源摘要": "fFSuKq", "命中品牌信源网址": "fGQtoi",
    "信源数量": "fMNRd7", "写入状态": "fMTiAu", "用户问题": "fMiF92",
    "企业": "fTjoF4", "无品牌问题": "fcVpHr", "自然发现": "fdCHvD",
    "自然发现率值": "fizRTx", "正向露出率值": "fkQnvh", "首位推荐率值": "fo9YeH",
    "未提及率值": "frr44u", "实体异常率值": "ft8PUM",
}
SOURCE_FIELDS = {
    "明细编号": "f1fgBu", "抓取AI平台": "f30LsQ", "信源平台名称": "f3Z9Eo",
    "信源标题": "f7G3Uv", "信源链接": "f7nSzw", "信源质量": "f967LH",
    "引用内容": "fCHK9T", "AI GEO监测": "foZSYq",
}


class FakeFeishu:
    """替身飞书客户端：记录调用，返回可预测的 record_id。"""

    def __init__(self):
        self.created, self.batched, self.updated = [], [], []
        self._n = 0

    def list_records(self, table):
        return iter([])

    def link_field(self, ids):
        return {"link_record_ids": list(ids)}

    def url_field(self, url, text=None):
        return [{"text": text or url, "link": url}]

    def multi_url_field(self, urls):
        return [{"text": u, "link": u} for u in urls] if urls else None

    def create_record(self, table, fields):
        self._n += 1
        rid = f"rec{self._n:06d}"
        self.created.append((table, fields))
        return rid

    def batch_create_records(self, table, rows):
        self.batched.append((table, rows))
        return [f"src{i}" for i in range(len(rows))]

    def update_record(self, table, record_id, fields):
        self.updated.append((table, record_id, fields))


class CapturingWecom(WecomWebhookClient):
    """拦截 POST，只留 payload 供断言。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.posts: list[tuple[str, dict]] = []

    def _post(self, url, payload):
        self.posts.append((url, payload))


@pytest.fixture
def seq(tmp_path):
    return SeqAllocator(tmp_path / "seq.json", start_monitor=188, start_source=2073)


@pytest.fixture
def wecom(seq):
    return CapturingWecom(
        record_webhook="https://example.invalid/record?key=SECRET",
        source_webhook="https://example.invalid/source?key=SECRET",
        record_fields=MONITOR_FIELDS,
        source_fields=SOURCE_FIELDS,
        seq=seq,
    )


@pytest.fixture
def facade(wecom):
    feishu = FakeFeishu()
    fb = BackendFacade(
        feishu=feishu, wecom=wecom, backends={"feishu", "wecom"},
        entity_by_brand={"美华康辰": "ENT-0001", "赫璞HEPU": "ENT-0002", "弘德堂": "ENT-0003"},
    )
    fb.register_prompt("recPROMPT01", "Q-0021", "赫璞HEPU", ["recENT1"])
    return fb, feishu, wecom


def test_seq_continues_from_known_max(seq):
    assert seq.next_monitor() == "GEO-0189"
    assert seq.next_source() == "SRC-2074"


def test_seq_persists_across_instances(tmp_path):
    a = SeqAllocator(tmp_path / "s.json", 188, 2073)
    a.next_monitor()
    b = SeqAllocator(tmp_path / "s.json", 188, 2073)
    assert b.next_monitor() == "GEO-0190"


def test_record_translates_links_to_business_codes(facade):
    fb, _feishu, wecom = facade
    values = {
        "用户问题": fb.link_field(["recPROMPT01"]),
        "监测时间": 1_700_000_000_000,
        "AI平台": "DeepSeek",
        "AI回答内容": "答案文本",
        "评估得分": 3,
        "品牌露出状态": "包含推荐",
        "实体认知质检": "其他",
        "信源摘要": "摘要",
        "企业": fb.link_field(["recENT1"]),
        "信源数量": 2,
        "无品牌问题": True,
        "自然发现": False,
        "自然发现率值": None,   # 有品牌词 → 不该写入
        "正向露出率值": 100,
        "首位推荐率值": 0,
        "未提及率值": 0,
        "实体异常率值": 0,
        "命中品牌信源网址": fb.multi_url_field(["https://a.com", "https://b.com"]),
    }
    feishu_id = fb.create_record("tbl", values)

    assert feishu_id == "rec000001"                       # 双写返回飞书 ID
    url, payload = wecom.posts[0]
    assert "record" in url
    vals = payload["add_records"][0]["values"]

    assert vals["f140j1"] == "GEO-0189"                    # 监测编号
    assert vals["fMiF92"] == [{"text": "Q-0021"}]          # 关联 → 问题编号
    assert vals["fTjoF4"] == [{"text": "ENT-0002"}]        # 关联 → 实体编号（按品牌）
    assert vals["fcVpHr"] == [{"text": "1"}]               # 布尔 → 单选 '1'
    assert vals["fdCHvD"] == [{"text": "0"}]
    assert vals["f2fZu7"] == "1700000000000"               # 日期 → 毫秒字符串
    assert vals["fGQtoi"] == "https://a.com\nhttps://b.com"  # URL 对象 → 换行文本
    assert "fizRTx" not in vals                            # None 率值不写
    assert "fImKIf" not in vals                            # 关联字段从不写出


def test_source_rows_carry_monitor_code(facade):
    fb, _feishu, wecom = facade
    feishu_id = fb.create_record("tbl", {
        "用户问题": fb.link_field(["recPROMPT01"]), "AI平台": "DeepSeek",
    })
    rows = [{
        "AI GEO监测": fb.link_field([feishu_id]),
        "抓取AI平台": "DeepSeek",
        "信源平台名称": "知乎",
        "信源标题": "标题",
        "信源链接": fb.url_field("https://zhihu.com/p/1"),
        "信源质量": "高",
        "引用内容": "引用",
    }]
    fb.batch_create_records("tblSrc", rows)

    url, payload = wecom.posts[-1]
    assert "source" in url
    vals = payload["add_records"][0]["values"]
    assert vals["foZSYq"] == "GEO-0189"                    # 明文业务键
    assert vals["f1fgBu"] == "SRC-2074"
    assert vals["f7nSzw"] == "https://zhihu.com/p/1"       # URL 对象 → 纯文本
    assert vals["f967LH"] == [{"text": "高"}]


def test_wecom_failure_does_not_break_feishu(facade):
    fb, _feishu, wecom = facade

    def boom(url, payload):
        raise RuntimeError("模拟企微 500")

    wecom._post = boom
    rid = fb.create_record("tbl", {"AI平台": "DeepSeek"})
    assert rid == "rec000001"                              # 飞书仍成功
    assert fb.stats["record_wecom_fail"] == 1
    assert _feishu.created                                  # 飞书确实写过


def test_wecom_only_mode_returns_monitor_code(wecom):
    fb = BackendFacade(feishu=FakeFeishu(), wecom=wecom, backends={"wecom"})
    fb.register_prompt("recP", "Q-0030", "美华康辰", [])
    code = fb.create_record("tbl", {
        "用户问题": fb.link_field(["recP"]), "AI平台": "Kimi",
    })
    assert code == "GEO-0189"
    rows = [{"AI GEO监测": fb.link_field([code]), "抓取AI平台": "Kimi", "信源质量": "中"}]
    fb.batch_create_records("src", rows)
    vals = wecom.posts[-1][1]["add_records"][0]["values"]
    assert vals["foZSYq"] == "GEO-0189"


def test_feishu_only_never_touches_wecom(seq):
    feishu = FakeFeishu()
    wecom = CapturingWecom("u", "u", MONITOR_FIELDS, SOURCE_FIELDS, seq)
    fb = BackendFacade(feishu=feishu, wecom=wecom, backends={"feishu"})
    fb.create_record("tbl", {"AI平台": "Kimi"})
    assert wecom.posts == []


def test_list_records_always_uses_feishu(facade):
    fb, _feishu, _ = facade

    class R:
        def __init__(self): self.hits = 0
        def list_records(self, t):
            self.hits += 1
            return iter([])

    feishu_r = R()
    fb.feishu = feishu_r
    list(fb.list_records("tbl"))
    assert feishu_r.hits == 1


def _v1_schema():
    return TableSchema()


def _v2_schema():
    return TableSchema(
        prompt=PromptFields(code="问题编号", prompt="用户问题"),
        record=RecordFields(time="监测时间", platform="AI平台", link_prompt="用户问题"),
        source=SourceFields(link_eval="AI GEO监测"),
    )


def test_wecom_compatible_only_for_v2():
    ok, why = wecom_compatible(_v2_schema())
    assert ok and why == ""

    ok, why = wecom_compatible(_v1_schema())
    assert not ok
    assert "关联词库" in why          # V1 的评估记录关联字段名

    ok, why = wecom_compatible(None)
    assert not ok and "未加载" in why


def test_wecom_only_failure_is_observable(wecom):
    fb = BackendFacade(FakeFeishu(), wecom, backends={"wecom"})
    def boom(url, payload): raise RuntimeError('offline')
    wecom._post = boom
    with pytest.raises(RuntimeError, match='企微'):
        fb.create_record('tbl', {'AI平台': 'Kimi'})


def test_missing_source_monitor_mapping_is_sync_failure(facade):
    fb, _, _ = facade
    fb.batch_create_records('sources', [{'AI GEO监测': {'link_record_ids': ['missing']}}])
    assert fb.stats['source_wecom_fail'] == 1
    assert fb.sync_report()['status'] == 'partial'


def test_missing_field_mapping_is_sync_failure(facade):
    fb, _, _ = facade
    rid = fb.create_record('tbl', {'不存在的字段': 'lost'})
    assert rid == 'rec000001'
    assert fb.stats['record_wecom_fail'] == 1
    assert fb.sync_report()['status'] == 'partial'


def test_facade_reports_api_writer_dropped_value_as_failure(tmp_path):
    from tests.test_wecom_writer import FakeWriter
    writer = FakeWriter(seq=SeqAllocator(tmp_path / 'api-seq.json'))
    fb = BackendFacade(FakeFeishu(), writer, backends={'feishu', 'wecom'})
    fb.create_record('tbl', {'关联用户': '张三', 'AI回答内容': '正文'})
    assert fb.sync_report()['status'] == 'partial'


def test_api_update_missing_monitor_mapping_is_observable(tmp_path):
    from tests.test_wecom_writer import FakeWriter
    writer = FakeWriter(seq=SeqAllocator(tmp_path / 'api-seq.json'))
    fb = BackendFacade(FakeFeishu(), writer, backends={'wecom'})
    with pytest.raises(RuntimeError, match='企微'):
        fb.update_record('tbl', 'GEO-missing', {'写入状态': '部分'})


def test_missing_generated_monitor_field_mapping_is_not_success(facade):
    fb, _, wecom = facade
    del wecom.record_fields['监测编号']
    fb.create_record('tbl', {'AI平台': 'DeepSeek'})
    assert fb.sync_report()['status'] == 'partial'
    assert fb.stats['record_wecom_ok'] == 0
