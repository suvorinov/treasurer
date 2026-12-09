#!/usr/bin/env python3
"""dd_scan2.py — сбор данных с бирж и расчёт окон. Версия 3.0.

Команды:
  symbols — список спот-пар USDT с доступных бирж;
  prices  — дневные свечи по каждому активу (--update докачивает только новое);
  enrich  — дотягивает максимумы/минимумы дня (нужны для стопов);
  scan    — скользящие окна: множитель, просадка, режим;
  all     — всё по очереди.
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import csv
import json
import statistics
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from dd_common import (BASE, PRICE_DIR, Market, add_common_args, is_junk,
                       percentile, resolve)

DEFAULT_EXCHANGES = ["bybit", "bingx", "kucoin", "okx"]


def make_exchange(eid: str, proxy: Optional[str]):
    """Клиент биржи только для публичных данных."""
    import ccxt.async_support as ccxt
    cls = getattr(ccxt, eid, None)
    if cls is None:
        return None
    params = {"enableRateLimit": True, "timeout": 20000,
              "options": {"fetchCurrencies": False, "defaultType": "spot"}}
    if proxy:
        params["aiohttp_proxy"] = proxy
    return cls(params)


async def fetch_ohlcv(eid: str, symbol: str, since_ms: int, proxy: Optional[str]) -> list:
    """Дневные свечи с пагинацией и жёстким таймаутом на запрос/закрытие."""
    ex = make_exchange(eid, proxy)
    if ex is None:
        return []
    rows, cursor = [], since_ms
    try:
        while True:
            try:
                batch = await asyncio.wait_for(
                    ex.fetch_ohlcv(symbol, timeframe="1d", since=cursor, limit=1000),
                    timeout=30)
            except Exception:
                break
            if not batch:
                break
            rows.extend(batch)
            last = batch[-1][0]
            if len(batch) < 2 or last <= cursor:
                break
            cursor = last + 86_400_000
            if len(batch) < 1000:
                break
    finally:
        try:
            await asyncio.wait_for(ex.close(), timeout=10)
        except Exception:
            pass
    return rows


async def cmd_symbols(args) -> dict:
    """Собирает спот-пары USDT."""
    out: dict[str, dict] = {}
    for eid in args.exchanges.split(","):
        ex = make_exchange(eid, args.proxy)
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
    print(f"Уникальных активов: {len(out)}")
    return out


def _load_json(name: str) -> dict:
    path = BASE / name
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _liquidity(rec: dict, days: int = 30) -> float:
    """Средний qvol за последние дни по уже сохранённому ряду."""
    path = PRICE_DIR / f"{rec.get('base')}.json"
    if not path.is_file():
        return 0.0
    try:
        series = json.loads(path.read_text(encoding="utf-8")).get("series", {})
        keys = sorted(series)[-days:]
        if not keys:
            return 0.0
        return sum(float(series[k].get("qvol", 0) or 0) for k in keys) / len(keys)
    except Exception:
        return 0.0


def _update_universe(items: list[dict], symbols: dict, top: int) -> list[dict]:
    """Топ по ликвидности + текущие кандидаты/план, чтобы не тянуть все 1200 монет."""
    selected: list[dict] = []
    seen: set[str] = set()

    def add(rec: dict | None) -> None:
        base = str((rec or {}).get("base") or "")
        if base and base not in seen:
            seen.add(base)
            selected.append(rec)

    for name, keys in (("dd_today.json", ("candidates", "watch")),
                       ("dd_alts_actions.json", ("buy", "exit")),
                       ("dd_alts_plan.json", ("candidates",))):
        data = _load_json(name)
        for key in keys:
            rows = data.get(key)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, dict):
                    add(symbols.get(str(row.get("base"))))

    ranked = sorted(items, key=_liquidity, reverse=True)
    for rec in ranked[:max(50, top * 2)]:
        add(rec)
    return selected


async def cmd_prices(args, symbols: dict) -> None:
    """Загружает или докачивает дневные свечи."""
    items = list(symbols.values())
    if args.limit:
        items = items[:args.limit]
    elif args.update and args.top:
        items = _update_universe(items, symbols, args.top)
    default_since = int(datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc).timestamp() * 1000)
    print(f"Активов к обработке: {len(items)} | режим {'докачка' if args.update else 'полная'}")
    ok = 0
    for i, rec in enumerate(items, 1):
        base = rec["base"]
        f = PRICE_DIR / f"{base}.json"
        series = {}
        since = default_since
        if f.exists():
            old = json.loads(f.read_text(encoding="utf-8"))
            series = old.get("series", {})
            if args.update and series:
                last = max(series)
                since = int(datetime.fromisoformat(last).replace(tzinfo=timezone.utc).timestamp() * 1000)
            elif not args.refresh:
                ok += 1
                continue
        best, used = [], ""
        for eid in rec["exchanges"]:
            rows = await fetch_ohlcv(eid, rec["symbol"], since, args.proxy)
            if len(rows) > len(best):
                best, used = rows, eid
            if len(best) > 900 or (args.update and best):
                break
        added = 0
        for ts, o, h, l, c, v in best:
            if c and c > 0:
                k = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).date().isoformat()
                series[k] = {"close": float(c), "high": float(h),
                             "low": float(l), "qvol": float(c) * float(v or 0)}
                added += 1
        f.write_text(json.dumps({"base": base, "exchange": used, "series": series},
                                ensure_ascii=False), encoding="utf-8")
        if series:
            ok += 1
        print(f"  [{i}/{len(items)}] {base:12s} всего={len(series):5d} +{added}")
    print(f"Готово. С данными: {ok}/{len(items)}")


async def cmd_enrich(args, symbols: dict) -> None:
    """Дотягивает high/low, если их нет."""
    files = sorted(PRICE_DIR.glob("*.json"))
    if args.limit:
        files = files[:args.limit]
    since = int(datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc).timestamp() * 1000)
    done = 0
    for i, f in enumerate(files, 1):
        d = json.loads(f.read_text(encoding="utf-8"))
        s = d.get("series", {})
        if not s or all("high" in v for v in s.values()):
            done += 1
            continue
        rec = symbols.get(d["base"])
        if not rec:
            continue
        best = []
        for eid in rec["exchanges"]:
            rows = await fetch_ohlcv(eid, rec["symbol"], since, args.proxy)
            if len(rows) > len(best):
                best = rows
            if len(best) > 900:
                break
        added = 0
        for ts, o, h, l, c, v in best:
            k = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).date().isoformat()
            if k in s:
                s[k]["high"] = float(h)
                s[k]["low"] = float(l)
                added += 1
        if added:
            f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            done += 1
        print(f"  [{i}/{len(files)}] {d['base']:12s} +{added}")
    print(f"Обогащено: {done}")


def cmd_scan(args) -> None:
    """Скользящие окна: множитель, максимальная просадка, режим."""
    import json as _j
    raw = {}
    for f in PRICE_DIR.glob("*.json"):
        d = _j.loads(f.read_text(encoding="utf-8"))
        if not is_junk(d["base"]) and d.get("series"):
            raw[d["base"]] = d["series"]
    window = args.window or args.horizon
    prep = {}
    for b, s in raw.items():
        ds = sorted(s)
        if len(ds) < 120:
            continue
        dates = [date.fromisoformat(x) for x in ds]
        close = [s[x]["close"] for x in ds]
        qvol = [s[x].get("qvol", 0.0) for x in ds]
        pref = [0.0]
        for v in qvol:
            pref.append(pref[-1] + v)
        v30 = [None] * len(ds)
        for i in range(len(ds)):
            if i >= 30:
                v30[i] = (pref[i + 1] - pref[i - 29]) / 30
        prep[b] = {"dates": dates, "close": close, "v30": v30}
    if "BTC" not in prep:
        print("Нет BTC.")
        return
    cal = prep["BTC"]["dates"]
    top = {}
    for d in cal:
        sc = []
        for b, p in prep.items():
            i = bisect.bisect_right(p["dates"], d) - 1
            if i >= 30 and p["v30"][i] and p["v30"][i] >= args.min_qvol:
                sc.append((p["v30"][i], b))
        sc.sort(reverse=True)
        top[d] = {b for _, b in sc[:args.top]}
    bc = prep["BTC"]["close"]
    pref = [0.0]
    for x in bc:
        pref.append(pref[-1] + x)
    btc200 = {}
    for i, d in enumerate(cal):
        if i >= 199:
            btc200[d] = bc[i] / ((pref[i + 1] - pref[i - 199]) / 200) - 1

    rows = []
    for b, p in prep.items():
        dates, close = p["dates"], p["close"]
        for i in range(len(dates)):
            sd = dates[i]
            if b not in top.get(sd, set()):
                continue
            j = bisect.bisect_left(dates, sd + timedelta(days=window))
            if j >= len(dates):
                break
            seg = close[i:j + 1]
            if len(seg) < max(60, int(window * 0.6)):
                continue
            peak, mdd = seg[0], 0.0
            for v in seg:
                peak = max(peak, v)
                mdd = min(mdd, v / peak - 1)
            v = btc200.get(sd)
            reg = "unknown" if v is None else ("risk_on" if v > 0 else "risk_off")
            rows.append({"base": b, "start": sd.isoformat(), "end": dates[j].isoformat(),
                         "regime": reg, "multiple": round(seg[-1] / seg[0], 4),
                         "max_dd": round(mdd, 4), "points": len(seg)})
    if not rows:
        print("Окон нет.")
        return
    with (BASE / "dd_windows.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), delimiter=";")
        w.writeheader()
        w.writerows(rows)

    def agg(sub):
        if not sub:
            return {}
        ms = [r["multiple"] for r in sub]
        dds = [r["max_dd"] for r in sub]
        n = len(sub)
        return {"windows": n,
                "mean": round(statistics.mean(ms), 4),
                "median": round(statistics.median(ms), 4),
                "p_goal": round(100 * sum(1 for x in ms if x >= args.goal) / n, 2),
                "p_loss": round(100 * sum(1 for x in ms if x < 1) / n, 2),
                "breach_pct": round(100 * sum(1 for x in dds if x <= -0.30) / n, 2),
                "median_dd": round(statistics.median(dds), 4),
                "dd90": round(percentile(dds, 0.10), 4)}
    summary = {"window_days": window, "goal": args.goal, "amount": args.amount,
               "assets": len(prep), "all": agg(rows),
               "risk_on": agg([r for r in rows if r["regime"] == "risk_on"]),
               "risk_off": agg([r for r in rows if r["regime"] == "risk_off"])}
    (BASE / "dd_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n=== ОКНА {window} дней, цель {args.goal:g}x ===")
    for k, lab in (("all", "Все"), ("risk_on", "BTC выше 200DMA"), ("risk_off", "BTC ниже 200DMA")):
        a = summary[k]
        if a:
            print(f"{lab:20s} окон {a['windows']:6d} средний {a['mean']:.3f} "
                  f"P(цель)={a['p_goal']:.2f}% пробой30={a['breach_pct']:.2f}% "
                  f"медДД={a['median_dd']*100:.1f}%")
    print(f"Файлы: {BASE/'dd_windows.csv'}, {BASE/'dd_summary.json'}")


async def main_async(args) -> None:
    """Асинхронная часть."""
    sym_file = BASE / "symbols.json"
    if args.cmd in ("symbols", "all"):
        symbols = await cmd_symbols(args)
    else:
        symbols = json.loads(sym_file.read_text(encoding="utf-8")) if sym_file.exists() else {}
    if args.cmd in ("prices", "all"):
        await cmd_prices(args, symbols)
    if args.cmd in ("enrich", "all"):
        await cmd_enrich(args, symbols)
    if args.cmd in ("scan", "all"):
        cmd_scan(args)


def main() -> None:
    """CLI."""
    ap = argparse.ArgumentParser(description="Сбор данных и окна")
    sub = ap.add_subparsers(dest="cmd", required=True)
    today = date.today()
    for name in ("symbols", "prices", "enrich", "scan", "all"):
        p = sub.add_parser(name)
        add_common_args(p)
        p.add_argument("--start", default=(today - timedelta(days=3 * 365)).isoformat())
        p.add_argument("--exchanges", default=",".join(DEFAULT_EXCHANGES))
        p.add_argument("--proxy", default=None)
        p.add_argument("--limit", type=int, default=0)
        p.add_argument("--refresh", action="store_true")
        p.add_argument("--update", action="store_true", help="докачать только новое")
    args = ap.parse_args()
    asyncio.run(main_async(args))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")
