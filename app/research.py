"""Доступ к зафиксированному снимку исследования H-1 для страницы /crypto.

Модуль только читает готовые JSON из research/dd2_data: не импортирует
research-скрипты, не ходит в сеть и не смешивает исследование с live-котировками.
Отсутствующий или битый файл не должен ломать страницу — в этом случае
возвращается пустой снимок с `available=False`.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .config import FEE_RATE, PROJECT_ROOT, RESEARCH_LATEST_DIR

DATA_DIR = PROJECT_ROOT / "research" / "dd2_data"
LATEST_DIR = RESEARCH_LATEST_DIR
HEARTBEATS_DIR = LATEST_DIR.parent / "heartbeats"

REGIMES = (("all", "Все окна"), ("risk_on", "Risk-on · BTC > 200DMA"),
           ("risk_off", "Risk-off · BTC < 200DMA"))

# Подсветка «ликвидных альтов» в v3: запас объёма должен быть заметно выше
# порога отбора вселенной (MIN_QVOL=1M/день). BTC и стейблкоины не альты.
V3_LIQUID_QVOL = 10_000_000
V3_NOT_ALTS = {"BTC", "USDT", "USDC", "DAI", "RLUSD", "FDUSD", "TUSD", "BUSD", "USDE"}

# Показательные конфигурации сетки масштабирования (есть в текущем снимке).
SIM_KEYS = (
    "w0.05 pos20", "w0.10 pos10", "gov 0.15/0.25/0.35",
    "x2 gov 0.15/0.25/0.35", "hot>0.10", "nogov w0.10 pos10 x2",
)

# Тяжёлые снимки (900 КБ таблиц и ~4.5 МБ недельных рядов) читаем лениво и
# кэшируем по mtime: /api/state и живые страницы от этого не зависят.
_SAFE_ALT = re.compile(r"^[A-Z0-9_]{1,24}$")
_ALT_CACHE: dict[str, tuple[tuple, dict]] = {}


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _load(name: str) -> dict:
    """Читает JSON из published latest, затем fallback на dd2_data."""
    latest = _read_json(LATEST_DIR / name)
    if latest:
        return latest
    return _read_json(DATA_DIR / name)


def _iso_age_sec(iso: str) -> int | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except Exception:
        return None


def _freshness() -> dict:
    raw = _read_json(LATEST_DIR / "freshness.json")
    datasets = raw.get("datasets") if isinstance(raw.get("datasets"), dict) else {}
    out = {"available": bool(datasets), "generated_at": raw.get("generated_at", ""), "datasets": {}}
    for name, meta in datasets.items():
        if not isinstance(meta, dict):
            continue
        as_of = str(meta.get("as_of") or "")
        built_at = str(meta.get("built_at") or "")
        ttl = int(_num(meta.get("ttl_sec"), 0))
        age = _iso_age_sec(built_at)
        age_basis = "built_at"
        if as_of and ("T" in as_of or " " in as_of):
            as_age = _iso_age_sec(as_of)
            if as_age is not None:
                age = as_age
                age_basis = "as_of"
        status = str(meta.get("status") or "unknown")
        if status == "ok" and ttl > 0 and age is not None and age > ttl:
            status = "stale"
        out["datasets"][name] = {
            "status": status,
            "as_of": as_of,
            "built_at": built_at,
            "ttl_sec": ttl,
            "age_sec": age,
            "age_basis": age_basis,
            "rows": int(_num(meta.get("rows"), 0)),
            "source": meta.get("source", []),
            "coverage": meta.get("coverage", {}) if isinstance(meta.get("coverage"), dict) else {},
            "error": meta.get("error"),
        }
    return out


def _num(value, default=0.0):
    """Приводит число к float, защищая шаблон от None/строк."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _v3_stats(block) -> dict:
    """Сжимает метрики симуляции до того, что реально показывается в UI."""
    if not isinstance(block, dict):
        return {}
    return {
        "runs": int(_num(block.get("runs"))),
        "mean": round(_num(block.get("mean"), 1.0), 3),
        "median": round(_num(block.get("median"), 1.0), 3),
        "p_goal": round(_num(block.get("p_goal")), 2),
        "p_loss": round(_num(block.get("p_loss")), 2),
        "p_dd30": round(_num(block.get("p_dd30")), 2),
        "dd95": round(_num(block.get("dd95")), 1),
        "win": round(_num(block.get("win")), 1),
        "pf": round(_num(block.get("pf")), 2),
        "e_trade": round(_num(block.get("e_trade")), 2),
        "trades": round(_num(block.get("trades")), 1),
        "cost": round(_num(block.get("cost")), 2),
    }


def _v3_row(row) -> dict:
    if not isinstance(row, dict):
        return {}
    return {
        "base": str(row.get("base", "")),
        "close": _num(row.get("close")),
        "lo20": _num(row.get("lo20")),
        "dist_lo20_pct": round(_num(row.get("dist_lo20")) * 100, 2),
        "vol30_pct": round(_num(row.get("vol30")) * 100, 1),
        "qvol_m": round(_num(row.get("qvol30")) / 1e6, 2),
        "liquid": (str(row.get("base", "")).upper() not in V3_NOT_ALTS
                   and _num(row.get("qvol30")) >= V3_LIQUID_QVOL),
        "margin_rub": int(_num(row.get("margin_rub"))),
        "stop_price": _num(row.get("stop_price")),
        "target_price": _num(row.get("target_price")),
    }


