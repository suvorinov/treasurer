#!/usr/bin/env python3
"""MVP refresh: пересчитать research-датасеты и опубликовать latest + freshness.

Запуск из корня проекта:
  .venv/bin/python scripts/refresh_research.py --enrich-top 60
  .venv/bin/python scripts/refresh_research.py --skip-candles --skip-micro --skip-enrich
Без сети v3 публикуется из уже подготовленного scripts/dd2_data. Режимы:
`--v3-mode today` (пересчёт dd_today с --goal/--amount/--horizon), `daily`
(докачка свечей) и `full` (полный конвейер run_all.sh FORCE=1).
Вместе с v3 публикуется сценарный прогноз альтов (`dd_forecast.json`);
`--skip-forecast` оставляет ранее посчитанный файл. Полная 3-летняя статистика
по всем алтам (`dd_alt_stats.json` + `dd_alt_series.json`) считается отдельно и
публикуется тем же скриптом; `--skip-alt-stats` оставляет прежний срез.
Живой paper-сигнал (`dd_intraday_signal.json`) публикуется отдельно:
`--signal-only --signal-update` для cron каждые 15 минут, `--skip-signal` —
чтобы не трогать его при пересчёте исследования из UI. Вместе с сигналом
пересчитывается paper-ledger (`dd_intraday_ledger.json`): исходы после
горизонта удержания, net после издержек, MFE/MAE и placebo.
`--skip-core` оставляет архивные dd_alts_* без пересчёта.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
DD2 = RESEARCH / "dd2_data"
SCRIPTS = ROOT / "scripts"
V3_DD2 = SCRIPTS / "dd2_data"
LATEST = ROOT / "data" / "research" / "latest"
LOCK = ROOT / "data" / "research" / "refresh.lock"
# Отдельный lock для живого сигнала: суточный пересчёт идёт десятки минут,
# и раньше он блокировал 15-минутный cron, из-за чего сигнал устаревал.
SIGNAL_LOCK = ROOT / "data" / "research" / "signal.lock"
SIGNAL_LOCK_STALE = 900
FRESHNESS_LOCK = ROOT / "data" / "research" / "freshness.lock"
HEARTBEATS = ROOT / "data" / "research" / "heartbeats"


def _lock_owner_alive(path: Path) -> bool | None:
    """True/False по PID в lock; None — старый формат без PID."""
    try:
        first = path.read_text(encoding="utf-8").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    if not first.isdigit():
        return None
    try:
        os.kill(int(first), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def acquire_lock(path: Path, stale_after: int) -> bool:
    """Атомарно захватывает lock; снимает только мёртвый/устаревший."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o664)
        except FileExistsError:
            alive = _lock_owner_alive(path)
            if alive is False:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                continue
            if alive is True:
                return False
            try:
                age = time.time() - path.stat().st_mtime
            except FileNotFoundError:
                continue
            if age >= stale_after:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                continue
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()}\n{now_iso()}\n")
        return True
    return False


