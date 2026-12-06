"""Договоры (Фаза 4): константы статусов/видов и статусная машина.

Модели — partner_server.models.Contract/ContractEvent; здесь только
разрешенные переходы и их метки для API/UI. Терминальные статусы
(signed, declined, expired) не имеют исходящих переходов; повторная
отправка sent → sent разрешена (resend).
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import legal, models, projects
from .config import settings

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
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _iso_after(*, days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(
        timespec="microseconds"
    )


def _add_event(
    db: Session,
    contract: models.Contract,
    *,
    type: str,
    actor: str,
    created_at: str,
    payload: dict | None = None,
) -> None:
    db.add(
        models.ContractEvent(
            event_id=f"cev-{uuid.uuid4().hex[:12]}",
            contract_id=contract.contract_id,
            tenant_id=contract.tenant_id,
            project_id=contract.project_id,
            type=type,
            actor=actor,
            payload_json=payload or {},
            created_at=created_at,
        )
    )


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


def _require_project_writable(
    db: Session, contract: models.Contract
) -> None:
    """Мутации договора запрещены, если проект в архиве."""
    project = db.get(models.Project, contract.project_id)
    if project is not None and project.archived_at is not None:
        raise ContractError("project_archived", "Проект в архиве", 409)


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
    if project.archived_at is not None:
        raise ContractError("project_archived", "Проект в архиве", 409)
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
    except legal.LegalError as err:
        db.rollback()
        if document is not None:
            _discard_document(db, document)
        raise ContractError(err.code, err.message, 422) from err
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
    """Реестр договоров компании с фильтрами по проекту, участнику и статусу.

    Истечение применяется к области фильтров до фильтра по статусу: строка,
    ставшая expired в этом вызове, попадает в выборку status="expired" и не
    попадает в status="sent".
    """
    scope = select(models.Contract).where(models.Contract.tenant_id == tenant_id)
    if project_id is not None:
        scope = scope.where(models.Contract.project_id == project_id)
    if participant_id is not None:
        scope = scope.where(models.Contract.participant_id == participant_id)
    due = list(
        db.scalars(
            scope.where(models.Contract.status.in_(("sent", "viewed")))
        ).all()
    )
    expire_due(db, due)
    stmt = scope
    if status is not None:
        stmt = stmt.where(models.Contract.status == status)
    return list(
        db.scalars(
            stmt.order_by(
                models.Contract.created_at.desc(),
                models.Contract.contract_id.desc(),
            )
        ).all()
    )


def serialize(db: Session, contract: models.Contract) -> dict:
    """Представление договора для API/UI: метки статуса/вида и имена."""
    project = db.get(models.Project, contract.project_id)
    participant = db.get(models.Participant, contract.participant_id)
    return {
        "contract_id": contract.contract_id,
        "project_id": contract.project_id,
        "project_name": project.name if project is not None else contract.project_id,
        "project_archived": bool(
            project is not None and project.archived_at is not None
        ),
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
        "decline_reason": contract.decline_reason,
        "has_signed_file": bool(contract.signed_file),
    }


def draft_document(
    db: Session, contract: models.Contract
) -> models.LegalDocument | None:
    """PDF-документ черновика, связанный с договором."""
    if contract.document_id is None:
        return None
    return db.get(models.LegalDocument, contract.document_id)


def _docs_dir() -> pathlib.Path:
    return pathlib.Path(settings.legal_docs_dir).expanduser()


def _inside_docs_dir(path: pathlib.Path) -> pathlib.Path:
    """Разрешить путь и убедиться, что он лежит внутри каталога документов."""
    resolved = path.resolve()
    if not resolved.is_relative_to(_docs_dir().resolve()):
        raise ContractError(
            "contract_file_missing", "Файл договора не найден", 404
        )
    return resolved


def draft_path(
    contract: models.Contract, document: models.LegalDocument | None
) -> pathlib.Path:
    """Путь к PDF черновика внутри каталога документов; иначе 404."""
    if document is None or not document.pdf_path:
        raise ContractError(
            "contract_file_missing", "Файл договора не найден", 404
        )
    path = _inside_docs_dir(pathlib.Path(document.pdf_path))
    if not path.exists():
        raise ContractError(
            "contract_file_missing", "Файл договора не найден", 404
        )
    return path


def signed_path(contract: models.Contract) -> pathlib.Path:
    """Путь к подписанному PDF внутри каталога документов; иначе 404."""
    if not contract.signed_file:
        raise ContractError(
            "contract_file_missing", "Подписанный файл не найден", 404
        )
    path = _inside_docs_dir(_docs_dir() / contract.signed_file)
    if not path.exists():
        raise ContractError(
            "contract_file_missing", "Подписанный файл не найден", 404
        )
    return path


def max_signed_bytes() -> int:
    """Максимальный размер подписанного PDF; читается из настроек при вызове."""
    return int(settings.contract_signed_max_mb) * 1024 * 1024


def _delivery_text(action: str) -> str:
    base = settings.public_base_url.rstrip("/")
    link = f"{base}/app/documents" if base else "/app/documents"
    if action == "remind":
        return f"Напоминание: договор ожидает подписания. Загрузите PDF: {link}"
    return f"Договор отправлен. Подпишите и загрузите PDF: {link}"


def send_contract(
    db: Session,
    contract: models.Contract,
    *,
    actor: str,
    ttl_days: int | None = None,
    remind_days: int | None = None,
) -> models.Contract:
    """Отправить черновик (sent) или повторно отправить уже отправленный (resent)."""
    _require_project_writable(db, contract)
    expire_due(db, [contract])
    _require_transition(contract, "sent")
    if draft_document(db, contract) is None:
        raise ContractError(
            "contract_document_missing", "У договора нет PDF-документа", 422
        )
    participant = db.get(models.Participant, contract.participant_id)
    email = _participant_email(db, participant)
    if not email:
        raise ContractError(
            "recipient_email_missing",
            "У участника нет почты для отправки договора",
            422,
        )

    old_status = contract.status
    legal.deliver_document(
        db,
        contract.document_id,
        recipient=email,
        text=_delivery_text("send"),
        kind="contract_sent",
    )
    now = _now_iso()
    ttl = settings.contract_ttl_days if ttl_days is None else ttl_days
    remind = settings.contract_remind_days if remind_days is None else remind_days
    contract.status = "sent"
    contract.recipient = email
    contract.sent_at = now
    contract.expires_at = _iso_after(days=ttl)
    contract.reminder_at = _iso_after(days=remind)
    contract.updated_at = now
    _add_event(
        db,
        contract,
        type="sent" if old_status == "draft" else "resent",
        actor=actor,
        created_at=now,
    )
    db.commit()
    return contract


def remind_contract(
    db: Session, contract: models.Contract, *, actor: str
) -> models.Contract:
    """Напомнить о подписании; допустимо только для sent/viewed."""
    _require_project_writable(db, contract)
    expire_due(db, [contract])
    if contract.status not in ("sent", "viewed"):
        raise ContractError(
            "contract_status_invalid",
            f"напоминание недоступно в статусе {contract.status}",
            409,
        )
    if draft_document(db, contract) is None:
        raise ContractError(
            "contract_document_missing", "У договора нет PDF-документа", 422
        )
    participant = db.get(models.Participant, contract.participant_id)
    email = _participant_email(db, participant)
    if not email:
        raise ContractError(
            "recipient_email_missing",
            "У участника нет почты для напоминания",
            422,
        )

    legal.deliver_document(
        db,
        contract.document_id,
        recipient=email,
        text=_delivery_text("remind"),
        kind="contract_reminder",
    )
    now = _now_iso()
    contract.recipient = email
    contract.reminder_at = _iso_after(days=settings.contract_remind_days)
    contract.updated_at = now
    _add_event(db, contract, type="reminded", actor=actor, created_at=now)
    db.commit()
    return contract


def mark_viewed(
    db: Session, contract: models.Contract, *, actor: str
) -> models.Contract:
    """Отметить просмотр: sent → viewed; повторный viewed — no-op."""
    expire_due(db, [contract])
    if contract.status == "viewed":
        return contract
    if contract.status != "sent":
        raise ContractError(
            "contract_status_invalid",
            f"просмотр недоступен в статусе {contract.status}",
            409,
        )
    now = _now_iso()
    contract.status = "viewed"
    contract.viewed_at = now
    contract.updated_at = now
    _add_event(db, contract, type="viewed", actor=actor, created_at=now)
    db.commit()
    return contract


def upload_signed(
    db: Session,
    contract: models.Contract,
    *,
    content: bytes,
    filename: str,
    actor: str,
) -> models.Contract:
    """Загрузить подписанный PDF (только sent/viewed) и закрыть договор.

    Имя файла генерирует сервер: `<contract_id>-signed.pdf` внутри
    `<legal_docs_dir>/signed`; пользовательское имя не используется.
    """
    _require_project_writable(db, contract)
    expire_due(db, [contract])
    if contract.status == "signed":
        raise ContractError(
            "contract_already_signed", "Договор уже подписан", 409
        )
    _require_transition(contract, "signed")

    if not content:
        raise ContractError(
            "contract_file_empty", "Файл не передан или пуст", 422
        )
    if not (filename or "").lower().endswith(".pdf"):
        raise ContractError(
            "contract_file_type", "Допустим только PDF", 422
        )
    if not content.startswith(b"%PDF-"):
        raise ContractError(
            "contract_file_not_pdf", "Содержимое файла не является PDF", 422
        )
    if len(content) > max_signed_bytes():
        raise ContractError(
            "contract_file_too_large", "Файл превышает допустимый размер", 413
        )

    target_dir = _docs_dir() / "signed"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{contract.contract_id}-signed.pdf"
    temp = target.with_suffix(".pdf.tmp")
    try:
        temp.write_bytes(content)
        os.replace(temp, target)
        now = _now_iso()
        contract.signed_file = f"signed/{target.name}"
        contract.signed_sha256 = hashlib.sha256(content).hexdigest()
        contract.signed_at = now
        contract.status = "signed"
        contract.updated_at = now
        _add_event(
            db,
            contract,
            type="signed",
            actor=actor,
            created_at=now,
            payload={"sha256": contract.signed_sha256, "size": len(content)},
        )
        db.commit()
    except Exception:
        db.rollback()
        target.unlink(missing_ok=True)
        temp.unlink(missing_ok=True)
        raise
    return contract


def decline_contract(
    db: Session,
    contract: models.Contract,
    *,
    reason: str,
    actor: str,
) -> models.Contract:
    """Отклонить договор (только sent/viewed) с причиной 5..2000 символов."""
    expire_due(db, [contract])
    _require_transition(contract, "declined")
    text = (reason or "").strip()
    if not 5 <= len(text) <= 2000:
        raise ContractError(
            "contract_reason_invalid",
            "Причина отказа должна быть от 5 до 2000 символов",
            422,
        )
    now = _now_iso()
    contract.status = "declined"
    contract.declined_at = now
    contract.decline_reason = text
    contract.updated_at = now
    _add_event(
        db,
        contract,
        type="declined",
        actor=actor,
        created_at=now,
        payload={"reason": text},
    )
    db.commit()
    return contract


def expire_due(
    db: Session, rows: list[models.Contract]
) -> list[models.Contract]:
    """Перевести в expired просроченные sent/viewed; один commit на пачку."""
    now = _now_iso()
    changed: list[models.Contract] = []
    for contract in rows:
        if contract.status not in ("sent", "viewed"):
            continue
        if not contract.expires_at or contract.expires_at > now:
            continue
        contract.status = "expired"
        contract.updated_at = now
        _add_event(
            db, contract, type="expired", actor="system", created_at=now
        )
        changed.append(contract)
    if changed:
        db.commit()
    return changed
