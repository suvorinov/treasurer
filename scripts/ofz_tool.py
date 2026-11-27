#!/usr/bin/env python3
"""Консольный мониторинг ОФЗ через ISS API Мосбиржи + калькулятор ИИС-лесенки.

Возможности:
  best    — рейтинг ликвидных ОФЗ-ПД по доходности/дисконту within горизонта;
  monitor — наблюдение за лучшим (или заданным) выпуском: цена/НКД/доходность,
            напоминание о купоне для докупки, сигнал о смене лидера;
  calc    — расчёт 100/200/300 тыс. ₽ до погашения: обычный счёт vs ИИС-3;
  ladder  — лесенка погашений под горизонт 7/10/15 лет внутри ИИС-3.

Только стандартная библиотека Python 3.10+. Данные: ISS API Мосбиржи, режим TQOB.
Не является инвестиционной рекомендацией. Решение о сделке принимает человек.
"""

import argparse
import os
import ssl
import json
import math
import sys
import time
import urllib.request
from pathlib import Path
from dataclasses import dataclass, asdict
from datetime import date, datetime
from typing import Optional

# Режим TQOB — безадресные торги гособлигациями (ОФЗ).
ISS_URL = (
    "https://iss.moex.com/iss/engines/stock/markets/bonds/boards/TQOB/"
    "securities.json?iss.meta=off&iss.only=securities,marketdata&limit=100"
)
FACE_DEFAULT = 1000.0
COMMISSION_DEFAULT = 0.0005      # 0,05% комиссия брокера (меняется флагом)
NDFL_DEFAULT = 0.13              # ставка НДФЛ для вычета на взносы ИИС
IIS_DEDUCTION_BASE_CAP = 400_000  # база вычета на взносы ИИС-3, ₽/год
IIS_MIN_TERM_YEARS = 5           # мин. срок ИИС-3 для открытых в 2024–2026

# Глобальный SSL-контекст: настраивается один раз в main() из флагов CLI.
_SSL_CONTEXT = ssl.create_default_context()


def configure_ssl(ca_bundle: Optional[str] = None, insecure: bool = False) -> None:
    """Настраивает проверку SSL для всех запросов urllib.

    Args:
        ca_bundle: путь к PEM с корпоративным корневым CA (если прокси делает SSL-инспекцию).
        insecure: отключить проверку сертификата (ТОЛЬКО для диагностики, небезопасно).
    """
    global _SSL_CONTEXT
    if insecure:
        _SSL_CONTEXT = ssl._create_unverified_context()
    elif ca_bundle:
        _SSL_CONTEXT = ssl.create_default_context(cafile=ca_bundle)
    else:
        _SSL_CONTEXT = ssl.create_default_context()

@dataclass
class Bond:
    """Одна облигация ОФЗ-ПД с котировкой и параметрами купона."""
    secid: str
    name: str
    isin: str
    face: float
    clean_pct: float       # чистая цена, % номинала (LAST)
    offer_pct: float       # цена покупки (OFFER), % номинала
    bid_pct: float
    ytm: float             # доходность к погашению, % годовых
    coupon: float          # купон, ₽ за выплату
    coupon_pct: float      # купон, % годовых от номинала
    accrued: float         # НКД, ₽
    next_coupon: Optional[date]
    maturity: Optional[date]
    years: float
    freq: int              # выплат в год
    n_coupons: int         # оставшихся купонов
    turnover: float        # оборот за день, ₽
    status: str

    @property
    def discount_pct(self) -> float:
        """Дисконт к номиналу, % (чем больше, тем глубже ниже номинала)."""
        return (1.0 - self.clean_pct / 100.0) * 100.0

    @property
    def full_price(self) -> float:
        """Полная цена покупки одной облигации, ₽ (цена + НКД)."""
        return self.offer_pct / 100.0 * self.face + self.accrued

    @property
    def days_to_coupon(self) -> Optional[int]:
        """Дней до ближайшего купона."""
        if not self.next_coupon:
            return None
        return (self.next_coupon - date.today()).days


# ----------------------------- Загрузка данных -----------------------------

