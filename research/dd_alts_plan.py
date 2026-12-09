#!/usr/bin/env python3
"""План коротких лонгов по альтам: что покупать на горизонте +5 дней.

Офлайн-скрининг по дневным свечам из dd2_data/prices. Не торговый сигнал:
показывает, где на последней доступной дате сработал сетап из бэктеста,
и даёт уровни выхода для фиксации прибыли/ограничения убытка.

Запуск: cd research && ../.venv/bin/python dd_alts_plan.py
"""

from __future__ import annotations

import argparse
import bisect
import json
import statistics
from datetime import date, timedelta
from pathlib import Path

from common import is_junk

BASE = Path(__file__).resolve().parent / "dd2_data"
PRICE_DIR = BASE / "prices"
OUT = BASE / "dd_alts_plan.json"

# Лонг-сетапы с горизонтом до 5 дней (из dd_alts.py).
STRATEGIES = [
    dict(name="dip1 -3% s2/t4 h3", signal="dip1", thr=0.03, stop=0.02, target=0.04, hold=3, cooldown=1),
    dict(name="dip3 -6% s3/t5 h5", signal="dip3", thr=0.06, stop=0.03, target=0.05, hold=5, cooldown=2),
    dict(name="breakout s2/t4 h5", signal="breakout", thr=0.0, stop=0.02, target=0.04, hold=5, cooldown=2),
    dict(name="trend_dip -4% s3/t5 h5", signal="trend_dip", thr=0.04, stop=0.03, target=0.05, hold=5, cooldown=2),
]


