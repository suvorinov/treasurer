#!/usr/bin/env python3
"""Терминал «Казначей»: FastAPI-дашборд ОФЗ (Мосбиржа ISS) + крипта (ccxt).

Один процесс: фоновый опрос рынка, история в SQLite, серверные HTML-фрагменты
для HTMX и JSON API. При недоступности сети работает на посевных данных (DEMO).
Только наблюдение — торговых операций нет.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import random
import sqlite3
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, asdict
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates

try:
    import ccxt.async_support as ccxt
except Exception:  # библиотека может быть не установлена — уходим в DEMO
    ccxt = None

BASE = Path(__file__).parent
DATA = Path(os.getenv("DATA_DIR", BASE / "data"))
DATA.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / "terminal.db"

ISS_URL = (
    "https://iss.moex.com/iss/engines/stock/markets/bonds/boards/TQOB/"
    "securities.json?iss.meta=off&iss.only=securities,marketdata&limit=100"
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
    local = BASE.parent / "certs" / path.name
    return str(local) if local.is_file() else None


CA_BUNDLE = resolve_ca_bundle()
SSL_INSECURE = os.getenv("SSL_INSECURE", "0") == "1"
PROXY = os.getenv("PROXY_URL") or None
CRYPTO_EXCHANGES = [x.strip() for x in os.getenv("CRYPTO_EXCHANGES", "bybit,bingx").split(",") if x.strip()]
CRYPTO_SYMBOLS = [x.strip() for x in os.getenv("CRYPTO_SYMBOLS", "BTC/USDT,ETH/USDT,SOL/USDT").split(",") if x.strip()]
FEE_RATE = float(os.getenv("FEE_RATE", "0.0001"))
POLL_DEFAULT = int(os.getenv("POLL_INTERVAL", "30"))
IIS_CAP = 400_000.0
NDFL = 0.13


# ------------------------------- модель -------------------------------

@dataclass
class Bond:
    """ОФЗ-ПД с котировкой и параметрами купона."""
    secid: str
    name: str
    isin: str
    face: float
    price: float          # чистая цена, % номинала
    offer: float          # цена покупки, %
    ytm: float            # доходность к погашению, %
    coupon: float         # купон, ₽
    coupon_pct: float     # купон, % годовых
    accrued: float        # НКД, ₽
    next_coupon: str
    maturity: str
    years: float
    freq: int
    n_coupons: int
    turnover: float       # оборот за день, ₽

    @property
    def discount(self) -> float:
        """Дисконт к номиналу, %."""
        return (1.0 - self.price / 100.0) * 100.0

    @property
    def full_price(self) -> float:
        """Полная цена покупки: цена + НКД, ₽."""
        return self.offer / 100.0 * self.face + self.accrued

    @property
    def days_to_coupon(self) -> int:
        """Дней до ближайшего купона."""
        try:
            return (date.fromisoformat(self.next_coupon) - date.today()).days
        except Exception:
            return 9999

    def row(self) -> dict:
        """Словарь для JSON/шаблонов."""
        d = asdict(self)
        d.update(discount=round(self.discount, 2), full_price=round(self.full_price, 2),
                 days_to_coupon=self.days_to_coupon)
        return d


# Посевные данные (реальные котировки конца ноября 2026) — режим DEMO.
SEED = [
    ("SU26238RMFS4", "ОФЗ 26238", 50.42, 16.61, 7.10, 35.40, "2041-05-15", 34.23, "2026-12-02", 501.3),
    ("SU26233RMFS5", "ОФЗ 26233", 54.55, 16.60, 6.10, 30.42, "2035-07-18", 20.10, "2027-01-27", 228.3),
    ("SU26230RMFS1", "ОФЗ 26230", 55.50, 16.80, 7.70, 38.39, "2039-03-16", 12.00, "2027-03-31", 60.9),
    ("SU26240RMFS0", "ОФЗ 26240", 56.10, 16.70, 7.00, 34.90, "2036-07-30", 20.30, "2027-02-10", 391.5),
    ("SU26225RMFS1", "ОФЗ 26225", 63.03, 16.50, 7.25, 36.15, "2034-05-10", 1.60, "2027-05-19", 23.8),
    ("SU26243RMFS4", "ОФЗ 26243", 66.60, 17.00, 9.80, 48.87, "2038-05-19", 47.30, "2026-12-02", 52.5),
    ("SU26221RMFS0", "ОФЗ 26221", 68.64, 16.30, 7.70, 38.39, "2033-03-23", 12.00, "2027-03-31", 37.5),
    ("SU26235RMFS0", "ОФЗ 26235", 71.19, 15.90, 5.90, 29.42, "2031-03-12", 11.50, "2027-03-17", 230.5),
    ("SU26239RMFS2", "ОФЗ 26239", 72.44, 16.00, 6.90, 34.41, "2031-07-23", 22.70, "2027-01-27", 165.7),
    ("SU26218RMFS6", "ОФЗ 26218", 77.15, 16.00, 8.50, 42.38, "2031-09-17", 14.90, "2027-03-24", 1380.9),
    ("SU26241RMFS8", "ОФЗ 26241", 77.18, 16.10, 9.50, 47.37, "2032-11-17", 0.30, "2027-05-26", 85.2),
    ("SU26248RMFS3", "ОФЗ 26248", 78.00, 17.00, 12.20, 61.08, "2040-05-16", 59.10, "2026-12-02", 1081.9),
    ("SU26247RMFS5", "ОФЗ 26247", 78.38, 17.00, 12.20, 61.08, "2039-05-11", 0.30, "2027-05-26", 1435.8),
    ("SU26250RMFS9", "ОФЗ 26250", 78.40, 17.00, 12.00, 59.84, "2037-06-10", 51.00, "2026-12-23", 1210.4),
    ("SU26246RMFS7", "ОФЗ 26246", 79.50, 17.00, 12.00, 59.84, "2036-03-12", 21.00, "2027-03-24", 185.0),
    ("SU26244RMFS2", "ОФЗ 26244", 79.73, 16.70, 11.30, 56.10, "2034-03-15", 19.70, "2027-03-24", 166.1),
    ("SU26245RMFS9", "ОФЗ 26245", 79.98, 17.00, 12.00, 59.84, "2035-09-26", 16.40, "2027-04-07", 1552.6),
    ("SU26228RMFS5", "ОФЗ 26228", 81.26, 15.50, 7.70, 38.15, "2030-04-10", 9.00, "2027-04-14", 72.6),
    ("SU26254RMFS1", "ОФЗ 26254", 81.76, 17.00, 13.00, 64.82, "2040-10-03", 12.80, "2027-04-21", 1592.8),
    ("SU26253RMFS3", "ОФЗ 26253", 82.58, 17.00, 13.00, 64.82, "2038-10-06", 12.80, "2027-04-21", 1287.1),
    ("SU26249RMFS1", "ОФЗ 26249", 83.45, 16.20, 11.00, 54.85, "2032-06-16", 46.70, "2026-12-23", 790.2),
    ("SU26224RMFS4", "ОФЗ 26224", 84.39, 15.20, 6.90, 34.41, "2029-05-23", 18.20, "2027-05-26", 120.4),
    ("SU26251RMFS7", "ОФЗ 26251", 84.25, 15.70, 9.50, 47.37, "2030-08-28", 22.10, "2027-03-03", 1953.4),
    ("SU26237RMFS6", "ОФЗ 26237", 84.93, 15.00, 6.70, 33.41, "2029-03-14", 15.40, "2027-03-17", 95.1),
    ("SU26252RMFS5", "ОФЗ 26252", 85.85, 16.60, 12.50, 62.33, "2033-10-12", 12.30, "2027-04-21", 1612.8),
    ("SU26242RMFS6", "ОФЗ 26242", 87.48, 15.20, 9.00, 44.88, "2029-08-29", 21.00, "2027-03-03", 84.3),
    ("SU26236RMFS8", "ОФЗ 26236", 88.67, 14.80, 5.70, 28.42, "2028-05-17", 12.60, "2027-05-19", 60.2),
    ("SU26212RMFS9", "ОФЗ 26212", 92.70, 14.50, 7.05, 35.15, "2028-01-19", 17.80, "2027-01-20", 140.7),
    ("SU26232RMFS7", "ОФЗ 26232", 94.15, 14.20, 6.00, 29.92, "2027-10-06", 8.10, "2027-04-07", 80.5),
    ("SU26207RMFS9", "ОФЗ 26207", 98.65, 13.80, 8.15, 40.64, "2027-02-03", 22.40, "2027-02-03", 200.9),
]

SEED_CRYPTO = {
    "bybit": {"BTC/USDT": (97250.30, 97252.10), "ETH/USDT": (3418.40, 3418.95), "SOL/USDT": (214.02, 214.10)},
    "bingx": {"BTC/USDT": (97288.60, 97290.40), "ETH/USDT": (3421.10, 3421.70), "SOL/USDT": (216.80, 216.94)},
}


def seed_bonds(jitter: bool = False) -> list[Bond]:
    """Собирает посевной список ОФЗ (при недоступности Мосбиржи)."""
    out = []
    today = date.today()
    for secid, name, price, ytm, cpct, coup, mat, nkd, nxt, turn in SEED:
        p = price + (random.gauss(0, 0.12) if jitter else 0)
        y = ytm + (random.gauss(0, 0.03) if jitter else 0)
        years = (date.fromisoformat(mat) - today).days / 365.25
        out.append(Bond(secid, name, secid.replace("SU", "RU").replace("RMFS", "RMFS"), 1000.0,
                        round(p, 2), round(p + 0.03, 2), round(y, 2), coup, cpct, nkd,
                        nxt, mat, round(years, 2), 2, max(1, round(years * 2)), turn * 1e6))
    return out


def seed_crypto(jitter: bool = False) -> list[dict]:
    """Посевные котировки крипты (при недоступности бирж)."""
    rows = []
    for ex, symbols in SEED_CRYPTO.items():
        for sym, (bid, ask) in symbols.items():
            k = 1 + (random.gauss(0, 0.0006) if jitter else 0)
            rows.append({"exchange": ex, "symbol": sym, "bid": round(bid * k, 2), "ask": round(ask * k, 2)})
    return rows


# ------------------------------- база -------------------------------

_lock = threading.Lock()


def db() -> sqlite3.Connection:
    """Соединение с SQLite (WAL — читатель не блокирует писателя)."""
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    """Создаёт таблицы истории, наблюдения, алертов и событий."""
    with _lock, db() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript("""
        CREATE TABLE IF NOT EXISTS ofz_hist(ts TEXT, secid TEXT, price REAL, ytm REAL);
        CREATE TABLE IF NOT EXISTS cr_hist(ts TEXT, symbol TEXT, net REAL);
        CREATE TABLE IF NOT EXISTS watch(secid TEXT PRIMARY KEY, pos INTEGER, added TEXT);
        CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT,
            target TEXT, op TEXT, value REAL, note TEXT, created TEXT);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT,
            level TEXT, kind TEXT, msg TEXT);
        CREATE INDEX IF NOT EXISTS ix_oh ON ofz_hist(secid, ts);
        CREATE INDEX IF NOT EXISTS ix_ch ON cr_hist(symbol, ts);
        """)


def q(sql: str, args: tuple = ()) -> list[dict]:
    """SELECT в список словарей."""
    with _lock, db() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def ex(sql: str, args: tuple = ()) -> int:
    """INSERT/UPDATE/DELETE, возвращает lastrowid."""
    with _lock, db() as c:
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid


def push_event(level: str, kind: str, msg: str) -> None:
    """Записывает событие в ленту."""
    ex("INSERT INTO events(ts,level,kind,msg) VALUES(?,?,?,?)",
       (datetime.now().isoformat(timespec="seconds"), level, kind, msg))


# ------------------------------- рынок -------------------------------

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


async def fetch_crypto() -> list[dict]:
    """Опрашивает биржи через ccxt; недоступные исключаются молча."""
    if ccxt is None:
        raise RuntimeError("ccxt не установлен")
    rows: list[dict] = []
    for eid in CRYPTO_EXCHANGES:
        cls = getattr(ccxt, eid, None)
        if cls is None:
            continue
        params: dict[str, Any] = {"enableRateLimit": True, "timeout": 12000,
                                  "options": {"fetchCurrencies": False}}
        if PROXY:
            params["aiohttp_proxy"] = PROXY
        exch = cls(params)
        try:
            await exch.load_markets()
            for sym in CRYPTO_SYMBOLS:
                try:
                    t = await exch.fetch_ticker(sym)
                    bid, ask = num(t.get("bid")), num(t.get("ask"))
                    if bid > 0 and ask > 0:
                        rows.append({"exchange": eid, "symbol": sym, "bid": bid, "ask": ask})
                except Exception:
                    continue
        finally:
            await exch.close()
    if not rows:
        raise RuntimeError("биржи недоступны")
    return rows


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


def rank_key(b: Bond, metric: str) -> float:
    """Ключ ранжирования: доходность / дисконт / компромисс."""
    if metric == "discount":
        return b.discount
    if metric == "score":
        return b.ytm + 0.2 * b.discount
    return b.ytm


def select(bonds: list[Bond], horizon: float, minturn: float, metric: str) -> list[Bond]:
    """Фильтр по горизонту и ликвидности + сортировка по метрике."""
    ok = [b for b in bonds if b.years <= horizon + 0.01 and b.turnover >= minturn]
    return sorted(ok, key=lambda b: rank_key(b, metric), reverse=True)


# ------------------------------- расчёты -------------------------------

def simulate(b: Bond, budget: float, account: str, mode: str, commission: float) -> dict:
    """Покупка пакета + реинвест купонов в тот же выпуск до погашения."""
    tax = 0.0 if account == "iis" else 0.13
    p0 = b.full_price * (1 + commission)
    if p0 <= 0 or budget <= 0:
        return {}
    n0 = math.floor(budget / p0)
    cash = budget - n0 * p0
    n = n0
    first = b.coupon - tax * max(0.0, b.coupon - b.accrued)
    later = b.coupon * (1 - tax)
    r = (1 + b.ytm / 100.0) ** (1.0 / b.freq) - 1 if b.ytm > 0 else 0.0
    gross = taxed = 0.0
    for i in range(b.n_coupons):
        g = n * b.coupon
        nt = n * (first if i == 0 else later)
        gross += g
        taxed += g - nt
        cash += nt
        if i == b.n_coupons - 1 or mode == "none":
            continue
        k = b.n_coupons - 1 - i
        if mode == "flat":
            price = b.offer / 100.0 * b.face
        elif mode == "par":
            price = b.face
        else:
            price = (b.coupon * (1 - (1 + r) ** -k) / r + b.face * (1 + r) ** -k) if r > 0 else b.face
        price *= (1 + commission)
        buy = math.floor(cash / price)
        n += buy
        cash -= buy * price
    final = n * b.face + cash
    cagr = ((final / budget) ** (1 / b.years) - 1) * 100 if b.years > 0 else 0.0
    ded = min(budget, IIS_CAP) * NDFL if account == "iis" else 0.0
    return {"budget": round(budget), "account": account, "bonds_in": n0, "bonds_out": n,
            "final": round(final), "coupons": round(gross), "tax": round(taxed),
            "deduction": round(ded), "total": round(final + ded), "cagr": round(cagr, 2)}


def ladder(bonds: list[Bond], horizon: float, rungs: int, budget: float,
           metric: str, commission: float, tol: float = 1.5) -> list[dict]:
    """Лесенка погашений: ступени от 5 лет (мин. срок ИИС-3) до горизонта."""
    rungs = rungs or (3 if horizon <= 7 else 4 if horizon <= 10 else 5)
    start = min(5.0, horizon)
    targets = [horizon] if rungs == 1 else [round(start + i * (horizon - start) / (rungs - 1), 2) for i in range(rungs)]
    per = budget / len(targets)
    used: set[str] = set()
    out = []
    for t in targets:
        pool = [b for b in bonds if abs(b.years - t) <= tol and b.secid not in used]
        if not pool:
            pool = [b for b in bonds if b.secid not in used]
        if not pool:
            continue
        pool.sort(key=lambda b: (abs(b.years - t), -rank_key(b, metric)))
        b = pool[0]
        used.add(b.secid)
        res = simulate(b, per, "iis", "ytm", commission)
        res.update(target=t, secid=b.secid, name=b.name, maturity=b.maturity,
                   years=b.years, ytm=b.ytm, price=b.price)
        out.append(res)
    return out


# ------------------------------- состояние -------------------------------

class State:
    """Снимок рынка в памяти + служебный статус."""

    def __init__(self) -> None:
        self.bonds: list[Bond] = seed_bonds()
        self.tickers: list[dict] = seed_crypto()
        self.mode = "demo"
        self.ofz_error = ""
        self.crypto_error = ""
        self.updated = datetime.now().isoformat(timespec="seconds")
        self.leader: Optional[str] = None
        self.cycles = 0


ST = State()


async def poll_once(force_live: bool = False) -> None:
    """Один цикл опроса: рынок → история → события."""
    jitter = ST.mode == "demo" and ST.cycles > 0
    try:
        bonds = await fetch_ofz()
        if bonds:
            ST.bonds = bonds
            ST.ofz_error = ""
        else:
            raise RuntimeError("пустой ответ Мосбиржи")
    except Exception as e:
        ST.ofz_error = str(e)[:180]
        ST.bonds = seed_bonds(jitter=True)
    try:
        ST.tickers = await fetch_crypto()
        ST.crypto_error = ""
    except Exception as e:
        ST.crypto_error = str(e)[:180]
        ST.tickers = seed_crypto(jitter=True)

    ST.mode = "live" if not ST.ofz_error and not ST.crypto_error else "demo"
    ST.updated = datetime.now().isoformat(timespec="seconds")
    ST.cycles += 1

    ts = datetime.now().isoformat(timespec="seconds")
    ranked = select(ST.bonds, 15, 5e6, "ytm")
    if ranked:
        lead = ranked[0]
        if ST.leader and ST.leader != lead.secid:
            push_event("warn", "leader", f"Смена лидера по YTM: {ST.leader} → {lead.secid} ({lead.ytm:.2f}%)")
        ST.leader = lead.secid
        with _lock, db() as c:
            c.executemany("INSERT INTO ofz_hist VALUES(?,?,?,?)",
                          [(ts, b.secid, b.price, b.ytm) for b in ST.bonds])
            c.commit()
        for b in ST.bonds:
            if 0 <= b.days_to_coupon <= 7:
                last = q("SELECT msg FROM events WHERE kind='coupon' AND msg LIKE ? ORDER BY id DESC LIMIT 1",
                         (f"%{b.secid}%",))
                if not last:
                    push_event("info", "coupon", f"{b.name}: купон {b.coupon:.2f} ₽ через {b.days_to_coupon} дн. — пора докупать")

    sp = spreads(ST.tickers, FEE_RATE)
    if sp:
        with _lock, db() as c:
            c.executemany("INSERT INTO cr_hist VALUES(?,?,?)",
                          [(ts, s["symbol"], s["net"]) for s in sp[:12]])
            c.commit()

    for a in q("SELECT * FROM alerts"):
        val, hit, txt = a["value"], False, ""
        if a["kind"] == "ytm":
            b = next((x for x in ST.bonds if x.secid == a["target"]), None)
            if b:
                hit = b.ytm >= val if a["op"] == "gte" else b.ytm <= val
                txt = f"{b.name}: YTM {b.ytm:.2f}% {'≥' if a['op']=='gte' else '≤'} {val:.2f}%"
        elif a["kind"] == "price":
            b = next((x for x in ST.bonds if x.secid == a["target"]), None)
            if b:
                hit = b.price <= val if a["op"] == "lte" else b.price >= val
                txt = f"{b.name}: цена {b.price:.2f}% {'≤' if a['op']=='lte' else '≥'} {val:.2f}%"
        elif a["kind"] == "spread":
            s = next((x for x in sp if x["symbol"] == a["target"]), None)
            if s:
                hit = s["net"] >= val
                txt = f"{s['symbol']}: спред {s['net']:.2f}% ≥ {val:.2f}% ({s['buy']}→{s['sell']})"
        if hit:
            recent = q("SELECT id FROM events WHERE kind='alert' AND msg=? ORDER BY id DESC LIMIT 1", (txt,))
            if not recent:
                push_event("ok", "alert", txt)

    ex("DELETE FROM ofz_hist WHERE ts < ?", ((datetime.now() - timedelta(days=7)).isoformat(),))
    ex("DELETE FROM cr_hist WHERE ts < ?", ((datetime.now() - timedelta(days=7)).isoformat(),))


async def loop() -> None:
    """Фоновый цикл опроса с адаптивной паузой."""
    while True:
        await poll_once()
        await asyncio.sleep(max(10, POLL_DEFAULT))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Старт/остановка фонового опроса."""
    init_db()
    if not q("SELECT * FROM watch"):
        for i, s in enumerate(["SU26238RMFS4", "SU26233RMFS4", "SU26240RMFS0"]):
            ex("INSERT OR IGNORE INTO watch VALUES(?,?,?)", (s, i, datetime.now().isoformat()))
    if not q("SELECT * FROM alerts"):
        ex("INSERT INTO alerts(kind,target,op,value,note,created) VALUES(?,?,?,?,?,?)",
           ("spread", "SOL/USDT", "gte", 0.01, "Арбитражное окно", datetime.now().isoformat()))
        ex("INSERT INTO alerts(kind,target,op,value,note,created) VALUES(?,?,?,?,?,?)",
           ("ytm", "SU26238RMFS4", "gte", 17.0, "Доходность выше 17%", datetime.now().isoformat()))
    push_event("info", "system", "Терминал запущен")
    task = asyncio.create_task(loop())
    yield
    task.cancel()


