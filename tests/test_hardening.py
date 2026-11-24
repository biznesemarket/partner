"""Аудит 2026-11-22: регрессии исправлений P1/P2.

Каждый тест падает на коде до исправления и закрепляет контракт:
- деньги округляются один раз на последнем шаге (calculator-spec §2);
- некорректные даты/политика — 4xx, не 500;
- один heartbeat не может заставить сервер перебирать годы;
- tenant-токен без tenant_id не открывает произвольный tenant;
- факты репозитория импортирует только директор;
- CLI/agent-kit не теряют project_id в мультипроектном tenant;
- поврежденный state агента не блокирует работу;
- close_catch_up закрывает все дни длинного интервала и не создает пустые;
- спор дня не ссылается на интервалы другого дня.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from partner_agent_kit.client import PartnerClient
from partner_agent_kit.config import AgentConfig
from partner_agent_kit.session import AgentSession
from partner_cli import calc
from partner_server import dayclose, models, notify, service
from partner_server.config import settings

H = 3600
DATE = "2026-11-12"


# ---------- калькулятор: округление на последнем шаге ----------


def test_empty_task_ref_is_not_paid(client):
    client.post(
        "/v1/sessions",
        json={
            "session_id": "s-empty-task",
            "participant_id": "dev1",
            "project_id": "partner",
            "task_ref": "",
            "branch": "",
            "started_at_utc": "2026-11-12T00:00:00+00:00",
        },
    )
    client.post(
        "/v1/heartbeats",
        json={
            "event_id": "ev-empty-task",
            "session_id": "s-empty-task",
            "seq": 0,
            "cls": "active_human",
            "start_utc": "2026-11-12T07:00:00+00:00",
            "end_utc": "2026-11-12T11:00:00+00:00",
            "received_at_utc": "2026-11-12T11:00:01+00:00",
        },
    )
    day = client.get("/v1/days/2026-11-12", params={"participant_id": "dev1"}).json()
    assert day["amount_cents"] == 0
    assert "no_task_link" in day["flags"]


def test_paid_seconds_property_does_not_truncate():
    result = calc.calc_day([calc.Interval(0, 7, calc.CLASS_ACTIVE)], calc.Policy())
    assert result.paid_hours == Decimal(7) / calc.H
    assert result.paid_seconds == 7


def test_fragmented_day_rounds_money_and_seconds_once():
    """120 фрагментов по 30 с не должны давать 50040 копеек вместо 50000.

    Старый код округлял каждый фрагмент (416.67 → 417 коп.) и суммировал
    округления; paid_hours получался 0.999…, а int(paid_hours*3600) — 3599.
    """
    intervals = []
    for i in range(120):
        intervals.append(calc.Interval(i * 60, i * 60 + 30, calc.CLASS_ACTIVE))
        intervals.append(calc.Interval(i * 60 + 30, i * 60 + 60, calc.CLASS_IDLE))

    result = calc.calc_day(intervals, calc.Policy())

    assert result.paid_hours == Decimal("1")
    assert int(result.paid_hours * calc.H) == 3600
    assert result.amount_cents == 50_000


def test_rate_slots_must_cover_day_from_zero():
    with pytest.raises(calc.CalcError) as err:
        calc.calc_day(
            [calc.Interval(0, 3600, calc.CLASS_ACTIVE)],
            calc.Policy(),
            rate_slots=[(3600, 500)],
        )
    assert err.value.code == "bad_rate_slots"


def test_rate_split_rounds_total_not_each_slot():
    """30 с, разрезанные сменой ставки на два слота, дают 417 коп., не 416."""
    result = calc.calc_day(
        [calc.Interval(0, 30, calc.CLASS_ACTIVE)],
        calc.Policy(),
        rate_slots=[(0, 500), (15, 500)],
    )
    assert result.amount_cents == 417


# ---------- входные данные: 4xx вместо 500 ----------


def test_malformed_datetime_is_domain_error(client):
    bad_session = client.post(
        "/v1/sessions",
        json={
            "session_id": "s-bad-date",
            "participant_id": "dev1",
            "project_id": "partner",
            "started_at_utc": "not-a-date",
        },
    )
    assert bad_session.status_code == 422
    assert bad_session.json()["detail"]["code"] == "bad_datetime"

    bad_heartbeat = client.post(
        "/v1/heartbeats",
        json={
            "event_id": "ev-bad-date",
            "session_id": "s1",
            "seq": 0,
            "cls": "active_human",
            "start_utc": "2026-13-99T00:00:00+00:00",
            "end_utc": "2026-13-99T01:00:00+00:00",
        },
    )
    assert bad_heartbeat.status_code == 422
    assert bad_heartbeat.json()["detail"]["code"] == "bad_datetime"


def test_malformed_day_and_month_are_domain_errors(client):
    bad_day = client.get("/v1/days/2026-13-99", params={"participant_id": "dev1"})
    assert bad_day.status_code == 422
    assert bad_day.json()["detail"]["code"] == "bad_date"

    short_day = client.get("/v1/days/2026-1-1", params={"participant_id": "dev1"})
    assert short_day.status_code == 422
    assert short_day.json()["detail"]["code"] == "bad_date"

    bad_month = client.get(
        "/v1/digest/month/2026-13", params={"participant_id": "dev1"}
    )
    assert bad_month.status_code == 422
    assert bad_month.json()["detail"]["code"] == "bad_month"


def test_close_future_or_current_day_rejected(client):
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
    response = client.post(
        f"/v1/days/{today}/close", params={"participant_id": "dev1"}
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "day_not_finished"


def test_overlong_interval_rejected(client):
    response = client.post(
        "/v1/heartbeats",
        json={
            "event_id": "ev-too-long",
            "session_id": "s1",
            "seq": 0,
            "cls": "active_human",
            "start_utc": "2026-11-01T00:00:00+00:00",
            "end_utc": "2026-11-20T00:00:00+00:00",
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "interval_too_long"


def test_broken_policy_is_422_not_500(client, factory):
    with factory() as sess:
        policy = sess.get(models.Policy, "p1")
        policy.params_json = {**policy.params_json, "rate_rub_per_hour": "not-a-number"}
        sess.commit()

    response = client.get("/v1/days/2026-11-12", params={"participant_id": "dev1"})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "bad_policy"


def test_server_receive_time_is_authoritative_by_default(client, factory):
    """Клиентский received_at_utc не должен обходить late_rejected (T-4/T-9)."""
    old_trust = settings.trust_client_received_at
    object.__setattr__(settings, "trust_client_received_at", False)
    end = datetime.now(timezone.utc) - timedelta(days=10)
    before = datetime.now(timezone.utc) - timedelta(seconds=2)
    try:
        response = client.post(
            "/v1/heartbeats",
            json={
                "event_id": "ev-trust",
                "session_id": "s1",
                "seq": 0,
                "cls": "active_human",
                "start_utc": (end - timedelta(hours=1)).isoformat(timespec="seconds"),
                "end_utc": end.isoformat(timespec="seconds"),
                # подделка: «событие получено сразу после конца»
                "received_at_utc": (end + timedelta(seconds=1)).isoformat(
                    timespec="seconds"
                ),
            },
        )
        assert response.status_code == 200
        with factory() as sess:
            stored = service.parse_utc(sess.get(models.Heartbeat, "ev-trust").received_at)
        assert stored >= before, "сервер принял клиентское время приема"
    finally:
        object.__setattr__(settings, "trust_client_received_at", old_trust)


# ---------- tenant / RBAC ----------


def test_tenant_token_without_tenant_id_fails_closed(client):
    old_tokens = settings.tenant_tokens_json
    old_api = settings.api_token
    object.__setattr__(
        settings, "tenant_tokens_json", json.dumps({"tok-x": {"role": "director"}})
    )
    object.__setattr__(settings, "api_token", "")
    try:
        response = client.get(
            "/v1/status/dev1", headers={"Authorization": "Bearer tok-x"}
        )
        assert response.status_code == 500
        assert response.json()["detail"]["code"] == "tenant_tokens_invalid"
    finally:
        object.__setattr__(settings, "tenant_tokens_json", old_tokens)
        object.__setattr__(settings, "api_token", old_api)


def test_license_with_empty_secret_is_invalid():
    from partner_server import licensing

    old_key = settings.license_key
    old_secret = settings.license_secret
    object.__setattr__(
        settings, "license_key",
        "PARTNER.fonii.pro.2027-01-01." + "0" * 64,
    )
    object.__setattr__(settings, "license_secret", "")
    try:
        state = licensing.current_state(settings)
        assert state.state == "invalid"
        assert "SECRET" in state.detail
    finally:
        object.__setattr__(settings, "license_key", old_key)
        object.__setattr__(settings, "license_secret", old_secret)


def test_connector_import_requires_director(client):
    old_tokens = settings.tenant_tokens_json
    old_api = settings.api_token
    object.__setattr__(
        settings,
        "tenant_tokens_json",
        json.dumps(
            {
                "tok-dev": {
                    "tenant_id": "fonii",
                    "role": "participant",
                    "participant_id": "dev1",
                },
                "tok-dir": {"tenant_id": "fonii", "role": "director"},
            }
        ),
    )
    object.__setattr__(settings, "api_token", "")
    payload = {
        "project_id": "partner",
        "repo": "acme/partner",
        "delivery_id": "audit-import-1",
        "items": [
            {
                "kind": "branch",
                "ref": "dev/dev1/fake",
                "branch": "dev/dev1/fake",
                "task_ref": "fake",
            }
        ],
    }
    try:
        denied = client.post(
            "/v1/connectors/github/import",
            json=payload,
            headers={"Authorization": "Bearer tok-dev"},
        )
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "role_denied"

        allowed = client.post(
            "/v1/connectors/github/import",
            json=payload,
            headers={"Authorization": "Bearer tok-dir"},
        )
        assert allowed.status_code == 200, allowed.text
        assert allowed.json()["status"] == "accepted"
    finally:
        object.__setattr__(settings, "tenant_tokens_json", old_tokens)
        object.__setattr__(settings, "api_token", old_api)


def test_security_headers_present(client):
    response = client.get("/v1/healthz")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"


def test_metrics_open_in_demo_without_tokens(client):
    old_api = settings.api_token
    old_metrics = settings.metrics_token
    old_tenants = settings.tenant_tokens_json
    object.__setattr__(settings, "api_token", "")
    object.__setattr__(settings, "metrics_token", "")
    object.__setattr__(settings, "tenant_tokens_json", "")
    try:
        assert client.get("/v1/metrics").status_code == 200
    finally:
        object.__setattr__(settings, "api_token", old_api)
        object.__setattr__(settings, "metrics_token", old_metrics)
        object.__setattr__(settings, "tenant_tokens_json", old_tenants)


def test_metrics_requires_token_when_auth_configured(client):
    old_api = settings.api_token
    old_metrics = settings.metrics_token
    old_tenants = settings.tenant_tokens_json
    object.__setattr__(settings, "api_token", "api-secret")
    object.__setattr__(settings, "metrics_token", "metrics-secret")
    object.__setattr__(settings, "tenant_tokens_json", "")
    try:
        denied = client.get("/v1/metrics")
        assert denied.status_code == 401
        assert denied.json()["detail"]["code"] == "metrics_auth_required"

        wrong = client.get(
            "/v1/metrics", headers={"Authorization": "Bearer wrong"}
        )
        assert wrong.status_code == 401

        allowed = client.get(
            "/v1/metrics", headers={"Authorization": "Bearer metrics-secret"}
        )
        assert allowed.status_code == 200
        assert allowed.headers["content-type"].startswith("text/plain")
    finally:
        object.__setattr__(settings, "api_token", old_api)
        object.__setattr__(settings, "metrics_token", old_metrics)
        object.__setattr__(settings, "tenant_tokens_json", old_tenants)


def test_metrics_fail_closed_with_tenant_tokens_only(client):
    old_api = settings.api_token
    old_metrics = settings.metrics_token
    old_tenants = settings.tenant_tokens_json
    object.__setattr__(settings, "api_token", "")
    object.__setattr__(settings, "metrics_token", "")
    object.__setattr__(
        settings,
        "tenant_tokens_json",
        json.dumps({"tok-dev": {"tenant_id": "fonii", "role": "participant"}}),
    )
    try:
        denied = client.get(
            "/v1/metrics", headers={"Authorization": "Bearer tok-dev"}
        )
        assert denied.status_code == 503
        assert denied.json()["detail"]["code"] == "metrics_token_missing"
    finally:
        object.__setattr__(settings, "api_token", old_api)
        object.__setattr__(settings, "metrics_token", old_metrics)
        object.__setattr__(settings, "tenant_tokens_json", old_tenants)


def test_device_must_belong_to_session_participant(client, factory):
    from partner_cli.signing import sign_heartbeat

    secret = "a" * 64
    with factory() as sess:
        sess.add(
            models.Device(
                device_id="dev-other",
                participant_id="dev2",
                label="чужое",
                secret=secret,
                status="active",
                created_at="2026-11-01T00:00:00+00:00",
            )
        )
        sess.commit()

    event = {
        "event_id": "ev-foreign-device",
        "session_id": "s1",  # сессия dev1
        "seq": 0,
        "cls": "active_human",
        "start_utc": "2026-11-12T07:00:00+00:00",
        "end_utc": "2026-11-12T07:00:30+00:00",
    }
    response = client.post(
        "/v1/heartbeats",
        json=event,
        headers={
            "X-Partner-Device": "dev-other",
            "X-Partner-Sign": sign_heartbeat(
                secret, event["event_id"], event["session_id"], event["seq"],
                event["start_utc"], event["end_utc"],
            ),
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "device_participant_mismatch"


def test_heartbeat_signals_size_limited(client):
    response = client.post(
        "/v1/heartbeats",
        json={
            "event_id": "ev-big-signals",
            "session_id": "s1",
            "seq": 0,
            "cls": "active_human",
            "start_utc": "2026-11-12T07:00:00+00:00",
            "end_utc": "2026-11-12T07:00:30+00:00",
            "signals": {"blob": "x" * 9000},
        },
    )
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "signals_too_large"


def test_webhook_body_size_limited(client):
    from partner_server.connector_routes import MAX_WEBHOOK_BYTES

    response = client.post(
        "/v1/connectors/github/webhook",
        content=b"{" + b" " * (MAX_WEBHOOK_BYTES + 10) + b"}",
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "payload_too_large"


# ---------- мультипроектность ----------


def test_partner_client_sends_project_id(tmp_path):
    calls: list[str] = []

    def transport(method, url, body, headers, timeout):
        calls.append(url)
        return 200, {}

    client = PartnerClient(
        "http://testserver", project_id="partner2", transport=transport
    )
    client.get_day(DATE, "dev1")
    client.get_status("dev1", "2026-11")

    assert "project_id=partner2" in calls[0]
    assert "project_id=partner2" in calls[1]


def test_cli_passes_project_to_server(monkeypatch, tmp_path):
    from partner_cli import cli as cli_mod

    calls: list[tuple[str, str | None]] = []

    def fake(method, path, body=None, server_url=None, project_id=None):
        calls.append((path, project_id))
        if path.startswith("/digest/"):
            return {"text": "ok"}
        if path.startswith("/snapshots/"):
            return {"status": "duplicate", "snapshot_id": "s", "sha256": "a" * 64}
        if path.startswith("/days/"):
            return {"dispute_id": "dsp-1", "window_deadline": "2026-11-15T00:00:00+00:00"}
        if path.startswith("/legal/export"):
            return {
                "policy": {
                    "policy_id": "p", "policy_version": 1,
                    "sha256": "a" * 64, "params": {},
                },
                "snapshots": [],
                "gates": [],
                "legal_enabled": False,
                "questions_to_lawyer": [],
                "templates": {},
                "manifest": {"bundle_sha256": "b" * 64},
            }
        raise AssertionError(path)

    monkeypatch.setattr(cli_mod, "_server_request", fake)
    runner = CliRunner()

    commands = [
        ["digest", "day", DATE, "--participant", "dev1", "--project", "partner2"],
        ["snapshot-close", "2026-11", "--by", "director", "--project", "partner2"],
        ["dispute", DATE, "--reason", "test", "--by", "dev1", "--project", "partner2"],
        [
            "export-legal", "--to", str(tmp_path / "lawyer"),
            "--by", "director", "--project", "partner2",
        ],
    ]
    for command in commands:
        result = runner.invoke(cli_mod.app, command)
        assert result.exit_code == 0, (command, result.output)

    assert len(calls) == 4
    assert all(project_id == "partner2" for _path, project_id in calls)


# ---------- agent-kit ----------


def test_corrupted_agent_state_does_not_block_restart(tmp_path):
    buffer_path = tmp_path / "agent-buffer.jsonl"
    state_path = Path(str(buffer_path) + ".state")
    state_path.write_text(
        json.dumps(
            {
                "session_id": "ses-broken",
                "seq": 3,
                "started_at_utc": "not-a-date",
                "last_end_utc": "also-bad",
            }
        ),
        encoding="utf-8",
    )
    cfg = AgentConfig(
        server_url="http://testserver",
        participant_id="dev1",
        project_id="partner",
        buffer_path=str(buffer_path),
    )

    session = AgentSession(cfg)

    assert session.session_id is None
    assert session.seq == 0
    assert Path(str(state_path) + ".corrupt").exists()


# ---------- dayclose ----------


def _hb(sess, event_id: str, start: datetime, end: datetime, seq: int = 0):
    return service.ingest_heartbeat(
        sess,
        event_id=event_id,
        session_id="s1",
        seq=seq,
        cls="active_human",
        start_utc=start.isoformat(timespec="seconds"),
        end_utc=end.isoformat(timespec="seconds"),
        received_at=end + timedelta(seconds=1),
    )


def test_heartbeat_stores_normalized_received_at_utc(factory):
    """received_at с поясом источника + канонический UTC для индекса/метрик."""
    msk = timezone(timedelta(hours=3))
    received = datetime(2026, 11, 12, 10, 0, tzinfo=msk)
    with factory() as sess:
        service.ingest_heartbeat(
            sess,
            event_id="ev-received-utc",
            session_id="s1",
            seq=1,
            cls="active_human",
            start_utc="2026-11-12T06:00:00+00:00",
            end_utc="2026-11-12T07:00:00+00:00",
            received_at=received,
        )
        hb = sess.get(models.Heartbeat, "ev-received-utc")
        assert hb.received_at == "2026-11-12T10:00:00+03:00"
        assert hb.received_at_utc == "2026-11-12T07:00:00+00:00"


def test_close_catch_up_closes_every_day_of_long_interval(factory):
    # 23:00 MSK 12-го → 01:00 MSK 14-го: заняты дни 12, 13 и 14.
    start = datetime(2026, 11, 12, 20, 0, tzinfo=timezone.utc)
    end = datetime(2026, 11, 13, 22, 0, tzinfo=timezone.utc)
    with factory() as sess:
        _hb(sess, "ev-long", start, end)
        sess.commit()

    with factory() as sess:
        project = sess.get(models.Project, "partner")
        closed = dayclose.close_catch_up(sess, project, "2026-11-15")

    assert set(closed) == {
        "partner|dev1|2026-11-12",
        "partner|dev1|2026-11-13",
        "partner|dev1|2026-11-14",
    }
    with factory() as sess:
        assert sess.get(models.DayRecord, "partner|dev1|2026-11-13").amount_cents == 600_000


def test_close_catch_up_does_not_close_empty_next_day(factory):
    # Интервал заканчивается ровно в локальную полночь: день 13-го занят
    # нулевое время и не должен появляться как пустой закрытый день.
    start = datetime(2026, 11, 12, 19, 0, tzinfo=timezone.utc)  # 22:00 MSK
    end = datetime(2026, 11, 12, 21, 0, tzinfo=timezone.utc)    # 24:00 MSK
    with factory() as sess:
        _hb(sess, "ev-until-midnight", start, end)
        sess.commit()

    with factory() as sess:
        project = sess.get(models.Project, "partner")
        closed = dayclose.close_catch_up(sess, project, "2026-11-14")

    assert closed == ["partner|dev1|2026-11-12"]
    with factory() as sess:
        assert sess.get(models.DayRecord, "partner|dev1|2026-11-13") is None


def test_close_day_queues_digest_without_sync_delivery(factory):
    """Закрытие дня не вызывает SMTP/webhook: уведомление ждет retry_pending."""
    with factory() as sess:
        _hb(
            sess,
            "ev-digest-queue",
            datetime(2026, 11, 12, 7, 0, tzinfo=timezone.utc),
            datetime(2026, 11, 12, 8, 0, tzinfo=timezone.utc),
        )
        sess.commit()

    with factory() as sess:
        project = sess.get(models.Project, "partner")
        result = service.close_day(sess, project, "dev1", DATE)
        assert result["closed"] is True
        rows = sess.query(models.Notification).filter_by(kind="day_digest").all()
        assert rows, "дайджест дня должен быть поставлен в очередь"
        assert all(n.status == "pending" for n in rows)
        assert all((n.attempts or 0) == 0 for n in rows)


# ---------- споры ----------


# ---------- доставка дайджестов ----------


def test_monthly_digest_is_queued_once(factory):
    with factory() as sess:
        sess.add(
            models.DayRecord(
                day_id="partner|dev1|2026-11-12",
                participant_id="dev1",
                project_id="partner",
                date=DATE,
                tz="Europe/Moscow",
                paid_seconds=4 * H,
                amount_cents=200_000,
                cash_cents=0,
                equity_cents=200_000,
                share_bp="2.0000",
                rate_version=1,
                valuation_version=1,
                policy_version=1,
                sha256_input="a" * 64,
                closed=1,
            )
        )
        sess.commit()
        project = sess.get(models.Project, "partner")

        first = notify.dispatch_monthly(sess, project, "2026-11")
        second = notify.dispatch_monthly(sess, project, "2026-11")

        assert len(first) == 1
        assert second == []
        count = sess.query(models.Notification).filter_by(
            kind="month_digest", project_id="partner"
        ).count()
        assert count == 1


def test_retry_pending_is_scoped_to_project(factory):
    with factory() as sess:
        n1 = notify.queue(
            sess, kind="day_digest", recipient="dev1", payload={},
            tenant_id="fonii", project_id="partner",
        )
        n2 = notify.queue(
            sess, kind="day_digest", recipient="dev1", payload={},
            tenant_id="fonii", project_id="partner2",
        )
        result = notify.retry_pending(sess, tenant_id="fonii", project_id="partner")

        assert result["pending"] == 1
        assert sess.get(models.Notification, n1).status == "sent"
        assert sess.get(models.Notification, n2).status == "pending"


def test_dispute_cannot_reference_interval_of_another_day(client, factory):
    with factory() as sess:
        sess.add(
            models.DayRecord(
                day_id="partner|dev1|2026-11-12",
                participant_id="dev1",
                project_id="partner",
                date=DATE,
                tz="Europe/Moscow",
                paid_seconds=4 * H,
                amount_cents=200_000,
                cash_cents=0,
                equity_cents=200_000,
                share_bp="2.0000",
                rate_version=1,
                valuation_version=1,
                policy_version=1,
                sha256_input="a" * 64,
                closed=1,
            )
        )
        sess.commit()
        _hb(
            sess,
            "ev-next-day",
            datetime(2026, 11, 13, 5, 0, tzinfo=timezone.utc),
            datetime(2026, 11, 13, 6, 0, tzinfo=timezone.utc),
        )
        sess.commit()

    response = client.post(
        f"/v1/days/{DATE}/disputes",
        json={
            "participant_id": "dev1",
            "opened_by": "dev1",
            "reason": "проверка окна интервалов",
            "interval_ids": ["ev-next-day"],
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "unknown_intervals"
