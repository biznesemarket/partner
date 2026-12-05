"""Маршруты входа и приглашений: `/auth/*` и публичные страницы `/app/*`.

Формы — обычный POST (Jinja2 + HTMX-совместимые), без токенов в URL.
Сессия ставится httpOnly-cookie после успешного входа/принятия приглашения.
"""
from __future__ import annotations

from urllib.parse import quote, urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, auth, models, notify, web
from .config import settings
from .db import get_db

router = APIRouter()


def _safe_next(value: str | None) -> str:
    if not value:
        return "/app"
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return "/app"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or "\\" in value:
        return "/app"
    if not parts.path.startswith("/") or parts.path.startswith("//"):
        return "/app"
    return "/" + value[1:]


def _login_page(
    request: Request,
    csrf_token: str,
    *,
    error: str | None = None,
    notice: str | None = None,
    email: str = "",
    next_url: str = "/app",
    status_code: int = 200,
):
    return web.render(
        request,
        "login.html",
        {
            "error": error,
            "notice": notice,
            "email": email,
            "next_url": next_url,
        },
        status_code=status_code,
        csrf_token=csrf_token,
    )


@router.get("/app/login", include_in_schema=False)
def login_page(
    request: Request,
    next: str = Query(default="/app"),
    reset: int = Query(default=0),
    invited: int = Query(default=0),
    db: Session = Depends(get_db),
):
    if web.get_auth(request, db) is not None:
        return RedirectResponse("/app", status_code=303)
    notice = None
    if reset:
        notice = "Пароль обновлён. Войдите с новым паролем."
    elif invited:
        notice = "Приглашение принято. Войдите со своим паролем."
    csrf = auth.new_token(24)
    response = _login_page(
        request,
        csrf,
        notice=notice,
        next_url=_safe_next(next),
    )
    web.set_csrf_cookie(response, csrf)
    return response


@router.post("/auth/login", tags=["auth"])
def login(
    request: Request,
    email: str = Form(default=""),
    password: str = Form(default=""),
    csrf_token: str = Form(default=""),
    next: str = Form(default="/app"),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token)
    normalized = auth.normalize_email(email)
    ip = web.client_ip(request)
    target = _safe_next(next)
    if auth.login_blocked(ip, normalized):
        response = _login_page(
            request,
            request.cookies.get(auth.CSRF_COOKIE, ""),
            error="Слишком много попыток входа. Попробуйте позже.",
            email=normalized,
            next_url=target,
            status_code=429,
        )
        return response

    user = db.scalars(
        select(models.User).where(models.User.email == normalized)
    ).first()
    stored_hash = (
        user.password_hash if user is not None else auth.DUMMY_PASSWORD_HASH
    )
    password_ok = auth.verify_password(password, stored_hash)
    if user is None or user.status != "active" or not password_ok:
        auth.record_login_failure(ip, normalized)
        audit.record(
            db,
            actor=f"email:{normalized}",
            entity="auth",
            entity_id="login",
            action="login.failed",
            new_value={"email": normalized},
            meta={"ip": ip},
        )
        return _login_page(
            request,
            request.cookies.get(auth.CSRF_COOKIE, ""),
            error="Неверная почта или пароль.",
            email=normalized,
            next_url=target,
            status_code=401,
        )

    auth.clear_login_failures(ip, normalized)
    user.last_login_at = auth.now_iso()
    memberships = auth.active_memberships(db, user.user_id)
    active_tenant_id = (
        memberships[0].tenant.tenant_id if memberships else None
    )
    raw, session = auth.create_session(
        db,
        user,
        ip=ip,
        user_agent=request.headers.get("user-agent"),
        active_tenant_id=active_tenant_id,
    )
    audit.record(
        db,
        actor=f"user:{user.user_id}",
        entity="auth",
        entity_id="login",
        action="login.success",
        tenant_id=active_tenant_id,
        meta={"ip": ip},
    )
    response = RedirectResponse(target, status_code=303)
    web.set_session_cookie(response, raw)
    web.set_csrf_cookie(response, session.csrf_token)
    return response


