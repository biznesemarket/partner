"""JSON API кабинетов: `/v1/projects`, `/v1/people` и `/v1/me/*`.

Маршруты используют cookie-сессию кабинета (`web.require_api_auth`), а не
Bearer-токены агента. Мутации требуют `X-CSRF-Token` и проверяются через
`web.require_csrf`. Роли компании — `company_roles(...)`: суперадмин,
отсутствие tenant и чужая роль получают 403 `role_denied` с записью в аудит.

Изоляция tenant: обращение к проекту другой компании — инцидент
`cross_tenant_denied` и 404 (чужой проект неотличим от несуществующего).
Разработчик видит только проекты, где он участник команды; чужие суммы,
ставки, оценки и настройки ему не отдаются, почта скрыта. Свои суммы и долю
он получает через `/v1/me/*` (read-only, без мутаций).
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import (
    accounting,
    audit,
    contracts,
    insights,
    models,
    notify,
    people,
    projects,
    service,
    web,
)
from .config import settings
from .db import get_db

DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
MONTH_PATTERN = r"^\d{4}-\d{2}$"
PROJECT_ROLE_PATTERN = r"^(director|developer|lawyer|accountant)$"
MEMBERSHIP_ROLE_PATTERN = (
    r"^(company_admin|director|developer|lawyer|accountant)$"
)
MANAGER_ROLES = ("company_admin", "director")
ACCOUNTING_ROLES = ("company_admin", "director", "accountant")
CONTRACT_ROLES = ("company_admin", "director", "lawyer")
PAYOUT_STATUS_PATTERN = (
    r"^(" + "|".join(accounting.PAYOUT_STATUSES) + r")$"
)
CONTRACT_STATUS_PATTERN = (
    r"^(" + "|".join(contracts.CONTRACT_STATUSES) + r")$"
)
CONTRACT_VARIANT_PATTERN = r"^(draft|signed)$"

router = APIRouter(prefix="/v1")


# ---------- модели запросов ----------


class ProjectCreateIn(BaseModel):
    name: str
    description: str = ""
    timezone: str = projects.DEFAULT_PROJECT_TIMEZONE
    currency: str = projects.DEFAULT_PROJECT_CURRENCY
    repo: str | None = None
    forge: str = "github"
    rate_cents_per_hour: int = Field(gt=0, le=projects.MAX_RATE_CENTS_PER_HOUR)
    valuation_rub: int = Field(gt=0, le=projects.MAX_VALUATION_RUB)
    start_date: str = Field(pattern=DATE_PATTERN)
    daily_cap_hours: float = projects.DEFAULT_DAILY_CAP_HOURS
    cash_share_pct: float = projects.DEFAULT_CASH_SHARE_PCT
    member_participant_ids: list[str] = Field(default_factory=list)


class ProjectUpdateIn(BaseModel):
    name: str | None = None
    description: str | None = None
    repo: str | None = None
    forge: str | None = None


class ProjectMemberIn(BaseModel):
    participant_id: str
    role: str = Field(pattern=PROJECT_ROLE_PATTERN)


class ProjectMemberUpdateIn(BaseModel):
    role: str = Field(pattern=PROJECT_ROLE_PATTERN)


class PersonIn(BaseModel):
    display_name: str


class InviteIn(BaseModel):
    email: str
    role: str = Field(pattern=MEMBERSHIP_ROLE_PATTERN)
    name: str | None = None


class ContractCreateIn(BaseModel):
    project_id: str = Field(min_length=1, max_length=64)
    participant_id: str = Field(min_length=1, max_length=64)
    kind: str = Field(pattern=r"^(contract|amendment)$")
    data: dict = Field(default_factory=dict)


class ContractDeclineIn(BaseModel):
    reason: str = Field(min_length=5, max_length=2000)


class PayoutCreateIn(BaseModel):
    project_id: str = Field(min_length=1, max_length=64)
    participant_id: str = Field(min_length=1, max_length=64)
    month: str = Field(pattern=r"^\d{4}-\d{2}$")
    amount_cents: int = Field(gt=0)
    note: str = Field(default="", max_length=1000)


class PayoutCancelIn(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


# ---------- зависимости и ошибки ----------


def company_roles(*roles: str):
    """FastAPI-зависимость: cookie-сессия кабинета + роль компании из списка."""
    allowed = tuple(roles)

    def dependency(
        request: Request,
        context: web.AuthContext = Depends(web.require_api_auth),
        db: Session = Depends(get_db),
    ) -> web.AuthContext:
        role = context.role
        if context.is_superadmin or context.tenant is None or role not in allowed:
            audit.record(
                db,
                actor=f"user:{context.user.user_id}",
                entity="api_access",
                entity_id=request.url.path[:96],
                action="access.denied",
                tenant_id=(
                    context.tenant.tenant_id if context.tenant is not None else None
                ),
                meta={
                    "role": role,
                    "allowed": list(allowed),
                    "path": request.url.path,
                },
            )
            raise HTTPException(
                403,
                {
                    "code": "role_denied",
                    "detail": "Роль не имеет доступа к разделу",
                },
            )
        return context

    return dependency


def _csrf(request: Request, context: web.AuthContext) -> None:
    web.require_csrf(request, None, context.session)


def _actor(context: web.AuthContext) -> str:
    return f"user:{context.user.user_id}"


def _raise_project_error(err: projects.ProjectError):
    raise HTTPException(
        err.status, {"code": err.code, "detail": err.message}
    ) from err


def _raise_people_error(err: people.PeopleError):
    raise HTTPException(
        err.status, {"code": err.code, "detail": err.message}
    ) from err


def _audit_participant_denied(
    db: Session, context: web.AuthContext, participant_id: str
) -> None:
    """Чужой/отсутствующий participant: 404 с записью отказа в аудит."""
    assert context.tenant is not None
    audit.record(
        db,
        actor=_actor(context),
        entity="people",
        entity_id=participant_id,
        action="access.denied",
        tenant_id=context.tenant.tenant_id,
        meta={"reason": "participant_not_found"},
    )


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


def _participant_exists_in_tenant(
    db: Session, tenant_id: str, participant_id: str
) -> bool:
    """Участник компании без ограничения статуса: для фильтров чтения."""
    return (
        db.scalar(
            select(models.Participant.participant_id).where(
                models.Participant.tenant_id == tenant_id,
                models.Participant.participant_id == participant_id,
            )
        )
        is not None
    )


def _ensure_members_in_tenant(
    db: Session, context: web.AuthContext, participant_ids
) -> None:
    """До домена отсечь чужих участников; ответ не раскрывает их существование."""
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    for participant_id in dict.fromkeys(participant_ids):
        if not _participant_in_tenant(db, tenant_id, participant_id):
            _audit_participant_denied(db, context, participant_id)
            raise HTTPException(
                404,
                {
                    "code": "participant_not_found",
                    "detail": "Участник не найден в компании",
                },
            )


def _audit_missing_members(
    db: Session, context: web.AuthContext, participant_ids
) -> None:
    """Backstop: домен не нашёл участника — аудит для реально чужих/отсутствующих."""
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    for participant_id in dict.fromkeys(participant_ids):
        if not _participant_in_tenant(db, tenant_id, participant_id):
            _audit_participant_denied(db, context, participant_id)


def _viewer_participant_id(
    db: Session, context: web.AuthContext
) -> str | None:
    if context.tenant is None:
        return None
    participant = people.participant_for_user(
        db, context.tenant.tenant_id, context.user.user_id
    )
    return participant.participant_id if participant is not None else None


def _developer_participant(
    db: Session, context: web.AuthContext
) -> models.Participant | None:
    assert context.tenant is not None
    return people.participant_for_user(
        db, context.tenant.tenant_id, context.user.user_id
    )


def developer_access(
    request: Request,
    context: web.AuthContext = Depends(web.require_api_auth),
    db: Session = Depends(get_db),
) -> web.AuthContext:
    """Только роль `developer`: cookie-сессия без company_roles-списка."""
    if (
        context.is_superadmin
        or context.tenant is None
        or context.role != "developer"
    ):
        audit.record(
            db,
            actor=_actor(context),
            entity="api_access",
            entity_id=request.url.path[:96],
            action="access.denied",
            tenant_id=(
                context.tenant.tenant_id
                if context.tenant is not None
                else None
            ),
            meta={"role": context.role, "allowed": ["developer"]},
        )
        raise HTTPException(
            403,
            {
                "code": "role_denied",
                "detail": "Роль не имеет доступа к разделу",
            },
        )
    return context


# ---------- договоры: хелперы ----------


def _raise_contract_error(err: contracts.ContractError):
    raise HTTPException(
        err.status, {"code": err.code, "detail": err.message}
    ) from err


def _raise_accounting_error(err: accounting.AccountingError):
    raise HTTPException(
        err.status, {"code": err.code, "detail": err.message}
    ) from err


def _accounting_month(
    db: Session, month: str | None, project: models.Project | None
) -> str:
    """Явный месяц или текущий: в поясе проекта, иначе UTC."""
    if month is not None:
        return service.parse_month(month)
    return accounting.default_month(
        db, project.project_id if project is not None else None
    )


def _check_participant_filter(
    db: Session, context: web.AuthContext, participant_id: str | None
) -> None:
    """Чужой участник в фильтре — 404 и access.denied, до запроса данных.

    Чтение не требует активного статуса: пауза/уход не мешают бухгалтеру
    отфильтровать исторические начисления и выплаты.
    """
    if participant_id is None:
        return
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    if not _participant_exists_in_tenant(db, tenant_id, participant_id):
        _audit_participant_denied(db, context, participant_id)
        raise HTTPException(
            404,
            {
                "code": "participant_not_found",
                "detail": "Участник не найден в компании",
            },
        )


def _payout_or_404(
    db: Session, context: web.AuthContext, payout_id: str
) -> models.Payout:
    """Выплата компании; чужой tenant — инцидент и 404."""
    assert context.tenant is not None
    payout = db.get(models.Payout, payout_id)
    if payout is None:
        raise HTTPException(
            404, {"code": "payout_not_found", "detail": "Выплата не найдена"}
        )
    if payout.tenant_id != context.tenant.tenant_id:
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="payouts",
            entity_id=payout_id,
            meta={
                "tenant": context.tenant.tenant_id,
                "payout_tenant": payout.tenant_id,
            },
            tenant_id=context.tenant.tenant_id,
            project_id=payout.project_id,
        )
        raise HTTPException(
            404, {"code": "payout_not_found", "detail": "Выплата не найдена"}
        )
    return payout


def _contract_or_404(
    db: Session, context: web.AuthContext, contract_id: str
) -> models.Contract:
    """Договор компании; чужой tenant — инцидент и 404."""
    assert context.tenant is not None
    contract = db.get(models.Contract, contract_id)
    if contract is None:
        raise HTTPException(
            404, {"code": "contract_not_found", "detail": "Договор не найден"}
        )
    if contract.tenant_id != context.tenant.tenant_id:
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="contracts",
            entity_id=contract_id,
            meta={
                "tenant": context.tenant.tenant_id,
                "contract_tenant": contract.tenant_id,
            },
            tenant_id=context.tenant.tenant_id,
            project_id=contract.project_id,
        )
        raise HTTPException(
            404, {"code": "contract_not_found", "detail": "Договор не найден"}
        )
    return contract


def _participant_contract_or_404(
    db: Session, context: web.AuthContext, contract_id: str
) -> models.Contract:
    """Договор владельца-разработчика; чужой — access.denied и 404."""
    assert context.tenant is not None
    contract = db.get(models.Contract, contract_id)
    participant = (
        db.get(models.Participant, contract.participant_id)
        if contract is not None
        else None
    )
    owned = (
        contract is not None
        and contract.tenant_id == context.tenant.tenant_id
        and participant is not None
        and participant.user_id == context.user.user_id
    )
    if not owned:
        audit.record(
            db,
            actor=_actor(context),
            entity="contracts",
            entity_id=contract_id,
            action="access.denied",
            tenant_id=context.tenant.tenant_id,
            meta={"reason": "contract_not_owned"},
        )
        raise HTTPException(
            404, {"code": "contract_not_found", "detail": "Договор не найден"}
        )
    return contract


def _file_response(
    db: Session, contract: models.Contract, variant: str
) -> FileResponse:
    """PDF договора строго из каталога документов; имя генерирует сервер."""
    if variant == "signed":
        path = contracts.signed_path(contract)
    else:
        path = contracts.draft_path(
            contract, contracts.draft_document(db, contract)
        )
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=f"{contract.kind}-{contract.contract_id}.pdf",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _reject_oversized_upload(file: UploadFile) -> None:
    """Отклонить заведомо большой upload до чтения тела в память."""
    size = getattr(file, "size", None)
    if size is not None and size > contracts.max_signed_bytes():
        _raise_contract_error(
            contracts.ContractError(
                "contract_file_too_large",
                "Файл превышает допустимый размер",
                413,
            )
        )


def _me_month(
    month: str | None, project: models.Project | None
) -> str:
    """Месяц YYYY-MM; None — текущий месяц проекта, иначе UTC."""
    if month is not None:
        if project is not None:
            return insights.resolve_month(month, project)
        return service.parse_month(month)
    if project is not None:
        return insights.resolve_month(None, project)
    return datetime.now(timezone.utc).isoformat()[:7]


def _include_money(context: web.AuthContext) -> bool:
    return context.role in MANAGER_ROLES


def _project_for_context(
    db: Session,
    context: web.AuthContext,
    project_id: str,
    *,
    allow_member: bool = False,
) -> models.Project:
    """Проект в tenant контекста; чужой tenant — инцидент, developer — 404."""
    assert context.tenant is not None
    project = db.get(models.Project, project_id)
    if project is None:
        raise HTTPException(
            404, {"code": "project_not_found", "detail": "Проект не найден"}
        )
    if project.tenant_id != context.tenant.tenant_id:
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="projects",
            entity_id=project_id,
            meta={"tenant": context.tenant.tenant_id},
            tenant_id=context.tenant.tenant_id,
        )
        raise HTTPException(
            404, {"code": "project_not_found", "detail": "Проект не найден"}
        )
    if allow_member and context.role == "developer":
        participant = people.participant_for_user(
            db, context.tenant.tenant_id, context.user.user_id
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
                tenant_id=context.tenant.tenant_id,
                project_id=project_id,
                meta={"reason": "not_project_member"},
            )
            raise HTTPException(
                404,
                {"code": "project_not_found", "detail": "Проект не найден"},
            )
    return project


# ---------- сериализация ответов ----------


def _serialize_member(row: projects.MemberRow, *, include_email: bool) -> dict:
    data = {
        "member_id": row.member.member_id,
        "participant_id": row.participant.participant_id,
        "display_name": row.participant.display_name,
        "user_id": row.participant.user_id,
        "role": row.member.role,
        "created_at": row.member.created_at,
    }
    if include_email:
        data["email"] = row.user.email if row.user is not None else None
    return data


def _member_payload(
    db: Session, project: models.Project, member_id: str, *, include_email: bool
) -> dict:
    for row in projects.list_project_members(db, project):
        if row.member.member_id == member_id:
            return _serialize_member(row, include_email=include_email)
    raise HTTPException(
        404, {"code": "member_not_found", "detail": "Участник проекта не найден"}
    )


def _serialize_person(
    participant: models.Participant,
    user: models.User | None = None,
    membership: models.TenantMembership | None = None,
    *,
    project_count: int = 0,
) -> dict:
    return {
        "participant_id": participant.participant_id,
        "display_name": participant.display_name,
        "user_id": participant.user_id,
        "email": user.email if user is not None else None,
        "status": participant.status,
        "role": membership.role if membership is not None else None,
        "project_count": project_count,
    }


def _serialize_invitation(invitation: models.Invitation) -> dict:
    return {
        "invitation_id": invitation.invitation_id,
        "email": invitation.email,
        "role": invitation.role,
        "status": invitation.status,
        "expires_at": invitation.expires_at,
        "created_at": invitation.created_at,
        "invited_by": invitation.invited_by,
    }


# ---------- проекты ----------


@router.get("/projects", tags=["projects"])
def list_projects_api(
    request: Request,
    include_archived: bool = False,
    q: str | None = None,
    mine: bool = False,
    context: web.AuthContext = Depends(
        company_roles("company_admin", "director", "developer")
    ),
    db: Session = Depends(get_db),
):
    """Проекты компании; разработчик принудительно видит только свои."""
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    participant_id: str | None = None
    if context.role == "developer":
        participant = people.participant_for_user(
            db, tenant_id, context.user.user_id
        )
        if participant is None:
            return {"projects": []}
        participant_id = participant.participant_id
    elif mine:
        participant = people.participant_for_user(
            db, tenant_id, context.user.user_id
        )
        if participant is None:
            return {"projects": []}
        participant_id = participant.participant_id

    rows = projects.list_projects(
        db,
        tenant_id,
        include_archived=include_archived,
        q=q,
        participant_id=participant_id,
    )
    include_money = _include_money(context)
    viewer = _viewer_participant_id(db, context)
    return {
        "projects": [
            projects.serialize_project(
                db,
                project,
                include_money=include_money,
                viewer_participant_id=viewer,
            )
            for project in rows
        ]
    }


@router.post("/projects", tags=["projects"], status_code=201)
def create_project_api(
    payload: ProjectCreateIn,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Создать проект: политика, ставка, оценка и директор в одной транзакции."""
    _csrf(request, context)
    assert context.tenant is not None
    _ensure_members_in_tenant(db, context, payload.member_participant_ids)
    try:
        project = projects.create_project(
            db,
            tenant=context.tenant,
            actor_user=context.user,
            **payload.model_dump(),
        )
    except projects.ProjectError as err:
        if err.code == "participant_not_found":
            _audit_missing_members(db, context, payload.member_participant_ids)
        _raise_project_error(err)
    return {
        "project": projects.serialize_project(
            db,
            project,
            include_money=True,
            viewer_participant_id=_viewer_participant_id(db, context),
        )
    }


