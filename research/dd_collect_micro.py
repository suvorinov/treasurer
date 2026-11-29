#!/usr/bin/env python3
"""Сбор микроструктуры для top-N активов: спред, проскальзывание, funding.

Best-effort: при ошибках по символу пишет ошибку в поле, не валит весь прогон.
Результат: dd2_data/dd_alts_micro.json.
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import ccxt

from common import is_junk

BASE = Path(__file__).resolve().parent / "dd2_data"
OUT = BASE / "dd_alts_micro.json"


def load_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def universe(top: int) -> list[str]:
    out, seen = [], set()
    for name, key in (("dd_alts_actions.json", "buy"), ("dd_alts_actions.json", "exit"), ("dd_alts_plan.json", "candidates"), ("dd_alts_attractiveness.json", "top")):
        d = load_json(BASE / name, {})
        rows = d.get(key, []) if isinstance(d, dict) else []
        for r in rows if isinstance(rows, list) else []:
            b = r.get("base") if isinstance(r, dict) else None
            if not b or b in seen or is_junk(b):
                continue
            seen.add(b); out.append(b)
    if len(out) < top:
        for b in (load_json(BASE / "symbols.json", {}) or {}).keys():
            if b in seen or is_junk(b):
                continue
            seen.add(b); out.append(b)
            if len(out) >= top:
                break
    return out[:top]


def depth_cost(book_side, usd: float) -> float | None:
    cost = qty = 0.0
    for price, amount in book_side:
        if price <= 0 or amount <= 0:
            continue
        take_usd = min(price * amount, usd - cost)
        take_qty = take_usd / price
        cost += take_qty * price
        qty += take_qty
        if cost >= usd - 1e-9:
            break
    if cost < usd * 0.95 or qty <= 0:
        return None
    return cost / qty


def collect_one(spot, perp, base: str) -> dict:
    symbol = f"{base}/USDT"
    row: dict[str, Any] = {"base": base, "symbol": symbol, "ts": datetime.now(timezone.utc).isoformat()}
    try:
        ob = spot.fetch_order_book(symbol, limit=50)
        bids, asks = ob.get("bids") or [], ob.get("asks") or []
        if bids and asks:
            bid, ask = bids[0][0], asks[0][0]
            mid = (bid + ask) / 2
            row["spread_bps"] = round((ask - bid) / mid * 10000, 3) if mid else None
            b1k = depth_cost(asks, 1000); s1k = depth_cost(bids, 1000)
            b10k = depth_cost(asks, 10000); s10k = depth_cost(bids, 10000)
            row["slippage_buy_1k_bps"] = round((b1k - mid) / mid * 10000, 3) if b1k and mid else None
            row["slippage_sell_1k_bps"] = round((mid - s1k) / mid * 10000, 3) if s1k and mid else None
            row["slippage_buy_10k_bps"] = round((b10k - mid) / mid * 10000, 3) if b10k and mid else None
            row["slippage_sell_10k_bps"] = round((mid - s10k) / mid * 10000, 3) if s10k and mid else None
    except Exception as e:
        row["book_error"] = str(e)[:120]
    for sym in (symbol.replace("/USDT", "/USDT:USDT"), symbol):
        try:
            fr = perp.fetch_funding_rate(sym)
            rate = fr.get("fundingRate")
            if rate is not None:
                row["funding_rate"] = float(rate)
                row["funding_ann_pct"] = round(float(rate) * 3 * 365 * 100, 3)
                row["funding_symbol"] = sym
                break
        except Exception:
            continue
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=60)
    ap.add_argument("--sleep", type=float, default=0.15)
    args = ap.parse_args()
    bases = universe(args.top)
    spot = ccxt.binance({"enableRateLimit": True, "options": {"defaultType": "spot"}})
    perp = ccxt.binance({"enableRateLimit": True, "options": {"defaultType": "swap"}})
    assets = {}
    try:
        for i, b in enumerate(bases, 1):
            assets[b] = collect_one(spot, perp, b)
            if i % 10 == 0 or i == len(bases):
                print(f"[{i}/{len(bases)}] {b}")
            time.sleep(args.sleep)
    finally:
        try: spot.close()
        except Exception: pass
        try: perp.close()
        except Exception: pass
    report = {
        "meta": {"built_at": datetime.now(timezone.utc).isoformat(), "assets": len(assets), "source": ["binance:order_book", "binance:funding_rate"]},
        "assets": assets,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"saved {OUT} ({len(assets)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
