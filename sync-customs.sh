#!/bin/bash
# 清关看板 — 每日增量同步（静默模式，仅缺资料变动时输出）
# 同步日志写入 temp 文件，仅在检测到新增缺资料人员时才输出通知
set -e

cd /opt/data/workspace/customs-clearance-dashboard
LOG="/tmp/customs-sync-$(date +%Y%m%d).log"

echo "[$(date '+%H:%M:%S')] 开始同步..." >> "$LOG"

# 多账号增量同步（输出全部进日志）
/usr/bin/python3 sync_orders.py sync --profile caiwu --incremental >> "$LOG" 2>&1
/usr/bin/python3 sync_orders.py sync --profile ustar --incremental >> "$LOG" 2>&1
/usr/bin/python3 sync_orders.py sync --profile mscj --incremental >> "$LOG" 2>&1

echo "[$(date '+%H:%M:%S')] 同步完成" >> "$LOG"

# 缺资料检测 — 仅在新增时输出（no_agent 脚本自动传递非空 stdout）
/usr/bin/python3 check_new_missing.py

# 清理7天前的日志
find /tmp -name 'customs-sync-*.log' -mtime +7 -delete 2>/dev/null || true