def _v3_snapshot() -> dict:
    """Снимок v3: шорт breakdown на сегодня + проверка walk-forward."""
    today = _load("dd_v3_today.json")
    walk = _load("dd_v3_walk_wf.json")
    placebo = _load("dd_v3_walk_placebo.json")

    walk_block = walk.get("walk_forward")
    walk_block = walk_block if isinstance(walk_block, dict) else {}
    rows = []
    for fold, block in walk_block.items():
        if not isinstance(block, dict):
            continue
        train = _v3_stats(block.get("train"))
        test = _v3_stats(block.get("test"))
        rows.append({
            "fold": str(fold),
            "chosen": str(block.get("chosen", "")),
            "train": train,
            "test": test,
            "delta": round(_num(test.get("mean"), 1.0) - _num(train.get("mean"), 1.0), 3),
        })

    placebo_block = placebo.get("placebo")
    placebo_block = placebo_block if isinstance(placebo_block, dict) else {}
    placebo_rows = []
    for name, block in placebo_block.items():
        if not isinstance(block, dict):
            continue
        stats = _v3_stats(block.get("stats"))
        cfg = block.get("cfg") if isinstance(block.get("cfg"), dict) else {}
        placebo_rows.append({"name": str(name), "stats": stats, "cfg": {
            "side": cfg.get("side", ""), "signal": cfg.get("signal", ""),
            "gate": cfg.get("gate", ""),
        }})

    cfg = today.get("config") if isinstance(today.get("config"), dict) else {}
    regime = today.get("regime") if isinstance(today.get("regime"), dict) else {}
    feas_raw = today.get("feasibility") if isinstance(today.get("feasibility"), dict) else {}
    feas = {}
    for tag in ("full", "recent"):
        block = feas_raw.get(tag)
        if not isinstance(block, dict):
            continue
        stats = _v3_stats(block)
        stats["years_to_goal"] = feas_raw.get(f"{tag}_years_to_goal")
        stats["annual"] = feas_raw.get(f"{tag}_annual")
        feas[tag] = stats

    candidates = [_v3_row(r) for r in (today.get("candidates") or [])][:10]
    watch = [_v3_row(r) for r in (today.get("watch") or [])][:8]
    candidates = [r for r in candidates if r]
    watch = [r for r in watch if r]

    return {
        "available": bool(today.get("date") or rows or placebo_rows),
        "today": {
            "date": str(today.get("date", "")),
            "goal": round(_num(today.get("goal"), 1.0), 3),
            "amount": int(_num(today.get("amount"))),
            "horizon": int(_num(today.get("horizon"), 150)),
            "regime": {
                "btc_dev_200dma_pct": round(_num(regime.get("btc_dev_200dma")) * 100, 1),
                "gate": regime.get("gate", ""),
                "gate_open": bool(regime.get("gate_open")),
                "universe": int(_num(regime.get("universe"))),
            },
            "feasibility": feas,
            "required_edge": round(_num(feas_raw.get("required_edge_per_trade")), 2),
            "measured_edge": round(_num(feas_raw.get("measured_edge_per_trade")), 2),
            "candidates": candidates,
            "watch": watch,
        },
        "walk": rows,
        "placebo": placebo_rows,
        "liquid_qvol_m": int(V3_LIQUID_QVOL / 1e6),
        "fees": {
            "fee_side": _num(cfg.get("fee"), 0.001),
            "funding": _num(cfg.get("funding"), 0.0003),
            "terminal": FEE_RATE,
        },
    }


def _forecast_row(row) -> dict:
    """Одна строка сценарного прогноза: квантили и вероятности по горизонтам."""
    if not isinstance(row, dict):
        return {}
    horizons = {}
    raw = row.get("horizons")
    if isinstance(raw, dict):
        for key, block in raw.items():
            try:
                horizon = int(key)
            except (TypeError, ValueError):
                continue
            if not isinstance(block, dict):
                continue
            horizons[horizon] = {
                "p10": round(_num(block.get("p10")), 1),
                "p50": round(_num(block.get("p50")), 1),
                "p90": round(_num(block.get("p90")), 1),
                "p_up20": round(_num(block.get("p_up20")), 1),
                "p_up50": round(_num(block.get("p_up50")), 1),
                "p_2x": round(_num(block.get("p_2x")), 1),
                "p_loss": round(_num(block.get("p_loss")), 1),
                "dd95": round(_num(block.get("dd95")), 1),
                "samples": int(_num(block.get("samples"))),
                "base_samples": int(_num(block.get("base_samples"))),
                "basis": str(block.get("basis", "")),
                "confidence": int(_num(block.get("confidence"))),
                "shrink": round(_num(block.get("shrink")), 2),
            }
    base = str(row.get("base", ""))
    if not base or not horizons:
        return {}
    return {
        "base": base,
        "close": _num(row.get("close")),
        "qvol_m": round(_num(row.get("qvol_m")), 2),
        "ret365_pct": round(_num(row.get("ret365_pct")), 1),
        "dd365_pct": round(_num(row.get("dd365_pct")), 1),
        "vol30_pct": round(_num(row.get("vol30_pct")), 1),
        "trend": str(row.get("trend", "")),
        "horizons": horizons,
    }


