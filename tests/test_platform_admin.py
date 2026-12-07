"""Фаза 6, задача 1: ORM-схема платформенной админки и чистые функции.

Проверяем модели plans/subscriptions/invoices/payments/licenses, колонки
tenant.status/plan_id и вычисляемые состояния счёта/лицензии.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy.exc import IntegrityError

from partner_server import models, platform_admin


def _plan(**overrides) -> models.Plan:
    values = {
        "plan_id": "plan-basic",
        "code": "basic",
        "name": "Базовый",
        "price_cents": 3_000_000,
        "period": "month",
        "max_projects": 1,
        "max_people": 10,
        "features_json": {"legal": True},
        "status": "active",
        "created_at": "2026-12-07T00:00:00+00:00",
    }
    values.update(overrides)
    return models.Plan(**values)


def test_plan_defaults_and_constraints(factory):
    with factory() as s:
        plan = models.Plan(
            plan_id="plan-basic",
            code="basic",
            name="Базовый",
            price_cents=3_000_000,
            period="month",
            max_projects=1,
            max_people=10,
            created_at="2026-12-07T00:00:00+00:00",
        )
        s.add(plan)
        s.commit()
        stored = s.get(models.Plan, "plan-basic")
        assert stored.status == "active"
        assert stored.features_json == {}


def test_plan_rejects_unknown_period(factory):
    with factory() as s:
        s.add(_plan(period="year"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_tenant_status_and_plan_link(factory):
    with factory() as s:
        plan = _plan()
        s.add(plan)
        s.commit()
        tenant = s.get(models.Tenant, "fonii")
        assert tenant.status == "active"
        tenant.plan_id = plan.plan_id
        s.commit()
        assert s.get(models.Tenant, "fonii").plan_id == "plan-basic"


def test_license_state_is_computed():
    lic = models.License(
        license_id="lic-1",
        tenant_id="fonii",
        edition="pro",
        key_fingerprint="a" * 64,
        secret_fingerprint="b" * 64,
        issued_at="2026-01-01T00:00:00+00:00",
        expires_at="2026-12-31",
        grace_days=14,
        status="active",
        created_by="user:u1",
    )
    assert (
        platform_admin.license_state(lic, today=date(2026, 12, 1))["state"]
        == "active"
    )
    assert (
        platform_admin.license_state(lic, today=date(2026, 12, 31))["state"]
        == "active"
    )
    assert (
        platform_admin.license_state(lic, today=date(2027, 1, 5))["state"]
        == "grace"
    )
    assert (
        platform_admin.license_state(lic, today=date(2027, 1, 14))["state"]
        == "expired"
    )
    assert (
        platform_admin.license_state(lic, today=date(2027, 2, 1))["state"]
        == "expired"
    )
    lic.status = "revoked"
    assert (
        platform_admin.license_state(lic, today=date(2026, 12, 1))["state"]
        == "revoked"
    )


def test_invoice_display_status_is_computed():
    invoice = models.Invoice(
        invoice_id="inv-1",
        tenant_id="fonii",
        number="INV-1",
        amount_cents=100_000,
        status="issued",
        issued_at="2026-12-01",
        due_at="2026-12-10",
        created_at="2026-12-01T00:00:00+00:00",
    )
    assert (
        platform_admin.invoice_display_status(invoice, today=date(2026, 12, 9))
        == "issued"
    )
    assert (
        platform_admin.invoice_display_status(invoice, today=date(2026, 12, 10))
        == "issued"
    )
    assert (
        platform_admin.invoice_display_status(invoice, today=date(2026, 12, 11))
        == "overdue"
    )
    invoice.status = "paid"
    assert (
        platform_admin.invoice_display_status(invoice, today=date(2026, 12, 11))
        == "paid"
    )
    invoice.status = "void"
    assert (
        platform_admin.invoice_display_status(invoice, today=date(2026, 12, 11))
        == "void"
    )
