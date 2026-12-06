import csv
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO, StringIO

import pytest
from sqlalchemy import event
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


def _add_member(
    session,
    participant_id="dev1",
    project_id="partner",
    *,
    role="developer",
    removed_at=None,
    member_id=None,
):
    session.add(
        models.ProjectMember(
            member_id=member_id or f"pm-{project_id}-{participant_id}",
            project_id=project_id,
            participant_id=participant_id,
            role=role,
            created_at="2026-10-01T00:00:00+00:00",
            removed_at=removed_at,
        )
    )


def _add_project(session, project_id, name, tenant_id="fonii"):
    session.add(
        models.Project(
            project_id=project_id,
            tenant_id=tenant_id,
            name=name,
            timezone="Europe/Moscow",
            forge="github",
        )
    )


def _create_payout(
    session,
    amount_cents,
    *,
    participant_id="dev1",
    project_id="partner",
    month="2026-11",
    note="",
):
    return accounting.create_payout(
        session,
        tenant_id="fonii",
        project_id=project_id,
        participant_id=participant_id,
        month=month,
        amount_cents=amount_cents,
        note=note,
        actor="user:acc-1",
    )


def test_create_payout_uses_due_and_guards_overpay(factory):
    with factory() as s:
        _add_member(s)
        _add_day(s)
        s.commit()

        first = _create_payout(s, 10_000, note="аванс")
        assert first.status == "planned"
        assert first.amount_cents == 10_000
        assert first.note == "аванс"
        assert first.created_by == "user:acc-1"
        assert first.created_at
        assert first.tenant_id == "fonii"

        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 25_000)
        assert exc.value.code == "payout_exceeds_due"
        assert exc.value.status == 422

        cancelled = accounting.cancel_payout(
            s, first, reason="ошибка в сумме", actor="user:acc-1"
        )
        assert cancelled.status == "cancelled"
        assert cancelled.cancel_reason == "ошибка в сумме"

        # Отмена возвращает сумму в due: 30_000 снова доступны целиком.
        first_free = _create_payout(s, 10_000)
        second_free = _create_payout(s, 20_000)
        assert first_free.status == second_free.status == "planned"

        # Несколько выплат делят один due; сверх остатка — 422.
        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1)
        assert exc.value.code == "payout_exceeds_due"

        rows = accounting.list_payouts(s, tenant_id="fonii", month="2026-11")
        active = [row.amount_cents for row in rows if row.status == "planned"]
        assert sorted(active) == [10_000, 20_000]


def test_cancel_payout_allowed_from_checked_after_lock(factory):
    with factory() as s:
        _add_member(s)
        _add_day(s)
        s.commit()
        planned = _create_payout(s, 1_000)
        approved = accounting.approve_payout(
            s, _create_payout(s, 1_000), actor="user:dir-1"
        )
        with pytest.raises(accounting.AccountingError) as exc:
            accounting.cancel_payout(
                s,
                approved,
                reason="бухгалтер не может",
                actor="user:acc-1",
                allowed_from=("planned",),
            )
        assert exc.value.code == "payout_status_invalid"
        assert exc.value.status == 409
        assert approved.status == "approved"

        cancelled = accounting.cancel_payout(
            s,
            planned,
            reason="плановую можно",
            actor="user:acc-1",
            allowed_from=("planned",),
        )
        assert cancelled.status == "cancelled"


def test_create_payout_rejects_archived_project(factory):
    with factory() as s:
        _add_project(s, "old", "Архивный")
        s.get(models.Project, "old").archived_at = (
            "2026-10-01T00:00:00+00:00"
        )
        _add_member(s)
        _add_day(s)
        s.commit()

        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1_000, project_id="old")
        assert exc.value.code == "project_archived"
        assert exc.value.status == 409
        assert s.query(models.Payout).count() == 0