def _forecast_snapshot() -> dict:
    """Сценарный bootstrap роста альтов, отдельный от v3-шорта."""
    raw = _load("dd_forecast.json")
    rows = [_forecast_row(r) for r in (raw.get("rows") or [])]
    rows = [r for r in rows if r]
    # По умолчанию показываем горизонт 90 дней; он есть у всех монет с историей.
    rows.sort(key=lambda r: -r["horizons"].get(90, {}).get("p_up20", 0))
    horizons = []
    for value in (raw.get("horizons") or []):
        try:
            horizons.append(int(value))
        except (TypeError, ValueError):
            continue
    if not horizons:
        horizons = sorted({h for r in rows for h in r["horizons"]})
    regime = raw.get("regime") if isinstance(raw.get("regime"), dict) else {}
    caveats = raw.get("caveats") if isinstance(raw.get("caveats"), list) else []
    return {
        "available": bool(rows),
        "as_of": str(raw.get("as_of") or raw.get("date", "")),
        "built_at": str(raw.get("built_at", "")),
        "method": str(raw.get("method", "bootstrap_shrunk")),
        "horizons": horizons,
        "runs": int(_num(raw.get("runs"))),
        "universe": int(_num(raw.get("universe"))),
        "min_qvol_m": round(_num(raw.get("min_qvol")) / 1e6, 2),
        "regime": {
            "bucket": str(regime.get("bucket", "")),
            "btc_dev_200dma_pct": round(_num(regime.get("btc_dev_200dma_pct")), 1),
        },
        "caveats": [str(x) for x in caveats],
        "rows": rows,
    }


def _cached_json(name: str) -> dict:
    """Читает published JSON с fallback; кэш сбрасывается при замене файла."""
    path = LATEST_DIR / name
    if not path.is_file() or not path.stat().st_size:
        path = DATA_DIR / name
    key = (str(path), path.stat().st_mtime_ns if path.is_file() else 0,
           path.stat().st_size if path.is_file() else 0)
    hit = _ALT_CACHE.get(name)
    if hit and hit[0] == key:
        return hit[1]
    data = _read_json(path)
    _ALT_CACHE[name] = (key, data)
    return data


def _alt_freshness() -> dict:
    ds = _freshness().get("datasets", {}).get("alt_stats", {})
    return dict(ds) if isinstance(ds, dict) else {}


def alt_stats_meta() -> dict:
    """Лёгкое описание 3-летнего среза для страницы (без строк таблицы)."""
    raw = _cached_json("dd_alt_stats.json")
    return {
        "available": bool(raw.get("rows")),
        "as_of": str(raw.get("as_of", "")),
        "start": str(raw.get("start", "")),
        "years": int(_num(raw.get("years"), 3)),
        "built_at": str(raw.get("built_at", "")),
        "universe": int(_num(raw.get("universe"))),
        "summary": raw.get("summary", {}) if isinstance(raw.get("summary"), dict) else {},
        "chart_bases": [str(x) for x in (raw.get("chart_bases") or [])][:30],
        "freshness": _alt_freshness(),
    }


def alt_stats_snapshot(q: str = "", sort: str = "qvol_avg_m", order: str = "desc",
                       min_qvol: float = 0.0, positive_only: bool = False,
                       liquid_only: bool = False, limit: int = 200,
                       offset: int = 0) -> dict:
    """Строки полной статистики с фильтром и сортировкой на стороне сервера."""
    meta = alt_stats_meta()
    raw = _cached_json("dd_alt_stats.json")
    rows = raw.get("rows", [])
    rows = [r for r in rows if isinstance(r, dict)]

    needle = q.strip().upper()
    if needle:
        rows = [r for r in rows if needle in str(r.get("base", "")).upper()]
    if min_qvol > 0:
        rows = [r for r in rows if _num(r.get("qvol_avg_m")) >= min_qvol]
    if positive_only:
        rows = [r for r in rows if _num(r.get("total_pct")) > 0]
    if liquid_only:
        rows = [r for r in rows if _num(r.get("qvol_avg_m")) >= 10]

    allowed = {
        "base", "total_pct", "cagr_pct", "max_dd_pct", "dd95_pct", "vol_ann_pct",
        "vol30_pct", "sharpe", "calmar", "qvol_avg_m", "qvol_last_m", "qvol_trend_pct",
        "ret30_pct", "ret90_pct", "ret365_pct", "corr_btc", "beta_btc", "days",
        "from_hi_pct", "underwater_pct", "ret_risk_on_pct", "ret_risk_off_pct",
        "fdv_mcap", "mcap_m", "spread_bps", "funding_ann_pct", "series",
    }
    if sort not in allowed:
        sort = "qvol_avg_m"
    reverse = str(order).lower() != "asc"
    rows.sort(key=lambda r: (str(r.get(sort, "")).upper() if sort == "base"
                             else _num(r.get(sort))), reverse=reverse)
    total = len(rows)
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    result = dict(meta)
    result.update({"total": total, "limit": limit, "offset": offset,
                   "rows": rows[offset:offset + limit]})
    return result


