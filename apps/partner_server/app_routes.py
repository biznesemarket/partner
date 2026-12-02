"""Страницы кабинета `/app`: обзор, разделы-заглушки и переключатель компании.

Все проверки ролей — серверные (`auth.allowed_sections`). UI лишь скрывает
пункты; запрос чужого раздела возвращает 403.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import audit, auth, cabinet_api, models, notify, people, projects, web
from .config import settings
from .db import get_db

router = APIRouter()

MANAGER_ROLES = ("company_admin", "director")
PEOPLE_ROLES = ("company_admin", "director")
PROJECT_PAGE_ROLES = ("company_admin", "director", "developer")
PROJECT_TABS = ("overview", "team", "settings")
INVITE_ROLES = {
    code: models.MEMBERSHIP_ROLE_LABELS[code] for code in models.MEMBERSHIP_ROLES
}


def _invite_roles(role: str | None) -> dict[str, str]:
    """Роли для формы приглашения: company_admin доступен только админу."""
    return {
        code: models.MEMBERSHIP_ROLE_LABELS[code]
        for code in models.MEMBERSHIP_ROLES
        if not (role == "director" and code == "company_admin")
    }
PROJECT_TIMEZONES = (
    "Europe/Moscow",
    "Europe/Kaliningrad",
    "Asia/Yekaterinburg",
    "Asia/Novosibirsk",
    "Asia/Vladivostok",
)


def _actor(context: web.AuthContext) -> str:
    return f"user:{context.user.user_id}"


def _page_roles(
    db: Session, context: web.AuthContext, *roles: str
) -> None:
    """403 + аудит, если роль не из списка или нет активной компании."""
    role = context.role
    if context.is_superadmin or context.tenant is None or role not in roles:
        audit.record(
            db,
            actor=_actor(context),
            entity="app_access",
            entity_id=(
                context.tenant.tenant_id if context.tenant is not None else "none"
            ),
            action="access.denied",
            tenant_id=(
                context.tenant.tenant_id if context.tenant is not None else None
            ),
            meta={"role": role, "allowed": list(roles)},
        )
        raise HTTPException(
            403,
            {
                "code": "role_denied",
                "detail": "Роль не имеет доступа к разделу",
            },
        )


def _tenant(context: web.AuthContext) -> models.Tenant:
    if context.tenant is None:
        raise HTTPException(
            403,
            {
                "code": "no_active_company",
                "detail": "Нет активной компании",
            },
        )
    return context.tenant


def _project_for_page(
    db: Session,
    context: web.AuthContext,
    project_id: str,
    *,
    allow_member: bool = False,
) -> models.Project:
    """Проект в tenant контекста; чужой tenant — инцидент, developer — 404."""
    tenant = _tenant(context)
    project = db.get(models.Project, project_id)
    if project is None:
        raise HTTPException(
            404, {"code": "project_not_found", "detail": "Проект не найден"}
        )
    if project.tenant_id != tenant.tenant_id:
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="projects",
            entity_id=project_id,
            meta={"tenant": tenant.tenant_id},
            tenant_id=tenant.tenant_id,
        )
        raise HTTPException(
            404, {"code": "project_not_found", "detail": "Проект не найден"}
        )
    if allow_member and context.role == "developer":
        participant = people.participant_for_user(
            db, tenant.tenant_id, context.user.user_id
        )
        if participant is None or not projects.is_project_member(
            db, project, participant.participant_id
        ):
            audit.record(
                db,
                actor=_actor(context),
                entity="projects",
                entity_id=project_id,
                action="access.denied",
                tenant_id=tenant.tenant_id,
                project_id=project_id,
                meta={"reason": "not_project_member"},
            )
            raise HTTPException(
                404,
                {"code": "project_not_found", "detail": "Проект не найден"},
            )
    return project


def _participant_in_tenant(
    db: Session, tenant_id: str, participant_id: str
) -> bool:
    return (
        db.scalar(
            select(models.Participant.participant_id).where(
                models.Participant.tenant_id == tenant_id,
                models.Participant.participant_id == participant_id,
                models.Participant.status == "active",
            )
        )
        is not None
    )


def _audit_missing_participants(
    db: Session,
    context: web.AuthContext,
    tenant: models.Tenant,
    participant_ids,
) -> None:
    for participant_id in dict.fromkeys(participant_ids):
        if not _participant_in_tenant(db, tenant.tenant_id, participant_id):
            audit.record(
                db,
                actor=_actor(context),
                entity="people",
                entity_id=participant_id,
                action="access.denied",
                tenant_id=tenant.tenant_id,
                meta={"reason": "participant_not_found"},
            )


def _viewer_participant_id(
    db: Session, context: web.AuthContext
) -> str | None:
    if context.tenant is None:
        return None
    participant = people.participant_for_user(
        db, context.tenant.tenant_id, context.user.user_id
    )
    return participant.participant_id if participant is not None else None


def _serialized_project(
    db: Session, context: web.AuthContext, project: models.Project
) -> dict:
    return projects.serialize_project(
        db,
        project,
        include_money=context.role in MANAGER_ROLES,
        viewer_participant_id=_viewer_participant_id(db, context),
    )


def _project_page_context(
    db: Session,
    context: web.AuthContext,
    project: models.Project,
    *,
    tab: str = "overview",
    created: int = 0,
    saved: int = 0,
    error: str | None = None,
) -> dict:
    tenant = _tenant(context)
    money_visible = context.role in MANAGER_ROLES
    payload = _serialized_project(db, context, project)
    members = projects.list_project_members(db, project)
    available: list[people.PeopleRow] = []
    if money_visible:
        # Список кандидатов нужен только форме управления; developer его
        # не видит, поэтому не тратим запрос вхолостую.
        member_ids = {row.participant.participant_id for row in members}
        available = [
            row
            for row in people.list_people(db, tenant.tenant_id)
            if row.participant.status == "active"
            and row.participant.participant_id not in member_ids
        ]
    return {
        "active_section": "projects",
        "project": payload,
        "policy": payload["policy"] if money_visible else None,
        "members": members,
        "participants_available": available,
        "can_manage": money_visible,
        "money_visible": money_visible,
        "is_developer": context.role == "developer",
        "project_role_labels": models.PROJECT_ROLE_LABELS,
        "tab": tab,
        "created": bool(created),
        "saved": bool(saved),
        "error": error,
    }


def _render_project(
    request: Request,
    db: Session,
    context: web.AuthContext,
    project: models.Project,
    *,
    tab: str = "overview",
    created: int = 0,
    saved: int = 0,
    error: str | None = None,
    status_code: int = 200,
):
    return web.render(
        request,
        "project.html",
        _project_page_context(
            db,
            context,
            project,
            tab=tab,
            created=created,
            saved=saved,
            error=error,
        ),
        status_code=status_code,
        auth_context=context,
    )


def _wizard_people(
    db: Session, tenant: models.Tenant, context: web.AuthContext
) -> list[people.PeopleRow]:
    rows = []
    for row in people.list_people(db, tenant.tenant_id):
        if row.participant.status != "active":
            continue
        if row.participant.user_id == context.user.user_id:
            continue
        rows.append(row)
    return rows


def _wizard_timezones(current: str) -> list[str]:
    zones = list(PROJECT_TIMEZONES)
    if current and current not in zones:
        zones.append(current)
    return zones


def _wizard_defaults() -> dict:
    return {
        "name": "",
        "description": "",
        "timezone": projects.DEFAULT_PROJECT_TIMEZONE,
        "currency": projects.DEFAULT_PROJECT_CURRENCY,
        "repo": "",
        "rate_rub": str(projects.DEFAULT_RATE_CENTS_PER_HOUR // 100),
        "valuation_rub": str(projects.DEFAULT_VALUATION_RUB),
        "daily_cap_hours": str(projects.DEFAULT_DAILY_CAP_HOURS),
        "cash_share_pct": str(projects.DEFAULT_CASH_SHARE_PCT),
        "start_date": datetime.now(timezone.utc).date().isoformat(),
    }


def _render_new(
    request: Request,
    db: Session,
    context: web.AuthContext,
    *,
    values: dict,
    selected_ids=None,
    error: str | None = None,
    status_code: int = 200,
):
    tenant = _tenant(context)
    return web.render(
        request,
        "project_new.html",
        {
            "active_section": "projects",
            "values": values,
            "selected_ids": set(selected_ids or ()),
            "people": _wizard_people(db, tenant, context),
            "timezones": _wizard_timezones(values.get("timezone", "")),
            "error": error,
        },
        status_code=status_code,
        auth_context=context,
    )


def _people_values(**overrides) -> dict:
    values = {"display_name": "", "email": "", "role": "developer", "name": ""}
    values.update(overrides)
    return values


def _people_page_context(
    db: Session,
    context: web.AuthContext,
    *,
    created: int = 0,
    invite_result: dict | None = None,
    error: str | None = None,
    values: dict | None = None,
) -> dict:
    tenant = _tenant(context)
    return {
        "active_section": "people",
        "people": people.list_people(db, tenant.tenant_id),
        "invitations": people.list_pending_invitations(db, tenant.tenant_id),
        "roles": _invite_roles(context.role),
        "role_labels": INVITE_ROLES,
        "created": bool(created),
        "invite_result": invite_result,
        "error": error,
        "values": values or _people_values(),
    }


def _render_people(
    request: Request,
    db: Session,
    context: web.AuthContext,
    *,
    created: int = 0,
    invite_result: dict | None = None,
    error: str | None = None,
    values: dict | None = None,
    status_code: int = 200,
):
    return web.render(
        request,
        "people.html",
        _people_page_context(
            db,
            context,
            created=created,
            invite_result=invite_result,
            error=error,
            values=values,
        ),
        status_code=status_code,
        auth_context=context,
    )


def _decimal(value: str) -> Decimal | None:
    text = str(value or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _to_int(value: str, *, scale: int = 1, default: int = 0) -> int:
    parsed = _decimal(value)
    if parsed is None or not parsed.is_finite():
        return default
    try:
        return int(parsed * scale)
    except (ValueError, OverflowError):
        return default


def _to_float(value: str, *, default: float = 0.0) -> float:
    parsed = _decimal(value)
    if parsed is None or not parsed.is_finite():
        return default
    return float(parsed)


def _overview_for_superadmin(db: Session) -> dict:
    tenants = db.scalar(select(func.count()).select_from(models.Tenant)) or 0
    users = db.scalar(select(func.count()).select_from(models.User)) or 0
    memberships = (
        db.scalar(
            select(func.count())
            .select_from(models.TenantMembership)
            .where(models.TenantMembership.status == "active")
        )
        or 0
    )
    invitations = (
        db.scalar(
            select(func.count())
            .select_from(models.Invitation)
            .where(models.Invitation.status == "pending")
        )
        or 0
    )
    return {
        "subtitle": "Платформа: компании, пользователи, доступы и лицензии.",
        "stats": [
            {"label": "Компании", "value": tenants, "hint": "в базе"},
            {"label": "Пользователи", "value": users, "hint": "аккаунты кабинетов"},
            {
                "label": "Активные членства",
                "value": memberships,
                "hint": "роли в компаниях",
            },
            {
                "label": "Приглашения",
                "value": invitations,
                "hint": "ожидают принятия",
            },
        ],
        "empty_title": "Кабинет платформы готов",
        "empty_text": (
            "Разделы компаний, тарифов, платежей и лицензий появятся "
            "в следующих фазах. Сейчас доступны вход и переключение компании."
        ),
        "empty_href": "/app/companies",
        "empty_label": "Компании",
    }


def _overview_for_company(db: Session, context: web.AuthContext) -> dict:
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    projects = (
        db.scalar(
            select(func.count())
            .select_from(models.Project)
            .where(models.Project.tenant_id == tenant_id)
        )
        or 0
    )
    people = (
        db.scalar(
            select(func.count())
            .select_from(models.Participant)
            .where(models.Participant.tenant_id == tenant_id)
        )
        or 0
    )
    members = (
        db.scalar(
            select(func.count())
            .select_from(models.TenantMembership)
            .where(
                models.TenantMembership.tenant_id == tenant_id,
                models.TenantMembership.status == "active",
            )
        )
        or 0
    )
    role = context.role
    if role in ("company_admin", "director"):
        stats = [
            {"label": "Проекты", "value": projects, "hint": "в компании"},
            {"label": "Люди", "value": people, "hint": "участники"},
            {"label": "Доступы", "value": members, "hint": "активные роли"},
            {"label": "Роль", "value": context.role_label, "hint": ""},
        ]
        empty = {
            "title": "Начните с проектов",
            "text": (
                "Проекты, команда и деньги появятся здесь после Фазы 2. "
                "Сейчас кабинет проверяет вход, роли и изоляцию компаний."
            ),
            "href": "/app/projects",
            "label": "Проекты",
        }
    elif role == "developer":
        stats = [
            {"label": "Мои проекты", "value": 0, "hint": "после Фазы 3"},
            {"label": "Мои дни", "value": 0, "hint": "в этом месяце"},
            {"label": "Мой вклад", "value": "0 ₽", "hint": "начислено"},
            {"label": "Роль", "value": context.role_label, "hint": ""},
        ]
        empty = {
            "title": "Мои проекты появятся здесь",
            "text": (
                "Вклад в рублях и процентах, дни и документы будут "
                "доступны после подключения проекта в следующих фазах."
            ),
            "href": "/app/projects",
            "label": "Мои проекты",
        }
    elif role == "lawyer":
        stats = [
            {"label": "Договоры", "value": 0, "hint": "после Фазы 4"},
            {"label": "К подписанию", "value": 0, "hint": "ожидают"},
            {"label": "Шаблоны", "value": 0, "hint": "утверждённые"},
            {"label": "Роль", "value": context.role_label, "hint": ""},
        ]
        empty = {
            "title": "Юридический реестр пока пуст",
            "text": (
                "Договоры, статусы и подписанные файлы появятся здесь "
                "после Фазы 4. Доступ к часам и суммам разработчиков скрыт."
            ),
            "href": "/app/legal",
            "label": "Юридическое",
        }
    elif role == "accountant":
        stats = [
            {"label": "Начислено", "value": "0 ₽", "hint": "за период"},
            {"label": "Выплачено", "value": "0 ₽", "hint": "за период"},
            {"label": "К выплате", "value": "0 ₽", "hint": "после Фазы 5"},
            {"label": "Роль", "value": context.role_label, "hint": ""},
        ]
        empty = {
            "title": "Бухгалтерия пока пуста",
            "text": (
                "Начисления, выплаты и экспорт появятся здесь после Фазы 5. "
                "Ставки и договоры бухгалтер не меняет."
            ),
            "href": "/app/accounting",
            "label": "Бухгалтерия",
        }
    else:
        stats = [
            {"label": "Роль", "value": context.role_label, "hint": ""},
        ]
        empty = {
            "title": "Кабинет готов",
            "text": "Разделы появятся в следующих фазах.",
            "href": "/app",
            "label": "Обзор",
        }
    return {
        "subtitle": f"{context.tenant.name}: сводка роли «{context.role_label}».",
        "stats": stats,
        "empty_title": empty["title"],
        "empty_text": empty["text"],
        "empty_href": empty["href"],
        "empty_label": empty["label"],
    }


@router.get("/app", include_in_schema=False)
def overview(
    request: Request,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    if context.is_superadmin:
        data = _overview_for_superadmin(db)
    elif context.tenant is None:
        return web.render(
            request,
            "no_access.html",
            {"active_section": "overview"},
            auth_context=context,
        )
    else:
        data = _overview_for_company(db, context)
    return web.render(
        request,
        "overview.html",
        {"active_section": "overview", **data},
        auth_context=context,
    )


@router.get("/app/projects", include_in_schema=False)
def projects_page(
    request: Request,
    archived: int = 0,
    q: str = "",
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PROJECT_PAGE_ROLES)
    tenant = _tenant(context)
    if context.role == "developer":
        participant = people.participant_for_user(
            db, tenant.tenant_id, context.user.user_id
        )
        if participant is None:
            rows = []
        else:
            rows = projects.list_projects(
                db,
                tenant.tenant_id,
                include_archived=bool(archived),
                q=q,
                participant_id=participant.participant_id,
            )
    else:
        rows = projects.list_projects(
            db,
            tenant.tenant_id,
            include_archived=bool(archived),
            q=q,
        )
    if archived:
        rows = [
            project for project in rows if project.archived_at is not None
        ]
    return web.render(
        request,
        "projects.html",
        {
            "active_section": "projects",
            "projects": [
                _serialized_project(db, context, project) for project in rows
            ],
            "archived": int(bool(archived)),
            "q": q,
            "can_manage": context.role in MANAGER_ROLES,
            "money_visible": context.role in MANAGER_ROLES,
            "is_developer": context.role == "developer",
        },
        auth_context=context,
    )


@router.get("/app/projects/new", include_in_schema=False)
def project_new_page(
    request: Request,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    _tenant(context)
    return _render_new(request, db, context, values=_wizard_defaults())


@router.post("/app/projects/new", include_in_schema=False)
def project_new_submit(
    request: Request,
    name: str = Form(default=""),
    description: str = Form(default=""),
    timezone: str = Form(default=projects.DEFAULT_PROJECT_TIMEZONE),
    currency: str = Form(default=projects.DEFAULT_PROJECT_CURRENCY),
    repo: str = Form(default=""),
    rate_rub: str = Form(default=""),
    valuation_rub: str = Form(default=""),
    daily_cap_hours: str = Form(default=""),
    cash_share_pct: str = Form(default=""),
    start_date: str = Form(default=""),
    participant_ids: list[str] = Form(default=[]),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    tenant = _tenant(context)
    values = {
        "name": name,
        "description": description,
        "timezone": timezone,
        "currency": currency,
        "repo": repo,
        "rate_rub": rate_rub,
        "valuation_rub": valuation_rub,
        "daily_cap_hours": daily_cap_hours,
        "cash_share_pct": cash_share_pct,
        "start_date": start_date,
    }
    selected_ids = list(dict.fromkeys(participant_ids))
    try:
        project = projects.create_project(
            db,
            tenant=tenant,
            actor_user=context.user,
            name=name,
            description=description,
            timezone=timezone,
            currency=currency,
            repo=repo or None,
            rate_cents_per_hour=_to_int(rate_rub, scale=100),
            valuation_rub=_to_int(valuation_rub),
            start_date=start_date,
            daily_cap_hours=_to_float(daily_cap_hours),
            cash_share_pct=_to_float(cash_share_pct),
            member_participant_ids=selected_ids,
        )
    except projects.ProjectError as err:
        if err.code == "participant_not_found":
            _audit_missing_participants(db, context, tenant, selected_ids)
        return _render_new(
            request,
            db,
            context,
            values=values,
            selected_ids=selected_ids,
            error=err.message,
            status_code=err.status,
        )
    return RedirectResponse(
        f"/app/projects/{project.project_id}?created=1", status_code=303
    )


@router.get("/app/projects/{project_id}", include_in_schema=False)
def project_page(
    project_id: str,
    request: Request,
    tab: str = "overview",
    created: int = 0,
    saved: int = 0,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PROJECT_PAGE_ROLES)
    project = _project_for_page(
        db, context, project_id, allow_member=True
    )
    if tab not in PROJECT_TABS:
        tab = "overview"
    if context.role == "developer" and tab == "settings":
        return RedirectResponse(
            f"/app/projects/{project_id}?tab=overview", status_code=303
        )
    return _render_project(
        request,
        db,
        context,
        project,
        tab=tab,
        created=created,
        saved=saved,
    )


@router.post("/app/projects/{project_id}", include_in_schema=False)
def project_update(
    project_id: str,
    request: Request,
    name: str = Form(default=""),
    description: str = Form(default=""),
    repo: str = Form(default=""),
    forge: str | None = Form(default=None),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    try:
        projects.update_project(
            db,
            project,
            actor=_actor(context),
            name=name,
            description=description,
            repo=repo,
            forge=forge,
        )
    except projects.ProjectError as err:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="settings",
            error=err.message,
            status_code=err.status,
        )
    db.commit()
    return RedirectResponse(
        f"/app/projects/{project_id}?tab=settings&saved=1", status_code=303
    )


@router.post("/app/projects/{project_id}/archive", include_in_schema=False)
def project_archive(
    project_id: str,
    request: Request,
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    try:
        projects.archive_project(db, project, actor=_actor(context))
        db.commit()
    except projects.ProjectError as err:
        return _render_project(
            request,
            db,
            context,
            project,
            error=err.message,
            status_code=err.status,
        )
    return RedirectResponse("/app/projects?archived=1", status_code=303)


@router.post(
    "/app/projects/{project_id}/members", include_in_schema=False
)
def project_member_add(
    project_id: str,
    request: Request,
    participant_id: str = Form(default=""),
    role: str = Form(default="developer"),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    try:
        projects.add_project_member(
            db,
            project,
            participant_id=participant_id,
            role=role,
            actor=_actor(context),
        )
        db.commit()
    except projects.ProjectError as err:
        if err.code == "participant_not_found":
            _audit_missing_participants(
                db, context, _tenant(context), [participant_id]
            )
        return _render_project(
            request,
            db,
            context,
            project,
            tab="team",
            error=err.message,
            status_code=err.status,
        )
    return RedirectResponse(
        f"/app/projects/{project_id}?tab=team", status_code=303
    )


@router.post(
    "/app/projects/{project_id}/members/{participant_id}/update",
    include_in_schema=False,
)
def project_member_update(
    project_id: str,
    participant_id: str,
    request: Request,
    role: str = Form(default="developer"),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    try:
        projects.update_project_member(
            db,
            project,
            participant_id=participant_id,
            role=role,
            actor=_actor(context),
        )
        db.commit()
    except projects.ProjectError as err:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="team",
            error=err.message,
            status_code=err.status,
        )
    return RedirectResponse(
        f"/app/projects/{project_id}?tab=team", status_code=303
    )


@router.post(
    "/app/projects/{project_id}/members/{participant_id}/remove",
    include_in_schema=False,
)
def project_member_remove(
    project_id: str,
    participant_id: str,
    request: Request,
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    try:
        projects.remove_project_member(
            db,
            project,
            participant_id=participant_id,
            actor=_actor(context),
        )
        db.commit()
    except projects.ProjectError as err:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="team",
            error=err.message,
            status_code=err.status,
        )
    return RedirectResponse(
        f"/app/projects/{project_id}?tab=team", status_code=303
    )


@router.get("/app/people", include_in_schema=False)
def people_page(
    request: Request,
    created: int = 0,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PEOPLE_ROLES)
    _tenant(context)
    return _render_people(request, db, context, created=created)


@router.post("/app/people", include_in_schema=False)
def people_create(
    request: Request,
    display_name: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PEOPLE_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    tenant = _tenant(context)
    values = _people_values(display_name=display_name)
    try:
        people.create_person(
            db,
            tenant_id=tenant.tenant_id,
            display_name=display_name,
            actor=_actor(context),
        )
        db.commit()
    except people.PeopleError as err:
        db.rollback()
        return _render_people(
            request,
            db,
            context,
            values=values,
            error=err.message,
            status_code=err.status,
        )
    return RedirectResponse("/app/people?created=1", status_code=303)


@router.post("/app/people/invite", include_in_schema=False)
def people_invite(
    request: Request,
    background_tasks: BackgroundTasks,
    email: str = Form(default=""),
    role: str = Form(default="developer"),
    name: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PEOPLE_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    tenant = _tenant(context)
    values = _people_values(email=email, role=role, name=name)
    try:
        invitation, raw_token = people.invite_person(
            db,
            tenant_id=tenant.tenant_id,
            email=email,
            role=role,
            name=name,
            invited_by=_actor(context),
            actor_role=context.role or "",
        )
    except (people.PeopleError, auth.AuthError) as err:
        db.rollback()
        return _render_people(
            request,
            db,
            context,
            values=values,
            error=err.message,
            status_code=err.status,
        )
    link = people.invitation_link(raw_token)
    notification_id = notify.queue(
        db,
        kind="auth_invitation",
        recipient=invitation.email,
        payload={
            "invitation_id": invitation.invitation_id,
            "tenant_id": tenant.tenant_id,
        },
        text=(
            "Партнер: приглашение в компанию\n"
            f"Ссылка действует {settings.invitation_ttl_days} дн.: {link}"
        ),
        tenant_id=tenant.tenant_id,
    )
    background_tasks.add_task(
        cabinet_api._deliver_invitation_email, db.get_bind(), notification_id
    )
    invite_result = {
        "email": invitation.email,
        "role": invitation.role,
        "role_label": INVITE_ROLES.get(invitation.role, invitation.role),
        "url": link,
        "email_queued": bool(settings.smtp_host),
    }
    return _render_people(
        request,
        db,
        context,
        invite_result=invite_result,
        values=_people_values(),
    )


@router.get("/app/{section}", include_in_schema=False)
def section_page(
    section: str,
    request: Request,
    context: web.AuthContext = Depends(web.require_page),
):
    title = auth.SECTION_TITLES.get(section)
    if title is None:
        raise HTTPException(404, "Раздел не найден")
    if section not in auth.allowed_sections(context.role):
        raise HTTPException(
            403,
            {
                "code": "section_denied",
                "detail": f"Роль {context.role!r} не имеет доступа к разделу",
            },
        )
    if section == "overview":
        return RedirectResponse("/app", status_code=303)
    return web.render(
        request,
        "section.html",
        {"active_section": section, "section_title": title},
        auth_context=context,
    )


@router.post("/app/company", include_in_schema=False)
def switch_company(
    request: Request,
    tenant_id: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "Компания не найдена")
    if not context.is_superadmin:
        membership = auth.membership_for(
            db, context.user.user_id, tenant.tenant_id
        )
        if membership is None:
            audit.record(
                db,
                actor=f"user:{context.user.user_id}",
                entity="company",
                entity_id=tenant.tenant_id,
                action="access.denied",
                tenant_id=tenant.tenant_id,
                meta={"reason": "company_switch"},
            )
            raise HTTPException(
                403,
                {
                    "code": "company_forbidden",
                    "detail": "Нет доступа к этой компании",
                },
            )
    context.session.active_tenant_id = tenant.tenant_id
    db.commit()
    return RedirectResponse("/app", status_code=303)
