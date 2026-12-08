"""HTML-страницы платформенной админки (Фаза 6).

Все страницы — только для `users.is_superadmin`; tenant-роли получают
403 с записью в аудит. Формы используют cookie-сессию и CSRF; действия
делегируются в `platform_admin`, где пишется аудит. Ключ лицензии
показывается только в ответе на POST выпуска/продления и никогда —
при повторном GET.
"""
from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal, DecimalException

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, models, platform_admin, web
from .db import get_db

router = APIRouter()

PLAN_PERIOD_LABELS = {"month": "в месяц", "once": "разово"}
TENANT_STATUS_LABELS = {
    "active": "Активна",
    "suspended": "Приостановлена",
    "archived": "Архив",
}
LICENSE_STATE_LABELS = {
    "active": "Активна",
    "grace": "Грейс",
    "expired": "Истекла",
    "revoked": "Отозвана",
}
INVOICE_STATUS_LABELS = {
    "issued": "Выставлен",
    "overdue": "Просрочен",
    "paid": "Оплачен",
    "void": "Аннулирован",
}
INVOICE_FILTER_LABELS = {
    "issued": "Выставлен",
    "overdue": "Просрочен",
    "paid": "Оплачен",
    "void": "Аннулирован",
}


def _actor(context: web.AuthContext) -> str:
    return f"user:{context.user.user_id}"


