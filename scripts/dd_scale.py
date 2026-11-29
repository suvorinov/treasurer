#!/usr/bin/env python3
"""dd_scale.py — масштабирование: плечо, вес, позиции, пороги, режим."""

from __future__ import annotations

import argparse
import json

from dd_common import (BASE, Market, VALIDATED, add_common_args, header,
                       resolve, row, run_range)


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Масштабирование")
    add_common_args(ap)
    ap.add_argument("--no-governor", action="store_true")
    args = ap.parse_args()
    mkt = Market(args.top, args.min_qvol)
    base = dict(resolve(args), **VALIDATED)
    base["gov"] = not args.no_governor
    print(f"Окно {base['window']}д | цель {args.goal:g}x | сумма {args.amount:,.0f} ₽".replace(",", " "))
    res = {}

    def go(nm, **kw):
        cfg = dict(base, **kw)
        s = run_range(mkt, cfg, args.runs, args.seed, goal=args.goal)
        row(nm, s)
        res[nm] = {"cfg": cfg, "stats": s}
        return s

    print("\n=== A. плечо × вес × позиции ===")
    header(args.goal)
    for lev in (1.0, 2.0, 3.0):
        for w in (0.10, 0.20):
            for mp in (5, 10):
                go(f"x{lev:.0f} w{w:.2f} pos{mp}", lev=lev, weight=w, maxpos=mp)
    print("\n=== B. пороги governor ===")
    header(args.goal)
    for h, f, hl in ((0.10, 0.20, 0.30), (0.15, 0.25, 0.35), (0.20, 0.30, 0.40)):
        go(f"gov {h:.2f}/{f:.2f}/{hl:.2f}", halve_dd=h, freeze_dd=f, halt_dd=hl)
    print("\n=== C. порог перегрева BTC ===")
    header(args.goal)
    for thr in (0.05, 0.10, 0.12, 0.15, 0.20, 0.30):
        go(f"hot>{thr:.2f}", hot_thr=thr)
    print("\n=== D. чувствительность к фандингу ===")
    header(args.goal)
    for f in (0.0, 0.0003, 0.001, 0.002):
        go(f"фандинг {f*100:.3f}%/д", funding=f)
    print("\n=== ПО ГОДАМ (базовый размер) ===")
    s = res.get("x1 w0.20 pos10", {}).get("stats", {})
    for y, v in s.get("by_year", {}).items():
        print(f"  {y}: прогонов {v['n']:4d} средний {v['mean']:.3f} "
              f"P(цель)={v['p_goal']:.1f}% в минусе {v['p_loss']:.1f}%")
    out = args.out or "dd_scale.json"
    (BASE / out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {BASE/out}")


if __name__ == "__main__":
    main()
