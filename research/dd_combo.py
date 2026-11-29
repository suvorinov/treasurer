#!/usr/bin/env python3
"""dd_combo.py — композитные фильтры и робастность. Версия 1.1.

Считает лифт фильтров, пересчёт на неперекрывающихся окнах,
разбивку по годам и контроль качества данных (плоские дни, объём).
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import statistics
from collections import defaultdict
from datetime import date
from pathlib import Path

from common import is_junk

VERSION = "1.1"
BASE = Path(__file__).resolve().parent / "dd2_data"
PRICE_DIR = BASE / "prices"


def load_prep() -> dict:
    """Ряды: даты, цены, лог-доходности, объёмы."""
    prep = {}
    for f in PRICE_DIR.glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        b = d["base"]
        if is_junk(b):
            continue
        s = d.get("series", {})
        ds = sorted(s)
        if len(ds) < 40:
            continue
        close = [s[x]["close"] for x in ds]
        prep[b] = {
            "dates": [date.fromisoformat(x) for x in ds],
            "close": close,
            "qvol": [s[x].get("qvol", 0.0) for x in ds],
            "rets": [0.0] + [math.log(close[i] / close[i - 1]) for i in range(1, len(close))],
        }
    return prep


def idx_at(p: dict, d: date) -> int:
    """Индекс последней точки не позже даты."""
    return bisect.bisect_right(p["dates"], d) - 1


def feats(p: dict, i: int, btc: dict, bi: int) -> dict:
    """Признаки строго на дату входа."""
    c, v = p["close"], p["qvol"]
    f = {"age": (p["dates"][i] - p["dates"][0]).days}
    f["dd365"] = c[i] / max(c[max(0, i - 364):i + 1]) - 1.0
    f["ret30"] = c[i] / c[i - 30] - 1.0 if i >= 30 else 0.0
    f["ret90"] = c[i] / c[i - 90] - 1.0 if i >= 90 else 0.0
    seg = p["rets"][max(1, i - 29):i + 1]
    f["vol30"] = statistics.pstdev(seg) if len(seg) > 5 else 0.0
    f["qvol30"] = statistics.mean(v[max(0, i - 29):i + 1])
    f["flat_share"] = (sum(1 for x in seg if abs(x) < 1e-9) / len(seg)) if seg else 0.0
    if btc and bi >= 200:
        bc = btc["close"]
        sma = sum(bc[bi - 199:bi + 1]) / 200
        f["btc200"] = bc[bi] / sma - 1.0
    else:
        f["btc200"] = None
    return f


FILTERS = {
    "F0 база": lambda f: True,
    "F1 BTC -15..0%": lambda f: f["btc200"] is not None and -0.15 <= f["btc200"] <= 0.0,
    "F2 vol<3%": lambda f: f["vol30"] < 0.03,
    "F3 F1 + vol<5%": lambda f: FILTERS["F1 BTC -15..0%"](f) and f["vol30"] < 0.05,
    "F4 F1 + vol<3%": lambda f: FILTERS["F1 BTC -15..0%"](f) and f["vol30"] < 0.03,
    "F5 F1 + без пампа": lambda f: FILTERS["F1 BTC -15..0%"](f) and f["ret30"] <= 0.10 and f["ret90"] <= 0.0,
    "F6 F4 + без пампа": lambda f: FILTERS["F4 F1 + vol<3%"](f) and f["ret30"] <= 0.10,
    "F7 BTC>+15% (анти)": lambda f: f["btc200"] is not None and f["btc200"] > 0.15,
    "F8 vol<3% + ликвид": lambda f: f["vol30"] < 0.03 and f["qvol30"] >= 1e6,
    "F9 F1 + ликвид": lambda f: FILTERS["F1 BTC -15..0%"](f) and f["qvol30"] >= 1e6,
}


def stat(rows: list[dict]) -> dict:
    """Агрегаты по набору окон."""
    n = len(rows)
    if not n:
        return {}
    return {
        "n": n,
        "assets": len({r["base"] for r in rows}),
        "dates": len({r["start"] for r in rows}),
        "months": len({r["start"][:7] for r in rows}),
        "p2x": round(100 * sum(1 for r in rows if r["multiple"] >= 2) / n, 2),
        "p3x": round(100 * sum(1 for r in rows if r["multiple"] >= 3) / n, 2),
        "breach": round(100 * sum(1 for r in rows if r["max_dd"] <= -0.30) / n, 2),
        "med": round(100 * statistics.median([r["max_dd"] for r in rows]), 1),
    }


def non_overlap(rows: list[dict], window: int) -> list[dict]:
    """Неперекрывающиеся окна: по каждому активу шаг >= длины окна."""
    out = []
    last: dict[str, date] = {}
    for r in sorted(rows, key=lambda x: (x["base"], x["start"])):
        d = date.fromisoformat(r["start"])
        prev = last.get(r["base"])
        if prev is None or (d - prev).days >= window:
            out.append(r)
            last[r["base"]] = d
    return out


def main() -> None:
    """Отчёт по фильтрам и робастности."""
    ap = argparse.ArgumentParser(description=f"Композиты H-1 v{VERSION}")
    ap.add_argument("--window", type=int, default=150)
    ap.add_argument("--min-qvol", type=float, default=0.0, help="мин. средний объём USDT/день")
    args = ap.parse_args()

    prep = load_prep()
    btc = prep.get("BTC")
    rows = []
    with (BASE / "dd_windows.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if is_junk(r["base"]) or r["base"] not in prep:
                continue
            r["multiple"] = float(r["multiple"])
            r["max_dd"] = float(r["max_dd"])
            rows.append(r)

    enriched = []
    for r in rows:
        p = prep[r["base"]]
        i = idx_at(p, date.fromisoformat(r["start"]))
        if i < 30:
            continue
        bi = idx_at(btc, date.fromisoformat(r["start"])) if btc else -1
        f = feats(p, i, btc, bi)
        if f["qvol30"] < args.min_qvol:
            continue
        r["f"] = f
        enriched.append(r)

    print(f"Окон: {len(enriched)} | активов: {len({r['base'] for r in enriched})}")
    young = [r for r in enriched if r["f"]["age"] < 90]
    print(f"Молодые (<90д): {len(young)} окон")
    if young:
        s = stat(young)
        print(f"  P(2x)={s['p2x']}% пробой={s['breach']}% медДД={s['med']}%")
    lowvol = [r for r in enriched if r["f"]["vol30"] < 0.03]
    if lowvol:
        fs = statistics.median([r["f"]["flat_share"] for r in lowvol])
        qv = statistics.median([r["f"]["qvol30"] for r in lowvol])
        print(f"\nПроверка vol<3%: доля 'плоских' дней {fs*100:.1f}%, "
              f"объём {qv/1e6:.2f} млн USDT/день")

    report = {"version": VERSION}
    print(f"\n{'фильтр':22s} {'окон':>7s} {'акт':>5s} {'дат':>5s} {'мес':>4s} "
          f"{'P(2x)':>7s} {'P(3x)':>7s} {'пробой':>8s} {'медДД':>7s}")
    for name, fn in FILTERS.items():
        sub = [r for r in enriched if fn(r["f"])]
        s = stat(sub)
        if not s:
            continue
        report[name] = {"all": s}
        print(f"{name:22s} {s['n']:7d} {s['assets']:5d} {s['dates']:5d} {s['months']:4d} "
              f"{s['p2x']:6.2f}% {s['p3x']:6.2f}% {s['breach']:7.2f}% {s['med']:6.1f}%")
        no = stat(non_overlap(sub, args.window))
        if no:
            report[name]["non_overlap"] = no
            print(f"{'  └ неперекрыв.':22s} {no['n']:7d} {no['assets']:5d} {no['dates']:5d} "
                  f"{no['months']:4d} {no['p2x']:6.2f}% {no['p3x']:6.2f}% {no['breach']:7.2f}% {no['med']:6.1f}%")
        years = defaultdict(list)
        for r in sub:
            years[r["start"][:4]].append(r)
        report[name]["by_year"] = {}
        for y in sorted(years):
            sy = stat(years[y])
            report[name]["by_year"][y] = sy
            print(f"{'    ' + y:22s} {sy['n']:7d} {'':5s} {'':5s} {'':4s} "
                  f"{sy['p2x']:6.2f}% {sy['p3x']:6.2f}% {sy['breach']:7.2f}% {sy['med']:6.1f}%")

    (BASE / "dd_combo.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {BASE/'dd_combo.json'}")


if __name__ == "__main__":
    main()