app = FastAPI(title="Казначей · ОФЗ и крипта", lifespan=lifespan)
tpl = Jinja2Templates(directory=str(BASE / "templates"))


# ------------------------------- параметры -------------------------------

def params(r: Request) -> dict:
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


def view_bonds(p: dict) -> list[Bond]:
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


def money(v: float) -> str:
    """Форматирует сумму с неразрывными пробелами."""
    return f"{v:,.0f}".replace(",", "\u2009")


# ------------------------------- фрагменты -------------------------------

@app.get("/frag/ofz", response_class=HTMLResponse)
async def frag_ofz(r: Request) -> str:
    """Таблица ОФЗ для HTMX-подмены."""
    p = params(r)
    rows = view_bonds(p)
    watch = {w["secid"] for w in q("SELECT * FROM watch")}
    lead = select(ST.bonds, p["horizon"], p["minturn"], p["metric"])
    lead_id = lead[0].secid if lead else ""
    if not rows:
        return ('<div class="empty"><b>Ничего не найдено</b>'
                '<span>Ослабьте фильтр ликвидности или увеличьте горизонт.</span></div>')
    body = []
    for b in rows:
        d = b.discount
        tone = "t-gold" if d >= 45 else "t-amber" if d >= 30 else "t-cyan" if d >= 15 else "t-slate"
        star = "on" if b.secid in watch else ""
        crown = '<span class="crown" title="Лидер по выбранной метрике">◆</span>' if b.secid == lead_id else ""
        soon = b.days_to_coupon <= 7
        body.append(f"""
        <tr class="row" data-secid="{b.secid}" tabindex="0">
          <td class="c-chk"><input type="checkbox" class="chk" data-secid="{b.secid}" aria-label="Выбрать {escape(b.name)}"></td>
          <td class="c-star"><button class="star {star}" data-watch="{b.secid}" title="В наблюдение" aria-label="Наблюдать">★</button></td>
          <td class="c-name"><div class="nm">{escape(b.name)}{crown}</div><div class="sub">{b.secid}</div></td>
          <td class="num">{b.price:.2f}<span class="unit">%</span></td>
          <td class="num"><span class="pill {tone}">−{d:.1f}%</span></td>
          <td class="num strong">{b.ytm:.2f}<span class="unit">%</span></td>
          <td class="num">{b.coupon_pct:.2f}<span class="unit">%</span></td>
          <td class="num">{b.coupon:.2f}<span class="unit">₽</span></td>
          <td class="num {'soon' if soon else ''}">{b.days_to_coupon}<span class="unit">дн</span></td>
          <td class="num">{b.years:.1f}</td>
          <td class="num">{b.turnover/1e6:.0f}</td>
          <td class="c-go"><span class="chev">›</span></td>
        </tr>""")
    heads = [("name", "Выпуск"), ("price", "Цена"), ("discount", "Дисконт"), ("ytm", "YTM"),
             ("coupon", "Купон %"), ("", "Купон ₽"), ("", "До купона"), ("years", "Лет"),
             ("turnover", "Оборот, млн")]
    th = []
    for k, label in heads:
        active = p["sort"] == k
        arrow = "▼" if p["dir"] == "desc" else "▲"
        attr = f'data-sort="{k}"' if k else ""
        th.append(f'<th class="{"num" if k not in ("name",) else ""} {"act" if active else ""}" {attr}>'
                  f'{label}{f"<i>{arrow}</i>" if active and k else ""}</th>')
    return f"""
    <div class="tbl-wrap">
      <table class="tbl">
        <thead><tr><th class="c-chk"><input type="checkbox" id="chk-all" aria-label="Выбрать все"></th><th class="c-star"></th>{''.join(th)}<th class="c-go"></th></tr></thead>
        <tbody>{''.join(body)}</tbody>
      </table>
    </div>
    <div class="tbl-foot"><span>Показано <b>{len(rows)}</b> выпусков · горизонт {p['horizon']:g} лет · метрика <b>{p['metric']}</b></span>
    <span class="src">{'Мосбиржа ISS · TQOB' if not ST.ofz_error else 'Посевные данные (сеть недоступна)'}</span></div>"""


