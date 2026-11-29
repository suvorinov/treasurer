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
    }
