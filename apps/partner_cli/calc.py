"""Калькулятор дня «Партнер» — время и рубли по ADR-0027.

Нормативная реализация docs/02-policy/time-accounting.md §4 и
calculator-spec.md. Доля проекта считается отдельно в `partner_cli.equity`.

Правила:
- ручная работа, работа с агентом и автономный агент оплачиваются одной
  ставкой; коэффициентов режимов и капа автономии нет;
- простой и сессия без task_ref не оплачиваются (класс idle);
- дневной кап 16 ч по умолчанию;
- пересекающиеся интервалы одного участника в одном проекте объединяются,
  при пересечении классов побеждает более активный класс;
- между проектами union не делается.

Все вычисления — в целых секундах и копейках; денежные дроби — Fraction.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction

H = Decimal(3600)
SECONDS_PER_HOUR = 3600

CLASS_ACTIVE = "active_human"
CLASS_SUPERVISED = "supervised_agent"
CLASS_AUTONOMOUS = "autonomous_agent"
CLASS_IDLE = "idle"

# Классы, дающие оплату, в порядке приоритета усечения при дневном капе.
PAID_CLASSES = (CLASS_ACTIVE, CLASS_SUPERVISED, CLASS_AUTONOMOUS)
TRUNCATION_ORDER = (CLASS_AUTONOMOUS, CLASS_SUPERVISED, CLASS_ACTIVE)
# При пересечении интервалов разных классов побеждает более активный.
CLASS_PRIORITY = {
    CLASS_IDLE: 0,
    CLASS_AUTONOMOUS: 1,
    CLASS_SUPERVISED: 2,
    CLASS_ACTIVE: 3,
}


@dataclass(frozen=True)
class Interval:
    """Интервал в секундах от начала суток (пояса проекта)."""

    start_s: int
    end_s: int
    cls: str

    @property
    def seconds(self) -> int:
        return max(0, self.end_s - self.start_s)


@dataclass(frozen=True)
class Policy:
    """Подмножество policy.yaml, нужное калькулятору времени."""

    rate_cents_per_hour: int = 50_000  # 500 ₽/ч
    valuation_rub: int = 10_000_000
    daily_cap_hours: float = 16.0
    cash_share_pct: float = 0.0


@dataclass
class DayResult:
    paid_hours: Decimal
    amount_cents: int
    flags: list[str] = field(default_factory=list)
    breakdown: dict = field(default_factory=dict)

    @property
    def amount_rub(self) -> Decimal:
        return Decimal(self.amount_cents) / 100

    @property
    def paid_seconds(self) -> int:
        return int(
            (self.paid_hours * H).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        )


def union_intervals(intervals: list[Interval]) -> list[Interval]:
    """Объединить пересекающиеся интервалы, выбрав старший класс.

    Два независимых источника (человек и агент) могут прислать
    перекрывающиеся интервалы. Двойной оплаты быть не должно: каждый
    момент времени принадлежит одному классу с максимальным приоритетом.
    """
    if not intervals:
        return []
    points = sorted({p for iv in intervals for p in (iv.start_s, iv.end_s)})
    merged: list[Interval] = []
    for start, end in zip(points, points[1:]):
        if end <= start:
            continue
        covering = [
            iv for iv in intervals if iv.start_s <= start and iv.end_s >= end
        ]
        if not covering:
            continue
        cls = max(covering, key=lambda iv: CLASS_PRIORITY[iv.cls]).cls
        if merged and merged[-1].cls == cls and merged[-1].end_s == start:
            merged[-1] = Interval(merged[-1].start_s, end, cls)
        else:
            merged.append(Interval(start, end, cls))
    return merged


def _round_cents(value: Fraction) -> int:
    """ROUND_HALF_UP для неотрицательной денежной дроби без float."""
    return int(
        (Decimal(value.numerator) / Decimal(value.denominator)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    )


def _apply_daily_cap(
    seconds_by_cls: dict[str, int], pol: Policy, flags: list[str]
) -> dict[str, int]:
    """Дневной кап: сначала усекаем автономный, затем supervised, затем active."""
    capped = {cls: int(seconds_by_cls.get(cls, 0)) for cls in PAID_CLASSES}
    cap_seconds = int(Decimal(str(pol.daily_cap_hours)) * H)
    total = sum(capped.values())
    if total > cap_seconds:
        excess = total - cap_seconds
        for cls in TRUNCATION_ORDER:
            if excess <= 0:
                break
            take = min(capped[cls], excess)
            capped[cls] -= take
            excess -= take
        flags.append("cap_applied")
    return capped


class CalcError(Exception):
    """Нормативно-недопустимая конфигурация расчета."""

    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(f"{code}: {message}")


def _validate_policy(pol: Policy) -> None:
    if pol.rate_cents_per_hour <= 0:
        raise CalcError(
            "bad_rate", "ставка дня должна быть положительной (коп./ч)"
        )
    if pol.valuation_rub <= 0:
        raise CalcError(
            "bad_valuation", "оценка проекта должна быть положительной"
        )
    if pol.daily_cap_hours <= 0:
        raise CalcError("bad_daily_cap", "дневной кап должен быть больше 0")


def calc_day(
    intervals: list[Interval],
    pol: Policy = Policy(),
) -> DayResult:
    """Расчет дня: union → классы → дневной кап → рубли (R1–R7)."""
    _validate_policy(pol)
    flags: list[str] = []
    merged = union_intervals(intervals)
    seconds_by_cls = {cls: 0 for cls in PAID_CLASSES}
    for iv in merged:
        if iv.cls in seconds_by_cls:
            seconds_by_cls[iv.cls] += iv.seconds

    capped = _apply_daily_cap(seconds_by_cls, pol, flags)
    paid_seconds = sum(capped.values())
    amount_cents = _round_cents(
        Fraction(paid_seconds * pol.rate_cents_per_hour, SECONDS_PER_HOUR)
    )
    breakdown = {
        cls: str(Decimal(capped[cls]) / H) for cls in PAID_CLASSES
    }
    return DayResult(
        paid_hours=Decimal(paid_seconds) / H,
        amount_cents=amount_cents,
        flags=flags,
        breakdown=breakdown,
    )


def split_by_midnight(intervals: list[Interval]) -> tuple[list[Interval], list[Interval]]:
    """Шаг 3 §4: разрез интервалов по границе суток (S-05).

    Интервалы задаются в секундах от 00:00 дня D; значения > 86400
    относятся к дню D+1.
    """
    day_d, day_next = [], []
    for iv in intervals:
        if iv.end_s <= 86_400:
            day_d.append(iv)
        elif iv.start_s >= 86_400:
            day_next.append(Interval(iv.start_s - 86_400, iv.end_s - 86_400, iv.cls))
        else:
            day_d.append(Interval(iv.start_s, 86_400, iv.cls))
            day_next.append(Interval(0, iv.end_s - 86_400, iv.cls))
    return day_d, day_next


def late_event(delta_hours: float, grace_hours: float = 24.0) -> bool:
    """§7: прием опоздавших событий. True — в грейсе, False — late_rejected."""
    return delta_hours <= grace_hours


def cash_split(amount_cents: int, cash_share_pct: float) -> tuple[int, int]:
    """R7: денежная и долевая части дня. Возвращает (cash_cents, equity_cents)."""
    cash = (Decimal(amount_cents) * Decimal(str(cash_share_pct)) / 100).quantize(
        Decimal(1), rounding=ROUND_HALF_UP
    )
    return int(cash), int(amount_cents - cash)
