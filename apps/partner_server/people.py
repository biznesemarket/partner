"""Люди компании и связывание приглашений (Фаза 2 ролевых кабинетов).

Доменные операции над БД, без FastAPI: создание карточек людей, связывание
`Participant` с пользователем кабинета, список людей компании и приглашения.

Цикл импортов: `auth` импортирует `people` на уровне модуля, поэтому обратный
импорт `auth` здесь делается только внутри `invite_person`, когда он нужен.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote

from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, models
from .config import settings


class PeopleError(Exception):
    """Ожидаемая ошибка домена людей: код + сообщение + HTTP-статус."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class PeopleRow:
    participant: models.Participant
    user: models.User | None
    membership: models.TenantMembership | None
    project_count: int


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_participant_id() -> str:
    return f"par-{uuid.uuid4().hex[:16]}"


def participant_for_user(
    db: Session, tenant_id: str, user_id: str
) -> models.Participant | None:
    return db.scalars(
        select(models.Participant).where(
            models.Participant.tenant_id == tenant_id,
            models.Participant.user_id == user_id,
        )
    ).first()


def ensure_participant_for_user(
    db: Session, tenant_id: str, user: models.User
) -> models.Participant:
    existing = participant_for_user(db, tenant_id, user.user_id)
    if existing is not None:
        return existing
    participant = models.Participant(
        participant_id=new_participant_id(),
        tenant_id=tenant_id,
        user_id=user.user_id,
        display_name=user.name,
        status="active",
    )
    savepoint = db.begin_nested()
    try:
        db.add(participant)
        db.flush()
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()
        existing = participant_for_user(db, tenant_id, user.user_id)
        if existing is None:
            raise
        return existing
    return participant


def create_person(
    db: Session, *, tenant_id: str, display_name: str, actor: str
) -> models.Participant:
    name = " ".join((display_name or "").split())
    if not name or len(name) > 255:
        raise PeopleError(
            "person_name_invalid", "Укажите имя (до 255 символов)", 422
        )
    participant = models.Participant(
        participant_id=new_participant_id(),
        tenant_id=tenant_id,
        display_name=name,
        status="active",
    )
    db.add(participant)
    audit.record(
        db,
        actor=actor,
        entity="participants",
        entity_id=participant.participant_id,
        action="person.create",
        tenant_id=tenant_id,
        new_value={"display_name": name},
    )
    return participant


def list_people(
    db: Session, tenant_id: str, *, q: str | None = None
) -> list[PeopleRow]:
    member_counts = (
        select(
            models.ProjectMember.participant_id.label("participant_id"),
            func.count(models.ProjectMember.member_id).label("project_count"),
        )
        .join(
            models.Project,
            models.Project.project_id == models.ProjectMember.project_id,
        )
        .where(
            models.ProjectMember.removed_at.is_(None),
            models.Project.archived_at.is_(None),
            models.Project.tenant_id == tenant_id,
        )
        .group_by(models.ProjectMember.participant_id)
        .subquery()
    )
    stmt = (
        select(
            models.Participant,
            models.User,
            models.TenantMembership,
            func.coalesce(member_counts.c.project_count, 0),
        )
        .outerjoin(
            models.User, models.User.user_id == models.Participant.user_id
        )
        .outerjoin(
            models.TenantMembership,
            and_(
                models.TenantMembership.user_id
                == models.Participant.user_id,
                models.TenantMembership.tenant_id
                == models.Participant.tenant_id,
            ),
        )
        .outerjoin(
            member_counts,
            member_counts.c.participant_id
            == models.Participant.participant_id,
        )
        .where(models.Participant.tenant_id == tenant_id)
        .order_by(models.Participant.display_name)
    )
    rows = [
        PeopleRow(
            participant=participant,
            user=user,
            membership=membership,
            project_count=int(project_count),
        )
        for participant, user, membership, project_count in db.execute(stmt).all()
    ]
    if q:
        needle = q.casefold()
        rows = [
            row
            for row in rows
            if needle in row.participant.display_name.casefold()
            or (
                row.user is not None
                and needle in row.user.email.casefold()
            )
        ]
    return rows


def list_pending_invitations(
    db: Session, tenant_id: str
) -> list[models.Invitation]:
    now = _now_iso()
    return list(
        db.scalars(
            select(models.Invitation)
            .where(
                models.Invitation.tenant_id == tenant_id,
                models.Invitation.status == "pending",
                models.Invitation.expires_at > now,
            )
            .order_by(models.Invitation.created_at)
        ).all()
    )


def invite_person(
    db: Session,
    *,
    tenant_id: str,
    email: str,
    role: str,
    name: str,
    invited_by: str | None,
    actor_role: str,
) -> tuple[models.Invitation, str]:
    from . import auth

    normalized = auth.normalize_email(email)
    if not auth.valid_email(normalized):
        raise PeopleError("email_invalid", "Некорректный адрес почты", 422)
    if role not in models.MEMBERSHIP_ROLES:
        raise PeopleError("role_invalid", "Недопустимая роль приглашения", 422)
    if role == "company_admin" and actor_role != "company_admin":
        raise PeopleError(
            "role_forbidden",
            "Только администратор компании может пригласить администратора",
            403,
        )

    user = db.scalars(
        select(models.User).where(models.User.email == normalized)
    ).first()
    if user is not None:
        membership = db.scalars(
            select(models.TenantMembership).where(
                models.TenantMembership.user_id == user.user_id,
                models.TenantMembership.tenant_id == tenant_id,
                models.TenantMembership.status == "active",
            )
        ).first()
        if membership is not None:
            raise PeopleError(
                "already_member", "Пользователь уже состоит в компании", 409
            )

    invitation, raw_token = auth.create_invitation(
        db,
        tenant_id=tenant_id,
        email=normalized,
        role=role,
        invited_by=invited_by,
    )
    audit.record(
        db,
        actor=invited_by or "system",
        entity="invitations",
        entity_id=invitation.invitation_id,
        action="person.invite",
        tenant_id=tenant_id,
        new_value={"email": normalized, "role": role},
    )
    return invitation, raw_token


def invitation_link(raw_token: str) -> str:
    path = f"/app/invitations/{quote(raw_token, safe='')}"
    base = settings.public_base_url.rstrip("/")
    return f"{base}{path}" if base else path
