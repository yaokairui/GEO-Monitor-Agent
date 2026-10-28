#!/usr/bin/env python
"""计算每日 GEO 效果得分并写入智能表格「每日GEO得分」子表。

得分模型（0-100，按天聚合所有监测记录）——对齐行业三指标（含金率 / 情绪 / 引用源）：
  AI含金率分 (35)   被提及（露出≠未提及）占比 × 35
                   分档基准：＜10% 弱、10~30% 中等、＞30% 头部
  情绪正面分 (35)  已提及记录中「首位推荐 / 包含推荐」占比 × 35
  引用源分   (30)  关联信源 高=1 / 中=0.5 加权占比 × 30
  实体认知加分 (+5) 质检=准确识别为出品/子品牌 占比 × 5
  GEO效果得分 = 前三项 + 实体加分，封顶 100

幂等：每次全量重算并覆盖子表。跑测后由 auto_run_inner.sh 自动调用。
用法：.venv/bin/python scripts/update_daily_scores.py
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "scripts"))

from config.settings import get_settings  # noqa: E402
from core.cellvalue import cell_number, cell_text  # noqa: E402
from core.wecom_client import WecomTokenManager  # noqa: E402
import migrate_wecom_doc as M  # noqa: E402

CFG_PATH = PROJECT / "config/wecom_new_doc.json"
FIELDS_PATH = PROJECT / "config/wecom_fields.json"
SCORE_SHEET = "每日GEO得分"

SCORE_FIELDS = [
    {"field_title": "日期", "field_type": "FIELD_TYPE_DATE_TIME",
     "property_date_time": {"format": "yyyy-mm-dd", "auto_fill": False}},
    {"field_title": "监测轮次数", "field_type": "FIELD_TYPE_NUMBER",
     "property_number": {"decimal_places": 0, "use_separate": False}},
    {"field_title": "GEO效果得分", "field_type": "FIELD_TYPE_NUMBER",
     "property_number": {"decimal_places": 1, "use_separate": False}},
    {"field_title": "AI含金率", "field_type": "FIELD_TYPE_NUMBER",
     "property_number": {"decimal_places": 4, "use_separate": False}},
    {"field_title": "含金率分档", "field_type": "FIELD_TYPE_SINGLE_SELECT",
     "property_single_select": {"is_quick_add": True,
                                "options": [{"text": t, "style": 1}
                                            for t in ("弱", "中等", "头部")]}},
    {"field_title": "情绪正面率", "field_type": "FIELD_TYPE_NUMBER",
     "property_number": {"decimal_places": 4, "use_separate": False}},
    {"field_title": "引用源质量", "field_type": "FIELD_TYPE_NUMBER",
     "property_number": {"decimal_places": 4, "use_separate": False}},
    {"field_title": "实体认知加分", "field_type": "FIELD_TYPE_NUMBER",
     "property_number": {"decimal_places": 2, "use_separate": False}},
    {"field_title": "平均评估得分", "field_type": "FIELD_TYPE_NUMBER",
     "property_number": {"decimal_places": 2, "use_separate": False}},
]

POSITIVE = {"首位推荐", "包含推荐"}
WEIGHT_SOURCE = {"高": 1.0, "中": 0.5, "低": 0.0}


def tier(rate: float) -> str:
    """含金率分档：<10% 弱、10~30% 中等、>30% 头部。"""
    if rate < 0.10:
        return "弱"
    if rate <= 0.30:
        return "中等"
    return "头部"


def txt(v) -> str:
    if isinstance(v, list):
        return " ".join(str(x.get("text", "")) for x in v if isinstance(x, dict)).strip()
    return str(v or "").strip()


def fetch_all(tok, docid, sheet_id, fields=None):
    rows, off = [], 0
    body = {"docid": docid, "sheet_id": sheet_id, "limit": 200}
    if fields:
        body["field_titles"] = fields
    while True:
        b = M.api(tok, "get_records", {**body, "offset": off})
        rs = b.get("records") or []
        rows += rs
        if len(rs) < 200:
            break
        off += len(rs)
    return rows


def ensure_sheet(tok, docid: str, cfg: dict) -> str:
    sid = cfg["sheet_by_title"].get(SCORE_SHEET)
    if sid:
        try:
            M.api(tok, "get_fields", {"docid": docid, "sheet_id": sid})
            return sid
        except RuntimeError:
            pass
    out = M.api(tok, "add_sheet", {"docid": docid, "properties": {"title": SCORE_SHEET}})
    sid = (out.get("properties") or {}).get("sheet_id") or ""
    time.sleep(1.0)
    # 默认列放最后再删
    M.api(tok, "add_fields", {"docid": docid, "sheet_id": sid,
                              "fields": list(reversed(SCORE_FIELDS))})
    time.sleep(0.5)
    defs = M.api(tok, "get_fields", {"docid": docid, "sheet_id": sid})["fields"]
    dids = [f["field_id"] for f in defs if f["field_title"] == "智能表列"]
    if dids:
        M.api(tok, "delete_fields", {"docid": docid, "sheet_id": sid, "field_ids": dids})
    cfg["sheet_by_title"][SCORE_SHEET] = sid
    CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return sid


def wrap_rows(rows: list[dict], defs: list[dict]) -> list[dict]:
    """业务值 → 官方 CellValue。

    add_records 对形态错误的取值**不报错**，只把单元格留空：
    日期只认毫秒时间戳字符串（int 会被丢弃），单选只认
    [{"id": 选项id, "text": 文本}]（裸文本会被丢弃）。这里按字段定义逐列包装。
    """
    by_title = {f["field_title"]: f for f in defs}
    out = []
    for r in rows:
        vals: dict = {}
        for title, raw in r.items():
            fdef = by_title.get(title)
            if not fdef or raw is None:
                continue
            ftype = str(fdef.get("field_type") or "").upper()
            if ftype == "FIELD_TYPE_DATE_TIME":
                vals[title] = str(int(raw))
            elif ftype == "FIELD_TYPE_SINGLE_SELECT":
                prop = fdef.get("property_single_select") or {}
                opts = {str(o.get("text") or "").strip(): o.get("id")
                        for o in (prop.get("options") or [])}
                oid = opts.get(str(raw).strip())
                if oid:
                    vals[title] = [{"id": oid, "text": str(raw)}]
                else:
                    print(f"   [!] 单选选项不存在，跳过: {title}={raw!r}")
            elif ftype in ("FIELD_TYPE_NUMBER", "FIELD_TYPE_PROGRESS"):
                vals[title] = float(raw)
            else:
                vals[title] = raw
        out.append({"values": vals})
    return out


def compute(tok, docid: str, cfg: dict) -> list[dict]:
    rec_sid = cfg["sheet_by_title"]["AI GEO监测库"]
    src_sid = cfg["sheet_by_title"]["AI GEO监测信源明细"]

    monitors = fetch_all(tok, docid, rec_sid,
                         ["监测编号", "监测时间", "品牌露出状态", "实体认知质检",
                          "自然发现", "评估得分"])
    sources = fetch_all(tok, docid, src_sid, ["AI GEO监测", "信源质量"])

    def day_of(rec):
        ms = rec["values"].get("监测时间")
        try:
            return (dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=int(ms))).date()
        except (TypeError, ValueError):
            return None

    # 监测编号 → 日期，信源按其父记录日期归组
    code_day = {}
    agg: dict[dt.date, dict] = {}
    for rec in monitors:
        v = rec["values"]
        d = day_of(rec)
        if not d:
            continue
        code = txt(v.get("监测编号"))
        if code:
            code_day[code] = d
        a = agg.setdefault(d, {"n": 0, "mentioned": 0, "positive": 0, "entity_ok": 0,
                               "score_sum": 0.0, "score_n": 0})
        a["n"] += 1
        status = txt(v.get("品牌露出状态"))
        if status and status != "未提及":
            a["mentioned"] += 1
            if status in POSITIVE:
                a["positive"] += 1
        if txt(v.get("实体认知质检")) == "准确识别为出品/子品牌":
            a["entity_ok"] += 1
        try:
            a["score_sum"] += float(cell_number(v.get("评估得分")) or 0)
            a["score_n"] += 1
        except (TypeError, ValueError):
            pass

    src_w: dict[dt.date, list[float]] = defaultdict(list)
    for rec in sources:
        v = rec["values"]
        parent = txt(v.get("AI GEO监测"))
        d = code_day.get(parent)
        if d:
            src_w[d].append(WEIGHT_SOURCE.get(txt(v.get("信源质量")), 0.0))

    out = []
    for d in sorted(agg):
        a = agg[d]
        n = max(a["n"], 1)
        mention_rate = a["mentioned"] / n                      # AI 含金率
        pos_rate = (a["positive"] / a["mentioned"]) if a["mentioned"] else 0.0
        ws = src_w.get(d, [])
        src_score = (sum(ws) / len(ws)) if ws else 0.0         # 引用源质量
        entity_bonus = a["entity_ok"] / n * 5                  # 实体认知加分（最多 +5）
        total = min(100.0, mention_rate * 35 + pos_rate * 35 + src_score * 30 + entity_bonus)
        out.append({
            "日期": int(dt.datetime(d.year, d.month, d.day).timestamp() * 1000),
            "监测轮次数": a["n"],
            "GEO效果得分": round(total, 1),
            "AI含金率": round(mention_rate, 4),
            "含金率分档": tier(mention_rate),
            "情绪正面率": round(pos_rate, 4),
            "引用源质量": round(src_score, 4),
            "实体认知加分": round(entity_bonus, 2),
            "平均评估得分": round(a["score_sum"] / a["score_n"], 2) if a["score_n"] else None,
        })
    return out


def main() -> int:
    settings = get_settings()
    tok = WecomTokenManager(settings.wecom_corpid, settings.wecom_corpsecret).get()
    cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    docid = cfg["docid"]

    # 字段结构变了就整表重建（覆盖式重算，历史行无保留价值）
    old_sid = cfg["sheet_by_title"].get(SCORE_SHEET)
    if old_sid:
        try:
            titles = {f["field_title"] for f in
                      M.api(tok, "get_fields", {"docid": docid, "sheet_id": old_sid})["fields"]}
            if "AI含金率" not in titles:
                M.api(tok, "delete_sheet", {"docid": docid, "sheet_id": old_sid})
                cfg["sheet_by_title"].pop(SCORE_SHEET)
                CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
                time.sleep(0.5)
        except RuntimeError:
            cfg["sheet_by_title"].pop(SCORE_SHEET, None)

    sid = ensure_sheet(tok, docid, cfg)
    rows = compute(tok, docid, cfg)
    defs = M.api(tok, "get_fields", {"docid": docid, "sheet_id": sid})["fields"]
    records = wrap_rows(rows, defs)
    # 覆盖式写入：清空旧记录
    old = fetch_all(tok, docid, sid, ["日期"])
    if old:
        for i in range(0, len(old), 100):
            M.api(tok, "delete_records",
                  {"docid": docid, "sheet_id": sid,
                   "record_ids": [r["record_id"] for r in old[i:i + 100]]})
            time.sleep(0.2)
    for i in range(0, len(records), 100):
        M.api(tok, "add_records", {"docid": docid, "sheet_id": sid,
                                   "records": records[i:i + 100]})
        time.sleep(0.2)
    total = M.api(tok, "get_records", {"docid": docid, "sheet_id": sid, "limit": 1}).get("total")
    print(f"每日GEO得分已更新：{len(rows)} 天，落库 {total}")
    for r in rows[-5:]:
        print(f"  {dt.datetime.fromtimestamp(r['日期'] / 1000):%Y-%m-%d} "
              f"得分={r['GEO效果得分']} (含金{r['AI含金率']:.1%}/{r['含金率分档']}"
              f"/情绪{r['情绪正面率']:.1%}/引用源{r['引用源质量']:.2f}"
              f"/认知+{r['实体认知加分']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
