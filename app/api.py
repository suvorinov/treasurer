"""HTTP API терминала: JSON API, экспорт и healthcheck."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .analytics import select, simulate
from .config import CRYPTO_EXCHANGES, CRYPTO_SYMBOLS, FEE_RATE
from .db import ex, push_event, q
from .market import spreads
from .pages import index  # noqa: F401  — совместимость со старым импортом
from .params import params, view_bonds
from .research import snapshot as research_snapshot
from .state import ST, poll_once

router = APIRouter()


@router.get("/api/state")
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
        "crypto_tape": ST.tape,
    })


@router.get("/api/bond/{secid}")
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


@router.get("/api/ofz")
async def api_ofz(r: Request) -> JSONResponse:
    """JSON текущей выборки (для экспорта и интеграции)."""
    return JSONResponse([b.row() for b in view_bonds(params(r))])


@router.get("/api/research")
async def api_research() -> JSONResponse:
    """Зафиксированный снимок исследования H-1 (не live-данные)."""
    return JSONResponse(research_snapshot())


@router.get("/api/alts")
async def api_alts() -> JSONResponse:
    """Рейтинг альтов по коротким сетапам 1-5 дней (архивный backtest)."""
    return JSONResponse(research_snapshot().get("alts", {"available": False, "top": []}))


@router.get("/api/alts/plan")
async def api_alts_plan() -> JSONResponse:
    """План лонгов: кандидаты на покупку с TP/SL и горизонтом +5 дней."""
    return JSONResponse(research_snapshot().get("alts_plan", {"available": False, "candidates": []}))


@router.get("/api/alts/attractiveness")
async def api_alts_attractiveness() -> JSONResponse:
    """Факторный рейтинг инвестиционной привлекательности альтов."""
    return JSONResponse(research_snapshot().get("attractiveness", {"available": False, "top": []}))


@router.get("/api/alts/actions")
async def api_alts_actions() -> JSONResponse:
    """Таблицы действий: что покупать и от чего избавляться без потерь."""
    return JSONResponse(research_snapshot().get("actions", {"available": False, "buy": [], "exit": []}))


@router.get("/api/research/freshness")
async def api_research_freshness() -> JSONResponse:
    """Статус свежести published research-датасетов."""
    return JSONResponse(research_snapshot().get("freshness", {"available": False, "datasets": {}}))


@router.post("/api/watch")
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


@router.post("/api/watch/reorder")
async def api_reorder(r: Request) -> JSONResponse:
    """Сохраняет порядок наблюдения после перетаскивания."""
    body = await r.json()
    for i, s in enumerate(body.get("order", [])):
        ex("UPDATE watch SET pos=? WHERE secid=?", (i, str(s)))
    return JSONResponse({"ok": True})


@router.post("/api/watch/bulk")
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


@router.post("/api/alerts")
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


@router.delete("/api/alerts/{aid}")
async def api_alert_del(aid: int) -> JSONResponse:
    """Удаляет оповещение (клиент показывает «Отменить»)."""
    row = q("SELECT * FROM alerts WHERE id=?", (aid,))
    ex("DELETE FROM alerts WHERE id=?", (aid,))
    return JSONResponse({"ok": True, "deleted": row[0] if row else None})


@router.post("/api/alerts/restore")
async def api_alert_restore(r: Request) -> JSONResponse:
    """Восстанавливает удалённое оповещение (undo)."""
    b = await r.json()
    d = b.get("deleted") or {}
    if d:
        ex("INSERT INTO alerts(kind,target,op,value,note,created) VALUES(?,?,?,?,?,?)",
           (d.get("kind"), d.get("target"), d.get("op"), d.get("value"),
            d.get("note", ""), d.get("created", datetime.now().isoformat())))
    return JSONResponse({"ok": True})


@router.post("/api/reconnect")
async def api_reconnect() -> JSONResponse:
    """Принудительная попытка выйти на живые данные."""
    await poll_once(force_live=True)
    return JSONResponse({"mode": ST.mode, "ofz_error": ST.ofz_error, "crypto_error": ST.crypto_error})


@router.get("/export.csv")
async def export_csv(r: Request) -> PlainTextResponse:
    """Выгрузка текущей выборки ОФЗ в CSV."""
    rows = view_bonds(params(r))
    head = "secid;name;price_pct;discount_pct;ytm_pct;coupon_pct;coupon_rub;nkd;next_coupon;maturity;years;turnover_rub\n"
    body = "\n".join(
        f"{b.secid};{b.name};{b.price};{b.discount:.2f};{b.ytm};{b.coupon_pct};{b.coupon};"
        f"{b.accrued};{b.next_coupon};{b.maturity};{b.years};{b.turnover:.0f}" for b in rows)
    return PlainTextResponse(head + body, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="ofz.csv"'})


@router.get("/health")
async def health() -> dict:
    """Проверка живости для Docker/мониторинга."""
    return {"ok": True, "mode": ST.mode, "cycles": ST.cycles, "updated": ST.updated}
