#!/usr/bin/env bash
# Обновление живого paper-сигнала; запускать каждые 15 минут (см. deploy/).
# Докачивает только новые свечи, затем atomic-публикует dd_intraday_signal.json
# и пересчитывает paper-ledger dd_intraday_ledger.json по тем же свечам.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONUNBUFFERED=1

PY=.venv/bin/python
if [[ ! -x "$PY" ]]; then PY=python3; fi
mkdir -p scripts/intraday_data/logs
LOG=scripts/intraday_data/logs/signal_cron.log
STATUS=0

{
  echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) intraday signal ==="
  RC=0
  "$PY" scripts/refresh_research.py --signal-only --signal-update || RC=$?

  # 2 = lock занят другим экземпляром. Это не ошибка: следующий тик повторит,
  # а heartbeat и ops_check следят за реально зависшими обновлениями.
  if (( RC == 2 )); then
    echo "signal: обновление уже выполняется, пропуск"
    exit 0
  fi

  "$PY" scripts/check_freshness.py --require intraday_signal,intraday_ledger --quiet || STATUS=$?
  (( RC == 0 )) || STATUS=$RC
} >> "$LOG" 2>&1

tail -n 4 "$LOG"
exit "$STATUS"
