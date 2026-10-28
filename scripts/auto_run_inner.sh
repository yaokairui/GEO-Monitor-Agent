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
# 已在跑则确保窗口处于屏幕外，不打扰桌面。启动日志保留在跑测日志里，方便排障。
if ! "$PY" scripts/browser.py status >/dev/null 2>&1; then
    "$PY" scripts/browser.py start || { echo "浏览器启动失败"; NOTIFY "浏览器启动失败，本轮采集跳过"; }
    sleep 5
else
    "$PY" scripts/browser.py hide >/dev/null 2>&1 || true
fi

RUN_EXIT=0
"$PY" run.py --v2 --scene 品牌认知 || RUN_EXIT=$?

# 补链已不需要：旧表用 Webhook 写入时关联字段写不进去，才要靠业务键事后补链；
# 现在读写都走官方 API，且新表结构里没有关联字段（改用 Q-/ENT-/GEO- 业务键）。

# 每日 GEO 效果得分重算（覆盖式，幂等），失败不影响主流程
"$PY" scripts/update_daily_scores.py >/dev/null 2>&1 || true

# 看板自动刷新（只刷新不打开，想看数据双击 打开GEO看板）
"$PY" scripts/dashboard.py --v2 >/dev/null 2>&1 || true

END_TS=$(date '+%F %T')
if [ "$RUN_EXIT" -eq 0 ]; then
    SUMMARY="本轮完成，无失败任务（$START_TS → $END_TS）"
else
    SUMMARY="本轮结束，有失败任务（详见 logs/，下轮自动覆盖）"
fi
NOTIFY "$SUMMARY"
echo "$(date '+%F %T') $SUMMARY"
exit "$RUN_EXIT"
