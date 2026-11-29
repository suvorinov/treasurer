#!/usr/bin/env python3
"""dd_forecast.py — сценарный прогноз роста альтов по дневным свечам.

Не предсказывает цену: для каждого ликвидного альткоина отбирает исторические
окна, похожие на текущее состояние (реги BTC, тренд к SMA50, ликвидность),
и бутстрепит распределение результата на 30/90/150 дней. Аналоги берутся
неперекрывающимися, а условное распределение сжимается к безусловной базе
монеты, чтобы редкие окна не давали «гарантированный рост». Горизонт с малым
числом базовых окон не публикуется. Все окна заканчиваются не позже даты
среза — будущие данные не используются.

Запуск из корня проекта:
  DD_DATA=scripts/dd2_data .venv/bin/python scripts/dd_forecast.py
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import datetime, timezone
from pathlib import Path

from dd_common import BASE, Market, is_junk, percentile

# Стейблкоины, которые dd_common не всегда отфильтровывает.
EXCLUDE = {"BTC", "RLUSD", "USDE", "USDD", "USDP", "USD1"}
HORIZONS = (30, 90, 150)
MIN_ANALOGS = 5
MIN_BASE_SAMPLES = 60
FULL_WEIGHT_ANALOGS = 8
WARMUP = 250


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Сценарный прогноз роста альтов")
    ap.add_argument("--top", type=int, default=20, help="сколько альтов публиковать")
    ap.add_argument("--runs", type=int, default=800, help="бутстреп-прогонов на горизонт")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--min-qvol", type=float, default=1e6)
    ap.add_argument("--horizons", default="30,90,150")
    ap.add_argument("--out", default=str(BASE / "dd_forecast.json"))
    return ap.parse_args()


def regime_bucket(dev: float | None) -> str:
    if dev is None:
        return "neutral"
    if dev > 0.15:
        return "hot"
    if dev < -0.15:
        return "risk_off"
    if dev > 0:
        return "risk_on"
    return "range"


def pct(x: float) -> float:
    return round((x - 1) * 100, 2)


def windows(mkt: Market, base: str, horizon: int, min_qvol: float) -> list[dict]:
    """Все допустимые окна актива, заканчивающиеся не позже даты среза."""
    p = mkt.a[base]
    n = len(p["close"])
    out: list[dict] = []
    for i in range(WARMUP, n - horizon):
        j = i + horizon
        q = p["qvol30"][i]
        sma = p["sma50"][i]
        close = p["close"][i]
        if not q or q < min_qvol or not sma or close <= 0:
            continue
        dev = mkt.btc200.get(p["dates"][i])
        out.append({
            "date": p["dates"][i],
            "i": i,
            "mult": p["close"][j] / close,
            "dd": min(p["low"][i + 1:j + 1]) / close - 1,
            "qvol": q,
            "regime": regime_bucket(dev),
            "trend": "up" if close > sma else "down",
        })
    return out


def similar(pool: list[dict], horizon: int, regime: str, trend: str, qvol_now: float,
            min_qvol: float) -> tuple[list[dict], str]:
    """Мягкое условие на неперекрывающихся окнах: режим+тренд → режим → тренд → объём."""
    qfloor = max(min_qvol, 0.3 * qvol_now)
    liquid = [w for w in pool if w["qvol"] >= qfloor]
    # Окна на каждой h-й дате не пересекаются: 150-дневные сценарии из соседних
    # дат — это почти один и тот же наблюдение, а не 150 независимых точек.
    analogs = [w for w in liquid if w["i"] % horizon == 0]
    stages = (
        ("regime+trend", [w for w in analogs if w["regime"] == regime and w["trend"] == trend]),
        ("regime", [w for w in analogs if w["regime"] == regime]),
        ("trend", [w for w in analogs if w["trend"] == trend]),
        ("liquid", analogs),
    )
    for label, rows in stages:
        if len(rows) >= MIN_ANALOGS:
            return rows, label
    return ([], "empty")


def bootstrap(rows: list[dict], base_rows: list[dict], runs: int, seed: int,
              base: str, horizon: int) -> dict:
    """Смешиваем условные окна с безусловной базой по числу совпадений."""
    if not rows and not base_rows:
        return {}
    rng = random.Random(seed ^ (sum(ord(c) for c in base) * 7919) ^ horizon)
    weight = min(1.0, len(rows) / FULL_WEIGHT_ANALOGS)
    draws, excursions = [], []
    for _ in range(runs):
        src = rows if rows and rng.random() < weight else (base_rows or rows)
        if not src:
            continue
        w = src[rng.randrange(len(src))]
        draws.append(w["mult"])
        excursions.append(w["dd"])
    if not draws:
        return {}
    return {
        "p10": pct(percentile(draws, 0.10)),
        "p50": pct(percentile(draws, 0.50)),
        "p90": pct(percentile(draws, 0.90)),
        "p_up20": round(100 * sum(1 for x in draws if x >= 1.20) / runs, 1),
        "p_up50": round(100 * sum(1 for x in draws if x >= 1.50) / runs, 1),
        "p_2x": round(100 * sum(1 for x in draws if x >= 2.0) / runs, 1),
        "p_loss": round(100 * sum(1 for x in draws if x < 1.0) / runs, 1),
        "dd95": round(100 * percentile(excursions, 0.05), 1),
        "samples": len(rows),
        "base_samples": len(base_rows),
        "shrink": round(weight, 2),
    }


def main() -> None:
    args = parse_args()
    horizons = tuple(int(x) for x in args.horizons.split(",") if x.strip()) or HORIZONS
    mkt = Market(top_n=max(args.top * 2, 100), min_qvol=args.min_qvol)
    as_of = mkt.last_date()
    regime = regime_bucket(mkt.btc200.get(as_of))
    snap = [s for s in mkt.snapshot(as_of)
            if not is_junk(s["base"]) and s["base"] not in EXCLUDE]
    snap.sort(key=lambda s: -(s["qvol30"] or 0))
    rows = []
    for s in snap[:args.top]:
        base = s["base"]
        i = mkt.idx(base, as_of)
        p = mkt.a[base]
        ret365 = (p["close"][i] / p["close"][i - 365] - 1) if i >= 365 else None
        item = {
            "base": base,
            "close": round(s["close"], 8),
            "qvol_m": round((s["qvol30"] or 0) / 1e6, 2),
            "ret365_pct": round((ret365 or 0) * 100, 1),
            "dd365_pct": round((s["dd365"] or 0) * 100, 1),
            "vol30_pct": round((s["vol30"] or 0) * 100, 1),
            "trend": "рост" if s["close"] > (s["sma50"] or 0) else "снижение",
            "horizons": {},
        }
        for h in horizons:
            pool = windows(mkt, base, h, args.min_qvol)
            base_pool = [w for w in pool if w["qvol"] >= args.min_qvol]
            if len(base_pool) < MIN_BASE_SAMPLES:
                # Короткая история: 5 окон дают «100% успеха» — это артефакт,
                # а не прогноз, поэтому горизонт вообще не публикуем.
                continue
            similar_rows, basis = similar(pool, h, regime,
                                          "up" if item["trend"] == "рост" else "down",
                                          s["qvol30"] or 0, args.min_qvol)
            stat = bootstrap(similar_rows, base_pool, args.runs, args.seed, base, h)
            if not stat:
                continue
            stat["basis"] = basis
            stat["confidence"] = min(100, round(100 * stat["samples"] / FULL_WEIGHT_ANALOGS))
            item["horizons"][str(h)] = stat
        if item["horizons"]:
            rows.append(item)

    out = {
        "as_of": as_of.isoformat(),
        "date": as_of.isoformat(),
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "method": "bootstrap_shrunk",
        "horizons": list(horizons),
        "runs": args.runs,
        "min_qvol": args.min_qvol,
        "regime": {
            "bucket": regime,
            "btc_dev_200dma_pct": round((mkt.btc200.get(as_of) or 0) * 100, 1),
        },
        "universe": len(snap),
        "rows": rows,
        "caveats": [
            "Аналоги неперекрывающиеся: samples — число независимых похожих окон, база считается по всем окнам.",
            "Горизонт без 60+ базовых окон (короткая история монеты) не публикуется.",
            "Монеты, исчезнувшие с рынка, в снимке отсутствуют (survivorship bias).",
            "Нет комиссий, funding, borrow, спреда и проскальзывания — это ценовые сценарии.",
            "Условные аналоги сжаты к безусловной базе: при 0–4 совпадениях оценка почти равна средней по монете.",
        ],
    }
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Прогноз: {path} · альтов {len(rows)} · срез {as_of} · режим {regime}")
    for r in rows[:8]:
        h = str(horizons[-1])
        if h in r["horizons"]:
            s = r["horizons"][h]
            print(f"  {r['base']:10s} {h}д P50 {s['p50']:+6.1f}%  P(+20%) {s['p_up20']:5.1f}%  "
                  f"P(убытка) {s['p_loss']:5.1f}%  n={s['samples']} shrink={s['shrink']}")


if __name__ == "__main__":
    main()
