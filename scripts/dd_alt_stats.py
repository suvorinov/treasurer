#!/usr/bin/env python3
"""dd_alt_stats.py — полная статистика по алтам за последние 3 года.

Читает только готовые дневные свечи scripts/dd2_data/prices, не ходит в сеть.
Для каждой монеты считает доходность, CAGR, просадки, волатильность, объём,
корреляцию/бету к BTC и поведение в risk_on/risk_off. Ряды equity/drawdown/
volatility для графиков публикуются одним компактным JSON (по неделям).
Публикуемые слои tokenomics/funding/спреда берутся из уже собранного
dd_alts_enrich.json и кураторского dd_alts_manual.json — только если есть.

Запуск из корня проекта:
  DD_DATA=scripts/dd2_data .venv/bin/python scripts/dd_alt_stats.py
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
from datetime import date, datetime, timezone
from pathlib import Path

from dd_common import BASE, PRICE_DIR, is_junk, percentile

ROOT = Path(__file__).resolve().parents[1]
# BTC — не альт; стейблкоины и производные от BTC тоже исключаем.
EXCLUDE = {"BTC", "RLUSD", "USDE", "USDD", "USDP", "USD1", "WBTC", "WETH"}
SAFE_BASE = re.compile(r"^[A-Z0-9_]{1,24}$")
MIN_DAYS = 250
WEEK = 7
VOL_WINDOW = 30
MANUAL_FIELDS = ("fundamental", "tokenomics", "unlocks", "regulatory",
                 "exchange_risk", "notes")


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Статистика альтов за 3 года")
    ap.add_argument("--years", type=int, default=3)
    ap.add_argument("--series-out", default=str(BASE / "dd_alt_series.json"))
    ap.add_argument("--out", default=str(BASE / "dd_alt_stats.json"))
    return ap.parse_args()


def read_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def read_prices(path: Path) -> tuple[str, str, dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return (str(data.get("base", path.stem)), str(data.get("exchange", "")),
            data.get("series") or {})


def shift_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:  # 29 февраля
        return d.replace(year=d.year - years, day=28)


def pct(x: float) -> float:
    return round(x * 100, 2)


def corr_beta(xs: list[float], ys: list[float]) -> tuple[float, float]:
    n = min(len(xs), len(ys))
    if n < 30:
        return 0.0, 0.0
    x, y = xs[:n], ys[:n]
    mx, my = statistics.fmean(x), statistics.fmean(y)
    cov = sum((a - mx) * (b - my) for a, b in zip(x, y)) / n
    vx = sum((a - mx) ** 2 for a in x) / n
    vy = sum((b - my) ** 2 for b in y) / n
    if vx <= 0 or vy <= 0:
        return 0.0, 0.0
    return round(cov / math.sqrt(vx * vy), 3), round(cov / vx, 3)


def rolling_vols(rets: list[float]) -> list[float]:
    """Скользящая годовая волатильность за VOL_WINDOW дн. (без O(n²) срезов)."""
    out = [0.0] * len(rets)
    s = sq = 0.0
    for i, r in enumerate(rets):
        s += r
        sq += r * r
        if i >= VOL_WINDOW:
            old = rets[i - VOL_WINDOW]
            s -= old
            sq -= old * old
        n = min(i + 1, VOL_WINDOW)
        if n >= 10:
            var = (sq - s * s / n) / (n - 1)
            out[i] = pct(math.sqrt(max(0.0, var)) * math.sqrt(365))
    return out


def btc_regime(series: dict, dates: list[str]) -> dict[str, float]:
    """Отклонение BTC от 200DMA на каждую дату (для risk_on/risk_off)."""
    closes = [float(series[d]["close"]) for d in dates]
    out: dict[str, float] = {}
    if len(closes) < 200:
        return out
    total = sum(closes[:200])
    for i, d in enumerate(dates):
        if i < 200:
            continue
        total += closes[i] - closes[i - 200]
        avg = total / 200
        out[d] = closes[i] / avg - 1 if avg else 0.0
    return out


def extra_layers() -> tuple[dict, dict]:
    """Уже собранные сторонние данные: рыночные и кураторские, без сети."""
    paths = (ROOT / "research" / "dd2_data" / "dd_alts_enrich.json",
             BASE / "dd_alts_enrich.json")
    enrich = {}
    for path in paths:
        data = read_json(path, {})
        assets = data.get("assets") if isinstance(data, dict) else None
        if isinstance(assets, dict) and assets:
            enrich = assets
            break
    manual = read_json(ROOT / "research" / "dd_alts_manual.json", {})
    if not isinstance(manual, dict):
        manual = {}
    return enrich, manual


def extra_row(base: str, enrich: dict, manual: dict) -> dict:
    item = enrich.get(base) if isinstance(enrich.get(base), dict) else {}
    cg = item.get("coingecko") if isinstance(item.get("coingecko"), dict) else {}
    micro = item.get("micro") if isinstance(item.get("micro"), dict) else {}
    fund = item.get("funding") if isinstance(item.get("funding"), dict) else {}
    cur = manual.get(base) if isinstance(manual.get(base), dict) else {}
    notes = {k: cur.get(k) for k in MANUAL_FIELDS if cur.get(k) is not None}
    num = lambda v: float(v) if isinstance(v, (int, float)) else None
    mcap, fdv = num(cg.get("market_cap")), num(cg.get("fdv"))
    ratio = num(cg.get("circ_ratio"))
    return {
        "mcap_m": round(mcap / 1e6, 1) if mcap is not None else None,
        "fdv_m": round(fdv / 1e6, 1) if fdv is not None else None,
        "fdv_mcap": round(num(cg.get("fdv_mcap")), 2) if cg.get("fdv_mcap") is not None else None,
        "circ_ratio_pct": round(ratio * 100, 1) if ratio is not None else None,
        "ath_change_pct": round(num(cg.get("ath_change_pct")), 1) if cg.get("ath_change_pct") is not None else None,
        "spread_bps": round(num(micro.get("spread_bps")), 2) if micro.get("spread_bps") is not None else None,
        "slip10k_bps": round(num(micro.get("slippage_buy_10k_bps")), 2) if micro.get("slippage_buy_10k_bps") is not None else None,
        "funding_ann_pct": round(num(fund.get("funding_annualized")), 2) if fund.get("funding_annualized") is not None else None,
        "funding_symbol": fund.get("funding_symbol") or "",
        "enriched": bool(item),
        "manual": notes,
    }


def asset_stats(base: str, exchange: str, series: dict, start: date, end: date,
                btc_ret: dict, btc_reg: dict,
                enrich: dict, manual: dict) -> tuple[dict, list[dict]] | tuple[None, None]:
    dates = [d for d in sorted(series) if start.isoformat() <= d <= end.isoformat()]
    if len(dates) < MIN_DAYS:
        return None, None
    closes = [float(series[d]["close"]) for d in dates]
    highs = [float(series[d].get("high") or series[d]["close"]) for d in dates]
    lows = [float(series[d].get("low") or series[d]["close"]) for d in dates]
    qvols = [float(series[d].get("qvol") or 0) for d in dates]
    if min(closes) <= 0:
        return None, None

    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    rets_dates = dates[1:]
    vols = [0.0] + rolling_vols(rets)
    eq, peak, dds = [], closes[0], []
    for c in closes:
        peak = max(peak, c)
        dds.append(c / peak - 1)
        eq.append(c / closes[0] * 100)

    span_days = max(1, (date.fromisoformat(dates[-1]) -
                        date.fromisoformat(dates[0])).days)
    total = closes[-1] / closes[0] - 1
    cagr = (closes[-1] / closes[0]) ** (365.25 / span_days) - 1
    sd = statistics.stdev(rets) if len(rets) > 1 else 0.0
    sharpe = statistics.fmean(rets) / sd * math.sqrt(365) if sd else 0.0
    max_dd = min(dds)
    dd95 = percentile(dds, 0.05)

    aligned_y = [r for d, r in zip(rets_dates, rets) if d in btc_ret]
    aligned_x = [btc_ret[d] for d in rets_dates if d in btc_ret]
    corr, beta = corr_beta(aligned_x, aligned_y)

    on, off = [], []
    for d, r in zip(rets_dates, rets):
        dev = btc_reg.get(d)
        if dev is None:
            continue
        (on if dev > 0 else off).append(r)
    compound = lambda xs: pct(math.prod(1 + x for x in xs) - 1) if xs else 0.0

    n = len(closes)
    sma50 = statistics.fmean(closes[-50:]) if n >= 50 else closes[-1]
    q_first = statistics.fmean(qvols[:30]) if n >= 30 else (qvols[0] if qvols else 0)
    q_last = statistics.fmean(qvols[-30:]) if n >= 30 else (qvols[-1] if qvols else 0)
    qvol_trend = (q_last / q_first - 1) if q_first else 0.0
    ret = lambda k: pct(closes[-1] / closes[max(0, n - 1 - k)] - 1)

    row = {
        "base": base,
        "exchange": exchange,
        "start": dates[0],
        "end": dates[-1],
        "days": n,
        "close": round(closes[-1], 10),
        "total_pct": pct(total),
        "cagr_pct": pct(cagr),
        "max_dd_pct": pct(max_dd),
        "dd95_pct": pct(dd95),
        "vol_ann_pct": pct(sd * math.sqrt(365)),
        "vol30_pct": pct(statistics.stdev(rets[-30:]) * math.sqrt(365)) if len(rets) >= 30 else 0.0,
        "sharpe": round(sharpe, 2),
        "calmar": round(cagr / abs(max_dd), 2) if max_dd else 0.0,
        "ret30_pct": ret(30),
        "ret90_pct": ret(90),
        "ret365_pct": ret(365),
        "qvol_avg_m": round(statistics.fmean(qvols) / 1e6, 2),
        "qvol_med_m": round(statistics.median(qvols) / 1e6, 2),
        "qvol_last_m": round(q_last / 1e6, 2),
        "qvol_trend_pct": pct(qvol_trend),
        "best_day_pct": pct(max(rets)) if rets else 0.0,
        "worst_day_pct": pct(min(rets)) if rets else 0.0,
        "pos_days_pct": round(100 * sum(1 for r in rets if r > 0) / len(rets), 1) if rets else 0.0,
        "underwater_pct": round(100 * sum(1 for x in dds if x < -0.05) / n, 1),
        "hi3y": round(max(highs), 10),
        "lo3y": round(min(lows), 10),
        "from_hi_pct": pct(closes[-1] / max(highs) - 1),
        "from_lo_pct": pct(closes[-1] / min(lows) - 1),
        "sma50_dev_pct": pct(closes[-1] / sma50 - 1) if sma50 else 0.0,
        "corr_btc": corr,
        "beta_btc": beta,
        "ret_risk_on_pct": compound(on),
        "ret_risk_off_pct": compound(off),
        "series": bool(SAFE_BASE.fullmatch(base)),
    }
    row.update(extra_row(base, enrich, manual))
    points = [{
        "d": dates[i],
        "e": round(eq[i], 3),
        "dd": round(dds[i] * 100, 2),
        "v": round(vols[i], 2),
    } for i in range(0, n, WEEK)]
    if points[-1]["d"] != dates[-1]:
        points.append({"d": dates[-1], "e": round(eq[-1], 3),
                       "dd": round(dds[-1] * 100, 2), "v": round(vols[-1], 2)})
    return row, points


def main() -> None:
    args = parse_args()
    files = sorted(PRICE_DIR.glob("*.json"))
    if not files:
        raise SystemExit(f"нет свечей в {PRICE_DIR}")
    btc_base, _, btc_series = read_prices(PRICE_DIR / "BTC.json")
    btc_dates = sorted(btc_series)
    end = date.fromisoformat(btc_dates[-1])
    start = shift_years(end, args.years)
    btc_closes = [float(btc_series[d]["close"]) for d in btc_dates]
    btc_rets = {btc_dates[i]: btc_closes[i] / btc_closes[i - 1] - 1
                for i in range(1, len(btc_dates))}
    btc_reg = btc_regime(btc_series, btc_dates)
    enrich, manual = extra_layers()

    rows, chart_bases, series_map = [], [], {}
    for path in files:
        base, exchange, series = read_prices(path)
        if is_junk(base) or base in EXCLUDE:
            continue
        stat, points = asset_stats(base, exchange, series, start, end,
                                   btc_rets, btc_reg, enrich, manual)
        if not stat:
            continue
        rows.append(stat)
        if stat["series"]:
            series_map[base] = points
        if stat["qvol_avg_m"] >= 5:
            chart_bases.append(base)

    rows.sort(key=lambda r: -r["qvol_avg_m"])
    positives = sum(1 for r in rows if r["total_pct"] > 0)
    best = max(rows, key=lambda r: r["total_pct"]) if rows else None
    worst = min(rows, key=lambda r: r["total_pct"]) if rows else None
    out = {
        "as_of": end.isoformat(),
        "start": start.isoformat(),
        "years": args.years,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe": len(rows),
        "summary": {
            "positive_pct": round(100 * positives / len(rows), 1) if rows else 0.0,
            "median_total_pct": round(statistics.median(r["total_pct"] for r in rows), 2) if rows else 0.0,
            "median_cagr_pct": round(statistics.median(r["cagr_pct"] for r in rows), 2) if rows else 0.0,
            "median_dd_pct": round(statistics.median(r["max_dd_pct"] for r in rows), 2) if rows else 0.0,
            "median_vol_pct": round(statistics.median(r["vol_ann_pct"] for r in rows), 2) if rows else 0.0,
            "median_sharpe": round(statistics.median(r["sharpe"] for r in rows), 2) if rows else 0.0,
            "enriched": sum(1 for r in rows if r["enriched"]),
            "with_series": len(series_map),
            "best": {"base": best["base"], "total_pct": best["total_pct"]} if best else {},
            "worst": {"base": worst["base"], "total_pct": worst["total_pct"]} if worst else {},
        },
        "chart_bases": chart_bases[:30],
        "rows": rows,
    }
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    series_path = Path(args.series_out)
    series_path.parent.mkdir(parents=True, exist_ok=True)
    series_path.write_text(json.dumps({
        "as_of": end.isoformat(),
        "start": start.isoformat(),
        "years": args.years,
        "bases": series_map,
    }, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"3-летняя статистика: {path} · монет {len(rows)} · "
          f"{start} … {end} · ряды {series_path} ({len(series_map)})")


if __name__ == "__main__":
    main()
