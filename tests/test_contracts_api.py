"""Cookie-JSON API договоров `/v1/contracts` и `/v1/me/documents` (Фаза 4).

Хелперы входа скопированы локально из `tests/test_phase3_api.py`, чтобы не
менять чужой тестовый модуль. Фикстура `legal_ready` уже есть в conftest.
"""
from __future__ import annotations

import pathlib

from sqlalchemy import select

from partner_server import auth, contracts, models

PASSWORD = "strong-pass-1"
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"

MIN_CONTRACT_DATA = {
    "organization": "ООО ФОНИИ",
    "legal_entity": "ООО",
    "jurisdiction": "РФ",
    "payment_terms": "ежемесячно",
    "tax_terms": "НДФЛ",
    "fixation_terms": "по снапшоту",
    "appendix_ref": "A-1",
}


# ---------- хелперы входа (как в test_phase3_api.py) ----------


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


# ---------- хелперы ролей и данных ----------


def make_director(factory, *, email: str = "director@example.com"):
    user = make_user(factory, email=email, name="Директор")
    make_membership(factory, user.user_id, role="director")
    return user


def make_lawyer(factory, *, email: str = "lawyer@example.com"):
    user = make_user(factory, email=email, name="Юрист")
    make_membership(factory, user.user_id, role="lawyer")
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
        if s.get(models.ProjectMember, f"pm-{participant_id}") is None:
            s.add(
                models.ProjectMember(
                    member_id=f"pm-{participant_id}",
                    project_id="partner",
                    participant_id=participant_id,
                    role="developer",
                    created_at=auth.now_iso(),
                )
            )
        s.commit()
    return user


def create_contract(client, csrf, **overrides):
    payload = {
        "project_id": "partner",
        "participant_id": "dev1",
        "kind": "contract",
        "data": dict(MIN_CONTRACT_DATA),
    }
    payload.update(overrides)
    return client.post(
        "/v1/contracts", json=payload, headers={"X-CSRF-Token": csrf}
    )


def send_contract(client, csrf, contract_id):
    return client.post(
        f"/v1/contracts/{contract_id}/send",
        headers={"X-CSRF-Token": csrf},
    )


def upload_signed(client, csrf, contract_id, *, content=PDF, name="signed.pdf"):
    return client.post(
        f"/v1/contracts/{contract_id}/signed",
        files={"file": (name, content, "application/pdf")},
        headers={"X-CSRF-Token": csrf},
    )


def audit_actions(factory):
    with factory() as s:
        return list(
            s.scalars(
                select(models.AuditLog).order_by(models.AuditLog.ts)
            ).all()
        )


def event_types(factory, contract_id):
    with factory() as s:
        return [
            row.type
            for row in s.scalars(
                select(models.ContractEvent)
                .where(models.ContractEvent.contract_id == contract_id)
                .order_by(
                    models.ContractEvent.created_at,
                    models.ContractEvent.event_id,
                )
            ).all()
        ]


# ---------- сценарии ----------


def test_contract_api_requires_csrf_and_roles(client, factory):
    director = make_director(factory)
    login(client, director.email)
    no_csrf = client.post(
        "/v1/contracts",
        json={
            "project_id": "partner",
            "participant_id": "dev1",
            "kind": "contract",
            "data": dict(MIN_CONTRACT_DATA),
        },
    )
    assert no_csrf.status_code == 403, no_csrf.text
    assert no_csrf.json()["detail"]["code"] == "csrf_missing"

    accountant = make_user(factory, email="accountant@example.com", name="Бухгалтер")
    make_membership(factory, accountant.user_id, role="accountant")
    login(client, accountant.email)
    denied = client.get("/v1/contracts")
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["code"] == "role_denied"

    lawyer = make_lawyer(factory)
    login(client, lawyer.email)
    allowed = client.get("/v1/contracts")
    assert allowed.status_code == 200, allowed.text
    assert "contracts" in allowed.json()


