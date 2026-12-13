#!/usr/bin/env python3
"""Живой shadow-сигнал по концепту intraday_probe (без ключей и ордеров).

Скрипт берёт уже загруженные публичные свечи CEX-перпов из intraday_data/ohlcv,
проверяет четыре пробника на последней закрытой свече и публикует срез
intraday_data/dd_intraday_signal.json. `--update` перед расчётом докачивает
только новые бары (по одному запросу на пару/таймфрейм); по умолчанию сеть
не используется. `--seed-top N` — разовый тяжёлый шаг: докачать историю для
топ-N ликвидных пар, которых ещё нет в кэше.

Что исправлено относительно разведки intraday_probe.py:
  * все пробники строго неперекрывающиеся (step = hold, включая momentum);
  * издержки включают funding за время удержания;
  * сигнал появляется только если пробник подтверждён на train/test и лучше
    placebo с случайными знаками;
  * состояние последнего сигнала хранится на диске, чтобы один и тот же бар
    не порождал повторные оповещения при частых запусках.

Это гипотеза в paper-режиме: терминал показывает оповещение, но не выставляет
ордера и не обещает доходность.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent / "intraday_data"
CACHE = BASE / "ohlcv"
STATE = BASE / "signal_state.json"
OUT = BASE / "dd_intraday_signal.json"

TF_MINUTES = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240, "1d": 1440}
KINDS = ("momentum", "breakout_long", "breakout_short", "reversion_long")
FILE_RE = re.compile(r"^(?P<eid>[^_]+)_(?P<sym>.+?)_(?P<tf>5m|15m|30m|1h|2h|4h|1d)_(?P<days>\d+)\.json$")

# Токенизированные акции/металлы есть в кэше разведки, но это не крипто-пары.
NOT_CRYPTO = {"NVDA", "SKHYNIX", "SNDK", "SOXL", "SOXS", "XAG", "XAU", "KORU",
              "QQQ", "SPY", "AAPL", "TSLA", "MSFT", "AMD", "PLTR", "COIN", "MSTR"}
STABLE = {"USDT", "USDC", "DAI", "FDUSD", "TUSD", "BUSD", "USDE", "PYUSD", "USDP"}
# Для --seed-top: новые монеты докачиваем с запасом, но без многочасовой истории.
SEED_DAYS = {"5m": 60, "15m": 120, "30m": 120, "1h": 365, "2h": 365, "4h": 365, "1d": 365}
SEED_SKIP = re.compile(r"(?:3L|3S|5L|5S)$")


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


def cache_name(eid: str, base: str, tf: str, days: int = 365) -> str:
    """Имя файла совпадает с intraday_probe.fetch_series."""
    return f"{eid}_{base}_USDT_USDT_{tf}_{days}.json"


def load_groups(timeframes: list[str], limit: int) -> dict:
    """Собирает пары из кэша: по одной истории на (биржа, монета, таймфрейм).

    Раньше срез обрезался по алфавиту, из-за чего в сигнал попадали случайные
    пары. Теперь сначала считаем средний суточный оборот по кэшу, затем берём
    самые ликвидные пары и только после этого ограничиваем число групп.
    """
    found: dict[tuple[str, str, str, int], Path] = {}
    for path in CACHE.glob("*.json"):
        m = FILE_RE.match(path.name)
        if not m or m.group("tf") not in timeframes:
            continue
        base = m.group("sym").split("_")[0].upper()
        if base in NOT_CRYPTO or base in STABLE:
            continue
        key = (m.group("eid"), base, m.group("tf"), int(m.group("days")))
        found[key] = path
    # Для 1h в кэше есть и 365, и 730 дней: берём более длинную историю.
    best: dict[tuple[str, str, str], Path] = {}
    for (eid, base, tf, days), path in found.items():
        key = (eid, base, tf)
        if key not in best or days > int(FILE_RE.match(best[key].name).group("days")):
            best[key] = path

    groups: dict[str, dict] = {}
    for (eid, base, tf), path in sorted(best.items()):
        bars = read_json(path, [])
        if not isinstance(bars, list) or len(bars) < 300:
            continue
        key = f"{eid}:{base}"
        g = groups.setdefault(key, {"eid": eid, "base": base,
                                    "symbol": f"{base}/USDT:USDT", "bars": {}, "paths": {}})
        g["bars"][tf] = bars
        g["paths"][tf] = path

    def liquidity(g: dict) -> float:
        """Средний суточный оборот в quote-валюте по самому длинному ТФ."""
        for tf in ("1h", "15m", "4h", "5m", "1m"):
            bars = g["bars"].get(tf)
            if not bars:
                continue
            per_day = max(1, 1440 // TF_MINUTES.get(tf, 60))
            window = bars[-per_day:]
            values = []
            for bar in window:
                try:
                    values.append(max(0.0, float(bar[4]) * float(bar[5])))
                except (TypeError, ValueError, IndexError):
                    continue
            if values:
                return sum(values) / len(values) * per_day
        return 0.0

    ranked = sorted(groups.values(),
                    key=lambda g: (-liquidity(g), g["base"], g["eid"]))
    for g in ranked:
        g["qvol_day_m"] = round(liquidity(g) / 1_000_000.0, 1)

    # Сначала по одной (самой ликвидной) бирже на монету, затем — вторые
    # площадки, если лимит ещё не выбран. Так сигнал не дублирует BTC с двух
    # бирж, пока есть менее ликвидные, но самостоятельные альты.
    picked: list[dict] = []
    seen: set[str] = set()
    extra: list[dict] = []
    for g in ranked:
        if g["base"] in seen:
            extra.append(g)
        else:
            picked.append(g)
            seen.add(g["base"])
    chosen = (picked + extra)[:max(1, limit)]
    return {f"{g['eid']}:{g['base']}": g for g in chosen}


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    try:
        return max(minimum, float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _retry_after_sec(exc: Exception) -> float:
    headers = getattr(exc, "headers", None)
    if not headers:
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
    if not headers:
        return 0.0
    for key in ("Retry-After", "retry-after"):
        try:
            value = headers.get(key)
        except Exception:
            continue
        if value:
            try:
                return max(0.0, float(value))
            except (TypeError, ValueError):
                continue
    return 0.0


def _is_rate_limit(exc: Exception) -> bool:
    text = str(exc).lower()
    return "10006" in text or "too many visits" in text or "rate limit" in text


async def _call_with_retry(fn, label: str, attempts: int, deadline: float):
    """Повторяет сетевой вызов с экспоненциальной паузой и jitter."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return await fn()
        except Exception as exc:  # noqa: BLE001 - сеть/биржа отвечают по-разному
            last = exc
            if attempt >= attempts - 1:
                break
            base = 5.0 if _is_rate_limit(exc) else 1.0
            delay = min(30.0, base * (2 ** attempt)) + random.uniform(0.0, 0.5)
            delay = max(delay, min(30.0, _retry_after_sec(exc)))
            if time.monotonic() + delay >= deadline:
                break
            print(f"  {label}: {str(exc)[:80]}; retry {attempt + 1}/{attempts - 1} "
                  f"через {delay:.1f}s", file=sys.stderr)
            await asyncio.sleep(delay)
    if last is not None:
        raise last
    raise RuntimeError(f"{label}: no attempt")


