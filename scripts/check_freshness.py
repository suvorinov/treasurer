#!/usr/bin/env python3
"""Проверка свежести опубликованных research-срезов.

Читает `data/research/latest/freshness.json`, пересчитывает статус по
`built_at`/`ttl_sec` так же, как это делает `app/research.py`, и завершается
кодом 1, если обязательный датасет отсутствует, устарел или обновление
завершилось ошибкой. Сеть и импорт `app/` не используются — скрипт можно
запускать из cron/systemd после публикации.

Примеры:
  .venv/bin/python scripts/check_freshness.py
  .venv/bin/python scripts/check_freshness.py --require intraday_signal
  .venv/bin/python scripts/check_freshness.py --dataset intraday_signal --max-age 900
  .venv/bin/python scripts/check_freshness.py --require all --json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = ROOT / "data" / "research" / "latest" / "freshness.json"
DEFAULT_REQUIRED = (
    "intraday_signal",
    "alt_stats",
    "today_v3",
    "forecast_v3",
    "attractiveness",
    "plan",
    "actions",
)


def parse_iso(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def age_sec(meta: dict, now: datetime) -> tuple[int | None, str]:
    """Возвращает (возраст, basis).

    Для intraday-срезов (`as_of` содержит время) честнее считать возраст от
    `as_of`: `built_at` обновляется даже при неудачной попытке и занижает
    устаревание рыночных данных. Для дневных срезов `as_of` — только дата,
    поэтому остаётся `built_at`.
    """
    as_of = str(meta.get("as_of") or "").strip()
    built_at = str(meta.get("built_at") or "").strip()
    if as_of and ("T" in as_of or " " in as_of):
        dt = parse_iso(as_of)
        if dt is not None:
            return max(0, int((now - dt).total_seconds())), "as_of"
    dt = parse_iso(built_at) or parse_iso(as_of)
    if dt is None:
        return None, "built_at"
    return max(0, int((now - dt).total_seconds())), "built_at"


def dataset_status(meta: dict, now: datetime, max_age: int) -> tuple[str, int | None, int, str]:
    """Возвращает (статус, возраст, ttl, basis) с логикой app/research.py."""
    status = str(meta.get("status") or "unknown")
    try:
        ttl = int(meta.get("ttl_sec") or 0)
    except (TypeError, ValueError):
        ttl = 0
    limit = max_age if max_age > 0 else ttl
    age, basis = age_sec(meta, now)
    if status == "ok":
        if age is None:
            status = "unknown"
        elif limit > 0 and age > limit:
            status = "stale"
    return status, age, ttl, basis


def fmt_age(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 120:
        return f"{seconds}s"
    if seconds < 7200:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h"


def main() -> int:
    ap = argparse.ArgumentParser(description="Проверить свежесть published research-срезов")
    ap.add_argument("--path", default=str(DEFAULT_PATH), help="путь к freshness.json")
    ap.add_argument("--require", "--dataset", dest="require", default=",".join(DEFAULT_REQUIRED),
                    help="обязательные датасеты через запятую или 'all'")
    ap.add_argument("--max-age", type=int, default=0,
                    help="переопределить ttl для всех датасетов, секунды")
    ap.add_argument("--allow-missing", action="store_true",
                    help="не считать отсутствующий датасет ошибкой")
    ap.add_argument("--json", action="store_true", help="машиночитаемый вывод")
    ap.add_argument("--quiet", action="store_true", help="печатать только итог и ошибки")
    args = ap.parse_args()

    path = Path(args.path)
    raw = {}
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"FAIL freshness.json: {exc}", file=sys.stderr)
            return 1
    if not isinstance(raw, dict):
        raw = {}
    datasets = raw.get("datasets") if isinstance(raw.get("datasets"), dict) else {}

    required = [x.strip() for x in str(args.require).split(",") if x.strip()]
    if required == ["all"]:
        # Даже если freshness.json отсутствует, обязательные срезы должны быть.
        required = list(dict.fromkeys((*DEFAULT_REQUIRED, *datasets)))
    now = datetime.now(timezone.utc)
    rows = []
    failures = []
    for name in required:
        meta = datasets.get(name)
        if not isinstance(meta, dict):
            status, age, ttl, basis = "missing", None, 0, ""
            meta = {}
        else:
            status, age, ttl, basis = dataset_status(meta, now, args.max_age)
        limit = args.max_age if args.max_age > 0 else ttl
        ok = status == "ok" or (args.allow_missing and status == "missing")
        row = {
            "dataset": name,
            "status": status,
            "ok": ok,
            "age_sec": age,
            "age_basis": basis,
            "ttl_sec": ttl,
            "limit_sec": limit,
            "as_of": meta.get("as_of", ""),
            "built_at": meta.get("built_at", ""),
            "error": meta.get("error"),
        }
        rows.append(row)
        if not ok:
            failures.append(row)

    if args.json:
        print(json.dumps({"path": str(path), "generated_at": raw.get("generated_at", ""),
                          "required": required, "rows": rows, "ok": not failures},
                         ensure_ascii=False, indent=2))
    else:
        if not args.quiet:
            for row in rows:
                suffix = " (as_of)" if row.get("age_basis") == "as_of" else ""
                detail = (f"age {fmt_age(row['age_sec'])}{suffix} / ttl {fmt_age(row['limit_sec'])}"
                          if row["limit_sec"] else f"age {fmt_age(row['age_sec'])}{suffix}")
                extra = f" · {row['error']}" if row.get("error") else ""
                print(f"{'OK' if row['ok'] else 'FAIL':4} {row['dataset']:20} "
                      f"{row['status']:8} {detail} · as_of {row['as_of'] or '—'}{extra}")
        if failures:
            names = ", ".join(r["dataset"] for r in failures)
            print(f"FAIL freshness: {len(failures)} из {len(rows)} датасетов не в порядке: {names}")
        else:
            print(f"OK freshness: {len(rows)} датасетов свежие")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
