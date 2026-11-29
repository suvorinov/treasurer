#!/usr/bin/env python3
"""Скрининг альтов для коротких сделок (1-5 дней) на 3-летней истории.

Не торговый сигнал: офлайн-бэктест по дневным свечам ccxt. Считает для каждого
альта простые лонг/шорт сетапы, ранжирует по чистому результату после комиссий
и устойчивости по годам. Результат — dd2_data/dd_alts.json для страницы /crypto.

Запуск: cd research && ../.venv/bin/python dd_alts.py
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import statistics
from datetime import date
from pathlib import Path

from common import is_junk

BASE = Path(__file__).resolve().parent / "dd2_data"
PRICE_DIR = BASE / "prices"
OUT = BASE / "dd_alts.json"


def load_assets(min_days: int = 700) -> dict[str, dict]:
    """Загружает дневные ряды альтов (без BTC/ETH как «базы рынка» в отчёте)."""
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
        dates = [date.fromisoformat(x) for x in ds]
        close = [float(s[x]["close"]) for x in ds]
        high = [float(s[x].get("high", s[x]["close"])) for x in ds]
        low = [float(s[x].get("low", s[x]["close"])) for x in ds]
        qvol = [float(s[x].get("qvol", 0) or 0) for x in ds]
        assets[b] = {"dates": dates, "close": close, "high": high,
                     "low": low, "qvol": qvol}
    return assets


def idx_at(p: dict, d: date) -> int:
    i = bisect.bisect_right(p["dates"], d) - 1
    return i if i >= 0 and p["dates"][i] == d else -1


def qvol30(p: dict, i: int) -> float:
    if i < 29:
        return 0.0
    return sum(p["qvol"][i - 29:i + 1]) / 30


def sma(p: dict, i: int, n: int) -> float | None:
    if i < n - 1:
        return None
    return sum(p["close"][i - n + 1:i + 1]) / n


def ret(p: dict, i: int, n: int) -> float | None:
    if i < n or p["close"][i - n] <= 0:
        return None
    return p["close"][i] / p["close"][i - n] - 1


def simulate_asset(p: dict, start_i: int, end_i: int, cfg: dict) -> dict:
    """Детерминированный проход по одному активу, одна позиция за раз."""
    side = 1 if cfg["side"] == "long" else -1
    fee = cfg["fee"]
    stop = cfg["stop"]
    target = cfg["target"]
    hold = cfg["hold"]
    cooldown = cfg["cooldown"]
    thr = cfg["thr"]
    signal = cfg["signal"]

    in_pos = False
    entry = ext = stop_px = tgt_px = 0.0
    t0 = cool_until = -999
    trades = []

    for i in range(start_i, end_i + 1):
        c, h, l = p["close"][i], p["high"][i], p["low"][i]
        if in_pos:
            dr = side
            if dr > 0:
                ext = max(ext, h)
                hit_stop = l <= stop_px
                hit_tgt = h >= tgt_px
            else:
                ext = min(ext, l)
                hit_stop = h >= stop_px
                hit_tgt = l <= tgt_px
            price = reason = None
            if hit_stop:
                # консервативно: стоп исполняется по стопу, если close внутри
                if dr > 0:
                    price = stop_px if c >= stop_px else c
                else:
                    price = stop_px if c <= stop_px else c
                reason = "stop"
            elif hit_tgt:
                price, reason = tgt_px, "target"
            elif i - t0 >= hold:
                price, reason = c, "time"
            if price is not None:
                gross = dr * (price / entry - 1)
                net = gross - fee * 2  # вход + выход
                trades.append({"ret": net, "reason": reason, "year": p["dates"][t0].year})
                in_pos = False
                cool_until = i + cooldown
            continue

        if i < cool_until or i >= end_i:
            continue
        ok = False
        if signal == "dip1":
            v = ret(p, i, 1); ok = v is not None and v <= -thr
        elif signal == "dip3":
            v = ret(p, i, 3); ok = v is not None and v <= -thr
        elif signal == "pump1":
            v = ret(p, i, 1); ok = v is not None and v >= thr
        elif signal == "pump3":
            v = ret(p, i, 3); ok = v is not None and v >= thr
        elif signal == "breakout":
            hi20 = max(p["close"][max(0, i - 20):i]) if i >= 20 else None
            ok = hi20 is not None and c > hi20
        elif signal == "breakdown":
            lo20 = min(p["close"][max(0, i - 20):i]) if i >= 20 else None
            ok = lo20 is not None and c < lo20
        elif signal == "trend_dip":
            s50, r3 = sma(p, i, 50), ret(p, i, 3)
            ok = s50 is not None and r3 is not None and c > s50 and r3 <= -thr
        elif signal == "trend_pump":
            s50, r3 = sma(p, i, 50), ret(p, i, 3)
            ok = s50 is not None and r3 is not None and c < s50 and r3 >= thr
        if not ok:
            continue
        entry = c
        ext = c
        if side > 0:
            stop_px = entry * (1 - stop)
            tgt_px = entry * (1 + target)
        else:
            stop_px = entry * (1 + stop)
            tgt_px = entry * (1 - target)
        t0 = i
        in_pos = True

    # если позиция осталась открытой — закрываем по последней цене
    if in_pos:
        c = p["close"][end_i]
        gross = side * (c / entry - 1)
        trades.append({"ret": gross - fee * 2, "reason": "eod",
                       "year": p["dates"][t0].year})
    return summarize(trades)


def summarize(trades: list[dict]) -> dict:
    n = len(trades)
    if n == 0:
        return {"trades": 0}
    rets = [t["ret"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    pos = sum(wins)
    neg = -sum(losses)
    eq = 1.0
    peak = 1.0
    maxdd = 0.0
    for r in rets:
        eq *= (1 + r)
        peak = max(peak, eq)
        maxdd = min(maxdd, eq / peak - 1)
    by_year = {}
    for t in trades:
        y = str(t["year"])
        by_year.setdefault(y, []).append(t["ret"])
    year_stats = {}
    for y, yrs in by_year.items():
        year_stats[y] = {
            "trades": len(yrs),
            "net": round(sum(yrs) * 100, 2),
            "win": round(100 * sum(1 for r in yrs if r > 0) / len(yrs), 1),
        }
    pos_years = sum(1 for v in year_stats.values() if v["net"] > 0)
    return {
        "trades": n,
        "win": round(100 * len(wins) / n, 1),
        "net_pct": round(sum(rets) * 100, 2),  # сумма доходностей сделок
        "avg_pct": round(statistics.mean(rets) * 100, 3),
        "med_pct": round(statistics.median(rets) * 100, 3),
        "pf": round(pos / neg, 3) if neg > 0 else (9.99 if pos > 0 else 0.0),
        "maxdd_pct": round(maxdd * 100, 2),
        "equity": round(eq, 4),
        "pos_years": pos_years,
        "years": len(year_stats),
        "by_year": year_stats,
    }


STRATEGIES = [
    # long 1-5d
    dict(name="L dip1 -3% s2/t4 h3", side="long", signal="dip1", thr=0.03, stop=0.02, target=0.04, hold=3, cooldown=1),
    dict(name="L dip3 -6% s3/t5 h5", side="long", signal="dip3", thr=0.06, stop=0.03, target=0.05, hold=5, cooldown=2),
    dict(name="L breakout s2/t4 h5", side="long", signal="breakout", thr=0.0, stop=0.02, target=0.04, hold=5, cooldown=2),
    dict(name="L trend_dip -4% s3/t5 h5", side="long", signal="trend_dip", thr=0.04, stop=0.03, target=0.05, hold=5, cooldown=2),
    # short 1-5d
    dict(name="S pump1 +3% s2/t4 h3", side="short", signal="pump1", thr=0.03, stop=0.02, target=0.04, hold=3, cooldown=1),
    dict(name="S pump3 +6% s3/t5 h5", side="short", signal="pump3", thr=0.06, stop=0.03, target=0.05, hold=5, cooldown=2),
    dict(name="S breakdown s2/t4 h5", side="short", signal="breakdown", thr=0.0, stop=0.02, target=0.04, hold=5, cooldown=2),
    dict(name="S trend_pump +4% s3/t5 h5", side="short", signal="trend_pump", thr=0.04, stop=0.03, target=0.05, hold=5, cooldown=2),
]


def stability_score(st: dict) -> float:
    """Штрафует нестабильность: нужен плюс по годам, PF, ограниченный DD."""
    if not st or st.get("trades", 0) < 30:
        return -999.0
    years = st.get("years", 0) or 1
    pos_share = st.get("pos_years", 0) / years
    pf = min(st.get("pf", 0), 5.0)
    dd_pen = max(0.0, -st.get("maxdd_pct", 0) - 25) / 25  # штраф после -25%
    return st["net_pct"] * (0.4 + 0.6 * pos_share) * (0.5 + 0.1 * min(pf, 5)) - dd_pen * 20


def main() -> None:
    ap = argparse.ArgumentParser(description="Скрининг альтов 1-5д, 3 года")
    ap.add_argument("--fee", type=float, default=0.001, help="комиссия на сторону")
    ap.add_argument("--min-days", type=int, default=700)
    ap.add_argument("--min-qvol", type=float, default=300_000, help="мин. средний объём USDT/30д")
    ap.add_argument("--min-trades", type=int, default=30)
    ap.add_argument("--top", type=int, default=20)
    args = ap.parse_args()

    assets = load_assets(args.min_days)
    # общий диапазон последних 3 лет
    # конец — последний общий день (макс из данных)
    end_date = date(2026, 11, 28)
    start_date = date(2023, 11, 29)

    rows = []
    for base, p in assets.items():
        si = bisect.bisect_left(p["dates"], start_date)
        ei = bisect.bisect_right(p["dates"], end_date) - 1
        if ei - si < 500:
            continue
        # ликвидность: медианный 30д объём в окне
        vols = [qvol30(p, i) for i in range(max(si, 29), ei + 1, 30)]
        med_qvol = statistics.median(vols) if vols else 0
        if med_qvol < args.min_qvol:
            continue

        best = None
        best_score = -1e18
        all_side_best = {"long": None, "short": None}
        for scfg in STRATEGIES:
            cfg = {**scfg, "fee": args.fee}
            st = simulate_asset(p, max(si, 60), ei, cfg)
            if st.get("trades", 0) < args.min_trades:
                continue
            st["name"] = scfg["name"]
            st["side"] = scfg["side"]
            st["score"] = round(stability_score(st), 3)
            side = scfg["side"]
            cur = all_side_best[side]
            if cur is None or st["score"] > cur["score"]:
                all_side_best[side] = st
            if st["score"] > best_score:
                best_score = st["score"]
                best = st

        if best is None:
            continue
        rows.append({
            "base": base,
            "qvol_m": round(med_qvol / 1e6, 2),
            "days": ei - si + 1,
            "best": best,
            "long": all_side_best["long"],
            "short": all_side_best["short"],
        })

    rows.sort(key=lambda r: r["best"]["score"], reverse=True)
    top = rows[:args.top]

    # Для UI — компактный вид
    report = {
        "meta": {
            "start": start_date.isoformat(),
            "end": end_date.isoformat(),
            "assets_tested": len(rows),
            "assets_loaded": len(assets),
            "fee_side": args.fee,
            "min_qvol": args.min_qvol,
            "min_trades": args.min_trades,
            "horizon_days": "1-5",
            "strategies": [s["name"] for s in STRATEGIES],
        },
        "top": top,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Активов загружено: {len(assets)} | прошло фильтры: {len(rows)}")
    print(f"Сохранено: {OUT}")
    print(f"{'#':>2} {'base':8} {'qvolM':>7} {'side':5} {'strategy':28} {'trades':>6} {'win%':>6} {'net%':>8} {'PF':>5} {'maxDD%':>8} {'posY':>4} {'score':>8}")
    for i, r in enumerate(top, 1):
        b = r["best"]
        print(f"{i:2} {r['base']:8} {r['qvol_m']:7.2f} {b['side']:5} {b['name'][:28]:28} {b['trades']:6} {b['win']:6.1f} {b['net_pct']:8.2f} {b['pf']:5.2f} {b['maxdd_pct']:8.2f} {b['pos_years']}/{b['years']} {b['score']:8.2f}")


if __name__ == "__main__":
    main()
