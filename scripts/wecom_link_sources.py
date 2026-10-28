#!/usr/bin/env python
"""企微智能表「事后补链」脚本。

背景：企微「接收外部数据」Webhook 只能写普通字段，**关联（跳转）字段一律写不进去**。
所以新写入的监测记录只能靠文本业务键（监测编号 / 明细编号）互相指认，
本脚本负责在事后把这些文本键解析成真正的「跳转到对应记录」关联。

推导规则（全部由业务键确切推导，不猜测）：
  1. 监测库  → 信源明细     按 信源明细.`AI GEO监测` = 监测编号 反查（多值）
  2. 监测库  → 用户问题     按 监测库.`用户问题`  = 问题编号 正查（单值）
  3. 监测库  → 企业         按 监测库.`企业`      = 实体编号 正查（单值）
  4. 用户问题库 → 监测       按 监测库.`用户问题` 反查（多值）
  5. 用户问题库 → 企业       按 问题库.`企业`     正查（单值）
  6. 企业知识库 → 监测       按 监测库.`企业`     反查（多值）

「企业知识库 → 用户问题」没有确切来源（企业表本身不记录问题），默认是派生的
（该企业名下所有监测记录涉及过的问题集合），需显式加 --derive-entity-questions 才会写。

用法：
  python scripts/wecom_link_sources.py              # 空跑，只报告待补数量
  python scripts/wecom_link_sources.py --apply      # 真正写入
  python scripts/wecom_link_sources.py --apply --only monitor   # 只补监测库
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 默认值：与 config/wecom_fields.json 同源，写在脚本里方便就地改
DEFAULT_DOCID = "s3_AGYAYngEAG0CN7a6rY6dkRT61sd93_a"
SHEET_RECORD = "8qqw08"    # AI GEO监测库
SHEET_SOURCE = "gKu2rV"    # AI GEO监测信源明细
SHEET_QUESTION = "fW9yzU"  # 用户问题库
SHEET_ENTITY = "mn8PS3"    # 企业知识库

# 关联字段（用字段名写入，key_type=field_title）
F_MONITOR_SOURCES = "关联信源明细_跳转"
F_MONITOR_QUESTION = "关联用户问题_跳转"
F_MONITOR_ENTITY = "关联企业_跳转"
F_QUESTION_MONITOR = "关联监测_跳转"
F_QUESTION_ENTITY = "关联企业_跳转"
F_ENTITY_MONITOR = "关联监测_跳转"
F_ENTITY_QUESTION = "关联用户问题_跳转"

CHUNK = 10  # 实测一次更新超过 ~20 条会被静默截断，10 条最稳


class WeComError(RuntimeError):
    pass


def run_wecom(args: list[str]) -> dict:
    """调一次 wecom-cli smartsheet，返回解析后的 JSON。"""
    proc = subprocess.run(
        ["wecom-cli", "smartsheet", *args],
        capture_output=True, text=True, encoding="utf-8",
    )
    out = proc.stdout or ""
    start = out.find("{")
    if start == -1:
        raise WeComError(f"无 JSON 返回：{out[:200]} / {proc.stderr[:200]}")
    body = json.loads(out[start:])
    if body.get("errcode") not in (0, None):
        raise WeComError(f"errcode={body.get('errcode')} {body.get('errmsg')}")
    return body


def query_rows(docid: str, sheet: str, columns: list[str]) -> list[dict]:
    """用 SQL 拉一批行。注意：SQL 读不到 reference 字段的值（返回空），但不影响文本业务键。"""
    cols = ", ".join(f"`{c}`" for c in ("RECORD_ID", *columns))
    body = run_wecom([
        "records", "query", "--docid", docid,
        "--sql", f"SELECT {cols} FROM `{sheet}`",
    ])
    rows: list[dict] = []
    for block in body.get("values") or []:
        rows.extend(block.get("rows") or [])
    return rows


def ref(ids: list[str]) -> str:
    """把 record_id 列表序列化成关联字段的值（单值也用数组）。"""
    return json.dumps([{"record_id": i} for i in ids], ensure_ascii=False)


def update_chunked(docid: str, sheet: str, label: str, records: list[dict], apply: bool) -> tuple[int, int, int]:
    """分块提交更新，返回 (成功块, 失败块, 写入条数)。"""
    if not records:
        print(f"  {label}: 无需更新")
        return 0, 0, 0
    if not apply:
        print(f"  {label}: 待更新 {len(records)} 条（空跑，未写入）")
        return 0, 0, 0

    ok = fail = written = 0
    for i in range(0, len(records), CHUNK):
        chunk = records[i:i + CHUNK]
        resp = run_wecom(["records", "update", "--json", json.dumps({
            "docid": docid,
            "sheet_id": sheet,
            "type": "update",
            "key_type": "field_title",
            "records": chunk,
        }, ensure_ascii=False)])
        if resp.get("errcode") == 0:
            ok += 1
            written += len(resp.get("records") or chunk)
        else:
            fail += 1
            print(f"    !! 第 {i // CHUNK} 块失败: {resp.get('errcode')} {resp.get('errmsg', '')}")
    print(f"  {label}: 写入 {written}/{len(records)} 条（块 ok={ok} fail={fail}）")
    return ok, fail, written


def build_maps(docid: str) -> dict:
    """拉齐四张表的业务键 → record_id 映射与反查索引。"""
    print("↻ 读取四张表的业务键…")

    monitors = query_rows(docid, SHEET_RECORD, ["监测编号", "用户问题", "企业"])
    sources = query_rows(docid, SHEET_SOURCE, ["明细编号", "AI GEO监测"])
    questions = query_rows(docid, SHEET_QUESTION, ["问题编号", "企业"])
    entities = query_rows(docid, SHEET_ENTITY, ["实体编号"])

    by_monitor_code = {str(r.get("监测编号") or "").strip(): r["RECORD_ID"]
                       for r in monitors if r.get("监测编号")}
    by_question_code = {str(r.get("问题编号") or "").strip(): r["RECORD_ID"]
                        for r in questions if r.get("问题编号")}
    by_entity_code = {str(r.get("实体编号") or "").strip(): r["RECORD_ID"]
                      for r in entities if r.get("实体编号")}

    # 反查索引：监测编号 -> [信源 record_id]
    sources_by_monitor: dict[str, list[str]] = defaultdict(list)
    for r in sources:
        code = str(r.get("AI GEO监测") or "").strip()
        if code and r.get("RECORD_ID"):
            sources_by_monitor[code].append(r["RECORD_ID"])

    # 反查索引：问题编号 -> [监测 record_id]；实体编号 -> [监测 record_id]
    monitors_by_question: dict[str, list[str]] = defaultdict(list)
    monitors_by_entity: dict[str, list[str]] = defaultdict(list)
    questions_by_entity: dict[str, list[str]] = defaultdict(list)
    for r in monitors:
        rid = r.get("RECORD_ID")
        if not rid:
            continue
        q = str(r.get("用户问题") or "").strip()
        e = str(r.get("企业") or "").strip()
        if q:
            monitors_by_question[q].append(rid)
            if e:
                questions_by_entity[e].append(q)  # 派生：该实体被问过的问题
        if e:
            monitors_by_entity[e].append(rid)

    print(f"  映射：监测 {len(by_monitor_code)} / 问题 {len(by_question_code)} / "
          f"实体 {len(by_entity_code)} / 信源 {len(sources)}")

    return {
        "monitors": monitors,
        "questions": questions,
        "entities": entities,
        "by_monitor_code": by_monitor_code,
        "by_question_code": by_question_code,
        "by_entity_code": by_entity_code,
        "sources_by_monitor": sources_by_monitor,
        "monitors_by_question": monitors_by_question,
        "monitors_by_entity": monitors_by_entity,
        "questions_by_entity": questions_by_entity,
    }


def plan_monitor(m: dict) -> list[dict]:
    """监测库的三条关联（同一条记录可能同时命中多个字段，合并成一条更新）。"""
    recs: list[dict] = []
    hit = {"src": [0, 0], "q": [0, 0], "e": [0, 0]}

    for r in m["monitors"]:
        rid = r.get("RECORD_ID")
        code = str(r.get("监测编号") or "").strip()
        if not rid:
            continue
        values = {}

        hit["src"][0] += 1
        src_ids = m["sources_by_monitor"].get(code) or []
        if src_ids:
            hit["src"][1] += 1
            values[F_MONITOR_SOURCES] = ref(src_ids)

        q = str(r.get("用户问题") or "").strip()
        if q:
            hit["q"][0] += 1
            qid = m["by_question_code"].get(q)
            if qid:
                hit["q"][1] += 1
                values[F_MONITOR_QUESTION] = ref([qid])

        e = str(r.get("企业") or "").strip()
        if e:
            hit["e"][0] += 1
            eid = m["by_entity_code"].get(e)
            if eid:
                hit["e"][1] += 1
                values[F_MONITOR_ENTITY] = ref([eid])

        if values:
            recs.append({"record_id": rid, "values": values})

    print(f"  监测→信源 {hit['src'][1]}/{hit['src'][0]} 命中，"
          f"监测→问题 {hit['q'][1]}/{hit['q'][0]}，"
          f"监测→企业 {hit['e'][1]}/{hit['e'][0]}")
    return recs


def main() -> int:
    global CHUNK
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="真正写入（默认空跑）")
    parser.add_argument("--only", choices=["all", "monitor", "question", "entity"],
                        default="all", help="只补某一张表，默认全部")
    parser.add_argument("--derive-entity-questions", action="store_true",
                        help="补「企业→用户问题」（派生关系：该企业所有监测涉及过的问题）")
    parser.add_argument("--docid", default=DEFAULT_DOCID)
    parser.add_argument("--chunk", type=int, default=CHUNK)
    args = parser.parse_args()

    CHUNK = args.chunk

    mode = "写入" if args.apply else "空跑"
    print(f"企微补链脚本（{mode}）docid={args.docid}\n")

    m = build_maps(args.docid)
    plans = []

    # ---- 监测库 ----
    if args.only in ("all", "monitor"):
        plans.append((SHEET_RECORD, "AI GEO监测库", plan_monitor(m)))

    # ---- 用户问题库 ----
    if args.only in ("all", "question"):
        recs = []
        hit_q = hit_e = total_e = 0
        for r in m["questions"]:
            rid = r.get("RECORD_ID")
            if not rid:
                continue
            values = {}
            code = str(r.get("问题编号") or "").strip()
            if code and m["monitors_by_question"].get(code):
                hit_q += 1
                values[F_QUESTION_MONITOR] = ref(m["monitors_by_question"][code])
            e = str(r.get("企业") or "").strip()
            if e:
                total_e += 1
                eid = m["by_entity_code"].get(e)
                if eid:
                    hit_e += 1
                    values[F_QUESTION_ENTITY] = ref([eid])
            if values:
                recs.append({"record_id": rid, "values": values})
        print(f"  问题→监测 {hit_q} 条命中，问题→企业 {hit_e}/{total_e}")
        plans.append((SHEET_QUESTION, "用户问题库", recs))

    # ---- 企业知识库 ----
    if args.only in ("all", "entity"):
        recs = []
        hit_m = 0
        for r in m["entities"]:
            rid = r.get("RECORD_ID")
            if not rid:
                continue
            values = {}
            code = str(r.get("实体编号") or "").strip()
            if code and m["monitors_by_entity"].get(code):
                hit_m += 1
                values[F_ENTITY_MONITOR] = ref(m["monitors_by_entity"][code])
            if values:
                recs.append({"record_id": rid, "values": values})
        print(f"  企业→监测 {hit_m} 条命中")

        if args.derive_entity_questions:
            derived = {r["record_id"]: r for r in recs}
            hit_d = 0
            for r in m["entities"]:
                rid = r.get("RECORD_ID")
                code = str(r.get("实体编号") or "").strip()
                if not rid or not code:
                    continue
                qcodes = sorted(set(m["questions_by_entity"].get(code) or []))
                qids = [m["by_question_code"][q] for q in qcodes if q in m["by_question_code"]]
                if not qids:
                    continue
                hit_d += 1
                entry = derived.setdefault(rid, {"record_id": rid, "values": {}})
                entry["values"][F_ENTITY_QUESTION] = ref(qids)
            recs = list(derived.values())
            print(f"  企业→用户问题（派生）{hit_d} 条")
        plans.append((SHEET_ENTITY, "企业知识库", recs))

    # ---- 提交 ----
    print()
    total_written = total_fail = 0
    for sheet, label, recs in plans:
        _, fail, written = update_chunked(args.docid, sheet, label, recs, args.apply)
        total_written += written
        total_fail += fail

    print()
    if not args.apply:
        print("空跑完毕。确认无误后加 --apply 真正写入。")
        return 0
    print(f"✔ 补链完成，共写入 {total_written} 条" + (f"，失败块 {total_fail}" if total_fail else ""))
    return 1 if total_fail else 0


if __name__ == "__main__":
    sys.exit(main())
