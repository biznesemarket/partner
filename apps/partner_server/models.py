"""Модели данных M4–M6 (data-model.md, ERD PostgreSQL; миграции 0001+0002).

Соответствие schema.sql прототипа сохранено; добавлены поля, потребные
серверу: policies.params_json (переменные мастера), sessions (task_ref,
agent_attached), споры (disputes) и очередь уведомлений (notifications) — M6.
Все PK — текстовые идентификаторы; день — participant|date.
"""
from __future__ import annotations

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, validates

from .db import Base

# Роли членства в компании (Фаза 1). superadmin — флаг users.is_superadmin,
# а не членство: он не привязан к одной организации.
MEMBERSHIP_ROLES = (
    "company_admin",
    "director",
    "developer",
    "lawyer",
    "accountant",
)
MEMBERSHIP_ROLE_LABELS = {
    "company_admin": "Администратор компании",
    "director": "Директор",
    "developer": "Разработчик",
    "lawyer": "Юрист",
    "accountant": "Бухгалтер",
    "superadmin": "Суперадминистратор",
}
_MEMBERSHIP_ROLE_SQL = "role IN ('company_admin','director','developer','lawyer','accountant')"

# Роли участника в команде проекта (Фаза 2). Отличаются от ролей членства:
# команда проекта не дает доступа к кабинету, только к проекту.
PROJECT_ROLES = ("director", "developer", "lawyer", "accountant")
PROJECT_ROLE_LABELS = {
    "director": "Директор",
    "developer": "Разработчик",
    "lawyer": "Юрист",
    "accountant": "Бухгалтер",
}


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active','suspended','archived')",
            name="ck_tenants_status",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="active")
    # Текущий тариф (nullable); синхронизируется с активной подпиской.
    plan_id: Mapped[str | None] = mapped_column(
        ForeignKey("plans.plan_id", name="fk_tenants_plan"), nullable=True
    )


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        Index("uq_projects_tenant_name_key", "tenant_id", "name_key", unique=True),
        Index("ix_projects_tenant_archived", "tenant_id", "archived_at"),
    )

    project_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255))
    forge: Mapped[str] = mapped_column(String(32), default="github")
    repo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Moscow")
    default_branch: Mapped[str] = mapped_column(String(128), default="main")
    description: Mapped[str] = mapped_column(String(2000), default="")
    currency: Mapped[str] = mapped_column(String(3), default="RUB")
    # Нормализованное имя для поиска дублей в tenant; NULL у legacy-проектов.
    name_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    archived_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Participant(Base):
    __tablename__ = "participants"
    __table_args__ = (
        Index("uq_participant_tenant_user", "tenant_id", "user_id", unique=True),
    )

    participant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False
    )
    # Связь с кабинетом: один user — один participant в компании (Фаза 2).
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.user_id"), nullable=True
    )
    display_name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint(
            "status IN ('active','paused','good_leaver','bad_leaver')",
            name="ck_participants_status",
        ),
        default="active",
    )


class ProjectMember(Base):
    """Роль участника в команде проекта (Фаза 2).

    Уникальность пары project_id/participant_id: один участник — одна роль
    в проекте. removed_at помечает историю, не удаляя запись.
    """

    __tablename__ = "project_members"
    __table_args__ = (
        UniqueConstraint("project_id", "participant_id", name="uq_project_member"),
        Index("ix_project_members_participant", "participant_id", "project_id"),
        CheckConstraint(
            "role IN ('director','developer','lawyer','accountant')",
            name="ck_project_member_role",
        ),
    )

    member_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    removed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Identity(Base):
    __tablename__ = "identities"
    __table_args__ = (UniqueConstraint("forge", "forge_login", name="uq_identity"),)

    identity_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), nullable=False
    )
    forge: Mapped[str] = mapped_column(String(32))
    forge_login: Mapped[str] = mapped_column(String(128))


class Policy(Base):
    __tablename__ = "policies"

    policy_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[str] = mapped_column(String(32))
    # Переменные политики (policy.schema.json) как JSON; на PostgreSQL — jsonb-совместимо
    params_json: Mapped[dict] = mapped_column(JSON, default=dict)


