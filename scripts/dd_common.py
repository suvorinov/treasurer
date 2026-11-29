#!/usr/bin/env python3
"""dd_common.py — общее ядро исследования. Версия 3.0.

Содержит: загрузку цен, индикаторы, вселенную, режим, сигналы,
симулятор стратегии и агрегацию результатов. Все скрипты dd_* импортируют отсюда,
чтобы не было расхождений между версиями.
"""

from __future__ import annotations

import argparse
import bisect
import math
import os
import random
import re
import statistics
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

VERSION = "3.0"
BASE = Path(os.getenv("DD_DATA", Path(__file__).resolve().parent / "dd2_data"))
PRICE_DIR = BASE / "prices"
BASE.mkdir(parents=True, exist_ok=True)
PRICE_DIR.mkdir(parents=True, exist_ok=True)

# Мусор: не должен участвовать в статистике.
EXCLUDE_BASES = {
    "USDC", "USDT", "TUSD", "FDUSD", "USDE", "DAI", "USDD", "USDP", "GUSD",
    "PYUSD", "BUSD", "USTC", "FRAX", "LUSD", "SUSD", "CUSD", "OUSD", "USD1",
    "EUR", "EURS", "EURT", "XAUT", "PAXG",
    "WBTC", "WETH", "WBNB", "WBETH", "CBBTC", "EBTC", "TBTC", "RENBTC",
    "STETH", "WSTETH", "RETH", "CBETH", "METH", "EZETH", "RSETH", "WEETH",
    "SFRXETH", "FRXETH", "SWETH", "OSETH", "LSETH", "ANKRETH",
}
EXCLUDE_PAT = re.compile(r"\d+[LS]$")   # леверидж-токены, но не JUP


def is_junk(base: str) -> bool:
    """Актив-мусор для статистики."""
    return base in EXCLUDE_BASES or bool(EXCLUDE_PAT.search(base))


def percentile(vals: list[float], p: float) -> float:
    """Перцентиль (p от 0 до 1)."""
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] if lo == hi else s[lo] * (hi - k) + s[hi] * (k - lo)


def money(x: float) -> str:
    """Сумма с неразрывными пробелами."""
    return f"{x:,.0f}".replace(",", "\u2009")


# ----------------------------- рынок -----------------------------

