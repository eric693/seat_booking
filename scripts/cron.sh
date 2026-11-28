#!/usr/bin/env bash
# 觸發系統排程工作（由 crontab 呼叫）。
# 用法：cron.sh <程式目錄> <本機 port> <工作：reminders|expire-unpaid>
set -euo pipefail
DIR="$1"; PORT="$2"; TASK="$3"
TOKEN="$(cat "$DIR/instance/.cron_token" 2>/dev/null || true)"
LOG="$DIR/logs/cron.log"; mkdir -p "$DIR/logs"
[[ -n "$TOKEN" ]] || { echo "[$(date '+%F %T')] $TASK：找不到 token" >> "$LOG"; exit 0; }
OUT="$(curl -s -m 60 -X POST -H "X-Cron-Token: $TOKEN" "http://127.0.0.1:$PORT/internal/cron/$TASK" || echo '連線失敗')"
# 只記錄有實際動作或失敗的結果，避免 log 太大
if ! echo "$OUT" | grep -qE '"(sent|cancelled)": ?0'; then echo "[$(date '+%F %T')] $TASK → $OUT" >> "$LOG"; fi