class RateVersion(Base):
    """Версия ставки: заднее число запрещено (versioning.md V-02/V-04, проверка в коде)."""

    __tablename__ = "rate_versions"

    policy_id: Mapped[str] = mapped_column(
        ForeignKey("policies.policy_id"), primary_key=True
    )
    effective_from: Mapped[str] = mapped_column(String(10), primary_key=True)
    value_cents: Mapped[int] = mapped_column(
        Integer, CheckConstraint("value_cents > 0"), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text)
    approved_by: Mapped[str] = mapped_column(String(128))


class ValuationVersion(Base):
    """Устаревшая версия оценки политики; новая модель — ProjectValuation."""

    __tablename__ = "valuation_versions"

    policy_id: Mapped[str] = mapped_column(
        ForeignKey("policies.policy_id"), primary_key=True
    )
    effective_from: Mapped[str] = mapped_column(String(10), primary_key=True)
    value_rub: Mapped[int] = mapped_column(
        Integer, CheckConstraint("value_rub > 0"), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text)
    approved_by: Mapped[str] = mapped_column(String(128))
    adr_ref: Mapped[str] = mapped_column(String(64))


class ProjectRate(Base):
    """Ставка проекта по умолчанию с датой; заднее число запрещено (V-04)."""

    __tablename__ = "project_rates"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), primary_key=True
    )
    effective_from: Mapped[str] = mapped_column(String(10), primary_key=True)
    value_cents: Mapped[int] = mapped_column(
        Integer, CheckConstraint("value_cents > 0"), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text)
    approved_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class ParticipantRate(Base):
    """Индивидуальная ставка участника в проекте; приоритетнее ставки проекта."""

    __tablename__ = "participant_rates"
    __table_args__ = (
        Index("ix_participant_rates_project_participant", "project_id", "participant_id"),
    )

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), primary_key=True
    )
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), primary_key=True
    )
    effective_from: Mapped[str] = mapped_column(String(10), primary_key=True)
    value_cents: Mapped[int] = mapped_column(
        Integer, CheckConstraint("value_cents > 0"), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text)
    approved_by: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class ProjectValuation(Base):
    """Версия оценки проекта (ADR-0027): проектный уровень, с датой."""

    __tablename__ = "project_valuations"

    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), primary_key=True
    )
    effective_from: Mapped[str] = mapped_column(String(10), primary_key=True)
    value_rub: Mapped[int] = mapped_column(
        Integer, CheckConstraint("value_rub > 0"), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text)
    approved_by: Mapped[str] = mapped_column(String(128))
    adr_ref: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index("ix_sessions_participant_project", "participant_id", "project_id"),
    )

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), nullable=False
    )
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    # NULL => no_task_link: интервалы учитываются, но не оплачиваются (time-accounting.md)
    task_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    agent_attached: Mapped[bool] = mapped_column(Boolean, default=True)
    started_at_utc: Mapped[str] = mapped_column(String(32))


class Heartbeat(Base):
    """event_id — ключ идемпотентности (защита от replay на уровне приема)."""

    __tablename__ = "heartbeats"
    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_session_seq"),
        # Метрики/антифрод не должны сканировать всю историю received_at:
        # канонический UTC хранится отдельно и индексируется (миграция 0009).
        Index("ix_heartbeats_received_at_utc", "received_at_utc"),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("sessions.session_id"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    received_at: Mapped[str] = mapped_column(String(32))
    # Канонический UTC для сравнений; legacy-строки без него разбираются
    # в Python (ops._parse_iso).
    received_at_utc: Mapped[str | None] = mapped_column(String(32), nullable=True)
    signals: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class Interval(Base):
    """Интервал активности, вытянутый из heartbeat/отчета агента. Append-only."""

    __tablename__ = "intervals"
    __table_args__ = (
        CheckConstraint(
            "cls IN ('active_human','supervised_agent','autonomous_agent','idle')",
            name="ck_interval_cls",
        ),
        Index("ix_intervals_session_window", "session_id", "end_utc", "start_utc"),
    )

    interval_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("sessions.session_id"), nullable=False
    )
    cls: Mapped[str] = mapped_column(String(24), nullable=False)
    start_utc: Mapped[str] = mapped_column(String(32), nullable=False)
    end_utc: Mapped[str] = mapped_column(String(32), nullable=False)


