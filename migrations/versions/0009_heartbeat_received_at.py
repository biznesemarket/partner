"""heartbeats.received_at_utc: канонический UTC + индекс для /v1/metrics.

Revision ID: 0009_heartbeat_received_at
Revises: 0008_hot_path_indexes
Create Date: 2026-11-24

До этой миграции ops.collect() читал все received_at в Python и сравнивал
datetime: ISO со смещением пояса источника нельзя сравнивать строкой, но
сканирование всей истории heartbeats на каждый скрейп Prometheus — O(N).

Новая колонка хранит received_at в UTC (offset всегда +00:00) и
индексируется. Существующие строки бэкфиллятся пакетами по event_id;
нечитаемые значения остаются NULL — ops.collect() разбирает их legacy-веткой.
На чистой БД 0001 создает колонку/индекс из ORM, поэтому шаги идемпотентны.
"""
from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa
from alembic import op

revision = "0009_heartbeat_received_at"
down_revision = "0008_hot_path_indexes"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_heartbeats_received_at_utc"
BATCH = 500


def _columns(bind, table: str) -> set[str]:
    try:
        return {c["name"] for c in sa.inspect(bind).get_columns(table)}
    except sa.exc.NoInspectionAvailable:
        return set()


def _indexes(bind, table: str) -> set[str]:
    try:
        return {i["name"] for i in sa.inspect(bind).get_indexes(table)}
    except sa.exc.NoInspectionAvailable:
        return set()


def _normalize(raw) -> str | None:
    if raw is None:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def upgrade() -> None:
    bind = op.get_bind()
    if "received_at_utc" not in _columns(bind, "heartbeats"):
        op.add_column(
            "heartbeats", sa.Column("received_at_utc", sa.String(length=32), nullable=True)
        )

    # Keyset-пагинация: не держим всю историю в памяти и не зацикливаемся
    # на нечитаемых значениях (last сдвигается всегда).
    last = ""
    while True:
        rows = bind.execute(
            sa.text(
                "SELECT event_id, received_at FROM heartbeats "
                "WHERE received_at_utc IS NULL AND received_at IS NOT NULL "
                "AND event_id > :last ORDER BY event_id LIMIT :limit"
            ),
            {"last": last, "limit": BATCH},
        ).fetchall()
        if not rows:
            break
        updates: list[dict[str, str]] = []
        for event_id, raw in rows:
            last = event_id
            normalized = _normalize(raw)
            if normalized is not None:
                updates.append({"e": event_id, "v": normalized})
        if updates:
            bind.execute(
                sa.text(
                    "UPDATE heartbeats SET received_at_utc = :v WHERE event_id = :e"
                ),
                updates,
            )

    if INDEX_NAME not in _indexes(bind, "heartbeats"):
        op.create_index(INDEX_NAME, "heartbeats", ["received_at_utc"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    if INDEX_NAME in _indexes(bind, "heartbeats"):
        op.drop_index(INDEX_NAME, table_name="heartbeats")
    if "received_at_utc" in _columns(bind, "heartbeats"):
        with op.batch_alter_table("heartbeats") as batch:
            batch.drop_column("received_at_utc")