@app.get("/frag/crypto", response_class=HTMLResponse)
async def frag_crypto(r: Request) -> str:
    """Таблица спредов и котировок по биржам."""
    p = params(r)
    sp = spreads(ST.tickers, FEE_RATE)
    raw = spreads(ST.tickers, 0.0)
    max_gross = raw[0]["gross"] if raw else 0.0
    if p["q"]:
        sp = [s for s in sp if p["q"] in s["symbol"].lower()]
    best = {s["symbol"]: s for s in sp}
    bars = []
    for sym, s in best.items():
        w = max(2, min(100, abs(s["net"]) / max(0.01, p["spread"]) * 50))
        good = s["net"] >= p["spread"]
        bars.append(f"""
        <div class="sp-row">
          <div class="sp-sym">{escape(sym)}</div>
          <div class="sp-track"><div class="sp-fill {'ok' if good else 'idle'}" style="width:{w:.1f}%"></div>
            <div class="sp-mark" style="left:50%"></div></div>
          <div class="sp-val {'ok' if good else ''}">{s['net']:+.3f}%</div>
          <div class="sp-route">{s['buy']} → {s['sell']}</div>
        </div>""")
    rows = []
    for s in sp[:14]:
        good = s["net"] >= p["spread"]
        rows.append(f"""
        <tr class="row {'hit' if good else ''}">
          <td class="c-name"><div class="nm">{escape(s['symbol'])}</div></td>
          <td>{s['buy']}</td><td class="num">{s['ask']:,.2f}</td>
          <td>{s['sell']}</td><td class="num">{s['bid']:,.2f}</td>
          <td class="num">{s['gross']:+.3f}%</td>
          <td class="num strong {'ok' if good else 'dim'}">{s['net']:+.3f}%</td>
        </tr>""")
    info = ''
    if p["q"] and not sp:
        info = (f'<div class="note warn">Поиск «{escape(p["q"])}» не дал спредов. '
                f'Очистите поле поиска, чтобы увидеть все пары.</div>')
    elif not any(s["net"] >= p["spread"] for s in sp):
        info = (f'<div class="note warn">Возможностей выше порога {p["spread"]:.3f}% нет: '
                f'максимальный валовый спред {max_gross:+.3f}%, комиссия {2 * FEE_RATE * 100:.3f}% '
                f'(в обе стороны). Таблица ниже показывает все котировки.</div>')
    return f"""
    <div class="sp-bars">{''.join(bars)}</div>
    {info}
    <div class="tbl-wrap short">
      <table class="tbl">
        <thead><tr><th>Пара</th><th>Купить</th><th class="num">Ask</th><th>Продать</th><th class="num">Bid</th><th class="num">Валовый</th><th class="num">Чистый</th></tr></thead>
        <tbody>{''.join(rows) or '<tr><td colspan="7" class="dim">Нет данных</td></tr>'}</tbody>
      </table>
    </div>
    <div class="tbl-foot"><span>Комиссия учтена дважды: {FEE_RATE*100:.2f}% × 2 · порог <b>{p['spread']:.2f}%</b></span>
    <span class="src">{'ccxt · ' + ', '.join(CRYPTO_EXCHANGES) if not ST.crypto_error else 'Посевные данные (биржи недоступны)'}</span></div>"""


