#!/usr/bin/env python3
"""Асинхронный мониторинг спредов между биржами (только наблюдение).

Скрипт собирает котировки, считает чистый спред и пишет результат в JSON
для веб-дашборда. Автоматических сделок нет — решение принимает человек.
"""

import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import ccxt.async_support as ccxt
from dotenv import load_dotenv

load_dotenv()
BASE = Path(__file__).resolve().parent

# --- Конфигурация (из .env) ---
EXCHANGES = [x.strip() for x in os.getenv("EXCHANGES", "bybit,bingx").split(",") if x.strip()]
SYMBOLS = [x.strip() for x in os.getenv("SYMBOLS", "BTC/USDT,ETH/USDT,SOL/USDT").split(",") if x.strip()]
INTERVAL = int(os.getenv("MONITOR_INTERVAL", "15"))           # пауза между опросами, сек
FEE_RATE = float(os.getenv("FEE_RATE", "0.002"))              # комиссия на одну сделку (доля)
THRESHOLD = float(os.getenv("MIN_SPREAD_THRESHOLD", "0.005")) # порог чистого спреда (доля)
DATA_FILE = Path(os.getenv("DATA_FILE", str(BASE / "data" / "spreads.json")))
TIMEOUT_MS = int(os.getenv("REQUEST_TIMEOUT_MS", "10000"))
PROXY_URL = os.getenv("PROXY_URL", "")                        # напр. http://127.0.0.1:3128 (Squid)

# Старые id бирж -> актуальные в ccxt (gateio переименован в gate)
EXCHANGE_ALIASES = {"gateio": "gate", "huobi": "htx"}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout),
              logging.FileHandler(BASE / "monitor.log", encoding="utf-8")],
)
logger = logging.getLogger(__name__)


def create_exchange(exchange_id: str):
    """Создаёт экземпляр биржи с едиными настройками.

    Args:
        exchange_id: id биржи (поддерживаются старые алиасы).

    Returns:
        Экземпляр биржи или None, если id не найден в ccxt.
    """
    exchange_id = EXCHANGE_ALIASES.get(exchange_id, exchange_id)
    cls = getattr(ccxt, exchange_id, None)
    if cls is None:
        logger.error("Биржа '%s' не найдена в ccxt (проверь id)", exchange_id)
        return None

    params = {
        "enableRateLimit": True,
        "timeout": TIMEOUT_MS,
        # Не тянем справочник валют при load_markets — это лишний тяжёлый
        # запрос (у htx он ходил на /v2/reference/currencies и падал).
        "options": {"fetchCurrencies": False},
    }
    if PROXY_URL:
        params["aiohttp_proxy"] = PROXY_URL  # прокси для async-версии ccxt
    return cls(params)


async def fetch_ticker(exchange, symbol: str):
    """Запрашивает один тикер; возвращает словарь или None при ошибке."""
    try:
        t = await exchange.fetch_ticker(symbol)
        bid, ask = t.get("bid"), t.get("ask")
        if not bid or not ask or bid <= 0 or ask <= 0:
            return None
        return {"exchange": exchange.id, "symbol": symbol,
                "bid": float(bid), "ask": float(ask)}
    except ccxt.NetworkError as exc:
        logger.error("Сеть %s %s: %s", exchange.id, symbol, exc)
    except ccxt.ExchangeError as exc:
        logger.error("Биржа %s %s: %s", exchange.id, symbol, exc)
    except Exception as exc:
        logger.error("Ошибка %s %s: %s", exchange.id, symbol, exc)
    return None


def calculate_spreads(tickers):
    """Считает чистый спред для каждой пары бирж по каждому символу."""
    by_symbol = {}
    for t in tickers:
        by_symbol.setdefault(t["symbol"], []).append(t)

    spreads = []
    now_iso = datetime.now(timezone.utc).isoformat()
    for symbol, data in by_symbol.items():
        for buy in data:
            for sell in data:
                if buy["exchange"] == sell["exchange"]:
                    continue
                buy_price, sell_price = buy["ask"], sell["bid"]
                gross = (sell_price - buy_price) / buy_price
                net = gross - 2 * FEE_RATE  # комиссия при покупке и при продаже
                spreads.append({
                    "symbol": symbol,
                    "buy_exchange": buy["exchange"],
                    "buy_price": round(buy_price, 8),
                    "sell_exchange": sell["exchange"],
                    "sell_price": round(sell_price, 8),
                    "gross_spread_pct": round(gross * 100, 4),
                    "net_spread_pct": round(net * 100, 4),
                    # ИСПРАВЛЕНО: доля сравнивается с долей, а не с процентом
                    "is_opportunity": net >= THRESHOLD,
                    "updated_at": now_iso,
                })
    return sorted(spreads, key=lambda s: s["net_spread_pct"], reverse=True)


def save_json(spreads):
    """Атомарно пишет результат в JSON (без частично записанных файлов)."""
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA_FILE.with_suffix(".tmp")
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "fee_rate": FEE_RATE,
        "threshold_pct": THRESHOLD * 100,
        "spreads": spreads,
    }
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    tmp.replace(DATA_FILE)


async def main():
    """Создаёт биржи, проверяет доступность и крутит цикл до Ctrl+C."""
    exchanges = {}
    for eid in EXCHANGES:
        ex = create_exchange(eid)
        if ex is not None:
            exchanges[ex.id] = ex

    async def check(eid, ex):
        """Грузит рынки один раз; при неудаче биржа исключается."""
        try:
            await ex.load_markets()
            logger.info("Биржа %s доступна", eid)
            return eid, ex
        except Exception as exc:
            # Один warning вместо спама ошибками каждый цикл
            logger.warning("Биржа %s недоступна, исключаю: %s", eid, exc)
            await ex.close()
            return eid, None

    # Параллельная проверка, чтобы не ждать таймауты по очереди
    results = await asyncio.gather(*(check(eid, ex) for eid, ex in exchanges.items()))
    exchanges = {eid: ex for eid, ex in results if ex is not None}

    if len(exchanges) < 2:
        logger.error("Нужно минимум 2 рабочие биржи, найдено %d", len(exchanges))
        return

    logger.info("Мониторинг: %s | пары: %s | интервал %dс | комиссия %.2f%%",
                ", ".join(exchanges), ", ".join(SYMBOLS), INTERVAL, FEE_RATE * 100)

    try:
        while True:
            tasks = [fetch_ticker(ex, sym)
                     for ex in exchanges.values() for sym in SYMBOLS]
            tickers = [r for r in await asyncio.gather(*tasks) if r]
            spreads = calculate_spreads(tickers)
            save_json(spreads)

            opps = [s for s in spreads if s["is_opportunity"]]
            if opps:
                b = opps[0]
                logger.warning("Возможность: %s %s->%s чистый %.2f%%",
                               b["symbol"], b["buy_exchange"],
                               b["sell_exchange"], b["net_spread_pct"])
            else:
                logger.info("Обновлено: %d спредов, возможностей нет", len(spreads))
            await asyncio.sleep(INTERVAL)
    finally:
        await asyncio.gather(*(ex.close() for ex in exchanges.values()),
                             return_exceptions=True)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Остановлено пользователем")
