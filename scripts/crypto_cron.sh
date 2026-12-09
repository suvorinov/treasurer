#!/usr/bin/env bash
# Live-радар крипты и альтов: короткий цикл на 55 секунд, запускать каждую минуту.
# Внутри тикеры обновляются каждые 15 секунд, 1m-бары — раз в минуту,
# funding/open interest — раз в 5 минут. Публикация atomic: приложение видит
# только готовый снимок data/research/latest/crypto_radar.json.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONUNBUFFERED=1

PY=.venv/bin/python
if [[ ! -x "$PY" ]]; then PY=python3; fi
mkdir -p scripts/intraday_data/logs
LOG=scripts/intraday_data/logs/crypto_live.log
STATUS=0

{
  echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) crypto live radar ==="
  "$PY" scripts/crypto_live.py --loop --interval 15 --duration 55 \
    --top "${CRYPTO_LIVE_TOP:-60}" \
    --deriv-top "${CRYPTO_LIVE_DERIV_TOP:-20}" \
    --quiet || STATUS=$?
} >> "$LOG" 2>&1

tail -n 2 "$LOG"
exit "$STATUS"
