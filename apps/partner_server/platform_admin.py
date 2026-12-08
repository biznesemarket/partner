"""Фаза 6: платформенная админка — статусы, тарифы, компании и подписки.

Деньги платформы — копейки; состояния счёта и лицензии вычисляются из
дат и не хранятся в БД. Доменные операции пишут аудит в той же
транзакции, что и изменение, и коммитят только после успешной проверки.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, licensing, models
from .config import settings

PLAN_STATUSES = ("active", "archived")
PLAN_PERIODS = ("month", "once")
SUBSCRIPTION_STATUSES = ("active", "past_due", "cancelled")
INVOICE_STATUSES = ("issued", "paid", "void")
PAYMENT_STATUSES = ("recorded", "refunded")
LICENSE_STATUSES = ("active", "revoked")
LICENSE_STATES = ("active", "grace", "expired", "revoked")
LICENSE_EDITIONS = ("basic", "pro", "pilot")


class AdminError(Exception):
    """Ошибка админ-операции с машинным кодом и HTTP-статусом."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def invoice_display_status(invoice, today: date | None = None) -> str:
    """Отображаемый статус счёта: paid/void как есть, issued + просрочка."""
    if invoice.status != "issued":
        return invoice.status
    today = today or date.today()
    due_at = date.fromisoformat(str(invoice.due_at))
    return "overdue" if due_at < today else "issued"


def license_state(license, today: date | None = None) -> dict:
    """Вычислить состояние лицензии из expires_at и grace_days."""
    if license.status == "revoked":
        return {"state": "revoked", "days_left": None}
    today = today or date.today()
    expires_at = date.fromisoformat(str(license.expires_at))
    days_left = (expires_at - today).days
    grace_days = int(license.grace_days or 0)
    if days_left >= 0:
        state = "active"
    elif days_left > -grace_days:
        state = "grace"
    else:
        state = "expired"
    return {"state": state, "days_left": days_left}

_PLAN_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
_TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate_code(code: str) -> str:
    if not isinstance(code, str) or not _PLAN_CODE_RE.fullmatch(code):
        raise AdminError(
            "plan_code_invalid",
            "Код тарифа: 2–32 символа [a-z0-9_-], начинается с буквы или цифры",
            422,
        )
    return code


def _validate_plan_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise AdminError("plan_name_invalid", "Название тарифа обязательно", 422)
    text = name.strip()
    if len(text) > 255:
        raise AdminError(
            "plan_name_invalid", "Название тарифа длиннее 255 символов", 422
        )
    return text


def _validate_price(price_cents: int) -> int:
    if not isinstance(price_cents, int) or isinstance(price_cents, bool):
        raise AdminError("plan_price_invalid", "Цена — целое число копеек", 422)
    if price_cents < 0:
        raise AdminError("plan_price_invalid", "Цена не может быть отрицательной", 422)
    return price_cents


def _validate_period(period: str) -> str:
    if period not in PLAN_PERIODS:
        raise AdminError(
            "plan_period_invalid",
            f"Период тарифа: {'|'.join(PLAN_PERIODS)}",
            422,
        )
    return period


