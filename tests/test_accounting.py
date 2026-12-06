from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from partner_server import accounting, models


def _add_day(
    session,
    day_id="d1",
    *,
    participant_id="dev1",
    project_id="partner",
    date="2026-11-12",
    amount_cents=100_000,
    cash_cents=30_000,
    equity_cents=None,
    share="0.001",
    paid_seconds=3600,
):
    if equity_cents is None:
        equity_cents = amount_cents - cash_cents
    session.add(
        models.DayRecord(
            day_id=day_id,
            participant_id=participant_id,
            project_id=project_id,
            date=date,
            tz="Europe/Moscow",
            paid_seconds=paid_seconds,
            amount_cents=amount_cents,
            cash_cents=cash_cents,
            equity_cents=equity_cents,
            rate_cents=50_000,
            valuation_rub=10_000_000,
            share=share,
            share_bp=str(Decimal(share) * 10000),
            vmax_rub=10_000_000,
            pending_share="0",
            cap_unmet="0",
            rate_version=1,
            valuation_version=1,
            policy_version=1,
            sha256_input="0" * 64,
            closed=1,
        )
    )


def _add_adjustment(
    session, day_id, delta_cents, adjustment_id="adj-1", delta_share="0"
):
    session.add(
        models.Adjustment(
            adjustment_id=adjustment_id,
            day_id=day_id,
            delta_cents=delta_cents,
            delta_share=delta_share,
            reason="корректировка",
            approved_by="директор",
            created_at="2026-12-01T00:00:00+00:00",
        )
    )


def _add_snapshot(session, project_id, month, participants):
    session.add(
        models.Snapshot(
            snapshot_id=f"snap-{project_id}-{month}",
            month=month,
            sha256="0" * 64,
            git_ref=None,
            created_at="2026-12-01T00:00:00+00:00",
            payload_json={
                "kind": "month_snapshot",
                "project_id": project_id,
                "month": month,
                "participants": participants,
            },
        )
    )


def _add_payout(
    session,
    payout_id,
    amount_cents,
    status,
    *,
    project_id="partner",
    participant_id="dev1",
    month="2026-11",
):
    session.add(
        models.Payout(
            payout_id=payout_id,
            tenant_id="fonii",
            project_id=project_id,
            participant_id=participant_id,
            month=month,
            amount_cents=amount_cents,
            status=status,
            note="",
            created_by="user:usr-1",
            created_at="2026-12-01T00:00:00+00:00",
        )
    )


def test_payout_state_machine():
    assert accounting.can_transition("planned", "approved") is True
    assert accounting.can_transition("planned", "cancelled") is True
    assert accounting.can_transition("approved", "paid") is True
    assert accounting.can_transition("approved", "cancelled") is True
    assert accounting.can_transition("paid", "cancelled") is False
    assert accounting.can_transition("cancelled", "paid") is False
    assert accounting.can_transition("planned", "paid") is False


def test_payout_defaults(factory):
    with factory() as s:
        p = models.Payout(
            payout_id="pay-1", tenant_id="fonii", project_id="partner",
            participant_id="dev1", month="2026-11", amount_cents=100_00,
            created_by="user:usr-1",
            created_at="2026-12-06T00:00:00+00:00",
        )
        s.add(p)
        s.commit()
        stored = s.get(models.Payout, "pay-1")
        assert stored.status == "planned"
        assert stored.note == ""


@pytest.mark.parametrize("month", ["2026-13", "abcdefg", "2026-00", "26-01"])
def test_payout_month_must_be_yyyy_mm(month):
    with pytest.raises(ValueError):
        models.Payout(
            payout_id="pay-x", tenant_id="fonii", project_id="partner",
            participant_id="dev1", month=month, amount_cents=100_00,
            created_by="user:usr-1",
            created_at="2026-12-06T00:00:00+00:00",
        )