def fetch_json(url: str, proxy: Optional[str], timeout: int = 25) -> dict:
    """GET JSON с ISS Мосбиржи (стандартная библиотека, без зависимостей)."""
    # HTTPSHandler с настроенным контекстом (системный CA / корпоративный CA / insecure)
    handlers = [urllib.request.HTTPSHandler(context=_SSL_CONTEXT)]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": "ofz-tool/1.0"})
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))

def iss_rows(payload: dict, block: str) -> list[dict]:
    """Преобразует блок ISS (columns/data) в список словарей."""
    b = payload.get(block, {})
    cols = b.get("columns", [])
    return [dict(zip(cols, row)) for row in b.get("data", [])]


def num(v) -> float:
    """Безопасное приведение к float (None/пусто → 0)."""
    try:
        return float(v) if v not in (None, "", "-") else 0.0
    except (TypeError, ValueError):
        return 0.0


def pdate(v) -> Optional[date]:
    """Разбор даты ISS YYYY-MM-DD."""
    if not v:
        return None
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def load_bonds(proxy: Optional[str]) -> list[Bond]:
    """Тянет все бумаги TQOB и собирает список ОФЗ-ПД (SU26*)."""
    payload = fetch_json(ISS_URL, proxy)
    sec = {r["SECID"]: r for r in iss_rows(payload, "securities")}
    md = {r["SECID"]: r for r in iss_rows(payload, "marketdata")}
    today = date.today()
    out: list[Bond] = []

    for secid, s in sec.items():
        # ОФЗ-ПД (постоянный купон) — коды SU26*. Исключаем ПК/ИН/АД.
        if not secid.startswith("SU26"):
            continue
        m = md.get(secid, {})
        maturity = pdate(s.get("MATDATE"))
        if not maturity:
            continue
        years = (maturity - today).days / 365.25
        if years <= 0.25:
            continue

        face = num(s.get("FACEVALUE")) or FACE_DEFAULT
        clean = num(m.get("LAST")) or num(s.get("PREVPRICE"))
        offer = num(m.get("OFFER")) or num(m.get("ASK")) or clean
        bid = num(m.get("BID")) or clean
        ytm = num(m.get("YIELD"))
        coupon = num(s.get("COUPONVALUE"))
        coupon_pct = num(s.get("COUPONPERCENT"))
        accrued = num(s.get("ACCRUEDINT"))
        next_coupon = pdate(s.get("NEXTCOUPON"))
        period = num(s.get("COUPONPERIOD")) or 182.0
        freq = max(1, round(365.0 / period))
        if coupon <= 0 and coupon_pct > 0:
            coupon = face * coupon_pct / 100.0 / freq

        if next_coupon and period > 0:
            n_coupons = max(1, round((maturity - next_coupon).days / period) + 1)
        else:
            n_coupons = max(1, round(years * freq))

        out.append(Bond(
            secid=secid,
            name=s.get("SHORTNAME") or secid,
            isin=s.get("ISIN") or "",
            face=face,
            clean_pct=clean,
            offer_pct=offer,
            bid_pct=bid,
            ytm=ytm,
            coupon=coupon,
            coupon_pct=coupon_pct,
            accrued=accrued,
            next_coupon=next_coupon,
            maturity=maturity,
            years=years,
            freq=freq,
            n_coupons=n_coupons,
            turnover=num(m.get("VALTODAY")),
            status=s.get("STATUS") or "",
        ))
    return out


def filter_bonds(bonds: list[Bond], horizon: float, min_turnover: float,
                 metric: str) -> list[Bond]:
    """Фильтр: активные, ликвидные, с YTM, в рамках горизонта; сортировка."""
    ok = [
        b for b in bonds
        if b.status == "A" and b.ytm > 0 and b.clean_pct > 0 and b.coupon > 0
        and b.years <= horizon + 0.01 and b.turnover >= min_turnover
    ]
    return sorted(ok, key=lambda b: rank_key(b, metric), reverse=True)


def rank_key(b: Bond, metric: str) -> float:
    """Ключ сортировки: ytm / discount / score (компромисс)."""
    if metric == "discount":
        return b.discount_pct
    if metric == "score":
        return b.ytm + 0.2 * b.discount_pct
    return b.ytm


