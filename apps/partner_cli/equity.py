"""Ядро проектной доли по ADR-0027.

Доля дня фиксируется в момент работы: `share = rate × hours / valuation`.
Прошлые доли не переписываются. При росте оценки рублёвая стоимость дня
растёт; при падении действует порог по каждому дню отдельно:
`current_rub = share × max(V_now, V_max_since_entry)`.

Новый день, начатый во время падения, получает `V_max = V_entry` и не
пользуется прошлым максимумом. Это не даёт новым часам бесплатно
унаследовать старый high-water mark.

Лимит 100% применяется к агрегату: новые доли сверх лимита уходят в
pending/cap_unmet, уже принятые доли не уменьшаются.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal

ZERO = Decimal(0)
ONE = Decimal(1)


class EquityError(ValueError):
    """Некорректные входные данные проектной доли."""


@dataclass(frozen=True)
class EquityEntry:
    """Один принятый день/период участника в проекте."""

    entry_id: str
    date: str
    rate_rub: Decimal
    hours: Decimal
    share: Decimal
    valuation_rub: Decimal
    vmax_rub: Decimal
    amount_rub: Decimal

    def current_rub(self, valuation_rub: Decimal) -> Decimal:
        _require_positive(valuation_rub, "valuation_rub")
        return self.share * max(valuation_rub, self.vmax_rub)

    def current_share(self, valuation_rub: Decimal) -> Decimal:
        return self.current_rub(valuation_rub) / valuation_rub


def _require_positive(value: Decimal, name: str) -> None:
    if value <= ZERO:
        raise EquityError(f"{name} должен быть > 0")


def _require_non_negative(value: Decimal, name: str) -> None:
    if value < ZERO:
        raise EquityError(f"{name} не может быть < 0")


def entry_from_hours(
    *,
    entry_id: str,
    date: str,
    rate_rub: Decimal,
    hours: Decimal,
    valuation_rub: Decimal,
) -> EquityEntry:
    """Создать долю дня: rate × hours / valuation."""
    _require_positive(rate_rub, "rate_rub")
    _require_positive(valuation_rub, "valuation_rub")
    _require_non_negative(hours, "hours")
    amount = rate_rub * hours
    return EquityEntry(
        entry_id=entry_id,
        date=date,
        rate_rub=rate_rub,
        hours=hours,
        share=amount / valuation_rub,
        valuation_rub=valuation_rub,
        vmax_rub=valuation_rub,
        amount_rub=amount,
    )


@dataclass(frozen=True)
class Portfolio:
    """Набор принятых дней участника в одном проекте."""

    entries: tuple[EquityEntry, ...] = ()

    def add(self, entry: EquityEntry) -> "Portfolio":
        return Portfolio(self.entries + (entry,))

    def revalue(self, valuation_rub: Decimal) -> "Portfolio":
        """Поднять V_max у всех дней; вниз V_max не опускается."""
        _require_positive(valuation_rub, "valuation_rub")
        return Portfolio(
            tuple(
                replace(entry, vmax_rub=max(entry.vmax_rub, valuation_rub))
                for entry in self.entries
            )
        )

    def current_rub(self, valuation_rub: Decimal) -> Decimal:
        _require_positive(valuation_rub, "valuation_rub")
        return sum(
            (entry.current_rub(valuation_rub) for entry in self.entries),
            ZERO,
        )

    def current_share(self, valuation_rub: Decimal) -> Decimal:
        """Доля в долях единицы: 0.005 = 0,5%."""
        return self.current_rub(valuation_rub) / valuation_rub

    def entry_share(self) -> Decimal:
        """Сумма базовых долей без порога."""
        return sum((entry.share for entry in self.entries), ZERO)


def allocate_floor_increase(
    accepted_shares: Mapping[str, Decimal],
    requested_increases: Mapping[str, Decimal],
    *,
    cap: Decimal = ONE,
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """Распределить прирост долей от порога с жёстким лимитом.

    Уже принятые доли не меняются. Свободный остаток `cap - Σ accepted`
    делится пропорционально запрошенному приросту; нехватка возвращается
    как cap_unmet.
    """
    _require_positive(cap, "cap")
    total_accepted = sum(accepted_shares.values(), ZERO)
    for participant_id, share in accepted_shares.items():
        _require_non_negative(share, f"accepted_shares[{participant_id}]")
    for participant_id, increase in requested_increases.items():
        _require_non_negative(increase, f"requested_increases[{participant_id}]")
    available = max(ZERO, cap - total_accepted)
    wanted = sum(requested_increases.values(), ZERO)
    if wanted <= ZERO:
        return {}, {participant_id: ZERO for participant_id in requested_increases}
    if wanted <= available:
        return dict(requested_increases), {
            participant_id: ZERO for participant_id in requested_increases
        }
    scale = available / wanted
    allocated = {
        participant_id: increase * scale
        for participant_id, increase in requested_increases.items()
    }
    unmet = {
        participant_id: increase - allocated[participant_id]
        for participant_id, increase in requested_increases.items()
    }
    return allocated, unmet
