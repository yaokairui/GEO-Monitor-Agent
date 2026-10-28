#!/usr/bin/env python
"""企微智能表配置维护脚本（用 wecom-cli 子进程，不污染项目 venv）。

子命令：
  resync-seq    按表内真实最大值重设顺序号起始值
  show-options  列出两张目标表的单选字段选项，便于排查「找不到选项」

用法示例：
  python scripts/wecom_setup.py resync-seq
  python scripts/wecom_setup.py show-options
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FIELDS_FILE = PROJECT_ROOT / "config" / "wecom_fields.json"

# 默认 docid（与 settings.write_backend 配置无关；写在脚本里方便就地改）
DEFAULT_DOCID = "s3_AGYAYngEAG0CN7a6rY6dkRT61sd93_a"
DEFAULT_RECORD_SHEET = "8qqw08"  # AI GEO监测库
DEFAULT_SOURCE_SHEET = "gKu2rV"  # AI GEO监测信源明细


def run_wecom(args: list[str]) -> dict:
    """调一次 wecom-cli，解析 JSON 返回。"""
    proc = subprocess.run(
        ["wecom-cli", "smartsheet", *args],
        capture_output=True, text=True, check=True, encoding="utf-8",
    )
    return json.loads(proc.stdout)


def _max_code(rows: list[dict], field: str, prefix: str) -> int:
    pat = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
    best = 0
    for r in rows:
        code = str(r.get(field) or "")
        m = pat.match(code)
        if m and m.group(1).isdigit():
            best = max(best, int(m.group(1)))
    return best


def cmd_resync_seq(args) -> int:
    fields_file = Path(args.fields_file) if args.fields_file else DEFAULT_FIELDS_FILE
    if not fields_file.exists():
        print(f"✘ 字段映射文件不存在: {fields_file}", file=sys.stderr)
        return 1

    cfg = json.loads(fields_file.read_text(encoding="utf-8"))
    docid = cfg.get("docid") or args.docid or DEFAULT_DOCID
    record_sheet = cfg.get("record_sheet_id") or args.record_sheet or DEFAULT_RECORD_SHEET
    source_sheet = cfg.get("source_sheet_id") or args.source_sheet or DEFAULT_SOURCE_SHEET

    # records query 只收 --docid + --sql（表名写在 SQL 里），不像 fields list 那样收 --sheet_id
    print(f"↻ 拉取 {docid} / {record_sheet} 当前最大 监测编号…")
    rec = run_wecom([
        "records", "query", "--docid", docid,
        "--sql", f"SELECT `监测编号` FROM `{record_sheet}` ORDER BY `监测编号` DESC LIMIT 200",
    ])
    rec_rows = (rec.get("values") or [{}])[0].get("rows") or []
    rec_max = _max_code(rec_rows, "监测编号", "GEO")

    print(f"↻ 拉取 {docid} / {source_sheet} 当前最大 明细编号…")
    src = run_wecom([
        "records", "query", "--docid", docid,
        "--sql", f"SELECT `明细编号` FROM `{source_sheet}` ORDER BY `明细编号` DESC LIMIT 200",
    ])
    src_rows = (src.get("values") or [{}])[0].get("rows") or []
    src_max = _max_code(src_rows, "明细编号", "SRC")

    cfg.setdefault("seq_start", {})
    cfg["seq_start"]["monitor"] = rec_max
    cfg["seq_start"]["source"] = src_max
    fields_file.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"✔ seq_start 已更新：monitor={rec_max}  source={src_max}  →  {fields_file}")
    print(f"  下一次跑测将分配 GEO-{rec_max+1:04d} / SRC-{src_max+1:04d}")
    return 0


def cmd_show_options(args) -> int:
    cfg = json.loads(DEFAULT_FIELDS_FILE.read_text(encoding="utf-8")) if DEFAULT_FIELDS_FILE.exists() else {}
    docid = cfg.get("docid") or args.docid or DEFAULT_DOCID
    record_sheet = cfg.get("record_sheet_id") or args.record_sheet or DEFAULT_RECORD_SHEET
    source_sheet = cfg.get("source_sheet_id") or args.source_sheet or DEFAULT_SOURCE_SHEET

    for label, sheet in (("AI GEO监测库", record_sheet), ("AI GEO监测信源明细", source_sheet)):
        print(f"\n=== {label} ({sheet}) ===")
        body = run_wecom(["fields", "list", "--docid", docid, "--sheet_id", sheet])
        for f in body.get("fields", []):
            if f.get("field_type") != "single_select":
                continue
            p = f.get("property_single_select") or {}
            opts = [o["text"] for o in p.get("options", [])]
            if_quick = "（可快加）" if p.get("is_quick_add") else "（不可快加）"
            print(f"  {f['field_title']} {if_quick}: {opts}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--docid", help=f"默认 {DEFAULT_DOCID}")
    common.add_argument("--record-sheet", help=f"默认 {DEFAULT_RECORD_SHEET}")
    common.add_argument("--source-sheet", help=f"默认 {DEFAULT_SOURCE_SHEET}")
    common.add_argument("--fields-file", help=f"默认 {DEFAULT_FIELDS_FILE}")

    p_sync = sub.add_parser("resync-seq", parents=[common], help="按表内真实最大值重设顺序号起始")
    p_sync.set_defaults(func=cmd_resync_seq)

    p_show = sub.add_parser("show-options", parents=[common], help="列出单选字段选项")
    p_show.set_defaults(func=cmd_show_options)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