def test_payout_status_transitions(factory):
    with factory() as s:
        _add_member(s)
        _add_day(s)
        s.commit()

        payout = _create_payout(s, 1_000)
        approved = accounting.approve_payout(s, payout, actor="user:dir-1")
        assert approved.status == "approved"
        assert approved.approved_by == "user:dir-1"
        assert approved.approved_at
        assert approved.paid_at is None

        with pytest.raises(accounting.AccountingError) as exc:
            accounting.approve_payout(s, payout, actor="user:dir-1")
        assert exc.value.code == "payout_status_invalid"
        assert exc.value.status == 409

        paid = accounting.mark_paid(s, payout, actor="user:dir-1")
        assert paid.status == "paid"
        assert paid.paid_by == "user:dir-1"
        assert paid.paid_at

        for action in (
            lambda: accounting.mark_paid(s, payout, actor="user:dir-1"),
            lambda: accounting.approve_payout(s, payout, actor="user:dir-1"),
            lambda: accounting.cancel_payout(
                s, payout, reason="поздняя отмена", actor="user:dir-1"
            ),
        ):
            with pytest.raises(accounting.AccountingError) as exc:
                action()
            assert exc.value.code == "payout_status_invalid"
            assert exc.value.status == 409

        planned = _create_payout(s, 1_000)
        with pytest.raises(accounting.AccountingError) as exc:
            accounting.mark_paid(s, planned, actor="user:dir-1")
        assert exc.value.code == "payout_status_invalid"

        cancelled = accounting.cancel_payout(
            s, planned, reason="  причина отмены  ", actor="user:acc-1"
        )
        assert cancelled.status == "cancelled"
        assert cancelled.cancel_reason == "причина отмены"
        assert cancelled.cancelled_by == "user:acc-1"
        assert cancelled.cancelled_at

        with pytest.raises(accounting.AccountingError) as exc:
            accounting.cancel_payout(
                s, cancelled, reason="повторная отмена", actor="user:acc-1"
            )
        assert exc.value.code == "payout_status_invalid"

        for action in (
            lambda: accounting.approve_payout(
                s, cancelled, actor="user:dir-1"
            ),
            lambda: accounting.mark_paid(s, cancelled, actor="user:dir-1"),
        ):
            with pytest.raises(accounting.AccountingError) as exc:
                action()
            assert exc.value.code == "payout_status_invalid"
            assert exc.value.status == 409

        approved_then_cancelled = accounting.cancel_payout(
            s,
            accounting.approve_payout(
                s, _create_payout(s, 1_000), actor="user:dir-1"
            ),
            reason="передумали",
            actor="user:dir-1",
        )
        assert approved_then_cancelled.status == "cancelled"

        short = _create_payout(s, 1_000)
        with pytest.raises(accounting.AccountingError) as exc:
            accounting.cancel_payout(
                s, short, reason="нет", actor="user:acc-1"
            )
        assert exc.value.code == "payout_reason_invalid"
        assert exc.value.status == 422

        with pytest.raises(accounting.AccountingError) as exc:
            accounting.cancel_payout(
                s, short, reason="x" * 1001, actor="user:acc-1"
            )
        assert exc.value.code == "payout_reason_invalid"

        # Точные границы причины: 5 и 1000 символов допустимы.
        min_reason = accounting.cancel_payout(
            s, short, reason="x" * 5, actor="user:acc-1"
        )
        assert min_reason.cancel_reason == "x" * 5

        max_reason = accounting.cancel_payout(
            s, _create_payout(s, 1_000), reason="x" * 1000, actor="user:acc-1"
        )
        assert max_reason.cancel_reason == "x" * 1000


def test_approve_payout_refreshes_locked_status_across_sessions(factory):
    with factory() as stale_session:
        _add_member(stale_session)
        _add_day(stale_session)
        stale_session.commit()

        stale = _create_payout(stale_session, 1_000)
        assert stale.status == "planned"

        with factory() as other_session:
            fresh = other_session.get(models.Payout, stale.payout_id)
            accounting.approve_payout(
                other_session, fresh, actor="user:dir-1"
            )
            assert fresh.status == "approved"

        # expire_on_commit=False: в первой сессии объект все еще planned.
        assert stale.status == "planned"

        with pytest.raises(accounting.AccountingError) as exc:
            accounting.approve_payout(
                stale_session, stale, actor="user:dir-1"
            )
        assert exc.value.code == "payout_status_invalid"
        assert exc.value.status == 409

        stale_session.expire_all()
        stored = stale_session.get(models.Payout, stale.payout_id)
        assert stored.status == "approved"


