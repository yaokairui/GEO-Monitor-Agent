"""信源质量回填脚本：按 core/evaluator.py 新版域名规则重算「信源质量」并回填飞书。

对「信源引用明细表」全部记录：
1. 读取「信源链接」字段（{"text","link"} dict 取 link；字符串直接用）；
2. classify_platform(url) 得平台名，assess_source_quality(平台名) 得新质量（高/中/低）；
3. 与当前「信源质量」不同则只更新该字段；无链接的记录跳过。

字段名/表 ID 来自 core.schema 契约（自动读取系统配置表覆盖）。

用法：
    .venv/bin/python scripts/backfill_quality.py
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import get_settings
from core.evaluator import assess_source_quality, classify_platform
from core.feishu_client import FeishuAPIError, FeishuBitableClient
from core.preflight import load_config_overrides, PreflightError
from core.schema import TableSchema, apply_config_overrides

UPDATE_INTERVAL_SECONDS = 0.1  # 飞书 API 频控保护


def extract_link(value) -> str | None:
    """从「信源链接」字段取 URL；dict 取 link，字符串直接用，列表取首个有效项。"""
    if isinstance(value, dict):
        link = value.get("link") or ""
        return link.strip() or None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, list):
        for item in value:
            link = extract_link(item)
            if link:
                return link
    return None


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
    sf = schema.source
    table_id = schema.table_source or settings.feishu_source_table_id

    records = list(client.list_records(table_id))
    total = len(records)

    updated = 0
    no_link = 0
    unchanged = 0
    failures: list[str] = []
    distribution: Counter[str] = Counter()

    for item in records:
        record_id = item.get("record_id", "?")
        fields = item.get("fields") or {}
        url = extract_link(fields.get(sf.url))
        if not url:
            no_link += 1
            continue

        try:
            platform = classify_platform(url)
            new_quality = assess_source_quality(platform)
        except Exception as exc:  # 归类失败不应中断整体
            failures.append(f"{record_id}: 归类失败 {exc!r}")
            continue

        distribution[new_quality] += 1
        current_quality = fields.get(sf.quality)
        if current_quality == new_quality:
            unchanged += 1
            continue

        try:
            client.update_record(table_id, record_id, {sf.quality: new_quality})
            updated += 1
            time.sleep(UPDATE_INTERVAL_SECONDS)
        except FeishuAPIError as exc:
            failures.append(f"{record_id}: {exc}")
        except Exception as exc:
            failures.append(f"{record_id}: {exc!r}")

    print(f"总记录数: {total}")
    print(f"有链接记录: {total - no_link}")
    print(f"更新条数: {updated}")
    print(f"质量未变条数: {unchanged}")
    print(f"无链接跳过条数: {no_link}")

    if failures:
        print(f"\n失败清单（{len(failures)} 条）:")
        for line in failures:
            print(f"  {line}")
    else:
        print("\n失败清单: 无")

    print("\n回填后质量分布（有链接记录）:")
    for level in ("高", "中", "低"):
        print(f"  {level}: {distribution.get(level, 0)}")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
