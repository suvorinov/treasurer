#!/usr/bin/env python3
"""dd_scan2.py — сбор данных и расчёт окон H-1. Версия 2.1 (финальная).

Источник: публичные дневные свечи бирж через ccxt, без API-ключей.
Вселенная "топ-N" строится на каждую дату по 30-дневному объёму в USDT,
что уменьшает ошибку выжившего по сравнению с текущим списком.

Команды:
  symbols — собрать спот-пары USDT с доступных бирж (сеть);
  prices  — выгрузить дневные свечи по каждому активу (сеть, кэш);
  scan    — посчитать окна: maxDD, кратность, режим BTC (без сети);
  all     — всё по очереди.

Данные: dd2_data/. Мусор (стейблы, обёртки, LST, леверидж) исключается в scan.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import csv
import json
import math
import statistics
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import ccxt.async_support as ccxt

from common import is_junk

VERSION = "2.1"

BASE = Path(__file__).resolve().parent / "dd2_data"
PRICE_DIR = BASE / "prices"
BASE.mkdir(parents=True, exist_ok=True)
PRICE_DIR.mkdir(parents=True, exist_ok=True)

# gate исключён: эндпоинт /spot/currencies недоступен из РФ.
DEFAULT_EXCHANGES = ["bybit", "bingx", "kucoin", "okx"]


def make_exchange(eid: str, proxy: Optional[str]):
    """Создаёт клиент биржи только для публичных данных (ключи не нужны)."""
    cls = getattr(ccxt, eid, None)
    if cls is None:
        return None
    params = {
        "enableRateLimit": True,
        "timeout": 20000,
        "options": {"fetchCurrencies": False, "defaultType": "spot"},
    }
    if proxy:
        params["aiohttp_proxy"] = proxy
    return cls(params)


async def collect_symbols(eids: list[str], proxy: Optional[str]) -> dict:
    """Собирает спот-пары USDT и запоминает, на каких биржах они есть."""
    out: dict[str, dict] = {}
    for eid in eids:
        ex = make_exchange(eid, proxy)
        if ex is None:
            continue
        try:
            markets = await ex.load_markets()
            n = 0
            for sym, m in markets.items():
                if not m.get("spot") or m.get("quote") != "USDT":
                    continue
                if m.get("active") is False:
                    continue
                base = m.get("base") or sym.split("/")[0]
                rec = out.setdefault(base, {"base": base, "symbol": sym, "exchanges": []})
                if eid not in rec["exchanges"]:
                    rec["exchanges"].append(eid)
                n += 1
            print(f"  {eid}: пар USDT {n}")
        except Exception as e:
            print(f"  {eid}: недоступна ({str(e)[:90]})")
        finally:
            await ex.close()
    (BASE / "symbols.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Уникальных базовых активов: {len(out)}")
    return out


async def fetch_daily(eid: str, symbol: str, since_ms: int, proxy: Optional[str]) -> list:
    """Тянет дневные свечи с пагинацией до текущего момента."""
    ex = make_exchange(eid, proxy)
    if ex is None:
        return []
    rows: list = []
    cursor = since_ms
    try:
        while True:
            batch = await ex.fetch_ohlcv(symbol, timeframe="1d", since=cursor, limit=1000)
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
    return rows


async def cmd_prices(args, symbols: dict) -> None:
    """Выгружает дневные свечи по каждому активу, пробует биржи по очереди."""
    since = int(datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc).timestamp() * 1000)
    items = list(symbols.values())
    if args.limit:
        items = items[:args.limit]
    print(f"Активов к загрузке: {len(items)}")
    ok = 0
    for i, rec in enumerate(items, 1):
        base = rec["base"]
        f = PRICE_DIR / f"{base}.json"
        if f.exists() and not args.refresh:
            ok += 1
            continue
        best: list = []
        used = ""
        for eid in rec["exchanges"]:
            rows = await fetch_daily(eid, rec["symbol"], since, args.proxy)
            if len(rows) > len(best):
                best, used = rows, eid
            if len(best) > 900:
                break
        series = {}
        for ts, o, h, l, c, v in best:
            if c and c > 0:
                d = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).date().isoformat()
                series[d] = {"close": float(c), "qvol": float(c) * float(v or 0)}
        f.write_text(json.dumps({"base": base, "exchange": used, "series": series},
                                ensure_ascii=False), encoding="utf-8")
        if series:
            ok += 1
        print(f"  [{i}/{len(items)}] {base:12s} дней={len(series):5d} ({used or 'нет данных'})")
    print(f"Готово. С данными: {ok}/{len(items)}")


def load_all() -> dict[str, dict]:
    """Читает все сохранённые ряды цен."""
    out = {}
    for f in PRICE_DIR.glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        s = d.get("series", {})
        if s:
            out[d["base"]] = s
    return out


def to_sorted(series: dict) -> tuple[list[date], list[float], list[float]]:
    """Преобразует ряд в отсортированные даты, цены и объёмы."""
    ds = sorted(series)
    dates = [date.fromisoformat(x) for x in ds]
    closes = [series[x]["close"] for x in ds]
    vols = [series[x].get("qvol", 0.0) for x in ds]
    return dates, closes, vols


def rolling_mean_prefix(vals: list[float], n: int) -> list[float]:
    """Скользящее среднее через префиксные суммы."""
    pref = [0.0]
    for v in vals:
        pref.append(pref[-1] + v)
    out = []
    for i in range(len(vals)):
        lo = max(0, i - n + 1)
        out.append((pref[i + 1] - pref[lo]) / (i - lo + 1))
    return out


def max_drawdown(closes: list[float]) -> float:
    """Максимальная просадка внутри окна (отрицательное число)."""
    peak = closes[0]
    mdd = 0.0
    for v in closes:
        if v > peak:
            peak = v
        dd = v / peak - 1.0
        if dd < mdd:
            mdd = dd
    return mdd


def percentile(vals: list[float], p: float) -> float:
    """Перцентиль без внешних библиотек."""
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * p
    f, c = math.floor(k), math.ceil(k)
    return s[int(k)] if f == c else s[f] * (c - k) + s[c] * (k - f)


def cmd_scan(args) -> None:
    """Считает окна и агрегаты H-1 с фильтром топ-N по объёму на дату входа."""
    raw = load_all()
    if args.keep_junk:
        data = raw
        dropped = 0
    else:
        data = {b: s for b, s in raw.items() if not is_junk(b)}
        dropped = len(raw) - len(data)
    if not data:
        print("Нет данных. Сначала: symbols и prices.")
        return
    print(f"Загружено рядов: {len(raw)} | исключено мусора: {dropped} | в работе: {len(data)}")
    if "BTC" not in data:
        print("Нет ряда BTC — режим будет unknown.")

    prep = {}
    for base, s in data.items():
        d, c, v = to_sorted(s)
        if len(d) < 120:
            continue
        prep[base] = {"dates": d, "close": c, "vol30": rolling_mean_prefix(v, 30)}

    all_dates = sorted({d for p in prep.values() for d in p["dates"]})
    top_sets: dict[date, set] = {}
    for d in all_dates:
        scores = []
        for base, p in prep.items():
            i = bisect.bisect_right(p["dates"], d) - 1
            if i >= 30:
                scores.append((p["vol30"][i], base))
        scores.sort(reverse=True)
        top_sets[d] = {b for _, b in scores[:args.top]}

    btc = prep.get("BTC")

    def regime(d: date) -> str:
        if not btc:
            return "unknown"
        i = bisect.bisect_right(btc["dates"], d) - 1
        if i < 200:
            return "unknown"
        sma = sum(btc["close"][i - 199:i + 1]) / 200
        return "risk_on" if btc["close"][i] > sma else "risk_off"

    rows = []
    for base, p in prep.items():
        dates, closes = p["dates"], p["close"]
        for i in range(len(dates)):
            start_d = dates[i]
            if base not in top_sets.get(start_d, set()):
                continue
            j = bisect.bisect_left(dates, start_d + timedelta(days=args.window))
            if j >= len(dates):
                break
            seg = closes[i:j + 1]
            if len(seg) < max(60, int(args.window * 0.6)):
                continue
            rows.append({
                "base": base, "start": start_d.isoformat(), "end": dates[j].isoformat(),
                "regime": regime(start_d), "multiple": round(seg[-1] / seg[0], 4),
                "max_dd": round(max_drawdown(seg), 4), "points": len(seg),
            })

    if not rows:
        print("Окон нет. Проверьте, что цены покрывают >= 150 дней.")
        return

    def agg(sub: list[dict]) -> dict:
        if not sub:
            return {}
        dds = [r["max_dd"] for r in sub]
        ms = [r["multiple"] for r in sub]
        n = len(sub)
        return {
            "windows": n,
            "pct_dd_breach": round(100 * sum(1 for x in dds if x <= -args.dd) / n, 2),
            "median_dd": round(statistics.median(dds), 4),
            "p10_dd": round(percentile(dds, 0.10), 4),
            "pct_2x": round(100 * sum(1 for x in ms if x >= 2) / n, 2),
            "pct_3x": round(100 * sum(1 for x in ms if x >= 3) / n, 2),
            "pct_5x": round(100 * sum(1 for x in ms if x >= 5) / n, 2),
            "pct_10x": round(100 * sum(1 for x in ms if x >= 10) / n, 2),
        }

    summary = {
        "version": VERSION, "window_days": args.window, "dd_threshold": args.dd,
        "top_n": args.top, "junk_dropped": dropped,
        "assets_loaded": len(raw), "assets_used": len(prep),
        "all": agg(rows),
        "risk_on": agg([r for r in rows if r["regime"] == "risk_on"]),
        "risk_off": agg([r for r in rows if r["regime"] == "risk_off"]),
    }
    (BASE / "dd_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    with (BASE / "dd_windows.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), delimiter=";")
        w.writeheader()
        w.writerows(rows)

    print(f"\n=== H-1: топ-{args.top} по объёму на дату входа ===")
    print(f"Окно {args.window} дней | порог {args.dd*100:.0f}% | активов {len(prep)}")
    for k, label in (("all", "Все"), ("risk_on", "Risk-on (BTC>200DMA)"), ("risk_off", "Risk-off")):
        a = summary[k]
        if not a:
            continue
        print(f"\n{label}: окон {a['windows']}")
        print(f"  пробой -{args.dd*100:.0f}%: {a['pct_dd_breach']}%")
        print(f"  медианная maxDD {a['median_dd']*100:.1f}% | худший дециль {a['p10_dd']*100:.1f}%")
        print(f"  P(2x)={a['pct_2x']}%  P(3x)={a['pct_3x']}%  P(5x)={a['pct_5x']}%  P(10x)={a['pct_10x']}%")
    print(f"\nФайлы: {BASE/'dd_summary.json'} , {BASE/'dd_windows.csv'}")


async def main_async(args) -> None:
    """Асинхронная часть: symbols и prices."""
    if args.cmd in ("symbols", "all"):
        symbols = await collect_symbols(args.exchanges.split(","), args.proxy)
    else:
        symbols = json.loads((BASE / "symbols.json").read_text(encoding="utf-8"))
    if args.cmd in ("prices", "all"):
        await cmd_prices(args, symbols)
    if args.cmd in ("scan", "all"):
        cmd_scan(args)


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description=f"H-1 v{VERSION}: просадки через публичные klines")
    sub = ap.add_subparsers(dest="cmd", required=True)
    today = date.today()
    for name in ("symbols", "prices", "scan", "all"):
        p = sub.add_parser(name)
        p.add_argument("--start", default=(today - timedelta(days=3 * 365)).isoformat())
        p.add_argument("--exchanges", default=",".join(DEFAULT_EXCHANGES))
        p.add_argument("--proxy", default=None)
        p.add_argument("--limit", type=int, default=0)
        p.add_argument("--refresh", action="store_true")
        p.add_argument("--window", type=int, default=150)
        p.add_argument("--dd", type=float, default=0.30)
        p.add_argument("--top", type=int, default=100)
        p.add_argument("--keep-junk", action="store_true", help="не исключать мусор (для сравнения)")
    args = ap.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")