async def update_groups(groups: dict, timeframes: list[str], proxy: str | None) -> int:
    """Докачивает новые бары с backoff и ограничением времени.

    Важное отличие от прежней версии: если последний бар ещё не закрылся,
    запрос не делается. Раньше каждые 15 минут опрашивались все пары и все
    таймфреймы (15m + 1h + 4h), что упиралось в лимит Bybit `10006`.
    """
    from intraday_probe import make_exchange

    budget = _env_int("INTRADAY_UPDATE_BUDGET_SEC", 180)
    retries = _env_int("INTRADAY_UPDATE_RETRIES", 4)
    max_pages = _env_int("INTRADAY_UPDATE_MAX_PAGES", 3)
    pause = _env_float("INTRADAY_UPDATE_PAUSE_SEC", 0.2)
    deadline = time.monotonic() + budget
    updated = skipped = deferred = requests = errors = 0
    clients: dict[str, object] = {}
    try:
        for g in groups.values():
            if time.monotonic() >= deadline:
                deferred += 1
                continue
            eid, symbol = g["eid"], g["symbol"]
            if eid not in clients:
                clients[eid] = make_exchange(eid, proxy)
            ex = clients[eid]
            if ex is None:
                continue
            try:
                await _call_with_retry(
                    lambda: asyncio.wait_for(ex.load_markets(), timeout=30),
                    f"{eid}: markets", retries, deadline)
            except Exception as exc:  # noqa: BLE001
                print(f"  {eid}: markets {str(exc)[:70]}", file=sys.stderr)
                errors += 1
                continue
            if symbol not in getattr(ex, "markets", {}):
                continue
            for tf in timeframes:
                bars = g["bars"].get(tf)
                if not bars:
                    continue
                tf_ms = TF_MINUTES[tf] * 60_000
                last_ts = int(bars[-1][0])
                # Кэш хранит и текущий открытый бар. Пока его период не
                # закончился, сеть не нужна; на первом тике после закрытия
                # докачиваем финальные данные этого бара и следующий открытый.
                if int(time.time() * 1000) < last_ts + tf_ms:
                    skipped += 1
                    continue
                since = last_ts + 1
                merged = {r[0]: r for r in bars}
                changed = False
                pages = 0
                while pages < max_pages and time.monotonic() < deadline:
                    try:
                        batch = await _call_with_retry(
                            lambda s=since: asyncio.wait_for(
                                ex.fetch_ohlcv(symbol, timeframe=tf, since=s, limit=1000),
                                timeout=30),
                            f"{symbol} {tf}", retries, deadline)
                    except Exception as exc:  # noqa: BLE001
                        print(f"  {symbol} {tf}: {str(exc)[:70]}", file=sys.stderr)
                        errors += 1
                        break
                    requests += 1
                    # Пауза после каждого запроса, а не только между
                    # страницами: на границе часа 1h/4h/15m серии иначе
                    # уходят одним burst и получают `10006`.
                    if pause:
                        await asyncio.sleep(pause)
                    if not batch:
                        break
                    for row in batch:
                        old = merged.get(row[0])
                        if old != row:
                            changed = True
                        merged[row[0]] = row
                    last_batch = int(batch[-1][0])
                    next_since = last_batch + tf_ms
                    if next_since <= since or len(batch) < 1000:
                        break
                    since = next_since
                    pages += 1
                if changed:
                    rows = [merged[k] for k in sorted(merged)]
                    path = g.get("paths", {}).get(tf) or CACHE / cache_name(eid, g["base"], tf)
                    atomic_write(path, rows)
                    g["bars"][tf] = rows
                    updated += 1
                elif time.monotonic() >= deadline:
                    deferred += 1
                else:
                    skipped += 1
    finally:
        for ex in clients.values():
            if ex is not None:
                try:
                    await asyncio.wait_for(ex.close(), timeout=10)
                except Exception:
                    pass
    print(f"update: запросов {requests}, обновлено {updated}, без изменений {skipped}, "
          f"отложено {deferred}, ошибок {errors}, бюджет {budget}s")
    return updated


