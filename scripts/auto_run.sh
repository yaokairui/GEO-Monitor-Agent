#!/usr/bin/env bash
# 品牌认知 V2 跑测入口：手动双击或定时任务调用。全程不打扰桌面：
# 自动化浏览器窗口在屏幕外跑，结束后系统通知弹一条，看板刷新但不自动打开。
# 用法：bash scripts/auto_run.sh
set -uo pipefail
cd "$(dirname "$0")/.."

PY=".venv/bin/python"
LOG_DIR="logs"
mkdir -p "$LOG_DIR"
LOCK_DIR="$LOG_DIR/.auto_run.lock"

# 单实例锁：上一轮没跑完时本轮直接退出（crontab 密集触发时防叠加）
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
    echo "$(date '+%F %T') 已有一轮在跑（$LOCK_DIR 存在），本轮跳过"
    exit 0
fi
trap 'rmdir "$LOCK_DIR" 2>/dev/null' EXIT

START_TS=$(date '+%F %T')

# caffeinate 包裹全程：跑测期间本机不睡眠（合盖睡眠由用户电源策略决定）
caffeinate -ims bash scripts/auto_run_inner.sh "$START_TS" "$LOCK_DIR"
exit $?
