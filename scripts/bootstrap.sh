#!/usr/bin/env bash
# Первичная раскатка «Казначея» на чистом сервере после git clone.
#
# Делает всё нужное для работы сервиса:
#   - создаёт .env из .env.example (если нет);
#   - ставит Python-зависимости и инициализирует SQLite;
#   - докачивает историю свечей и публикует первые снимки (радар, paper-сигнал,
#     суточная аналитика), чтобы «Пайплайн данных» не был пустым;
#   - устанавливает cron-блок для живого сбора;
#   - запускает веб-сервис в фоне.
#
# Идемпотентен: повторный запуск безопасен. Тяжёлые шаги можно пропускать
# переменными окружения (см. ниже).
#
# Использование:
#   ./scripts/bootstrap.sh
#
# Переменные:
#   SEED_TOP=20          пар для первичной истории paper-сигнала (0 — пропустить)
#   CANDLES_TOP=240      монет для суточной аналитики (первый прогон)
#   CANDLES_DAYS=1095    глубина докачки дневных свечей при первом прогоне
#   SKIP_ANALYTICS=1     не запускать суточную аналитику (только живые данные)
#   SKIP_CRON=1          не трогать crontab
#   SKIP_START=1         не запускать веб-сервис
#   PORT=8600            порт сервиса (берётся из .env, если уже задан)
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$PWD"
PY=.venv/bin/python
SEED_TOP="${SEED_TOP:-20}"
CANDLES_TOP="${CANDLES_TOP:-240}"
CANDLES_DAYS="${CANDLES_DAYS:-1095}"
SKIP_ANALYTICS="${SKIP_ANALYTICS:-0}"
SKIP_CRON="${SKIP_CRON:-0}"
SKIP_START="${SKIP_START:-0}"

log()  { printf '\n==> %s\n' "$*"; }
warn() { printf '\n[warn] %s\n' "$*" >&2; }
have() { command -v "$1" >/dev/null 2>&1; }

log "Казначей: первичная раскатка в $ROOT"

if [[ ! -f .env ]]; then
  cp .env.example .env
  log "создан .env из .env.example (проверьте PORT/ALERT_WEBHOOK_URL/PROXY_URL)"
else
  log ".env уже есть — не трогаю"
fi

# Подхватываем .env, но явные переменные окружения имеют приоритет.
_env_port="${PORT-}"
_env_seed="${SEED_TOP-}"
_env_ctop="${CANDLES_TOP-}"
_env_cdays="${CANDLES_DAYS-}"
set -a
# shellcheck disable=SC1091
source <(sed 's/\r$//' .env)
set +a
[[ -n "$_env_port" ]] && PORT="$_env_port"
[[ -n "$_env_seed" ]] && SEED_TOP="$_env_seed"
[[ -n "$_env_ctop" ]] && CANDLES_TOP="$_env_ctop"
[[ -n "$_env_cdays" ]] && CANDLES_DAYS="$_env_cdays"
export PORT SEED_TOP CANDLES_TOP CANDLES_DAYS

mkdir -p data scripts/intraday_data/logs scripts/dd2_data/logs .run

log "Python-зависимости и проверка"
make install
make seed-db

if [[ "$SEED_TOP" != "0" ]]; then
  log "Первичная история свечей для paper-сигнала (SEED_TOP=$SEED_TOP, разовый тяжёлый шаг)"
  "$PY" scripts/intraday_signal.py --seed-top "$SEED_TOP" --limit "$SEED_TOP" \
    || warn "не удалось докачать историю свечей (проверьте сеть/PROXY_URL). Можно повторить: make seed SEED_TOP=$SEED_TOP"
else
  log "SEED_TOP=0 — пропускаю докачку истории свечей"
fi

log "Live-радар крипты: первый снимок"
"$PY" scripts/crypto_live.py --top "${RADAR_TOP:-60}" --deriv-top "${RADAR_DERIV_TOP:-20}" \
  --min-rows "${RADAR_MIN_ROWS:-10}" || warn "радар не собрал снимок (проверьте сеть/биржи)"

log "Paper-сигнал и ledger: первый снимок"
"$PY" scripts/refresh_research.py --signal-only --signal-update \
  || warn "paper-сигнал не опубликован (проверьте сеть/кэш свечей)"

if [[ "$SKIP_ANALYTICS" != "1" ]]; then
  log "Суточная аналитика: первый полный прогон (может занять несколько минут)"
  # Для run_daily.sh нужен symbols.json (обычно уже есть в git).
  if [[ ! -s scripts/dd2_data/symbols.json ]]; then
    log "Список торговых пар (symbols.json)"
    (cd scripts && "$ROOT/$PY" dd_scan2.py symbols ${PROXY_URL:+--proxy "$PROXY_URL"}) \
      || warn "не удалось получить symbols.json; run_daily попробует сам"
  fi
  # --skip-candles: dd_update_candles.py в репозитории нет; реальные дневные
  # свечи докачает run_daily.sh внутри --v3-mode daily.
  "$PY" scripts/refresh_research.py \
    --v3-mode daily \
    --candles-top "$CANDLES_TOP" --candles-days "$CANDLES_DAYS" \
    --skip-candles --skip-micro --skip-enrich \
    || warn "суточная аналитика завершилась с ошибкой (смотрите scripts/dd2_data/logs/daily_analytics.log)"
else
  log "SKIP_ANALYTICS=1 — пропускаю суточную аналитику"
fi

log "Свежесть опубликованных срезов"
"$PY" scripts/check_freshness.py --require all --allow-missing || true

if [[ "$SKIP_CRON" != "1" ]]; then
  if have crontab; then
    log "Установка cron-блока (живой радар/сигнал/аналитика/ops-check)"
    python3 scripts/cron_tool.py install
    python3 scripts/cron_tool.py check
  else
    warn "crontab не найден — пропускаю установку cron. Установите cron и выполните: make cron-install"
  fi
else
  log "SKIP_CRON=1 — пропускаю установку cron"
fi

if [[ "$SKIP_START" != "1" ]]; then
  log "Запуск веб-сервиса"
  make start
else
  log "SKIP_START=1 — веб-сервис не запускал"
fi

log "Готово"
"$PY" scripts/check_freshness.py --require intraday_signal --allow-missing || true
echo
echo "Полезные команды:"
echo "  make status      # PID/порт"
echo "  make summary     # сервис + свежесть + сигнал + радар"
echo "  make logs        # лог веб-сервиса"
echo "  make cron-check  # проверить cron"
echo "  make freshness   # свежесть всех срезов"
echo
echo "Логи cron:"
echo "  tail -f scripts/intraday_data/logs/crypto_live.log"
echo "  tail -f scripts/intraday_data/logs/signal_cron.log"
echo "  tail -f scripts/dd2_data/logs/daily_analytics.log"
echo "  tail -f scripts/intraday_data/logs/ops_check.log"