def require_admin_page(
    request: Request, db: Session = Depends(get_db)
) -> web.AuthContext:
    context = web.require_page(request, db)
    if not context.is_superadmin:
        audit.record(
            db,
            actor=_actor(context),
            entity="admin_page",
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


def _to_cents(value: str) -> int:
    try:
        parsed = Decimal((value or "").replace(",", ".").strip())
    except (DecimalException, ValueError):
        return 0
    if not parsed.is_finite():
        return 0
    try:
        return int(
            (parsed * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
    except (DecimalException, ValueError, OverflowError):
        return 0


def _error_text(err: platform_admin.AdminError) -> str:
    return err.message


def _companies_context(db: Session, *, status: str | None, q: str) -> dict:
    companies = platform_admin.list_tenants(db, status=status or None, q=q)
    return {
        "active_section": "companies",
        "companies": [
            platform_admin.serialize_tenant(db, tenant) for tenant in companies
        ],
        "status": status or "",
        "q": q,
        "status_options": TENANT_STATUS_LABELS,
        "license_labels": LICENSE_STATE_LABELS,
        "overview": platform_admin.overview(db),
    }


def _company_context(db: Session, tenant: models.Tenant) -> dict:
    plans = [
        plan
        for plan in platform_admin.list_plans(db, include_archived=False)
        if plan.status == "active"
    ]
    subscription = platform_admin.serialize_tenant(db, tenant)["active_subscription"]
    invoices = [
        platform_admin.serialize_invoice(db, row)
        for row in platform_admin.list_invoices(db, tenant_id=tenant.tenant_id)
    ]
    licenses = [
        platform_admin.serialize_license(db, row)
        for row in platform_admin.list_licenses(db, tenant_id=tenant.tenant_id)
    ]
    memberships = db.execute(
        select(models.TenantMembership, models.User)
        .join(models.User, models.User.user_id == models.TenantMembership.user_id)
        .where(models.TenantMembership.tenant_id == tenant.tenant_id)
        .order_by(models.User.name, models.User.email)
    ).all()
    current_license = platform_admin.current_license(db, tenant.tenant_id)
    return {
        "active_section": "companies",
        "company": platform_admin.serialize_tenant(db, tenant),
        "company_obj": tenant,
        "plans": plans,
        "subscription": subscription,
        "invoices": invoices,
        "licenses": licenses,
        "memberships": [
            {"membership": membership, "user": user}
            for membership, user in memberships
        ],
        "period_labels": PLAN_PERIOD_LABELS,
        "status_labels": TENANT_STATUS_LABELS,
        "license_labels": LICENSE_STATE_LABELS,
        "invoice_labels": INVOICE_STATUS_LABELS,
        "current_license_id": (
            current_license.license_id if current_license is not None else None
        ),
        "issued_license": None,
        "error": None,
    }


@router.get("/app/companies", include_in_schema=False)
def companies_page(
    request: Request,
    status: str = "",
    q: str = "",
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    try:
        data = _companies_context(db, status=status, q=q)
    except platform_admin.AdminError as err:
        data = _companies_context(db, status="", q=q)
        data["error"] = _error_text(err)
        return web.render(
            request, "companies.html", data, status_code=err.status,
            auth_context=context,
        )
    return web.render(request, "companies.html", data, auth_context=context)


@router.post("/app/companies", include_in_schema=False)
def create_company_page(
    request: Request,
    tenant_id: str = Form(default=""),
    name: str = Form(default=""),
    status: str = Form(default="active"),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    try:
        tenant = platform_admin.create_tenant(
            db,
            tenant_id=tenant_id.strip(),
            name=name,
            status=status,
            actor=_actor(context),
        )
    except platform_admin.AdminError as err:
        data = _companies_context(db, status="", q="")
        data["error"] = _error_text(err)
        return web.render(
            request, "companies.html", data, status_code=err.status,
            auth_context=context,
        )
    return RedirectResponse(f"/app/companies/{tenant.tenant_id}", status_code=303)


@router.get("/app/companies/{tenant_id}", include_in_schema=False)
def company_page(
    tenant_id: str,
    request: Request,
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "Компания не найдена")
    return web.render(
        request, "company.html", _company_context(db, tenant),
        auth_context=context,
    )


@router.post("/app/companies/{tenant_id}/profile", include_in_schema=False)
def update_company_page(
    tenant_id: str,
    request: Request,
    name: str = Form(default=""),
    status: str = Form(default="active"),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "Компания не найдена")
    try:
        platform_admin.update_tenant(
            db, tenant, name=name, status=status, actor=_actor(context)
        )
    except platform_admin.AdminError as err:
        data = _company_context(db, tenant)
        data["error"] = _error_text(err)
        return web.render(
            request, "company.html", data, status_code=err.status,
            auth_context=context,
        )
    return RedirectResponse(f"/app/companies/{tenant.tenant_id}", status_code=303)


@router.post("/app/companies/{tenant_id}/subscription", include_in_schema=False)
def set_subscription_page(
    tenant_id: str,
    request: Request,
    plan_id: str = Form(default=""),
    period_start: str = Form(default=""),
    period_end: str = Form(default=""),
    seats: str = Form(default="1"),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "Компания не найдена")
    try:
        platform_admin.set_subscription(
            db,
            tenant_id=tenant_id,
            plan_id=plan_id,
            period_start=period_start,
            period_end=period_end,
            seats=int(seats or 0),
            actor=_actor(context),
        )
    except (platform_admin.AdminError, ValueError) as err:
        admin_err = (
            err
            if isinstance(err, platform_admin.AdminError)
            else platform_admin.AdminError("seats_invalid", "Мест: целое число", 422)
        )
        data = _company_context(db, tenant)
        data["error"] = _error_text(admin_err)
        return web.render(
            request, "company.html", data, status_code=admin_err.status,
            auth_context=context,
        )
    return RedirectResponse(f"/app/companies/{tenant.tenant_id}", status_code=303)


@router.post("/app/companies/{tenant_id}/invoices", include_in_schema=False)
def create_invoice_page(
    tenant_id: str,
    request: Request,
    subscription_id: str = Form(default=""),
    amount_rub: str = Form(default=""),
    due_at: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "Компания не найдена")
    amount_cents = _to_cents(amount_rub) if amount_rub.strip() else None
    try:
        platform_admin.create_invoice(
            db,
            tenant_id=tenant_id,
            subscription_id=subscription_id or None,
            amount_cents=amount_cents,
            due_at=due_at,
            actor=_actor(context),
        )
    except platform_admin.AdminError as err:
        data = _company_context(db, tenant)
        data["error"] = _error_text(err)
        return web.render(
            request, "company.html", data, status_code=err.status,
            auth_context=context,
        )
    return RedirectResponse(f"/app/companies/{tenant.tenant_id}", status_code=303)


@router.post(
    "/app/companies/{tenant_id}/invoices/{invoice_id}/pay",
    include_in_schema=False,
)
def pay_invoice_page(
    tenant_id: str,
    invoice_id: str,
    request: Request,
    method: str = Form(default=""),
    reference: str = Form(default=""),
    comment: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    tenant = db.get(models.Tenant, tenant_id)
    invoice = db.get(models.Invoice, invoice_id)
    if tenant is None or invoice is None or invoice.tenant_id != tenant_id:
        raise HTTPException(404, "Счёт не найден")
    try:
        platform_admin.mark_invoice_paid(
            db, invoice, method=method, reference=reference, comment=comment,
            actor=_actor(context),
        )
    except platform_admin.AdminError as err:
        data = _company_context(db, tenant)
        data["error"] = _error_text(err)
        return web.render(
            request, "company.html", data, status_code=err.status,
            auth_context=context,
        )
    return RedirectResponse(f"/app/companies/{tenant.tenant_id}", status_code=303)


@router.post(
    "/app/companies/{tenant_id}/invoices/{invoice_id}/void",
    include_in_schema=False,
)
def void_invoice_page(
    tenant_id: str,
    invoice_id: str,
    request: Request,
    reason: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    tenant = db.get(models.Tenant, tenant_id)
    invoice = db.get(models.Invoice, invoice_id)
    if tenant is None or invoice is None or invoice.tenant_id != tenant_id:
        raise HTTPException(404, "Счёт не найден")
    try:
        platform_admin.void_invoice(
            db, invoice, reason=reason, actor=_actor(context)
        )
    except platform_admin.AdminError as err:
        data = _company_context(db, tenant)
        data["error"] = _error_text(err)
        return web.render(
            request, "company.html", data, status_code=err.status,
            auth_context=context,
        )
    return RedirectResponse(f"/app/companies/{tenant.tenant_id}", status_code=303)


@router.post("/app/companies/{tenant_id}/licenses", include_in_schema=False)
def issue_license_page(
    tenant_id: str,
    request: Request,
    edition: str = Form(default=""),
    expires_at: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(404, "Компания не найдена")
    try:
        license, key, secret = platform_admin.issue_license(
            db, tenant_id=tenant_id, edition=edition, expires_at=expires_at,
            actor=_actor(context),
        )
    except platform_admin.AdminError as err:
        data = _company_context(db, tenant)
        data["error"] = _error_text(err)
        return web.render(
            request, "company.html", data, status_code=err.status,
            auth_context=context,
        )
    data = _company_context(db, tenant)
    data["issued_license"] = {
        "license": platform_admin.serialize_license(db, license),
        "key": key,
        "secret": secret,
    }
    return web.render(request, "company.html", data, auth_context=context)


@router.post(
    "/app/companies/{tenant_id}/licenses/{license_id}/renew",
    include_in_schema=False,
)
def renew_license_page(
    tenant_id: str,
    license_id: str,
    request: Request,
    expires_at: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    tenant = db.get(models.Tenant, tenant_id)
    license = db.get(models.License, license_id)
    if tenant is None or license is None or license.tenant_id != tenant_id:
        raise HTTPException(404, "Лицензия не найдена")
    try:
        license, key, secret = platform_admin.renew_license(
            db, license, expires_at=expires_at, actor=_actor(context)
        )
    except platform_admin.AdminError as err:
        data = _company_context(db, tenant)
        data["error"] = _error_text(err)
        return web.render(
            request, "company.html", data, status_code=err.status,
            auth_context=context,
        )
    data = _company_context(db, tenant)
    data["issued_license"] = {
        "license": platform_admin.serialize_license(db, license),
        "key": key,
        "secret": secret,
    }
    return web.render(request, "company.html", data, auth_context=context)


@router.post(
    "/app/companies/{tenant_id}/licenses/{license_id}/revoke",
    include_in_schema=False,
)
def revoke_license_page(
    tenant_id: str,
    license_id: str,
    request: Request,
    reason: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    tenant = db.get(models.Tenant, tenant_id)
    license = db.get(models.License, license_id)
    if tenant is None or license is None or license.tenant_id != tenant_id:
        raise HTTPException(404, "Лицензия не найдена")
    try:
        platform_admin.revoke_license(
            db, license, reason=reason, actor=_actor(context)
        )
    except platform_admin.AdminError as err:
        data = _company_context(db, tenant)
        data["error"] = _error_text(err)
        return web.render(
            request, "company.html", data, status_code=err.status,
            auth_context=context,
        )
    return RedirectResponse(f"/app/companies/{tenant.tenant_id}", status_code=303)



def _parse_features(value: str) -> dict:
    text = (value or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as err:
        raise platform_admin.AdminError(
            "features_invalid", "features должен быть JSON-объектом", 422
        ) from err
    if not isinstance(parsed, dict):
        raise platform_admin.AdminError(
            "features_invalid", "features должен быть JSON-объектом", 422
        )
    return parsed


def _plans_context(db: Session) -> dict:
    plans = platform_admin.list_plans(db, include_archived=True)
    return {
        "active_section": "plans",
        "plans": [platform_admin.serialize_plan(row) for row in plans],
        "period_labels": PLAN_PERIOD_LABELS,
        "error": None,
    }


@router.get("/app/plans", include_in_schema=False)
def plans_page(
    request: Request,
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    return web.render(
        request, "plans.html", _plans_context(db), auth_context=context
    )


@router.post("/app/plans", include_in_schema=False)
def create_plan_page(
    request: Request,
    code: str = Form(default=""),
    name: str = Form(default=""),
    price_rub: str = Form(default=""),
    period: str = Form(default="month"),
    max_projects: str = Form(default=""),
    max_people: str = Form(default=""),
    features: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    try:
        platform_admin.create_plan(
            db,
            code=code.strip(),
            name=name,
            price_cents=_to_cents(price_rub),
            period=period,
            max_projects=int(max_projects) if max_projects.strip() else None,
            max_people=int(max_people) if max_people.strip() else None,
            features=_parse_features(features),
            actor=_actor(context),
        )
    except (platform_admin.AdminError, ValueError) as err:
        admin_err = (
            err
            if isinstance(err, platform_admin.AdminError)
            else platform_admin.AdminError("plan_limit_invalid", "Лимиты: целые числа", 422)
        )
        data = _plans_context(db)
        data["error"] = _error_text(admin_err)
        return web.render(
            request, "plans.html", data, status_code=admin_err.status,
            auth_context=context,
        )
    return RedirectResponse("/app/plans", status_code=303)


@router.post("/app/plans/{plan_id}", include_in_schema=False)
def update_plan_page(
    plan_id: str,
    request: Request,
    name: str = Form(default=""),
    price_rub: str = Form(default=""),
    period: str = Form(default="month"),
    max_projects: str = Form(default=""),
    max_people: str = Form(default=""),
    features: str = Form(default=""),
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    plan = db.get(models.Plan, plan_id)
    if plan is None:
        raise HTTPException(404, "Тариф не найден")
    try:
        platform_admin.update_plan(
            db,
            plan,
            name=name,
            price_cents=_to_cents(price_rub),
            period=period,
            max_projects=int(max_projects) if max_projects.strip() else None,
            max_people=int(max_people) if max_people.strip() else None,
            features=_parse_features(features),
            actor=_actor(context),
        )
    except (platform_admin.AdminError, ValueError) as err:
        admin_err = (
            err
            if isinstance(err, platform_admin.AdminError)
            else platform_admin.AdminError("plan_limit_invalid", "Лимиты: целые числа", 422)
        )
        data = _plans_context(db)
        data["error"] = _error_text(admin_err)
        return web.render(
            request, "plans.html", data, status_code=admin_err.status,
            auth_context=context,
        )
    return RedirectResponse("/app/plans", status_code=303)


@router.post("/app/plans/{plan_id}/archive", include_in_schema=False)
def archive_plan_page(
    plan_id: str,
    request: Request,
    csrf_token: str = Form(default=""),
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token, context.session)
    plan = db.get(models.Plan, plan_id)
    if plan is None:
        raise HTTPException(404, "Тариф не найден")
    try:
        platform_admin.archive_plan(db, plan, actor=_actor(context))
    except platform_admin.AdminError as err:
        data = _plans_context(db)
        data["error"] = _error_text(err)
        return web.render(
            request, "plans.html", data, status_code=err.status,
            auth_context=context,
        )
    return RedirectResponse("/app/plans", status_code=303)


def admin_payments_page(
    request: Request,
    *,
    context: web.AuthContext,
    db: Session,
    tenant_id: str = "",
    status: str = "",
):
    error: str | None = None
    status_code = 200
    try:
        tenants = platform_admin.list_tenants(db)
        if status == "overdue":
            invoices = [
                row
                for row in platform_admin.list_invoices(
                    db, tenant_id=tenant_id or None, status="issued"
                )
                if platform_admin.invoice_display_status(row) == "overdue"
            ]
        else:
            invoices = platform_admin.list_invoices(
                db, tenant_id=tenant_id or None, status=status or None
            )
        payments = platform_admin.list_payments(
            db, tenant_id=tenant_id or None
        )
    except platform_admin.AdminError as err:
        tenants = platform_admin.list_tenants(db)
        invoices = []
        payments = []
        error = _error_text(err)
        status_code = err.status
    data = {
        "active_section": "payments",
        "tenants": tenants,
        "tenant_id": tenant_id,
        "status": status,
        "invoice_labels": INVOICE_STATUS_LABELS,
        "invoice_filter_labels": INVOICE_FILTER_LABELS,
        "invoices": [
            platform_admin.serialize_invoice(db, row) for row in invoices
        ],
        "payments": [
            platform_admin.serialize_payment(db, row) for row in payments
        ],
        "error": error,
    }
    return web.render(
        request, "admin_payments.html", data, status_code=status_code,
        auth_context=context,
    )


@router.get("/app/licenses", include_in_schema=False)
def licenses_page(
    request: Request,
    tenant_id: str = "",
    state: str = "",
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    tenants = platform_admin.list_tenants(db)
    error: str | None = None
    status_code = 200
    try:
        licenses = platform_admin.list_licenses(
            db, tenant_id=tenant_id or None, state=state or None
        )
    except platform_admin.AdminError as err:
        licenses = []
        error = _error_text(err)
        status_code = err.status
    return web.render(
        request,
        "licenses.html",
        {
            "active_section": "licenses",
            "tenants": tenants,
            "tenant_id": tenant_id,
            "state": state,
            "state_labels": LICENSE_STATE_LABELS,
            "licenses": [
                platform_admin.serialize_license(db, row) for row in licenses
            ],
            "error": error,
        },
        status_code=status_code,
        auth_context=context,
    )


@router.get("/app/usage", include_in_schema=False)
def usage_page(
    request: Request,
    month: str = "",
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    error: str | None = None
    status_code = 200
    try:
        rows = platform_admin.usage_summary(db, month=month or None)
    except platform_admin.AdminError as err:
        rows = []
        error = _error_text(err)
        status_code = err.status
    return web.render(
        request,
        "usage.html",
        {
            "active_section": "usage",
            "month": month,
            "rows": rows,
            "error": error,
        },
        status_code=status_code,
        auth_context=context,
    )


@router.get("/app/audit", include_in_schema=False)
def audit_page(
    request: Request,
    entity: str = "",
    action: str = "",
    tenant_id: str = "",
    limit: int = 100,
    context: web.AuthContext = Depends(require_admin_page),
    db: Session = Depends(get_db),
):
    tenants = platform_admin.list_tenants(db)
    error: str | None = None
    status_code = 200
    try:
        entries = platform_admin.list_audit(
            db,
            entity=entity or None,
            action=action or None,
            tenant_id=tenant_id or None,
            limit=limit,
        )
    except platform_admin.AdminError as err:
        entries = []
        error = _error_text(err)
        status_code = err.status
    return web.render(
        request,
        "audit.html",
        {
            "active_section": "audit",
            "tenants": tenants,
            "entity": entity,
            "action": action,
            "tenant_id": tenant_id,
            "limit": limit,
            "entries": [platform_admin.serialize_audit(row) for row in entries],
            "error": error,
        },
        status_code=status_code,
        auth_context=context,
    )

