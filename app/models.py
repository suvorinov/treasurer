"""Доменная модель выпуска ОФЗ-ПД."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date


@dataclass
class Bond:
    """ОФЗ-ПД с котировкой и параметрами купона."""

    secid: str
    name: str
    isin: str
    face: float
    price: float          # чистая цена, % номинала
    offer: float          # цена покупки, %
    ytm: float            # доходность к погашению, %
    coupon: float         # купон, ₽
    coupon_pct: float     # купон, % годовых
    accrued: float        # НКД, ₽
    next_coupon: str
    maturity: str
    years: float
    freq: int
    n_coupons: int
    turnover: float       # оборот за день, ₽

    @property
    def discount(self) -> float:
        """Дисконт к номиналу, %."""
        return (1.0 - self.price / 100.0) * 100.0

    @property
    def full_price(self) -> float:
        """Полная цена покупки: цена + НКД, ₽."""
        return self.offer / 100.0 * self.face + self.accrued

    @property
    def days_to_coupon(self) -> int:
        """Дней до ближайшего купона."""
        try:
            return (date.fromisoformat(self.next_coupon) - date.today()).days
        except Exception:
            return 9999

    def row(self) -> dict:
        """Словарь для JSON/шаблонов."""
        d = asdict(self)
        d.update(
            discount=round(self.discount, 2),
            full_price=round(self.full_price, 2),
            days_to_coupon=self.days_to_coupon,
        )
        return d


@dataclass
class CorpBond(Bond):
    """Корпоративная облигация Мосбиржи (борд TQCB).

    Наследует всю финансовую логику ОФЗ-ПД, добавляя только метаданные
    эмитента/credit-профиля. Расчёты ИИС-3 и лесенка работают с тем же API.
    """

    issuer: str = ""
    bond_type: str = ""
    coupon_kind: str = ""
    list_level: int = 0