async def seed_universe(args) -> int:
    """Докачивает историю для топ-N ликвидных перпов, которых ещё нет в кэше.

    Это явный ручной шаг (`--seed-top N`), а не часть 15-минутного cron:
    первичная загрузка истории заметно тяжелее обычного `--update`.
    """
    from intraday_probe import fetch_series, pick_symbols

    existing: set[str] = set()
    for path in CACHE.glob("*.json"):
        m = FILE_RE.match(path.name)
        if m:
            existing.add(m.group("sym").split("_")[0].upper())
    try:
        eid, symbols = await pick_symbols(max(1, args.seed_top), args.proxy)
    except Exception as exc:  # noqa: BLE001 — сеть/биржа могут отказать
        print(f"seed: не удалось получить список пар: {str(exc)[:120]}", file=sys.stderr)
        return 0

    added = 0
    for symbol in symbols:
        base = symbol.split("/")[0].upper()
        if (base in existing or base in NOT_CRYPTO or base in STABLE
                or SEED_SKIP.search(base)):
            continue
        got_any = False
        for tf in args.timeframes:
            days = SEED_DAYS.get(tf, 365)
            path = CACHE / cache_name(eid, base, tf, days)
            if path.exists():
                got_any = True
                continue
            rows = await fetch_series(eid, symbol, tf, days, args.proxy, refresh=False)
            if rows:
                got_any = True
        if got_any:
            existing.add(base)
            added += 1
            print(f"seed: +{base} ({eid})", flush=True)
    print(f"seed: добавлено {added} монет, в кэше {len(existing)} баз", flush=True)
    return added


