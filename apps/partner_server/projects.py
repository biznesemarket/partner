"""Домен проектов (Фаза 2 ролевых кабинетов, Task 3).

Операции над БД без FastAPI: создание проекта с первой политикой, ставкой,
оценкой и командой, изменение/архивация, участники проекта и сериализация
для API/UI. Ошибки — `ProjectError(code, message, status)`.

Транзакционность: `create_project` пишет проект, политику, ставку, оценку и
участников одной транзакцией. Ошибка валидации до записи не оставляет
следов, ошибка вставки откатывает всё (rollback) и возвращает доменный код.
Политика хранит плоские ключи, которые читает `service.load_policy`:
`rate_rub_per_hour`, `valuation_rub`, `daily_cap_hours`, `cash_share_pct`,
`currency`. Ставка задается в целых рублях, поэтому `value_cents % 100 == 0`.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, models, people

DEFAULT_PROJECT_TIMEZONE = "Europe/Moscow"
DEFAULT_PROJECT_CURRENCY = "RUB"
DEFAULT_DAILY_CAP_HOURS = 16.0
DEFAULT_CASH_SHARE_PCT = 0.0
DEFAULT_RATE_CENTS_PER_HOUR = 50_000
DEFAULT_VALUATION_RUB = 10_000_000
# Верхние границы колонок Integer в PostgreSQL: большие значения дают
# DataError/500, поэтому отсекаются валидацией домена и API.
MAX_RATE_CENTS_PER_HOUR = 2_147_483_647
MAX_VALUATION_RUB = 2_147_483_647

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ProjectError(Exception):
    """Ожидаемая ошибка домена проектов: код + сообщение + HTTP-статус."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class MemberRow:
    member: models.ProjectMember
    participant: models.Participant
    user: models.User | None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_project_id() -> str:
    return f"prj-{uuid.uuid4().hex[:16]}"


def new_project_member_id() -> str:
    return f"pm-{uuid.uuid4().hex[:16]}"


def normalize_project_name(name: str) -> str:
    return " ".join(str(name or "").split())


def project_name_key(name: str) -> str:
    return normalize_project_name(name).casefold()


# ---------- валидация ----------


def _validate_name(name: str, key: str) -> None:
    if not name or len(name) > 255 or len(key) > 255:
        raise ProjectError(
            "project_name_invalid",
            "Укажите название проекта (до 255 символов)",
            422,
        )


def _validate_timezone(timezone_name: str) -> None:
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as err:
        raise ProjectError(
            "project_timezone_invalid", "Недопустимый часовой пояс", 422
        ) from err


def _validate_currency(currency: str) -> None:
    if (
        not isinstance(currency, str)
        or len(currency) != 3
        or not all("A" <= ch <= "Z" for ch in currency)
    ):
        raise ProjectError(
            "project_currency_invalid",
            "Валюта — три заглавные латинские буквы",
            422,
        )


def _validate_rate(rate_cents_per_hour: int) -> None:
    if (
        isinstance(rate_cents_per_hour, bool)
        or not isinstance(rate_cents_per_hour, int)
        or rate_cents_per_hour <= 0
        or rate_cents_per_hour > MAX_RATE_CENTS_PER_HOUR
        or rate_cents_per_hour % 100 != 0
    ):
        raise ProjectError(
            "project_rate_invalid",
            "Ставка — положительная сумма в целых рублях",
            422,
        )


def _validate_valuation(valuation_rub: int) -> None:
    if (
        isinstance(valuation_rub, bool)
        or not isinstance(valuation_rub, int)
        or valuation_rub <= 0
        or valuation_rub > MAX_VALUATION_RUB
    ):
        raise ProjectError(
            "project_valuation_invalid",
            "Оценка проекта — положительное целое число рублей",
            422,
        )