def find_secid(bonds: list[Bond], secid: str) -> Optional[Bond]:
    """Поиск выпуска по полному коду (SU26238RMFS4) или короткому (26238)."""
    secid = secid.upper()
    for b in bonds:
        if b.secid == secid or secid in b.secid or secid in b.name:
            return b
    return None


# ----------------------------- Расчёт доходности -----------------------------

def simulate(b: Bond, budget: float, account: str, mode: str,
             commission: float) -> dict:
    """Модель: покупка пакета + реинвест купонов в тот же выпуск до погашения.

    Args:
        b: выпуск ОФЗ.
        budget: бюджет, ₽.
        account: 'iis' (купоны без налога) или 'regular' (НДФЛ 13% с купонов).
        mode: 'ytm' (цена докупки растёт к номиналу), 'flat' (по текущей цене),
              'par' (по номиналу), 'none' (без реинвеста).
        commission: комиссия брокера (доля).

    Returns:
        Словарь с итогом, числом бумаг, купонами, CAGR.
    """
    tax = 0.0 if account == "iis" else 0.13
    p0 = b.full_price * (1 + commission)
    if p0 <= 0:
        return {}
    n0 = math.floor(budget / p0)
    cash = budget - n0 * p0
    n = n0
    # Первый купон: на обычном счёте НКД уменьшает налоговую базу.
    first_net = b.coupon - tax * max(0.0, b.coupon - b.accrued)
    next_net = b.coupon * (1 - tax)
    r = (1 + b.ytm / 100.0) ** (1.0 / b.freq) - 1 if b.ytm > 0 else 0.0
    gross = net = taxed = 0.0

    for i in range(b.n_coupons):
        g = n * b.coupon
        nt = n * (first_net if i == 0 else next_net)
        gross += g
        net += nt
        taxed += g - nt
        cash += nt
        if i == b.n_coupons - 1 or mode == "none":
            continue
        k = b.n_coupons - 1 - i  # оставшихся купонов после этого
        if mode == "flat":
            price = b.offer_pct / 100.0 * b.face
        elif mode == "par":
            price = b.face
        else:  # ytm — цена тянется к номиналу при постоянной доходности
            price = b.coupon * (1 - (1 + r) ** -k) / r + b.face * (1 + r) ** -k if r > 0 else b.face
        price *= (1 + commission)
        buy = math.floor(cash / price)
        n += buy
        cash -= buy * price

    final = n * b.face + cash
    cagr = ((final / budget) ** (1 / b.years) - 1) * 100 if budget > 0 and b.years > 0 else 0
    deduction = min(budget, IIS_DEDUCTION_BASE_CAP) * NDFL_DEFAULT if account == "iis" else 0.0
    return {
        "secid": b.secid, "account": account, "mode": mode, "budget": budget,
        "bonds_in": n0, "bonds_out": n, "final": round(final),
        "coupons_gross": round(gross), "coupons_tax": round(taxed),
        "deduction": round(deduction), "total_with_deduction": round(final + deduction),
        "cagr_pct": round(cagr, 2), "years": round(b.years, 2),
    }


def ladder_targets(horizon: float, rungs: int, start: float) -> list[float]:
    """Целевые сроки погашения лесенки (равномерно от start до horizon)."""
    if rungs <= 1:
        return [horizon]
    start = min(start, horizon)
    return [round(start + i * (horizon - start) / (rungs - 1), 2) for i in range(rungs)]


def build_ladder(bonds: list[Bond], horizon: float, rungs: int, start: float,
                 tol: float, metric: str, budget: float, commission: float) -> list[dict]:
    """Подбирает выпуск под каждый целевой срок и считает пакет до погашения."""
    targets = ladder_targets(horizon, rungs, start)
    per = budget / len(targets)
    chosen: set[str] = set()
    rows = []
    for t in targets:
        pool = [b for b in bonds if abs(b.years - t) <= tol and b.secid not in chosen]
        if not pool:
            pool = [b for b in bonds if b.years <= horizon + tol and b.secid not in chosen]
        if not pool:
            rows.append({"target": t, "error": "нет кандидата"})
            continue
        pool.sort(key=lambda b: (abs(b.years - t), -rank_key(b, metric)))
        b = pool[0]
        chosen.add(b.secid)
        res = simulate(b, per, "iis", "ytm", commission)
        res.update({"target": t, "name": b.name, "ytm": b.ytm,
                    "price_pct": b.clean_pct, "maturity": str(b.maturity)})
        rows.append(res)
    return rows


