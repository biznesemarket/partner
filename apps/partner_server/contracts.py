"""Договоры (Фаза 4): константы статусов/видов и статусная машина.

Модели — partner_server.models.Contract/ContractEvent; здесь только
разрешенные переходы и их метки для API/UI. Терминальные статусы
(signed, declined, expired) не имеют исходящих переходов; повторная
отправка sent → sent разрешена (resend).
"""
from __future__ import annotations

from . import models

CONTRACT_STATUSES = ("draft", "sent", "viewed", "signed", "declined", "expired")
CONTRACT_KINDS = ("contract", "amendment")
STATUS_LABELS = {
    "draft": "Черновик",
    "sent": "Отправлен",
    "viewed": "Просмотрен",
    "signed": "Подписан",
    "declined": "Отклонён",
    "expired": "Истёк",
}
KIND_LABELS = {"contract": "Договор", "amendment": "Дополнение"}
_ALLOWED = {
    "draft": {"sent"},
    "sent": {"sent", "viewed", "signed", "declined", "expired"},
    "viewed": {"signed", "declined", "expired"},
    "signed": set(),
    "declined": set(),
    "expired": set(),
}


class ContractError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def can_transition(current: str, target: str) -> bool:
    return target in _ALLOWED.get(current, set())


def _require_transition(contract: models.Contract, target: str) -> None:
    if not can_transition(contract.status, target):
        raise ContractError(
            "contract_status_invalid",
            f"нельзя перевести договор из {contract.status} в {target}",
            409,
        )
