#!/usr/bin/env bash
# Полный конвейер: данные → исследование → итоговая аналитика.
# Пропускает этапы, у которых уже есть результат (FORCE=1 перезапускает всё).
set -euo pipefail
cd "$(dirname "$0")"
source ./dd_config.sh

FORCE="${FORCE:-0}"
LOG="$DD_DATA/logs"

step() {
  local name="$1"; shift
  local marker="$1"; shift
  if [[ "$FORCE" != "1" && -e "$marker" ]]; then
    echo "=== $name: пропуск (есть $marker) ==="
    return 0
  fi
  echo "=== $name ==="
  "$@" 2>&1 | tee "$LOG/${name}.log"
}

# 1. Данные
step symbols "$DD_DATA/symbols.json" $PY dd_scan2.py symbols $COMMON
step prices  "$DD_DATA/prices/BTC.json" $PY dd_scan2.py prices $COMMON
step enrich  "$DD_DATA/logs/enrich.done" bash -c "$PY dd_scan2.py enrich $COMMON && touch '$DD_DATA/logs/enrich.done'"

# 2. Окна и описательная статистика
step scan     "$DD_DATA/dd_windows.csv"  $PY dd_scan2.py scan $COMMON
step report   "$DD_DATA/dd_report.json"  $PY dd_report.py $COMMON
step features "$DD_DATA/dd_features.json" $PY dd_features.py $COMMON
step combo    "$DD_DATA/dd_combo.json"   $PY dd_combo.py $COMMON

# 3. Симулятор стратегии
step path_nogov "$DD_DATA/dd_path_nogov.json" \
  $PY dd_path.py grid $COMMON --no-governor --out dd_path_nogov.json
step path_gov   "$DD_DATA/dd_path_gov.json" \
  $PY dd_path.py grid $COMMON --out dd_path_gov.json

# 4. Масштабирование и робастность
step scale "$DD_DATA/dd_scale.json" $PY dd_scale.py $COMMON
step walk_placebo "$DD_DATA/dd_walk_placebo.json" \
  $PY dd_walk.py $COMMON --only placebo --out dd_walk_placebo.json
step walk_surface "$DD_DATA/dd_walk_surface.json" \
  $PY dd_walk.py $COMMON --only surface --out dd_walk_surface.json
step walk_wf "$DD_DATA/dd_walk_wf.json" \
  $PY dd_walk.py $COMMON --only wf --out dd_walk_wf.json

# 5. Итоговая аналитика на текущую дату
echo "=== today ==="
$PY dd_today.py $COMMON 2>&1 | tee "$LOG/today.log"

echo
echo "ГОТОВО. Итоговая аналитика:"
echo "  $DD_DATA/dd_today.html   — отчёт со списком активов на сегодня"
echo "  $DD_DATA/dd_today.json   — машиночитаемый результат"
echo "  $DD_DATA/dd_today_candidates.csv — кандидаты (если есть)"
echo "  Логи этапов: $LOG"
