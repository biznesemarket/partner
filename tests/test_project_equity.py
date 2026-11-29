"""Интеграционные сценарии ADR-0027 на уровне API/БД.

Проверяются: рост и падение оценки с рублёвым порогом, лимит 100%,
pending, cap_unmet, индивидуальная ставка и версии оценки.
"""
from __future__ import annotations

from decimal import Decimal

from conftest import moscow_local
from partner_server import models, service

DATE = "2026-11-12"


def _hb(event: str, cls: str, start_h: int, end_h: int, seq: int, session="s1") -> dict:
    return {
        "event_id": event,
        "session_id": session,
        "seq": seq,
        "cls": cls,
        "start_utc": moscow_local(start_h),
        "end_utc": moscow_local(end_h),
        "received_at_utc": moscow_local(end_h),
    }


def _add_valuation(factory, effective_from: str, value_rub: int) -> None:
    with factory() as s:
        s.add(
            models.ProjectValuation(
                project_id="partner",
                effective_from=effective_from,
                value_rub=value_rub,
                reason="тестовая переоценка",
                approved_by="директор",
                adr_ref="ADR-0027",
                created_at="2026-11-01T00:00:00+00:00",
            )
        )
        s.commit()


def _add_closed_day(
    factory, day_id: str, participant_id: str, share: str, vmax_rub: int,
    valuation_rub: int = 10_000_000,
) -> None:
    with factory() as s:
        s.add(
            models.DayRecord(
                day_id=day_id,
                participant_id=participant_id,
                project_id="partner",
                date=DATE,
                tz="Europe/Moscow",
                paid_seconds=3600,
                amount_cents=50_000,
                cash_cents=0,
                equity_cents=50_000,
                share=share,
                share_bp=str((Decimal(share) * 10000).quantize(Decimal("0.0001"))),
                rate_cents=50_000,
                valuation_rub=valuation_rub,
                vmax_rub=vmax_rub,
                pending_share="0",
                cap_unmet="0",
                rate_version=1,
                valuation_version=1,
                policy_version=1,
                sha256_input="c" * 64,
                closed=1,
            )
        )
        s.commit()


def test_p01_p04_revaluation_and_floor_via_api(client, factory):
    """P-01…P-04: 0,5% при 10 млн; 100 млн — рубли растут; 50 млн — порог 1,0%."""
    _add_closed_day(factory, "partner|dev1|2026-11-12", "dev1", "0.005", 10_000_000)

    p1 = client.get("/v1/equity/partner", params={"as_of": DATE}).json()
    assert p1["valuation_rub"] == 10_000_000
    assert p1["developer_share"] == "0.005"
    assert p1["participants"][0]["current_rub"] == "50000.00"

    _add_valuation(factory, "2026-11-13", 100_000_000)
    p2 = client.get("/v1/equity/partner", params={"as_of": "2026-11-13"}).json()
    assert p2["developer_share"] == "0.005"
    assert p2["participants"][0]["current_rub"] == "500000.00"

    _add_valuation(factory, "2026-11-14", 50_000_000)
    p3 = client.get("/v1/equity/partner", params={"as_of": "2026-11-14"}).json()
    assert p3["developer_share"] == "0.01"
    assert p3["participants"][0]["current_rub"] == "500000.00"

    _add_valuation(factory, "2026-11-15", 100_000_000)
    p4 = client.get("/v1/equity/partner", params={"as_of": "2026-11-15"}).json()
    assert p4["developer_share"] == "0.005"
    assert p4["participants"][0]["current_rub"] == "500000.00"
    assert p4["founder_share"] == "0.995"


def test_p05_floor_cap_unmet(client, factory):
    """P-05: база 99%, порог требует 198% → доступно 1%, cap_unmet 98%."""
    _add_closed_day(factory, "partner|dev1|2026-11-12", "dev1", "0.99", 100_000_000)
    _add_valuation(factory, "2026-11-13", 50_000_000)

    view = client.get("/v1/equity/partner", params={"as_of": "2026-11-13"}).json()
    assert view["base_share"] == "0.99"
    assert view["developer_share"] == "1"
    assert view["founder_share"] == "0"
    assert view["cap_unmet"] == "0.98"
    assert view["participants"][0]["cap_unmet"] == "0.98"


