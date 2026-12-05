"""Аутентификация кабинетов (Фаза 1): пароли, сессии, членства, приглашения.

Здесь нет FastAPI: только доменные операции над БД. Cookie/CSRF/HTTP —
в `web.py`, маршруты — в `auth_routes.py` и `app_routes.py`.

Безопасность:
- пароль — scrypt (n=2^14, r=8, p=1) с 16-байтной солью;
- cookie-токен и токены приглашений в БД хранятся как sha256;
- токены сброса пароля хешируются scrypt с фиксированной солью;
- сравнение секретов — `hmac.compare_digest`;
- лимит неудачных входов — в памяти процесса (ключи ip и ip|email).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models, people
from .config import settings

log = logging.getLogger("partner.auth")

SESSION_COOKIE = "partner_session"
CSRF_COOKIE = "partner_csrf"

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SCRYPT_PREFIX = "scrypt"
_RESET_TOKEN_SALT = b"partner-reset-token-v1"


class AuthError(Exception):
    """Ожидаемая ошибка аутентификации: код + сообщение + HTTP-статус."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    path: str


@dataclass(frozen=True)
class MembershipView:
    membership: models.TenantMembership
    tenant: models.Tenant


ROLE_LABELS = models.MEMBERSHIP_ROLE_LABELS

SECTION_TITLES = {
    "overview": "Обзор",
    "companies": "Компании",
    "plans": "Тарифы",
    "payments": "Платежи",
    "licenses": "Лицензии",
    "usage": "Использование",
    "audit": "Аудит",
    "settings": "Настройки",
    "projects": "Проекты",
    "people": "Люди",
    "legal": "Юридическое",
    "accounting": "Бухгалтерия",
    "access": "Доступы",
    "contributions": "Мой вклад",
    "days": "Мои дни",
    "documents": "Документы",
    "profile": "Профиль",
}

NAV: dict[str, tuple[NavItem, ...]] = {
    "superadmin": (
        NavItem("overview", "Обзор", "/app"),
        NavItem("companies", "Компании", "/app/companies"),
        NavItem("plans", "Тарифы", "/app/plans"),
        NavItem("payments", "Платежи", "/app/payments"),
        NavItem("licenses", "Лицензии", "/app/licenses"),
        NavItem("usage", "Использование", "/app/usage"),
        NavItem("audit", "Аудит", "/app/audit"),
        NavItem("settings", "Настройки", "/app/settings"),
    ),
    "company_admin": (
        NavItem("overview", "Обзор", "/app"),
        NavItem("projects", "Проекты", "/app/projects"),
        NavItem("people", "Люди", "/app/people"),
        NavItem("legal", "Юридическое", "/app/legal"),
        NavItem("accounting", "Бухгалтерия", "/app/accounting"),
        NavItem("access", "Доступы", "/app/access"),
        NavItem("settings", "Настройки", "/app/settings"),
    ),
    "director": (
        NavItem("overview", "Обзор", "/app"),
        NavItem("projects", "Проекты", "/app/projects"),
        NavItem("people", "Люди", "/app/people"),
        NavItem("legal", "Юридическое", "/app/legal"),
        NavItem("accounting", "Бухгалтерия", "/app/accounting"),
    ),
    "developer": (
        NavItem("overview", "Обзор", "/app"),
        NavItem("projects", "Мои проекты", "/app/projects"),
        NavItem("contributions", "Мой вклад", "/app/contributions"),
        NavItem("days", "Мои дни", "/app/days"),
        NavItem("documents", "Документы", "/app/documents"),
        NavItem("profile", "Профиль", "/app/profile"),
    ),
    "lawyer": (
        NavItem("overview", "Обзор", "/app"),
        NavItem("legal", "Юридическое", "/app/legal"),
        NavItem("documents", "Документы", "/app/documents"),
    ),
    "accountant": (
        NavItem("overview", "Обзор", "/app"),
        NavItem("accounting", "Бухгалтерия", "/app/accounting"),
    ),
}


def navigation(role: str | None) -> tuple[NavItem, ...]:
    return NAV.get(role or "", ())


def allowed_sections(role: str | None) -> frozenset[str]:
    return frozenset(item.key for item in navigation(role))


# ---------- время ----------


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso_after(*, days: int = 0, hours: int = 0, minutes: int = 0) -> str:
    moment = datetime.now(timezone.utc) + timedelta(
        days=days, hours=hours, minutes=minutes
    )
    return moment.isoformat(timespec="seconds")


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _expired(value: str | None) -> bool:
    parsed = _parse_iso(value)
    return parsed is None or parsed <= datetime.now(timezone.utc)


# ---------- почта и пароль ----------


def normalize_email(value: str | None) -> str:
    return (value or "").strip().lower()