def test_create_payout_locks_project_despite_identity_map(factory):
    """Create path делает SELECT ... FOR UPDATE даже при загруженном проекте.

    SQLite `FOR UPDATE` игнорирует, поэтому тест доказывает только факт
    повторной выборки, а не межпроцессную блокировку PostgreSQL.
    """
    with factory() as s:
        _add_member(s)
        _add_day(s)
        s.commit()
        # Проект уже в identity map: db.get(with_for_update=True) не сделал бы SELECT.
        assert s.get(models.Project, "partner") is not None

        statements: list[str] = []
        engine = s.get_bind()

        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", capture)
        try:
            payout = _create_payout(s, 1_000)
        finally:
            event.remove(engine, "before_cursor_execute", capture)

        assert payout.status == "planned"

    normalized = [" ".join(statement.split()) for statement in statements]
    assert any(
        "FROM projects" in statement and "JOIN" not in statement.upper()
        for statement in normalized
    ), normalized


def test_payout_rejects_foreign_non_member_and_zero_cash(factory):
    with factory() as s:
        s.add(models.Tenant(tenant_id="other", name="Другая"))
        s.add(
            models.Participant(
                participant_id="dev-other",
                tenant_id="other",
                display_name="Чужой",
            )
        )
        _add_project(s, "otherp", "Чужой проект", tenant_id="other")
        s.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii", display_name="Второй"
            )
        )
        s.add(
            models.Participant(
                participant_id="dev3",
                tenant_id="fonii",
                display_name="Пауза",
                status="paused",
            )
        )
        s.add(
            models.Participant(
                participant_id="dev4", tenant_id="fonii", display_name="Без дней"
            )
        )
        s.add(
            models.Participant(
                participant_id="dev5",
                tenant_id="fonii",
                display_name="Удалён из команды",
            )
        )
        _add_project(s, "nocash", "Без наличных")
        _add_member(s)
        _add_member(s, "dev3")
        _add_member(s, "dev4")
        _add_member(
            s,
            "dev5",
            removed_at="2026-11-01T00:00:00+00:00",
        )
        _add_member(s, "dev1", project_id="nocash")
        _add_day(s)
        _add_day(
            s,
            "d0",
            project_id="nocash",
            cash_cents=0,
            equity_cents=100_000,
        )
        s.commit()

        with pytest.raises(accounting.AccountingError) as exc:
            accounting.create_payout(
                s,
                tenant_id="fonii",
                project_id="otherp",
                participant_id="dev1",
                month="2026-11",
                amount_cents=1_000,
                note="",
                actor="user:acc-1",
            )
        assert exc.value.code == "project_not_found"
        assert exc.value.status == 404

        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1_000, participant_id="dev-other")
        assert exc.value.code == "participant_not_found"
        assert exc.value.status == 404

        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1_000, participant_id="dev2")
        assert exc.value.code == "participant_not_in_project"
        assert exc.value.status == 422

        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1_000, participant_id="dev3")
        assert exc.value.code == "participant_inactive"
        assert exc.value.status == 422

        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1_000, participant_id="dev5")
        assert exc.value.code == "participant_not_in_project"
        assert exc.value.status == 422

        # Участник в команде, но без закрытых дней: начислений нет.
        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1_000, participant_id="dev4")
        assert exc.value.code == "no_cash_accrued"
        assert exc.value.status == 422

        with pytest.raises(accounting.AccountingError) as exc:
            accounting.create_payout(
                s,
                tenant_id="fonii",
                project_id="nocash",
                participant_id="dev1",
                month="2026-11",
                amount_cents=1_000,
                note="",
                actor="user:acc-1",
            )
        assert exc.value.code == "no_cash_accrued"
        assert exc.value.status == 422


