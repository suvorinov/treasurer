"""Страницы терминала: обзор, ОФЗ, корп. облигации, крипта, сигнал и документация.

Разметка вынесена в шаблоны; серверные HTML-фрагменты по-прежнему рендерятся
до запуска JS и обновляются теми же URL /frag/* через общий core.js.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .config import FEE_RATE, TEMPLATES_DIR
from .docs_registry import categories, doc_info, list_docs, resolve_path
from .fragments import (
    crypto_live_fragment, render_calc, render_corp, render_corp_calc,
    render_corp_ladder, render_crypto, render_ladder, render_ofz,
)
from .pipeline import fragment as pipeline_fragment
from .pipeline import snapshot as pipeline_snapshot
from .research import crypto_live_snapshot, signal_snapshot, snapshot as research_snapshot

router = APIRouter()
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


async def _page(r: Request, name: str, page: str = "", **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request=r, name=name, context={"page": page, **ctx})


@router.get("/", response_class=HTMLResponse)
async def index(r: Request) -> HTMLResponse:
    """Главная: KPI, быстрые ссылки и панель состояния сбора данных."""
    pipe = pipeline_snapshot()
    return await _page(r, "index.html", page="home",
                       pipeline_html=pipeline_fragment(pipe))


@router.get("/ofz", response_class=HTMLResponse)
async def ofz_page(r: Request) -> HTMLResponse:
    """Детальная страница ОФЗ: таблица, калькулятор, лесенка."""
    return await _page(r, "ofz.html", page="ofz",
                       ofz=await render_ofz(r),
                       calc=await render_calc(r),
                       ladder=await render_ladder(r))


@router.get("/corp", response_class=HTMLResponse)
async def corp_page(r: Request) -> HTMLResponse:
    """Детальная страница корпоративных облигаций: таблица, калькулятор, лесенка."""
    return await _page(r, "corp.html", page="corp",
                       corp=await render_corp(r),
                       calc=await render_corp_calc(r),
                       ladder=await render_corp_ladder(r))


@router.get("/corporate", response_class=HTMLResponse)
async def corporate_alias(r: Request) -> HTMLResponse:
    """Читаемый алиас для /corp."""
    return await corp_page(r)


@router.get("/crypto", response_class=HTMLResponse)
async def crypto_page(r: Request) -> HTMLResponse:
    """Детальная страница крипты: спреды, live-радар и исследование."""
    live = crypto_live_snapshot()
    return await _page(r, "crypto.html", page="crypto",
                       crypto=await render_crypto(r),
                       crypto_live=live,
                       crypto_live_html=crypto_live_fragment(live),
                       research=research_snapshot(),
                       fee=FEE_RATE)


@router.get("/signal", response_class=HTMLResponse)
async def signal_page(r: Request) -> HTMLResponse:
    """Живой paper-сигнал: отдельная страница, не смешанная со спредами."""
    return await _page(r, "signal.html", page="signal", signal=signal_snapshot())


@router.get("/docs", response_class=HTMLResponse)
async def docs_index(r: Request) -> HTMLResponse:
    """Каталог документов; список строится из docs/** на каждый запрос."""
    docs = list_docs()
    return await _page(r, "docs/index.html", page="docs",
                       docs=docs, cats=categories(docs))


@router.get("/docs/view", response_class=HTMLResponse)
async def docs_view(r: Request) -> HTMLResponse:
    """Читалка оригинального HTML в iframe. Некорректный путь — в каталог."""
    rel = r.query_params.get("path", "")
    path = resolve_path(rel)
    if path is None:
        return RedirectResponse(url="/docs", status_code=302)
    doc = doc_info(path)
    return await _page(r, "docs/view.html", page="docs", doc=doc, path=doc["path"])
