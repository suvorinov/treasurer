"""Подготовка данных для UI: разбор query-строки, фильтрация и форматирование."""

from __future__ import annotations

from typing import Any

from fastapi import Request

from .analytics import select
from .db import q
from .models import Bond, CorpBond
from .state import ST


def params(r: Request) -> dict[str, Any]:
    """Читает настройки панели из query-строки с безопасными значениями."""
    g = r.query_params

    def f(k: str, d: float) -> float:
        try:
            return float(g.get(k, d))
        except ValueError:
            return d

    def i(k: str, d: int) -> int:
        try:
            return int(float(g.get(k, d)))
        except ValueError:
            return d

    metric = g.get("metric", "ytm")
    return {
        "horizon": min(30.0, max(1.0, f("horizon", 15))),
        "metric": metric if metric in ("ytm", "discount", "score") else "ytm",
        "minturn": max(0.0, f("minturn", 5)) * 1e6,
        "budget": max(10000.0, f("budget", 100000)),
        "account": g.get("account", "iis") if g.get("account") in ("iis", "regular") else "iis",
        "commission": max(0.0, f("commission", 0.05)) / 100.0,
        "mode": g.get("mode", "ytm") if g.get("mode") in ("ytm", "flat", "par", "none") else "ytm",
        "spread": f("spread", 0.01),
        "q": (g.get("q") or "").strip().lower(),
        "sort": g.get("sort", "ytm"),
        "dir": g.get("dir", "desc"),
        "watch": g.get("watch") == "1",
        "rungs": i("rungs", 0),
    }


def view_bonds(p: dict[str, Any]) -> list[Bond]:
    """Отфильтрованный и отсортированный список для таблицы."""
    watch = {w["secid"] for w in q("SELECT * FROM watch")}
    rows = select(ST.bonds, p["horizon"], p["minturn"], p["metric"])
    if p["watch"]:
        rows = [b for b in rows if b.secid in watch]
    if p["q"]:
        rows = [b for b in rows if p["q"] in b.secid.lower() or p["q"] in b.name.lower()]
    keys = {"ytm": lambda b: b.ytm, "price": lambda b: b.price, "discount": lambda b: b.discount,
            "years": lambda b: b.years, "coupon": lambda b: b.coupon_pct,
            "turnover": lambda b: b.turnover, "name": lambda b: b.name}
    key = keys.get(p["sort"], keys["ytm"])
    return sorted(rows, key=key, reverse=p["dir"] == "desc")


def view_corp(p: dict[str, Any]) -> list[CorpBond]:
    """Аналог view_bonds для корпоративных облигаций."""
    watch = {w["secid"] for w in q("SELECT * FROM watch")}
    rows = select(ST.corp_bonds, p["horizon"], p["minturn"], p["metric"])
    if p["watch"]:
        rows = [b for b in rows if b.secid in watch]
    if p["q"]:
        rows = [b for b in rows if p["q"] in b.secid.lower() or p["q"] in b.name.lower()
                or p["q"] in b.issuer.lower()]
    keys = {"ytm": lambda b: b.ytm, "price": lambda b: b.price,
            "discount": lambda b: b.discount, "years": lambda b: b.years,
            "coupon": lambda b: b.coupon_pct, "turnover": lambda b: b.turnover,
            "name": lambda b: b.name, "listing": lambda b: b.list_level}
    key = keys.get(p["sort"], keys["ytm"])
    return sorted(rows, key=key, reverse=p["dir"] == "desc")


def money(v: float) -> str:
    """Форматирует сумму с неразрывными пробелами."""
    return f"{v:,.0f}".replace(",", "\u2009")
