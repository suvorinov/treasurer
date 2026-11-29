"""Доступ к зафиксированному снимку исследования H-1 для страницы /crypto.

Модуль только читает готовые JSON из research/dd2_data: не импортирует
research-скрипты, не ходит в сеть и не смешивает исследование с live-котировками.
Отсутствующий или битый файл не должен ломать страницу — в этом случае
возвращается пустой снимок с `available=False`.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .config import FEE_RATE, PROJECT_ROOT, RESEARCH_LATEST_DIR

DATA_DIR = PROJECT_ROOT / "research" / "dd2_data"
LATEST_DIR = RESEARCH_LATEST_DIR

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
        built_at = str(meta.get("built_at") or "")
        ttl = int(_num(meta.get("ttl_sec"), 0))
        age = _iso_age_sec(built_at)
        status = str(meta.get("status") or "unknown")
        if status == "ok" and ttl > 0 and age is not None and age > ttl:
            status = "stale"
        out["datasets"][name] = {
            "status": status,
            "as_of": meta.get("as_of", ""),
            "built_at": built_at,
            "ttl_sec": ttl,
            "age_sec": age,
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
    }