def test_payout_amount_must_be_positive(factory):
    with factory() as s:
        s.add(
            models.Payout(
                payout_id="pay-2", tenant_id="fonii", project_id="partner",
                participant_id="dev1", month="2026-11", amount_cents=0,
                status="planned", note="", created_by="user:usr-1",
                created_at="2026-12-06T00:00:00+00:00",
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()


def test_cash_accrual_includes_adjustment_share(factory):
    with factory() as s:
        _add_day(s, amount_cents=100_000, cash_cents=30_000, equity_cents=70_000)
        _add_adjustment(s, "d1", 10_000)
        s.commit()

        result = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )

    row = result["rows"][0]
    assert row["cash_accrued_cents"] == 33_000
    assert row["equity_accrued_cents"] == 77_000
    assert row["effective_amount_cents"] == 110_000
    assert row["cash_accrued_cents"] + row["equity_accrued_cents"] == 110_000


@pytest.mark.parametrize(
    "amount_cents,cash_cents,delta_cents,expected_cash_delta",
    [
        (333, 167, 1, 1),
        (1000, 1, 500, 1),
        (1000, 1, 499, 0),
    ],
)
def test_cash_accrual_rounds_half_up(
    factory, amount_cents, cash_cents, delta_cents, expected_cash_delta
):
    with factory() as s:
        _add_day(s, amount_cents=amount_cents, cash_cents=cash_cents)
        _add_adjustment(s, "d1", delta_cents)
        s.commit()

        row = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )["rows"][0]

    assert row["cash_accrued_cents"] == cash_cents + expected_cash_delta
    assert row["cash_accrued_cents"] + row["equity_accrued_cents"] == (
        amount_cents + delta_cents
    )


def test_month_accruals_filters_and_snapshot_delta(factory):
    with factory() as s:
        s.add(
            models.Project(
                project_id="alpha",
                tenant_id="fonii",
                name="Альфа",
                timezone="Europe/Moscow",
                forge="github",
            )
        )
        s.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii", display_name="Яков"
            )
        )
        _add_day(s, "d1", share="0.004")
        _add_day(s, "d2", participant_id="dev2", share="0.002")
        _add_day(s, "d3", project_id="alpha", share="0.003")
        _add_snapshot(
            s,
            "partner",
            "2026-11",
            [
                {
                    "participant_id": "dev1",
                    "share_pct": "0.5000",
                    "amount_cents": 100_000,
                },
                {
                    "participant_id": "dev2",
                    "share_pct": "0.2500",
                    "amount_cents": 100_000,
                },
            ],
        )
        s.commit()

        by_project = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )
        by_participant = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", participant_id="dev2"
        )
        other_project = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="alpha"
        )
        both = accounting.month_accruals(
            s,
            tenant_id="fonii",
            month="2026-11",
            project_id="alpha",
            participant_id="dev2",
        )

    assert [row["participant_id"] for row in by_project["rows"]] == ["dev1", "dev2"]
    assert by_project["totals"]["share_pct"] == "0.6000"
    assert by_project["totals"]["snapshot_amount_cents"] == 200_000
    assert by_project["rows"][0]["snapshot_share_pct"] == "0.5000"
    assert by_project["rows"][0]["snapshot_share_delta_pct"] == "-0.1000"

    assert [row["participant_id"] for row in by_participant["rows"]] == ["dev2"]
    assert by_participant["rows"][0]["snapshot_share_delta_pct"] == "-0.0500"

    assert [row["project_id"] for row in other_project["rows"]] == ["alpha"]
    assert other_project["rows"][0]["snapshot_share_pct"] is None
    assert other_project["rows"][0]["snapshot_amount_cents"] is None
    assert other_project["rows"][0]["snapshot_share_delta_pct"] is None
    assert other_project["totals"]["amount_cents"] == 100_000
    assert other_project["totals"]["days"] == 1
    assert other_project["totals"]["snapshot_amount_cents"] is None

    assert both["rows"] == []
    assert both["totals"]["days"] == 0
    assert both["totals"]["snapshot_amount_cents"] is None


def test_month_accruals_payout_sums_due_and_unpaid(factory):
    with factory() as s:
        _add_day(s)
        _add_payout(s, "pay-planned", 5_000, "planned")
        _add_payout(s, "pay-approved", 7_000, "approved")
        _add_payout(s, "pay-paid", 10_000, "paid")
        _add_payout(s, "pay-cancelled", 99_000, "cancelled")
        s.commit()

        result = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )

    row = result["rows"][0]
    assert row["planned_cents"] == 5_000
    assert row["approved_cents"] == 7_000
    assert row["paid_cents"] == 10_000
    assert row["committed_cents"] == 22_000
    assert row["due_cents"] == 8_000
    assert row["unpaid_cents"] == 20_000
    assert result["totals"]["planned_cents"] == 5_000
    assert result["totals"]["committed_cents"] == 22_000
    assert result["totals"]["due_cents"] == 8_000
    assert result["totals"]["unpaid_cents"] == 20_000


def test_default_month_uses_project_timezone(factory, monkeypatch):
    class FakeDatetime:
        @classmethod
        def now(cls, tz=None):
            fixed = datetime(2026, 1, 31, 23, 30, tzinfo=timezone.utc)
            return fixed.astimezone(tz) if tz is not None else fixed

    monkeypatch.setattr(accounting, "datetime", FakeDatetime)

    assert accounting.default_month(None) == "2026-01"
    with factory() as s:
        assert accounting.default_month(s, "partner") == "2026-02"


