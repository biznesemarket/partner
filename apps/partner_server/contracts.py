"""Договоры (Фаза 4): константы статусов/видов и статусная машина.

Модели — partner_server.models.Contract/ContractEvent; здесь только
разрешенные переходы и их метки для API/UI. Терминальные статусы
(signed, declined, expired) не имеют исходящих переходов; повторная
отправка sent → sent разрешена (resend).
"""
from __future__ import annotations

import pathlib
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import legal, models, projects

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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _participant_email(
    db: Session, participant: models.Participant
) -> str | None:
    """Почта участника из связанной карточки пользователя кабинета."""
    if participant is None or participant.user_id is None:
        return None
    user = db.get(models.User, participant.user_id)
    return user.email if user is not None and user.email else None


def _discard_document(db: Session, document: dict) -> None:
    """Убрать документ, созданный до неудачной вставки договора."""
    try:
        row = db.get(models.LegalDocument, document["document_id"])
        if row is not None:
            db.delete(row)
            db.commit()
    except Exception:  # noqa: BLE001 — очистка best-effort, ошибка не маскирует исходную
        db.rollback()
    try:
        pathlib.Path(document["pdf_path"]).unlink(missing_ok=True)
    except OSError:
        pass


def create_contract(
    db: Session,
    project: models.Project,
    *,
    participant_id: str,
    kind: str,
    data: dict,
    actor: str,
) -> models.Contract:
    """Создать черновик договора и связанный PDF-документ.

    Проверки tenant/project выполняются здесь, на доменном краю: участник
    должен быть из компании проекта и активным членом его команды.
    """
    if kind not in CONTRACT_KINDS:
        raise ContractError(
            "contract_kind_invalid",
            f"недопустимый вид договора {kind!r}; ожидается contract или amendment",
            422,
        )
    participant = db.get(models.Participant, participant_id)
    if participant is None or participant.tenant_id != project.tenant_id:
        raise ContractError(
            "participant_not_found", "Участник не найден в компании", 404
        )
    if not projects.is_project_member(db, project, participant_id):
        raise ContractError(
            "participant_not_in_project", "Участник не состоит в команде проекта", 422
        )

    payload = dict(data or {})
    payload.setdefault("participant", participant.display_name)
    payload.setdefault("project", project.name)
    params = projects.project_policy(db, project)["params"]
    payload.setdefault("rate_rub_per_hour", params.get("rate_rub_per_hour", ""))
    payload.setdefault("cash_share_pct", params.get("cash_share_pct", ""))

    contract_id = f"cnt-{uuid.uuid4().hex[:12]}"
    recipient = (
        _participant_email(db, participant) or participant.display_name
    )[:128]
    document: dict | None = None
    try:
        document = legal.render_document(
            db,
            project,
            kind=kind,
            recipient=recipient,
            data=payload,
            actor=actor,
            contract_id=contract_id,
        )
        now = _now_iso()
        contract = models.Contract(
            contract_id=contract_id,
            tenant_id=project.tenant_id,
            project_id=project.project_id,
            participant_id=participant_id,
            kind=kind,
            status="draft",
            template_version=str(document["template_version"]),
            document_id=document["document_id"],
            recipient=recipient,
            created_by=actor,
            created_at=now,
            updated_at=now,
        )
        db.add(contract)
        db.add(
            models.ContractEvent(
                event_id=f"cev-{uuid.uuid4().hex[:12]}",
                contract_id=contract_id,
                tenant_id=project.tenant_id,
                project_id=project.project_id,
                type="created",
                actor=actor,
                payload_json={"template_version": document["template_version"]},
                created_at=now,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        if document is not None:
            _discard_document(db, document)
        raise
    return contract


def list_contracts(
    db: Session,
    *,
    tenant_id: str,
    project_id: str | None = None,
    participant_id: str | None = None,
    status: str | None = None,
) -> list[models.Contract]:
    """Реестр договоров компании с фильтрами по проекту, участнику и статусу."""
    stmt = select(models.Contract).where(models.Contract.tenant_id == tenant_id)
    if project_id is not None:
        stmt = stmt.where(models.Contract.project_id == project_id)
    if participant_id is not None:
        stmt = stmt.where(models.Contract.participant_id == participant_id)
    if status is not None:
        stmt = stmt.where(models.Contract.status == status)
    rows = list(
        db.scalars(
            stmt.order_by(
                models.Contract.created_at.desc(),
                models.Contract.contract_id.desc(),
            )
        ).all()
    )
    expire_due(db, rows)
    return rows


def serialize(db: Session, contract: models.Contract) -> dict:
    """Представление договора для API/UI: метки статуса/вида и имена."""
    project = db.get(models.Project, contract.project_id)
    participant = db.get(models.Participant, contract.participant_id)
    return {
        "contract_id": contract.contract_id,
        "project_id": contract.project_id,
        "project_name": project.name if project is not None else contract.project_id,
        "participant_id": contract.participant_id,
        "participant_name": (
            participant.display_name
            if participant is not None
            else contract.participant_id
        ),
        "kind": contract.kind,
        "kind_label": KIND_LABELS.get(contract.kind, contract.kind),
        "status": contract.status,
        "status_label": STATUS_LABELS.get(contract.status, contract.status),
        "template_version": contract.template_version,
        "document_id": contract.document_id,
        "recipient": contract.recipient,
        "sent_at": contract.sent_at,
        "viewed_at": contract.viewed_at,
        "signed_at": contract.signed_at,
        "declined_at": contract.declined_at,
        "expires_at": contract.expires_at,
        "reminder_at": contract.reminder_at,
        "created_by": contract.created_by,
        "created_at": contract.created_at,
        "updated_at": contract.updated_at,
        "has_signed_file": bool(contract.signed_file),
    }


def draft_document(
    db: Session, contract: models.Contract
) -> models.LegalDocument | None:
    """PDF-документ черновика, связанный с договором."""
    if contract.document_id is None:
        return None
    return db.get(models.LegalDocument, contract.document_id)


def expire_due(
    db: Session, rows: list[models.Contract]
) -> list[models.Contract]:
    """Заглушка Task 3: истечение договоров реализуется в Task 4."""
    return []
