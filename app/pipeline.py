"""Статус фоновых сборщиков «Казначея» без запуска процессов.

MVP только читает уже существующие артефакты: `freshness.json`, снимки
`crypto_radar.json` / `dd_intraday_signal.json`, lock-файлы и хвосты логов.
Никаких cron-скриптов, сетевых вызовов и изменений `/api/state` здесь нет.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from .config import PROJECT_ROOT, RESEARCH_LATEST_DIR

try:  # Linux/Unix; на остальных платформах running определяем по PID/возрасту.
    import fcntl
except ImportError:  # pragma: no cover - терминал разворачивается на Linux
    fcntl = None  # type: ignore[assignment]

LATEST = RESEARCH_LATEST_DIR
FALLBACK = PROJECT_ROOT / "research" / "dd2_data"
SCRIPTS = PROJECT_ROOT / "scripts"
INTRADAY = SCRIPTS / "intraday_data"
LOG_DIRS = {
    "radar": INTRADAY / "logs" / "crypto_live.log",
    "signal": INTRADAY / "logs" / "signal_cron.log",
    "analytics": SCRIPTS / "dd2_data" / "logs" / "daily_analytics.log",
}
RADAR_TTL = 90
RADAR_CYCLE = 55
ANALYTICS_REQUIRED = (
    "today_v3", "forecast_v3", "alt_stats",
    "attractiveness", "plan", "actions",
)
STATUS_LABEL = {
    "ok": "свежо",
    "running": "выполняется",
    "stale": "устарело",
    "error": "ошибка",
    "missing": "нет данных",
    "unknown": "неизвестно",
}
OVERALL_LABEL = {
    "ok": "Сбор: ок",
    "running": "Сбор: идёт",
    "stale": "Сбор: внимание",
    "error": "Сбор: ошибка",
    "missing": "Сбор: нет данных",
    "unknown": "Сбор: —",
}
_RANK = {"ok": 0, "unknown": 1, "stale": 2, "missing": 3, "error": 4}


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _load(name: str) -> dict:
    """Latest, затем fallback: так же, как читает данные терминал."""
    return _read_json(LATEST / name) or _read_json(FALLBACK / name)


def _iso_age(iso: object) -> int | None:
    text = str(iso or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except Exception:
        return None


def _age_text(sec: int | None) -> str:
    if sec is None:
        return "—"
    if sec < 90:
        return f"{sec} c"
    if sec < 5400:
        return f"{sec // 60} мин"
    if sec < 3 * 86400:
        return f"{sec // 3600} ч"
    return f"{sec // 86400} д"


def _dataset(name: str, datasets: dict) -> dict:
    meta = datasets.get(name) if isinstance(datasets.get(name), dict) else {}
    status = str(meta.get("status") or "missing")
    ttl = 0
    try:
        ttl = int(meta.get("ttl_sec") or 0)
    except (TypeError, ValueError):
        pass
    as_of = str(meta.get("as_of") or "")
    built_at = str(meta.get("built_at") or as_of)
    age = _iso_age(built_at)
    age_basis = "built_at"
    # Для intraday-срезов as_of точнее: built_at обновляется даже при ошибке,
    # а as_of показывает, насколько свежи сами рыночные данные.
    if as_of and ("T" in as_of or " " in as_of):
        as_age = _iso_age(as_of)
        if as_age is not None:
            age = as_age
            age_basis = "as_of"
    if status == "ok":
        if age is None:
            status = "unknown"
        elif ttl > 0 and age > ttl:
            status = "stale"
    return {
        "status": status,
        "as_of": as_of,
        "built_at": built_at,
        "age_sec": age,
        "age_basis": age_basis,
        "ttl_sec": ttl,
        "error": str(meta.get("error") or ""),
        "rows": int(meta.get("rows") or 0) if str(meta.get("rows", "")).isdigit() else 0,
    }


def _worst(statuses) -> str:
    values = [str(x or "unknown") for x in statuses]
    if not values:
        return "missing"
    return max(values, key=lambda x: _RANK.get(x, 1))


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _pid_lock(path: Path, stale_after: int) -> dict:
    """Состояние lock-файла с PID (refresh.lock / signal.lock)."""
    if not path.is_file():
        return {"running": False, "pid": None, "started_at": "", "age_sec": None}
    try:
        mtime = path.stat().st_mtime
        age = max(0, int(time.time() - mtime))
    except OSError:
        return {"running": False, "pid": None, "started_at": "", "age_sec": None}
    pid = None
    try:
        first = path.read_text(encoding="utf-8").splitlines()[0].strip()
        if first.isdigit():
            pid = int(first)
    except (OSError, IndexError):
        pass
    if pid is not None:
        running = _pid_alive(pid)
    else:
        running = age <= stale_after
    return {
        "running": running,
        "pid": pid,
        "started_at": datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds"),
        "age_sec": age,
    }


def _flock_running(path: Path) -> dict:
    """Радар держит flock на постоянном файле; проверяем неблокирующе."""
    if not path.is_file():
        return {"running": False, "pid": None, "started_at": "", "age_sec": None}
    try:
        mtime = path.stat().st_mtime
        age = max(0, int(time.time() - mtime))
    except OSError:
        return {"running": False, "pid": None, "started_at": "", "age_sec": None}
    pid = None
    try:
        first = path.read_text(encoding="utf-8").splitlines()[0].strip()
        if first.isdigit():
            pid = int(first)
    except (OSError, IndexError):
        pass
    running = False
    if fcntl is not None:
        try:
            with path.open("r", encoding="utf-8") as fh:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    running = True
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            running = bool(pid and _pid_alive(pid))
    else:  # pragma: no cover
        running = bool(pid and _pid_alive(pid))
    return {
        "running": running,
        "pid": pid,
        "started_at": datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds"),
        "age_sec": age,
    }


def _tail_line(path: Path) -> str:
    """Последняя содержательная строка лога; заголовки ``===`` пропускаем."""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 8192))
            raw = fh.read()
    except OSError:
        return ""
    lines = raw.decode("utf-8", "replace").splitlines()
    fallback = ""
    for line in reversed(lines):
        text = line.strip()
        if not text:
            continue
        if not fallback:
            fallback = text
        if not text.startswith("==="):
            return text[:300]
    return fallback[:300]


def _job_common(job_id: str, label: str, schedule: str, data_status: str,
                *, running: bool = False, progress: float | None = None,
                progress_label: str = "", started_at: str = "", built_at: str = "",
                age_sec: int | None = None, ttl_sec: int = 0,
                detail: str = "", error: str = "", counts: dict | None = None) -> dict:
    status = "running" if running else data_status
    return {
        "id": job_id,
        "label": label,
        "schedule": schedule,
        "status": status,
        "data_status": data_status,
        "status_label": STATUS_LABEL.get(status, status),
        "data_label": STATUS_LABEL.get(data_status, data_status),
        "running": running,
        "progress": round(progress, 3) if progress is not None else None,
        "progress_label": progress_label,
        "started_at": started_at,
        "built_at": built_at,
        "age_sec": age_sec,
        "ttl_sec": ttl_sec,
        "detail": detail,
        "error": error,
        "message": _tail_line(LOG_DIRS[job_id]),
        "counts": counts or {},
    }


def _radar_job() -> dict:
    raw = _load("crypto_radar.json")
    built = str(raw.get("built_at") or raw.get("as_of") or "")
    age = _iso_age(built)
    try:
        ttl = int(raw.get("ttl_sec") or RADAR_TTL)
    except (TypeError, ValueError):
        ttl = RADAR_TTL
    rows = raw.get("rows") if isinstance(raw.get("rows"), list) else []
    meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    errors = meta.get("errors") if isinstance(meta.get("errors"), list) else []
    status = "missing"
    if raw:
        status = "ok"
        if str(raw.get("mode")) == "error":
            status = "error"
        elif age is None or (ttl > 0 and age > ttl):
            status = "stale"
    lock = _flock_running(INTRADAY / "crypto_live.lock")
    progress = None
    progress_label = ""
    if lock["running"]:
        elapsed = lock.get("age_sec") or 0
        progress = min(0.99, elapsed / RADAR_CYCLE) if elapsed else None
        progress_label = f"тикеры · {elapsed}/{RADAR_CYCLE} c"
    detail = f"{len(rows)} пар · TTL {ttl} c"
    if errors:
        detail += f" · ошибок API {len(errors)}"
    error = str(raw.get("error") or (errors[0] if errors else ""))
    return _job_common(
        "radar", "Радар крипты", "каждую минуту · цикл 55 c", status,
        running=lock["running"], progress=progress, progress_label=progress_label,
        started_at=lock["started_at"], built_at=built, age_sec=age, ttl_sec=ttl,
        detail=detail, error=error, counts={"rows": len(rows)},
    )


def _signal_job(freshness: dict) -> dict:
    ds = freshness.get("datasets") if isinstance(freshness.get("datasets"), dict) else {}
    signal = _dataset("intraday_signal", ds)
    ledger = _dataset("intraday_ledger", ds)
    data_status = _worst((signal["status"], ledger["status"]))
    error = signal["error"] or ledger["error"]
    built = signal["built_at"] or ledger["built_at"]
    age = signal["age_sec"] if signal["age_sec"] is not None else ledger["age_sec"]
    ttl = signal["ttl_sec"] or ledger["ttl_sec"]
    raw = _load("dd_intraday_signal.json")
    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    symbols = int(raw.get("symbols") or 0)
    signals = int(stats.get("signals") or 0)
    candidates = int(stats.get("candidates") or 0)
    checked = int(stats.get("checked") or 0)
    detail = f"{symbols} пар · сигналов {signals} · кандидатов {candidates}"
    if checked:
        detail += f" · проверено {checked}"
    hb = _read_json(PROJECT_ROOT / "data" / "research" / "heartbeats" / "signal.json")
    hb_status = str(hb.get("status") or "")
    hb_error = str(hb.get("error") or hb.get("last_error") or "")
    last_success = str(hb.get("last_success_at") or "")
    last_success_age = _iso_age(last_success)
    if last_success_age is not None:
        detail += f" · успех {_age_text(last_success_age)} назад"
    if not error and hb_status == "error" and hb_error:
        error = hb_error
    lock = _pid_lock(PROJECT_ROOT / "data" / "research" / "signal.lock", 900)
    progress_label = ""
    if lock["running"]:
        progress_label = f"этап выполняется · {_age_text(lock.get('age_sec'))}"
    return _job_common(
        "signal", "Paper-сигнал", "каждые 15 минут", data_status,
        running=lock["running"], progress_label=progress_label,
        started_at=lock["started_at"], built_at=built, age_sec=age, ttl_sec=ttl,
        detail=detail, error=error,
        counts={"symbols": symbols, "signals": signals,
                "candidates": candidates, "checked": checked},
    )


def _analytics_job(freshness: dict) -> dict:
    ds = freshness.get("datasets") if isinstance(freshness.get("datasets"), dict) else {}
    items = [_dataset(name, ds) for name in ANALYTICS_REQUIRED]
    statuses = [item["status"] for item in items]
    data_status = _worst(statuses)
    fresh = sum(1 for x in statuses if x == "ok")
    stale = sum(1 for x in statuses if x in ("stale", "unknown"))
    missing = sum(1 for x in statuses if x == "missing")
    errors = sum(1 for x in statuses if x == "error")
    detail = f"{fresh}/{len(items)} срезов свежие"
    if stale:
        detail += f" · устарело {stale}"
    if missing:
        detail += f" · нет {missing}"
    if errors:
        detail += f" · ошибок {errors}"
    built_at = max((x["built_at"] for x in items if x["built_at"]), default="")
    age = _iso_age(built_at)
    ttl = max((x["ttl_sec"] for x in items if x["ttl_sec"]), default=86400)
    error = next((x["error"] for x in items if x["error"]), "")
    lock = _pid_lock(PROJECT_ROOT / "data" / "research" / "refresh.lock", 3600)
    progress_label = ""
    if lock["running"]:
        progress_label = f"этап выполняется · {_age_text(lock.get('age_sec'))}"
    return _job_common(
        "analytics", "Аналитика", "каждый час :06 · пересчёт при устаревании", data_status,
        running=lock["running"], progress_label=progress_label,
        started_at=lock["started_at"], built_at=built_at, age_sec=age, ttl_sec=ttl,
        detail=detail, error=error,
        counts={"fresh": fresh, "total": len(items), "stale": stale,
                "missing": missing, "errors": errors},
    )


def snapshot() -> dict:
    """Сводка о трёх фоновых заданиях; безопасна при отсутствии файлов."""
    freshness = _read_json(LATEST / "freshness.json")
    jobs = [_radar_job(), _signal_job(freshness), _analytics_job(freshness)]
    data_statuses = [job["data_status"] for job in jobs]
    if "error" in data_statuses:
        overall = "error"
    elif "missing" in data_statuses:
        overall = "missing"
    elif any(x in ("stale", "unknown") for x in data_statuses):
        overall = "stale"
    elif any(job["running"] for job in jobs):
        overall = "running"
    else:
        overall = "ok"
    running = sum(1 for job in jobs if job["running"])
    fresh = sum(1 for job in jobs if job["data_status"] == "ok")
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "overall": {
            "status": overall,
            "label": OVERALL_LABEL.get(overall, "Сбор: —"),
            "running": running,
            "fresh": fresh,
            "jobs": len(jobs),
        },
        "jobs": jobs,
    }


def _bar(job: dict) -> str:
    if job.get("running"):
        progress = job.get("progress")
        if progress is None:
            return '<div class="pl-bar indet"><i></i></div>'
        width = max(2.0, min(100.0, float(progress) * 100))
        return f'<div class="pl-bar"><i style="width:{width:.1f}%"></i></div>'
    age, ttl = job.get("age_sec"), job.get("ttl_sec")
    if age is None or not ttl:
        return ""
    width = max(2.0, min(100.0, float(age) / float(ttl) * 100))
    cls = str(job.get("data_status") or "")
    return f'<div class="pl-bar age {escape(cls)}"><i style="width:{width:.1f}%"></i></div>'


def _fresh_line(job: dict) -> str:
    age, ttl = job.get("age_sec"), job.get("ttl_sec")
    if job.get("data_status") == "missing":
        return "снимок ещё не опубликован"
    if age is None:
        return "время публикации неизвестно"
    text = f"снимок {_age_text(age)} назад"
    if ttl:
        text += f" · TTL {_age_text(ttl)}"
    return text


def _progress_line(job: dict) -> str:
    if job.get("running"):
        return str(job.get("progress_label") or "этап выполняется")
    if job.get("data_status") in ("stale", "missing", "error"):
        return "ожидает пересчёта"
    return "ожидает следующего тика"


def fragment(snap: dict) -> str:
    """HTML-панель пайплайна; используется и на главной, и в /frag/pipeline."""
    overall = snap.get("overall") if isinstance(snap.get("overall"), dict) else {}
    status = str(overall.get("status") or "unknown")
    label = str(overall.get("label") or OVERALL_LABEL.get(status, "Сбор: —"))
    label_cls = "running" if status == "running" else status
    if label_cls not in ("ok", "running", "stale", "error"):
        label_cls = ""
    running = int(overall.get("running") or 0)
    fresh = int(overall.get("fresh") or 0)
    jobs = snap.get("jobs") if isinstance(snap.get("jobs"), list) else []
    generated = str(snap.get("generated_at") or "")
    try:
        ts = datetime.fromisoformat(generated.replace("Z", "+00:00")).astimezone()
        checked = ts.strftime("%H:%M:%S")
    except Exception:
        checked = "—"
    title = f"{label} · в работе {running} · свежих {fresh}/{len(jobs)}"
    cards = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        job_status = str(job.get("status") or "unknown")
        card_cls = job_status if job_status in ("ok", "running", "stale", "error") else ""
        badge_cls = "running" if job_status == "running" else job_status
        if badge_cls not in ("ok", "running", "stale", "error"):
            badge_cls = ""
        message = str(job.get("message") or "")
        error = str(job.get("error") or "")
        msg_html = ""
        if error:
            msg_html = (f'<div class="pl-error" title="{escape(error)}">'
                        f'{escape(error)}</div>')
        elif message:
            msg_html = (f'<div class="pl-msg" title="{escape(message)}">'
                        f'<b>лог:</b> {escape(message)}</div>')
        cards.append(f"""
        <article class="pl-card st-{escape(card_cls)}" data-job="{escape(str(job.get('id') or ''))}">
          <div class="pl-head">
            <span class="pl-dot"></span>
            <h3>{escape(str(job.get('label') or '—'))}</h3>
            <span class="fresh {escape(badge_cls)}">{escape(str(job.get('status_label') or '—'))}</span>
          </div>
          <div class="pl-meta"><span>{escape(str(job.get('schedule') or '—'))}</span>
            <span>{escape(str(job.get('detail') or '—'))}</span></div>
          {_bar(job)}
          <div class="pl-line">{escape(_progress_line(job))}</div>
          <div class="pl-detail">{escape(_fresh_line(job))}</div>
          {msg_html}
        </article>""")
    return f"""
    <div class="pl-root" data-overall="{escape(status)}" data-label="{escape(label)}"
         data-title="{escape(title)}">
      <div class="pl-top">
        <span class="fresh {escape(label_cls)}">{escape(label)}</span>
        <span class="pl-sum">в работе {running} · свежих {fresh}/{len(jobs)}</span>
        <span class="pl-ts">проверено {checked}</span>
      </div>
      <div class="pl-grid">{''.join(cards)}</div>
      <div class="pl-foot">MVP: freshness.json · опубликованные снимки · lock-файлы · процессы не запускаются</div>
    </div>"""
