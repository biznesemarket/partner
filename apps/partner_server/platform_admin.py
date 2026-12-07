"""Фаза 6: платформенная админка — статусы и вычисляемые состояния.

Деньги платформы — копейки; состояния счёта и лицензии вычисляются из
дат и не хранятся в БД. Модуль не содержит I/O: доменные операции
(выпуск лицензии, оплата счёта) добавляются задачами следующим этапом.
"""
from __future__ import annotations

from datetime import date

PLAN_STATUSES = ("active", "archived")
PLAN_PERIODS = ("month", "once")
SUBSCRIPTION_STATUSES = ("active", "past_due", "cancelled")
INVOICE_STATUSES = ("issued", "paid", "void")
PAYMENT_STATUSES = ("recorded", "refunded")
LICENSE_STATUSES = ("active", "revoked")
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