class Market:
    """Ряды цен, индикаторы, календарь, топ-N по объёму, режим Bitcoin."""

    def __init__(self, top_n: int = 100, min_qvol: float = 1e6, min_len: int = 250):
        import json
        self.a: dict[str, dict] = {}
        for f in PRICE_DIR.glob("*.json"):
            d = json.loads(f.read_text(encoding="utf-8"))
            b = d["base"]
            if is_junk(b):
                continue
            s = d.get("series", {})
            ds = sorted(s)
            if len(ds) < min_len:
                continue
            self.a[b] = {
                "dates": [date.fromisoformat(x) for x in ds],
                "close": [s[x]["close"] for x in ds],
                "high": [s[x].get("high", s[x]["close"]) for x in ds],
                "low": [s[x].get("low", s[x]["close"]) for x in ds],
                "qvol": [s[x].get("qvol", 0.0) for x in ds],
            }
        if "BTC" not in self.a:
            raise RuntimeError("Нет ряда BTC. Сначала собери данные (dd_scan2.py prices).")
        self._derive()
        self.cal = self.a["BTC"]["dates"]
        self._top(top_n, min_qvol)
        self._btc200()
        self.hl_ok = sum(1 for p in self.a.values()
                         if any(h != c for h, c in zip(p["high"], p["close"])))

    def _derive(self) -> None:
        """Индикаторы через префиксные суммы, без заглядывания в будущее."""
        for p in self.a.values():
            c, q = p["close"], p["qvol"]
            n = len(c)
            r = [0.0] + [math.log(c[i] / c[i - 1]) for i in range(1, n)]
            pc, pr, pr2, pq = [0.0], [0.0], [0.0], [0.0]
            for i in range(n):
                pc.append(pc[-1] + c[i])
                pr.append(pr[-1] + r[i])
                pr2.append(pr2[-1] + r[i] * r[i])
                pq.append(pq[-1] + q[i])
            for k in ("sma50", "vol30", "qvol30", "hi20", "lo20",
                      "ret3", "ret5", "ret10", "dd365"):
                p[k] = [None] * n
            for i in range(n):
                if i >= 49:
                    p["sma50"][i] = (pc[i + 1] - pc[i - 49]) / 50
                if i >= 30:
                    m = (pr[i + 1] - pr[i - 29]) / 30
                    m2 = (pr2[i + 1] - pr2[i - 29]) / 30
                    p["vol30"][i] = math.sqrt(max(0.0, m2 - m * m))
                    p["qvol30"][i] = (pq[i + 1] - pq[i - 29]) / 30
                if i >= 20:
                    p["hi20"][i] = max(c[i - 20:i])
                    p["lo20"][i] = min(c[i - 20:i])
                if i >= 3:
                    p["ret3"][i] = c[i] / c[i - 3] - 1
                if i >= 5:
                    p["ret5"][i] = c[i] / c[i - 5] - 1
                if i >= 10:
                    p["ret10"][i] = c[i] / c[i - 10] - 1
                p["dd365"][i] = c[i] / max(c[max(0, i - 364):i + 1]) - 1

    def _top(self, top_n: int, min_qvol: float) -> None:
        """Топ-N по 30-дневному объёму на каждую дату календаря."""
        self.top: dict[date, list] = {}
        for d in self.cal:
            sc = []
            for b, p in self.a.items():
                i = bisect.bisect_right(p["dates"], d) - 1
                if i < 30:
                    continue
                qv = p["qvol30"][i]
                if qv is None or qv < min_qvol:
                    continue
                sc.append((qv, b))
            sc.sort(reverse=True)
            self.top[d] = [b for _, b in sc[:top_n]]

    def _btc200(self) -> None:
        """Отклонение BTC от 200-дневной средней."""
        p = self.a["BTC"]
        c = p["close"]
        pref = [0.0]
        for x in c:
            pref.append(pref[-1] + x)
        self.btc200: dict[date, float] = {}
        for i, d in enumerate(p["dates"]):
            if i >= 199:
                self.btc200[d] = c[i] / ((pref[i + 1] - pref[i - 199]) / 200) - 1

    def idx(self, base: str, d: date) -> int:
        """Индекс точки актива ровно на дату d, иначе -1."""
        p = self.a[base]
        i = bisect.bisect_right(p["dates"], d) - 1
        return i if (i >= 0 and p["dates"][i] == d) else -1

    def last_date(self) -> date:
        """Последняя дата календаря."""
        return self.cal[-1]

    def bounds(self, window: int, warmup: int = 250) -> tuple[date, date]:
        """Допустимый диапазон дат старта окна."""
        return self.cal[warmup], self.cal[len(self.cal) - window - 1]

    def gate_coverage(self) -> dict:
        """Доля дат, когда активен каждый режим."""
        v = list(self.btc200.values())
        n = len(v) or 1
        return {
            "hot>15%": round(100 * sum(1 for x in v if x > 0.15) / n, 1),
            "risk_on>0": round(100 * sum(1 for x in v if x > 0) / n, 1),
            "f1(-15..0)": round(100 * sum(1 for x in v if -0.15 <= x <= 0) / n, 1),
            "risk_off<0": round(100 * sum(1 for x in v if x < 0) / n, 1),
        }

    def snapshot(self, d: date) -> list[dict]:
        """Срез признаков по всем активам топ-N на дату d."""
        out = []
        for b in self.top.get(d, []):
            i = self.idx(b, d)
            if i < 60:
                continue
            p = self.a[b]
            lo, hi = p["lo20"][i], p["hi20"][i]
            c = p["close"][i]
            out.append({
                "base": b, "close": c, "lo20": lo, "hi20": hi,
                "breakdown": bool(lo and c < lo),
                "breakout": bool(hi and c > hi),
                "dist_lo20": (c / lo - 1) if lo else None,
                "vol30": p["vol30"][i], "qvol30": p["qvol30"][i],
                "dd365": p["dd365"][i], "ret5": p["ret5"][i],
                "ret10": p["ret10"][i], "sma50": p["sma50"][i],
            })
        return out


