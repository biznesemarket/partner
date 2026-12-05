"""Read-модели месячных сводок проекта и вкладки «Время и флаги» (Фаза 3)."""
from __future__ import annotations

import pytest

from conftest import moscow_local
from partner_server import insights, models, service


def day_record(
    day_id: str,
    participant_id: str,
    date: str,
    *,
    paid_seconds: int,
    amount_cents: int,
    share: str,
    share_bp: str,
    project_id: str = "partner",
    rate_cents: int = 50_000,
    valuation_rub: int = 10_000_000,
    vmax_rub: int = 10_000_000,
    rate_version: int = 1,
    valuation_version: int = 1,
    policy_version: int = 1,
    sha256_input: str = "c" * 64,
    closed: int = 1,
    pending_share: str = "0",
    cap_unmet: str = "0",
) -> models.DayRecord:
    return models.DayRecord(
        day_id=day_id,
        participant_id=participant_id,
        project_id=project_id,
        date=date,
        tz="Europe/Moscow",
        paid_seconds=paid_seconds,
        amount_cents=amount_cents,
        cash_cents=0,
        equity_cents=amount_cents,
        rate_cents=rate_cents,
        valuation_rub=valuation_rub,
        share=share,
        share_bp=share_bp,
        vmax_rub=vmax_rub,
        pending_share=pending_share,
        cap_unmet=cap_unmet,
        rate_version=rate_version,
        valuation_version=valuation_version,
        policy_version=policy_version,
        sha256_input=sha256_input,
        closed=closed,
    )


def test_project_month_aggregates_closed_days_and_adjustments(factory):
    with factory() as s:
        s.add(models.Participant(participant_id="dev2", tenant_id="fonii", display_name="Второй"))
        s.add(day_record("partner|dev1|2026-11-12", "dev1", "2026-11-12",
                         paid_seconds=9 * 3600, amount_cents=450_000,
                         share="0.00045", share_bp="4.5000"))
        s.add(day_record("partner|dev2|2026-11-12", "dev2", "2026-11-12",
                         paid_seconds=4 * 3600, amount_cents=200_000,
                         share="0.0002", share_bp="2.0000"))
        s.add(models.Adjustment(adjustment_id="adj-1", day_id="partner|dev1|2026-11-12",
                                delta_cents=-50_000, delta_share="0",
                                reason="спор", approved_by="director",
                                created_at="2026-11-13T10:00:00+00:00"))
        s.add(day_record("partner|dev1|2026-10-12", "dev1", "2026-10-12",
                         paid_seconds=3600, amount_cents=50_000,
                         share="0.00005", share_bp="0.5000"))
        s.commit()
        project = s.get(models.Project, "partner")
        data = insights.project_month(s, project, "2026-11")
        assert data["totals"]["paid_hours"] == "13"
        assert data["totals"]["amount_cents"] == 650_000
        assert data["totals"]["adjustments_delta_cents"] == -50_000
        assert data["totals"]["effective_amount_rub"] == "6000"
        assert data["totals"]["share_pct"] == "0.0650"
        dev1 = next(row for row in data["participants"] if row["participant_id"] == "dev1")
        assert dev1["effective_amount_rub"] == "4000"
        assert dev1["share_pct"] == "0.0450"
        only = insights.project_month(s, project, "2026-11", participant_id="dev1")
        assert [row["participant_id"] for row in only["participants"]] == ["dev1"]
        assert only["equity"] is None
        empty = insights.project_month(s, project, "2026-09")
        assert empty["totals"]["paid_seconds"] == 0
        assert empty["participants"] == []


def test_project_month_guards_bad_pending_and_cap(factory):
    with factory() as s:
        s.add(day_record(
            "partner|dev1|2026-11-12", "dev1", "2026-11-12",
            paid_seconds=3600, amount_cents=50_000,
            share="0.00005", share_bp="0.5000",
            pending_share="not-a-decimal", cap_unmet="?",
        ))
        s.commit()
        project = s.get(models.Project, "partner")
        # Без фильтра участника вызывается project_equity (service.py), который
        # не входит в эту правку; проверяем именно guard в insights.py.
        data = insights.project_month(
            s, project, "2026-11", participant_id="dev1"
        )
    row = data["participants"][0]
    assert row["pending_share"] == "0"
    assert row["cap_unmet"] == "0"
    assert data["totals"]["pending_share"] == "0"
    assert data["totals"]["cap_unmet"] == "0"


def test_project_time_lists_days_flags_and_disputes(factory):
    day_id = "partner|dev1|2026-11-12"
    with factory() as s:
        s.add(day_record(day_id, "dev1", "2026-11-12",
                         paid_seconds=4 * 3600, amount_cents=200_000,
                         share="0.0002", share_bp="2.0000"))
        s.add(models.Adjustment(adjustment_id="adj-2", day_id=day_id,
                                delta_cents=-50_000, delta_share="0",
                                reason="спор", approved_by="director",
                                created_at="2026-11-13T10:00:00+00:00"))
        s.add(models.Flag(day_id=day_id, code="no_output", detail="4 ч без результата"))
        s.add(models.Dispute(
            dispute_id="dsp-1", day_id=day_id, participant_id="dev1",
            project_id="partner", status="open", opened_by="dev1",
            opened_at="2026-11-13T10:00:00+00:00",
            window_deadline="2026-11-16T10:00:00+00:00",
            interval_refs=[], reason="проверка месяца",
        ))
        s.commit()
        project = s.get(models.Project, "partner")
        data = insights.project_time(s, project, "2026-11")
        assert data["days"][0]["effective_amount_rub"] == "1500"
        assert data["days"][0]["flags"] == [{"code": "no_output", "detail": "4 ч без результата"}]
        assert data["flags"][0]["effective_amount_rub"] == "1500"
        assert data["disputes"][0]["status"] == "open"


