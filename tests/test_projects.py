"""Фаза 2 ролевых кабинетов, Task 1: схема проектов и участников.

Проверяем ограничения БД: уникальность name_key в tenant, привязку
participant к user, состав команды проекта и CheckConstraint ролей.
Хелперы входа скопированы локально из tests/test_auth.py (его не меняем),
чтобы следующие задачи Фазы 2 могли использовать их без правки test_auth.
"""
from __future__ import annotations

import hashlib
import json
import re

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from partner_server import auth, models, notify, people, projects
from partner_server.config import settings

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


@pytest.fixture()
def captured_email(monkeypatch):
    """SMTP «настроен», письмо перехвачено; в БД сырой токен не сохраняется."""
    sent: dict[str, str] = {}

    def fake_send(sess, notification):
        sent["recipient"] = notification.recipient
        sent["text"] = notification.text or ""

    monkeypatch.setitem(notify._SENDERS, "email", fake_send)
    old_host = settings.smtp_host
    object.__setattr__(settings, "smtp_host", "smtp.test")
    try:
        yield sent
    finally:
        object.__setattr__(settings, "smtp_host", old_host)


# ---------- схема ----------


def test_project_schema_defaults_and_unique_name_key(factory):
    with factory() as s:
        s.add(models.Tenant(tenant_id="t1", name="T1"))
        s.add(
            models.Project(
                project_id="p1",
                tenant_id="t1",
                name="Альфа",
                name_key="альфа",
            )
        )
        s.commit()
        project = s.get(models.Project, "p1")
        assert project.description == ""
        assert project.currency == "RUB"
        assert project.archived_at is None

        s.add(
            models.Project(
                project_id="p2",
                tenant_id="t1",
                name="Альфа 2",
                name_key="альфа",
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()


def test_participant_user_unique_per_tenant(factory):
    user = make_user(factory, email="link@example.com")
    with factory() as s:
        s.add(models.Tenant(tenant_id="t1", name="T1"))
        s.add(models.Tenant(tenant_id="t2", name="T2"))
        s.add(
            models.Participant(
                participant_id="pa1",
                tenant_id="t1",
                display_name="A",
                user_id=user.user_id,
            )
        )
        s.commit()

        s.add(
            models.Participant(
                participant_id="pa2",
                tenant_id="t1",
                display_name="B",
                user_id=user.user_id,
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

    with factory() as s:
        s.add(
            models.Participant(
                participant_id="pa3",
                tenant_id="t2",
                display_name="C",
                user_id=user.user_id,
            )
        )
        s.commit()


def test_project_member_unique_and_role_check(factory):
    with factory() as s:
        s.add(
            models.Participant(
                participant_id="dev2", tenant_id="fonii", display_name="Второй"
            )
        )
        s.add(
            models.ProjectMember(
                member_id="pm1",
                project_id="partner",
                participant_id="dev1",
                role="developer",
                created_at=auth.now_iso(),
            )
        )
        s.commit()

        s.add(
            models.ProjectMember(
                member_id="pm2",
                project_id="partner",
                participant_id="dev1",
                role="lawyer",
                created_at=auth.now_iso(),
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

        s.add(
            models.ProjectMember(
                member_id="pm3",
                project_id="partner",
                participant_id="dev2",
                role="owner",
                created_at=auth.now_iso(),
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()


# ---------- люди и приглашения (Task 2) ----------


def test_create_person_and_list(factory):
    with factory() as s:
        person = people.create_person(
            s, tenant_id="fonii", display_name="  Иван  ", actor="user:u1"
        )
        assert person.display_name == "Иван"
        rows = people.list_people(s, "fonii", q="Иван")
        assert [row.participant.participant_id for row in rows] == [
            person.participant_id
        ]
        assert rows[0].user is None and rows[0].project_count == 0


def test_ensure_participant_for_user_is_idempotent(factory):
    user = make_user(factory, email="linkable@example.com", name="Связанный")
    with factory() as s:
        first = people.ensure_participant_for_user(s, "fonii", user)
        second = people.ensure_participant_for_user(s, "fonii", user)
        assert first.participant_id == second.participant_id
        assert first.user_id == user.user_id
        assert first.display_name == "Связанный"


def test_invitation_acceptance_creates_participant(client, factory):
    with factory() as s:
        _, raw = auth.create_invitation(
            s, tenant_id="fonii", email="joiner@example.com", role="developer"
        )
    token = csrf_from(client, f"/app/invitations/{raw}")
    accepted = client.post(
        "/auth/invitations/accept",
        data={
            "token": raw,
            "name": "Присоединившийся",
            "password": PASSWORD,
            "password_confirm": PASSWORD,
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert accepted.status_code == 303, accepted.text

    with factory() as s:
        user = s.scalars(
            select(models.User).where(models.User.email == "joiner@example.com")
        ).first()
        assert user is not None
        participant = people.participant_for_user(s, "fonii", user.user_id)
        assert participant is not None
        assert participant.display_name == "Присоединившийся"


def test_invite_person_rejects_existing_member(factory):
    user = make_user(factory, email="member@example.com")
    make_membership(factory, user.user_id, role="director")
    with factory() as s:
        with pytest.raises(people.PeopleError) as err:
            people.invite_person(
                s,
                tenant_id="fonii",
                email=" Member@Example.com ",
                role="developer",
                name="Член",
                invited_by="user:u1",
                actor_role="director",
            )
        assert err.value.code == "already_member"
        assert err.value.status == 409
        invitations = s.scalars(
            select(models.Invitation).where(
                models.Invitation.email == "member@example.com"
            )
        ).all()
        assert invitations == []


def test_list_people_project_count_ignores_removed_and_archived(factory):
    with factory() as s:
        s.add(
            models.Project(
                project_id="p2", tenant_id="fonii", name="Второй",
                name_key="второй",
            )
        )
        s.add(
            models.Project(
                project_id="p3", tenant_id="fonii", name="Архивный",
                name_key="архивный", archived_at=auth.now_iso(),
            )
        )
        s.add(
            models.ProjectMember(
                member_id="pm-partner",
                project_id="partner",
                participant_id="dev1",
                role="developer",
                created_at=auth.now_iso(),
            )
        )
        s.add(
            models.ProjectMember(
                member_id="pm-removed",
                project_id="p2",
                participant_id="dev1",
                role="developer",
                created_at=auth.now_iso(),
                removed_at=auth.now_iso(),
            )
        )
        s.add(
            models.ProjectMember(
                member_id="pm-archived",
                project_id="p3",
                participant_id="dev1",
                role="developer",
                created_at=auth.now_iso(),
            )
        )
        s.commit()

        dev1 = next(
            row for row in people.list_people(s, "fonii")
            if row.participant.participant_id == "dev1"
        )
        assert dev1.project_count == 1


def test_ensure_participant_for_user_recovers_from_race(factory, monkeypatch):
    user = make_user(factory, email="race@example.com", name="Гонка")
    with factory() as s:
        s.add(
            models.Participant(
                participant_id="par-race",
                tenant_id="fonii",
                user_id=user.user_id,
                display_name="Уже есть",
            )
        )
        s.commit()

    real_lookup = people.participant_for_user
    calls = {"count": 0}

    def racing_lookup(db, tenant_id, user_id):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return real_lookup(db, tenant_id, user_id)

    monkeypatch.setattr(people, "participant_for_user", racing_lookup)

    with factory() as s:
        participant = people.ensure_participant_for_user(s, "fonii", user)
        assert participant.participant_id == "par-race"
        stored = s.scalars(
            select(models.Participant).where(
                models.Participant.tenant_id == "fonii",
                models.Participant.user_id == user.user_id,
            )
        ).all()
        assert len(stored) == 1
    assert calls["count"] >= 2


# ---------- домен проектов (Task 3) ----------

TASK3_START = "2026-12-01"


def make_tenant(factory, tenant_id: str, name: str | None = None) -> models.Tenant:
    with factory() as s:
        tenant = models.Tenant(tenant_id=tenant_id, name=name or tenant_id)
        s.add(tenant)
        s.commit()
    return tenant


def create_project_for(db, tenant, user, **overrides) -> models.Project:
    kwargs = {
        "tenant": tenant,
        "actor_user": user,
        "name": "Альфа",
        "rate_cents_per_hour": 50_000,
        "valuation_rub": 10_000_000,
        "start_date": TASK3_START,
        "daily_cap_hours": 16.0,
        "cash_share_pct": 0.0,
    }
    kwargs.update(overrides)
    return projects.create_project(db, **kwargs)


def count_projects(db, tenant_id: str) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(models.Project)
            .where(models.Project.tenant_id == tenant_id)
        )
        or 0
    )


def test_create_project_bootstraps_policy_rate_valuation_and_director(factory):
    tenant = make_tenant(factory, "acme")
    user = make_user(factory, email="director@acme.test", name="Директор")
    with factory() as db:
        project = create_project_for(db, tenant, user, name="  Альфа  ")

        assert project.name == "Альфа"
        assert project.name_key == "альфа"
        assert project.tenant_id == "acme"
        assert project.created_by == user.user_id
        assert project.created_at

        policy = db.scalars(
            select(models.Policy).where(models.Policy.project_id == project.project_id)
        ).one()
        assert policy.policy_version == 1
        expected_params = {
            "rate_rub_per_hour": 500,
            "valuation_rub": 10_000_000,
            "daily_cap_hours": 16.0,
            "cash_share_pct": 0.0,
            "currency": "RUB",
        }
        assert policy.params_json == expected_params
        expected_sha = hashlib.sha256(
            json.dumps(
                expected_params, sort_keys=True, ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        assert policy.sha256 == expected_sha

        rate = db.get(models.ProjectRate, (project.project_id, TASK3_START))
        assert rate is not None
        assert rate.value_cents == 50_000
        assert rate.reason == "создание проекта"
        assert rate.approved_by == "Директор"

        valuation = db.get(
            models.ProjectValuation, (project.project_id, TASK3_START)
        )
        assert valuation is not None
        assert valuation.value_rub == 10_000_000
        assert valuation.reason == "создание проекта"
        assert valuation.approved_by == "Директор"
        assert valuation.adr_ref == "ADR-0027"

        actor = people.participant_for_user(db, "acme", user.user_id)
        assert actor is not None
        members = db.scalars(
            select(models.ProjectMember).where(
                models.ProjectMember.project_id == project.project_id
            )
        ).all()
        assert [(m.participant_id, m.role) for m in members] == [
            (actor.participant_id, "director")
        ]

        entry = db.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "project.create",
                models.AuditLog.entity_id == project.project_id,
            )
        ).one()
        assert entry.tenant_id == "acme"
        assert entry.project_id == project.project_id
        assert entry.actor == f"user:{user.user_id}"
        assert entry.new_value["name"] == "Альфа"


def test_create_project_duplicate_name_case_insensitive(factory):
    tenant = make_tenant(factory, "acme")
    user = make_user(factory, email="duplicate@acme.test", name="Директор")
    with factory() as db:
        create_project_for(db, tenant, user, name="Альфа")
        with pytest.raises(projects.ProjectError) as err:
            create_project_for(db, tenant, user, name="  альфа  ")
        assert err.value.code == "project_name_conflict"
        assert err.value.status == 409
        assert count_projects(db, "acme") == 1


def test_create_project_validation_rolls_back(factory):
    tenant = make_tenant(factory, "acme")
    user = make_user(factory, email="invalid@acme.test", name="Директор")
    base = {
        "name": "Альфа",
        "rate_cents_per_hour": 50_000,
        "valuation_rub": 10_000_000,
        "start_date": TASK3_START,
    }
    cases = [
        ({"name": ""}, "project_name_invalid"),
        ({"name": "x" * 300}, "project_name_invalid"),
        ({"timezone": "Mars/Olympus"}, "project_timezone_invalid"),
        ({"currency": "rub"}, "project_currency_invalid"),
        ({"rate_cents_per_hour": 0}, "project_rate_invalid"),
        ({"rate_cents_per_hour": 50_050}, "project_rate_invalid"),
        ({"valuation_rub": 0}, "project_valuation_invalid"),
        ({"daily_cap_hours": 17}, "project_cap_invalid"),
        ({"cash_share_pct": 101}, "project_cash_invalid"),
        ({"start_date": "2026-13-40"}, "project_start_date_invalid"),
        ({"description": "d" * 2001}, "project_description_invalid"),
        ({"repo": "r" * 256}, "project_repo_invalid"),
        ({"forge": ""}, "project_forge_invalid"),
        ({"forge": "f" * 33}, "project_forge_invalid"),
    ]
    with factory() as db:
        for overrides, code in cases:
            kwargs = {**base, **overrides}
            with pytest.raises(projects.ProjectError) as err:
                create_project_for(db, tenant, user, **kwargs)
            assert err.value.code == code, kwargs
            assert err.value.status == 422
        assert count_projects(db, "acme") == 0


def test_create_project_rolls_back_when_member_missing(factory):
    tenant = make_tenant(factory, "atomic")
    user = make_user(factory, email="atomic@acme.test", name="Директор")
    with factory() as db:
        with pytest.raises(projects.ProjectError) as err:
            create_project_for(db, tenant, user, member_participant_ids=["missing"])
        assert err.value.code == "participant_not_found"
        assert err.value.status == 404
        assert count_projects(db, "atomic") == 0
        assert people.participant_for_user(db, "atomic", user.user_id) is None


def test_create_project_adds_selected_members_and_skips_duplicates(factory):
    user = make_user(factory, email="selected@fonii.test", name="Директор")
    with factory() as s:
        actor_participant = people.ensure_participant_for_user(s, "fonii", user)
        s.commit()
        actor_participant_id = actor_participant.participant_id
    tenant = models.Tenant(tenant_id="fonii", name="ООО ФОНИИ")
    with factory() as db:
        project = create_project_for(
            db,
            tenant,
            user,
            name="Команда",
            member_participant_ids=[actor_participant_id, "dev1", "dev1"],
        )
        members = db.scalars(
            select(models.ProjectMember).where(
                models.ProjectMember.project_id == project.project_id
            )
        ).all()
        assert len(members) == 2
        assert {(m.participant_id, m.role) for m in members} == {
            (actor_participant_id, "director"),
            ("dev1", "developer"),
        }


def test_create_project_rolls_back_when_audit_fails(factory, monkeypatch):
    tenant = make_tenant(factory, "audit")
    user = make_user(factory, email="audit-fail@acme.test", name="Директор")
    counted = (
        models.Project,
        models.Policy,
        models.ProjectRate,
        models.ProjectValuation,
        models.ProjectMember,
        models.Participant,
    )

    def boom(*args, **kwargs):
        raise RuntimeError("audit down")

    with factory() as db:
        before = {
            model: db.scalar(select(func.count()).select_from(model))
            for model in counted
        }
        monkeypatch.setattr(projects.audit, "add", boom)
        with pytest.raises(RuntimeError):
            create_project_for(db, tenant, user)
        after = {
            model: db.scalar(select(func.count()).select_from(model))
            for model in counted
        }
        assert after == before
        assert count_projects(db, "audit") == 0
        assert people.participant_for_user(db, "audit", user.user_id) is None


def test_project_members_are_blocked_on_archived_project(factory):
    tenant = make_tenant(factory, "acme")
    user = make_user(factory, email="archived@acme.test", name="Директор")
    with factory() as db:
        project = create_project_for(db, tenant, user)
        dev = people.create_person(
            db, tenant_id="acme", display_name="Разработчик", actor="user:u1"
        )
        projects.add_project_member(
            db, project, participant_id=dev.participant_id, role="developer",
            actor="user:u1",
        )
        projects.archive_project(db, project, actor="user:u1")

        with pytest.raises(projects.ProjectError) as err:
            projects.add_project_member(
                db, project, participant_id=dev.participant_id,
                role="developer", actor="user:u1",
            )
        assert err.value.code == "project_archived"
        assert err.value.status == 409

        with pytest.raises(projects.ProjectError) as err:
            projects.update_project_member(
                db, project, participant_id=dev.participant_id,
                role="lawyer", actor="user:u1",
            )
        assert err.value.code == "project_archived"
        assert err.value.status == 409

        with pytest.raises(projects.ProjectError) as err:
            projects.remove_project_member(
                db, project, participant_id=dev.participant_id,
                actor="user:u1",
            )
        assert err.value.code == "project_archived"
        assert err.value.status == 409


def test_update_archive_and_archived_guard(factory):
    tenant = make_tenant(factory, "acme")
    user = make_user(factory, email="update@acme.test", name="Директор")
    with factory() as db:
        project = create_project_for(db, tenant, user, name="Альфа")
        other = create_project_for(db, tenant, user, name="Гамма")

        updated = projects.update_project(
            db,
            project,
            actor="user:u1",
            name="Бета",
            description="Новое",
            repo="acme/beta",
            forge="gitlab",
        )
        assert updated.name == "Бета"
        assert updated.name_key == "бета"
        assert updated.description == "Новое"
        assert updated.repo == "acme/beta"
        assert updated.forge == "gitlab"

        with pytest.raises(projects.ProjectError) as err:
            projects.update_project(db, other, actor="user:u1", name="  бета  ")
        assert err.value.code == "project_name_conflict"
        assert err.value.status == 409
        assert other.name == "Гамма"

        archived = projects.archive_project(db, project, actor="user:u1")
        assert archived.archived_at is not None
        archived_at = archived.archived_at
        again = projects.archive_project(db, project, actor="user:u1")
        assert again.archived_at == archived_at
        archive_audits = db.scalar(
            select(func.count())
            .select_from(models.AuditLog)
            .where(
                models.AuditLog.action == "project.archive",
                models.AuditLog.entity_id == project.project_id,
            )
        )
        assert archive_audits == 1

        with pytest.raises(projects.ProjectError) as err:
            projects.update_project(db, project, actor="user:u1", name="Гамма")
        assert err.value.code == "project_archived"
        assert err.value.status == 409

        active = projects.list_projects(db, "acme")
        assert project not in active
        assert other in active
        with_archived = projects.list_projects(db, "acme", include_archived=True)
        assert {p.project_id for p in with_archived} == {
            project.project_id,
            other.project_id,
        }

        with pytest.raises(projects.ProjectError) as err:
            create_project_for(db, tenant, user, name="бета")
        assert err.value.code == "project_name_conflict"


def test_project_members_and_last_director_guard(factory):
    tenant = make_tenant(factory, "acme")
    other_tenant = make_tenant(factory, "other")
    user = make_user(factory, email="members@acme.test", name="Босс")
    with factory() as db:
        project = create_project_for(db, tenant, user)
        dev = people.create_person(
            db, tenant_id="acme", display_name="Разработчик", actor="user:u1"
        )
        outsider = people.create_person(
            db, tenant_id=other_tenant.tenant_id, display_name="Чужой",
            actor="user:u1",
        )
        actor = people.participant_for_user(db, "acme", user.user_id)
        assert actor is not None

        member = projects.add_project_member(
            db, project, participant_id=dev.participant_id, role="developer",
            actor="user:u1",
        )
        assert member.role == "developer"
        assert projects.is_project_member(db, project, dev.participant_id)

        with pytest.raises(projects.ProjectError) as err:
            projects.add_project_member(
                db, project, participant_id=dev.participant_id, role="lawyer",
                actor="user:u1",
            )
        assert err.value.code == "member_exists"
        assert err.value.status == 409

        updated = projects.update_project_member(
            db, project, participant_id=dev.participant_id, role="lawyer",
            actor="user:u1",
        )
        assert updated.role == "lawyer"

        with pytest.raises(projects.ProjectError) as err:
            projects.update_project_member(
                db, project, participant_id=dev.participant_id, role="owner",
                actor="user:u1",
            )
        assert err.value.code == "role_invalid"
        assert err.value.status == 422

        with pytest.raises(projects.ProjectError) as err:
            projects.add_project_member(
                db, project, participant_id=outsider.participant_id,
                role="developer", actor="user:u1",
            )
        assert err.value.code == "participant_not_found"
        assert err.value.status == 404

        resolved_user = projects.resolve_member_ref(db, project, user.user_id)
        assert resolved_user.participant_id == actor.participant_id
        resolved_participant = projects.resolve_member_ref(
            db, project, dev.participant_id
        )
        assert resolved_participant.participant_id == dev.participant_id
        with pytest.raises(projects.ProjectError) as err:
            projects.resolve_member_ref(db, project, "usr-missing")
        assert err.value.code == "member_not_found"
        assert err.value.status == 404

        projects.remove_project_member(
            db, project, participant_id=dev.participant_id, actor="user:u1"
        )
        assert not projects.is_project_member(db, project, dev.participant_id)
        with pytest.raises(projects.ProjectError) as err:
            projects.remove_project_member(
                db, project, participant_id=dev.participant_id, actor="user:u1"
            )
        assert err.value.code == "member_not_found"
        assert err.value.status == 404

        reactivated = projects.add_project_member(
            db, project, participant_id=dev.participant_id, role="developer",
            actor="user:u1",
        )
        assert reactivated.removed_at is None
        assert reactivated.role == "developer"
        active_members = projects.list_project_members(db, project)
        assert [
            row.member.participant_id for row in active_members
        ].count(dev.participant_id) == 1

        with pytest.raises(projects.ProjectError) as err:
            projects.remove_project_member(
                db, project, participant_id=actor.participant_id, actor="user:u1"
            )
        assert err.value.code == "last_director"
        assert err.value.status == 409
        with pytest.raises(projects.ProjectError) as err:
            projects.update_project_member(
                db, project, participant_id=actor.participant_id,
                role="developer", actor="user:u1",
            )
        assert err.value.code == "last_director"
        assert err.value.status == 409

        projects.update_project_member(
            db, project, participant_id=dev.participant_id, role="director",
            actor="user:u1",
        )
        projects.remove_project_member(
            db, project, participant_id=actor.participant_id, actor="user:u1"
        )
        assert not projects.is_project_member(db, project, actor.participant_id)


def test_serialize_project_and_list_filters(factory):
    tenant = make_tenant(factory, "acme")
    user = make_user(factory, email="serialize@acme.test", name="Босс")
    with factory() as db:
        project = create_project_for(db, tenant, user)
        dev = people.create_person(
            db, tenant_id="acme", display_name="Разработчик", actor="user:u1"
        )
        projects.add_project_member(
            db, project, participant_id=dev.participant_id, role="developer",
            actor="user:u1",
        )
        actor = people.participant_for_user(db, "acme", user.user_id)
        assert actor is not None

        data = projects.serialize_project(
            db, project, include_money=False,
            viewer_participant_id=actor.participant_id,
        )
        assert set(data) == {
            "project_id",
            "name",
            "description",
            "timezone",
            "currency",
            "repo",
            "forge",
            "archived_at",
            "created_at",
            "members_count",
            "viewer_role",
            "policy",
            "month_hours",
            "month_amount_cents",
            "month_share",
        }
        assert data["project_id"] == project.project_id
        assert data["name"] == "Альфа"
        assert data["timezone"] == "Europe/Moscow"
        assert data["currency"] == "RUB"
        assert data["members_count"] == 2
        assert data["viewer_role"] == "director"
        assert data["policy"] is None
        assert data["month_hours"] is None
        assert data["month_amount_cents"] is None
        assert data["month_share"] is None

        money = projects.serialize_project(
            db, project, include_money=True,
            viewer_participant_id=dev.participant_id,
        )
        assert money["viewer_role"] == "developer"
        assert money["policy"] == {
            "policy_version": 1,
            "rate_cents_per_hour": 50_000,
            "valuation_rub": 10_000_000,
            "daily_cap_hours": 16.0,
            "cash_share_pct": 0.0,
            "currency": "RUB",
            "effective_from": TASK3_START,
        }

        assert projects.list_projects(db, "acme", q="аль") == [project]
        assert projects.list_projects(db, "acme", q="нет такого") == []
        assert projects.list_projects(
            db, "acme", participant_id=dev.participant_id
        ) == [project]
        assert projects.list_projects(db, "acme", participant_id="missing") == []
        assert projects.list_projects(db, "other") == []


# ---------- JSON API /v1 (Task 4) ----------


def api_csrf(client) -> str:
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token, "CSRF-cookie не установлена"
    return token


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


def test_projects_api_requires_auth_and_roles(client, factory):
    assert client.get("/v1/projects").status_code == 401

    lawyer = make_user(factory, email="lawyer@example.com", name="Юрист")
    make_membership(factory, lawyer.user_id, role="lawyer")
    login(client, lawyer.email)
    denied = client.get("/v1/projects")
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "role_denied"

    accountant = make_user(factory, email="accountant@example.com", name="Бухгалтер")
    make_membership(factory, accountant.user_id, role="accountant")
    login(client, accountant.email)
    assert client.get("/v1/projects").status_code == 403

    superadmin = make_user(
        factory, email="root@example.com", name="Root", superadmin=True
    )
    login(client, superadmin.email)
    root = client.get("/v1/projects")
    assert root.status_code == 403
    assert root.json()["detail"]["code"] == "role_denied"

    director = make_user(factory, email="dir@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        own = create_project_for(db, tenant, director, name="Свой")
        create_project_for(db, tenant, director, name="Чужой")

    dev = make_user(factory, email="dev@example.com", name="Разработчик")
    make_membership(factory, dev.user_id, role="developer")
    dev_participant = ensure_member_participant(factory, dev)
    add_project_member_seed(factory, own.project_id, dev_participant)

    login(client, dev.email)
    response = client.get("/v1/projects")
    assert response.status_code == 200
    projects_payload = response.json()["projects"]
    assert [row["project_id"] for row in projects_payload] == [own.project_id]
    assert projects_payload[0]["policy"] is None

    lonely = make_user(factory, email="lonely@example.com", name="Одинокий")
    make_membership(factory, lonely.user_id, role="developer")
    login(client, lonely.email)
    assert client.get("/v1/projects").json()["projects"] == []


def test_create_project_api_and_audit(client, factory):
    director = make_user(factory, email="api-create@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    login(client, director.email)
    csrf = api_csrf(client)

    response = client.post(
        "/v1/projects",
        json={
            "name": "Альфа",
            "rate_cents_per_hour": 50000,
            "valuation_rub": 10000000,
            "start_date": "2026-12-01",
            "daily_cap_hours": 16,
            "cash_share_pct": 0,
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201, response.text
    project = response.json()["project"]
    assert project["name"] == "Альфа"
    assert project["policy"]["rate_cents_per_hour"] == 50000
    assert project["policy"]["valuation_rub"] == 10000000
    assert project["viewer_role"] == "director"

    with factory() as s:
        entry = s.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "project.create",
                models.AuditLog.entity_id == project["project_id"],
            )
        ).one()
        assert entry.tenant_id == "fonii"
        assert entry.actor == f"user:{director.user_id}"


def test_create_project_api_duplicate_csrf_and_validation(client, factory):
    director = make_user(factory, email="api-invalid@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    login(client, director.email)
    csrf = api_csrf(client)
    payload = {
        "name": "Альфа",
        "rate_cents_per_hour": 50000,
        "valuation_rub": 10000000,
        "start_date": "2026-12-01",
    }
    headers = {"X-CSRF-Token": csrf}

    first = client.post("/v1/projects", json=payload, headers=headers)
    assert first.status_code == 201, first.text

    duplicate = client.post(
        "/v1/projects", json={**payload, "name": "  альфа "}, headers=headers
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "project_name_conflict"

    no_csrf = client.post(
        "/v1/projects", json={**payload, "name": "Бета"}
    )
    assert no_csrf.status_code == 403
    assert no_csrf.json()["detail"]["code"] == "csrf_missing"

    zero_rate = client.post(
        "/v1/projects",
        json={**payload, "name": "Гамма", "rate_cents_per_hour": 0},
        headers=headers,
    )
    assert zero_rate.status_code == 422

    no_date = client.post(
        "/v1/projects",
        json={key: value for key, value in payload.items() if key != "start_date"},
        headers=headers,
    )
    assert no_date.status_code == 422


def test_project_api_tenant_isolation(client, factory):
    director = make_user(factory, email="iso@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    acme = make_tenant(factory, "acme")
    foreign_user = make_user(factory, email="foreign@acme.test", name="Чужой")
    with factory() as db:
        own = create_project_for(db, tenant, director, name="Свой")
        foreign = create_project_for(db, acme, foreign_user, name="Чужой проект")
        foreign_person = people.create_person(
            db, tenant_id="acme", display_name="Чужой человек", actor="user:seed"
        )
        db.commit()

    login(client, director.email)
    csrf = api_csrf(client)
    headers = {"X-CSRF-Token": csrf}
    foreign_id = foreign.project_id

    assert client.get(f"/v1/projects/{foreign_id}").status_code == 404
    patched = client.patch(
        f"/v1/projects/{foreign_id}", json={"name": "Взлом"}, headers=headers
    )
    assert patched.status_code == 404
    assert (
        client.post(f"/v1/projects/{foreign_id}/archive", headers=headers).status_code
        == 404
    )
    assert client.get(f"/v1/projects/{foreign_id}/members").status_code == 404

    foreign_member = client.post(
        "/v1/projects",
        json={
            "name": "С чужаком",
            "rate_cents_per_hour": 50000,
            "valuation_rub": 10000000,
            "start_date": "2026-12-01",
            "member_participant_ids": [foreign_person.participant_id],
        },
        headers=headers,
    )
    assert foreign_member.status_code == 404
    assert foreign_member.json()["detail"]["code"] == "participant_not_found"

    added = client.post(
        f"/v1/projects/{own.project_id}/members",
        json={
            "participant_id": foreign_person.participant_id,
            "role": "developer",
        },
        headers=headers,
    )
    assert added.status_code == 404
    assert added.json()["detail"]["code"] == "participant_not_found"

    with factory() as s:
        incidents = s.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "incident.cross_tenant_denied"
            )
        ).all()
        assert incidents
        denials = s.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "access.denied",
                models.AuditLog.entity == "people",
                models.AuditLog.entity_id == foreign_person.participant_id,
            )
        ).all()
        assert len(denials) >= 2


def test_project_members_api_and_developer_read_only(client, factory):
    director = make_user(factory, email="members-api@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        project = create_project_for(db, tenant, director, name="Команда")
        db.commit()
    project_id = project.project_id

    login(client, director.email)
    csrf = api_csrf(client)
    headers = {"X-CSRF-Token": csrf}

    created_person = client.post(
        "/v1/people", json={"display_name": "Разработчик"}, headers=headers
    )
    assert created_person.status_code == 201, created_person.text
    participant_id = created_person.json()["person"]["participant_id"]

    added = client.post(
        f"/v1/projects/{project_id}/members",
        json={"participant_id": participant_id, "role": "developer"},
        headers=headers,
    )
    assert added.status_code == 201, added.text
    assert added.json()["member"]["role"] == "developer"

    updated = client.patch(
        f"/v1/projects/{project_id}/members/{participant_id}",
        json={"role": "lawyer"},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["member"]["role"] == "lawyer"

    removed = client.delete(
        f"/v1/projects/{project_id}/members/{participant_id}", headers=headers
    )
    assert removed.status_code == 200, removed.text

    last_director = client.delete(
        f"/v1/projects/{project_id}/members/{director.user_id}", headers=headers
    )
    assert last_director.status_code == 409
    assert last_director.json()["detail"]["code"] == "last_director"

    dev = make_user(factory, email="dev-members@example.com", name="Разраб")
    make_membership(factory, dev.user_id, role="developer")
    dev_participant = ensure_member_participant(factory, dev)
    added_dev = client.post(
        f"/v1/projects/{project_id}/members",
        json={"participant_id": dev_participant, "role": "developer"},
        headers=headers,
    )
    assert added_dev.status_code == 201, added_dev.text

    login(client, dev.email)
    members = client.get(f"/v1/projects/{project_id}/members")
    assert members.status_code == 200, members.text
    assert all("email" not in row for row in members.json()["members"])
    own_project = client.get(f"/v1/projects/{project_id}")
    assert own_project.status_code == 200, own_project.text
    assert own_project.json()["project"]["policy"] is None

    developer_csrf = api_csrf(client)
    denied = client.post(
        f"/v1/projects/{project_id}/members",
        json={"participant_id": dev_participant, "role": "developer"},
        headers={"X-CSRF-Token": developer_csrf},
    )
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "role_denied"

    acme = make_tenant(factory, "iso")
    foreign_user = make_user(factory, email="foreign-members@iso.test", name="Чужой")
    with factory() as db:
        foreign = create_project_for(db, acme, foreign_user, name="Иной")
        db.commit()
    assert client.get(f"/v1/projects/{foreign.project_id}").status_code == 404


def test_people_api_and_invite_once(client, factory, captured_email):
    director = make_user(factory, email="people-api@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    login(client, director.email)
    csrf = api_csrf(client)
    headers = {"X-CSRF-Token": csrf}

    listing = client.get("/v1/people")
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert "people" in body and "invitations" in body
    assert {row["participant_id"] for row in body["people"]} >= {"dev1"}

    created = client.post(
        "/v1/people", json={"display_name": "  Иван  "}, headers=headers
    )
    assert created.status_code == 201, created.text
    assert created.json()["person"]["display_name"] == "Иван"

    invited = client.post(
        "/v1/people/invite",
        json={
            "email": "join@example.com",
            "role": "developer",
            "name": "Присоединившийся",
        },
        headers=headers,
    )
    assert invited.status_code == 201, invited.text
    invite_payload = invited.json()
    assert invite_payload["email_queued"] is True
    assert "/app/invitations/" in invite_payload["invitation_url"]
    raw_token = invite_payload["invitation_url"].rsplit("/", 1)[-1]

    assert captured_email["recipient"] == "join@example.com"
    assert raw_token in captured_email["text"]

    with factory() as s:
        invitation = s.scalars(
            select(models.Invitation).where(
                models.Invitation.email == "join@example.com"
            )
        ).one()
        assert raw_token not in invitation.token_hash

        notifications = s.scalars(
            select(models.Notification).where(
                models.Notification.kind == "auth_invitation"
            )
        ).all()
        assert len(notifications) == 1
        notification = notifications[0]
        assert notification.text is None
        assert notification.payload_json == {"delivered": True}

        for entry in s.scalars(select(models.AuditLog)).all():
            sealed = json.dumps(
                {
                    "old": entry.old_value,
                    "new": entry.new_value,
                    "meta": entry.meta,
                },
                ensure_ascii=False,
            )
            assert raw_token not in sealed

    member = make_user(factory, email="member-api@example.com", name="Член")
    make_membership(factory, member.user_id, role="director")
    repeated = client.post(
        "/v1/people/invite",
        json={"email": "member-api@example.com", "role": "developer"},
        headers=headers,
    )
    assert repeated.status_code == 409
    assert repeated.json()["detail"]["code"] == "already_member"


# ---------- UI /app (Task 5) ----------


def test_projects_page_roles_and_empty_state(client, factory):
    director = make_user(factory, email="ui-director@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    login(client, director.email)
    page = client.get("/app/projects")
    assert page.status_code == 200, page.text
    assert "Проекты" in page.text
    assert "Добавить проект" in page.text

    developer = make_user(
        factory, email="ui-developer@example.com", name="Разработчик"
    )
    make_membership(factory, developer.user_id, role="developer")
    login(client, developer.email)
    dev_page = client.get("/app/projects")
    assert dev_page.status_code == 200, dev_page.text
    assert "Мои проекты" in dev_page.text
    assert "Добавить проект" not in dev_page.text

    lawyer = make_user(factory, email="ui-lawyer@example.com", name="Юрист")
    make_membership(factory, lawyer.user_id, role="lawyer")
    login(client, lawyer.email)
    assert client.get("/app/projects").status_code == 403

    make_tenant(factory, "emptyco", "Пустая компания")
    empty_director = make_user(
        factory, email="ui-empty@example.com", name="Пустой директор"
    )
    make_membership(
        factory, empty_director.user_id, tenant_id="emptyco", role="director"
    )
    login(client, empty_director.email)
    empty_page = client.get("/app/projects")
    assert empty_page.status_code == 200, empty_page.text
    assert "Создайте первый проект" in empty_page.text


def test_projects_archive_filter_shows_only_archived(client, factory):
    director = make_user(
        factory, email="archive-filter@example.com", name="Директор"
    )
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        active = create_project_for(db, tenant, director, name="Активный")
        archived = create_project_for(db, tenant, director, name="Архивный")
        projects.archive_project(db, archived, actor="user:seed")
        db.commit()

    login(client, director.email)
    active_page = client.get("/app/projects")
    assert active_page.status_code == 200, active_page.text
    assert f"/app/projects/{active.project_id}" in active_page.text
    assert f"/app/projects/{archived.project_id}" not in active_page.text

    archived_page = client.get("/app/projects?archived=1")
    assert archived_page.status_code == 200, archived_page.text
    assert f"/app/projects/{archived.project_id}" in archived_page.text
    assert f"/app/projects/{active.project_id}" not in archived_page.text


def test_project_wizard_creates_project(client, factory):
    director = make_user(factory, email="wizard@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    with factory() as s:
        s.add(
            models.Participant(
                participant_id="ui-dev",
                tenant_id="fonii",
                display_name="УИ Разработчик",
            )
        )
        s.commit()

    login(client, director.email)
    csrf = api_csrf(client)

    wizard = client.get("/app/projects/new")
    assert wizard.status_code == 200, wizard.text
    for step in ("Основное", "Деньги", "Команда"):
        assert step in wizard.text

    created = client.post(
        "/app/projects/new",
        data={
            "csrf_token": csrf,
            "name": "Альфа",
            "description": "Первый проект",
            "timezone": "Europe/Moscow",
            "currency": "RUB",
            "repo": "acme/alpha",
            "rate_rub": "500",
            "valuation_rub": "10000000",
            "daily_cap_hours": "16",
            "cash_share_pct": "0",
            "start_date": "2026-12-01",
            "participant_ids": ["ui-dev"],
        },
        follow_redirects=False,
    )
    assert created.status_code == 303, created.text
    location = created.headers["location"]
    assert location.startswith("/app/projects/")
    assert "created=1" in location

    with factory() as s:
        project = s.scalars(
            select(models.Project).where(models.Project.name == "Альфа")
        ).one()
        policy = s.scalars(
            select(models.Policy).where(
                models.Policy.project_id == project.project_id
            )
        ).one()
        assert policy.params_json["rate_rub_per_hour"] == 500
        rate = s.get(models.ProjectRate, (project.project_id, "2026-12-01"))
        assert rate.value_cents == 50_000
        valuation = s.get(
            models.ProjectValuation, (project.project_id, "2026-12-01")
        )
        assert valuation.value_rub == 10_000_000
        members = s.scalars(
            select(models.ProjectMember).where(
                models.ProjectMember.project_id == project.project_id
            )
        ).all()
        roles = {m.participant_id: m.role for m in members}
        assert roles["ui-dev"] == "developer"
        director_participant = people.participant_for_user(
            s, "fonii", director.user_id
        )
        assert roles[director_participant.participant_id] == "director"

    duplicate = client.post(
        "/app/projects/new",
        data={
            "csrf_token": csrf,
            "name": "  альфа  ",
            "timezone": "Europe/Moscow",
            "currency": "RUB",
            "rate_rub": "500",
            "valuation_rub": "10000000",
            "daily_cap_hours": "16",
            "cash_share_pct": "0",
            "start_date": "2026-12-01",
        },
        follow_redirects=False,
    )
    assert duplicate.status_code == 409, duplicate.text
    assert "уже есть" in duplicate.text
    with factory() as s:
        assert count_projects(s, "fonii") == 2


def test_project_detail_members_and_archive(client, factory):
    director = make_user(factory, email="detail@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        project = create_project_for(db, tenant, director, name="Дельта")
        person = people.create_person(
            db, tenant_id="fonii", display_name="Новый участник", actor="user:seed"
        )
        db.commit()
    project_id = project.project_id
    participant_id = person.participant_id

    login(client, director.email)
    csrf = api_csrf(client)

    page = client.get(f"/app/projects/{project_id}")
    assert page.status_code == 200, page.text
    for tab in ("Обзор", "Команда", "Настройки"):
        assert tab in page.text
    assert client.get(f"/app/projects/{project_id}?tab=team").status_code == 200
    assert client.get(f"/app/projects/{project_id}?tab=settings").status_code == 200

    updated_project = client.post(
        f"/app/projects/{project_id}",
        data={
            "csrf_token": csrf,
            "name": "Дельта 2",
            "description": "Обновлено",
            "repo": "acme/delta",
        },
        follow_redirects=False,
    )
    assert updated_project.status_code == 303, updated_project.text
    assert "saved=1" in updated_project.headers["location"]
    with factory() as s:
        stored = s.get(models.Project, project_id)
        assert stored.name == "Дельта 2"
        assert stored.description == "Обновлено"
        assert stored.repo == "acme/delta"

    added = client.post(
        f"/app/projects/{project_id}/members",
        data={
            "csrf_token": csrf,
            "participant_id": participant_id,
            "role": "developer",
        },
        follow_redirects=False,
    )
    assert added.status_code == 303, added.text
    assert "tab=team" in added.headers["location"]

    updated = client.post(
        f"/app/projects/{project_id}/members/{participant_id}/update",
        data={"csrf_token": csrf, "role": "lawyer"},
        follow_redirects=False,
    )
    assert updated.status_code == 303, updated.text
    assert "tab=team" in updated.headers["location"]

    removed = client.post(
        f"/app/projects/{project_id}/members/{participant_id}/remove",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert removed.status_code == 303, removed.text
    assert "tab=team" in removed.headers["location"]

    no_csrf = client.post(
        f"/app/projects/{project_id}/archive",
        data={},
        follow_redirects=False,
    )
    assert no_csrf.status_code == 403

    archived = client.post(
        f"/app/projects/{project_id}/archive",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert archived.status_code == 303, archived.text
    assert archived.headers["location"] == "/app/projects?archived=1"

    active_list = client.get("/app/projects")
    assert active_list.status_code == 200
    assert "Дельта" not in active_list.text

    archived_page = client.get(f"/app/projects/{project_id}")
    assert archived_page.status_code == 200, archived_page.text


def test_developer_project_page_hides_money_and_settings(client, factory):
    director = make_user(factory, email="dev-owner@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        project = create_project_for(db, tenant, director, name="Секрет")
        db.commit()
    project_id = project.project_id

    developer = make_user(
        factory, email="dev-viewer@example.com", name="Разработчик"
    )
    make_membership(factory, developer.user_id, role="developer")
    dev_participant = ensure_member_participant(factory, developer)
    add_project_member_seed(factory, project_id, dev_participant)

    login(client, developer.email)
    page = client.get(f"/app/projects/{project_id}")
    assert page.status_code == 200, page.text
    assert "Секрет" in page.text
    assert "Ставка" not in page.text
    assert "Оценка" not in page.text
    assert "Настройки" not in page.text

    settings_tab = client.get(
        f"/app/projects/{project_id}?tab=settings", follow_redirects=False
    )
    assert settings_tab.status_code == 303
    assert "tab=overview" in settings_tab.headers["location"]

    assert client.get("/app/projects/new").status_code == 403

    acme = make_tenant(factory, "acme-ui", "Acme UI")
    foreign_user = make_user(
        factory, email="foreign-ui@acme.test", name="Чужой"
    )
    with factory() as db:
        foreign = create_project_for(
            db, acme, foreign_user, name="Чужой проект"
        )
        db.commit()
    assert client.get(f"/app/projects/{foreign.project_id}").status_code == 404


def test_project_name_is_escaped(client, factory):
    director = make_user(factory, email="xss@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    tenant = tenant_obj(factory)
    with factory() as db:
        create_project_for(
            db, tenant, director, name="<script>alert(1)</script>"
        )
        db.commit()

    login(client, director.email)
    page = client.get("/app/projects")
    assert page.status_code == 200, page.text
    assert "&lt;script&gt;" in page.text
    assert "<script>alert(1)</script>" not in page.text


# ---------- люди и приглашения UI (Task 6) ----------


def people_signup(factory, email: str = "ui-people@example.com", role: str = "director"):
    user = make_user(factory, email=email, name="Директор UI")
    make_membership(factory, user.user_id, role=role)
    return user


def test_people_page_and_invite_link(client, factory, captured_email):
    director = people_signup(factory)
    login(client, director.email)

    page = client.get("/app/people")
    assert page.status_code == 200, page.text
    for text in (
        "Люди компании",
        "Добавить человека",
        "Пригласить по почте",
        "Приглашения",
    ):
        assert text in page.text, text
    assert "value=\"superadmin\"" not in page.text

    csrf = api_csrf(client)
    created = client.post(
        "/app/people",
        data={"csrf_token": csrf, "display_name": "  Иван  "},
        follow_redirects=False,
    )
    assert created.status_code == 303, created.text
    assert created.headers["location"] == "/app/people?created=1"

    created_page = client.get("/app/people?created=1")
    assert created_page.status_code == 200
    assert "Человек добавлен" in created_page.text
    assert "Иван" in created_page.text

    invited = client.post(
        "/app/people/invite",
        data={
            "csrf_token": csrf,
            "email": "join-ui@example.com",
            "role": "developer",
            "name": "Присоединившийся",
        },
        follow_redirects=False,
    )
    assert invited.status_code == 200, invited.text
    assert "Ссылка показывается один раз" in invited.text
    assert "Письмо поставлено в очередь" in invited.text
    match = re.search(r"/app/invitations/[A-Za-z0-9_-]+", invited.text)
    assert match, invited.text
    invite_url = match.group(0)
    raw_token = invite_url.rsplit("/", 1)[-1]

    assert captured_email["recipient"] == "join-ui@example.com"
    assert raw_token in captured_email["text"]

    with factory() as s:
        invitation = s.scalars(
            select(models.Invitation).where(
                models.Invitation.email == "join-ui@example.com"
            )
        ).one()
        assert invitation.status == "pending"
        assert raw_token not in invitation.token_hash

        notifications = s.scalars(
            select(models.Notification).where(
                models.Notification.kind == "auth_invitation"
            )
        ).all()
        assert len(notifications) == 1
        notification = notifications[0]
        assert notification.tenant_id == "fonii"
        assert notification.text is None
        assert notification.payload_json == {"delivered": True}

        for entry in s.scalars(select(models.AuditLog)).all():
            sealed = json.dumps(
                {
                    "old": entry.old_value,
                    "new": entry.new_value,
                    "meta": entry.meta,
                },
                ensure_ascii=False,
            )
            assert raw_token not in sealed

    after_invite = client.get("/app/people")
    assert after_invite.status_code == 200
    assert "join-ui@example.com" in after_invite.text
    assert invite_url not in after_invite.text


def test_people_page_roles_csrf_and_invite_errors(client, factory):
    director = people_signup(factory, email="people-roles@example.com")
    login(client, director.email)
    csrf = api_csrf(client)

    no_csrf = client.post(
        "/app/people",
        data={"display_name": "Без токена"},
        follow_redirects=False,
    )
    assert no_csrf.status_code == 403

    invalid_role = client.post(
        "/app/people/invite",
        data={
            "csrf_token": csrf,
            "email": "bad-role@example.com",
            "role": "superadmin",
        },
        follow_redirects=False,
    )
    assert invalid_role.status_code == 422, invalid_role.text
    assert "Недопустимая роль" in invalid_role.text
    assert "bad-role@example.com" in invalid_role.text

    member = make_user(factory, email="member-ui@example.com", name="Член")
    make_membership(factory, member.user_id, role="director")
    existing = client.post(
        "/app/people/invite",
        data={
            "csrf_token": csrf,
            "email": "member-ui@example.com",
            "role": "developer",
        },
        follow_redirects=False,
    )
    assert existing.status_code == 409, existing.text
    assert "уже состоит" in existing.text
    assert "member-ui@example.com" in existing.text

    for role in ("developer", "lawyer", "accountant"):
        user = people_signup(
            factory, email=f"denied-{role}@example.com", role=role
        )
        login(client, user.email)
        assert client.get("/app/people").status_code == 403
        denied = client.post(
            "/app/people", data={"csrf_token": "x", "display_name": "Нельзя"}
        )
        assert denied.status_code == 403

    superadmin = make_user(
        factory, email="people-root@example.com", name="Root", superadmin=True
    )
    login(client, superadmin.email)
    assert client.get("/app/people").status_code == 403

    with factory() as s:
        denials = s.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "access.denied",
                models.AuditLog.entity == "app_access",
            )
        ).all()
        assert len(denials) >= 4

    admin = make_user(factory, email="company-admin-ui@example.com", name="Админ")
    make_membership(factory, admin.user_id, role="company_admin")
    login(client, admin.email)
    assert client.get("/app/people").status_code == 200


def test_people_invite_without_smtp(client, factory):
    director = people_signup(factory, email="no-smtp@example.com")
    login(client, director.email)
    csrf = api_csrf(client)

    old_host = settings.smtp_host
    object.__setattr__(settings, "smtp_host", "")
    try:
        invited = client.post(
            "/app/people/invite",
            data={
                "csrf_token": csrf,
                "email": "manual-link@example.com",
                "role": "developer",
            },
            follow_redirects=False,
        )
    finally:
        object.__setattr__(settings, "smtp_host", old_host)

    assert invited.status_code == 200, invited.text
    assert "SMTP не настроен" in invited.text
    assert "Ссылка показывается один раз" in invited.text
    match = re.search(r"/app/invitations/[A-Za-z0-9_-]+", invited.text)
    assert match, invited.text
    raw_token = match.group(0).rsplit("/", 1)[-1]

    with factory() as s:
        invitation = s.scalars(
            select(models.Invitation).where(
                models.Invitation.email == "manual-link@example.com"
            )
        ).one()
        assert invitation.status == "pending"
        assert raw_token not in invitation.token_hash

        notification = s.scalars(
            select(models.Notification).where(
                models.Notification.kind == "auth_invitation"
            )
        ).one()
        assert notification.text is None
        assert notification.payload_json["delivered"] is False

        sealed_db = json.dumps(
            {
                "token_hash": invitation.token_hash,
                "text": notification.text,
                "payload": notification.payload_json,
            },
            ensure_ascii=False,
        )
        assert raw_token not in sealed_db
        for entry in s.scalars(select(models.AuditLog)).all():
            sealed = json.dumps(
                {
                    "old": entry.old_value,
                    "new": entry.new_value,
                    "meta": entry.meta,
                },
                ensure_ascii=False,
            )
            assert raw_token not in sealed


def test_people_invite_invalid_email_shows_error(client, factory):
    director = people_signup(factory, email="invalid-email@example.com")
    login(client, director.email)
    csrf = api_csrf(client)

    response = client.post(
        "/app/people/invite",
        data={
            "csrf_token": csrf,
            "email": "not-an-email",
            "role": "developer",
        },
        follow_redirects=False,
    )

    assert response.status_code == 422, response.text
    assert "Некорректный адрес почты" in response.text
    assert 'value="not-an-email"' in response.text
    with factory() as s:
        assert s.scalars(select(models.Invitation)).all() == []


# ---------- финальная fix-wave Фазы 2 ----------


def test_invite_company_admin_requires_company_admin(client, factory):
    director = make_user(factory, email="dir-invite@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    login(client, director.email)
    csrf = api_csrf(client)
    headers = {"X-CSRF-Token": csrf}

    denied = client.post(
        "/v1/people/invite",
        json={"email": "new-admin@example.com", "role": "company_admin"},
        headers=headers,
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["code"] == "role_forbidden"

    page = client.get("/app/people")
    assert page.status_code == 200, page.text
    assert 'value="company_admin"' not in page.text

    ui_denied = client.post(
        "/app/people/invite",
        data={
            "csrf_token": csrf,
            "email": "new-admin@example.com",
            "role": "company_admin",
        },
        follow_redirects=False,
    )
    assert ui_denied.status_code == 403, ui_denied.text
    assert "Только администратор компании" in ui_denied.text

    admin = make_user(
        factory, email="company-admin-invite@example.com", name="Админ"
    )
    make_membership(factory, admin.user_id, role="company_admin")
    login(client, admin.email)
    admin_csrf = api_csrf(client)
    allowed = client.post(
        "/v1/people/invite",
        json={"email": "second-admin@example.com", "role": "company_admin"},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert allowed.status_code == 201, allowed.text
    assert allowed.json()["invitation"]["role"] == "company_admin"
    assert 'value="company_admin"' in client.get("/app/people").text


def test_project_rate_and_valuation_upper_bounds(factory):
    tenant = make_tenant(factory, "bounds")
    user = make_user(factory, email="bounds@example.com", name="Директор")
    with factory() as db:
        for overrides, code in (
            (
                {"rate_cents_per_hour": projects.MAX_RATE_CENTS_PER_HOUR + 100},
                "project_rate_invalid",
            ),
            (
                {"valuation_rub": projects.MAX_VALUATION_RUB + 1},
                "project_valuation_invalid",
            ),
        ):
            with pytest.raises(projects.ProjectError) as err:
                create_project_for(db, tenant, user, **overrides)
            assert err.value.code == code
            assert err.value.status == 422

        max_rate = (projects.MAX_RATE_CENTS_PER_HOUR // 100) * 100
        accepted = create_project_for(
            db,
            tenant,
            user,
            name="Граница",
            rate_cents_per_hour=max_rate,
            valuation_rub=projects.MAX_VALUATION_RUB,
        )
        assert accepted.project_id


def test_create_project_api_rejects_above_max(client, factory):
    director = make_user(factory, email="bounds-api@example.com", name="Директор")
    make_membership(factory, director.user_id, role="director")
    login(client, director.email)
    csrf = api_csrf(client)
    headers = {"X-CSRF-Token": csrf}
    payload = {
        "name": "Слишком",
        "rate_cents_per_hour": 50000,
        "valuation_rub": 10000000,
        "start_date": "2026-12-01",
    }

    above_rate = client.post(
        "/v1/projects",
        json={
            **payload,
            "rate_cents_per_hour": projects.MAX_RATE_CENTS_PER_HOUR + 100,
        },
        headers=headers,
    )
    assert above_rate.status_code == 422, above_rate.text

    above_valuation = client.post(
        "/v1/projects",
        json={**payload, "valuation_rub": projects.MAX_VALUATION_RUB + 1},
        headers=headers,
    )
    assert above_valuation.status_code == 422, above_valuation.text

    max_rate = (projects.MAX_RATE_CENTS_PER_HOUR // 100) * 100
    boundary = client.post(
        "/v1/projects",
        json={
            **payload,
            "name": "Граница API",
            "rate_cents_per_hour": max_rate,
            "valuation_rub": projects.MAX_VALUATION_RUB,
        },
        headers=headers,
    )
    assert boundary.status_code == 201, boundary.text


def test_repo_normalized_and_cleared(factory):
    tenant = make_tenant(factory, "repo")
    user = make_user(factory, email="repo@example.com", name="Директор")
    with factory() as db:
        empty = create_project_for(db, tenant, user, name="Пустой", repo="")
        assert empty.repo is None

        project = create_project_for(db, tenant, user, name="Репозиторий")
        assert project.repo is None
        projects.update_project(db, project, actor="user:u1", repo="acme/x")
        assert project.repo == "acme/x"
        projects.update_project(db, project, actor="user:u1", repo="")
        assert project.repo is None
        projects.update_project(db, project, actor="user:u1", repo="acme/y")
        projects.update_project(db, project, actor="user:u1", name="Репозиторий 2")
        assert project.repo == "acme/y"


def test_create_participant_rate_helper_rejects_backdate_and_duplicate(factory):
    today = projects._local_today("Europe/Moscow")
    with factory() as db:
        project = db.get(models.Project, "partner")
        with pytest.raises(projects.ProjectError) as err:
            projects.create_participant_rate(
                db,
                project,
                participant_id="dev1",
                effective_from="2020-01-01",
                value_cents=75_000,
                reason="заднее число",
                approved_by="директор",
            )
        assert err.value.code == "version_backdated"
        assert err.value.status == 422
        assert (
            db.scalar(select(func.count()).select_from(models.ParticipantRate))
            == 0
        )

        first = projects.create_participant_rate(
            db,
            project,
            participant_id="dev1",
            effective_from=today,
            value_cents=75_000,
            reason="повышение ставки",
            approved_by="директор",
        )
        assert first is not None
        assert first.value_cents == 75_000
        assert first.created_at

        duplicate = projects.create_participant_rate(
            db,
            project,
            participant_id="dev1",
            effective_from=today,
            value_cents=80_000,
            reason="повтор",
            approved_by="директор",
        )
        assert duplicate is None
        assert (
            db.scalar(select(func.count()).select_from(models.ParticipantRate))
            == 1
        )


def test_list_people_project_count_is_tenant_scoped(factory):
    with factory() as s:
        s.add(models.Tenant(tenant_id="other", name="Other"))
        s.add(
            models.Project(
                project_id="other-p",
                tenant_id="other",
                name="Иной",
                name_key="иной",
            )
        )
        s.add(
            models.ProjectMember(
                member_id="pm-foreign-tenant",
                project_id="other-p",
                participant_id="dev1",
                role="developer",
                created_at=auth.now_iso(),
            )
        )
        s.add(
            models.ProjectMember(
                member_id="pm-own-tenant",
                project_id="partner",
                participant_id="dev1",
                role="developer",
                created_at=auth.now_iso(),
            )
        )
        s.commit()

        dev1 = next(
            row
            for row in people.list_people(s, "fonii")
            if row.participant.participant_id == "dev1"
        )
        assert dev1.project_count == 1
