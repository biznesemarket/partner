"""UI Фазы 4, Task 7: вкладка «Договоры» и карточка договора.

Хелперы входа скопированы из `tests/test_phase3_ui.py`, чтобы не менять
чужой тестовый модуль. Фикстура `legal_ready` уже есть в conftest.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from partner_server import auth, contracts, models, projects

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


def contract_status(factory, cid: str) -> str:
    with factory() as s:
        return s.get(models.Contract, cid).status


def expire_contract_row(factory, cid: str) -> None:
    with factory() as s:
        row = s.get(models.Contract, cid)
        row.expires_at = "2000-01-01T00:00:00+00:00"
        s.commit()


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
    assert query["saved"] == ["1"]
    assert "created" not in query

    landing = client.get(created.headers["location"])
    assert landing.status_code == 200, landing.text
    assert "Проект создан." not in landing.text
    assert landing.text.count("Договор создан.") == 1

    cid = contract_id(factory)
    assert contract_status(factory, cid) == "draft"

    registry = client.get("/app/projects/partner?tab=contracts&month=2026-11")
    assert registry.status_code == 200, registry.text
    assert "Черновик" in registry.text

    sent = client.post(
        f"/app/contracts/{cid}/send",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert sent.status_code == 303, sent.text
    assert contract_status(factory, cid) == "sent"

    card = client.get(f"/app/contracts/{cid}")
    assert card.status_code == 200, card.text
    assert ">Отправлен</span>" in card.text
    assert "История" in card.text
    assert "sent" in card.text

    file = client.get(
        f"/app/contracts/{cid}/file", params={"variant": "draft"}
    )
    assert file.status_code == 200, file.text
    assert file.headers["content-type"].startswith("application/pdf")


def test_contract_card_expires_overdue_contract(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(factory)
    login(client, director.email)
    csrf = api_csrf(client)

    created = create_contract(client, csrf)
    assert created.status_code == 303, created.text
    cid = contract_id(factory)
    sent = client.post(
        f"/app/contracts/{cid}/send",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert sent.status_code == 303, sent.text
    assert contract_status(factory, cid) == "sent"

    expire_contract_row(factory, cid)
    card = client.get(f"/app/contracts/{cid}")
    assert card.status_code == 200, card.text
    assert ">Истёк</span>" in card.text
    assert contract_status(factory, cid) == "expired"


def test_owner_draft_download_expires_without_500(
    client, legal_ready, factory
):
    director = make_director(factory)
    developer = make_developer(factory)
    login(client, director.email)
    csrf = api_csrf(client)

    created = create_contract(client, csrf)
    assert created.status_code == 303, created.text
    cid = contract_id(factory)
    sent = client.post(
        f"/app/contracts/{cid}/send",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert sent.status_code == 303, sent.text
    expire_contract_row(factory, cid)

    login(client, developer.email)
    card = client.get(f"/app/contracts/{cid}")
    assert card.status_code == 200, card.text
    assert "Мои документы" in card.text
    assert "К реестру" not in card.text

    file = client.get(
        f"/app/contracts/{cid}/file", params={"variant": "draft"}
    )
    assert file.status_code == 200, file.text
    assert file.headers["content-type"].startswith("application/pdf")
    assert contract_status(factory, cid) == "expired"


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
    assert contract_status(factory, cid) == "draft"

    sent = client.post(
        f"/app/contracts/{cid}/send",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert sent.status_code == 303, sent.text
    assert contract_status(factory, cid) == "sent"

    uploaded = client.post(
        f"/app/contracts/{cid}/signed",
        data={"csrf_token": csrf},
        files={"file": ("signed.pdf", PDF, "application/pdf")},
        follow_redirects=False,
    )
    assert uploaded.status_code == 303, uploaded.text
    assert contract_status(factory, cid) == "signed"

    card = client.get(f"/app/contracts/{cid}")
    assert card.status_code == 200, card.text
    assert ">Подписан</span>" in card.text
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


def contract_for_participant(factory, participant_id: str) -> models.Contract:
    with factory() as s:
        return s.scalars(
            select(models.Contract).where(
                models.Contract.participant_id == participant_id
            )
        ).one()


def add_foreign_contract(factory) -> str:
    """Договор другой компании для проверки изоляции."""
    with factory() as s:
        s.add(models.Tenant(tenant_id="other", name="Чужая компания"))
        s.add(
            models.Project(
                project_id="other-proj",
                tenant_id="other",
                name="Секретный проект",
                timezone="Europe/Moscow",
                forge="github",
                repo="other/secret",
            )
        )
        s.add(
            models.Participant(
                participant_id="dev-other",
                tenant_id="other",
                display_name="Чужой",
            )
        )
        s.add(
            models.Contract(
                contract_id="cnt-foreign",
                tenant_id="other",
                project_id="other-proj",
                participant_id="dev-other",
                kind="amendment",
                status="sent",
                template_version="2.0",
                created_by="user:other",
                created_at=auth.now_iso(),
                updated_at=auth.now_iso(),
            )
        )
        s.commit()
    return "cnt-foreign"


def send_contract(client, csrf: str, cid: str):
    return client.post(
        f"/app/contracts/{cid}/send",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )


def event_types(factory, cid: str) -> list[str]:
    with factory() as s:
        return list(
            s.scalars(
                select(models.ContractEvent.type).where(
                    models.ContractEvent.contract_id == cid
                )
            ).all()
        )


def audit_entries(factory, *, entity: str, entity_id: str):
    with factory() as s:
        return list(
            s.scalars(
                select(models.AuditLog).where(
                    models.AuditLog.entity == entity,
                    models.AuditLog.entity_id == entity_id,
                )
            ).all()
        )


def test_developer_documents_lists_only_own(client, legal_ready, factory):
    director = make_director(factory)
    developer = make_developer(factory, participant_id="dev1")
    make_developer(
        factory,
        participant_id="dev2",
        email="dev2@example.com",
        name="Второй разработчик",
    )
    login(client, director.email)
    csrf = api_csrf(client)

    own = create_contract(client, csrf, participant_id="dev1")
    assert own.status_code == 303, own.text
    foreign = create_contract(client, csrf, participant_id="dev2")
    assert foreign.status_code == 303, foreign.text

    own_contract = contract_for_participant(factory, "dev1")
    foreign_contract = contract_for_participant(factory, "dev2")
    assert send_contract(client, csrf, own_contract.contract_id).status_code == 303
    assert (
        send_contract(client, csrf, foreign_contract.contract_id).status_code
        == 303
    )
    add_foreign_contract(factory)

    login(client, developer.email)
    page = client.get("/app/documents")
    assert page.status_code == 200, page.text
    assert "Документы" in page.text
    assert "Договоры и дополнения по вашим проектам" in page.text
    assert own_contract.contract_id in page.text
    assert foreign_contract.contract_id not in page.text
    assert "Секретный проект" not in page.text
    assert "Дополнение" not in page.text
    for word in ("Ставка", "Оценка", "Vmax"):
        assert word not in page.text


def test_developer_download_marks_viewed_and_upload_signed(
    client, legal_ready, factory
):
    director = make_director(factory)
    developer = make_developer(factory, participant_id="dev1")
    login(client, director.email)
    csrf = api_csrf(client)
    created = create_contract(client, csrf, participant_id="dev1")
    assert created.status_code == 303, created.text
    cid = contract_id(factory)
    assert send_contract(client, csrf, cid).status_code == 303
    assert contract_status(factory, cid) == "sent"

    login(client, developer.email)
    file = client.get(
        f"/app/documents/{cid}/file", params={"variant": "draft"}
    )
    assert file.status_code == 200, file.text
    assert file.headers["content-type"].startswith("application/pdf")
    assert contract_status(factory, cid) == "viewed"
    assert "viewed" in event_types(factory, cid)

    csrf = api_csrf(client)
    uploaded = client.post(
        f"/app/documents/{cid}/signed",
        data={"csrf_token": csrf},
        files={"file": ("signed.pdf", PDF, "application/pdf")},
        follow_redirects=False,
    )
    assert uploaded.status_code == 303, uploaded.text
    assert uploaded.headers["location"].startswith("/app/documents")
    assert contract_status(factory, cid) == "signed"
    with factory() as s:
        row = s.get(models.Contract, cid)
        assert row.signed_file
        signed = contracts.signed_path(row)
    assert signed.exists()


def test_developer_declines_and_cannot_touch_foreign(
    client, legal_ready, factory
):
    director = make_director(factory)
    developer = make_developer(factory, participant_id="dev1")
    make_developer(
        factory,
        participant_id="dev2",
        email="dev2@example.com",
        name="Второй разработчик",
    )
    login(client, director.email)
    csrf = api_csrf(client)
    created = create_contract(client, csrf, participant_id="dev1")
    assert created.status_code == 303, created.text
    cid = contract_id(factory)
    assert send_contract(client, csrf, cid).status_code == 303

    same_tenant = create_contract(client, csrf, participant_id="dev2")
    assert same_tenant.status_code == 303, same_tenant.text
    other_same_id = contract_for_participant(factory, "dev2").contract_id
    assert (
        send_contract(client, csrf, other_same_id).status_code == 303
    )
    other_id = add_foreign_contract(factory)

    login(client, developer.email)
    csrf = api_csrf(client)
    declined = client.post(
        f"/app/documents/{cid}/decline",
        data={"csrf_token": csrf, "reason": "Условия не согласованы"},
        follow_redirects=False,
    )
    assert declined.status_code == 303, declined.text
    assert contract_status(factory, cid) == "declined"

    card = client.get(f"/app/contracts/{cid}")
    assert card.status_code == 200, card.text
    assert "Причина отказа" in card.text
    assert "Условия не согласованы" in card.text
    documents = client.get("/app/documents")
    assert documents.status_code == 200, documents.text
    assert "Условия не согласованы" in documents.text

    same_file = client.get(
        f"/app/documents/{other_same_id}/file", params={"variant": "draft"}
    )
    assert same_file.status_code == 404, same_file.text
    same_decline = client.post(
        f"/app/documents/{other_same_id}/decline",
        data={"csrf_token": csrf, "reason": "Чужой договор"},
        follow_redirects=False,
    )
    assert same_decline.status_code == 404, same_decline.text
    assert contract_status(factory, other_same_id) == "sent"
    denials = [
        entry
        for entry in audit_entries(
            factory, entity="contracts", entity_id=other_same_id
        )
        if entry.action == "access.denied"
    ]
    assert len(denials) == 2
    for entry in denials:
        assert (entry.meta or {}).get("reason") == "contract_not_owned"

    foreign = client.get(
        f"/app/documents/{other_id}/file", params={"variant": "draft"}
    )
    assert foreign.status_code == 404, foreign.text

    login(client, director.email)
    denied = client.get("/app/documents")
    assert denied.status_code == 403, denied.text


def test_documents_empty_state(client, legal_ready, factory):
    developer = make_developer(factory, participant_id="dev1")
    login(client, developer.email)
    page = client.get("/app/documents")
    assert page.status_code == 200, page.text
    assert "Документов пока нет" in page.text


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


def test_director_creates_amendment_from_ui(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(factory)
    login(client, director.email)
    csrf = api_csrf(client)

    payload = {
        **CONTRACT_FORM,
        "kind": "amendment",
        "effective_from": "2026-12-01",
        "valuation_rub": "10000000",
        "reason": "смена ставки",
        "approved_by": "директор",
        "csrf_token": csrf,
    }
    created = client.post(
        "/app/projects/partner/contracts",
        data=payload,
        follow_redirects=False,
    )
    assert created.status_code == 303, created.text

    with factory() as s:
        contract = s.scalars(select(models.Contract)).one()
        assert contract.kind == "amendment"
        document = contracts.draft_document(s, contract)
        assert document is not None
        assert document.data_json["effective_from"] == "2026-12-01"
        assert document.data_json["valuation_rub"] == "10000000"
        assert document.data_json["reason"] == "смена ставки"
        assert document.data_json["approved_by"] == "директор"


def test_contract_create_rejects_foreign_and_inactive_participants(
    client, legal_ready, factory
):
    director = make_director(factory)
    make_developer(factory)
    with factory() as s:
        s.add(models.Tenant(tenant_id="other", name="Чужая компания"))
        s.add(
            models.Participant(
                participant_id="dev-foreign",
                tenant_id="other",
                display_name="Чужой",
            )
        )
        s.add(
            models.Participant(
                participant_id="dev-inactive",
                tenant_id="fonii",
                display_name="Неактивный",
                status="paused",
            )
        )
        s.add(
            models.ProjectMember(
                member_id="pm-dev-inactive",
                project_id="partner",
                participant_id="dev-inactive",
                role="developer",
                created_at=auth.now_iso(),
            )
        )
        s.commit()

    login(client, director.email)
    csrf = api_csrf(client)
    for participant_id in ("dev-foreign", "dev-inactive"):
        denied = create_contract(
            client, csrf, participant_id=participant_id
        )
        assert denied.status_code == 404, denied.text
        denials = [
            entry
            for entry in audit_entries(
                factory, entity="people", entity_id=participant_id
            )
            if entry.action == "access.denied"
        ]
        assert denials, participant_id
    with factory() as s:
        assert s.scalars(select(models.Contract)).all() == []


def test_archived_project_blocks_contract_mutations(
    client, legal_ready, factory
):
    director = make_director(factory)
    make_developer(factory)
    login(client, director.email)
    csrf = api_csrf(client)

    created = create_contract(client, csrf)
    assert created.status_code == 303, created.text
    cid = contract_id(factory)
    assert send_contract(client, csrf, cid).status_code == 303

    with factory() as s:
        project = s.get(models.Project, "partner")
        project.archived_at = auth.now_iso()
        s.commit()

    for response in (
        create_contract(client, csrf),
        send_contract(client, csrf, cid),
        client.post(
            f"/app/contracts/{cid}/remind",
            data={"csrf_token": csrf},
            follow_redirects=False,
        ),
        client.post(
            f"/app/contracts/{cid}/signed",
            data={"csrf_token": csrf},
            files={"file": ("signed.pdf", PDF, "application/pdf")},
            follow_redirects=False,
        ),
    ):
        assert response.status_code == 409, response.text
        assert "Проект в архиве" in response.text

    assert contract_status(factory, cid) == "sent"
    with factory() as s:
        assert len(s.scalars(select(models.Contract)).all()) == 1

    tab = client.get("/app/projects/partner?tab=contracts&month=2026-11")
    assert tab.status_code == 200, tab.text
    assert "Создание договоров в архиве недоступно." in tab.text
    assert 'action="/app/projects/partner/contracts"' not in tab.text
    assert f"/app/contracts/{cid}/send" not in tab.text
    assert f"/app/contracts/{cid}/remind" not in tab.text

    card = client.get(f"/app/contracts/{cid}")
    assert card.status_code == 200, card.text
    assert "Проект в архиве" in card.text
    assert f"/app/contracts/{cid}/send" not in card.text


def test_lawyer_navigation_reaches_contracts(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(factory)
    lawyer = make_lawyer(factory)
    login(client, director.email)
    csrf = api_csrf(client)
    created = create_contract(client, csrf)
    assert created.status_code == 303, created.text
    cid = contract_id(factory)

    login(client, lawyer.email)
    overview = client.get("/app")
    assert overview.status_code == 200, overview.text
    assert 'href="/app/legal"' in overview.text
    assert 'href="/app/documents"' not in overview.text
    assert "Договоры" in overview.text
    assert '<p class="stat__value">1</p>' in overview.text

    registry = client.get("/app/legal")
    assert registry.status_code == 200, registry.text
    assert cid in registry.text
    assert "Партнер" in registry.text
    assert f'href="/app/contracts/{cid}"' in registry.text

    project_tab = client.get(
        "/app/projects/partner?tab=contracts&month=2026-11"
    )
    assert project_tab.status_code == 200, project_tab.text
    assert cid in project_tab.text