@app.get("/frag/calc", response_class=HTMLResponse)
async def frag_calc(r: Request) -> str:
    """Сравнение обычного счёта и ИИС-3 для трёх бюджетов."""
    p = params(r)
    ranked = select(ST.bonds, p["horizon"], p["minturn"], p["metric"])
    # Калькулятор не должен пустовать из-за жёстких фильтров таблицы:
    # при отсутствии выборки берём любой выпуск из текущего снимка.
    if not ranked:
        ranked = select(ST.bonds, 30, 0, "ytm") or seed_bonds()
    secid = r.query_params.get("secid")
    b = next((x for x in ranked if x.secid == secid), None) if secid else (ranked[0] if ranked else None)
    if not b:
        return '<div class="empty"><b>Нет выпуска для расчёта</b><span>Измените фильтры.</span></div>'
    budgets = [p["budget"], p["budget"] * 2, p["budget"] * 3]
    cards, maxv = [], 1
    data = []
    for bud in budgets:
        reg = simulate(b, bud, "regular", p["mode"], p["commission"])
        iis = simulate(b, bud, "iis", p["mode"], p["commission"])
        data.append((bud, reg, iis))
        maxv = max(maxv, iis["total"])
    for bud, reg, iis in data:
        gain = iis["total"] - reg["final"]
        cards.append(f"""
        <div class="calc-card">
          <div class="calc-head"><span class="calc-bud">{money(bud)} ₽</span><span class="calc-gain">+{money(gain)} ₽</span></div>
          <div class="calc-bars">
            <div class="cb"><span class="cb-l">Обычный</span><div class="cb-t"><div class="cb-f reg" style="width:{reg['final']/maxv*100:.1f}%"></div></div><span class="cb-v">{money(reg['final'])}</span></div>
            <div class="cb"><span class="cb-l">ИИС-3</span><div class="cb-t"><div class="cb-f iis" style="width:{iis['total']/maxv*100:.1f}%"></div></div><span class="cb-v">{money(iis['total'])}</span></div>
          </div>
          <div class="calc-meta">
            <span>{reg['bonds_in']} → <b>{iis['bonds_out']}</b> шт</span>
            <span>CAGR <b class="ok">{iis['cagr']:.2f}%</b> / {reg['cagr']:.2f}%</span>
            <span>Вычет <b>{money(iis['deduction'])} ₽</b></span>
            <span>НДФЛ купонов <b>{money(reg['tax'])} ₽</b></span>
          </div>
        </div>""")
    return f"""
    <div class="calc-top">
      <div><span class="lbl">Выпуск</span><b>{escape(b.name)}</b> <span class="dim">{b.secid}</span></div>
      <div><span class="lbl">Погашение</span><b>{b.maturity}</b> <span class="dim">{b.years:.1f} лет · {b.n_coupons} купонов</span></div>
      <div><span class="lbl">Вход</span><b>{b.full_price:,.2f} ₽</b> <span class="dim">цена {b.price:.2f}% + НКД {b.accrued:.2f}</span></div>
      <div><span class="lbl">Модель</span><b>{p['mode']}</b> <span class="dim">реинвест в тот же выпуск</span></div>
    </div>
    <div class="calc-grid">{''.join(cards)}</div>"""


