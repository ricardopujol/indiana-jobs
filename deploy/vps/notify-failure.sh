#!/usr/bin/env bash
# Telegram alert for a failed job-hunt unit. Usage: notify-failure.sh <unit>
# Reads only two keys from the env file (never sources it, never prints the values).
set -euo pipefail

UNIT="${1:-unknown}"
ENV_FILE=/etc/job-hunt/job-hunt.env

read_key() {
  local line value
  line="$(grep -m1 -E "^[[:space:]]*(export[[:space:]]+)?$1=" "$ENV_FILE" 2>/dev/null || true)"
  value="${line#*=}"
  value="${value%$'\r'}"
  # strip optional surrounding quotes
  value="${value#\"}"; value="${value%\"}"
  value="${value#\'}"; value="${value%\'}"
  printf '%s' "$value"
}

TOKEN="$(read_key JOB_HUNT_TELEGRAM_BOT_TOKEN)"
CHAT="$(read_key JOB_HUNT_TELEGRAM_CHAT_ID)"

if [ -z "$TOKEN" ] || [ -z "$CHAT" ]; then
  echo "job-hunt: no Telegram token or chat id in $ENV_FILE; not alerting about $UNIT"
  exit 0
fi

curl -fsS --max-time 20 \
  --data-urlencode "chat_id=$CHAT" \
  --data-urlencode "text=job-hunt: $UNIT failed on $(hostname). journalctl -u $UNIT" \
  "https://api.telegram.org/bot${TOKEN}/sendMessage" >/dev/null \
  || echo "job-hunt: Telegram alert for $UNIT could not be sent"
exit 0