def alt_series_points(base: str) -> dict | None:
    """Недельные кривые equity/drawdown/volatility для одного алта."""
    base = str(base or "").upper()
    if not _SAFE_ALT.fullmatch(base):
        return None
    raw = _cached_json("dd_alt_series.json")
    bases = raw.get("bases", {})
    points = bases.get(base) if isinstance(bases, dict) else None
    if not isinstance(points, list) or not points:
        return None
    return {"base": base, "as_of": str(raw.get("as_of", "")),
            "start": str(raw.get("start", "")), "points": points}


def ledger_snapshot() -> dict:
    """Paper-ledger: фактические исходы сигналов после горизонта удержания."""
    raw = _cached_json("dd_intraday_ledger.json")
    ds = _freshness().get("datasets", {}).get("intraday_ledger", {})

    def rows(key: str, limit: int) -> list:
        items = raw.get(key)
        if not isinstance(items, list):
            return []
        return [r for r in items if isinstance(r, dict)][:limit]

    def obj(key: str) -> dict:
        value = raw.get(key)
        return value if isinstance(value, dict) else {}

    equity = raw.get("equity")
    if not isinstance(equity, list):
        equity = []
    caveats = raw.get("caveats") if isinstance(raw.get("caveats"), list) else []
    return {
        "available": bool(raw.get("as_of")),
        "as_of": str(raw.get("as_of", "")),
        "built_at": str(raw.get("built_at", "")),
        "mode": str(raw.get("mode", "paper/ledger")),
        "summary": obj("summary"),
        "windows": obj("windows"),
        "placebo": obj("placebo"),
        "equity": [p for p in equity if isinstance(p, dict)][-500:],
        "closed": rows("closed", 200),
        "open": rows("open", 50),
        "missing": rows("missing", 50),
        "caveats": [str(x) for x in caveats],
        "freshness": dict(ds) if isinstance(ds, dict) else {},
    }


def signal_snapshot() -> dict:
    """Живой paper-сигнал: читает готовый срез, не запуская research-скрипты."""
    raw = _cached_json("dd_intraday_signal.json")
    ds = _freshness().get("datasets", {}).get("intraday_signal", {})
    limits = {"signals": 30, "candidates": 80, "history": 60}

    def rows(key: str) -> list:
        items = raw.get(key)
        if not isinstance(items, list):
            return []
        return [r for r in items if isinstance(r, dict)][:limits[key]]

    params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    caveats = raw.get("caveats") if isinstance(raw.get("caveats"), list) else []
    return {
        "available": bool(raw.get("as_of")),
        "as_of": str(raw.get("as_of", "")),
        "built_at": str(raw.get("built_at", "")),
        "mode": str(raw.get("mode", "shadow/paper")),
        "exchange": str(raw.get("exchange", "")),
        "symbols": int(_num(raw.get("symbols"))),
        "timeframes": [str(x) for x in (raw.get("timeframes") or [])],
        "params": params,
        "stats": stats,
        "signals": rows("signals"),
        "candidates": rows("candidates"),
        "history": rows("history"),
        "caveats": [str(x) for x in caveats],
        "freshness": dict(ds) if isinstance(ds, dict) else {},
        # Последняя попытка cron-обновления. Если она упала, но прошлый срез
        # ещё в пределах TTL, freshness остаётся «ok»; heartbeat позволяет
        # странице честно показать, что обновление не удалось.
        "heartbeat": _read_json(HEARTBEATS_DIR / "signal.json"),
        "ledger": ledger_snapshot(),
    }


CRYPTO_LIVE_TTL = 90
CRYPTO_LIVE_SORTS = {
    "rank", "qvol_24h_m", "change_24h_pct", "ret_1m_pct", "ret_5m_pct",
    "ret_15m_pct", "ret_1h_pct", "vol_z", "vol_1h_pct",
    "spread_bps", "x_spread_bps", "funding_ann_pct",
    "oi_change_1h_pct", "rs_btc_1h_pct",
}
CRYPTO_LIVE_TAGS = {
    "volume_spike": ("VOL", "t-cyan", "Объём выше нормы: z ≥ 2"),
    "breakout": ("BRK", "t-gold", "Новый 15m-максимум при росте"),
    "dump": ("DUMP", "t-amber", "Резкое падение за 15 минут"),
    "high_funding": ("FUND", "t-slate", "Funding по модулю ≥ 30% годовых"),
    "oi_spike": ("OI", "t-cyan", "Open interest вырос ≥ 5% за час"),
    "rs_strong": ("RS", "t-gold", "Сильнее BTC за последний час"),
    "wide_spread": ("SPR", "t-amber", "Кросс-биржевой спред ≥ 10 bps"),
}
CRYPTO_LIVE_TAG_ORDER = tuple(CRYPTO_LIVE_TAGS)