def test_payout_validates_month_amount_and_note(factory):
    with factory() as s:
        _add_member(s)
        _add_day(s)
        s.commit()

        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1_000, month="2026-13")
        assert exc.value.code == "bad_month"
        assert exc.value.status == 422

        for bad_amount in (0, -1, "1000", True):
            with pytest.raises(accounting.AccountingError) as exc:
                _create_payout(s, bad_amount)
            assert exc.value.code == "payout_amount_invalid"
            assert exc.value.status == 422

        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1_000, note="x" * 1001)
        assert exc.value.code == "payout_note_invalid"
        assert exc.value.status == 422

        # Точная граница 1000 символов и обрезка пробелов.
        max_note = _create_payout(s, 1_000, note="x" * 1000)
        assert max_note.note == "x" * 1000

        spaced = _create_payout(s, 1_000, note="  заметка  ")
        assert spaced.note == "заметка"

        stored = _create_payout(s, 1_000, note=None)
        assert stored.note == ""


def test_list_payouts_filters_and_order(factory):
    with factory() as s:
        _add_project(s, "alpha", "Альфа")
        for (
            payout_id,
            amount,
            status,
            project,
            participant,
            month,
            created_at,
        ) in (
            (
                "pay-a",
                1_000,
                "planned",
                "partner",
                "dev1",
                "2026-11",
                "2026-12-01T00:00:00+00:00",
            ),
            (
                "pay-b",
                2_000,
                "paid",
                "partner",
                "dev1",
                "2026-11",
                "2026-12-02T00:00:00+00:00",
            ),
            (
                "pay-c",
                3_000,
                "approved",
                "alpha",
                "dev1",
                "2026-11",
                "2026-12-03T00:00:00+00:00",
            ),
            (
                "pay-d",
                4_000,
                "planned",
                "partner",
                "dev1",
                "2026-10",
                "2026-12-04T00:00:00+00:00",
            ),
        ):
            s.add(
                models.Payout(
                    payout_id=payout_id,
                    tenant_id="fonii",
                    project_id=project,
                    participant_id=participant,
                    month=month,
                    amount_cents=amount,
                    status=status,
                    note="",
                    created_by="user:acc-1",
                    created_at=created_at,
                )
            )
        s.add(
            models.Payout(
                payout_id="pay-other",
                tenant_id="other",
                project_id="partner",
                participant_id="dev1",
                month="2026-11",
                amount_cents=9_000,
                status="planned",
                note="",
                created_by="user:acc-1",
                created_at="2026-12-05T00:00:00+00:00",
            )
        )
        # Одинаковый created_at разрешается детерминированно payout_id desc.
        for payout_id in ("pay-tie-a", "pay-tie-b"):
            s.add(
                models.Payout(
                    payout_id=payout_id,
                    tenant_id="fonii",
                    project_id="partner",
                    participant_id="dev1",
                    month="2026-12",
                    amount_cents=5_000,
                    status="planned",
                    note="",
                    created_by="user:acc-1",
                    created_at="2026-12-06T00:00:00+00:00",
                )
            )
        s.commit()

        all_rows = accounting.list_payouts(s, tenant_id="fonii")
        assert [row.payout_id for row in all_rows] == [
            "pay-tie-b",
            "pay-tie-a",
            "pay-d",
            "pay-c",
            "pay-b",
            "pay-a",
        ]

        november = accounting.list_payouts(
            s, tenant_id="fonii", month="2026-11"
        )
        assert [row.payout_id for row in november] == [
            "pay-c",
            "pay-b",
            "pay-a",
        ]

        partner = accounting.list_payouts(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )
        assert [row.payout_id for row in partner] == ["pay-b", "pay-a"]

        paid = accounting.list_payouts(s, tenant_id="fonii", status="paid")
        assert [row.payout_id for row in paid] == ["pay-b"]

        participant = accounting.list_payouts(
            s, tenant_id="fonii", participant_id="dev1", month="2026-12"
        )
        assert [row.payout_id for row in participant] == [
            "pay-tie-b",
            "pay-tie-a",
        ]

        with pytest.raises(accounting.AccountingError) as exc:
            accounting.list_payouts(s, tenant_id="fonii", month="2026-13")
        assert exc.value.code == "bad_month"
        assert exc.value.status == 422

        with pytest.raises(accounting.AccountingError) as exc:
            accounting.list_payouts(s, tenant_id="fonii", status="bogus")
        assert exc.value.code == "payout_status_invalid"
        assert exc.value.status == 422

        assert accounting.list_payouts(
            s, tenant_id="fonii", status="planned"
        )


