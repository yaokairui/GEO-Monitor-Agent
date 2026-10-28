from types import SimpleNamespace

from core.pipeline import GeoMonitorPipeline
from core.schema import TableSchema


def test_fetch_prompts_can_limit_to_brand_awareness():
    pipeline = object.__new__(GeoMonitorPipeline)
    pipeline.schema = TableSchema(table_prompt="questions")
    pipeline.f = pipeline.schema.prompt
    pipeline.settings = SimpleNamespace(feishu_prompt_table_id="questions")
    pipeline.client = SimpleNamespace(list_records=lambda table, filter_spec=None: iter([
        {"record_id": "a", "fields": {"用户问题": "赫璞是谁家的品牌？", "品牌标识": "赫璞HEPU", "适用场景": "品牌认知", "目标测试平台": ["DeepSeek"], "启用状态": True}},
        {"record_id": "b", "fields": {"用户问题": "赫璞有哪些产品？", "品牌标识": "赫璞HEPU", "适用场景": "产品信息", "目标测试平台": ["DeepSeek"], "启用状态": True}},
    ]))
    pipeline.f = pipeline.f.__class__(prompt="用户问题")

    prompts = pipeline.fetch_prompts(scene="品牌认知")

    assert [p.record_id for p in prompts] == ["a"]
