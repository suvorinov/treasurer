#!/usr/bin/env python3
"""Live-радар крипты и альтов на публичных данных CEX.

Скрипт не требует ключей и не выставляет ордера. Он выбирает топ-N USDT-перпов
по суточному обороту, считает импульс на 1m/5m/15m/1h, объёмные аномалии,
волатильность, funding/open interest (best-effort), кросс-биржевой спред и
публикует компактный JSON для терминала.

Режимы запуска:
  .venv/bin/python scripts/crypto_live.py
      один снимок (удобно для cron раз в минуту);

  .venv/bin/python scripts/crypto_live.py --loop --interval 15 --duration 50
      короткоживущий цикл: тикеры обновляются каждые 15 секунд, 1m-бары —
      раз в минуту, funding/OI — раз в 5 минут. Такой режим удобно запускать
      из cron каждую минуту, не поднимая постоянный демон.

Публикация: data/research/latest/crypto_radar.json (atomic replace).
Приложение читает только этот файл и не импортирует скрипт.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import math
import os
import re
import statistics
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import ccxt.async_support as ccxt

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "scripts" / "intraday_data"
CACHE = BASE / "crypto_live_cache.json"
LOCK = BASE / "crypto_live.lock"
LATEST = ROOT / "data" / "research" / "latest"
OUT_NAME = "crypto_radar.json"
TTL_SEC = 90
DERIV_MAX_AGE = 900

STABLE = {
    "USDT", "USDC", "DAI", "FDUSD", "TUSD", "BUSD", "USDE", "PYUSD", "USDP",
    "RLUSD", "USDD", "USD1", "EURC", "EURT", "XAUT", "PAXG",
}
NOT_CRYPTO = {
    "NVDA", "SKHYNIX", "SNDK", "SOXL", "SOXS", "XAG", "XAU", "KORU",
    "AAPL", "TSLA", "MSFT", "AMD", "PLTR", "COIN", "MSTR",
    "AMZN", "GOOG", "META", "NFLX", "BABA", "INTC", "ORCL", "CRM",
    "UBER", "LLY", "JPM", "GS", "BRK", "V", "MA", "WMT", "COST",
    "KO", "PEP", "XOM", "CVX", "GLD", "SLV", "USO", "UNG",
    "TLT", "IEF", "HYG", "LQD", "EFA", "EEM", "FXI", "EWZ",
    "EWJ", "ARKK", "IBIT", "GBTC", "ETHE", "FBTC", "BITO", "SPY", "QQQ",
}
LEVERAGED = re.compile(r"(?:3L|3S|5L|5S)$")
TOKENIZED = re.compile(r"(?:GOLD|OIL|SPX|NAS|DJI)$")

CAVEATS = [
    "Публичные данные CEX, без ключей и без ордеров: это мониторинг, а не сигнал.",
    "1m-бары обновляются раз в минуту; на тонких альтах возможны пропуски и выбросы.",
    "Funding annualized — оценка из текущей ставки (8ч), а не гарантия будущей доходности.",
    "Кросс-биржевой спред валовый, без комиссий, задержек перевода и ликвидности стакана.",
    "OI и funding обновляются best-effort: у части пар биржа может не отдавать поля.",
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def read_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def atomic_write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def make_exchange(eid: str, timeout_ms: int, proxy: str | None):
    cls = getattr(ccxt, eid, None)
    if cls is None:
        return None
    params: dict[str, Any] = {
        "enableRateLimit": True,
        "timeout": timeout_ms,
        "options": {"defaultType": "swap", "fetchCurrencies": False},
    }
    if proxy:
        params["aiohttp_proxy"] = proxy
    return cls(params)


def is_crypto_market(market: dict, base: str) -> bool:
    if not market.get("swap") or market.get("quote") != "USDT":
        return False
    if market.get("active") is False or market.get("linear") is False:
        return False
    info = market.get("info") if isinstance(market.get("info"), dict) else {}
    symbol_type = str(info.get("symbolType") or "").strip().lower()
    if symbol_type in {"stock", "etf", "commodity", "forex"}:
        return False
    if not base or base in STABLE or base in NOT_CRYPTO:
        return False
    if LEVERAGED.search(base) or TOKENIZED.search(base):
        return False
    return True


def pick_universe(ex, tickers: dict, top: int) -> list[dict]:
    """Топ USDT-перпов по суточному обороту, без стейблов и токенизированных активов."""
    rows: list[dict] = []
    for symbol, ticker in tickers.items():
        market = ex.markets.get(symbol) or {}
        base = str(market.get("base") or symbol.split("/")[0]).upper()
        if not is_crypto_market(market, base):
            continue
        qvol = num(ticker.get("quoteVolume"))
        if qvol <= 0:
            continue
        rows.append({"symbol": symbol, "base": base, "qvol": qvol, "ticker": ticker})
    rows.sort(key=lambda row: row["qvol"], reverse=True)
    return rows[: max(1, top)]


def ticker_price(ticker: dict) -> float:
    last = num(ticker.get("last"))
    bid, ask = num(ticker.get("bid")), num(ticker.get("ask"))
    if last > 0:
        return last
    if bid > 0 and ask > 0:
        return (bid + ask) / 2.0
    return 0.0


def completed_bars(bars: list) -> list:
    """Оставляет только закрытые 1m-свечи (последняя может быть неполной)."""
    now_ms = int(time.time() * 1000)
    out = []
    for bar in bars or []:
        if not isinstance(bar, (list, tuple)) or len(bar) < 6:
            continue
        if num(bar[4]) <= 0:
            continue
        if int(num(bar[0])) + 60_000 <= now_ms:
            out.append(bar)
    return out


def ret_pct(price: float, closes: list[float], back: int) -> float | None:
    if price <= 0 or len(closes) < back:
        return None
    base = closes[-back]
    if base <= 0:
        return None
    return round((price / base - 1.0) * 100.0, 3)


def volume_z(bars: list, window: int = 15) -> float | None:
    """Z-score объёма последних 15 закрытых минут к предыдущим окнам."""
    vols = [num(bar[5]) for bar in bars]
    if len(vols) < window * 5:
        return None
    sums = [sum(vols[i:i + window])
            for i in range(0, len(vols) - window + 1, window)]
    if len(sums) < 5:
        return None
    history = sums[-12:-1]
    if len(history) < 4:
        return None
    mean = statistics.fmean(history)
    std = statistics.pstdev(history)
    if std <= 0:
        return 0.0
    return round((sums[-1] - mean) / std, 2)


def vol_1h_pct(bars: list, look: int = 60) -> float | None:
    """Ожидаемый 1h-размах: std лог-доходностей за последний час."""
    closes = [num(bar[4]) for bar in bars if num(bar[4]) > 0]
    if len(closes) < 20:
        return None
    rets = []
    for i in range(max(1, len(closes) - look), len(closes)):
        if closes[i - 1] > 0 and closes[i] > 0:
            rets.append(math.log(closes[i] / closes[i - 1]))
    if len(rets) < 10:
        return None
    return round(statistics.pstdev(rets) * math.sqrt(len(rets)) * 100.0, 2)


def spread_bps(bid: float, ask: float) -> float | None:
    if bid <= 0 or ask <= 0 or ask < bid:
        return None
    mid = (bid + ask) / 2.0
    return round((ask - bid) / mid * 10_000.0, 1) if mid > 0 else None


def cross_spread(primary: dict, secondary: dict) -> tuple[float | None, str]:
    """Лучший валовый кросс-спред по bid/ask двух бирж и направление."""
    pb, pa = num(primary.get("bid")), num(primary.get("ask"))
    sb, sa = num(secondary.get("bid")), num(secondary.get("ask"))
    if min(pb, pa, sb, sa) <= 0:
        return None, ""
    buy_primary = (sb - pa) / pa * 10_000.0
    buy_secondary = (pb - sa) / sa * 10_000.0
    if buy_primary >= buy_secondary:
        return round(buy_primary, 1), "primary"
    return round(buy_secondary, 1), "secondary"


async def fetch_bars(ex, symbols: list[str], pause: float, limit: int = 121,
                     concurrency: int = 6) -> tuple[dict, list[str]]:
    """Скачивает 1m-свечи с ограниченной конкурентностью."""
    out: dict[str, list] = {}
    errors: list[str] = []
    sem = asyncio.Semaphore(max(1, concurrency))

    async def one(symbol: str) -> None:
        async with sem:
            try:
                bars = await ex.fetch_ohlcv(symbol, timeframe="1m", limit=limit)
                if bars:
                    out[symbol] = bars
            except Exception as exc:  # noqa: BLE001 — биржа может ответить чем угодно
                errors.append(f"{symbol}: bars {str(exc)[:80]}")
            finally:
                if pause > 0:
                    await asyncio.sleep(pause)

    await asyncio.gather(*(one(symbol) for symbol in symbols))
    return out, errors


async def update_derivatives(ex, selected: list[dict], cache: dict, ttl: int,
                             pause: float, top: int,
                             concurrency: int = 5) -> list[str]:
    """Funding и open interest для верхушки по обороту; кэш живёт между запусками."""
    now = time.time()
    errors: list[str] = []
    due = []
    for item in selected[:max(0, top)]:
        entry = cache.get(item["symbol"])
        if not isinstance(entry, dict):
            entry = {}
        if now - num(entry.get("ts")) < ttl:
            continue
        due.append(item)
    sem = asyncio.Semaphore(max(1, concurrency))

    async def one(item: dict) -> None:
        symbol = item["symbol"]
        entry = cache.get(symbol)
        if not isinstance(entry, dict):
            entry = {}
        async with sem:
            funding_rate = None
            oi_value = None
            oi_kind = ""
            try:
                funding = await ex.fetch_funding_rate(symbol)
                rate = funding.get("fundingRate")
                funding_rate = None if rate is None else num(rate)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{symbol}: funding {str(exc)[:60]}")
            try:
                oi = await ex.fetch_open_interest(symbol)
                amount = num(oi.get("openInterestAmount"))
                value = num(oi.get("openInterestValue"))
                if amount > 0:
                    oi_value, oi_kind = amount, "amount"
                elif value > 0:
                    oi_value, oi_kind = value, "value"
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{symbol}: oi {str(exc)[:60]}")

            if funding_rate is not None:
                entry["funding_rate"] = funding_rate
                entry["funding_ann_pct"] = round(funding_rate * 3 * 365 * 100.0, 2)
            if oi_value is not None:
                history = entry.get("oi_hist")
                if not isinstance(history, list) or entry.get("oi_kind") != oi_kind:
                    history = []
                history.append([int(now), oi_value])
                entry["oi_hist"] = history[-30:]
                entry["oi"] = oi_value
                entry["oi_kind"] = oi_kind
            entry["ts"] = now
            cache[symbol] = entry
            if pause > 0:
                await asyncio.sleep(pause)

    await asyncio.gather(*(one(item) for item in due))
    return errors


def oi_change_1h(entry: dict, now: float) -> float | None:
    history = entry.get("oi_hist")
    if not isinstance(history, list) or len(history) < 2:
        return None
    points = [(num(p[0]), num(p[1])) for p in history
              if isinstance(p, (list, tuple)) and len(p) == 2]
    points = [(ts, value) for ts, value in points if ts > 0 and value > 0]
    if len(points) < 2:
        return None
    current_ts, current = points[-1]
    target = current_ts - 3600
    old = None
    for ts, value in points:
        if ts <= target:
            old = (ts, value)
    if old is None:
        first_ts, first_value = points[0]
        if current_ts - first_ts >= 2400:  # хотя бы 40 минут истории
            old = (first_ts, first_value)
    if not old or old[1] <= 0:
        return None
    return round((current / old[1] - 1.0) * 100.0, 2)


def build_rows(selected: list[dict], bars_map: dict, secondary: dict,
               deriv_cache: dict, primary_name: str, secondary_name: str) -> list[dict]:
    rows: list[dict] = []
    now = time.time()
    for rank, item in enumerate(selected, 1):
        symbol, base, ticker = item["symbol"], item["base"], item["ticker"]
        price = ticker_price(ticker)
        bars = completed_bars(bars_map.get(symbol) or [])
        closes = [num(bar[4]) for bar in bars if num(bar[4]) > 0]
        if price <= 0:
            if not closes:
                continue
            price = closes[-1]

        bid, ask = num(ticker.get("bid")), num(ticker.get("ask"))
        hi15 = max((num(bar[2]) for bar in bars[-15:] if num(bar[2]) > 0), default=None)
        lo15 = min((num(bar[3]) for bar in bars[-15:] if num(bar[3]) > 0), default=None)
        ret_1m = ret_pct(price, closes, 1)
        ret_5m = ret_pct(price, closes, 5)
        ret_15m = ret_pct(price, closes, 15)
        ret_1h = ret_pct(price, closes, 60)
        volz = volume_z(bars)
        vol1h = vol_1h_pct(bars)

        x_spread, x_side = (None, "")
        sec = secondary.get(symbol)
        if isinstance(sec, dict):
            x_spread, x_side = cross_spread(ticker, sec)
        x_route = ""
        if x_spread is not None:
            x_route = (f"{primary_name}→{secondary_name}" if x_side == "primary"
                       else f"{secondary_name}→{primary_name}")

        entry = deriv_cache.get(symbol)
        entry = entry if isinstance(entry, dict) else {}
        if entry and now - num(entry.get("ts")) > DERIV_MAX_AGE:
            entry = {}
        funding_ann = entry.get("funding_ann_pct")
        funding_ann = None if funding_ann is None else round(num(funding_ann), 2)
        oi_change = oi_change_1h(entry, now)

        row: dict[str, Any] = {
            "rank": rank,
            "symbol": symbol,
            "base": base,
            "exchange": primary_name,
            "price": round(price, 8),
            "change_24h_pct": round(num(ticker.get("percentage")), 2)
            if ticker.get("percentage") is not None else None,
            "ret_1m_pct": ret_1m,
            "ret_5m_pct": ret_5m,
            "ret_15m_pct": ret_15m,
            "ret_1h_pct": ret_1h,
            "qvol_24h_m": round(item["qvol"] / 1_000_000.0, 2),
            "vol_z": volz,
            "vol_1h_pct": vol1h,
            "spread_bps": spread_bps(bid, ask),
            "x_spread_bps": x_spread,
            "x_route": x_route,
            "funding_ann_pct": funding_ann,
            "oi_change_1h_pct": oi_change,
            "rs_btc_1h_pct": None,
            "tags": [],
        }

        tags: list[str] = []
        if volz is not None and volz >= 2.0:
            tags.append("volume_spike")
        if ret_15m is not None and hi15 and price >= hi15 and ret_15m >= 0.5:
            tags.append("breakout")
        if ret_15m is not None and ret_15m <= -1.5 and (volz or 0.0) >= 1.0:
            tags.append("dump")
        if funding_ann is not None and abs(funding_ann) >= 30.0:
            tags.append("high_funding")
        if oi_change is not None and oi_change >= 5.0:
            tags.append("oi_spike")
        if x_spread is not None and x_spread >= 10.0:
            tags.append("wide_spread")
        row["tags"] = tags

        rows.append(row)

    btc = next((row for row in rows if row["base"] == "BTC"), None)
    btc_1h = btc.get("ret_1h_pct") if btc else None
    for row in rows:
        ret_1h = row.get("ret_1h_pct")
        if ret_1h is not None and btc_1h is not None:
            row["rs_btc_1h_pct"] = round(ret_1h - btc_1h, 2)
            if row["rs_btc_1h_pct"] >= 1.0:
                row["tags"].append("rs_strong")
    return rows


def summarize(rows: list[dict], btc_1h: float | None) -> dict:
    changes = [row["change_24h_pct"] for row in rows
               if row.get("change_24h_pct") is not None]
    rets_1h = [row["ret_1h_pct"] for row in rows
               if row.get("ret_1h_pct") is not None]
    adv = sum(1 for value in changes if value > 0)
    dec = sum(1 for value in changes if value < 0)
    tags = Counter(tag for row in rows for tag in row.get("tags", []))

    def best(key: str, reverse: bool):
        pool = [row for row in rows if row.get(key) is not None]
        if not pool:
            return None
        row = (max if reverse else min)(pool, key=lambda item: item[key])
        return {"base": row["base"], "value": row[key]}

    return {
        "count": len(rows),
        "advancers": adv,
        "decliners": dec,
        "breadth_pct": round(adv / (adv + dec) * 100.0, 1) if adv + dec else None,
        "median_1h_pct": round(statistics.median(rets_1h), 2) if rets_1h else None,
        "btc_1h_pct": btc_1h,
        "volume_spikes": tags.get("volume_spike", 0),
        "breakouts": tags.get("breakout", 0),
        "dumps": tags.get("dump", 0),
        "high_funding": tags.get("high_funding", 0),
        "oi_spikes": tags.get("oi_spike", 0),
        "best_15m": best("ret_15m_pct", True),
        "worst_15m": best("ret_15m_pct", False),
    }


def publish(rows: list[dict], summary: dict, args, meta: dict) -> None:
    btc_1h = summary.get("btc_1h_pct")
    data = {
        "as_of": now_iso(),
        "built_at": now_iso(),
        "mode": meta.get("mode", "live"),
        "ttl_sec": TTL_SEC,
        "primary": args.primary,
        "secondary": args.secondary,
        "top": args.top,
        "rows": rows,
        "summary": summary,
        "meta": meta,
        "caveats": CAVEATS,
    }
    atomic_write(LATEST / OUT_NAME, data)
    if not args.quiet:
        print(f"crypto_live: {len(rows)} rows · {data['mode']} · "
              f"BTC 1h {btc_1h if btc_1h is not None else '—'}% · "
              f"tags {summary.get('volume_spikes', 0)}/{summary.get('breakouts', 0)}/"
              f"{summary.get('dumps', 0)} → {LATEST / OUT_NAME}", flush=True)


async def run_cycle(args, state: dict, primary_ex, secondary_ex) -> bool:
    started = time.time()
    try:
        tickers = await primary_ex.fetch_tickers()
    except Exception as exc:  # noqa: BLE001
        print(f"crypto_live: primary tickers failed: {str(exc)[:140]}", flush=True)
        return False

    selected = pick_universe(primary_ex, tickers, args.top)
    if len(selected) < args.min_rows:
        print(f"crypto_live: мало пар в универсуме ({len(selected)})", flush=True)
        return False

    secondary: dict = {}
    secondary_error = ""
    if secondary_ex is not None:
        try:
            secondary = await secondary_ex.fetch_tickers()
        except Exception as exc:  # noqa: BLE001
            secondary_error = str(exc)[:100]

    now = time.time()
    bars_symbols = [item["symbol"] for item in selected]
    bars_due = now - num(state.get("bars_at")) >= args.bars_every
    bars_missing = any(symbol not in state["bars"] for symbol in bars_symbols)
    if bars_due or bars_missing:
        bars, bars_errors = await fetch_bars(
            primary_ex, bars_symbols, args.pause, args.bar_limit, args.concurrency)
        state["bars"].update(bars)
        state["bars_at"] = now
        state["bars_errors"] = bars_errors
    else:
        bars_errors = state.get("bars_errors") or []

    if now - num(state.get("deriv_at")) >= args.deriv_ttl:
        deriv_errors = await update_derivatives(
            primary_ex, selected, state["cache"], args.deriv_ttl,
            args.pause, args.deriv_top, args.concurrency)
        state["deriv_at"] = now
        state["deriv_errors"] = deriv_errors
        atomic_write(CACHE, state["cache"])
    else:
        deriv_errors = state.get("deriv_errors") or []

    rows = build_rows(selected, state["bars"], secondary, state["cache"],
                      args.primary, args.secondary)
    if len(rows) < args.min_rows:
        print(f"crypto_live: слишком мало строк ({len(rows)})", flush=True)
        return False

    btc_1h = next((row.get("ret_1h_pct") for row in rows if row["base"] == "BTC"), None)
    summary = summarize(rows, btc_1h)
    with_bars = sum(1 for row in rows if row.get("ret_1h_pct") is not None)
    with_deriv = sum(1 for row in rows if row.get("funding_ann_pct") is not None)
    bars_age = int(max(0, now - num(state.get("bars_at"))))
    mode = "live"
    if with_bars < len(rows) * 0.8 or bars_age > 300:
        mode = "partial"
    errors = (bars_errors + deriv_errors
              + ([f"{args.secondary}: {secondary_error}"] if secondary_error else []))
    meta = {
        "mode": mode,
        "selected": len(selected),
        "with_bars": with_bars,
        "with_derivatives": with_deriv,
        "bars_age_sec": bars_age,
        "secondary_error": secondary_error,
        "errors": errors[:12],
        "elapsed_ms": int((time.time() - started) * 1000),
    }
    publish(rows, summary, args, meta)
    return True


def acquire_lock():
    BASE.mkdir(parents=True, exist_ok=True)
    handle = open(LOCK, "w", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Live-радар крипты и альтов")
    ap.add_argument("--top", type=int, default=int(os.getenv("CRYPTO_LIVE_TOP", "60")))
    ap.add_argument("--primary", default=os.getenv("CRYPTO_LIVE_PRIMARY", "bybit"))
    ap.add_argument("--secondary", default=os.getenv("CRYPTO_LIVE_SECONDARY", "bingx"))
    ap.add_argument("--pause", type=float, default=0.08,
                    help="пауза после запроса, секунды")
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--bar-limit", type=int, default=121)
    ap.add_argument("--bars-every", type=int, default=60)
    ap.add_argument("--deriv-top", type=int, default=20)
    ap.add_argument("--deriv-ttl", type=int, default=300)
    ap.add_argument("--timeout", type=int, default=15000)
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=float, default=15.0)
    ap.add_argument("--duration", type=float, default=0.0,
                    help="сколько секунд работать в --loop (0 = бесконечно)")
    ap.add_argument("--min-rows", type=int, default=10)
    ap.add_argument("--quiet", action="store_true")
    return ap.parse_args()


async def main_async(args) -> int:
    proxy = os.getenv("PROXY_URL") or None
    primary_ex = make_exchange(args.primary, args.timeout, proxy)
    secondary_ex = make_exchange(args.secondary, args.timeout, proxy) if args.secondary else None
    if primary_ex is None:
        print(f"crypto_live: ccxt не знает биржу {args.primary}", file=sys.stderr)
        return 2

    state = {
        "bars": {},
        "bars_at": 0.0,
        "bars_errors": [],
        "deriv_at": 0.0,
        "deriv_errors": [],
        "cache": read_json(CACHE, {}),
    }
    if not isinstance(state["cache"], dict):
        state["cache"] = {}

    deadline = time.time() + args.duration if args.loop and args.duration > 0 else None
    ok = False
    try:
        while True:
            cycle_started = time.time()
            ok = await run_cycle(args, state, primary_ex, secondary_ex)
            if not args.loop:
                break
            if deadline is not None and time.time() >= deadline:
                break
            sleep_for = args.interval - (time.time() - cycle_started)
            if deadline is not None:
                sleep_for = min(sleep_for, max(0.0, deadline - time.time()))
            if sleep_for > 0:
                await asyncio.sleep(sleep_for)
    except KeyboardInterrupt:
        return 130
    finally:
        for ex in (primary_ex, secondary_ex):
            if ex is not None:
                try:
                    await ex.close()
                except Exception:  # noqa: BLE001
                    pass
    return 0 if ok else 1


def main() -> int:
    args = parse_args()
    if args.top < 1 or args.min_rows < 1:
        print("crypto_live: --top и --min-rows должны быть > 0", file=sys.stderr)
        return 2
    lock = acquire_lock()
    if lock is None:
        print("crypto_live: уже выполняется, пропуск", file=sys.stderr)
        return 0
    try:
        return asyncio.run(main_async(args))
    finally:
        try:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
