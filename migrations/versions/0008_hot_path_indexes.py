"""Индексы горячих путей чтения: дни, интервалы, споры, аудит, доставка.

Revision ID: 0008_hot_path_indexes
Revises: 0007_tenant_rbac
Create Date: 2026-11-22

Схема 0001_initial создается из текущих моделей, поэтому на чистой установке
индексы уже есть. Миграция нужна существующим базам: без нее day_intervals
и месячные сводки сканируют всю таблицу intervals по мере роста журнала.
Все операции идемпотентны по inspector.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_hot_path_indexes"
down_revision = "0007_tenant_rbac"
branch_labels = None
depends_on = None

INDEXES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("sessions", "ix_sessions_participant_project", ("participant_id", "project_id")),
    (
        "intervals",
        "ix_intervals_session_window",
        ("session_id", "end_utc", "start_utc"),
    ),
    (
        "day_records",
        "ix_day_records_participant_project_date",
        ("project_id", "participant_id", "date"),
    ),
    ("disputes", "ix_disputes_project_status", ("project_id", "status")),
    ("disputes", "ix_disputes_day", ("day_id",)),
    ("audit_logs", "ix_audit_logs_ts", ("ts",)),
    (
        "notifications",
        "ix_notifications_status_created",
        ("status", "created_at"),
    ),
    (
        "connector_events",
        "ix_connector_events_project_received",
        ("project_id", "received_at"),
    ),
)


def _existing(bind) -> set[str]:
    names: set[str] = set()
    for table, _name, _columns in INDEXES:
        try:
            names.update(
                index["name"] for index in sa.inspect(bind).get_indexes(table)
            )
        except sa.exc.NoInspectionAvailable:
            continue
    return names


def upgrade() -> None:
    bind = op.get_bind()
    existing = _existing(bind)
    for table, name, columns in INDEXES:
        if name not in existing:
            op.create_index(name, table, list(columns), unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    existing = _existing(bind)
    for table, name, _columns in reversed(INDEXES):
        if name in existing:
            op.drop_index(name, table_name=table)
