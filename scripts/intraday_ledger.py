#!/usr/bin/env python3
"""Paper-ledger живых сигналов: исходы после горизонта удержания.

Скрипт не ходит в сеть и не выставляет ордера. Он берёт опубликованную
историю сигналов (`intraday_data/signal_state.json`) и уже загруженные
публичные свечи (`intraday_data/ohlcv`), затем считает:

* вход — закрытие сигнальной свечи, выход — закрытие через `hold_bars`;
* gross/net-доходность с учётом комиссии, слиппейджа и funding из среза;
* MFE/MAE по максимуму/минимуму свечей за время удержания;
* hit rate, profit factor, средний/медианный результат;
* equity как сумму net-% по 1 единице на сигнал (сделки могут пересекаться);
* placebo со случайными знаками на тех же абсолютных движениях;
* окна 7/30 дней по дате выхода.

История хранится в `intraday_data/dd_intraday_ledger.json` и не обрезается
вместе с `signal_state.json`: закрытые сделки остаются в ledger, открытые
пересчитываются при каждом запуске. Это paper-учёт, а не торговый брокер.
"""

from __future__ import annotations

import argparse
import bisect
import json
import os
import random
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent / "intraday_data"
CACHE = BASE / "ohlcv"
STATE = BASE / "signal_state.json"
SIGNAL = BASE / "dd_intraday_signal.json"
OUT = BASE / "dd_intraday_ledger.json"

