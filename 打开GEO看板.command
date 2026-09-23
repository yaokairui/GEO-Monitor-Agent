#!/bin/bash
# 打开 GEO 数据看板（双击运行）。看板在每轮跑测后自动刷新，本脚本只负责打开页面。

open "$(dirname "$0")/reports/dashboard.html"
