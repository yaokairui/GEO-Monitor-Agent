"""生成本地 ECharts 数据看板 HTML（只读飞书多维表格，不做任何写操作）。

用法：
    .venv/bin/python scripts/dashboard.py                     # 全部数据，输出 reports/dashboard.html
    .venv/bin/python scripts/dashboard.py --days 7            # 只统计最近 7 天（按数据最新日期回溯）
    .venv/bin/python scripts/dashboard.py --output out.html   # 自定义输出路径
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import requests

from config.settings import get_settings
from core.feishu_client import FeishuBitableClient, FeishuAPIError

ECHARTS_CDN = "https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"
DEFAULT_OUTPUT = PROJECT_ROOT / "reports" / "dashboard.html"

# 品牌露出判定为正向露出的选项
EXPOSURE_POSITIVE = {"首位推荐", "包含推荐"}
# AI 平台固定展示顺序，未知平台按字母序排在后面
PLATFORM_ORDER = ["DeepSeek", "豆包", "Kimi", "元宝", "千问", "文心一言"]

# ---------------------------------------------------------------- 数据获取


def _ms_to_date(ms: int | float) -> str:
    """毫秒级 Unix 时间戳 → 本地时区日期字符串 YYYY-MM-DD。"""
    return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d")


def fetch_evals(client: FeishuBitableClient, table_id: str) -> list[dict]:
    """拉取评估记录表，产出 [{record_id, date, platform, score, exposure}]。"""
    evals: list[dict] = []
    for item in client.list_records(table_id):
        fields = item.get("fields") or {}
        ms = fields.get("评估时间")
        score = fields.get("评估得分")
        evals.append(
            {
                "record_id": item.get("record_id"),
                "date": _ms_to_date(ms) if isinstance(ms, (int, float)) else None,
                "platform": fields.get("测试平台") or None,
                "score": score if isinstance(score, (int, float)) else None,
                "exposure": fields.get("品牌露出状态") or None,
            }
        )
    return evals


def fetch_sources(
    client: FeishuBitableClient, table_id: str, eval_date_by_id: dict[str, str]
) -> list[dict]:
    """拉取信源明细表，按「来源评估」第一条可解析的关联记录挂日期。"""
    sources: list[dict] = []
    for item in client.list_records(table_id):
        fields = item.get("fields") or {}
        date = None
        link = fields.get("来源评估")
        if isinstance(link, list):
            for entry in link:
                ids = entry.get("record_ids") or [] if isinstance(entry, dict) else []
                resolved = next(
                    (eval_date_by_id[rid] for rid in ids if rid in eval_date_by_id), None
                )
                if resolved:
                    date = resolved
                    break
        quality = fields.get("信源质量")
        sources.append(
            {
                "date": date,
                "ai_platform": fields.get("抓取AI平台") or None,
                "platform": fields.get("信源平台名称") or None,
                "quality": quality if isinstance(quality, str) else None,
            }
        )
    return sources


def apply_days_filter(
    evals: list[dict], sources: list[dict], days: int
) -> tuple[list[dict], list[dict], str | None]:
    """只保留数据最新日期往前 N 天（含当天）的记录，返回 (evals, sources, 起始日期)。"""
    dates = [e["date"] for e in evals if e["date"]] + [s["date"] for s in sources if s["date"]]
    if not dates:
        return evals, sources, None
    max_day = datetime.strptime(max(dates), "%Y-%m-%d").date()
    cutoff = (max_day - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    evals = [e for e in evals if e["date"] and e["date"] >= cutoff]
    sources = [s for s in sources if s["date"] and s["date"] >= cutoff]
    return evals, sources, cutoff


def build_dataset(evals: list[dict], sources: list[dict]) -> dict:
    """组装内嵌到 HTML 的 JSON 数据集。"""
    dates = [e["date"] for e in evals if e["date"]] + [s["date"] for s in sources if s["date"]]
    platforms = {e["platform"] for e in evals if e["platform"]} | {
        s["ai_platform"] for s in sources if s["ai_platform"]
    }
    ordered = [p for p in PLATFORM_ORDER if p in platforms] + sorted(
        platforms - set(PLATFORM_ORDER)
    )
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "date_min": min(dates) if dates else None,
        "date_max": max(dates) if dates else None,
        "ai_platforms": ordered,
        "evals": evals,
        "sources": sources,
    }

# ---------------------------------------------------------------- ECharts 下载


def download_echarts() -> str | None:
    """尝试下载 ECharts 脚本用于内嵌；失败返回 None（前端回落 CDN）。"""
    try:
        resp = requests.get(ECHARTS_CDN, timeout=30)
        resp.raise_for_status()
        content = resp.text
    except requests.RequestException as exc:
        print(f"ECharts 下载失败，将回落为 CDN 引用: {exc}", file=sys.stderr)
        return None
    # 内容异常小（CDN 错误页）或包含 </script>（内嵌会截断标签）时不用内嵌
    if len(content) < 100_000 or "</script" in content.lower():
        print("ECharts 下载内容异常，将回落为 CDN 引用", file=sys.stderr)
        return None
    return content

# ---------------------------------------------------------------- HTML 模板

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; padding: 24px; font-family: -apple-system, "PingFang SC",
         "Microsoft YaHei", sans-serif; background: #f4f6fa; color: #26303c; }
  .wrap { max-width: 1280px; margin: 0 auto; }
  h1 { font-size: 22px; margin: 0 0 16px; }
  h2 { font-size: 16px; margin: 0 0 12px; }
  .card { background: #fff; border-radius: 10px; padding: 16px 20px; margin-bottom: 20px;
          box-shadow: 0 1px 4px rgba(30, 40, 60, .08); }
  .toolbar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
             background: #fff; border-radius: 10px; padding: 12px 20px; margin-bottom: 20px;
             box-shadow: 0 1px 4px rgba(30, 40, 60, .08); }
  .toolbar label { font-size: 13px; color: #556; }
  .toolbar input[type=date] { border: 1px solid #ccd3dd; border-radius: 6px;
                              padding: 4px 8px; font-size: 13px; }
  .toolbar button { border: 1px solid #ccd3dd; background: #fff; border-radius: 6px;
                    padding: 5px 12px; font-size: 13px; cursor: pointer; }
  .toolbar button:hover { background: #eef3ff; border-color: #7d97ff; }
  #range-hint { font-size: 12px; color: #889; }
  .banner { display: none; background: #fff7e6; border: 1px solid #ffd591;
            border-radius: 8px; padding: 10px 16px; margin-bottom: 16px;
            font-size: 13px; color: #8c6a1d; }
  .pie-grid { display: flex; flex-wrap: wrap; gap: 16px; }
  .pie-cell { width: 320px; border: 1px solid #e5e9f0; border-radius: 8px; padding: 8px 12px; }
  .pie-cell h3 { font-size: 14px; margin: 4px 0 0; }
  .pie-cell h3 small { color: #889; font-weight: normal; margin-left: 6px; }
  .pie-chart { width: 100%; height: 240px; }
  .pie-empty { height: 240px; display: flex; align-items: center; justify-content: center;
               color: #a0a8b4; font-size: 13px; }
  #chart-trend { width: 100%; height: 420px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { border-bottom: 1px solid #edf0f5; padding: 8px 10px; text-align: right; }
  th:first-child, td:first-child { text-align: left; }
  th { background: #f7f9fc; color: #556; font-weight: 600; }
  tbody tr:hover { background: #f7f9fc; }
  .muted { color: #a0a8b4; }
  footer { font-size: 12px; color: #98a0ac; margin-top: -8px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>__TITLE__</h1>
  <div class="toolbar">
    <label>起始 <input type="date" id="start-date"></label>
    <label>结束 <input type="date" id="end-date"></label>
    <button type="button" data-range="7">近7天</button>
    <button type="button" data-range="30">近30天</button>
    <button type="button" data-range="all">全部</button>
    <span id="range-hint"></span>
  </div>
  <div id="cdn-warning" class="banner"></div>
  <div id="empty-banner" class="banner">当前筛选范围内暂无数据，请调整日期范围。</div>

  <section class="card">
    <h2>信源平台分布（按 AI 平台）</h2>
    <div id="pie-grid" class="pie-grid"></div>
  </section>

  <section class="card">
    <h2>每日趋势</h2>
    <div id="chart-trend"></div>
  </section>

  <section class="card">
    <h2>每日明细</h2>
    <table id="detail-table">
      <thead>
        <tr>
          <th>日期</th><th>评估次数</th><th>平均得分</th>
          <th>品牌露出率</th><th>信源总数</th><th>高质量信源数</th>
        </tr>
      </thead>
      <tbody></tbody>
    </table>
  </section>

  <footer>数据生成时间：<span id="generated-at"></span></footer>
</div>

<script id="dashboard-data" type="application/json">__DATA__</script>
__ECHARTS__
<script>
"use strict";
var DATA = JSON.parse(document.getElementById("dashboard-data").textContent);
var EXPOSURE_POSITIVE = ["首位推荐", "包含推荐"];
var charts = [];

function showBanner(el, text) {
  var node = document.getElementById(el);
  node.textContent = text;
  node.style.display = "block";
}

function pad(n) { return String(n).padStart(2, "0"); }
function dstr(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
function eachDate(start, end, cb) {
  var d = new Date(start + "T00:00:00");
  var stop = new Date(end + "T00:00:00");
  while (d <= stop) { cb(dstr(d)); d.setDate(d.getDate() + 1); }
}
function shiftDate(dateStr, days) {
  var d = new Date(dateStr + "T00:00:00");
  d.setDate(d.getDate() + days);
  return dstr(d);
}

function isFullRange(start, end) {
  return !DATA.date_min || (start <= DATA.date_min && end >= DATA.date_max);
}
function evalVisible(e, start, end, full) {
  if (!e.date) return full;
  return e.date >= start && e.date <= end;
}
function sourceVisible(s, start, end, full) {
  if (!s.date) return full;
  return s.date >= start && s.date <= end;
}

/* 选项超过 12 个时，把占比小的归并为「其他」 */
function mergeSlices(counter) {
  var pairs = [];
  for (var name in counter) { pairs.push([name, counter[name]]); }
  pairs.sort(function (a, b) { return b[1] - a[1]; });
  if (pairs.length <= 12) return pairs;
  var top = pairs.slice(0, 11);
  var rest = 0;
  pairs.slice(11).forEach(function (p) { rest += p[1]; });
  top.push(["其他", rest]);
  return top;
}

function renderPies(start, end, full) {
  var grid = document.getElementById("pie-grid");
  grid.innerHTML = "";
  charts.forEach(function (c) { c.dispose(); });
  charts = [];

  var evals = DATA.evals.filter(function (e) { return evalVisible(e, start, end, full); });
  var sources = DATA.sources.filter(function (s) { return sourceVisible(s, start, end, full); });

  var active = [];
  DATA.ai_platforms.forEach(function (p) {
    var hasEval = evals.some(function (e) { return e.platform === p; });
    var hasSource = sources.some(function (s) { return s.ai_platform === p; });
    if (hasEval || hasSource) active.push(p);
  });
  if (active.length === 0) return;

  active.forEach(function (p) {
    var cell = document.createElement("div");
    cell.className = "pie-cell";
    var counter = {};
    var total = 0;
    sources.forEach(function (s) {
      if (s.ai_platform === p && s.platform) {
        counter[s.platform] = (counter[s.platform] || 0) + 1;
        total += 1;
      }
    });
    var h3 = document.createElement("h3");
    h3.textContent = p;
    var small = document.createElement("small");
    small.textContent = "信源 " + total + " 条";
    h3.appendChild(small);
    cell.appendChild(h3);

    if (total === 0) {
      var empty = document.createElement("div");
      empty.className = "pie-empty";
      empty.textContent = "暂无信源数据";
      cell.appendChild(empty);
      grid.appendChild(cell);
      return;
    }

    var box = document.createElement("div");
    box.className = "pie-chart";
    cell.appendChild(box);
    grid.appendChild(cell);

    if (typeof echarts === "undefined") {
      box.className = "pie-empty";
      box.textContent = "ECharts 未加载，无法渲染图表";
      return;
    }

    var slices = mergeSlices(counter).map(function (p2) { return { name: p2[0], value: p2[1] }; });
    var chart = echarts.init(box);
    chart.setOption({
      tooltip: { trigger: "item", formatter: "{b}: {c} 条 ({d}%)" },
      legend: { bottom: 0, type: "scroll", textStyle: { fontSize: 11 } },
      series: [{
        type: "pie",
        radius: ["38%", "62%"],
        center: ["50%", "44%"],
        avoidLabelOverlap: true,
        itemStyle: { borderRadius: 4, borderColor: "#fff", borderWidth: 1 },
        label: { show: false },
        data: slices
      }]
    });
    charts.push(chart);
  });
}

function renderTrend(start, end, full) {
  var el = document.getElementById("chart-trend");
  var evals = DATA.evals.filter(function (e) { return evalVisible(e, start, end, full); });
  var sources = DATA.sources.filter(function (s) { return sourceVisible(s, start, end, full); });
  var stat = {};
  eachDate(start, end, function (d) {
    stat[d] = { evals: 0, scoreSum: 0, scoreN: 0, exposure: 0, sources: 0, high: 0 };
  });
  evals.forEach(function (e) {
    if (!stat[e.date]) return;
    stat[e.date].evals += 1;
    if (e.score != null) { stat[e.date].scoreSum += e.score; stat[e.date].scoreN += 1; }
    if (EXPOSURE_POSITIVE.indexOf(e.exposure) >= 0) stat[e.date].exposure += 1;
  });
  sources.forEach(function (s) {
    if (!stat[s.date]) return;
    stat[s.date].sources += 1;
    if (s.quality === "高") stat[s.date].high += 1;
  });

  var dates = Object.keys(stat).sort();
  var evalCnt = [], avgScore = [], exposureRate = [], srcCnt = [], highCnt = [];
  dates.forEach(function (d) {
    var st = stat[d];
    evalCnt.push(st.evals);
    avgScore.push(st.scoreN ? +(st.scoreSum / st.scoreN).toFixed(2) : null);
    exposureRate.push(st.evals ? +(st.exposure / st.evals * 100).toFixed(1) : null);
    srcCnt.push(st.sources);
    highCnt.push(st.high);
  });

  if (typeof echarts === "undefined") {
    el.style.height = "60px";
    el.innerHTML = '<div class="pie-empty">ECharts 未加载，无法渲染趋势图（明细表仍可用）</div>';
    return;
  }

  var chart = echarts.init(el);
  chart.setOption({
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
    legend: { top: 0 },
    grid: { left: 48, right: 100, top: 40, bottom: 32 },
    xAxis: { type: "category", data: dates },
    yAxis: [
      { type: "value", name: "次数", minInterval: 1 },
      { type: "value", name: "平均得分", min: 0, max: 5, position: "right" },
      { type: "value", name: "露出率%", min: 0, max: 100, position: "right", offset: 52 }
    ],
    series: [
      { name: "每日评估次数", type: "bar", yAxisIndex: 0, data: evalCnt,
        itemStyle: { color: "#5b8ff9" } },
      { name: "每日信源总数", type: "bar", yAxisIndex: 0, data: srcCnt,
        itemStyle: { color: "#61ddaa" } },
      { name: "每日平均得分", type: "line", yAxisIndex: 1, data: avgScore,
        connectNulls: true, itemStyle: { color: "#f6bd16" } },
      { name: "品牌露出率%", type: "line", yAxisIndex: 2, data: exposureRate,
        connectNulls: true, itemStyle: { color: "#e8684a" } }
    ]
  }, true);
  charts.push(chart);
}

function renderTable(start, end, full) {
  var tbody = document.querySelector("#detail-table tbody");
  var evals = DATA.evals.filter(function (e) { return evalVisible(e, start, end, full); });
  var sources = DATA.sources.filter(function (s) { return sourceVisible(s, start, end, full); });

  var stat = {};
  eachDate(start, end, function (d) {
    stat[d] = { evals: 0, scoreSum: 0, scoreN: 0, exposure: 0, sources: 0, high: 0 };
  });
  evals.forEach(function (e) {
    if (!stat[e.date]) return;
    stat[e.date].evals += 1;
    if (e.score != null) { stat[e.date].scoreSum += e.score; stat[e.date].scoreN += 1; }
    if (EXPOSURE_POSITIVE.indexOf(e.exposure) >= 0) stat[e.date].exposure += 1;
  });
  sources.forEach(function (s) {
    if (!stat[s.date]) return;
    stat[s.date].sources += 1;
    if (s.quality === "高") stat[s.date].high += 1;
  });

  var rows = [];
  Object.keys(stat).sort().reverse().forEach(function (d) {
    var st = stat[d];
    var avg = st.scoreN ? (st.scoreSum / st.scoreN).toFixed(2) : "—";
    var rate = st.evals ? (st.exposure / st.evals * 100).toFixed(1) + "%" : "—";
    rows.push("<tr><td>" + d + "</td><td>" + st.evals + "</td><td>" + avg + "</td><td>" +
              rate + "</td><td>" + st.sources + "</td><td>" + st.high + "</td></tr>");
  });
  tbody.innerHTML = rows.length
    ? rows.join("")
    : '<tr><td colspan="6" class="muted">暂无数据</td></tr>';
}

function render() {
  var start = document.getElementById("start-date").value;
  var end = document.getElementById("end-date").value;
  var emptyBanner = document.getElementById("empty-banner");
  emptyBanner.style.display = "none";

  if (!start || !end || start > end) {
    showBanner("empty-banner", "请选择有效的日期范围（起始不晚于结束）。");
    return;
  }
  var full = isFullRange(start, end);
  document.getElementById("range-hint").textContent =
    "统计范围：" + start + " ~ " + end + (full ? "（全部数据）" : "");

  var hasData = DATA.evals.some(function (e) { return evalVisible(e, start, end, full); }) ||
                DATA.sources.some(function (s) { return sourceVisible(s, start, end, full); });
  if (!hasData) { emptyBanner.style.display = "block"; }

  renderPies(start, end, full);
  renderTrend(start, end, full);
  renderTable(start, end, full);
}

function setRange(days) {
  if (!DATA.date_min || !DATA.date_max) return;
  document.getElementById("end-date").value = DATA.date_max;
  document.getElementById("start-date").value =
    days === "all" ? DATA.date_min : shiftDate(DATA.date_max, -(Number(days) - 1));
  render();
}

(function init() {
  document.getElementById("generated-at").textContent = DATA.generated_at || "—";

  if (!DATA.embedded) {
    showBanner("cdn-warning",
      "ECharts 未能内嵌，当前通过 CDN 在线加载，打开本页需要联网；离线打开时图表区域将为空白。");
  }
  if (typeof echarts === "undefined") {
    showBanner("cdn-warning", "ECharts 加载失败：图表无法渲染（表格仍可用）。请联网后刷新或重新生成看板。");
  }

  var startInput = document.getElementById("start-date");
  var endInput = document.getElementById("end-date");
  if (DATA.date_min) { startInput.min = DATA.date_min; endInput.min = DATA.date_min; }
  if (DATA.date_max) { startInput.max = DATA.date_max; endInput.max = DATA.date_max; }
  startInput.value = DATA.date_min || "";
  endInput.value = DATA.date_max || "";

  startInput.addEventListener("change", render);
  endInput.addEventListener("change", render);
  document.querySelectorAll(".toolbar button[data-range]").forEach(function (btn) {
    btn.addEventListener("click", function () { setRange(btn.getAttribute("data-range")); });
  });
  window.addEventListener("resize", function () {
    charts.forEach(function (c) { c.resize(); });
  });

  render();
})();
</script>
</body>
</html>
"""