def test_approved_and_paid_payouts_consume_due(factory):
    with factory() as s:
        _add_member(s)
        _add_day(s)
        s.commit()

        approved = _create_payout(s, 10_000)
        accounting.approve_payout(s, approved, actor="user:dir-1")

        paid = _create_payout(s, 10_000)
        accounting.approve_payout(s, paid, actor="user:dir-1")
        accounting.mark_paid(s, paid, actor="user:dir-1")

        # planned/approved/paid вместе занимают 20_000 из 30_000.
        remaining = _create_payout(s, 10_000)
        assert remaining.status == "planned"
        assert remaining.amount_cents == 10_000

        with pytest.raises(accounting.AccountingError) as exc:
            _create_payout(s, 1)
        assert exc.value.code == "payout_exceeds_due"


def test_serialize_payout_names_labels_and_rub(factory):
    with factory() as s:
        _add_member(s)
        _add_day(s)
        s.commit()

        payout = _create_payout(s, 12_345, note="заметка")
        accounting.approve_payout(s, payout, actor="user:dir-1")
        accounting.mark_paid(s, payout, actor="user:dir-1")

        data = accounting.serialize_payout(s, payout)
        assert data["payout_id"] == payout.payout_id
        assert data["project_id"] == "partner"
        assert data["project_name"] == "Партнер"
        assert data["participant_id"] == "dev1"
        assert data["participant_name"] == "Разработчик"
        assert data["month"] == "2026-11"
        assert data["amount_cents"] == 12_345
        assert data["amount_rub"] == "123.45"
        assert data["status"] == "paid"
        assert data["status_label"] == "Выплачена"
        assert data["note"] == "заметка"
        assert data["created_by"] == "user:acc-1"
        assert data["created_at"]
        assert data["approved_by"] == "user:dir-1"
        assert data["approved_at"]
        assert data["paid_by"] == "user:dir-1"
        assert data["paid_at"]
        assert data["cancelled_by"] is None
        assert data["cancelled_at"] is None
        assert data["cancel_reason"] is None

        cancelled = accounting.cancel_payout(
            s,
            _create_payout(s, 1_000),
            reason="участник ушёл",
            actor="user:dir-1",
        )
        data = accounting.serialize_payout(s, cancelled)
        assert data["status"] == "cancelled"
        assert data["status_label"] == "Отменена"
        assert data["cancelled_by"] == "user:dir-1"
        assert data["cancelled_at"]
        assert data["cancel_reason"] == "участник ушёл"

        # Fallback имён, если строк проекта/участника уже нет в БД.
        orphan = models.Payout(
            payout_id="pay-orphan",
            tenant_id="fonii",
            project_id="missing-project",
            participant_id="missing-participant",
            month="2026-11",
            amount_cents=500,
            status="planned",
            note="",
            created_by="user:acc-1",
            created_at="2026-12-06T00:00:00+00:00",
        )
        data = accounting.serialize_payout(s, orphan)
        assert data["project_name"] == "missing-project"
        assert data["participant_name"] == "missing-participant"
        assert data["amount_rub"] == "5"


EXPORT_HEADERS = [
    "Месяц",
    "Проект",
    "Участник",
    "Дней",
    "Часов",
    "Начислено, ₽",
    "Денежная часть, ₽",
    "Доля, %",
    "Снапшот, %",
    "Δ доли, п.п.",
    "Запланировано, ₽",
    "Утверждено, ₽",
    "Выплачено, ₽",
    "К выплате, ₽",
]


