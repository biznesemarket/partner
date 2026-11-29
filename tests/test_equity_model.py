"""Golden-примеры ADR-0027: доля проекта, порог, лимит 100%."""
from __future__ import annotations

from decimal import Decimal

import pytest

from partner_cli.equity import (
    EquityError,
    Portfolio,
    allocate_floor_increase,
    entry_from_hours,
)

D = Decimal
V0 = D("10000000")
V10X = D("100000000")
V_HALF = D("50000000")


def _entry(entry_id="e1", rate="500", hours="100", valuation=V0):
    return entry_from_hours(
        entry_id=entry_id,
        date="2026-11-28",
        rate_rub=D(rate),
        hours=D(hours),
        valuation_rub=valuation,
    )


def test_p01_entry_growth_keeps_share():
    portfolio = Portfolio().add(_entry())
    assert portfolio.entry_share() == D("0.005")
    assert portfolio.current_rub(V0) == D("50000")
    assert portfolio.current_share(V0) == D("0.005")

    grown = portfolio.revalue(V10X)
    assert grown.current_rub(V10X) == D("500000")
    assert grown.current_share(V10X) == D("0.005")


def test_p03_floor_and_recovery_returns_to_base_share():
    portfolio = Portfolio().add(_entry()).revalue(V10X)

    fallen = portfolio.revalue(V_HALF)
    assert fallen.current_rub(V_HALF) == D("500000")
    assert fallen.current_share(V_HALF) == D("0.01")

    recovered = fallen.revalue(V10X)
    assert recovered.current_rub(V10X) == D("500000")
    assert recovered.current_share(V10X) == D("0.005")


def test_new_entry_during_downturn_does_not_inherit_old_high_water():
    old = Portfolio().add(_entry()).revalue(V10X).revalue(V_HALF)
    new_entry = _entry("e2", hours="100", valuation=V_HALF)
    assert new_entry.share == D("0.001")
    assert new_entry.vmax_rub == V_HALF

    both = old.add(new_entry)
    assert both.current_rub(V_HALF) == D("550000")
    assert both.current_share(V_HALF) == D("0.011")

    recovered = both.revalue(V10X)
    assert recovered.current_rub(V10X) == D("600000")
    assert recovered.current_share(V10X) == D("0.006")


def test_p07_higher_rate_at_new_valuation():
    portfolio = Portfolio().add(_entry()).revalue(V10X)
    portfolio = portfolio.add(_entry("e2", rate="5000", hours="100", valuation=V10X))
    assert portfolio.current_rub(V10X) == D("1000000")
    assert portfolio.current_share(V10X) == D("0.01")


def test_floor_allocation_keeps_accepted_shares_and_records_unmet():
    accepted = {"a": D("0.99")}
    allocated, unmet = allocate_floor_increase(
        accepted, {"a": D("0.02")}
    )
    assert allocated == {"a": D("0.01")}
    assert unmet == {"a": D("0.01")}
    assert accepted["a"] == D("0.99")


def test_floor_allocation_is_proportional_for_many_participants():
    accepted = {"a": D("0.5"), "b": D("0.49")}
    allocated, unmet = allocate_floor_increase(
        accepted, {"a": D("0.001"), "b": D("0.019")}
    )
    assert allocated == {"a": D("0.0005"), "b": D("0.0095")}
    assert unmet == {"a": D("0.0005"), "b": D("0.0095")}
    assert sum(allocated.values()) == D("0.01")


def test_invalid_inputs_raise():
    with pytest.raises(EquityError):
        _entry(rate="0")
    with pytest.raises(EquityError):
        _entry(valuation=D("0"))
    with pytest.raises(EquityError):
        _entry(hours="-1")
    with pytest.raises(EquityError):
        Portfolio().revalue(D("0"))