def _validate_limit(value: int | None, field: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise AdminError(
            "plan_limit_invalid", f"{field}: целое неотрицательное или пусто", 422
        )
    return value


def _validate_features(features: dict | None) -> dict:
    if features is None:
        return {}
    if not isinstance(features, dict):
        raise AdminError("features_invalid", "features должен быть объектом", 422)
    value = dict(features)
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as err:
        raise AdminError(
            "features_invalid", "features должен быть JSON-сериализуемым", 422
        ) from err
    return value


def _validate_tenant_id(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not _TENANT_ID_RE.fullmatch(tenant_id):
        raise AdminError(
            "tenant_id_invalid",
            "ID компании: 2–64 символа [a-z0-9_-], начинается с буквы или цифры",
            422,
        )
    return tenant_id


def _validate_tenant_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise AdminError("tenant_name_invalid", "Название компании обязательно", 422)
    text = name.strip()
    if len(text) > 255:
        raise AdminError(
            "tenant_name_invalid", "Название компании длиннее 255 символов", 422
        )
    return text


def _validate_tenant_status(status: str) -> str:
    if status not in ("active", "suspended", "archived"):
        raise AdminError(
            "tenant_status_invalid",
            "Статус компании: active|suspended|archived",
            422,
        )
    return status


def _validate_subscription_status(status: str) -> str:
    if status not in SUBSCRIPTION_STATUSES:
        raise AdminError(
            "subscription_status_invalid",
            f"Статус подписки: {'|'.join(SUBSCRIPTION_STATUSES)}",
            422,
        )
    return status


def _parse_period_date(value: str, field: str) -> date:
    text = value if isinstance(value, str) else ""
    try:
        parsed = date.fromisoformat(text)
    except ValueError as err:
        raise AdminError(
            "subscription_period_invalid", f"{field} должен быть YYYY-MM-DD", 422
        ) from err
    if parsed.isoformat() != text:
        raise AdminError(
            "subscription_period_invalid", f"{field} должен быть YYYY-MM-DD", 422
        )
    return parsed


def create_plan(
    db: Session,
    *,
    code: str,
    name: str,
    price_cents: int,
    period: str,
    max_projects: int | None,
    max_people: int | None,
    features: dict | None,
    actor: str,
) -> models.Plan:
    code = _validate_code(code)
    name = _validate_plan_name(name)
    price_cents = _validate_price(price_cents)
    period = _validate_period(period)
    max_projects = _validate_limit(max_projects, "max_projects")
    max_people = _validate_limit(max_people, "max_people")
    features = _validate_features(features)
    if db.scalar(select(models.Plan.plan_id).where(models.Plan.code == code)):
        raise AdminError(
            "plan_code_conflict", f"Тариф с кодом {code!r} уже существует", 409
        )
    plan = models.Plan(
        plan_id=f"plan-{uuid.uuid4().hex[:16]}",
        code=code,
        name=name,
        price_cents=price_cents,
        period=period,
        max_projects=max_projects,
        max_people=max_people,
        features_json=features,
        status="active",
        created_at=_now_iso(),
        created_by=actor,
    )
    db.add(plan)
    audit.add(
        db,
        actor=actor,
        entity="plans",
        entity_id=plan.plan_id,
        action="admin.plan.created",
        new_value=serialize_plan(plan),
    )
    try:
        db.commit()
    except IntegrityError as err:
        db.rollback()
        raise AdminError(
            "plan_code_conflict", f"Тариф с кодом {code!r} уже существует", 409
        ) from err
    return plan


def update_plan(
    db: Session,
    plan: models.Plan,
    *,
    name: str | None = None,
    price_cents: int | None = None,
    period: str | None = None,
    max_projects: int | None = None,
    max_people: int | None = None,
    features: dict | None = None,
    actor: str,
) -> models.Plan:
    changes = {}
    if name is not None:
        changes["name"] = _validate_plan_name(name)
    if price_cents is not None:
        changes["price_cents"] = _validate_price(price_cents)
    if period is not None:
        changes["period"] = _validate_period(period)
    if max_projects is not None:
        changes["max_projects"] = _validate_limit(max_projects, "max_projects")
    if max_people is not None:
        changes["max_people"] = _validate_limit(max_people, "max_people")
    if features is not None:
        changes["features_json"] = _validate_features(features)
    if not changes:
        return plan
    old_value = serialize_plan(plan)
    for field, value in changes.items():
        setattr(plan, field, value)
    plan.updated_at = _now_iso()
    audit.add(
        db,
        actor=actor,
        entity="plans",
        entity_id=plan.plan_id,
        action="admin.plan.updated",
        old_value=old_value,
        new_value=serialize_plan(plan),
    )
    db.commit()
    return plan


def archive_plan(
    db: Session, plan: models.Plan, *, actor: str
) -> models.Plan:
    if plan.status == "archived":
        raise AdminError("plan_archived", "Тариф уже в архиве", 409)
    old_value = serialize_plan(plan)
    plan.status = "archived"
    plan.updated_at = _now_iso()
    audit.add(
        db,
        actor=actor,
        entity="plans",
        entity_id=plan.plan_id,
        action="admin.plan.archived",
        old_value=old_value,
        new_value=serialize_plan(plan),
    )
    db.commit()
    return plan


def list_plans(
    db: Session, *, include_archived: bool = False
) -> list[models.Plan]:
    stmt = select(models.Plan).order_by(models.Plan.status, models.Plan.code)
    if not include_archived:
        stmt = stmt.where(models.Plan.status == "active")
    return list(db.scalars(stmt).all())


def create_tenant(
    db: Session,
    *,
    tenant_id: str,
    name: str,
    status: str = "active",
    actor: str,
) -> models.Tenant:
    tenant_id = _validate_tenant_id(tenant_id)
    name = _validate_tenant_name(name)
    status = _validate_tenant_status(status)
    if db.get(models.Tenant, tenant_id) is not None:
        raise AdminError(
            "tenant_id_conflict", f"Компания {tenant_id!r} уже существует", 409
        )
    tenant = models.Tenant(tenant_id=tenant_id, name=name, status=status)
    db.add(tenant)
    audit.add(
        db,
        actor=actor,
        entity="tenants",
        entity_id=tenant_id,
        action="admin.tenant.created",
        tenant_id=tenant_id,
        new_value={"tenant_id": tenant_id, "name": name, "status": status},
    )
    try:
        db.commit()
    except IntegrityError as err:
        db.rollback()
        raise AdminError(
            "tenant_id_conflict", f"Компания {tenant_id!r} уже существует", 409
        ) from err
    return tenant


def update_tenant(
    db: Session,
    tenant: models.Tenant,
    *,
    name: str | None = None,
    status: str | None = None,
    actor: str,
) -> models.Tenant:
    changes = {}
    if name is not None:
        changes["name"] = _validate_tenant_name(name)
    if status is not None:
        changes["status"] = _validate_tenant_status(status)
    if not changes:
        return tenant
    old_value = {
        "tenant_id": tenant.tenant_id,
        "name": tenant.name,
        "status": tenant.status,
    }
    for field, value in changes.items():
        setattr(tenant, field, value)
    audit.add(
        db,
        actor=actor,
        entity="tenants",
        entity_id=tenant.tenant_id,
        action="admin.tenant.updated",
        tenant_id=tenant.tenant_id,
        old_value=old_value,
        new_value={
            "tenant_id": tenant.tenant_id,
            "name": tenant.name,
            "status": tenant.status,
        },
    )
    db.commit()
    return tenant


def list_tenants(
    db: Session, *, status: str | None = None, q: str = ""
) -> list[models.Tenant]:
    if status is not None:
        status = _validate_tenant_status(status)
    stmt = select(models.Tenant)
    if status is not None:
        stmt = stmt.where(models.Tenant.status == status)
    stmt = stmt.order_by(models.Tenant.name, models.Tenant.tenant_id)
    rows = list(db.scalars(stmt).all())
    needle = (q or "").strip().casefold()
    if needle:
        rows = [
            tenant
            for tenant in rows
            if needle in (tenant.name or "").casefold()
            or needle in tenant.tenant_id.casefold()
        ]
    return rows


def _lock_tenant(db: Session, tenant_id: str) -> models.Tenant:
    """Заблокировать компанию и обновить атрибуты из БД.

    Явный `select` всегда делает запрос; `populate_existing` обновляет
    статус из БД, поэтому параллельная смена статуса не теряется.
    """
    locked = db.execute(
        select(models.Tenant)
        .where(models.Tenant.tenant_id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked is None:
        raise AdminError("tenant_not_found", f"Компания {tenant_id!r} не найдена", 404)
    return locked


def set_subscription(
    db: Session,
    *,
    tenant_id: str,
    plan_id: str,
    period_start: str,
    period_end: str,
    seats: int,
    actor: str,
) -> models.Subscription:
    tenant = _lock_tenant(db, tenant_id)
    if tenant.status != "active":
        raise AdminError(
            "tenant_inactive", "Нельзя подписать неактивную компанию", 409
        )
    plan = db.get(models.Plan, plan_id)
    if plan is None:
        raise AdminError("plan_not_found", f"Тариф {plan_id!r} не найден", 404)
    if plan.status != "active":
        raise AdminError("plan_archived", "Нельзя подписать на архивный тариф", 409)
    start = _parse_period_date(period_start, "period_start")
    end = _parse_period_date(period_end, "period_end")
    if end < start:
        raise AdminError(
            "subscription_period_invalid",
            "period_end не может быть раньше period_start",
            422,
        )
    if not isinstance(seats, int) or isinstance(seats, bool) or seats < 1:
        raise AdminError(
            "subscription_seats_invalid", "Число мест должно быть не меньше 1", 422
        )

    now = _now_iso()
    active = list(
        db.scalars(
            select(models.Subscription).where(
                models.Subscription.tenant_id == tenant_id,
                models.Subscription.status == "active",
            )
        ).all()
    )
    for previous in active:
        previous.status = "cancelled"
        previous.updated_at = now
    subscription = models.Subscription(
        subscription_id=f"sub-{uuid.uuid4().hex[:16]}",
        tenant_id=tenant_id,
        plan_id=plan.plan_id,
        status="active",
        period_start=start.isoformat(),
        period_end=end.isoformat(),
        seats=seats,
        amount_cents=plan.price_cents,
        created_at=now,
        created_by=actor,
    )
    db.add(subscription)
    tenant.plan_id = plan.plan_id
    audit.add(
        db,
        actor=actor,
        entity="subscriptions",
        entity_id=subscription.subscription_id,
        action="admin.subscription.saved",
        tenant_id=tenant_id,
        old_value={
            "cancelled_subscription_ids": [
                previous.subscription_id for previous in active
            ]
        },
        new_value={
            "subscription_id": subscription.subscription_id,
            "tenant_id": tenant_id,
            "plan_id": plan.plan_id,
            "status": "active",
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
            "seats": seats,
            "amount_cents": plan.price_cents,
        },
    )
    db.commit()
    return subscription


def cancel_subscription(
    db: Session,
    subscription: models.Subscription,
    *,
    actor: str,
) -> models.Subscription:
    # Lock order tenant → subscription, как в set_subscription: иначе
    # параллельные set/cancel могут взяться за строки в разном порядке.
    tenant = _lock_tenant(db, subscription.tenant_id)
    locked = db.execute(
        select(models.Subscription)
        .where(models.Subscription.subscription_id == subscription.subscription_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked is None:
        raise AdminError("subscription_not_found", "Подписка не найдена", 404)
    subscription = locked
    if subscription.status != "active":
        raise AdminError(
            "subscription_status_invalid",
            "Отменить можно только активную подписку",
            409,
        )
    old_value = serialize_subscription(db, subscription)
    subscription.status = "cancelled"
    subscription.updated_at = _now_iso()
    if tenant.plan_id == subscription.plan_id:
        tenant.plan_id = None
    audit.add(
        db,
        actor=actor,
        entity="subscriptions",
        entity_id=subscription.subscription_id,
        action="admin.subscription.cancelled",
        tenant_id=subscription.tenant_id,
        old_value=old_value,
        new_value=serialize_subscription(db, subscription),
    )
    db.commit()
    return subscription


def list_subscriptions(
    db: Session,
    *,
    tenant_id: str | None = None,
    status: str | None = None,
) -> list[models.Subscription]:
    if status is not None:
        status = _validate_subscription_status(status)
    stmt = select(models.Subscription)
    if tenant_id is not None:
        stmt = stmt.where(models.Subscription.tenant_id == tenant_id)
    if status is not None:
        stmt = stmt.where(models.Subscription.status == status)
    stmt = stmt.order_by(
        models.Subscription.created_at.desc(),
        models.Subscription.period_end.desc(),
        models.Subscription.period_start.desc(),
        models.Subscription.subscription_id.desc(),
    )
    return list(db.scalars(stmt).all())


def _parse_invoice_date(value: str, field: str) -> date:
    text = value if isinstance(value, str) else ""
    try:
        parsed = date.fromisoformat(text)
    except ValueError as err:
        raise AdminError(
            "invoice_due_at_invalid", f"{field} должен быть YYYY-MM-DD", 422
        ) from err
    if parsed.isoformat() != text:
        raise AdminError(
            "invoice_due_at_invalid", f"{field} должен быть YYYY-MM-DD", 422
        )
    return parsed


def _validate_invoice_amount(amount_cents: int) -> int:
    if (
        not isinstance(amount_cents, int)
        or isinstance(amount_cents, bool)
        or amount_cents <= 0
    ):
        raise AdminError(
            "invoice_amount_invalid",
            "Сумма счёта — положительное целое число копеек",
            422,
        )
    return amount_cents


def _validate_void_reason(reason: str) -> str:
    if not isinstance(reason, str):
        raise AdminError(
            "invoice_void_reason_invalid", "Причина — строка 5–1000 символов", 422
        )
    text = reason.strip()
    if not 5 <= len(text) <= 1000:
        raise AdminError(
            "invoice_void_reason_invalid", "Причина — строка 5–1000 символов", 422
        )
    return text


def _validate_payment_text(value: str, field: str, max_len: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AdminError(
            "invoice_payment_invalid", f"{field} обязателен", 422
        )
    text = value.strip()
    if len(text) > max_len:
        raise AdminError(
            "invoice_payment_invalid", f"{field} длиннее {max_len} символов", 422
        )
    return text


def _new_invoice_number(db: Session, issued_at: date) -> str:
    for _ in range(10):
        number = f"INV-{issued_at:%Y%m}-{uuid.uuid4().hex[:6].upper()}"
        exists = db.scalar(
            select(models.Invoice.invoice_id).where(
                models.Invoice.number == number
            )
        )
        if exists is None:
            return number
    raise AdminError(
        "invoice_number_conflict", "Не удалось сгенерировать номер счёта", 409
    )


def create_invoice(
    db: Session,
    *,
    tenant_id: str,
    subscription_id: str | None = None,
    amount_cents: int | None = None,
    due_at: str,
    actor: str,
) -> models.Invoice:
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise AdminError("tenant_not_found", f"Компания {tenant_id!r} не найдена", 404)
    subscription = None
    if subscription_id is not None:
        subscription = db.get(models.Subscription, subscription_id)
        if subscription is None:
            raise AdminError(
                "subscription_not_found",
                f"Подписка {subscription_id!r} не найдена",
                404,
            )
        if subscription.tenant_id != tenant_id:
            raise AdminError(
                "invoice_subscription_mismatch",
                "Подписка принадлежит другой компании",
                422,
            )
    if amount_cents is None:
        if subscription is None:
            raise AdminError(
                "invoice_amount_invalid",
                "Укажите сумму или подписку для счёта",
                422,
            )
        amount_cents = subscription.amount_cents
    amount_cents = _validate_invoice_amount(amount_cents)
    due = _parse_invoice_date(due_at, "due_at")

    issued = date.today()
    now = _now_iso()
    invoice = models.Invoice(
        invoice_id=f"inv-{uuid.uuid4().hex[:16]}",
        tenant_id=tenant_id,
        subscription_id=subscription_id,
        number=_new_invoice_number(db, issued),
        amount_cents=amount_cents,
        status="issued",
        issued_at=issued.isoformat(),
        due_at=due.isoformat(),
        created_at=now,
        created_by=actor,
    )
    db.add(invoice)
    try:
        db.flush()
        audit.add(
            db,
            actor=actor,
            entity="invoices",
            entity_id=invoice.invoice_id,
            action="admin.invoice.created",
            tenant_id=tenant_id,
            new_value=serialize_invoice(db, invoice),
        )
        db.commit()
    except IntegrityError as err:
        db.rollback()
        raise AdminError(
            "invoice_number_conflict", "Не удалось сохранить номер счёта", 409
        ) from err
    return invoice


def _lock_invoice(db: Session, invoice: models.Invoice) -> models.Invoice:
    locked = db.execute(
        select(models.Invoice)
        .where(models.Invoice.invoice_id == invoice.invoice_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked is None:
        raise AdminError("invoice_not_found", "Счёт не найден", 404)
    return locked


def mark_invoice_paid(
    db: Session,
    invoice: models.Invoice,
    *,
    method: str,
    reference: str,
    comment: str,
    actor: str,
) -> tuple[models.Invoice, models.Payment]:
    invoice = _lock_invoice(db, invoice)
    if invoice.status != "issued":
        raise AdminError(
            "invoice_not_payable", "Оплатить можно только выставленный счёт", 409
        )
    method = _validate_payment_text(method, "method", 32)
    reference = _validate_payment_text(reference, "reference", 128)
    if comment is None:
        comment = ""
    if not isinstance(comment, str):
        raise AdminError("invoice_payment_invalid", "comment должен быть строкой", 422)
    old_value = serialize_invoice(db, invoice)
    now = _now_iso()
    try:
        payment = models.Payment(
            payment_id=f"pay-{uuid.uuid4().hex[:16]}",
            tenant_id=invoice.tenant_id,
            invoice_id=invoice.invoice_id,
            amount_cents=invoice.amount_cents,
            status="recorded",
            paid_at=now,
            method=method,
            reference=reference,
            comment=comment,
            created_at=now,
            created_by=actor,
        )
        invoice.status = "paid"
        invoice.paid_at = now
        db.add(payment)
        audit.add(
            db,
            actor=actor,
            entity="invoices",
            entity_id=invoice.invoice_id,
            action="admin.invoice.paid",
            tenant_id=invoice.tenant_id,
            old_value=old_value,
            new_value=serialize_invoice(db, invoice),
        )
        audit.add(
            db,
            actor=actor,
            entity="payments",
            entity_id=payment.payment_id,
            action="admin.payment.recorded",
            tenant_id=invoice.tenant_id,
            new_value=serialize_payment(db, payment),
        )
        db.commit()
    except IntegrityError as err:
        db.rollback()
        raise AdminError(
            "invoice_already_paid", "Счёт уже оплачен", 409
        ) from err
    return invoice, payment


def void_invoice(
    db: Session,
    invoice: models.Invoice,
    *,
    reason: str,
    actor: str,
) -> models.Invoice:
    reason = _validate_void_reason(reason)
    invoice = _lock_invoice(db, invoice)
    if invoice.status != "issued":
        raise AdminError(
            "invoice_not_voidable", "Аннулировать можно только выставленный счёт", 409
        )
    old_value = serialize_invoice(db, invoice)
    try:
        invoice.status = "void"
        audit.add(
            db,
            actor=actor,
            entity="invoices",
            entity_id=invoice.invoice_id,
            action="admin.invoice.voided",
            tenant_id=invoice.tenant_id,
            old_value=old_value,
            new_value=serialize_invoice(db, invoice),
            meta={"reason": reason},
        )
        db.commit()
    except IntegrityError as err:
        db.rollback()
        raise AdminError(
            "invoice_void_conflict", "Не удалось аннулировать счёт", 409
        ) from err
    return invoice


def list_invoices(
    db: Session,
    *,
    tenant_id: str | None = None,
    status: str | None = None,
) -> list[models.Invoice]:
    if status is not None and status not in INVOICE_STATUSES:
        raise AdminError(
            "invoice_status_invalid",
            f"Статус счёта: {'|'.join(INVOICE_STATUSES)}",
            422,
        )
    stmt = select(models.Invoice)
    if tenant_id is not None:
        stmt = stmt.where(models.Invoice.tenant_id == tenant_id)
    if status is not None:
        stmt = stmt.where(models.Invoice.status == status)
    stmt = stmt.order_by(
        models.Invoice.issued_at.desc(),
        models.Invoice.invoice_id.desc(),
    )
    return list(db.scalars(stmt).all())


def list_payments(
    db: Session, *, tenant_id: str | None = None
) -> list[models.Payment]:
    stmt = select(models.Payment)
    if tenant_id is not None:
        stmt = stmt.where(models.Payment.tenant_id == tenant_id)
    stmt = stmt.order_by(
        models.Payment.paid_at.desc(),
        models.Payment.payment_id.desc(),
    )
    return list(db.scalars(stmt).all())


def _license_now() -> str:
    """Метка времени выдачи: микросекунды, чтобы порядок выпусков был строгим."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _license_secret() -> str:
    secret = (settings.license_secret or "").strip()
    if not secret:
        raise AdminError(
            "license_secret_missing", "PARTNER_LICENSE_SECRET не задан", 409
        )
    return secret


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _is_license_key_conflict(err: IntegrityError) -> bool:
    """True только для нарушения уникальности fingerprint ключа лицензии."""
    text = str(getattr(err, "orig", err)).casefold()
    return (
        "uq_licenses_key_fingerprint" in text
        or "licenses.key_fingerprint" in text
    )


def _validate_license_edition(edition: str) -> str:
    if edition not in LICENSE_EDITIONS:
        raise AdminError(
            "license_edition_invalid",
            f"Редакция лицензии: {'|'.join(LICENSE_EDITIONS)}",
            422,
        )
    return edition


def _parse_license_expiry(value: str) -> date:
    text = value if isinstance(value, str) else ""
    try:
        parsed = date.fromisoformat(text)
    except ValueError as err:
        raise AdminError(
            "license_expires_at_invalid",
            "expires_at должен быть YYYY-MM-DD",
            422,
        ) from err
    if parsed.isoformat() != text:
        raise AdminError(
            "license_expires_at_invalid",
            "expires_at должен быть YYYY-MM-DD",
            422,
        )
    return parsed


def _validate_license_revoke_reason(reason: str) -> str:
    if not isinstance(reason, str):
        raise AdminError(
            "license_revoke_reason_invalid",
            "Причина отзыва — строка 5–1000 символов",
            422,
        )
    text = reason.strip()
    if not 5 <= len(text) <= 1000:
        raise AdminError(
            "license_revoke_reason_invalid",
            "Причина отзыва — строка 5–1000 символов",
            422,
        )
    return text


def issue_license(
    db: Session,
    *,
    tenant_id: str,
    edition: str,
    expires_at: str,
    actor: str,
) -> tuple[models.License, str, str]:
    if db.get(models.Tenant, tenant_id) is None:
        raise AdminError("tenant_not_found", f"Компания {tenant_id!r} не найдена", 404)
    edition = _validate_license_edition(edition)
    expires = _parse_license_expiry(expires_at)
    if expires < date.today():
        raise AdminError(
            "license_expires_at_past", "Срок лицензии не может быть в прошлом", 422
        )
    secret = _license_secret()
    key = licensing.issue_key(secret, tenant_id, edition, expires.isoformat())
    license = models.License(
        license_id=f"lic-{uuid.uuid4().hex[:16]}",
        tenant_id=tenant_id,
        edition=edition,
        key_fingerprint=_sha256(key),
        secret_fingerprint=_sha256(secret),
        issued_at=_license_now(),
        expires_at=expires.isoformat(),
        grace_days=settings.license_grace_days,
        status="active",
        created_by=actor,
    )
    new_value = serialize_license(db, license)
    db.add(license)
    audit.add(
        db,
        actor=actor,
        entity="licenses",
        entity_id=license.license_id,
        action="admin.license.issued",
        tenant_id=tenant_id,
        new_value=new_value,
    )
    try:
        db.commit()
    except IntegrityError as err:
        db.rollback()
        if _is_license_key_conflict(err):
            raise AdminError(
                "license_key_conflict", "Такая лицензия уже выдана", 409
            ) from err
        raise AdminError(
            "license_save_failed", "Не удалось сохранить лицензию", 409
        ) from err
    return license, key, secret


def renew_license(
    db: Session,
    license: models.License,
    *,
    expires_at: str,
    actor: str,
) -> tuple[models.License, str, str]:
    latest = current_license(db, license.tenant_id)
    if latest is None or latest.license_id != license.license_id:
        raise AdminError(
            "license_not_current",
            "Продлить можно только актуальную лицензию",
            409,
        )
    if latest.status == "revoked":
        raise AdminError(
            "license_revoked", "Нельзя продлить отозванную лицензию", 409
        )
    expires = _parse_license_expiry(expires_at)
    if expires < date.today():
        raise AdminError(
            "license_expires_at_past", "Срок лицензии не может быть в прошлом", 422
        )
    latest_expires = date.fromisoformat(str(latest.expires_at))
    if expires <= latest_expires:
        raise AdminError(
            "license_expires_not_extended",
            "Новый срок должен быть позже текущего",
            422,
        )
    secret = _license_secret()
    key = licensing.issue_key(
        secret, latest.tenant_id, latest.edition, expires.isoformat()
    )
    old_value = serialize_license(db, latest)
    renewed = models.License(
        license_id=f"lic-{uuid.uuid4().hex[:16]}",
        tenant_id=latest.tenant_id,
        edition=latest.edition,
        key_fingerprint=_sha256(key),
        secret_fingerprint=_sha256(secret),
        issued_at=_license_now(),
        expires_at=expires.isoformat(),
        grace_days=latest.grace_days,
        status="active",
        created_by=actor,
    )
    new_value = serialize_license(db, renewed)
    db.add(renewed)
    audit.add(
        db,
        actor=actor,
        entity="licenses",
        entity_id=renewed.license_id,
        action="admin.license.renewed",
        tenant_id=renewed.tenant_id,
        old_value=old_value,
        new_value=new_value,
    )
    try:
        db.commit()
    except IntegrityError as err:
        db.rollback()
        if _is_license_key_conflict(err):
            raise AdminError(
                "license_key_conflict", "Такая лицензия уже выдана", 409
            ) from err
        raise AdminError(
            "license_save_failed", "Не удалось сохранить лицензию", 409
        ) from err
    return renewed, key, secret


def revoke_license(
    db: Session,
    license: models.License,
    *,
    reason: str,
    actor: str,
) -> models.License:
    if license.status != "active":
        raise AdminError(
            "license_not_revocable", "Отозвать можно только активную лицензию", 409
        )
    reason = _validate_license_revoke_reason(reason)
    old_value = serialize_license(db, license)
    try:
        license.status = "revoked"
        license.revoked_at = _license_now()
        license.revoke_reason = reason
        audit.add(
            db,
            actor=actor,
            entity="licenses",
            entity_id=license.license_id,
            action="admin.license.revoked",
            tenant_id=license.tenant_id,
            old_value=old_value,
            new_value=serialize_license(db, license),
        )
        db.commit()
    except IntegrityError as err:
        db.rollback()
        raise AdminError(
            "license_revoke_conflict", "Не удалось отозвать лицензию", 409
        ) from err
    return license


def list_licenses(
    db: Session,
    *,
    tenant_id: str | None = None,
    state: str | None = None,
) -> list[models.License]:
    if state is not None and state not in LICENSE_STATES:
        raise AdminError(
            "license_state_invalid",
            f"Состояние лицензии: {'|'.join(LICENSE_STATES)}",
            422,
        )
    stmt = select(models.License)
    if tenant_id is not None:
        stmt = stmt.where(models.License.tenant_id == tenant_id)
    stmt = stmt.order_by(
        models.License.issued_at.desc(),
        models.License.license_id.desc(),
    )
    rows = list(db.scalars(stmt).all())
    if state is not None:
        today = date.today()
        rows = [
            row for row in rows if license_state(row, today)["state"] == state
        ]
    return rows


def serialize_invoice(db: Session, invoice: models.Invoice) -> dict:
    tenant = db.get(models.Tenant, invoice.tenant_id)
    subscription = (
        db.get(models.Subscription, invoice.subscription_id)
        if invoice.subscription_id is not None
        else None
    )
    plan = (
        db.get(models.Plan, subscription.plan_id)
        if subscription is not None
        else None
    )
    return {
        "invoice_id": invoice.invoice_id,
        "number": invoice.number,
        "tenant_id": invoice.tenant_id,
        "tenant_name": tenant.name if tenant is not None else invoice.tenant_id,
        "subscription_id": invoice.subscription_id,
        "plan_id": plan.plan_id if plan is not None else None,
        "plan_code": plan.code if plan is not None else None,
        "plan_name": plan.name if plan is not None else None,
        "amount_cents": invoice.amount_cents,
        "status": invoice.status,
        "display_status": invoice_display_status(invoice),
        "issued_at": invoice.issued_at,
        "due_at": invoice.due_at,
        "paid_at": invoice.paid_at,
        "created_at": invoice.created_at,
        "created_by": invoice.created_by,
    }


def serialize_payment(db: Session, payment: models.Payment) -> dict:
    tenant = db.get(models.Tenant, payment.tenant_id)
    invoice = db.get(models.Invoice, payment.invoice_id)
    return {
        "payment_id": payment.payment_id,
        "tenant_id": payment.tenant_id,
        "tenant_name": (
            tenant.name if tenant is not None else payment.tenant_id
        ),
        "invoice_id": payment.invoice_id,
        "invoice_number": invoice.number if invoice is not None else None,
        "amount_cents": payment.amount_cents,
        "status": payment.status,
        "paid_at": payment.paid_at,
        "method": payment.method,
        "reference": payment.reference,
        "comment": payment.comment,
        "created_at": payment.created_at,
        "created_by": payment.created_by,
    }


def serialize_license(db: Session, license: models.License) -> dict:
    tenant = db.get(models.Tenant, license.tenant_id)
    state = license_state(license)
    return {
        "license_id": license.license_id,
        "tenant_id": license.tenant_id,
        "tenant_name": (
            tenant.name if tenant is not None else license.tenant_id
        ),
        "edition": license.edition,
        "status": license.status,
        "state": state["state"],
        "days_left": state["days_left"],
        "issued_at": license.issued_at,
        "expires_at": license.expires_at,
        "grace_days": license.grace_days,
        "fingerprint": f"{license.key_fingerprint[:12]}…",
        "revoked_at": license.revoked_at,
        "revoke_reason": license.revoke_reason,
    }


def serialize_plan(plan: models.Plan) -> dict:
    return {
        "plan_id": plan.plan_id,
        "code": plan.code,
        "name": plan.name,
        "price_cents": plan.price_cents,
        "period": plan.period,
        "max_projects": plan.max_projects,
        "max_people": plan.max_people,
        "features": dict(plan.features_json or {}),
        "status": plan.status,
        "created_at": plan.created_at,
        "updated_at": plan.updated_at,
        "created_by": plan.created_by,
    }


def serialize_subscription(
    db: Session, subscription: models.Subscription
) -> dict:
    tenant = db.get(models.Tenant, subscription.tenant_id)
    plan = db.get(models.Plan, subscription.plan_id)
    return {
        "subscription_id": subscription.subscription_id,
        "tenant_id": subscription.tenant_id,
        "tenant_name": tenant.name if tenant is not None else subscription.tenant_id,
        "plan_id": subscription.plan_id,
        "plan_code": plan.code if plan is not None else None,
        "plan_period": plan.period if plan is not None else None,
        "plan_name": plan.name if plan is not None else None,
        "status": subscription.status,
        "period_start": subscription.period_start,
        "period_end": subscription.period_end,
        "seats": subscription.seats,
        "amount_cents": subscription.amount_cents,
        "created_at": subscription.created_at,
        "updated_at": subscription.updated_at,
        "created_by": subscription.created_by,
    }


def _active_subscription(
    db: Session, tenant_id: str
) -> models.Subscription | None:
    return db.scalar(
        select(models.Subscription)
        .where(
            models.Subscription.tenant_id == tenant_id,
            models.Subscription.status == "active",
        )
        .order_by(
            models.Subscription.period_end.desc(),
            models.Subscription.created_at.desc(),
            models.Subscription.subscription_id.desc(),
        )
        .limit(1)
    )


def current_license(
    db: Session, tenant_id: str
) -> models.License | None:
    return db.scalar(
        select(models.License)
        .where(models.License.tenant_id == tenant_id)
        .order_by(
            models.License.issued_at.desc(),
            models.License.license_id.desc(),
        )
        .limit(1)
    )


def overview(db: Session, today: date | None = None) -> dict:
    """Платформенные счётчики: компании, MRR, просрочки и лицензии."""
    today = today or date.today()
    tenants_total = int(
        db.scalar(select(func.count()).select_from(models.Tenant)) or 0
    )
    tenants_active = int(
        db.scalar(
            select(func.count())
            .select_from(models.Tenant)
            .where(models.Tenant.status == "active")
        )
        or 0
    )
    users = int(db.scalar(select(func.count()).select_from(models.User)) or 0)
    active_subscriptions = list(
        db.scalars(
            select(models.Subscription).where(
                models.Subscription.status == "active"
            )
        ).all()
    )
    plans = {
        plan.plan_id: plan
        for plan in db.scalars(
            select(models.Plan).where(
                models.Plan.plan_id.in_(
                    {sub.plan_id for sub in active_subscriptions}
                )
            )
        ).all()
    }
    mrr_cents = sum(
        sub.amount_cents
        for sub in active_subscriptions
        if plans.get(sub.plan_id) is not None
        and plans[sub.plan_id].period == "month"
    )
    issued = list(
        db.scalars(
            select(models.Invoice).where(models.Invoice.status == "issued")
        ).all()
    )
    overdue = [
        invoice for invoice in issued if invoice_display_status(invoice, today) == "overdue"
    ]
    current: list[models.License] = []
    for tenant in db.scalars(select(models.Tenant)).all():
        license = current_license(db, tenant.tenant_id)
        if license is not None:
            current.append(license)
    states = [license_state(license, today) for license in current]
    expiring_30d = sum(
        1
        for license, state in zip(current, states)
        if license.status == "active"
        and state["days_left"] is not None
        and 0 <= state["days_left"] <= 30
    )
    return {
        "tenants_total": tenants_total,
        "tenants_active": tenants_active,
        "users": users,
        "active_subscriptions": len(active_subscriptions),
        "mrr_cents": mrr_cents,
        "overdue_invoices": len(overdue),
        "overdue_amount_cents": sum(i.amount_cents for i in overdue),
        "licenses_total": len(current),
        "licenses_expiring_30d": expiring_30d,
        "licenses_expired": sum(1 for s in states if s["state"] == "expired"),
        "licenses_revoked": sum(1 for s in states if s["state"] == "revoked"),
    }


def usage_summary(db: Session, *, month: str | None = None) -> list[dict]:
    """Использование по компаниям: проекты, люди, команда, дни, доступы."""
    if month is not None:
        _parse_period_date(f"{month}-01", "month")
    rows: list[dict] = []
    for tenant in list_tenants(db):
        projects = int(
            db.scalar(
                select(func.count())
                .select_from(models.Project)
                .where(models.Project.tenant_id == tenant.tenant_id)
            )
            or 0
        )
        participants = int(
            db.scalar(
                select(func.count())
                .select_from(models.Participant)
                .where(models.Participant.tenant_id == tenant.tenant_id)
            )
            or 0
        )
        members = int(
            db.scalar(
                select(func.count())
                .select_from(models.ProjectMember)
                .join(
                    models.Project,
                    models.Project.project_id == models.ProjectMember.project_id,
                )
                .where(
                    models.Project.tenant_id == tenant.tenant_id,
                    models.ProjectMember.removed_at.is_(None),
                )
            )
            or 0
        )
        day_stmt = (
            select(func.count())
            .select_from(models.DayRecord)
            .join(
                models.Project,
                models.Project.project_id == models.DayRecord.project_id,
            )
            .where(models.Project.tenant_id == tenant.tenant_id)
        )
        if month is not None:
            day_stmt = day_stmt.where(models.DayRecord.date.like(f"{month}%"))
        closed_days = int(db.scalar(day_stmt) or 0)
        users = int(
            db.scalar(
                select(func.count(func.distinct(models.TenantMembership.user_id)))
                .select_from(models.TenantMembership)
                .where(
                    models.TenantMembership.tenant_id == tenant.tenant_id,
                    models.TenantMembership.status == "active",
                )
            )
            or 0
        )
        rows.append(
            {
                "tenant_id": tenant.tenant_id,
                "tenant_name": tenant.name,
                "status": tenant.status,
                "projects": projects,
                "participants": participants,
                "members": members,
                "closed_days": closed_days,
                "users": users,
            }
        )
    return rows


def list_audit(
    db: Session,
    *,
    entity: str | None = None,
    action: str | None = None,
    tenant_id: str | None = None,
    limit: int = 100,
) -> list[models.AuditLog]:
    if not isinstance(limit, int) or not 1 <= limit <= 500:
        raise AdminError("audit_limit_invalid", "limit: 1..500", 422)
    stmt = select(models.AuditLog)
    if entity:
        stmt = stmt.where(models.AuditLog.entity == entity)
    if action:
        stmt = stmt.where(models.AuditLog.action == action)
    if tenant_id:
        stmt = stmt.where(models.AuditLog.tenant_id == tenant_id)
    stmt = stmt.order_by(
        models.AuditLog.ts.desc(), models.AuditLog.audit_id.desc()
    ).limit(limit)
    return list(db.scalars(stmt).all())


def serialize_audit(entry: models.AuditLog) -> dict:
    return {
        "audit_id": entry.audit_id,
        "ts": entry.ts,
        "actor": entry.actor,
        "tenant_id": entry.tenant_id,
        "project_id": entry.project_id,
        "entity": entry.entity,
        "entity_id": entry.entity_id,
        "action": entry.action,
        "old_value": entry.old_value,
        "new_value": entry.new_value,
        "meta": entry.meta,
    }


def serialize_tenant(db: Session, tenant: models.Tenant) -> dict:
    projects_count = int(
        db.scalar(
            select(func.count())
            .select_from(models.Project)
            .where(models.Project.tenant_id == tenant.tenant_id)
        )
        or 0
    )
    participants_count = int(
        db.scalar(
            select(func.count())
            .select_from(models.Participant)
            .where(models.Participant.tenant_id == tenant.tenant_id)
        )
        or 0
    )
    subscription = _active_subscription(db, tenant.tenant_id)
    plan = db.get(models.Plan, tenant.plan_id) if tenant.plan_id else None
    license = current_license(db, tenant.tenant_id)
    license_payload = None
    if license is not None:
        state = license_state(license)
        license_payload = {
            "license_id": license.license_id,
            "edition": license.edition,
            "status": license.status,
            "state": state["state"],
            "days_left": state["days_left"],
            "expires_at": license.expires_at,
            "grace_days": license.grace_days,
        }
    return {
        "tenant_id": tenant.tenant_id,
        "name": tenant.name,
        "status": tenant.status,
        "plan_id": tenant.plan_id,
        "plan": serialize_plan(plan) if plan is not None else None,
        "active_subscription": (
            serialize_subscription(db, subscription)
            if subscription is not None
            else None
        ),
        "projects_count": projects_count,
        "participants_count": participants_count,
        "license": license_payload,
    }

