#!/usr/bin/env python3
"""dd_path.py — симулятор стратегии: пресеты и сетка. Версия 3.0."""

from __future__ import annotations

import argparse
import json

from dd_common import (BASE, Market, VALIDATED, add_common_args, header,
                       resolve, row, run_range)

PRESETS = {
    "L0 buy&hold": dict(side="long", signal="random", p_entry=1.0, gate="none",
                        weight=0.98, maxpos=1, stop=0.99, target=None, trail=None,
                        hold=10000, cooldown=0, lev=1.0, gov=False),
    "L1 dip5": dict(side="long", signal="dip5", thr=0.15, gate="none",
                    weight=0.20, maxpos=5, stop=0.12, target=0.20, hold=3,
                    cooldown=3, lev=1.0, gov=True),
    "S1 pump5": dict(side="short", signal="pump5", thr=0.15, gate="none",
                     weight=0.20, maxpos=5, stop=0.12, target=0.20, hold=5,
                     cooldown=3, lev=1.0, gov=True),
    "S2 pump5+HOT": dict(side="short", signal="pump5", thr=0.15, gate="hot",
                         weight=0.20, maxpos=5, stop=0.12, target=0.20, hold=5,
                         cooldown=3, lev=1.0, gov=True),
    "S3 breakdown+HOT": dict(VALIDATED),
    "S4 breakdown+HOT x2": dict(VALIDATED, lev=2.0, weight=0.10),
    "S5 breakdown без стопа": dict(VALIDATED, stop=0.99),
    "S6 breakdown гейт none": dict(VALIDATED, gate="none"),
    "S7 breakdown сторона long": dict(VALIDATED, side="long"),
}


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Симулятор стратегии")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("sim", "grid"):
        p = sub.add_parser(name)
        add_common_args(p)
        p.add_argument("--no-governor", action="store_true")
        if name == "sim":
            p.add_argument("--preset", default="S3 breakdown+HOT")
            for k, t in (("weight", float), ("maxpos", int), ("stop", float),
                         ("target", float), ("trail", float), ("hold", int),
                         ("lev", float), ("thr", float), ("hot-thr", float)):
                p.add_argument(f"--{k}", type=t, default=None)
            p.add_argument("--side", choices=["long", "short"], default=None)
            p.add_argument("--signal", default=None)
            p.add_argument("--gate", default=None)
    args = ap.parse_args()
    mkt = Market(args.top, args.min_qvol)
    base = resolve(args)
    base["gov"] = not args.no_governor
    print(f"Активов {len(mkt.a)} | окно {base['window']}д | цель {args.goal:g}x | "
          f"сумма {args.amount:,.0f} ₽".replace(",", " "))
    print(f"governor {'ВЫКЛ' if args.no_governor else 'вкл'} | "
          f"комиссия {args.fee*100:.2f}%/сторону | фандинг {args.funding*100:.3f}%/день")
    print("Покрытие режимов:", mkt.gate_coverage())
    res = {}
    if args.cmd == "sim":
        cfg = dict(base, **PRESETS[args.preset])
        for k in ("weight", "maxpos", "stop", "target", "trail", "hold", "lev",
                  "thr", "side", "signal", "gate"):
            v = getattr(args, k, None)
            if v is not None:
                cfg[k] = v
        if getattr(args, "hot_thr", None) is not None:
            cfg["hot_thr"] = args.hot_thr
        header(args.goal)
        s = run_range(mkt, cfg, args.runs, args.seed, goal=args.goal)
        row(args.preset, s)
        res[args.preset] = {"cfg": cfg, "stats": s}
    else:
        header(args.goal)
        for nm, pr in PRESETS.items():
            cfg = dict(base, **pr)
            s = run_range(mkt, cfg, args.runs, args.seed, goal=args.goal)
            row(nm, s)
            res[nm] = {"cfg": cfg, "stats": s}
        print("\n--- сетка: сигнал/гейт × стоп × цель × удержание ---")
        header(args.goal)
        variants = [
            ("L dip5", dict(side="long", signal="dip5", thr=0.15, gate="none")),
            ("S pump5", dict(side="short", signal="pump5", thr=0.15, gate="none")),
            ("S pump5 HOT", dict(side="short", signal="pump5", thr=0.15, gate="hot")),
            ("S breakdown HOT", dict(side="short", signal="breakdown", gate="hot")),
        ]
        for lab, v in variants:
            for stop in (0.12, 0.20):
                for tgt in (0.20, 0.40):
                    for hold in (5, 15):
                        cfg = dict(base, weight=0.20, maxpos=5, trail=None,
                                   cooldown=3, lev=1.0, stop=stop, target=tgt,
                                   hold=hold, **v)
                        s = run_range(mkt, cfg, max(40, args.runs // 3), args.seed, goal=args.goal)
                        nm = f"{lab} s{stop:.2f} t{tgt:.2f} h{hold}"
                        row(nm, s)
                        res[nm] = {"cfg": cfg, "stats": s}
    out = args.out or ("dd_path_grid.json" if args.cmd == "grid" else "dd_path_sim.json")
    (BASE / out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {BASE/out}")


if __name__ == "__main__":
    main()