class DayRecord(Base):
    """Закрытый день. Append-only: правки — только adjustments."""

    __tablename__ = "day_records"
    __table_args__ = (
        Index("ix_day_records_project_date", "project_id", "date"),
        Index(
            "ix_day_records_participant_project_date",
            "project_id",
            "participant_id",
            "date",
        ),
    )

    day_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), nullable=False
    )
    # v1.2 tenant/RBAC: день принадлежит проекту; фильтры статусов/дайджестов
    # не должны смешивать проекты одного tenant (issue #4).
    project_id: Mapped[str] = mapped_column(String(64), nullable=False)
    date: Mapped[str] = mapped_column(String(10), nullable=False)  # в поясе проекта
    tz: Mapped[str] = mapped_column(String(64), nullable=False)
    paid_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    cash_cents: Mapped[int] = mapped_column(Integer, default=0)
    equity_cents: Mapped[int] = mapped_column(Integer, default=0)
    # ADR-0027: ставка дня и оценка на дату закрытия.
    rate_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    valuation_rub: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Зафиксированная доля дня (доля единицы) и её представление в б.п.
    share: Mapped[str] = mapped_column(String(64), default="0", nullable=False)
    share_bp: Mapped[str] = mapped_column(String(32), nullable=False)  # Decimal → TEXT
    vmax_rub: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Доля, не поместившаяся в лимит 100% (ожидает решения директора).
    pending_share: Mapped[str] = mapped_column(String(64), default="0", nullable=False)
    # Нехватка из-за рублёвого порога (заполняется корректировками).
    cap_unmet: Mapped[str] = mapped_column(String(64), default="0", nullable=False)
    rate_version: Mapped[int] = mapped_column(Integer, nullable=False)
    valuation_version: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_input: Mapped[str] = mapped_column(String(64), nullable=False)
    closed: Mapped[int] = mapped_column(Integer, default=1)
    # M8.4: момент фактического закрытия (ISO UTC). Задержка закрытия дня —
    # closed_at минус 00:00 следующего дня в поясе tz (метрика /v1/metrics).
    closed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Adjustment(Base):
    """Корректировка закрытого дня (окно оспаривания 3 дня, dispute-flow M6)."""

    __tablename__ = "adjustments"

    adjustment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day_id: Mapped[str] = mapped_column(
        ForeignKey("day_records.day_id"), nullable=False
    )
    delta_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    # Компенсация доли при пересчете закрытого дня (append-only).
    delta_share: Mapped[str] = mapped_column(String(64), default="0", nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    approved_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class EquityAdjustment(Base):
    """Корректировка лимита 100%: cap_unmet по проекту/участнику (append-only).

    Создается при переоценке, когда рублёвый порог требует больше 100%.
    Уже принятые доли не меняются; запись фиксирует запрошенный,
    начисленный и неначисленный прирост.
    """

    __tablename__ = "equity_adjustments"
    __table_args__ = (
        Index("ix_equity_adjustments_project_date", "project_id", "date"),
    )

    adjustment_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), nullable=False
    )
    date: Mapped[str] = mapped_column(String(10), nullable=False)
    valuation_rub: Mapped[int] = mapped_column(Integer, nullable=False)
    requested_share: Mapped[str] = mapped_column(String(64), nullable=False)
    allocated_share: Mapped[str] = mapped_column(String(64), nullable=False)
    unmet_share: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class Flag(Base):
    """Антифрод/кап-флаги дня: cap_applied, autonomous_cap_applied, no_task_link…"""

    __tablename__ = "flags"

    day_id: Mapped[str] = mapped_column(
        ForeignKey("day_records.day_id"), primary_key=True
    )
    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)


