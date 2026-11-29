#!/usr/bin/env python3
"""dd_combo.py — композитные фильтры, неперекрывающиеся окна, по годам."""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import defaultdict
from datetime import date

from dd_common import BASE, Market, add_common_args, is_junk


def non_overlap(rows: list[dict], window: int) -> list[dict]:
    """Неперекрывающиеся окна по каждому активу."""
    out, last = [], {}
    for r in sorted(rows, key=lambda x: (x["base"], x["start"])):
        d = date.fromisoformat(r["start"])
        prev = last.get(r["base"])
        if prev is None or (d - prev).days >= window:
            out.append(r)
            last[r["base"]] = d
    return out


def stat(rows, goal):
    """Агрегаты."""
    if not rows:
        return {}
    n = len(rows)
    return {"n": n, "assets": len({r["base"] for r in rows}),
            "dates": len({r["start"] for r in rows}),
            "months": len({r["start"][:7] for r in rows}),
            "p_goal": round(100 * sum(1 for r in rows if r["multiple"] >= goal) / n, 2),
            "breach": round(100 * sum(1 for r in rows if r["max_dd"] <= -0.30) / n, 2),
            "med": round(100 * statistics.median([r["max_dd"] for r in rows]), 1)}


def main() -> None:
    """Отчёт."""
    ap = argparse.ArgumentParser(description="Фильтры и робастность")
    add_common_args(ap)
    args = ap.parse_args()
    window = args.window or args.horizon
    mkt = Market(args.top, args.min_qvol, min_len=60)
    rows = []
    with (BASE / "dd_windows.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if is_junk(r["base"]) or r["base"] not in mkt.a:
                continue
            r["multiple"] = float(r["multiple"])
            r["max_dd"] = float(r["max_dd"])
            rows.append(r)
    enriched = []
    for r in rows:
        p = mkt.a[r["base"]]
        i = mkt.idx(r["base"], date.fromisoformat(r["start"]))
        if i < 30:
            continue
        r["f"] = {"vol30": p["vol30"][i] or 0, "qvol30": p["qvol30"][i] or 0,
                  "ret5": p["ret5"][i] or 0, "ret10": p["ret10"][i] or 0,
                  "btc200": mkt.btc200.get(date.fromisoformat(r["start"]))}
        enriched.append(r)
    filters = {
        "F0 база": lambda f: True,
        "F1 BTC -15..0%": lambda f: f["btc200"] is not None and -0.15 <= f["btc200"] <= 0,
        "F2 vol<3%": lambda f: f["vol30"] < 0.03,
        "F3 F1+vol<5%": lambda f: f["btc200"] is not None and -0.15 <= f["btc200"] <= 0 and f["vol30"] < 0.05,
        "F4 F1+vol<3%": lambda f: f["btc200"] is not None and -0.15 <= f["btc200"] <= 0 and f["vol30"] < 0.03,
        "F7 BTC>+15% анти": lambda f: f["btc200"] is not None and f["btc200"] > 0.15,
        "F8 vol<3%+ликвид": lambda f: f["vol30"] < 0.03 and f["qvol30"] >= 1e6,
    }
    print(f"Окон {len(enriched)} | цель {args.goal:g}x")
    print(f"{'фильтр':22s} {'окон':>7s} {'P(цель)':>8s} {'пробой':>8s} {'медДД':>7s}")
    rep = {}
    for nm, fn in filters.items():
        sub = [r for r in enriched if fn(r["f"])]
        s = stat(sub, args.goal)
        if not s:
            continue
        rep[nm] = {"all": s}
        print(f"{nm:22s} {s['n']:7d} {s['p_goal']:7.2f}% {s['breach']:7.2f}% {s['med']:6.1f}%")
        no = stat(non_overlap(sub, window), args.goal)
        if no:
            rep[nm]["non_overlap"] = no
            print(f"{'  └ неперекрыв.':22s} {no['n']:7d} {no['p_goal']:7.2f}% "
                  f"{no['breach']:7.2f}% {no['med']:6.1f}%  (дат {no['dates']}, мес {no['months']})")
        years = defaultdict(list)
        for r in sub:
            years[r["start"][:4]].append(r)
        rep[nm]["by_year"] = {}
        for y in sorted(years):
            sy = stat(years[y], args.goal)
            rep[nm]["by_year"][y] = sy
            print(f"{'    '+y:22s} {sy['n']:7d} {sy['p_goal']:7.2f}% {sy['breach']:7.2f}%")
    (BASE / "dd_combo.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {BASE/'dd_combo.json'}")


if __name__ == "__main__":
    main()
