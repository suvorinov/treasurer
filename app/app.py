#!/usr/bin/env python3
"""Терминал «Казначей»: FastAPI-дашборд ОФЗ (Мосбиржа ISS) + крипта (ccxt).

Composition root: здесь создаётся приложение, подключаются роуты и запускается
фоновый опрос рынка. Один процесс: история в SQLite, серверные HTML-фрагменты
для HTMX и JSON API. При недоступности сети работает на посевных данных (DEMO).
Только наблюдение — торговых операций нет.

Бизнес-логика разнесена по модулям пакета; импорты ниже сохранены для
обратной совместимости с кодом, который раньше импортировал символы из app.app.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .analytics import ladder, rank_key, select, simulate
from .api import router as api_router
from .docs_registry import DOCS_DIR
from .config import (
    APP_DIR,
    CA_BUNDLE,
    CORP_ISS_URL,
    CRYPTO_EXCHANGES,
    CRYPTO_SYMBOLS,
    DATA_DIR,
    DB_PATH,
    FEE_RATE,
    IIS_CAP,
    ISS_URL,
    NDFL,
    POLL_DEFAULT,
    PROXY,
    PROJECT_ROOT,
    SSL_INSECURE,
    TEMPLATES_DIR,
    resolve_ca_bundle,
)
from .db import LOCK, _lock, db, ex, init_db, push_event, q, seed_defaults
from .fragments import (
    render_calc, render_corp, render_corp_calc, render_corp_ladder,
    render_crypto, render_ladder, render_ofz, router as fragments_router,
)
from .market import ccxt, fetch_corp, fetch_crypto, fetch_ofz, num, pdate, spreads
from .models import Bond, CorpBond
from .pages import index, router as pages_router
from .params import money, params, view_bonds, view_corp
from .seed import SEED, SEED_CORP, SEED_CRYPTO, seed_bonds, seed_corp, seed_crypto
from .state import ST, loop, poll_once


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Старт/остановка фонового опроса."""
    init_db()
    seed_defaults()
    push_event("info", "system", "Терминал запущен")
    task = asyncio.create_task(loop())
    yield
    task.cancel()


# Служебная документация API убрана с /docs: этот адрес занят каталогом
# пользовательских материалов. Swagger доступен на /api-docs.
app = FastAPI(title="Казначей · ОФЗ, корп. облигации и крипта", lifespan=lifespan,
              docs_url="/api-docs", redoc_url="/api-redoc",
              swagger_ui_oauth2_redirect_url=None)

# Статика и документы раздаются тем же процессом; docs/ может отсутствовать
# в урезанной сборке — тогда каталог просто будет пустым.
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
if DOCS_DIR.is_dir():
    app.mount("/docs-files", StaticFiles(directory=DOCS_DIR), name="docs-files")

app.include_router(fragments_router)
app.include_router(pages_router)
app.include_router(api_router)

__all__ = [
    "app", "lifespan", "index", "Bond", "ST", "poll_once", "loop",
    "db", "init_db", "q", "ex", "push_event", "seed_defaults", "LOCK",
    "fetch_ofz", "fetch_corp", "fetch_crypto", "spreads", "num", "pdate", "ccxt",
    "select", "rank_key", "simulate", "ladder",
    "params", "view_bonds", "view_corp", "money",
    "CorpBond", "seed_bonds", "seed_corp", "seed_crypto",
    "SEED", "SEED_CORP", "SEED_CRYPTO", "CORP_ISS_URL",
    "render_ofz", "render_corp", "render_crypto", "render_calc", "render_ladder",
    "render_corp_calc", "render_corp_ladder",
]