# ----------------------------- Вывод в терминал -----------------------------

def table(headers: list[str], rows: list[list]) -> None:
    """Простая таблица в терминал (без зависимостей)."""
    cols = list(zip(*([headers] + rows))) if rows else [headers]
    widths = [max(len(str(c)) for c in col) for col in cols]
    line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(line)
    print("  ".join("-" * w for w in widths))
    for row in rows:
        print("  ".join(str(c).ljust(w) for c, w in zip(row, widths)))


def bond_line(b: Bond) -> str:
    """Однострочный статус выпуска для мониторинга."""
    d = b.days_to_coupon
    coupon_s = f"{b.next_coupon} (через {d} дн.)" if b.next_coupon else "н/д"
    return (
        f"{b.secid} {b.name} | цена {b.clean_pct:.2f}% | покупка {b.offer_pct:.2f}% | "
        f"НКД {b.accrued:.2f}₽ | YTM {b.ytm:.2f}% | купон {b.coupon:.2f}₽ | "
        f"след.купон {coupon_s} | погаш {b.maturity} ({b.years:.1f} лет) | "
        f"дисконт {b.discount_pct:.1f}% | оборот {b.turnover/1e6:.1f} млн₽"
    )


def coupon_reminder(b: Bond, budget: float, account: str, commission: float) -> str:
    """Напоминание о купоне: сколько получите и сколько бумаг можно докупить."""
    p0 = b.full_price * (1 + commission)
    n = math.floor(budget / p0) if p0 > 0 else 0
    tax = 0.0 if account == "iis" else 0.13
    cash = n * b.coupon * (1 - tax)
    buy = math.floor(cash / p0) if p0 > 0 else 0
    return (
        f"КУПОН через {b.days_to_coupon} дн.: пакет ~{n} шт → ~{cash:,.0f}₽ "
        f"({'ИИС' if account=='iis' else 'обычный'}) → докупка ~{buy} шт того же выпуска"
    ).replace(",", " ")


# ----------------------------- Команды -----------------------------

def cmd_best(args) -> None:
    """Рейтинг лучших ОФЗ-ПД within горизонта."""
    bonds = load_bonds(args.proxy)
    ranked = filter_bonds(bonds, args.horizon, args.min_turnover, args.metric)
    if not ranked:
        print("Нет выпусков под фильтр. Попробуйте --min-turnover 0 или другой горизонт.")
        return
    top = ranked[:args.top]
    if args.json:
        print(json.dumps([asdict(b) for b in top], ensure_ascii=False, indent=2, default=str))
        return
    print(f"Горизонт {args.horizon} лет | метрика {args.metric} | мин.оборот {args.min_turnover/1e6:.0f} млн₽")
    table(
        ["#", "Код", "Имя", "Цена%", "Дисконт%", "YTM%", "Купон%", "Погашение", "Лет", "Оборот млн"],
        [[i+1, b.secid, b.name, f"{b.clean_pct:.2f}", f"{b.discount_pct:.1f}",
          f"{b.ytm:.2f}", f"{b.coupon_pct:.2f}", str(b.maturity), f"{b.years:.1f}",
          f"{b.turnover/1e6:.1f}"] for i, b in enumerate(top)],
    )


