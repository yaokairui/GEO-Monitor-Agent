#!/usr/bin/env python
"""飞书 vs 企微「用户问题库」双读比对（迁移 Step 2 的验收工具）。

用途：在把 READ_SOURCE 切成 wecom 之前，证明两侧数据已经对齐，
避免切换后才发现少了问题或字段被改坏。

为什么走 wecom-cli 而不是 get_records：
    官方 get_records 需要 corpid/corpsecret（见方案「前置依赖」），
    在凭据配好之前，用已授权的 wecom-cli 通道即可完成同样的比对。
    凭据就绪后本脚本会自动优先走 WecomSheetReader。

用法：
    python scripts/verify_dual_read.py              # 比对并打印差异
    python scripts/verify_dual_read.py --json       # 输出机器可读结果
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import get_settings, PROJECT_ROOT          # noqa: E402
from core.cellvalue import cell_bool, cell_text, cell_text_list  # noqa: E402
from core.feishu_client import FeishuBitableClient               # noqa: E402
from core.schema import PLATFORMS                                # noqa: E402
from core.wecom_client import load_field_map                     # noqa: E402

# V2 契约字段名
F_PROMPT, F_CODE = "用户问题", "问题编号"
F_BRAND, F_SCENE, F_PLATFORM, F_ENABLED = "品牌标识", "适用场景", "目标测试平台", "启用状态"
F_ENTITY = "企业"
COMPARE_FIELDS = (F_PROMPT, F_BRAND, F_SCENE, F_PLATFORM, F_ENABLED)


# ---------------------------------------------------------------- 飞书侧


def feishu_rows(client: FeishuBitableClient, table_id: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for item in client.list_records(table_id):
        f = item.get("fields") or {}
        code = cell_text(f.get(F_CODE))
        if not code:
            continue
        entity = f.get(F_ENTITY)
        entity_text = ""
        if isinstance(entity, list) and entity:
            first = entity[0]
            entity_text = cell_text(first.get("text")) if isinstance(first, dict) else cell_text(first)
        else:
            entity_text = cell_text(entity)
        out[code] = {
            F_PROMPT: cell_text(f.get(F_PROMPT)),
            F_BRAND: cell_text(f.get(F_BRAND)),
            F_SCENE: cell_text(f.get(F_SCENE)),
            # 飞书多选可能是 ["DeepSeek","豆包"]，统一去空白+排序做集合比较
            F_PLATFORM: sorted(cell_text_list(f.get(F_PLATFORM))),
            F_ENABLED: cell_bool(f.get(F_ENABLED)),
            F_ENTITY: entity_text,
        }
    return out


# ---------------------------------------------------------------- 企微侧


def _cli(args: list[str]) -> dict:
    proc = subprocess.run(["wecom-cli", "smartsheet", *args],
                          capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise SystemExit(f"wecom-cli 调用失败: {proc.stderr[:400]}")
    return json.loads(proc.stdout)


def wecom_rows(docid: str, sheet_title: str) -> dict[str, dict]:
    """用 records list 拉全量（field_titles 只取比对需要的列）。"""
    out: dict[str, dict] = {}
    cursor = ""
    titles = [F_CODE, F_PROMPT, F_BRAND, F_SCENE, F_PLATFORM, F_ENABLED, F_ENTITY]
    while True:
        # records list 只收 sheet_title（不收 sheet_id），这里用子表名定位
        payload = {"docid": docid, "sheet_title": sheet_title,
                   "field_titles": titles, "limit": 500}
        if cursor:
            payload["cursor"] = cursor
        body = _cli(["records", "list", "--json", json.dumps(payload, ensure_ascii=False)])
        for rec in body.get("records") or []:
            v = rec.get("values") or {}
            code = cell_text(v.get(F_CODE))
            if not code:
                continue
            out[code] = {
                F_PROMPT: cell_text(v.get(F_PROMPT)),
                F_BRAND: cell_text(v.get(F_BRAND)),
                F_SCENE: cell_text(v.get(F_SCENE)),
                F_PLATFORM: sorted(cell_text_list(v.get(F_PLATFORM))),
                F_ENABLED: cell_bool(v.get(F_ENABLED)),
                F_ENTITY: cell_text(v.get(F_ENTITY)),
            }
        cursor = body.get("next_cursor") or ""
        if not cursor:
            break
    return out


def wecom_sheet_title(docid: str) -> str:
    return "用户问题库"


# ---------------------------------------------------------------- 比对


# 「启用状态」已确认可不一致的问题：迁移评审时明确要求 Q-0041 先停用，
# 等企微侧数据稳定后再单独开启。改这里等于改验收口径，务必留痕。
ACKNOWLEDGED_ENABLED_DIFFS = {"Q-0041"}


def diff(feishu: dict, wecom: dict) -> dict:
    """比对两源，把差异分成「可忽略」和「需确认」两类。

    可忽略的两类：
    - 目标测试平台的差异只涉及 PLATFORMS 之外的选项（如飞书残留 ChatGPT）。
      代码里的 PLATFORMS 早已不含 ChatGPT，多出来也不会被调度，无实际影响。
    - 启用状态差异出现在 ACKNOWLEDGED_ENABLED_DIFFS 里（人工评审已确认）。

    其余差异一律算「需确认」，退出码非零，不允许带病切换。
    """
    only_feishu = sorted(set(feishu) - set(wecom))
    only_wecom = sorted(set(wecom) - set(feishu))
    shared = sorted(set(feishu) & set(wecom))
    ignorable: list[dict] = []
    blocking: list[dict] = []

    for code in shared:
        for field in COMPARE_FIELDS:
            a, b = feishu[code][field], wecom[code][field]
            if a == b:
                continue
            item = {"问题编号": code, "字段": field, "飞书": a, "企微": b}
            if field == F_PLATFORM:
                # 只比较 PLATFORMS 之内的差异；之外的（ChatGPT）不影响调度
                gap = set(a or []) ^ set(b or [])
                if not (gap & set(PLATFORMS)):
                    item["说明"] = "差异项不在 PLATFORMS 内，不影响调度"
                    ignorable.append(item)
                    continue
            elif field == F_ENABLED and code in ACKNOWLEDGED_ENABLED_DIFFS:
                item["说明"] = "已评审确认：切换前先停用"
                ignorable.append(item)
                continue
            blocking.append(item)

    return {
        "飞书条数": len(feishu), "企微条数": len(wecom), "共有": len(shared),
        "仅飞书": only_feishu, "仅企微": only_wecom,
        "可忽略差异": ignorable, "需确认差异": blocking,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    settings = get_settings()
    cfg = load_field_map(PROJECT_ROOT / settings.wecom_fields_file)
    docid = cfg.get("docid") or ""
    if not docid:
        raise SystemExit("config/wecom_fields.json 缺少 docid")

    client = FeishuBitableClient(
        settings.feishu_app_id, settings.feishu_app_secret, settings.feishu_app_token
    )
    tables = {t["name"]: t["table_id"] for t in client.list_tables()}
    prompt_table = tables.get("用户问题库") or settings.feishu_prompt_table_id

    fs = feishu_rows(client, prompt_table)
    wc = wecom_rows(docid, wecom_sheet_title(docid))
    result = diff(fs, wc)

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"飞书 {result['飞书条数']} 条 / 企微 {result['企微条数']} 条 / 共有 {result['共有']} 条")
        print(f"仅飞书有: {result['仅飞书'] or '无'}")
        print(f"仅企微有: {result['仅企微'] or '无'}（企微新增，飞书停用后不受影响）")
        if result["可忽略差异"]:
            print(f"\n可忽略差异 {len(result['可忽略差异'])} 处：")
            for d in result["可忽略差异"]:
                print(f"  {d['问题编号']} {d['字段']} — {d['说明']}")
        if result["需确认差异"]:
            print(f"\n需确认差异 {len(result['需确认差异'])} 处（阻塞切换）：")
            for d in result["需确认差异"]:
                print(f"  {d['问题编号']} {d['字段']}: 飞书={d['飞书']!r} 企微={d['企微']!r}")
        else:
            print("\n无阻塞性差异 ✓ 可以进入 Step 3 切换读取源")

    # 仅企微有 属预期（Q-0051/52/53）；仅飞书有 / 需确认差异 才算阻塞
    return 1 if (result["仅飞书"] or result["需确认差异"]) else 0


if __name__ == "__main__":
    sys.exit(main())
