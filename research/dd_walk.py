#!/usr/bin/env python3
"""dd_walk.py — walk-forward, плацебо и карта чувствительности. Версия 1.0.

Три проверки, отделяющие закономерность от подгонки:
  wf      — подбор параметров на train, оценка на отложенном test (с purge);
  placebo — абляция: сигнал / гейт / сторона. Что именно даёт край;
  surface — карта чувствительности вокруг оптимума: плато или пик.

Импортирует Market/simulate из dd_path.py и pct из dd_scale.py.
"""

from __future__ import annotations

import argparse
import bisect
import json
import random
import statistics
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from dd_path_v2 import Market, simulate, BASE
from dd_scale import pct


def start_bounds(mkt: Market, window: int) -> tuple[date, date]:
    """Допустимый диапазон дат старта окна (прогрев + место под окно)."""
    cal = mkt.cal
    lo = cal[250]
    hi = cal[len(cal) - window - 1]
    return lo, hi


def run_range(mkt: Market, cfg: dict, runs: int, seed: int,
              lo_d: date, hi_d: date) -> dict:
    """Прогон со стартами строго в [lo_d, hi_d]."""
    cal = mkt.cal
    blo, bhi = start_bounds(mkt, cfg["window"])
    lo_d = max(lo_d, blo)
    hi_d = min(hi_d, bhi)
    if hi_d <= lo_d:
        return {}
    i0 = bisect.bisect_left(cal, lo_d)
    i1 = bisect.bisect_right(cal, hi_d) - 1
    if i1 <= i0:
        return {}
    rng = random.Random(seed)
    mult, dds, years, starts = [], [], defaultdict(list), set()
    tr = ret = pos = neg = 0
    cost = expo = 0.0
    for _ in range(runs):
        i = rng.randint(i0, i1)
        s = cal[i]
        r = simulate(mkt, s, cfg, rng)
        if not r:
            continue
        starts.add(s)
        mult.append(r["multiple"])
        dds.append(r["maxdd"])
        years[s.year].append(r["multiple"])
        tr += r["trades"]
        ret += r["sum_ret"]
        pos += r["sum_pos"]
        neg += r["sum_neg"]
        cost += r["cost_drag"]
        expo += r["exposure"]
    if not mult:
        return {}
    n = len(mult)
    span_days = (hi_d - lo_d).days + 1
    return {
        "runs": n, "dates": len(starts),
        "span_days": span_days,
        "indep_windows": round(span_days / cfg["window"], 2),
        "mean": round(statistics.mean(mult), 3),
        "median": round(statistics.median(mult), 3),
        "p_loss": round(100 * sum(1 for x in mult if x < 1) / n, 1),
        "p_dd20": round(100 * sum(1 for x in dds if x <= -0.20) / n, 1),
        "p_dd30": round(100 * sum(1 for x in dds if x <= -0.30) / n, 1),
        "dd50": round(100 * pct(dds, 0.50), 1),
        "dd90": round(100 * pct(dds, 0.10), 1),
        "dd_worst": round(100 * min(dds), 1),
        "e_trade": round(100 * ret / tr, 3) if tr else 0.0,
        "pf": round(pos / neg, 3) if neg > 0 else 0.0,
        "trades": round(tr / n, 1),
        "expo": round(expo / n, 1),
        "cost": round(cost / n, 2),
        "by_year": {y: {"n": len(v), "mean": round(statistics.mean(v), 3)}
                    for y, v in sorted(years.items())},
    }


GRID = []
for thr in (0.10, 0.15, 0.20):
    for stop in (0.10, 0.12, 0.20):
        for tgt in (0.20, 0.40):
            for hold in (10, 15):
                GRID.append(dict(hot_thr=thr, stop=stop, target=tgt, hold=hold))


