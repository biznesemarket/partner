"""Бухгалтерия (Фаза 5): константы статусов выплат и статусная машина.

Модель — partner_server.models.Payout; здесь только допустимые переходы и
метки для API/UI. Терминальные статусы (paid, cancelled) не имеют
исходящих переходов. Выплата — append/status-запись: удаление запрещено,
изменение фиксируется в аудите, а не в отдельном журнале событий.
"""
from __future__ import annotations

PAYOUT_STATUSES = ("planned", "approved", "paid", "cancelled")
PAYOUT_STATUS_LABELS = {
    "planned": "Запланирована",
    "approved": "Утверждена",
    "paid": "Выплачена",
    "cancelled": "Отменена",
}
_ALLOWED = {
    "planned": {"approved", "cancelled"},
    "approved": {"paid", "cancelled"},
    "paid": set(),
    "cancelled": set(),
}


class AccountingError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def can_transition(current: str, target: str) -> bool:
    return target in _ALLOWED.get(current, set())