def render_html(dataset: dict, echarts_js: str | None) -> str:
    """组装单文件 HTML：echarts_js 非空则内嵌脚本，否则回落 CDN 引用。"""
    dataset["embedded"] = echarts_js is not None
    payload = json.dumps(dataset, ensure_ascii=False).replace("</", "<\\/")
    echarts_block = (
        "<script>" + echarts_js + "</script>"
        if echarts_js is not None
        else f'<script src="{ECHARTS_CDN}"></script>'
    )

    html = HTML_TEMPLATE
    html = html.replace("__TITLE__", "AI 搜索表现分析数据看板")
    html = html.replace("__DATA__", payload)
    html = html.replace("__ECHARTS__", echarts_block)
    return html

# ---------------------------------------------------------------- 自检


DATA_BLOCK_RE = re.compile(
    r'<script id="dashboard-data" type="application/json">(.*?)</script>', re.S
)
REQUIRED_KEYS = ["generated_at", "date_min", "date_max", "ai_platforms", "evals", "sources", "embedded"]
REQUIRED_CONTAINERS = ["chart-trend", "pie-grid", "detail-table", "start-date", "end-date"]


def self_check(path: Path, expect_evals: int, expect_sources: int) -> list[tuple[str, bool, str]]:
    """重新读取生成的 HTML 并逐项校验，返回 [(检查项, 是否通过, 说明)]。"""
    results: list[tuple[str, bool, str]] = []
    html = path.read_text(encoding="utf-8")

    match = DATA_BLOCK_RE.search(html)
    results.append(("内嵌 JSON 数据块存在", match is not None, "script#dashboard-data"))
    if not match:
        return results

    try:
        data = json.loads(match.group(1))
        results.append(("内嵌 JSON 可解析", True, f"{len(match.group(1))} 字符"))
    except json.JSONDecodeError as exc:
        results.append(("内嵌 JSON 可解析", False, str(exc)))
        return results

    missing_keys = [k for k in REQUIRED_KEYS if k not in data]
    results.append(
        (
            "数据键齐全",
            not missing_keys,
            f"evals={len(data.get('evals', []))}, sources={len(data.get('sources', []))}"
            + (f"，缺失: {missing_keys}" if missing_keys else ""),
        )
    )
    results.append(
        (
            "数据条数与统计一致",
            len(data.get("evals", [])) == expect_evals
            and len(data.get("sources", [])) == expect_sources,
            f"预期 evals={expect_evals}, sources={expect_sources}",
        )
    )

    found = [cid for cid in REQUIRED_CONTAINERS if f'id="{cid}"' in html]
    results.append(("图表容器与控件存在", len(found) == len(REQUIRED_CONTAINERS), ", ".join(found)))

    has_title = "AI 搜索表现分析数据看板" in html
    results.append(("页面标题存在", has_title, "AI 搜索表现分析数据看板"))

    if data.get("embedded"):
        inline_ok = '<script src="' not in html and html.count("<script>") >= 2
        results.append(("ECharts 内嵌", inline_ok, "脚本已内嵌，可离线打开"))
    else:
        cdn_ok = ECHARTS_CDN in html
        results.append(("ECharts CDN 回落", cdn_ok, f"引用 {ECHARTS_CDN}，打开需联网"))
    return results