class Snapshot(Base):
    """Месячный снапшот долей (M7): SHA-256 входных дневных записей + якорь в git.

    payload_json — сам снапшот (вклад, доли по участникам, версии политики);
    подписываемый экспорт юристу строится из payload_json + sha256. Снапшот
    иммутабелен: повтор за тот же месяц с другим содержимым — конфликт.
    """

    __tablename__ = "snapshots"

    snapshot_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    month: Mapped[str] = mapped_column(String(7), nullable=False)  # YYYY-MM
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    git_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    # Содержимое снапшота (canonical JSON, M7.1); на PostgreSQL — jsonb-совместимо
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)


class LegalDocument(Base):
    """Сгенерированный юридический документ (PDF) по утвержденному шаблону.

    Создается только при approved_by_lawyer/pdf_enabled; хранит версию
    шаблона, данные, sha256 PDF и связь с уведомлением доставки.
    """

    __tablename__ = "legal_documents"
    __table_args__ = (
        Index("ix_legal_documents_project_created", "project_id", "created_at"),
        Index("ix_legal_documents_contract", "contract_id"),
    )

    document_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    template_version: Mapped[str] = mapped_column(String(32), nullable=False)
    recipient: Mapped[str] = mapped_column(String(128), nullable=False)
    data_json: Mapped[dict] = mapped_column(JSON, default=dict)
    pdf_path: Mapped[str] = mapped_column(String(512), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    notification_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Логическая связь с договором (без FK): документ может предшествовать
    # записи contracts и переживать ее.
    contract_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class Contract(Base):
    """Договор с участником (Фаза 4): черновик → отправка → подпись.

    kind — contract | amendment; status — статусная машина
    partner_server.contracts. Жизненный цикл append-only фиксируется в
    ContractEvent, сами договоры не удаляются.
    """

    __tablename__ = "contracts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft','sent','viewed','signed','declined','expired')",
            name="ck_contracts_status",
        ),
        CheckConstraint(
            "kind IN ('contract','amendment')",
            name="ck_contracts_kind",
        ),
        Index("ix_contracts_tenant_status", "tenant_id", "status"),
        Index("ix_contracts_project_status", "project_id", "status"),
        Index("ix_contracts_participant_status", "participant_id", "status"),
    )

    contract_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), default="contract")
    status: Mapped[str] = mapped_column(String(16), default="draft")
    template_version: Mapped[str] = mapped_column(String(32), nullable=False)
    document_id: Mapped[str | None] = mapped_column(
        ForeignKey("legal_documents.document_id"), nullable=True
    )
    recipient: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sent_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    viewed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    signed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    declined_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    expires_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reminder_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    signed_file: Mapped[str | None] = mapped_column(String(512), nullable=True)
    signed_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decline_reason: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False)


class ContractEvent(Base):
    """Append-only журнал событий договора (Фаза 4).

    События не редактируются и не удаляются; тип — created/sent/viewed/
    signed/declined/expired/reminded и т.п.
    """

    __tablename__ = "contract_events"
    __table_args__ = (
        Index(
            "ix_contract_events_contract_created", "contract_id", "created_at"
        ),
        Index("ix_contract_events_tenant_project", "tenant_id", "project_id"),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    contract_id: Mapped[str] = mapped_column(
        ForeignKey("contracts.contract_id"), nullable=False
    )
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    project_id: Mapped[str] = mapped_column(String(64), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class Dispute(Base):
    """Спор дня (M6.4): разработчик помечает интервалы, директор решает
    в окне 3 дней (time-accounting.md §спор). Результат approved —
    adjustment со ссылкой на day_record. Один открытый спор на день.
    """

    __tablename__ = "disputes"
    __table_args__ = (
        Index("ix_disputes_project_status", "project_id", "status"),
        Index("ix_disputes_day", "day_id"),
    )

    dispute_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day_id: Mapped[str] = mapped_column(
        ForeignKey("day_records.day_id"), nullable=False
    )
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), nullable=False
    )
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint("status IN ('open','resolved','rejected','expired')"),
        default="open",
    )
    opened_by: Mapped[str] = mapped_column(String(128), nullable=False)
    opened_at: Mapped[str] = mapped_column(String(32), nullable=False)  # ISO UTC
    window_deadline: Mapped[str] = mapped_column(String(32), nullable=False)
    # Список interval_id, которые разработчик пометил как спорные
    interval_refs: Mapped[list] = mapped_column(JSON, default=list)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decided_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)