@app.get("/frag/ladder", response_class=HTMLResponse)
async def frag_ladder(r: Request) -> str:
    """Лесенка погашений под горизонт внутри ИИС-3."""
    p = params(r)
    pool = select(ST.bonds, p["horizon"] + 1.5, p["minturn"], p["metric"])
    rows = ladder(pool, p["horizon"], p["rungs"], p["budget"], p["metric"], p["commission"])
    if not rows:
        return '<div class="empty"><b>Не удалось построить лесенку</b><span>Увеличьте горизонт.</span></div>'
    total = sum(x["final"] for x in rows)
    ded = min(p["budget"], IIS_CAP) * NDFL
    items = []
    for x in rows:
        left = x["years"] / max(p["horizon"], 1) * 100
        items.append(f"""
        <div class="rung" data-secid="{x['secid']}" tabindex="0">
          <div class="rung-line"><div class="rung-dot" style="left:{min(98,left):.1f}%"></div></div>
          <div class="rung-body">
            <div class="rung-t"><b>{x['name']}</b><span class="dim">{x['maturity']} · {x['years']:.1f} лет</span></div>
            <div class="rung-n">
              <span>YTM <b>{x['ytm']:.2f}%</b></span><span>Цена <b>{x['price']:.2f}%</b></span>
              <span>Вложено <b>{money(x['budget'])} ₽</b></span><span>{x['bonds_in']} шт → <b>{money(x['final'])} ₽</b></span>
              <span class="ok">CAGR {x['cagr']:.2f}%</span>
            </div>
          </div>
        </div>""")
    warn = ('<div class="note warn">Горизонт меньше 5 лет — минимального срока ИИС-3. '
            'Ранние погашения нельзя выводить без потери льгот: реинвестируйте внутри счёта.</div>'
            if p["horizon"] < 5 else '')
    return f"""
    {warn}
    <div class="rungs">{''.join(items)}</div>
    <div class="ladder-sum">
      <div><span class="lbl">Ступеней</span><b>{len(rows)}</b></div>
      <div><span class="lbl">Бюджет</span><b>{money(p['budget'])} ₽</b></div>
      <div><span class="lbl">Сумма итогов ступеней</span><b>{money(total)} ₽</b><span class="dim">даты разные</span></div>
      <div><span class="lbl">Вычет на взносы</span><b class="ok">{money(ded)} ₽</b></div>
    </div>"""