# ----------------------------- сигналы и режим -----------------------------

def gate_ok(v: Optional[float], gate: str, hot_thr: float = 0.15) -> bool:
    """Режимный фильтр по отклонению BTC от 200-дневной средней."""
    if gate == "none":
        return True
    if v is None:
        return False
    if gate == "hot":
        return v > hot_thr
    if gate == "f1":
        return -0.15 <= v <= 0.0
    if gate == "avoid_hot":
        return v <= hot_thr
    if gate == "risk_on":
        return v > 0.0
    if gate == "risk_off":
        return v < 0.0
    return True


def signal_at(p: dict, i: int, kind: str, thr: float,
              rng: Optional[random.Random] = None, p_entry: float = 0.05) -> bool:
    """Условие входа по данным до индекса i включительно."""
    if kind == "random":
        return (rng or random).random() < p_entry
    if kind == "dip5":
        v = p["ret5"][i]
        return v is not None and v <= -thr
    if kind == "dip10":
        v = p["ret10"][i]
        return v is not None and v <= -thr
    if kind == "pump5":
        v = p["ret5"][i]
        return v is not None and v >= thr
    if kind == "pump10":
        v = p["ret10"][i]
        return v is not None and v >= thr
    if kind == "breakout":
        h = p["hi20"][i]
        return h is not None and p["close"][i] > h
    if kind == "breakdown":
        lo = p["lo20"][i]
        return lo is not None and p["close"][i] < lo
    if kind == "trend_dip":
        s, r = p["sma50"][i], p["ret3"][i]
        return s is not None and r is not None and p["close"][i] > s and r <= -thr
    if kind == "trend_pump":
        s, r = p["sma50"][i], p["ret3"][i]
        return s is not None and r is not None and p["close"][i] < s and r >= thr
    return False


# ----------------------------- симулятор -----------------------------

