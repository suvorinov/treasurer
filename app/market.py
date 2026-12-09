"""Рыночные данные: Мосбиржа ISS, ccxt и расчёт межбиржевых спредов."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

import httpx

from .config import (
    CA_BUNDLE, CORP_ISS_URL, CRYPTO_EXCHANGES, CRYPTO_SYMBOLS, ISS_URL, PROXY,
    SSL_INSECURE, TAPE_MAJORS, TAPE_SYMBOLS,
)
from .models import Bond, CorpBond

try:
    import ccxt.async_support as ccxt
except Exception:  # библиотека может быть не установлена — уходим в DEMO
    ccxt = None


def num(v: Any) -> float:
    """Безопасное приведение к float."""
    try:
        return float(v) if v not in (None, "", "-") else 0.0
    except (TypeError, ValueError):
        return 0.0


def pdate(v: Any) -> str:
    """Нормализует дату ISS к YYYY-MM-DD."""
    return str(v)[:10] if v else ""


async def fetch_ofz() -> list[Bond]:
    """Тянет котировки ОФЗ-ПД с Мосбиржи (режим TQOB)."""
    verify: Any = False if SSL_INSECURE else (CA_BUNDLE or True)
    kw: dict[str, Any] = {"timeout": 25, "verify": verify}
    if PROXY:
        kw["proxy"] = PROXY
    async with httpx.AsyncClient(**kw) as cli:
        r = await cli.get(ISS_URL, headers={"User-Agent": "kaznachey/1.0"})
        r.raise_for_status()
        payload = r.json()

    def rows(block: str) -> list[dict]:
        b = payload.get(block, {})
        cols = b.get("columns", [])
        return [dict(zip(cols, row)) for row in b.get("data", [])]

    sec = {r["SECID"]: r for r in rows("securities")}
    md = {r["SECID"]: r for r in rows("marketdata")}
    today = date.today()
    out: list[Bond] = []
    for secid, s in sec.items():
        if not secid.startswith("SU26"):
            continue
        mat = pdate(s.get("MATDATE"))
        if not mat:
            continue
        try:
            years = (date.fromisoformat(mat) - today).days / 365.25
        except ValueError:
            continue
        if years <= 0.25:
            continue
        m = md.get(secid, {})
        face = num(s.get("FACEVALUE")) or 1000.0
        price = num(m.get("LAST")) or num(s.get("PREVPRICE"))
        offer = num(m.get("OFFER")) or num(m.get("ASK")) or price
        ytm = num(m.get("YIELD"))
        period = num(s.get("COUPONPERIOD")) or 182.0
        freq = max(1, round(365.0 / period))
        coupon = num(s.get("COUPONVALUE"))
        cpct = num(s.get("COUPONPERCENT"))
        if coupon <= 0 and cpct > 0:
            coupon = face * cpct / 100.0 / freq
        nxt = pdate(s.get("NEXTCOUPON"))
        if price <= 0 or ytm <= 0 or coupon <= 0:
            continue
        try:
            n = max(1, round((date.fromisoformat(mat) - date.fromisoformat(nxt)).days / period) + 1) if nxt else max(1, round(years * freq))
        except ValueError:
            n = max(1, round(years * freq))
        out.append(Bond(secid, s.get("SHORTNAME") or secid, s.get("ISIN") or "", face,
                        round(price, 2), round(offer, 2), round(ytm, 2), coupon, cpct,
                        num(s.get("ACCRUEDINT")), nxt, mat, round(years, 2), freq, n,
                        num(m.get("VALTODAY"))))
    return out


async def fetch_corp() -> list[CorpBond]:
    """Тянет корпоративные облигации Мосбиржи (борд TQCB).

    Оставляем рублёвые выпуски с корректной доходностью и купоном. Валютные,
    структурные и казначейские («РФ ЗО») бумаги сюда не попадают: для них
    модель ИИС-3 и YTM из ISS дают некорректное сравнение.
    """
    verify: Any = False if SSL_INSECURE else (CA_BUNDLE or True)
    kw: dict[str, Any] = {"timeout": 30, "verify": verify}
    if PROXY:
        kw["proxy"] = PROXY
    async with httpx.AsyncClient(**kw) as cli:
        r = await cli.get(CORP_ISS_URL, headers={"User-Agent": "kaznachey/1.0"})
        r.raise_for_status()
        payload = r.json()

    def rows(block: str) -> list[dict]:
        b = payload.get(block, {})
        cols = b.get("columns", [])
        return [dict(zip(cols, row)) for row in b.get("data", [])]

    sec = {r["SECID"]: r for r in rows("securities")}
    md = {r["SECID"]: r for r in rows("marketdata")}
    today = date.today()
    out: list[CorpBond] = []
    for secid, s in sec.items():
        if s.get("FACEUNIT") != "SUR":
            continue
        btype = s.get("BONDTYPE") or ""
        name = s.get("SHORTNAME") or secid
        if name.startswith("РФ ЗО") or btype.startswith(("Структурная", "Линкер")):
            continue
        mat = pdate(s.get("MATDATE"))
        if not mat:
            continue
        try:
            years = (date.fromisoformat(mat) - today).days / 365.25
        except ValueError:
            continue
        if years <= 0.25:
            continue
        face = num(s.get("FACEVALUE"))
        if not (100 <= face <= 10000):
            continue
        m = md.get(secid, {})
        price = (num(m.get("LAST")) or num(m.get("WAPRICE")) or
                 num(s.get("PREVWAPRICE")) or num(s.get("PREVPRICE")) or
                 num(s.get("PREVLEGALCLOSEPRICE")))
        offer = num(m.get("OFFER")) or price
        ytm = num(m.get("YIELD")) or num(m.get("YIELDATWAPRICE"))
        period = num(s.get("COUPONPERIOD")) or 182.0
        freq = max(1, round(365.0 / period))
        coupon = num(s.get("COUPONVALUE"))
        cpct = num(s.get("COUPONPERCENT"))
        if coupon <= 0 and cpct > 0:
            coupon = face * cpct / 100.0 / freq
        nxt = pdate(s.get("NEXTCOUPON"))
        # Высокий YTM у амортизируемых/плавающих выпусков — обычно не ошибка
        # парсера, а distressed-дисконт; независимый расчёт cash-flow IRR это
        # подтверждает. Отбрасываем только заведомо невозможные значения,
        # а >50% помечаем в таблице как distressed (см. fragments.render_corp).
        if price <= 0 or not (0 < ytm <= 100) or coupon <= 0:
            continue
        try:
            n = (max(1, round((date.fromisoformat(mat) - date.fromisoformat(nxt)).days / period) + 1)
                 if nxt else max(1, round(years * freq)))
        except ValueError:
            n = max(1, round(years * freq))
        turnover = num(m.get("VALTODAY_RUR")) or num(m.get("VALTODAY"))
        out.append(CorpBond(
            secid, name, s.get("ISIN") or "", face, round(price, 3), round(offer, 3),
            round(ytm, 2), coupon, cpct, num(s.get("ACCRUEDINT")), nxt, mat,
            round(years, 2), freq, n, turnover,
            s.get("SECNAME") or "", btype, s.get("COUPON_DETAILS") or "",
            int(num(s.get("LISTLEVEL"))),
        ))
    out.sort(key=lambda b: b.turnover, reverse=True)
    return out


async def fetch_crypto() -> tuple[list[dict], list[dict]]:
    """Опрашивает биржи: спреды по CRYPTO_SYMBOLS и ленту по TAPE_SYMBOLS.

    Возвращает пару списков: котировки для таблицы спредов (без изменений API)
    и цены для второй бегущей строки. Пары запрашиваются параллельно внутри
    каждой биржи, чтобы добавление альтов не замедляло опрос.
    """
    if ccxt is None:
        raise RuntimeError("ccxt не установлен")
    core: list[dict] = []
    tape: dict[str, dict] = {}
    core_set, tape_set, majors = set(CRYPTO_SYMBOLS), set(TAPE_SYMBOLS), set(TAPE_MAJORS)
    wanted = list(dict.fromkeys([*CRYPTO_SYMBOLS, *TAPE_SYMBOLS]))
    if not wanted:
        raise RuntimeError("не заданы пары для опроса")

    for eid in CRYPTO_EXCHANGES:
        cls = getattr(ccxt, eid, None)
        if cls is None:
            continue
        params: dict[str, Any] = {"enableRateLimit": True, "timeout": 12000,
                                  "options": {"fetchCurrencies": False}}
        if PROXY:
            params["aiohttp_proxy"] = PROXY
        exch = cls(params)

        async def one(sym: str) -> tuple[str, dict | None]:
            try:
                t = await exch.fetch_ticker(sym)
                bid, ask = num(t.get("bid")), num(t.get("ask"))
                if bid <= 0 or ask <= 0:
                    return sym, None
                row: dict = {"exchange": eid, "symbol": sym, "bid": bid, "ask": ask}
                if sym in tape_set:
                    change = t.get("percentage")
                    row["tape"] = {
                        "symbol": sym,
                        "price": num(t.get("last")) or (bid + ask) / 2,
                        "change": round(num(change), 2) if change not in (None, "") else None,
                        "group": "major" if sym in majors else "alt",
                    }
                return sym, row
            except Exception:
                return sym, None

        try:
            await exch.load_markets()
            results = await asyncio.gather(*(one(s) for s in wanted))
        finally:
            await exch.close()
        for sym, row in results:
            if row is None:
                continue
            if sym in core_set:
                core.append({"exchange": row["exchange"], "symbol": sym,
                             "bid": row["bid"], "ask": row["ask"]})
            if sym in tape_set and sym not in tape:
                tape[sym] = row["tape"]

    if not core:
        raise RuntimeError("биржи недоступны")
    return core, [tape[s] for s in TAPE_SYMBOLS if s in tape]


def spreads(tickers: list[dict], fee: float) -> list[dict]:
    """Чистый спред для каждой упорядоченной пары бирж по каждому символу."""
    by: dict[str, list[dict]] = {}
    for t in tickers:
        by.setdefault(t["symbol"], []).append(t)
    out = []
    for sym, data in by.items():
        for b in data:
            for s in data:
                if b["exchange"] == s["exchange"]:
                    continue
                gross = (s["bid"] - b["ask"]) / b["ask"]
                net = gross - 2 * fee
                out.append({"symbol": sym, "buy": b["exchange"], "ask": b["ask"],
                            "sell": s["exchange"], "bid": s["bid"],
                            "gross": round(gross * 100, 4), "net": round(net * 100, 4)})
    return sorted(out, key=lambda x: x["net"], reverse=True)