class Notification(Base):
    """Очередь доставки дайджестов/событий (M6.3).

    Каналы: agent_chat (основной), email (fallback), webhook (мессенджеры).
    status: pending → sent | failed; attempts + last_error для повтора.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_tenant_project", "tenant_id", "project_id"),
        Index("ix_notifications_status_created", "status", "created_at"),
    )

    notification_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # v1.2 tenant/RBAC: область доставки; NULL — legacy-запись (только admin).
    tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # day_digest | month_digest | dispute_opened | dispute_resolved
    recipient: Mapped[str] = mapped_column(String(128), nullable=False)
    channel: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # канал, которым фактически доставлено
    status: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint("status IN ('pending','sent','failed')"),
        default="pending",
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # отрендеренный текст дайджеста (детерминированный из чисел БД)
    # PDF-вложение юридического документа (путь на сервере, не в git)
    attachment_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    attachment_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    sent_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class AuditLog(Base):
    """Аудит (M5.4): журнал действий и инцидентов — append-only.

    Фиксируется: кто (actor), когда (ts), что (entity/action), старое/новое
    значение (JSON), контекст инцидента (meta). Сюда же пишутся
    антифрод-инциденты: replay, duplicate_seq, cross_tenant_denied,
    unsigned_heartbeat.
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_tenant_project", "tenant_id", "project_id"),
        Index("ix_audit_logs_ts", "ts"),
    )

    audit_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # v1.2 tenant/RBAC: область записи; NULL — legacy/системная запись.
    tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ts: Mapped[str] = mapped_column(String(32), nullable=False)  # ISO UTC
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    entity: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(96), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    old_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    new_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    meta: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class ConnectorEvent(Base):
    """Принятый вебхук git-платформы (connectors.md §2–§5).

    delivery_id — ключ идемпотентности (X-GitHub-Delivery и аналоги);
    payload_json хранит только метаданные события, без кода и тел PR/issues.
    """

    __tablename__ = "connector_events"
    __table_args__ = (
        Index("ix_connector_events_project_received", "project_id", "received_at"),
    )

    delivery_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    forge: Mapped[str] = mapped_column(String(32), nullable=False)
    repo: Mapped[str] = mapped_column(String(255), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str | None] = mapped_column(String(64), nullable=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    received_at: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str] = mapped_column(String(16), default="webhook")


class RepoFact(Base):
    """Факт платформы: ветка, коммит, PR, issue, приемка (connectors.md §4).

    Факты — черновые метаданные для привязки сессий и антифрод-флага
    no_output; расчет денег по ним не выполняется.
    """

    __tablename__ = "repo_facts"
    __table_args__ = (
        Index("ix_repo_facts_project_kind", "project_id", "kind"),
        Index("ix_repo_facts_project_branch", "project_id", "branch"),
        Index("ix_repo_facts_project_task", "project_id", "task_ref"),
        Index("ix_repo_facts_occurred", "project_id", "occurred_at"),
    )

    fact_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    delivery_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    task_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    actor: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class Device(Base):
    """Устройство источника heartbeats (threat-model §4, ADR-0026/0027).

    Устройство генерирует пару Ed25519: приватный ключ остается у агента,
    на сервере хранится только публичный ключ. Каждый heartbeat подписывается
    приватным ключом; сервер проверяет подпись публичным. HMAC-секрет
    устройства в БД не хранится. Отзыв — статус revoked.
    """

    __tablename__ = "devices"

    device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(128), default="")
    # Публичный ключ Ed25519 (hex или base64); приватный ключ не покидает агент.
    public_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint("status IN ('active','revoked')"),
        default="active",
    )
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)  # ISO UTC


