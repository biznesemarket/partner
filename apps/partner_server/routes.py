"""HTTP API M4–M6 (OpenAPI — docs/03-architecture/data-model.md §эндпоинты).

Аутентификация: Bearer-токен, если PARTNER_API_TOKEN задан; пустой токен —
demo-режим без авторизации (только local). Изоляция tenants — M5.
Дайджесты и споры дня — M6.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import pathlib
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Query,
    Response,
)
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit
from . import digest
from . import disputes
from . import legal
from . import service
from .config import settings
from .db import get_db
from . import models

router = APIRouter(prefix="/v1")

log = logging.getLogger("partner.routes")

# Сигналы — счетчики, а не журнал работы; 8 КиБ достаточно и ограничивает
# рост JSON в БД недобросовестным клиентом.
MAX_SIGNALS_BYTES = 8 * 1024


# ---------- схемы запросов ----------


class SessionIn(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    participant_id: str = Field(min_length=1, max_length=64)
    project_id: str = Field(min_length=1, max_length=64)
    task_ref: str | None = Field(default=None, max_length=255)
    branch: str | None = Field(default=None, max_length=255)
    agent_attached: bool = True
    started_at_utc: str = Field(max_length=40)


class HeartbeatIn(BaseModel):
    event_id: str = Field(min_length=1, max_length=64)
    session_id: str = Field(min_length=1, max_length=64)
    seq: int = Field(ge=0)
    cls: str = Field(pattern="^(active_human|supervised_agent|autonomous_agent|idle)$")
    start_utc: str = Field(max_length=40)
    end_utc: str = Field(max_length=40)
    signals: dict | None = None
    received_at_utc: str | None = Field(default=None, max_length=40)
    # Время отправки события устройством (ISO UTC). В production игнорируется:
    # сервер фиксирует received_at сам (PARTNER_TRUST_CLIENT_RECEIVED_AT=0).


class PolicyIn(BaseModel):
    project_id: str = Field(min_length=1, max_length=64)
    params_json: dict
    approved_by: str = Field(min_length=1, max_length=128)
    reason: str = Field(default="обновление политики", max_length=2000)


class RateVersionIn(BaseModel):
    policy_id: str = Field(min_length=1, max_length=64)
    effective_from: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    value_cents: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=2000)
    approved_by: str = Field(min_length=1, max_length=128)


class ProjectValuationIn(BaseModel):
    """ADR-0027: проектная оценка с датой; задним числом запрещена."""

    project_id: str = Field(min_length=1, max_length=64)
    effective_from: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    value_rub: int = Field(gt=0)
    reason: str = Field(min_length=5, max_length=2000)
    approved_by: str = Field(min_length=1, max_length=128)
    adr_ref: str = Field(default="ADR-0027", min_length=3, max_length=64)


class ProjectRateIn(BaseModel):
    """ADR-0027: ставка проекта по умолчанию, коп./ч."""

    project_id: str = Field(min_length=1, max_length=64)
    effective_from: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    value_cents: int = Field(gt=0)
    reason: str = Field(min_length=5, max_length=2000)
    approved_by: str = Field(min_length=1, max_length=128)


class ParticipantRateIn(ProjectRateIn):
    """Индивидуальная ставка участника; приоритетнее ставки проекта."""

    participant_id: str = Field(min_length=1, max_length=64)


class DisputeIn(BaseModel):
    participant_id: str = Field(min_length=1, max_length=64)
    opened_by: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=3, max_length=4000)
    interval_ids: list[str] = Field(default_factory=list, max_length=1000)


class DisputeResolveIn(BaseModel):
    decided_by: str = Field(min_length=1, max_length=128)
    decision: str = Field(pattern="^(approved|rejected)$")
    # required для approved (корректировка закрытого дня), иначе — ошибка домена
    delta_cents: int | None = None
    resolution: str | None = Field(default=None, max_length=4000)


class GateIn(BaseModel):
    """Снятие гейта юристом: done требует evidence (документ/дата/подписант)."""

    status: str = Field(pattern="^(open|done)$")
    evidence: str = Field(default="", max_length=4000)
    actor: str = Field(min_length=1, max_length=128)


class ActorIn(BaseModel):
    actor: str = Field(min_length=1, max_length=128)


class TemplateApprovalIn(BaseModel):
    """Юрист утверждает версию шаблонов; без этого PDF/email отключены."""

    version: str = Field(min_length=1, max_length=32)
    actor: str = Field(min_length=1, max_length=128)
    pdf_enabled: bool = True
    evidence: str = Field(default="", max_length=4000)


class LegalDocumentIn(BaseModel):
    project_id: str = Field(min_length=1, max_length=64)
    kind: str = Field(min_length=1, max_length=32)
    recipient: str = Field(min_length=1, max_length=128)
    data: dict = Field(default_factory=dict)
    actor: str = Field(min_length=1, max_length=128)


# ---------- зависимости ----------


@dataclass(frozen=True)
class Principal:
    """Аутентифицированный субъект API: токен → tenant-контекст (v1.2).

    tenant_id=None — глобальный административный токен (legacy PARTNER_API_TOKEN)
    или demo-режим: фильтрация по tenant не выполняется. tenant-токены задаются
    картой PARTNER_TENANT_TOKENS = {"<token>": "tenant_id"} (или объектом
    {"tenant_id": ..., "role": ..., "participant_id": ...}).

    Роли (T-06): admin (глобальный токен), director, participant, lawyer;
    demo — локальный режим без токена. participant обязан иметь participant_id,
    иначе доступ к данным закрыт (fail closed).
    """

    token: str
    tenant_id: str | None = None
    role: str = "director"
    participant_id: str | None = None


TENANT_ROLES = ("director", "participant", "lawyer")


def _tenant_tokens() -> dict[str, dict]:
    """Разобрать PARTNER_TENANT_TOKENS. Ошибка конфигурации — fail closed."""
    raw = (settings.tenant_tokens_json or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as err:
        raise HTTPException(
            500,
            {"code": "tenant_tokens_invalid", "detail": f"PARTNER_TENANT_TOKENS: {err}"},
        )
    if not isinstance(data, dict):
        raise HTTPException(
            500,
            {"code": "tenant_tokens_invalid",
             "detail": "PARTNER_TENANT_TOKENS должен быть JSON-объектом token → tenant"},
        )
    tokens: dict[str, dict] = {}
    for token, value in data.items():
        if not str(token).strip():
            raise HTTPException(
                500,
                {"code": "tenant_tokens_invalid",
                 "detail": "пустой токен недопустим"},
            )
        if isinstance(value, str):
            if not value.strip():
                raise HTTPException(
                    500,
                    {"code": "tenant_tokens_invalid",
                     "detail": f"токен {token!r}: tenant_id не может быть пустым"},
                )
            tokens[str(token)] = {"tenant_id": value, "role": "director"}
        elif isinstance(value, dict):
            role = value.get("role") or "director"
            if role not in TENANT_ROLES:
                raise HTTPException(
                    500,
                    {"code": "tenant_tokens_invalid",
                     "detail": f"роль {role!r} недопустима для tenant-токена: "
                               f"{', '.join(TENANT_ROLES)}"},
                )
            tenant_id = value.get("tenant_id")
            # Fail closed: иначе tenant-токен без привязки мог бы выбрать
            # произвольный tenant через заголовок X-Partner-Tenant.
            if not isinstance(tenant_id, str) or not tenant_id.strip():
                raise HTTPException(
                    500,
                    {"code": "tenant_tokens_invalid",
                     "detail": f"токен {token!r}: tenant_id обязателен для роли {role}"},
                )
            tokens[str(token)] = {
                "tenant_id": tenant_id,
                "role": role,
                "participant_id": value.get("participant_id"),
            }
        else:
            raise HTTPException(
                500,
                {"code": "tenant_tokens_invalid",
                 "detail": f"значение токена {token!r} должно быть строкой или объектом"},
            )
    return tokens


def _bearer_token(authorization: str | None) -> str:
    scheme, _, token = (authorization or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def require_token(
    authorization: str | None = Header(default=None),
    x_partner_tenant: str | None = Header(default=None, alias="X-Partner-Tenant"),
) -> Principal:
    """Bearer-аутентификация с tenant-контекстом.

    Приоритет: PARTNER_TENANT_TOKENS (токен привязан к tenant) → legacy
    PARTNER_API_TOKEN (глобальный admin; X-Partner-Tenant сужает область) →
    demo без токена. Сравнение — hmac.compare_digest (аудит-фиксы F1/F10).
    """
    supplied = _bearer_token(authorization)
    tenant_tokens = _tenant_tokens()

    if tenant_tokens:
        for known, meta in tenant_tokens.items():
            if supplied and hmac.compare_digest(supplied, known):
                bound = meta.get("tenant_id")
                if bound and x_partner_tenant and x_partner_tenant != bound:
                    raise HTTPException(
                        403,
                        {"code": "cross_tenant_denied",
                         "detail": "токен привязан к другому tenant"},
                    )
                return Principal(
                    token=supplied,
                    tenant_id=bound or x_partner_tenant,
                    role=meta.get("role") or "director",
                    participant_id=meta.get("participant_id"),
                )
        if settings.api_token and supplied and hmac.compare_digest(
            supplied, settings.api_token
        ):
            return Principal(token=supplied, tenant_id=x_partner_tenant, role="admin")
        raise HTTPException(status_code=401, detail="требуется Bearer-токен")

    if settings.api_token:
        if not supplied or not hmac.compare_digest(supplied, settings.api_token):
            raise HTTPException(status_code=401, detail="требуется Bearer-токен")
        return Principal(token=supplied, tenant_id=x_partner_tenant, role="admin")

    # demo-режим без токена: только local; tenant-заголовок допускается для тестов
    return Principal(token=supplied, tenant_id=x_partner_tenant, role="demo")


def require_roles(*roles: str):
    """T-06: зависимость «роль входит в разрешенные».

    admin (глобальный токен) и demo (локальный режим) проходят всегда;
    отказ пишется в audit как access.denied и возвращает 403 role_denied.
    """
    allowed = frozenset(roles)

    def dependency(
        principal: Principal = Depends(require_token),
        db: Session = Depends(get_db),
    ) -> Principal:
        if principal.role in ("admin", "demo") or principal.role in allowed:
            return principal
        audit.record(
            db,
            actor=f"role:{principal.role}",
            entity="api",
            entity_id="role",
            action="access.denied",
            new_value={"role": principal.role, "allowed": sorted(allowed)},
            tenant_id=principal.tenant_id,
        )
        raise HTTPException(
            403,
            {
                "code": "role_denied",
                "detail": f"роль {principal.role!r} не имеет доступа к этому ресурсу",
            },
        )

    return dependency


def require_metrics_token(
    authorization: str | None = Header(default=None),
) -> None:
    """Метрики — глобальные агрегаты: в production только по Bearer-токену.

    Порядок: PARTNER_METRICS_TOKEN (least privilege) или PARTNER_API_TOKEN.
    Если настроены только tenant-токены, без отдельного metrics-токена маршрут
    закрыт: tenant не должен видеть агрегаты других организаций. Demo без
    токенов (локальный запуск) остается открытым.
    """
    expected = [
        token for token in (settings.metrics_token, settings.api_token) if token
    ]
    if expected:
        supplied = _bearer_token(authorization)
        if not supplied or not any(
            hmac.compare_digest(supplied, token) for token in expected
        ):
            raise HTTPException(
                401,
                {
                    "code": "metrics_auth_required",
                    "detail": "требуется Bearer-токен метрик",
                },
            )
        return
    if (settings.tenant_tokens_json or "").strip():
        raise HTTPException(
            503,
            {
                "code": "metrics_token_missing",
                "detail": "задайте PARTNER_METRICS_TOKEN для /v1/metrics",
            },
        )


def ensure_participant_scope(
    db: Session, principal: Principal, participant_id: str
) -> None:
    """T-06: participant видит только свои данные; остальные роли — по tenant."""
    if principal.role != "participant":
        return
    if principal.participant_id and principal.participant_id == participant_id:
        return
    audit.record(
        db,
        actor=principal.participant_id or "participant",
        entity="api",
        entity_id="participant_scope",
        action="access.denied",
        new_value={"requested_participant": participant_id},
        meta={"role": principal.role},
        tenant_id=principal.tenant_id,
    )
    raise HTTPException(
        403,
        {
            "code": "participant_scope_denied",
            "detail": "участник может читать только свои данные",
        },
    )


def ensure_project_tenant(
    db: Session, project: models.Project, principal: Principal
) -> None:
    """Проект вне tenant-контекста токена → 403 + инцидент."""
    if principal.tenant_id and project.tenant_id != principal.tenant_id:
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="projects",
            entity_id=project.project_id,
            meta={"token_tenant": principal.tenant_id, "project_tenant": project.tenant_id},
            tenant_id=project.tenant_id,
            project_id=project.project_id,
        )
        raise HTTPException(
            403,
            {"code": "cross_tenant_denied",
             "detail": "проект принадлежит другой организации"},
        )


def get_project(
    project_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_token),
) -> models.Project:
    if project_id:
        project = db.get(models.Project, project_id)
        if project is None:
            raise HTTPException(404, f"проект {project_id!r} не найден")
        ensure_project_tenant(db, project, principal)
        return project
    stmt = select(models.Project)
    if principal.tenant_id:
        stmt = stmt.where(models.Project.tenant_id == principal.tenant_id)
    project = db.scalars(stmt.order_by(models.Project.project_id).limit(1)).first()
    if project is None:
        raise HTTPException(404, "в БД нет проектов — выполните seed")
    return project


def get_participant_or_404(db: Session, participant_id: str) -> models.Participant:
    participant = db.get(models.Participant, participant_id)
    if participant is None:
        raise HTTPException(404, f"участник {participant_id!r} не найден")
    return participant


def check_tenant_isolation(
    db: Session,
    project: models.Project,
    participant_id: str,
    principal: Principal | None = None,
) -> models.Participant:
    """M5.3: deny by default. Кросс-тенантный запрос → 403 + инцидент в аудите."""
    participant = get_participant_or_404(db, participant_id)
    if principal is not None:
        ensure_participant_scope(db, principal, participant_id)
    try:
        service.ensure_same_tenant(project, participant)
        if principal is not None and principal.tenant_id:
            if participant.tenant_id != principal.tenant_id:
                raise service.DomainError(
                    "cross_tenant_denied", "участник принадлежит другому tenant"
                )
    except service.DomainError as err:
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="participants",
            entity_id=participant_id,
            meta={"project": project.project_id, "project_tenant": project.tenant_id,
                  "participant_tenant": participant.tenant_id,
                  "token_tenant": principal.tenant_id if principal else None},
            tenant_id=project.tenant_id,
            project_id=project.project_id,
        )
        raise HTTPException(403, {"code": err.code, "detail": err.message})
    return participant


def ensure_participant_tenant(
    db: Session, participant: models.Participant, principal: Principal
) -> None:
    ensure_participant_scope(db, principal, participant.participant_id)
    if principal.tenant_id and participant.tenant_id != principal.tenant_id:
        audit.incident(
            db,
            code="cross_tenant_denied",
            entity="participants",
            entity_id=participant.participant_id,
            meta={"token_tenant": principal.tenant_id,
                  "participant_tenant": participant.tenant_id},
            tenant_id=participant.tenant_id,
        )
        raise HTTPException(
            403,
            {"code": "cross_tenant_denied",
             "detail": "участник принадлежит другой организации"},
        )


def scoped_project(
    db: Session, project_id: str | None, principal: Principal
) -> models.Project | None:
    """Необязательный фильтр project_id с проверкой tenant-контекста."""
    if not project_id:
        return None
    project = db.get(models.Project, project_id)
    if project is None:
        raise HTTPException(404, f"проект {project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    return project


def snapshot_in_scope(
    snapshot: models.Snapshot,
    principal: Principal,
    project: models.Project | None = None,
) -> bool:
    """Снапшот виден только своему tenant/project (payload M7.1)."""
    payload = snapshot.payload_json or {}
    if principal.tenant_id and payload.get("tenant_id") != principal.tenant_id:
        return False
    if project is not None and payload.get("project_id") != project.project_id:
        return False
    return True


def domain_error_status(code: str) -> int:
    if code in ("no_session", "no_policy", "day_other_project"):
        return 404
    if code == "cross_tenant_denied":
        return 403
    if code in ("day_project_conflict", "legal_state_busy"):
        return 409
    if code == "template_not_approved":
        return 403
    return 422


def _status_for(err: service.DomainError) -> int:
    """Явный status ошибки домена (M9.1: license_* → 402) или по коду."""
    return err.status or domain_error_status(err.code)


@router.get("/healthz", tags=["system"])
def healthz(db: Session = Depends(get_db)):
    """Проверка живости API и БД для healthcheck."""
    db.execute(select(1))
    return {"status": "ok"}


@router.get("/metrics", tags=["system"])
def metrics(
    db: Session = Depends(get_db),
    _auth: None = Depends(require_metrics_token),
):
    """M8.4: эксплуатационные метрики в формате Prometheus text.

    Доступ: Bearer PARTNER_METRICS_TOKEN (или PARTNER_API_TOKEN, если
    отдельный токен не задан). В demo-режиме без токенов открыт локально.
    Содержит только агрегаты — без персональных данных (runbook §алерты:
    days_open_overdue, digest_failed, day_close_delay).
    """
    from . import ops

    metrics = ops.collect(db)
    from . import licensing

    metrics.update(licensing.metrics_gauge(licensing.current_state(settings)))
    return Response(content=ops.render(metrics), media_type="text/plain")


@router.post("/sessions", status_code=201, tags=["tracking"])
def create_session(
    payload: SessionIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Создать сессию участника; повтор с тем же session_id идемпотентен."""
    existing = db.get(models.Session, payload.session_id)
    ensure_participant_scope(db, principal, payload.participant_id)
    if existing is not None:
        # Чужой session_id не должен подтверждаться и раскрывать существование.
        existing_project = db.get(models.Project, existing.project_id)
        if existing_project is not None:
            ensure_project_tenant(db, existing_project, principal)
        return {"status": "duplicate", "session_id": payload.session_id}  # идемпотентно
    project = db.get(models.Project, payload.project_id)
    if project is None:
        raise HTTPException(404, f"проект {payload.project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    # M5.3: сессия не может соединять участников разных организаций
    check_tenant_isolation(db, project, payload.participant_id, principal)
    db.add(
        models.Session(
            session_id=payload.session_id,
            participant_id=payload.participant_id,
            project_id=payload.project_id,
            # Пустая строка — тоже «нет привязки» (T-6), а не оплачиваемая задача.
            task_ref=payload.task_ref or None,
            branch=payload.branch or None,
            agent_attached=payload.agent_attached,
            started_at_utc=service.parse_utc(payload.started_at_utc).isoformat(timespec="seconds"),
        )
    )
    try:
        db.commit()
    except IntegrityError:
        # Параллельный повтор create_session: PK уже занят другим воркером.
        db.rollback()
        raced = db.get(models.Session, payload.session_id)
        if raced is None:
            raise
        raced_project = db.get(models.Project, raced.project_id)
        if raced_project is not None:
            ensure_project_tenant(db, raced_project, principal)
        return {"status": "duplicate", "session_id": payload.session_id}
    return {"status": "created", "session_id": payload.session_id}


@router.post("/heartbeats", tags=["tracking"])
def post_heartbeat(
    payload: HeartbeatIn,
    db: Session = Depends(get_db),
    x_partner_device: str | None = Header(default=None),
    x_partner_sign: str | None = Header(default=None),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Принять heartbeat: идемпотентно по event_id, с опциональной подписью устройства."""
    # ADR-0026/0027: Ed25519-подпись по канонической строке события.
    # Заголовки необязательны при require_device_sign=0;
    # при 1 неподписанный батч отклоняется (unsigned_heartbeat).
    if x_partner_device or x_partner_sign or settings.require_device_sign:
        _verify_device_signature(db, payload, x_partner_device, x_partner_sign)
    # v1.2: heartbeat не может писать в сессию чужого tenant.
    session = db.get(models.Session, payload.session_id)
    if session is not None:
        ensure_participant_scope(db, principal, session.participant_id)
        project = db.get(models.Project, session.project_id)
        if project is not None:
            ensure_project_tenant(db, project, principal)
    if payload.signals is not None:
        encoded = json.dumps(payload.signals, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_SIGNALS_BYTES:
            raise HTTPException(
                413,
                {"code": "signals_too_large",
                 "detail": f"signals больше {MAX_SIGNALS_BYTES} байт"},
            )
    # Время приема — серверное (time-accounting §3, threat-model T-4).
    # Клиентское received_at_utc принимается только на тестовых стендах:
    # иначе подстановка «свежего» времени обходит late_rejected (T-9).
    received_at = datetime.now(timezone.utc)
    if settings.trust_client_received_at and payload.received_at_utc:
        received_at = service.parse_utc(payload.received_at_utc)
    try:
        result = service.ingest_heartbeat(
            db,
            event_id=payload.event_id,
            session_id=payload.session_id,
            seq=payload.seq,
            cls=payload.cls,
            start_utc=payload.start_utc,
            end_utc=payload.end_utc,
            received_at=received_at,
            signals=payload.signals,
        )
    except service.DomainError as err:
        raise HTTPException(domain_error_status(err.code), {"code": err.code, "detail": err.message})
    return result


def _verify_device_signature(
    db: Session, payload: HeartbeatIn, device_id: str | None, sign: str | None
) -> None:
    from partner_cli.signing import verify_heartbeat

    if not device_id or not sign:
        audit.incident(
            db, code="unsigned_heartbeat", entity="heartbeats",
            entity_id=payload.event_id, meta={"session": payload.session_id},
        )
        raise HTTPException(422, {"code": "device_signature_required", "detail": "подпись устройства обязательна (PARTNER_REQUIRE_DEVICE_SIGN=1)"})
    device = db.get(models.Device, device_id)
    if device is None or device.status != "active":
        audit.incident(
            db, code="device_invalid", entity="devices", entity_id=device_id,
            meta={"event": payload.event_id},
        )
        raise HTTPException(403, {"code": "device_invalid", "detail": "устройство не зарегистрировано или отозвано"})
    session = db.get(models.Session, payload.session_id)
    if session is not None and device.participant_id != session.participant_id:
        audit.incident(
            db, code="device_participant_mismatch", entity="devices",
            entity_id=device_id,
            meta={"event": payload.event_id, "session": payload.session_id},
        )
        raise HTTPException(
            403,
            {"code": "device_participant_mismatch",
             "detail": "устройство принадлежит другому участнику"},
        )
    if not verify_heartbeat(
        device.public_key,
        sign,
        payload.event_id,
        payload.session_id,
        payload.seq,
        payload.start_utc,
        payload.end_utc,
    ):
        audit.incident(
            db, code="device_signature_invalid", entity="devices",
            entity_id=device_id, meta={"event": payload.event_id},
        )
        raise HTTPException(403, {"code": "device_signature_invalid", "detail": "подпись heartbeat не сходится с публичным ключом устройства"})


# ---------- устройства источников (threat-model §4, M9) ----------


class DeviceIn(BaseModel):
    participant_id: str = Field(min_length=1, max_length=64)
    public_key: str = Field(min_length=64, max_length=128)
    label: str = Field(default="", max_length=128)


@router.post("/devices", status_code=201, tags=["devices"])
def register_device(
    payload: DeviceIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Регистрация устройства: сервер получает только публичный ключ Ed25519.

    Приватный ключ генерируется и хранится у агента (файл 0600); HMAC-секрет
    устройства в БД не создается. Ротация: новое устройство + отзыв старого.
    """
    participant = get_participant_or_404(db, payload.participant_id)
    ensure_participant_tenant(db, participant, principal)
    import secrets as pysecrets
    from datetime import datetime as dt

    try:
        bytes.fromhex(payload.public_key)
    except ValueError:
        raise HTTPException(
            422,
            {"code": "bad_public_key",
             "detail": "public_key должен быть hex-строкой Ed25519 (32 байта)"},
        )
    device_id = f"dev-{pysecrets.token_hex(8)}"
    db.add(
        models.Device(
            device_id=device_id,
            participant_id=payload.participant_id,
            label=payload.label,
            public_key=payload.public_key,
            status="active",
            created_at=dt.now(timezone.utc).isoformat(timespec="seconds"),
        )
    )
    audit.record(
        db, actor="director", entity="devices", entity_id=device_id,
        action="registered", new_value={"participant": payload.participant_id, "label": payload.label},
        tenant_id=participant.tenant_id,
    )
    db.commit()
    return {"device_id": device_id, "participant_id": payload.participant_id}


@router.post("/devices/{device_id}/revoke", tags=["devices"])
def revoke_device(
    device_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Отозвать устройство участника; последующие подписанные heartbeat отклоняются."""
    device = db.get(models.Device, device_id)
    if device is None:
        raise HTTPException(404, f"устройство {device_id!r} не найдено")
    participant = get_participant_or_404(db, device.participant_id)
    ensure_participant_tenant(db, participant, principal)
    device.status = "revoked"
    audit.record(
        db, actor="director", entity="devices", entity_id=device_id,
        action="revoked", old_value={"status": "active"}, new_value={"status": "revoked"},
        tenant_id=participant.tenant_id,
    )
    db.commit()
    return {"device_id": device_id, "status": "revoked"}


@router.get("/devices", tags=["devices"])
def list_devices(
    participant_id: str = Query(...),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Список устройств участника: публичные метаданные, без приватных ключей."""
    participant = get_participant_or_404(db, participant_id)
    ensure_participant_tenant(db, participant, principal)
    rows = db.scalars(
        select(models.Device).where(models.Device.participant_id == participant_id)
    ).all()
    return [
        {"device_id": d.device_id, "label": d.label, "status": d.status, "created_at": d.created_at}
        for d in rows
    ]


@router.get("/days/{date}", tags=["days"])
def get_day(
    date: str,
    participant_id: str,
    project: models.Project = Depends(get_project),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """День участника: часы, сумма, доля и флаги; до закрытия — preview."""
    # Аудит F1 (P0): суммы/доли дня — персональные финансовые данные;
    # читаются только с Bearer (data-model.md §аутентификация). Открыты
    # лишь задокументированно публичные /v1/license и /v1/metrics (с токеном).
    check_tenant_isolation(db, project, participant_id, principal)
    try:
        return service.get_day(db, project, participant_id, date)
    except service.DomainError as err:
        raise HTTPException(_status_for(err), {"code": err.code, "detail": err.message})


def _deliver_notification_after_close(engine, notification_id: str | None) -> None:
    """Фоновая доставка одного уведомления; сбой не влияет на ответ API."""
    if not notification_id:
        return
    from . import notify
    from .db import make_sessionmaker

    try:
        with make_sessionmaker(engine)() as sess:
            n = sess.get(models.Notification, notification_id)
            if n is not None and n.status == notify.PENDING:
                notify.deliver(sess, n)
    except Exception:  # noqa: BLE001 — доставка не должна ронять процесс
        log.exception("фоновая доставка %s завершилась с ошибкой", notification_id)


@router.post("/days/{date}/close", tags=["days"])
def close_day(
    date: str,
    participant_id: str,
    background_tasks: BackgroundTasks,
    project: models.Project = Depends(get_project),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Закрыть день: неизменяемая запись, идемпотентно, поздние события — в adjustments."""
    check_tenant_isolation(db, project, participant_id, principal)
    try:
        result = service.close_day(db, project, participant_id, date)
    except service.DomainError as err:
        raise HTTPException(_status_for(err), {"code": err.code, "detail": err.message})
    # Очередь уведомлений уже содержит дайджест; доставка (SMTP/webhook) —
    # после ответа, чтобы сетевой канал не задерживал закрытие дня.
    background_tasks.add_task(
        _deliver_notification_after_close,
        db.get_bind(),
        result.get("notification_id"),
    )
    return result


@router.get("/license", tags=["system"])
def license_state():
    """M9.1: состояние лицензии подписки (ADR-0018) — без PII, открыто для
    мониторинга; используется дежурным и дашбордом установки."""
    from . import licensing

    return licensing.current_state(settings).as_dict()


@router.get("/days/{date}/explain", tags=["days"])
def explain_day(
    date: str,
    participant_id: str,
    project: models.Project = Depends(get_project),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Объяснение начисления: интервалы, union-секунды по классам, капы, версии."""
    check_tenant_isolation(db, project, participant_id, principal)
    try:
        pieces, flags, agent_attached = service.day_intervals(
            db, project, participant_id, date
        )
        computed = service.compute_day(db, project, participant_id, date)
        pol, _, params = service.load_policy(db, project.project_id)
    except service.DomainError as err:
        raise HTTPException(
            _status_for(err), {"code": err.code, "detail": err.message}
        )
    return {
        **computed,
        "explain": {
            "policy_id": pol.policy_id,
            "rate_version_applied": computed["rate_version"],
            "interval_union_rule": "R3: пересечение не суммируется",
            "antifraud_params": {
                "night_spike_hours": params.get("night_spike_hours", 6.0),
                "max_clock_skew_sec": params.get("max_clock_skew_sec", 120.0),
            },
            "raw_pieces": pieces and [
                {"start_s": p.interval.start_s, "end_s": p.interval.end_s,
                 "cls": p.interval.cls, "seconds": p.interval.seconds}
                for p in pieces
            ],
            "flags_source": flags,
            "agent_attached": agent_attached,
        },
    }


# Аудит F21 (P1): /status/summary регистрируется ДО /status/{participant_id} —
# иначе статический маршрут перебивается динамическим и всегда 404
# («участник 'summary' не найден»), эндпоинт недостижим.
@router.get("/status/summary", tags=["status"])
def status_summary(
    month: str | None = Query(default=None, pattern="^\\d{4}-\\d{2}$"),
    project: models.Project = Depends(get_project),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_roles("director")),
):
    """Сводка директора: суммы по участникам за месяц (по умолчанию текущий)."""
    month = month or _current_month(project)
    rows = db.execute(
        select(
            models.DayRecord.participant_id,
            func.sum(models.DayRecord.paid_seconds),
            func.sum(models.DayRecord.amount_cents),
        )
        .where(models.DayRecord.project_id == project.project_id)
        .where(models.DayRecord.date.like(f"{month}%"))
        .group_by(models.DayRecord.participant_id)
    ).all()
    deltas = dict(
        db.execute(
            select(
                models.DayRecord.participant_id,
                func.sum(models.Adjustment.delta_cents),
            )
            .join(
                models.Adjustment,
                models.Adjustment.day_id == models.DayRecord.day_id,
            )
            .where(models.DayRecord.project_id == project.project_id)
            .where(models.DayRecord.date.like(f"{month}%"))
            .group_by(models.DayRecord.participant_id)
        ).all()
    )
    share_rows = db.execute(
        select(
            models.DayRecord.participant_id,
            models.DayRecord.share,
            models.DayRecord.share_bp,
            models.DayRecord.pending_share,
            models.DayRecord.cap_unmet,
        )
        .where(models.DayRecord.project_id == project.project_id)
        .where(models.DayRecord.date.like(f"{month}%"))
        .where(models.DayRecord.closed == 1)
    ).all()
    shares: dict[str, dict[str, Decimal]] = {}
    for pid, share, share_bp, pending, cap_unmet in share_rows:
        bucket = shares.setdefault(
            pid, {"share": Decimal(0), "pending": Decimal(0), "cap_unmet": Decimal(0)}
        )
        try:
            value = Decimal(str(share)) if share not in (None, "", "0") else (
                Decimal(str(share_bp or "0")) / 10000
            )
        except ArithmeticError:
            value = Decimal(0)
        bucket["share"] += value
        try:
            bucket["pending"] += Decimal(str(pending or "0"))
            bucket["cap_unmet"] += Decimal(str(cap_unmet or "0"))
        except ArithmeticError:
            pass
    project_view = service.project_equity(db, project)
    return {
        "month": month,
        "project_id": project.project_id,
        "participants": [
            {
                "participant_id": pid,
                "paid_hours_month": str(Decimal(ps or 0) / 3600),
                "amount_rub_month": str(Decimal(ac or 0) / 100),
                "adjustments_delta_cents": int(deltas.get(pid) or 0),
                "effective_amount_rub": str(
                    (Decimal(ac or 0) + Decimal(deltas.get(pid) or 0)) / 100
                ),
                "base_share": str(shares.get(pid, {}).get("share", Decimal(0))),
                "base_pct": str(
                    (shares.get(pid, {}).get("share", Decimal(0)) * 100).quantize(
                        Decimal("0.0001")
                    )
                ),
                "pending_share": str(shares.get(pid, {}).get("pending", Decimal(0))),
                "pending_pct": str(
                    (shares.get(pid, {}).get("pending", Decimal(0)) * 100).quantize(
                        Decimal("0.0001")
                    )
                ),
                "cap_unmet": str(shares.get(pid, {}).get("cap_unmet", Decimal(0))),
            }
            for pid, ps, ac in rows
        ],
        "project": project_view,
    }


@router.get("/status/{participant_id}", tags=["status"])
def status_month(
    participant_id: str,
    month: str | None = Query(default=None, pattern="^\\d{4}-\\d{2}$"),
    project: models.Project = Depends(get_project),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Месячный статус участника: закрытые дни, суммы, доля и флаги."""
    check_tenant_isolation(db, project, participant_id, principal)
    rows = db.execute(
        select(
            models.DayRecord.date,
            models.DayRecord.paid_seconds,
            models.DayRecord.amount_cents,
            models.DayRecord.share,
            models.DayRecord.share_bp,
            models.DayRecord.pending_share,
            models.DayRecord.cap_unmet,
            models.DayRecord.rate_cents,
            models.DayRecord.valuation_rub,
            models.DayRecord.vmax_rub,
        )
        .where(models.DayRecord.participant_id == participant_id)
        .where(models.DayRecord.project_id == project.project_id)
        .where(models.DayRecord.date.like(f"{month or _current_month(project)}%"))
        .order_by(models.DayRecord.date)
    ).all()
    paid_seconds = sum(r.paid_seconds for r in rows)
    amount_cents = sum(r.amount_cents for r in rows)
    share_total = sum(
        (
            Decimal(str(r.share))
            if r.share not in (None, "", "0")
            else Decimal(str(r.share_bp or "0")) / 10000
            for r in rows
        ),
        Decimal(0),
    )
    pending_total = sum((Decimal(str(r.pending_share or "0")) for r in rows), Decimal(0))
    cap_unmet_total = sum((Decimal(str(r.cap_unmet or "0")) for r in rows), Decimal(0))
    return {
        "participant_id": participant_id,
        "month": month or _current_month(project),
        "days": [
            {"date": r.date, "paid_seconds": r.paid_seconds,
             "amount_cents": r.amount_cents, "share": r.share,
             "pending_share": r.pending_share, "cap_unmet": r.cap_unmet,
             "rate_cents": r.rate_cents, "valuation_rub": r.valuation_rub,
             "vmax_rub": r.vmax_rub}
            for r in rows
        ],
        "paid_seconds_month": paid_seconds,
        "paid_hours_month": str(Decimal(paid_seconds) / 3600),
        "amount_cents_month": amount_cents,
        "amount_rub_month": str(Decimal(amount_cents) / 100),
        "share": str(share_total),
        "share_bp_month": str((share_total * 10000).quantize(Decimal("0.0001"))),
        "share_pct_month": str((share_total * 100).quantize(Decimal("0.0001"))),
        "pending_share": str(pending_total),
        "pending_pct": str((pending_total * 100).quantize(Decimal("0.0001"))),
        "cap_unmet": str(cap_unmet_total),
        "project": service.project_equity(db, project),
    }


def _current_month(project: models.Project | None = None) -> str:
    """Текущий месяц YYYY-MM. Аудит-фикс F12 (P3): по поясу проекта, а не UTC —
    закрытые дни датированы локальными датами проекта; у поясов с offset
    > +12 ч или < 0 месяц в границах суток расходится с UTC."""
    if project is not None:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(project.timezone)).isoformat()[:7]
    return datetime.now(timezone.utc).isoformat()[:7]


@router.get("/flags", tags=["status"])
def list_flags(
    month: str | None = Query(default=None, pattern="^\\d{4}-\\d{2}$"),
    code: str | None = Query(default=None),
    participant_id: str | None = Query(default=None),
    limit: int = Query(default=1000, ge=1, le=5000),
    project: models.Project = Depends(get_project),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_roles("director")),
):
    """Флаги закрытых дней для дашборда директора (tenant/project-scoped).

    Возвращает антифрод/кап-флаги месяца с исходной и эффективной суммой
    дня (с учётом append-only adjustments). Флаги не меняют начисление.
    """
    month = month or _current_month(project)
    stmt = (
        select(models.Flag, models.DayRecord)
        .join(models.DayRecord, models.Flag.day_id == models.DayRecord.day_id)
        .where(models.DayRecord.project_id == project.project_id)
        .where(models.DayRecord.date.like(f"{month}%"))
        .order_by(
            models.DayRecord.date,
            models.DayRecord.participant_id,
            models.Flag.code,
        )
        .limit(limit)
    )
    if code:
        stmt = stmt.where(models.Flag.code == code)
    if participant_id:
        stmt = stmt.where(models.DayRecord.participant_id == participant_id)
    rows = db.execute(stmt).all()

    day_ids = [rec.day_id for _, rec in rows]
    deltas: dict[str, int] = {}
    if day_ids:
        for day_id, delta in db.execute(
            select(models.Adjustment.day_id, func.sum(models.Adjustment.delta_cents))
            .where(models.Adjustment.day_id.in_(day_ids))
            .group_by(models.Adjustment.day_id)
        ).all():
            deltas[day_id] = int(delta or 0)

    return {
        "month": month,
        "project_id": project.project_id,
        "limit": limit,
        "count": len(rows),
        "flags": [
            {
                "day_id": rec.day_id,
                "participant_id": rec.participant_id,
                "date": rec.date,
                "code": flag.code,
                "detail": flag.detail,
                "paid_seconds": rec.paid_seconds,
                "amount_cents": rec.amount_cents,
                "effective_amount_cents": rec.amount_cents + deltas.get(rec.day_id, 0),
                "closed": bool(rec.closed),
            }
            for flag, rec in rows
        ],
    }


# ---------- дайджесты и споры (M6) ----------


@router.get("/digest/day/{date}", tags=["digest"])
def digest_day(
    date: str,
    participant_id: str,
    project: models.Project = Depends(get_project),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Дайджест закрытого дня: числа воспроизводимы из БД (DoD M6)."""
    check_tenant_isolation(db, project, participant_id, principal)
    try:
        d = digest.day_digest(db, project, participant_id, date)
    except digest.DigestError as err:
        raise HTTPException(domain_error_status(err.code), {"code": err.code, "detail": err.message})
    return {**d, "text": digest.render_day_digest(d)}


@router.get("/digest/month/{month}", tags=["digest"])
def digest_month(
    month: str,
    participant_id: str,
    project: models.Project = Depends(get_project),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Месячный дайджест: часы, вклад, доли, остаток пула, pending."""
    check_tenant_isolation(db, project, participant_id, principal)
    try:
        m = digest.month_digest(db, project, participant_id, month)
    except digest.DigestError as err:
        raise HTTPException(domain_error_status(err.code), {"code": err.code, "detail": err.message})
    return {**m, "text": digest.render_month_digest(m)}


@router.post("/days/{date}/disputes", status_code=201, tags=["disputes"])
def open_dispute(
    date: str,
    payload: DisputeIn,
    project: models.Project = Depends(get_project),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Спор дня: разработчик помечает день (и опционально интервалы)."""
    check_tenant_isolation(db, project, payload.participant_id, principal)
    try:
        return disputes.open_dispute(
            db,
            project,
            payload.participant_id,
            date,
            opened_by=payload.opened_by,
            reason=payload.reason,
            interval_ids=payload.interval_ids,
        )
    except disputes.DisputeError as err:
        raise HTTPException(domain_error_status(err.code), {"code": err.code, "detail": err.message})


@router.post("/disputes/{dispute_id}/resolve", tags=["disputes"])
def resolve_dispute(
    dispute_id: str,
    payload: DisputeResolveIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director")),
):
    """Решение директора в окне 3 дней; approved → adjustment (append-only)."""
    dispute = db.get(models.Dispute, dispute_id)
    if dispute is None:
        raise HTTPException(404, {"code": "no_dispute",
                                  "detail": f"спор {dispute_id!r} не найден"})
    project = db.get(models.Project, dispute.project_id)
    if project is None:
        raise HTTPException(404, {"code": "no_project",
                                  "detail": f"проект {dispute.project_id!r} не найден"})
    ensure_project_tenant(db, project, principal)
    try:
        return disputes.resolve_dispute(
            db,
            dispute_id,
            decided_by=payload.decided_by,
            decision=payload.decision,
            delta_cents=payload.delta_cents,
            resolution=payload.resolution,
            project=project,
        )
    except disputes.DisputeError as err:
        raise HTTPException(domain_error_status(err.code), {"code": err.code, "detail": err.message})


@router.get("/disputes", tags=["disputes"])
def list_disputes(
    status: str | None = Query(default=None, pattern="^(open|resolved|rejected|expired)$"),
    project_id: str | None = Query(default=None),
    month: str | None = Query(default=None, pattern="^\\d{4}-\\d{2}$"),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director")),
):
    """Список споров (директор): фильтр по статусу, проекту и месяцу дня."""
    project = scoped_project(db, project_id, principal)
    rows = disputes.list_disputes(
        db,
        status=status,
        limit=limit,
        tenant_id=principal.tenant_id,
        project_id=project.project_id if project else None,
        month=month,
    )
    return {
        "count": len(rows),
        "disputes": [
            {
                "dispute_id": d.dispute_id,
                "day_id": d.day_id,
                "participant_id": d.participant_id,
                "status": d.status,
                "opened_by": d.opened_by,
                "opened_at": d.opened_at,
                "window_deadline": d.window_deadline,
                "interval_refs": d.interval_refs or [],
                "reason": d.reason,
                "decided_by": d.decided_by,
                "decided_at": d.decided_at,
                "resolution": d.resolution,
            }
            for d in rows
        ],
    }


@router.get("/notifications", tags=["digest"])
def notifications_list(
    status: str | None = Query(default=None, pattern="^(pending|sent|failed)$"),
    recipient: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Журнал доставки дайджестов: канал, статус, attempts/last_error (M8.4)."""
    project = scoped_project(db, project_id, principal)
    if principal.role == "participant":
        recipient = principal.participant_id
        ensure_participant_scope(db, principal, recipient or "")
    stmt = select(models.Notification).order_by(models.Notification.created_at.desc()).limit(limit)
    if principal.tenant_id:
        stmt = stmt.where(models.Notification.tenant_id == principal.tenant_id)
    if project:
        stmt = stmt.where(models.Notification.project_id == project.project_id)
    if status:
        stmt = stmt.where(models.Notification.status == status)
    if recipient:
        stmt = stmt.where(models.Notification.recipient == recipient)
    rows = db.scalars(stmt).all()
    return {
        "count": len(rows),
        "notifications": [
            {
                "notification_id": n.notification_id,
                "kind": n.kind,
                "recipient": n.recipient,
                "channel": n.channel,
                "status": n.status,
                "attempts": n.attempts,
                "last_error": n.last_error,
                "created_at": n.created_at,
                "sent_at": n.sent_at,
                "text": n.text,
                "attachment_name": n.attachment_name,
            }
            for n in rows
        ],
    }


# ---------- политика и аудит (M5.4) ----------


@router.post("/policies", status_code=201, tags=["policy"])
def create_policy_version(
    payload: PolicyIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director")),
):
    """Новая версия политики: иммутабельна, действует с даты (R-4, threat-model §3)."""
    project = db.get(models.Project, payload.project_id)
    if project is None:
        raise HTTPException(404, f"проект {payload.project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    current = db.scalars(
        select(models.Policy)
        .where(models.Policy.project_id == project.project_id)
        .order_by(models.Policy.policy_version.desc())
        .limit(1)
    ).first()
    old_params = dict(current.params_json) if current else None
    new_version = (current.policy_version + 1) if current else 1
    canonical = json.dumps(payload.params_json, sort_keys=True, ensure_ascii=False)
    sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    policy_id = f"pol-{project.project_id}-v{new_version}"
    db.add(
        models.Policy(
            policy_id=policy_id,
            project_id=project.project_id,
            policy_version=new_version,
            sha256=sha,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            params_json=payload.params_json,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        # Два директора создали версию одновременно — второй получает 409,
        # а не 500, и перечитывает актуальную версию.
        db.rollback()
        raise HTTPException(
            409,
            {"code": "policy_conflict",
             "detail": "политика уже обновлена параллельным запросом; повторите"},
        )
    audit.record(
        db,
        actor=payload.approved_by,
        entity="policies",
        entity_id=policy_id,
        action="policy.create",
        old_value=old_params,
        new_value=payload.params_json,
        meta={"reason": payload.reason, "version": new_version},
        tenant_id=project.tenant_id,
        project_id=project.project_id,
    )
    return {
        "status": "created",
        "policy_id": policy_id,
        "policy_version": new_version,
        "sha256": sha,
    }


@router.post("/rate-versions", status_code=201, tags=["policy"])
def create_rate_version(
    payload: RateVersionIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director")),
):
    """Новая версия ставки. Заднее число запрещено (V-04, R-2)."""
    policy = db.get(models.Policy, payload.policy_id)
    if policy is None:
        raise HTTPException(404, f"политика {payload.policy_id!r} не найдена")
    project = db.get(models.Project, policy.project_id)
    if project is None:
        raise HTTPException(404, f"проект {policy.project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    today = datetime.now(timezone.utc).date().isoformat()
    if payload.effective_from < today:
        audit.incident(
            db,
            code="rate_backdated",
            entity="rate_versions",
            entity_id=f"{payload.policy_id}|{payload.effective_from}",
            meta={"effective_from": payload.effective_from, "today": today},
            tenant_id=project.tenant_id,
            project_id=project.project_id,
        )
        raise HTTPException(
            422,
            {"code": "version_backdated",
             "detail": f"effective_from {payload.effective_from} раньше сегодня ({today}): заднее число запрещено (V-04)"},
        )
    existing = db.get(
        models.RateVersion, (payload.policy_id, payload.effective_from)
    )
    if existing is not None:
        return {"status": "duplicate", "policy_id": payload.policy_id,
                "effective_from": payload.effective_from}
    db.add(
        models.RateVersion(
            policy_id=payload.policy_id,
            effective_from=payload.effective_from,
            value_cents=payload.value_cents,
            reason=payload.reason,
            approved_by=payload.approved_by,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"status": "duplicate", "policy_id": payload.policy_id,
                "effective_from": payload.effective_from}
    audit.record(
        db,
        actor=payload.approved_by,
        entity="rate_versions",
        entity_id=f"{payload.policy_id}|{payload.effective_from}",
        action="rate_version.create",
        new_value={"value_cents": payload.value_cents, "reason": payload.reason},
        tenant_id=project.tenant_id,
        project_id=project.project_id,
    )
    return {"status": "created", "policy_id": payload.policy_id,
            "effective_from": payload.effective_from}


def _today_local(project: models.Project) -> str:
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(project.timezone)).date().isoformat()


def _ensure_not_backdated(project: models.Project, effective_from: str) -> None:
    today = _today_local(project)
    if effective_from < today:
        raise HTTPException(
            422,
            {"code": "version_backdated",
             "detail": f"effective_from {effective_from} раньше сегодня ({today}): "
                       "заднее число запрещено (V-04)"},
        )


@router.post("/project-valuations", status_code=201, tags=["policy"])
def create_project_valuation(
    payload: ProjectValuationIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director")),
):
    """Новая оценка проекта (ADR-0027): версия с датой, переоценка и cap_unmet."""
    project = db.get(models.Project, payload.project_id)
    if project is None:
        raise HTTPException(404, f"проект {payload.project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    _ensure_not_backdated(project, payload.effective_from)
    existing = db.get(
        models.ProjectValuation,
        (payload.project_id, payload.effective_from),
    )
    if existing is not None:
        return {
            "status": "duplicate",
            "project_id": payload.project_id,
            "effective_from": payload.effective_from,
            "value_rub": existing.value_rub,
        }
    db.add(
        models.ProjectValuation(
            project_id=payload.project_id,
            effective_from=payload.effective_from,
            value_rub=payload.value_rub,
            reason=payload.reason,
            approved_by=payload.approved_by,
            adr_ref=payload.adr_ref,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"status": "duplicate", "project_id": payload.project_id,
                "effective_from": payload.effective_from}
    row = db.get(models.ProjectValuation, (payload.project_id, payload.effective_from))
    audit.record(
        db, actor=payload.approved_by, entity="project_valuations",
        entity_id=f"{payload.project_id}|{payload.effective_from}",
        action="project_valuation.create",
        new_value={"value_rub": payload.value_rub, "reason": payload.reason,
                   "adr_ref": payload.adr_ref},
        tenant_id=project.tenant_id, project_id=project.project_id,
    )
    adjustment_ids: list[str] = []
    cap_unmet = "0"
    if row is not None:
        adjustment_ids = service.record_cap_adjustments(db, project, row)
        view = service.project_equity(db, project, payload.effective_from)
        cap_unmet = view["cap_unmet"]
        db.commit()
        if Decimal(cap_unmet) > 0:
            # Директор должен увидеть нехватку лимита, а не молчаливое усечение.
            try:
                from . import notify

                notify.queue(
                    db, kind="cap_unmet", recipient="director",
                    payload={"project_id": project.project_id,
                             "valuation": payload.value_rub,
                             "cap_unmet": cap_unmet,
                             "adjustments": adjustment_ids},
                    text=(f"Переоценка {project.project_id} до {payload.value_rub} ₽: "
                          f"порог требует больше 100%, cap_unmet={cap_unmet}."),
                    tenant_id=project.tenant_id, project_id=project.project_id,
                )
            except Exception:  # noqa: BLE001
                pass
    return {
        "status": "created",
        "project_id": payload.project_id,
        "effective_from": payload.effective_from,
        "value_rub": payload.value_rub,
        "cap_unmet": cap_unmet,
        "equity_adjustments": adjustment_ids,
    }


@router.post("/project-rates", status_code=201, tags=["policy"])
def create_project_rate(
    payload: ProjectRateIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director")),
):
    """Ставка проекта по умолчанию с датой (коп./ч)."""
    project = db.get(models.Project, payload.project_id)
    if project is None:
        raise HTTPException(404, f"проект {payload.project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    _ensure_not_backdated(project, payload.effective_from)
    existing = db.get(models.ProjectRate, (payload.project_id, payload.effective_from))
    if existing is not None:
        return {"status": "duplicate", "project_id": payload.project_id,
                "effective_from": payload.effective_from}
    db.add(
        models.ProjectRate(
            project_id=payload.project_id,
            effective_from=payload.effective_from,
            value_cents=payload.value_cents,
            reason=payload.reason,
            approved_by=payload.approved_by,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"status": "duplicate", "project_id": payload.project_id,
                "effective_from": payload.effective_from}
    audit.record(
        db, actor=payload.approved_by, entity="project_rates",
        entity_id=f"{payload.project_id}|{payload.effective_from}",
        action="project_rate.create",
        new_value={"value_cents": payload.value_cents, "reason": payload.reason},
        tenant_id=project.tenant_id, project_id=project.project_id,
    )
    return {"status": "created", "project_id": payload.project_id,
            "effective_from": payload.effective_from,
            "value_cents": payload.value_cents}


@router.post("/participant-rates", status_code=201, tags=["policy"])
def create_participant_rate(
    payload: ParticipantRateIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director")),
):
    """Индивидуальная ставка участника: приоритетнее ставки проекта."""
    project = db.get(models.Project, payload.project_id)
    if project is None:
        raise HTTPException(404, f"проект {payload.project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    participant = get_participant_or_404(db, payload.participant_id)
    ensure_participant_tenant(db, participant, principal)
    _ensure_not_backdated(project, payload.effective_from)
    existing = db.get(
        models.ParticipantRate,
        (payload.project_id, payload.participant_id, payload.effective_from),
    )
    if existing is not None:
        return {"status": "duplicate", "project_id": payload.project_id,
                "participant_id": payload.participant_id,
                "effective_from": payload.effective_from}
    db.add(
        models.ParticipantRate(
            project_id=payload.project_id,
            participant_id=payload.participant_id,
            effective_from=payload.effective_from,
            value_cents=payload.value_cents,
            reason=payload.reason,
            approved_by=payload.approved_by,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"status": "duplicate", "project_id": payload.project_id,
                "participant_id": payload.participant_id,
                "effective_from": payload.effective_from}
    audit.record(
        db, actor=payload.approved_by, entity="participant_rates",
        entity_id=f"{payload.project_id}|{payload.participant_id}|{payload.effective_from}",
        action="participant_rate.create",
        new_value={"value_cents": payload.value_cents, "reason": payload.reason},
        tenant_id=project.tenant_id, project_id=project.project_id,
    )
    return {"status": "created", "project_id": payload.project_id,
            "participant_id": payload.participant_id,
            "effective_from": payload.effective_from,
            "value_cents": payload.value_cents}


@router.get("/equity/{project_id}", tags=["status"])
def equity_summary(
    project_id: str,
    as_of: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "participant")),
):
    """Проектная сводка долей: базовая/текущая доля, рубли, pending, cap_unmet."""
    project = db.get(models.Project, project_id)
    if project is None:
        raise HTTPException(404, f"проект {project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    try:
        view = service.project_equity(db, project, as_of)
    except service.DomainError as err:
        raise HTTPException(_status_for(err), {"code": err.code, "detail": err.message})
    if principal.role == "participant":
        own = principal.participant_id
        view["participants"] = [
            p for p in view["participants"] if p["participant_id"] == own
        ]
    return view


@router.get("/audit", tags=["audit"])
def audit_list(
    entity: str | None = Query(default=None),
    project_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director")),
):
    """Журнал действий и инцидентов (директор). Append-only."""
    project = scoped_project(db, project_id, principal)
    entries = audit.list_entries(
        db,
        entity=entity,
        limit=limit,
        tenant_id=principal.tenant_id,
        project_id=project.project_id if project else None,
    )
    return {
        "count": len(entries),
        "entries": [
            {
                "audit_id": e.audit_id,
                "ts": e.ts,
                "actor": e.actor,
                "entity": e.entity,
                "entity_id": e.entity_id,
                "action": e.action,
                "old_value": e.old_value,
                "new_value": e.new_value,
                "meta": e.meta,
            }
            for e in entries
        ],
    }


# ---------- юридический модуль (M7) ----------


def _legal_status(db: Session) -> dict:
    state = legal.load_state(pathlib.Path(settings.legal_file))
    return {
        "enabled": bool(state["legal"].get("enabled")),
        "enabled_at": state["legal"].get("enabled_at"),
        "unclosed_gates": legal.unclosed_gates(state),
        "gates": legal.gate_report(state),
        "templates": legal.template_status(state),
    }


@router.get("/legal", tags=["legal"])
def legal_status(db: Session = Depends(get_db), _: Principal = Depends(require_roles("director", "lawyer"))):
    """Статус юридического модуля, гейты G-01…G-09 и готовность шаблонов."""
    return _legal_status(db)


@router.post("/legal/gates/{gate_id}", tags=["legal"])
def legal_set_gate(gate_id: str, payload: GateIn, db: Session = Depends(get_db), _: Principal = Depends(require_roles("lawyer"))):
    """Юрист снимает (done) или возвращает (open) гейт; done требует evidence."""
    try:
        entry = legal.set_gate(
            pathlib.Path(settings.legal_file),
            gate_id,
            status=payload.status,
            evidence=payload.evidence,
            actor=payload.actor,
        )
    except legal.LegalError as err:
        raise HTTPException(domain_error_status(err.code), {"code": err.code, "detail": err.message})
    audit.record(
        db,
        actor=payload.actor,
        entity="legal",
        entity_id=gate_id,
        action=f"gate.{payload.status}",
        new_value={"status": payload.status, "evidence": payload.evidence},
    )
    return entry


@router.post("/legal/templates/approve", tags=["legal"])
def legal_approve_templates(
    payload: TemplateApprovalIn,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_roles("lawyer")),
):
    """Утвердить версию шаблонов; без этого PDF/email не генерируются."""
    try:
        result = legal.approve_templates(
            pathlib.Path(settings.legal_file),
            version=payload.version,
            actor=payload.actor,
            pdf_enabled=payload.pdf_enabled,
            evidence=payload.evidence,
        )
    except legal.LegalError as err:
        raise HTTPException(_status_for(err), {"code": err.code, "detail": err.message})
    audit.record(
        db, actor=payload.actor, entity="legal", entity_id="templates",
        action="legal_templates.approve",
        new_value={"template_version": payload.version,
                   "pdf_enabled": payload.pdf_enabled},
    )
    return result


@router.post("/legal/documents", status_code=201, tags=["legal"])
def legal_generate_document(
    payload: LegalDocumentIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "lawyer")),
):
    """Сгенерировать PDF по утвержденному шаблону и поставить email в очередь."""
    project = db.get(models.Project, payload.project_id)
    if project is None:
        raise HTTPException(404, f"проект {payload.project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    try:
        result = legal.generate_document(
            db, project, kind=payload.kind, recipient=payload.recipient,
            data=payload.data, actor=payload.actor,
        )
    except legal.LegalError as err:
        audit.incident(
            db, code=err.code, entity="legal", entity_id=payload.project_id,
            meta={"kind": payload.kind, "actor": payload.actor},
            tenant_id=project.tenant_id, project_id=project.project_id,
        )
        raise HTTPException(_status_for(err), {"code": err.code, "detail": err.message})
    audit.record(
        db, actor=payload.actor, entity="legal_documents",
        entity_id=result["document_id"], action="legal_document.generate",
        new_value={k: result[k] for k in
                   ("kind", "template_version", "sha256", "recipient")},
        tenant_id=project.tenant_id, project_id=project.project_id,
    )
    return result


@router.get("/legal/documents", tags=["legal"])
def legal_documents(
    project_id: str = Query(..., min_length=1, max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "lawyer")),
):
    """Журнал сгенерированных юридических документов проекта."""
    project = db.get(models.Project, project_id)
    if project is None:
        raise HTTPException(404, f"проект {project_id!r} не найден")
    ensure_project_tenant(db, project, principal)
    return {"documents": legal.list_documents(db, project, limit)}


@router.post("/legal/enable", tags=["legal"])
def legal_enable(payload: ActorIn, db: Session = Depends(get_db), _: Principal = Depends(require_roles("lawyer"))):
    """Включение legal.enabled: true — только при снятых G-01…G-09 (M7.3).

    Незакрытые гейты → 422 legal_gates_not_cleared с перечнем.
    """
    before = legal.load_state(pathlib.Path(settings.legal_file))
    try:
        result = legal.enable(pathlib.Path(settings.legal_file))
    except legal.LegalError as err:
        audit.incident(
            db,
            code="legal_enable_blocked",
            entity="legal",
            entity_id="module",
            meta={"unclosed": legal.unclosed_gates(before), "actor": payload.actor},
        )
        raise HTTPException(domain_error_status(err.code), {"code": err.code, "detail": err.message})
    if result["status"] == "enabled":
        audit.record(
            db,
            actor=payload.actor,
            entity="legal",
            entity_id="module",
            action="legal.enable",
            old_value={"enabled": False},
            new_value={"enabled": True, "enabled_at": result["enabled_at"]},
        )
    return result


@router.post("/snapshots/{month}", tags=["legal"])
def snapshot_month(month: str, payload: ActorIn, project: models.Project = Depends(get_project), db: Session = Depends(get_db), _: Principal = Depends(require_roles("director"))):
    """Месячный снапшот долей (M7.1): вклад ₽ и доли участников, sha256 + git-якорь.

    Иммутабелен: повтор с тем же содержимым — duplicate, с другим —
    snapshot_conflict (422).
    """
    try:
        result = legal.build_month_snapshot(db, project, month, actor=payload.actor)
    except legal.LegalError as err:
        raise HTTPException(domain_error_status(err.code), {"code": err.code, "detail": err.message})
    audit.record(
        db,
        actor=payload.actor,
        entity="snapshots",
        entity_id=result["snapshot_id"],
        action=f"snapshot.{result['status']}",
        new_value={"month": month, "sha256": result["sha256"], "git_ref": result.get("git_ref")},
        tenant_id=project.tenant_id,
        project_id=project.project_id,
    )
    return result


@router.get("/snapshots", tags=["legal"])
def snapshots_list(
    project_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "lawyer")),
):
    """Список месячных снапшотов (директор/юрист) в рамках tenant/project."""
    project = scoped_project(db, project_id, principal)
    rows = [
        s
        for s in db.scalars(
            select(models.Snapshot).order_by(models.Snapshot.month.desc()).limit(limit)
        ).all()
        if snapshot_in_scope(s, principal, project)
    ]
    return {
        "count": len(rows),
        "snapshots": [
            {
                "snapshot_id": s.snapshot_id,
                "month": s.month,
                "sha256": s.sha256,
                "git_ref": s.git_ref,
                "created_at": s.created_at,
            }
            for s in rows
        ],
    }


@router.get("/snapshots/{snapshot_id}", tags=["legal"])
def snapshot_detail(
    snapshot_id: str,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_roles("director", "lawyer")),
):
    """Снапшот с payload и подписываемым листом (render)."""
    s = db.get(models.Snapshot, snapshot_id)
    if s is None or not snapshot_in_scope(s, principal):
        raise HTTPException(404, f"снапшот {snapshot_id!r} не найден")
    return {
        "snapshot_id": s.snapshot_id,
        "month": s.month,
        "sha256": s.sha256,
        "git_ref": s.git_ref,
        "created_at": s.created_at,
        "payload": s.payload_json,
        "text": legal.snapshot_markdown(s.payload_json, s.sha256, s.git_ref),
    }


@router.post("/legal/export", tags=["legal"])
def legal_export(payload: ActorIn, project: models.Project = Depends(get_project), db: Session = Depends(get_db), _: Principal = Depends(require_roles("director", "lawyer"))):
    """Пакет юристу (M7.2): политика, снапшоты, гейты, вопросы, шаблоны M7.4.

    Без персональных данных; manifest.bundle_sha256 — подписываемый хеш.
    Файлы пакета раскладывает CLI: partner export-legal --to lawyer/.
    """
    bundle = legal.build_export_bundle(db, project, legal_file=pathlib.Path(settings.legal_file))
    audit.record(
        db,
        actor=payload.actor,
        entity="legal",
        entity_id="export",
        action="legal.export",
        new_value={"bundle_sha256": bundle["manifest"]["bundle_sha256"],
                   "snapshots": len(bundle["snapshots"])},
        tenant_id=project.tenant_id,
        project_id=project.project_id,
    )
    return bundle