def _validate_cap(daily_cap_hours: float) -> float:
    if (
        isinstance(daily_cap_hours, bool)
        or not isinstance(daily_cap_hours, (int, float))
        or not 1 <= float(daily_cap_hours) <= 16
    ):
        raise ProjectError(
            "project_cap_invalid",
            "Дневной лимит — от 1 до 16 часов",
            422,
        )
    return float(daily_cap_hours)


def _validate_cash(cash_share_pct: float) -> float:
    if (
        isinstance(cash_share_pct, bool)
        or not isinstance(cash_share_pct, (int, float))
    ):
        raise ProjectError(
            "project_cash_invalid",
            "Доля наличных — от 0 до 100 процентов",
            422,
        )
    value = float(cash_share_pct)
    if not 0 <= value <= 100:
        raise ProjectError(
            "project_cash_invalid",
            "Доля наличных — от 0 до 100 процентов",
            422,
        )
    return value


def _validate_start_date(start_date: str) -> str:
    if not isinstance(start_date, str) or not _DATE_RE.fullmatch(start_date):
        raise ProjectError(
            "project_start_date_invalid", "Дата начала — ISO-дата", 422
        )
    try:
        return date.fromisoformat(start_date).isoformat()
    except ValueError as err:
        raise ProjectError(
            "project_start_date_invalid", "Дата начала — ISO-дата", 422
        ) from err


def _validate_role(role: str) -> str:
    if role not in models.PROJECT_ROLES:
        raise ProjectError("role_invalid", "Недопустимая роль в проекте", 422)
    return role


def _validate_description(description: str | None) -> str:
    text = "" if description is None else description
    if not isinstance(text, str) or len(text) > 2000:
        raise ProjectError(
            "project_description_invalid",
            "Описание проекта — до 2000 символов",
            422,
        )
    return text


def _validate_repo(repo: str | None) -> str | None:
    if repo is None:
        return None
    if not isinstance(repo, str) or len(repo) > 255:
        raise ProjectError(
            "project_repo_invalid", "Репозиторий — до 255 символов", 422
        )
    return repo


def _validate_forge(forge: str) -> str:
    if not isinstance(forge, str) or not 1 <= len(forge) <= 32:
        raise ProjectError(
            "project_forge_invalid",
            "Платформа — от 1 до 32 символов",
            422,
        )
    return forge


def _is_name_conflict(err: IntegrityError) -> bool:
    """True только для нарушения уникальности имени проекта в tenant."""
    text = str(getattr(err, "orig", err)).casefold()
    return (
        "uq_projects_tenant_name_key" in text
        or "projects.name_key" in text
    )


# ---------- поиск ----------


def _name_taken(
    db: Session,
    tenant_id: str,
    key: str,
    exclude_project_id: str | None = None,
) -> bool:
    stmt = select(models.Project.project_id).where(
        models.Project.tenant_id == tenant_id,
        models.Project.name_key == key,
    )
    if exclude_project_id is not None:
        stmt = stmt.where(models.Project.project_id != exclude_project_id)
    return db.scalar(stmt) is not None


def find_project(
    db: Session, tenant_id: str, project_id: str
) -> models.Project | None:
    project = db.get(models.Project, project_id)
    if project is None or project.tenant_id != tenant_id:
        return None
    return project


def require_project(db: Session, tenant_id: str, project_id: str) -> models.Project:
    project = find_project(db, tenant_id, project_id)
    if project is None:
        raise ProjectError("project_not_found", "Проект не найден", 404)
    return project


def project_policy(db: Session, project: models.Project) -> dict:
    policy = db.scalars(
        select(models.Policy)
        .where(models.Policy.project_id == project.project_id)
        .order_by(models.Policy.policy_version.desc())
        .limit(1)
    ).first()
    if policy is None:
        return {"policy_version": 0, "params": {}}
    return {
        "policy_version": policy.policy_version,
        "params": dict(policy.params_json or {}),
    }


