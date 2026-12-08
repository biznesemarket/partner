"""Фаза 6, задачи 1–4: платформенная админка, счета, платежи и лицензии.

Проверяем модели plans/subscriptions/invoices/payments/licenses, колонки
tenant.status/plan_id, вычисляемые состояния счёта/лицензии, CRUD тарифов
и компаний, замену подписки с синхронизацией tenant.plan_id, выставление,
оплату и аннулирование счетов, а также выпуск, продление и отзыв лицензий
без хранения ключа и секрета в открытом виде.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from partner_server import licensing, models, platform_admin
from partner_server.config import Settings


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


def _subscribed_tenant(s, *, price_cents: int = 3_000_000):
    plan = platform_admin.create_plan(
        s,
        code="basic",
        name="Базовый",
        price_cents=price_cents,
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
    return subscription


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


def test_invoice_create_and_number(factory):
    with factory() as s:
        subscription = _subscribed_tenant(s)
        today = date.today()
        due_at = (today + timedelta(days=7)).isoformat()

        invoice = platform_admin.create_invoice(
            s,
            tenant_id="fonii",
            subscription_id=subscription.subscription_id,
            due_at=due_at,
            actor="user:u1",
        )
        assert invoice.status == "issued"
        assert invoice.amount_cents == subscription.amount_cents
        assert invoice.subscription_id == subscription.subscription_id
        assert invoice.issued_at == today.isoformat()
        assert invoice.due_at == due_at
        assert re.fullmatch(r"INV-\d{6}-[0-9A-F]{6}", invoice.number)

        data = platform_admin.serialize_invoice(s, invoice)
        assert data["number"] == invoice.number
        assert data["tenant_name"] == "ООО ФОНИИ"
        assert data["plan_name"] == "Базовый"
        assert data["display_status"] == "issued"
        assert data["amount_cents"] == subscription.amount_cents
        assert data["paid_at"] is None

        explicit = platform_admin.create_invoice(
            s,
            tenant_id="fonii",
            amount_cents=123_400,
            due_at=due_at,
            actor="user:u1",
        )
        assert explicit.amount_cents == 123_400
        assert explicit.subscription_id is None

        rows = platform_admin.list_invoices(s, tenant_id="fonii")
        assert [row.invoice_id for row in rows] == sorted(
            (row.invoice_id for row in rows), reverse=True
        )
        assert rows[0].issued_at == today.isoformat()

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.create_invoice(
                s, tenant_id="unknown", amount_cents=100, due_at=due_at,
                actor="user:u1",
            )
        assert err.value.code == "tenant_not_found"
        assert err.value.status == 404

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.create_invoice(
                s, tenant_id="fonii", due_at=due_at, actor="user:u1"
            )
        assert err.value.code == "invoice_amount_invalid"
        assert err.value.status == 422

        entries = s.scalars(
            select(models.AuditLog).where(models.AuditLog.entity == "invoices")
        ).all()
        created = [entry for entry in entries if entry.action == "admin.invoice.created"]
        assert len(created) == 2
        assert all(entry.tenant_id == "fonii" for entry in created)


def test_mark_paid_creates_platform_payment_and_audit(factory):
    with factory() as s:
        today = date.today()
        invoice = platform_admin.create_invoice(
            s,
            tenant_id="fonii",
            amount_cents=3_000_000,
            due_at=(today + timedelta(days=7)).isoformat(),
            actor="user:u1",
        )

        paid, payment = platform_admin.mark_invoice_paid(
            s,
            invoice,
            method="bank_transfer",
            reference="TX-2026-001",
            comment="Оплачено по счёту",
            actor="user:u1",
        )
        assert paid.status == "paid"
        assert paid.paid_at is not None
        assert payment.status == "recorded"
        assert payment.amount_cents == invoice.amount_cents
        assert payment.invoice_id == invoice.invoice_id
        assert payment.tenant_id == "fonii"
        assert payment.method == "bank_transfer"
        assert payment.created_by == "user:u1"

        payments = platform_admin.list_payments(s, tenant_id="fonii")
        assert [row.payment_id for row in payments] == [payment.payment_id]
        assert list(s.scalars(select(models.Payout)).all()) == []

        payment_data = platform_admin.serialize_payment(s, payment)
        assert payment_data["invoice_number"] == invoice.number
        assert payment_data["tenant_name"] == "ООО ФОНИИ"
        assert payment_data["amount_cents"] == invoice.amount_cents
        assert payment_data["status"] == "recorded"

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.mark_invoice_paid(
                s,
                invoice,
                method="bank_transfer",
                reference="TX-2026-002",
                comment="Повтор",
                actor="user:u1",
            )
        assert err.value.code == "invoice_not_payable"
        assert err.value.status == 409
        assert len(platform_admin.list_payments(s, tenant_id="fonii")) == 1

        actions = {
            entry.action
            for entry in s.scalars(
                select(models.AuditLog).where(
                    models.AuditLog.entity.in_(("invoices", "payments"))
                )
            ).all()
        }
        assert {
            "admin.invoice.created",
            "admin.invoice.paid",
            "admin.payment.recorded",
        } <= actions


def test_void_rules_and_overdue_display(factory):
    with factory() as s:
        today = date.today()
        overdue = platform_admin.create_invoice(
            s,
            tenant_id="fonii",
            amount_cents=100_000,
            due_at=(today - timedelta(days=1)).isoformat(),
            actor="user:u1",
        )
        assert (
            platform_admin.serialize_invoice(s, overdue)["display_status"]
            == "overdue"
        )
        assert platform_admin.list_invoices(s, status="issued") == [overdue]

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.void_invoice(
                s, overdue, reason="нет", actor="user:u1"
            )
        assert err.value.code == "invoice_void_reason_invalid"
        assert err.value.status == 422
        assert s.get(models.Invoice, overdue.invoice_id).status == "issued"

        voided = platform_admin.void_invoice(
            s, overdue, reason="Счёт выставлен ошибочно", actor="user:u1"
        )
        assert voided.status == "void"
        assert platform_admin.list_invoices(s, status="void") == [voided]
        assert platform_admin.list_invoices(s, status="issued") == []

        paid = platform_admin.create_invoice(
            s,
            tenant_id="fonii",
            amount_cents=200_000,
            due_at=(today + timedelta(days=7)).isoformat(),
            actor="user:u1",
        )
        platform_admin.mark_invoice_paid(
            s,
            paid,
            method="card",
            reference="TX-2026-003",
            comment="",
            actor="user:u1",
        )
        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.void_invoice(
                s, paid, reason="Оплаченный счёт нельзя аннулировать",
                actor="user:u1",
            )
        assert err.value.status == 409
        assert s.get(models.Invoice, paid.invoice_id).status == "paid"

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.void_invoice(
                s, voided, reason="Повторное аннулирование",
                actor="user:u1",
            )
        assert err.value.code == "invoice_not_voidable"
        assert err.value.status == 409

        actions = {
            entry.action
            for entry in s.scalars(
                select(models.AuditLog).where(
                    models.AuditLog.entity == "invoices"
                )
            ).all()
        }
        assert "admin.invoice.voided" in actions


def test_invoice_rejects_foreign_or_unknown_subscription(factory):
    with factory() as s:
        subscription = _subscribed_tenant(s)
        platform_admin.create_tenant(
            s, tenant_id="acme", name="Acme", actor="user:u1"
        )
        foreign = platform_admin.set_subscription(
            s,
            tenant_id="acme",
            plan_id=subscription.plan_id,
            period_start="2026-12-01",
            period_end="2026-12-31",
            seats=1,
            actor="user:u1",
        )
        due_at = (date.today() + timedelta(days=7)).isoformat()

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.create_invoice(
                s,
                tenant_id="fonii",
                subscription_id=foreign.subscription_id,
                due_at=due_at,
                actor="user:u1",
            )
        assert err.value.code == "invoice_subscription_mismatch"
        assert err.value.status == 422

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.create_invoice(
                s,
                tenant_id="fonii",
                subscription_id="sub-unknown",
                due_at=due_at,
                actor="user:u1",
            )
        assert err.value.code == "subscription_not_found"
        assert err.value.status == 404
        assert platform_admin.list_invoices(s) == []


def test_invoice_number_collision_returns_conflict(factory, monkeypatch):
    with factory() as s:
        due_at = (date.today() + timedelta(days=7)).isoformat()
        first = platform_admin.create_invoice(
            s,
            tenant_id="fonii",
            amount_cents=100_000,
            due_at=due_at,
            actor="user:u1",
        )
        monkeypatch.setattr(
            platform_admin,
            "_new_invoice_number",
            lambda db, issued_at: first.number,
        )

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.create_invoice(
                s,
                tenant_id="fonii",
                amount_cents=200_000,
                due_at=due_at,
                actor="user:u1",
            )
        assert err.value.code == "invoice_number_conflict"
        assert err.value.status == 409
        assert [
            row.invoice_id for row in platform_admin.list_invoices(s)
        ] == [first.invoice_id]


def test_payment_rejects_invalid_method_and_reference(factory):
    with factory() as s:
        invoice = platform_admin.create_invoice(
            s,
            tenant_id="fonii",
            amount_cents=100_000,
            due_at=(date.today() + timedelta(days=7)).isoformat(),
            actor="user:u1",
        )
        cases = (
            {"method": "", "reference": "TX-1"},
            {"method": "card", "reference": " "},
            {"method": "x" * 33, "reference": "TX-1"},
            {"method": "card", "reference": "x" * 129},
        )
        for values in cases:
            with pytest.raises(platform_admin.AdminError) as err:
                platform_admin.mark_invoice_paid(
                    s,
                    invoice,
                    comment="",
                    actor="user:u1",
                    **values,
                )
            assert err.value.code == "invoice_payment_invalid"
            assert err.value.status == 422
        assert s.get(models.Invoice, invoice.invoice_id).status == "issued"
        assert platform_admin.list_payments(s) == []


def test_payment_is_unique_per_invoice(factory):
    with factory() as s:
        invoice = platform_admin.create_invoice(
            s,
            tenant_id="fonii",
            amount_cents=100_000,
            due_at=(date.today() + timedelta(days=7)).isoformat(),
            actor="user:u1",
        )
        platform_admin.mark_invoice_paid(
            s,
            invoice,
            method="card",
            reference="TX-2026-004",
            comment="",
            actor="user:u1",
        )
        s.add(
            models.Payment(
                payment_id="pay-duplicate",
                tenant_id="fonii",
                invoice_id=invoice.invoice_id,
                amount_cents=invoice.amount_cents,
                status="recorded",
                paid_at="2026-12-07T00:00:00+00:00",
                method="card",
                reference="TX-2026-005",
                comment="",
                created_at="2026-12-07T00:00:00+00:00",
                created_by="user:u1",
            )
        )
        with pytest.raises(IntegrityError):
            s.flush()
        s.rollback()
        assert len(platform_admin.list_payments(s)) == 1


def test_mark_paid_maps_unique_conflict_to_admin_error(factory):
    with factory() as s:
        invoice = platform_admin.create_invoice(
            s,
            tenant_id="fonii",
            amount_cents=100_000,
            due_at=(date.today() + timedelta(days=7)).isoformat(),
            actor="user:u1",
        )
        s.add(
            models.Payment(
                payment_id="pay-existing",
                tenant_id="fonii",
                invoice_id=invoice.invoice_id,
                amount_cents=invoice.amount_cents,
                status="recorded",
                paid_at="2026-12-07T00:00:00+00:00",
                method="card",
                reference="TX-2026-006",
                comment="",
                created_at="2026-12-07T00:00:00+00:00",
                created_by="user:u1",
            )
        )
        s.commit()

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.mark_invoice_paid(
                s,
                invoice,
                method="card",
                reference="TX-2026-007",
                comment="",
                actor="user:u1",
            )
        assert err.value.code == "invoice_already_paid"
        assert err.value.status == 409
        assert s.get(models.Invoice, invoice.invoice_id).status == "issued"
        assert len(platform_admin.list_payments(s)) == 1


@pytest.fixture()
def license_secret():
    """Подменить settings.license_secret на 64-hex и восстановить после теста."""
    from partner_server.config import settings

    old = settings.license_secret
    secret = "ab" * 32
    object.__setattr__(settings, "license_secret", secret)
    try:
        yield secret
    finally:
        object.__setattr__(settings, "license_secret", old)


def _audit_entries(s, entity: str):
    return s.scalars(
        select(models.AuditLog).where(models.AuditLog.entity == entity)
    ).all()


def test_issue_license_returns_key_once_and_stores_fingerprints(
    factory, license_secret
):
    with factory() as s:
        expires_at = (date.today() + timedelta(days=365)).isoformat()
        license, key, secret = platform_admin.issue_license(
            s,
            tenant_id="fonii",
            edition="pro",
            expires_at=expires_at,
            actor="user:u1",
        )

        assert key.startswith("PARTNER.fonii.pro.")
        assert re.fullmatch(r"[0-9a-f]{64}", secret)
        assert secret == license_secret
        assert license.status == "active"
        assert license.tenant_id == "fonii"
        assert license.edition == "pro"
        assert license.expires_at == expires_at
        assert license.grace_days == 14
        assert license.created_by == "user:u1"
        assert license.key_fingerprint == hashlib.sha256(key.encode()).hexdigest()
        assert (
            license.secret_fingerprint
            == hashlib.sha256(secret.encode()).hexdigest()
        )
        assert key not in (license.key_fingerprint, license.secret_fingerprint)
        assert secret not in (license.key_fingerprint, license.secret_fingerprint)
        assert not {"key", "secret"} & set(
            models.License.__table__.columns.keys()
        )

        stored = s.get(models.License, license.license_id)
        assert stored.key_fingerprint == license.key_fingerprint
        assert stored.secret_fingerprint == license.secret_fingerprint

        state = licensing.current_state(
            Settings(license_key=key, license_secret=secret)
        )
        assert (state.state, state.tenant_id, state.edition) == (
            "active",
            "fonii",
            "pro",
        )

        data = platform_admin.serialize_license(s, stored)
        assert "key" not in data and "secret" not in data
        assert data["license_id"] == stored.license_id
        assert data["tenant_id"] == "fonii"
        assert data["edition"] == "pro"
        assert data["status"] == "active"
        assert data["state"] == "active"
        assert isinstance(data["days_left"], int)
        assert data["issued_at"] == stored.issued_at
        assert data["expires_at"] == expires_at
        assert data["grace_days"] == 14
        assert data["fingerprint"] == stored.key_fingerprint[:12] + "…"
        assert data["revoked_at"] is None
        assert data["revoke_reason"] is None
        assert key not in json.dumps(data)
        assert secret not in json.dumps(data)

        issued = [
            entry
            for entry in _audit_entries(s, "licenses")
            if entry.action == "admin.license.issued"
        ]
        assert len(issued) == 1
        assert issued[0].tenant_id == "fonii"
        assert key not in json.dumps(issued[0].new_value)
        assert secret not in json.dumps(issued[0].new_value)
        assert stored.key_fingerprint[:12] in json.dumps(issued[0].new_value)

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.issue_license(
                s,
                tenant_id="unknown",
                edition="pro",
                expires_at=expires_at,
                actor="user:u1",
            )
        assert err.value.code == "tenant_not_found"
        assert err.value.status == 404

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.issue_license(
                s,
                tenant_id="fonii",
                edition="enterprise",
                expires_at=expires_at,
                actor="user:u1",
            )
        assert err.value.code == "license_edition_invalid"
        assert err.value.status == 422

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.issue_license(
                s,
                tenant_id="fonii",
                edition="pro",
                expires_at=(date.today() - timedelta(days=1)).isoformat(),
                actor="user:u1",
            )
        assert err.value.code == "license_expires_at_past"
        assert err.value.status == 422

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.issue_license(
                s,
                tenant_id="fonii",
                edition="pro",
                expires_at=expires_at,
                actor="user:u1",
            )
        assert err.value.code == "license_key_conflict"
        assert err.value.status == 409
        assert len(platform_admin.list_licenses(s, tenant_id="fonii")) == 1


def test_renew_and_revoke(factory, license_secret):
    with factory() as s:
        first_expires = (date.today() + timedelta(days=100)).isoformat()
        first, first_key, first_secret = platform_admin.issue_license(
            s,
            tenant_id="fonii",
            edition="pro",
            expires_at=first_expires,
            actor="user:u1",
        )

        renewed_expires = (date.today() + timedelta(days=365)).isoformat()
        renewed, renewed_key, renewed_secret = platform_admin.renew_license(
            s, first, expires_at=renewed_expires, actor="user:u1"
        )
        assert renewed.license_id != first.license_id
        assert renewed_key != first_key
        assert renewed_secret == first_secret == license_secret
        assert renewed.tenant_id == first.tenant_id
        assert renewed.edition == first.edition
        assert renewed.expires_at == renewed_expires
        assert renewed.grace_days == first.grace_days
        assert renewed.status == "active"
        assert s.get(models.License, first.license_id) is not None
        assert s.get(models.License, first.license_id).status == "active"

        renewed_data = platform_admin.serialize_license(s, renewed)
        assert "key" not in renewed_data and "secret" not in renewed_data
        assert renewed_key not in json.dumps(renewed_data)
        assert renewed_secret not in json.dumps(renewed_data)

        current = platform_admin.current_license(s, "fonii")
        assert current.license_id == renewed.license_id
        rows = platform_admin.list_licenses(s, tenant_id="fonii")
        assert [row.license_id for row in rows] == [
            renewed.license_id,
            first.license_id,
        ]

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.renew_license(
                s, renewed, expires_at=renewed.expires_at, actor="user:u1"
            )
        assert err.value.code == "license_expires_not_extended"
        assert err.value.status == 422

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.renew_license(
                s, renewed, expires_at=first_expires, actor="user:u1"
            )
        assert err.value.code == "license_expires_not_extended"
        assert err.value.status == 422

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.revoke_license(
                s, renewed, reason="нет", actor="user:u1"
            )
        assert err.value.code == "license_revoke_reason_invalid"
        assert err.value.status == 422
        assert s.get(models.License, renewed.license_id).status == "active"

        revoked = platform_admin.revoke_license(
            s, renewed, reason="Нарушение условий договора", actor="user:u1"
        )
        assert revoked.status == "revoked"
        assert revoked.revoked_at is not None
        assert revoked.revoke_reason == "Нарушение условий договора"
        assert platform_admin.license_state(revoked)["state"] == "revoked"

        revoked_data = platform_admin.serialize_license(s, revoked)
        assert "key" not in revoked_data and "secret" not in revoked_data
        assert renewed_key not in json.dumps(revoked_data)
        assert renewed_secret not in json.dumps(revoked_data)
        assert [
            row.license_id
            for row in platform_admin.list_licenses(s, state="revoked")
        ] == [renewed.license_id]
        assert [
            row.license_id
            for row in platform_admin.list_licenses(s, state="active")
        ] == [first.license_id]
        assert platform_admin.list_licenses(s, state="expired") == []

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.revoke_license(
                s, revoked, reason="нет", actor="user:u1"
            )
        assert err.value.code == "license_not_revocable"
        assert err.value.status == 409

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.renew_license(
                s, revoked, expires_at=renewed_expires, actor="user:u1"
            )
        assert err.value.code == "license_revoked"
        assert err.value.status == 409

        actions = {
            entry.action for entry in _audit_entries(s, "licenses")
        }
        assert {
            "admin.license.issued",
            "admin.license.renewed",
            "admin.license.revoked",
        } <= actions


def _stored_license(
    license_id: str,
    *,
    expires_at: str,
    fingerprint: str,
) -> models.License:
    return models.License(
        license_id=license_id,
        tenant_id="fonii",
        edition="basic",
        key_fingerprint=fingerprint * 64,
        secret_fingerprint="e" * 64,
        issued_at="2026-01-01T00:00:00+00:00",
        expires_at=expires_at,
        grace_days=14,
        status="active",
        created_by="user:u1",
    )


def test_license_invalid_expiry_format(factory, license_secret):
    with factory() as s:
        for value in ("not-a-date", "2026-13-40", "2026-1-1"):
            with pytest.raises(platform_admin.AdminError) as err:
                platform_admin.issue_license(
                    s,
                    tenant_id="fonii",
                    edition="pro",
                    expires_at=value,
                    actor="user:u1",
                )
            assert err.value.code == "license_expires_at_invalid"
            assert err.value.status == 422
        assert platform_admin.list_licenses(s) == []


def test_renew_rejects_stale_license(factory, license_secret):
    with factory() as s:
        first, _, _ = platform_admin.issue_license(
            s,
            tenant_id="fonii",
            edition="pro",
            expires_at=(date.today() + timedelta(days=100)).isoformat(),
            actor="user:u1",
        )
        renewed, _, _ = platform_admin.renew_license(
            s,
            first,
            expires_at=(date.today() + timedelta(days=365)).isoformat(),
            actor="user:u1",
        )

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.renew_license(
                s,
                first,
                expires_at=(date.today() + timedelta(days=730)).isoformat(),
                actor="user:u1",
            )
        assert err.value.code == "license_not_current"
        assert err.value.status == 409
        assert (
            platform_admin.current_license(s, "fonii").license_id
            == renewed.license_id
        )
        assert len(platform_admin.list_licenses(s, tenant_id="fonii")) == 2


def test_renew_rejects_past_expiry(factory, license_secret):
    with factory() as s:
        first, _, _ = platform_admin.issue_license(
            s,
            tenant_id="fonii",
            edition="pro",
            expires_at=(date.today() + timedelta(days=100)).isoformat(),
            actor="user:u1",
        )

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.renew_license(
                s,
                first,
                expires_at=(date.today() - timedelta(days=1)).isoformat(),
                actor="user:u1",
            )
        assert err.value.code == "license_expires_at_past"
        assert err.value.status == 422
        assert len(platform_admin.list_licenses(s, tenant_id="fonii")) == 1


def test_renew_expired_license(factory, license_secret):
    with factory() as s:
        expired = _stored_license(
            "lic-expired",
            expires_at=(date.today() - timedelta(days=30)).isoformat(),
            fingerprint="c",
        )
        s.add(expired)
        s.commit()
        assert platform_admin.license_state(expired)["state"] == "expired"

        new_expires = (date.today() + timedelta(days=365)).isoformat()
        renewed, key, secret = platform_admin.renew_license(
            s, expired, expires_at=new_expires, actor="user:u1"
        )
        assert renewed.license_id != expired.license_id
        assert renewed.expires_at == new_expires
        assert renewed.tenant_id == expired.tenant_id
        assert renewed.edition == expired.edition
        assert renewed.grace_days == expired.grace_days
        assert key.startswith("PARTNER.fonii.basic.")
        assert secret == license_secret
        assert (
            platform_admin.current_license(s, "fonii").license_id
            == renewed.license_id
        )


def test_list_licenses_grace_state_and_invalid_filter(factory):
    with factory() as s:
        grace = _stored_license(
            "lic-grace",
            expires_at=(date.today() - timedelta(days=3)).isoformat(),
            fingerprint="c",
        )
        expired = _stored_license(
            "lic-expired",
            expires_at=(date.today() - timedelta(days=30)).isoformat(),
            fingerprint="d",
        )
        s.add_all([grace, expired])
        s.commit()

        assert platform_admin.license_state(grace)["state"] == "grace"
        assert [
            row.license_id
            for row in platform_admin.list_licenses(s, state="grace")
        ] == ["lic-grace"]
        assert [
            row.license_id
            for row in platform_admin.list_licenses(s, state="expired")
        ] == ["lic-expired"]

        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.list_licenses(s, state="bogus")
        assert err.value.code == "license_state_invalid"
        assert err.value.status == 422


def test_license_secret_missing(factory):
    from partner_server.config import settings

    old = settings.license_secret
    object.__setattr__(settings, "license_secret", "")
    try:
        with factory() as s:
            with pytest.raises(platform_admin.AdminError) as err:
                platform_admin.issue_license(
                    s,
                    tenant_id="fonii",
                    edition="pro",
                    expires_at=(date.today() + timedelta(days=365)).isoformat(),
                    actor="user:u1",
                )
            assert err.value.code == "license_secret_missing"
            assert err.value.status == 409
            assert platform_admin.list_licenses(s) == []

            object.__setattr__(settings, "license_secret", "   ")
            with pytest.raises(platform_admin.AdminError) as err:
                platform_admin.issue_license(
                    s,
                    tenant_id="fonii",
                    edition="pro",
                    expires_at=(date.today() + timedelta(days=365)).isoformat(),
                    actor="user:u1",
                )
            assert err.value.code == "license_secret_missing"
            assert err.value.status == 409
            assert platform_admin.list_licenses(s) == []
    finally:
        object.__setattr__(settings, "license_secret", old)

# ---------- Task 5: обзор, использование, аудит ----------


def _day(day_id: str, *, project_id: str = "partner", date_iso: str = "2026-11-12"):
    return models.DayRecord(
        day_id=day_id,
        participant_id="dev1",
        project_id=project_id,
        date=date_iso,
        tz="Europe/Moscow",
        paid_seconds=3600,
        amount_cents=100_000,
        cash_cents=30_000,
        equity_cents=70_000,
        rate_cents=50_000,
        valuation_rub=10_000_000,
        share="0.001",
        share_bp="10",
        vmax_rub=10_000_000,
        pending_share="0",
        cap_unmet="0",
        rate_version=1,
        valuation_version=1,
        policy_version=1,
        sha256_input="0" * 64,
        closed=1,
    )


def _user(user_id: str, email: str) -> models.User:
    return models.User(
        user_id=user_id,
        email=email,
        password_hash="x",
        name=user_id,
        status="active",
        created_at="2026-12-07T00:00:00+00:00",
    )


def test_overview_counts_mrr_overdue_and_licenses(factory):
    today = date(2026, 12, 15)
    with factory() as s:
        _subscribed_tenant(s)
        s.add(models.Tenant(tenant_id="acme", name="Acme", status="active"))
        s.add(models.Tenant(tenant_id="beta", name="Beta", status="active"))
        s.add(
            models.Invoice(
                invoice_id="inv-overdue",
                tenant_id="fonii",
                number="INV-202612-OVER",
                amount_cents=1_000_000,
                status="issued",
                issued_at="2026-12-01",
                due_at="2026-12-10",
                created_at="2026-12-01T00:00:00+00:00",
                created_by="user:u1",
            )
        )
        s.add(
            models.Invoice(
                invoice_id="inv-paid",
                tenant_id="fonii",
                number="INV-202612-PAID",
                amount_cents=2_000_000,
                status="paid",
                issued_at="2026-12-01",
                due_at="2026-12-10",
                paid_at="2026-12-05T00:00:00+00:00",
                created_at="2026-12-01T00:00:00+00:00",
                created_by="user:u1",
            )
        )
        s.add(models.License(
            license_id="lic-expiring", tenant_id="fonii", edition="pro",
            key_fingerprint="1" * 64, secret_fingerprint="a" * 64,
            issued_at="2026-01-01T00:00:00+00:00", expires_at="2026-12-25",
            grace_days=14, status="active", created_by="user:u1",
        ))
        s.add(models.License(
            license_id="lic-expired", tenant_id="beta", edition="basic",
            key_fingerprint="2" * 64, secret_fingerprint="b" * 64,
            issued_at="2025-01-01T00:00:00+00:00", expires_at="2026-11-01",
            grace_days=14, status="active", created_by="user:u1",
        ))
        s.add(models.License(
            license_id="lic-revoked", tenant_id="acme", edition="basic",
            key_fingerprint="3" * 64, secret_fingerprint="c" * 64,
            issued_at="2026-01-01T00:00:00+00:00", expires_at="2027-01-01",
            grace_days=14, status="revoked", created_by="user:u1",
        ))
        s.commit()

        data = platform_admin.overview(s, today=today)
        assert data["tenants_total"] == 3
        assert data["tenants_active"] == 3
        assert data["active_subscriptions"] == 1
        assert data["mrr_cents"] == 3_000_000
        assert data["overdue_invoices"] == 1
        assert data["overdue_amount_cents"] == 1_000_000
        assert data["licenses_total"] == 3
        assert data["licenses_expiring_30d"] == 1
        assert data["licenses_expired"] == 1
        assert data["licenses_revoked"] == 1


def test_usage_summary_counts_tenant_objects(factory):
    with factory() as s:
        s.add(models.Tenant(tenant_id="acme", name="Acme", status="active"))
        s.add(models.Project(project_id="acme-proj", tenant_id="acme", name="Acme Proj"))
        s.add(models.Participant(participant_id="acme-dev", tenant_id="acme", display_name="Acme Dev"))
        s.add(models.ProjectMember(
            member_id="pm-acme", project_id="acme-proj", participant_id="acme-dev",
            role="developer", created_at="2026-12-07T00:00:00+00:00",
        ))
        s.add(_day("d-nov", date_iso="2026-11-12"))
        s.add(_day("d-dec", date_iso="2026-12-01"))
        s.add(_user("usr-1", "u1@example.com"))
        s.add(models.TenantMembership(
            membership_id="mem-1", user_id="usr-1", tenant_id="fonii",
            role="director", status="active",
            created_at="2026-12-07T00:00:00+00:00",
        ))
        s.commit()

        rows = {row["tenant_id"]: row for row in platform_admin.usage_summary(s)}
        assert rows["fonii"]["projects"] == 1
        assert rows["fonii"]["participants"] == 1
        assert rows["fonii"]["closed_days"] == 2
        assert rows["fonii"]["users"] == 1
        assert rows["acme"]["projects"] == 1
        assert rows["acme"]["participants"] == 1
        assert rows["acme"]["members"] == 1
        assert rows["acme"]["closed_days"] == 0

        november = {row["tenant_id"]: row for row in platform_admin.usage_summary(s, month="2026-11")}
        assert november["fonii"]["closed_days"] == 1


def test_audit_filters_order_and_limit(factory):
    with factory() as s:
        for i, (entity, action, tenant) in enumerate([
            ("licenses", "admin.license.issued", "fonii"),
            ("invoices", "admin.invoice.paid", "acme"),
            ("licenses", "admin.license.revoked", "acme"),
        ]):
            s.add(models.AuditLog(
                audit_id=f"aud-{i}", tenant_id=tenant, ts=f"2026-12-0{i + 1}T00:00:00+00:00",
                actor="user:u1", entity=entity, entity_id=f"e-{i}",
                action=action, meta={"i": i},
            ))
        s.commit()
        assert [e.audit_id for e in platform_admin.list_audit(s)] == ["aud-2", "aud-1", "aud-0"]
        assert [e.audit_id for e in platform_admin.list_audit(s, entity="licenses")] == ["aud-2", "aud-0"]
        assert [e.audit_id for e in platform_admin.list_audit(s, action="admin.invoice.paid")] == ["aud-1"]
        assert [e.audit_id for e in platform_admin.list_audit(s, tenant_id="acme")] == ["aud-2", "aud-1"]
        assert len(platform_admin.list_audit(s, limit=2)) == 2
        payload = platform_admin.serialize_audit(platform_admin.list_audit(s, limit=1)[0])
        assert payload["audit_id"] == "aud-2" and payload["meta"] == {"i": 2}
        with pytest.raises(platform_admin.AdminError) as err:
            platform_admin.list_audit(s, limit=0)
        assert err.value.code == "audit_limit_invalid"



def test_overview_uses_current_license_after_renewal(factory):
    today = date(2026, 12, 15)
    with factory() as s:
        old = _stored_license(
            "lic-old", expires_at="2026-12-20", fingerprint="1"
        )
        new = _stored_license(
            "lic-new", expires_at="2027-12-20", fingerprint="2"
        )
        new.issued_at = "2026-12-01T00:00:00+00:00"
        s.add(old)
        s.add(new)
        s.commit()
        data = platform_admin.overview(s, today=today)
        assert data["licenses_total"] == 1
        assert data["licenses_expiring_30d"] == 0
        assert data["licenses_expired"] == 0