def load_assets(min_days: int = 700) -> dict[str, dict]:
    assets = {}
    for f in sorted(PRICE_DIR.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        b = d.get("base", "")
        if not b or is_junk(b):
            continue
        s = d.get("series", {})
        ds = sorted(s)
        if len(ds) < min_days or ds[-1] < "2026-10-01":
            continue
        assets[b] = {
            "dates": [date.fromisoformat(x) for x in ds],
            "close": [float(s[x]["close"]) for x in ds],
            "high": [float(s[x].get("high", s[x]["close"])) for x in ds],
            "low": [float(s[x].get("low", s[x]["close"])) for x in ds],
            "qvol": [float(s[x].get("qvol", 0) or 0) for x in ds],
        }
    return assets


def sma(p, i, n):
    if i < n - 1:
        return None
    return sum(p["close"][i - n + 1:i + 1]) / n


def ret(p, i, n):
    if i < n or p["close"][i - n] <= 0:
        return None
    return p["close"][i] / p["close"][i - n] - 1


def signal_ok(p, i, cfg):
    c = p["close"][i]
    k, thr = cfg["signal"], cfg["thr"]
    if k == "dip1":
        v = ret(p, i, 1); return v is not None and v <= -thr
    if k == "dip3":
        v = ret(p, i, 3); return v is not None and v <= -thr
    if k == "breakout":
        hi20 = max(p["close"][max(0, i - 20):i]) if i >= 20 else None
        return hi20 is not None and c > hi20
    if k == "trend_dip":
        s50, r3 = sma(p, i, 50), ret(p, i, 3)
        return s50 is not None and r3 is not None and c > s50 and r3 <= -thr
    return False


def simulate_long(p, start_i, end_i, cfg, fee):
    in_pos = False
    entry = stop_px = tgt_px = 0.0
    t0 = cool_until = -999
    trades = []
    for i in range(start_i, end_i + 1):
        c, h, l = p["close"][i], p["high"][i], p["low"][i]
        if in_pos:
            price = reason = None
            if l <= stop_px:
                price = stop_px if c >= stop_px else c
                reason = "stop"
            elif h >= tgt_px:
                price, reason = tgt_px, "target"
            elif i - t0 >= cfg["hold"]:
                price, reason = c, "time"
            if price is not None:
                net = (price / entry - 1) - fee * 2
                trades.append({"ret": net, "year": p["dates"][t0].year})
                in_pos = False
                cool_until = i + cfg["cooldown"]
            continue
        if i < cool_until or i >= end_i or not signal_ok(p, i, cfg):
            continue
        entry = c
        stop_px = entry * (1 - cfg["stop"])
        tgt_px = entry * (1 + cfg["target"])
        t0 = i
        in_pos = True
    if in_pos:
        c = p["close"][end_i]
        trades.append({"ret": (c / entry - 1) - fee * 2, "year": p["dates"][t0].year})
    return trades


def summarize(trades):
    n = len(trades)
    if n == 0:
        return None
    rets = [t["ret"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    pos = sum(wins)
    neg = -sum(losses)
    by_year = {}
    for t in trades:
        by_year.setdefault(str(t["year"]), []).append(t["ret"])
    pos_years = sum(1 for yrs in by_year.values() if sum(yrs) > 0)
    eq, peak, maxdd = 1.0, 1.0, 0.0
    for r in rets:
        eq *= (1 + r); peak = max(peak, eq); maxdd = min(maxdd, eq / peak - 1)
    return {
        "trades": n,
        "win": round(100 * len(wins) / n, 1),
        "net_pct": round(sum(rets) * 100, 2),
        "pf": round(pos / neg, 3) if neg > 0 else (9.99 if pos > 0 else 0.0),
        "maxdd_pct": round(maxdd * 100, 2),
        "pos_years": pos_years,
        "years": len(by_year),
    }


def stability(st):
    if not st or st["trades"] < 30:
        return -999.0
    pos_share = st["pos_years"] / max(1, st["years"])
    pf = min(st["pf"], 5.0)
    dd_pen = max(0.0, -st["maxdd_pct"] - 25) / 25
    return st["net_pct"] * (0.4 + 0.6 * pos_share) * (0.5 + 0.1 * pf) - dd_pen * 20


def main():
    ap = argparse.ArgumentParser(description="План лонгов по альтам, +5 дней")
    ap.add_argument("--fee", type=float, default=0.001)
    ap.add_argument("--min-days", type=int, default=700)
    ap.add_argument("--min-qvol", type=float, default=300_000)
    ap.add_argument("--min-trades", type=int, default=30)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--min-score", type=float, default=0.0, help="минимальный score качества")
    ap.add_argument("--as-of", default=None,
                    help="дата среза YYYY-MM-DD (по умолчанию последняя в данных)")
    args = ap.parse_args()

    assets = load_assets(args.min_days)
    end_date = (date.fromisoformat(args.as_of) if args.as_of else
                max((p["dates"][-1] for p in assets.values() if p["dates"]),
                    default=date.today()))
    start_date = end_date - timedelta(days=3 * 365)
    candidates = []

    for base, p in assets.items():
        si = bisect.bisect_left(p["dates"], start_date)
        ei = bisect.bisect_right(p["dates"], end_date) - 1
        if ei - si < 500:
            continue
        vols = [sum(p["qvol"][max(0, i - 29):i + 1]) / min(i + 1, 30)
                for i in range(max(si, 29), ei + 1, 30)]
        med_qvol = statistics.median(vols) if vols else 0
        if med_qvol < args.min_qvol:
            continue

        best = None
        for scfg in STRATEGIES:
            if not signal_ok(p, ei, scfg):
                continue
            trades = simulate_long(p, max(si, 60), ei, scfg, args.fee)
            st = summarize(trades)
            if not st or st["trades"] < args.min_trades:
                continue
            st["score"] = round(stability(st), 3)
            if best is None or st["score"] > best["stats"]["score"]:
                entry = p["close"][ei]
                target = entry * (1 + scfg["target"])
                stop = entry * (1 - scfg["stop"])
                be = entry * (1 + args.fee * 2)  # безубыток после комиссий
                net_at_target = (scfg["target"] - args.fee * 2) * 100
                net_at_stop = (-scfg["stop"] - args.fee * 2) * 100
                hold_until = p["dates"][ei] + timedelta(days=scfg["hold"])
                best = {
                    "signal": scfg["name"],
                    "hold_days": scfg["hold"],
                    "entry": round(entry, 6),
                    "take_profit": round(target, 6),
                    "stop_loss": round(stop, 6),
                    "break_even": round(be, 6),
                    "net_at_target_pct": round(net_at_target, 2),
                    "net_at_stop_pct": round(net_at_stop, 2),
                    "hold_until": hold_until.isoformat(),
                    "stats": st,
                }
        if best and best["stats"]["score"] >= args.min_score:
            candidates.append({
                "base": base,
                "qvol_m": round(med_qvol / 1e6, 2),
                "date": p["dates"][ei].isoformat(),
                **best,
            })

    candidates.sort(key=lambda r: r["stats"]["score"], reverse=True)
    report = {
        "meta": {
            "as_of": end_date.isoformat(),
            "horizon_days": 5,
            "fee_side": args.fee,
            "min_qvol": args.min_qvol,
            "min_trades": args.min_trades,
            "assets_loaded": len(assets),
            "candidates": len(candidates),
            "note": "Сигнал на последней доступной дневной свече. Не торговый сигнал.",
        },
        "candidates": candidates[:args.top],
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Кандидатов: {len(candidates)} из {len(assets)} активов")
    print(f"Сохранено: {OUT}")
    print(f"{'#':>2} {'base':8} {'signal':24} {'entry':>10} {'TP':>10} {'SL':>10} {'BE':>10} {'netTP%':>7} {'win%':>6} {'PF':>5} {'yrs+':>4}")
    for i, r in enumerate(candidates[:args.top], 1):
        st = r["stats"]
        print(f"{i:2} {r['base']:8} {r['signal'][:24]:24} {r['entry']:10.4g} {r['take_profit']:10.4g} {r['stop_loss']:10.4g} {r['break_even']:10.4g} {r['net_at_target_pct']:7.2f} {st['win']:6.1f} {st['pf']:5.2f} {st['pos_years']}/{st['years']}")


if __name__ == "__main__":
    main()