@router.get("/projects/{project_id}", tags=["projects"])
def get_project_api(
    project_id: str,
    request: Request,
    context: web.AuthContext = Depends(
        company_roles("company_admin", "director", "developer")
    ),
    db: Session = Depends(get_db),
):
    """Карточка проекта; разработчику — свой проект без ставок и чужих сумм.

    Свои суммы и доля доступны отдельно через `/v1/me/*` и страницы
    «Мой вклад»/«Мои дни».
    """
    project = _project_for_context(db, context, project_id, allow_member=True)
    return {
        "project": projects.serialize_project(
            db,
            project,
            include_money=_include_money(context),
            viewer_participant_id=_viewer_participant_id(db, context),
        )
    }


@router.patch("/projects/{project_id}", tags=["projects"])
def update_project_api(
    project_id: str,
    payload: ProjectUpdateIn,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Изменить карточку проекта (только manager-роли)."""
    _csrf(request, context)
    project = _project_for_context(db, context, project_id)
    try:
        project = projects.update_project(
            db,
            project,
            actor=_actor(context),
            **payload.model_dump(exclude_unset=True),
        )
    except projects.ProjectError as err:
        _raise_project_error(err)
    return {
        "project": projects.serialize_project(
            db,
            project,
            include_money=True,
            viewer_participant_id=_viewer_participant_id(db, context),
        )
    }


@router.post("/projects/{project_id}/archive", tags=["projects"])
def archive_project_api(
    project_id: str,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Архивировать проект; повторный вызов идемпотентен."""
    _csrf(request, context)
    project = _project_for_context(db, context, project_id)
    try:
        project = projects.archive_project(db, project, actor=_actor(context))
    except projects.ProjectError as err:
        _raise_project_error(err)
    return {
        "project": projects.serialize_project(
            db,
            project,
            include_money=True,
            viewer_participant_id=_viewer_participant_id(db, context),
        )
    }


# ---------- команда проекта ----------


@router.get("/projects/{project_id}/members", tags=["projects"])
def list_project_members_api(
    project_id: str,
    request: Request,
    context: web.AuthContext = Depends(
        company_roles("company_admin", "director", "developer")
    ),
    db: Session = Depends(get_db),
):
    """Команда проекта; разработчику не отдаются почты участников."""
    project = _project_for_context(db, context, project_id, allow_member=True)
    include_email = _include_money(context)
    rows = projects.list_project_members(db, project)
    return {
        "members": [
            _serialize_member(row, include_email=include_email) for row in rows
        ]
    }


@router.post("/projects/{project_id}/members", tags=["projects"], status_code=201)
def add_project_member_api(
    project_id: str,
    payload: ProjectMemberIn,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Добавить участника в команду проекта (только manager-роли)."""
    _csrf(request, context)
    project = _project_for_context(db, context, project_id)
    try:
        member = projects.add_project_member(
            db,
            project,
            participant_id=payload.participant_id,
            role=payload.role,
            actor=_actor(context),
        )
    except projects.ProjectError as err:
        if err.code == "participant_not_found":
            _audit_participant_denied(db, context, payload.participant_id)
        _raise_project_error(err)
    return {
        "member": _member_payload(
            db, project, member.member_id, include_email=True
        )
    }


@router.patch(
    "/projects/{project_id}/members/{member_ref}", tags=["projects"]
)
def update_project_member_api(
    project_id: str,
    member_ref: str,
    payload: ProjectMemberUpdateIn,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Изменить роль участника; `member_ref` — participant_id или user_id."""
    _csrf(request, context)
    project = _project_for_context(db, context, project_id)
    try:
        member = projects.resolve_member_ref(db, project, member_ref)
        member = projects.update_project_member(
            db,
            project,
            participant_id=member.participant_id,
            role=payload.role,
            actor=_actor(context),
        )
    except projects.ProjectError as err:
        _raise_project_error(err)
    return {
        "member": _member_payload(
            db, project, member.member_id, include_email=True
        )
    }


@router.delete(
    "/projects/{project_id}/members/{member_ref}", tags=["projects"]
)
def remove_project_member_api(
    project_id: str,
    member_ref: str,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Удалить участника; последний директор проекта удалить нельзя (409)."""
    _csrf(request, context)
    project = _project_for_context(db, context, project_id)
    try:
        member = projects.resolve_member_ref(db, project, member_ref)
        projects.remove_project_member(
            db,
            project,
            participant_id=member.participant_id,
            actor=_actor(context),
        )
    except projects.ProjectError as err:
        _raise_project_error(err)
    return {"ok": True}


# ---------- люди и приглашения ----------


@router.get("/people", tags=["people"])
def list_people_api(
    request: Request,
    q: str | None = None,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Список людей компании и ожидающих приглашений."""
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    rows = people.list_people(db, tenant_id, q=q)
    invitations = people.list_pending_invitations(db, tenant_id)
    return {
        "people": [
            _serialize_person(
                row.participant,
                row.user,
                row.membership,
                project_count=row.project_count,
            )
            for row in rows
        ],
        "invitations": [
            _serialize_invitation(invitation) for invitation in invitations
        ],
    }


@router.post("/people", tags=["people"], status_code=201)
def create_person_api(
    payload: PersonIn,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Создать карточку человека без учётной записи."""
    _csrf(request, context)
    assert context.tenant is not None
    try:
        person = people.create_person(
            db,
            tenant_id=context.tenant.tenant_id,
            display_name=payload.display_name,
            actor=_actor(context),
        )
    except people.PeopleError as err:
        _raise_people_error(err)
    return {"person": _serialize_person(person)}


def _deliver_invitation_email(engine, notification_id: str) -> None:
    """Фоновая доставка приглашения. Сырой токен не остается в БД."""
    with Session(engine) as sess:
        notification = sess.get(models.Notification, notification_id)
        if notification is None:
            return
        delivered = notify.deliver(sess, notification, channels=("email",))
        notification.text = None
        notification.payload_json = {"delivered": delivered}
        if not delivered:
            notification.status = "failed"
            notification.last_error = "email: SMTP не настроен или недоступен"
        sess.commit()


@router.post("/people/invite", tags=["people"], status_code=201)
def invite_person_api(
    payload: InviteIn,
    request: Request,
    background_tasks: BackgroundTasks,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Пригласить человека: ссылка отдается один раз, почта — в фоне."""
    _csrf(request, context)
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    try:
        invitation, raw_token = people.invite_person(
            db,
            tenant_id=tenant_id,
            email=payload.email,
            role=payload.role,
            name=payload.name or "",
            invited_by=_actor(context),
            actor_role=context.role or "",
        )
    except people.PeopleError as err:
        _raise_people_error(err)

    link = people.invitation_link(raw_token)
    notification_id = notify.queue(
        db,
        kind="auth_invitation",
        recipient=invitation.email,
        payload={
            "invitation_id": invitation.invitation_id,
            "tenant_id": tenant_id,
        },
        text=(
            "Партнер: приглашение в компанию\n"
            f"Ссылка действует {settings.invitation_ttl_days} дн.: {link}"
        ),
        tenant_id=tenant_id,
    )
    background_tasks.add_task(
        _deliver_invitation_email, db.get_bind(), notification_id
    )
    return {
        "invitation": _serialize_invitation(invitation),
        "invitation_url": link,
        "email_queued": bool(settings.smtp_host),
    }


# ---------- /v1/me: личный кабинет разработчика ----------


def _empty_contribution_totals() -> dict:
    return {
        "projects_count": 0,
        "days": 0,
        "paid_hours": "0",
        "amount_cents": 0,
        "amount_rub": "0",
        "adjustments_delta_cents": 0,
        "effective_amount_cents": 0,
        "effective_amount_rub": "0",
        "share": "0",
        "share_pct": "0.0000",
        "pending_share": "0",
        "pending_pct": "0.0000",
        "cap_unmet": "0",
    }


@router.get("/me/projects", tags=["me"])
def me_projects_api(
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    context: web.AuthContext = Depends(company_roles("developer")),
    db: Session = Depends(get_db),
):
    """Свои проекты разработчика с месячными метриками и текущей долей."""
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    participant = _developer_participant(db, context)
    rows = (
        projects.list_projects(
            db, tenant_id, participant_id=participant.participant_id
        )
        if participant is not None
        else []
    )
    month = _me_month(month, rows[0] if rows else None)
    if participant is None:
        return {"month": month, "participant_id": None, "projects": []}

    pid = participant.participant_id
    contributions = insights.participant_contributions(
        db, tenant_id, pid, month
    )
    own_by_project = {
        row["project_id"]: row for row in contributions["projects"]
    }
    payloads: list[dict] = []
    for project in rows:
        payload = projects.serialize_project(
            db,
            project,
            include_money=False,
            viewer_participant_id=pid,
        )
        own = own_by_project.get(project.project_id)
        payload["month_hours"] = own["paid_hours"] if own else "0"
        payload["month_amount_cents"] = own["amount_cents"] if own else 0
        payload["month_share"] = own["share"] if own else "0"
        payload["current_share_pct"] = own["current_pct"] if own else "0.0000"
        payload["current_rub"] = own["current_rub"] if own else "0.00"
        payloads.append(payload)
    return {"month": month, "participant_id": pid, "projects": payloads}


@router.get("/me/contributions", tags=["me"])
def me_contributions_api(
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    context: web.AuthContext = Depends(company_roles("developer")),
    db: Session = Depends(get_db),
):
    """Вклад разработчика за месяц: только свои проекты и суммы."""
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    participant = _developer_participant(db, context)
    rows = (
        projects.list_projects(
            db, tenant_id, participant_id=participant.participant_id
        )
        if participant is not None
        else []
    )
    month = _me_month(month, rows[0] if rows else None)
    if participant is None:
        return {
            "month": month,
            "participant_id": None,
            "totals": _empty_contribution_totals(),
            "projects": [],
        }
    return insights.participant_contributions(
        db, tenant_id, participant.participant_id, month
    )


@router.get("/me/days", tags=["me"])
def me_days_api(
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
    project_id: str | None = None,
    context: web.AuthContext = Depends(company_roles("developer")),
    db: Session = Depends(get_db),
):
    """Свои дни разработчика за месяц; чужой проект — 404 без раскрытия."""
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    participant = _developer_participant(db, context)
    project = (
        _project_for_context(db, context, project_id, allow_member=True)
        if project_id is not None
        else None
    )
    rows = (
        projects.list_projects(
            db, tenant_id, participant_id=participant.participant_id
        )
        if participant is not None
        else []
    )
    month = _me_month(month, project or (rows[0] if rows else None))
    if participant is None:
        return {
            "month": month,
            "participant_id": None,
            "project_id": project_id,
            "days": [],
        }
    return insights.participant_days(
        db,
        tenant_id,
        participant.participant_id,
        month,
        project_id=project_id,
    )

# ---------- бухгалтерия: начисления и выплаты ----------


@router.get("/accounting/summary", tags=["accounting"])
def accounting_summary_api(
    month: str | None = Query(default=None, pattern=MONTH_PATTERN),
    project_id: str | None = None,
    context: web.AuthContext = Depends(company_roles(*ACCOUNTING_ROLES)),
    db: Session = Depends(get_db),
):
    """Сводные начисления месяца; чужой проект — 404 и инцидент."""
    assert context.tenant is not None
    project = (
        _project_for_context(db, context, project_id)
        if project_id is not None
        else None
    )
    try:
        month = _accounting_month(db, month, project)
        result = accounting.month_accruals(
            db,
            tenant_id=context.tenant.tenant_id,
            month=month,
            project_id=project_id,
        )
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    return {"month": month, "project_id": project_id, "totals": result["totals"]}


@router.get("/accounting/accruals", tags=["accounting"])
def accounting_accruals_api(
    month: str | None = Query(default=None, pattern=MONTH_PATTERN),
    project_id: str | None = None,
    participant_id: str | None = None,
    context: web.AuthContext = Depends(company_roles(*ACCOUNTING_ROLES)),
    db: Session = Depends(get_db),
):
    """Строки и итоги начислений месяца с фильтрами проекта/участника."""
    assert context.tenant is not None
    project = (
        _project_for_context(db, context, project_id)
        if project_id is not None
        else None
    )
    _check_participant_filter(db, context, participant_id)
    try:
        month = _accounting_month(db, month, project)
        result = accounting.month_accruals(
            db,
            tenant_id=context.tenant.tenant_id,
            month=month,
            project_id=project_id,
            participant_id=participant_id,
        )
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    return {
        "month": month,
        "project_id": project_id,
        "participant_id": participant_id,
        "rows": result["rows"],
        "totals": result["totals"],
    }


@router.get("/accounting/export", tags=["accounting"])
def accounting_export_api(
    format: str = Query(default="csv", pattern=r"^(csv|xlsx)$"),
    month: str | None = Query(default=None, pattern=MONTH_PATTERN),
    project_id: str | None = None,
    context: web.AuthContext = Depends(company_roles(*ACCOUNTING_ROLES)),
    db: Session = Depends(get_db),
):
    """Выгрузка начислений CSV/XLSX; GET не мутирует, поэтому без CSRF."""
    assert context.tenant is not None
    project = (
        _project_for_context(db, context, project_id)
        if project_id is not None
        else None
    )
    try:
        month = _accounting_month(db, month, project)
        result = accounting.month_accruals(
            db,
            tenant_id=context.tenant.tenant_id,
            month=month,
            project_id=project_id,
        )
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    table = accounting.export_table(result)
    if format == "xlsx":
        content = accounting.xlsx_bytes(table)
        media_type = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    else:
        content = accounting.csv_bytes(table)
        media_type = "text/csv"
    audit.record(
        db,
        actor=_actor(context),
        entity="accounting",
        entity_id=f"{month}:{format}",
        action="accounting.export",
        meta={"month": month, "format": format, "project_id": project_id},
        tenant_id=context.tenant.tenant_id,
        project_id=project_id,
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="accounting-{month}.{format}"'
            ),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/payouts", tags=["payouts"])
def list_payouts_api(
    month: str | None = Query(default=None, pattern=MONTH_PATTERN),
    project_id: str | None = None,
    participant_id: str | None = None,
    status: str | None = Query(default=None, pattern=PAYOUT_STATUS_PATTERN),
    context: web.AuthContext = Depends(company_roles(*ACCOUNTING_ROLES)),
    db: Session = Depends(get_db),
):
    """Реестр выплат компании с фильтрами месяца, проекта и участника."""
    assert context.tenant is not None
    project = (
        _project_for_context(db, context, project_id)
        if project_id is not None
        else None
    )
    _check_participant_filter(db, context, participant_id)
    try:
        month = _accounting_month(db, month, project)
        rows = accounting.list_payouts(
            db,
            tenant_id=context.tenant.tenant_id,
            month=month,
            project_id=project_id,
            participant_id=participant_id,
            status=status,
        )
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    return {"payouts": [accounting.serialize_payout(db, row) for row in rows]}


@router.post("/payouts", tags=["payouts"], status_code=201)
def create_payout_api(
    payload: PayoutCreateIn,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*ACCOUNTING_ROLES)),
    db: Session = Depends(get_db),
):
    """Создать запланированную выплату в пределах доступного начисления."""
    _csrf(request, context)
    assert context.tenant is not None
    _project_for_context(db, context, payload.project_id)
    _ensure_members_in_tenant(db, context, [payload.participant_id])
    try:
        payout = accounting.create_payout(
            db,
            tenant_id=context.tenant.tenant_id,
            project_id=payload.project_id,
            participant_id=payload.participant_id,
            month=payload.month,
            amount_cents=payload.amount_cents,
            note=payload.note,
            actor=_actor(context),
        )
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="payouts",
        entity_id=payout.payout_id,
        action="payout.create",
        new_value={
            "status": payout.status,
            "amount_cents": payout.amount_cents,
            "month": payout.month,
        },
        tenant_id=payout.tenant_id,
        project_id=payout.project_id,
    )
    return {"payout": accounting.serialize_payout(db, payout)}


@router.post("/payouts/{payout_id}/approve", tags=["payouts"])
def approve_payout_api(
    payout_id: str,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Утвердить плановую выплату (только company_admin/director)."""
    _csrf(request, context)
    payout = _payout_or_404(db, context, payout_id)
    previous = payout.status
    try:
        payout = accounting.approve_payout(
            db, payout, actor=_actor(context)
        )
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="payouts",
        entity_id=payout.payout_id,
        action="payout.approve",
        old_value={"status": previous},
        new_value={"status": payout.status},
        tenant_id=payout.tenant_id,
        project_id=payout.project_id,
    )
    return {"payout": accounting.serialize_payout(db, payout)}


@router.post("/payouts/{payout_id}/paid", tags=["payouts"])
def pay_payout_api(
    payout_id: str,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*MANAGER_ROLES)),
    db: Session = Depends(get_db),
):
    """Отметить утверждённую выплату выплаченной (только manager-роли)."""
    _csrf(request, context)
    payout = _payout_or_404(db, context, payout_id)
    previous = payout.status
    try:
        payout = accounting.mark_paid(db, payout, actor=_actor(context))
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="payouts",
        entity_id=payout.payout_id,
        action="payout.paid",
        old_value={"status": previous},
        new_value={"status": payout.status},
        tenant_id=payout.tenant_id,
        project_id=payout.project_id,
    )
    return {"payout": accounting.serialize_payout(db, payout)}


@router.post("/payouts/{payout_id}/cancel", tags=["payouts"])
def cancel_payout_api(
    payout_id: str,
    payload: PayoutCancelIn,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*ACCOUNTING_ROLES)),
    db: Session = Depends(get_db),
):
    """Отменить выплату; бухгалтер может отменять только плановую."""
    _csrf(request, context)
    payout = _payout_or_404(db, context, payout_id)
    if context.role == "accountant" and payout.status != "planned":
        assert context.tenant is not None
        audit.record(
            db,
            actor=_actor(context),
            entity="payouts",
            entity_id=payout.payout_id,
            action="access.denied",
            tenant_id=context.tenant.tenant_id,
            project_id=payout.project_id,
            meta={
                "role": context.role,
                "reason": "accountant_cancel_non_planned",
                "status": payout.status,
            },
        )
        raise HTTPException(
            403,
            {
                "code": "role_denied",
                "detail": "Бухгалтер может отменить только плановую выплату",
            },
        )
    previous = payout.status
    allowed_from = ("planned",) if context.role == "accountant" else None
    try:
        payout = accounting.cancel_payout(
            db,
            payout,
            reason=payload.reason,
            actor=_actor(context),
            allowed_from=allowed_from,
        )
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="payouts",
        entity_id=payout.payout_id,
        action="payout.cancel",
        old_value={"status": previous},
        new_value={"status": payout.status},
        tenant_id=payout.tenant_id,
        project_id=payout.project_id,
    )
    return {"payout": accounting.serialize_payout(db, payout)}


@router.get("/me/payments", tags=["me"])
def me_payments_api(
    month: str | None = Query(default=None, pattern=MONTH_PATTERN),
    context: web.AuthContext = Depends(developer_access),
    db: Session = Depends(get_db),
):
    """Свои начисления и выплаты разработчика; без карточки — пусто."""
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    participant = _developer_participant(db, context)
    try:
        month = _accounting_month(db, month, None)
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    if participant is None:
        return {
            "month": month,
            "participant_id": None,
            "rows": [],
            "totals": accounting._accrual_totals([]),
            "payouts": [],
        }
    participant_id = participant.participant_id
    try:
        result = accounting.month_accruals(
            db,
            tenant_id=tenant_id,
            month=month,
            participant_id=participant_id,
        )
        payouts = accounting.list_payouts(
            db,
            tenant_id=tenant_id,
            month=month,
            participant_id=participant_id,
        )
    except accounting.AccountingError as err:
        _raise_accounting_error(err)
    return {
        "month": month,
        "participant_id": participant_id,
        "rows": result["rows"],
        "totals": result["totals"],
        "payouts": [
            accounting.serialize_payout_public(db, row) for row in payouts
        ],
    }


# ---------- договоры: API менеджеров и юриста ----------


@router.get("/contracts", tags=["contracts"])
def list_contracts_api(
    project_id: str | None = None,
    participant_id: str | None = None,
    status: str | None = Query(
        default=None, pattern=CONTRACT_STATUS_PATTERN
    ),
    context: web.AuthContext = Depends(company_roles(*CONTRACT_ROLES)),
    db: Session = Depends(get_db),
):
    """Реестр договоров компании с фильтрами по проекту, участнику и статусу."""
    assert context.tenant is not None
    if project_id is not None:
        _project_for_context(db, context, project_id)
    rows = contracts.list_contracts(
        db,
        tenant_id=context.tenant.tenant_id,
        project_id=project_id,
        participant_id=participant_id,
        status=status,
    )
    return {"contracts": [contracts.serialize(db, row) for row in rows]}


@router.post("/contracts", tags=["contracts"], status_code=201)
def create_contract_api(
    payload: ContractCreateIn,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*CONTRACT_ROLES)),
    db: Session = Depends(get_db),
):
    """Создать черновик договора и связанный PDF."""
    _csrf(request, context)
    assert context.tenant is not None
    project = _project_for_context(db, context, payload.project_id)
    _ensure_members_in_tenant(db, context, [payload.participant_id])
    try:
        contract = contracts.create_contract(
            db,
            project,
            participant_id=payload.participant_id,
            kind=payload.kind,
            data=payload.data,
            actor=_actor(context),
        )
    except contracts.ContractError as err:
        _raise_contract_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="contracts",
        entity_id=contract.contract_id,
        action="contract.create",
        new_value={"status": "draft", "kind": contract.kind},
        tenant_id=contract.tenant_id,
        project_id=contract.project_id,
    )
    return contracts.serialize(db, contract)


@router.post("/contracts/{contract_id}/send", tags=["contracts"])
def send_contract_api(
    contract_id: str,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*CONTRACT_ROLES)),
    db: Session = Depends(get_db),
):
    """Отправить договор участнику; повторная отправка — resent."""
    _csrf(request, context)
    contract = _contract_or_404(db, context, contract_id)
    previous = contract.status
    try:
        contract = contracts.send_contract(
            db, contract, actor=_actor(context)
        )
    except contracts.ContractError as err:
        _raise_contract_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="contracts",
        entity_id=contract.contract_id,
        action=(
            "contract.resent" if previous == "sent" else "contract.send"
        ),
        old_value={"status": previous},
        new_value={"status": contract.status, "kind": contract.kind},
        tenant_id=contract.tenant_id,
        project_id=contract.project_id,
    )
    return contracts.serialize(db, contract)


@router.post("/contracts/{contract_id}/remind", tags=["contracts"])
def remind_contract_api(
    contract_id: str,
    request: Request,
    context: web.AuthContext = Depends(company_roles(*CONTRACT_ROLES)),
    db: Session = Depends(get_db),
):
    """Напомнить участнику о подписании (sent/viewed)."""
    _csrf(request, context)
    contract = _contract_or_404(db, context, contract_id)
    try:
        contract = contracts.remind_contract(
            db, contract, actor=_actor(context)
        )
    except contracts.ContractError as err:
        _raise_contract_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="contracts",
        entity_id=contract.contract_id,
        action="contract.remind",
        new_value={"status": contract.status},
        tenant_id=contract.tenant_id,
        project_id=contract.project_id,
    )
    return contracts.serialize(db, contract)


@router.post("/contracts/{contract_id}/signed", tags=["contracts"])
async def upload_signed_api(
    contract_id: str,
    request: Request,
    file: UploadFile = File(...),
    context: web.AuthContext = Depends(company_roles(*CONTRACT_ROLES)),
    db: Session = Depends(get_db),
):
    """Загрузить подписанный PDF от имени менеджера/юриста."""
    _csrf(request, context)
    contract = _contract_or_404(db, context, contract_id)
    _reject_oversized_upload(file)
    content = await file.read()
    try:
        contract = contracts.upload_signed(
            db,
            contract,
            content=content,
            filename=file.filename or "",
            actor=_actor(context),
        )
    except contracts.ContractError as err:
        _raise_contract_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="contracts",
        entity_id=contract.contract_id,
        action="contract.signed",
        new_value={"status": "signed"},
        tenant_id=contract.tenant_id,
        project_id=contract.project_id,
    )
    return contracts.serialize(db, contract)


@router.get("/contracts/{contract_id}/file", tags=["contracts"])
def download_contract_file_api(
    contract_id: str,
    variant: str = Query(default="draft", pattern=CONTRACT_VARIANT_PATTERN),
    context: web.AuthContext = Depends(company_roles(*CONTRACT_ROLES)),
    db: Session = Depends(get_db),
):
    """PDF черновика или подписанного договора; файлы только из docs dir.

    Перед выдачей применяется ленивое истечение просроченных договоров,
    чтобы файл не отдавался из устаревшего статуса.
    """
    contract = _contract_or_404(db, context, contract_id)
    contracts.expire_due(db, [contract])
    try:
        return _file_response(db, contract, variant)
    except contracts.ContractError as err:
        _raise_contract_error(err)


# ---------- договоры: кабинет разработчика ----------


@router.get("/me/documents", tags=["contracts"])
def me_documents_api(
    context: web.AuthContext = Depends(developer_access),
    db: Session = Depends(get_db),
):
    """Свои договоры разработчика; без карточки участника — пусто."""
    assert context.tenant is not None
    participant = _developer_participant(db, context)
    if participant is None:
        return {"documents": []}
    rows = contracts.list_contracts(
        db,
        tenant_id=context.tenant.tenant_id,
        participant_id=participant.participant_id,
    )
    return {"documents": [contracts.serialize(db, row) for row in rows]}


@router.get("/me/documents/{contract_id}/file", tags=["contracts"])
def me_document_file_api(
    contract_id: str,
    variant: str = Query(default="draft", pattern=CONTRACT_VARIANT_PATTERN),
    context: web.AuthContext = Depends(developer_access),
    db: Session = Depends(get_db),
):
    """PDF своего договора; скачивание черновика sent → viewed.

    Сначала применяется ленивое истечение (`expire_due`), затем, если договор
    всё ещё `sent`, выдача черновика переводит его в `viewed`.
    Отметка `viewed` — намеренный низкорисковый побочный эффект чтения: она
    не меняет условия договора и не двигает статус дальше `sent → viewed`.
    CSRF для этого GET намеренно не требуется.
    """
    contract = _participant_contract_or_404(db, context, contract_id)
    contracts.expire_due(db, [contract])
    try:
        response = _file_response(db, contract, variant)
    except contracts.ContractError as err:
        _raise_contract_error(err)
    if variant == "draft" and contract.status == "sent":
        try:
            contract = contracts.mark_viewed(
                db, contract, actor=_actor(context)
            )
        except contracts.ContractError as err:
            _raise_contract_error(err)
        audit.record(
            db,
            actor=_actor(context),
            entity="contracts",
            entity_id=contract.contract_id,
            action="contract.viewed",
            new_value={"status": contract.status},
            tenant_id=contract.tenant_id,
            project_id=contract.project_id,
        )
    return response


@router.post("/me/documents/{contract_id}/signed", tags=["contracts"])
async def me_upload_signed_api(
    contract_id: str,
    request: Request,
    file: UploadFile = File(...),
    context: web.AuthContext = Depends(developer_access),
    db: Session = Depends(get_db),
):
    """Загрузить подписанный PDF своего договора."""
    _csrf(request, context)
    contract = _participant_contract_or_404(db, context, contract_id)
    _reject_oversized_upload(file)
    content = await file.read()
    try:
        contract = contracts.upload_signed(
            db,
            contract,
            content=content,
            filename=file.filename or "",
            actor=_actor(context),
        )
    except contracts.ContractError as err:
        _raise_contract_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="contracts",
        entity_id=contract.contract_id,
        action="contract.signed",
        new_value={"status": "signed"},
        tenant_id=contract.tenant_id,
        project_id=contract.project_id,
    )
    return contracts.serialize(db, contract)


@router.post("/me/documents/{contract_id}/decline", tags=["contracts"])
def me_decline_document_api(
    contract_id: str,
    payload: ContractDeclineIn,
    request: Request,
    context: web.AuthContext = Depends(developer_access),
    db: Session = Depends(get_db),
):
    """Отклонить свой договор с причиной."""
    _csrf(request, context)
    contract = _participant_contract_or_404(db, context, contract_id)
    try:
        contract = contracts.decline_contract(
            db, contract, reason=payload.reason, actor=_actor(context)
        )
    except contracts.ContractError as err:
        _raise_contract_error(err)
    audit.record(
        db,
        actor=_actor(context),
        entity="contracts",
        entity_id=contract.contract_id,
        action="contract.declined",
        new_value={"status": "declined"},
        tenant_id=contract.tenant_id,
        project_id=contract.project_id,
    )
    return contracts.serialize(db, contract)
