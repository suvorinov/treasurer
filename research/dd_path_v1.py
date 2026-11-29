#!/usr/bin/env python3
"""АРХИВ. dd_path_v1.py — симулятор пути v1.0; используется только для сравнения.

Не обновлялся после перехода к v2 (лонги/шорты и пулированные метрики).
Для новых прогонов используйте dd_path_v2.py.

Отвечает не «сколько вырос актив», а «сколько заработала стратегия»:
вход по сигналу, стоп, цель, трейлинг, выход по времени, повторный вход,
издержки, управление просадкой на уровне портфеля.

Команды:
  enrich — дотянуть high/low с биржи в существующие файлы цен (сеть);
  sim    — прогон одного пресета Монте-Карло по датам старта;
  grid   — сетка пресетов/параметров, сравнительная таблица.

Данные: dd2_data/prices/*.json (от dd_scan2.py).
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
from typing import Optional

from common import is_junk

BASE = Path(__file__).resolve().parent / "dd2_data"
PRICE_DIR = BASE / "prices"


# ----------------------------- enrich: high/low -----------------------------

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
        base = d["base"]
        series = d.get("series", {})
        if not series:
            continue
        if all("high" in v for v in series.values()):
            done += 1
            continue
        rec = symbols.get(base)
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
            rows = []
            cursor = since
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
        print(f"  [{i}/{len(files)}] {base:12s} high/low добавлено: {added}")
    print(f"Готово. Обогащено файлов: {done}")


# ----------------------------- загрузка рынка -----------------------------

class Market:
    """Рынок: ряды цен, производные признаки, календарь и топ-N по объёму."""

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
            dates = [date.fromisoformat(x) for x in ds]
            close = [s[x]["close"] for x in ds]
            high = [s[x].get("high", s[x]["close"]) for x in ds]
            low = [s[x].get("low", s[x]["close"]) for x in ds]
            qvol = [s[x].get("qvol", 0.0) for x in ds]
            self.a[b] = {"dates": dates, "close": close, "high": high,
                         "low": low, "qvol": qvol}
        if "BTC" not in self.a:
            raise RuntimeError("Нет ряда BTC")
        self._derive()
        self.cal = self.a["BTC"]["dates"]
        self._top(top_n, min_qvol)
        self._btc200()
        self.has_hl = sum(1 for v in self.a.values()
                          if "high" in json.loads((PRICE_DIR / f"{v['base'] if 'base' in v else 'BTC'}.json").read_text())["series"].get(
                              next(iter(sorted(json.loads((PRICE_DIR / f"{v['base'] if 'base' in v else 'BTC'}.json").read_text())["series"]))), {})) if False else None

    def _derive(self) -> None:
        """Считает производные признаки без заглядывания в будущее."""
        for b, p in self.a.items():
            c = p["close"]
            n = len(c)
            rets = [0.0] + [math.log(c[i] / c[i - 1]) for i in range(1, n)]
            p["vol30"] = [None] * n
            p["sma50"] = [None] * n
            p["hi20"] = [None] * n
            p["ret3"] = [None] * n
            p["ret5"] = [None] * n
            p["ret10"] = [None] * n
            p["qvol30"] = [None] * n
            pref_v = [0.0]
            for v in p["qvol"]:
                pref_v.append(pref_v[-1] + v)
            for i in range(n):
                if i >= 30:
                    seg = rets[i - 29:i + 1]
                    p["vol30"][i] = statistics.pstdev(seg)
                    p["qvol30"][i] = (pref_v[i + 1] - pref_v[i - 29]) / 30
                if i >= 49:
                    p["sma50"][i] = sum(c[i - 49:i + 1]) / 50
                if i >= 20:
                    p["hi20"][i] = max(c[i - 20:i])
                if i >= 3:
                    p["ret3"][i] = c[i] / c[i - 3] - 1
                if i >= 5:
                    p["ret5"][i] = c[i] / c[i - 5] - 1
                if i >= 10:
                    p["ret10"][i] = c[i] / c[i - 10] - 1

    def _top(self, top_n: int, min_qvol: float) -> None:
        """Топ-N по 30-дневному объёму на каждую дату календаря."""
        self.top: dict[date, list] = {}
        for d in self.cal:
            scores = []
            for b, p in self.a.items():
                i = bisect.bisect_right(p["dates"], d) - 1
                if i < 30:
                    continue
                qv = p["qvol30"][i]
                if qv is None or qv < min_qvol:
                    continue
                scores.append((qv, b))
            scores.sort(reverse=True)
            self.top[d] = [b for _, b in scores[:top_n]]

    def _btc200(self) -> None:
        """Отклонение BTC от своей 200-дневной средней на каждую дату."""
        p = self.a["BTC"]
        c = p["close"]
        self.btc200: dict[date, float] = {}
        for i, d in enumerate(p["dates"]):
            if i >= 199:
                sma = sum(c[i - 199:i + 1]) / 200
                self.btc200[d] = c[i] / sma - 1

    def idx(self, base: str, d: date) -> int:
        """Индекс последней точки актива не позже даты (или -1)."""
        p = self.a[base]
        i = bisect.bisect_right(p["dates"], d) - 1
        if i < 0 or p["dates"][i] != d:
            return -1
        return i


# ----------------------------- сигналы -----------------------------

def signal(mkt: Market, base: str, d: date, cfg: dict, rng: random.Random) -> bool:
    """Проверяет условие входа на дату d (только по данным до d включительно)."""
    p = mkt.a[base]
    i = mkt.idx(base, d)
    if i < 60:
        return False
    kind = cfg["signal"]
    if kind == "random":
        return rng.random() < cfg.get("p_entry", 0.05)
    if kind == "dip5":
        r = p["ret5"][i]
        return r is not None and r <= -cfg.get("dip", 0.15)
    if kind == "dip10":
        r = p["ret10"][i]
        return r is not None and r <= -cfg.get("dip", 0.20)
    if kind == "breakout":
        h = p["hi20"][i]
        return h is not None and p["close"][i] > h
    if kind == "trend_dip":
        s = p["sma50"][i]
        r = p["ret3"][i]
        return s is not None and r is not None and p["close"][i] > s and r <= -cfg.get("dip", 0.08)
    return False


def gate_ok(mkt: Market, d: date, cfg: dict) -> bool:
    """Режимный фильтр на уровне рынка."""
    g = cfg.get("gate", "none")
    if g == "none":
        return True
    v = mkt.btc200.get(d)
    if v is None:
        return False
    if g == "f1":
        return -0.15 <= v <= 0.0
    if g == "avoid_hot":
        return v <= 0.15
    if g == "risk_off":
        return v < 0.0
    return True


# ----------------------------- симуляция -----------------------------

def simulate(mkt: Market, start: date, cfg: dict, rng: random.Random) -> dict:
    """Один прогон: портфель из коротких сделок на окне window дней."""
    cal = mkt.cal
    si = bisect.bisect_left(cal, start)
    window = cfg["window"]
    if si + window >= len(cal):
        return {}

    fee = cfg["fee"]
    lev = cfg.get("lev", 1.0)
    w = cfg["weight"]
    maxpos = cfg["maxpos"]
    stop_s = cfg["stop"]
    target_t = cfg.get("target")
    trail = cfg.get("trail")
    hold = cfg["hold"]
    cooldown = cfg.get("cooldown", 3)

    cash = 1.0
    equity = 1.0
    peak_eq = 1.0
    maxdd = 0.0
    positions: list[dict] = []
    cool: dict[str, int] = {}
    trades = []
    expo_sum = 0.0
    days_active = 0
    cost_total = 0.0
    halted = False

    for t in range(si, si + window):
        d = cal[t]
        if halted:
            break

        # 1. Управление открытыми позициями
        for pos in list(positions):
            i = mkt.idx(pos["base"], d)
            if i < 0:
                continue
            p = mkt.a[pos["base"]]
            c, h, l = p["close"][i], p["high"][i], p["low"][i]
            pos["peak"] = max(pos["peak"], h)
            if trail:
                pos["stop"] = max(pos["stop"], pos["peak"] * (1 - trail))
            exit_price = None
            reason = ""
            liq_price = pos["entry"] * (1 - 0.95 / lev)
            if lev > 1 and l <= liq_price:
                exit_price, reason = liq_price, "liq"
            elif l <= pos["stop"]:
                exit_price = pos["stop"] if c >= pos["stop"] else c
                reason = "stop"
            elif target_t and h >= pos["target"]:
                exit_price, reason = pos["target"], "target"
            elif t - pos["t0"] >= hold:
                exit_price, reason = c, "time"
            if exit_price is None:
                continue
            units = pos["units"]
            pnl = units * (exit_price - pos["entry"])
            cost = units * exit_price * fee
            cost_total += cost
            cash += pos["margin"] + pnl - cost
            if reason == "liq":
                cash -= max(0.0, pos["margin"] + pnl) * 0.0
            trades.append({"base": pos["base"], "ret": pnl / pos["margin"],
                           "reason": reason, "days": t - pos["t0"]})
            if reason in ("stop", "liq"):
                cool[pos["base"]] = t
            positions.remove(pos)

        # 2. Переоценка портфеля
        gross = 0.0
        unreal = 0.0
        for pos in positions:
            i = mkt.idx(pos["base"], d)
            if i < 0:
                unreal += 0.0
                gross += pos["margin"] * lev
                continue
            c = mkt.a[pos["base"]]["close"][i]
            unreal += pos["units"] * (c - pos["entry"])
            gross += pos["units"] * c
        equity = cash + sum(p["margin"] for p in positions) + unreal
        peak_eq = max(peak_eq, equity)
        dd = equity / peak_eq - 1
        maxdd = min(maxdd, dd)
        expo_sum += gross / equity if equity > 0 else 0
        if positions:
            days_active += 1

        # 3. Governor просадки
        if dd <= -cfg.get("halt_dd", 0.30):
            for pos in positions:
                i = mkt.idx(pos["base"], d)
                if i < 0:
                    continue
                c = mkt.a[pos["base"]]["close"][i]
                pnl = pos["units"] * (c - pos["entry"])
                cost = pos["units"] * c * fee
                cost_total += cost
                cash += pos["margin"] + pnl - cost
                trades.append({"base": pos["base"], "ret": pnl / pos["margin"],
                               "reason": "halt", "days": t - pos["t0"]})
            positions = []
            halted = True
            equity = cash
            maxdd = min(maxdd, equity / peak_eq - 1)
            break
        w_mult = 1.0
        allow_new = True
        if dd <= -0.20:
            allow_new = False
        elif dd <= -0.10:
            w_mult = 0.5

        # 4. Новые входы
        if allow_new and gate_ok(mkt, d, cfg):
            slots = maxpos - len(positions)
            if slots > 0:
                held = {p["base"] for p in positions}
                cands = []
                for b in mkt.top.get(d, []):
                    if b in held or (b in cool and t - cool[b] < cooldown):
                        continue
                    if signal(mkt, b, d, cfg, rng):
                        cands.append(b)
                rng.shuffle(cands)
                for b in cands[:slots]:
                    i = mkt.idx(b, d)
                    if i < 0:
                        continue
                    entry = mkt.a[b]["close"][i]
                    margin = w * w_mult * equity
                    if margin <= 0 or margin > cash:
                        continue
                    notional = margin * lev
                    cost = notional * fee
                    if margin + cost > cash:
                        continue
                    cash -= margin + cost
                    cost_total += cost
                    positions.append({
                        "base": b, "entry": entry, "units": notional / entry,
                        "margin": margin, "t0": t, "peak": entry,
                        "stop": entry * (1 - stop_s),
                        "target": entry * (1 + target_t) if target_t else None,
                    })

    # Ликвидация остатка по последней цене
    last_d = cal[min(si + window - 1, len(cal) - 1)]
    for pos in positions:
        i = mkt.idx(pos["base"], last_d)
        if i < 0:
            cash += pos["margin"]
            continue
        c = mkt.a[pos["base"]]["close"][i]
        pnl = pos["units"] * (c - pos["entry"])
        cost = pos["units"] * c * fee
        cost_total += cost
        cash += pos["margin"] + pnl - cost
        trades.append({"base": pos["base"], "ret": pnl / pos["margin"],
                       "reason": "eod", "days": (si + window - 1) - pos["t0"]})
    equity = cash

    n = len(trades)
    wins = sum(1 for x in trades if x["ret"] > 0)
    stops = sum(1 for x in trades if x["reason"] in ("stop", "liq"))
    return {
        "multiple": equity,
        "maxdd": min(maxdd, equity / peak_eq - 1),
        "trades": n,
        "winrate": 100 * wins / n if n else 0.0,
        "stop_share": 100 * stops / n if n else 0.0,
        "avg_days": statistics.mean([x["days"] for x in trades]) if n else 0.0,
        "exposure": 100 * expo_sum / window,
        "active_days": 100 * days_active / window,
        "cost_drag": 100 * cost_total,
    }


# ----------------------------- пресеты и прогоны -----------------------------

PRESETS = {
    "P0 buy&hold": dict(signal="random", p_entry=1.0, gate="none", weight=0.98,
                        maxpos=1, stop=0.99, target=None, trail=None, hold=10000,
                        cooldown=0, lev=1.0),
    "P1 dip5 короткий": dict(signal="dip5", dip=0.15, gate="none", weight=0.20,
                             maxpos=5, stop=0.08, target=0.12, trail=None, hold=5,
                             cooldown=3, lev=1.0),
    "P2 dip5 + F1": dict(signal="dip5", dip=0.15, gate="f1", weight=0.20,
                         maxpos=5, stop=0.08, target=0.12, trail=None, hold=5,
                         cooldown=3, lev=1.0),
    "P3 breakout трейл": dict(signal="breakout", gate="avoid_hot", weight=0.20,
                              maxpos=5, stop=0.08, target=None, trail=0.10, hold=10,
                              cooldown=3, lev=1.0),
    "P4 trend_dip": dict(signal="trend_dip", dip=0.08, gate="avoid_hot", weight=0.20,
                         maxpos=5, stop=0.07, target=0.10, trail=None, hold=7,
                         cooldown=3, lev=1.0),
    "P5 скальп": dict(signal="dip5", dip=0.10, gate="none", weight=0.20,
                      maxpos=5, stop=0.05, target=0.06, trail=None, hold=3,
                      cooldown=2, lev=1.0),
    "P6 dip10 широкий": dict(signal="dip10", dip=0.20, gate="avoid_hot", weight=0.20,
                             maxpos=5, stop=0.10, target=None, trail=0.12, hold=15,
                             cooldown=5, lev=1.0),
    "P7 dip5 x3": dict(signal="dip5", dip=0.15, gate="f1", weight=0.10,
                       maxpos=5, stop=0.08, target=0.12, trail=None, hold=5,
                       cooldown=3, lev=3.0),
}


def run_config(mkt: Market, cfg: dict, runs: int, seed: int) -> dict:
    """Монте-Карло по случайным датам старта."""
    rng = random.Random(seed)
    cal = mkt.cal
    lo = 250
    hi = len(cal) - cfg["window"] - 1
    if hi <= lo:
        return {}
    out = []
    for _ in range(runs):
        start = cal[rng.randint(lo, hi)]
        r = simulate(mkt, start, cfg, rng)
        if r:
            out.append(r)
    if not out:
        return {}
    mult = [r["multiple"] for r in out]
    return {
        "runs": len(out),
        "mean": round(statistics.mean(mult), 3),
        "median": round(statistics.median(mult), 3),
        "p2x": round(100 * sum(1 for x in mult if x >= 2) / len(out), 2),
        "p_loss": round(100 * sum(1 for x in mult if x < 1) / len(out), 2),
        "p_dd30": round(100 * sum(1 for r in out if r["maxdd"] <= -0.30) / len(out), 2),
        "med_dd": round(100 * statistics.median([r["maxdd"] for r in out]), 1),
        "trades": round(statistics.mean([r["trades"] for r in out]), 1),
        "win": round(statistics.mean([r["winrate"] for r in out]), 1),
        "stops": round(statistics.mean([r["stop_share"] for r in out]), 1),
        "expo": round(statistics.mean([r["exposure"] for r in out]), 1),
        "active": round(statistics.mean([r["active_days"] for r in out]), 1),
        "cost": round(statistics.mean([r["cost_drag"] for r in out]), 1),
    }


def show(name: str, s: dict) -> None:
    """Печатает строку результата."""
    if not s:
        print(f"{name:22s} нет данных")
        return
    print(f"{name:22s} {s['mean']:6.3f} {s['median']:6.3f} {s['p2x']:6.2f}% "
          f"{s['p_dd30']:6.2f}% {s['med_dd']:6.1f}% {s['trades']:6.1f} "
          f"{s['win']:5.1f}% {s['stops']:5.1f}% {s['expo']:5.1f}% {s['cost']:5.1f}%")


def header() -> None:
    """Шапка таблицы."""
    print(f"{'конфиг':22s} {'средн':>6s} {'мед':>6s} {'P(2x)':>7s} "
          f"{'P(DD30)':>7s} {'медДД':>7s} {'сделок':>6s} {'вин':>6s} "
          f"{'стопы':>6s} {'экспоз':>6s} {'издер':>6s}")


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Симулятор пути: короткие сделки со стопами")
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
        p.add_argument("--runs", type=int, default=200)
        p.add_argument("--seed", type=int, default=42)
        if name == "sim":
            p.add_argument("--preset", default="P1 dip5 короткий")
            p.add_argument("--weight", type=float, default=None)
            p.add_argument("--maxpos", type=int, default=None)
            p.add_argument("--stop", type=float, default=None)
            p.add_argument("--target", type=float, default=None)
            p.add_argument("--trail", type=float, default=None)
            p.add_argument("--hold", type=int, default=None)
            p.add_argument("--lev", type=float, default=None)

    args = ap.parse_args()
    if args.cmd == "enrich":
        asyncio.run(cmd_enrich(args))
        return

    mkt = Market(args.top, args.min_qvol)
    print(f"Активов: {len(mkt.a)} | календарь: {mkt.cal[0]} .. {mkt.cal[-1]}")
    hl = sum(1 for p in mkt.a.values() if any(h != c for h, c in zip(p["high"], p["close"])))
    print(f"Активов с реальными high/low: {hl} из {len(mkt.a)}"
          + ("" if hl > len(mkt.a) * 0.5 else "  ВНИМАНИЕ: запусти enrich, иначе стопы моделируются неточно"))

    base = dict(window=args.window, fee=args.fee)
    results = {}
    if args.cmd == "sim":
        cfg = dict(base, **PRESETS[args.preset])
        for k in ("weight", "maxpos", "stop", "target", "trail", "hold", "lev"):
            v = getattr(args, k)
            if v is not None:
                cfg[k] = v
        header()
        s = run_config(mkt, cfg, args.runs, args.seed)
        show(args.preset, s)
        results[args.preset] = {"cfg": {k: v for k, v in cfg.items()}, "stats": s}
    else:
        header()
        for name, pr in PRESETS.items():
            cfg = dict(base, **pr)
            s = run_config(mkt, cfg, args.runs, args.seed)
            show(name, s)
            results[name] = {"cfg": {k: v for k, v in cfg.items()}, "stats": s}
        print("\n--- сетка стоп/цель для dip5 + F1 ---")
        header()
        for stop in (0.05, 0.08, 0.12):
            for tgt in (0.06, 0.12, 0.20):
                for hold in (3, 5, 10):
                    cfg = dict(base, **PRESETS["P2 dip5 + F1"])
                    cfg.update(stop=stop, target=tgt, hold=hold)
                    s = run_config(mkt, cfg, max(60, args.runs // 3), args.seed)
                    show(f"s{stop:.2f} t{tgt:.2f} h{hold}", s)
                    results[f"grid_s{stop}_t{tgt}_h{hold}"] = {"cfg": cfg, "stats": s}

    (BASE / "dd_path.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {BASE/'dd_path.json'}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")