def closed_bars(rows: list, tf: str) -> list:
    """Отбрасываем незакрытую свечу."""
    cut = int(datetime.now(timezone.utc).timestamp() * 1000) - TF_MINUTES[tf] * 60_000
    return [r for r in rows if r[0] <= cut and r[4] and r[4] > 0]


def direction(bars: list, i: int, kind: str, look: int, thr: float) -> int:
    """Направление пробника на свече i (1 long, -1 short, 0 нет сигнала)."""
    c, h, l = bars[i][4], bars[i][2], bars[i][3]
    if i < look:
        return 0
    if kind == "momentum":
        return 1 if c > bars[i - 1][4] else -1
    if kind == "breakout_long":
        return 1 if c > max(b[2] for b in bars[i - look:i]) else 0
    if kind == "breakout_short":
        return -1 if c < min(b[3] for b in bars[i - look:i]) else 0
    if kind == "reversion_long":
        return 1 if c / bars[i - look][4] - 1.0 < -thr else 0
    return 0


def trade_returns(bars: list, kind: str, cost: float, look: int, hold: int, thr: float) -> list[float]:
    """Неперекрывающиеся сделки: после входа пропускаем `hold` свечей."""
    out: list[float] = []
    i = look
    while i < len(bars) - hold:
        side = direction(bars, i, kind, look, thr)
        if side:
            gross = side * (bars[i + hold][4] / bars[i][4] - 1.0)
            out.append(gross - cost)
            i += hold
        else:
            i += 1
    return out


def trade_stats(returns: list[float]) -> dict:
    if not returns:
        return {"trades": 0, "exp_pct": 0.0, "hit_pct": 0.0, "pf": None}
    eq, peak, mdd = 1.0, 1.0, 0.0
    for r in returns:
        eq *= 1.0 + r
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1.0)
    gains = sum(x for x in returns if x > 0)
    losses = -sum(x for x in returns if x <= 0)
    return {
        "trades": len(returns),
        "exp_pct": round(100 * statistics.mean(returns), 4),
        "hit_pct": round(100 * sum(x > 0 for x in returns) / len(returns), 2),
        "pf": round(gains / losses, 3) if losses > 0 else None,
        "mdd_pct": round(100 * mdd, 2),
    }


def placebo_p95(returns: list[float], seed: int, draws: int = 500) -> float:
    """Порог среднего для случайных знаков при тех же величинах движений."""
    if len(returns) < 20:
        return 0.0
    rng = random.Random(seed)
    values = [abs(r) for r in returns]
    means = []
    for _ in range(draws):
        sample = sum(rng.choice((-1, 1)) * v for v in values) / len(values)
        means.append(sample * 100)
    means.sort()
    return round(means[int(draws * 0.95)], 4)