def release_lock(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


# v3-пайплайн живёт в scripts/ (там свежие свечи и walk-forward). В терминал
# попадают только агрегаты: копируем их и в research/dd2_data как fallback.
V3_FILES = (
    ("today_v3", "dd_today.json", "dd_v3_today.json"),
    ("walk_v3", "dd_walk_wf.json", "dd_v3_walk_wf.json"),
    ("placebo_v3", "dd_walk_placebo.json", "dd_v3_walk_placebo.json"),
    ("forecast_v3", "dd_forecast.json", "dd_forecast.json"),
)
ALT_FILES = (
    ("alt_stats", "dd_alt_stats.json", "dd_alt_stats.json"),
    ("alt_series", "dd_alt_series.json", "dd_alt_series.json"),
)
SIGNAL_FILES = (
    ("intraday_signal", "dd_intraday_signal.json", "dd_intraday_signal.json"),
)
SIGNAL_SRC = SCRIPTS / "intraday_data" / "dd_intraday_signal.json"
SIGNAL_TTL = 3600
LEDGER_FILES = (
    ("intraday_ledger", "dd_intraday_ledger.json", "dd_intraday_ledger.json"),
)
LEDGER_SRC = SCRIPTS / "intraday_data" / "dd_intraday_ledger.json"
V3_STALE_DAYS = 2
CORE_STALE_DAYS = 2
FORECAST_TOP = 20
FORECAST_RUNS = 800


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _meta_newer(new: dict, old: dict) -> bool:
    """True, если запись `new` опубликована позже `old` (по built_at)."""
    new_age = _iso_age_sec(str(new.get("built_at") or new.get("as_of") or ""))
    old_age = _iso_age_sec(str(old.get("built_at") or old.get("as_of") or ""))
    if new_age is None:
        return old_age is None
    if old_age is None:
        return True
    return new_age <= old_age


def publish_freshness(datasets: dict) -> None:
    """Публикует freshness.json, не откатывая более свежие чужие срезы.

    Суточный пересчёт (десятки минут) и 15-минутный сигнал пишут один и тот
    же файл из разных процессов. Без слияния долгий пересчёт, стартовавший
    до сигнального тика, в конце затирал бы свежий `as_of` сигнала снимком,
    прочитанным на старте. Под flock перечитываем актуальный файл и по
    каждому срезу оставляем запись с более поздним `built_at`.
    """
    FRESHNESS_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(FRESHNESS_LOCK, "a+", encoding="utf-8") as fh:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            current = read_json(LATEST / "freshness.json", {})
            current_ds = current.get("datasets") if isinstance(current.get("datasets"), dict) else {}
            merged = {**current_ds}
            for key, meta in datasets.items():
                if not isinstance(meta, dict):
                    continue
                old = current_ds.get(key)
                if isinstance(old, dict) and not _meta_newer(meta, old):
                    continue
                merged[key] = meta
            atomic_write_json(LATEST / "freshness.json",
                              {"generated_at": now_iso(), "datasets": merged})
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def write_heartbeat(job: str, status: str, **fields) -> None:
    """Пишет heartbeat последнего запуска для ops_check и панели пайплайна."""
    path = HEARTBEATS / f"{job}.json"
    prev = read_json(path, {})
    if not isinstance(prev, dict):
        prev = {}
    now = now_iso()
    data = {**prev, **fields, "job": job, "status": status, "updated_at": now}
    if status == "running":
        data["started_at"] = fields.get("started_at", now)
        data.pop("finished_at", None)
    else:
        data["finished_at"] = fields.get("finished_at", now)
    if status == "ok":
        data["last_success_at"] = fields.get("last_success_at", now)
        data.pop("error", None)
    elif status == "error":
        data["last_error"] = fields.get("error", data.get("last_error", ""))
    atomic_write_json(path, data)


def run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None,
        timeout: int | None = None) -> tuple[bool, str]:
    """Запускает шаг конвейера с жёстким таймаутом.

    Сеть до бирж иногда «зависает» на TCP-уровне; без таймаута cron-задание
    могло висеть часами и блокировать публикацию остальных срезов. При
    истечении таймаута убивается вся группа процессов шага, а вызывающий код
    получает ошибку и продолжает публиковать уже посчитанные датасеты.
    """
    base = {**os.environ, "PYTHONPATH": str(RESEARCH)}
    if env:
        base.update(env)
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(cwd or RESEARCH), env=base,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True,
        )
    except Exception as exc:  # noqa: BLE001 - шаг не должен ронять весь refresh
        return False, f"spawn failed: {exc}"
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        out, err = proc.communicate()
        tail = (out + "\n" + err).strip()[-4000:]
        msg = f"timeout {timeout}s: {' '.join(str(x) for x in cmd[:2])}"
        return False, f"{msg}\n{tail}".strip()
    return proc.returncode == 0, (out + "\n" + err).strip()[-4000:]