def test_contract_api_create_list_send_remind(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(factory, participant_id="dev1")
    login(client, director.email)
    csrf = api_csrf(client)

    created = create_contract(client, csrf)
    assert created.status_code == 201, created.text
    contract = created.json()
    assert contract["status"] == "draft"
    assert contract["kind"] == "contract"
    contract_id = contract["contract_id"]

    listed = client.get("/v1/contracts", params={"project_id": "partner"})
    assert listed.status_code == 200, listed.text
    assert contract_id in {
        row["contract_id"] for row in listed.json()["contracts"]
    }
    assert (
        client.get("/v1/contracts", params={"status": "bogus"}).status_code
        == 422
    )

    sent = send_contract(client, csrf, contract_id)
    assert sent.status_code == 200, sent.text
    assert sent.json()["status"] == "sent"
    with factory() as s:
        assert s.scalars(
            select(models.Notification).where(
                models.Notification.kind == "contract_sent"
            )
        ).one() is not None

    reminded = client.post(
        f"/v1/contracts/{contract_id}/remind",
        headers={"X-CSRF-Token": csrf},
    )
    assert reminded.status_code == 200, reminded.text
    with factory() as s:
        assert s.scalars(
            select(models.Notification).where(
                models.Notification.kind == "contract_reminder"
            )
        ).one() is not None

    resent = send_contract(client, csrf, contract_id)
    assert resent.status_code == 200, resent.text
    assert resent.json()["status"] == "sent"
    assert "resent" in event_types(factory, contract_id)
    assert any(
        entry.action == "contract.resent" for entry in audit_actions(factory)
    )


def test_contract_api_tenant_isolation(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(factory, participant_id="dev1")
    login(client, director.email)
    csrf = api_csrf(client)

    created = create_contract(client, csrf)
    assert created.status_code == 201, created.text
    own_id = created.json()["contract_id"]

    with factory() as s:
        s.add(models.Tenant(tenant_id="rival", name="Чужая компания"))
        s.add(
            models.Project(
                project_id="rival-project",
                tenant_id="rival",
                name="Чужой проект",
                timezone="Europe/Moscow",
            )
        )
        s.add(
            models.Participant(
                participant_id="rival-dev",
                tenant_id="rival",
                display_name="Чужой разработчик",
            )
        )
        s.add(
            models.Contract(
                contract_id="cnt-rival",
                tenant_id="rival",
                project_id="rival-project",
                participant_id="rival-dev",
                kind="contract",
                status="draft",
                template_version="2.0",
                created_by="user:rival",
                created_at=auth.now_iso(),
                updated_at=auth.now_iso(),
            )
        )
        s.commit()

    assert (
        client.get(
            "/v1/contracts", params={"project_id": "rival-project"}
        ).status_code
        == 404
    )
    assert send_contract(client, csrf, "cnt-rival").status_code == 404
    assert (
        client.get("/v1/contracts/cnt-rival/file", params={"variant": "draft"})
        .status_code
        == 404
    )

    tenant_list = client.get("/v1/contracts")
    assert tenant_list.status_code == 200, tenant_list.text
    ids = {row["contract_id"] for row in tenant_list.json()["contracts"]}
    assert ids == {own_id}
    assert "cnt-rival" not in ids

    incidents = [
        entry
        for entry in audit_actions(factory)
        if entry.action == "incident.cross_tenant_denied"
    ]
    assert len(incidents) >= 2
    assert {entry.entity for entry in incidents} >= {"projects", "contracts"}


def test_contract_api_audit_actions(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(factory, participant_id="dev1")
    login(client, director.email)
    csrf = api_csrf(client)

    created = create_contract(client, csrf)
    assert created.status_code == 201, created.text
    contract_id = created.json()["contract_id"]
    assert send_contract(client, csrf, contract_id).status_code == 200
    uploaded = upload_signed(client, csrf, contract_id)
    assert uploaded.status_code == 200, uploaded.text

    entries = {
        entry.action: entry
        for entry in audit_actions(factory)
        if entry.action in {"contract.create", "contract.send", "contract.signed"}
    }
    assert set(entries) == {"contract.create", "contract.send", "contract.signed"}
    for entry in entries.values():
        assert entry.tenant_id == "fonii"
        assert entry.project_id == "partner"
        assert entry.actor == f"user:{director.user_id}"
    assert entries["contract.create"].new_value["status"] == "draft"
    assert entries["contract.signed"].new_value["status"] == "signed"


def test_contract_api_upload_signed_and_download(client, legal_ready, factory):
    director = make_director(factory)
    make_developer(factory, participant_id="dev1")
    login(client, director.email)
    csrf = api_csrf(client)

    first = create_contract(client, csrf)
    assert first.status_code == 201, first.text
    first_id = first.json()["contract_id"]
    assert send_contract(client, csrf, first_id).status_code == 200

    draft = client.get(
        f"/v1/contracts/{first_id}/file", params={"variant": "draft"}
    )
    assert draft.status_code == 200, draft.text
    assert draft.headers["content-type"] == "application/pdf"
    assert draft.content.startswith(b"%PDF-")
    assert draft.headers["cache-control"] == "no-store"
    assert draft.headers["x-content-type-options"] == "nosniff"
    with factory() as s:
        assert s.get(models.Contract, first_id).status == "sent"

    signed = upload_signed(client, csrf, first_id)
    assert signed.status_code == 200, signed.text
    assert signed.json()["status"] == "signed"

    download = client.get(
        f"/v1/contracts/{first_id}/file", params={"variant": "signed"}
    )
    assert download.status_code == 200, download.text
    assert download.headers["content-type"] == "application/pdf"
    assert download.content == PDF

    repeated = upload_signed(client, csrf, first_id)
    assert repeated.status_code == 409, repeated.text
    assert repeated.json()["detail"]["code"] == "contract_already_signed"

    second = create_contract(client, csrf)
    assert second.status_code == 201, second.text
    second_id = second.json()["contract_id"]
    assert send_contract(client, csrf, second_id).status_code == 200
    not_pdf = upload_signed(
        client, csrf, second_id, content=b"not a pdf"
    )
    assert not_pdf.status_code == 422, not_pdf.text
    assert not_pdf.json()["detail"]["code"] == "contract_file_not_pdf"


def test_me_documents_only_own_and_marks_viewed(client, legal_ready, factory):
    director = make_director(factory)
    developer = make_developer(factory, participant_id="dev1")
    make_developer(
        factory, participant_id="dev2", email="dev2@example.com", name="Второй"
    )
    login(client, director.email)
    csrf = api_csrf(client)

    own_ids = []
    for participant_id in ("dev1", "dev1"):
        created = create_contract(
            client, csrf, participant_id=participant_id
        )
        assert created.status_code == 201, created.text
        own_ids.append(created.json()["contract_id"])
        assert (
            send_contract(client, csrf, own_ids[-1]).status_code == 200
        )

    foreign = create_contract(client, csrf, participant_id="dev2")
    assert foreign.status_code == 201, foreign.text
    foreign_id = foreign.json()["contract_id"]
    assert send_contract(client, csrf, foreign_id).status_code == 200

    login(client, developer.email)
    csrf = api_csrf(client)

    documents = client.get("/v1/me/documents")
    assert documents.status_code == 200, documents.text
    ids = {row["contract_id"] for row in documents.json()["documents"]}
    assert ids == set(own_ids)
    assert foreign_id not in ids

    denied = client.get(
        f"/v1/me/documents/{foreign_id}/file", params={"variant": "draft"}
    )
    assert denied.status_code == 404, denied.text
    assert any(
        entry.action == "access.denied" and entry.entity == "contracts"
        for entry in audit_actions(factory)
    )

    viewed = client.get(
        f"/v1/me/documents/{own_ids[0]}/file", params={"variant": "draft"}
    )
    assert viewed.status_code == 200, viewed.text
    assert viewed.headers["content-type"] == "application/pdf"
    with factory() as s:
        assert s.get(models.Contract, own_ids[0]).status == "viewed"
    assert "viewed" in event_types(factory, own_ids[0])

    signed = client.post(
        f"/v1/me/documents/{own_ids[0]}/signed",
        files={"file": ("signed.pdf", PDF, "application/pdf")},
        headers={"X-CSRF-Token": csrf},
    )
    assert signed.status_code == 200, signed.text
    assert signed.json()["status"] == "signed"

    declined = client.post(
        f"/v1/me/documents/{own_ids[1]}/decline",
        json={"reason": "не согласен с условиями"},
        headers={"X-CSRF-Token": csrf},
    )
    assert declined.status_code == 200, declined.text
    assert declined.json()["status"] == "declined"
    assert declined.json()["has_signed_file"] is False


def test_me_document_failed_download_does_not_mark_viewed(
    client, legal_ready, factory
):
    director = make_director(factory)
    developer = make_developer(factory, participant_id="dev1")
    login(client, director.email)
    csrf = api_csrf(client)

    created = create_contract(client, csrf)
    assert created.status_code == 201, created.text
    contract_id = created.json()["contract_id"]
    assert send_contract(client, csrf, contract_id).status_code == 200

    with factory() as s:
        document = contracts.draft_document(
            s, s.get(models.Contract, contract_id)
        )
    pathlib.Path(document.pdf_path).unlink()

    login(client, developer.email)
    missing = client.get(
        f"/v1/me/documents/{contract_id}/file", params={"variant": "draft"}
    )
    assert missing.status_code == 404, missing.text
    with factory() as s:
        assert s.get(models.Contract, contract_id).status == "sent"
    assert [
        entry
        for entry in audit_actions(factory)
        if entry.action == "contract.viewed"
        and entry.entity_id == contract_id
    ] == []


def test_file_routes_apply_expiry_before_response(
    client, legal_ready, factory
):
    director = make_director(factory)
    developer = make_developer(factory, participant_id="dev1")
    login(client, director.email)
    csrf = api_csrf(client)

    manager_contract = create_contract(client, csrf)
    assert manager_contract.status_code == 201, manager_contract.text
    manager_id = manager_contract.json()["contract_id"]
    assert send_contract(client, csrf, manager_id).status_code == 200

    developer_contract = create_contract(client, csrf)
    assert developer_contract.status_code == 201, developer_contract.text
    developer_id = developer_contract.json()["contract_id"]
    assert send_contract(client, csrf, developer_id).status_code == 200

    with factory() as s:
        for cid in (manager_id, developer_id):
            s.get(models.Contract, cid).expires_at = (
                "2000-01-01T00:00:00+00:00"
            )
        s.commit()

    manager_file = client.get(
        f"/v1/contracts/{manager_id}/file", params={"variant": "draft"}
    )
    assert manager_file.status_code == 200, manager_file.text
    with factory() as s:
        assert s.get(models.Contract, manager_id).status == "expired"

    login(client, developer.email)
    developer_file = client.get(
        f"/v1/me/documents/{developer_id}/file",
        params={"variant": "draft"},
    )
    assert developer_file.status_code == 200, developer_file.text
    assert developer_file.headers["content-type"] == "application/pdf"
    with factory() as s:
        assert s.get(models.Contract, developer_id).status == "expired"
    events = event_types(factory, developer_id)
    assert "expired" in events
    assert "viewed" not in events


def test_me_documents_forbidden_for_manager(client, factory):
    director = make_director(factory)
    login(client, director.email)
    forbidden = client.get("/v1/me/documents")
    assert forbidden.status_code == 403, forbidden.text
    assert forbidden.json()["detail"]["code"] == "role_denied"

    lonely = make_user(factory, email="lonely@example.com", name="Без карточки")
    make_membership(factory, lonely.user_id, role="developer")
    login(client, lonely.email)
    empty = client.get("/v1/me/documents")
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"documents": []}
