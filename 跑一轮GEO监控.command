#!/bin/bash
# 跑一轮 GEO 监控（双击运行）——后台静默版：不弹终端窗口、不弹浏览器窗口。
# 流程：确保自动化浏览器（窗口在屏幕外）→ 跑测已启用的品牌认知问题 → 自动清理平台对话 → 刷新 V2 看板。
# 完成时系统右上角弹一条通知；想看实时进度：打开 logs/ 目录里最新的 manual_run_*.log。
# 想把自动化浏览器窗口调回屏幕（如登录）：终端执行
#   .venv/bin/python scripts/browser.py show

cd "$(dirname "$0")" || exit 1
mkdir -p logs

LOG="logs/manual_run_$(date +%Y%m%d_%H%M%S).log"

nohup bash scripts/auto_run.sh > "$LOG" 2>&1 &
disown

exit 0