def test_serialize_payout_public_omits_internal_fields(factory):
    with factory() as s:
        _add_member(s)
        _add_day(s)
        s.commit()

        payout = _create_payout(s, 12_345, note="заметка")
        accounting.approve_payout(s, payout, actor="user:dir-1")
        public = accounting.serialize_payout_public(s, payout)

    assert public["payout_id"] == payout.payout_id
    assert public["project_name"] == "Партнер"
    assert public["participant_name"] == "Разработчик"
    assert public["month"] == "2026-11"
    assert public["amount_cents"] == 12_345
    assert public["amount_rub"] == "123.45"
    assert public["status"] == "approved"
    assert public["status_label"] == "Утверждена"
    assert public["note"] == "заметка"
    assert public["created_at"]
    assert public["approved_at"]
    assert public["paid_at"] is None
    for key in (
        "tenant_id",
        "created_by",
        "approved_by",
        "paid_by",
        "cancelled_by",
        "cancel_reason",
        "project_id",
        "participant_id",
    ):
        assert key not in public


def test_export_table_headers_values_and_no_totals(factory):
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
        _add_day(
            s, "d3", project_id="alpha", participant_id="dev2", share="0.003"
        )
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
        accruals = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )
        alpha = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="alpha"
        )

    assert accounting.EXPORT_HEADERS == EXPORT_HEADERS
    table = accounting.export_table(accruals)
    assert len(table) == 2
    assert len(table[0]) == len(EXPORT_HEADERS)
    assert table[0] == [
        "2026-11",
        "Партнер",
        "Разработчик",
        1,
        Decimal("1.00"),
        Decimal("1000.00"),
        Decimal("300.00"),
        Decimal("0.4000"),
        Decimal("0.5000"),
        Decimal("-0.1000"),
        Decimal("0.00"),
        Decimal("0.00"),
        Decimal("0.00"),
        Decimal("300.00"),
    ]
    assert table[1][2] == "Яков"
    assert table[1][9] == Decimal("-0.0500")

    total_accrued = Decimal(accruals["totals"]["effective_amount_cents"]) / 100
    assert sum(row[5] for row in table) == total_accrued

    alpha_table = accounting.export_table(alpha)
    assert len(alpha_table) == 1
    assert alpha_table[0][8] == ""
    assert alpha_table[0][9] == ""

    alpha_csv = accounting.csv_bytes(alpha_table).decode("utf-8-sig")
    alpha_records = list(
        csv.reader(StringIO(alpha_csv, newline=""), delimiter=";")
    )
    assert alpha_records[1][8] == ""
    assert alpha_records[1][9] == ""


def test_export_table_payable_is_unpaid_not_due(factory):
    with factory() as s:
        _add_day(s)
        _add_payout(s, "pay-planned", 5_000, "planned")
        _add_payout(s, "pay-approved", 7_000, "approved")
        _add_payout(s, "pay-paid", 10_000, "paid")
        s.commit()
        accruals = accounting.month_accruals(
            s, tenant_id="fonii", month="2026-11", project_id="partner"
        )

    row = accruals["rows"][0]
    assert row["effective_amount_cents"] != row["cash_accrued_cents"]
    assert row["due_cents"] == 8_000
    assert row["unpaid_cents"] == 20_000

    table = accounting.export_table(accruals)
    assert table[0][5] == Decimal(row["effective_amount_cents"]) / 100
    assert table[0][6] == Decimal(row["cash_accrued_cents"]) / 100
    assert table[0][5] == Decimal("1000.00")
    assert table[0][6] == Decimal("300.00")
    assert table[0][10] == Decimal("50.00")
    assert table[0][11] == Decimal("70.00")
    assert table[0][12] == Decimal("100.00")
    assert table[0][13] == Decimal(row["unpaid_cents"]) / 100
    assert table[0][13] == Decimal("200.00")
    assert table[0][13] != Decimal(row["due_cents"]) / 100


def test_export_safe_text_edge_cases():
    rows = [["@x", " =1+1", "-123", "'=1+1", "\t+2"]]

    blob = accounting.csv_bytes(rows)
    records = list(
        csv.reader(StringIO(blob.decode("utf-8-sig"), newline=""), delimiter=";")
    )

    assert records[1] == ["'@x", "' =1+1", "'-123", "''=1+1", "'\t+2"]
    assert accounting._safe_text("@x") == "'@x"
    assert accounting._safe_text(" =1+1") == "' =1+1"
    assert accounting._safe_text("-123") == "'-123"
    assert accounting._safe_text("'=1+1") == "''=1+1"
    assert accounting._safe_text("\x00=1+1") == "'\x00=1+1"
    assert accounting._safe_text("-100.00") == "'-100.00"
    assert accounting._safe_text(Decimal("-100.00")) == Decimal("-100.00")


