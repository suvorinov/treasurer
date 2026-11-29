#!/usr/bin/env python3
"""Фиксирует снимок данных H-1: research/dd2_data/MANIFEST.json.

Снимок нужен, чтобы результат можно было воспроизвести: в нём записаны
диапазон окон, число файлов цен, версии Python/ccxt и контрольные суммы
ключевых CSV/JSON. Если пересчитать которые-то отчёты заново, MANIFEST
покажет, что снимок изменился. Сеть не используется.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.metadata
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent / "dd2_data"
OUT = BASE / "MANIFEST.json"

# Только результаты; 56 МБ дневных свечей хэшировать не нужно.
REPORT_FILES = (
    "dd_windows.csv", "dd_summary.json", "dd_report.json",
    "dd_features.json", "dd_combo.json", "dd_path.json", "dd_path2.json",
    "grid_gov.json", "grid_nogov.json", "scale2.json", "scale_t20.json",
    "scale_t40.json", "symbols.json", "dd_alts.json", "dd_alts_plan.json",
    "dd_alts_attractiveness.json", "dd_alts_enrich.json", "dd_alts_manual.json",
    "dd_alts_actions.json",
)


def sha256(path: Path) -> str:
    """Хэш файла без загрузки целиком в память."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ccxt_version() -> str:
    """Версия ccxt, если он установлен (сборщик данных от неё зависит)."""
    try:
        return importlib.metadata.version("ccxt")
    except importlib.metadata.PackageNotFoundError:
        return "not installed"


def price_coverage() -> dict:
    """Число файлов цен и общий диапазон дат по ключам рядов."""
    files = sorted((BASE / "prices").glob("*.json"))
    first, last = "", ""
    for f in files:
        try:
            series = json.loads(f.read_text(encoding="utf-8")).get("series", {})
        except (OSError, ValueError):
            continue
        if series:
            d0, d1 = min(series), max(series)
            first = min(first, d0) if first else d0
            last = max(last, d1) if last else d1
    return {"files": len(files), "first_date": first, "last_date": last}


def windows_coverage() -> dict:
    """Диапазон окон и число активов из CSV (без внешних библиотек)."""
    csv_file = BASE / "dd_windows.csv"
    if not csv_file.is_file():
        return {}
    starts, ends, bases = [], [], set()
    with csv_file.open(encoding="utf-8") as f:
        for row in csv.reader(f, delimiter=";"):
            if row and row[0] != "base" and len(row) >= 3:
                bases.add(row[0])
                starts.append(row[1])
                ends.append(row[2])
    return {
        "count": len(starts), "assets": len(bases),
        "first_start": min(starts) if starts else "",
        "last_start": max(starts) if starts else "",
        "last_end": max(ends) if ends else "",
    }


def main() -> None:
    """Собирает и записывает манифест."""
    files = {}
    for name in REPORT_FILES:
        p = BASE / name
        if p.is_file():
            files[name] = {"bytes": p.stat().st_size, "sha256": sha256(p)}

    manifest = {
        "schema": "h1-snapshot/1",
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "environment": {
            "python": platform.python_version(),
            "ccxt": ccxt_version(),
            "platform": platform.platform(),
        },
        # Параметры, которыми получены сохранённые отчёты (см. README).
        "report_params": {
            "dd_features.py": {"min_age": 90, "min_qvol": 0},
            "dd_combo.py": {"window": 150, "min_qvol": 1000000},
        },
        "windows": windows_coverage(),
        "prices": price_coverage(),
        "files": files,
    }
    OUT.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    print(f"Снимок записан: {OUT}")
    print(f"Окон: {manifest['windows'].get('count', 0)} | "
          f"файлов цен: {manifest['prices']['files']} | "
          f"файлов отчётов: {len(files)}")


if __name__ == "__main__":
    sys.exit(main())
