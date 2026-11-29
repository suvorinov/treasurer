"""Финансовые расчёты: отбор выпусков, симуляция покупки и лесенка погашений."""

from __future__ import annotations

import math

from .config import IIS_CAP, NDFL
from .models import Bond


def rank_key(b: Bond, metric: str) -> float:
    """Ключ ранжирования: доходность / дисконт / компромисс."""
    if metric == "discount":
        return b.discount
    if metric == "score":
        return b.ytm + 0.2 * b.discount
    return b.ytm


def select(bonds: list[Bond], horizon: float, minturn: float, metric: str) -> list[Bond]:
    """Фильтр по горизонту и ликвидности + сортировка по метрике."""
    ok = [b for b in bonds if b.years <= horizon + 0.01 and b.turnover >= minturn]
    return sorted(ok, key=lambda b: rank_key(b, metric), reverse=True)


def simulate(b: Bond, budget: float, account: str, mode: str, commission: float) -> dict:
    """Покупка пакета + реинвест купонов в тот же выпуск до погашения."""
    tax = 0.0 if account == "iis" else 0.13
    p0 = b.full_price * (1 + commission)
    if p0 <= 0 or budget <= 0:
        return {}
    n0 = math.floor(budget / p0)
    cash = budget - n0 * p0
    n = n0
    first = b.coupon - tax * max(0.0, b.coupon - b.accrued)
    later = b.coupon * (1 - tax)
    r = (1 + b.ytm / 100.0) ** (1.0 / b.freq) - 1 if b.ytm > 0 else 0.0
    gross = taxed = 0.0
    for i in range(b.n_coupons):
        g = n * b.coupon
        nt = n * (first if i == 0 else later)
        gross += g
        taxed += g - nt
        cash += nt
        if i == b.n_coupons - 1 or mode == "none":
            continue
        k = b.n_coupons - 1 - i
        if mode == "flat":
            price = b.offer / 100.0 * b.face
        elif mode == "par":
            price = b.face
        else:
            price = (b.coupon * (1 - (1 + r) ** -k) / r + b.face * (1 + r) ** -k) if r > 0 else b.face
        price *= (1 + commission)
        buy = math.floor(cash / price)
        n += buy
        cash -= buy * price
    final = n * b.face + cash
    cagr = ((final / budget) ** (1 / b.years) - 1) * 100 if b.years > 0 else 0.0
    ded = min(budget, IIS_CAP) * NDFL if account == "iis" else 0.0
    return {"budget": round(budget), "account": account, "bonds_in": n0, "bonds_out": n,
            "final": round(final), "coupons": round(gross), "tax": round(taxed),
            "deduction": round(ded), "total": round(final + ded), "cagr": round(cagr, 2)}


def ladder(bonds: list[Bond], horizon: float, rungs: int, budget: float,
           metric: str, commission: float, tol: float = 1.5) -> list[dict]:
    """Лесенка погашений: ступени от 5 лет (мин. срок ИИС-3) до горизонта."""
    rungs = rungs or (3 if horizon <= 7 else 4 if horizon <= 10 else 5)
    start = min(5.0, horizon)
    targets = [horizon] if rungs == 1 else [round(start + i * (horizon - start) / (rungs - 1), 2) for i in range(rungs)]
    per = budget / len(targets)
    used: set[str] = set()
    out = []
    for t in targets:
        pool = [b for b in bonds if abs(b.years - t) <= tol and b.secid not in used]
        if not pool:
            pool = [b for b in bonds if b.secid not in used]
        if not pool:
            continue
        pool.sort(key=lambda b: (abs(b.years - t), -rank_key(b, metric)))
        b = pool[0]
        used.add(b.secid)
        res = simulate(b, per, "iis", "ytm", commission)
        res.update(target=t, secid=b.secid, name=b.name, maturity=b.maturity,
                   years=b.years, ytm=b.ytm, price=b.price)
        out.append(res)
    return out
