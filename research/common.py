"""Общие константы research-скриптов H-1.

Раньше этот набор копировался в каждый dd_*.py и мог разойтись: достаточно
было забыть добавить новый тикер в один файл — и выборки переставали быть
сравнимыми. Теперь фильтр «мусора» определён здесь и используется везде.
"""

from __future__ import annotations

import re

# Стейблы, токенизированное золото, обёртки и ликвидный стейкинг не должны
# участвовать в статистике: их цена не отражает спрос на сам актив.
EXCLUDE_BASES = {
    # стейблкоины и токенизированное золото
    "USDC", "USDT", "TUSD", "FDUSD", "USDE", "DAI", "USDD", "USDP", "GUSD",
    "PYUSD", "BUSD", "USTC", "FRAX", "LUSD", "SUSD", "CUSD", "OUSD", "USD1",
    "EUR", "EURS", "EURT", "XAUT", "PAXG",
    # обёртки
    "WBTC", "WETH", "WBNB", "WBETH", "CBBTC", "EBTC", "TBTC", "RENBTC",
    # ликвидный стейкинг
    "STETH", "WSTETH", "RETH", "CBETH", "METH", "EZETH", "RSETH", "WEETH",
    "SFRXETH", "FRXETH", "SWETH", "OSETH", "LSETH", "ANKRETH",
}

# Леверидж-токены вида BTC3L, SOL5S. Только цифра + L/S, чтобы не выкинуть
# обычные тикеры вроде JUP.
EXCLUDE_PAT = re.compile(r"\d+[LS]$")


def is_junk(base: str) -> bool:
    """Проверяет, является ли актив мусором для статистики."""
    return base in EXCLUDE_BASES or bool(EXCLUDE_PAT.search(base))
