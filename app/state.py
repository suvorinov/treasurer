"""Снимок рынка в памяти и фоновый опрос Мосбиржи/криптобирж."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Optional

from .analytics import select
from .config import FEE_RATE, POLL_DEFAULT
from .db import LOCK, db, ex, push_event, q
from .market import fetch_corp, fetch_crypto, fetch_ofz, spreads
from .models import Bond, CorpBond
from .seed import seed_bonds, seed_corp, seed_crypto, seed_tape


class State:
    """Снимок рынка в памяти + служебный статус."""

    def __init__(self) -> None:
        self.bonds: list[Bond] = seed_bonds()
        self.corp_bonds: list[CorpBond] = seed_corp()
        self.tickers: list[dict] = seed_crypto()
        self.tape: list[dict] = seed_tape()
        self.mode = "demo"
        self.ofz_error = ""
        self.corp_error = ""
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
        corp = await fetch_corp()
        if corp:
            ST.corp_bonds = corp
            ST.corp_error = ""
        else:
            raise RuntimeError("пустой ответ Мосбиржи (TQCB)")
    except Exception as e:
        ST.corp_error = str(e)[:180]
        ST.corp_bonds = seed_corp(jitter=True)
    try:
        ST.tickers, ST.tape = await fetch_crypto()
        ST.crypto_error = ""
    except Exception as e:
        ST.crypto_error = str(e)[:180]
        ST.tickers = seed_crypto(jitter=True)
        ST.tape = seed_tape(jitter=True)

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
        with LOCK, db() as c:
            c.executemany("INSERT INTO ofz_hist VALUES(?,?,?,?)",
                          [(ts, b.secid, b.price, b.ytm) for b in ST.bonds])
            c.commit()
        for b in ST.bonds:
            if 0 <= b.days_to_coupon <= 7:
                last = q("SELECT msg FROM events WHERE kind='coupon' AND msg LIKE ? ORDER BY id DESC LIMIT 1",
                         (f"%{b.secid}%",))
                if not last:
                    push_event("info", "coupon", f"{b.name}: купон {b.coupon:.2f} ₽ через {b.days_to_coupon} дн. — пора докупать")

    # История корп. выпусков ведётся независимо от доступности ОФЗ; писать все
    # 1200 бумаг каждые 30 секунд слишком дорого — достаточно лидеров оборота.
    with LOCK, db() as c:
        c.executemany("INSERT INTO corp_hist VALUES(?,?,?,?)",
                      [(ts, b.secid, b.price, b.ytm) for b in ST.corp_bonds[:40]])
        c.commit()

    sp = spreads(ST.tickers, FEE_RATE)
    if sp:
        with LOCK, db() as c:
            c.executemany("INSERT INTO cr_hist VALUES(?,?,?)",
                          [(ts, s["symbol"], s["net"]) for s in sp[:12]])
            c.commit()

    def find_bond(secid: str):
        return (next((x for x in ST.bonds if x.secid == secid), None) or
                next((x for x in ST.corp_bonds if x.secid == secid), None))

    for a in q("SELECT * FROM alerts"):
        val, hit, txt = a["value"], False, ""
        if a["kind"] == "ytm":
            b = find_bond(a["target"])
            if b:
                hit = b.ytm >= val if a["op"] == "gte" else b.ytm <= val
                txt = f"{b.name}: YTM {b.ytm:.2f}% {'≥' if a['op']=='gte' else '≤'} {val:.2f}%"
        elif a["kind"] == "price":
            b = find_bond(a["target"])
            if b:
                hit = b.price <= val if a["op"] == "lte" else b.price >= val
                txt = f"{b.name}: цена {b.price:.2f}% {'≤' if a['op']=='lte' else '≥'} {val:.2f}%"
        elif a["kind"] == "spread":
            s = next((x for x in sp if x["symbol"] == a["target"]), None)
            if s:
                op = "lte" if a["op"] == "lte" else "gte"
                hit = s["net"] <= val if op == "lte" else s["net"] >= val
                sign = "≤" if op == "lte" else "≥"
                txt = f"{s['symbol']}: спред {s['net']:.2f}% {sign} {val:.2f}% ({s['buy']}→{s['sell']})"
        if hit:
            recent = q("SELECT id FROM events WHERE kind='alert' AND msg=? ORDER BY id DESC LIMIT 1", (txt,))
            if not recent:
                push_event("ok", "alert", txt)

    ex("DELETE FROM ofz_hist WHERE ts < ?", ((datetime.now() - timedelta(days=7)).isoformat(),))
    ex("DELETE FROM corp_hist WHERE ts < ?", ((datetime.now() - timedelta(days=7)).isoformat(),))
    ex("DELETE FROM cr_hist WHERE ts < ?", ((datetime.now() - timedelta(days=7)).isoformat(),))


async def loop() -> None:
    """Фоновый цикл опроса с адаптивной паузой."""
    while True:
        await poll_once()
        await asyncio.sleep(max(10, POLL_DEFAULT))
