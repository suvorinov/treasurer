#!/usr/bin/env bash
# Пересчёт исследования без обращения к сети.
set -euo pipefail
cd "$(dirname "$0")"
source ./dd_config.sh

for stage in \
  "dd_scan2.py scan" \
  "dd_report.py" \
  "dd_features.py" \
  "dd_combo.py" \
  "dd_path.py grid --no-governor --out dd_path_nogov.json" \
  "dd_path.py grid --out dd_path_gov.json" \
  "dd_scale.py" \
  "dd_walk.py --only placebo --out dd_walk_placebo.json" \
  "dd_walk.py --only surface --out dd_walk_surface.json" \
  "dd_walk.py --only wf --out dd_walk_wf.json" \
  "dd_today.py"
do
  echo "=== $stage ==="
  # shellcheck disable=SC2086
  $PY $stage $COMMON 2>&1 | tee "$DD_DATA/logs/$(echo "$stage" | tr ' /' '__').log"
done

echo "Готово. Отчёт: $DD_DATA/dd_today.html"
