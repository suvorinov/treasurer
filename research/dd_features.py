#!/usr/bin/env python3
"""dd_features.py — условный анализ по признакам на входе. Версия 1.1.

Исправлен баг: раньше порог i<90 отсекал молодые активы, из-за чего
--min-age не работал. Теперь порог i<30, корзины возраста полные.
Добавлены qvol30 и flat_share для контроля качества данных.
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
    """Готовит ряды: даты, цены, лог-доходности, объёмы."""
    prep = {}
    for f in PRICE_DIR.glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        base = d["base"]
        if is_junk(base):
            continue
        s = d.get("series", {})
        ds = sorted(s)
        if len(ds) < 40:
            continue
        close = [s[x]["close"] for x in ds]
        prep[base] = {
            "dates": [date.fromisoformat(x) for x in ds],
            "close": close,
            "qvol": [s[x].get("qvol", 0.0) for x in ds],
            "rets": [0.0] + [math.log(close[i] / close[i - 1]) for i in range(1, len(close))],
        }
    return prep


def idx_at(p: dict, d: date) -> int:
    """Индекс последней точки не позже даты."""
    return bisect.bisect_right(p["dates"], d) - 1


def features(p: dict, i: int, btc: dict, bi: int) -> dict:
    """Признаки, доступные строго на момент входа."""
    c, v = p["close"], p["qvol"]
    f = {"age_days": (p["dates"][i] - p["dates"][0]).days}
    f["dd_from_365high"] = c[i] / max(c[max(0, i - 364):i + 1]) - 1.0
    f["ret30"] = c[i] / c[i - 30] - 1.0 if i >= 30 else 0.0
    f["ret90"] = c[i] / c[i - 90] - 1.0 if i >= 90 else 0.0
    seg = p["rets"][max(1, i - 29):i + 1]
    f["vol30"] = statistics.pstdev(seg) if len(seg) > 5 else 0.0
    f["qvol30"] = statistics.mean(v[max(0, i - 29):i + 1])
    f["flat_share"] = (sum(1 for x in seg if abs(x) < 1e-9) / len(seg)) if seg else 0.0
    if btc and bi >= 200:
        bc = btc["close"]
        sma = sum(bc[bi - 199:bi + 1]) / 200
        f["btc_vs_200"] = bc[bi] / sma - 1.0
        f["btc_ret30"] = bc[bi] / bc[bi - 30] - 1.0
    else:
        f["btc_vs_200"] = 0.0
        f["btc_ret30"] = 0.0
    return f


def bucketize(name: str, v: float) -> str:
    """Разбивает признак на понятные корзины."""
    if name == "age_days":
        for lim, lab in ((30, "<30д"), (90, "30-90д"), (365, "90-365д"), (10**9, ">365д")):
            if v < lim:
                return lab
    if name == "dd_from_365high":
        for lim, lab in ((-0.7, "<-70%"), (-0.5, "-70..-50%"), (-0.3, "-50..-30%"),
                         (-0.1, "-30..-10%"), (10, ">-10%")):
            if v < lim:
                return lab
    if name in ("ret30", "ret90", "btc_ret30"):
        for lim, lab in ((-0.3, "<-30%"), (-0.1, "-30..-10%"), (0.1, "-10..+10%"),
                         (0.5, "+10..+50%"), (10, ">+50%")):
            if v < lim:
                return lab
    if name == "vol30":
        for lim, lab in ((0.03, "<3%"), (0.05, "3-5%"), (0.08, "5-8%"), (10, ">8%")):
            if v < lim:
                return lab
    if name == "btc_vs_200":
        for lim, lab in ((-0.15, "<-15%"), (0.0, "-15..0%"), (0.15, "0..+15%"), (10, ">+15%")):
            if v < lim:
                return lab
    if name == "qvol30":
        for lim, lab in ((1e5, "<0.1млн"), (1e6, "0.1-1млн"), (1e7, "1-10млн"), (1e12, ">10млн")):
            if v < lim:
                return lab
    return "n/a"


def stat(rows: list[dict]) -> dict:
    """Агрегаты по корзине."""
    n = len(rows)
    if not n:
        return {}
    return {
        "n": n,
        "p2x": round(100 * sum(1 for r in rows if r["multiple"] >= 2) / n, 2),
        "p3x": round(100 * sum(1 for r in rows if r["multiple"] >= 3) / n, 2),
        "breach": round(100 * sum(1 for r in rows if r["max_dd"] <= -0.30) / n, 2),
        "med_dd": round(100 * statistics.median([r["max_dd"] for r in rows]), 1),
    }


def main() -> None:
    """Отчёт по признакам."""
    ap = argparse.ArgumentParser(description=f"Признаки H-1 v{VERSION}")
    ap.add_argument("--min-age", type=int, default=0, help="отсечь активы моложе N дней")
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
    print(f"Окон после чистки мусора: {len(rows)} | активов: {len({r['base'] for r in rows})}")

    buckets = defaultdict(lambda: defaultdict(list))
    kept = 0
    for r in rows:
        p = prep[r["base"]]
        i = idx_at(p, date.fromisoformat(r["start"]))
        if i < 30:
            continue
        bi = idx_at(btc, date.fromisoformat(r["start"])) if btc else -1
        f = features(p, i, btc, bi)
        if f["age_days"] < args.min_age or f["qvol30"] < args.min_qvol:
            continue
        kept += 1
        for name, v in f.items():
            buckets[name][bucketize(name, v)].append(r)

    print(f"Окон с признаками: {kept} (min-age={args.min_age}, min-qvol={args.min_qvol:.0f})")
    base = stat(rows)
    print(f"\nБАЗА по всем: P(2x)={base['p2x']}%  P(3x)={base['p3x']}%  пробой={base['breach']}%")

    order = ["age_days", "dd_from_365high", "ret30", "ret90", "vol30",
             "qvol30", "btc_vs_200", "btc_ret30"]
    report = {"version": VERSION, "base": base}
    for name in order:
        print(f"\n=== {name} ===")
        print(f"{'корзина':14s} {'окон':>7s} {'P(2x)':>7s} {'P(3x)':>7s} {'пробой':>8s} {'медДД':>8s}")
        report[name] = {}
        for lab, sub in sorted(buckets[name].items(), key=lambda x: -len(x[1])):
            s = stat(sub)
            if not s or s["n"] < 200:
                continue
            report[name][lab] = s
            print(f"{lab:14s} {s['n']:7d} {s['p2x']:6.2f}% {s['p3x']:6.2f}% {s['breach']:7.2f}% {s['med_dd']:7.1f}%")

    (BASE / "dd_features.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {BASE/'dd_features.json'}")


if __name__ == "__main__":
    main()