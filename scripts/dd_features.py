#!/usr/bin/env python3
"""dd_features.py — условный анализ по признакам на входе."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import defaultdict
from datetime import date

from dd_common import BASE, Market, add_common_args, is_junk


def bucket(name: str, v: float) -> str:
    """Корзина признака."""
    tables = {
        "age": [(30, "<30д"), (90, "30-90д"), (365, "90-365д"), (10**9, ">365д")],
        "dd365": [(-0.7, "<-70%"), (-0.5, "-70..-50%"), (-0.3, "-50..-30%"),
                  (-0.1, "-30..-10%"), (10, ">-10%")],
        "vol30": [(0.03, "<3%"), (0.05, "3-5%"), (0.08, "5-8%"), (10, ">8%")],
        "qvol30": [(1e5, "<0.1млн"), (1e6, "0.1-1млн"), (1e7, "1-10млн"), (1e12, ">10млн")],
        "btc200": [(-0.15, "<-15%"), (0.0, "-15..0%"), (0.15, "0..+15%"), (10, ">+15%")],
    }
    default = [(-0.3, "<-30%"), (-0.1, "-30..-10%"), (0.1, "-10..+10%"),
               (0.5, "+10..+50%"), (10, ">+50%")]
    for lim, lab in tables.get(name, default):
        if v < lim:
            return lab
    return "n/a"


def main() -> None:
    """Отчёт по признакам."""
    ap = argparse.ArgumentParser(description="Признаки по корзинам")
    add_common_args(ap)
    ap.add_argument("--min-age", type=int, default=0)
    args = ap.parse_args()
    mkt = Market(args.top, args.min_qvol, min_len=60)
    rows = []
    with (BASE / "dd_windows.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if is_junk(r["base"]) or r["base"] not in mkt.a:
                continue
            r["multiple"] = float(r["multiple"])
            r["max_dd"] = float(r["max_dd"])
            rows.append(r)
    buckets = defaultdict(lambda: defaultdict(list))
    kept = 0
    for r in rows:
        p = mkt.a[r["base"]]
        d = date.fromisoformat(r["start"])
        i = mkt.idx(r["base"], d)
        if i < 30:
            continue
        age = (p["dates"][i] - p["dates"][0]).days
        if age < args.min_age:
            continue
        feats = {"age": age, "dd365": p["dd365"][i], "vol30": p["vol30"][i] or 0,
                 "qvol30": p["qvol30"][i] or 0, "ret5": p["ret5"][i] or 0,
                 "ret10": p["ret10"][i] or 0, "btc200": mkt.btc200.get(d, 0.0)}
        kept += 1
        for k, v in feats.items():
            buckets[k][bucket(k, v)].append(r)
    print(f"Окон с признаками: {kept}")
    rep = {"goal": args.goal}
    for name in ("age", "dd365", "vol30", "qvol30", "ret5", "ret10", "btc200"):
        print(f"\n=== {name} ===")
        print(f"{'корзина':14s} {'окон':>7s} {'P(цель)':>8s} {'пробой30':>9s} {'медДД':>8s}")
        rep[name] = {}
        for lab, sub in sorted(buckets[name].items(), key=lambda x: -len(x[1])):
            if len(sub) < 200:
                continue
            n = len(sub)
            s = {"n": n,
                 "p_goal": round(100 * sum(1 for r in sub if r["multiple"] >= args.goal) / n, 2),
                 "breach": round(100 * sum(1 for r in sub if r["max_dd"] <= -0.30) / n, 2),
                 "med_dd": round(100 * statistics.median([r["max_dd"] for r in sub]), 1)}
            rep[name][lab] = s
            print(f"{lab:14s} {n:7d} {s['p_goal']:7.2f}% {s['breach']:8.2f}% {s['med_dd']:7.1f}%")
    (BASE / "dd_features.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {BASE/'dd_features.json'}")


if __name__ == "__main__":
    main()