def test_default_month_unknown_project_not_found(factory):
    with factory() as s:
        with pytest.raises(accounting.AccountingError) as exc:
            accounting.default_month(s, "missing")

    assert exc.value.code == "project_not_found"
    assert exc.value.status == 404


def test_share_includes_adjustment_delta_share(factory):
    with factory() as s:
        _add_day(s, share="0.005")
        _add_adjustment(s, "d1", 0, delta_share="0.001")
        _add_snapshot(
            s,
            "partner",
            "2026-11",
            [
                {
                    "participant_id": "dev1",
                    "share_pct": "0.5000",
                    "amount_cents": 100_000,
                }
            ],
        )
        s.commit()

        row = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )["rows"][0]

    assert row["share_pct"] == "0.6000"
    assert row["snapshot_share_pct"] == "0.5000"
    assert row["snapshot_share_delta_pct"] == "0.1000"


def test_totals_snapshot_amount_partial(factory):
    with factory() as s:
        s.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii", display_name="Яков"
            )
        )
        _add_day(s, "d1", amount_cents=100_000)
        _add_day(s, "d2", participant_id="dev2", amount_cents=50_000)
        _add_snapshot(
            s,
            "partner",
            "2026-11",
            [
                {
                    "participant_id": "dev1",
                    "share_pct": "0.5000",
                    "amount_cents": 100_000,
                }
            ],
        )
        s.commit()

        result = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )

    assert result["rows"][0]["snapshot_amount_cents"] == 100_000
    assert result["rows"][1]["snapshot_amount_cents"] is None
    assert result["totals"]["snapshot_amount_cents"] == 100_000


def test_zero_amount_adjustment_goes_to_equity(factory):
    with factory() as s:
        _add_day(s, amount_cents=0, cash_cents=0, share="0")
        _add_adjustment(s, "d1", 5_000)
        s.commit()

        row = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )["rows"][0]

    assert row["cash_accrued_cents"] == 0
    assert row["equity_accrued_cents"] == 5_000
    assert row["effective_amount_cents"] == 5_000


def test_negative_adjustment_splits_proportionally(factory):
    with factory() as s:
        _add_day(s, amount_cents=100_000, cash_cents=30_000)
        _add_adjustment(s, "d1", -10_000)
        s.commit()

        row = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )["rows"][0]

    assert row["cash_accrued_cents"] == 27_000
    assert row["equity_accrued_cents"] == 63_000
    assert row["effective_amount_cents"] == 90_000
    assert row["cash_accrued_cents"] + row["equity_accrued_cents"] == 90_000


def test_multiple_adjustments_summed_before_rounding(factory):
    with factory() as s:
        _add_day(s, amount_cents=1000, cash_cents=500, share="0.001")
        _add_adjustment(s, "d1", 1, adjustment_id="adj-1")
        _add_adjustment(s, "d1", 1, adjustment_id="adj-2")
        s.commit()

        row = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )["rows"][0]

    assert row["adjustments_delta_cents"] == 2
    assert row["cash_accrued_cents"] == 501
    assert row["equity_accrued_cents"] == 501


def test_payout_sums_filter_project_and_participant(factory):
    with factory() as s:
        s.add(
            models.Project(
                project_id="alpha",
                tenant_id="fonii",
                name="Альфа",
                timezone="Europe/Moscow",
                forge="github",
            )
        )
        s.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii", display_name="Яков"
            )
        )
        _add_day(s, "d1")
        _add_day(s, "d2", participant_id="dev2")
        _add_day(s, "d3", project_id="alpha", participant_id="dev2")
        _add_payout(s, "p1", 1_000, "planned")
        _add_payout(s, "p2", 2_000, "approved", participant_id="dev2")
        _add_payout(
            s, "p3", 3_000, "paid", project_id="alpha", participant_id="dev2"
        )
        s.commit()

        partner_result = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )
        alpha_result = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="alpha"
        )
        dev2_result = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", participant_id="dev2"
        )

    partner = {row["participant_id"]: row for row in partner_result["rows"]}
    assert partner["dev1"]["planned_cents"] == 1_000
    assert partner["dev1"]["approved_cents"] == 0
    assert partner["dev2"]["planned_cents"] == 0
    assert partner["dev2"]["approved_cents"] == 2_000

    assert alpha_result["rows"][0]["paid_cents"] == 3_000
    assert alpha_result["rows"][0]["approved_cents"] == 0

    dev2 = {row["project_id"]: row for row in dev2_result["rows"]}
    assert dev2["partner"]["approved_cents"] == 2_000
    assert dev2["alpha"]["paid_cents"] == 3_000