def test_resolve_month_defaults_to_project_timezone_and_rejects_bad_month(factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
    assert len(insights.resolve_month(None, project)) == 7
    with pytest.raises(service.DomainError) as err:
        insights.resolve_month("2026-13", project)
    assert err.value.code == "bad_month"


def member(member_id: str, project_id: str, participant_id: str = "dev1"):
    return models.ProjectMember(
        member_id=member_id,
        project_id=project_id,
        participant_id=participant_id,
        role="developer",
        created_at="2026-10-01T00:00:00+00:00",
    )


def hb(event: str, cls: str, start_h: int, end_h: int, seq: int) -> dict:
    """Heartbeat по локальному времени MSK на 2026-11-12."""
    return {
        "event_id": event,
        "session_id": "s1",
        "seq": seq,
        "cls": cls,
        "start_utc": moscow_local(start_h),
        "end_utc": moscow_local(end_h),
        "received_at_utc": moscow_local(end_h),
    }


def test_participant_contributions_only_member_projects_and_totals(factory):
    with factory() as s:
        s.add(models.Project(
            project_id="p2", tenant_id="fonii", name="Сервис",
            timezone="Europe/Moscow",
        ))
        s.add(models.Project(
            project_id="p3", tenant_id="fonii", name="Третий",
            timezone="Europe/Moscow",
        ))
        s.add(member("pm-dev1-partner", "partner"))
        s.add(member("pm-dev1-p2", "p2"))
        s.add(day_record(
            "partner|dev1|2026-11-12", "dev1", "2026-11-12",
            paid_seconds=9 * 3600, amount_cents=450_000,
            share="0.00045", share_bp="4.5000",
        ))
        s.add(day_record(
            "p2|dev1|2026-11-12", "dev1", "2026-11-12",
            paid_seconds=4 * 3600, amount_cents=200_000,
            share="0.0002", share_bp="2.0000", project_id="p2",
        ))
        s.add(day_record(
            "p3|dev1|2026-11-12", "dev1", "2026-11-12",
            paid_seconds=3600, amount_cents=50_000,
            share="0.00005", share_bp="0.5000", project_id="p3",
        ))
        s.add(models.Adjustment(
            adjustment_id="adj-nov", day_id="partner|dev1|2026-11-12",
            delta_cents=-50_000, delta_share="0",
            reason="спор", approved_by="director",
            created_at="2026-11-13T10:00:00+00:00",
        ))
        s.commit()
        data = insights.participant_contributions(s, "fonii", "dev1", "2026-11")
    assert [row["project_id"] for row in data["projects"]] == ["partner", "p2"]
    assert data["totals"]["projects_count"] == 2
    assert data["totals"]["paid_hours"] == "13"
    assert data["totals"]["effective_amount_rub"] == "6000"


def test_participant_days_filters_project_and_month(factory):
    with factory() as s:
        s.add(models.Project(
            project_id="p2", tenant_id="fonii", name="Второй",
            timezone="Europe/Moscow",
        ))
        s.add(member("pm-dev1-partner", "partner"))
        s.add(member("pm-dev1-p2", "p2"))
        s.add(day_record(
            "p2|dev1|2026-11-12", "dev1", "2026-11-12",
            paid_seconds=4 * 3600, amount_cents=200_000,
            share="0.0002", share_bp="2.0000", project_id="p2",
        ))
        s.commit()
        data = insights.participant_days(
            s, "fonii", "dev1", "2026-11", project_id="p2"
        )
        october = insights.participant_days(s, "fonii", "dev1", "2026-10")
    assert len(data["days"]) == 1
    assert data["days"][0]["project_name"] == "Второй"
    assert october["days"] == []


def test_day_view_closed_s01_has_digest_and_pieces(client, factory):
    for event, cls, start_h, end_h, seq in (
        ("e1", "active_human", 10, 14, 0),
        ("e2", "supervised_agent", 14, 16, 1),
        ("e3", "autonomous_agent", 16, 19, 2),
        ("e4", "idle", 19, 20, 3),
    ):
        response = client.post("/v1/heartbeats", json=hb(event, cls, start_h, end_h, seq))
        assert response.status_code == 200
    closed = client.post(
        "/v1/days/2026-11-12/close", params={"participant_id": "dev1"}
    )
    assert closed.status_code == 200
    with factory() as s:
        project = s.get(models.Project, "partner")
        data = insights.day_view(s, project, "dev1", "2026-11-12")
    assert data["day"]["paid_hours"] == "9"
    assert data["day"]["share_pct"] == "0.0450"
    assert data["breakdown"]["active_human"] == "4"
    assert data["breakdown"]["supervised_agent"] == "2"
    assert data["breakdown"]["autonomous_agent"] == "3"
    assert "9" in data["digest"]["text"]
    assert data["error"] is None


def test_day_view_preview_for_unclosed_day(client, factory):
    response = client.post("/v1/heartbeats", json=hb("p1", "active_human", 10, 14, 0))
    assert response.status_code == 200
    with factory() as s:
        project = s.get(models.Project, "partner")
        data = insights.day_view(s, project, "dev1", "2026-11-12")
    assert data["day"]["closed"] is False
    assert data["digest"] is None
    assert data["breakdown"]["active_human"] == "4"
    assert data["pieces"][0]["start_hm"] == "10:00"