def base_cfg(args, **kw) -> dict:
    """Базовая конфигурация шорта слабости при перегретом BTC."""
    c = dict(window=args.window, fee=args.fee, funding=args.funding,
             side="short", signal="breakdown", gate="hot", hot_thr=0.15,
             stop=0.12, target=0.40, hold=15, trail=None, cooldown=3,
             weight=0.20, maxpos=10, lev=1.0, gov=True)
    c.update(kw)
    return c


def pick_best(scored: list[tuple]) -> tuple:
    """Выбор на train: максимум mean при P(DD>30%)<=10% и >=5 сделках."""
    ok = [(s["mean"], nm, cfg, s) for nm, cfg, s in scored
          if s and s["p_dd30"] <= 10.0 and s["trades"] >= 5]
    if ok:
        return max(ok, key=lambda x: x[0])
    fallback = [(s["mean"] - s["p_dd30"] / 100, nm, cfg, s)
                for nm, cfg, s in scored if s]
    return max(fallback, key=lambda x: x[0]) if fallback else (0, "", {}, {})


def hdr() -> None:
    """Шапка."""
    print(f"{'конфиг':30s} {'runs':>5s} {'дат':>4s} {'незав':>6s} {'mean':>6s} "
          f"{'med':>6s} {'loss%':>6s} {'DD30':>5s} {'DD90':>6s} {'worst':>7s} "
          f"{'E/tr':>6s} {'PF':>5s} {'tr':>5s}")


def row(nm: str, s: dict) -> None:
    """Строка."""
    if not s:
        print(f"{nm:30s} нет данных")
        return
    print(f"{nm:30s} {s['runs']:5d} {s['dates']:4d} {s['indep_windows']:6.2f} "
          f"{s['mean']:6.3f} {s['median']:6.3f} {s['p_loss']:6.1f} {s['p_dd30']:5.1f} "
          f"{s['dd90']:6.1f} {s['dd_worst']:7.1f} {s['e_trade']:6.2f} {s['pf']:5.2f} {s['trades']:5.1f}")


def cmd_wf(mkt: Market, args) -> dict:
    """Walk-forward с purge: train не пересекается с test по времени."""
    blo, bhi = start_bounds(mkt, args.window)
    print(f"Доступные старты: {blo} .. {bhi}")
    purge = timedelta(days=args.window)
    folds = [
        ("F1 test=2025H2", date(2025, 7, 1), date(2025, 12, 31)),
        ("F2 test=2026", date(2026, 1, 1), bhi),
        ("F3 test=2025H2+2026", date(2025, 6, 1), bhi),
    ]
    out = {}
    for name, tlo, thi in folds:
        train_hi = tlo - purge
        print(f"\n=== {name} ===")
        print(f"train старты: {blo} .. {train_hi} | test старты: {tlo} .. {thi}")
        if train_hi <= blo:
            print("  train слишком короткий, пропуск")
            continue
        scored = []
        for g in GRID:
            cfg = base_cfg(args, **g)
            s = run_range(mkt, cfg, args.runs, args.seed, blo, train_hi)
            nm = f"thr{g['hot_thr']:.2f} s{g['stop']:.2f} t{g['target']:.2f} h{g['hold']}"
            scored.append((nm, cfg, s))
        best_mean, best_nm, best_cfg, best_train = pick_best(scored)
        print(f"  выбрано на train: {best_nm}")
        hdr()
        row("TRAIN (выбранный)", best_train)
        test = run_range(mkt, best_cfg, args.runs * 2, args.seed + 7, tlo, thi)
        row("TEST (отложенный)", test)
        if best_train and test:
            deg = test["mean"] - best_train["mean"]
            print(f"  деградация mean: {deg:+.3f} | "
                  f"test {'ПЛЮС' if test['mean'] > 1 else 'МИНУС'} | "
                  f"независимых окон в test ≈ {test['indep_windows']}")
        top3 = sorted([(s["mean"], nm) for nm, c, s in scored if s], reverse=True)[:3]
        print("  топ-3 на train: " + ", ".join(f"{nm}={m:.3f}" for m, nm in top3))
        out[name] = {"chosen": best_nm, "cfg": best_cfg,
                     "train": best_train, "test": test}
    return out


