#!/usr/bin/env python3
"""Краткая сводка состояния «Казначея» для `make summary`.

Читает только опубликованные JSON-срезы и ничего не пересчитывает.
Не импортирует app/ и research-скрипты: это отдельная диагностическая утилита.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LATEST = ROOT / "data" / "research" / "latest"


def load(name: str) -> dict:
    try:
        data = json.loads((LATEST / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def age_sec(value: object) -> int | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except ValueError:
        return None


def age(value: object) -> str:
    sec = age_sec(value)
    if sec is None:
        return "—"
    if sec < 90:
        return f"{sec} c"
    if sec < 5400:
        return f"{sec // 60} мин"
    return f"{sec // 3600} ч"


def meta_age(item: dict) -> tuple[int | None, str]:
    """Для intraday-срезов возраст честнее считать от as_of."""
    as_of = str(item.get("as_of") or "")
    if as_of and ("T" in as_of or " " in as_of):
        sec = age_sec(as_of)
        if sec is not None:
            return sec, "as_of"
    return age_sec(item.get("built_at")), "built_at"


def main() -> None:
    fresh = load("freshness.json").get("datasets") or {}
    print("\nСвежесть published-срезов:")
    for key in ("intraday_signal", "today_v3", "forecast_v3", "alt_stats",
                "attractiveness", "plan", "actions"):
        item = fresh.get(key) if isinstance(fresh.get(key), dict) else {}
        status = str(item.get("status") or "нет")
        sec, basis = meta_age(item)
        try:
            ttl = int(item.get("ttl_sec") or 0)
        except (TypeError, ValueError):
            ttl = 0
        if status == "ok" and sec is not None and ttl and sec > ttl:
            status = "stale"
        stamp = item.get("as_of") if basis == "as_of" else item.get("built_at")
        suffix = " (as_of)" if basis == "as_of" else ""
        print(f"  {key:<16} {status:<7} возраст {age(stamp)}{suffix}")

    signal = load("dd_intraday_signal.json")
    stats = signal.get("stats") if isinstance(signal.get("stats"), dict) else {}
    print(f"\nPaper-сигнал: {signal.get('symbols', 0)} пар · "
          f"сигналов {stats.get('signals', 0)} · "
          f"кандидатов {stats.get('candidates', 0)} · "
          f"проверено {stats.get('checked', 0)}")

    ledger = load("dd_intraday_ledger.json").get("summary") or {}
    if isinstance(ledger, dict) and ledger:
        print(f"Paper-ledger: закрыто {ledger.get('closed', 0)} · "
              f"открыто {ledger.get('open', 0)} · "
              f"hit {ledger.get('hit_pct', 0)}% · "
              f"avg {ledger.get('avg_net_pct', 0)}% · "
              f"PF {ledger.get('profit_factor', 0)} · "
              f"equity {ledger.get('equity_end', 0)}")

    radar = load("crypto_radar.json")
    rows = radar.get("rows") if isinstance(radar.get("rows"), list) else []
    print(f"Live-радар: {len(rows)} пар · режим {radar.get('mode', '—')} · "
          f"снимок {age(radar.get('built_at'))} назад · "
          f"TTL {radar.get('ttl_sec', '—')} c")


if __name__ == "__main__":
    main()
