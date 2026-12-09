#!/usr/bin/env python3
"""Рейтинг инвестиционной привлекательности альтов (офлайн, дневные свечи).

Модель агрегирует ликвидность, тренд, просадку, волатильность, стабильность,
объёмную динамику и качество краткосрочных бэктест-сетапов. Это аналитическая
оценка по историческим данным, не торговый сигнал и не индивидуальная
инвестиционная рекомендация.

Запуск: cd research && ../.venv/bin/python dd_alts_attractiveness.py
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from datetime import date
from pathlib import Path

from common import EXCLUDE_BASES, EXCLUDE_PAT

# Для "альтов" исключаем мейджоры, стейблы/RWA и токенизированные акции/обёртки.
MAJORS = {"BTC", "ETH", "BNB", "SOL", "XRP"}
EXTRA_EXCLUDE = {
    "RLUSD", "USDY", "USDTB", "USDS", "USDF", "USDG", "USDX", "SUSDS", "USD1",
    "BBSOL", "JUPSOL", "JITOSOL", "MSOL", "BNSOL", "BONKSOL", "LST", "JUPSOL",
}
TOKENIZED_EQUITY = {
    "AAPLX", "AMZNX", "GOOGLX", "METAX", "TSLAX", "MCDX", "NVDA", "COINX", "SPYX",
    "HOODX", "QQQX", "CRCLX",
}


def is_excluded(base: str) -> bool:
    if base in EXCLUDE_BASES or base in MAJORS or base in EXTRA_EXCLUDE or base in TOKENIZED_EQUITY:
        return True
    return bool(EXCLUDE_PAT.search(base))

BASE = Path(__file__).resolve().parent / "dd2_data"
PRICE_DIR = BASE / "prices"
OUT = BASE / "dd_alts_attractiveness.json"
ALTS_BACKTEST = BASE / "dd_alts.json"
ENRICH = BASE / "dd_alts_enrich.json"
MANUAL = BASE / "dd_alts_manual.json"

WEIGHTS = {
    "liquidity": 14,
    "trend": 10,
    "drawdown": 14,
    "volatility": 8,
    "momentum": 6,
    "volume": 4,
    "stability": 6,
    "edge": 6,
    "tokenomics": 8,
    "fundamental": 8,
    "unlocks": 5,
    "regulatory": 4,
    "execution": 7,  # спред/проскальзывание/funding/borrow/биржевые риски
}


def load_assets(min_days: int = 365) -> dict[str, dict]:
    assets = {}
    for f in sorted(PRICE_DIR.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        b = d.get("base", "")
        if not b or is_excluded(b):
            continue
        s = d.get("series", {})
        ds = sorted(s)
        if len(ds) < min_days or ds[-1] < "2026-10-01":
            continue
        assets[b] = {
            "dates": ds,
            "close": [float(s[x]["close"]) for x in ds],
            "high": [float(s[x].get("high", s[x]["close"])) for x in ds],
            "low": [float(s[x].get("low", s[x]["close"])) for x in ds],
            "qvol": [float(s[x].get("qvol", 0) or 0) for x in ds],
        }
    return assets


def sma(vals: list[float], n: int) -> float | None:
    if len(vals) < n or n <= 0:
        return None
    return sum(vals[-n:]) / n


def returns(vals: list[float]) -> list[float]:
    out = []
    for i in range(1, len(vals)):
        a, b = vals[i - 1], vals[i]
        if a > 0:
            out.append(math.log(b / a))
    return out


def max_drawdown(vals: list[float]) -> float:
    peak = 0.0
    mdd = 0.0
    for v in vals:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1)
    return mdd  # negative


def pct_return(vals: list[float], n: int) -> float | None:
    if len(vals) <= n or vals[-n - 1] <= 0:
        return None
    return vals[-1] / vals[-n - 1] - 1


def percentile_rank(values: list[float], x: float) -> float:
    """0..1, higher = larger value."""
    if not values:
        return 0.5
    s = sorted(values)
    # rank by position
    lo = 0
    hi = len(s)
    # count less and equal
    import bisect
    left = bisect.bisect_left(s, x)
    right = bisect.bisect_right(s, x)
    # average rank for ties
    rank = (left + right) / 2 / len(s)
    return max(0.0, min(1.0, rank))


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def annualized_vol(closes: list[float], n: int = 30) -> float | None:
    r = returns(closes[-(n + 1):])
    if len(r) < 5:
        return None
    return statistics.pstdev(r) * math.sqrt(365)


def cvar5(closes: list[float], n: int = 365) -> float | None:
    """Средний дневной убыток в худших 5% дней (отрицательное число)."""
    r = returns(closes[-(n + 1):])
    if len(r) < 30:
        return None
    r.sort()
    k = max(1, int(len(r) * 0.05))
    return sum(r[:k]) / k


def positive_30d_share(closes: list[float], window: int = 365, step: int = 7) -> float | None:
    if len(closes) < window + 30:
        closes = closes[:]
    start = max(30, len(closes) - window)
    vals = []
    for i in range(start, len(closes), step):
        if i >= 30 and closes[i - 30] > 0:
            vals.append(1.0 if closes[i] / closes[i - 30] - 1 > 0 else 0.0)
    if not vals:
        return None
    return sum(vals) / len(vals)


def load_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def load_backtest_edge() -> dict[str, dict]:
    d = load_json(ALTS_BACKTEST, {})
    out = {}
    for row in d.get("top", []) if isinstance(d.get("top"), list) else []:
        if not isinstance(row, dict):
            continue
        base = row.get("base")
        best = row.get("best") if isinstance(row.get("best"), dict) else {}
        long = row.get("long") if isinstance(row.get("long"), dict) else {}
        short = row.get("short") if isinstance(row.get("short"), dict) else {}
        score = float(best.get("score", 0) or 0)
        pf = float(best.get("pf", 0) or 0)
        pos_years = float(best.get("pos_years", 0) or 0)
        years = float(best.get("years", 0) or 1)
        edge_raw = max(0.0, score) / 50.0 + clamp01(pf / 2.0) * 0.3 + (pos_years / years) * 0.3
        out[str(base)] = {
            "raw": edge_raw,
            "best_side": best.get("side"),
            "best_net": float(best.get("net_pct", 0) or 0),
            "best_pf": pf,
            "pos_years": int(pos_years),
            "years": int(years),
            "long_net": float(long.get("net_pct", 0) or 0) if long else None,
            "short_net": float(short.get("net_pct", 0) or 0) if short else None,
        }
    return out


def load_enrichment() -> dict[str, dict]:
    d = load_json(ENRICH, {})
    assets = d.get("assets")
    return assets if isinstance(assets, dict) else {}


def load_manual() -> dict[str, dict]:
    d = load_json(MANUAL, {})
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict) and not k.startswith("_")}


def manual_score(v, default=0.5) -> float:
    """1..5 -> 0..1; None/unknown -> default."""
    try:
        n = float(v)
    except Exception:
        return default
    if n < 1 or n > 5:
        return default
    return (n - 1) / 4


def execution_score(base: str, enrich: dict, manual: dict) -> tuple[float, dict]:
    """0..1: выше = дешевле/безопаснее исполнение и удержание."""
    e = enrich.get(base) if isinstance(enrich.get(base), dict) else {}
    micro = e.get("micro") if isinstance(e.get("micro"), dict) else {}
    funding = e.get("funding") if isinstance(e.get("funding"), dict) else {}
    m = manual.get(base) if isinstance(manual.get(base), dict) else {}

    spread = micro.get("spread_bps")
    slip10 = micro.get("slippage_buy_10k_bps")
    if slip10 is None:
        slip10 = micro.get("slippage_buy_1k_bps")
    fr = funding.get("funding_annualized")

    # 0 bps/good -> 1, 80 bps spread or 200 bps slippage -> ~0
    spread_s = 1 - clamp01((float(spread) / 80) if spread is not None else 0.5)
    slip_s = 1 - clamp01((float(slip10) / 200) if slip10 is not None else 0.5)
    if fr is None:
        fund_s = 0.5
    else:
        # -50%..+50% annualized mapped to 1..0
        fund_s = 1 - clamp01((float(fr) + 0.5) / 1.0)
    exch_s = manual_score(m.get("exchange_risk"), default=0.5)

    score = spread_s * 0.35 + slip_s * 0.30 + fund_s * 0.15 + exch_s * 0.20
    detail = {
        "spread_bps": spread,
        "slippage_10k_bps": micro.get("slippage_buy_10k_bps"),
        "funding_ann_pct": round(float(fr) * 100, 2) if fr is not None else None,
        "exchange_risk": m.get("exchange_risk"),
    }
    return clamp01(score), detail


def grade(score: float) -> str:
    if score >= 75:
        return "A"
    if score >= 60:
        return "B"
    if score >= 45:
        return "C"
    if score >= 30:
        return "D"
    return "E"


def main() -> None:
    ap = argparse.ArgumentParser(description="Рейтинг привлекательности альтов")
    ap.add_argument("--min-days", type=int, default=365)
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--full-out", default="",
                    help="дополнительно сохранить полный рейтинг (все активы) в указанный файл")
    ap.add_argument("--as-of", default=None,
                    help="дата среза YYYY-MM-DD (по умолчанию последняя в данных)")
    args = ap.parse_args()

    assets = load_assets(args.min_days)
    as_of = args.as_of or max(
        (p["dates"][-1] for p in assets.values() if p["dates"]),
        default=date.today().isoformat(),
    )
    date.fromisoformat(as_of)  # ранняя проверка формата
    backtest = load_backtest_edge()
    enrich = load_enrichment()
    manual = load_manual()

    rows = []
    for base, p in assets.items():
        # trim to as_of
        dates = p["dates"]
        # find last index <= as_of
        idx = len(dates) - 1
        while idx >= 0 and dates[idx] > as_of:
            idx -= 1
        if idx < 120:
            continue
        close = p["close"][:idx + 1]
        qvol = p["qvol"][:idx + 1]
        price = close[-1]
        if price <= 0:
            continue

        q30 = statistics.mean(qvol[-30:]) if len(qvol) >= 30 else statistics.mean(qvol)
        q90 = statistics.mean(qvol[-90:]) if len(qvol) >= 90 else statistics.mean(qvol)
        vol30 = annualized_vol(close, 30)
        vol90 = annualized_vol(close, 90)
        dd90 = max_drawdown(close[-90:]) if len(close) >= 90 else max_drawdown(close)
        dd365 = max_drawdown(close[-365:]) if len(close) >= 365 else max_drawdown(close)
        r30 = pct_return(close, 30)
        r90 = pct_return(close, 90)
        r365 = pct_return(close, 365) if len(close) > 365 else pct_return(close, len(close) - 1)
        s200 = sma(close, 200)
        sma200_pct = (close[-1] / s200 - 1) if s200 else None
        vol_trend = (q30 / q90 - 1) if q90 > 0 else None
        stable = positive_30d_share(close, 365, 7)
        tail = cvar5(close, 365)
        edge = backtest.get(base, {})
        cg = ((enrich.get(base) or {}).get("coingecko") or {}) if isinstance(enrich.get(base), dict) else {}
        m = manual.get(base, {}) if isinstance(manual.get(base), dict) else {}
        exec_s, exec_detail = execution_score(base, enrich, manual)

        fdv_mcap = cg.get("fdv_mcap")
        circ_ratio = cg.get("circ_ratio")
        tokenomics_auto = 0.5
        if isinstance(fdv_mcap, (int, float)) and fdv_mcap > 0:
            # 1.0 -> хорошо, 5.0+ -> плохо
            tokenomics_auto = 1 - clamp01((float(fdv_mcap) - 1) / 4)
        if isinstance(circ_ratio, (int, float)):
            tokenomics_auto = tokenomics_auto * 0.6 + clamp01(float(circ_ratio)) * 0.4

        rows.append({
            "base": base,
            "price": price,
            "qvol_m": q30 / 1e6,
            "vol30": vol30,
            "vol90": vol90,
            "dd90": dd90,
            "dd365": dd365,
            "ret30": r30,
            "ret90": r90,
            "ret365": r365,
            "sma200_pct": sma200_pct,
            "vol_trend": vol_trend,
            "stability": stable,
            "tail5": tail,
            "edge_raw": float(edge.get("raw", 0.0)),
            "edge": edge,
            "tokenomics_raw": tokenomics_auto * 0.5 + manual_score(m.get("tokenomics"), 0.5) * 0.5,
            "fundamental_raw": manual_score(m.get("fundamental"), 0.5),
            "unlocks_raw": manual_score(m.get("unlocks"), 0.5),
            "regulatory_raw": manual_score(m.get("regulatory"), 0.5),
            "execution_raw": exec_s,
            "execution_detail": exec_detail,
            "fdv_mcap": fdv_mcap,
            "circ_ratio": circ_ratio,
            "manual_note": m.get("notes"),
            "manual_covered": any(m.get(k) is not None for k in ("fundamental", "tokenomics", "unlocks", "regulatory", "exchange_risk")),
        })

    # percentile ranks
    def pvals(key, transform=lambda x: x, invert=False):
        vals = []
        for r in rows:
            v = r.get(key)
            if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
                continue
            vals.append(transform(v))
        return vals, invert

    liq_vals = [math.log10(max(r["qvol_m"], 1e-6)) for r in rows]
    trend_vals = []
    for r in rows:
        # composite: 90d return clipped, 365d, sma200
        r90 = max(-0.8, min(2.0, r["ret90"] or 0))
        r365 = max(-0.9, min(5.0, r["ret365"] or 0))
        sma200v = max(-0.8, min(3.0, r["sma200_pct"] or 0))
        trend_vals.append(r90 * 0.4 + r365 * 0.35 + sma200v * 0.25)
    dd_vals = [max(-1.0, r["dd365"] if r["dd365"] is not None else -1.0) for r in rows]  # closer to 0 better
    vol_vals = [min(3.0, r["vol30"] if r["vol30"] is not None else 3.0) for r in rows]  # lower better
    mom_vals = [max(-0.8, min(1.5, r["ret30"] or 0)) for r in rows]
    volume_vals = [max(-0.9, min(3.0, r["vol_trend"] or 0)) for r in rows]
    stab_vals = [r["stability"] if r["stability"] is not None else 0.5 for r in rows]
    edge_vals = [r["edge_raw"] for r in rows]
    tail_vals = [max(-0.3, min(0.0, r["tail5"] if r["tail5"] is not None else -0.1)) for r in rows]  # closer to 0 better
    token_vals = [r.get("tokenomics_raw", 0.5) for r in rows]
    fund_vals = [r.get("fundamental_raw", 0.5) for r in rows]
    unlock_vals = [r.get("unlocks_raw", 0.5) for r in rows]
    reg_vals = [r.get("regulatory_raw", 0.5) for r in rows]
    exec_vals = [r.get("execution_raw", 0.5) for r in rows]

    for i, r in enumerate(rows):
        liq = percentile_rank(liq_vals, math.log10(max(r["qvol_m"], 1e-6)))
        trend = percentile_rank(trend_vals, trend_vals[i])
        dd = percentile_rank(dd_vals, dd_vals[i])  # less negative => higher rank
        vol = 1 - percentile_rank(vol_vals, vol_vals[i])  # lower vol => better
        mom = percentile_rank(mom_vals, mom_vals[i])
        vdyn = percentile_rank(volume_vals, volume_vals[i])
        stab = percentile_rank(stab_vals, stab_vals[i])
        edge = percentile_rank(edge_vals, edge_vals[i])
        tail = percentile_rank(tail_vals, tail_vals[i])
        dd_score = dd * 0.7 + tail * 0.3

        factors = {
            "liquidity": round(liq * 100, 1),
            "trend": round(trend * 100, 1),
            "drawdown": round(dd_score * 100, 1),
            "volatility": round(vol * 100, 1),
            "momentum": round(mom * 100, 1),
            "volume": round(vdyn * 100, 1),
            "stability": round(stab * 100, 1),
            "edge": round(edge * 100, 1),
            "tokenomics": round(percentile_rank(token_vals, token_vals[i]) * 100, 1),
            "fundamental": round(percentile_rank(fund_vals, fund_vals[i]) * 100, 1),
            "unlocks": round(percentile_rank(unlock_vals, unlock_vals[i]) * 100, 1),
            "regulatory": round(percentile_rank(reg_vals, reg_vals[i]) * 100, 1),
            "execution": round(percentile_rank(exec_vals, exec_vals[i]) * 100, 1),
        }
        score = sum(factors[k] * WEIGHTS[k] for k in WEIGHTS) / 100
        conf_parts = 0
        conf_total = 6
        conf_parts += 1  # market data
        conf_parts += 1 if r.get("edge_raw", 0) > 0 else 0
        conf_parts += 1 if r.get("fdv_mcap") is not None or r.get("circ_ratio") is not None else 0
        exd = r.get("execution_detail") or {}
        conf_parts += 1 if exd.get("spread_bps") is not None else 0
        conf_parts += 1 if exd.get("funding_ann_pct") is not None else 0
        conf_parts += 1 if r.get("manual_covered") else 0
        r["confidence"] = round(conf_parts / conf_total * 100)

        r["factors"] = factors
        r["score"] = round(score, 2)
        r["grade"] = grade(score)

    rows.sort(key=lambda r: (r["score"], r["qvol_m"]), reverse=True)

    report = {
        "meta": {
            "as_of": as_of,
            "assets_loaded": len(assets),
            "assets_scored": len(rows),
            "weights": WEIGHTS,
            "method": "percentile-rank factors, weighted sum; market+execution auto, fundamental/tokenomics/unlocks/regulatory manual overlay",
            "note": "Аналитическая модель, не инвестиционная рекомендация. Непокрытые ручные факторы получают нейтральный балл и снижают confidence.",
        },
        "top": [],
    }

    items = []
    for r in rows:
        e = r.get("edge") or {}
        items.append({
            "base": r["base"],
            "score": r["score"],
            "grade": r["grade"],
            "confidence": r.get("confidence", 0),
            "price": round(r["price"], 8),
            "qvol_m": round(r["qvol_m"], 2),
            "ret30_pct": round((r["ret30"] or 0) * 100, 2),
            "ret90_pct": round((r["ret90"] or 0) * 100, 2),
            "ret365_pct": round((r["ret365"] or 0) * 100, 2) if r["ret365"] is not None else None,
            "dd90_pct": round((r["dd90"] or 0) * 100, 2),
            "dd365_pct": round((r["dd365"] or 0) * 100, 2),
            "vol30_pct": round((r["vol30"] or 0) * 100, 2),
            "sma200_pct": round((r["sma200_pct"] or 0) * 100, 2) if r["sma200_pct"] is not None else None,
            "vol_trend_pct": round((r["vol_trend"] or 0) * 100, 2) if r["vol_trend"] is not None else None,
            "stability_pct": round((r["stability"] or 0) * 100, 1) if r["stability"] is not None else None,
            "fdv_mcap": round(float(r["fdv_mcap"]), 3) if r.get("fdv_mcap") is not None else None,
            "circ_ratio_pct": round(float(r["circ_ratio"]) * 100, 1) if r.get("circ_ratio") is not None else None,
            "execution": r.get("execution_detail", {}),
            "manual_note": r.get("manual_note"),
            "manual_covered": bool(r.get("manual_covered")),
            "factors": r["factors"],
            "edge": {
                "best_side": e.get("best_side"),
                "best_net": round(float(e.get("best_net", 0) or 0), 2),
                "best_pf": round(float(e.get("best_pf", 0) or 0), 2),
                "pos_years": e.get("pos_years"),
                "years": e.get("years"),
            },
        })

    report["top"] = items[:args.top]
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.full_out:
        full = {**report, "top": items}
        full_path = Path(args.full_out)
        full_path.parent.mkdir(parents=True, exist_ok=True)
        full_path.write_text(json.dumps(full, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Полный рейтинг: {len(items)} активов, сохранено {full_path}")
    print(f"Скоринг: {len(rows)} активов, сохранено {OUT}")
    print(f"{'#':>2} {'base':8} {'sc':>5} {'gr':>2} {'conf':>4} {'qvolM':>8} {'fdv/mc':>7} {'sprd':>6} {'fund%':>7} {'dd365%':>8}")
    for i, r in enumerate(report["top"][:20], 1):
        ex = r.get("execution") or {}
        spr = ex.get("spread_bps")
        fund = ex.get("funding_ann_pct")
        fdv = r.get("fdv_mcap")
        print(f"{i:2} {r['base']:8} {r['score']:5.1f} {r['grade']:>2} {r['confidence']:4.0f} {r['qvol_m']:8.2f} "
              f"{(fdv if fdv is not None else 0):7.2f} {(spr if spr is not None else -1):6.1f} "
              f"{(fund if fund is not None else 0):7.1f} {r['dd365_pct']:8.2f}")


if __name__ == "__main__":
    main()
