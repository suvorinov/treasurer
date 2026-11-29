#!/usr/bin/env python3
"""MVP refresh: пересчитать research-датасеты и опубликовать latest + freshness.

Запуск из корня проекта:
  .venv/bin/python scripts/refresh_research.py --enrich-top 60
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
LATEST = ROOT / "data" / "research" / "latest"
LOCK = ROOT / "data" / "research" / "refresh.lock"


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


def run(cmd: list[str]) -> tuple[bool, str]:
    p = subprocess.run(cmd, cwd=str(RESEARCH), capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(RESEARCH)})
    out = (p.stdout + "\n" + p.stderr).strip()
    return p.returncode == 0, out[-4000:]


def dataset_meta(name: str, path: Path, ttl_sec: int, status: str, source: list[str], error: str | None = None, coverage=None):
    data = read_json(path, {})
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    rows = 0
    if name == "attractiveness":
        rows = len(data.get("top", [])) if isinstance(data.get("top"), list) else int(meta.get("assets_scored", 0) or 0)
    elif name == "actions":
        rows = len(data.get("buy", [])) + len(data.get("exit", []))
    elif name == "plan":
        rows = len(data.get("candidates", [])) if isinstance(data.get("candidates"), list) else int(meta.get("candidates", 0) or 0)
    return {
        "status": status,
        "as_of": meta.get("as_of", ""),
        "built_at": now_iso(),
        "ttl_sec": ttl_sec,
        "rows": rows,
        "source": source,
        "coverage": coverage or {},
        "path": path.name,
        "error": error,
    }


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
    args = ap.parse_args()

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