def timeout_from_env(name: str, default: int) -> int:
    try:
        return max(30, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def dataset_meta(name: str, path: Path, ttl_sec: int, status: str, source: list[str], error: str | None = None,
                 coverage=None, as_of: str | None = None, rows_override: int | None = None):
    data = read_json(path, {})
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    rows = rows_override
    if rows is None:
        rows = 0
        if name == "attractiveness":
            rows = len(data.get("top", [])) if isinstance(data.get("top"), list) else int(meta.get("assets_scored", 0) or 0)
        elif name == "actions":
            rows = len(data.get("buy", [])) + len(data.get("exit", []))
        elif name == "plan":
            rows = len(data.get("candidates", [])) if isinstance(data.get("candidates"), list) else int(meta.get("candidates", 0) or 0)
    return {
        "status": status,
        "as_of": as_of if as_of is not None else meta.get("as_of", ""),
        "built_at": now_iso(),
        "ttl_sec": ttl_sec,
        "rows": int(rows) if rows is not None else 0,
        "source": source,
        "coverage": coverage or {},
        "path": path.name,
        "error": error,
    }


def _date_age_days(value: str) -> int | None:
    """Возраст среза YYYY-MM-DD в днях; None если даты нет."""
    try:
        d = datetime.strptime(str(value)[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    return max(0, (datetime.now(timezone.utc) - d).days)


def _iso_age_sec(value: str) -> int | None:
    """Возраст ISO-метки в секундах; None если метки нет/она битая."""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0, int((datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds()))


def _as_of_status(path: Path) -> tuple[str, str | None]:
    """Статус core-среза по дате данных, а не только по времени публикации.

    Если докачка свечей упала, attractiveness/plan/actions пересчитаются на
    старых ценах. built_at при этом новый, поэтому без этой проверки UI
    показывал бы «актуально» для заведомо устаревших данных.
    """
    data = read_json(path, {})
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    as_of = str(meta.get("as_of", ""))
    age = _date_age_days(as_of)
    if age is not None and age > CORE_STALE_DAYS:
        return "stale", f"срез {as_of} старше {CORE_STALE_DAYS} дн."
    return "ok", None


def _v3_env(old: dict, params: dict, py: str) -> dict:
    """Окружение для scripts/*.sh; параметры формы перекрывают снимок."""
    cfg = old.get("config") if isinstance(old.get("config"), dict) else {}
    values = {
        "GOAL": params.get("goal") if params.get("goal") is not None else old.get("goal", 2.0),
        "AMOUNT": params.get("amount") if params.get("amount") is not None else old.get("amount", 1_000_000),
        "HORIZON": params.get("horizon") if params.get("horizon") is not None else old.get("horizon", 150),
        "FEE": cfg.get("fee", 0.001),
        "FUNDING": cfg.get("funding", 0.0003),
        "RUNS": os.getenv("RUNS", "300"),
        "SEED": os.getenv("SEED", "42"),
        "TOP": os.getenv("TOP", "100"),
        "MIN_QVOL": os.getenv("MIN_QVOL", "1000000"),
    }
    env = {"DD_DATA": str(V3_DD2), "PY": py, "PYTHONPATH": str(SCRIPTS)}
    for key, value in values.items():
        if value is not None:
            env[key] = str(value)
    return env


def v3_run(mode: str, params: dict, py: str) -> tuple[bool, str, dict]:
    """Пересчитать v3 перед публикацией: today / daily / full."""
    if mode == "publish":
        return True, "", {}
    old = read_json(V3_DD2 / "dd_today.json", {})
    env = _v3_env(old, params, py)
    if mode == "daily":
        cmd = ["bash", str(SCRIPTS / "run_daily.sh")]
    elif mode == "today":
        cmd = [py, "dd_today.py",
               "--goal", env["GOAL"], "--amount", env["AMOUNT"],
               "--horizon", env["HORIZON"], "--fee", env["FEE"],
               "--funding", env["FUNDING"], "--top", env["TOP"],
               "--min-qvol", env["MIN_QVOL"]]
    elif mode == "full":
        cmd = ["bash", str(SCRIPTS / "run_all.sh")]
        env["FORCE"] = "1"
    else:
        return False, f"неизвестный режим v3: {mode}", env
    ok, out = run(cmd, cwd=SCRIPTS, env=env,
                  timeout=timeout_from_env("REFRESH_V3_TIMEOUT",
                                           3600 if mode in ("daily", "full") else 1800))
    print(out.splitlines()[-1] if out else f"v3 {mode} done")
    return ok, out, env


def publish_v3(datasets: dict, prev_ds: dict, ttl: int, *, mode: str, py: str, params: dict,
               skip_forecast: bool = False) -> None:
    """Публикует компактные агрегаты v3-пайплайна из scripts/dd2_data.

    app/ не импортирует research-скрипты: здесь только запуск готовых скриптов
    и копирование JSON. `today` пересчитывает отчёт на дату без сети, `daily`
    докачивает свечи, `full` запускает полный конвейер с FORCE=1. Прогноз
    альтов считается тем же конвейером, но из уже загруженных свечей.
    """
    ok, out, env = v3_run(mode, params, py)
    if not ok:
        err = out.splitlines()[-1] if out else f"v3 {mode} failed"
        for key, _, _ in V3_FILES:
            datasets[key] = {**prev_ds.get(key, {}), "status": "error",
                             "error": err, "built_at": now_iso()}
        return

    forecast_ok = True
    forecast_err = None
    if not skip_forecast and mode != "publish":
        forecast_ok, fout = run(
            [py, "dd_forecast.py", "--top", str(FORECAST_TOP), "--runs", str(FORECAST_RUNS)],
            cwd=SCRIPTS, env=env,
            timeout=timeout_from_env("REFRESH_FORECAST_TIMEOUT", 1200))
        if not forecast_ok:
            forecast_err = fout.splitlines()[-1] if fout else "dd_forecast.py failed"
            print(forecast_err)
        else:
            print(fout.splitlines()[-1] if fout else "forecast done")

    today = read_json(V3_DD2 / "dd_today.json", {})
    as_of = str(today.get("date", ""))
    age = _date_age_days(as_of)
    stale = age is not None and age > V3_STALE_DAYS
    stale_err = f"срез {as_of} старше {V3_STALE_DAYS} дн." if stale else None

    for key, src_name, dst_name in V3_FILES:
        if key == "forecast_v3" and not forecast_ok:
            datasets[key] = {**prev_ds.get(key, {}), "status": "error",
                             "error": forecast_err, "built_at": now_iso()}
            continue
        data = read_json(V3_DD2 / src_name, None)
        if not isinstance(data, dict) or not data:
            datasets[key] = {**prev_ds.get(key, {}), "status": "error",
                             "error": f"нет файла scripts/dd2_data/{src_name}",
                             "built_at": now_iso()}
            continue
        atomic_write_json(LATEST / dst_name, data)
        # Fallback для app/research.py: он не должен читать scripts/ напрямую.
        atomic_write_json(DD2 / dst_name, data)
        file_as_of = str(data.get("as_of", as_of))
        if key == "today_v3":
            rows = len(data.get("candidates", []) or []) + len(data.get("watch", []) or [])
        elif key == "walk_v3":
            rows = len(data.get("walk_forward", {}) or {})
        elif key == "forecast_v3":
            rows = len(data.get("rows", []) or [])
        else:
            rows = len(data.get("placebo", {}) or {})
        datasets[key] = dataset_meta(
            key, LATEST / dst_name, ttl, "stale" if stale else "ok",
            [f"scripts/dd2_data/{src_name}", "scripts/dd2_data/prices"],
            error=stale_err, as_of=file_as_of, rows_override=rows,
        )


def publish_alt_stats(datasets: dict, prev_ds: dict, ttl: int, *, py: str) -> None:
    """Публикует полную 3-летнюю статистику альтов и недельные ряды графиков.

    Скрипт читает только уже загруженные свечи: сеть не нужна. Оба файла
    пишутся atomic write, чтобы терминал не увидел половинный срез.
    """
    ok, out = run([py, "dd_alt_stats.py"], cwd=SCRIPTS,
                  env={"DD_DATA": str(V3_DD2), "PYTHONPATH": str(SCRIPTS)},
                  timeout=timeout_from_env("REFRESH_ALT_STATS_TIMEOUT", 900))
    print(out.splitlines()[-1] if out else "alt stats done")
    if not ok:
        err = out.splitlines()[-1] if out else "dd_alt_stats.py failed"
        for key, _, _ in ALT_FILES:
            datasets[key] = {**prev_ds.get(key, {}), "status": "error",
                             "error": err, "built_at": now_iso()}
        return

    stats = read_json(V3_DD2 / "dd_alt_stats.json", {})
    as_of = str(stats.get("as_of", ""))
    age = _date_age_days(as_of)
    stale = age is not None and age > V3_STALE_DAYS
    stale_err = f"срез {as_of} старше {V3_STALE_DAYS} дн." if stale else None
    for key, src_name, dst_name in ALT_FILES:
        data = read_json(V3_DD2 / src_name, None)
        if not isinstance(data, dict) or not data:
            datasets[key] = {**prev_ds.get(key, {}), "status": "error",
                             "error": f"нет файла scripts/dd2_data/{src_name}",
                             "built_at": now_iso()}
            continue
        atomic_write_json(LATEST / dst_name, data)
        atomic_write_json(DD2 / dst_name, data)
        rows = len(data.get("rows", []) or []) if key == "alt_stats" else len(
            data.get("bases", {}) or {})
        datasets[key] = dataset_meta(
            key, LATEST / dst_name, ttl, "stale" if stale else "ok",
            ["scripts/dd2_data/prices", "dd_alts_enrich", "dd_alts_manual"],
            error=stale_err, as_of=as_of, rows_override=rows,
        )


def _keep_fresh_meta(datasets: dict, prev_ds: dict, key: str, reason: str) -> bool:
    """Не помечает срез ошибкой, если предыдущая публикация ещё в пределах TTL."""
    prev = prev_ds.get(key)
    if not isinstance(prev, dict):
        return False
    age = _iso_age_sec(str(prev.get("as_of", "") or prev.get("built_at", "")))
    if prev.get("status") == "ok" and age is not None and age <= SIGNAL_TTL + 900:
        datasets[key] = prev
        print(f"{reason}; keeping fresh {key} as_of {prev.get('as_of')}")
        return True
    return False


def _keep_fresh_signal(datasets: dict, prev_ds: dict, reason: str) -> bool:
    return _keep_fresh_meta(datasets, prev_ds, "intraday_signal", reason)


def _signal_error(datasets: dict, prev_ds: dict, err: str) -> None:
    """Помечает сигнал ошибкой, а ledger оставляет последним опубликованным."""
    for key, _, _ in SIGNAL_FILES:
        datasets[key] = {**prev_ds.get(key, {}), "status": "error",
                         "error": err, "built_at": now_iso()}
    if "intraday_ledger" in prev_ds:
        datasets["intraday_ledger"] = prev_ds["intraday_ledger"]


def publish_ledger(datasets: dict, prev_ds: dict, py: str) -> None:
    """Пересчитывает paper-ledger по уже загруженным свечам (без сети)."""
    ok, out = run([py, "intraday_ledger.py"], cwd=SCRIPTS,
                  timeout=timeout_from_env("REFRESH_LEDGER_TIMEOUT", 180))
    print(out.splitlines()[-1] if out else "intraday ledger done")
    if not ok:
        err = out.splitlines()[-1] if out else "intraday_ledger.py failed"
        if _keep_fresh_meta(datasets, prev_ds, "intraday_ledger", f"ledger failed: {err}"):
            return
        for key, _, _ in LEDGER_FILES:
            datasets[key] = {**prev_ds.get(key, {}), "status": "error",
                             "error": err, "built_at": now_iso()}
        return
    data = read_json(LEDGER_SRC, None)
    if not isinstance(data, dict) or not data:
        err = f"нет файла {LEDGER_SRC.name}"
        if _keep_fresh_meta(datasets, prev_ds, "intraday_ledger", err):
            return
        for key, _, _ in LEDGER_FILES:
            datasets[key] = {**prev_ds.get(key, {}), "status": "error",
                             "error": err, "built_at": now_iso()}
        return
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    as_of = str(data.get("as_of", ""))
    age = _iso_age_sec(as_of)
    stale_limit = SIGNAL_TTL + 900
    stale = age is not None and age > stale_limit
    for key, _, dst_name in LEDGER_FILES:
        atomic_write_json(LATEST / dst_name, data)
        atomic_write_json(DD2 / dst_name, data)
        datasets[key] = dataset_meta(
            key, LATEST / dst_name, SIGNAL_TTL, "stale" if stale else "ok",
            ["intraday_data/signal_state.json", "intraday_data/ohlcv"],
            error=(f"ledger {as_of} старше {stale_limit // 60} мин." if stale else None),
            as_of=as_of,
            rows_override=int(summary.get("closed", 0) or 0),
            coverage={"closed": int(summary.get("closed", 0) or 0),
                      "open": int(summary.get("open", 0) or 0),
                      "missing": int(summary.get("missing", 0) or 0)},
        )


def publish_signal(datasets: dict, prev_ds: dict, py: str, *, update: bool) -> bool:
    """Публикует сигнал под отдельным lock, не мешая суточному пересчёту."""
    if not acquire_lock(SIGNAL_LOCK, SIGNAL_LOCK_STALE):
        print(f"LOCKED: {SIGNAL_LOCK} (signal refresh already running)")
        return False
    try:
        write_heartbeat("signal", "running", started_at=now_iso(), pid=os.getpid())
        _publish_signal(datasets, prev_ds, py, update=update)
        return True
    except Exception as exc:  # noqa: BLE001 - heartbeat должен зафиксировать сбой
        write_heartbeat("signal", "error", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        release_lock(SIGNAL_LOCK)


def _publish_signal(datasets: dict, prev_ds: dict, py: str, *, update: bool) -> None:
    """Публикует живой paper-сигнал, посчитанный из кэша публичных свечей.

    При `--signal-update` скрипт докачивает только новые бары; в остальном
    работа идёт без сети и не зависит от исследовательского конвейера.
    """
    cmd = [py, "intraday_signal.py"] + (["--update"] if update else [])
    ok, out = run(cmd, cwd=SCRIPTS, env={"PROXY_URL": os.getenv("PROXY_URL", "")},
                  timeout=timeout_from_env("REFRESH_SIGNAL_TIMEOUT", 420))
    lines = [line for line in out.splitlines() if line.strip()]
    for line in lines[-3:]:
        print(line)
    if not lines:
        print("intraday signal done")
    if not ok:
        err = out.splitlines()[-1] if out else "intraday_signal.py failed"
        if _keep_fresh_signal(datasets, prev_ds, f"signal update failed: {err}"):
            write_heartbeat("signal", "error", error=err, kept_fresh=True)
            publish_ledger(datasets, prev_ds, py)
            return
        write_heartbeat("signal", "error", error=err, kept_fresh=False)
        _signal_error(datasets, prev_ds, err)
        return
    data = read_json(SIGNAL_SRC, None)
    if not isinstance(data, dict) or not data:
        err = f"нет файла {SIGNAL_SRC.name}"
        if _keep_fresh_signal(datasets, prev_ds, err):
            write_heartbeat("signal", "error", error=err, kept_fresh=True)
            publish_ledger(datasets, prev_ds, py)
            return
        write_heartbeat("signal", "error", error=err, kept_fresh=False)
        _signal_error(datasets, prev_ds, err)
        return
    for key, _, dst_name in SIGNAL_FILES:
        atomic_write_json(LATEST / dst_name, data)
        atomic_write_json(DD2 / dst_name, data)
        stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
        as_of = str(data.get("as_of", ""))
        age = _iso_age_sec(as_of)
        # Запас 15 минут: последний закрытый бар 1h-таймфрейма сам по себе
        # может быть почти часовой давности, это ещё не устаревший сигнал.
        stale_limit = SIGNAL_TTL + 900
        stale = age is not None and age > stale_limit
        datasets[key] = dataset_meta(
            key, LATEST / dst_name, SIGNAL_TTL, "stale" if stale else "ok",
            ["ccxt:intraday_data/ohlcv", "intraday_probe concept"],
            error=(f"срез {as_of} старше {stale_limit // 60} мин." if stale else None),
            as_of=as_of,
            rows_override=int(stats.get("signals", 0) or 0),
            coverage={"signals": int(stats.get("signals", 0) or 0),
                      "candidates": int(stats.get("candidates", 0) or 0)},
        )
    # Ledger считается по тому же кэшу свечей и публикуется вместе с сигналом.
    publish_ledger(datasets, prev_ds, py)
    write_heartbeat(
        "signal", "ok",
        as_of=as_of,
        signals=int(stats.get("signals", 0) or 0),
        candidates=int(stats.get("candidates", 0) or 0),
        checked=int(stats.get("checked", 0) or 0),
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Refresh published research snapshots")
    ap.add_argument("--enrich-top", type=int, default=60)
    ap.add_argument("--skip-enrich", action="store_true")
    ap.add_argument("--skip-plan", action="store_true")
    ap.add_argument("--skip-candles", action="store_true")
    ap.add_argument("--candles-top", type=int, default=120)
    ap.add_argument("--candles-days", type=int, default=7)
    ap.add_argument("--skip-micro", action="store_true")
    ap.add_argument("--micro-top", type=int, default=60)
    ap.add_argument("--micro-ttl-min", type=int, default=30)
    ap.add_argument("--ttl-hours", type=int, default=24)
    ap.add_argument("--skip-v3", action="store_true",
                    help="не обновлять dd_v3_* и dd_forecast из scripts/dd2_data")
    ap.add_argument("--skip-forecast", action="store_true",
                    help="опубликовать ранее посчитанный dd_forecast.json без пересчёта")
    ap.add_argument("--skip-core", action="store_true",
                    help="не пересчитывать архивные dd_alts_* (только v3)")
    ap.add_argument("--skip-alt-stats", action="store_true",
                    help="оставить прежнюю 3-летнюю статистику альтов")
    ap.add_argument("--signal-only", action="store_true",
                    help="обновить только живой paper-сигнал, остальные датасеты не трогать")
    ap.add_argument("--skip-signal", action="store_true",
                    help="оставить прежний живой сигнал (для пересчёта из UI)")
    ap.add_argument("--signal-update", action="store_true",
                    help="докачать новые intraday-бары перед расчётом сигнала")
    ap.add_argument("--v3-update", action="store_true",
                    help="алиас --v3-mode daily")
    ap.add_argument("--v3-mode", choices=["publish", "today", "daily", "full"], default="publish",
                    help="что сделать с v3 перед публикацией")
    ap.add_argument("--goal", type=float, default=None)
    ap.add_argument("--amount", type=float, default=None)
    ap.add_argument("--horizon", type=int, default=None)
    args = ap.parse_args()
    if args.v3_update and args.v3_mode == "publish":
        args.v3_mode = "daily"

    LATEST.mkdir(parents=True, exist_ok=True)
    if not args.signal_only and not acquire_lock(LOCK, 3600):
        try:
            age = int(datetime.now(timezone.utc).timestamp() - LOCK.stat().st_mtime)
        except FileNotFoundError:
            age = 0
        print(f"LOCKED: {LOCK} ({age}s old)")
        return 2
    ttl = max(3600, args.ttl_hours * 3600)
    prev = read_json(LATEST / "freshness.json", {})
    prev_ds = prev.get("datasets") if isinstance(prev.get("datasets"), dict) else {}

    datasets = {}
    try:
        py = str(ROOT / ".venv" / "bin" / "python")
        if not Path(py).exists():
            py = sys.executable

        if args.signal_only:
            datasets.update(prev_ds)
            if not publish_signal(datasets, prev_ds, py, update=args.signal_update):
                return 2
            # Слияние под flock: суточный пересчёт мог обновить core-срезы,
            # пока мы качали intraday-бары.
            publish_freshness(datasets)
            print(f"published freshness: {LATEST / 'freshness.json'}")
            return 0

        # 0) incremental candles (optional, network)
        candles_ok = True
        candles_err = None
        if not args.skip_candles:
            candles_script = SCRIPTS / "dd_update_candles.py"
            if not candles_script.exists():
                print("candles skipped (dd_update_candles.py not found; run_daily.sh handles candles in daily mode)")
            else:
                candles_ok, out = run([py, str(candles_script), "--top", str(args.candles_top), "--days", str(args.candles_days)],
                                      timeout=timeout_from_env("REFRESH_CANDLES_TIMEOUT", 1800))
                print(out.splitlines()[-1] if out else "candles done")
                if not candles_ok:
                    candles_err = out.splitlines()[-1] if out else "candles failed"
        else:
            print("candles skipped")

        # 1) microstructure (optional, network, top-N)
        micro_ok = True
        micro_err = None
        if not args.skip_micro:
            micro_ok, out = run([py, "dd_collect_micro.py", "--top", str(args.micro_top)],
                                timeout=timeout_from_env("REFRESH_MICRO_TIMEOUT", 900))
            print(out.splitlines()[-1] if out else "micro done")
            if not micro_ok:
                micro_err = out.splitlines()[-1] if out else "micro failed"
        else:
            print("micro skipped")

        # 2) enrich (optional, network)
        enrich_ok = True
        enrich_err = None
        if not args.skip_enrich:
            enrich_ok, out = run([py, "dd_alts_enrich.py", "--top", str(args.enrich_top), "--micro-ttl", str(args.micro_ttl_min)],
                                 timeout=timeout_from_env("REFRESH_ENRICH_TIMEOUT", 900))
            print(out.splitlines()[-1] if out else "enrich done")
            if not enrich_ok:
                enrich_err = out.splitlines()[-1] if out else "enrich failed"
        else:
            print("enrich skipped")

        if args.skip_core:
            print("core skipped")
            for key in ("attractiveness", "plan", "actions"):
                if key in prev_ds:
                    datasets[key] = prev_ds[key]
        else:
            # 2) attractiveness
            # Полный рейтинг нужен dd_alts_actions.py (лежит рядом с dd2_data);
            # в LATEST публикуется только top-N, который читает терминал.
            ok, out = run([py, "dd_alts_attractiveness.py",
                           "--full-out", str(DD2 / "dd_alts_attractiveness.full.json")],
                          timeout=timeout_from_env("REFRESH_ATTR_TIMEOUT", 1200))
            print(out.splitlines()[-1] if out else "attractiveness done")
            if ok:
                src = DD2 / "dd_alts_attractiveness.json"
                atomic_write_json(LATEST / "dd_alts_attractiveness.json", read_json(src, {}))
                cov = {"market": 1.0, "micro": 1.0 if (enrich_ok and not args.skip_enrich and (micro_ok or args.skip_micro)) else 0.0, "manual": 1.0}
                src_list = ["ohlcv:dd2_data/prices", "coingecko/binance:enrich", "manual:dd_alts_manual.json"]
                if not args.skip_candles:
                    src_list.insert(0, f"candles:update({args.candles_days}d,top{args.candles_top})")
                if not args.skip_micro:
                    src_list.insert(1, f"micro:binance(top{args.micro_top})")
                status, status_err = _as_of_status(LATEST / "dd_alts_attractiveness.json")
                datasets["attractiveness"] = dataset_meta("attractiveness", LATEST / "dd_alts_attractiveness.json", ttl,
                                                          status, src_list, coverage=cov, error=status_err)
            else:
                err = out.splitlines()[-1] if out else "attractiveness failed"
                datasets["attractiveness"] = {**prev_ds.get("attractiveness", {}), "status": "error", "error": err, "built_at": now_iso()}

            # 3) plan
            if not args.skip_plan:
                ok, out = run([py, "dd_alts_plan.py"],
                              timeout=timeout_from_env("REFRESH_PLAN_TIMEOUT", 900))
                print(out.splitlines()[-1] if out else "plan done")
                if ok:
                    atomic_write_json(LATEST / "dd_alts_plan.json", read_json(DD2 / "dd_alts_plan.json", {}))
                    status, status_err = _as_of_status(LATEST / "dd_alts_plan.json")
                    datasets["plan"] = dataset_meta("plan", LATEST / "dd_alts_plan.json", ttl, status,
                                                    ["ohlcv:dd2_data/prices"], error=status_err)
                else:
                    err = out.splitlines()[-1] if out else "plan failed"
                    datasets["plan"] = {**prev_ds.get("plan", {}), "status": "error", "error": err, "built_at": now_iso()}
            else:
                if "plan" in prev_ds:
                    datasets["plan"] = prev_ds["plan"]

            # 4) actions (depends on attractiveness/plan)
            ok, out = run([py, "dd_alts_actions.py"],
                          timeout=timeout_from_env("REFRESH_ACTIONS_TIMEOUT", 900))
            print(out.splitlines()[-1] if out else "actions done")
            if ok:
                atomic_write_json(LATEST / "dd_alts_actions.json", read_json(DD2 / "dd_alts_actions.json", {}))
                status, status_err = _as_of_status(LATEST / "dd_alts_actions.json")
                datasets["actions"] = dataset_meta("actions", LATEST / "dd_alts_actions.json", ttl, status,
                                                   ["attractiveness", "plan"], error=status_err)
            else:
                err = out.splitlines()[-1] if out else "actions failed"
                datasets["actions"] = {**prev_ds.get("actions", {}), "status": "error", "error": err, "built_at": now_iso()}

            if enrich_err and "attractiveness" in datasets and datasets["attractiveness"].get("status") == "ok":
                datasets["attractiveness"]["error"] = f"enrich warning: {enrich_err}"
                datasets["attractiveness"]["coverage"]["micro"] = 0.0
            if candles_err and "attractiveness" in datasets and datasets["attractiveness"].get("status") == "ok":
                prev_err = datasets["attractiveness"].get("error")
                msg = f"candles warning: {candles_err}"
                datasets["attractiveness"]["error"] = f"{prev_err}; {msg}" if prev_err else msg
            if micro_err and "attractiveness" in datasets and datasets["attractiveness"].get("status") == "ok":
                prev_err = datasets["attractiveness"].get("error")
                msg = f"micro warning: {micro_err}"
                datasets["attractiveness"]["error"] = f"{prev_err}; {msg}" if prev_err else msg
                datasets["attractiveness"]["coverage"]["micro"] = 0.0

        # 5) research v3 (шорт breakdown + walk-forward) из scripts/dd2_data
        if args.skip_v3:
            for key, _, _ in V3_FILES:
                if key in prev_ds:
                    datasets[key] = prev_ds[key]
        else:
            publish_v3(datasets, prev_ds, ttl, mode=args.v3_mode, py=py,
                       params={"goal": args.goal, "amount": args.amount, "horizon": args.horizon},
                       skip_forecast=args.skip_forecast)

        # 6) аналитика за 3 года по всем алтам: из уже загруженных свечей.
        if args.skip_alt_stats:
            for key, _, _ in ALT_FILES:
                if key in prev_ds:
                    datasets[key] = prev_ds[key]
        else:
            publish_alt_stats(datasets, prev_ds, ttl, py=py)

        # 7) живой paper-сигнал: отдельный срез с коротким TTL.
        if args.skip_signal:
            for key in ("intraday_signal", "intraday_ledger"):
                if key in prev_ds:
                    datasets[key] = prev_ds[key]
        else:
            if not publish_signal(datasets, prev_ds, py, update=args.signal_update):
                for key in ("intraday_signal", "intraday_ledger"):
                    if key in prev_ds:
                        datasets[key] = prev_ds[key]

        # Не затираем срезы, которые успел обновить параллельный сигнальный
        # тик, пока шёл долгий пересчёт.
        publish_freshness(datasets)
        print(f"published freshness: {LATEST / 'freshness.json'}")
        return 0
    finally:
        if not args.signal_only:
            release_lock(LOCK)


if __name__ == "__main__":
    raise SystemExit(main())
