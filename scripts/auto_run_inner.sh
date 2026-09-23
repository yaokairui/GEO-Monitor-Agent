#!/usr/bin/env bash
# auto_run.sh 的实际跑测体（由 caffeinate 包裹调用），独立成文件以便锁与通知逻辑清晰。
set -uo pipefail
cd "$(dirname "$0")/.."

START_TS="$1"
LOCK_DIR="$2"
PY=".venv/bin/python"

NOTIFY() {
    osascript -e "display notification \"$1\" with title \"GEO 监控\" sound name \"Glass\"" >/dev/null 2>&1 || true
}

# 常驻浏览器没起就先拉起（登录态保存在浏览器 profile 里，重启不丢）；
# 已在跑则确保窗口处于屏幕外，不打扰桌面
if ! "$PY" scripts/browser.py status >/dev/null 2>&1; then
    "$PY" scripts/browser.py start || true
    sleep 5
else
    "$PY" scripts/browser.py hide >/dev/null 2>&1 || true
fi

RUN_EXIT=0
"$PY" run.py || RUN_EXIT=$?

# 看板自动刷新（只刷新不打开，想看数据双击 打开GEO看板）
"$PY" scripts/dashboard.py >/dev/null 2>&1 || true

END_TS=$(date '+%F %T')
if [ "$RUN_EXIT" -eq 0 ]; then
    SUMMARY="本轮完成，无失败任务（$START_TS → $END_TS）"
else
    SUMMARY="本轮结束，有失败任务（详见 logs/，下轮自动覆盖）"
fi
NOTIFY "$SUMMARY"
echo "$(date '+%F %T') $SUMMARY"
exit "$RUN_EXIT"
