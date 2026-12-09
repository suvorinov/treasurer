"""Фоновые пересчёты research v3 и живого paper-сигнала по запросу пользователя.

Модуль не импортирует research-скрипты: он только запускает существующий
`scripts/refresh_research.py` отдельным процессом и хранит статус задачи в
памяти процесса. Это позволяет не блокировать HTTP-запрос на время пересчёта
и не смешивать исследование с live-опросом `/api/state`.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import PROJECT_ROOT

PY = PROJECT_ROOT / ".venv" / "bin" / "python"
if not PY.is_file():
    PY = Path(sys.executable)
SCRIPT = PROJECT_ROOT / "scripts" / "refresh_research.py"

JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()
_MAX_JOBS = 20
_TIMEOUT_SEC = 7200


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate(body: dict) -> tuple[str, float, float, int]:
    if not isinstance(body, dict):
        raise ValueError("ожидается JSON-объект")
    mode = str(body.get("mode", "today"))
    if mode not in ("today", "full", "signal"):
        raise ValueError("mode должен быть today, full или signal")
    if mode == "signal":
        return mode, 2.0, 1_000_000, 150

    def number(key: str, default, cast, lo, hi):
        try:
            value = cast(body.get(key, default))
        except (TypeError, ValueError):
            raise ValueError(f"{key}: некорректное число")
        if not lo <= value <= hi:
            raise ValueError(f"{key}: допустимо от {lo} до {hi}")
        return value

    goal = number("goal", 2.0, float, 1.01, 20.0)
    amount = number("amount", 1_000_000, float, 1_000, 1_000_000_000)
    horizon = number("horizon", 150, int, 30, 3650)
    return mode, goal, amount, horizon


def _summary(mode: str) -> dict:
    """Компактный результат для панели после успешного пересчёта."""
    from .research import signal_snapshot, snapshot

    if mode == "signal":
        sig = signal_snapshot()
        return {
            "mode": "signal",
            "as_of": sig.get("as_of", ""),
            "signals": len(sig.get("signals") or []),
            "candidates": len(sig.get("candidates") or []),
            "freshness": (sig.get("freshness") or {}).get("status", ""),
        }

    snap = snapshot()
    v3 = snap.get("v3", {})
    today = v3.get("today", {}) if isinstance(v3, dict) else {}
    full = (today.get("feasibility") or {}).get("full") or {}
    forecast = snap.get("forecast", {})
    return {
        "date": today.get("date", ""),
        "goal": today.get("goal"),
        "amount": today.get("amount"),
        "horizon": today.get("horizon"),
        "candidates": len(today.get("candidates") or []),
        "mean": full.get("mean"),
        "p_goal": full.get("p_goal"),
        "forecast_rows": len(forecast.get("rows") or []),
    }


def _worker(job_id: str, cmd: list[str], mode: str) -> None:
    try:
        proc = subprocess.run(cmd, cwd=str(PROJECT_ROOT), capture_output=True,
                              text=True, timeout=_TIMEOUT_SEC)
        out = (proc.stdout + "\n" + proc.stderr).strip()
        with _LOCK:
            job = JOBS.get(job_id)
            if job is None:
                return
            job["log"] = out[-4000:]
            if proc.returncode == 0:
                job["result"] = _summary(mode)
                job["status"] = "done"
            else:
                job["status"] = "error"
                job["error"] = (out.splitlines()[-1] if out
                                else f"процесс завершился с кодом {proc.returncode}")
    except subprocess.TimeoutExpired:
        with _LOCK:
            if job_id in JOBS:
                JOBS[job_id].update(status="error", error="таймаут пересчёта (2 ч)")
    except Exception as exc:  # pragma: no cover - защита HTTP-потока
        with _LOCK:
            if job_id in JOBS:
                JOBS[job_id].update(status="error", error=str(exc))
    finally:
        with _LOCK:
            if job_id in JOBS:
                JOBS[job_id]["finished"] = _now()


def start(body: dict) -> str:
    mode, goal, amount, horizon = _validate(body)
    with _LOCK:
        if any(j.get("status") == "running" for j in JOBS.values()):
            raise RuntimeError("пересчёт уже выполняется")
        job_id = uuid.uuid4().hex[:10]
        JOBS[job_id] = {
            "id": job_id,
            "status": "running",
            "mode": mode,
            "params": {"goal": goal, "amount": amount, "horizon": horizon},
            "started": _now(),
            "finished": None,
            "log": "",
            "error": None,
            "result": None,
        }
        while len(JOBS) > _MAX_JOBS:
            oldest = min(JOBS, key=lambda k: JOBS[k]["started"])
            JOBS.pop(oldest, None)

    if mode == "signal":
        cmd = [str(PY), str(SCRIPT), "--signal-only", "--signal-update"]
    else:
        cmd = [str(PY), str(SCRIPT), "--skip-candles", "--skip-micro",
               "--skip-enrich", "--skip-core", "--skip-alt-stats", "--skip-signal",
               "--v3-mode", mode, "--goal", str(goal), "--amount", str(amount),
               "--horizon", str(horizon)]
    thread = threading.Thread(target=_worker, args=(job_id, cmd, mode),
                              daemon=True, name=f"research-{job_id}")
    thread.start()
    return job_id


def status(job_id: str) -> dict | None:
    with _LOCK:
        job = JOBS.get(job_id)
        return dict(job) if job else None


def latest() -> dict | None:
    with _LOCK:
        if not JOBS:
            return None
        job = max(JOBS.values(), key=lambda j: j["started"])
        return dict(job)
