"""Фаза 6, задачи 1–2: схема платформенной админки и доменные операции.

Проверяем модели plans/subscriptions/invoices/payments/licenses, колонки
tenant.status/plan_id, вычисляемые состояния счёта/лицензии, CRUD тарифов
и компаний, а также замену подписки с синхронизацией tenant.plan_id.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select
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


def test_plan_crud_and_archive(factory):
    with factory() as s:
        plan = platform_admin.create_plan(
            s,
            code="basic",
            name="Базовый",
            price_cents=3_000_000,
            period="month",
            max_projects=1,
            max_people=10,
            features={"legal": True},
            actor="user:u1",
        )
        assert plan.plan_id.startswith("plan-")
        assert plan.status == "active"
        assert plan.features_json == {"legal": True}
        assert plan.created_by == "user:u1"

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.create_plan(
                s,
                code="basic",
                name="Дубль",
                price_cents=1_000,
                period="month",
                max_projects=None,
                max_people=None,
                features={},
                actor="user:u1",
            )
        assert err.value.code == "plan_code_conflict"
        assert err.value.status == 409

        plan = platform_admin.update_plan(
            s,
            plan,
            name="Старт",
            price_cents=2_500_000,
            actor="user:u1",
        )
        assert plan.name == "Старт"
        assert plan.price_cents == 2_500_000
        assert plan.period == "month"

        plan = platform_admin.archive_plan(s, plan, actor="user:u1")
        assert plan.status == "archived"
        assert plan not in platform_admin.list_plans(s)
        assert plan in platform_admin.list_plans(s, include_archived=True)

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.set_subscription(
                s,
                tenant_id="fonii",
                plan_id=plan.plan_id,
                period_start="2026-12-01",
                period_end="2026-12-31",
                seats=1,
                actor="user:u1",
            )
        assert err.value.code == "plan_archived"
        assert err.value.status == 409

        actions = {
            entry.action
            for entry in s.scalars(
                select(models.AuditLog).where(models.AuditLog.entity == "plans")
            ).all()
        }
        assert {
            "admin.plan.created",
            "admin.plan.updated",
            "admin.plan.archived",
        } <= actions


def test_tenant_crud_and_status(factory):
    with factory() as s:
        tenant = platform_admin.create_tenant(
            s, tenant_id="acme", name="Acme", actor="user:u1"
        )
        assert tenant.status == "active"

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.create_tenant(
                s, tenant_id="acme", name="Дубль", actor="user:u1"
            )
        assert err.value.code == "tenant_id_conflict"
        assert err.value.status == 409

        tenant = platform_admin.update_tenant(
            s, tenant, name="Acme Corp", status="suspended", actor="user:u1"
        )
        assert tenant.name == "Acme Corp"
        assert tenant.status == "suspended"

        assert [t.tenant_id for t in platform_admin.list_tenants(s, q="ACME")] == [
            "acme"
        ]
        assert [t.tenant_id for t in platform_admin.list_tenants(s, q="фонии")] == [
            "fonii"
        ]
        assert [
            t.tenant_id
            for t in platform_admin.list_tenants(s, status="suspended")
        ] == ["acme"]
        assert "acme" not in [
            t.tenant_id for t in platform_admin.list_tenants(s, status="active")
        ]

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.update_tenant(
                s, tenant, status="blocked", actor="user:u1"
            )
        assert err.value.code == "tenant_status_invalid"
        assert err.value.status == 422

        actions = {
            entry.action
            for entry in s.scalars(
                select(models.AuditLog).where(models.AuditLog.entity == "tenants")
            ).all()
        }
        assert {"admin.tenant.created", "admin.tenant.updated"} <= actions


def test_subscription_replaces_active_and_syncs_tenant(factory):
    with factory() as s:
        plan_a = platform_admin.create_plan(
            s,
            code="plan-a",
            name="Тариф A",
            price_cents=3_000_000,
            period="month",
            max_projects=1,
            max_people=5,
            features={},
            actor="user:u1",
        )
        plan_b = platform_admin.create_plan(
            s,
            code="plan-b",
            name="Тариф B",
            price_cents=5_000_000,
            period="month",
            max_projects=3,
            max_people=20,
            features={},
            actor="user:u1",
        )

        sub_a = platform_admin.set_subscription(
            s,
            tenant_id="fonii",
            plan_id=plan_a.plan_id,
            period_start="2026-12-01",
            period_end="2026-12-31",
            seats=2,
            actor="user:u1",
        )
        assert sub_a.status == "active"
        assert sub_a.amount_cents == plan_a.price_cents
        assert s.get(models.Tenant, "fonii").plan_id == plan_a.plan_id

        sub_b = platform_admin.set_subscription(
            s,
            tenant_id="fonii",
            plan_id=plan_b.plan_id,
            period_start="2027-01-01",
            period_end="2027-01-31",
            seats=3,
            actor="user:u1",
        )
        s.refresh(sub_a)
        assert sub_a.status == "cancelled"
        assert sub_b.status == "active"
        assert sub_b.amount_cents == plan_b.price_cents
        assert s.get(models.Tenant, "fonii").plan_id == plan_b.plan_id

        history = platform_admin.list_subscriptions(s, tenant_id="fonii")
        assert len(history) == 2
        assert [
            sub.subscription_id
            for sub in platform_admin.list_subscriptions(
                s, tenant_id="fonii", status="active"
            )
        ] == [sub_b.subscription_id]

        sub_b = platform_admin.cancel_subscription(s, sub_b, actor="user:u1")
        assert sub_b.status == "cancelled"
        assert s.get(models.Tenant, "fonii").plan_id is None

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.cancel_subscription(s, sub_b, actor="user:u1")
        assert err.value.code == "subscription_status_invalid"
        assert err.value.status == 409

        tenant_data = platform_admin.serialize_tenant(
            s, s.get(models.Tenant, "fonii")
        )
        assert tenant_data["tenant_id"] == "fonii"
        assert tenant_data["active_subscription"] is None
        assert tenant_data["projects_count"] == 1
        assert tenant_data["participants_count"] == 1
        assert "amount_cents" not in tenant_data

        subscription_data = platform_admin.serialize_subscription(s, sub_b)
        assert subscription_data["subscription_id"] == sub_b.subscription_id
        assert subscription_data["plan_id"] == plan_b.plan_id
        assert subscription_data["status"] == "cancelled"
        assert subscription_data["amount_cents"] == plan_b.price_cents

        actions = {
            entry.action
            for entry in s.scalars(
                select(models.AuditLog).where(
                    models.AuditLog.entity == "subscriptions"
                )
            ).all()
        }
        assert {"admin.subscription.saved", "admin.subscription.cancelled"} <= actions


def test_subscription_rejects_inactive_tenant(factory):
    with factory() as s:
        plan = platform_admin.create_plan(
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
        tenant = s.get(models.Tenant, "fonii")
        platform_admin.update_tenant(
            s, tenant, status="suspended", actor="user:u1"
        )

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.set_subscription(
                s,
                tenant_id="fonii",
                plan_id=plan.plan_id,
                period_start="2026-12-01",
                period_end="2026-12-31",
                seats=1,
                actor="user:u1",
            )
        assert err.value.code == "tenant_inactive"
        assert err.value.status == 409
        assert platform_admin.list_subscriptions(s, tenant_id="fonii") == []
        assert s.get(models.Tenant, "fonii").plan_id is None


def test_features_must_be_json_serializable(factory):
    with factory() as s:
        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.create_plan(
                s,
                code="basic",
                name="Базовый",
                price_cents=3_000_000,
                period="month",
                max_projects=1,
                max_people=10,
                features={"legal": object()},
                actor="user:u1",
            )
        assert err.value.code == "features_invalid"
        assert err.value.status == 422
        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.create_plan(
                s,
                code="nan",
                name="NaN",
                price_cents=1,
                period="month",
                max_projects=None,
                max_people=None,
                features={"legal": float("nan")},
                actor="user:u1",
            )
        assert err.value.code == "features_invalid"
        assert err.value.status == 422
        assert platform_admin.list_plans(s, include_archived=True) == []


def test_cancel_subscription_clears_plan_and_keeps_row(factory):
    with factory() as s:
        plan = platform_admin.create_plan(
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
        subscription = platform_admin.set_subscription(
            s,
            tenant_id="fonii",
            plan_id=plan.plan_id,
            period_start="2026-12-01",
            period_end="2026-12-31",
            seats=2,
            actor="user:u1",
        )
        assert s.get(models.Tenant, "fonii").plan_id == plan.plan_id

        cancelled = platform_admin.cancel_subscription(
            s, subscription, actor="user:u1"
        )
        assert cancelled.status == "cancelled"
        assert s.get(models.Tenant, "fonii").plan_id is None
        rows = platform_admin.list_subscriptions(s, tenant_id="fonii")
        assert len(rows) == 1
        assert rows[0].subscription_id == subscription.subscription_id
        assert rows[0].status == "cancelled"
