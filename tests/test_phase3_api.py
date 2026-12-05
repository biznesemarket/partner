"""JSON API `/v1/me/*` (Фаза 3, Task 3).

Cookie-сессия кабинета, только роль `developer`, только свои проекты, дни и
суммы. Хелперы входа скопированы локально из `tests/test_projects.py`, чтобы
не менять чужой тестовый модуль.
"""
from __future__ import annotations

from partner_server import auth, models

PASSWORD = "strong-pass-1"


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


def api_csrf(client) -> str:
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token, "CSRF-cookie не установлена"
    return token


def link_participant(
    factory, user: models.User, participant_id: str = "dev1"
) -> None:
    """Связать seeded participant с пользователем и добавить в проект partner."""
    with factory() as s:
        participant = s.get(models.Participant, participant_id)
        assert participant is not None
        participant.user_id = user.user_id
        s.add(
            models.ProjectMember(
                member_id=f"pm-{participant_id}-partner",
                project_id="partner",
                participant_id=participant_id,
                role="developer",
                created_at=auth.now_iso(),
            )
        )
        s.commit()


def seed_s01_day(
    factory,
    *,
    project_id: str = "partner",
    participant_id: str = "dev1",
    date: str = "2026-11-12",
    paid_seconds: int = 9 * 3600,
    amount_cents: int = 450_000,
    share: str = "0.00045",
    share_bp: str = "4.5000",
) -> None:
    """S-01: 9 ч, 4 500 ₽, доля 0.00045 (0.0450 %)."""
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


def test_me_api_requires_developer_and_own_data(client, factory):
    assert client.get("/v1/me/projects").status_code == 401

    director = make_user(factory, email="me-director@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    login(client, director.email)
    assert client.get("/v1/me/projects").status_code == 403

    dev = make_user(factory, email="me-dev@example.com", name="Разработчик")
    make_membership(factory, dev.user_id, role="developer")
    link_participant(factory, dev, participant_id="dev1")
    seed_s01_day(factory)
    login(client, dev.email)

    projects = client.get("/v1/me/projects", params={"month": "2026-11"})
    assert projects.status_code == 200, projects.text
    payload = projects.json()
    assert payload["month"] == "2026-11"
    assert payload["participant_id"] == "dev1"
    assert [p["project_id"] for p in payload["projects"]] == ["partner"]
    assert payload["projects"][0]["month_hours"] == "9"
    assert payload["projects"][0]["month_amount_cents"] == 450_000
    assert payload["projects"][0]["month_share"] == "0.00045"
    assert payload["projects"][0]["policy"] is None
    assert payload["projects"][0]["current_share_pct"] == "0.0450"
    assert payload["projects"][0]["current_rub"] == "4500.00"

    contrib = client.get(
        "/v1/me/contributions", params={"month": "2026-11"}
    ).json()
    assert contrib["participant_id"] == "dev1"
    assert contrib["totals"]["effective_amount_rub"] == "4500"

    days = client.get("/v1/me/days", params={"month": "2026-11"}).json()
    assert len(days["days"]) == 1
    assert days["days"][0]["project_id"] == "partner"
    assert days["days"][0]["participant_id"] == "dev1"


def test_me_days_rejects_foreign_project_and_bad_month(client, factory):
    dev = make_user(factory, email="me-foreign@example.com", name="Разработчик")
    make_membership(factory, dev.user_id, role="developer")
    link_participant(factory, dev, participant_id="dev1")

    with factory() as s:
        s.add(models.Tenant(tenant_id="other", name="Другая компания"))
        s.add(
            models.Project(
                project_id="foreign",
                tenant_id="other",
                name="Чужой проект",
                timezone="Europe/Moscow",
            )
        )
        s.commit()

    login(client, dev.email)
    assert (
        client.get("/v1/me/days", params={"project_id": "foreign"}).status_code
        == 404
    )
    assert (
        client.get("/v1/me/days", params={"month": "2026-13"}).status_code
        == 422
    )


def test_me_api_without_participant_returns_empty(client, factory):
    dev = make_user(factory, email="me-lonely@example.com", name="Одинокий")
    make_membership(factory, dev.user_id, role="developer")
    login(client, dev.email)

    projects = client.get(
        "/v1/me/projects", params={"month": "2026-11"}
    ).json()
    assert projects["projects"] == []
    assert projects["participant_id"] is None

    contrib = client.get(
        "/v1/me/contributions", params={"month": "2026-11"}
    ).json()
    assert contrib["projects"] == []
    assert contrib["totals"]["effective_amount_rub"] == "0"

    days = client.get("/v1/me/days", params={"month": "2026-11"}).json()
    assert days["days"] == []
