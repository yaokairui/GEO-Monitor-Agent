"""把企微旧智能表格（成员手工创建）迁移到应用 API 创建的新智能表格。

为什么必须迁移：企微硬限制——应用只能读写「自己创建」的文档，
成员手工创建的文档即使配了「可调用接口的应用」仍返回 301085 invalid docid。
新建后应用拥有完整读写权，且写入可以拿到真实 record_id、支持 update。

数据来源：旧文档用 wecom-cli 读取（那条通道是另一套授权身份，能读）。
目标写入：官方 API（sheet_id + field_title 寻址）。

用法：
    .venv/bin/python scripts/migrate_wecom_doc.py --create    # 建文档 + 子表 + 字段
    .venv/bin/python scripts/migrate_wecom_doc.py --migrate   # 灌数据
    .venv/bin/python scripts/migrate_wecom_doc.py --verify    # 核对行数
    .venv/bin/python scripts/migrate_wecom_doc.py --all       # 依次全跑
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests
from loguru import logger

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import get_settings                    # noqa: E402
from core.wecom_client import WecomTokenManager, load_field_map  # noqa: E402

BASE = "https://qyapi.weixin.qq.com/cgi-bin/wedoc/smartsheet"
# 建文档走 wedoc 而非 smartsheet，单独列出来
CREATE_DOC_URL = "https://qyapi.weixin.qq.com/cgi-bin/wedoc/create_doc"
OLD_SCHEMA = PROJECT_ROOT / "config" / "wecom_old_schema.json"
NEW_DOC = PROJECT_ROOT / "config" / "wecom_new_doc.json"

NEW_DOC_NAME = "美华康辰&赫璞HEPU品牌GEO与AI搜索优化监控系统"

# 子表顺序 + 迁移范围（看板不迁，占位表只建空表）
SHEET_ORDER = [
    "企业知识库",
    "用户问题库",
    "AI GEO监测库",
    "AI GEO监测信源明细",
    "内容库",
    "发布记录",
    "商业转化记录",
]
# 旧表里这三张只有一行「导入的内容仅一行」的系统提示，属于空占位
EMPTY_SHEETS = {"内容库", "发布记录", "商业转化记录"}
EMPTY_SHEET_FIELD = "备注"

# 旧表字段类型（小写）→ 接口要求的 FIELD_TYPE_* 常量
TYPE_MAP = {
    "text": "FIELD_TYPE_TEXT",
    "single_select": "FIELD_TYPE_SINGLE_SELECT",
    "select": "FIELD_TYPE_SELECT",
    "number": "FIELD_TYPE_NUMBER",
    "date_time": "FIELD_TYPE_DATE_TIME",
}
# 关联/公式/自动编号等字段值由表格计算或跳转产生，API 写不进去，不迁移
SKIP_TYPES = {
    "reference", "formula", "auto_number", "created_time", "modified_time",
    "created_user", "modified_user", "lookup", "two_way_link_records",
}

READ_BATCH = 400          # 每次从旧表读多少行
WRITE_BATCH = 200         # 每次往新表写多少行
EXCEL_EPOCH = dt.datetime(1899, 12, 30)


# ---------------------------------------------------------------- 基础工具


def api(token: str, path: str, payload: dict, retry: int = 4) -> dict:
    """调 wedoc 接口；空响应（刚创建的文档尚未就绪）按可重试处理。

    path 以 http 开头时视为完整地址（建文档不在 smartsheet 前缀下）。
    """
    url = path if path.startswith("http") else f"{BASE}/{path}"
    sep = "&" if "?" in url else "?"
    url = f"{url}{sep}access_token={token}"
    last: Exception | None = None
    for attempt in range(retry + 1):
        try:
            resp = requests.post(url, json=payload, timeout=30)
            if not resp.content:
                raise ValueError(f"空响应 status={resp.status_code}")
            body = resp.json()
        except (requests.RequestException, ValueError) as exc:
            last = exc
            logger.warning(f"{path} 第 {attempt + 1} 次失败: {exc}")
            time.sleep(2 * (attempt + 1))
            continue
        if body.get("errcode") == 0:
            return body
        raise RuntimeError(
            f"{path} 失败 errcode={body.get('errcode')} errmsg={body.get('errmsg')}"
        )
    raise RuntimeError(f"{path} 网络异常: {last}")


def cli(args: list[str]) -> dict:
    proc = subprocess.run(
        ["wecom-cli", *args], capture_output=True, text=True, timeout=180
    )
    if proc.returncode != 0:
        raise RuntimeError(f"wecom-cli 失败: {proc.stderr[:400]}")
    return json.loads(proc.stdout)


def excel_serial_to_datetime(serial: float) -> dt.datetime:
    """企微日期字段读回来是 Excel 序列号，换算成挂钟时间（本地时区）。"""
    return EXCEL_EPOCH + dt.timedelta(days=float(serial))


def excel_serial_to_ms(serial: float) -> str:
    """Excel 序列号 → 毫秒时间戳字符串。

    官方 CellValue 规范：日期(FIELD_TYPE_DATE_TIME) 的单元格值类型是
    「string(以毫秒为单位的unix时间戳)」。按本地时区解析，保证写进去的
    挂钟时间和旧表看到的一致。
    """
    moment = excel_serial_to_datetime(serial)
    return str(int(round(moment.timestamp() * 1000)))


def build_spec() -> list[dict]:
    """从旧表结构 JSON 生成新表规格（去掉关联/公式等不可写字段）。"""
    schema = json.loads(OLD_SCHEMA.read_text(encoding="utf-8"))
    by_title = {s["title"]: s for s in schema["sheets"]}

    specs: list[dict] = []
    for title in SHEET_ORDER:
        if title in EMPTY_SHEETS:
            specs.append(
                {
                    "title": title,
                    "fields": [{"field_title": EMPTY_SHEET_FIELD, "field_type": "FIELD_TYPE_TEXT"}],
                    "source_fields": [],
                    "empty": True,
                }
            )
            continue
        old = by_title.get(title)
        if not old:
            raise SystemExit(f"旧结构里没有子表 {title}，请先跑 dump_wecom_schema.py")
        fields: list[dict] = []
        source_fields: list[str] = []
        for f in old["fields"]:
            raw_type = f.get("field_type") or ""
            if raw_type in SKIP_TYPES or not f.get("field_title"):
                continue
            api_type = TYPE_MAP.get(raw_type)
            if not api_type:
                continue
            lower = raw_type.lower()
            item: dict[str, Any] = {
                "field_title": f["field_title"],
                "field_type": api_type,
            }
            prop = f.get(f"property_{lower}") or {}
            if lower in ("single_select", "select"):
                options = [
                    {"text": o.get("text"), "style": int(o.get("style") or 1)}
                    for o in (prop.get("options") or [])
                    if o.get("text")
                ]
                item[f"property_{lower}"] = {"is_quick_add": True, "options": options}
            elif lower == "date_time":
                item["property_date_time"] = {"format": "yyyy-mm-dd hh:mm", "auto_fill": False}
            elif lower == "number":
                # 不传 property_number 会报 2022017，两个子字段都必填
                item["property_number"] = {"decimal_places": 0, "use_separate": False}
            fields.append(item)
            source_fields.append(f["field_title"])
        specs.append(
            {"title": title, "fields": fields, "source_fields": source_fields, "empty": False}
        )
    return specs


# ---------------------------------------------------------------- 建文档


def fill_fields(token: str, cfg: dict, specs: list[dict]) -> None:
    """幂等补字段：对比已有字段，只补缺的（add_sheet 的 fields 参数不生效时用）。"""
    for spec in specs:
        title = spec["title"]
        sheet_id = cfg["sheet_by_title"][title]
        body = api(token, "get_fields", {"docid": cfg["docid"], "sheet_id": sheet_id})
        existing = {f["field_title"] for f in (body.get("fields") or [])}
        missing = [f for f in spec["fields"] if f["field_title"] not in existing]
        if not missing:
            print(f"  {title}: 字段已齐（{len(existing)} 个）")
            continue
        api(token, "add_fields", {
            "docid": cfg["docid"], "sheet_id": sheet_id, "fields": missing,
        })
        print(f"  {title}: 补 {len(missing)} 个字段（原有 {len(existing)} 个）")
        time.sleep(0.3)


def prune_fields(token: str, cfg: dict, specs: list[dict]) -> None:
    """删掉新建子表自带的默认列（「智能表列」），只保留规格里的字段。"""
    for spec in specs:
        title = spec["title"]
        sheet_id = cfg["sheet_by_title"][title]
        body = api(token, "get_fields", {"docid": cfg["docid"], "sheet_id": sheet_id})
        fields = body.get("fields") or []
        keep = {f["field_title"] for f in spec["fields"]}
        drop = [f for f in fields if f["field_title"] not in keep]
        if not drop:
            continue
        api(token, "delete_fields", {
            "docid": cfg["docid"], "sheet_id": sheet_id,
            "field_ids": [f["field_id"] for f in drop],
        })
        print(f"  {title}: 删除默认列 {[f['field_title'] for f in drop]}")
        time.sleep(0.3)


def create_doc(token: str, specs: list[dict], docid: str = "") -> dict:
    """建文档 + 7 张子表。docid 非空时复用已建文档（断点续跑）。"""
    if docid:
        url = ""
        print(f"复用已有文档 docid={docid}")
    else:
        body = api(token, "create_doc", {"doc_type": 10, "doc_name": NEW_DOC_NAME})
        docid = body["docid"]
        url = body.get("url") or ""
        # 立即落盘，避免后续步骤失败后找不到 docid
        NEW_DOC.write_text(
            json.dumps(
                {"docid": docid, "doc_name": NEW_DOC_NAME, "url": url, "sheet_by_title": {}},
                ensure_ascii=False, indent=2,
            ),
            encoding="utf-8",
        )
        print(f"文档已创建 docid={docid}")
        print(f"访问链接 {url}")
        time.sleep(3)          # 新建文档需要一点时间才可读

    sheets = api(token, "get_sheet", {"docid": docid}).get("sheet_list") or []
    existing_by_title = {s["title"]: s["sheet_id"] for s in sheets}
    spec_titles = {s["title"] for s in specs}
    # 只剩不在目标结构里的子表才需要删（一般是 create_doc 自带的「智能表1」）
    default_ids = [s["sheet_id"] for s in sheets if s["title"] not in spec_titles]
    print(f"已有子表 {list(existing_by_title)}；待清理默认子表 {default_ids}")

    mapping: dict[str, str] = {}
    for spec in specs:
        if spec["title"] in existing_by_title:      # 断点续跑：复用已建的
            mapping[spec["title"]] = existing_by_title[spec["title"]]
            print(f"  复用子表 {spec['title']} → {mapping[spec['title']]}")
            continue
        # 标题必须放在 properties 里；顶层的 title / sheet_title 都会被忽略
        payload = {"docid": docid, "properties": {"title": spec["title"]}}
        out = api(token, "add_sheet", payload)
        sheet_id = (out.get("properties") or {}).get("sheet_id") or ""
        if not sheet_id:
            raise RuntimeError(f"子表 {spec['title']} 创建失败: {out}")
        mapping[spec["title"]] = sheet_id
        print(f"  子表 {spec['title']} → {sheet_id}（{len(spec['fields'])} 个字段）")
        time.sleep(0.3)

    # add_sheet 的 fields 参数实测不生效，统一用 add_fields 补齐（幂等）
    fill_fields(token, {"docid": docid, "sheet_by_title": mapping}, specs)
    # 新建子表自带一列「智能表列」，按规格清掉
    prune_fields(token, {"docid": docid, "sheet_by_title": mapping}, specs)

    # 删掉默认子表（至少保留一个子表，此时已有 7 张）
    for sid in default_ids:
        try:
            api(token, "delete_sheet", {"docid": docid, "sheet_id": sid})
            print(f"  已删除默认子表 {sid}")
        except RuntimeError as exc:
            print(f"  [警告] 默认子表 {sid} 删除失败（不影响使用）: {exc}")

    cfg = {
        "docid": docid,
        "doc_name": NEW_DOC_NAME,
        "url": url,
        "sheet_by_title": mapping,
        "created_at": dt.datetime.now().isoformat(timespec="seconds"),
    }
    NEW_DOC.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"映射已写入 {NEW_DOC}")
    return cfg


# ---------------------------------------------------------------- 灌数据


def read_old_rows(sheet_title: str, fields: list[str]) -> list[dict]:
    """用 CLI 分页读旧表（SQL 通道返回的是原生标量，比 CellValue 好处理）。"""
    if not fields:
        return []
    cols = ",".join(f"`{f}`" for f in fields)
    rows: list[dict] = []
    offset = 0
    while True:
        sql = f"SELECT {cols} FROM `{sheet_title}` LIMIT {READ_BATCH} OFFSET {offset}"
        # 注意：旧文档 docid 必须从 old_schema 取——wecom_fields.json 已指向新文档（dc 形态，CLI 不认）
        old_docid = json.loads(
            (PROJECT_ROOT / "config" / "wecom_old_schema.json").read_text(encoding="utf-8")
        )["docid"]
        body = cli(["smartsheet", "records", "query", "--docid", old_docid,
                    "--sql", sql])
        values = body.get("values") or []
        if not values:
            break
        page = values[0] if isinstance(values[0], dict) else json.loads(values[0])
        batch = page.get("rows") or []
        rows.extend(batch)
        if len(batch) < READ_BATCH:
            break
        offset += len(batch)
        time.sleep(0.2)
    return rows


def option_map(token: str, docid: str, sheet_id: str) -> dict[str, dict[str, str]]:
    """新表字段 → {选项文本: 选项ID}，写单选时用 id 更稳。"""
    body = api(token, "get_fields", {"docid": docid, "sheet_id": sheet_id})
    out: dict[str, dict[str, str]] = {}
    for f in body.get("fields") or []:
        ftype = (f.get("field_type") or "").lower().replace("field_type_", "")
        prop = f.get(f"property_{ftype}") or {}
        out[f["field_title"]] = {
            (o.get("text") or ""): (o.get("id") or "")
            for o in (prop.get("options") or [])
        }
    return out


def convert_row(row: dict, spec_fields: list[dict], opts: dict[str, dict[str, str]]) -> dict:
    values: dict[str, Any] = {}
    for f in spec_fields:
        title = f["field_title"]
        if title not in row:
            continue
        raw = row.get(title)
        if raw is None or raw == "" or raw == []:
            continue
        ftype = f["field_type"].lower().replace("field_type_", "")
        if ftype in ("single_select", "select"):
            items = raw if isinstance(raw, list) else [raw]
            out = []
            for item in items:
                text = str(item).strip()
                if not text:
                    continue
                oid = (opts.get(title) or {}).get(text) or ""
                out.append({"id": oid, "text": text} if oid else {"text": text})
            if out:
                values[title] = out
        elif ftype == "number":
            try:
                values[title] = float(raw)
            except (TypeError, ValueError):
                continue
        elif ftype == "date_time":
            # 官方规范：日期字段值必须是「毫秒时间戳字符串」。
            # 实测传浮点序列号 / 数字 / "yyyy-mm-dd hh:mm:ss" 都会静默丢值
            # （errcode 0 但单元格为空），只有 ms 字符串能真正落库。
            try:
                values[title] = excel_serial_to_ms(raw)
            except (TypeError, ValueError, OSError):
                continue
        elif ftype == "checkbox":
            text = str(raw).strip().lower()
            values[title] = text in ("1", "true", "是", "yes")
        else:
            # 文本字段必须用 CellTextValue 结构，纯字符串会被静默丢弃
            values[title] = [{"type": "text", "text": str(raw)}]
    return values


def wipe(token: str, cfg: dict, specs: list[dict]) -> None:
    """清空各子表记录（仅重灌前使用；不动字段结构）。"""
    docid = cfg["docid"]
    for spec in specs:
        if spec["empty"]:
            continue
        title = spec["title"]
        sheet_id = cfg["sheet_by_title"][title]
        total = 0
        while True:
            body = api(token, "get_records", {
                "docid": docid, "sheet_id": sheet_id, "limit": 200,
            })
            ids = [r["record_id"] for r in (body.get("records") or [])]
            if not ids:
                break
            api(token, "delete_records", {
                "docid": docid, "sheet_id": sheet_id,
                "record_ids": ids,
            })
            total += len(ids)
            print(f"[{title}] 已删除 {total}", flush=True)
            time.sleep(0.3)
        print(f"[{title}] 清空完成，共删除 {total} 条")


def migrate(token: str, cfg: dict, specs: list[dict]) -> None:
    docid = cfg["docid"]
    schema = json.loads(OLD_SCHEMA.read_text(encoding="utf-8"))
    old_counts = {s["title"]: s.get("record_count") or 0 for s in schema["sheets"]}
    for spec in specs:
        title = spec["title"]
        sheet_id = cfg["sheet_by_title"][title]
        if spec["empty"]:
            print(f"[{title}] 空占位子表，跳过灌数据")
            continue
        # 断点续跑：已有数据的表直接跳过，避免重复灌入
        cur = api(token, "get_records", {"docid": docid, "sheet_id": sheet_id, "limit": 1})
        done = cur.get("total") or 0
        if done > 0:
            print(f"[{title}] 已有 {done} 行，跳过")
            if done != old_counts.get(title):
                print(f"  [警告] 与旧表 {old_counts.get(title)} 行不一致，请手动核对")
            continue
        rows = read_old_rows(title, spec["source_fields"])
        print(f"[{title}] 读到 {len(rows)} 行")
        if not rows:
            continue
        opts = option_map(token, docid, sheet_id)
        prepared = [convert_row(r, spec["fields"], opts) for r in rows]
        prepared = [p for p in prepared if p]
        written = 0
        for i in range(0, len(prepared), WRITE_BATCH):
            chunk = prepared[i:i + WRITE_BATCH]
            api(token, "add_records", {
                "docid": docid, "sheet_id": sheet_id,
                "records": [{"values": c} for c in chunk],
            })
            written += len(chunk)
            print(f"  已写入 {written}/{len(prepared)}", flush=True)
            time.sleep(0.3)


# ---------------------------------------------------------------- 校验


def verify(token: str, cfg: dict, specs: list[dict]) -> int:
    bad = 0
    schema = json.loads(OLD_SCHEMA.read_text(encoding="utf-8"))
    old_counts = {s["title"]: s.get("record_count") or 0 for s in schema["sheets"]}
    for spec in specs:
        title = spec["title"]
        sheet_id = cfg["sheet_by_title"][title]
        body = api(token, "get_records", {"docid": cfg["docid"], "sheet_id": sheet_id, "limit": 1})
        new_count = body.get("total")
        expect = 0 if spec["empty"] else old_counts.get(title, 0)
        flag = "OK" if new_count == expect else "差异"
        if new_count != expect:
            bad += 1
        print(f"{title:22s} 旧 {expect:5d} → 新 {new_count:5d}  {flag}")
    return bad


# ---------------------------------------------------------------- 入口


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--create", action="store_true")
    ap.add_argument("--wipe", action="store_true", help="清空记录后重灌")
    ap.add_argument("--migrate", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--docid", default="", help="复用已创建的文档（断点续跑）")
    args = ap.parse_args()
    if not any([args.create, args.migrate, args.verify, args.all, args.wipe]):
        ap.print_help()
        return 1

    settings = get_settings()
    tokens = WecomTokenManager(settings.wecom_corpid, settings.wecom_corpsecret)
    token = tokens.get()
    specs = build_spec()

    if args.create or args.all:
        cfg = create_doc(token, specs, docid=args.docid)
    elif NEW_DOC.exists():
        cfg = json.loads(NEW_DOC.read_text(encoding="utf-8"))
    else:
        raise SystemExit("尚未创建新文档，先跑 --create")

    if args.wipe:
        wipe(token, cfg, specs)
    if args.migrate or args.all:
        migrate(token, cfg, specs)
    if args.verify or args.all:
        bad = verify(token, cfg, specs)
        print("校验完成" if bad == 0 else f"有 {bad} 张表行数不一致")
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