# ------------------------------- API -------------------------------

@app.get("/", response_class=HTMLResponse)
async def index(r: Request):
    """Главная страница терминала.

    Фрагменты рендерятся сразу на сервере: данные видны даже до запуска JS
    и при любых сбоях HTMX. Далее их обновляет tick() через те же URL.
    """
    return tpl.TemplateResponse(request=r, name="index.html", context={
        "ofz": await frag_ofz(r),
        "crypto": await frag_crypto(r),
        "calc": await frag_calc(r),
        "ladder": await frag_ladder(r),
    })


@app.get("/api/state")
async def api_state(r: Request) -> JSONResponse:
    """Полный снимок для KPI, графиков, ленты и звука."""
    p = params(r)
    ranked = select(ST.bonds, p["horizon"], p["minturn"], p["metric"])
    lead = ranked[0] if ranked else None
    sp = spreads(ST.tickers, FEE_RATE)
    best_sp = sp[0] if sp else None
    hist_ytm, hist_sp = [], []
    if lead:
        hist_ytm = [x["ytm"] for x in q(
            "SELECT ytm FROM ofz_hist WHERE secid=? ORDER BY ts DESC LIMIT 60", (lead.secid,))][::-1]
    if best_sp:
        hist_sp = [x["net"] for x in q(
            "SELECT net FROM cr_hist WHERE symbol=? ORDER BY ts DESC LIMIT 60", (best_sp["symbol"],))][::-1]
    curve = [{"secid": b.secid, "name": b.name, "x": b.years, "y": b.ytm,
              "d": round(b.discount, 1), "price": b.price}
             for b in sorted(ST.bonds, key=lambda x: x.years) if b.turnover >= p["minturn"]]
    watch_rows = q("SELECT * FROM watch ORDER BY pos")
    wmap = {b.secid: b for b in ST.bonds}
    watchlist = [wmap[w["secid"]].row() for w in watch_rows if w["secid"] in wmap]
    return JSONResponse({
        "mode": ST.mode, "updated": ST.updated, "cycles": ST.cycles,
        "ofz_error": ST.ofz_error, "crypto_error": ST.crypto_error,
        "leader": lead.row() if lead else None,
        "best_spread": best_sp,
        "hist_ytm": hist_ytm, "hist_spread": hist_sp,
        "curve": curve, "watchlist": watchlist,
        "alerts": q("SELECT * FROM alerts ORDER BY id DESC"),
        "events": q("SELECT * FROM events ORDER BY id DESC LIMIT 40"),
        "counts": {"bonds": len(ST.bonds), "shown": len(ranked),
                   "opps": sum(1 for s in sp if s["net"] >= p["spread"])},
        "fee": FEE_RATE, "exchanges": CRYPTO_EXCHANGES, "symbols": CRYPTO_SYMBOLS,
    })


