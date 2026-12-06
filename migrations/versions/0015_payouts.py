"""Выплаты (Фаза 5): таблица payouts и индексы.

Revision ID: 0015_payouts
Revises: 0014_contracts
Create Date: 2026-12-06

- payouts — выплата участнику за месяц (YYYY-MM): сумма, статусная
  машина accounting, отметки утверждения/выплаты/отмены.

Шаги идемпотентны: на чистой БД 0001 создает таблицы из ORM, поэтому
миграция проверяет наличие таблицы/индексов перед изменением.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015_payouts"
down_revision = "0014_contracts"
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    try:
        return set(sa.inspect(bind).get_table_names())
    except sa.exc.NoInspectionAvailable:
        return set()


def _indexes(bind, table: str) -> set[str]:
    try:
        inspector = sa.inspect(bind)
        if table not in inspector.get_table_names():
            return set()
        return {i["name"] for i in inspector.get_indexes(table)}
    except sa.exc.NoInspectionAvailable:
        return set()


def upgrade() -> None:
    bind = op.get_bind()

    if "payouts" not in _tables(bind):
        op.create_table(
            "payouts",
            sa.Column("payout_id", sa.String(length=64), primary_key=True),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("project_id", sa.String(length=64), nullable=False),
            sa.Column("participant_id", sa.String(length=64), nullable=False),
            sa.Column("month", sa.String(length=7), nullable=False),
            sa.Column("amount_cents", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("note", sa.Text(), nullable=False),
            sa.Column("created_by", sa.String(length=128), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("approved_by", sa.String(length=128), nullable=True),
            sa.Column("approved_at", sa.String(length=32), nullable=True),
            sa.Column("paid_by", sa.String(length=128), nullable=True),
            sa.Column("paid_at", sa.String(length=32), nullable=True),
            sa.Column("cancelled_by", sa.String(length=128), nullable=True),
            sa.Column("cancelled_at", sa.String(length=32), nullable=True),
            sa.Column("cancel_reason", sa.Text(), nullable=True),
            sa.CheckConstraint("amount_cents > 0", name="ck_payouts_amount"),
            sa.CheckConstraint(
                "status IN ('planned','approved','paid','cancelled')",
                name="ck_payouts_status",
            ),
            sa.ForeignKeyConstraint(["project_id"], ["projects.project_id"]),
            sa.ForeignKeyConstraint(
                ["participant_id"], ["participants.participant_id"]
            ),
        )

    payout_indexes = {
        "ix_payouts_tenant_status": ["tenant_id", "status"],
        "ix_payouts_project_month": ["project_id", "month"],
        "ix_payouts_participant_month": ["participant_id", "month"],
    }
    existing = _indexes(bind, "payouts")
    for name, columns in payout_indexes.items():
        if name not in existing:
            op.create_index(name, "payouts", columns, unique=False)


def downgrade() -> None:
    bind = op.get_bind()

    if "payouts" in _tables(bind):
        for name in (
            "ix_payouts_tenant_status",
            "ix_payouts_project_month",
            "ix_payouts_participant_month",
        ):
            if name in _indexes(bind, "payouts"):
                op.drop_index(name, table_name="payouts")
        op.drop_table("payouts")
