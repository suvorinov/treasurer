#!/usr/bin/env python3
"""Инкрементальное обновление дневных свечей в dd2_data/prices.

Обновляет только последние N дней для выбранной вселенной (top-qvol + watchlist
из actions/plan/attractiveness). Это ускоряет ежедневный refresh без полной
перезагрузки всей истории.

Запуск: cd research && ../.venv/bin/python dd_update_candles.py --days 7 --top 120
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ccxt.async_support as ccxt

from common import is_junk

BASE = Path(__file__).resolve().parent / "dd2_data"
PRICE_DIR = BASE / "prices"
SYMBOLS = BASE / "symbols.json"
DEFAULT_EXCHANGES = ["bybit", "bingx", "kucoin", "okx"]


def load_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def universe(top: int) -> list[str]:
    bases: list[str] = []
    for name, key in (("dd_alts_attractiveness.json", "top"), ("dd_alts_actions.json", "buy"), ("dd_alts_actions.json", "exit"), ("dd_alts_plan.json", "candidates")):
        d = load_json(BASE / name, {})
        rows = d.get(key, []) if isinstance(d, dict) else []
        for r in rows if isinstance(rows, list) else []:
            if isinstance(r, dict) and r.get("base"):
                bases.append(str(r["base"]))
    # dedupe preserving order
    out = []
    seen = set()
    for b in bases:
        if b in seen or is_junk(b):
            continue
        seen.add(b)
        out.append(b)
    if len(out) < top:
        syms = load_json(SYMBOLS, {})
        for b in syms.keys():
            if b in seen or is_junk(b):
                continue
            seen.add(b)
            out.append(b)
            if len(out) >= top:
                break
    return out[:top]


def make_exchange(eid: str, proxy: str | None):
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


async def fetch_daily(eid: str, symbol: str, since_ms: int, proxy: str | None) -> list:
    ex = make_exchange(eid, proxy)
    if ex is None:
        return []
    rows = []
    cursor = since_ms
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
            if len(batch) < 2 or last <= cursor or len(batch) < 1000:
                break
            cursor = last + 86_400_000
    finally:
        try:
            await asyncio.wait_for(ex.close(), timeout=10)
        except Exception:
            pass
    return rows


async def update_one(base: str, rec: dict, since_ms: int, proxy: str | None) -> tuple[str, bool, str]:
    path = PRICE_DIR / f"{base}.json"
    old = load_json(path, {"base": base, "exchange": "", "series": {}})
    series = old.get("series") if isinstance(old.get("series"), dict) else {}
    best = []
    used = ""
    for eid in rec.get("exchanges", DEFAULT_EXCHANGES):
        rows = await fetch_daily(eid, rec.get("symbol", f"{base}/USDT"), since_ms, proxy)
        if len(rows) > len(best):
            best, used = rows, eid
        if len(best) >= 2:
            break
    if not best:
        return base, False, "no_data"
    changed = 0
    for ts, o, h, l, c, v in best:
        if c and c > 0:
            d = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).date().isoformat()
            prev = series.get(d)
            row = {
                "open": float(o or c), "high": float(h or c), "low": float(l or c),
                "close": float(c), "qvol": float(c) * float(v or 0),
            }
            if prev != row:
                series[d] = row
                changed += 1
    out = {"base": base, "exchange": used or old.get("exchange", ""), "series": series}
    atomic = path.with_suffix(".json.tmp")
    atomic.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    os_replace(atomic, path)
    return base, changed > 0, f"days+={changed}"


def os_replace(src: Path, dst: Path):
    import os
    os.replace(src, dst)


async def main_async(args) -> int:
    symbols = load_json(SYMBOLS, {})
    bases = universe(args.top)
    since = datetime.now(timezone.utc) - timedelta(days=args.days)
    since_ms = int(since.timestamp() * 1000)
    ok = changed = 0
    for i, base in enumerate(bases, 1):
        rec = symbols.get(base) if isinstance(symbols.get(base), dict) else {"symbol": f"{base}/USDT", "exchanges": DEFAULT_EXCHANGES}
        b, ch, msg = await update_one(base, rec, since_ms, args.proxy)
        ok += 1 if msg != "no_data" else 0
        changed += 1 if ch else 0
        if i % 20 == 0 or i == len(bases):
            print(f"[{i}/{len(bases)}] {b}: {msg}")
    print(f"updated={changed} ok={ok} total={len(bases)} since={since.date().isoformat()}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Incremental candle update for research")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--top", type=int, default=120)
    ap.add_argument("--proxy", default=None)
    args = ap.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