@app.get("/api/bond/{secid}")
async def api_bond(secid: str, r: Request) -> JSONResponse:
    """Карточка выпуска: параметры, история, расчёт, ближайшие купоны."""
    p = params(r)
    b = next((x for x in ST.bonds if x.secid == secid), None)
    if not b:
        return JSONResponse({"error": "not found"}, status_code=404)
    hist = q("SELECT ts,price,ytm FROM ofz_hist WHERE secid=? ORDER BY ts DESC LIMIT 120", (secid,))[::-1]
    coupons = []
    try:
        d0 = date.fromisoformat(b.next_coupon)
        step = round(365 / b.freq)
        for i in range(min(8, b.n_coupons)):
            d = d0 + timedelta(days=step * i)
            if d <= date.fromisoformat(b.maturity) + timedelta(days=3):
                coupons.append({"date": d.isoformat(), "amount": b.coupon})
    except Exception:
        pass
    return JSONResponse({
        "bond": b.row(), "hist": hist, "coupons": coupons,
        "regular": simulate(b, p["budget"], "regular", p["mode"], p["commission"]),
        "iis": simulate(b, p["budget"], "iis", p["mode"], p["commission"]),
        "watched": bool(q("SELECT 1 FROM watch WHERE secid=?", (secid,))),
    })