TF_MINUTES = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240, "1d": 1440}
PLACEBO_DRAWS = 500


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def atomic_write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def parse_iso(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_ms(value) -> int | None:
    dt = parse_iso(value)
    return int(dt.timestamp() * 1000) if dt else None


def num(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def cache_file(exchange: str, base: str, tf: str) -> Path | None:
    """Самый длинный кэш для пары/таймфрейма (1h бывает 365 и 730 дней)."""
    paths = list(CACHE.glob(f"{exchange}_{base}_USDT_USDT_{tf}_*.json"))
    if not paths:
        return None

    def days(path: Path) -> int:
        try:
            return int(path.stem.rsplit("_", 1)[1])
        except (IndexError, ValueError):
            return 0

    return max(paths, key=days)


def load_bars(exchange: str, base: str, tf: str) -> list | None:
    path = cache_file(exchange, base, tf)
    if path is None:
        return None
    bars = read_json(path, [])
    if not isinstance(bars, list) or not bars:
        return None
    # Незакрытая свеча не должна становиться ценой выхода: тот же фильтр,
    # что и в intraday_signal.closed_bars.
    minutes = TF_MINUTES.get(tf)
    if minutes:
        cutoff = int(datetime.now(timezone.utc).timestamp() * 1000) - minutes * 60_000
        bars = [row for row in bars
                if isinstance(row, (list, tuple)) and row and int(row[0]) <= cutoff
                and len(row) > 4 and num(row[4]) > 0]
    return bars or None


def bar_index(bars: list, ms: int) -> int | None:
    stamps = [int(row[0]) for row in bars if isinstance(row, (list, tuple)) and row]
    i = bisect.bisect_left(stamps, ms)
    if i < len(stamps) and stamps[i] == ms:
        return i
    return None


def bar_at(bars: list, index: int) -> str:
    try:
        return datetime.fromtimestamp(int(bars[index][0]) / 1000, timezone.utc).isoformat(
            timespec="minutes")
    except (IndexError, TypeError, ValueError):
        return ""


def evaluate(rec: dict, bars: list | None) -> dict:
    """Считает один сигнал по свечам. Не мутирует исходную запись."""
    item = {
        "id": str(rec.get("id", "")),
        "base": str(rec.get("base", "")),
        "symbol": str(rec.get("symbol", "")),
        "exchange": str(rec.get("exchange", "")),
        "tf": str(rec.get("tf", "")),
        "kind": str(rec.get("kind", "")),
        "side": str(rec.get("side", "")),
        "bar_at": str(rec.get("bar_at", "")),
        "entry_at": str(rec.get("bar_at", "")),
        "entry": round(num(rec.get("entry")), 8),
        "hold_bars": int(num(rec.get("hold_bars"), 4)),
        "hold_minutes": int(num(rec.get("hold_minutes"), 0)),
        "cost_pct": round(num(rec.get("cost_pct")), 4),
        "status": "missing",
        "exit_at": "",
        "exit": None,
        "bars_held": 0,
        "remaining_bars": int(num(rec.get("hold_bars"), 4)),
        "gross_pct": None,
        "net_pct": None,
        "mfe_pct": None,
        "mae_pct": None,
        "outcome": "",
        "validation": {},
    }
    val = rec.get("validation") if isinstance(rec.get("validation"), dict) else {}
    test = val.get("test") if isinstance(val.get("test"), dict) else {}
    item["validation"] = {
        "test_exp_pct": round(num(test.get("exp_pct")), 4),
        "test_trades": int(num(test.get("trades"))),
        "placebo_p95_pct": round(num(val.get("placebo_p95_pct")), 4),
        "passed": bool(val.get("passed")),
    }

    if not bars:
        item["error"] = "нет кэша свечей"
        return item
    ms = iso_ms(item["bar_at"])
    idx = bar_index(bars, ms) if ms is not None else None
    if idx is None:
        item["error"] = "нет сигнальной свечи в кэше"
        return item

    entry = item["entry"] or num(bars[idx][4])
    if entry <= 0:
        item["error"] = "некорректная цена входа"
        return item
    side = 1 if item["side"] == "long" else -1
    hold = max(1, item["hold_bars"])
    exit_idx = idx + hold
    last_idx = len(bars) - 1
    closed = exit_idx <= last_idx
    target_idx = exit_idx if closed else last_idx
    exit_price = num(bars[target_idx][4])
    gross = side * (exit_price / entry - 1.0)

    fav: list[float] = []
    adv: list[float] = []
    for row in bars[idx + 1:target_idx + 1]:
        high, low = num(row[2]), num(row[3])
        if high <= 0 or low <= 0:
            continue
        if side > 0:
            fav.append(high / entry - 1.0)
            adv.append(low / entry - 1.0)
        else:
            fav.append(1.0 - low / entry)
            adv.append(1.0 - high / entry)

    mark_net = (gross - item["cost_pct"] / 100.0) * 100
    item.update({
        "bars_held": target_idx - idx,
        "remaining_bars": max(0, exit_idx - target_idx),
        "mfe_pct": round(max(fav) * 100, 4) if fav else 0.0,
        "mae_pct": round(min(adv) * 100, 4) if adv else 0.0,
    })
    if closed:
        item.update({
            "status": "closed",
            "exit_at": bar_at(bars, target_idx),
            "exit": round(exit_price, 8),
            "gross_pct": round(gross * 100, 4),
            "net_pct": round(mark_net, 4),
            "outcome": "win" if mark_net > 0 else ("loss" if mark_net < 0 else "flat"),
        })
    else:
        # Для открытой сделки фиксируем только текущую оценку (mark), а не
        # реализованный выход: иначе таблица показывала бы PnL до горизонта.
        item.update({
            "status": "open",
            "exit_at": "",
            "exit": None,
            "gross_pct": None,
            "net_pct": None,
            "outcome": "open",
            "mark_at": bar_at(bars, target_idx),
            "mark_price": round(exit_price, 8),
            "mark_net_pct": round(mark_net, 4),
        })
    return item


def _stats(rows: list[dict]) -> dict:
    nets = [num(row.get("net_pct")) for row in rows]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x < 0]
    gains = sum(wins)
    loss_sum = -sum(losses)
    return {
        "trades": len(nets),
        "wins": len(wins),
        "losses": len(losses),
        "hit_pct": round(100 * len(wins) / len(nets), 2) if nets else 0.0,
        "avg_net_pct": round(statistics.mean(nets), 4) if nets else 0.0,
        "median_net_pct": round(statistics.median(nets), 4) if nets else 0.0,
        "sum_net_pct": round(sum(nets), 4),
        "best_net_pct": round(max(nets), 4) if nets else 0.0,
        "worst_net_pct": round(min(nets), 4) if nets else 0.0,
        "profit_factor": round(gains / loss_sum, 3) if loss_sum > 0 else None,
    }


def _window(rows: list[dict], days: int, as_of: datetime) -> dict:
    cutoff = as_of - timedelta(days=days)
    selected = []
    for row in rows:
        exit_dt = parse_iso(row.get("exit_at"))
        if exit_dt is not None and exit_dt >= cutoff:
            selected.append(row)
    return _stats(selected)


def _placebo(rows: list[dict], draws: int, actual: float) -> dict:
    if len(rows) < 10 or draws <= 0:
        return {"draws": 0, "trades": len(rows), "actual_pct": actual,
                "p95_pct": None, "percentile": None,
                "note": "мало закрытых сделок для placebo" if len(rows) < 10
                        else "placebo отключён (--draws 0)"}
    rng = random.Random(42)
    gross = [abs(num(row.get("gross_pct"))) for row in rows]
    costs = [num(row.get("cost_pct")) for row in rows]
    means = []
    for _ in range(draws):
        value = sum(rng.choice((-1, 1)) * g - c for g, c in zip(gross, costs)) / len(rows)
        means.append(value)
    means.sort()
    return {
        "draws": draws,
        "trades": len(rows),
        "actual_pct": round(actual, 4),
        "p95_pct": round(means[int(draws * 0.95)], 4),
        "percentile": round(100 * sum(x <= actual for x in means) / draws, 1),
        "note": "случайные знаки на тех же абсолютных движениях",
    }


def _equity(rows: list[dict], as_of: str) -> tuple[list[dict], float]:
    ordered = sorted(rows, key=lambda row: str(row.get("exit_at") or row.get("bar_at") or ""))
    value = 100.0
    peak = 100.0
    mdd = 0.0
    points = []
    for row in ordered:
        value += num(row.get("net_pct"))
        peak = max(peak, value)
        mdd = min(mdd, value / peak - 1.0)
        points.append({
            "at": str(row.get("exit_at") or row.get("bar_at") or as_of),
            "value": round(value, 4),
            "id": row.get("id", ""),
            "base": row.get("base", ""),
            "net_pct": row.get("net_pct"),
        })
    return points, round(mdd * 100, 2)


def build_ledger(report: dict | None = None, *, state_path: Path = STATE,
                 signal_path: Path = SIGNAL, out_path: Path = OUT,
                 draws: int = PLACEBO_DRAWS) -> dict:
    """Собирает ledger из истории сигналов и кэша свечей."""
    state = read_json(state_path, {})
    history = state.get("history") if isinstance(state.get("history"), list) else []
    existing = read_json(out_path, {})
    previous: dict[str, dict] = {}
    if isinstance(existing, dict):
        for key in ("open", "closed", "missing"):
            for row in existing.get(key, []) or []:
                if isinstance(row, dict) and row.get("id"):
                    previous[str(row["id"])] = row

    recs: dict[str, dict] = dict(previous)
    for row in history:
        if isinstance(row, dict) and row.get("id"):
            recs[str(row["id"])] = row

    bars_cache: dict[tuple[str, str, str], list | None] = {}
    items = []
    for rec in recs.values():
        key = (str(rec.get("exchange", "")), str(rec.get("base", "")), str(rec.get("tf", "")))
        if key not in bars_cache:
            bars_cache[key] = load_bars(*key)
        evaluated = evaluate(rec, bars_cache[key])
        prev = previous.get(str(rec.get("id", "")))
        # Закрытый результат не должен исчезать из ledger, если кэш свечей
        # когда-нибудь перестанет содержать старый бар.
        if evaluated["status"] == "missing" and prev and prev.get("status") == "closed":
            evaluated = prev
        items.append(evaluated)

    items.sort(key=lambda row: str(row.get("bar_at", "")))
    closed = [row for row in items if row["status"] == "closed"]
    open_rows = [row for row in items if row["status"] == "open"]
    missing = [row for row in items if row["status"] == "missing"]

    signal = report if isinstance(report, dict) else read_json(signal_path, {})
    signal = signal if isinstance(signal, dict) else {}
    as_of = str(signal.get("as_of") or "")
    if not as_of:
        stamps = [str(row.get("exit_at") or row.get("bar_at") or "") for row in items]
        as_of = max((x for x in stamps if x), default=now_iso())
    as_of_dt = parse_iso(as_of) or datetime.now(timezone.utc)

    summary = _stats(closed)
    summary.update({
        "total": len(items),
        "closed": len(closed),
        "open": len(open_rows),
        "missing": len(missing),
        "avg_mfe_pct": round(statistics.mean(num(x.get("mfe_pct")) for x in closed), 4) if closed else 0.0,
        "avg_mae_pct": round(statistics.mean(num(x.get("mae_pct")) for x in closed), 4) if closed else 0.0,
    })
    equity, max_dd = _equity(closed, as_of)
    summary["max_dd_pct"] = max_dd
    summary["equity_end"] = equity[-1]["value"] if equity else 100.0

    windows = {
        "7d": _window(closed, 7, as_of_dt),
        "30d": _window(closed, 30, as_of_dt),
        "all": _stats(closed),
    }
    placebo = _placebo(closed, draws, summary["avg_net_pct"])

    params = signal.get("params") if isinstance(signal.get("params"), dict) else {}
    caveats = [
        "Paper-режим: ордера не выставлялись, исходы считаются по закрытым свечам.",
        "Вход — закрытие сигнальной свечи, выход — закрытие через hold_bars; внутрисвечные стопы и тейки не моделируются.",
        "Издержки берутся из сигнального среза: комиссия + слиппейдж + funding за время удержания.",
        "Сделки могут пересекаться по времени; equity — сумма net-% по 1 единице на сигнал, а не капитал портфеля.",
        "Placebo со случайными знаками — sanity-check, а не доказательство эджа.",
        "Старые сигналы могут стать missing, если кэш свечей для пары больше недоступен.",
    ]

    return {
        "as_of": as_of,
        "built_at": now_iso(),
        "mode": "paper/ledger",
        "source": "intraday_data/signal_state.json + intraday_data/ohlcv",
        "params": params,
        "summary": summary,
        "windows": windows,
        "placebo": placebo,
        "equity": equity,
        "open": sorted(open_rows, key=lambda row: str(row.get("entry_at", "")), reverse=True),
        "closed": sorted(closed, key=lambda row: str(row.get("exit_at", "")), reverse=True),
        "missing": sorted(missing, key=lambda row: str(row.get("bar_at", "")), reverse=True),
        "caveats": caveats,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Paper-ledger живых сигналов")
    ap.add_argument("--signal", default=str(SIGNAL), help="опубликованный сигнальный срез")
    ap.add_argument("--state", default=str(STATE), help="история сигналов")
    ap.add_argument("--out", default=str(OUT), help="куда записать ledger")
    ap.add_argument("--draws", type=int, default=PLACEBO_DRAWS, help="прогонов placebo")
    args = ap.parse_args()

    report = read_json(Path(args.signal), {})
    ledger = build_ledger(report if isinstance(report, dict) else {},
                          state_path=Path(args.state), signal_path=Path(args.signal),
                          out_path=Path(args.out), draws=max(0, args.draws))
    atomic_write(Path(args.out), ledger)
    summary = ledger["summary"]
    print(f"Paper-ledger: закрыто {summary['closed']} · открыто {summary['open']} · "
          f"avg {summary['avg_net_pct']:+.2f}% · hit {summary['hit_pct']:.1f}% → {args.out}")


if __name__ == "__main__":
    main()
