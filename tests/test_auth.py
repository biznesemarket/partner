"""Фаза 1 ролевых кабинетов: вход, сессии, приглашения, права, CSRF.

Проверяем контур целиком через HTTP (TestClient), а доменные функции —
напрямую на тестовой БД. Формулы расчета не затрагиваются.
"""
from __future__ import annotations

import re

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from partner_server import auth, models, notify, web
from partner_server.config import settings

PASSWORD = "strong-pass-1"


def make_user(
    factory,
    *,
    email: str = "boss@example.com",
    password: str = PASSWORD,
    name: str = "Босс",
    superadmin: bool = False,
    status: str = "active",
) -> models.User:
    user = models.User(
        user_id=f"usr-{auth.hash_token(email)[:12]}",
        email=auth.normalize_email(email),
        password_hash=auth.hash_password(password),
        name=name,
        status=status,
        is_superadmin=superadmin,
        created_at=auth.now_iso(),
    )
    with factory() as s:
        s.add(user)
        s.commit()
    return user


def make_membership(
    factory,
    user_id: str,
    tenant_id: str = "fonii",
    role: str = "director",
    status: str = "active",
) -> models.TenantMembership:
    membership = models.TenantMembership(
        membership_id=f"mem-{auth.hash_token(user_id + tenant_id)[:12]}",
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        status=status,
        created_at=auth.now_iso(),
        accepted_at=auth.now_iso(),
    )
    with factory() as s:
        s.add(membership)
        s.commit()
    return membership


def csrf_from(client, path: str = "/app/login") -> str:
    response = client.get(path)
    assert response.status_code == 200, response.text
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token, "CSRF-cookie не установлена"
    return token


def login(
    client,
    email: str = "boss@example.com",
    password: str = PASSWORD,
    *,
    follow: bool = True,
):
    token = csrf_from(client)
    return client.post(
        "/auth/login",
        data={
            "email": email,
            "password": password,
            "csrf_token": token,
            "next": "/app",
        },
        follow_redirects=follow,
    )


def logged_in_client(client, factory, **kwargs) -> models.User:
    user = make_user(factory, **kwargs)
    make_membership(factory, user.user_id)
    response = login(client, user.email, kwargs.get("password", PASSWORD))
    assert response.status_code == 200
    return user


@pytest.fixture(autouse=True)
def _reset_limits():
    auth.reset_login_limits()
    yield
    auth.reset_login_limits()


@pytest.fixture()
def rate_limit_settings():
    old_attempts = settings.auth_login_attempts
    old_window = settings.auth_login_window_seconds
    object.__setattr__(settings, "auth_login_attempts", 2)
    object.__setattr__(settings, "auth_login_window_seconds", 300)
    try:
        yield
    finally:
        object.__setattr__(settings, "auth_login_attempts", old_attempts)
        object.__setattr__(settings, "auth_login_window_seconds", old_window)


@pytest.fixture()
def captured_email(monkeypatch):
    """SMTP «настроен», письмо перехвачено; в БД сырой токен не сохраняется."""
    sent: dict[str, str] = {}

    def fake_send(sess, notification):
        sent["recipient"] = notification.recipient
        sent["text"] = notification.text or ""

    monkeypatch.setitem(notify._SENDERS, "email", fake_send)
    old_host = settings.smtp_host
    object.__setattr__(settings, "smtp_host", "smtp.test")
    try:
        yield sent
    finally:
        object.__setattr__(settings, "smtp_host", old_host)


# ---------- схема ----------