def _live_cls(value) -> str:
    number = _num(value, None)
    if number is None:
        return "flat"
    return "up" if number > 0 else ("down" if number < 0 else "flat")


def _live_price(value) -> str:
    number = _num(value, None)
    if number is None or number <= 0:
        return "—"
    if number >= 1000:
        return f"{number:,.0f}".replace(",", " ")
    if number >= 1:
        return f"{number:.2f}"
    if number >= 0.01:
        return f"{number:.4f}"
    return f"{number:.6f}"


def _live_pct(value, digits: int = 2, signed: bool = True) -> str:
    number = _num(value, None)
    if number is None:
        return "—"
    return (f"{number:+.{digits}f}%" if signed else f"{number:.{digits}f}%")


def _live_num(value, digits: int = 2) -> str:
    number = _num(value, None)
    if number is None:
        return "—"
    return f"{number:,.{digits}f}".replace(",", " ")


def crypto_live_snapshot(q: str = "", sort: str = "qvol_24h_m",
                         order: str = "desc", tag: str = "",
                         min_qvol: float = 0.0, limit: int = 60) -> dict:
    """Live-радар: читает опубликованный JSON, фильтрует и готовит строки для UI."""
    raw = _load("crypto_radar.json")
    all_rows = [dict(row) for row in raw.get("rows", [])
                if isinstance(row, dict)] if isinstance(raw.get("rows"), list) else []
    total = len(all_rows)
    tag_counts = Counter(
        tag for row in all_rows for tag in (row.get("tags") or [])
        if tag in CRYPTO_LIVE_TAGS)
    rows = list(all_rows)

    q_input = str(q or "").strip()
    q = q_input.upper()
    if q:
        rows = [row for row in rows
                if q in str(row.get("base", "")).upper()
                or q in str(row.get("symbol", "")).upper()]
    tag = str(tag or "").strip()
    if tag:
        rows = [row for row in rows if tag in (row.get("tags") or [])]
    min_qvol = _num(min_qvol, 0.0)
    if min_qvol > 0:
        rows = [row for row in rows if _num(row.get("qvol_24h_m")) >= min_qvol]

    sort = str(sort or "qvol_24h_m")
    if sort not in CRYPTO_LIVE_SORTS:
        sort = "qvol_24h_m"
    desc = str(order or "desc").lower() != "asc"
    if desc:
        rows.sort(key=lambda row: (row.get(sort) is None, -_num(row.get(sort))))
    else:
        rows.sort(key=lambda row: (row.get(sort) is None, _num(row.get(sort))))
    try:
        limit = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        limit = 60
    shown = rows[:limit]

    for row in shown:
        row["tags_meta"] = [
            {"key": key, "label": CRYPTO_LIVE_TAGS[key][0],
             "cls": CRYPTO_LIVE_TAGS[key][1], "title": CRYPTO_LIVE_TAGS[key][2]}
            for key in (row.get("tags") or []) if key in CRYPTO_LIVE_TAGS
        ]
        row["price_s"] = _live_price(row.get("price"))
        row["change_24h_s"] = _live_pct(row.get("change_24h_pct"))
        row["ret_1m_s"] = _live_pct(row.get("ret_1m_pct"))
        row["ret_5m_s"] = _live_pct(row.get("ret_5m_pct"))
        row["ret_15m_s"] = _live_pct(row.get("ret_15m_pct"))
        row["ret_1h_s"] = _live_pct(row.get("ret_1h_pct"))
        row["qvol_s"] = _live_num(row.get("qvol_24h_m"), 1)
        row["vol_z_s"] = _live_num(row.get("vol_z"), 2)
        row["vol_1h_s"] = _live_pct(row.get("vol_1h_pct"), 2, signed=False)
        row["spread_s"] = _live_num(row.get("spread_bps"), 1)
        row["x_spread_s"] = _live_num(row.get("x_spread_bps"), 1)
        row["funding_s"] = _live_pct(row.get("funding_ann_pct"), 1)
        row["oi_s"] = _live_pct(row.get("oi_change_1h_pct"), 1)
        row["rs_s"] = _live_pct(row.get("rs_btc_1h_pct"), 2)
        for key in ("change_24h", "ret_1m", "ret_5m", "ret_15m", "ret_1h",
                    "oi", "rs"):
            source = {"oi": "oi_change_1h_pct", "rs": "rs_btc_1h_pct"}.get(
                key, f"{key}_pct")
            row[f"{key}_cls"] = _live_cls(row.get(source))
        funding = _num(row.get("funding_ann_pct"), None)
        row["funding_cls"] = ("down" if funding is not None and funding > 30
                              else "up" if funding is not None and funding < -30
                              else "flat")
        row["x_spread_cls"] = ("up" if _num(row.get("x_spread_bps"), None) is not None
                               and _num(row.get("x_spread_bps")) >= 10 else "flat")
        row["spread_cls"] = ("up" if _num(row.get("spread_bps"), None) is not None
                             and _num(row.get("spread_bps")) >= 10 else "flat")
        row["vol_z_cls"] = ("up" if _num(row.get("vol_z"), None) is not None
                            and _num(row.get("vol_z")) >= 2 else "flat")

    built = str(raw.get("built_at") or raw.get("as_of") or "")
    age = _iso_age_sec(built)
    ttl = int(_num(raw.get("ttl_sec"), CRYPTO_LIVE_TTL))
    status = "missing"
    if raw:
        status = "ok"
        if age is None:
            status = "unknown"
        elif age > ttl:
            status = "stale"
    if str(raw.get("mode")) == "error":
        status = "error"
    status_label = {
        "ok": "актуально", "stale": "устарело", "error": "ошибка",
        "unknown": "архив", "missing": "нет данных",
    }.get(status, "архив")

    summary = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    summary = dict(summary)
    summary["breadth_s"] = _live_pct(summary.get("breadth_pct"), 1, signed=False)
    summary["median_1h_s"] = _live_pct(summary.get("median_1h_pct"))
    summary["btc_1h_s"] = _live_pct(summary.get("btc_1h_pct"))
    for key in ("best_15m", "worst_15m"):
        item = summary.get(key)
        if isinstance(item, dict):
            item = dict(item)
            item["value_s"] = _live_pct(item.get("value"))
            summary[key] = item
    meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    caveats = ([str(item) for item in raw.get("caveats", [])]
               if isinstance(raw.get("caveats"), list) else [])
    mode = str(raw.get("mode", ""))
    return {
        "available": bool(raw) and bool(all_rows),
        "as_of": str(raw.get("as_of", "")),
        "built_at": built,
        "mode": mode,
        "mode_label": {"live": "live", "partial": "частично"}.get(mode, mode or "—"),
        "primary": str(raw.get("primary", "")),
        "secondary": str(raw.get("secondary", "")),
        "rows": shown,
        "total": total,
        "shown": len(shown),
        "summary": summary,
        "meta": meta,
        "caveats": caveats,
        "tag_counts": {key: tag_counts.get(key, 0) for key in CRYPTO_LIVE_TAG_ORDER},
        "tag_order": list(CRYPTO_LIVE_TAG_ORDER),
        "filters": {"q": q, "q_input": q_input, "tag": tag,
                    "min_qvol": min_qvol, "sort": sort,
                    "order": "desc" if desc else "asc", "limit": limit},
        "freshness": {"status": status, "label": status_label,
                      "age_sec": age, "ttl_sec": ttl,
                      "error": str(raw.get("error") or "")},
    }


