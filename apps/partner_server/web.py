"""Веб-слой кабинетов: Jinja2, контекст пользователя, CSRF и cookie.

Маршруты только читают контекст отсюда; правила ролей — в `auth.py`.
CSRF: double-submit cookie для страниц до входа + `user_sessions.csrf_token`
для авторизованных мутаций. Cookie сессии — HttpOnly, SameSite=Lax.
"""
from __future__ import annotations

import hmac
import pathlib
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from . import auth, models
from .config import settings
from .db import get_db

BASE_DIR = pathlib.Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _initial(value: str | None) -> str:
    return (value or "?").strip()[:1].upper()


def _rub(value) -> str:
    """Рубли из уже рублёвой суммы: 10000000 -> «10 000 000 ₽»."""
    try:
        rubles = int(round(float(value)))
    except (TypeError, ValueError):
        return "—"
    return f"{rubles:,}".replace(",", " ") + " ₽"


def _rub_cents(value) -> str:
    """Рубли из копеек: 50000 -> «500 ₽»."""
    try:
        cents = int(value)
    except (TypeError, ValueError):
        return "—"
    return _rub(cents / 100)


def _pct(value) -> str:
    """Проценты без лишних нулей: 0.0 -> «0 %», 12.5 -> «12,5 %»."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    text = (
        str(int(number))
        if number.is_integer()
        else f"{number:g}".replace(".", ",")
    )
    return f"{text} %"


def _num(value) -> str:
    """Число без лишних нулей: 16.0 -> «16», 12.5 -> «12.5»."""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return "—"


def _pct4(value) -> str:
    """Проценты ровно с 4 знаками после запятой: 0.045 -> «0,0450 %»."""
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return "—"
    if not number.is_finite():
        return "—"
    return f"{number.quantize(Decimal('0.0001'))}".replace(".", ",") + " %"


def _date(value) -> str:
    """Дата из ISO-строки без времени: «2026-12-04T…» -> «2026-12-04»."""
    if not value:
        return "—"
    return str(value)[:10]


templates.env.filters["initial"] = _initial
templates.env.filters["rub"] = _rub
templates.env.filters["rub_cents"] = _rub_cents
templates.env.filters["pct"] = _pct
templates.env.filters["pct4"] = _pct4
templates.env.filters["num"] = _num
templates.env.filters["date"] = _date


@dataclass(frozen=True)
class AuthContext:
    user: models.User
    session: models.UserSession
    memberships: list[auth.MembershipView]
    tenant: models.Tenant | None
    membership: models.TenantMembership | None

    @property
    def is_superadmin(self) -> bool:
        return bool(self.user.is_superadmin)

    @property
    def role(self) -> str | None:
        if self.is_superadmin:
            return "superadmin"
        return self.membership.role if self.membership else None

    @property
    def role_label(self) -> str:
        return auth.ROLE_LABELS.get(self.role or "", "Без роли")


def client_ip(request: Request) -> str:
    if settings.trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for", "")
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            # Последний хоп добавлен ближайшим прокси; первые мог подставить клиент.
            return hops[-1][:64]
    return request.client.host if request.client else "unknown"


def cookie_secure() -> bool:
    return settings.cookie_secure or settings.public_base_url.startswith("https://")


def get_auth(request: Request, db: Session) -> AuthContext | None:
    raw = request.cookies.get(auth.SESSION_COOKIE)
    session = auth.resolve_session(db, raw)
    if session is None:
        return None
    user = db.get(models.User, session.user_id)
    if user is None:
        return None
    tenant, membership = auth.resolve_active_tenant(db, session, user)
    return AuthContext(
        user=user,
        session=session,
        memberships=auth.active_memberships(db, user.user_id),
        tenant=tenant,
        membership=membership,
    )


def require_page(
    request: Request, db: Session = Depends(get_db)
) -> AuthContext:
    context = get_auth(request, db)
    if context is None:
        target = request.url.path
        if request.url.query:
            target = f"{target}?{request.url.query}"
        raise HTTPException(
            status_code=303,
            detail="login_required",
            headers={"Location": f"/app/login?next={quote(target, safe='')}"},
        )
    return context


def require_api_auth(
    request: Request, db: Session = Depends(get_db)
) -> AuthContext:
    context = get_auth(request, db)
    if context is None:
        raise HTTPException(
            401,
            {"code": "auth_required", "detail": "Требуется вход в кабинет"},
        )
    return context


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        auth.SESSION_COOKIE,
        token,
        max_age=max(1, int(settings.session_ttl_hours)) * 3600,
        httponly=True,
        samesite="lax",
        secure=cookie_secure(),
        path="/",
    )


def set_csrf_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        auth.CSRF_COOKIE,
        token,
        max_age=max(1, int(settings.session_ttl_hours)) * 3600,
        httponly=False,
        samesite="lax",
        secure=cookie_secure(),
        path="/",
    )


def clear_auth_cookies(response: Response) -> None:
    for name in (auth.SESSION_COOKIE, auth.CSRF_COOKIE):
        response.delete_cookie(name, path="/")


def issue_csrf(response: Response) -> str:
    token = auth.new_token(24)
    set_csrf_cookie(response, token)
    return token


def require_csrf(
    request: Request,
    form_token: str | None,
    session: models.UserSession | None = None,
) -> None:
    token = (form_token or request.headers.get("x-csrf-token", "")).strip()
    if not token:
        raise HTTPException(
            403, {"code": "csrf_missing", "detail": "Не передан CSRF-токен"}
        )
    expected = (
        session.csrf_token
        if session is not None
        else request.cookies.get(auth.CSRF_COOKIE, "")
    )
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(
            403, {"code": "csrf_invalid", "detail": "Неверный CSRF-токен"}
        )


def render(
    request: Request,
    name: str,
    context: dict | None = None,
    *,
    status_code: int = 200,
    auth_context: AuthContext | None = None,
    csrf_token: str | None = None,
):
    data: dict = {"request": request}
    if auth_context is not None:
        data.update(
            user=auth_context.user,
            tenant=auth_context.tenant,
            memberships=auth_context.memberships,
            membership=auth_context.membership,
            role=auth_context.role,
            role_label=auth_context.role_label,
            is_superadmin=auth_context.is_superadmin,
            nav=auth.navigation(auth_context.role),
            csrf_token=csrf_token or auth_context.session.csrf_token,
        )
    if csrf_token and "csrf_token" not in data:
        data["csrf_token"] = csrf_token
    data.setdefault(
        "csrf_token", request.cookies.get(auth.CSRF_COOKIE, "")
    )
    if context:
        data.update(context)
    return templates.TemplateResponse(
        request,
        name,
        data,
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )
