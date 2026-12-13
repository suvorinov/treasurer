"""HTTP API терминала: JSON API, экспорт и healthcheck."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from .analytics import select, simulate
from .config import CRYPTO_EXCHANGES, CRYPTO_SYMBOLS, FEE_RATE
from .db import ex, push_event, q
from .market import spreads
from .pages import index  # noqa: F401  — совместимость со старым импортом
from .params import params, view_bonds, view_corp
from .pipeline import snapshot as pipeline_snapshot
from .research import (
    alt_series_points,
    alt_stats_snapshot,
    crypto_live_snapshot,
    signal_snapshot,
    snapshot as research_snapshot,
)
from .research_jobs import (
    latest as research_job_latest,
    start as start_research_job,
    status as research_job_status,
)
from .state import ST, poll_once

router = APIRouter()


def _corp_alerts() -> list[dict]:
    """Оповещения по корп. выпускам: общая БД, но только бумаги TQCB."""
    names = {b.secid: b.name for b in ST.corp_bonds}
    out: list[dict] = []
    for a in q("SELECT * FROM alerts ORDER BY id DESC"):
        if a["kind"] == "spread" or a["target"] not in names:
            continue
        row = dict(a)
        row["target_name"] = names[a["target"]]
        out.append(row)
    return out


def _corp_events() -> list[dict]:
    """Лента событий корп. страницы: только сообщения о её выпусках."""
    ids = {b.secid for b in ST.corp_bonds}
    names = {b.name for b in ST.corp_bonds}
    out: list[dict] = []
    for e in q("SELECT * FROM events ORDER BY id DESC LIMIT 200"):
        msg = e["msg"]
        if any(i in msg for i in ids) or any(n and n in msg for n in names):
            out.append(e)
            if len(out) == 40:
                break
    return out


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


@router.get("/api/crypto/spreads")
async def api_crypto_spreads() -> JSONResponse:
    """Лучший чистый спред по каждому символу для боковой панели /crypto.

    Отдельный ответ, чтобы не расширять форму /api/state: боковые панели
    крипто-страницы показывают текущий спред по всем наблюдаемым парам, а не
    только по одной лучшей паре снимка.
    """
    best: dict[str, dict] = {}
    for row in spreads(ST.tickers, FEE_RATE):
        best.setdefault(row["symbol"], row)
    return JSONResponse({
        "updated": ST.updated,
        "fee": FEE_RATE,
        "error": ST.crypto_error,
        "spreads": list(best.values()),
    })


def _bond_detail(b, p: dict, table: str) -> dict:
    """Карточка выпуска: параметры, история, расчёт, ближайшие купоны."""
    hist = q(f"SELECT ts,price,ytm FROM {table} WHERE secid=? ORDER BY ts DESC LIMIT 120",
             (b.secid,))[::-1]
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
    return {
        "bond": b.row(), "hist": hist, "coupons": coupons,
        "regular": simulate(b, p["budget"], "regular", p["mode"], p["commission"]),
        "iis": simulate(b, p["budget"], "iis", p["mode"], p["commission"]),
        "watched": bool(q("SELECT 1 FROM watch WHERE secid=?", (b.secid,))),
    }


@router.get("/api/bond/{secid}")
async def api_bond(secid: str, r: Request) -> JSONResponse:
    """Карточка выпуска ОФЗ."""
    p = params(r)
    b = next((x for x in ST.bonds if x.secid == secid), None)
    if not b:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(_bond_detail(b, p, "ofz_hist"))


@router.get("/api/ofz")
async def api_ofz(r: Request) -> JSONResponse:
    """JSON текущей выборки (для экспорта и интеграции)."""
    return JSONResponse([b.row() for b in view_bonds(params(r))])


@router.get("/api/corp")
async def api_corp(r: Request) -> JSONResponse:
    """JSON выборки корпоративных облигаций."""
    return JSONResponse([b.row() for b in view_corp(params(r))])


@router.get("/api/corp/state")
async def api_corp_state(r: Request) -> JSONResponse:
    """Снимок корп. облигаций для KPI/кривой/наблюдаемого списка страницы."""
    p = params(r)
    ranked = view_corp(p)
    lead = ranked[0] if ranked else None
    curve = [{"secid": b.secid, "name": b.name, "x": b.years, "y": b.ytm,
              "d": round(b.discount, 1), "price": b.price}
             for b in sorted(ST.corp_bonds, key=lambda x: x.years)
             if b.turnover >= p["minturn"]]
    hist = []
    if lead:
        hist = [x["ytm"] for x in q(
            "SELECT ytm FROM corp_hist WHERE secid=? ORDER BY ts DESC LIMIT 60", (lead.secid,))][::-1]
    wmap = {b.secid: b for b in ST.corp_bonds}
    watchlist = [wmap[w["secid"]].row() for w in q("SELECT * FROM watch ORDER BY pos")
                 if w["secid"] in wmap]
    return JSONResponse({
        "corp_error": ST.corp_error, "updated": ST.updated, "cycles": ST.cycles,
        "leader": lead.row() if lead else None, "hist_ytm": hist, "curve": curve,
        "watchlist": watchlist, "alerts": _corp_alerts(), "events": _corp_events(),
        "counts": {"bonds": len(ST.corp_bonds), "shown": len(ranked)},
    })


@router.get("/api/corp/bond/{secid}")
async def api_corp_bond(secid: str, r: Request) -> JSONResponse:
    """Карточка корпоративного выпуска (та же модель, что у ОФЗ)."""
    p = params(r)
    b = next((x for x in ST.corp_bonds if x.secid == secid), None)
    if not b:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(_bond_detail(b, p, "corp_hist"))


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


@router.get("/api/research/v3")
async def api_research_v3() -> JSONResponse:
    """v3-снимок: шорт breakdown на дату среза и проверка walk-forward."""
    return JSONResponse(research_snapshot().get("v3", {"available": False}))


@router.get("/api/research/forecast")
async def api_research_forecast() -> JSONResponse:
    """Сценарный bootstrap роста альтов: распределения, а не предсказание цены."""
    return JSONResponse(research_snapshot().get("forecast", {"available": False}))


@router.get("/api/alt-stats")
async def api_alt_stats(q: str = "", sort: str = "qvol_avg_m", order: str = "desc",
                        min_qvol: float = 0.0, positive_only: bool = False,
                        liquid_only: bool = False, limit: int = 200,
                        offset: int = 0) -> JSONResponse:
    """Полная статистика по всем алтам за последние 3 года (срез, не live)."""
    return JSONResponse(alt_stats_snapshot(
        q=q, sort=sort, order=order, min_qvol=min_qvol,
        positive_only=positive_only, liquid_only=liquid_only,
        limit=limit, offset=offset))


@router.get("/api/alt-stats/series/{base}")
async def api_alt_series(base: str) -> JSONResponse:
    """Недельные кривые доходности, просадки и волатильности одной монеты."""
    data = alt_series_points(base)
    if not data:
        return JSONResponse({"error": "unknown base"}, status_code=404)
    return JSONResponse(data)


@router.get("/api/alt-stats.csv")
async def api_alt_stats_csv(q: str = "", sort: str = "qvol_avg_m", order: str = "desc",
                            min_qvol: float = 0.0, positive_only: bool = False,
                            liquid_only: bool = False) -> Response:
    """Выгрузка всей 3-летней статистики по текущему фильтру в CSV."""
    data = alt_stats_snapshot(q=q, sort=sort, order=order, min_qvol=min_qvol,
                              positive_only=positive_only, liquid_only=liquid_only,
                              limit=1000, offset=0)
    flat = []
    for row in data["rows"]:
        item = {k: v for k, v in row.items() if k != "manual"}
        for key, value in (row.get("manual") or {}).items():
            item[f"manual_{key}"] = value
        flat.append(item)
    fields = sorted(set().union(*(row.keys() for row in flat))) if flat else ["base"]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, delimiter=";", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(flat)
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="alt_stats_3y.csv"'})


@router.get("/api/pipeline")
async def api_pipeline() -> JSONResponse:
    """Сводка фонового сбора: freshness, снимки, lock-файлы и хвосты логов."""
    return JSONResponse(pipeline_snapshot())


@router.get("/api/crypto/live")
async def api_crypto_live(q: str = "", sort: str = "qvol_24h_m",
                          order: str = "desc", tag: str = "",
                          min_qvol: float = 0.0, limit: int = 60) -> JSONResponse:
    """Live-радар альтов: только опубликованный снимок, без ключей и ордеров."""
    return JSONResponse(crypto_live_snapshot(
        q=q, sort=sort, order=order, tag=tag, min_qvol=min_qvol, limit=limit))


@router.get("/api/signal")
async def api_signal() -> JSONResponse:
    """Живой paper-сигнал: только опубликованный срез, без торговых ключей."""
    return JSONResponse(signal_snapshot())


@router.post("/api/signal/run")
async def api_signal_run() -> JSONResponse:
    """Обновить сигнал: докачать новые бары и переопубликовать срез."""
    try:
        job_id = start_research_job({"mode": "signal"})
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    return JSONResponse({"job": job_id, "status": "running"})


@router.post("/api/research/run")
async def api_research_run(r: Request) -> JSONResponse:
    """Запустить пересчёт dd_today ('today') или полный конвейер ('full')."""
    try:
        body = await r.json()
    except Exception:
        body = {}
    try:
        job_id = start_research_job(body)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    return JSONResponse({"job": job_id, "status": "running"})


@router.get("/api/research/job")
async def api_research_job_latest() -> JSONResponse:
    """Последняя задача пересчёта исследования."""
    return JSONResponse(research_job_latest() or {"status": "idle"})


@router.get("/api/research/job/{job_id}")
async def api_research_job(job_id: str) -> JSONResponse:
    """Статус и лог конкретной задачи пересчёта."""
    job = research_job_status(job_id)
    if not job:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(job)


@router.post("/api/watch")
async def api_watch(r: Request) -> JSONResponse:
    """Переключает наблюдение за выпуском (оптимистично на клиенте)."""
    body = await r.json()
    secid = str(body.get("secid", ""))
    known = {b.secid for b in ST.bonds} | {b.secid for b in ST.corp_bonds}
    if secid not in known:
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


@router.get("/export_corp.csv")
async def export_corp_csv(r: Request) -> PlainTextResponse:
    """Выгрузка текущей выборки корп. облигаций в CSV."""
    rows = view_corp(params(r))
    head = ("secid;name;issuer;price_pct;discount_pct;ytm_pct;coupon_pct;coupon_rub;"
            "nkd;next_coupon;maturity;years;list_level;turnover_rub\n")
    body = "\n".join(
        f"{b.secid};{b.name};{b.issuer};{b.price};{b.discount:.2f};{b.ytm};{b.coupon_pct};"
        f"{b.coupon};{b.accrued};{b.next_coupon};{b.maturity};{b.years};{b.list_level};{b.turnover:.0f}"
        for b in rows)
    return PlainTextResponse(head + body, media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="corp.csv"'})


@router.get("/health")
async def health() -> dict:
    """Проверка живости для Docker/мониторинга."""
    return {"ok": True, "mode": ST.mode, "cycles": ST.cycles, "updated": ST.updated}
