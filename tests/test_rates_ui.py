"""UI Фазы 4, Task 9: индивидуальные ставки в «Команде».

Хелперы входа скопированы из `tests/test_contracts_ui.py`, чтобы не менять
чужой тестовый модуль. Фикстуры `legal_ready` и `factory` — из conftest.
"""
from __future__ import annotations

from sqlalchemy import func, select

from partner_server import auth, models, projects

PASSWORD = "strong-pass-1"
MONTH = "2026-11"


# ---------- хелперы входа (как в test_contracts_ui.py) ----------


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


# ---------- хелперы ролей и данных ----------


def make_director(factory, *, email: str = "ui-rates-dir@example.com"):
    user = make_user(factory, email=email, name="Директор")
    make_membership(factory, user.user_id, role="director")
    return user


def make_lawyer(factory, *, email: str = "ui-rates-lawyer@example.com"):
    user = make_user(factory, email=email, name="Юрист")
    make_membership(factory, user.user_id, role="lawyer")
    return user


def make_accountant(factory, *, email: str = "ui-rates-acc@example.com"):
    user = make_user(factory, email=email, name="Бухгалтер")
    make_membership(factory, user.user_id, role="accountant")
    return user


def make_developer(
    factory,
    *,
    participant_id: str = "dev1",
    email: str | None = None,
    name: str = "Разработчик",
):
    """Пользователь-разработчик, связанный с participant и командой проекта."""
    email = email or f"{participant_id}@example.com"
    user = make_user(factory, email=email, name=name)
    make_membership(factory, user.user_id, role="developer")
    with factory() as s:
        participant = s.get(models.Participant, participant_id)
        if participant is None:
            participant = models.Participant(
                participant_id=participant_id,
                tenant_id="fonii",
                display_name=name,
            )
            s.add(participant)
        participant.user_id = user.user_id
        s.commit()
    add_project_member(factory, participant_id)
    return user


def add_project_member(factory, participant_id: str = "dev1") -> None:
    with factory() as s:
        project = s.get(models.Project, "partner")
        projects.add_project_member(
            s,
            project,
            participant_id=participant_id,
            role="developer",
            actor="user:seed",
        )
        s.commit()


def make_outsider(factory, participant_id: str = "outsider") -> None:
    with factory() as s:
        s.add(
            models.Participant(
                participant_id=participant_id,
                tenant_id="fonii",
                display_name="Не в команде",
            )
        )
        s.commit()


def count_rates(factory) -> int:
    with factory() as s:
        return int(
            s.scalar(select(func.count()).select_from(models.ParticipantRate)) or 0
        )


def has_audit(factory, action: str) -> bool:
    with factory() as s:
        return (
            s.scalars(
                select(models.AuditLog).where(models.AuditLog.action == action)
            ).first()
            is not None
        )


def rate_form(**overrides) -> dict:
    payload = {
        "participant_id": "dev1",
        "rate_rub": "750",
        "effective_from": projects._local_today("Europe/Moscow"),
        "reason": "повышение ставки",
        "month": MONTH,
    }
    payload.update(overrides)
    return payload


# ---------- сценарии ----------


def test_team_shows_current_rate_and_create_form(
    client, legal_ready, factory
):
    director = make_director(factory)
    make_developer(factory)
    login(client, director.email)

    page = client.get(f"/app/projects/partner?tab=team&month={MONTH}")
    assert page.status_code == 200, page.text
    assert "Ставка" in page.text
    assert 'action="/app/projects/partner/rates"' in page.text
    assert 'name="rate_rub"' in page.text
    assert 'name="effective_from"' in page.text
    assert 'name="reason"' in page.text


def test_director_sets_individual_rate_and_sees_it(
    client, legal_ready, factory
):
    director = make_director(factory)
    make_developer(factory)
    login(client, director.email)
    csrf = api_csrf(client)
    today = projects._local_today("Europe/Moscow")

    created = client.post(
        "/app/projects/partner/rates",
        data={**rate_form(effective_from=today), "csrf_token": csrf},
        follow_redirects=False,
    )
    assert created.status_code == 303, created.text
    assert "tab=team" in created.headers["location"]
    assert "saved=1" in created.headers["location"]

    with factory() as s:
        row = s.get(models.ParticipantRate, ("partner", "dev1", today))
        assert row is not None
        assert row.value_cents == 75_000
    assert has_audit(factory, "participant_rate.create")

    page = client.get(f"/app/projects/partner?tab=team&month={MONTH}")
    assert page.status_code == 200, page.text
    assert "750" in page.text
    assert "750 ₽/ч" in page.text

    landing = client.get(created.headers["location"])
    assert landing.status_code == 200, landing.text
    assert "Изменения сохранены." in landing.text


def test_fractional_rate_survives_edit(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(factory)
    login(client, director.email)
    csrf = api_csrf(client)
    today = projects._local_today("Europe/Moscow")

    created = client.post(
        "/app/projects/partner/rates",
        data={
            **rate_form(rate_rub="750.55", effective_from=today),
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert created.status_code == 303, created.text
    with factory() as s:
        row = s.get(models.ParticipantRate, ("partner", "dev1", today))
        assert row is not None
        assert row.value_cents == 75_055

    page = client.get(f"/app/projects/partner?tab=team&month={MONTH}")
    assert page.status_code == 200, page.text
    assert 'step="0.01"' in page.text
    assert 'value="750.55"' in page.text


def test_rate_rejects_backdate_duplicate_and_non_member(
    client, legal_ready, factory
):
    director = make_director(factory)
    make_developer(factory)
    make_outsider(factory)
    login(client, director.email)
    csrf = api_csrf(client)
    today = projects._local_today("Europe/Moscow")

    backdated = client.post(
        "/app/projects/partner/rates",
        data={**rate_form(effective_from="2020-01-01"), "csrf_token": csrf},
        follow_redirects=False,
    )
    assert backdated.status_code == 422, backdated.text
    assert "заднее число" in backdated.text
    assert count_rates(factory) == 0

    first = client.post(
        "/app/projects/partner/rates",
        data={**rate_form(effective_from=today), "csrf_token": csrf},
        follow_redirects=False,
    )
    assert first.status_code == 303, first.text

    duplicate = client.post(
        "/app/projects/partner/rates",
        data={**rate_form(effective_from=today), "csrf_token": csrf},
        follow_redirects=False,
    )
    assert duplicate.status_code == 409, duplicate.text
    assert "уже задана" in duplicate.text
    assert count_rates(factory) == 1

    for participant_id in ("ghost", "outsider"):
        denied = client.post(
            "/app/projects/partner/rates",
            data={
                **rate_form(participant_id=participant_id, effective_from=today),
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert denied.status_code == 404, denied.text
    assert has_audit(factory, "access.denied")


def test_rate_forbidden_for_developer_lawyer_and_accountant(
    client, legal_ready, factory
):
    developer = make_developer(factory)
    lawyer = make_lawyer(factory)
    accountant = make_accountant(factory)

    for user in (developer, lawyer, accountant):
        login(client, user.email)
        csrf = api_csrf(client)
        denied = client.post(
            "/app/projects/partner/rates",
            data={**rate_form(), "csrf_token": csrf},
            follow_redirects=False,
        )
        assert denied.status_code == 403, (user.email, denied.text)
    assert count_rates(factory) == 0
