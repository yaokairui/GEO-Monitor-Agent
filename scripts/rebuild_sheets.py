#!/usr/bin/env python
"""重建新文档的 7 张子表：按旧表字段顺序重建 + 重灌数据。

背景：add_fields 是倒序插入（后加的排在前面），首轮迁移字段顺序全反，
且没有改字段顺序的 API，只能删表重建。本脚本：
  1. 快照每张子表当前字段定义（含选项 text/style）
  2. 删表 → 重建 → add_fields（按旧表顺序、列表反转提交抵消倒序插入）
  3. 校验字段顺序，不对则逐个反转重试
  4. 从旧表重灌数据（read_old_rows + convert_row）
  5. 更新 config/wecom_new_doc.json 与 config/wecom_fields.json

用法：.venv/bin/python scripts/rebuild_sheets.py [--only 子表名]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "scripts"))

from config.settings import get_settings  # noqa: E402
from core.wecom_client import WecomTokenManager  # noqa: E402
import migrate_wecom_doc as M  # noqa: E402

CFG_PATH = PROJECT / "config/wecom_new_doc.json"
FIELDS_PATH = PROJECT / "config/wecom_fields.json"
OLD_SCHEMA = PROJECT / "config/wecom_old_schema.json"

# CLI 偶发瞬时失败（空 stderr、非零退出码），加重试
_orig_cli = M.cli
def cli_retry(args, tries=4):
    last = None
    for i in range(tries):
        try:
            return _orig_cli(args)
        except RuntimeError as exc:
            last = exc
            time.sleep(2 * (i + 1))
    raise last
M.cli = cli_retry

# 与迁移脚本一致的建表顺序
SHEET_ORDER = ["企业知识库", "用户问题库", "AI GEO监测库", "AI GEO监测信源明细",
               "内容库", "发布记录", "商业转化记录"]


def snapshot_fields(tok, docid: str, sheet_id: str) -> list[dict]:
    """抓当前字段定义，剥掉 option id（重建后 id 会变）。"""
    out = []
    for f in M.api(tok, "get_fields", {"docid": docid, "sheet_id": sheet_id})["fields"]:
        ftype = f["field_type"]
        item = {"field_title": f["field_title"], "field_type": ftype}
        lower = ftype.replace("FIELD_TYPE_", "").lower()
        prop = f.get(f"property_{lower}")
        if isinstance(prop, dict):
            prop = json.loads(json.dumps(prop, ensure_ascii=False))  # deep copy
            for opt in (prop.get("options") or []):
                opt.pop("id", None)
            item[f"property_{lower}"] = prop
        out.append(item)
    return out


OLD_DOCID = "s3_AGYAYngEAG0CN7a6rY6dkRT61sd93_a"
OLD_SHEET_IDS = {"企业知识库": "mn8PS3", "用户问题库": "fW9yzU", "AI GEO监测库": "8qqw08",
                 "AI GEO监测信源明细": "gKu2rV", "内容库": "RRqqia",
                 "发布记录": "x8WrJz", "商业转化记录": "SzvUue"}


def snapshot_from_old(title: str) -> list[dict]:
    """当前表已删时的兜底：从旧文档抓字段定义。"""
    out = []
    for f in M.cli(["smartsheet", "fields", "list", "--docid", OLD_DOCID,
                    "--sheet-id", OLD_SHEET_IDS[title]]).get("fields") or []:
        ftype = f.get("field_type") or ""
        api_type = M.TYPE_MAP.get(ftype)
        if not api_type or ftype in M.SKIP_TYPES or not f.get("field_title"):
            continue
        item = {"field_title": f["field_title"], "field_type": api_type}
        lower = ftype.lower()
        prop = f.get(f"property_{lower}")
        if isinstance(prop, dict):
            prop = json.loads(json.dumps(prop, ensure_ascii=False))
            for opt in (prop.get("options") or []):
                opt.pop("id", None)
            item[f"property_{lower}"] = prop
        out.append(item)
    return out


def create_sheet_with_order(tok, docid: str, title: str, fields: list[dict]) -> str:
    """建表并按给定顺序加字段；add_fields 倒序插入，提交反转列表抵消。"""
    out = M.api(tok, "add_sheet", {"docid": docid, "properties": {"title": title}})
    sheet_id = (out.get("properties") or {}).get("sheet_id") or ""
    if not sheet_id:
        raise RuntimeError(f"子表 {title} 创建失败: {out}")
    time.sleep(1.0)
    # 先加字段（倒序插入：提交反转列表抵消），最后再删默认列——
    # 刚建表就 delete_fields 会报 2000055（服务端未就绪）
    rev = list(reversed(fields))
    M.api(tok, "add_fields", {"docid": docid, "sheet_id": sheet_id, "fields": rev})
    time.sleep(0.5)
    for _ in range(3):
        try:
            defs = M.api(tok, "get_fields", {"docid": docid, "sheet_id": sheet_id})["fields"]
            default_ids = [f["field_id"] for f in defs if f["field_title"] == "智能表列"]
            if not default_ids:
                break
            M.api(tok, "delete_fields", {"docid": docid, "sheet_id": sheet_id,
                                         "field_ids": default_ids})
            break
        except RuntimeError as exc:
            print(f"   [!] 删默认列失败，重试: {exc}")
            time.sleep(2)
    return sheet_id


def check_order(tok, docid: str, sheet_id: str, want: list[str]) -> list[str]:
    got = [f["field_title"] for f in
           M.api(tok, "get_fields", {"docid": docid, "sheet_id": sheet_id})["fields"]]
    return got


def main() -> int:
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1]

    settings = get_settings()
    tok = WecomTokenManager(settings.wecom_corpid, settings.wecom_corpsecret).get()
    cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    docid = cfg["docid"]
    old_order = {s["title"]: [f["field_title"] for f in s["fields"]]
                 for s in json.loads(OLD_SCHEMA.read_text(encoding="utf-8"))["sheets"]}

    # 旧表数据提前读好（删表不影响旧文档）
    specs = {s["title"]: s for s in M.build_spec()}

    for title in SHEET_ORDER:
        if only and title != only:
            continue
        sid = cfg["sheet_by_title"][title]
        print(f"== {title} ({sid})")
        # 1. 快照字段（表可能已被上次失败删掉 → 兜底读旧文档）
        try:
            cur = snapshot_fields(tok, docid, sid)
        except RuntimeError:
            print("   当前表不存在，从旧文档抓字段定义")
            cur = snapshot_from_old(title)
        cur_titles = [f["field_title"] for f in cur]
        want = [t for t in old_order.get(title, []) if t in cur_titles]
        want += [t for t in cur_titles if t not in want]
        by_title = {f["field_title"]: f for f in cur}
        fields = [by_title[t] for t in want]

        # 2. 删表重建（表可能已不存在）
        try:
            M.api(tok, "delete_sheet", {"docid": docid, "sheet_id": sid})
        except RuntimeError as exc:
            print(f"   [i] 旧表删除跳过: {str(exc)[:80]}")
        time.sleep(0.5)
        new_sid = create_sheet_with_order(tok, docid, title, fields)

        # 3. 校验顺序
        got = check_order(tok, docid, new_sid, want)
        if got != want:
            print(f"   [!] 顺序仍不符，反转单加重试 got={got}")
            # 兜底：删表再来，逐个倒序加
            M.api(tok, "delete_sheet", {"docid": docid, "sheet_id": new_sid})
            time.sleep(0.5)
            out = M.api(tok, "add_sheet", {"docid": docid, "properties": {"title": title}})
            new_sid = (out.get("properties") or {}).get("sheet_id")
            defs = M.api(tok, "get_fields", {"docid": docid, "sheet_id": new_sid})["fields"]
            dids = [f["field_id"] for f in defs if f["field_title"] == "智能表列"]
            if dids:
                M.api(tok, "delete_fields", {"docid": docid, "sheet_id": new_sid,
                                             "field_ids": dids})
            for f in reversed(fields):
                M.api(tok, "add_fields", {"docid": docid, "sheet_id": new_sid,
                                          "fields": [f]})
                time.sleep(0.2)
            got = check_order(tok, docid, new_sid, want)
            if got != want:
                raise RuntimeError(f"{title} 顺序修不对: {got}")
        print(f"   重建 {new_sid}，字段 {len(got)} 个，顺序 OK")

        cfg["sheet_by_title"][title] = new_sid
        CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                            encoding="utf-8")

        # 4. 重灌数据
        spec = specs[title]
        if spec.get("empty"):
            print("   空占位表，不灌数据")
            continue
        rows = M.read_old_rows(title, spec["source_fields"])
        opts = M.option_map(tok, docid, new_sid)
        batch = []
        for r in rows:
            batch.append({"values": M.convert_row(r, spec["fields"], opts)})
            if len(batch) >= M.WRITE_BATCH:
                M.api(tok, "add_records", {"docid": docid, "sheet_id": new_sid,
                                           "records": batch})
                batch = []
                time.sleep(0.3)
        if batch:
            M.api(tok, "add_records", {"docid": docid, "sheet_id": new_sid,
                                       "records": batch})
        total = M.api(tok, "get_records", {"docid": docid, "sheet_id": new_sid,
                                           "limit": 1}).get("total")
        print(f"   数据 {len(rows)} 行 → 落库 {total}")
        time.sleep(0.5)

    # 5. 重生成字段映射配置
    fields_cfg = json.loads(FIELDS_PATH.read_text(encoding="utf-8"))
    for role, title in (("PROMPT", "用户问题库"), ("RECORD", "AI GEO监测库"),
                        ("SOURCE", "AI GEO监测信源明细"),
                        ("ENTITY", "企业知识库"), ("CONTENT", "内容库")):
        sid = cfg["sheet_by_title"][title]
        fields_cfg["sheet_by_role"][role] = sid
    for key, title in (("record_fields", "AI GEO监测库"),
                       ("source_fields", "AI GEO监测信源明细")):
        sid = cfg["sheet_by_title"][title]
        fields_cfg[key] = {f["field_title"]: f["field_id"] for f in
                           M.api(tok, "get_fields", {"docid": docid, "sheet_id": sid})["fields"]}
    FIELDS_PATH.write_text(json.dumps(fields_cfg, ensure_ascii=False, indent=1),
                           encoding="utf-8")
    print("配置已更新: wecom_new_doc.json / wecom_fields.json")
    print("提醒：图表数据源 sheet_id 已变，需重建仪表盘图表")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