def validate(bars: list, kind: str, cost: float, args, seed: int) -> dict | None:
    """Train/test по времени и placebo: сигнал без подтверждения не публикуем."""
    returns = trade_returns(bars, kind, cost, args.look, args.hold, args.thr)
    if len(returns) < 45:
        return None
    split = int(len(returns) * 0.8)
    train, test = trade_stats(returns[:split]), trade_stats(returns[split:])
    p95 = placebo_p95(returns, seed)
    passed = (train["trades"] >= 20 and test["trades"] >= 20
              and train["exp_pct"] > 0 and test["exp_pct"] > 0
              and test["exp_pct"] > p95)
    return {"train": train, "test": test, "placebo_p95_pct": p95, "passed": passed}


def make_cost(args, tf: str) -> float:
    """Round-trip: комиссия/слиппейдж на сторону + funding за удержание."""
    minutes = TF_MINUTES[tf] * args.hold
    return 2 * (args.fee + args.slip) / 100.0 + args.funding / 100.0 * minutes / 1440.0


def build(args, groups: dict) -> dict:
    state = read_json(STATE, {})
    last = state.get("last") if isinstance(state.get("last"), dict) else {}
    history = state.get("history") if isinstance(state.get("history"), list) else []
    signals: list[dict] = []
    candidates: list[dict] = []
    checked = 0
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    for g in groups.values():
        for tf in args.timeframes:
            bars = closed_bars(g["bars"].get(tf, []), tf)
            if len(bars) < args.look + args.hold + 220:
                continue
            i = len(bars) - 1
            bar = bars[i]
            age_min = (now_ms - bar[0]) / 60_000
            cost = make_cost(args, tf)
            for kind in KINDS:
                side = direction(bars, i, kind, args.look, args.thr)
                if not side:
                    continue
                checked += 1
                seed = sum(ord(ch) for ch in f"{g['base']}|{tf}|{kind}")
                val = validate(bars, kind, cost, args, seed)
                key = f"{g['eid']}|{g['base']}|{tf}|{kind}"
                cooldown_to = int(last.get(key, 0)) + args.hold * TF_MINUTES[tf] * 60_000
                reasons = []
                if age_min > args.max_age_min:
                    reasons.append("свечи устарели")
                if not val:
                    reasons.append("мало сделок для проверки")
                elif not val["passed"]:
                    reasons.append("не проходит train/test и placebo")
                if bar[0] < cooldown_to:
                    reasons.append("пауза после прошлого сигнала")

                rec = {
                    "id": f"{key}|{bar[0]}",
                    "base": g["base"],
                    "symbol": g["symbol"],
                    "exchange": g["eid"],
                    "tf": tf,
                    "kind": kind,
                    "side": "long" if side > 0 else "short",
                    "bar_at": datetime.fromtimestamp(bar[0] / 1000, timezone.utc).isoformat(timespec="minutes"),
                    "age_min": round(age_min, 1),
                    "entry": round(bar[4], 8),
                    "hold_bars": args.hold,
                    "hold_minutes": TF_MINUTES[tf] * args.hold,
                    "cost_pct": round(cost * 100, 4),
                    "validation": val,
                }
                if reasons:
                    rec["reject"] = "; ".join(reasons)
                    candidates.append(rec)
                    continue

                signals.append(rec)
                last[key] = bar[0]
                entry = dict(rec)
                entry["status"] = "paper"
                history.insert(0, entry)

    signals.sort(key=lambda r: -(r.get("validation") or {}).get("test", {}).get("exp_pct", 0))
    candidates.sort(key=lambda r: -(r.get("validation") or {}).get("test", {}).get("exp_pct", 0))
    atomic_write(STATE, {"last": last, "history": history[:60], "updated_at": now_iso()})
    latest_ms = 0
    for g in groups.values():
        for tf, rows in g["bars"].items():
            closed = closed_bars(rows, tf)
            if closed:
                latest_ms = max(latest_ms, closed[-1][0])
    as_of = (datetime.fromtimestamp(latest_ms / 1000, timezone.utc).isoformat(timespec="minutes")
             if latest_ms else now_iso())
    return {
        "as_of": as_of,
        "built_at": now_iso(),
        "mode": "shadow/paper",
        "exchange": ",".join(sorted({g["eid"] for g in groups.values()})),
        "symbols": len(groups),
        "universe": [
            {"base": g["base"], "exchange": g["eid"],
             "qvol_day_m": g.get("qvol_day_m", 0.0)}
            for g in groups.values()
        ],
        "timeframes": list(args.timeframes),
        "params": {
            "look": args.look, "hold": args.hold, "thr": args.thr,
            "fee_side_pct": args.fee, "slip_side_pct": args.slip,
            "funding_day_pct": args.funding,
            "cost_rt_pct": {tf: round(make_cost(args, tf) * 100, 4) for tf in args.timeframes},
            "kinds": list(KINDS),
            "train_share": 0.8,
            "placebo_draws": 500,
        },
        "stats": {"checked": checked, "signals": len(signals), "candidates": len(candidates)},
        "signals": signals[:30],
        "candidates": candidates[:80],
        "history": history[:60],
        "caveats": [
            "Paper-режим: терминал только показывает оповещения, ордера не выставляются.",
            "Сигнал — гипотеза по концепту intraday_probe, а не инвестиционная рекомендация.",
            "Свечи дневные/часовые: внутрисвечные стопы, глубина стакана и проскальзывание не моделируются.",
            "Фандинг учтён фиксированно; реальные выплаты зависят от биржи и времени.",
            "Пробник подтверждается на train/test и placebo, но это не гарантия будущего результата.",
        ],
    }


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Живой shadow-сигнал по концепту intraday_probe")
    ap.add_argument("--timeframes", default="15m,1h,4h")
    ap.add_argument("--limit", type=int, default=40,
                    help="максимум самых ликвидных пар из кэша")
    ap.add_argument("--look", type=int, default=24)
    ap.add_argument("--hold", type=int, default=4)
    ap.add_argument("--thr", type=float, default=0.05)
    ap.add_argument("--fee", type=float, default=0.055, help="комиссия на сторону, %%")
    ap.add_argument("--slip", type=float, default=0.01, help="проскальзывание на сторону, %%")
    ap.add_argument("--funding", type=float, default=0.03, help="funding в день, %%")
    ap.add_argument("--max-age-min", type=int, default=180, help="максимальный возраст последней свечи")
    ap.add_argument("--proxy", default=os.getenv("PROXY_URL") or None)
    ap.add_argument("--update", action="store_true", help="докачать новые бары перед расчётом")
    ap.add_argument("--seed-top", type=int, default=0,
                    help="докачать историю для топ-N ликвидных пар, которых нет в кэше")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    args.timeframes = [t.strip() for t in args.timeframes.split(",")
                       if t.strip() in TF_MINUTES] or ["15m", "1h", "4h"]
    BASE.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    if args.seed_top > 0:
        asyncio.run(seed_universe(args))
    groups = load_groups(args.timeframes, max(1, args.limit))
    if not groups:
        print("Нет кэша свечей: сначала запустите scripts/intraday_probe.py")
        return
    if args.update:
        updated = asyncio.run(update_groups(groups, args.timeframes, args.proxy))
        print(f"Обновлено серий: {updated}")
    report = build(args, groups)
    atomic_write(OUT, report)
    print(f"Сигналов: {report['stats']['signals']} · кандидатов: "
          f"{report['stats']['candidates']} · проверено: {report['stats']['checked']} → {OUT}")


if __name__ == "__main__":
    main()
