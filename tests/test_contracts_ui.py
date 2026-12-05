"""UI Фазы 4, Task 7: вкладка «Договоры» и карточка договора.

Хелперы входа скопированы из `tests/test_phase3_ui.py`, чтобы не менять
чужой тестовый модуль. Фикстура `legal_ready` уже есть в conftest.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from partner_server import auth, models, projects

PASSWORD = "strong-pass-1"
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"

CONTRACT_FORM = {
    "participant_id": "dev1",
    "kind": "contract",
    "organization": "ООО ФОНИИ",
    "legal_entity": "ООО",
    "jurisdiction": "РФ",
    "payment_terms": "ежемесячно",
    "tax_terms": "НДФЛ",
    "fixation_terms": "по снапшоту",
    "appendix_ref": "A-1",
    "month": "2026-11",
}


# ---------- хелперы входа (как в test_phase3_ui.py) ----------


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


def make_director(factory, *, email: str = "ui-director@example.com"):
    user = make_user(factory, email=email, name="Директор")
    make_membership(factory, user.user_id, role="director")
    return user


def make_lawyer(factory, *, email: str = "ui-lawyer@example.com"):
    user = make_user(factory, email=email, name="Юрист")
    make_membership(factory, user.user_id, role="lawyer")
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


def create_contract(client, csrf, **overrides):
    payload = dict(CONTRACT_FORM)
    payload.update(overrides)
    payload["csrf_token"] = csrf
    return client.post(
        "/app/projects/partner/contracts",
        data=payload,
        follow_redirects=False,
    )


def contract_id(factory) -> str:
    with factory() as s:
        return s.scalars(select(models.Contract.contract_id)).one()


# ---------- сценарии ----------


def test_project_contracts_tab_renders_registry_and_create_form(
    client, legal_ready, factory
):
    director = make_director(factory)
    make_developer(factory)

    login(client, director.email)
    page = client.get("/app/projects/partner?tab=contracts&month=2026-11")
    assert page.status_code == 200, page.text
    assert "Договоры" in page.text
    assert "Создать договор" in page.text
    assert 'name="participant_id"' in page.text
    assert "Договоров пока нет" in page.text


def test_director_creates_sends_and_opens_contract_card(
    client, legal_ready, factory
):
    director = make_director(factory)
    make_developer(factory)
    login(client, director.email)
    csrf = api_csrf(client)

    created = create_contract(client, csrf)
    assert created.status_code == 303, created.text
    query = parse_qs(urlsplit(created.headers["location"]).query)
    assert query["tab"] == ["contracts"]
    assert query["month"] == ["2026-11"]

    registry = client.get("/app/projects/partner?tab=contracts&month=2026-11")
    assert registry.status_code == 200, registry.text
    assert "Черновик" in registry.text

    cid = contract_id(factory)
    sent = client.post(
        f"/app/contracts/{cid}/send",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert sent.status_code == 303, sent.text

    card = client.get(f"/app/contracts/{cid}")
    assert card.status_code == 200, card.text
    assert "Отправлен" in card.text
    assert "История" in card.text
    assert "sent" in card.text

    file = client.get(
        f"/app/contracts/{cid}/file", params={"variant": "draft"}
    )
    assert file.status_code == 200, file.text
    assert file.headers["content-type"].startswith("application/pdf")


def test_lawyer_sees_only_contracts_tab(client, legal_ready, factory):
    lawyer = make_lawyer(factory)
    make_developer(factory)
    login(client, lawyer.email)

    denied = client.get(
        "/app/projects/partner?tab=team&month=2026-11",
        follow_redirects=False,
    )
    assert denied.status_code == 303, denied.text
    query = parse_qs(urlsplit(denied.headers["location"]).query)
    assert query["tab"] == ["contracts"]

    page = client.get("/app/projects/partner?tab=contracts&month=2026-11")
    assert page.status_code == 200, page.text
    assert "Договоры" in page.text
    assert "Время и флаги" not in page.text
    assert "Деньги" not in page.text


def test_contract_ui_upload_signed_and_xss(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(
        factory,
        participant_id="dev2",
        name="<script>alert(1)</script>",
    )
    login(client, director.email)
    csrf = api_csrf(client)

    created = create_contract(client, csrf, participant_id="dev2")
    assert created.status_code == 303, created.text
    cid = contract_id(factory)

    sent = client.post(
        f"/app/contracts/{cid}/send",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert sent.status_code == 303, sent.text

    uploaded = client.post(
        f"/app/contracts/{cid}/signed",
        data={"csrf_token": csrf},
        files={"file": ("signed.pdf", PDF, "application/pdf")},
        follow_redirects=False,
    )
    assert uploaded.status_code == 303, uploaded.text

    card = client.get(f"/app/contracts/{cid}")
    assert card.status_code == 200, card.text
    assert "Подписан" in card.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in card.text
    assert "<script>alert(1)</script>" not in card.text

    registry = client.get("/app/projects/partner?tab=contracts&month=2026-11")
    assert registry.status_code == 200, registry.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in registry.text
    assert "<script>alert(1)</script>" not in registry.text


def test_developer_cannot_open_project_contracts_tab(client, legal_ready, factory):
    developer = make_developer(factory)
    login(client, developer.email)

    redirect = client.get(
        "/app/projects/partner?tab=contracts&month=2026-11",
        follow_redirects=False,
    )
    assert redirect.status_code == 303, redirect.text
    query = parse_qs(urlsplit(redirect.headers["location"]).query)
    assert query["tab"] == ["overview"]

    page = client.get(redirect.headers["location"])
    assert page.status_code == 200, page.text
    assert "Договоров пока нет" not in page.text
    assert "Создать договор" not in page.text


def test_contract_create_requires_csrf(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(factory)
    login(client, director.email)

    denied = client.post(
        "/app/projects/partner/contracts",
        data=dict(CONTRACT_FORM),
        follow_redirects=False,
    )
    assert denied.status_code == 403, denied.text
    with factory() as s:
        assert s.scalars(select(models.Contract)).all() == []
