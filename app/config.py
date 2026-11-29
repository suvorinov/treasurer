"""Конфигурация терминала: пути, переменные окружения и константы."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

# Каталог исходников: .../treasurer/app локально, /app/app в контейнере.
APP_DIR = Path(__file__).resolve().parent
# Корень проекта: .../treasurer локально, /app в контейнере.
# Отделяем его от APP_DIR, чтобы DATA_DIR и CA не «уехали» внутрь пакета.
PROJECT_ROOT = APP_DIR.parent
TEMPLATES_DIR = APP_DIR / "templates"

DATA_DIR = Path(os.getenv("DATA_DIR", PROJECT_ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "terminal.db"
RESEARCH_LATEST_DIR = DATA_DIR / "research" / "latest"
RESEARCH_LATEST_DIR.mkdir(parents=True, exist_ok=True)

ISS_URL = (
    "https://iss.moex.com/iss/engines/stock/markets/bonds/boards/TQOB/"
    "securities.json?iss.meta=off&iss.only=securities,marketdata&limit=100"
)
# Корпоративные облигации; лимит 2000 покрывает весь борд TQCB за один запрос.
CORP_ISS_URL = os.getenv(
    "CORP_ISS_URL",
    "https://iss.moex.com/iss/engines/stock/markets/bonds/boards/TQCB/"
    "securities.json?iss.meta=off&iss.only=securities,marketdata&limit=2000",
)


def resolve_ca_bundle() -> Optional[str]:
    """Находит корневой CA: сначала по path из env, затем в ./certs проекта.

    Это позволяет использовать один и тот же .env локально (где сертификат
    лежит в ./certs) и в Docker (где он смонтирован в /certs).
    """
    raw = (os.getenv("SSL_CA_BUNDLE") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if path.is_file():
        return str(path)
    candidates = [PROJECT_ROOT / "certs" / path.name, Path("/certs") / path.name]
    for local in candidates:
        if local.is_file():
            return str(local)
    return None


CA_BUNDLE = resolve_ca_bundle()
SSL_INSECURE = os.getenv("SSL_INSECURE", "0") == "1"
PROXY = os.getenv("PROXY_URL") or None
CRYPTO_EXCHANGES = [
    x.strip() for x in os.getenv("CRYPTO_EXCHANGES", "bybit,bingx").split(",") if x.strip()
]
CRYPTO_SYMBOLS = [
    x.strip()
    for x in os.getenv("CRYPTO_SYMBOLS", "BTC/USDT,ETH/USDT,SOL/USDT").split(",")
    if x.strip()
]
# Пары для второй бегущей строки: основные монеты и популярные альты.
# Отделены от CRYPTO_SYMBOLS, чтобы не раздувать таблицу спредов.
TAPE_SYMBOLS = [
    x.strip() for x in os.getenv(
        "TAPE_SYMBOLS",
        "BTC/USDT,ETH/USDT,SOL/USDT,BNB/USDT,XRP/USDT,DOGE/USDT,"
        "ADA/USDT,AVAX/USDT,LINK/USDT,TRX/USDT"
    ).split(",") if x.strip()
]
TAPE_MAJORS = [
    x.strip() for x in os.getenv("TAPE_MAJORS", "BTC/USDT,ETH/USDT,SOL/USDT").split(",")
    if x.strip()
]
FEE_RATE = float(os.getenv("FEE_RATE", "0.0001"))
POLL_DEFAULT = int(os.getenv("POLL_INTERVAL", "30"))
IIS_CAP = 400_000.0
NDFL = 0.13