def list_projects(
    db: Session,
    tenant_id: str,
    *,
    include_archived: bool = False,
    q: str | None = None,
    participant_id: str | None = None,
) -> list[models.Project]:
    stmt = select(models.Project).where(models.Project.tenant_id == tenant_id)
    if not include_archived:
        stmt = stmt.where(models.Project.archived_at.is_(None))
    if participant_id is not None:
        member_projects = select(models.ProjectMember.project_id).where(
            models.ProjectMember.participant_id == participant_id,
            models.ProjectMember.removed_at.is_(None),
        )
        stmt = stmt.where(models.Project.project_id.in_(member_projects))
    rows = list(db.scalars(stmt).all())
    needle = (q or "").strip().casefold()
    if needle:
        rows = [p for p in rows if needle in (p.name or "").casefold()]
    rows.sort(key=lambda p: ((p.name or "").casefold(), p.project_id))
    return rows


# ---------- создание и изменение ----------


def _selected_participants(
    db: Session,
    tenant_id: str,
    participant_ids,
    skip_participant_id: str,
) -> list[models.Participant]:
    selected: list[models.Participant] = []
    seen = {skip_participant_id}
    for participant_id in participant_ids:
        if participant_id in seen:
            continue
        participant = db.scalars(
            select(models.Participant).where(
                models.Participant.tenant_id == tenant_id,
                models.Participant.participant_id == participant_id,
                models.Participant.status == "active",
            )
        ).first()
        if participant is None:
            raise ProjectError(
                "participant_not_found",
                "Участник не найден в компании",
                404,
            )
        seen.add(participant_id)
        selected.append(participant)
    return selected