def test_csv_bytes_quotes_semicolon_and_newline():
    name = "Иван; старший\n(тимлид)"
    rows = [
        [
            "2026-11",
            "Партнер",
            name,
            1,
            Decimal("2.00"),
            Decimal("10.00"),
            Decimal("300.00"),
            Decimal("0.5000"),
            "",
            "",
            Decimal("0.00"),
            Decimal("0.00"),
            Decimal("0.00"),
            Decimal("100.00"),
        ]
    ]

    text = accounting.csv_bytes(rows).decode("utf-8-sig")
    records = list(csv.reader(StringIO(text, newline=""), delimiter=";"))

    assert len(records) == 2
    assert len(records[1]) == len(EXPORT_HEADERS)
    assert records[1][2] == name
    assert f'"{name}"' in text


def test_csv_bytes_bom_semicolon_and_formula_guard():
    rows = [
        [
            "=1+1",
            "+проект",
            "-участник",
            1,
            Decimal("2.50"),
            Decimal("10.00"),
            Decimal("300.00"),
            Decimal("0.5000"),
            Decimal("0.2500"),
            Decimal("-0.1000"),
            Decimal("5.00"),
            Decimal("0.00"),
            Decimal("1.00"),
            Decimal("100.00"),
        ]
    ]

    blob = accounting.csv_bytes(rows)

    assert blob.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in blob
    text = blob.decode("utf-8-sig")
    records = list(csv.reader(StringIO(text, newline=""), delimiter=";"))
    assert records[0] == EXPORT_HEADERS
    assert len(records) == 2
    assert len(records[1]) == len(EXPORT_HEADERS)
    assert records[1][0] == "'=1+1"
    assert records[1][1] == "'+проект"
    assert records[1][2] == "'-участник"
    assert records[1][3] == "1"
    assert records[1][5] == "10.00"
    assert records[1][7] == "0.5000"


def test_xlsx_bytes_numeric_formula_guard_and_layout():
    from openpyxl import load_workbook

    rows = [
        [
            "=1+1",
            "+проект",
            "-участник",
            1,
            Decimal("2.50"),
            Decimal("10.00"),
            Decimal("300.00"),
            Decimal("0.5000"),
            "",
            Decimal("-0.1000"),
            Decimal("5.00"),
            Decimal("0.00"),
            Decimal("1.00"),
            Decimal("100.00"),
        ]
    ]

    blob = accounting.xlsx_bytes(rows)
    workbook = load_workbook(BytesIO(blob))
    sheet = workbook.active

    assert sheet.title == "Выплаты"
    assert sheet.freeze_panes == "A2"
    assert [cell.value for cell in sheet[1]] == EXPORT_HEADERS
    assert sheet["A1"].font.bold is True
    assert sheet["A2"].value == "'=1+1"
    assert sheet["B2"].value == "'+проект"
    assert sheet["C2"].value == "'-участник"
    assert sheet["D2"].value == 1
    assert isinstance(sheet["F2"].value, (int, float))
    assert sheet["F2"].value == 10.0
    assert sheet["F2"].number_format == "0.00"
    assert sheet["H2"].value == 0.5
    assert sheet["H2"].number_format == "0.0000"
    assert sheet["I2"].value in (None, "")
    assert sheet["J2"].value == -0.1
    assert sheet.column_dimensions["A"].width
    assert sheet.column_dimensions["B"].width


def test_csv_bytes_works_without_openpyxl():
    """Импорт accounting и CSV-путь не требуют extra openpyxl."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    script = """
import sys

class Blocker:
    def find_spec(self, name, path=None, target=None):
        if name == "openpyxl" or name.startswith("openpyxl."):
            raise ImportError("openpyxl blocked for test")
        return None

sys.meta_path.insert(0, Blocker())
from partner_server import accounting
blob = accounting.csv_bytes([["2026-11"]])
assert blob.startswith(b"\\xef\\xbb\\xbf")
print("ok")
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
