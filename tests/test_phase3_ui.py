"""UI Фазы 3, Task 4: карточки проектов и обзор проекта.

Хелперы входа скопированы из `tests/test_projects.py`, чтобы не менять
чужой тестовый модуль. Проверяем месячные метрики в списке и обзоре,
ограничение денег разработчика и валидацию месяца/вкладки.
"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import select

from conftest import moscow_local
from partner_server import app_routes, auth, insights, models, people, projects

PASSWORD = "strong-pass-1"
PROJECT_ID = "partner"
S01_DATE = "2026-11-12"


def make_user(
    factory,
    *,
    email: str = "boss@example.com",
    password: str = PASSWORD,
    name: str = "Босс",
    superadmin: bool = False,
    status: str = "active",
) -> models.User:
    user = models.User(
        user_id=f"usr-{auth.hash_token(email)[:12]}",
        email=auth.normalize_email(email),
        password_hash=auth.hash_password(password),
        name=name,
        status=status,
        is_superadmin=superadmin,
        created_at=auth.now_iso(),
    )
    with factory() as s:
        s.add(user)
        s.commit()
    return user


def make_membership(
    factory,
    user_id: str,
    tenant_id: str = "fonii",
    role: str = "director",
    status: str = "active",
) -> models.TenantMembership:
    membership = models.TenantMembership(
        membership_id=f"mem-{auth.hash_token(user_id + tenant_id)[:12]}",
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        status=status,
        created_at=auth.now_iso(),
        accepted_at=auth.now_iso(),
    )
    with factory() as s:
        s.add(membership)
        s.commit()
    return membership


def csrf_from(client, path: str = "/app/login") -> str:
    response = client.get(path)
    assert response.status_code == 200, response.text
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token, "CSRF-cookie не установлена"
    return token


def api_csrf(client) -> str:
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token, "CSRF-cookie не установлена"
    return token


def hb(event: str, cls: str, start_h: int, end_h: int, seq: int) -> dict:
    return {
        "event_id": event,
        "session_id": "s1",
        "seq": seq,
        "cls": cls,
        "start_utc": moscow_local(start_h),
        "end_utc": moscow_local(end_h),
        "received_at_utc": moscow_local(end_h),
    }


def seed_closed_s01(client) -> None:
    """S-01 через /v1/heartbeats + close: 9 ч, 4 500 ₽, доля 0.0450 %."""
    events = [
        ("e1", "active_human", 10, 14, 0),
        ("e2", "supervised_agent", 14, 16, 1),
        ("e3", "autonomous_agent", 16, 19, 2),
        ("e4", "idle", 19, 20, 3),
    ]
    for event, cls, start_h, end_h, seq in events:
        response = client.post(
            "/v1/heartbeats", json=hb(event, cls, start_h, end_h, seq)
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "accepted", response.text
    closed = client.post(
        f"/v1/days/{S01_DATE}/close",
        params={"participant_id": "dev1"},
    )
    assert closed.status_code == 200, closed.text


def setup_s01(client, factory):
    """Директор + разработчик dev1 в команде проекта partner + закрытый S-01."""
    director = make_user(factory, email="p3-time-dir@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    developer = make_user(
        factory, email="p3-time-dev@example.com", name="Разработчик"
    )
    make_membership(factory, developer.user_id, role="developer")
    link_participant(factory, developer, "dev1")
    add_project_member_seed(factory, PROJECT_ID, "dev1")
    seed_closed_s01(client)
    return director, developer


def login(
    client,
    email: str = "boss@example.com",
    password: str = PASSWORD,
    *,
    follow: bool = True,
):
    token = csrf_from(client)
    return client.post(
        "/auth/login",
        data={
            "email": email,
            "password": password,
            "csrf_token": token,
            "next": "/app",
        },
        follow_redirects=follow,
    )


def tenant_obj(factory, tenant_id: str = "fonii") -> models.Tenant:
    with factory() as s:
        tenant = s.get(models.Tenant, tenant_id)
        assert tenant is not None
        return tenant


def ensure_member_participant(factory, user) -> str:
    with factory() as s:
        participant = people.ensure_participant_for_user(s, "fonii", user)
        s.commit()
        return participant.participant_id


def create_project_for(db, tenant, user, **overrides) -> models.Project:
    kwargs = {
        "tenant": tenant,
        "actor_user": user,
        "name": "Альфа",
        "rate_cents_per_hour": 50_000,
        "valuation_rub": 10_000_000,
        "start_date": "2026-12-01",
        "daily_cap_hours": 16.0,
        "cash_share_pct": 0.0,
    }
    kwargs.update(overrides)
    return projects.create_project(db, **kwargs)


def add_project_member_seed(
    factory, project_id: str, participant_id: str, role: str = "developer"
):
    with factory() as s:
        project = s.get(models.Project, project_id)
        projects.add_project_member(
            s,
            project,
            participant_id=participant_id,
            role=role,
            actor="user:seed",
        )
        s.commit()


def link_participant(factory, user, participant_id: str = "dev1") -> None:
    with factory() as s:
        participant = s.get(models.Participant, participant_id)
        assert participant is not None
        participant.user_id = user.user_id
        s.commit()


def seed_day_for(
    factory,
    project_id: str,
    participant_id: str,
    *,
    date: str = "2026-11-12",
    paid_seconds: int,
    amount_cents: int,
    share: str,
    share_bp: str,
) -> None:
    """S-01 по умолчанию: 9 ч, 4 500 ₽, доля 0.00045 (0.0450 %)."""
    with factory() as s:
        s.add(
            models.DayRecord(
                day_id=f"{project_id}|{participant_id}|{date}",
                participant_id=participant_id,
                project_id=project_id,
                date=date,
                tz="Europe/Moscow",
                paid_seconds=paid_seconds,
                amount_cents=amount_cents,
                cash_cents=0,
                equity_cents=amount_cents,
                rate_cents=50_000,
                valuation_rub=10_000_000,
                share=share,
                share_bp=share_bp,
                vmax_rub=10_000_000,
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


def test_project_list_and_overview_show_month_metrics(client, factory):
    director = make_user(factory, email="p3-dir@example.com")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        project = create_project_for(db, tenant, director, name="Альфа")
        db.commit()

    seed_day_for(
        factory,
        project.project_id,
        "dev1",
        paid_seconds=9 * 3600,
        amount_cents=450_000,
        share="0.00045",
        share_bp="4.5000",
    )

    login(client, director.email)
    page = client.get("/app/projects?month=2026-11")
    assert page.status_code == 200, page.text
    assert "4 500" in page.text and "0,0450" in page.text

    detail = client.get(f"/app/projects/{project.project_id}?month=2026-11")
    assert detail.status_code == 200, detail.text
    assert "9" in detail.text and "4 500" in detail.text
    assert "Время и флаги" in detail.text and "Деньги" in detail.text
    assert "Настройки" in detail.text
    assert "Договоры" in detail.text and "Бухгалтерия" in detail.text
    for tab in ("time", "money"):
        response = client.get(
            f"/app/projects/{project.project_id}?tab={tab}&month=2026-11"
        )
        assert response.status_code == 200, response.text


def test_developer_overview_shows_only_own_money(client, factory):
    director = make_user(factory, email="p3-dev-owner@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        project = create_project_for(db, tenant, director, name="Секрет")
        db.commit()

    developer = make_user(
        factory, email="p3-developer@example.com", name="Разработчик"
    )
    make_membership(factory, developer.user_id, role="developer")
    link_participant(factory, developer, "dev1")

    with factory() as s:
        s.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii", display_name="Второй"
            )
        )
        s.commit()
    add_project_member_seed(factory, project.project_id, "dev1")
    add_project_member_seed(factory, project.project_id, "dev2")

    seed_day_for(
        factory,
        project.project_id,
        "dev1",
        paid_seconds=9 * 3600,
        amount_cents=450_000,
        share="0.00045",
        share_bp="4.5000",
    )
    seed_day_for(
        factory,
        project.project_id,
        "dev2",
        paid_seconds=4 * 3600,
        amount_cents=200_000,
        share="0.0002",
        share_bp="2.0000",
    )

    login(client, developer.email)
    page = client.get(f"/app/projects/{project.project_id}?month=2026-11")
    assert page.status_code == 200, page.text
    assert "4 500" in page.text
    assert "2 000" not in page.text
    assert "Ставка" not in page.text
    assert "Оценка" not in page.text
    assert "Настройки" not in page.text
    money_tab = client.get(
        f"/app/projects/{project.project_id}?tab=money",
        follow_redirects=False,
    )
    assert money_tab.status_code == 303


def test_project_page_rejects_bad_month_and_unknown_tab(client, factory):
    director = make_user(factory, email="p3-month@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        project = create_project_for(db, tenant, director, name="Месяц")
        db.commit()

    login(client, director.email)
    assert (
        client.get(f"/app/projects/{project.project_id}?month=2026-13").status_code
        == 400
    )
    unknown = client.get(f"/app/projects/{project.project_id}?tab=unknown")
    assert unknown.status_code == 200
    assert "Обзор" in unknown.text


# ---------- Task 5: время, день, споры ----------


def test_time_tab_and_day_page_explain_s01(client, factory):
    director, _developer = setup_s01(client, factory)

    login(client, director.email)
    time_tab = client.get(
        f"/app/projects/{PROJECT_ID}?tab=time&month=2026-11"
    )
    assert time_tab.status_code == 200, time_tab.text
    assert "9" in time_tab.text and "4 500" in time_tab.text

    day = client.get(
        f"/app/projects/{PROJECT_ID}/days/{S01_DATE}",
        params={"participant_id": "dev1"},
    )
    assert day.status_code == 200, day.text
    assert "0,0450" in day.text
    assert "active_human" in day.text and "supervised_agent" in day.text
    assert "10:00" in day.text and "14:00" in day.text
    assert "Политика" in day.text and "SHA-256" in day.text


def test_developer_day_page_hides_rate_and_valuation(client, factory):
    director, developer = setup_s01(client, factory)

    login(client, developer.email)
    page = client.get(f"/app/projects/{PROJECT_ID}/days/{S01_DATE}")
    assert page.status_code == 200, page.text
    assert "4 500" in page.text and "0,0450" in page.text
    for hidden in ("Ставка", "Оценка", "Vmax", "Политика"):
        assert hidden not in page.text

    login(client, director.email)
    manager_page = client.get(
        f"/app/projects/{PROJECT_ID}/days/{S01_DATE}",
        params={"participant_id": "dev1"},
    )
    assert manager_page.status_code == 200, manager_page.text
    for visible in ("Ставка", "Оценка", "Vmax", "Политика"):
        assert visible in manager_page.text


def test_day_page_denies_foreign_participant_and_audits(client, factory):
    director, _developer = setup_s01(client, factory)
    with factory() as s:
        s.add(models.Tenant(tenant_id="acme", name="Чужая компания"))
        s.add(
            models.Participant(
                participant_id="foreign-dev",
                tenant_id="acme",
                display_name="Чужой",
            )
        )
        s.commit()

    login(client, director.email)
    response = client.get(
        f"/app/projects/{PROJECT_ID}/days/{S01_DATE}",
        params={"participant_id": "foreign-dev"},
    )
    assert response.status_code == 404
    assert "foreign-dev" not in response.text

    with factory() as s:
        entry = s.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "incident.cross_tenant_denied",
                models.AuditLog.entity == "participants",
                models.AuditLog.entity_id == "foreign-dev",
            )
        ).one()
        assert entry.tenant_id == "fonii"
        assert entry.project_id == PROJECT_ID
        assert entry.meta["reason"] == "day_participant"


def test_developer_opens_dispute_and_director_resolves(client, factory):
    director, developer = setup_s01(client, factory)

    login(client, developer.email)
    csrf = csrf_from(
        client, f"/app/projects/{PROJECT_ID}/days/{S01_DATE}"
    )
    opened = client.post(
        f"/app/projects/{PROJECT_ID}/days/{S01_DATE}/disputes",
        data={"csrf_token": csrf, "reason": "не учтён интервал"},
        follow_redirects=False,
    )
    assert opened.status_code == 303, opened.text

    with factory() as s:
        dispute = s.scalars(select(models.Dispute)).one()
        assert dispute.status == "open"
        assert s.scalars(
            select(models.Notification).where(
                models.Notification.kind == "dispute_opened"
            )
        ).one()
        dispute_id = dispute.dispute_id

    login(client, director.email)
    resolve = client.post(
        f"/app/projects/{PROJECT_ID}/disputes/{dispute_id}/resolve",
        data={
            "csrf_token": api_csrf(client),
            "decision": "approved",
            "delta_rub": "500",
            "resolution": "подтверждено",
        },
        follow_redirects=False,
    )
    assert resolve.status_code == 303, resolve.text

    with factory() as s:
        adjustment_id = s.scalars(
            select(models.Adjustment.adjustment_id)
        ).one()
        adjustment = s.get(models.Adjustment, adjustment_id)
        assert adjustment is not None
        assert adjustment.delta_cents == 50_000
        assert s.scalars(
            select(models.Notification).where(
                models.Notification.kind == "dispute_resolved"
            )
        ).one()


def test_manager_open_dispute_redirect_keeps_participant(client, factory):
    director, _developer = setup_s01(client, factory)

    login(client, director.email)
    csrf = csrf_from(
        client,
        f"/app/projects/{PROJECT_ID}/days/{S01_DATE}?participant_id=dev1",
    )
    opened = client.post(
        f"/app/projects/{PROJECT_ID}/days/{S01_DATE}/disputes",
        data={
            "csrf_token": csrf,
            "participant_id": "dev1",
            "reason": "проверка редиректа",
        },
        follow_redirects=False,
    )
    assert opened.status_code == 303, opened.text

    location = opened.headers["location"]
    query = parse_qs(urlsplit(location).query)
    assert query["participant_id"] == ["dev1"]
    assert query["opened"] == ["1"]

    day = client.get(location)
    assert day.status_code == 200, day.text


def test_developer_cannot_touch_foreign_day_or_resolve(client, factory):
    _director, developer = setup_s01(client, factory)
    with factory() as s:
        s.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii", display_name="Второй"
            )
        )
        s.add(models.Tenant(tenant_id="acme", name="Чужая компания"))
        s.add(
            models.Project(
                project_id="foreign",
                tenant_id="acme",
                name="Чужой проект",
                name_key="чужой проект",
            )
        )
        s.commit()

    login(client, developer.email)
    own_day = client.get(
        f"/app/projects/{PROJECT_ID}/days/{S01_DATE}",
        params={"participant_id": "dev2"},
    )
    assert own_day.status_code == 200, own_day.text
    assert "Второй" not in own_day.text
    assert "Разработчик" in own_day.text

    assert client.get("/app/projects/foreign").status_code == 404
    assert (
        client.post(
            f"/app/projects/{PROJECT_ID}/disputes/dsp-x/resolve",
            data={"csrf_token": api_csrf(client), "decision": "rejected"},
        ).status_code
        == 403
    )


def test_dispute_requires_csrf_and_escapes_reason(client, factory):
    _director, developer = setup_s01(client, factory)

    login(client, developer.email)
    url = f"/app/projects/{PROJECT_ID}/days/{S01_DATE}/disputes"
    denied = client.post(
        url, data={"reason": "<script>alert(1)</script>"}
    )
    assert denied.status_code == 403
    with factory() as s:
        assert s.scalars(select(models.Dispute)).all() == []

    csrf = csrf_from(
        client, f"/app/projects/{PROJECT_ID}/days/{S01_DATE}"
    )
    opened = client.post(
        url,
        data={
            "csrf_token": csrf,
            "reason": "<script>alert(1)</script>",
        },
        follow_redirects=False,
    )
    assert opened.status_code == 303, opened.text

    with factory() as s:
        dispute = s.scalars(select(models.Dispute)).one()
        assert dispute.reason == "<script>alert(1)</script>"

    page = client.get(
        f"/app/projects/{PROJECT_ID}?tab=time&month=2026-11"
    )
    assert page.status_code == 200, page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
    assert "<script>alert(1)</script>" not in page.text


def test_day_and_dispute_error_mapping(client, factory):
    director, developer = setup_s01(client, factory)
    with factory() as s:
        s.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii", display_name="Второй"
            )
        )
        s.commit()

    login(client, director.email)
    assert (
        client.get(f"/app/projects/{PROJECT_ID}/days/{S01_DATE}").status_code
        == 404
    )
    assert (
        client.get(
            f"/app/projects/{PROJECT_ID}/days/2026-13-40",
            params={"participant_id": "dev1"},
        ).status_code
        == 400
    )
    assert (
        client.get(
            f"/app/projects/{PROJECT_ID}/days/{S01_DATE}",
            params={"participant_id": "dev2"},
        ).status_code
        == 404
    )
    with factory() as s:
        entry = s.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "access.denied",
                models.AuditLog.entity == "participants",
                models.AuditLog.entity_id == "dev2",
            )
        ).one()
        assert entry.meta["reason"] == "not_active_project_member"
        assert entry.project_id == PROJECT_ID

    login(client, developer.email)
    csrf = csrf_from(
        client, f"/app/projects/{PROJECT_ID}/days/{S01_DATE}"
    )
    url = f"/app/projects/{PROJECT_ID}/days/{S01_DATE}/disputes"
    assert (
        client.post(
            url,
            data={"csrf_token": csrf, "reason": "первый"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert (
        client.post(
            url,
            data={"csrf_token": csrf, "reason": "повтор"},
            follow_redirects=False,
        ).status_code
        == 409
    )

    with factory() as s:
        dispute_id = s.scalars(select(models.Dispute.dispute_id)).one()

    login(client, director.email)
    assert (
        client.post(
            f"/app/projects/{PROJECT_ID}/disputes/{dispute_id}/resolve",
            data={
                "csrf_token": api_csrf(client),
                "decision": "approved",
                "delta_rub": "",
                "resolution": "нет суммы",
            },
        ).status_code
        == 422
    )
    with factory() as s:
        assert s.scalars(select(models.Adjustment)).all() == []

    assert (
        client.post(
            f"/app/projects/{PROJECT_ID}/disputes/dsp-missing/resolve",
            data={
                "csrf_token": api_csrf(client),
                "decision": "rejected",
            },
        ).status_code
        == 404
    )


# ---------- Task 6: вкладка «Деньги» и снапшоты ----------


def setup_money_project(client, factory, *, email: str, name: str):
    director = make_user(factory, email=email, name="Директор")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        project = create_project_for(db, tenant, director, name=name)
        db.commit()
    add_project_member_seed(factory, project.project_id, "dev1")
    return director, project


def test_money_tab_shows_equity_p01_and_snapshots(client, factory):
    director, project = setup_money_project(
        client, factory, email="p3-money-p01@example.com", name="Оценка"
    )
    seed_day_for(
        factory,
        project.project_id,
        "dev1",
        paid_seconds=100 * 3600,
        amount_cents=5_000_000,
        share="0.005",
        share_bp="50.0000",
    )

    login(client, director.email)
    page = client.get(
        f"/app/projects/{project.project_id}?tab=money&month=2026-11"
    )
    assert page.status_code == 200, page.text
    assert '<td class="num">100</td>' in page.text
    assert "50 000" in page.text
    assert "0,5000" in page.text and "99,5000" in page.text
    assert "Снапшоты" in page.text


def test_snapshot_create_duplicate_conflict_and_no_days(client, factory):
    director, project = setup_money_project(
        client, factory, email="p3-money-snap@example.com", name="Снапшоты"
    )
    login(client, director.email)
    url = f"/app/projects/{project.project_id}/snapshots"
    csrf = api_csrf(client)

    empty = client.post(url, data={"csrf_token": csrf, "month": "2026-10"})
    assert empty.status_code == 404, empty.text
    assert "нет закрытых дней" in empty.text

    seed_day_for(
        factory,
        project.project_id,
        "dev1",
        paid_seconds=100 * 3600,
        amount_cents=5_000_000,
        share="0.005",
        share_bp="50.0000",
    )
    created = client.post(
        url,
        data={"csrf_token": csrf, "month": "2026-11"},
        follow_redirects=False,
    )
    assert created.status_code == 303, created.text
    query = parse_qs(urlsplit(created.headers["location"]).query)
    assert query["tab"] == ["money"]
    assert query["month"] == ["2026-11"]
    assert query["snapshot"] == ["created"]

    with factory() as s:
        snapshot = s.scalars(select(models.Snapshot)).one()
        snapshot_id = snapshot.snapshot_id
        sha = snapshot.sha256
        created_date = snapshot.created_at[:10]
        entry = s.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "snapshot.created"
            )
        ).one()
        assert entry.tenant_id == "fonii"
        assert entry.project_id == project.project_id

    listed = client.get(
        f"/app/projects/{project.project_id}?tab=money&month=2026-11"
    )
    assert listed.status_code == 200, listed.text
    assert f">{created_date}<" in listed.text

    duplicate = client.post(
        url,
        data={"csrf_token": csrf, "month": "2026-11"},
        follow_redirects=False,
    )
    assert duplicate.status_code == 303, duplicate.text
    query = parse_qs(urlsplit(duplicate.headers["location"]).query)
    assert query["snapshot"] == ["duplicate"]

    with factory() as s:
        assert len(s.scalars(select(models.Snapshot)).all()) == 1
        assert s.get(models.Snapshot, snapshot_id).sha256 == sha
        entry = s.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "snapshot.duplicate"
            )
        ).one()
        assert entry.tenant_id == "fonii"
        assert entry.project_id == project.project_id

    seed_day_for(
        factory,
        project.project_id,
        "dev1",
        date="2026-11-13",
        paid_seconds=2 * 3600,
        amount_cents=100_000,
        share="0.001",
        share_bp="10.0000",
    )
    conflict = client.post(
        url,
        data={"csrf_token": csrf, "month": "2026-11"},
        follow_redirects=False,
    )
    assert conflict.status_code == 409, conflict.text
    assert "снапшот" in conflict.text.lower()

    with factory() as s:
        assert len(s.scalars(select(models.Snapshot)).all()) == 1
        assert s.get(models.Snapshot, snapshot_id).sha256 == sha


def test_developer_cannot_open_money_or_create_snapshot(client, factory):
    _director, developer = setup_s01(client, factory)

    login(client, developer.email)
    money = client.get(
        f"/app/projects/{PROJECT_ID}?tab=money", follow_redirects=False
    )
    assert money.status_code == 303

    denied = client.post(
        f"/app/projects/{PROJECT_ID}/snapshots",
        data={"csrf_token": api_csrf(client), "month": "2026-11"},
    )
    assert denied.status_code == 403


def test_snapshot_requires_csrf(client, factory):
    director, project = setup_money_project(
        client, factory, email="p3-money-csrf@example.com", name="CSRF"
    )
    login(client, director.email)
    denied = client.post(
        f"/app/projects/{project.project_id}/snapshots",
        data={"month": "2026-11"},
    )
    assert denied.status_code == 403
    with factory() as s:
        assert s.scalars(select(models.Snapshot)).all() == []


# ---------- Task 7: кабинет разработчика и обзор /app ----------


def setup_developer_workspace(factory):
    """Разработчик dev1 в двух проектах и дни в обоих.

    «Дзета» содержит S-01 за 2026-11-12: 9 ч, 4 500 ₽, доля 0,0450 %.
    dev2 — член «Дзеты» с днём 2026-11-13 на 2 000 ₽: его строки не должны
    попадать в кабинет dev1. В seed-проекте «Партнер» у dev1 день
    2026-11-20 с нулевой суммой, чтобы проверить фильтр по проекту.
    Если текущий месяц не ноябрь, добавляем S-01 в текущем месяце (в поясе
    первого проекта) для обзора `/app`.
    """
    director = make_user(
        factory, email="p3-console-dir@example.com", name="Директор"
    )
    make_membership(factory, director.user_id, role="director")
    developer = make_user(
        factory, email="p3-console-dev@example.com", name="Разработчик"
    )
    make_membership(factory, developer.user_id, role="developer")
    link_participant(factory, developer, "dev1")
    tenant = tenant_obj(factory)
    with factory() as db:
        project2 = create_project_for(db, tenant, director, name="Дзета")
        db.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii", display_name="Второй"
            )
        )
        db.commit()

    add_project_member_seed(factory, PROJECT_ID, "dev1")
    add_project_member_seed(factory, project2.project_id, "dev1")
    add_project_member_seed(factory, project2.project_id, "dev2")
    seed_day_for(
        factory,
        project2.project_id,
        "dev1",
        date="2026-11-12",
        paid_seconds=9 * 3600,
        amount_cents=450_000,
        share="0.00045",
        share_bp="4.5000",
    )
    seed_day_for(
        factory,
        project2.project_id,
        "dev2",
        date="2026-11-13",
        paid_seconds=4 * 3600,
        amount_cents=200_000,
        share="0.0002",
        share_bp="2.0000",
    )
    seed_day_for(
        factory,
        PROJECT_ID,
        "dev1",
        date="2026-11-20",
        paid_seconds=0,
        amount_cents=0,
        share="0",
        share_bp="0",
    )
    project_zone = ZoneInfo(project2.timezone or "Europe/Moscow")
    current_month = datetime.now(project_zone).date().isoformat()[:7]
    if current_month != "2026-11":
        seed_day_for(
            factory,
            project2.project_id,
            "dev1",
            date=f"{current_month}-02",
            paid_seconds=9 * 3600,
            amount_cents=450_000,
            share="0.00045",
            share_bp="4.5000",
        )
    return director, developer, project2.project_id


def test_contributions_page_shows_own_totals_and_roles(client, factory):
    director, developer, project2_id = setup_developer_workspace(factory)
    login(client, developer.email)
    page = client.get("/app/contributions?month=2026-11")
    assert page.status_code == 200
    assert "4 500" in page.text and "0,0450" in page.text
    assert "2 000" not in page.text
    assert "6 500" not in page.text
    assert "Мой вклад" in page.text
    login(client, director.email)
    assert client.get("/app/contributions").status_code == 403


def test_days_page_lists_only_own_days_and_filters_project(client, factory):
    _director, developer, project2_id = setup_developer_workspace(factory)
    with factory() as s:
        day_id = f"{project2_id}|dev1|2026-11-12"
        s.add(
            models.Flag(
                day_id=day_id,
                code="no_task_link",
                detail="нет привязки к задаче",
            )
        )
        s.add(
            models.Dispute(
                dispute_id="dsp-days",
                day_id=day_id,
                participant_id="dev1",
                project_id=project2_id,
                status="open",
                opened_by="user:dev1",
                opened_at=auth.now_iso(),
                window_deadline=auth.now_iso(),
                interval_refs=[],
                reason="проверка бейджей",
            )
        )
        s.commit()

    login(client, developer.email)
    page = client.get("/app/days?month=2026-11")
    assert page.status_code == 200
    assert "2026-11-12" in page.text
    assert "no_task_link" in page.text
    assert ">open<" in page.text
    assert "2026-11-13" not in page.text  # день dev2
    assert "2 000" not in page.text
    assert "Второй" not in page.text
    filtered = client.get(
        "/app/days", params={"month": "2026-11", "project_id": project2_id}
    )
    assert "2026-11-12" in filtered.text
    assert "2026-11-13" not in filtered.text  # день dev2 в том же проекте
    assert "2 000" not in filtered.text
    assert (
        client.get("/app/days", params={"month": "2026-13"}).status_code
        == 400
    )


def test_developer_overview_uses_real_month_stats(client, factory):
    _director, developer, _project2_id = setup_developer_workspace(factory)
    login(client, developer.email)
    page = client.get("/app")
    assert page.status_code == 200
    assert "4 500" in page.text
    assert "Мой вклад" in page.text


def test_manager_overview_copy_not_stale(client, factory):
    director = make_user(factory, email="p3-manager-copy@example.com")
    make_membership(factory, director.user_id, role="director")
    login(client, director.email)
    page = client.get("/app")
    assert page.status_code == 200
    assert "после Фазы 2" not in page.text


def test_developer_pages_resolve_month_in_project_timezone(
    client, factory, monkeypatch
):
    director = make_user(
        factory, email="p3-console-zone-dir@example.com", name="Директор"
    )
    make_membership(factory, director.user_id, role="director")
    developer = make_user(
        factory, email="p3-console-zone-dev@example.com", name="Разработчик"
    )
    make_membership(factory, developer.user_id, role="developer")
    link_participant(factory, developer, "dev1")
    tenant = tenant_obj(factory)
    with factory() as db:
        project = create_project_for(
            db,
            tenant,
            director,
            name="Восток",
            timezone="Asia/Vladivostok",
        )
        db.commit()
    add_project_member_seed(factory, project.project_id, "dev1")
    seed_day_for(
        factory,
        project.project_id,
        "dev1",
        date="2026-11-12",
        paid_seconds=2 * 3600,
        amount_cents=100_000,
        share="0.0001",
        share_bp="1.0000",
    )
    seed_day_for(
        factory,
        project.project_id,
        "dev1",
        date="2026-12-02",
        paid_seconds=9 * 3600,
        amount_cents=450_000,
        share="0.00045",
        share_bp="4.5000",
    )

    fixed_now = datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc)

    class FixedDatetime:
        @classmethod
        def now(cls, tz=None):
            return fixed_now.astimezone(tz) if tz else fixed_now

    monkeypatch.setattr(app_routes, "datetime", FixedDatetime)
    monkeypatch.setattr(insights, "datetime", FixedDatetime)

    login(client, developer.email)
    overview = client.get("/app")
    assert overview.status_code == 200
    assert "4 500" in overview.text
    assert "1 000" not in overview.text

    contributions = client.get("/app/contributions")
    assert contributions.status_code == 200
    assert "4 500" in contributions.text
    assert "1 000" not in contributions.text

    days = client.get(
        "/app/days", params={"project_id": project.project_id}
    )
    assert days.status_code == 200
    assert "2026-12-02" in days.text
    assert "2026-11-12" not in days.text


def test_developer_pages_forbid_other_roles(client, factory):
    _director, developer, _project2_id = setup_developer_workspace(factory)
    login(client, developer.email)
    assert client.get("/app/contributions").status_code == 200
    assert client.get("/app/days").status_code == 200

    for role in ("company_admin", "lawyer", "accountant"):
        user = make_user(
            factory, email=f"p3-console-{role}@example.com", name=role
        )
        make_membership(factory, user.user_id, role=role)
        login(client, user.email)
        assert client.get("/app/contributions").status_code == 403
        assert client.get("/app/days").status_code == 403

    superadmin = make_user(
        factory,
        email="p3-console-super@example.com",
        name="Суперадмин",
        superadmin=True,
    )
    login(client, superadmin.email)
    assert client.get("/app/contributions").status_code == 403
    assert client.get("/app/days").status_code == 403


def test_developer_pages_reject_bad_month_and_foreign_project(
    client, factory
):
    _director, developer, _project2_id = setup_developer_workspace(factory)
    with factory() as s:
        s.add(models.Tenant(tenant_id="acme", name="Чужая компания"))
        s.add(
            models.Project(
                project_id="foreign",
                tenant_id="acme",
                name="Чужой проект",
                name_key="чужой проект",
            )
        )
        s.commit()

    login(client, developer.email)
    assert (
        client.get("/app/contributions?month=2026-13").status_code == 400
    )
    assert client.get("/app/days?month=2026-13").status_code == 400
    assert (
        client.get(
            "/app/days", params={"month": "2026-11", "project_id": "missing"}
        ).status_code
        == 404
    )
    assert (
        client.get(
            "/app/days",
            params={"month": "2026-11", "project_id": "foreign"},
        ).status_code
        == 404
    )


def test_developer_pages_show_empty_states(client, factory):
    developer = make_user(
        factory, email="p3-console-empty@example.com", name="Новичок"
    )
    make_membership(factory, developer.user_id, role="developer")
    link_participant(factory, developer, "dev1")

    login(client, developer.email)
    contributions = client.get("/app/contributions?month=2026-11")
    assert contributions.status_code == 200
    assert "нет" in contributions.text.lower()
    days = client.get("/app/days?month=2026-11")
    assert days.status_code == 200
    assert "нет" in days.text.lower()
    overview = client.get("/app")
    assert overview.status_code == 200
    assert "Мои проекты" in overview.text
    assert "/app/projects" in overview.text
