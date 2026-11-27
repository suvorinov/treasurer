#!/usr/bin/env python3
"""
FastAPI веб-дашборд для мониторинга спредов.

Читает данные из JSON-файла, который пишет monitor.py,
и отображает их в виде таблицы с автообновлением через HTMX.

Запуск:
    uvicorn web:app --host 0.0.0.0 --port 8000
"""

import json
import os
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from dotenv import load_dotenv

load_dotenv()

BASE = Path(__file__).resolve().parent

app = FastAPI(title="Crypto Spread Monitor", version="1.0")
templates = Jinja2Templates(directory=str(BASE / "templates"))

DATA_FILE = Path(os.getenv("DATA_FILE", str(BASE / "data" / "spreads.json")))


def load_data() -> Dict[str, Any]:
    """
    Загружает данные из JSON-файла.

    Returns:
        Словарь с данными о спредах или пустой структурой при ошибке.
    """
    if not DATA_FILE.exists():
        return {"updated_at": None, "spreads": []}

    try:
        with DATA_FILE.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        # Логируем, но не падаем — монитор мог ещё не записать файл
        print(f"Ошибка чтения {DATA_FILE}: {exc}")
        return {"updated_at": None, "spreads": []}


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    """
    Главная страница дашборда.

    Args:
        request: FastAPI Request объект.

    Returns:
        HTML страница с таблицей спредов.
    """
    data = load_data()
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "data": data,
            "spreads": data.get("spreads", []),
        },
    )


@app.get("/api/table", response_class=HTMLResponse)
async def api_table(request: Request) -> HTMLResponse:
    """
    HTMX-эндпоинт: возвращает только таблицу для обновления.

    Args:
        request: FastAPI Request объект.

    Returns:
        HTML фрагмент с таблицей.
    """
    data = load_data()
    return templates.TemplateResponse(
        request=request,
        name="_table.html",
        context={
            "data": data,
            "spreads": data.get("spreads", []),
        },
    )


@app.get("/api/spreads")
async def api_spreads() -> Dict[str, Any]:
    """
    JSON API для интеграции с другими сервисами.

    Returns:
        Актуальные данные о спредах.
    """
    return load_data()
