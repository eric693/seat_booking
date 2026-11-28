#!/usr/bin/env bash
# 一鍵回歸測試：複製正式資料庫到臨時資料庫 → 啟動臨時伺服器 → 跑全部測試 → 清除。
# 不會修改正式資料、不會寄信／發 LINE（測試伺服器沒有這些金鑰）。
# 用法：tests/run_tests.sh <systemd 服務名稱，例：menyuyu 或 seat-booking>
set -uo pipefail
SVC="${1:?請指定服務名稱，例如 menyuyu}"
UNIT="/etc/systemd/system/${SVC}.service"
APP_DIR="$(grep -oP '^WorkingDirectory=\K.*' "$UNIT")"
SRC_URL="$(grep -oP 'DATABASE_URL=\K[^"]+' "$UNIT")"
SRC_DB="${SRC_URL##*/}"
MODE="$(grep -oP 'LINE_BOOKING_MODE=\K[^"]+' "$UNIT" || echo block)"
V2_HOST="$(grep -oP 'V2_HOSTS=\K[^",]+' "$UNIT" || true)"
OWNER="$(sudo -n -u postgres psql -Atc "select pg_get_userbyid(datdba) from pg_database where datname='$SRC_DB'")"
TEST_DB="${SRC_DB}_test_$$"; PORT=$((5200 + RANDOM % 300)); TMP="$(mktemp -d)"
cleanup() {
  [[ -n "${PID:-}" ]] && kill "$PID" 2>/dev/null; sleep 1
  sudo -n -u postgres dropdb --if-exists "$TEST_DB" >/dev/null 2>&1
  rm -rf "$TMP"
}
trap cleanup EXIT
echo "▶ 複製 $SRC_DB → $TEST_DB"
sudo -n -u postgres createdb -O "$OWNER" "$TEST_DB"
sudo -n -u postgres pg_dump -Fc "$SRC_DB" | sudo -n -u postgres pg_restore -d "$TEST_DB" --no-owner --role="$OWNER" 2>/dev/null
TEST_URL="${SRC_URL%/*}/$TEST_DB"
echo "▶ 啟動測試伺服器（port $PORT，模式 $MODE）"
cd "$APP_DIR"
env -i PATH="$PATH" HOME="$HOME" DATABASE_URL="$TEST_URL" SECRET_KEY="test-$$" ADMIN_PASSWORD="test-admin-pass" \
  LINE_CHANNEL_SECRET="qa-line-secret" LINE_BOOKING_MODE="$MODE" V2_HOSTS="${V2_HOST}" SITE_URL="http://127.0.0.1:$PORT" \
  UPLOAD_DIR="$TMP/uploads" CRON_TOKEN_FILE="$TMP/cron_token" \
  "$APP_DIR/venv/bin/gunicorn" app:app --preload --bind "127.0.0.1:$PORT" --workers 2 > "$TMP/server.log" 2>&1 &
PID=$!
for _ in $(seq 1 40); do curl -s -o /dev/null "http://127.0.0.1:$PORT/api/rooms" && break; sleep 1; done
echo "▶ 執行 API 測試"
BASE="http://127.0.0.1:$PORT" DB="$TEST_DB" ADMIN_PW="test-admin-pass" MODE="$MODE" V2_HOST="$V2_HOST" \
  CRON_TOKEN_FILE="$TMP/cron_token" SITE_URL="http://127.0.0.1:$PORT" APP_DIR="$APP_DIR" \
  python3 "$APP_DIR/tests/test_api.py"; RC=$?
ERR=$(grep -c Traceback "$TMP/server.log" || true)
echo "▶ 伺服器程式錯誤：$ERR 次"
[[ "$ERR" != "0" ]] && grep -A12 Traceback "$TMP/server.log" | grep -E 'File "/root|Error' | head -10
[[ $RC -eq 0 && "$ERR" == "0" ]] && echo "✅ 全部通過" || echo "❌ 有失敗項目"
exit $(( RC != 0 || ERR != 0 ))
