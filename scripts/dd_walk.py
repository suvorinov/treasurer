#!/usr/bin/env python3
"""dd_walk.py — walk-forward с очисткой, плацебо, карта чувствительности."""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta

from dd_common import (BASE, Market, VALIDATED, add_common_args, header,
                       resolve, row, run_range)

GRID = [dict(hot_thr=t, stop=s, target=g, hold=h)
        for t in (0.10, 0.15, 0.20)
        for s in (0.10, 0.12, 0.20)
        for g in (0.20, 0.40)
        for h in (10, 15)]


def pick_best(scored, goal):
    """Выбор на train: максимум среднего при пробое 30% не более 10%."""
    ok = [(s["mean"], nm, cfg, s) for nm, cfg, s in scored
          if s and s["p_dd30"] <= 10.0 and s["trades"] >= 5]
    if ok:
        return max(ok, key=lambda x: x[0])
    fb = [(s["mean"] - s["p_dd30"] / 100, nm, cfg, s) for nm, cfg, s in scored if s]
    return max(fb, key=lambda x: x[0]) if fb else (0, "", {}, {})


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Walk-forward и проверки")
    add_common_args(ap)
    ap.add_argument("--only", choices=["wf", "placebo", "surface"], default=None)
    args = ap.parse_args()
    mkt = Market(args.top, args.min_qvol)
    base = dict(resolve(args), **VALIDATED)
    window = base["window"]
    blo, bhi = mkt.bounds(window)
    print(f"Старты: {blo} .. {bhi} | цель {args.goal:g}x | окно {window}д")
    print("ВНИМАНИЕ: 'незав' < 3 означает недостаточность данных для доверия.\n")
    res = {}

    if args.only in (None, "wf"):
        print("=== WALK-FORWARD ===")
        res["walk_forward"] = {}
        mid = blo + (bhi - blo) // 2
        folds = [("F1", mid, mid + timedelta(days=window)),
                 ("F2", mid + timedelta(days=window), bhi),
                 ("F3", blo + (bhi - blo) * 2 // 3, bhi)]
        for nm, tlo, thi in folds:
            train_hi = tlo - timedelta(days=window)
            if train_hi <= blo or thi <= tlo:
                print(f"{nm}: недостаточно данных, пропуск")
                continue
            print(f"\n{nm}: train {blo}..{train_hi} | test {tlo}..{thi}")
            scored = []
            for g in GRID:
                cfg = dict(base, **g)
                s = run_range(mkt, cfg, max(60, args.runs // 2), args.seed,
                              blo, train_hi, goal=args.goal)
                scored.append((f"thr{g['hot_thr']:.2f} s{g['stop']:.2f} "
                               f"t{g['target']:.2f} h{g['hold']}", cfg, s))
            _, bnm, bcfg, btr = pick_best(scored, args.goal)
            print(f"  выбрано: {bnm}")
            header(args.goal)
            row("TRAIN", btr)
            te = run_range(mkt, bcfg, args.runs, args.seed + 7, tlo, thi, goal=args.goal)
            row("TEST", te)
            if btr and te:
                print(f"  деградация {te['mean']-btr['mean']:+.3f} | "
                      f"независимых окон в test ≈ {te['indep_windows']}")
            res["walk_forward"][nm] = {"chosen": bnm, "cfg": bcfg, "train": btr, "test": te}

    if args.only in (None, "placebo"):
        print("\n=== ПЛАЦЕБО / АБЛЯЦИЯ ===")
        header(args.goal)
        res["placebo"] = {}
        variants = [
            ("БАЗА", {}),
            ("сигнал=random", dict(signal="random", p_entry=0.03)),
            ("гейт=none", dict(gate="none")),
            ("сторона=long", dict(side="long")),
            ("гейт=risk_off", dict(gate="risk_off")),
            ("сигнал=pump5", dict(signal="pump5", thr=0.15)),
            ("порог hot 0.05", dict(hot_thr=0.05)),
            ("без стопа", dict(stop=0.99)),
        ]
        for nm, kw in variants:
            cfg = dict(base, **kw)
            s = run_range(mkt, cfg, args.runs, args.seed, goal=args.goal)
            row(nm, s)
            res["placebo"][nm] = {"cfg": cfg, "stats": s}

    if args.only in (None, "surface"):
        res["surface"] = {}
        for label, key, vals in (("стоп", "stop", (0.08, 0.10, 0.12, 0.15, 0.20)),
                                 ("цель", "target", (0.15, 0.20, 0.30, 0.40, 0.50)),
                                 ("удержание", "hold", (5, 10, 15, 20, 30)),
                                 ("порог hot", "hot_thr", (0.10, 0.12, 0.15, 0.18, 0.20)),
                                 ("вес", "weight", (0.10, 0.15, 0.20, 0.25))):
            print(f"\n=== ЧУВСТВИТЕЛЬНОСТЬ: {label} ===")
            header(args.goal)
            for v in vals:
                cfg = dict(base, **{key: v})
                s = run_range(mkt, cfg, args.runs, args.seed, goal=args.goal)
                row(f"{label}={v}", s)
                res["surface"][f"{key}={v}"] = {"cfg": cfg, "stats": s}

    out = args.out or "dd_walk.json"
    (BASE / out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {BASE/out}")


if __name__ == "__main__":
    main()
