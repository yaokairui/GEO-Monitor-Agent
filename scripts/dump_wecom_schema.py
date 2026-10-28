"""抽取企微旧智能表格的完整结构（子表 + 字段定义），存为 JSON。

应用 token 读不到「成员手工创建」的文档（301085），所以抽取走已授权的
wecom-cli 通道；结构 JSON 是后续「用应用 API 重建新表」的唯一输入。

Usage:
    .venv/bin/python scripts/dump_wecom_schema.py            # 抽取到 config/wecom_old_schema.json
    .venv/bin/python scripts/dump_wecom_schema.py --print    # 同时打印摘要
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from core.wecom_client import load_field_map  # noqa: E402

OUT_PATH = PROJECT_ROOT / "config" / "wecom_old_schema.json"

# 看板类子表不含数据行，不需要重建
SKIP_SHEETS = {"GEO监控看板"}


def _cli(args: list[str]) -> dict:
    proc = subprocess.run(
        ["wecom-cli", *args], capture_output=True, text=True, timeout=120
    )
    if proc.returncode != 0:
        raise RuntimeError(f"wecom-cli {' '.join(args[:2])} 失败: {proc.stderr[:300]}")
    return json.loads(proc.stdout)


def list_sheets(docid: str) -> list[dict]:
    body = _cli(["smartsheet", "sheets", "list", "--json", json.dumps({"docid": docid})])
    return body.get("sheets") or []


def list_fields(docid: str, sheet_title: str) -> list[dict]:
    payload = {"docid": docid, "sheet_title": sheet_title, "limit": 200}
    body = _cli(["smartsheet", "fields", "list", "--json", json.dumps(payload, ensure_ascii=False)])
    return body.get("fields") or []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--print", action="store_true", help="打印结构摘要")
    args = ap.parse_args()

    cfg = load_field_map(PROJECT_ROOT / "config" / "wecom_fields.json")
    docid = cfg.get("docid") or ""
    if not docid:
        raise SystemExit("config/wecom_fields.json 缺少 docid")

    result: dict = {"docid": docid, "doc_name": cfg.get("doc_name") or "", "sheets": []}
    for sheet in list_sheets(docid):
        title = sheet.get("title") or ""
        if title in SKIP_SHEETS:
            continue
        fields = list_fields(docid, title)
        result["sheets"].append(
            {
                "title": title,
                "sheet_id": sheet.get("sheet_id"),
                "type": sheet.get("type"),
                "record_count": sheet.get("record_count"),
                "field_count": len(fields),
                "fields": fields,
            }
        )

    OUT_PATH.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if args.__dict__.get("print"):
        for s in result["sheets"]:
            print(f"\n=== {s['title']}  rows={s['record_count']}  fields={s['field_count']} ===")
            for f in s["fields"]:
                ftype = (f.get("field_type") or "").replace("FIELD_TYPE_", "")
                prop = f.get(f"property_{ftype.lower()}") or {}
                opts = [o.get("text") for o in (prop.get("options") or [])]
                extra = f" options={opts}" if opts else ""
                print(f"  {f.get('field_title')} | {ftype}{extra}")
    print(f"\n已写入 {OUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
