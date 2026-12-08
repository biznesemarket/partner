"""Cookie-JSON API платформенной админки `/v1/admin/*` (Фаза 6).

Хелперы входа скопированы локально из `tests/test_accounting_api.py`.
Проверяем: доступ только суперадмина, CSRF, CRUD компаний/тарифов,
подписки, счета и платформенные платежи, выпуск/продление/отзыв лицензий
с показом ключа только в ответе на выпуск.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from partner_server import auth, models
from partner_server.config import settings

PASSWORD = "strong-pass-1"


def make_user(
    factory,
    *,
    email: str,
    password: str = PASSWORD,
    name: str = "Пользователь",
    superadmin: bool = False,
) -> models.User:
    user = models.User(
        user_id=f"usr-{auth.hash_token(email)[:12]}",
        email=auth.normalize_email(email),
        password_hash=auth.hash_password(password),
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
    membership = models.TenantMembership(
        membership_id=f"mem-{auth.hash_token(user_id + tenant_id)[:12]}",
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        status="active",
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


def login(client, email: str, password: str = PASSWORD):
    token = csrf_from(client)
    return client.post(
        "/auth/login",
        data={
            "email": email,
            "password": password,
            "csrf_token": token,
            "next": "/app",
        },
        follow_redirects=True,
    )


def api_csrf(client) -> str:
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token, "CSRF-cookie не установлена"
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
    user = make_user(factory, email="root@example.com", name="Владелец", superadmin=True)
    return user


def _post(client, path: str, payload: dict, *, csrf: bool = True):
    headers = {"X-CSRF-Token": api_csrf(client)} if csrf else {}
    return client.post(path, json=payload, headers=headers)


def test_admin_api_requires_superadmin(client, factory):
    company = make_user(factory, email="director@example.com", name="Директор")
    make_membership(factory, company.user_id)
    login(client, "director@example.com")
    response = client.get("/v1/admin/overview")
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "role_denied"
    with factory() as s:
        assert s.scalar(
            select(func.count())
            .select_from(models.AuditLog)
            .where(models.AuditLog.action == "access.denied")
        )


def test_admin_api_requires_session(client):
    response = client.get("/v1/admin/overview")
    assert response.status_code == 401


def test_admin_api_plan_tenant_subscription_invoice_flow(client, factory):
    _superadmin(factory)
    login(client, "root@example.com")

    plan = _post(
        client,
        "/v1/admin/plans",
        {
            "code": "basic",
            "name": "Базовый",
            "price_cents": 3_000_000,
            "period": "month",
            "max_projects": 1,
            "max_people": 10,
        },
    )
    assert plan.status_code == 201, plan.text
    plan_id = plan.json()["plan"]["plan_id"]

    tenant = _post(
        client,
        "/v1/admin/tenants",
        {"tenant_id": "acme", "name": "Acme"},
    )
    assert tenant.status_code == 201, tenant.text
    assert tenant.json()["tenant"]["status"] == "active"

    subscription = _post(
        client,
        "/v1/admin/subscriptions",
        {
            "tenant_id": "acme",
            "plan_id": plan_id,
            "period_start": "2026-12-01",
            "period_end": "2026-12-31",
            "seats": 2,
        },
    )
    assert subscription.status_code == 201, subscription.text
    subscription_id = subscription.json()["subscription"]["subscription_id"]
    assert subscription.json()["subscription"]["amount_cents"] == 3_000_000

    invoice = _post(
        client,
        "/v1/admin/invoices",
        {
            "tenant_id": "acme",
            "subscription_id": subscription_id,
            "due_at": "2026-12-31",
        },
    )
    assert invoice.status_code == 201, invoice.text
    invoice_id = invoice.json()["invoice"]["invoice_id"]
    assert invoice.json()["invoice"]["amount_cents"] == 3_000_000

    paid = _post(
        client,
        f"/v1/admin/invoices/{invoice_id}/pay",
        {"method": "bank", "reference": "P-1", "comment": "оплата"},
    )
    assert paid.status_code == 200, paid.text
    assert paid.json()["invoice"]["status"] == "paid"
    assert paid.json()["payment"]["amount_cents"] == 3_000_000

    again = _post(client, f"/v1/admin/invoices/{invoice_id}/pay", {})
    assert again.status_code == 409

    with factory() as s:
        assert s.scalar(select(func.count()).select_from(models.Payment)) == 1
        assert s.scalar(select(func.count()).select_from(models.Payout)) == 0
        assert s.get(models.Tenant, "acme").plan_id == plan_id


def test_admin_api_license_key_shown_once(client, factory, license_secret):
    _superadmin(factory)
    login(client, "root@example.com")
    expires = (date.today() + timedelta(days=365)).isoformat()
    issued = _post(
        client,
        "/v1/admin/licenses",
        {"tenant_id": "fonii", "edition": "pro", "expires_at": expires},
    )
    assert issued.status_code == 201, issued.text
    body = issued.json()
    assert body["key"].startswith("PARTNER.fonii.pro.")
    assert body["secret"] == "test-platform-secret"
    license_id = body["license"]["license_id"]
    assert "key" not in json.dumps(body["license"])
    assert "secret" not in json.dumps(body["license"])

    listing = client.get("/v1/admin/licenses")
    assert listing.status_code == 200
    payload = listing.json()
    assert payload["total"] == 1
    assert "key" not in json.dumps(payload)
    assert "secret" not in json.dumps(payload)
    assert payload["items"][0]["fingerprint"].endswith("…")

    renewed_expires = (date.today() + timedelta(days=730)).isoformat()
    renewed = _post(
        client,
        f"/v1/admin/licenses/{license_id}/renew",
        {"expires_at": renewed_expires},
    )
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["key"] != body["key"]
    assert renewed.json()["secret"] == body["secret"]

    renewed_id = renewed.json()["license"]["license_id"]
    revoked = _post(
        client,
        f"/v1/admin/licenses/{renewed_id}/revoke",
        {"reason": "нарушение условий"},
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["license"]["state"] == "revoked"

    with factory() as s:
        stored = s.get(models.License, renewed_id)
        assert body["key"] not in json.dumps(
            {c: getattr(stored, c) for c in ("key_fingerprint", "secret_fingerprint")}
        )
        assert stored.revoke_reason == "нарушение условий"


def test_admin_api_csrf_required(client, factory):
    _superadmin(factory)
    login(client, "root@example.com")
    response = client.post(
        "/v1/admin/plans",
        json={
            "code": "pro",
            "name": "Про",
            "price_cents": 7_500_000,
            "period": "month",
        },
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "csrf_missing"


def test_admin_api_lists_and_filters(client, factory):
    _superadmin(factory)
    login(client, "root@example.com")
    _post(
        client,
        "/v1/admin/plans",
        {
            "code": "pro",
            "name": "Про",
            "price_cents": 7_500_000,
            "period": "month",
        },
    )
    plans = client.get("/v1/admin/plans")
    assert plans.status_code == 200 and plans.json()["total"] == 1
    overview = client.get("/v1/admin/overview")
    assert overview.status_code == 200
    assert overview.json()["tenants_total"] == 1
    usage = client.get("/v1/admin/usage")
    assert usage.status_code == 200 and usage.json()["total"] == 1
    audit = client.get("/v1/admin/audit", params={"limit": 5})
    assert audit.status_code == 200
    assert any(
        entry["action"] == "admin.plan.created" for entry in audit.json()["items"]
    )

