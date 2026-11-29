#!/usr/bin/env python3
"""dd_path_v2.py — симулятор пути: лонги и шорты, стопы, ре-входы. Версия 2.1.

Что внутри:
  * полные шорты (направление стопа/цели, знак PnL, ликвидация при росте цены);
  * шорт-сигналы: pump5, pump10, breakdown, trend_pump;
  * гейты: none / f1 / hot / avoid_hot / risk_on / risk_off;
  * флаг --no-governor: чистый край без заморозки торгов;
  * фандинг/заимствование за день удержания;
  * КОРРЕКТНЫЕ пуленные метрики: E/сделку и profit factor по всем сделкам,
    а не усреднение отношений по прогонам;
  * разные файлы результата для grid и sim (не затирают друг друга).

Важно: E/сд% — это доходность на маржу ДО комиссий и фандинга.
Сравнивай её с колонкой изд/сд: только превышение даёт чистый плюс.

Команды:
  enrich — дотянуть high/low с биржи (сеть);
  sim    — один пресет, Монте-Карло;
  grid   — сетка пресетов и параметров.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import json
import math
import random
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from common import is_junk

VERSION = "2.1"
BASE = Path(__file__).resolve().parent / "dd2_data"
PRICE_DIR = BASE / "prices"


# ----------------------------- enrich -----------------------------

async def cmd_enrich(args) -> None:
    """Дотягивает high/low в существующие файлы цен (нужны для честных стопов)."""
    import ccxt.async_support as ccxt

    symbols = json.loads((BASE / "symbols.json").read_text(encoding="utf-8"))
    files = sorted(PRICE_DIR.glob("*.json"))
    if args.limit:
        files = files[:args.limit]
    since = int(datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc).timestamp() * 1000)
    print(f"Файлов к обогащению: {len(files)}")
    done = 0
    for i, f in enumerate(files, 1):
        d = json.loads(f.read_text(encoding="utf-8"))
        series = d.get("series", {})
        if not series or all("high" in v for v in series.values()):
            done += 1
            continue
        rec = symbols.get(d["base"])
        if not rec:
            continue
        best = []
        for eid in rec["exchanges"]:
            cls = getattr(ccxt, eid, None)
            if cls is None:
                continue
            params = {"enableRateLimit": True, "timeout": 20000,
                      "options": {"fetchCurrencies": False, "defaultType": "spot"}}
            if args.proxy:
                params["aiohttp_proxy"] = args.proxy
            ex = cls(params)
            rows, cursor = [], since
            try:
                while True:
                    batch = await ex.fetch_ohlcv(rec["symbol"], timeframe="1d",
                                                 since=cursor, limit=1000)
                    if not batch:
                        break
                    rows.extend(batch)
                    last = batch[-1][0]
                    if len(batch) < 2 or last <= cursor:
                        break
                    cursor = last + 86_400_000
                    if len(batch) < 1000:
                        break
            except Exception:
                pass
            finally:
                await ex.close()
            if len(rows) > len(best):
                best = rows
            if len(best) > 900:
                break
        added = 0
        for ts, o, h, l, c, v in best:
            key = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).date().isoformat()
            if key in series:
                series[key]["high"] = float(h)
                series[key]["low"] = float(l)
                added += 1
        if added:
            f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            done += 1
        print(f"  [{i}/{len(files)}] {d['base']:12s} +{added}")
    print(f"Готово. Обогащено: {done}")


# ----------------------------- рынок -----------------------------

class Market:
    """Ряды цен, производные признаки, календарь, топ-N по объёму, режим BTC."""

    def __init__(self, top_n: int, min_qvol: float):
        self.a: dict[str, dict] = {}
        for f in PRICE_DIR.glob("*.json"):
            d = json.loads(f.read_text(encoding="utf-8"))
            b = d["base"]
            if is_junk(b):
                continue
            s = d.get("series", {})
            ds = sorted(s)
            if len(ds) < 250:
                continue
            self.a[b] = {
                "dates": [date.fromisoformat(x) for x in ds],
                "close": [s[x]["close"] for x in ds],
                "high": [s[x].get("high", s[x]["close"]) for x in ds],
                "low": [s[x].get("low", s[x]["close"]) for x in ds],
                "qvol": [s[x].get("qvol", 0.0) for x in ds],
            }
        if "BTC" not in self.a:
            raise RuntimeError("Нет ряда BTC")
        self._derive()
        self.cal = self.a["BTC"]["dates"]
        self._top(top_n, min_qvol)
        self._btc200()
        self.hl_ok = sum(1 for p in self.a.values()
                         if any(h != c for h, c in zip(p["high"], p["close"])))

    def _derive(self) -> None:
        """Производные признаки через префиксные суммы (быстро, без lookahead)."""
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
            for key in ("sma50", "vol30", "qvol30", "hi20", "lo20",
                        "ret3", "ret5", "ret10"):
                p[key] = [None] * n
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

    def _top(self, top_n: int, min_qvol: float) -> None:
        """Топ-N по 30-дневному объёму на каждую дату."""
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
        self.btc200: dict[date, float] = {}
        pref = [0.0]
        for x in c:
            pref.append(pref[-1] + x)
        for i, d in enumerate(p["dates"]):
            if i >= 199:
                sma = (pref[i + 1] - pref[i - 199]) / 200
                self.btc200[d] = c[i] / sma - 1

    def idx(self, base: str, d: date) -> int:
        """Индекс точки актива ровно на дату d, иначе -1."""
        p = self.a[base]
        i = bisect.bisect_right(p["dates"], d) - 1
        return i if (i >= 0 and p["dates"][i] == d) else -1

    def gate_coverage(self) -> dict:
        """Доля дат календаря, на которых активен каждый гейт."""
        vals = [v for v in self.btc200.values()]
        n = len(vals) or 1
        return {
            "hot (>+15%)": round(100 * sum(1 for v in vals if v > 0.15) / n, 1),
            "risk_on (>0)": round(100 * sum(1 for v in vals if v > 0.0) / n, 1),
            "f1 (-15..0)": round(100 * sum(1 for v in vals if -0.15 <= v <= 0.0) / n, 1),
            "risk_off (<0)": round(100 * sum(1 for v in vals if v < 0.0) / n, 1),
        }


# ----------------------------- сигналы и гейты -----------------------------

def signal(mkt: Market, base: str, d: date, cfg: dict, rng: random.Random) -> bool:
    """Условие входа на дату d по данным до d включительно."""
    p = mkt.a[base]
    i = mkt.idx(base, d)
    if i < 60:
        return False
    k = cfg["signal"]
    thr = cfg.get("thr", 0.15)
    if k == "random":
        return rng.random() < cfg.get("p_entry", 0.05)
    if k == "dip5":
        v = p["ret5"][i]
        return v is not None and v <= -thr
    if k == "dip10":
        v = p["ret10"][i]
        return v is not None and v <= -thr
    if k == "breakout":
        h = p["hi20"][i]
        return h is not None and p["close"][i] > h
    if k == "trend_dip":
        s, r = p["sma50"][i], p["ret3"][i]
        return s is not None and r is not None and p["close"][i] > s and r <= -thr
    if k == "pump5":
        v = p["ret5"][i]
        return v is not None and v >= thr
    if k == "pump10":
        v = p["ret10"][i]
        return v is not None and v >= thr
    if k == "breakdown":
        lo = p["lo20"][i]
        return lo is not None and p["close"][i] < lo
    if k == "trend_pump":
        s, r = p["sma50"][i], p["ret3"][i]
        return s is not None and r is not None and p["close"][i] < s and r >= thr
    return False


def gate_ok(mkt: Market, d: date, cfg: dict) -> bool:
    """Режимный гейт на уровне рынка."""
    g = cfg.get("gate", "none")
    if g == "none":
        return True
    v = mkt.btc200.get(d)
    if v is None:
        return False
    if g == "f1":
        return -0.15 <= v <= 0.0
    if g == "hot":
        return v > cfg.get("hot_thr", 0.15)
    if g == "avoid_hot":
        return v <= 0.15
    if g == "risk_off":
        return v < 0.0
    if g == "risk_on":
        return v > 0.0
    return True


# ----------------------------- симуляция -----------------------------

def simulate(mkt: Market, start: date, cfg: dict, rng: random.Random) -> dict:
    """Один прогон портфеля на окне window дней."""
    cal = mkt.cal
    si = bisect.bisect_left(cal, start)
    window = cfg["window"]
    if si + window >= len(cal):
        return {}

    side = 1 if cfg.get("side", "long") == "long" else -1
    fee = cfg["fee"]
    fund = cfg.get("funding", 0.0)
    lev = cfg.get("lev", 1.0)
    w = cfg["weight"]
    maxpos = cfg["maxpos"]
    s_stop = cfg["stop"]
    t_targ = cfg.get("target")
    trail = cfg.get("trail")
    hold = cfg["hold"]
    cooldown = cfg.get("cooldown", 3)
    gov = cfg.get("gov", True)

    cash, equity, peak, maxdd = 1.0, 1.0, 1.0, 0.0
    positions: list[dict] = []
    cool: dict[str, int] = {}
    trades: list[dict] = []
    expo_sum = 0.0
    active = frozen = 0
    cost = 0.0
    halted = False

    def close_pos(pos: dict, price: float, reason: str, t: int) -> None:
        """Закрывает позицию: направление, изолированная маржа, комиссия."""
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

        # 1. Управление открытыми позициями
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
                if dr > 0:
                    price = pos["stop"] if c >= pos["stop"] else c
                else:
                    price = pos["stop"] if c <= pos["stop"] else c
                reason = "stop"
            elif hit_tgt:
                price, reason = pos["target"], "target"
            elif t - pos["t0"] >= hold:
                price, reason = c, "time"
            if price is None:
                continue
            close_pos(pos, price, reason, t)
            positions.remove(pos)

        # 2. Фандинг/заимствование за день удержания
        if fund:
            for pos in positions:
                i = mkt.idx(pos["base"], d)
                if i < 0:
                    continue
                f = pos["units"] * mkt.a[pos["base"]]["close"][i] * fund
                cash -= f
                cost += f

        # 3. Переоценка портфеля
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

        # 4. Governor просадки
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

        # 5. Новые входы
        if allow and gate_ok(mkt, d, cfg):
            slots = maxpos - len(positions)
            if slots > 0:
                held = {p["base"] for p in positions}
                cands = [b for b in mkt.top.get(d, [])
                         if b not in held
                         and (b not in cool or t - cool[b] >= cooldown)
                         and signal(mkt, b, d, cfg, rng)]
                rng.shuffle(cands)
                for b in cands[:slots]:
                    i = mkt.idx(b, d)
                    if i < 0:
                        continue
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

    # Закрытие остатка на последней цене окна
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
    pos_sum = sum(x for x in rets if x > 0)
    neg_sum = -sum(x for x in rets if x < 0)
    return {
        "multiple": equity,
        "maxdd": min(maxdd, equity / peak - 1),
        "trades": n,
        "winrate": 100 * sum(1 for x in rets if x > 0) / n if n else 0.0,
        "stop_share": 100 * sum(1 for x in trades if x["reason"] in ("stop", "liq")) / n if n else 0.0,
        "target_share": 100 * sum(1 for x in trades if x["reason"] == "target") / n if n else 0.0,
        "avg_days": statistics.mean([x["days"] for x in trades]) if n else 0.0,
        "exposure": 100 * expo_sum / window,
        "active_days": 100 * active / window,
        "frozen_days": 100 * frozen / window,
        "cost_drag": 100 * cost,
        "halted": halted,
        # для корректного пулинга по всем сделкам
        "sum_ret": sum(rets), "sum_pos": pos_sum, "sum_neg": neg_sum,
    }


# ----------------------------- пресеты -----------------------------

PRESETS = {
    "L0 buy&hold чистый": dict(side="long", signal="random", p_entry=1.0, gate="none",
                               weight=0.98, maxpos=1, stop=0.99, target=None, trail=None,
                               hold=10000, cooldown=0, lev=1.0, gov=False),
    "L0g buy&hold + gov": dict(side="long", signal="random", p_entry=1.0, gate="none",
                               weight=0.98, maxpos=1, stop=0.99, target=None, trail=None,
                               hold=10000, cooldown=0, lev=1.0, gov=True),
    "L1 dip5 s12 t20 h3": dict(side="long", signal="dip5", thr=0.15, gate="none",
                               weight=0.20, maxpos=5, stop=0.12, target=0.20, trail=None,
                               hold=3, cooldown=3, lev=1.0),
    "L2 dip5 широкий": dict(side="long", signal="dip5", thr=0.15, gate="f1",
                            weight=0.20, maxpos=5, stop=0.20, target=0.40, trail=None,
                            hold=15, cooldown=3, lev=1.0),
    "S1 pump5 s12 t20 h5": dict(side="short", signal="pump5", thr=0.15, gate="none",
                                weight=0.20, maxpos=5, stop=0.12, target=0.20, trail=None,
                                hold=5, cooldown=3, lev=1.0),
    "S2 pump5 + HOT": dict(side="short", signal="pump5", thr=0.15, gate="hot",
                           weight=0.20, maxpos=5, stop=0.12, target=0.20, trail=None,
                           hold=5, cooldown=3, lev=1.0),
    "S3 breakdown + HOT": dict(side="short", signal="breakdown", gate="hot",
                               weight=0.20, maxpos=5, stop=0.12, target=0.20, trail=None,
                               hold=10, cooldown=3, lev=1.0),
    "S4 pump10 + HOT широкий": dict(side="short", signal="pump10", thr=0.25, gate="hot",
                                    weight=0.20, maxpos=5, stop=0.20, target=0.40, trail=None,
                                    hold=15, cooldown=5, lev=1.0),
    "S5 trend_pump s20 t40": dict(side="short", signal="trend_pump", thr=0.10, gate="avoid_hot",
                                  weight=0.20, maxpos=5, stop=0.20, target=0.40, trail=None,
                                  hold=15, cooldown=5, lev=1.0),
    "S6 pump5 + HOT x3": dict(side="short", signal="pump5", thr=0.15, gate="hot",
                              weight=0.10, maxpos=5, stop=0.12, target=0.20, trail=None,
                              hold=5, cooldown=3, lev=3.0),
}


def run_config(mkt: Market, cfg: dict, runs: int, seed: int) -> dict:
    """Монте-Карло по случайным датам старта, метрики пулятся по всем сделкам."""
    rng = random.Random(seed)
    cal = mkt.cal
    lo, hi = 250, len(cal) - cfg["window"] - 1
    if hi <= lo:
        return {}
    out = []
    for _ in range(runs):
        r = simulate(mkt, cal[rng.randint(lo, hi)], cfg, rng)
        if r:
            out.append(r)
    if not out:
        return {}
    mult = [r["multiple"] for r in out]
    n_tr = sum(r["trades"] for r in out)
    sum_ret = sum(r["sum_ret"] for r in out)
    sum_pos = sum(r["sum_pos"] for r in out)
    sum_neg = sum(r["sum_neg"] for r in out)
    cost_mean = statistics.mean([r["cost_drag"] for r in out])
    tr_mean = statistics.mean([r["trades"] for r in out])
    w = cfg.get("weight", 0.2)
    return {
        "runs": len(out),
        "mean": round(statistics.mean(mult), 3),
        "median": round(statistics.median(mult), 3),
        "p2x": round(100 * sum(1 for x in mult if x >= 2) / len(out), 2),
        "p_loss": round(100 * sum(1 for x in mult if x < 1) / len(out), 2),
        "p_dd30": round(100 * sum(1 for r in out if r["maxdd"] <= -0.30) / len(out), 2),
        "med_dd": round(100 * statistics.median([r["maxdd"] for r in out]), 1),
        "trades": round(tr_mean, 1),
        "win": round(statistics.mean([r["winrate"] for r in out]), 1),
        "stops": round(statistics.mean([r["stop_share"] for r in out]), 1),
        "targets": round(statistics.mean([r["target_share"] for r in out]), 1),
        "avg_days": round(statistics.mean([r["avg_days"] for r in out]), 1),
        # ПУЛЕННЫЕ: по всем сделкам всех прогонов
        "e_trade": round(100 * sum_ret / n_tr, 3) if n_tr else 0.0,
        "pf": round(sum_pos / sum_neg, 3) if sum_neg > 0 else 0.0,
        "cost_tr": round(cost_mean / tr_mean / w, 3) if tr_mean > 0 and w > 0 else 0.0,
        "expo": round(statistics.mean([r["exposure"] for r in out]), 1),
        "active": round(statistics.mean([r["active_days"] for r in out]), 1),
        "frozen": round(statistics.mean([r["frozen_days"] for r in out]), 1),
        "cost": round(cost_mean, 1),
        "halt_pct": round(100 * sum(1 for r in out if r["halted"]) / len(out), 1),
    }


def header() -> None:
    """Шапка таблицы."""
    print(f"{'конфиг':28s} {'средн':>6s} {'мед':>6s} {'P2x':>6s} {'PDD30':>6s} "
          f"{'медДД':>7s} {'сдел':>6s} {'E/сд%':>7s} {'изд/сд':>7s} {'PF':>5s} "
          f"{'цель%':>6s} {'стоп%':>6s} {'эксп%':>6s} {'рынок%':>7s} {'замор%':>7s}")


def show(name: str, s: dict) -> None:
    """Строка результата."""
    if not s:
        print(f"{name:28s} нет данных")
        return
    flag = "+" if s["e_trade"] > s["cost_tr"] else " "
    print(f"{name:28s} {s['mean']:6.3f} {s['median']:6.3f} {s['p2x']:5.1f}% "
          f"{s['p_dd30']:5.1f}% {s['med_dd']:6.1f}% {s['trades']:6.1f} "
          f"{s['e_trade']:7.3f} {s['cost_tr']:7.3f} {s['pf']:5.2f} "
          f"{s['targets']:5.1f}% {s['stops']:5.1f}% {s['expo']:5.1f}% "
          f"{s['active']:6.1f}% {s['frozen']:6.1f}% {flag}")


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description=f"Симулятор пути v{VERSION}: лонги и шорты")
    sub = ap.add_subparsers(dest="cmd", required=True)
    today = date.today()

    p = sub.add_parser("enrich")
    p.add_argument("--start", default=(today - timedelta(days=3 * 365)).isoformat())
    p.add_argument("--proxy", default=None)
    p.add_argument("--limit", type=int, default=0)

    for name in ("sim", "grid"):
        p = sub.add_parser(name)
        p.add_argument("--top", type=int, default=100)
        p.add_argument("--min-qvol", type=float, default=1e6)
        p.add_argument("--window", type=int, default=150)
        p.add_argument("--fee", type=float, default=0.001)
        p.add_argument("--funding", type=float, default=0.0,
                       help="фандинг/заимствование в день от номинала, напр. 0.0003")
        p.add_argument("--runs", type=int, default=200)
        p.add_argument("--seed", type=int, default=42)
        p.add_argument("--no-governor", action="store_true")
        p.add_argument("--out", default=None, help="имя файла результата")
        if name == "sim":
            p.add_argument("--preset", default="S2 pump5 + HOT")
            for k, t in (("weight", float), ("maxpos", int), ("stop", float),
                         ("target", float), ("trail", float), ("hold", int),
                         ("lev", float), ("thr", float)):
                p.add_argument(f"--{k}", type=t, default=None)
            p.add_argument("--side", choices=["long", "short"], default=None)
            p.add_argument("--signal", default=None)
            p.add_argument("--gate", default=None)

    args = ap.parse_args()
    if args.cmd == "enrich":
        asyncio.run(cmd_enrich(args))
        return

    mkt = Market(args.top, args.min_qvol)
    print(f"dd_path v{VERSION} | активов: {len(mkt.a)} | "
          f"календарь: {mkt.cal[0]} .. {mkt.cal[-1]}")
    print(f"С реальными high/low: {mkt.hl_ok} из {len(mkt.a)}"
          + ("" if mkt.hl_ok > len(mkt.a) * 0.5 else "   ВНИМАНИЕ: запусти enrich"))
    print(f"governor: {'ВЫКЛ' if args.no_governor else 'вкл'} | "
          f"комиссия {args.fee*100:.2f}%/сторону | фандинг {args.funding*100:.3f}%/день")
    cov = mkt.gate_coverage()
    print("Покрытие гейтов (% дат): " + ", ".join(f"{k}={v}%" for k, v in cov.items()))
    print("E/сд% — доходность на маржу ДО издержек; изд/сд — издержки на сделку. "
          "Плюс только если E/сд > изд/сд (отмечено '+').\n")

    base = dict(window=args.window, fee=args.fee, funding=args.funding,
                gov=not args.no_governor)
    results = {}
    if args.cmd == "sim":
        cfg = dict(base, **PRESETS[args.preset])
        for k in ("weight", "maxpos", "stop", "target", "trail", "hold", "lev",
                  "thr", "side", "signal", "gate"):
            v = getattr(args, k)
            if v is not None:
                cfg[k] = v
        header()
        s = run_config(mkt, cfg, args.runs, args.seed)
        show(args.preset, s)
        results[args.preset] = {"cfg": cfg, "stats": s}
    else:
        header()
        for name, pr in PRESETS.items():
            cfg = dict(base, **pr)
            s = run_config(mkt, cfg, args.runs, args.seed)
            show(name, s)
            results[name] = {"cfg": cfg, "stats": s}
        print("\n--- сетка: сторона/сигнал/гейт × стоп × цель × удержание ---")
        header()
        variants = [
            ("L dip5 none", dict(side="long", signal="dip5", thr=0.15, gate="none")),
            ("S pump5 none", dict(side="short", signal="pump5", thr=0.15, gate="none")),
            ("S pump5 HOT", dict(side="short", signal="pump5", thr=0.15, gate="hot")),
            ("S pump5 HOT t10", dict(side="short", signal="pump5", thr=0.10, gate="hot")),
            ("S pump5 risk_on", dict(side="short", signal="pump5", thr=0.10, gate="risk_on")),
            ("S breakdown HOT", dict(side="short", signal="breakdown", gate="hot")),
        ]
        gruns = max(40, args.runs // 3)
        for label, v in variants:
            for stop in (0.12, 0.20):
                for tgt in (0.10, 0.20, 0.40):
                    for hold in (5, 15):
                        cfg = dict(base, weight=0.20, maxpos=5, trail=None,
                                   cooldown=3, lev=1.0, stop=stop, target=tgt,
                                   hold=hold, **v)
                        s = run_config(mkt, cfg, gruns, args.seed)
                        nm = f"{label} s{stop:.2f} t{tgt:.2f} h{hold}"
                        show(nm, s)
                        results[nm] = {"cfg": cfg, "stats": s}

    out_name = args.out or ("dd_path2_grid.json" if args.cmd == "grid" else "dd_path2_sim.json")
    (BASE / out_name).write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    print(f"\nСохранено: {BASE/out_name}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")