def snapshot() -> dict:
    """Готовит компактные данные для страницы и API /api/research."""
    manifest = _load("MANIFEST.json")
    summary = _load("dd_summary.json")
    combo = _load("dd_combo.json")
    scale = _load("scale2.json")
    path2 = _load("dd_path2.json")
    alts = _load("dd_alts.json")
    alts_plan = _load("dd_alts_plan.json")
    attr = _load("dd_alts_attractiveness.json")
    actions = _load("dd_alts_actions.json")

    regimes = []
    for key, label in REGIMES:
        row = summary.get(key)
        if not isinstance(row, dict):
            continue
        regimes.append({
            "key": key, "label": label,
            "windows": int(_num(row.get("windows"))),
            "p2x": round(_num(row.get("pct_2x")), 2),
            "p3x": round(_num(row.get("pct_3x")), 2),
            "p5x": round(_num(row.get("pct_5x")), 2),
            "breach": round(_num(row.get("pct_dd_breach")), 2),
            "med_dd": round(_num(row.get("median_dd")) * 100, 1),
        })

    filters = []
    for name, block in combo.items():
        if not isinstance(block, dict) or not isinstance(block.get("all"), dict):
            continue
        all_rows = block["all"]
        overlap = block.get("non_overlap")
        overlap = overlap if isinstance(overlap, dict) else {}
        filters.append({
            "name": name,
            "n": int(_num(all_rows.get("n"))),
            "p3x": round(_num(all_rows.get("p3x")), 2),
            "breach": round(_num(all_rows.get("breach")), 2),
            "med": round(_num(all_rows.get("med")), 1),
            "non_n": int(_num(overlap.get("n"))),
            "non_p3x": round(_num(overlap.get("p3x")), 2),
            "non_breach": round(_num(overlap.get("breach")), 2),
        })

    sims = []
    for key in SIM_KEYS:
        item = scale.get(key)
        if not isinstance(item, dict):
            continue
        cfg = item.get("cfg") if isinstance(item.get("cfg"), dict) else {}
        st = item.get("stats") if isinstance(item.get("stats"), dict) else {}
        sims.append({
            "name": key,
            "side": cfg.get("side", "—"), "signal": cfg.get("signal", "—"),
            "lev": _num(cfg.get("lev"), 1.0),
            "gov": bool(cfg.get("gov")),
            "mean": round(_num(st.get("mean"), 1.0), 3),
            "p_loss": round(_num(st.get("p_loss")), 2),
            "dd95": round(_num(st.get("dd95")), 1),
            "e_trade": round(_num(st.get("e_trade")), 3),
            "pf": round(_num(st.get("pf")), 3),
            "runs": int(_num(st.get("runs"))),
        })

    # Один сохранённый прогон dd_path_v2 — для пояснения, откуда берутся метрики.
    path_sim = {}
    for block in path2.values():
        if isinstance(block, dict) and isinstance(block.get("stats"), dict):
            cfg = block.get("cfg") if isinstance(block.get("cfg"), dict) else {}
            st = block["stats"]
            path_sim = {
                "fee": _num(cfg.get("fee")),
                "funding": _num(cfg.get("funding")),
                "e_trade": round(_num(st.get("e_trade")), 3),
                "cost": round(_num(st.get("cost")), 2),
            }
            break

    sim_fee = None
    funding = path_sim.get("funding", 0.0)
    for item in scale.values():
        if isinstance(item, dict) and isinstance(item.get("cfg"), dict):
            sim_fee = _num(item["cfg"].get("fee"))
            funding = _num(item["cfg"].get("funding"))
            break

    alts_top = []
    for row in alts.get("top", []) if isinstance(alts.get("top"), list) else []:
        if not isinstance(row, dict):
            continue
        best = row.get("best") if isinstance(row.get("best"), dict) else {}
        long = row.get("long") if isinstance(row.get("long"), dict) else {}
        short = row.get("short") if isinstance(row.get("short"), dict) else {}
        by = best.get("by_year") if isinstance(best.get("by_year"), dict) else {}
        alts_top.append({
            "base": str(row.get("base", "")),
            "qvol_m": round(_num(row.get("qvol_m")), 2),
            "best": {
                "side": best.get("side", ""),
                "name": best.get("name", ""),
                "trades": int(_num(best.get("trades"))),
                "win": round(_num(best.get("win")), 1),
                "net_pct": round(_num(best.get("net_pct")), 2),
                "pf": round(_num(best.get("pf")), 2),
                "maxdd_pct": round(_num(best.get("maxdd_pct")), 2),
                "score": round(_num(best.get("score")), 2),
                "pos_years": int(_num(best.get("pos_years"))),
                "years": int(_num(best.get("years"))),
                "by_year": {k: {
                    "trades": int(_num(v.get("trades"))),
                    "net": round(_num(v.get("net")), 2),
                    "win": round(_num(v.get("win")), 1),
                } for k, v in by.items() if isinstance(v, dict)},
            },
            "long_net": round(_num(long.get("net_pct")), 2) if long else None,
            "short_net": round(_num(short.get("net_pct")), 2) if short else None,
        })

    alts_meta = alts.get("meta") if isinstance(alts.get("meta"), dict) else {}

    plan_meta = alts_plan.get("meta") if isinstance(alts_plan.get("meta"), dict) else {}
    plan = []
    for row in alts_plan.get("candidates", []) if isinstance(alts_plan.get("candidates"), list) else []:
        if not isinstance(row, dict):
            continue
        st = row.get("stats") if isinstance(row.get("stats"), dict) else {}
        plan.append({
            "base": str(row.get("base", "")),
            "date": row.get("date", ""),
            "qvol_m": round(_num(row.get("qvol_m")), 2),
            "signal": row.get("signal", ""),
            "hold_days": int(_num(row.get("hold_days"), 5)),
            "entry": _num(row.get("entry")),
            "take_profit": _num(row.get("take_profit")),
            "stop_loss": _num(row.get("stop_loss")),
            "break_even": _num(row.get("break_even")),
            "net_at_target_pct": round(_num(row.get("net_at_target_pct")), 2),
            "net_at_stop_pct": round(_num(row.get("net_at_stop_pct")), 2),
            "hold_until": row.get("hold_until", ""),
            "stats": {
                "trades": int(_num(st.get("trades"))),
                "win": round(_num(st.get("win")), 1),
                "net_pct": round(_num(st.get("net_pct")), 2),
                "pf": round(_num(st.get("pf")), 2),
                "maxdd_pct": round(_num(st.get("maxdd_pct")), 2),
                "pos_years": int(_num(st.get("pos_years"))),
                "years": int(_num(st.get("years"))),
                "score": round(_num(st.get("score")), 2),
            },
        })

    attr_meta = attr.get("meta") if isinstance(attr.get("meta"), dict) else {}
    attr_top = []
    for row in attr.get("top", []) if isinstance(attr.get("top"), list) else []:
        if not isinstance(row, dict):
            continue
        factors = row.get("factors") if isinstance(row.get("factors"), dict) else {}
        edge = row.get("edge") if isinstance(row.get("edge"), dict) else {}
        ex = row.get("execution") if isinstance(row.get("execution"), dict) else {}
        attr_top.append({
            "base": str(row.get("base", "")),
            "score": round(_num(row.get("score")), 2),
            "grade": row.get("grade", ""),
            "confidence": int(_num(row.get("confidence"))),
            "price": _num(row.get("price")),
            "qvol_m": round(_num(row.get("qvol_m")), 2),
            "ret30_pct": round(_num(row.get("ret30_pct")), 2),
            "ret90_pct": round(_num(row.get("ret90_pct")), 2),
            "ret365_pct": round(_num(row.get("ret365_pct")), 2) if row.get("ret365_pct") is not None else None,
            "dd365_pct": round(_num(row.get("dd365_pct")), 2),
            "vol30_pct": round(_num(row.get("vol30_pct")), 2),
            "fdv_mcap": round(_num(row.get("fdv_mcap")), 2) if row.get("fdv_mcap") is not None else None,
            "circ_ratio_pct": round(_num(row.get("circ_ratio_pct")), 1) if row.get("circ_ratio_pct") is not None else None,
            "execution": {
                "spread_bps": round(_num(ex.get("spread_bps")), 2) if ex.get("spread_bps") is not None else None,
                "slippage_10k_bps": round(_num(ex.get("slippage_10k_bps")), 2) if ex.get("slippage_10k_bps") is not None else None,
                "funding_ann_pct": round(_num(ex.get("funding_ann_pct")), 2) if ex.get("funding_ann_pct") is not None else None,
            },
            "manual_covered": bool(row.get("manual_covered")),
            "manual_note": row.get("manual_note") or "",
            "factors": {k: round(_num(v), 1) for k, v in factors.items()},
            "edge": {
                "best_side": edge.get("best_side"),
                "best_net": round(_num(edge.get("best_net")), 2),
                "best_pf": round(_num(edge.get("best_pf")), 2),
            },
        })

    win = manifest.get("windows") if isinstance(manifest.get("windows"), dict) else {}
    prices = manifest.get("prices") if isinstance(manifest.get("prices"), dict) else {}
    meta = {
        "built_at": manifest.get("built_at", ""),
        "window_days": int(_num(summary.get("window_days"), 150)),
        "top_n": int(_num(summary.get("top_n"), 100)),
        "assets": int(_num(win.get("assets"), summary.get("assets_used", 0))),
        "windows": int(_num(win.get("count"), summary.get("windows", 0))),
        "first_start": win.get("first_start", ""),
        "last_start": win.get("last_start", ""),
        "price_files": int(_num(prices.get("files"))),
        "ccxt": (manifest.get("environment") or {}).get("ccxt", ""),
        "hashes": len(manifest.get("files") or {}),
        "params": manifest.get("report_params", {}),
    }
    freshness = _freshness()
    return {
        "available": bool(regimes or filters or sims or manifest),
        "meta": meta,
        "freshness": freshness,
        "regimes": regimes,
        "filters": filters,
        "sims": sims,
        "fees": {"terminal": FEE_RATE, "sim": sim_fee, "funding": funding},
        "path_sim": path_sim,
        "alts": {
            "available": bool(alts_top),
            "meta": {
                "start": alts_meta.get("start", ""),
                "end": alts_meta.get("end", ""),
                "assets_tested": int(_num(alts_meta.get("assets_tested"))),
                "assets_loaded": int(_num(alts_meta.get("assets_loaded"))),
                "fee_side": _num(alts_meta.get("fee_side"), 0.001),
                "min_qvol": _num(alts_meta.get("min_qvol")),
                "min_trades": int(_num(alts_meta.get("min_trades"), 30)),
                "horizon_days": alts_meta.get("horizon_days", "1-5"),
            },
            "top": alts_top,
        },
        "alts_plan": {
            "available": bool(plan),
            "meta": {
                "as_of": plan_meta.get("as_of", ""),
                "horizon_days": int(_num(plan_meta.get("horizon_days"), 5)),
                "fee_side": _num(plan_meta.get("fee_side"), 0.001),
                "assets_loaded": int(_num(plan_meta.get("assets_loaded"))),
                "candidates": int(_num(plan_meta.get("candidates"))),
            },
            "candidates": plan,
        },
        "attractiveness": {
            "available": bool(attr_top),
            "meta": {
                "as_of": attr_meta.get("as_of", ""),
                "assets_scored": int(_num(attr_meta.get("assets_scored"))),
                "assets_loaded": int(_num(attr_meta.get("assets_loaded"))),
                "weights": attr_meta.get("weights", {}),
                "method": attr_meta.get("method", ""),
            },
            "top": attr_top,
        },
        "actions": {
            "available": bool(actions.get("buy") or actions.get("exit")),
            "meta": actions.get("meta", {}) if isinstance(actions.get("meta"), dict) else {},
            "buy": actions.get("buy", []) if isinstance(actions.get("buy"), list) else [],
            "exit": actions.get("exit", []) if isinstance(actions.get("exit"), list) else [],
        },
        "v3": _v3_snapshot(),
        "forecast": _forecast_snapshot(),
        "alt_stats": alt_stats_meta(),
    }