def valid_email(value: str) -> bool:
    """Линейная проверка адреса без regex: до 255 символов, один `@`, домен с точкой."""
    if not value or len(value) > 255:
        return False
    if any(
        char.isspace() or ord(char) < 32 or ord(char) == 127
        for char in value
    ):
        return False
    if value.count("@") != 1:
        return False
    local, domain = value.split("@")
    if not local or not domain:
        return False
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return False
    if domain.startswith(".") or domain.endswith(".") or ".." in domain:
        return False
    return "." in domain


def validate_password(password: str) -> None:
    minimum = int(settings.auth_password_min_length)
    if len(password) < minimum:
        raise AuthError(
            "password_too_short",
            f"Пароль должен быть не короче {minimum} символов",
        )
    if len(password) > 128:
        raise AuthError("password_too_long", "Пароль длиннее 128 символов")


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return (
        f"{_SCRYPT_PREFIX}${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}$"
        f"{salt.hex()}${digest.hex()}"
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        prefix, n, r, p, salt_hex, digest_hex = stored.split("$")
        if prefix != _SCRYPT_PREFIX:
            return False
        computed = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(bytes.fromhex(digest_hex)),
        )
        return hmac.compare_digest(computed.hex(), digest_hex)
    except (AttributeError, TypeError, ValueError):
        return False


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_reset_token(token: str) -> str:
    digest = hashlib.scrypt(
        token.encode("utf-8"),
        salt=_RESET_TOKEN_SALT,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return digest.hex()


# Проверка неизвестной почты должна занимать столько же времени, сколько
# неверный пароль: иначе вход выдает существование аккаунта по таймингу.
DUMMY_PASSWORD_HASH = hash_password(new_token(16))


# ---------- сессии ----------


def create_session(
    db: Session,
    user: models.User,
    *,
    ip: str | None = None,
    user_agent: str | None = None,
    active_tenant_id: str | None = None,
    ttl_hours: int | None = None,
) -> tuple[str, models.UserSession]:
    raw = new_token()
    now = now_iso()
    ttl = settings.session_ttl_hours if ttl_hours is None else ttl_hours
    session = models.UserSession(
        session_id=f"ses-{uuid.uuid4().hex[:16]}",
        user_id=user.user_id,
        token_hash=hash_token(raw),
        csrf_token=secrets.token_hex(32),
        active_tenant_id=active_tenant_id,
        created_at=now,
        expires_at=_iso_after(hours=max(1, int(ttl))),
        last_seen_at=now,
        ip=(ip or "")[:64] or None,
        user_agent=(user_agent or "")[:512] or None,
    )
    db.add(session)
    db.commit()
    return raw, session


def resolve_session(db: Session, raw_token: str | None) -> models.UserSession | None:
    if not raw_token:
        return None
    session = db.scalars(
        select(models.UserSession).where(
            models.UserSession.token_hash == hash_token(raw_token)
        )
    ).first()
    if session is None or session.revoked_at:
        return None
    if _expired(session.expires_at):
        return None
    user = db.get(models.User, session.user_id)
    if user is None or user.status != "active":
        return None
    last_seen = _parse_iso(session.last_seen_at)
    if last_seen is None or (datetime.now(timezone.utc) - last_seen).total_seconds() > 300:
        session.last_seen_at = now_iso()
        db.commit()
    return session


def revoke_session(db: Session, session: models.UserSession) -> None:
    if session.revoked_at is None:
        session.revoked_at = now_iso()
        db.commit()


def revoke_user_sessions(
    db: Session, user_id: str, *, except_session_id: str | None = None
) -> int:
    sessions = db.scalars(
        select(models.UserSession).where(
            models.UserSession.user_id == user_id,
            models.UserSession.revoked_at.is_(None),
        )
    ).all()
    revoked = 0
    for session in sessions:
        if except_session_id and session.session_id == except_session_id:
            continue
        session.revoked_at = now_iso()
        revoked += 1
    if revoked:
        db.commit()
    return revoked


# ---------- членства ----------


def active_memberships(db: Session, user_id: str) -> list[MembershipView]:
    rows = db.execute(
        select(models.TenantMembership, models.Tenant)
        .join(
            models.Tenant,
            models.Tenant.tenant_id == models.TenantMembership.tenant_id,
        )
        .where(
            models.TenantMembership.user_id == user_id,
            models.TenantMembership.status == "active",
        )
        .order_by(models.Tenant.name, models.Tenant.tenant_id)
    ).all()
    return [MembershipView(membership=row[0], tenant=row[1]) for row in rows]


def membership_for(
    db: Session, user_id: str, tenant_id: str
) -> models.TenantMembership | None:
    return db.scalars(
        select(models.TenantMembership).where(
            models.TenantMembership.user_id == user_id,
            models.TenantMembership.tenant_id == tenant_id,
            models.TenantMembership.status == "active",
        )
    ).first()


def resolve_active_tenant(
    db: Session, session: models.UserSession, user: models.User
) -> tuple[models.Tenant | None, models.TenantMembership | None]:
    if user.is_superadmin:
        tenant = (
            db.get(models.Tenant, session.active_tenant_id)
            if session.active_tenant_id
            else None
        )
        if session.active_tenant_id and tenant is None:
            session.active_tenant_id = None
            db.commit()
        return tenant, None
    memberships = active_memberships(db, user.user_id)
    if session.active_tenant_id:
        for view in memberships:
            if view.tenant.tenant_id == session.active_tenant_id:
                return view.tenant, view.membership
    if memberships:
        session.active_tenant_id = memberships[0].tenant.tenant_id
        db.commit()
        return memberships[0].tenant, memberships[0].membership
    return None, None


# ---------- приглашения ----------


def create_invitation(
    db: Session,
    *,
    tenant_id: str,
    email: str,
    role: str,
    invited_by: str | None = None,
    ttl_days: int | None = None,
) -> tuple[models.Invitation, str]:
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise AuthError("tenant_not_found", "Компания не найдена", status=404)
    if role not in models.MEMBERSHIP_ROLES:
        raise AuthError("role_invalid", "Недопустимая роль приглашения")
    normalized = normalize_email(email)
    if not valid_email(normalized):
        raise AuthError("email_invalid", "Некорректный адрес почты")
    for old in db.scalars(
        select(models.Invitation).where(
            models.Invitation.tenant_id == tenant_id,
            models.Invitation.email == normalized,
            models.Invitation.status == "pending",
        )
    ).all():
        old.status = "revoked"
    raw = new_token()
    invitation = models.Invitation(
        invitation_id=f"inv-{uuid.uuid4().hex[:16]}",
        tenant_id=tenant_id,
        email=normalized,
        role=role,
        token_hash=hash_token(raw),
        expires_at=_iso_after(
            days=settings.invitation_ttl_days if ttl_days is None else ttl_days
        ),
        status="pending",
        invited_by=invited_by,
        created_at=now_iso(),
    )
    db.add(invitation)
    db.commit()
    return invitation, raw


def find_invitation(db: Session, raw_token: str | None) -> models.Invitation:
    invitation = None
    if raw_token:
        invitation = db.scalars(
            select(models.Invitation).where(
                models.Invitation.token_hash == hash_token(raw_token)
            )
        ).first()
    if invitation is None:
        raise AuthError("invitation_invalid", "Приглашение не найдено", status=410)
    if invitation.status == "accepted":
        raise AuthError("invitation_used", "Приглашение уже использовано", status=410)
    if invitation.status != "pending":
        raise AuthError(
            "invitation_revoked", "Приглашение отозвано или истекло", status=410
        )
    if _expired(invitation.expires_at):
        invitation.status = "expired"
        db.commit()
        raise AuthError("invitation_expired", "Срок приглашения истёк", status=410)
    return invitation


def accept_invitation(
    db: Session,
    invitation: models.Invitation,
    *,
    name: str,
    password: str | None,
) -> tuple[models.User, bool]:
    user = db.scalars(
        select(models.User).where(models.User.email == invitation.email)
    ).first()
    created = False
    if user is None:
        validate_password(password or "")
        display_name = (name or "").strip() or invitation.email.split("@")[0]
        user = models.User(
            user_id=f"usr-{uuid.uuid4().hex[:16]}",
            email=invitation.email,
            password_hash=hash_password(password),
            name=display_name[:255],
            status="active",
            created_at=now_iso(),
        )
        db.add(user)
        created = True
    elif user.status != "active":
        raise AuthError("user_disabled", "Учётная запись отключена", status=403)

    membership = db.scalars(
        select(models.TenantMembership).where(
            models.TenantMembership.user_id == user.user_id,
            models.TenantMembership.tenant_id == invitation.tenant_id,
        )
    ).first()
    if membership is None:
        membership = models.TenantMembership(
            membership_id=f"mem-{uuid.uuid4().hex[:16]}",
            user_id=user.user_id,
            tenant_id=invitation.tenant_id,
            role=invitation.role,
            status="active",
            created_at=now_iso(),
            accepted_at=now_iso(),
        )
        db.add(membership)
    elif membership.status != "active":
        raise AuthError(
            "membership_suspended",
            "Членство в компании приостановлено; обратитесь к администратору",
            status=403,
        )
    elif membership.role != invitation.role:
        raise AuthError(
            "membership_role_conflict",
            "Пользователь уже состоит в компании с другой ролью",
            status=409,
        )
    else:
        membership.accepted_at = now_iso()

    invitation.status = "accepted"
    invitation.accepted_at = now_iso()
    try:
        people.ensure_participant_for_user(db, invitation.tenant_id, user)
        db.commit()
    except IntegrityError as err:
        db.rollback()
        raise AuthError(
            "membership_conflict", "Не удалось принять приглашение", status=409
        ) from err
    return user, created


# ---------- сброс пароля ----------


def create_password_reset(
    db: Session, user: models.User, *, ttl_minutes: int | None = None
) -> str:
    row = db.get(models.User, user.user_id) or user
    raw = new_token()
    row.reset_token_hash = hash_reset_token(raw)
    row.reset_expires_at = _iso_after(
        minutes=settings.reset_ttl_minutes if ttl_minutes is None else ttl_minutes
    )
    db.commit()
    return raw


def find_password_reset(db: Session, raw_token: str | None) -> models.User | None:
    if not raw_token:
        return None
    user = db.scalars(
        select(models.User).where(
            models.User.reset_token_hash == hash_reset_token(raw_token)
        )
    ).first()
    if user is None or _expired(user.reset_expires_at):
        return None
    return user


def consume_password_reset(
    db: Session, raw_token: str | None, new_password: str
) -> models.User | None:
    if not raw_token:
        return None
    validate_password(new_password)
    user = db.scalars(
        select(models.User).where(
            models.User.reset_token_hash == hash_reset_token(raw_token)
        )
    ).first()
    if user is None or _expired(user.reset_expires_at):
        return None
    user.password_hash = hash_password(new_password)
    user.reset_token_hash = None
    user.reset_expires_at = None
    db.commit()
    revoke_user_sessions(db, user.user_id)
    return user


# ---------- лимит входов ----------


_failures: dict[str, list[float]] = {}
_failures_lock = threading.Lock()


def _rate_keys(scope: str, ip: str | None, email: str | None) -> tuple[str, str]:
    address = (ip or "unknown")[:64]
    return (
        f"{scope}:ip:{address}",
        f"{scope}:ip:{address}|email:{normalize_email(email)}",
    )


def rate_limited(scope: str, ip: str | None, email: str | None) -> bool:
    limit = int(settings.auth_login_attempts)
    if limit <= 0:
        return False
    window = max(1, int(settings.auth_login_window_seconds))
    now = time.monotonic()
    with _failures_lock:
        for key in _rate_keys(scope, ip, email):
            stamps = [stamp for stamp in _failures.get(key, []) if now - stamp < window]
            if stamps:
                _failures[key] = stamps
            else:
                _failures.pop(key, None)
            if len(stamps) >= limit:
                return True
    return False


def record_rate_event(scope: str, ip: str | None, email: str | None) -> None:
    now = time.monotonic()
    with _failures_lock:
        for key in _rate_keys(scope, ip, email):
            _failures.setdefault(key, []).append(now)


def clear_rate_events(scope: str, ip: str | None, email: str | None) -> None:
    with _failures_lock:
        for key in _rate_keys(scope, ip, email):
            _failures.pop(key, None)


def login_blocked(ip: str | None, email: str | None) -> bool:
    return rate_limited("login", ip, email)


def record_login_failure(ip: str | None, email: str | None) -> None:
    record_rate_event("login", ip, email)


def clear_login_failures(ip: str | None, email: str | None) -> None:
    clear_rate_events("login", ip, email)


def reset_login_limits() -> None:
    """Сброс in-memory лимитера (тесты/эксплуатация)."""
    with _failures_lock:
        _failures.clear()


# ---------- bootstrap ----------


def bootstrap_superadmin(db: Session) -> models.User | None:
    email = normalize_email(settings.bootstrap_email)
    password = settings.bootstrap_password
    if not email or not password:
        return None
    existing = db.scalars(
        select(models.User).where(models.User.email == email)
    ).first()
    if existing is not None:
        if not existing.is_superadmin:
            log.warning(
                "bootstrap: пользователь %s уже существует, но не суперадмин; "
                "флаг не меняю",
                email,
            )
        return existing
    try:
        validate_password(password)
    except AuthError as err:
        log.error("bootstrap: %s", err.message)
        return None
    user = models.User(
        user_id=f"usr-{uuid.uuid4().hex[:16]}",
        email=email,
        password_hash=hash_password(password),
        name=(settings.bootstrap_name or "Владелец")[:255],
        status="active",
        is_superadmin=True,
        created_at=now_iso(),
    )
    db.add(user)
    db.commit()
    log.info("bootstrap: создан супер-администратор %s", email)
    return user
