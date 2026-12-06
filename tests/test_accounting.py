import pytest
from sqlalchemy.exc import IntegrityError

from partner_server import accounting, models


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