@app.get("/api/ofz")
async def api_ofz(r: Request) -> JSONResponse:
    """JSON текущей выборки (для экспорта и интеграции)."""
    return JSONResponse([b.row() for b in view_bonds(params(r))])


@app.post("/api/watch")
async def api_watch(r: Request) -> JSONResponse:
    """Переключает наблюдение за выпуском (оптимистично на клиенте)."""
    body = await r.json()
    secid = str(body.get("secid", ""))
    if not any(b.secid == secid for b in ST.bonds):
        return JSONResponse({"error": "unknown secid"}, status_code=400)
    exists = q("SELECT 1 FROM watch WHERE secid=?", (secid,))
    if exists:
        ex("DELETE FROM watch WHERE secid=?", (secid,))
        return JSONResponse({"watched": False, "secid": secid})
    pos = (q("SELECT COALESCE(MAX(pos),-1) m FROM watch")[0]["m"] or 0) + 1
    ex("INSERT INTO watch VALUES(?,?,?)", (secid, pos, datetime.now().isoformat()))
    return JSONResponse({"watched": True, "secid": secid})


@app.post("/api/watch/reorder")
async def api_reorder(r: Request) -> JSONResponse:
    """Сохраняет порядок наблюдения после перетаскивания."""
    body = await r.json()
    for i, s in enumerate(body.get("order", [])):
        ex("UPDATE watch SET pos=? WHERE secid=?", (i, str(s)))
    return JSONResponse({"ok": True})


@app.post("/api/watch/bulk")
async def api_bulk(r: Request) -> JSONResponse:
    """Массовое добавление/снятие наблюдения."""
    body = await r.json()
    ids = [str(x) for x in body.get("secids", [])]
    on = bool(body.get("on", True))
    for s in ids:
        if on:
            pos = (q("SELECT COALESCE(MAX(pos),-1) m FROM watch")[0]["m"] or 0) + 1
            ex("INSERT OR IGNORE INTO watch VALUES(?,?,?)", (s, pos, datetime.now().isoformat()))
        else:
            ex("DELETE FROM watch WHERE secid=?", (s,))
    return JSONResponse({"ok": True, "count": len(ids), "on": on})


@app.post("/api/alerts")
async def api_alert(r: Request) -> JSONResponse:
    """Создаёт условие оповещения."""
    b = await r.json()
    kind = b.get("kind", "ytm")
    if kind not in ("ytm", "price", "spread"):
        return JSONResponse({"error": "bad kind"}, status_code=400)
    aid = ex("INSERT INTO alerts(kind,target,op,value,note,created) VALUES(?,?,?,?,?,?)",
             (kind, str(b.get("target", "")), str(b.get("op", "gte")),
              float(b.get("value", 0)), str(b.get("note", "")), datetime.now().isoformat()))
    push_event("info", "system", f"Создано оповещение #{aid}: {kind} {b.get('target')}")
    return JSONResponse({"id": aid})


@app.delete("/api/alerts/{aid}")
async def api_alert_del(aid: int) -> JSONResponse:
    """Удаляет оповещение (клиент показывает «Отменить»)."""
    row = q("SELECT * FROM alerts WHERE id=?", (aid,))
    ex("DELETE FROM alerts WHERE id=?", (aid,))
    return JSONResponse({"ok": True, "deleted": row[0] if row else None})


@app.post("/api/alerts/restore")
async def api_alert_restore(r: Request) -> JSONResponse:
    """Восстанавливает удалённое оповещение (undo)."""
    b = await r.json()
    d = b.get("deleted") or {}
    if d:
        ex("INSERT INTO alerts(kind,target,op,value,note,created) VALUES(?,?,?,?,?,?)",
           (d.get("kind"), d.get("target"), d.get("op"), d.get("value"),
            d.get("note", ""), d.get("created", datetime.now().isoformat())))
    return JSONResponse({"ok": True})


@app.post("/api/reconnect")
async def api_reconnect() -> JSONResponse:
    """Принудительная попытка выйти на живые данные."""
    await poll_once(force_live=True)
    return JSONResponse({"mode": ST.mode, "ofz_error": ST.ofz_error, "crypto_error": ST.crypto_error})


@app.get("/export.csv")
async def export_csv(r: Request) -> PlainTextResponse:
    """Выгрузка текущей выборки ОФЗ в CSV."""
    rows = view_bonds(params(r))
    head = "secid;name;price_pct;discount_pct;ytm_pct;coupon_pct;coupon_rub;nkd;next_coupon;maturity;years;turnover_rub\n"
    body = "\n".join(
        f"{b.secid};{b.name};{b.price};{b.discount:.2f};{b.ytm};{b.coupon_pct};{b.coupon};"
        f"{b.accrued};{b.next_coupon};{b.maturity};{b.years};{b.turnover:.0f}" for b in rows)
    return PlainTextResponse(head + body, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="ofz.csv"'})


@app.get("/health")
async def health() -> dict:
    """Проверка живости для Docker/мониторинга."""
    return {"ok": True, "mode": ST.mode, "cycles": ST.cycles, "updated": ST.updated}