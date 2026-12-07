"""HTML-страницы платформенной админки (Фаза 6).

Проверяем доступ только суперадмину, создание компании, подписку, счёт
и оплату, выпуск лицензии с показом ключа один раз, отображение
просроченной лицензии, экранирование XSS и CSRF.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from partner_server import auth, models, platform_admin
from partner_server.config import settings

PASSWORD = "strong-pass-1"


def make_user(factory, *, email: str, name: str = "Пользователь", superadmin: bool = False):
    user = models.User(
        user_id=f"usr-{auth.hash_token(email)[:12]}",
        email=auth.normalize_email(email),
        password_hash=auth.hash_password(PASSWORD),
        name=name,
        status="active",
        is_superadmin=superadmin,
        created_at=auth.now_iso(),
    )
    with factory() as s:
        s.add(user)
        s.commit()
    return user


def make_membership(factory, user_id: str, tenant_id: str = "fonii", role: str = "director"):
    with factory() as s:
        s.add(models.TenantMembership(
            membership_id=f"mem-{auth.hash_token(user_id + tenant_id)[:12]}",
            user_id=user_id,
            tenant_id=tenant_id,
            role=role,
            status="active",
            created_at=auth.now_iso(),
            accepted_at=auth.now_iso(),
        ))
        s.commit()


def csrf_from(client, path: str = "/app/login") -> str:
    response = client.get(path)
    assert response.status_code == 200, response.text
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token
    return token


def login(client, email: str = "root@example.com"):
    token = csrf_from(client)
    return client.post(
        "/auth/login",
        data={"email": email, "password": PASSWORD, "csrf_token": token, "next": "/app"},
        follow_redirects=True,
    )


def form_csrf(client) -> str:
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token
    return token


@pytest.fixture()
def license_secret():
    old = settings.license_secret
    object.__setattr__(settings, "license_secret", "test-platform-secret")
    try:
        yield
    finally:
        object.__setattr__(settings, "license_secret", old)


def _superadmin(factory):
    make_user(factory, email="root@example.com", name="Владелец", superadmin=True)


def _plan(factory) -> models.Plan:
    with factory() as s:
        return platform_admin.create_plan(
            s,
            code="basic",
            name="Базовый",
            price_cents=3_000_000,
            period="month",
            max_projects=1,
            max_people=10,
            features={},
            actor="user:u1",
        )


def test_companies_page_requires_superadmin(client, factory):
    user = make_user(factory, email="director@example.com", name="Директор")
    make_membership(factory, user.user_id)
    login(client, "director@example.com")
    response = client.get("/app/companies")
    assert response.status_code == 403


def test_companies_page_and_create_company(client, factory):
    _superadmin(factory)
    login(client)
    response = client.get("/app/companies")
    assert response.status_code == 200
    assert "Компании" in response.text

    created = client.post(
        "/app/companies",
        data={
            "csrf_token": form_csrf(client),
            "tenant_id": "acme",
            "name": "Acme",
            "status": "active",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    assert created.headers["location"] == "/app/companies/acme"

    page = client.get("/app/companies/acme")
    assert page.status_code == 200
    assert "Acme" in page.text


def test_company_subscription_invoice_and_payment(client, factory):
    _superadmin(factory)
    login(client)
    plan = _plan(factory)
    client.post(
        "/app/companies",
        data={
            "csrf_token": form_csrf(client),
            "tenant_id": "acme",
            "name": "Acme",
            "status": "active",
        },
    )
    subscription = client.post(
        "/app/companies/acme/subscription",
        data={
            "csrf_token": form_csrf(client),
            "plan_id": plan.plan_id,
            "period_start": "2026-12-01",
            "period_end": "2026-12-31",
            "seats": "2",
        },
        follow_redirects=False,
    )
    assert subscription.status_code == 303
    with factory() as s:
        sub = s.query(models.Subscription).filter_by(tenant_id="acme").one()
        assert s.get(models.Tenant, "acme").plan_id == plan.plan_id

    invoice = client.post(
        "/app/companies/acme/invoices",
        data={
            "csrf_token": form_csrf(client),
            "subscription_id": sub.subscription_id,
            "amount_rub": "",
            "due_at": "2026-12-31",
        },
        follow_redirects=False,
    )
    assert invoice.status_code == 303
    with factory() as s:
        invoice_row = s.query(models.Invoice).filter_by(tenant_id="acme").one()

    paid = client.post(
        f"/app/companies/acme/invoices/{invoice_row.invoice_id}/pay",
        data={
            "csrf_token": form_csrf(client),
            "method": "bank",
            "reference": "P-1",
            "comment": "оплата",
        },
        follow_redirects=False,
    )
    assert paid.status_code == 303
    with factory() as s:
        assert s.get(models.Invoice, invoice_row.invoice_id).status == "paid"
        assert s.query(models.Payment).count() == 1
        assert s.query(models.Payout).count() == 0


def test_license_key_shown_once_and_expired_state(client, factory, license_secret):
    _superadmin(factory)
    login(client)
    client.post(
        "/app/companies",
        data={
            "csrf_token": form_csrf(client),
            "tenant_id": "acme",
            "name": "Acme",
            "status": "active",
        },
    )
    expires = (date.today() + timedelta(days=365)).isoformat()
    issued = client.post(
        "/app/companies/acme/licenses",
        data={
            "csrf_token": form_csrf(client),
            "edition": "pro",
            "expires_at": expires,
        },
    )
    assert issued.status_code == 200
    assert "PARTNER.acme.pro." in issued.text
    assert "test-platform-secret" in issued.text

    reloaded = client.get("/app/companies/acme")
    assert "PARTNER.acme.pro." not in reloaded.text
    assert "test-platform-secret" not in reloaded.text

    with factory() as s:
        license = s.query(models.License).filter_by(tenant_id="acme").one()
        license.expires_at = (date.today() - timedelta(days=30)).isoformat()
        s.commit()

    page = client.get("/app/companies/acme")
    assert "Истекла" in page.text


def test_company_name_is_escaped(client, factory):
    _superadmin(factory)
    login(client)
    client.post(
        "/app/companies",
        data={
            "csrf_token": form_csrf(client),
            "tenant_id": "xss",
            "name": "<script>alert(1)</script>",
            "status": "active",
        },
    )
    page = client.get("/app/companies")
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text


def test_company_form_requires_csrf(client, factory):
    _superadmin(factory)
    login(client)
    response = client.post(
        "/app/companies",
        data={"tenant_id": "nocsrf", "name": "No CSRF", "status": "active"},
    )
    assert response.status_code == 403