def cmd_calc(args) -> None:
    """Расчёт бюджетов до погашения: обычный счёт vs ИИС-3."""
    bonds = load_bonds(args.proxy)
    b = find_secid(bonds, args.secid) if args.secid else None
    if not b:
        ranked = filter_bonds(bonds, args.horizon, args.min_turnover, args.metric)
        if not ranked:
            print("Нет выпусков под фильтр."); return
        b = ranked[0]
    print(f"Выпуск: {bond_line(b)}")
    results = []
    for budget in args.budgets:
        reg = simulate(b, budget, "regular", args.mode, args.commission)
        iis = simulate(b, budget, "iis", args.mode, args.commission)
        results.append({"budget": budget, "regular": reg, "iis": iis})
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2)); return
    table(
        ["Бюджет", "Обычный итог", "CAGR%", "ИИС-3 итог", "CAGR%", "Вычет", "ИИС всего", "Выгода ИИС"],
        [[f"{r['budget']:,.0f}".replace(",", " "),
          f"{r['regular']['final']:,.0f}".replace(",", " "), r['regular']['cagr_pct'],
          f"{r['iis']['final']:,.0f}".replace(",", " "), r['iis']['cagr_pct'],
          f"{r['iis']['deduction']:,.0f}".replace(",", " "),
          f"{r['iis']['total_with_deduction']:,.0f}".replace(",", " "),
          f"{r['iis']['total_with_deduction']-r['regular']['final']:,.0f}".replace(",", " ")]
         for r in results],
    )
    print("Модель: реинвест купонов в тот же выпуск; ИИС — без налога на купоны и прирост;")
    print("обычный — НДФЛ 13% с купонов, прирост освобождён по ЛДВ (>3 лет). Не ИИР.")


def cmd_ladder(args) -> None:
    """Лесенка погашений под горизонт внутри ИИС-3."""
    bonds = load_bonds(args.proxy)
    ranked = filter_bonds(bonds, args.horizon + args.tol, args.min_turnover, args.metric)
    if not ranked:
        print("Нет выпусков под фильтр."); return
    if args.horizon < IIS_MIN_TERM_YEARS:
        print(f"Внимание: горизонт {args.horizon} лет < мин. срока ИИС-3 ({IIS_MIN_TERM_YEARS} лет).")
        print("Ранние погашения нельзя выводить без потери льгот — реинвестируйте внутри ИИС.")
    rows = build_ladder(ranked, args.horizon, args.rungs, args.start, args.tol,
                        args.metric, args.budget, args.commission)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2)); return
    print(f"Лесенка ИИС-3 | горизонт {args.horizon} лет | ступеней {args.rungs} | бюджет {args.budget:,.0f}₽".replace(",", " "))
    table(
        ["Цель лет", "Код", "Погашение", "Цена%", "YTM%", "Бюджет", "Шт", "Итог к погаш.", "CAGR%"],
        [[r.get("target"), r.get("secid", r.get("error")), r.get("maturity", "-"),
          f"{r.get('price_pct',0):.2f}", f"{r.get('ytm',0):.2f}",
          f"{r.get('budget',0):,.0f}".replace(",", " "), r.get("bonds_in", 0),
          f"{r.get('final',0):,.0f}".replace(",", " "), r.get("cagr_pct", 0)] for r in rows],
    )
    total = sum(r.get("final", 0) for r in rows)
    ded = min(args.budget, IIS_DEDUCTION_BASE_CAP) * NDFL_DEFAULT
    print(f"Сумма итогов ступеней (даты разные!): {total:,.0f}₽".replace(",", " "))
    print(f"Вычет на взносы ИИС-3 (13%): {ded:,.0f}₽".replace(",", " "))
    print("Ступени с погашением <5 лет: средства остаются на ИИС и реинвестируются до мин. срока.")


def cmd_monitor(args) -> None:
    """Цикл наблюдения: лучший выпуск, цена/НКД/доходность, напоминание о купоне."""
    prev = None
    while True:
        try:
            bonds = load_bonds(args.proxy)
            if args.secid:
                b = find_secid(bonds, args.secid)
            else:
                ranked = filter_bonds(bonds, args.horizon, args.min_turnover, args.metric)
                b = ranked[0] if ranked else None
            if not b:
                print("Нет выпуска под фильтр."); 
            else:
                if args.json:
                    print(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"),
                                      "bond": asdict(b)}, ensure_ascii=False, default=str))
                else:
                    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {bond_line(b)}")
                    if prev and prev != b.secid:
                        print(f"  СМЕНА ЛИДЕРА: {prev} → {b.secid} (метрика {args.metric})")
                    prev = b.secid
                    d = b.days_to_coupon
                    if d is not None and 0 <= d <= args.coupon_alert_days and args.budget > 0:
                        print("  " + coupon_reminder(b, args.budget, args.account, args.commission))
        except Exception as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
        if args.once:
            break
        time.sleep(args.interval)


