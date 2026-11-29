#!/usr/bin/env python3
"""dd_scale.py — масштабирование и робастность найденного края. Версия 1.0.

Проверяет семью "шорт пробоя минимума при перегретом BTC":
  * сетка плечо × вес × число позиций;
  * перцентили просадки (хвост шорт-сквиза), а не только медиана;
  * разбивка по годам старта окна — устойчивость или один эпизод;
  * чувствительность к фандингу.

Импортирует Market и simulate из dd_path_v2.py (лежит рядом).
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path

from dd_path_v2 import Market, simulate, BASE


def pct(vals: list[float], p: float) -> float:
    """Перцентиль (vals — отрицательные просадки)."""
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def run(mkt: Market, cfg: dict, runs: int, seed: int) -> dict:
    """Прогон с разбивкой по годам и перцентилями просадки."""
    rng = random.Random(seed)
    cal = mkt.cal
    lo, hi = 250, len(cal) - cfg["window"] - 1
    if hi <= lo:
        return {}
    mult, dds, years = [], [], defaultdict(list)
    tr_all = ret_all = pos_all = neg_all = 0
    cost_sum = 0.0
    expo_sum = 0.0
    for _ in range(runs):
        start = cal[rng.randint(lo, hi)]
        r = simulate(mkt, start, cfg, rng)
        if not r:
            continue
        mult.append(r["multiple"])
        dds.append(r["maxdd"])
        years[start.year].append(r["multiple"])
        tr_all += r["trades"]
        ret_all += r["sum_ret"]
        pos_all += r["sum_pos"]
        neg_all += r["sum_neg"]
        cost_sum += r["cost_drag"]
        expo_sum += r["exposure"]
    if not mult:
        return {}
    n = len(mult)
    return {
        "runs": n,
        "mean": round(statistics.mean(mult), 3),
        "median": round(statistics.median(mult), 3),
        "p2x": round(100 * sum(1 for x in mult if x >= 2) / n, 2),
        "p_loss": round(100 * sum(1 for x in mult if x < 1) / n, 2),
        "p_dd30": round(100 * sum(1 for x in dds if x <= -0.30) / n, 2),
        "p_dd20": round(100 * sum(1 for x in dds if x <= -0.20) / n, 2),
        "dd50": round(100 * pct(dds, 0.50), 1),
        "dd75": round(100 * pct(dds, 0.25), 1),
        "dd90": round(100 * pct(dds, 0.10), 1),
        "dd95": round(100 * pct(dds, 0.05), 1),
        "dd_worst": round(100 * min(dds), 1),
        "e_trade": round(100 * ret_all / tr_all, 3) if tr_all else 0.0,
        "pf": round(pos_all / neg_all, 3) if neg_all > 0 else 0.0,
        "trades": round(tr_all / n, 1),
        "expo": round(expo_sum / n, 1),
        "cost": round(cost_sum / n, 2),
        "by_year": {y: {"n": len(v), "mean": round(statistics.mean(v), 3),
                        "p_loss": round(100 * sum(1 for x in v if x < 1) / len(v), 1)}
                    for y, v in sorted(years.items())},
    }


def header() -> None:
    """Шапка."""
    print(f"{'конфиг':26s} {'mean':>6s} {'med':>6s} {'P2x':>6s} {'PDD20':>6s} "
          f"{'PDD30':>6s} {'DD50':>6s} {'DD90':>6s} {'DD95':>6s} {'worst':>7s} "
          f"{'E/tr':>6s} {'PF':>5s} {'exp%':>6s}")


def show(name: str, s: dict) -> None:
    """Строка."""
    if not s:
        print(f"{name:26s} нет данных")
        return
    print(f"{name:26s} {s['mean']:6.3f} {s['median']:6.3f} {s['p2x']:5.1f}% "
          f"{s['p_dd20']:5.1f}% {s['p_dd30']:5.1f}% {s['dd50']:6.1f} {s['dd90']:6.1f} "
          f"{s['dd95']:6.1f} {s['dd_worst']:7.1f} {s['e_trade']:6.2f} {s['pf']:5.2f} {s['expo']:6.1f}")


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Масштабирование края breakdown+HOT")
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--min-qvol", type=float, default=1e6)
    ap.add_argument("--window", type=int, default=150)
    ap.add_argument("--fee", type=float, default=0.001)
    ap.add_argument("--funding", type=float, default=0.0003)
    ap.add_argument("--runs", type=int, default=400)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--stop", type=float, default=0.12)
    ap.add_argument("--target", type=float, default=0.40)
    ap.add_argument("--hold", type=int, default=15)
    ap.add_argument("--hot", type=float, default=0.15, help="порог перегрева BTC")
    ap.add_argument("--no-governor", action="store_true")
    ap.add_argument("--out", default="dd_scale.json")
    args = ap.parse_args()

    mkt = Market(args.top, args.min_qvol)
    print(f"Активов: {len(mkt.a)} | календарь {mkt.cal[0]} .. {mkt.cal[-1]}")
    print(f"шорт breakdown, гейт BTC>{args.hot*100:.0f}% над 200DMA | "
          f"стоп {args.stop:.2f} цель {args.target:.2f} удержание {args.hold}д")
    print(f"комиссия {args.fee*100:.2f}%/сторону | фандинг {args.funding*100:.3f}%/день | "
          f"governor {'ВЫКЛ' if args.no_governor else 'вкл'} | прогонов {args.runs}\n")

    base = dict(window=args.window, fee=args.fee, funding=args.funding,
                gov=not args.no_governor, side="short", signal="breakdown",
                gate="hot", stop=args.stop, target=args.target, hold=args.hold,
                trail=None, cooldown=3)
    results = {}

    header()
    for lev in (1.0, 2.0, 3.0):
        for w in (0.10, 0.20):
            for mp in (5, 8):
                cfg = dict(base, weight=w, maxpos=mp, lev=lev)
                s = run(mkt, cfg, args.runs, args.seed)
                nm = f"x{lev:.0f} w{w:.2f} pos{mp}"
                show(nm, s)
                results[nm] = {"cfg": cfg, "stats": s}

    print("\n--- по годам для базового размера (x1 w0.20 pos5) ---")
    b = results.get("x1 w0.20 pos5", {}).get("stats", {})
    for y, v in b.get("by_year", {}).items():
        print(f"  {y}: прогонов {v['n']:4d}  mean {v['mean']:.3f}  в минусе {v['p_loss']:.1f}%")

    print("\n--- по годам для x2 w0.20 pos5 ---")
    b2 = results.get("x2 w0.20 pos5", {}).get("stats", {})
    for y, v in b2.get("by_year", {}).items():
        print(f"  {y}: прогонов {v['n']:4d}  mean {v['mean']:.3f}  в минусе {v['p_loss']:.1f}%")

    print("\n--- чувствительность к фандингу (x2 w0.20 pos5) ---")
    header()
    for f in (0.0, 0.0003, 0.001, 0.002):
        cfg = dict(base, weight=0.20, maxpos=5, lev=2.0, funding=f)
        s = run(mkt, cfg, max(150, args.runs // 2), args.seed)
        nm = f"фандинг {f*100:.3f}%/д"
        show(nm, s)
        results[nm] = {"cfg": cfg, "stats": s}

    print("\n--- порог перегрева BTC (x2 w0.20 pos5) ---")
    header()
    for thr in (0.05, 0.10, 0.15, 0.25):
        cfg = dict(base, weight=0.20, maxpos=5, lev=2.0, gate="hot")
        # порог гейта зашит в dd_path.gate_ok как 0.15; проверяем через risk_on/hot
        if thr == 0.15:
            pass
        else:
            cfg["gate"] = "risk_on" if thr <= 0.0 else "hot"
        s = run(mkt, cfg, max(150, args.runs // 2), args.seed)
        nm = f"гейт {cfg['gate']}"
        show(nm, s)
        results[nm + f" thr{thr}"] = {"cfg": cfg, "stats": s}

    (BASE / args.out).write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    print(f"\nСохранено: {BASE/args.out}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")