def simulate(mkt: Market, start: date, cfg: dict, rng: random.Random) -> dict:
    """Один прогон портфеля на окне cfg['window'] дней."""
    cal = mkt.cal
    si = bisect.bisect_left(cal, start)
    window = cfg["window"]
    if si + window >= len(cal):
        return {}

    side = 1 if cfg.get("side", "long") == "long" else -1
    fee = cfg.get("fee", 0.001)
    fund = cfg.get("funding", 0.0)
    lev = cfg.get("lev", 1.0)
    w = cfg.get("weight", 0.20)
    maxpos = cfg.get("maxpos", 5)
    s_stop = cfg.get("stop", 0.12)
    t_targ = cfg.get("target")
    trail = cfg.get("trail")
    hold = cfg.get("hold", 15)
    cooldown = cfg.get("cooldown", 3)
    gov = cfg.get("gov", True)
    hot_thr = cfg.get("hot_thr", 0.15)
    thr = cfg.get("thr", 0.15)
    kind = cfg.get("signal", "breakdown")
    gate = cfg.get("gate", "hot")

    cash = equity = peak = 1.0
    maxdd = 0.0
    positions: list[dict] = []
    cool: dict[str, int] = {}
    trades: list[dict] = []
    expo_sum = 0.0
    active = frozen = 0
    cost = 0.0
    halted = False

    def close_pos(pos, price, reason, t):
        nonlocal cash, cost
        pnl = pos["dir"] * pos["units"] * (price - pos["entry"])
        fee_out = pos["units"] * price * fee
        cost += fee_out
        cash += max(0.0, pos["margin"] + pnl) - fee_out
        trades.append({"ret": max(-1.0, pnl / pos["margin"]),
                       "reason": reason, "days": t - pos["t0"]})
        if reason in ("stop", "liq"):
            cool[pos["base"]] = t

    for t in range(si, si + window):
        d = cal[t]
        for pos in list(positions):
            i = mkt.idx(pos["base"], d)
            if i < 0:
                continue
            a = mkt.a[pos["base"]]
            c, h, l = a["close"][i], a["high"][i], a["low"][i]
            dr = pos["dir"]
            if dr > 0:
                pos["ext"] = max(pos["ext"], h)
                if trail:
                    pos["stop"] = max(pos["stop"], pos["ext"] * (1 - trail))
                liq = pos["entry"] * (1 - 0.95 / lev) if lev > 1 else None
                hit_liq = liq is not None and l <= liq
                hit_stop = l <= pos["stop"]
                hit_tgt = pos["target"] is not None and h >= pos["target"]
            else:
                pos["ext"] = min(pos["ext"], l)
                if trail:
                    pos["stop"] = min(pos["stop"], pos["ext"] * (1 + trail))
                liq = pos["entry"] * (1 + 0.95 / lev) if lev > 1 else None
                hit_liq = liq is not None and h >= liq
                hit_stop = h >= pos["stop"]
                hit_tgt = pos["target"] is not None and l <= pos["target"]
            price = reason = None
            if hit_liq:
                price, reason = liq, "liq"
            elif hit_stop:
                price = (pos["stop"] if c >= pos["stop"] else c) if dr > 0 else \
                        (pos["stop"] if c <= pos["stop"] else c)
                reason = "stop"
            elif hit_tgt:
                price, reason = pos["target"], "target"
            elif t - pos["t0"] >= hold:
                price, reason = c, "time"
            if price is None:
                continue
            close_pos(pos, price, reason, t)
            positions.remove(pos)

        if fund:
            for pos in positions:
                i = mkt.idx(pos["base"], d)
                if i >= 0:
                    f = pos["units"] * mkt.a[pos["base"]]["close"][i] * fund
                    cash -= f
                    cost += f

        gross = unreal = marg = 0.0
        for pos in positions:
            marg += pos["margin"]
            i = mkt.idx(pos["base"], d)
            if i < 0:
                gross += pos["margin"] * lev
                continue
            c = mkt.a[pos["base"]]["close"][i]
            unreal += pos["dir"] * pos["units"] * (c - pos["entry"])
            gross += pos["units"] * c
        equity = cash + marg + unreal
        peak = max(peak, equity)
        dd = equity / peak - 1
        maxdd = min(maxdd, dd)
        expo_sum += gross / equity if equity > 0 else 0.0
        if positions:
            active += 1

        wmul, allow = 1.0, True
        if gov:
            if dd <= -cfg.get("halt_dd", 0.30):
                for pos in list(positions):
                    i = mkt.idx(pos["base"], d)
                    if i >= 0:
                        close_pos(pos, mkt.a[pos["base"]]["close"][i], "halt", t)
                    positions.remove(pos)
                equity = cash
                maxdd = min(maxdd, equity / peak - 1)
                halted = True
                break
            if dd <= -cfg.get("freeze_dd", 0.20):
                allow = False
                frozen += 1
            elif dd <= -cfg.get("halve_dd", 0.10):
                wmul = 0.5

        if allow and gate_ok(mkt.btc200.get(d), gate, hot_thr):
            slots = maxpos - len(positions)
            if slots > 0:
                held = {p["base"] for p in positions}
                cands = []
                for b in mkt.top.get(d, []):
                    if b in held or (b in cool and t - cool[b] < cooldown):
                        continue
                    i = mkt.idx(b, d)
                    if i < 60:
                        continue
                    if signal_at(mkt.a[b], i, kind, thr, rng, cfg.get("p_entry", 0.05)):
                        cands.append((b, i))
                rng.shuffle(cands)
                for b, i in cands[:slots]:
                    entry = mkt.a[b]["close"][i]
                    margin = w * wmul * equity
                    if margin <= 0:
                        continue
                    notional = margin * lev
                    fee_in = notional * fee
                    if margin + fee_in > cash:
                        continue
                    cash -= margin + fee_in
                    cost += fee_in
                    if side > 0:
                        stop = entry * (1 - s_stop)
                        target = entry * (1 + t_targ) if t_targ else None
                    else:
                        stop = entry * (1 + s_stop)
                        target = entry * (1 - t_targ) if t_targ else None
                    positions.append({"base": b, "dir": side, "entry": entry,
                                      "units": notional / entry, "margin": margin,
                                      "t0": t, "ext": entry, "stop": stop,
                                      "target": target})

    last_d = cal[min(si + window - 1, len(cal) - 1)]
    for pos in list(positions):
        i = mkt.idx(pos["base"], last_d)
        if i >= 0:
            close_pos(pos, mkt.a[pos["base"]]["close"][i], "eod", si + window - 1)
        else:
            cash += pos["margin"]
        positions.remove(pos)
    equity = cash

    n = len(trades)
    rets = [x["ret"] for x in trades]
    return {
        "multiple": equity,
        "maxdd": min(maxdd, equity / peak - 1),
        "trades": n,
        "wins": sum(1 for x in rets if x > 0),
        "stops": sum(1 for x in trades if x["reason"] in ("stop", "liq")),
        "targets": sum(1 for x in trades if x["reason"] == "target"),
        "days": sum(x["days"] for x in trades),
        "exposure": 100 * expo_sum / window,
        "active_days": 100 * active / window,
        "frozen_days": 100 * frozen / window,
        "cost_drag": 100 * cost,
        "halted": halted,
        "sum_ret": sum(rets),
        "sum_pos": sum(x for x in rets if x > 0),
        "sum_neg": -sum(x for x in rets if x < 0),
    }


