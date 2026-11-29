"""Приемочные сценарии времени и рублей по ADR-0027.

Ставка 500 ₽/ч (50 000 коп./ч), оценка 10 000 000 ₽, дневной кап 16 ч.
Экономические примеры P-01…P-08 проверяются в test_equity_model.py.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from partner_cli import calc
from partner_cli.equity import Portfolio, entry_from_hours

POL = calc.Policy()  # 500 ₽/ч, оценка 10 млн, кап 16 ч

H = 3600


def hours(n: int, cls: str) -> calc.Interval:
    return calc.Interval(0, n * H, cls)


def test_s01_mixed_day_all_modes_paid_once():
    """S-01: active 4 + supervised 2 + autonomous 3 + idle 1 → 9 ч → 4 500 ₽."""
    ivs = [
        calc.Interval(10 * H, 14 * H, calc.CLASS_ACTIVE),
        calc.Interval(14 * H, 16 * H, calc.CLASS_SUPERVISED),
        calc.Interval(16 * H, 19 * H, calc.CLASS_AUTONOMOUS),
        calc.Interval(19 * H, 20 * H, calc.CLASS_IDLE),
    ]
    r = calc.calc_day(ivs, POL)
    assert r.paid_hours == Decimal("9")
    assert r.amount_cents == 450_000
    assert r.flags == []
    assert r.breakdown == {
        calc.CLASS_ACTIVE: "4",
        calc.CLASS_SUPERVISED: "2",
        calc.CLASS_AUTONOMOUS: "3",
    }
    portfolio = Portfolio().add(
        entry_from_hours(
            entry_id="d1", date="2026-11-28", rate_rub=Decimal("500"),
            hours=r.paid_hours, valuation_rub=Decimal("10000000"),
        )
    )
    assert portfolio.current_share(Decimal("10000000")) == Decimal("0.00045")


def test_s02_autonomous_is_paid_fully():
    """S-02: автономный агент 8 ч оплачивается полностью, без капа."""
    r = calc.calc_day([hours(8, calc.CLASS_AUTONOMOUS)], POL)
    assert r.paid_hours == Decimal("8")
    assert r.amount_cents == 400_000
    assert "autonomous_cap_applied" not in r.flags


def test_s03_daily_cap_16h():
    """S-03: active 10 + supervised 8 → кап 16 ч → 8 000 ₽, флаг cap_applied."""
    ivs = [
        calc.Interval(0, 10 * H, calc.CLASS_ACTIVE),
        calc.Interval(10 * H, 18 * H, calc.CLASS_SUPERVISED),
    ]
    r = calc.calc_day(ivs, POL)
    assert r.paid_hours == Decimal("16")
    assert r.amount_cents == 800_000
    assert "cap_applied" in r.flags


def test_s04_parallel_union():
    """S-04: сессии 10–12 и 11–13 одного проекта → union 3 ч, не 4 ч."""
    ivs = [
        calc.Interval(10 * H, 12 * H, calc.CLASS_ACTIVE),
        calc.Interval(11 * H, 13 * H, calc.CLASS_ACTIVE),
    ]
    r = calc.calc_day(ivs, POL)
    assert r.paid_hours == Decimal("3")
    assert r.amount_cents == 150_000


def test_s04b_overlapping_classes_pick_active():
    """При пересечении классов побеждает более активный, двойной оплаты нет."""
    ivs = [
        calc.Interval(10 * H, 12 * H, calc.CLASS_ACTIVE),
        calc.Interval(11 * H, 13 * H, calc.CLASS_SUPERVISED),
    ]
    r = calc.calc_day(ivs, POL)
    assert r.paid_hours == Decimal("3")
    assert r.breakdown[calc.CLASS_ACTIVE] == "2"
    assert r.breakdown[calc.CLASS_SUPERVISED] == "1"
    assert r.amount_cents == 150_000


def test_s05_midnight_split():
    """S-05: сессия 22:00–02:00 → день D: 2 ч; день D+1: 2 ч."""
    ivs = [calc.Interval(22 * H, 26 * H, calc.CLASS_ACTIVE)]
    day_d, day_next = calc.split_by_midnight(ivs)
    assert day_d[0].seconds == 2 * H
    assert day_next[0].seconds == 2 * H
    assert calc.calc_day(day_d, POL).amount_cents == 100_000
    assert calc.calc_day(day_next, POL).amount_cents == 100_000


def test_s07_idle_no_pay():
    """S-07: простой 20 мин без сигналов → 0 ₽."""
    r = calc.calc_day([calc.Interval(0, 20 * 60, calc.CLASS_IDLE)], POL)
    assert r.paid_hours == Decimal("0")
    assert r.amount_cents == 0


def test_s09_offline_within_grace():
    assert calc.late_event(5, grace_hours=24) is True


def test_s10_offline_beyond_grace():
    assert calc.late_event(30, grace_hours=24) is False


def test_rate_change_is_day_level():
    """Новая ставка применяется к новому дню целиком, без внутридневного дробления."""
    day1 = calc.calc_day([hours(2, calc.CLASS_ACTIVE)], calc.Policy(rate_cents_per_hour=50_000))
    day2 = calc.calc_day([hours(2, calc.CLASS_ACTIVE)], calc.Policy(rate_cents_per_hour=60_000))
    assert day1.amount_cents == 100_000
    assert day2.amount_cents == 120_000


def test_cash_split():
    """R7: cash_share 20%, день 3 300 ₽ → cash 660 ₽, equity 2 640 ₽."""
    cash, equity = calc.cash_split(330_000, 20.0)
    assert cash == 66_000
    assert equity == 264_000


def test_p07_higher_rate_at_hundred_million():
    """P-07: R=5000, V=100 млн, 100 ч → 500 000 ₽; 0,5%."""
    portfolio = Portfolio().add(
        entry_from_hours(
            entry_id="p07", date="2026-11-28", rate_rub=Decimal("5000"),
            hours=Decimal("100"), valuation_rub=Decimal("100000000"),
        )
    )
    assert portfolio.current_rub(Decimal("100000000")) == Decimal("500000")
    assert portfolio.current_share(Decimal("100000000")) == Decimal("0.005")


def test_invalid_policy_raises():
    with pytest.raises(calc.CalcError):
        calc.calc_day([hours(1, calc.CLASS_ACTIVE)], calc.Policy(rate_cents_per_hour=0))
    with pytest.raises(calc.CalcError):
        calc.calc_day([hours(1, calc.CLASS_ACTIVE)], calc.Policy(daily_cap_hours=0))