def test_unique_email_membership_and_invitation_token(factory):
    with factory() as s:
        s.add(
            models.User(
                user_id="usr-1",
                email="dup@example.com",
                password_hash="x",
                name="A",
                created_at=auth.now_iso(),
            )
        )
        s.commit()
    with factory() as s:
        s.add(
            models.User(
                user_id="usr-2",
                email="dup@example.com",
                password_hash="y",
                name="B",
                created_at=auth.now_iso(),
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

    user = make_user(factory, email="member@example.com")
    make_membership(factory, user.user_id)
    with factory() as s:
        s.add(
            models.TenantMembership(
                membership_id="mem-dup",
                user_id=user.user_id,
                tenant_id="fonii",
                role="director",
                status="active",
                created_at=auth.now_iso(),
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

    with factory() as s:
        s.add(
            models.Invitation(
                invitation_id="inv-1",
                tenant_id="fonii",
                email="inv@example.com",
                role="director",
                token_hash="a" * 64,
                expires_at=auth.now_iso(),
                status="pending",
                created_at=auth.now_iso(),
            )
        )
        s.commit()
    with factory() as s:
        s.add(
            models.Invitation(
                invitation_id="inv-2",
                tenant_id="fonii",
                email="inv2@example.com",
                role="director",
                token_hash="a" * 64,
                expires_at=auth.now_iso(),
                status="pending",
                created_at=auth.now_iso(),
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()


# ---------- пароль, сессии, приглашения ----------


def test_password_hash_and_email_normalization():
    stored = auth.hash_password(PASSWORD)
    assert PASSWORD not in stored
    assert auth.verify_password(PASSWORD, stored) is True
    assert auth.verify_password("wrong", stored) is False
    assert auth.normalize_email("  Boss@Example.COM ") == "boss@example.com"
    assert auth.valid_email("boss@example.com") is True
    assert auth.valid_email("not-an-email") is False
    assert auth.valid_email("a@b") is False
    assert auth.valid_email("a..b@example.com") is False
    assert auth.valid_email("a@b..example.com") is False
    pathological = "!@!." + "!." * 100 + "@"
    assert len(pathological) <= 255
    assert auth.valid_email(pathological) is False
    assert auth.hash_token("abc") == auth.hash_token("abc")
    assert auth.hash_reset_token("abc") == auth.hash_reset_token("abc")
    assert auth.hash_reset_token("abc") != auth.hash_token("abc")


def test_session_lifecycle(factory):
    user = make_user(factory, email="sess@example.com")
    with factory() as s:
        raw, session = auth.create_session(s, user, ip="127.0.0.1")
        assert session.token_hash != raw
        assert auth.resolve_session(s, raw) is not None
        session.expires_at = "2020-01-01T00:00:00+00:00"
        s.commit()
        assert auth.resolve_session(s, raw) is None
        session.expires_at = auth._iso_after(hours=1)
        s.commit()
        auth.revoke_session(s, session)
        assert auth.resolve_session(s, raw) is None


def test_invitation_new_user_and_reuse(factory):
    with factory() as s:
        invitation, raw = auth.create_invitation(
            s,
            tenant_id="fonii",
            email=" New@Example.com ",
            role="developer",
        )
        assert invitation.email == "new@example.com"
        found = auth.find_invitation(s, raw)
        user, created = auth.accept_invitation(
            s, found, name="Новый", password=PASSWORD
        )
        assert created is True
        assert user.email == "new@example.com"
        assert auth.verify_password(PASSWORD, user.password_hash)
        membership = auth.membership_for(s, user.user_id, "fonii")
        assert membership is not None and membership.role == "developer"
        with pytest.raises(auth.AuthError) as err:
            auth.find_invitation(s, raw)
        assert err.value.status == 410


def test_invitation_existing_user_keeps_password(factory):
    user = make_user(factory, email="exists@example.com", password="old-password")
    with factory() as s:
        invitation, raw = auth.create_invitation(
            s, tenant_id="fonii", email=user.email, role="lawyer"
        )
        found = auth.find_invitation(s, raw)
        accepted, created = auth.accept_invitation(
            s, found, name="", password=None
        )
        assert created is False
        assert accepted.user_id == user.user_id
        assert auth.verify_password("old-password", accepted.password_hash)
        membership = auth.membership_for(s, user.user_id, "fonii")
        assert membership is not None and membership.role == "lawyer"


def test_invitation_does_not_overwrite_existing_membership(factory):
    user = make_user(factory, email="role@example.com")
    make_membership(factory, user.user_id, role="director")
    with factory() as s:
        invitation, invitation_token = auth.create_invitation(
            s, tenant_id="fonii", email=user.email, role="developer"
        )
        found = auth.find_invitation(s, invitation_token)
        with pytest.raises(auth.AuthError) as err:
            auth.accept_invitation(s, found, name="", password=None)
        assert err.value.code == "membership_role_conflict"
        membership = auth.membership_for(s, user.user_id, "fonii")
        assert membership is not None and membership.role == "director"
        s.refresh(invitation)
        assert invitation.status == "pending"

    suspended = make_user(factory, email="suspended@example.com")
    make_membership(
        factory, suspended.user_id, role="director", status="suspended"
    )
    with factory() as s:
        _, invitation_token = auth.create_invitation(
            s, tenant_id="fonii", email=suspended.email, role="director"
        )
        found = auth.find_invitation(s, invitation_token)
        with pytest.raises(auth.AuthError) as err:
            auth.accept_invitation(s, found, name="", password=None)
        assert err.value.code == "membership_suspended"


def test_expired_invitation(factory):
    with factory() as s:
        invitation, raw = auth.create_invitation(
            s, tenant_id="fonii", email="late@example.com", role="director", ttl_days=-1
        )
        with pytest.raises(auth.AuthError) as err:
            auth.find_invitation(s, raw)
        assert err.value.code == "invitation_expired"
        s.refresh(invitation)
        assert invitation.status == "expired"


def test_password_reset_flow_domain(factory):
    user = make_user(factory, email="reset@example.com")
    with factory() as s:
        raw_session, session = auth.create_session(s, user)
        assert session is not None
        raw = auth.create_password_reset(s, user)
        assert auth.find_password_reset(s, raw) is not None
        reset_user = auth.consume_password_reset(s, raw, "new-password-1")
        assert reset_user is not None
        refreshed = s.get(models.User, user.user_id)
        assert auth.verify_password("new-password-1", refreshed.password_hash)
        assert auth.find_password_reset(s, raw) is None
        assert auth.consume_password_reset(s, raw, "another-pass") is None
        assert auth.resolve_session(s, raw_session) is None


def test_rate_limit(rate_limit_settings):
    auth.clear_login_failures("127.0.0.1", "rate@example.com")
    assert auth.login_blocked("127.0.0.1", "rate@example.com") is False
    auth.record_login_failure("127.0.0.1", "rate@example.com")
    auth.record_login_failure("127.0.0.1", "rate@example.com")
    assert auth.login_blocked("127.0.0.1", "rate@example.com") is True
    auth.clear_login_failures("127.0.0.1", "rate@example.com")
    assert auth.login_blocked("127.0.0.1", "rate@example.com") is False


def test_bootstrap_superadmin_is_idempotent(factory):
    old = (
        settings.bootstrap_email,
        settings.bootstrap_password,
        settings.bootstrap_name,
    )
    object.__setattr__(settings, "bootstrap_email", "Owner@Example.com")
    object.__setattr__(settings, "bootstrap_password", PASSWORD)
    object.__setattr__(settings, "bootstrap_name", "Владелец")
    try:
        with factory() as s:
            first = auth.bootstrap_superadmin(s)
            second = auth.bootstrap_superadmin(s)
            assert first is not None and first.is_superadmin
            assert second is not None and second.user_id == first.user_id
            assert auth.verify_password(PASSWORD, first.password_hash)
            count = len(
                s.scalars(
                    select(models.User).where(
                        models.User.email == "owner@example.com"
                    )
                ).all()
            )
            assert count == 1
    finally:
        object.__setattr__(settings, "bootstrap_email", old[0])
        object.__setattr__(settings, "bootstrap_password", old[1])
        object.__setattr__(settings, "bootstrap_name", old[2])


def test_bootstrap_wired_into_lifespan(tmp_path):
    from fastapi.testclient import TestClient

    from partner_server.db import make_engine, make_sessionmaker
    from partner_server.main import app

    url = f"sqlite:///{(tmp_path / 'bootstrap.db').as_posix()}"
    old = (
        settings.db_url,
        settings.bootstrap_email,
        settings.bootstrap_password,
        settings.bootstrap_name,
    )
    object.__setattr__(settings, "db_url", url)
    object.__setattr__(settings, "bootstrap_email", "boot@example.com")
    object.__setattr__(settings, "bootstrap_password", PASSWORD)
    object.__setattr__(settings, "bootstrap_name", "Владелец")
    try:
        with TestClient(app) as test_client:
            assert test_client.get("/app/login").status_code == 200
            csrf = test_client.cookies.get(auth.CSRF_COOKIE)
            response = test_client.post(
                "/auth/login",
                data={
                    "email": "boot@example.com",
                    "password": PASSWORD,
                    "csrf_token": csrf,
                },
                follow_redirects=False,
            )
            assert response.status_code == 303
            me = test_client.get("/auth/me")
            assert me.status_code == 200
            assert me.json()["user"]["is_superadmin"] is True
    finally:
        object.__setattr__(settings, "db_url", old[0])
        object.__setattr__(settings, "bootstrap_email", old[1])
        object.__setattr__(settings, "bootstrap_password", old[2])
        object.__setattr__(settings, "bootstrap_name", old[3])

    engine = make_engine(url)
    with make_sessionmaker(engine)() as s:
        user = s.scalars(
            select(models.User).where(models.User.email == "boot@example.com")
        ).one()
        assert user.is_superadmin is True


# ---------- HTTP: вход и выход ----------


def test_login_me_and_logout(client, factory):
    user = make_user(factory)
    make_membership(factory, user.user_id)
    token = csrf_from(client)
    response = client.post(
        "/auth/login",
        data={
            "email": " BOSS@Example.COM ",
            "password": PASSWORD,
            "csrf_token": token,
            "next": "/app",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/app"
    set_cookie = response.headers.get("set-cookie", "").lower()
    assert "partner_session=" in set_cookie and "httponly" in set_cookie
    assert client.cookies.get(auth.SESSION_COOKIE)
    assert client.cookies.get(auth.CSRF_COOKIE) != token

    page = client.get("/app")
    assert page.status_code == 200
    assert "Босс" in page.text
    assert "ООО ФОНИИ" in page.text

    me = client.get("/auth/me")
    assert me.status_code == 200
    data = me.json()
    assert data["user"]["email"] == "boss@example.com"
    assert data["role"] == "director"
    assert data["memberships"][0]["tenant_id"] == "fonii"

    with factory() as s:
        actions = [
            row.action
            for row in s.scalars(
                select(models.AuditLog).where(models.AuditLog.entity == "auth")
            ).all()
        ]
        assert "login.success" in actions

    session_csrf = client.cookies.get(auth.CSRF_COOKIE)
    out = client.post(
        "/auth/logout",
        data={"csrf_token": session_csrf},
        follow_redirects=False,
    )
    assert out.status_code == 303
    assert out.headers["location"] == "/app/login"
    assert client.get("/auth/me").status_code == 401
    assert client.get("/app", follow_redirects=False).status_code == 303


def test_login_rejects_bad_password_unknown_email_and_csrf(client, factory):
    make_user(factory)
    token = csrf_from(client)

    bad = client.post(
        "/auth/login",
        data={"email": "boss@example.com", "password": "nope", "csrf_token": token},
        follow_redirects=False,
    )
    assert bad.status_code == 401
    assert "Неверная почта или пароль" in bad.text

    unknown = client.post(
        "/auth/login",
        data={"email": "ghost@example.com", "password": PASSWORD, "csrf_token": token},
        follow_redirects=False,
    )
    assert unknown.status_code == 401

    missing = client.post(
        "/auth/login",
        data={"email": "boss@example.com", "password": PASSWORD},
        follow_redirects=False,
    )
    assert missing.status_code == 403

    wrong = client.post(
        "/auth/login",
        data={
            "email": "boss@example.com",
            "password": PASSWORD,
            "csrf_token": "wrong",
        },
        follow_redirects=False,
    )
    assert wrong.status_code == 403

    with factory() as s:
        assert (
            s.scalars(
                select(models.AuditLog).where(
                    models.AuditLog.action == "login.failed"
                )
            ).first()
            is not None
        )


def test_csrf_header_is_accepted(client, factory):
    user = make_user(factory)
    make_membership(factory, user.user_id)
    token = csrf_from(client)
    response = client.post(
        "/auth/login",
        data={"email": "boss@example.com", "password": PASSWORD},
        headers={"X-CSRF-Token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/app"


def test_login_rate_limit_returns_429(client, factory, rate_limit_settings):
    make_user(factory)
    token = csrf_from(client)
    data = {"email": "boss@example.com", "password": "nope", "csrf_token": token}
    assert client.post("/auth/login", data=data).status_code == 401
    assert client.post("/auth/login", data=data).status_code == 401
    blocked = client.post(
        "/auth/login",
        data={
            "email": "boss@example.com",
            "password": PASSWORD,
            "csrf_token": token,
        },
    )
    assert blocked.status_code == 429


def test_expired_session_and_disabled_user(client, factory):
    user = logged_in_client(client, factory)
    with factory() as s:
        session = s.scalars(select(models.UserSession)).first()
        session.expires_at = "2020-01-01T00:00:00+00:00"
        s.commit()
    assert client.get("/app", follow_redirects=False).status_code == 303
    assert client.get("/auth/me").status_code == 401

    with factory() as s:
        row = s.get(models.User, user.user_id)
        row.status = "disabled"
        s.commit()
    assert login(client, "boss@example.com", PASSWORD).status_code == 401


def test_cross_company_switch_denied_and_audited(client, factory):
    logged_in_client(client, factory)
    with factory() as s:
        s.add(models.Tenant(tenant_id="other", name="Другая организация"))
        s.commit()
    csrf = client.cookies.get(auth.CSRF_COOKIE)
    response = client.post(
        "/app/company",
        data={"tenant_id": "other", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert response.status_code == 403
    me = client.get("/auth/me").json()
    assert me["active_tenant_id"] == "fonii"
    with factory() as s:
        denied = s.scalars(
            select(models.AuditLog).where(
                models.AuditLog.action == "access.denied"
            )
        ).first()
        assert denied is not None and denied.entity == "company"


def test_superadmin_switches_any_company(client, factory):
    user = make_user(factory, email="root@example.com", superadmin=True)
    assert user.is_superadmin
    assert login(client, "root@example.com").status_code == 200
    with factory() as s:
        s.add(models.Tenant(tenant_id="other", name="Другая организация"))
        s.commit()
    csrf = client.cookies.get(auth.CSRF_COOKIE)
    response = client.post(
        "/app/company",
        data={"tenant_id": "other", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert client.get("/auth/me").json()["active_tenant_id"] == "other"


def test_no_active_company_page(client, factory):
    make_user(factory, email="lonely@example.com")
    assert login(client, "lonely@example.com").status_code == 200
    page = client.get("/app")
    assert page.status_code == 200
    assert "Нет активной компании" in page.text


def test_open_redirect_next_is_sanitized(client, factory):
    user = make_user(factory)
    make_membership(factory, user.user_id)
    for target in ("//evil.example", "/\\evil.example"):
        token = csrf_from(client)
        response = client.post(
            "/auth/login",
            data={
                "email": "boss@example.com",
                "password": PASSWORD,
                "csrf_token": token,
                "next": target,
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/app"


# ---------- HTTP: приглашения ----------


def test_invitation_accept_creates_user_and_logs_in(client, factory):
    with factory() as s:
        invitation, raw = auth.create_invitation(
            s, tenant_id="fonii", email="invitee@example.com", role="developer"
        )
    page = client.get(f"/app/invitations/{raw}")
    assert page.status_code == 200
    assert "ООО ФОНИИ" in page.text
    assert "invitee@example.com" in page.text
    csrf = client.cookies.get(auth.CSRF_COOKIE)

    accepted = client.post(
        "/auth/invitations/accept",
        data={
            "token": raw,
            "name": "Приглашённый",
            "password": PASSWORD,
            "password_confirm": PASSWORD,
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert accepted.status_code == 303
    assert accepted.headers["location"] == "/app"
    assert client.get("/app").status_code == 200

    with factory() as s:
        user = s.scalars(
            select(models.User).where(
                models.User.email == "invitee@example.com"
            )
        ).first()
        assert user is not None
        membership = auth.membership_for(s, user.user_id, "fonii")
        assert membership is not None and membership.role == "developer"
        row = s.get(models.Invitation, invitation.invitation_id)
        assert row.status == "accepted"

    csrf = client.cookies.get(auth.CSRF_COOKIE)
    client.post("/auth/logout", data={"csrf_token": csrf})
    assert login(client, "invitee@example.com").status_code == 200


def test_invitation_page_rejects_reused_token(client, factory):
    with factory() as s:
        invitation, raw = auth.create_invitation(
            s, tenant_id="fonii", email="once@example.com", role="director"
        )
        found = auth.find_invitation(s, raw)
        auth.accept_invitation(s, found, name="Once", password=PASSWORD)
    page = client.get(f"/app/invitations/{raw}")
    assert page.status_code == 410
    assert "уже использовано" in page.text


def test_existing_user_invitation_does_not_auto_login(client, factory):
    user = make_user(factory, email="existing@example.com", password="keep-me-1")
    with factory() as s:
        invitation, raw = auth.create_invitation(
            s, tenant_id="fonii", email=user.email, role="lawyer"
        )
    page = client.get(f"/app/invitations/{raw}")
    assert page.status_code == 200
    assert "У вас уже есть аккаунт" in page.text
    csrf = client.cookies.get(auth.CSRF_COOKIE)
    accepted = client.post(
        "/auth/invitations/accept",
        data={"token": raw, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert accepted.status_code == 303
    assert accepted.headers["location"] == "/app/login?invited=1"
    assert client.get("/app", follow_redirects=False).status_code == 303
    assert login(client, "existing@example.com", "keep-me-1").status_code == 200


# ---------- HTTP: сброс пароля ----------


def test_password_forgot_does_not_reveal_accounts(client, factory):
    make_user(factory, email="known@example.com")
    token = csrf_from(client, "/app/password/forgot")
    known = client.post(
        "/auth/password/forgot",
        data={"email": "known@example.com", "csrf_token": token},
        follow_redirects=False,
    )
    assert known.status_code == 303
    assert known.headers["location"] == "/app/password/forgot?sent=1"
    with factory() as s:
        notifications = s.scalars(
            select(models.Notification).where(
                models.Notification.kind == "auth_password_reset"
            )
        ).all()
        assert len(notifications) == 1
        assert notifications[0].text is None
        assert notifications[0].status == "failed"
        user = s.scalars(
            select(models.User).where(
                models.User.email == "known@example.com"
            )
        ).one()
        assert user.reset_token_hash is not None

    token = csrf_from(client, "/app/password/forgot")
    unknown = client.post(
        "/auth/password/forgot",
        data={"email": "ghost@example.com", "csrf_token": token},
        follow_redirects=False,
    )
    assert unknown.status_code == 303
    assert unknown.headers["location"] == "/app/password/forgot?sent=1"
    with factory() as s:
        assert (
            len(
                s.scalars(
                    select(models.Notification).where(
                        models.Notification.kind == "auth_password_reset"
                    )
                ).all()
            )
            == 1
        )


def test_forgot_rate_limit_is_silent(client, factory, rate_limit_settings):
    make_user(factory, email="flood@example.com")
    token = csrf_from(client, "/app/password/forgot")
    for _ in range(3):
        response = client.post(
            "/auth/password/forgot",
            data={"email": "flood@example.com", "csrf_token": token},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/app/password/forgot?sent=1"
    with factory() as s:
        assert (
            len(
                s.scalars(
                    select(models.Notification).where(
                        models.Notification.kind == "auth_password_reset"
                    )
                ).all()
            )
            == 2
        )


def test_password_reset_via_notification_link(client, factory, captured_email):
    make_user(factory, email="forgetful@example.com", password="old-pass-1")
    assert login(client, "forgetful@example.com", "old-pass-1").status_code == 200
    token = csrf_from(client, "/app/password/forgot")
    sent = client.post(
        "/auth/password/forgot",
        data={"email": "forgetful@example.com", "csrf_token": token},
        follow_redirects=False,
    )
    assert sent.status_code == 303
    assert captured_email["recipient"] == "forgetful@example.com"
    match = re.search(r"token=([A-Za-z0-9_\-]+)", captured_email["text"])
    assert match, captured_email["text"]
    raw_reset = match.group(1)

    with factory() as s:
        notification = s.scalars(
            select(models.Notification).where(
                models.Notification.kind == "auth_password_reset"
            )
        ).first()
        assert notification is not None
        assert notification.text is None
        assert notification.status == "sent"

    page = client.get(f"/app/password/reset?token={raw_reset}")
    assert page.status_code == 200
    csrf = client.cookies.get(auth.CSRF_COOKIE)
    reset = client.post(
        "/auth/password/reset",
        data={
            "token": raw_reset,
            "password": "new-pass-1",
            "password_confirm": "new-pass-1",
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert reset.status_code == 303
    assert reset.headers["location"] == "/app/login?reset=1"
    assert client.get("/auth/me").status_code == 401
    assert login(client, "forgetful@example.com", "old-pass-1").status_code == 401
    assert login(client, "forgetful@example.com", "new-pass-1").status_code == 200

    assert client.get(f"/app/password/reset?token={raw_reset}").status_code == 410


# ---------- роли, навигация, статика ----------


def test_role_navigation_and_section_guards(client, factory):
    user = make_user(factory, email="director@example.com")
    make_membership(factory, user.user_id, role="director")
    assert login(client, "director@example.com").status_code == 200
    page = client.get("/app")
    assert 'href="/app/projects"' in page.text
    assert 'href="/app/people"' in page.text
    assert 'href="/app/legal"' in page.text
    assert 'href="/app/companies"' not in page.text
    assert client.get("/app/projects").status_code == 200
    assert client.get("/app/companies").status_code == 403
    assert client.get("/app/unknown").status_code == 404

    csrf = client.cookies.get(auth.CSRF_COOKIE)
    client.post("/auth/logout", data={"csrf_token": csrf})

    dev = make_user(factory, email="dev@example.com")
    make_membership(factory, dev.user_id, role="developer")
    assert login(client, "dev@example.com").status_code == 200
    page = client.get("/app")
    assert "Мои проекты" in page.text
    assert 'href="/app/companies"' not in page.text
    assert client.get("/app/people").status_code == 403

    csrf = client.cookies.get(auth.CSRF_COOKIE)
    client.post("/auth/logout", data={"csrf_token": csrf})

    lawyer = make_user(factory, email="lawyer@example.com")
    make_membership(factory, lawyer.user_id, role="lawyer")
    assert login(client, "lawyer@example.com").status_code == 200
    assert client.get("/app/legal").status_code == 200
    assert client.get("/app/accounting").status_code == 403

    csrf = client.cookies.get(auth.CSRF_COOKIE)
    client.post("/auth/logout", data={"csrf_token": csrf})

    accountant = make_user(factory, email="accountant@example.com")
    make_membership(factory, accountant.user_id, role="accountant")
    assert login(client, "accountant@example.com").status_code == 200
    assert client.get("/app/accounting").status_code == 200
    assert client.get("/app/legal").status_code == 403


def test_superadmin_overview_and_navigation(client, factory):
    make_user(factory, email="root@example.com", superadmin=True)
    assert login(client, "root@example.com").status_code == 200
    page = client.get("/app")
    assert page.status_code == 200
    assert 'href="/app/companies"' in page.text
    assert "Компании" in page.text
    assert "Пользователи" in page.text
    assert client.get("/app/companies").status_code == 200


def test_overview_counts_are_scoped_to_active_tenant(client, factory):
    user = make_user(factory, email="scoped@example.com")
    make_membership(factory, user.user_id, role="director")
    with factory() as s:
        s.add(models.Tenant(tenant_id="other", name="Другая организация"))
        for index in range(5):
            s.add(
                models.Project(
                    project_id=f"other-{index}",
                    tenant_id="other",
                    name=f"Чужой проект {index}",
                    timezone="Europe/Moscow",
                )
            )
        for index in range(4):
            s.add(
                models.Participant(
                    participant_id=f"other-dev-{index}",
                    tenant_id="other",
                    display_name=f"Чужой человек {index}",
                )
            )
        s.commit()
    assert login(client, "scoped@example.com").status_code == 200
    page = client.get("/app")
    assert page.status_code == 200
    values = re.findall(r'stat__value">([^<]+)<', page.text)
    assert values[:3] == ["1", "1", "1"]


def test_client_ip_uses_last_forwarded_hop():
    from starlette.requests import Request

    old = settings.trust_proxy_headers
    object.__setattr__(settings, "trust_proxy_headers", True)
    try:
        request = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/",
                "headers": [(b"x-forwarded-for", b"1.2.3.4, 10.0.0.7")],
                "client": ("127.0.0.1", 1234),
                "server": ("test", 80),
                "scheme": "http",
                "query_string": b"",
            }
        )
        assert web.client_ip(request) == "10.0.0.7"
    finally:
        object.__setattr__(settings, "trust_proxy_headers", old)


def test_static_css_is_served(client):
    response = client.get("/static/app.css")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")
    assert "--accent" in response.text


def test_logout_requires_csrf(client, factory):
    logged_in_client(client, factory)
    response = client.post(
        "/auth/logout", data={"csrf_token": "wrong"}, follow_redirects=False
    )
    assert response.status_code == 403
    assert client.get("/auth/me").status_code == 200
