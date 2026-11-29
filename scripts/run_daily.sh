#!/usr/bin/env bash
# Быстрый ежедневный цикл: докачать новое и получить список на сегодня.
set -euo pipefail
cd "$(dirname "$0")"
source ./dd_config.sh

echo "=== Докачка новых свечей ==="
$PY dd_scan2.py prices $COMMON --update 2>&1 | tee "$DD_DATA/logs/daily_prices.log"

echo "=== Аналитика на текущую дату ==="
$PY dd_today.py $COMMON 2>&1 | tee "$DD_DATA/logs/daily_today.log"

echo
echo "Отчёт: $DD_DATA/dd_today.html"