class User(Base):
    """Пользователь кабинета: вход по почте/паролю (Фаза 1 ролевых кабинетов).

    Пароль хранится только как scrypt-хеш. superadmin — платформенный флаг:
    он не требует членства в компании. Сброс пароля — одноразовый хеш токена
    с ограниченным сроком.
    """

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name="uq_users_email"),)

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint("status IN ('active','disabled')", name="ck_users_status"),
        default="active",
    )
    locale: Mapped[str] = mapped_column(String(16), default="ru")
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Moscow")
    is_superadmin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    last_login_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reset_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reset_expires_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class UserSession(Base):
    """Cookie-сессия: в БД только sha256 токена, сам токен — в httpOnly cookie."""

    __tablename__ = "user_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_user_sessions_token"),
        Index("ix_user_sessions_user", "user_id"),
        Index("ix_user_sessions_expires", "expires_at"),
    )

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    active_tenant_id: Mapped[str | None] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=True
    )
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    expires_at: Mapped[str] = mapped_column(String(32), nullable=False)
    last_seen_at: Mapped[str] = mapped_column(String(32), nullable=False)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    revoked_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class TenantMembership(Base):
    """Роль пользователя в компании; одна компания — одно членство."""

    __tablename__ = "tenant_memberships"
    __table_args__ = (
        UniqueConstraint("user_id", "tenant_id", name="uq_membership_user_tenant"),
        Index("ix_membership_tenant_status", "tenant_id", "status"),
    )

    membership_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.user_id"), nullable=False
    )
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False
    )
    role: Mapped[str] = mapped_column(
        String(24),
        CheckConstraint(_MEMBERSHIP_ROLE_SQL, name="ck_membership_role"),
    )
    status: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint("status IN ('active','suspended')", name="ck_membership_status"),
        default="active",
    )
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    accepted_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Invitation(Base):
    """Одноразовое приглашение в компанию: в БД только хеш токена."""

    __tablename__ = "invitations"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_invitations_token"),
        Index(
            "ix_invitations_tenant_email_status", "tenant_id", "email", "status"
        ),
    )

    invitation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        String(24),
        CheckConstraint(_MEMBERSHIP_ROLE_SQL, name="ck_invitations_role"),
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint(
            "status IN ('pending','accepted','revoked','expired')",
            name="ck_invitations_status",
        ),
        default="pending",
    )
    invited_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    accepted_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Payout(Base):
    """Выплата участнику за месяц (Фаза 5).

    Append/status-запись: planned → approved | cancelled, approved →
    paid | cancelled; paid/cancelled терминальны. Статусная машина —
    partner_server.accounting; удаление не предусмотрено, история
    восстанавливается по timestamps и аудиту.
    """

    __tablename__ = "payouts"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="ck_payouts_amount"),
        CheckConstraint(
            "status IN ('planned','approved','paid','cancelled')",
            name="ck_payouts_status",
        ),
        Index("ix_payouts_tenant_status", "tenant_id", "status"),
        Index("ix_payouts_project_month", "project_id", "month"),
        Index("ix_payouts_participant_month", "participant_id", "month"),
    )

    payout_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # tenant без FK — как у прочих tenant-колонок; изоляция на API/UI.
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.project_id"), nullable=False
    )
    participant_id: Mapped[str] = mapped_column(
        ForeignKey("participants.participant_id"), nullable=False
    )
    month: Mapped[str] = mapped_column(String(7), nullable=False)  # YYYY-MM
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="planned")
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    paid_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    paid_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cancelled_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cancelled_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cancel_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    @validates("month")
    def _validate_month(self, key: str, value: str) -> str:
        text = str(value)
        parts = text.split("-")
        if (
            len(text) != 7
            or len(parts) != 2
            or len(parts[0]) != 4
            or not parts[0].isdigit()
            or len(parts[1]) != 2
            or not parts[1].isdigit()
            or not 1 <= int(parts[1]) <= 12
        ):
            raise ValueError("month must be YYYY-MM with month 01..12")
        return text