def create_project(
    db: Session,
    *,
    tenant: models.Tenant,
    actor_user: models.User,
    name: str,
    description: str = "",
    timezone: str = DEFAULT_PROJECT_TIMEZONE,
    currency: str = DEFAULT_PROJECT_CURRENCY,
    repo: str | None = None,
    forge: str = "github",
    rate_cents_per_hour: int,
    valuation_rub: int,
    start_date: str,
    daily_cap_hours: float = DEFAULT_DAILY_CAP_HOURS,
    cash_share_pct: float = DEFAULT_CASH_SHARE_PCT,
    member_participant_ids=(),
) -> models.Project:
    member_participant_ids = member_participant_ids or ()
    normalized = normalize_project_name(name)
    key = project_name_key(normalized)
    _validate_name(normalized, key)
    description = _validate_description(description)
    repo = _validate_repo(repo) or None
    forge = _validate_forge(forge)
    _validate_timezone(timezone)
    _validate_currency(currency)
    _validate_rate(rate_cents_per_hour)
    _validate_valuation(valuation_rub)
    cap = _validate_cap(daily_cap_hours)
    cash = _validate_cash(cash_share_pct)
    start_iso = _validate_start_date(start_date)

    if _name_taken(db, tenant.tenant_id, key):
        raise ProjectError(
            "project_name_conflict",
            "Проект с таким названием уже есть в компании",
            409,
        )

    now = _now_iso()
    project_id = new_project_id()
    params = {
        "rate_rub_per_hour": rate_cents_per_hour // 100,
        "valuation_rub": valuation_rub,
        "daily_cap_hours": cap,
        "cash_share_pct": cash,
        "currency": currency,
    }
    project = models.Project(
        project_id=project_id,
        tenant_id=tenant.tenant_id,
        name=normalized,
        name_key=key,
        description=description or "",
        currency=currency,
        timezone=timezone,
        repo=repo,
        forge=forge,
        created_at=now,
        created_by=actor_user.user_id,
    )
    policy = models.Policy(
        policy_id=f"pol-{project_id}-v1",
        project_id=project_id,
        policy_version=1,
        sha256=hashlib.sha256(
            json.dumps(params, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest(),
        created_at=now,
        params_json=params,
    )
    rate = models.ProjectRate(
        project_id=project_id,
        effective_from=start_iso,
        value_cents=rate_cents_per_hour,
        reason="создание проекта",
        approved_by=(actor_user.name or "")[:128],
        created_at=now,
    )
    valuation = models.ProjectValuation(
        project_id=project_id,
        effective_from=start_iso,
        value_rub=valuation_rub,
        reason="создание проекта",
        approved_by=(actor_user.name or "")[:128],
        adr_ref="ADR-0027",
        created_at=now,
    )
    db.add_all([project, policy, rate, valuation])
    try:
        # DML проекта до ensure_participant_for_user: его SAVEPOINT оказывается
        # внутри реальной транзакции, поэтому rollback убирает и участника.
        db.flush()
        actor_participant = people.ensure_participant_for_user(
            db, tenant.tenant_id, actor_user
        )
        selected = _selected_participants(
            db,
            tenant.tenant_id,
            member_participant_ids,
            actor_participant.participant_id,
        )
        director = models.ProjectMember(
            member_id=new_project_member_id(),
            project_id=project_id,
            participant_id=actor_participant.participant_id,
            role="director",
            created_at=now,
            created_by=actor_user.user_id,
        )
        members = [director]
        for participant in selected:
            members.append(
                models.ProjectMember(
                    member_id=new_project_member_id(),
                    project_id=project_id,
                    participant_id=participant.participant_id,
                    role="developer",
                    created_at=now,
                    created_by=actor_user.user_id,
                )
            )
        db.add_all(members)
        audit.add(
            db,
            actor=f"user:{actor_user.user_id}",
            entity="projects",
            entity_id=project_id,
            action="project.create",
            tenant_id=tenant.tenant_id,
            project_id=project_id,
            new_value={
                "name": normalized,
                "description": project.description,
                "timezone": timezone,
                "currency": currency,
                "repo": repo,
                "forge": forge,
                "policy_version": 1,
                "rate_cents_per_hour": rate_cents_per_hour,
                "valuation_rub": valuation_rub,
                "start_date": start_iso,
                "director_participant_id": actor_participant.participant_id,
                "member_participant_ids": [
                    participant.participant_id for participant in selected
                ],
            },
        )
        db.commit()
    except ProjectError:
        db.rollback()
        raise
    except IntegrityError as err:
        db.rollback()
        if _is_name_conflict(err):
            raise ProjectError(
                "project_name_conflict",
                "Проект с таким названием уже есть в компании",
                409,
            ) from err
        raise
    except Exception:
        db.rollback()
        raise
    return project


def update_project(
    db: Session,
    project: models.Project,
    *,
    actor: str,
    name: str | None = None,
    description: str | None = None,
    repo: str | None = None,
    forge: str | None = None,
) -> models.Project:
    if project.archived_at is not None:
        raise ProjectError("project_archived", "Проект в архиве", 409)
    if description is not None:
        description = _validate_description(description)
    repo_provided = repo is not None
    if repo_provided:
        repo = _validate_repo(repo)
    if forge is not None:
        forge = _validate_forge(forge)

    old_value = {
        "name": project.name,
        "description": project.description,
        "repo": project.repo,
        "forge": project.forge,
    }
    new_name = project.name
    new_key = project.name_key
    if name is not None:
        normalized = normalize_project_name(name)
        key = project_name_key(normalized)
        _validate_name(normalized, key)
        if key != project.name_key and _name_taken(
            db,
            project.tenant_id,
            key,
            exclude_project_id=project.project_id,
        ):
            raise ProjectError(
                "project_name_conflict",
                "Проект с таким названием уже есть в компании",
                409,
            )
        new_name, new_key = normalized, key

    project.name = new_name
    project.name_key = new_key
    if description is not None:
        project.description = description
    if repo_provided:
        # Пустая строка из формы очищает репозиторий (NULL, не "").
        project.repo = repo or None
    if forge is not None:
        project.forge = forge

    new_value = {
        "name": project.name,
        "description": project.description,
        "repo": project.repo,
        "forge": project.forge,
    }
    try:
        db.flush()
    except IntegrityError as err:
        db.rollback()
        if _is_name_conflict(err):
            raise ProjectError(
                "project_name_conflict",
                "Проект с таким названием уже есть в компании",
                409,
            ) from err
        raise

    audit.record(
        db,
        actor=actor,
        entity="projects",
        entity_id=project.project_id,
        action="project.update",
        tenant_id=project.tenant_id,
        project_id=project.project_id,
        old_value=old_value,
        new_value=new_value,
    )
    return project


def archive_project(
    db: Session, project: models.Project, *, actor: str
) -> models.Project:
    if project.archived_at is not None:
        return project
    project.archived_at = _now_iso()
    audit.record(
        db,
        actor=actor,
        entity="projects",
        entity_id=project.project_id,
        action="project.archive",
        tenant_id=project.tenant_id,
        project_id=project.project_id,
        old_value={"archived_at": None},
        new_value={"archived_at": project.archived_at},
    )
    return project


# ---------- участники ----------


def list_project_members(db: Session, project: models.Project) -> list[MemberRow]:
    stmt = (
        select(models.ProjectMember, models.Participant, models.User)
        .join(
            models.Participant,
            models.Participant.participant_id
            == models.ProjectMember.participant_id,
        )
        .outerjoin(
            models.User, models.User.user_id == models.Participant.user_id
        )
        .where(
            models.ProjectMember.project_id == project.project_id,
            models.ProjectMember.removed_at.is_(None),
        )
        .order_by(models.Participant.display_name)
    )
    return [
        MemberRow(member=member, participant=participant, user=user)
        for member, participant, user in db.execute(stmt).all()
    ]


def is_project_member(
    db: Session, project: models.Project, participant_id: str
) -> bool:
    return (
        db.scalar(
            select(models.ProjectMember.member_id).where(
                models.ProjectMember.project_id == project.project_id,
                models.ProjectMember.participant_id == participant_id,
                models.ProjectMember.removed_at.is_(None),
            )
        )
        is not None
    )


def _member_for(
    db: Session, project_id: str, participant_id: str
) -> models.ProjectMember | None:
    return db.scalars(
        select(models.ProjectMember).where(
            models.ProjectMember.project_id == project_id,
            models.ProjectMember.participant_id == participant_id,
        )
    ).first()


def _require_active_member(
    db: Session, project: models.Project, participant_id: str
) -> models.ProjectMember:
    member = _member_for(db, project.project_id, participant_id)
    if member is None or member.removed_at is not None:
        raise ProjectError("member_not_found", "Участник проекта не найден", 404)
    return member


def _other_active_director_exists(
    db: Session, project_id: str, member_id: str
) -> bool:
    count = db.scalar(
        select(func.count())
        .select_from(models.ProjectMember)
        .where(
            models.ProjectMember.project_id == project_id,
            models.ProjectMember.role == "director",
            models.ProjectMember.removed_at.is_(None),
            models.ProjectMember.member_id != member_id,
        )
    )
    return int(count or 0) > 0


def _require_tenant_participant(
    db: Session, tenant_id: str, participant_id: str
) -> models.Participant:
    participant = db.scalars(
        select(models.Participant).where(
            models.Participant.tenant_id == tenant_id,
            models.Participant.participant_id == participant_id,
        )
    ).first()
    if participant is None:
        raise ProjectError(
            "participant_not_found", "Участник не найден в компании", 404
        )
    return participant


def resolve_member_ref(
    db: Session, project: models.Project, ref: str
) -> models.ProjectMember:
    member = _member_for(db, project.project_id, ref)
    if member is not None:
        return member
    participant = db.scalars(
        select(models.Participant).where(
            models.Participant.tenant_id == project.tenant_id,
            models.Participant.user_id == ref,
        )
    ).first()
    if participant is not None:
        member = _member_for(db, project.project_id, participant.participant_id)
        if member is not None:
            return member
    raise ProjectError("member_not_found", "Участник проекта не найден", 404)


def add_project_member(
    db: Session,
    project: models.Project,
    *,
    participant_id: str,
    role: str,
    actor: str,
) -> models.ProjectMember:
    if project.archived_at is not None:
        raise ProjectError("project_archived", "Проект в архиве", 409)
    _validate_role(role)
    participant = _require_tenant_participant(
        db, project.tenant_id, participant_id
    )
    if participant.status != "active":
        raise ProjectError("participant_inactive", "Участник неактивен", 422)
    existing = _member_for(db, project.project_id, participant_id)
    if existing is not None and existing.removed_at is None:
        raise ProjectError(
            "member_exists", "Участник уже в команде проекта", 409
        )

    if existing is not None:
        old_value = {
            "role": existing.role,
            "removed_at": existing.removed_at,
        }
        existing.removed_at = None
        existing.role = role
        member = existing
    else:
        old_value = None
        member = models.ProjectMember(
            member_id=new_project_member_id(),
            project_id=project.project_id,
            participant_id=participant_id,
            role=role,
            created_at=_now_iso(),
            created_by=actor,
        )
        db.add(member)

    audit.record(
        db,
        actor=actor,
        entity="project_members",
        entity_id=member.member_id,
        action="project_member.add",
        tenant_id=project.tenant_id,
        project_id=project.project_id,
        old_value=old_value,
        new_value={"participant_id": participant_id, "role": role},
    )
    return member


def update_project_member(
    db: Session,
    project: models.Project,
    *,
    participant_id: str,
    role: str,
    actor: str,
) -> models.ProjectMember:
    if project.archived_at is not None:
        raise ProjectError("project_archived", "Проект в архиве", 409)
    _validate_role(role)
    member = _require_active_member(db, project, participant_id)
    if (
        member.role == "director"
        and role != "director"
        and not _other_active_director_exists(
            db, project.project_id, member.member_id
        )
    ):
        raise ProjectError(
            "last_director",
            "Нельзя понизить последнего директора проекта",
            409,
        )
    old_value = {"role": member.role}
    member.role = role
    audit.record(
        db,
        actor=actor,
        entity="project_members",
        entity_id=member.member_id,
        action="project_member.update",
        tenant_id=project.tenant_id,
        project_id=project.project_id,
        old_value=old_value,
        new_value={"role": role},
    )
    return member


def remove_project_member(
    db: Session,
    project: models.Project,
    *,
    participant_id: str,
    actor: str,
) -> None:
    if project.archived_at is not None:
        raise ProjectError("project_archived", "Проект в архиве", 409)
    member = _require_active_member(db, project, participant_id)
    if member.role == "director" and not _other_active_director_exists(
        db, project.project_id, member.member_id
    ):
        raise ProjectError(
            "last_director",
            "Нельзя удалить последнего директора проекта",
            409,
        )
    old_value = {"role": member.role}
    member.removed_at = _now_iso()
    audit.record(
        db,
        actor=actor,
        entity="project_members",
        entity_id=member.member_id,
        action="project_member.remove",
        tenant_id=project.tenant_id,
        project_id=project.project_id,
        old_value=old_value,
        new_value={"removed_at": member.removed_at},
    )


# ---------- индивидуальные ставки ----------


def create_participant_rate(
    db: Session,
    project: models.Project,
    *,
    participant_id: str,
    effective_from: str,
    value_cents: int,
    reason: str,
    approved_by: str,
) -> models.ParticipantRate | None:
    """Создать индивидуальную ставку; None — такая дата уже задана.

    Заднее число запрещено (V-04): дата сравнивается с сегодняшним днем по
    часовому поясу проекта. Уникальность `(project_id, participant_id,
    effective_from)` проверяется до вставки и ловится на IntegrityError.
    """
    today = _local_today(project.timezone)
    if effective_from < today:
        raise ProjectError(
            "version_backdated",
            f"effective_from {effective_from} раньше сегодня ({today}): "
            "заднее число запрещено (V-04)",
            422,
        )
    existing = db.get(
        models.ParticipantRate,
        (project.project_id, participant_id, effective_from),
    )
    if existing is not None:
        return None
    row = models.ParticipantRate(
        project_id=project.project_id,
        participant_id=participant_id,
        effective_from=effective_from,
        value_cents=value_cents,
        reason=reason,
        approved_by=approved_by,
        created_at=_now_iso(),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    return row


# ---------- сериализация ----------


def _param_int(params: dict, key: str, default: int) -> int:
    try:
        return int(params.get(key, default))
    except (TypeError, ValueError):
        return default


def _param_float(params: dict, key: str, default: float) -> float:
    try:
        return float(params.get(key, default))
    except (TypeError, ValueError):
        return default


def _local_today(tz: str) -> str:
    try:
        return datetime.now(ZoneInfo(tz)).date().isoformat()
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return datetime.now(timezone.utc).date().isoformat()


def _value_on_date(rows, today: str):
    selected = None
    for row in rows:
        if row.effective_from <= today:
            selected = row
        else:
            break
    if selected is None and rows:
        selected = rows[0]
    return selected


def _policy_payload(db: Session, project: models.Project) -> dict:
    info = project_policy(db, project)
    params = info["params"]
    rates = list(
        db.scalars(
            select(models.ProjectRate)
            .where(models.ProjectRate.project_id == project.project_id)
            .order_by(models.ProjectRate.effective_from)
        ).all()
    )
    valuations = list(
        db.scalars(
            select(models.ProjectValuation)
            .where(models.ProjectValuation.project_id == project.project_id)
            .order_by(models.ProjectValuation.effective_from)
        ).all()
    )
    today = _local_today(project.timezone)
    rate = _value_on_date(rates, today)
    valuation = _value_on_date(valuations, today)

    if rate is not None:
        rate_cents = int(rate.value_cents)
    else:
        rate_cents = _param_int(params, "rate_rub_per_hour", 500) * 100
    if valuation is not None:
        valuation_rub = int(valuation.value_rub)
    else:
        valuation_rub = _param_int(params, "valuation_rub", DEFAULT_VALUATION_RUB)

    if rates:
        effective_from = rates[0].effective_from
    elif valuations:
        effective_from = valuations[0].effective_from
    else:
        effective_from = ""

    return {
        "policy_version": int(info["policy_version"]),
        "rate_cents_per_hour": rate_cents,
        "valuation_rub": valuation_rub,
        "daily_cap_hours": _param_float(
            params, "daily_cap_hours", DEFAULT_DAILY_CAP_HOURS
        ),
        "cash_share_pct": _param_float(
            params, "cash_share_pct", DEFAULT_CASH_SHARE_PCT
        ),
        "currency": str(params.get("currency") or project.currency),
        "effective_from": effective_from,
    }


def serialize_project(
    db: Session,
    project: models.Project,
    *,
    include_money: bool,
    viewer_participant_id: str | None = None,
) -> dict:
    members_count = int(
        db.scalar(
            select(func.count())
            .select_from(models.ProjectMember)
            .where(
                models.ProjectMember.project_id == project.project_id,
                models.ProjectMember.removed_at.is_(None),
            )
        )
        or 0
    )
    viewer_role = None
    if viewer_participant_id is not None:
        viewer = _member_for(db, project.project_id, viewer_participant_id)
        if viewer is not None and viewer.removed_at is None:
            viewer_role = viewer.role

    return {
        "project_id": project.project_id,
        "name": project.name,
        "description": project.description,
        "timezone": project.timezone,
        "currency": project.currency,
        "repo": project.repo,
        "forge": project.forge,
        "archived_at": project.archived_at,
        "created_at": project.created_at,
        "members_count": members_count,
        "viewer_role": viewer_role,
        "policy": _policy_payload(db, project) if include_money else None,
        "month_hours": None,
        "month_amount_cents": None,
        "month_share": None,
    }
