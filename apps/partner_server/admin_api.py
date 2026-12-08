"""Cookie-JSON API платформенной админки `/v1/admin/*` (Фаза 6).

Доступ — только `users.is_superadmin`: суперадмин не привязан к tenant,
поэтому `company_roles` здесь не используется. Мутации требуют
`X-CSRF-Token`; все действия пишутся в аудит доменным слоем
`platform_admin`. Платформенные `payments` (tenant → вендор) не имеют
отношения к `payouts` (tenant → участники).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import audit, models, platform_admin, web
from .db import get_db

router = APIRouter(prefix="/v1/admin", tags=["admin"])

DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
MONTH_PATTERN = r"^\d{4}-\d{2}$"
CODE_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,31}$"
TENANT_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,63}$"


class PlanIn(BaseModel):
    code: str = Field(pattern=CODE_PATTERN)
    name: str = Field(min_length=1, max_length=255)
    price_cents: int = Field(ge=0)
    period: str = Field(pattern=r"^(month|once)$")
    max_projects: int | None = Field(default=None, ge=0)
    max_people: int | None = Field(default=None, ge=0)
    features: dict = Field(default_factory=dict)


class PlanPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    price_cents: int | None = Field(default=None, ge=0)
    period: str | None = Field(default=None, pattern=r"^(month|once)$")
    max_projects: int | None = Field(default=None, ge=0)
    max_people: int | None = Field(default=None, ge=0)
    features: dict | None = None


class TenantIn(BaseModel):
    tenant_id: str = Field(pattern=TENANT_ID_PATTERN)
    name: str = Field(min_length=1, max_length=255)
    status: str = Field(default="active", pattern=r"^(active|suspended|archived)$")


class TenantPatchIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    status: str | None = Field(
        default=None, pattern=r"^(active|suspended|archived)$"
    )


class SubscriptionIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=64)
    plan_id: str = Field(min_length=1, max_length=64)
    period_start: str = Field(pattern=DATE_PATTERN)
    period_end: str = Field(pattern=DATE_PATTERN)
    seats: int = Field(ge=1, le=100_000)


class InvoiceIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=64)
    subscription_id: str | None = Field(default=None, max_length=64)
    amount_cents: int | None = Field(default=None, gt=0)
    due_at: str = Field(pattern=DATE_PATTERN)


class InvoicePayIn(BaseModel):
    method: str = Field(default="", max_length=32)
    reference: str = Field(default="", max_length=128)
    comment: str = Field(default="", max_length=2000)


class InvoiceVoidIn(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


class LicenseIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=64)
    edition: str = Field(pattern=r"^(basic|pro|pilot)$")
    expires_at: str = Field(pattern=DATE_PATTERN)


class LicenseRenewIn(BaseModel):
    expires_at: str = Field(pattern=DATE_PATTERN)


class LicenseRevokeIn(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


def _actor(context: web.AuthContext) -> str:
    return f"user:{context.user.user_id}"


def superadmin_api(
    request: Request,
    context: web.AuthContext = Depends(web.require_api_auth),
    db: Session = Depends(get_db),
) -> web.AuthContext:
    """Только суперадмин; tenant-роли получают 403 и запись в аудит."""
    if not context.is_superadmin:
        audit.record(
            db,
            actor=_actor(context),
            entity="admin_api",
            entity_id=request.url.path[:96],
            action="access.denied",
            tenant_id=(
                context.tenant.tenant_id if context.tenant is not None else None
            ),
            meta={"role": context.role, "path": request.url.path},
        )
        raise HTTPException(
            403,
            {
                "code": "role_denied",
                "detail": "Раздел доступен только суперадминистратору",
            },
        )
    return context


def _csrf(request: Request, context: web.AuthContext) -> None:
    web.require_csrf(request, None, context.session)


def _raise(err: platform_admin.AdminError):
    raise HTTPException(
        err.status, {"code": err.code, "detail": err.message}
    ) from err


def _tenant_or_404(db: Session, tenant_id: str) -> models.Tenant:
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(
            404,
            {"code": "tenant_not_found", "detail": "Компания не найдена"},
        )
    return tenant


def _plan_or_404(db: Session, plan_id: str) -> models.Plan:
    plan = db.get(models.Plan, plan_id)
    if plan is None:
        raise HTTPException(
            404, {"code": "plan_not_found", "detail": "Тариф не найден"}
        )
    return plan


def _subscription_or_404(
    db: Session, subscription_id: str
) -> models.Subscription:
    subscription = db.get(models.Subscription, subscription_id)
    if subscription is None:
        raise HTTPException(
            404,
            {
                "code": "subscription_not_found",
                "detail": "Подписка не найдена",
            },
        )
    return subscription


def _invoice_or_404(db: Session, invoice_id: str) -> models.Invoice:
    invoice = db.get(models.Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(
            404, {"code": "invoice_not_found", "detail": "Счёт не найден"}
        )
    return invoice


def _license_or_404(db: Session, license_id: str) -> models.License:
    license = db.get(models.License, license_id)
    if license is None:
        raise HTTPException(
            404,
            {"code": "license_not_found", "detail": "Лицензия не найдена"},
        )
    return license


@router.get("/overview")
def get_overview(
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    return platform_admin.overview(db)


@router.get("/tenants")
def list_tenants_api(
    status: str | None = Query(default=None),
    q: str = Query(default=""),
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    try:
        rows = platform_admin.list_tenants(db, status=status, q=q)
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "items": [platform_admin.serialize_tenant(db, row) for row in rows],
        "total": len(rows),
    }


@router.post("/tenants", status_code=201)
def create_tenant_api(
    payload: TenantIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    try:
        tenant = platform_admin.create_tenant(
            db,
            tenant_id=payload.tenant_id,
            name=payload.name,
            status=payload.status,
            actor=_actor(context),
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {"tenant": platform_admin.serialize_tenant(db, tenant)}


@router.get("/tenants/{tenant_id}")
def get_tenant_api(
    tenant_id: str,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    return {
        "tenant": platform_admin.serialize_tenant(
            db, _tenant_or_404(db, tenant_id)
        )
    }


@router.patch("/tenants/{tenant_id}")
def update_tenant_api(
    tenant_id: str,
    payload: TenantPatchIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    tenant = _tenant_or_404(db, tenant_id)
    try:
        tenant = platform_admin.update_tenant(
            db, tenant, actor=_actor(context), **payload.model_dump(exclude_unset=True)
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {"tenant": platform_admin.serialize_tenant(db, tenant)}


@router.get("/plans")
def list_plans_api(
    include_archived: bool = Query(default=False),
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    rows = platform_admin.list_plans(db, include_archived=include_archived)
    return {
        "items": [platform_admin.serialize_plan(row) for row in rows],
        "total": len(rows),
    }


@router.post("/plans", status_code=201)
def create_plan_api(
    payload: PlanIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    try:
        plan = platform_admin.create_plan(
            db, actor=_actor(context), **payload.model_dump()
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {"plan": platform_admin.serialize_plan(plan)}


@router.patch("/plans/{plan_id}")
def update_plan_api(
    plan_id: str,
    payload: PlanPatchIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    plan = _plan_or_404(db, plan_id)
    try:
        plan = platform_admin.update_plan(
            db, plan, actor=_actor(context), **payload.model_dump(exclude_unset=True)
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {"plan": platform_admin.serialize_plan(plan)}


@router.post("/plans/{plan_id}/archive")
def archive_plan_api(
    plan_id: str,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    plan = _plan_or_404(db, plan_id)
    try:
        plan = platform_admin.archive_plan(db, plan, actor=_actor(context))
    except platform_admin.AdminError as err:
        _raise(err)
    return {"plan": platform_admin.serialize_plan(plan)}


@router.get("/subscriptions")
def list_subscriptions_api(
    tenant_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    try:
        rows = platform_admin.list_subscriptions(
            db, tenant_id=tenant_id, status=status
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "items": [
            platform_admin.serialize_subscription(db, row) for row in rows
        ],
        "total": len(rows),
    }


@router.post("/subscriptions", status_code=201)
def set_subscription_api(
    payload: SubscriptionIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    try:
        subscription = platform_admin.set_subscription(
            db, actor=_actor(context), **payload.model_dump()
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "subscription": platform_admin.serialize_subscription(db, subscription)
    }


@router.post("/subscriptions/{subscription_id}/cancel")
def cancel_subscription_api(
    subscription_id: str,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    subscription = _subscription_or_404(db, subscription_id)
    try:
        subscription = platform_admin.cancel_subscription(
            db, subscription, actor=_actor(context)
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "subscription": platform_admin.serialize_subscription(db, subscription)
    }


@router.get("/invoices")
def list_invoices_api(
    tenant_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    try:
        rows = platform_admin.list_invoices(db, tenant_id=tenant_id, status=status)
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "items": [platform_admin.serialize_invoice(db, row) for row in rows],
        "total": len(rows),
    }


@router.post("/invoices", status_code=201)
def create_invoice_api(
    payload: InvoiceIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    try:
        invoice = platform_admin.create_invoice(
            db, actor=_actor(context), **payload.model_dump()
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {"invoice": platform_admin.serialize_invoice(db, invoice)}


@router.post("/invoices/{invoice_id}/pay")
def pay_invoice_api(
    invoice_id: str,
    payload: InvoicePayIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    invoice = _invoice_or_404(db, invoice_id)
    try:
        invoice, payment = platform_admin.mark_invoice_paid(
            db, invoice, actor=_actor(context), **payload.model_dump()
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "invoice": platform_admin.serialize_invoice(db, invoice),
        "payment": platform_admin.serialize_payment(db, payment),
    }


@router.post("/invoices/{invoice_id}/void")
def void_invoice_api(
    invoice_id: str,
    payload: InvoiceVoidIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    invoice = _invoice_or_404(db, invoice_id)
    try:
        invoice = platform_admin.void_invoice(
            db, invoice, reason=payload.reason, actor=_actor(context)
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {"invoice": platform_admin.serialize_invoice(db, invoice)}


@router.get("/payments")
def list_payments_api(
    tenant_id: str | None = Query(default=None),
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    rows = platform_admin.list_payments(db, tenant_id=tenant_id)
    return {
        "items": [platform_admin.serialize_payment(db, row) for row in rows],
        "total": len(rows),
    }


@router.get("/licenses")
def list_licenses_api(
    tenant_id: str | None = Query(default=None),
    state: str | None = Query(default=None),
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    try:
        rows = platform_admin.list_licenses(
            db, tenant_id=tenant_id, state=state
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "items": [platform_admin.serialize_license(db, row) for row in rows],
        "total": len(rows),
    }


@router.post("/licenses", status_code=201)
def issue_license_api(
    payload: LicenseIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    try:
        license, key, secret = platform_admin.issue_license(
            db, actor=_actor(context), **payload.model_dump()
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "license": platform_admin.serialize_license(db, license),
        "key": key,
        "secret": secret,
    }


@router.post("/licenses/{license_id}/renew")
def renew_license_api(
    license_id: str,
    payload: LicenseRenewIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    license = _license_or_404(db, license_id)
    try:
        license, key, secret = platform_admin.renew_license(
            db, license, expires_at=payload.expires_at, actor=_actor(context)
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "license": platform_admin.serialize_license(db, license),
        "key": key,
        "secret": secret,
    }


@router.post("/licenses/{license_id}/revoke")
def revoke_license_api(
    license_id: str,
    payload: LicenseRevokeIn,
    request: Request,
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    _csrf(request, context)
    license = _license_or_404(db, license_id)
    try:
        license = platform_admin.revoke_license(
            db, license, reason=payload.reason, actor=_actor(context)
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {"license": platform_admin.serialize_license(db, license)}


@router.get("/usage")
def usage_api(
    month: str | None = Query(default=None, pattern=MONTH_PATTERN),
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    try:
        rows = platform_admin.usage_summary(db, month=month)
    except platform_admin.AdminError as err:
        _raise(err)
    return {"items": rows, "total": len(rows)}


@router.get("/audit")
def audit_api(
    entity: str | None = Query(default=None),
    action: str | None = Query(default=None),
    tenant_id: str | None = Query(default=None),
    limit: int = Query(default=100),
    context: web.AuthContext = Depends(superadmin_api),
    db: Session = Depends(get_db),
):
    try:
        rows = platform_admin.list_audit(
            db,
            entity=entity,
            action=action,
            tenant_id=tenant_id,
            limit=limit,
        )
    except platform_admin.AdminError as err:
        _raise(err)
    return {
        "items": [platform_admin.serialize_audit(row) for row in rows],
        "total": len(rows),
    }