def run_range(mkt: Market, cfg: dict, runs: int, seed: int,
              lo_d: Optional[date] = None, hi_d: Optional[date] = None,
              goal: float = 2.0) -> dict:
    """Монте-Карло по датам старта в диапазоне. Метрики пулятся по всем сделкам."""
    cal = mkt.cal
    blo, bhi = mkt.bounds(cfg["window"])
    lo_d = max(lo_d or blo, blo)
    hi_d = min(hi_d or bhi, bhi)
    if hi_d <= lo_d:
        return {}
    i0 = bisect.bisect_left(cal, lo_d)
    i1 = bisect.bisect_right(cal, hi_d) - 1
    if i1 <= i0:
        return {}
    rng = random.Random(seed)
    mult, dds, years, starts = [], [], defaultdict(list), set()
    tr = wins = stops = targets = days = 0
    ret = pos_s = neg_s = cost = expo = act = frz = 0.0
    halt = 0
    for _ in range(runs):
        s = cal[rng.randint(i0, i1)]
        r = simulate(mkt, s, cfg, rng)
        if not r:
            continue
        starts.add(s)
        mult.append(r["multiple"])
        dds.append(r["maxdd"])
        years[s.year].append(r["multiple"])
        tr += r["trades"]; wins += r["wins"]; stops += r["stops"]
        targets += r["targets"]; days += r["days"]
        ret += r["sum_ret"]; pos_s += r["sum_pos"]; neg_s += r["sum_neg"]
        cost += r["cost_drag"]; expo += r["exposure"]
        act += r["active_days"]; frz += r["frozen_days"]
        halt += 1 if r["halted"] else 0
    if not mult:
        return {}
    n = len(mult)
    span = (hi_d - lo_d).days + 1
    return {
        "runs": n, "dates": len(starts), "span_days": span,
        "indep_windows": round(span / cfg["window"], 2),
        "goal": goal,
        "mean": round(statistics.mean(mult), 3),
        "median": round(statistics.median(mult), 3),
        "p_goal": round(100 * sum(1 for x in mult if x >= goal) / n, 2),
        "p2x": round(100 * sum(1 for x in mult if x >= 2) / n, 2),
        "p_loss": round(100 * sum(1 for x in mult if x < 1) / n, 2),
        "p_dd20": round(100 * sum(1 for x in dds if x <= -0.20) / n, 2),
        "p_dd30": round(100 * sum(1 for x in dds if x <= -0.30) / n, 2),
        "dd50": round(100 * percentile(dds, 0.50), 1),
        "dd90": round(100 * percentile(dds, 0.10), 1),
        "dd95": round(100 * percentile(dds, 0.05), 1),
        "dd_worst": round(100 * min(dds), 1),
        "trades": round(tr / n, 1),
        "win": round(100 * wins / tr, 1) if tr else 0.0,
        "stops": round(100 * stops / tr, 1) if tr else 0.0,
        "targets": round(100 * targets / tr, 1) if tr else 0.0,
        "avg_days": round(days / tr, 1) if tr else 0.0,
        "e_trade": round(100 * ret / tr, 3) if tr else 0.0,
        "pf": round(pos_s / neg_s, 3) if neg_s > 0 else 0.0,
        "cost_tr": round(cost / tr / cfg.get("weight", 0.2), 3) if tr else 0.0,
        "expo": round(expo / n, 1),
        "active": round(act / n, 1),
        "frozen": round(frz / n, 1),
        "cost": round(cost / n, 2),
        "halt_pct": round(100 * halt / n, 1),
        "by_year": {y: {"n": len(v), "mean": round(statistics.mean(v), 3),
                        "p_loss": round(100 * sum(1 for x in v if x < 1) / len(v), 1),
                        "p_goal": round(100 * sum(1 for x in v if x >= goal) / len(v), 1)}
                    for y, v in sorted(years.items())},
    }


