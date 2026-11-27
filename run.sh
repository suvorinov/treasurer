#!/usr/bin/env bash
# Локальный запуск терминала без Docker.
set -euo pipefail
cd "$(dirname "$0")"

# .env используется и локально, и в Docker (там его подключает compose).
if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source <(sed 's/\r$//' .env)
  set +a
fi

python3 -m venv .venv 2>/dev/null || true
VENV_PYTHON=.venv/bin/python
"$VENV_PYTHON" -m pip install -q -r requirements.txt
mkdir -p "${DATA_DIR:-data}"

exec .venv/bin/uvicorn app.app:app --host 0.0.0.0 --port "${PORT:-8600}" --reload
