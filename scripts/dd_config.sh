#!/usr/bin/env bash
# Общие параметры исследования. Подключается остальными скриптами.

export DD_DATA="${DD_DATA:-$(pwd)/dd2_data}"
export PY="${PY:-python3}"

# Цель, сумма, срок — можно переопределить при вызове: GOAL=3 ./run_all.sh
export GOAL="${GOAL:-2.0}"
export AMOUNT="${AMOUNT:-1000000}"
export HORIZON="${HORIZON:-150}"

# Издержки и точность
export FEE="${FEE:-0.001}"
export FUNDING="${FUNDING:-0.0003}"
export RUNS="${RUNS:-300}"
export SEED="${SEED:-42}"
export TOP="${TOP:-100}"
export MIN_QVOL="${MIN_QVOL:-1000000}"

export COMMON="--goal $GOAL --amount $AMOUNT --horizon $HORIZON \
--fee $FEE --funding $FUNDING --runs $RUNS --seed $SEED \
--top $TOP --min-qvol $MIN_QVOL"

mkdir -p "$DD_DATA/logs"
echo "Данные: $DD_DATA"
echo "Цель: ${GOAL}x | Сумма: $AMOUNT ₽ | Срок: $HORIZON дней | Прогонов: $RUNS"
