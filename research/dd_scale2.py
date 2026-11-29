#!/usr/bin/env python3
"""dd_scale2.py — governor и diversification: последний рычаг масштабирования.

Проверяет, можно ли поднять размер без потери 2024 года:
  * меньше вес / больше позиций (реальная диверсификация);
  * ослабленные пороги governor;
  * порог перегрева BTC;
  * контроль без governor.
Импортирует Market/simulate из dd_path_v2 и run из dd_scale.
"""

from __future__ import annotations

import argparse
import json

from dd_path_v2 import Market, BASE
from dd_scale import run, header, show


def years_line(s: dict) -> str:
    """Строка разбивки по годам."""
    return " | ".join(f"{y}: n={v['n']:3d} mean={v['mean']:.3f} loss={v['p_loss']:.0f}%"
                      for y, v in s.get("by_year", {}).items())


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Governor и диверсификация")
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--min-qvol", type=float, default=1e6)
    ap.add_argument("--window", type=int, default=150)
    ap.add_argument("--fee", type=float, default=0.001)
    ap.add_argument("--funding", type=float, default=0.0003)
    ap.add_argument("--runs", type=int, default=300)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--stop", type=float, default=0.12)
    ap.add_argument("--target", type=float, default=0.40)
    ap.add_argument("--hold", type=int, default=15)
    ap.add_argument("--out", default="dd_scale2.json")
    args = ap.parse_args()

    mkt = Market(args.top, args.min_qvol)
    print(f"Активов {len(mkt.a)} | шорт breakdown+HOT | стоп {args.stop} "
          f"цель {args.target} удержание {args.hold}д | прогонов {args.runs}")
    print(f"комиссия {args.fee*100:.2f}%/сторону | фандинг {args.funding*100:.3f}%/день\n")

    base = dict(window=args.window, fee=args.fee, funding=args.funding,
                side="short", signal="breakdown", gate="hot",
                stop=args.stop, target=args.target, hold=args.hold,
                trail=None, cooldown=3, lev=1.0, gov=True)
    res = {}

    def go(nm: str, **kw) -> dict:
        cfg = dict(base, **kw)
        s = run(mkt, cfg, args.runs, args.seed)
        show(nm, s)
        res[nm] = {"cfg": cfg, "stats": s}
        return s

    print("=== A. вес × число позиций (без плеча) ===")
    header()
    for w in (0.05, 0.08, 0.10, 0.15, 0.20):
        for mp in (5, 10, 20):
            go(f"w{w:.2f} pos{mp}", weight=w, maxpos=mp)

    print("\n=== B. пороги governor (w0.10 pos10) ===")
    header()
    for halve, freeze, halt in ((0.10, 0.20, 0.30), (0.15, 0.25, 0.35),
                                (0.20, 0.30, 0.40), (0.25, 0.35, 0.45)):
        go(f"gov {halve:.2f}/{freeze:.2f}/{halt:.2f}", weight=0.10, maxpos=10,
           halve_dd=halve, freeze_dd=freeze, halt_dd=halt)

    print("\n=== C. то же с плечом x2 (w0.10 pos10) ===")
    header()
    for halve, freeze, halt in ((0.10, 0.20, 0.30), (0.15, 0.25, 0.35),
                                (0.20, 0.30, 0.40)):
        go(f"x2 gov {halve:.2f}/{freeze:.2f}/{halt:.2f}", weight=0.10, maxpos=10,
           lev=2.0, halve_dd=halve, freeze_dd=freeze, halt_dd=halt)

    print("\n=== D. порог перегрева BTC (w0.10 pos10) ===")
    header()
    for thr in (0.05, 0.10, 0.15, 0.20, 0.30):
        go(f"hot>{thr:.2f}", weight=0.10, maxpos=10, hot_thr=thr)

    print("\n=== E. контроль без governor ===")
    header()
    for w, mp, lv in ((0.10, 10, 1.0), (0.20, 5, 1.0), (0.10, 10, 2.0)):
        go(f"nogov w{w:.2f} pos{mp} x{lv:.0f}", weight=w, maxpos=mp, lev=lv, gov=False)

    print("\n=== ПО ГОДАМ: ключевые конфиги ===")
    for nm in ("w0.10 pos10", "w0.05 pos20", "gov 0.15/0.25/0.35",
               "gov 0.20/0.30/0.40", "x2 gov 0.15/0.25/0.35",
               "hot>0.10", "hot>0.20", "nogov w0.10 pos10 x2"):
        s = res.get(nm, {}).get("stats")
        if s:
            print(f"{nm:28s} {years_line(s)}")

    (BASE / args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    print(f"\nСохранено: {BASE/args.out}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")