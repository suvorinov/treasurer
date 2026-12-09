#!/usr/bin/env bash
# Ежедневное добавление данных и публикация аналитики альтов.
# Cron вызывает скрипт каждый час; тяжёлый пересчёт запускается только если
# обязательные срезы в freshness.json устарели (см. deploy/). Пропущенный
# из-за сна запуск догоняется на ближайшем тике.
# Сеть нужна только для докачки свечей; вся статистика считается из кэша.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONUNBUFFERED=1

PY=.venv/bin/python
if [[ ! -x "$PY" ]]; then PY=python3; fi
mkdir -p scripts/dd2_data/logs
LOG=scripts/dd2_data/logs/daily_analytics.log
REQUIRED=today_v3,forecast_v3,alt_stats,attractiveness,plan,actions
STATUS=0
RC=0

{
  echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) daily analytics ==="

  # Дешёвая проверка вместо маркера: если данные свежие, пересчёт не нужен.
  if [[ "${FORCE_DAILY:-0}" != "1" ]] && \
     "$PY" scripts/check_freshness.py --require "$REQUIRED" --quiet; then
    echo "daily analytics skipped: published data fresh"
    exit 0
  fi

  # --skip-core раньше оставлял attractiveness/plan/actions без обновления:
  # через сутки они становились stale, хотя остальные срезы были свежими.
  "$PY" scripts/refresh_research.py \
    --v3-mode daily \
    --candles-top 240 --candles-days 3 \
    --skip-micro --skip-enrich || RC=$?

  # 2 = lock занят другим пересчётом. Это не ошибка: следующий тик повторит.
  if (( RC == 2 )); then
    echo "daily analytics skipped: another refresh is running"
    exit 0
  fi

  "$PY" scripts/check_freshness.py --require "$REQUIRED" --quiet || STATUS=$?
} >> "$LOG" 2>&1

tail -n 4 "$LOG"
exit "$STATUS"