def test_p06_pending_at_full_cap(client, factory):
    """P-06: база 100%, новый день → share=0/pending, время учтено."""
    _add_closed_day(factory, "partner|dev1|2026-11-11", "dev1", "1", 10_000_000)
    with factory() as s:
        s.add(models.Participant(participant_id="dev2", tenant_id="fonii", display_name="Второй"))
        s.add(
            models.Session(
                session_id="s2", participant_id="dev2", project_id="partner",
                task_ref="T-2", branch="dev/dev2/T-2", started_at_utc=moscow_local(0),
            )
        )
        s.commit()

    client.post("/v1/heartbeats", json=_hb("p6", "active_human", 10, 14, 0, session="s2"))
    closed = client.post(
        f"/v1/days/{DATE}/close", params={"participant_id": "dev2"}
    ).json()
    assert closed["paid_hours"] == "4"
    assert closed["amount_cents"] == 200_000
    assert closed["share"] == "0E-18" or Decimal(closed["share"]) == 0
    assert Decimal(closed["pending_share"]) > 0
    assert "cap_pending" in closed["flags"]

    notes = client.get("/v1/notifications").json()["notifications"]
    assert any(n["kind"] == "cap_pending" for n in notes)


def test_individual_rate_overrides_project(client, factory):
    """Индивидуальная ставка 600 ₽/ч применяется к дню участника."""
    with factory() as s:
        s.add(
            models.ParticipantRate(
                project_id="partner", participant_id="dev1",
                effective_from=DATE, value_cents=60_000,
                reason="индивидуальная ставка", approved_by="директор",
                created_at="2026-11-01T00:00:00+00:00",
            )
        )
        s.commit()
    client.post("/v1/heartbeats", json=_hb("ir", "active_human", 10, 12, 0))
    day = client.get(f"/v1/days/{DATE}", params={"participant_id": "dev1"}).json()
    assert day["rate_cents"] == 60_000
    assert day["amount_cents"] == 120_000


def test_valuation_endpoint_rejects_backdate_and_is_idempotent(client):
    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).date().isoformat()
    backdated = client.post(
        "/v1/project-valuations",
        json={
            "project_id": "partner", "effective_from": "2026-11-01",
            "value_rub": 20_000_000, "reason": "старая оценка",
            "approved_by": "директор", "adr_ref": "ADR-0027",
        },
    )
    assert backdated.status_code == 422
    assert backdated.json()["detail"]["code"] == "version_backdated"

    payload = {
        "project_id": "partner", "effective_from": today,
        "value_rub": 20_000_000, "reason": "новая оценка",
        "approved_by": "директор", "adr_ref": "ADR-0027",
    }
    first = client.post("/v1/project-valuations", json=payload)
    assert first.status_code == 201 and first.json()["status"] == "created"
    second = client.post("/v1/project-valuations", json=payload)
    assert second.status_code == 201 and second.json()["status"] == "duplicate"


def test_project_rate_and_participant_rate_endpoints(client, factory):
    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).date().isoformat()
    project_rate = client.post(
        "/v1/project-rates",
        json={
            "project_id": "partner", "effective_from": today,
            "value_cents": 55_000, "reason": "новая ставка проекта",
            "approved_by": "директор",
        },
    )
    assert project_rate.status_code == 201

    participant_rate = client.post(
        "/v1/participant-rates",
        json={
            "project_id": "partner", "participant_id": "dev1",
            "effective_from": today, "value_cents": 70_000,
            "reason": "индивидуальная ставка", "approved_by": "директор",
        },
    )
    assert participant_rate.status_code == 201
    assert participant_rate.json()["value_cents"] == 70_000

    with factory() as s:
        rate, _ = service.project_rate_for(s, "partner", "dev1", today)
    assert rate == 70_000
