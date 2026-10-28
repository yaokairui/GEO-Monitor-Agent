#!/usr/bin/env python
"""重建仪表盘图表：数据源 sheet_id 在重建子表后已变。

布局规则（格子单位）：宽 ≤12 列、高按行，xy=[列,行]，行按 4 递增。
用法：.venv/bin/python scripts/rebuild_charts.py
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "scripts"))

from config.settings import get_settings  # noqa: E402
from core.wecom_client import WecomTokenManager  # noqa: E402
import migrate_wecom_doc as M  # noqa: E402

CFG_PATH = PROJECT / "config/wecom_new_doc.json"
DASH = "db_L9Phd0"

# (title, type, 数据源子表, 类别字段, series, x, y, w, h)
CHARTS = [
    ("各 AI 平台抓取信源数", "column", "AI GEO监测信源明细", "抓取AI平台",
     [{"aggregation": "count"}], 0, 0, 6, 4),
    ("信源质量分布", "pie", "AI GEO监测信源明细", "信源质量",
     [{"aggregation": "count"}], 6, 0, 6, 4),
    ("信源平台分布", "bar", "AI GEO监测信源明细", "信源平台名称",
     [{"aggregation": "count"}], 0, 4, 6, 4),
    ("品牌露出状态分布", "pie", "AI GEO监测库", "品牌露出状态",
     [{"aggregation": "count"}], 6, 4, 6, 4),
    ("各 AI 平台监测轮次", "column", "AI GEO监测库", "AI平台",
     [{"aggregation": "count"}], 0, 8, 6, 4),
    ("实体认知质检分布", "pie", "AI GEO监测库", "实体认知质检",
     [{"aggregation": "count"}], 6, 8, 6, 4),
    ("各企业监测统计", "column", "AI GEO监测库", "企业",
     [{"aggregation": "count"}], 0, 12, 6, 4),
    ("GEO效果得分趋势", "line", "每日GEO得分", "日期",
     [{"aggregation": "avg", "field_title": "GEO效果得分"}], 6, 12, 6, 4),
    ("正向露出率趋势", "line", "AI GEO监测库", "监测时间",
     [{"aggregation": "avg", "field_title": "正向露出率值"}], 0, 16, 6, 4),
    ("未提及率趋势", "line", "AI GEO监测库", "监测时间",
     [{"aggregation": "avg", "field_title": "未提及率值"}], 6, 16, 6, 4),
    # 基准线：AI 含金率 <10% 弱、10~30% 中等、>30% 头部（见「含金率分档」列）
    ("AI含金率趋势（基准 10%/30%）", "line", "每日GEO得分", "日期",
     [{"aggregation": "avg", "field_title": "AI含金率"}], 0, 20, 12, 4),
]


def cli_json(args: list[str]) -> dict:
    p = subprocess.run(["wecom-cli", *args], capture_output=True, text=True, timeout=180)
    if p.returncode != 0:
        raise RuntimeError(f"cli 失败: {p.stderr[:200]}")
    return json.loads(p.stdout)


def main() -> int:
    settings = get_settings()
    tok = WecomTokenManager(settings.wecom_corpid, settings.wecom_corpsecret).get()
    cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    url = cfg["url"]
    if not url:
        raise SystemExit("config/wecom_new_doc.json 缺 url")

    # 1. 清掉旧图表
    existing = cli_json(["smartsheet", "charts", "list", "--docid", url,
                         "--sheet-id", DASH]).get("charts") or []
    if existing:
        payload = json.dumps([{"id": c["id"]} for c in existing], ensure_ascii=False)
        r = cli_json(["smartsheet", "charts", "delete", "--docid", url,
                      "--sheet-id", DASH, "--type", "delete", "--charts", payload])
        print(f"已删除旧图表 {len(existing)} 张 (errcode={r.get('errcode')})")

    # 2. 重加（数据源用新 sheet_id）
    charts = []
    for title, ctype, src_title, cat, series, x, y, w, h in CHARTS:
        sid = cfg["sheet_by_title"].get(src_title)
        if not sid:
            print(f"[跳过] {title}: 缺子表 {src_title}")
            continue
        charts.append({
            "title": title, "type": ctype, "datasource": sid,
            "category": {"field_title": cat}, "series": series,
            "layout": {"xy": [x, y], "width_height": [w, h]},
        })
    r = cli_json(["smartsheet", "charts", "add", "--docid", url, "--sheet-id", DASH,
                  "--type", "add", "--charts", json.dumps(charts, ensure_ascii=False)])
    print(f"已添加图表 {len(r.get('charts') or [])} 张 (errcode={r.get('errcode')})")
    for c in r.get("charts") or []:
        print("  -", c.get("title"), c.get("type"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
