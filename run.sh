#!/usr/bin/env bash
# Локальный запуск терминала без Docker.
set -euo pipefail
cd "$(dirname "$0")"

# .env используется и локально, и в Docker (там его подключает compose).
# Явно заданные PORT/HOST имеют приоритет над .env: так работают make run PORT=9000
# и разовый запуск PORT=9000 ./run.sh.
ENV_PORT="${PORT-}"
ENV_HOST="${HOST-}"
if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source <(sed 's/\r$//' .env)
  set +a
fi
[[ -n "$ENV_PORT" ]] && PORT="$ENV_PORT"
[[ -n "$ENV_HOST" ]] && HOST="$ENV_HOST"

python3 -m venv .venv 2>/dev/null || true
VENV_PYTHON=.venv/bin/python
"$VENV_PYTHON" -m pip install -q -r requirements.txt
mkdir -p "${DATA_DIR:-data}"

exec .venv/bin/uvicorn app.app:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8600}" --reload