def cmd_placebo(mkt: Market, args) -> dict:
    """Абляция: что именно даёт край — сигнал, гейт или сторона."""
    blo, bhi = start_bounds(mkt, args.window)
    variants = [
        ("БАЗА breakdown+hot", {}),
        ("сигнал=random (только гейт)", dict(signal="random", p_entry=0.03)),
        ("гейт=none (только сигнал)", dict(gate="none")),
        ("сторона=long (не та сторона)", dict(side="long")),
        ("гейт=risk_off (не тот режим)", dict(gate="risk_off")),
        ("сигнал=pump5 (шорт силы)", dict(signal="pump5", thr=0.15)),
        ("гейт=hot порог 0.05", dict(hot_thr=0.05)),
        ("без стопа (стоп 0.99)", dict(stop=0.99)),
    ]
    print("\n=== ПЛАЦЕБО / АБЛЯЦИЯ (весь период) ===")
    hdr()
    out = {}
    for nm, kw in variants:
        cfg = base_cfg(args, **kw)
        s = run_range(mkt, cfg, args.runs * 2, args.seed, blo, bhi)
        row(nm, s)
        out[nm] = {"cfg": cfg, "stats": s}
    return out


def cmd_surface(mkt: Market, args) -> dict:
    """Карта чувствительности: плато или узкий пик."""
    blo, bhi = start_bounds(mkt, args.window)
    out = {}
    sweeps = [
        ("стоп", "stop", (0.08, 0.10, 0.12, 0.15, 0.20)),
        ("цель", "target", (0.15, 0.20, 0.30, 0.40, 0.50)),
        ("удержание", "hold", (5, 10, 15, 20, 30)),
        ("порог hot", "hot_thr", (0.10, 0.12, 0.15, 0.18, 0.20)),
        ("вес", "weight", (0.10, 0.15, 0.20, 0.25)),
    ]
    for label, key, vals in sweeps:
        print(f"\n=== ЧУВСТВИТЕЛЬНОСТЬ: {label} ===")
        hdr()
        for v in vals:
            cfg = base_cfg(args, **{key: v})
            s = run_range(mkt, cfg, args.runs, args.seed, blo, bhi)
            row(f"{label}={v}", s)
            out[f"{key}={v}"] = {"cfg": cfg, "stats": s}
    return out


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Walk-forward, плацебо, чувствительность")
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--min-qvol", type=float, default=1e6)
    ap.add_argument("--window", type=int, default=150)
    ap.add_argument("--fee", type=float, default=0.001)
    ap.add_argument("--funding", type=float, default=0.0003)
    ap.add_argument("--runs", type=int, default=120)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--only", choices=["wf", "placebo", "surface"], default=None)
    ap.add_argument("--out", default="dd_walk.json")
    args = ap.parse_args()

    mkt = Market(args.top, args.min_qvol)
    print(f"Активов {len(mkt.a)} | календарь {mkt.cal[0]} .. {mkt.cal[-1]}")
    print(f"комиссия {args.fee*100:.2f}%/сторону | фандинг {args.funding*100:.3f}%/день | "
          f"прогонов на конфиг {args.runs}")
    print("ВНИМАНИЕ: 'незав' = длина периода / 150 дней. Это оценка числа\n"
          "независимых наблюдений; при значении < 3 доверять цифрам нельзя.\n")

    res = {}
    if args.only in (None, "wf"):
        res["walk_forward"] = cmd_wf(mkt, args)
    if args.only in (None, "placebo"):
        res["placebo"] = cmd_placebo(mkt, args)
    if args.only in (None, "surface"):
        res["surface"] = cmd_surface(mkt, args)

    (BASE / args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    print(f"\nСохранено: {BASE/args.out}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")