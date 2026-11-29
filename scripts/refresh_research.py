#!/usr/bin/env python3
"""MVP refresh: пересчитать research-датасеты и опубликовать latest + freshness.

Запуск из корня проекта:
  .venv/bin/python scripts/refresh_research.py --enrich-top 60
  .venv/bin/python scripts/refresh_research.py --skip-candles --skip-micro --skip-enrich
Без сети v3 публикуется из уже подготовленного scripts/dd2_data. Режимы:
`--v3-mode today` (пересчёт dd_today с --goal/--amount/--horizon), `daily`
(докачка свечей) и `full` (полный конвейер run_all.sh FORCE=1).
Вместе с v3 публикуется сценарный прогноз альтов (`dd_forecast.json`);
`--skip-forecast` оставляет ранее посчитанный файл.
`--skip-core` оставляет архивные dd_alts_* без пересчёта.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
DD2 = RESEARCH / "dd2_data"
SCRIPTS = ROOT / "scripts"
V3_DD2 = SCRIPTS / "dd2_data"
LATEST = ROOT / "data" / "research" / "latest"
LOCK = ROOT / "data" / "research" / "refresh.lock"

# v3-пайплайн живёт в scripts/ (там свежие свечи и walk-forward). В терминал
# попадают только агрегаты: копируем их и в research/dd2_data как fallback.
V3_FILES = (
    ("today_v3", "dd_today.json", "dd_v3_today.json"),
    ("walk_v3", "dd_walk_wf.json", "dd_v3_walk_wf.json"),
    ("placebo_v3", "dd_walk_placebo.json", "dd_v3_walk_placebo.json"),
    ("forecast_v3", "dd_forecast.json", "dd_forecast.json"),
)
V3_STALE_DAYS = 2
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


def run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None) -> tuple[bool, str]:
    base = {**os.environ, "PYTHONPATH": str(RESEARCH)}
    if env:
        base.update(env)
    p = subprocess.run(cmd, cwd=str(cwd or RESEARCH), capture_output=True, text=True, env=base)
    out = (p.stdout + "\n" + p.stderr).strip()
    return p.returncode == 0, out[-4000:]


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
    ok, out = run(cmd, cwd=SCRIPTS, env=env)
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
            cwd=SCRIPTS, env=env)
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
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    if LOCK.exists():
        age = datetime.now(timezone.utc).timestamp() - LOCK.stat().st_mtime
        if age < 3600:
            print(f"LOCKED: {LOCK} ({int(age)}s old)")
            return 2
    LOCK.write_text(now_iso(), encoding="utf-8")
    ttl = max(3600, args.ttl_hours * 3600)
    prev = read_json(LATEST / "freshness.json", {})
    prev_ds = prev.get("datasets") if isinstance(prev.get("datasets"), dict) else {}

    datasets = {}
    try:
        py = str(ROOT / ".venv" / "bin" / "python")
        if not Path(py).exists():
            py = sys.executable

        # 0) incremental candles (optional, network)
        candles_ok = True
        candles_err = None
        if not args.skip_candles:
            candles_ok, out = run([py, "dd_update_candles.py", "--top", str(args.candles_top), "--days", str(args.candles_days)])
            print(out.splitlines()[-1] if out else "candles done")
            if not candles_ok:
                candles_err = out.splitlines()[-1] if out else "candles failed"
        else:
            print("candles skipped")

        # 1) microstructure (optional, network, top-N)
        micro_ok = True
        micro_err = None
        if not args.skip_micro:
            micro_ok, out = run([py, "dd_collect_micro.py", "--top", str(args.micro_top)])
            print(out.splitlines()[-1] if out else "micro done")
            if not micro_ok:
                micro_err = out.splitlines()[-1] if out else "micro failed"
        else:
            print("micro skipped")

        # 2) enrich (optional, network)
        enrich_ok = True
        enrich_err = None
        if not args.skip_enrich:
            enrich_ok, out = run([py, "dd_alts_enrich.py", "--top", str(args.enrich_top), "--micro-ttl", str(args.micro_ttl_min)])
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
            ok, out = run([py, "dd_alts_attractiveness.py"])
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
                datasets["attractiveness"] = dataset_meta("attractiveness", LATEST / "dd_alts_attractiveness.json", ttl,
                                                          "ok", src_list, coverage=cov)
            else:
                err = out.splitlines()[-1] if out else "attractiveness failed"
                datasets["attractiveness"] = {**prev_ds.get("attractiveness", {}), "status": "error", "error": err, "built_at": now_iso()}

            # 3) plan
            if not args.skip_plan:
                ok, out = run([py, "dd_alts_plan.py"])
                print(out.splitlines()[-1] if out else "plan done")
                if ok:
                    atomic_write_json(LATEST / "dd_alts_plan.json", read_json(DD2 / "dd_alts_plan.json", {}))
                    datasets["plan"] = dataset_meta("plan", LATEST / "dd_alts_plan.json", ttl, "ok", ["ohlcv:dd2_data/prices"])
                else:
                    err = out.splitlines()[-1] if out else "plan failed"
                    datasets["plan"] = {**prev_ds.get("plan", {}), "status": "error", "error": err, "built_at": now_iso()}
            else:
                if "plan" in prev_ds:
                    datasets["plan"] = prev_ds["plan"]

            # 4) actions (depends on attractiveness/plan)
            ok, out = run([py, "dd_alts_actions.py"])
            print(out.splitlines()[-1] if out else "actions done")
            if ok:
                atomic_write_json(LATEST / "dd_alts_actions.json", read_json(DD2 / "dd_alts_actions.json", {}))
                datasets["actions"] = dataset_meta("actions", LATEST / "dd_alts_actions.json", ttl, "ok", ["attractiveness", "plan"])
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

        freshness = {"generated_at": now_iso(), "datasets": datasets}
        atomic_write_json(LATEST / "freshness.json", freshness)
        print(f"published freshness: {LATEST / 'freshness.json'}")
        return 0
    finally:
        try:
            LOCK.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
