#!/usr/bin/env bash
# Проверка свежести и внешние алерты; запускать каждые 5 минут (см. deploy/).
# Скрипт ничего не пересчитывает и не меняет /api/state: только читает
# freshness.json, heartbeat-файлы, lock-файлы и отправляет уведомление,
# если настроен ALERT_WEBHOOK_URL или Telegram-бот.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONUNBUFFERED=1

PY=.venv/bin/python
if [[ ! -x "$PY" ]]; then PY=python3; fi
STATUS=0

echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) ops check ==="
"$PY" scripts/ops_check.py --quiet || STATUS=$?

exit "$STATUS"
