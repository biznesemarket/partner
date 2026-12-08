"""Страницы кабинета `/app`: обзор, разделы-заглушки и переключатель компании.

Все проверки ролей — серверные (`auth.allowed_sections`). UI лишь скрывает
пункты; запрос чужого раздела возвращает 403.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import (
    ROUND_HALF_UP,
    Decimal,
    DecimalException,
    InvalidOperation,
)
from urllib.parse import urlencode

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import (
    accounting,
    audit,
    auth,
    cabinet_api,
    contracts,
    disputes,
    insights,
    legal,
    models,
    notify,
    people,
    platform_admin,
    projects,
    service,
    web,
)
from .config import settings
from .db import get_db

router = APIRouter()

MANAGER_ROLES = ("company_admin", "director")
ACCOUNTING_ROLES = ("company_admin", "director", "accountant")
PEOPLE_ROLES = ("company_admin", "director")
CONTRACT_ROLES = ("company_admin", "director", "lawyer")
PROJECT_PAGE_ROLES = ("company_admin", "director", "developer", "lawyer")
PROJECT_MEMBER_ROLES = ("company_admin", "director", "developer")
PROJECT_TABS = ("overview", "team", "time", "money", "contracts", "settings")
CONTRACT_EVENT_LABELS = {
    "created": "Создан",
    "sent": "Отправлен",
    "resent": "Отправлен повторно",
    "reminded": "Напоминание",
    "viewed": "Просмотрен",
    "signed": "Подписан",
    "declined": "Отклонён",
    "expired": "Истёк",
}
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


def _month_value(
    month: str | None, project: models.Project | None
) -> str:
    """YYYY-MM; None — текущий месяц проекта, без проекта — текущий UTC."""
    try:
        if project is not None:
            return insights.resolve_month(month, project)
        if month is None:
            return datetime.now(timezone.utc).isoformat()[:7]
        return service.parse_month(month)
    except service.DomainError as err:
        raise HTTPException(
            400, {"code": "bad_month", "detail": err.message}
        ) from err


def _month_options(month: str) -> list[str]:
    """Выбранный месяц и 5 предыдущих для селектора."""
    year, number = (int(part) for part in month.split("-"))
    options: list[str] = []
    for _ in range(6):
        options.append(f"{year:04d}-{number:02d}")
        number -= 1
        if number == 0:
            number = 12
            year -= 1
    return options


def _zero_equity() -> dict:
    return {
        "current_pct": "0.0000",
        "current_rub": "0.00",
        "pending_pct": "0.0000",
        "cap_unmet_pct": "0.0000",
    }


def _zero_contribution_totals() -> dict:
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


def _rub_cents_text(cents: int) -> str:
    rubles = int(round(Decimal(cents) / 100))
    return f"{rubles:,}".replace(",", " ") + " ₽"


def _pct_text(value: str) -> str:
    try:
        return f"{Decimal(str(value)).quantize(Decimal('0.0001'))}".replace(
            ".", ","
        ) + " %"
    except (InvalidOperation, TypeError, ValueError):
        return "—"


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


def _contract_for_page(
    db: Session,
    context: web.AuthContext,
    contract_id: str,
    *,
    owner_only: bool = False,
) -> models.Contract:
    """Договор компании или договор владельца-разработчика; иначе 404/403."""
    tenant = _tenant(context)
    contract = db.get(models.Contract, contract_id)
    if contract is None:
        raise HTTPException(
            404, {"code": "contract_not_found", "detail": "Договор не найден"}
        )
    if contract.tenant_id != tenant.tenant_id:
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="contracts",
            entity_id=contract_id,
            meta={
                "tenant": tenant.tenant_id,
                "contract_tenant": contract.tenant_id,
            },
            tenant_id=tenant.tenant_id,
            project_id=contract.project_id,
        )
        raise HTTPException(
            404, {"code": "contract_not_found", "detail": "Договор не найден"}
        )
    participant = db.get(models.Participant, contract.participant_id)
    owned = (
        participant is not None
        and participant.user_id == context.user.user_id
    )
    if owner_only:
        if not owned:
            audit.record(
                db,
                actor=_actor(context),
                entity="contracts",
                entity_id=contract_id,
                action="access.denied",
                tenant_id=tenant.tenant_id,
                project_id=contract.project_id,
                meta={"reason": "contract_not_owned"},
            )
            raise HTTPException(
                404,
                {"code": "contract_not_found", "detail": "Договор не найден"},
            )
        return contract
    if context.role in CONTRACT_ROLES:
        return contract
    if context.role == "developer" and owned:
        return contract
    audit.record(
        db,
        actor=_actor(context),
        entity="contracts",
        entity_id=contract_id,
        action="access.denied",
        tenant_id=tenant.tenant_id,
        project_id=contract.project_id,
        meta={"reason": "contract_access_denied", "role": context.role},
    )
    raise HTTPException(
        404, {"code": "contract_not_found", "detail": "Договор не найден"}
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
    month: str | None = None,
    created: int = 0,
    saved: int = 0,
    resolved: int = 0,
    error: str | None = None,
    snapshot: str | None = None,
    contract_status: str | None = None,
    contract_participant: str | None = None,
) -> dict:
    tenant = _tenant(context)
    money_visible = context.role in MANAGER_ROLES
    contracts_visible = context.role in CONTRACT_ROLES
    contracts_only = context.role == "lawyer"
    month_value = _month_value(month, project)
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
    member_rates: dict[str, dict] = {}
    rate_today = ""
    if money_visible:
        rate_today = projects._local_today(project.timezone)
        for row in members:
            cents, version = service.project_rate_for(
                db,
                project.project_id,
                row.participant.participant_id,
                rate_today,
            )
            member_rates[row.participant.participant_id] = {
                "cents": cents,
                "version": version,
            }
    if contracts_only:
        # Юрист не должен видеть метрики проекта даже в контексте шаблона.
        summary = None
        own_equity = None
        time_data = None
        equity_data = None
        snapshots_data: list[dict] = []
        equity_names: dict[str, str] = {}
    else:
        participant_id = _viewer_participant_id(db, context)
        # developer видит только свои дни: participant_id фильтрует выборку.
        summary = insights.project_month(
            db,
            project,
            month_value,
            participant_id=(
                None if money_visible else (participant_id or "")
            ),
        )
        if money_visible:
            own_equity = None
        elif participant_id is None:
            own_equity = _zero_equity()
        else:
            own_equity = insights.participant_equity(
                db, project, participant_id
            )
        time_data = None
        if tab == "time":
            time_data = insights.project_time(
                db,
                project,
                month_value,
                participant_id=(
                    None if money_visible else (participant_id or "")
                ),
            )
        equity_data = summary["equity"] if money_visible else None
        snapshots_data = (
            insights.project_snapshots(db, project)
            if tab == "money" and money_visible
            else []
        )
        equity_names = {
            row.participant.participant_id: row.participant.display_name
            for row in members
        }
        for row in summary["participants"]:
            equity_names.setdefault(
                row["participant_id"], row["display_name"]
            )
    contract_rows: list[dict] = []
    if tab == "contracts" and contracts_visible:
        if contract_status not in contracts.STATUS_LABELS:
            contract_status = None
        rows = contracts.list_contracts(
            db,
            tenant_id=tenant.tenant_id,
            project_id=project.project_id,
            status=contract_status or None,
            participant_id=contract_participant or None,
        )
        contract_rows = [contracts.serialize(db, row) for row in rows]
    return {
        "active_section": "projects",
        "project": payload,
        "policy": payload["policy"] if money_visible else None,
        "members": members,
        "participants_available": available,
        "member_rates": member_rates,
        "rate_today": rate_today,
        "can_manage": money_visible,
        "money_visible": money_visible,
        "contracts_visible": contracts_visible,
        "contracts_only": contracts_only,
        "accounting_visible": context.role in ACCOUNTING_ROLES,
        "contracts_rows": contract_rows,
        "contracts_statuses": contracts.STATUS_LABELS,
        "contracts_kinds": contracts.KIND_LABELS,
        "contract_status": contract_status,
        "contract_participant": contract_participant,
        "is_developer": context.role == "developer",
        "project_role_labels": models.PROJECT_ROLE_LABELS,
        "tab": tab,
        "month": month_value,
        "month_options": _month_options(month_value),
        "summary": summary,
        "own_equity": own_equity,
        "equity": equity_data,
        "equity_names": equity_names,
        "snapshots": snapshots_data,
        "snapshot": snapshot,
        "time_data": time_data,
        "created": bool(created),
        "saved": bool(saved),
        "resolved": bool(resolved),
        "error": error,
    }


def _render_project(
    request: Request,
    db: Session,
    context: web.AuthContext,
    project: models.Project,
    *,
    tab: str = "overview",
    month: str | None = None,
    created: int = 0,
    saved: int = 0,
    resolved: int = 0,
    error: str | None = None,
    snapshot: str | None = None,
    contract_status: str | None = None,
    contract_participant: str | None = None,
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
            month=month,
            created=created,
            saved=saved,
            resolved=resolved,
            error=error,
            snapshot=snapshot,
            contract_status=contract_status,
            contract_participant=contract_participant,
        ),
        status_code=status_code,
        auth_context=context,
    )


def _contract_events(
    db: Session, contract: models.Contract
) -> list[models.ContractEvent]:
    return list(
        db.scalars(
            select(models.ContractEvent)
            .where(models.ContractEvent.contract_id == contract.contract_id)
            .order_by(
                models.ContractEvent.created_at,
                models.ContractEvent.event_id,
            )
        ).all()
    )


def _contract_file_available(
    db: Session, contract: models.Contract, variant: str
) -> bool:
    try:
        if variant == "signed":
            contracts.signed_path(contract)
        else:
            contracts.draft_path(
                contract, contracts.draft_document(db, contract)
            )
    except contracts.ContractError:
        return False
    return True


def _render_contract(
    request: Request,
    db: Session,
    context: web.AuthContext,
    contract: models.Contract,
    *,
    saved: int = 0,
    error: str | None = None,
    status_code: int = 200,
):
    data = contracts.serialize(db, contract)
    project = db.get(models.Project, contract.project_id)
    events = [
        {
            "type": event.type,
            "type_label": CONTRACT_EVENT_LABELS.get(
                event.type, event.type
            ),
            "actor": event.actor,
            "created_at": event.created_at,
        }
        for event in _contract_events(db, contract)
    ]
    return web.render(
        request,
        "contract.html",
        {
            "active_section": "projects",
            "contract": data,
            "events": events,
            "draft_available": _contract_file_available(
                db, contract, "draft"
            ),
            "signed_available": _contract_file_available(
                db, contract, "signed"
            ),
            "can_manage_contract": context.role in CONTRACT_ROLES,
            "is_owner_developer": context.role == "developer",
            "project_archived": (
                project is not None and project.archived_at is not None
            ),
            "back_url": (
                f"/app/projects/{contract.project_id}?tab=contracts"
            ),
            "saved": bool(saved),
            "error": error,
        },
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


def _to_cents(value: str) -> int:
    """Рубли → копейки с ROUND_HALF_UP: 0.999 → 100."""
    parsed = _decimal(value)
    if parsed is None or not parsed.is_finite():
        return 0
    try:
        return int(
            (parsed * 100).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
    except (DecimalException, ValueError, OverflowError):
        return 0


def _to_float(value: str, *, default: float = 0.0) -> float:
    parsed = _decimal(value)
    if parsed is None or not parsed.is_finite():
        return default
    return float(parsed)


def _dispute_status(code: str) -> int:
    """HTTP-статус для кода `DisputeError` (страница, а не 500)."""
    if code in (
        "day_not_closed",
        "no_dispute",
        "no_project",
        "dispute_other_project",
        "day_other_project",
    ):
        return 404
    if code in (
        "dispute_already_open",
        "dispute_not_open",
        "dispute_window_expired",
    ):
        return 409
    if code in ("delta_required", "bad_decision", "unknown_intervals"):
        return 422
    return 400


def _snapshot_status(code: str) -> int:
    """HTTP-статус `LegalError` для страницы денег (без 500)."""
    if code == "bad_month":
        return 400
    if code == "no_days":
        return 404
    if code == "snapshot_conflict":
        return 409
    return 422


def _resolve_day_participant(
    db: Session,
    context: web.AuthContext,
    project: models.Project,
    participant_id: str | None,
) -> str:
    """Кого показывает страница дня/спора; чужие ссылки не раскрываются.

    Manager обязан передать participant_id активного члена команды.
    Developer всегда видит только своего participant, query игнорируется.
    """
    if context.role == "developer":
        return _viewer_participant_id(db, context) or ""
    if not participant_id:
        raise HTTPException(
            404,
            {"code": "participant_not_found", "detail": "Участник не найден"},
        )
    tenant = _tenant(context)
    participant = db.scalar(
        select(models.Participant).where(
            models.Participant.tenant_id == tenant.tenant_id,
            models.Participant.participant_id == participant_id,
        )
    )
    if participant is None:
        # Чужой tenant или несуществующий ID: инцидент, но ответ одинаковый.
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="participants",
            entity_id=participant_id,
            tenant_id=tenant.tenant_id,
            project_id=project.project_id,
            meta={"reason": "day_participant"},
        )
        raise HTTPException(
            404,
            {"code": "participant_not_found", "detail": "Участник не найден"},
        )
    if participant.status != "active" or not projects.is_project_member(
        db, project, participant_id
    ):
        audit.record(
            db,
            actor=_actor(context),
            entity="participants",
            entity_id=participant_id,
            action="access.denied",
            tenant_id=tenant.tenant_id,
            project_id=project.project_id,
            meta={"reason": "not_active_project_member"},
        )
        raise HTTPException(
            404,
            {"code": "participant_not_found", "detail": "Участник не найден"},
        )
    return participant_id


def _day_page_context(
    db: Session,
    context: web.AuthContext,
    project: models.Project,
    participant_id: str,
    date_iso: str,
    *,
    opened: int = 0,
    resolved: int = 0,
    error: str | None = None,
) -> dict:
    participant = db.get(models.Participant, participant_id)
    if participant is None:
        raise HTTPException(
            404,
            {"code": "participant_not_found", "detail": "Участник не найден"},
        )
    view = insights.day_view(db, project, participant_id, date_iso)
    day_disputes: list[models.Dispute] = []
    rec = service.find_day_record(db, project, participant_id, date_iso)
    if rec is not None:
        day_disputes = list(
            db.scalars(
                select(models.Dispute)
                .where(models.Dispute.day_id == rec.day_id)
                .order_by(models.Dispute.opened_at)
            ).all()
        )
    return {
        "active_section": "projects",
        "project": _serialized_project(db, context, project),
        "participant": participant,
        "participant_id": participant_id,
        "date": date_iso,
        "month": date_iso[:7],
        "view": view,
        "day": view["day"],
        "pieces": view["pieces"],
        "breakdown": view["breakdown"],
        "digest": view["digest"],
        "day_error": view["error"],
        "disputes": day_disputes,
        "has_open_dispute": any(
            dispute.status == "open" for dispute in day_disputes
        ),
        "is_developer": context.role == "developer",
        "can_manage": context.role in MANAGER_ROLES,
        "opened": bool(opened),
        "resolved": bool(resolved),
        "error": error,
    }


def _render_day(
    request: Request,
    db: Session,
    context: web.AuthContext,
    project: models.Project,
    participant_id: str,
    date_iso: str,
    *,
    opened: int = 0,
    resolved: int = 0,
    error: str | None = None,
    status_code: int = 200,
):
    return web.render(
        request,
        "day.html",
        _day_page_context(
            db,
            context,
            project,
            participant_id,
            date_iso,
            opened=opened,
            resolved=resolved,
            error=error,
        ),
        status_code=status_code,
        auth_context=context,
    )


def _overview_for_superadmin(db: Session) -> dict:
    data = platform_admin.overview(db)
    mrr = f"{data['mrr_cents'] / 100:,.0f}".replace(",", " ") + " ₽"
    overdue = (
        f"{data['overdue_amount_cents'] / 100:,.0f}".replace(",", " ")
        + " ₽"
    )
    return {
        "subtitle": "Платформа: компании, тарифы, оплаты и лицензии.",
        "stats": [
            {
                "label": "Компании",
                "value": f"{data['tenants_active']} / {data['tenants_total']}",
                "hint": "активные / всего",
            },
            {"label": "MRR", "value": mrr, "hint": "месячные подписки"},
            {
                "label": "Пользователи",
                "value": data["users"],
                "hint": "аккаунты кабинетов",
            },
            {
                "label": "Просрочено",
                "value": overdue,
                "hint": f"{data['overdue_invoices']} счетов",
            },
            {
                "label": "Лицензии",
                "value": data["licenses_expiring_30d"],
                "hint": (
                    f"истекают в 30 дней; "
                    f"{data['licenses_expired']} истекли"
                ),
            },
        ],
        "empty_title": "Кабинет платформы",
        "empty_text": (
            "Разделы компаний, тарифов, платежей и лицензий доступны "
            "в навигации. Начните с создания компании и тарифа."
        ),
        "empty_href": "/app/companies",
        "empty_label": "Компании",
        "show_empty": data["tenants_total"] == 0,
    }


def _overview_for_company(db: Session, context: web.AuthContext) -> dict:
    assert context.tenant is not None
    tenant_id = context.tenant.tenant_id
    project_count = (
        db.scalar(
            select(func.count())
            .select_from(models.Project)
            .where(models.Project.tenant_id == tenant_id)
        )
        or 0
    )
    people_count = (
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
    show_empty = True
    if role in ("company_admin", "director"):
        stats = [
            {"label": "Проекты", "value": project_count, "hint": "в компании"},
            {"label": "Люди", "value": people_count, "hint": "участники"},
            {"label": "Доступы", "value": members, "hint": "активные роли"},
            {"label": "Роль", "value": context.role_label, "hint": ""},
        ]
        empty = {
            "title": "Начните с проектов",
            "text": (
                "Проекты, команда, время и деньги доступны в разделах проекта. "
                "Начните с создания проекта или приглашения людей."
            ),
            "href": "/app/projects",
            "label": "Проекты",
        }
    elif role == "developer":
        participant = people.participant_for_user(
            db, tenant_id, context.user.user_id
        )
        member_projects = (
            projects.list_projects(
                db,
                tenant_id,
                include_archived=False,
                participant_id=participant.participant_id,
            )
            if participant is not None
            else []
        )
        month_value = _month_value(
            None, member_projects[0] if member_projects else None
        )
        if participant is None:
            contrib_totals = _zero_contribution_totals()
        else:
            contrib_totals = insights.participant_contributions(
                db,
                tenant_id,
                participant.participant_id,
                month_value,
            )["totals"]
        stats = [
            {
                "label": "Мои проекты",
                "value": contrib_totals["projects_count"],
                "hint": "в команде",
            },
            {
                "label": "Мои дни",
                "value": contrib_totals["days"],
                "hint": "в этом месяце",
            },
            {
                "label": "Мой вклад",
                "value": _rub_cents_text(
                    contrib_totals["effective_amount_cents"]
                ),
                "hint": "с корректировками",
            },
            {
                "label": "Pending",
                "value": _pct_text(contrib_totals["pending_pct"]),
                "hint": "ожидает решения",
            },
        ]
        show_empty = contrib_totals["projects_count"] == 0
        empty = {
            "title": "Мои проекты появятся здесь",
            "text": (
                "Пока нет проектов и закрытых дней. Когда директор добавит "
                "вас в команду, здесь появятся часы, вклад и доля."
            ),
            "href": "/app/projects",
            "label": "Мои проекты",
        }
    elif role == "lawyer":
        contracts_total = (
            db.scalar(
                select(func.count())
                .select_from(models.Contract)
                .where(models.Contract.tenant_id == tenant_id)
            )
            or 0
        )
        awaiting = (
            db.scalar(
                select(func.count())
                .select_from(models.Contract)
                .where(
                    models.Contract.tenant_id == tenant_id,
                    models.Contract.status.in_(("sent", "viewed")),
                )
            )
            or 0
        )
        signed = (
            db.scalar(
                select(func.count())
                .select_from(models.Contract)
                .where(
                    models.Contract.tenant_id == tenant_id,
                    models.Contract.status == "signed",
                )
            )
            or 0
        )
        show_empty = contracts_total == 0
        stats = [
            {"label": "Договоры", "value": contracts_total, "hint": "в компании"},
            {"label": "К подписанию", "value": awaiting, "hint": "sent/viewed"},
            {"label": "Подписано", "value": signed, "hint": "signed"},
            {"label": "Роль", "value": context.role_label, "hint": ""},
        ]
        empty = {
            "title": "Юридический реестр пока пуст",
            "text": (
                "Договоры, статусы и подписанные файлы доступны в юридическом "
                "реестре. Доступ к часам и суммам разработчиков скрыт."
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
        "show_empty": show_empty,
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
    month: str | None = None,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PROJECT_MEMBER_ROLES)
    tenant = _tenant(context)
    viewer_participant_id: str | None = None
    if context.role == "developer":
        participant = people.participant_for_user(
            db, tenant.tenant_id, context.user.user_id
        )
        viewer_participant_id = (
            participant.participant_id if participant is not None else None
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
    month_value = _month_value(month, rows[0] if rows else None)
    money_visible = context.role in MANAGER_ROLES
    items = []
    for project in rows:
        summary = insights.project_month(
            db,
            project,
            month_value,
            participant_id=(
                None if money_visible else viewer_participant_id
            ),
        )
        payload = _serialized_project(db, context, project)
        payload["metrics"] = summary["totals"]
        if money_visible:
            payload["current"] = summary["equity"]
        elif viewer_participant_id is None:
            payload["current"] = _zero_equity()
        else:
            payload["current"] = insights.participant_equity(
                db, project, viewer_participant_id
            )
        items.append(payload)
    return web.render(
        request,
        "projects.html",
        {
            "active_section": "projects",
            "projects": items,
            "archived": int(bool(archived)),
            "q": q,
            "month": month_value,
            "month_options": _month_options(month_value),
            "can_manage": money_visible,
            "money_visible": money_visible,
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
    month: str | None = None,
    created: int = 0,
    saved: int = 0,
    resolved: int = 0,
    snapshot: str | None = None,
    contract_status: str | None = None,
    contract_participant: str | None = None,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PROJECT_PAGE_ROLES)
    project = _project_for_page(
        db, context, project_id, allow_member=True
    )
    month_value = _month_value(month, project)
    if context.role == "lawyer" and tab != "contracts":
        query = urlencode({"tab": "contracts", "month": month_value})
        return RedirectResponse(
            "/app/projects/" + project_id + "?" + query,
            status_code=303,
        )
    if tab not in PROJECT_TABS:
        tab = "overview"
    if context.role not in CONTRACT_ROLES and tab == "contracts":
        query = urlencode({"tab": "overview", "month": month_value})
        return RedirectResponse(
            "/app/projects/" + project_id + "?" + query,
            status_code=303,
        )
    if context.role == "developer" and tab in ("settings", "money"):
        query = urlencode({"tab": "overview", "month": month_value})
        return RedirectResponse(
            "/app/projects/" + project_id + "?" + query,
            status_code=303,
        )
    return _render_project(
        request,
        db,
        context,
        project,
        tab=tab,
        month=month_value,
        created=created,
        saved=saved,
        resolved=resolved,
        snapshot=snapshot,
        contract_status=contract_status,
        contract_participant=contract_participant,
    )


@router.post("/app/projects/{project_id}/contracts", include_in_schema=False)
def contract_create(
    project_id: str,
    request: Request,
    participant_id: str = Form(default=""),
    kind: str = Form(default="contract"),
    organization: str = Form(default=""),
    legal_entity: str = Form(default=""),
    jurisdiction: str = Form(default=""),
    payment_terms: str = Form(default=""),
    tax_terms: str = Form(default=""),
    fixation_terms: str = Form(default=""),
    appendix_ref: str = Form(default=""),
    effective_from: str = Form(default=""),
    valuation_rub: str = Form(default=""),
    reason: str = Form(default=""),
    approved_by: str = Form(default=""),
    month: str | None = Form(default=None),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *CONTRACT_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    month_value = _month_value(month, project)
    if project.archived_at is not None:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="contracts",
            month=month_value,
            error="Проект в архиве",
            status_code=409,
        )
    if not _participant_in_tenant(db, project.tenant_id, participant_id):
        _audit_missing_participants(
            db, context, _tenant(context), [participant_id]
        )
        raise HTTPException(
            404,
            {
                "code": "participant_not_found",
                "detail": "Участник не найден в компании",
            },
        )
    data = {
        "organization": organization,
        "legal_entity": legal_entity,
        "jurisdiction": jurisdiction,
        "payment_terms": payment_terms,
        "tax_terms": tax_terms,
        "fixation_terms": fixation_terms,
        "appendix_ref": appendix_ref,
    }
    if kind == "amendment":
        data.update(
            {
                "effective_from": effective_from,
                "valuation_rub": valuation_rub,
                "reason": reason,
                "approved_by": approved_by,
            }
        )
    try:
        contract = contracts.create_contract(
            db,
            project,
            participant_id=participant_id,
            kind=kind,
            data=data,
            actor=_actor(context),
        )
    except contracts.ContractError as err:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="contracts",
            month=month_value,
            error=err.message,
            status_code=err.status,
        )
    audit.record(
        db,
        actor=_actor(context),
        entity="contracts",
        entity_id=contract.contract_id,
        action="contract.create",
        new_value={"status": contract.status, "kind": contract.kind},
        tenant_id=contract.tenant_id,
        project_id=contract.project_id,
    )
    query = urlencode(
        {"tab": "contracts", "month": month_value, "saved": "1"}
    )
    return RedirectResponse(
        "/app/projects/" + project_id + "?" + query,
        status_code=303,
    )


@router.post("/app/contracts/{contract_id}/send", include_in_schema=False)
def contract_send(
    contract_id: str,
    request: Request,
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *CONTRACT_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    contract = _contract_for_page(db, context, contract_id)
    project = db.get(models.Project, contract.project_id)
    if project is not None and project.archived_at is not None:
        return _render_contract(
            request,
            db,
            context,
            contract,
            error="Проект в архиве",
            status_code=409,
        )
    previous = contract.status
    try:
        contract = contracts.send_contract(
            db, contract, actor=_actor(context)
        )
    except contracts.ContractError as err:
        return _render_contract(
            request,
            db,
            context,
            contract,
            error=err.message,
            status_code=err.status,
        )
    audit.record(
        db,
        actor=_actor(context),
        entity="contracts",
        entity_id=contract.contract_id,
        action="contract.resent" if previous == "sent" else "contract.send",
        old_value={"status": previous},
        new_value={"status": contract.status},
        tenant_id=contract.tenant_id,
        project_id=contract.project_id,
    )
    return RedirectResponse(
        "/app/contracts/" + contract_id + "?saved=1", status_code=303
    )


@router.post("/app/contracts/{contract_id}/remind", include_in_schema=False)
def contract_remind(
    contract_id: str,
    request: Request,
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *CONTRACT_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    contract = _contract_for_page(db, context, contract_id)
    project = db.get(models.Project, contract.project_id)
    if project is not None and project.archived_at is not None:
        return _render_contract(
            request,
            db,
            context,
            contract,
            error="Проект в архиве",
            status_code=409,
        )
    try:
        contract = contracts.remind_contract(
            db, contract, actor=_actor(context)
        )
    except contracts.ContractError as err:
        return _render_contract(
            request,
            db,
            context,
            contract,
            error=err.message,
            status_code=err.status,
        )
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
    return RedirectResponse(
        "/app/contracts/" + contract_id + "?saved=1", status_code=303
    )


@router.post("/app/contracts/{contract_id}/signed", include_in_schema=False)
async def contract_signed(
    contract_id: str,
    request: Request,
    file: UploadFile = File(...),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *CONTRACT_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    contract = _contract_for_page(db, context, contract_id)
    project = db.get(models.Project, contract.project_id)
    if project is not None and project.archived_at is not None:
        return _render_contract(
            request,
            db,
            context,
            contract,
            error="Проект в архиве",
            status_code=409,
        )
    size = getattr(file, "size", None)
    if size is not None and size > contracts.max_signed_bytes():
        return _render_contract(
            request,
            db,
            context,
            contract,
            error="Файл превышает допустимый размер",
            status_code=413,
        )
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
        return _render_contract(
            request,
            db,
            context,
            contract,
            error=err.message,
            status_code=err.status,
        )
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
    return RedirectResponse(
        "/app/contracts/" + contract_id + "?saved=1", status_code=303
    )


@router.get("/app/contracts/{contract_id}", include_in_schema=False)
def contract_page(
    contract_id: str,
    request: Request,
    saved: int = 0,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PROJECT_PAGE_ROLES)
    contract = _contract_for_page(db, context, contract_id)
    contracts.expire_due(db, [contract])
    return _render_contract(request, db, context, contract, saved=saved)


@router.get("/app/contracts/{contract_id}/file", include_in_schema=False)
def contract_file(
    contract_id: str,
    request: Request,
    variant: str = "draft",
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PROJECT_PAGE_ROLES)
    contract = _contract_for_page(db, context, contract_id)
    if variant not in ("draft", "signed"):
        raise HTTPException(
            404,
            {"code": "contract_file_missing", "detail": "Файл не найден"},
        )
    try:
        if variant == "signed":
            path = contracts.signed_path(contract)
        else:
            path = contracts.draft_path(
                contract, contracts.draft_document(db, contract)
            )
    except contracts.ContractError as err:
        raise HTTPException(
            err.status, {"code": err.code, "detail": err.message}
        ) from err
    contracts.expire_due(db, [contract])
    response = FileResponse(
        path,
        media_type="application/pdf",
        filename=f"{contract.kind}-{contract.contract_id}.pdf",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
    if (
        context.role == "developer"
        and variant == "draft"
        and contract.status == "sent"
    ):
        try:
            contract = contracts.mark_viewed(
                db, contract, actor=_actor(context)
            )
        except contracts.ContractError as err:
            raise HTTPException(
                err.status, {"code": err.code, "detail": err.message}
            ) from err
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


@router.post(
    "/app/projects/{project_id}/snapshots", include_in_schema=False
)
def snapshot_create(
    project_id: str,
    request: Request,
    month: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    try:
        result = legal.build_month_snapshot(
            db, project, month, actor=_actor(context)
        )
    except legal.LegalError as err:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="money",
            month=None if err.code == "bad_month" else month,
            error=err.message,
            status_code=_snapshot_status(err.code),
        )
    audit.record(
        db,
        actor=_actor(context),
        entity="snapshots",
        entity_id=result["snapshot_id"],
        action=f"snapshot.{result['status']}",
        new_value={
            "month": result["month"],
            "sha256": result["sha256"],
            "git_ref": result.get("git_ref"),
        },
        tenant_id=project.tenant_id,
        project_id=project.project_id,
    )
    query = urlencode(
        {
            "tab": "money",
            "month": result["month"],
            "snapshot": result["status"],
        }
    )
    return RedirectResponse(
        "/app/projects/" + project_id + "?" + query,
        status_code=303,
    )


@router.get(
    "/app/projects/{project_id}/days/{date}", include_in_schema=False
)
def day_page(
    project_id: str,
    date: str,
    request: Request,
    participant_id: str | None = None,
    opened: int = 0,
    resolved: int = 0,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PROJECT_MEMBER_ROLES)
    project = _project_for_page(
        db, context, project_id, allow_member=True
    )
    target = _resolve_day_participant(db, context, project, participant_id)
    try:
        service.parse_date(date)
    except service.DomainError as err:
        raise HTTPException(
            400, {"code": err.code, "detail": err.message}
        ) from err
    return _render_day(
        request,
        db,
        context,
        project,
        target,
        date,
        opened=opened,
        resolved=resolved,
    )


@router.post(
    "/app/projects/{project_id}/days/{date}/disputes",
    include_in_schema=False,
)
def open_dispute_route(
    project_id: str,
    date: str,
    request: Request,
    reason: str = Form(default=""),
    participant_id: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *PROJECT_MEMBER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(
        db, context, project_id, allow_member=True
    )
    target = _resolve_day_participant(
        db, context, project, participant_id or None
    )
    try:
        service.parse_date(date)
    except service.DomainError as err:
        raise HTTPException(
            400, {"code": err.code, "detail": err.message}
        ) from err
    try:
        disputes.open_dispute(
            db,
            project,
            target,
            date,
            opened_by=_actor(context),
            reason=reason,
        )
    except disputes.DisputeError as err:
        return _render_day(
            request,
            db,
            context,
            project,
            target,
            date,
            error=err.message,
            status_code=_dispute_status(err.code),
        )
    params = {"opened": 1}
    if context.role in MANAGER_ROLES:
        params["participant_id"] = target
    return RedirectResponse(
        "/app/projects/" + project_id + "/days/" + date + "?"
        + urlencode(params),
        status_code=303,
    )


@router.post(
    "/app/projects/{project_id}/disputes/{dispute_id}/resolve",
    include_in_schema=False,
)
def resolve_dispute_route(
    project_id: str,
    dispute_id: str,
    request: Request,
    decision: str = Form(default=""),
    delta_rub: str = Form(default=""),
    resolution: str = Form(default=""),
    month: str | None = Form(default=None),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    month_value = _month_value(month, project)
    try:
        disputes.resolve_dispute(
            db,
            dispute_id,
            decided_by=_actor(context),
            decision=decision,
            delta_cents=_to_int(delta_rub, scale=100),
            resolution=resolution or None,
            project=project,
        )
    except disputes.DisputeError as err:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="time",
            month=month_value,
            error=err.message,
            status_code=_dispute_status(err.code),
        )
    query = urlencode(
        {"tab": "time", "month": month_value, "resolved": "1"}
    )
    return RedirectResponse(
        "/app/projects/" + project_id + "?" + query,
        status_code=303,
    )


@router.post("/app/projects/{project_id}", include_in_schema=False)
def project_update(
    project_id: str,
    request: Request,
    name: str = Form(default=""),
    description: str = Form(default=""),
    repo: str = Form(default=""),
    forge: str | None = Form(default=None),
    month: str | None = Form(default=None),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    month_value = _month_value(month, project) if month else None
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
            month=month_value,
            error=err.message,
            status_code=err.status,
        )
    db.commit()
    params = {"tab": "settings", "saved": "1"}
    if month_value:
        params["month"] = month_value
    return RedirectResponse(
        "/app/projects/" + project_id + "?" + urlencode(params),
        status_code=303,
    )


@router.post("/app/projects/{project_id}/archive", include_in_schema=False)
def project_archive(
    project_id: str,
    request: Request,
    month: str | None = Form(default=None),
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
            month=month,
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
    month: str | None = Form(default=None),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    month_value = _month_value(month, project) if month else None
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
            month=month_value,
            error=err.message,
            status_code=err.status,
        )
    params = {"tab": "team"}
    if month_value:
        params["month"] = month_value
    return RedirectResponse(
        "/app/projects/" + project_id + "?" + urlencode(params),
        status_code=303,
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
    month: str | None = Form(default=None),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    month_value = _month_value(month, project) if month else None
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
            month=month_value,
            error=err.message,
            status_code=err.status,
        )
    params = {"tab": "team"}
    if month_value:
        params["month"] = month_value
    return RedirectResponse(
        "/app/projects/" + project_id + "?" + urlencode(params),
        status_code=303,
    )


@router.post(
    "/app/projects/{project_id}/members/{participant_id}/remove",
    include_in_schema=False,
)
def project_member_remove(
    project_id: str,
    participant_id: str,
    request: Request,
    month: str | None = Form(default=None),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    month_value = _month_value(month, project) if month else None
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
            month=month_value,
            error=err.message,
            status_code=err.status,
        )
    params = {"tab": "team"}
    if month_value:
        params["month"] = month_value
    return RedirectResponse(
        "/app/projects/" + project_id + "?" + urlencode(params),
        status_code=303,
    )


@router.post(
    "/app/projects/{project_id}/rates", include_in_schema=False
)
def project_rate_create(
    project_id: str,
    request: Request,
    participant_id: str = Form(default=""),
    rate_rub: str = Form(default=""),
    effective_from: str = Form(default=""),
    reason: str = Form(default=""),
    month: str | None = Form(default=None),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    project = _project_for_page(db, context, project_id)
    month_value = _month_value(month, project) if month else None

    if project.archived_at is not None:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="team",
            month=month_value,
            error="Проект в архиве",
            status_code=409,
        )

    if not participant_id or not projects.is_project_member(
        db, project, participant_id
    ):
        audit.record(
            db,
            actor=_actor(context),
            entity="projects",
            entity_id=project_id,
            action="access.denied",
            tenant_id=project.tenant_id,
            project_id=project_id,
            meta={
                "reason": "not_project_member",
                "participant_id": participant_id,
            },
        )
        raise HTTPException(
            404,
            {
                "code": "participant_not_found",
                "detail": "Участник проекта не найден",
            },
        )

    rate_cents = _to_int(rate_rub, scale=100)
    if rate_cents <= 0:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="team",
            month=month_value,
            error="Ставка — положительная сумма в рублях",
            status_code=422,
        )

    try:
        service.parse_date(effective_from)
    except service.DomainError as err:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="team",
            month=month_value,
            error=err.message,
            status_code=400,
        )

    reason_text = (reason or "").strip()
    if not 5 <= len(reason_text) <= 2000:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="team",
            month=month_value,
            error="Укажите причину (5–2000 символов)",
            status_code=422,
        )

    try:
        row = projects.create_participant_rate(
            db,
            project,
            participant_id=participant_id,
            effective_from=effective_from,
            value_cents=rate_cents,
            reason=reason_text,
            approved_by=_actor(context),
        )
    except projects.ProjectError as err:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="team",
            month=month_value,
            error=err.message,
            status_code=err.status,
        )

    if row is None:
        return _render_project(
            request,
            db,
            context,
            project,
            tab="team",
            month=month_value,
            error="Ставка на эту дату уже задана",
            status_code=409,
        )

    audit.record(
        db,
        actor=_actor(context),
        entity="participant_rates",
        entity_id=f"{project.project_id}|{participant_id}|{effective_from}",
        action="participant_rate.create",
        new_value={"value_cents": rate_cents, "reason": reason_text},
        tenant_id=project.tenant_id,
        project_id=project.project_id,
    )
    params = {"tab": "team", "saved": 1}
    if month_value:
        params["month"] = month_value
    return RedirectResponse(
        "/app/projects/" + project_id + "?" + urlencode(params),
        status_code=303,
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


@router.get("/app/contributions", include_in_schema=False)
def contributions_page(
    request: Request,
    month: str | None = None,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, "developer")
    tenant = _tenant(context)
    participant = people.participant_for_user(
        db, tenant.tenant_id, context.user.user_id
    )
    member_projects = (
        projects.list_projects(
            db,
            tenant.tenant_id,
            include_archived=False,
            participant_id=participant.participant_id,
        )
        if participant is not None
        else []
    )
    month_value = _month_value(
        month, member_projects[0] if member_projects else None
    )
    if participant is None:
        totals = _zero_contribution_totals()
        project_rows: list[dict] = []
    else:
        data = insights.participant_contributions(
            db,
            tenant.tenant_id,
            participant.participant_id,
            month_value,
        )
        totals = data["totals"]
        project_rows = data["projects"]
    return web.render(
        request,
        "contributions.html",
        {
            "active_section": "contributions",
            "month": month_value,
            "month_options": _month_options(month_value),
            "totals": totals,
            "projects": project_rows,
        },
        auth_context=context,
    )


@router.get("/app/days", include_in_schema=False)
def days_page(
    request: Request,
    month: str | None = None,
    project_id: str | None = None,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, "developer")
    tenant = _tenant(context)
    project = None
    if project_id:
        project = _project_for_page(
            db, context, project_id, allow_member=True
        )
    participant = people.participant_for_user(
        db, tenant.tenant_id, context.user.user_id
    )
    member_projects = (
        projects.list_projects(
            db,
            tenant.tenant_id,
            include_archived=False,
            participant_id=participant.participant_id,
        )
        if participant is not None
        else []
    )
    month_project = (
        project
        if project is not None
        else (member_projects[0] if member_projects else None)
    )
    month_value = _month_value(month, month_project)
    day_rows: list[dict] = []
    if participant is not None:
        day_rows = insights.participant_days(
            db,
            tenant.tenant_id,
            participant.participant_id,
            month_value,
            project_id=project.project_id if project is not None else None,
        )["days"]
    return web.render(
        request,
        "days.html",
        {
            "active_section": "days",
            "month": month_value,
            "month_options": _month_options(month_value),
            "projects_filter": member_projects,
            "project_id": project.project_id if project is not None else "",
            "participant_id": (
                participant.participant_id if participant is not None else None
            ),
            "days": day_rows,
        },
        auth_context=context,
    )


def _render_legal(
    request: Request,
    db: Session,
    context: web.AuthContext,
) -> HTMLResponse:
    tenant = _tenant(context)
    rows = [
        contracts.serialize(db, contract)
        for contract in contracts.list_contracts(
            db, tenant_id=tenant.tenant_id
        )
    ]
    return web.render(
        request,
        "legal.html",
        {
            "active_section": "legal",
            "contracts_rows": rows,
            "status_labels": contracts.STATUS_LABELS,
            "kinds": contracts.KIND_LABELS,
        },
        auth_context=context,
    )


@router.get("/app/legal", include_in_schema=False)
def legal_registry_page(
    request: Request,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *CONTRACT_ROLES)
    return _render_legal(request, db, context)


def _render_documents(
    request: Request,
    db: Session,
    context: web.AuthContext,
    *,
    saved: int = 0,
    error: str | None = None,
    status_code: int = 200,
):
    tenant = _tenant(context)
    participant = people.participant_for_user(
        db, tenant.tenant_id, context.user.user_id
    )
    rows: list[dict] = []
    if participant is not None:
        rows = [
            contracts.serialize(db, contract)
            for contract in contracts.list_contracts(
                db,
                tenant_id=tenant.tenant_id,
                participant_id=participant.participant_id,
            )
        ]
    return web.render(
        request,
        "documents.html",
        {
            "active_section": "documents",
            "contracts_rows": rows,
            "status_labels": contracts.STATUS_LABELS,
            "kinds": contracts.KIND_LABELS,
            "saved": bool(saved),
            "error": error,
        },
        status_code=status_code,
        auth_context=context,
    )


@router.get("/app/documents", include_in_schema=False)
def documents_page(
    request: Request,
    saved: int = 0,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, "developer")
    return _render_documents(request, db, context, saved=saved)


@router.get("/app/documents/{contract_id}/file", include_in_schema=False)
def documents_file(
    contract_id: str,
    request: Request,
    variant: str = "draft",
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, "developer")
    contract = _contract_for_page(db, context, contract_id, owner_only=True)
    contracts.expire_due(db, [contract])
    if variant not in ("draft", "signed"):
        raise HTTPException(
            404,
            {"code": "contract_file_missing", "detail": "Файл не найден"},
        )
    try:
        if variant == "signed":
            path = contracts.signed_path(contract)
        else:
            path = contracts.draft_path(
                contract, contracts.draft_document(db, contract)
            )
    except contracts.ContractError as err:
        raise HTTPException(
            err.status, {"code": err.code, "detail": err.message}
        ) from err
    response = FileResponse(
        path,
        media_type="application/pdf",
        filename=f"{contract.kind}-{contract.contract_id}.pdf",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
    if variant == "draft" and contract.status == "sent":
        try:
            contract = contracts.mark_viewed(
                db, contract, actor=_actor(context)
            )
        except contracts.ContractError as err:
            raise HTTPException(
                err.status, {"code": err.code, "detail": err.message}
            ) from err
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


@router.post(
    "/app/documents/{contract_id}/signed", include_in_schema=False
)
async def documents_signed(
    contract_id: str,
    request: Request,
    file: UploadFile = File(...),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, "developer")
    web.require_csrf(request, csrf_token, context.session)
    contract = _contract_for_page(db, context, contract_id, owner_only=True)
    size = getattr(file, "size", None)
    if size is not None and size > contracts.max_signed_bytes():
        return _render_documents(
            request,
            db,
            context,
            error="Файл превышает допустимый размер",
            status_code=413,
        )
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
        return _render_documents(
            request,
            db,
            context,
            error=err.message,
            status_code=err.status,
        )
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
    return RedirectResponse("/app/documents?saved=1", status_code=303)


@router.post(
    "/app/documents/{contract_id}/decline", include_in_schema=False
)
def documents_decline(
    contract_id: str,
    request: Request,
    reason: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, "developer")
    web.require_csrf(request, csrf_token, context.session)
    contract = _contract_for_page(db, context, contract_id, owner_only=True)
    try:
        contract = contracts.decline_contract(
            db, contract, reason=reason, actor=_actor(context)
        )
    except contracts.ContractError as err:
        return _render_documents(
            request,
            db,
            context,
            error=err.message,
            status_code=err.status,
        )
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
    return RedirectResponse("/app/documents?saved=1", status_code=303)


def _accounting_month(
    db: Session, month: str | None, project_id: str | None
) -> str:
    """Явный YYYY-MM или текущий месяц проекта/UTC через accounting."""
    if month:
        try:
            return service.parse_month(month)
        except service.DomainError as err:
            raise HTTPException(
                400, {"code": "bad_month", "detail": err.message}
            ) from err
    try:
        return accounting.default_month(db, project_id)
    except accounting.AccountingError as err:
        raise HTTPException(
            err.status, {"code": err.code, "detail": err.message}
        ) from err


def _payout_for_page(
    db: Session, context: web.AuthContext, payout_id: str
) -> models.Payout:
    """Выплата компании; чужой tenant — инцидент и 404."""
    tenant = _tenant(context)
    payout = db.get(models.Payout, payout_id)
    if payout is None:
        raise HTTPException(
            404, {"code": "payout_not_found", "detail": "Выплата не найдена"}
        )
    if payout.tenant_id != tenant.tenant_id:
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="payouts",
            entity_id=payout_id,
            meta={
                "tenant": tenant.tenant_id,
                "payout_tenant": payout.tenant_id,
            },
            tenant_id=tenant.tenant_id,
            project_id=payout.project_id,
        )
        raise HTTPException(
            404, {"code": "payout_not_found", "detail": "Выплата не найдена"}
        )
    return payout


def _accounting_page_context(
    db: Session,
    context: web.AuthContext,
    *,
    month: str | None = None,
    project_id: str | None = None,
    saved: int = 0,
    error: str | None = None,
) -> dict:
    tenant = _tenant(context)
    selected_project = None
    if project_id:
        selected_project = _project_for_page(db, context, project_id)
    month_value = _accounting_month(db, month, project_id)
    accruals = accounting.month_accruals(
        db,
        tenant_id=tenant.tenant_id,
        month=month_value,
        project_id=project_id or None,
    )
    payouts = accounting.list_payouts(
        db,
        tenant_id=tenant.tenant_id,
        month=month_value,
        project_id=project_id or None,
    )
    project_options = projects.list_projects(
        db, tenant.tenant_id, include_archived=True
    )
    archived = {
        project.project_id: project.archived_at is not None
        for project in project_options
    }
    for row in accruals["rows"]:
        row["project_archived"] = archived.get(row["project_id"], False)
    is_manager = context.role in MANAGER_ROLES
    payout_rows = []
    for payout in payouts:
        data = accounting.serialize_payout(db, payout)
        status = data["status"]
        data["can_approve"] = is_manager and status == "planned"
        data["can_paid"] = is_manager and status == "approved"
        data["can_cancel"] = (
            context.role == "accountant" and status == "planned"
        ) or (is_manager and status in ("planned", "approved"))
        payout_rows.append(data)
    return {
        "active_section": "accounting",
        "month": month_value,
        "month_options": _month_options(month_value),
        "project_id": project_id or "",
        "project_options": project_options,
        "project_archived": (
            selected_project is not None
            and selected_project.archived_at is not None
        ),
        "rows": accruals["rows"],
        "totals": accruals["totals"],
        "payouts": payout_rows,
        "saved": bool(saved),
        "error": error,
    }


def _render_accounting(
    request: Request,
    db: Session,
    context: web.AuthContext,
    *,
    month: str | None = None,
    project_id: str | None = None,
    saved: int = 0,
    error: str | None = None,
    status_code: int = 200,
):
    return web.render(
        request,
        "accounting.html",
        _accounting_page_context(
            db,
            context,
            month=month,
            project_id=project_id,
            saved=saved,
            error=error,
        ),
        status_code=status_code,
        auth_context=context,
    )


def _accounting_redirect(
    *, month: str, project_id: str | None = None
) -> RedirectResponse:
    query = {"month": month, "saved": "1"}
    if project_id:
        query["project_id"] = project_id
    return RedirectResponse(
        "/app/accounting?" + urlencode(query), status_code=303
    )


@router.get("/app/accounting", include_in_schema=False)
def accounting_page(
    request: Request,
    month: str | None = None,
    project_id: str | None = None,
    saved: int = 0,
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *ACCOUNTING_ROLES)
    return _render_accounting(
        request,
        db,
        context,
        month=month,
        project_id=project_id,
        saved=saved,
    )


@router.post("/app/accounting/payouts", include_in_schema=False)
def accounting_payout_create(
    request: Request,
    project_id: str = Form(default=""),
    participant_id: str = Form(default=""),
    month: str = Form(default=""),
    amount_rub: str = Form(default=""),
    note: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *ACCOUNTING_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    tenant = _tenant(context)
    try:
        payout = accounting.create_payout(
            db,
            tenant_id=tenant.tenant_id,
            project_id=project_id,
            participant_id=participant_id,
            month=month,
            amount_cents=_to_cents(amount_rub),
            note=note,
            actor=_actor(context),
        )
    except accounting.AccountingError as err:
        return _render_accounting(
            request,
            db,
            context,
            month=month or None,
            project_id=project_id or None,
            error=err.message,
            status_code=err.status,
        )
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
    return _accounting_redirect(
        month=payout.month, project_id=project_id or None
    )


@router.post(
    "/app/accounting/payouts/{payout_id}/approve",
    include_in_schema=False,
)
def accounting_payout_approve(
    payout_id: str,
    request: Request,
    month: str = Form(default=""),
    project_id: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    payout = _payout_for_page(db, context, payout_id)
    previous = payout.status
    try:
        payout = accounting.approve_payout(
            db, payout, actor=_actor(context)
        )
    except accounting.AccountingError as err:
        return _render_accounting(
            request,
            db,
            context,
            month=month or None,
            project_id=project_id or None,
            error=err.message,
            status_code=err.status,
        )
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
    return _accounting_redirect(
        month=month or payout.month,
        project_id=project_id or None,
    )


@router.post(
    "/app/accounting/payouts/{payout_id}/paid",
    include_in_schema=False,
)
def accounting_payout_paid(
    payout_id: str,
    request: Request,
    month: str = Form(default=""),
    project_id: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *MANAGER_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    payout = _payout_for_page(db, context, payout_id)
    previous = payout.status
    try:
        payout = accounting.mark_paid(db, payout, actor=_actor(context))
    except accounting.AccountingError as err:
        return _render_accounting(
            request,
            db,
            context,
            month=month or None,
            project_id=project_id or None,
            error=err.message,
            status_code=err.status,
        )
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
    return _accounting_redirect(
        month=month or payout.month,
        project_id=project_id or None,
    )


@router.post(
    "/app/accounting/payouts/{payout_id}/cancel",
    include_in_schema=False,
)
def accounting_payout_cancel(
    payout_id: str,
    request: Request,
    reason: str = Form(default=""),
    month: str = Form(default=""),
    project_id: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    _page_roles(db, context, *ACCOUNTING_ROLES)
    web.require_csrf(request, csrf_token, context.session)
    payout = _payout_for_page(db, context, payout_id)
    if context.role == "accountant" and payout.status != "planned":
        tenant = _tenant(context)
        audit.record(
            db,
            actor=_actor(context),
            entity="payouts",
            entity_id=payout.payout_id,
            action="access.denied",
            tenant_id=tenant.tenant_id,
            project_id=payout.project_id,
            meta={
                "role": context.role,
                "reason": "accountant_cancel_non_planned",
                "status": payout.status,
            },
        )
        return _render_accounting(
            request,
            db,
            context,
            month=month or None,
            project_id=project_id or None,
            error="Бухгалтер может отменять только запланированные выплаты",
            status_code=403,
        )
    previous = payout.status
    allowed_from = ("planned",) if context.role == "accountant" else None
    try:
        payout = accounting.cancel_payout(
            db,
            payout,
            reason=reason,
            actor=_actor(context),
            allowed_from=allowed_from,
        )
    except accounting.AccountingError as err:
        return _render_accounting(
            request,
            db,
            context,
            month=month or None,
            project_id=project_id or None,
            error=err.message,
            status_code=err.status,
        )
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
    return _accounting_redirect(
        month=month or payout.month,
        project_id=project_id or None,
    )


@router.get("/app/payments", include_in_schema=False)
def developer_payments_page(
    request: Request,
    month: str | None = None,
    tenant_id: str = "",
    status: str = "",
    context: web.AuthContext = Depends(web.require_page),
    db: Session = Depends(get_db),
):
    """Личный кабинет выплат разработчика: только собственные суммы."""
    if context.is_superadmin:
        # У платформы тот же путь /app/payments («Платежи») в навигации.
        from .admin_routes import admin_payments_page

        return admin_payments_page(
            request, context=context, db=db, tenant_id=tenant_id, status=status
        )
    _page_roles(db, context, "developer")
    tenant = _tenant(context)
    participant = people.participant_for_user(
        db, tenant.tenant_id, context.user.user_id
    )
    month_value = _accounting_month(db, month, None)
    if participant is None:
        rows: list[dict] = []
        payout_rows: list[dict] = []
        totals = {
            "days": 0,
            "paid_hours": "0",
            "cash_accrued_cents": 0,
            "paid_cents": 0,
            "unpaid_cents": 0,
        }
    else:
        accruals = accounting.month_accruals(
            db,
            tenant_id=tenant.tenant_id,
            month=month_value,
            participant_id=participant.participant_id,
        )
        rows = accruals["rows"]
        totals = accruals["totals"]
        payout_rows = [
            accounting.serialize_payout_public(db, payout)
            for payout in accounting.list_payouts(
                db,
                tenant_id=tenant.tenant_id,
                month=month_value,
                participant_id=participant.participant_id,
            )
        ]
    return web.render(
        request,
        "payments.html",
        {
            "active_section": "payments",
            "month": month_value,
            "month_options": _month_options(month_value),
            "totals": totals,
            "rows": rows,
            "payouts": payout_rows,
        },
        auth_context=context,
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
