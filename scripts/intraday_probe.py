#!/usr/bin/env python3
"""Разведка intraday на CEX-фьючерсах: порог издержек, автокорреляция, пробники.

Что считает:
  1) распределение движений по таймфреймам и горизонтам удержания;
  2) cost hurdle — какая доля движений перекрывает round-trip издержки;
  3) автокорреляцию доходностей (моментум против возврата к среднему);
  4) профиль волатильности по часам суток (UTC);
  5) четыре пробника стратегий с издержками, без перекрытия позиций.

Только публичные данные, ключи не нужны. Кэш в intraday_data/.
Ограничения: без фандинга, без внутрисвечного разрешения стопов,
проскальзывание фиксированное. Это разведка, не полноценный бэктест.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import ccxt.async_support as ccxt

BASE = Path(__file__).resolve().parent / "intraday_data"
CACHE = BASE / "ohlcv"
BASE.mkdir(parents=True, exist_ok=True)
CACHE.mkdir(parents=True, exist_ok=True)

# Приоритет площадок: доказанно отвечают из РФ.
EXCHANGES = ["bybit", "bingx", "okx", "kucoin"]

JUNK = {"USDC", "USDT", "TUSD", "FDUSD", "USDE", "DAI", "USDP", "PYUSD", "BUSD",
        "WBTC", "WETH", "WBETH", "STETH", "WSTETH", "RETH", "CBETH", "METH",
        "EZETH", "WEETH", "XAUT", "PAXG", "CBBTC"}

TF_MINUTES = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240, "1d": 1440}


def make_exchange(eid: str, proxy: Optional[str]):
    """Клиент биржи для публичных данных по бессрочным контрактам."""
    cls = getattr(ccxt, eid, None)
    if cls is None:
        return None
    params = {
        "enableRateLimit": True,
        "timeout": 20000,
        "options": {"defaultType": "swap", "fetchCurrencies": False},
    }
    if proxy:
        params["aiohttp_proxy"] = proxy
    return cls(params)


async def pick_symbols(limit: int, proxy: Optional[str]) -> tuple[str, list[str]]:
    """Выбирает самые ликвидные USDT-перпы по суточному обороту."""
    for eid in EXCHANGES:
        ex = make_exchange(eid, proxy)
        if ex is None:
            continue
        try:
            await ex.load_markets()
            tickers = await ex.fetch_tickers()
            scored = []
            for sym, t in tickers.items():
                m = ex.markets.get(sym, {})
                if not m.get("swap") or m.get("quote") != "USDT":
                    continue
                info = m.get("info") if isinstance(m.get("info"), dict) else {}
                symbol_type = str(info.get("symbolType") or "").strip().lower()
                if symbol_type in {"stock", "etf", "commodity", "forex"}:
                    continue
                base = m.get("base") or ""
                if base in JUNK:
                    continue
                qv = t.get("quoteVolume") or 0
                if qv and qv > 0:
                    scored.append((float(qv), sym))
            scored.sort(reverse=True)
            syms = [s for _, s in scored[:limit]]
            if syms:
                print(f"Площадка: {eid} | отобрано перпов: {len(syms)}")
                print("  " + ", ".join(s.split("/")[0] for s in syms))
                return eid, syms
        except Exception as e:
            print(f"  {eid}: не удалось получить тикеры ({str(e)[:80]})")
        finally:
            await ex.close()
    raise RuntimeError("Ни одна площадка не отдала список перпов")


async def fetch_series(eid: str, symbol: str, tf: str, days: int,
                       proxy: Optional[str], refresh: bool) -> list:
    """Тянет свечи с пагинацией; кэширует на диск."""
    key = f"{eid}_{symbol.replace('/', '_').replace(':', '_')}_{tf}_{days}.json"
    f = CACHE / key
    if f.exists() and not refresh:
        return json.loads(f.read_text(encoding="utf-8"))

    since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp() * 1000)
    ex = make_exchange(eid, proxy)
    if ex is None:
        return []
    rows: list = []
    cursor = since
    try:
        while True:
            batch = await ex.fetch_ohlcv(symbol, timeframe=tf, since=cursor, limit=1000)
            if not batch:
                break
            rows.extend(batch)
            last = batch[-1][0]
            if len(batch) < 2 or last <= cursor:
                break
            cursor = last + TF_MINUTES[tf] * 60_000
            if len(batch) < 1000:
                break
    except Exception as e:
        print(f"    {symbol} {tf}: обрыв ({str(e)[:60]})")
    finally:
        await ex.close()
    # убираем дубли по времени
    uniq = {r[0]: r for r in rows}
    rows = [uniq[k] for k in sorted(uniq)]
    f.write_text(json.dumps(rows), encoding="utf-8")
    return rows


def moves(candles: list, horizon: int) -> list[float]:
    """Абсолютные движения close->close на горизонте horizon свечей."""
    out = []
    c = [r[4] for r in candles]
    for i in range(len(c) - horizon):
        if c[i] > 0:
            out.append(abs(c[i + horizon] / c[i] - 1.0))
    return out


def signed_moves(candles: list, horizon: int) -> list[float]:
    """Знаковые движения на горизонте."""
    c = [r[4] for r in candles]
    return [c[i + horizon] / c[i] - 1.0 for i in range(len(c) - horizon) if c[i] > 0]


def autocorr(vals: list[float], lag: int) -> float:
    """Автокорреляция доходностей на лаге."""
    if len(vals) < lag + 30:
        return 0.0
    a, b = vals[:-lag], vals[lag:]
    ma, mb = statistics.mean(a), statistics.mean(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    da = sum((x - ma) ** 2 for x in a) ** 0.5
    db = sum((y - mb) ** 2 for y in b) ** 0.5
    return num / (da * db) if da and db else 0.0


def probe(candles: list, kind: str, cost: float, look: int = 24,
          hold: int = 4, thr: float = 0.05) -> dict:
    """Пробник стратегии: неперекрывающиеся сделки, полный номинал 1x.

    Args:
        candles: свечи OHLCV.
        kind: momentum | breakout_long | breakout_short | reversion_long.
        cost: round-trip издержки в долях.
        look: окно сигнала в свечах.
        hold: удержание в свечах.
        thr: порог падения для reversion.

    Returns:
        Метрики пробника.
    """
    c = [r[4] for r in candles]
    h = [r[2] for r in candles]
    l = [r[3] for r in candles]
    trades = []
    i = look
    while i < len(c) - hold:
        direction = 0
        if kind == "momentum":
            direction = 1 if c[i] > c[i - 1] else -1
            step = 1
        elif kind == "breakout_long":
            direction = 1 if c[i] > max(h[i - look:i]) else 0
            step = hold
        elif kind == "breakout_short":
            direction = -1 if c[i] < min(l[i - look:i]) else 0
            step = hold
        else:  # reversion_long
            direction = 1 if (c[i] / c[i - look] - 1.0) < -thr else 0
            step = hold
        if direction:
            gross = direction * (c[i + hold] / c[i] - 1.0)
            trades.append(gross - cost)
            i += step if kind != "momentum" else 1
        else:
            i += 1
    if not trades:
        return {}
    eq, peak, mdd = 1.0, 1.0, 0.0
    for t in trades:
        eq *= (1.0 + t)
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1.0)
    wins = [t for t in trades if t > 0]
    losses = [t for t in trades if t <= 0]
    pf = (sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else float("inf")
    return {
        "trades": len(trades),
        "exp_pct": round(100 * statistics.mean(trades), 4),
        "hit_pct": round(100 * len(wins) / len(trades), 2),
        "pf": round(pf, 3) if pf != float("inf") else None,
        "mult": round(eq, 3),
        "mdd_pct": round(100 * mdd, 2),
    }


def hour_profile(candles: list) -> dict[int, float]:
    """Медианное абсолютное часовое движение по часу UTC."""
    buckets = defaultdict(list)
    for i in range(1, len(candles)):
        ts, prev, cur = candles[i][0], candles[i - 1][4], candles[i][4]
        if prev > 0:
            hr = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).hour
            buckets[hr].append(abs(cur / prev - 1.0))
    return {h: round(100 * statistics.median(v), 4) for h, v in sorted(buckets.items()) if v}


async def main_async(args) -> None:
    """Сбор данных и расчёт всех секций."""
    cost = 2 * (args.fee + args.slip) / 100.0
    if args.maker:
        cost = 2 * (0.02 + 0.0) / 100.0
    print(f"Round-trip издержки: {cost*100:.3f}% "
          f"({'мейкер' if args.maker else 'тейкер + проскальзывание'})")

    eid, symbols = await pick_symbols(args.limit, args.proxy)
    tfs = [t.strip() for t in args.timeframes.split(",") if t.strip() in TF_MINUTES]
    data: dict[str, dict[str, list]] = defaultdict(dict)
    for i, sym in enumerate(symbols, 1):
        for tf in tfs:
            rows = await fetch_series(eid, sym, tf, args.days, args.proxy, args.refresh)
            if len(rows) > 200:
                data[tf][sym] = rows
        got = ", ".join(f"{tf}:{len(data[tf].get(sym, []))}" for tf in tfs)
        print(f"  [{i}/{len(symbols)}] {sym.split('/')[0]:10s} {got}")

    report: dict = {"cost_rt_pct": round(cost * 100, 4), "exchange": eid, "days": args.days}
    horizons = [1, 2, 4, 8]

    print("\n" + "=" * 78)
    print("1. ПОРОГ ИЗДЕРЖЕК: движение против round-trip")
    print("=" * 78)
    print(f"{'ТФ':6s} {'гориз':>6s} {'медиана':>9s} {'p75':>8s} {'p90':>8s} "
          f"{'>издержек':>10s} {'медиана/изд':>12s}")
    report["hurdle"] = {}
    for tf in tfs:
        for hz in horizons:
            pool = []
            for rows in data[tf].values():
                pool.extend(moves(rows, hz))
            if len(pool) < 500:
                continue
            pool.sort()
            med = statistics.median(pool)
            p75 = pool[int(len(pool) * 0.75)]
            p90 = pool[int(len(pool) * 0.90)]
            share = 100 * sum(1 for x in pool if x > cost) / len(pool)
            ratio = med / cost if cost else 0
            mins = TF_MINUTES[tf] * hz
            label = f"{mins}м" if mins < 60 else f"{mins//60}ч"
            report["hurdle"][f"{tf}x{hz}"] = {
                "hold_minutes": mins, "median_pct": round(100 * med, 4),
                "p75_pct": round(100 * p75, 4), "p90_pct": round(100 * p90, 4),
                "share_above_cost_pct": round(share, 2), "median_to_cost": round(ratio, 2),
            }
            print(f"{tf:6s} {label:>6s} {100*med:8.3f}% {100*p75:7.3f}% {100*p90:7.3f}% "
                  f"{share:9.1f}% {ratio:11.2f}x")

    print("\n" + "=" * 78)
    print("2. АВТОКОРРЕЛЯЦИЯ ДОХОДНОСТЕЙ (плюс = моментум, минус = возврат)")
    print("=" * 78)
    report["autocorr"] = {}
    print(f"{'ТФ':6s} {'лаг1':>8s} {'лаг2':>8s} {'лаг4':>8s} {'лаг8':>8s}")
    for tf in tfs:
        accs = {lag: [] for lag in (1, 2, 4, 8)}
        for rows in data[tf].values():
            r = signed_moves(rows, 1)
            for lag in accs:
                a = autocorr(r, lag)
                if a:
                    accs[lag].append(a)
        if not accs[1]:
            continue
        meds = {lag: round(statistics.median(v), 4) for lag, v in accs.items() if v}
        report["autocorr"][tf] = meds
        print(f"{tf:6s} " + " ".join(f"{meds.get(lag, 0):8.4f}" for lag in (1, 2, 4, 8)))

    if "1h" in data:
        print("\n" + "=" * 78)
        print("3. ПРОФИЛЬ ПО ЧАСАМ UTC (медианное |движение| за час, %)")
        print("=" * 78)
        agg = defaultdict(list)
        for rows in data["1h"].values():
            for h, v in hour_profile(rows).items():
                agg[h].append(v)
        prof = {h: round(statistics.median(v), 4) for h, v in sorted(agg.items())}
        report["hour_profile"] = prof
        for h, v in prof.items():
            bar = "#" * max(1, int(v / max(prof.values()) * 40))
            print(f"  {h:02d}:00  {v:6.3f}%  {bar}")

    print("\n" + "=" * 78)
    print("4. ПРОБНИКИ СТРАТЕГИЙ (медиана по активам, издержки учтены)")
    print("=" * 78)
    kinds = ["momentum", "breakout_long", "breakout_short", "reversion_long"]
    report["probes"] = {}
    print(f"{'ТФ':6s} {'пробник':16s} {'сделок':>7s} {'ожид/сделку':>12s} "
          f"{'попаданий':>10s} {'PF':>6s} {'множитель':>10s} {'просадка':>9s}")
    for tf in tfs:
        for kind in kinds:
            res = []
            for rows in data[tf].values():
                r = probe(rows, kind, cost, look=args.look, hold=args.hold, thr=args.thr)
                if r:
                    res.append(r)
            if not res:
                continue
            m = {
                "trades": int(statistics.median([r["trades"] for r in res])),
                "exp_pct": round(statistics.median([r["exp_pct"] for r in res]), 4),
                "hit_pct": round(statistics.median([r["hit_pct"] for r in res]), 2),
                "pf": round(statistics.median([r["pf"] for r in res if r["pf"]]), 3)
                      if any(r["pf"] for r in res) else None,
                "mult": round(statistics.median([r["mult"] for r in res]), 3),
                "mdd_pct": round(statistics.median([r["mdd_pct"] for r in res]), 2),
                "symbols": len(res),
            }
            report["probes"][f"{tf}:{kind}"] = m
            pf_s = f"{m['pf']:.2f}" if m["pf"] else "  inf"
            print(f"{tf:6s} {kind:16s} {m['trades']:7d} {m['exp_pct']:11.4f}% "
                  f"{m['hit_pct']:9.2f}% {pf_s:>6s} {m['mult']:9.3f}x {m['mdd_pct']:8.2f}%")

    (BASE / "probe_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                            encoding="utf-8")
    print(f"\nСохранено: {BASE/'probe_report.json'}")
    print("\nОграничения: фандинг не учтён, стопы внутрисвечно не разрешаются,")
    print("проскальзывание фиксированное. Пробники — разведка, не готовая стратегия.")


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Разведка intraday на CEX-фьючерсах")
    ap.add_argument("--limit", type=int, default=15, help="число ликвидных перпов")
    ap.add_argument("--days", type=int, default=365, help="глубина истории, дней")
    ap.add_argument("--timeframes", default="15m,1h,4h")
    ap.add_argument("--fee", type=float, default=0.055, help="комиссия на сторону, %")
    ap.add_argument("--slip", type=float, default=0.01, help="проскальзывание на сторону, %")
    ap.add_argument("--maker", action="store_true", help="мейкер-режим: 0.02% на сторону")
    ap.add_argument("--look", type=int, default=24, help="окно сигнала, свечей")
    ap.add_argument("--hold", type=int, default=4, help="удержание, свечей")
    ap.add_argument("--thr", type=float, default=0.05, help="порог падения для reversion")
    ap.add_argument("--proxy", default=None)
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")