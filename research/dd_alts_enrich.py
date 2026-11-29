#!/usr/bin/env python3
"""Сбор внешних метрик для рейтинга привлекательности альтов.

Собирает только проверяемые рыночные/биржевые данные:
- CoinGecko: FDV/MCAP, циркуляция, ATH/ATL контекст;
- Binance order book: спред и slippage на условные $1k/$10k;
- Binance funding/borrow (best-effort): стоимость удержания позиции.

Ручные факторы (фундаментал, токеномика, unlocks, регуляторика, биржевые риски)
живут в dd_alts_manual.json и НЕ генерируются автоматически.

Запуск: cd research && ../.venv/bin/python dd_alts_enrich.py --top 60
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import ccxt
import httpx

from common import is_junk

BASE = Path(__file__).resolve().parent / "dd2_data"
OUT = BASE / "dd_alts_enrich.json"
MANUAL = BASE / "dd_alts_manual.json"
SYMBOLS = BASE / "symbols.json"
MICRO = BASE / "dd_alts_micro.json"


def load_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def universe(limit: int) -> list[str]:
    attr = load_json(BASE / "dd_alts_attractiveness.json", {})
    top = [r.get("base") for r in attr.get("top", []) if isinstance(r, dict) and r.get("base")]
    if top:
        return [b for b in top if not is_junk(b)][:limit]
    syms = load_json(SYMBOLS, {})
    return [b for b in syms.keys() if not is_junk(b)][:limit]


def cg_fetch(ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    url = "https://api.coingecko.com/api/v3/coins/markets"
    params = {
        "vs_currency": "usd",
        "ids": ",".join(ids),
        "per_page": len(ids),
        "sparkline": "false",
        "price_change_percentage": "30d,90d,1y",
    }
    headers = {"User-Agent": "treasurer-research/1.0"}
    with httpx.Client(timeout=30, headers=headers) as cli:
        r = cli.get(url, params=params)
        r.raise_for_status()
        rows = r.json()
    out = {}
    for row in rows if isinstance(rows, list) else []:
        sym = str(row.get("symbol", "")).upper()
        if sym:
            out[sym] = row
    return out


def cg_id_map(bases: list[str]) -> dict[str, str]:
    # Minimal deterministic mapping for common alts; unknowns are skipped.
    # Extend via manual map if needed.
    known = {
        "TRX": "tron", "LINK": "chainlink", "SHIB": "shiba-inu", "LTC": "litecoin",
        "AVAX": "avalanche-2", "ADA": "cardano", "DOT": "polkadot", "UNI": "uniswap",
        "ATOM": "cosmos", "NEAR": "near", "APT": "aptos", "ARB": "arbitrum",
        "OP": "optimism", "SUI": "sui", "AAVE": "aave", "RENDER": "render-token",
        "RNDR": "render-token", "TAO": "bittensor", "FIL": "filecoin", "ICP": "internet-computer",
        "VET": "vechain", "ALGO": "algorand", "ETC": "ethereum-classic", "XLM": "stellar",
        "HBAR": "hedera-hashgraph", "INJ": "injective-protocol", "STX": "stacks",
        "IMX": "immutable-x", "GRT": "the-graph", "MKR": "maker", "RUNE": "thorchain",
        "LDO": "lido-dao", "JUP": "jupiter-exchange-solana", "PYTH": "pyth-network",
        "WIF": "dogwifcoin", "PEPE": "pepe", "BONK": "bonk", "FET": "fetch-ai",
        "TIA": "celestia", "SEI": "sei-network", "TON": "the-open-network",
        "DOGE": "dogecoin", "CAKE": "pancakeswap-token", "MORPHO": "morpho",
        "KAS": "kaspa", "BEAM": "beam-2", "JST": "just", "GMX": "gmx",
        "XDC": "xdc-network", "PIEVERSE": "pieverse",
    }
    out = {}
    for b in bases:
        if b in known:
            out[b] = known[b]
    return out


def depth_cost(book_side: list[list[float]], usd: float) -> float | None:
    cost = 0.0
    qty = 0.0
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


def market_micro(ex, symbol: str) -> dict[str, Any]:
    out: dict[str, Any] = {"symbol": symbol}
    try:
        ob = ex.fetch_order_book(symbol, limit=50)
        bids = ob.get("bids") or []
        asks = ob.get("asks") or []
        if not bids or not asks:
            return out
        bid, ask = bids[0][0], asks[0][0]
        mid = (bid + ask) / 2
        out["spread_bps"] = round((ask - bid) / mid * 10000, 3) if mid else None
        buy1k = depth_cost(asks, 1000)
        sell1k = depth_cost(bids, 1000)
        buy10k = depth_cost(asks, 10000)
        sell10k = depth_cost(bids, 10000)
        out["slippage_buy_1k_bps"] = round((buy1k - mid) / mid * 10000, 3) if buy1k and mid else None
        out["slippage_sell_1k_bps"] = round((mid - sell1k) / mid * 10000, 3) if sell1k and mid else None
        out["slippage_buy_10k_bps"] = round((buy10k - mid) / mid * 10000, 3) if buy10k and mid else None
        out["slippage_sell_10k_bps"] = round((mid - sell10k) / mid * 10000, 3) if sell10k and mid else None
    except Exception as e:
        out["book_error"] = str(e)[:120]
    return out


def funding_borrow(ex, symbol: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    # funding on swap/futures symbol if available
    for sym in (symbol.replace("/USDT", "/USDT:USDT"), symbol):
        try:
            fr = ex.fetch_funding_rate(sym)
            rate = fr.get("fundingRate")
            if rate is not None:
                out["funding_rate"] = float(rate)
                out["funding_annualized"] = float(rate) * 3 * 365  # 8h default
                out["funding_symbol"] = sym
                break
        except Exception:
            continue
    # borrow is exchange/account specific and often unavailable publicly.
    for fn in ("fetch_borrow_rate",):
        if hasattr(ex, fn):
            try:
                br = getattr(ex, fn)("USDT")
                if isinstance(br, dict) and br.get("rate") is not None:
                    out["borrow_rate_usdt"] = float(br["rate"])
            except Exception:
                pass
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Enrich alts for attractiveness model")
    ap.add_argument("--top", type=int, default=60)
    ap.add_argument("--sleep", type=float, default=0.2)
    ap.add_argument("--micro-ttl", type=int, default=30, help="минуты свежести dd_alts_micro.json")
    args = ap.parse_args()

    bases = universe(args.top)
    id_map = cg_id_map(bases)
    cg_rows = {}
    ids = list(dict.fromkeys(id_map.values()))
    try:
        # CoinGecko market endpoint supports batches; keep simple.
        cg_rows = cg_fetch(ids[:100])
    except Exception as e:
        print("CoinGecko error:", e)

    spot = ccxt.binance({"enableRateLimit": True, "options": {"defaultType": "spot"}})
    perp = ccxt.binance({"enableRateLimit": True, "options": {"defaultType": "swap"}})

    manual = load_json(MANUAL, {})
    if not isinstance(manual, dict):
        manual = {}
    micro_cache = load_json(MICRO, {})
    micro_assets = micro_cache.get("assets") if isinstance(micro_cache.get("assets"), dict) else {}
    micro_fresh = False
    try:
        built = micro_cache.get("meta", {}).get("built_at")
        if built:
            dt = datetime.fromisoformat(str(built).replace("Z", "+00:00"))
            micro_fresh = (datetime.now(timezone.utc) - dt).total_seconds() <= args.micro_ttl * 60
    except Exception:
        pass

    enriched = {}
    for i, base in enumerate(bases, 1):
        symbol = f"{base}/USDT"
        row: dict[str, Any] = {"base": base, "symbol": symbol, "updated_at": datetime.now(timezone.utc).isoformat()}
        cg = cg_rows.get(base)
        if cg:
            mc = cg.get("market_cap")
            fdv = cg.get("fully_diluted_valuation")
            circ = cg.get("circulating_supply")
            total = cg.get("total_supply")
            maxs = cg.get("max_supply")
            row["coingecko"] = {
                "id": cg.get("id"),
                "market_cap": mc,
                "fdv": fdv,
                "fdv_mcap": (fdv / mc) if mc and fdv else None,
                "circulating_supply": circ,
                "total_supply": total,
                "max_supply": maxs,
                "circ_ratio": (circ / total) if circ and total else None,
                "ath_change_pct": cg.get("ath_change_percentage"),
                "atl_change_pct": cg.get("atl_change_percentage"),
            }
        cached_micro = micro_assets.get(base) if micro_fresh and isinstance(micro_assets.get(base), dict) else None
        if cached_micro:
            row["micro"] = {k: cached_micro.get(k) for k in ("symbol","spread_bps","slippage_buy_1k_bps","slippage_sell_1k_bps","slippage_buy_10k_bps","slippage_sell_10k_bps","book_error") if k in cached_micro}
            row["funding"] = {k: cached_micro.get(k) for k in ("funding_rate","funding_ann_pct","funding_symbol") if k in cached_micro}
            row["micro_source"] = "cache"
        else:
            row["micro"] = market_micro(spot, symbol)
            row["funding"] = funding_borrow(perp, symbol)
            row["micro_source"] = "live"
        m = manual.get(base)
        if isinstance(m, dict):
            row["manual"] = {k: m.get(k) for k in ("fundamental", "tokenomics", "unlocks", "regulatory", "exchange_risk", "notes")}
        enriched[base] = row
        if i % 10 == 0:
            print(f"{i}/{len(bases)}")
        if row.get("micro_source") == "live":
            time.sleep(args.sleep)

    try:
        spot.close()
    except Exception:
        pass
    try:
        perp.close()
    except Exception:
        pass

    report = {
        "meta": {
            "built_at": datetime.now(timezone.utc).isoformat(),
            "assets": len(enriched),
            "sources": ["coingecko:/coins/markets", "binance:order_book", "binance:funding_rate(best-effort)", "manual:dd_alts_manual.json"],
            "note": "Автоматические поля — рыночные/биржевые. Фундаментал/токеномика/unlocks/регуляторика/биржевые риски — ручной слой с источниками.",
        },
        "assets": enriched,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Сохранено: {OUT} ({len(enriched)} активов)")


if __name__ == "__main__":
    main()
