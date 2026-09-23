"""「命中品牌信源网址」回填脚本：按写入条件为存量评估记录补填信源 URL。

对「AI搜索评估记录表」全部记录：
1. 判断是否命中：品牌露出状态 != 未提及，或 实体认知质检 != 其他；
2. 命中则从「AI回答内容」提取全部信源 URL（与新写入逻辑同源，core/evaluator.extract_sources）；
3. 按超链接字段格式（text 换行拼接全部 URL、link 取首个）回填「命中品牌信源网址」；
   未命中或无 URL 的记录跳过，字段保持为空；已有值的记录跳过（幂等，可重复执行）。

字段名/表 ID 来自 core.schema 契约（自动读取系统配置表覆盖）。

用法：
    .venv/bin/python scripts/backfill_brand_urls.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import get_settings
from core.evaluator import extract_sources
from core.feishu_client import FeishuAPIError, FeishuBitableClient
from core.preflight import load_config_overrides, PreflightError
from core.schema import (
    BRAND_HIT_ENTITY_QC,
    BRAND_HIT_EXPOSURE,
    TableSchema,
    apply_config_overrides,
)

UPDATE_INTERVAL_SECONDS = 0.1  # 飞书 API 频控保护


def rich_text(value) -> str:
    """「AI回答内容」读回兼容：字符串直接用，富文本段数组拼接 text。"""
    if isinstance(value, list):
        return "".join(seg.get("text", "") for seg in value if isinstance(seg, dict))
    return str(value) if value else ""


def main() -> int:
    settings = get_settings()
    client = FeishuBitableClient(
        settings.feishu_app_id,
        settings.feishu_app_secret,
        settings.feishu_app_token,
        max_retry=settings.feishu_max_retry,
    )
    schema = TableSchema()
    try:
        overrides = load_config_overrides(client, schema)
        if overrides:
            apply_config_overrides(schema, overrides)
    except PreflightError as exc:
        print(f"读取系统配置表失败: {exc}", file=sys.stderr)
        return 1
    rf = schema.record
    table_id = schema.table_record or settings.feishu_record_table_id

    records = list(client.list_records(table_id))
    total = len(records)

    updated = 0
    not_hit = 0
    no_urls = 0
    already = 0
    failures: list[str] = []

    for item in records:
        record_id = item.get("record_id", "?")
        fields = item.get("fields") or {}

        if fields.get(rf.brand_source_urls):
            already += 1
            continue

        exposure = fields.get(rf.exposure) or ""
        entity_qc = fields.get(rf.entity_qc) or ""
        if exposure not in BRAND_HIT_EXPOSURE and entity_qc not in BRAND_HIT_ENTITY_QC:
            not_hit += 1
            continue

        answer = rich_text(fields.get(rf.answer))
        urls = [src.url for src in extract_sources(answer)]
        urls_field = client.multi_url_field(urls)
        if not urls_field:
            no_urls += 1
            continue

        try:
            client.update_record(table_id, record_id, {rf.brand_source_urls: urls_field})
            updated += 1
            time.sleep(UPDATE_INTERVAL_SECONDS)
        except (FeishuAPIError, Exception) as exc:
            failures.append(f"{record_id}: {exc}")

    print(f"总记录数: {total}")
    print(f"回填成功: {updated}")
    print(f"未命中跳过: {not_hit}")
    print(f"命中但无可提取 URL 跳过: {no_urls}")
    print(f"字段已有值跳过: {already}")

    if failures:
        print(f"\n失败清单（{len(failures)} 条）:")
        for line in failures:
            print(f"  {line}")
    else:
        print("\n失败清单: 无")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