# ----------------------------- конфигурации -----------------------------

# Проверенная конфигурация (заморожена по итогам исследования).
VALIDATED = dict(side="short", signal="breakdown", gate="hot", hot_thr=0.15,
                 stop=0.15, target=0.35, hold=18, trail=None, cooldown=3,
                 weight=0.20, maxpos=10, lev=1.0, gov=True,
                 halve_dd=0.10, freeze_dd=0.20, halt_dd=0.30)


def add_common_args(p: argparse.ArgumentParser) -> None:
    """Общие параметры: цель, сумма, срок, издержки, прогоны."""
    p.add_argument("--goal", type=float, default=2.0, help="целевой множитель, напр. 2.0")
    p.add_argument("--amount", type=float, default=1_000_000, help="сумма, ₽")
    p.add_argument("--horizon", type=int, default=150, help="срок, дней (окно симуляции)")
    p.add_argument("--window", type=int, default=None, help="синоним --horizon")
    p.add_argument("--fee", type=float, default=0.001, help="комиссия на сторону")
    p.add_argument("--funding", type=float, default=0.0003, help="фандинг в день")
    p.add_argument("--runs", type=int, default=300)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--top", type=int, default=100)
    p.add_argument("--min-qvol", type=float, default=1e6)
    p.add_argument("--out", default=None)


def resolve(args) -> dict:
    """Приводит аргументы к базовой конфигурации."""
    horizon = args.window or args.horizon
    return dict(window=horizon, fee=args.fee, funding=args.funding)


def header(goal: float = 2.0) -> None:
    """Шапка таблицы результатов."""
    print(f"{'конфиг':28s} {'mean':>6s} {'med':>6s} {f'P({goal:g}x)':>7s} "
          f"{'loss%':>6s} {'DD30':>5s} {'DD90':>6s} {'worst':>7s} "
          f"{'E/tr':>6s} {'PF':>5s} {'tr':>5s} {'exp%':>5s}")


def row(nm: str, s: dict) -> None:
    """Строка результатов."""
    if not s:
        print(f"{nm:28s} нет данных")
        return
    flag = "+" if s["e_trade"] > s["cost_tr"] else " "
    print(f"{nm:28s} {s['mean']:6.3f} {s['median']:6.3f} {s['p_goal']:6.1f}% "
          f"{s['p_loss']:6.1f} {s['p_dd30']:5.1f} {s['dd90']:6.1f} {s['dd_worst']:7.1f} "
          f"{s['e_trade']:6.2f} {s['pf']:5.2f} {s['trades']:5.1f} {s['expo']:5.1f} {flag}")