# ----------------------------- CLI -----------------------------

def add_common(p: argparse.ArgumentParser) -> None:
    """Общие флаги для всех команд."""
    p.add_argument("--horizon", type=float, default=15, help="горизонт, лет (7/10/15)")
    p.add_argument("--metric", choices=["ytm", "discount", "score"], default="ytm",
                   help="критерий выбора: доходность / дисконт / компромисс")
    p.add_argument("--min-turnover", type=float, default=5_000_000,
                   help="мин. оборот за день, ₽ (фильтр ликвидности)")
    p.add_argument("--commission", type=float, default=COMMISSION_DEFAULT, help="комиссия брокера, доля")
    p.add_argument("--proxy", default=os.getenv("PROXY_URL") or None,
                   help="прокси, напр. http://127.0.0.1:3128 (по умолчанию из PROXY_URL)")
    p.add_argument("--ca-bundle", default=os.getenv("SSL_CA_BUNDLE") or None,
                   help="путь к PEM с корпоративным корневым CA (по умолчанию из SSL_CA_BUNDLE)")
    p.add_argument("--insecure", action="store_true",
                   help="отключить проверку SSL (только для диагностики, небезопасно!)")
    p.add_argument("--json", action="store_true", help="вывод JSON вместо таблиц")


def main() -> None:
    """Точка входа: подкоманды best / monitor / calc / ladder."""
    ap = argparse.ArgumentParser(description="ОФЗ: мониторинг Мосбиржи + ИИС-лесенка")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("best", help="рейтинг лучших ОФЗ"); add_common(p)
    p.add_argument("--top", type=int, default=10); p.set_defaults(func=cmd_best)

    p = sub.add_parser("monitor", help="наблюдение + напоминание о купоне"); add_common(p)
    p.add_argument("--secid", default=None, help="код выпуска (напр. SU26238RMFS4 или 26238)")
    p.add_argument("--budget", type=float, default=300_000, help="бюджет для напоминания о докупке")
    p.add_argument("--account", choices=["iis", "regular"], default="iis")
    p.add_argument("--interval", type=int, default=300, help="пауза, сек")
    p.add_argument("--coupon-alert-days", type=int, default=14)
    p.add_argument("--once", action="store_true"); p.set_defaults(func=cmd_monitor)

    p = sub.add_parser("calc", help="расчёт бюджетов до погашения"); add_common(p)
    p.add_argument("--secid", default=None)
    p.add_argument("--budgets", type=float, nargs="+", default=[100_000, 200_000, 300_000])
    p.add_argument("--mode", choices=["ytm", "flat", "par", "none"], default="ytm")
    p.set_defaults(func=cmd_calc)

    p = sub.add_parser("ladder", help="лесенка погашений ИИС-3"); add_common(p)
    p.add_argument("--budget", type=float, default=300_000)
    p.add_argument("--rungs", type=int, default=0, help="ступеней (0 = авто: 3/4/5)")
    p.add_argument("--start", type=float, default=IIS_MIN_TERM_YEARS, help="первая ступень, лет")
    p.add_argument("--tol", type=float, default=1.5, help="допуск по сроку, лет")
    p.set_defaults(func=cmd_ladder)

    args = ap.parse_args()
    ca_bundle = args.ca_bundle
    if ca_bundle and not os.path.isfile(ca_bundle):
        # Тот же fallback, что и в веб-терминале: /certs/... -> ./certs/...
        local_ca = Path(__file__).resolve().parent.parent / "certs" / os.path.basename(ca_bundle)
        if local_ca.is_file():
            ca_bundle = str(local_ca)
    configure_ssl(ca_bundle, args.insecure)
    if args.cmd == "ladder" and args.rungs <= 0:
        args.rungs = 3 if args.horizon <= 7 else 4 if args.horizon <= 10 else 5
    try:
        args.func(args)
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")
    except Exception as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
