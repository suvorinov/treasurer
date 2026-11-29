#!/usr/bin/env python3
"""dd_report.py — отчёт по окнам: условные вероятности, каскады, победители."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import defaultdict

from dd_common import BASE, add_common_args, is_junk, money


def block(rows, goal):
    """Агрегаты по подвыборке."""
    if not rows:
        return {}
    ms = [r["multiple"] for r in rows]
    dds = [r["max_dd"] for r in rows]
    n = len(rows)
    return {"windows": n,
            "mean": round(statistics.mean(ms), 4),
            "median": round(statistics.median(ms), 4),
            "p_goal": round(100 * sum(1 for x in ms if x >= goal) / n, 2),
            "p_loss": round(100 * sum(1 for x in ms if x < 1) / n, 2),
            "breach_pct": round(100 * sum(1 for x in dds if x <= -0.30) / n, 2),
            "median_dd": round(statistics.median(dds), 4)}


def main() -> None:
    """Отчёт."""
    ap = argparse.ArgumentParser(description="Отчёт по окнам")
    add_common_args(ap)
    args = ap.parse_args()
    f = BASE / "dd_windows.csv"
    if not f.exists():
        print("Нет dd_windows.csv — сначала dd_scan2.py scan")
        return
    rows = []
    with f.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh, delimiter=";"):
            if is_junk(r["base"]):
                continue
            r["multiple"] = float(r["multiple"])
            r["max_dd"] = float(r["max_dd"])
            rows.append(r)
    if not rows:
        print("Пусто.")
        return
    rep = {"goal": args.goal, "amount": args.amount}
    print("=" * 70)
    print(f"Окон {len(rows)} | активов {len({r['base'] for r in rows})} | цель {args.goal:g}x")
    print(f"Сумма {money(args.amount)} ₽ → цель {money(args.amount * args.goal)} ₽")
    for k, lab in (("all", "Все"), ("risk_on", "BTC>200DMA"), ("risk_off", "BTC<200DMA")):
        sub = rows if k == "all" else [r for r in rows if r["regime"] == k]
        a = block(sub, args.goal)
        rep[k] = a
        if a:
            print(f"\n{lab}: окон {a['windows']}")
            print(f"  средний {a['mean']:.3f} медиана {a['median']:.3f} "
                  f"P(цель)={a['p_goal']:.2f}% в минусе {a['p_loss']:.1f}%")
            print(f"  пробой 30%: {a['breach_pct']:.2f}% медианная просадка {a['median_dd']*100:.1f}%")
    print("\n=== УСЛОВНЫЕ ВЕРОЯТНОСТИ (просадка у победителей) ===")
    rep["conditional"] = {}
    for thr in (args.goal, 3.0, 5.0):
        w = [r for r in rows if r["multiple"] >= thr]
        if not w:
            continue
        br = [r for r in w if r["max_dd"] <= -0.30]
        c = {"winners": len(w), "breached_pct": round(100 * len(br) / len(w), 2),
             "median_dd": round(statistics.median([r["max_dd"] for r in w]), 4)}
        rep["conditional"][f"ge_{thr:g}x"] = c
        print(f"Окон ≥{thr:g}x: {c['winners']} | падали на 30%+: {c['breached_pct']:.1f}% "
              f"| медианная просадка {c['median_dd']*100:.1f}%")
    print("\n=== КАСКАДЫ ===")
    by = defaultdict(list)
    for r in rows:
        by[r["start"]].append(r)
    casc = [(d, round(100 * sum(1 for r in v if r["max_dd"] <= -0.30) / len(v), 1), len(v))
            for d, v in by.items() if len(v) >= 20]
    casc.sort(key=lambda x: -x[1])
    if casc:
        print(f"Медианная доля пробивших: {statistics.median([c[1] for c in casc]):.1f}%")
        for d, s, n in casc[:6]:
            print(f"  {d}  {s:5.1f}%  ({n} активов)")
    rep["cascade"] = {"median_share": statistics.median([c[1] for c in casc]) if casc else 0,
                      "worst": casc[:6]}
    print("\n=== КОНЦЕНТРАЦИЯ ПОБЕДИТЕЛЕЙ ===")
    best = defaultdict(float)
    for r in rows:
        best[r["base"]] = max(best[r["base"]], r["multiple"])
    ng = sum(1 for v in best.values() if v >= args.goal)
    print(f"Активов {len(best)} | хотя бы одно окно ≥{args.goal:g}x: {ng} "
          f"({100*ng/len(best):.1f}%)")
    top = sorted(best.items(), key=lambda x: -x[1])[:12]
    for b, m in top:
        print(f"  {b:12s} {m:.2f}x")
    rep["winners"] = {"assets": len(best), "ge_goal": ng, "top12": top}
    (BASE / "dd_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {BASE/'dd_report.json'}")


if __name__ == "__main__":
    main()