class Plan(Base):
    """Тариф платформы (Фаза 6): цены не хардкодятся и не сидятся."""

    __tablename__ = "plans"
    __table_args__ = (
        UniqueConstraint("code", name="uq_plans_code"),
        CheckConstraint("price_cents >= 0", name="ck_plans_price"),
        CheckConstraint("period IN ('month','once')", name="ck_plans_period"),
        CheckConstraint("status IN ('active','archived')", name="ck_plans_status"),
        Index("ix_plans_status_code", "status", "code"),
    )

    plan_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    max_projects: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_people: Mapped[int | None] = mapped_column(Integer, nullable=True)
    features_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)


class Subscription(Base):
    """Подписка tenant на тариф: смена тарифа закрывает прежнюю."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active','past_due','cancelled')",
            name="ck_subscriptions_status",
        ),
        CheckConstraint("seats >= 1", name="ck_subscriptions_seats"),
        CheckConstraint("amount_cents >= 0", name="ck_subscriptions_amount"),
        Index("ix_subscriptions_tenant_status", "tenant_id", "status"),
        Index("ix_subscriptions_tenant_period_end", "tenant_id", "period_end"),
    )

    subscription_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False
    )
    plan_id: Mapped[str] = mapped_column(
        ForeignKey("plans.plan_id"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), default="active")
    period_start: Mapped[str] = mapped_column(String(10), nullable=False)
    period_end: Mapped[str] = mapped_column(String(10), nullable=False)
    seats: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)


class Invoice(Base):
    """Счёт платформы: issued|paid|void; просрочка вычисляется, не хранится."""

    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("number", name="uq_invoices_number"),
        CheckConstraint("amount_cents > 0", name="ck_invoices_amount"),
        CheckConstraint(
            "status IN ('issued','paid','void')", name="ck_invoices_status"
        ),
        Index("ix_invoices_tenant_status", "tenant_id", "status"),
        Index("ix_invoices_status_due", "status", "due_at"),
    )

    invoice_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False
    )
    subscription_id: Mapped[str | None] = mapped_column(
        ForeignKey("subscriptions.subscription_id"), nullable=True
    )
    number: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="issued")
    issued_at: Mapped[str] = mapped_column(String(10), nullable=False)
    due_at: Mapped[str] = mapped_column(String(10), nullable=False)
    paid_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)


class Payment(Base):
    """Платформенный платёж tenant → вендор (не путать с payouts)."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="ck_payments_amount"),
        CheckConstraint(
            "status IN ('recorded','refunded')", name="ck_payments_status"
        ),
        Index("ix_payments_tenant_paid", "tenant_id", "paid_at"),
        Index("uq_payments_invoice", "invoice_id", unique=True),
    )

    payment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False
    )
    invoice_id: Mapped[str] = mapped_column(
        ForeignKey("invoices.invoice_id"), nullable=False
    )
    amount_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="recorded")
    paid_at: Mapped[str] = mapped_column(String(32), nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    reference: Mapped[str] = mapped_column(String(128), nullable=False)
    comment: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)


class License(Base):
    """Выданная лицензия tenant: append-only, в БД только fingerprints."""

    __tablename__ = "licenses"
    __table_args__ = (
        UniqueConstraint(
            "key_fingerprint", name="uq_licenses_key_fingerprint"
        ),
        CheckConstraint(
            "status IN ('active','revoked')", name="ck_licenses_status"
        ),
        Index("ix_licenses_tenant_issued", "tenant_id", "issued_at"),
        Index("ix_licenses_tenant_status", "tenant_id", "status"),
    )

    license_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False
    )
    edition: Mapped[str] = mapped_column(String(32), nullable=False)
    key_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    secret_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    issued_at: Mapped[str] = mapped_column(String(32), nullable=False)
    expires_at: Mapped[str] = mapped_column(String(10), nullable=False)
    grace_days: Mapped[int] = mapped_column(Integer, default=14)
    status: Mapped[str] = mapped_column(String(16), default="active")
    revoked_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