@router.post("/auth/logout", tags=["auth"])
def logout(
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    context = web.get_auth(request, db)
    if context is None:
        response = RedirectResponse("/app/login", status_code=303)
        web.clear_auth_cookies(response)
        return response
    web.require_csrf(request, csrf_token, context.session)
    auth.revoke_session(db, context.session)
    audit.record(
        db,
        actor=f"user:{context.user.user_id}",
        entity="auth",
        entity_id="logout",
        action="logout",
        tenant_id=context.session.active_tenant_id,
    )
    response = RedirectResponse("/app/login", status_code=303)
    web.clear_auth_cookies(response)
    return response


@router.get("/auth/me", tags=["auth"])
def me(context: web.AuthContext = Depends(web.require_api_auth)):
    return {
        "user": {
            "user_id": context.user.user_id,
            "email": context.user.email,
            "name": context.user.name,
            "locale": context.user.locale,
            "timezone": context.user.timezone,
            "is_superadmin": context.is_superadmin,
        },
        "role": context.role,
        "active_tenant_id": context.session.active_tenant_id,
        "active_tenant": (
            {
                "tenant_id": context.tenant.tenant_id,
                "name": context.tenant.name,
            }
            if context.tenant
            else None
        ),
        "memberships": [
            {
                "tenant_id": view.tenant.tenant_id,
                "tenant_name": view.tenant.name,
                "role": view.membership.role,
            }
            for view in context.memberships
        ],
    }


def _invitation_context(
    db: Session, invitation: models.Invitation | None
) -> dict:
    if invitation is None:
        return {}
    tenant = db.get(models.Tenant, invitation.tenant_id)
    existing = db.scalars(
        select(models.User).where(models.User.email == invitation.email)
    ).first()
    return {
        "tenant": tenant,
        "role_label": auth.ROLE_LABELS.get(invitation.role, invitation.role),
        "account_exists": existing is not None,
    }


@router.get("/app/invitations/{token}", include_in_schema=False)
def invitation_page(
    token: str, request: Request, db: Session = Depends(get_db)
):
    csrf = auth.new_token(24)
    try:
        invitation = auth.find_invitation(db, token)
    except auth.AuthError as err:
        response = web.render(
            request,
            "invitation_accept.html",
            {"invitation": None, "error": err.message},
            status_code=err.status,
            csrf_token=csrf,
        )
        web.set_csrf_cookie(response, csrf)
        return response
    context = _invitation_context(db, invitation)
    response = web.render(
        request,
        "invitation_accept.html",
        {
            "invitation": invitation,
            "raw_token": token,
            "name": "",
            "password_min": settings.auth_password_min_length,
            "error": None,
            **context,
        },
        csrf_token=csrf,
    )
    web.set_csrf_cookie(response, csrf)
    return response


@router.post("/auth/invitations/accept", tags=["auth"])
def accept_invitation(
    request: Request,
    token: str = Form(default=""),
    name: str = Form(default=""),
    password: str = Form(default=""),
    password_confirm: str = Form(default=""),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token)
    current_csrf = request.cookies.get(auth.CSRF_COOKIE, "")
    try:
        invitation = auth.find_invitation(db, token)
    except auth.AuthError as err:
        return web.render(
            request,
            "invitation_accept.html",
            {"invitation": None, "error": err.message},
            status_code=err.status,
            csrf_token=current_csrf,
        )
    context = _invitation_context(db, invitation)
    if password != password_confirm and not context.get("account_exists"):
        return web.render(
            request,
            "invitation_accept.html",
            {
                "invitation": invitation,
                "raw_token": token,
                "name": name,
                "password_min": settings.auth_password_min_length,
                "error": "Пароли не совпадают.",
                **context,
            },
            status_code=400,
            csrf_token=current_csrf,
        )
    try:
        user, created = auth.accept_invitation(
            db,
            invitation,
            name=name,
            password=password or None,
        )
    except auth.AuthError as err:
        return web.render(
            request,
            "invitation_accept.html",
            {
                "invitation": invitation,
                "raw_token": token,
                "name": name,
                "password_min": settings.auth_password_min_length,
                "error": err.message,
                **context,
            },
            status_code=err.status,
            csrf_token=current_csrf,
        )
    audit.record(
        db,
        actor=f"user:{user.user_id}",
        entity="invitation",
        entity_id=invitation.invitation_id,
        action="invitation.accepted",
        tenant_id=invitation.tenant_id,
        new_value={"role": invitation.role, "created_user": created},
    )
    if not created:
        response = RedirectResponse("/app/login?invited=1", status_code=303)
        web.clear_auth_cookies(response)
        return response
    raw, session = auth.create_session(
        db,
        user,
        ip=web.client_ip(request),
        user_agent=request.headers.get("user-agent"),
        active_tenant_id=invitation.tenant_id,
    )
    response = RedirectResponse("/app", status_code=303)
    web.set_session_cookie(response, raw)
    web.set_csrf_cookie(response, session.csrf_token)
    return response


@router.get("/app/password/forgot", include_in_schema=False)
def password_forgot_page(request: Request, sent: int = Query(default=0)):
    csrf = auth.new_token(24)
    response = web.render(
        request,
        "password_forgot.html",
        {
            "notice": (
                "Если почта есть в системе, ссылка для сброса отправлена."
                if sent
                else None
            ),
            "email": "",
        },
        csrf_token=csrf,
    )
    web.set_csrf_cookie(response, csrf)
    return response


def _reset_link(raw_token: str) -> str:
    path = f"/app/password/reset?token={quote(raw_token, safe='')}"
    base = settings.public_base_url.rstrip("/")
    return f"{base}{path}" if base else path


def _deliver_reset_email(engine, notification_id: str) -> None:
    """Фоновая доставка ссылки. Сырой токен не остается в БД после попытки."""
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


@router.post("/auth/password/forgot", tags=["auth"])
def password_forgot(
    request: Request,
    background_tasks: BackgroundTasks,
    email: str = Form(default=""),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token)
    normalized = auth.normalize_email(email)
    ip = web.client_ip(request)
    if auth.rate_limited("forgot", ip, normalized):
        return RedirectResponse("/app/password/forgot?sent=1", status_code=303)
    auth.record_rate_event("forgot", ip, normalized)
    user = None
    if auth.valid_email(normalized):
        user = db.scalars(
            select(models.User).where(models.User.email == normalized)
        ).first()
    if user is not None and user.status == "active":
        raw = auth.create_password_reset(db, user)
        notification_id = notify.queue(
            db,
            kind="auth_password_reset",
            recipient=user.email,
            payload={"user_id": user.user_id},
            text=(
                "Партнер: сброс пароля\n"
                f"Ссылка действует {settings.reset_ttl_minutes} мин.: "
                f"{_reset_link(raw)}"
            ),
        )
        background_tasks.add_task(
            _deliver_reset_email, db.get_bind(), notification_id
        )
    return RedirectResponse("/app/password/forgot?sent=1", status_code=303)


@router.get("/app/password/reset", include_in_schema=False)
def password_reset_page(
    request: Request,
    token: str = Query(default=""),
    db: Session = Depends(get_db),
):
    csrf = auth.new_token(24)
    valid = auth.find_password_reset(db, token) is not None
    response = web.render(
        request,
        "password_reset.html",
        {
            "valid": valid,
            "raw_token": token,
            "password_min": settings.auth_password_min_length,
            "error": (
                None
                if valid
                else "Ссылка недействительна или истекла. Запросите новую."
            ),
        },
        status_code=200 if valid else 410,
        csrf_token=csrf,
    )
    web.set_csrf_cookie(response, csrf)
    return response


@router.post("/auth/password/reset", tags=["auth"])
def password_reset(
    request: Request,
    token: str = Form(default=""),
    password: str = Form(default=""),
    password_confirm: str = Form(default=""),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),
):
    web.require_csrf(request, csrf_token)
    current_csrf = request.cookies.get(auth.CSRF_COOKIE, "")
    if password != password_confirm:
        return web.render(
            request,
            "password_reset.html",
            {
                "valid": True,
                "raw_token": token,
                "password_min": settings.auth_password_min_length,
                "error": "Пароли не совпадают.",
            },
            status_code=400,
            csrf_token=current_csrf,
        )
    try:
        user = auth.consume_password_reset(db, token, password)
    except auth.AuthError as err:
        return web.render(
            request,
            "password_reset.html",
            {
                "valid": True,
                "raw_token": token,
                "password_min": settings.auth_password_min_length,
                "error": err.message,
            },
            status_code=400,
            csrf_token=current_csrf,
        )
    if user is None:
        return web.render(
            request,
            "password_reset.html",
            {
                "valid": False,
                "raw_token": token,
                "password_min": settings.auth_password_min_length,
                "error": "Ссылка недействительна или истекла. Запросите новую.",
            },
            status_code=410,
            csrf_token=current_csrf,
        )
    audit.record(
        db,
        actor=f"user:{user.user_id}",
        entity="auth",
        entity_id="password",
        action="password.reset",
        meta={"email": user.email},
    )
    return RedirectResponse("/app/login?reset=1", status_code=303)