# ---------------------------------------------------------------- 入口


def print_summary(evals: list[dict], sources: list[dict], cutoff: str | None) -> None:
    dates = [e["date"] for e in evals if e["date"]] + [s["date"] for s in sources if s["date"]]
    by_platform = Counter(s["ai_platform"] for s in sources if s["ai_platform"])
    print("== 统计摘要 ==")
    if dates:
        print(f"数据日期范围: {min(dates)} ~ {max(dates)}")
    else:
        print("数据日期范围: （无数据）")
    if cutoff:
        print(f"--days 筛选: 仅统计 {cutoff} 之后（含当天）的数据")
    parts = ", ".join(
        f"{p}={by_platform.get(p, 0)}" for p in PLATFORM_ORDER if p in by_platform or True
    )
    print(f"各 AI 平台信源数: {parts}")
    unlinked = sum(1 for s in sources if not s["date"])
    print(f"总评估数: {len(evals)}，总信源数: {len(sources)}"
          + (f"（其中 {unlinked} 条信源未关联到日期）" if unlinked else ""))


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 AI 搜索表现分析数据看板 HTML（只读飞书）")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="输出 HTML 路径")
    parser.add_argument("--days", type=int, default=None, help="只统计最近 N 天（按数据最新日期回溯）")
    args = parser.parse_args()

    settings = get_settings()
    client = FeishuBitableClient(
        settings.feishu_app_id,
        settings.feishu_app_secret,
        settings.feishu_app_token,
        max_retry=settings.feishu_max_retry,
    )
    try:
        print("正在拉取评估记录表 ...")
        evals = fetch_evals(client, settings.feishu_record_table_id)
        print(f"  获取 {len(evals)} 条评估记录")
        print("正在拉取信源明细表 ...")
        eval_date_by_id = {e["record_id"]: e["date"] for e in evals if e["record_id"] and e["date"]}
        sources = fetch_sources(client, settings.feishu_source_table_id, eval_date_by_id)
        print(f"  获取 {len(sources)} 条信源记录")
    except FeishuAPIError as exc:
        print(f"飞书 API 错误: {exc}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        print(f"网络异常，无法访问飞书: {exc}", file=sys.stderr)
        return 1

    cutoff = None
    if args.days and args.days > 0:
        evals, sources, cutoff = apply_days_filter(evals, sources, args.days)

    dataset = build_dataset(evals, sources)
    echarts_js = download_echarts()
    html = render_html(dataset, echarts_js)

    out_path: Path = args.output
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html, encoding="utf-8")
    except OSError as exc:
        print(f"写入 HTML 失败 ({out_path}): {exc}", file=sys.stderr)
        return 1

    print_summary(evals, sources, cutoff)
    if not dataset["evals"] and not dataset["sources"]:
        print("提示: 无任何数据，已生成带提示的空看板。")

    results = self_check(out_path, len(evals), len(sources))
    print("== 自检结果 ==")
    all_pass = True
    for name, ok, detail in results:
        mark = "PASS" if ok else "FAIL"
        if not ok:
            all_pass = False
        print(f"[{mark}] {name} ({detail})")

    size_kb = out_path.stat().st_size / 1024
    mode = "内嵌 ECharts（离线可用）" if echarts_js else "CDN 回落（打开需联网）"
    print(f"== 生成完成 ==")
    print(f"输出文件: {out_path} ({size_kb:.1f} KB，ECharts {mode})")
    return 0 if all_pass else 2


if __name__ == "__main__":
    sys.exit(main())
