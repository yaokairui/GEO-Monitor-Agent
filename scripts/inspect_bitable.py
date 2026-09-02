"""多维表格结构查看器：列出 Base 内全部数据表、字段类型与选项，支持 --data 查看记录。

用法：
    .venv/bin/python scripts/inspect_bitable.py                # 全部表结构
    .venv/bin/python scripts/inspect_bitable.py <table_id>     # 指定表结构
    .venv/bin/python scripts/inspect_bitable.py <table_id> --data [--limit 20]  # 查看记录
    .venv/bin/python scripts/inspect_bitable.py --json         # 结构 JSON 输出
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import get_settings
from core.feishu_client import FeishuBitableClient, FeishuAPIError

# 飞书字段类型码 → 名称（覆盖本项目实际使用的类型）
FIELD_TYPES = {
    1: "文本",
    2: "数字",
    3: "单选",
    4: "多选",
    5: "日期",
    7: "复选框",
    11: "人员",
    13: "电话",
    15: "超链接",
    17: "附件",
    18: "单向关联",
    19: "查找引用",
    20: "公式",
    21: "双向关联",
    22: "地理位置",
    1001: "流程",
    1002: "任务",
    1003: "进度",
    1005: "自动编号",
}

MAX_LINE_WIDTH = 160


def _truncate(text: str, width: int = MAX_LINE_WIDTH) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def _format_field(field: dict) -> str:
    """单行描述一个字段：名称、类型、选项/公式等关键 property。"""
    type_name = FIELD_TYPES.get(field["type"], f"未知({field['type']})")
    parts = [field["field_name"], f"[{type_name}]"]
    prop = field.get("property") or {}
    if prop.get("options"):
        names = [o["name"] for o in prop["options"]]
        parts.append("选项: " + " / ".join(names))
    if field["type"] == 1005 and prop.get("auto_serial"):
        opts = prop["auto_serial"].get("options", [])
        prefix = next((o["value"] for o in opts if o.get("type") == "fixed_text"), "")
        digits = next((o["value"] for o in opts if o.get("type") == "system_number"), "?")
        parts.append(f"前缀 {prefix}{digits} 位序号")
    if prop.get("formula_expression"):
        parts.append(f"公式: {_truncate(prop['formula_expression'])}")
    if prop.get("multiple") is not None:
        parts.append("多选关联" if prop["multiple"] else "单选关联")
    if prop.get("table_name"):
        parts.append(f"→ {prop['table_name']}")
    desc = (field.get("description") or {}).get("text", "")
    if desc:
        parts.append(f"# {desc}")
    return "  ".join(parts)


def list_tables(client: FeishuBitableClient) -> list[dict]:
    data = client._request(
        "GET", f"/bitable/v1/apps/{client._app_token}/tables", params={"page_size": 100}
    )
    return data.get("items") or []


def print_structure(client: FeishuBitableClient, table_id: str | None) -> None:
    tables = list_tables(client)
    if not tables:
        print("Base 中没有数据表")
        return
    targets = tables if table_id is None else [t for t in tables if t["table_id"] == table_id]
    if table_id is not None and not targets:
        known = ", ".join(f"{t['table_id']}({t['name']})" for t in tables)
        print(f"未找到表 {table_id}。Base 中现有: {known}")
        return
    for t in targets:
        print(f"=== {t['name']} ({t['table_id']}) ===")
        data = client._request(
            "GET",
            f"/bitable/v1/apps/{client._app_token}/tables/{t['table_id']}/fields",
            params={"page_size": 100},
        )
        for f in data.get("items") or []:
            print("  " + _format_field(f))
        print()


def print_records(client: FeishuBitableClient, table_id: str, limit: int) -> None:
    count = 0
    for item in client.list_records(table_id):
        if count >= limit:
            break
        fields = item.get("fields") or {}
        print(f"--- record_id={item['record_id']} ---")
        for name, value in fields.items():
            print(f"  {name}: {_truncate(json.dumps(value, ensure_ascii=False, default=str))}")
        count += 1
    if count == 0:
        print("（表中暂无记录）")


def main() -> int:
    parser = argparse.ArgumentParser(description="查看飞书多维表格结构与记录")
    parser.add_argument("table_id", nargs="?", help="数据表 ID（缺省则列出 Base 全部表结构）")
    parser.add_argument("--data", action="store_true", help="查看指定表的记录")
    parser.add_argument("--limit", type=int, default=10, help="查看记录的条数上限（默认 10）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结构")
    args = parser.parse_args()

    settings = get_settings()
    client = FeishuBitableClient(
        settings.feishu_app_id,
        settings.feishu_app_secret,
        settings.feishu_app_token,
        max_retry=settings.feishu_max_retry,
    )
    try:
        if args.json:
            table_id = args.table_id
            if table_id is None:
                result = list_tables(client)
            else:
                fields = client._request(
                    "GET",
                    f"/bitable/v1/apps/{client._app_token}/tables/{table_id}/fields",
                    params={"page_size": 100},
                )
                result = fields.get("items") or []
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.data:
            if args.table_id is None:
                parser.error("查看记录需要指定 table_id")
            print_records(client, args.table_id, args.limit)
        else:
            print_structure(client, args.table_id)
        return 0
    except FeishuAPIError as exc:
        print(f"飞书 API 错误: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"执行失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
