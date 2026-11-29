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

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP

ZERO = Decimal(0)
ONE = Decimal(1)
SHARE_QUANT = Decimal("0.000000000000000001")


def quantize_share(value: Decimal) -> Decimal:
    """Доля единицы с 18 знаками: 0.005 = 0,5%."""
    return value.quantize(SHARE_QUANT, rounding=ROUND_HALF_UP)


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


def entry_from_amount(
    *,
    entry_id: str,
    date: str,
    amount_rub: Decimal,
    valuation_rub: Decimal,
) -> EquityEntry:
    """Создать долю дня из уже посчитанной рублёвой суммы (equity_cents)."""
    _require_positive(valuation_rub, "valuation_rub")
    _require_non_negative(amount_rub, "amount_rub")
    return EquityEntry(
        entry_id=entry_id,
        date=date,
        rate_rub=ZERO,
        hours=ZERO,
        share=amount_rub / valuation_rub,
        valuation_rub=valuation_rub,
        vmax_rub=valuation_rub,
        amount_rub=amount_rub,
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


@dataclass(frozen=True)
class ParticipantEquity:
    """Позиция участника в одном проекте на текущую оценку."""

    participant_id: str
    base_share: Decimal
    requested_share: Decimal
    current_share: Decimal
    current_rub: Decimal
    cap_unmet: Decimal


@dataclass(frozen=True)
class ProjectEquity:
    """Проектная сводка: доли разработчиков, основателя и cap_unmet."""

    valuation_rub: Decimal
    participants: tuple[ParticipantEquity, ...]
    base_share_total: Decimal
    developer_share: Decimal
    founder_share: Decimal
    free_base_share: Decimal
    cap_unmet: Decimal


def project_positions(
    entries_by_participant: Mapping[str, Iterable[EquityEntry]],
    valuation_rub: Decimal,
    *,
    cap: Decimal = ONE,
) -> ProjectEquity:
    """Собрать позиции проекта с рублёвым порогом и жёстким лимитом 100%.

    Базовые доли зафиксированы и не меняются. При падении оценки рублёвая
    стоимость дня сохраняется через Vmax, поэтому требуемая доля растет.
    Прирост сверх свободного остатка распределяется пропорционально
    (tie — participant_id), остаток фиксируется как cap_unmet.

    `free_base_share` — свободный остаток базовых долей для новых дней;
    `founder_share` — остаток до 100% после распределения порога.
    """
    _require_positive(valuation_rub, "valuation_rub")
    _require_positive(cap, "cap")
    base_by_participant: dict[str, Decimal] = {}
    current_rub_by_participant: dict[str, Decimal] = {}
    for participant_id in sorted(entries_by_participant):
        entries = tuple(entries_by_participant[participant_id])
        base_by_participant[participant_id] = sum(
            (entry.share for entry in entries), ZERO
        )
        current_rub_by_participant[participant_id] = sum(
            (entry.current_rub(valuation_rub) for entry in entries), ZERO
        )

    base_total = sum(base_by_participant.values(), ZERO)

    requested: dict[str, Decimal] = {}
    for participant_id, base in base_by_participant.items():
        current_share = current_rub_by_participant[participant_id] / valuation_rub
        requested[participant_id] = max(ZERO, current_share - base)

    allocated, unmet = allocate_floor_increase(
        base_by_participant, requested, cap=cap
    )

    participants = tuple(
        ParticipantEquity(
            participant_id=participant_id,
            base_share=base,
            requested_share=base + requested[participant_id],
            current_share=base + allocated.get(participant_id, ZERO),
            current_rub=current_rub_by_participant[participant_id],
            cap_unmet=unmet.get(participant_id, ZERO),
        )
        for participant_id, base in sorted(base_by_participant.items())
    )
    developer_share = sum((p.current_share for p in participants), ZERO)
    return ProjectEquity(
        valuation_rub=valuation_rub,
        participants=participants,
        base_share_total=base_total,
        developer_share=developer_share,
        founder_share=max(ZERO, cap - developer_share),
        free_base_share=max(ZERO, cap - base_total),
        cap_unmet=sum((p.cap_unmet for p in participants), ZERO),
    )
