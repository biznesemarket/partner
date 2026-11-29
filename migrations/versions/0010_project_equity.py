"""ADR-0027: проектные ставки/оценки, доля дня, Vmax, pending/cap_unmet.

Revision ID: 0010_project_equity
Revises: 0009_heartbeat_received_at
Create Date: 2026-11-28

Старые данные не мигрируются: в эксплуатации нет прежних начислений
и устройств (ADR-0027 §1). Миграция приводит схему к новой модели:

- project_rates, participant_rates, project_valuations;
- equity_adjustments (cap_unmet, append-only);
- day_records: rate_cents, valuation_rub, share, vmax_rub,
  pending_share, cap_unmet;
- adjustments: delta_share;
- devices: secret → public_key (Ed25519).

Шаги идемпотентны: на чистой БД 0001 создает колонки из ORM, а здесь
проверяется их наличие.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_project_equity"
down_revision = "0009_heartbeat_received_at"
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    try:
        return set(sa.inspect(bind).get_table_names())
    except sa.exc.NoInspectionAvailable:
        return set()


def _columns(bind, table: str) -> set[str]:
    try:
        return {c["name"] for c in sa.inspect(bind).get_columns(table)}
    except sa.exc.NoInspectionAvailable:
        return set()


def _add_column(bind, table: str, column: sa.Column) -> None:
    if column.name not in _columns(bind, table):
        op.add_column(table, column)


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)

    if "project_rates" not in tables:
        op.create_table(
            "project_rates",
            sa.Column("project_id", sa.String(length=64), primary_key=True),
            sa.Column("effective_from", sa.String(length=10), primary_key=True),
            sa.Column("value_cents", sa.Integer(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("approved_by", sa.String(length=128), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.CheckConstraint("value_cents > 0", name="ck_project_rates_value"),
            sa.ForeignKeyConstraint(["project_id"], ["projects.project_id"]),
        )

    if "participant_rates" not in tables:
        op.create_table(
            "participant_rates",
            sa.Column("project_id", sa.String(length=64), primary_key=True),
            sa.Column("participant_id", sa.String(length=64), primary_key=True),
            sa.Column("effective_from", sa.String(length=10), primary_key=True),
            sa.Column("value_cents", sa.Integer(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("approved_by", sa.String(length=128), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.CheckConstraint("value_cents > 0", name="ck_participant_rates_value"),
            sa.ForeignKeyConstraint(["project_id"], ["projects.project_id"]),
            sa.ForeignKeyConstraint(
                ["participant_id"], ["participants.participant_id"]
            ),
        )
        op.create_index(
            "ix_participant_rates_project_participant",
            "participant_rates",
            ["project_id", "participant_id"],
            unique=False,
        )

    if "project_valuations" not in tables:
        op.create_table(
            "project_valuations",
            sa.Column("project_id", sa.String(length=64), primary_key=True),
            sa.Column("effective_from", sa.String(length=10), primary_key=True),
            sa.Column("value_rub", sa.Integer(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("approved_by", sa.String(length=128), nullable=False),
            sa.Column("adr_ref", sa.String(length=64), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.CheckConstraint("value_rub > 0", name="ck_project_valuations_value"),
            sa.ForeignKeyConstraint(["project_id"], ["projects.project_id"]),
        )

    if "equity_adjustments" not in tables:
        op.create_table(
            "equity_adjustments",
            sa.Column("adjustment_id", sa.String(length=96), primary_key=True),
            sa.Column("project_id", sa.String(length=64), nullable=False),
            sa.Column("participant_id", sa.String(length=64), nullable=False),
            sa.Column("date", sa.String(length=10), nullable=False),
            sa.Column("valuation_rub", sa.Integer(), nullable=False),
            sa.Column("requested_share", sa.String(length=64), nullable=False),
            sa.Column("allocated_share", sa.String(length=64), nullable=False),
            sa.Column("unmet_share", sa.String(length=64), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(["project_id"], ["projects.project_id"]),
            sa.ForeignKeyConstraint(
                ["participant_id"], ["participants.participant_id"]
            ),
        )
        op.create_index(
            "ix_equity_adjustments_project_date",
            "equity_adjustments",
            ["project_id", "date"],
            unique=False,
        )

    _add_column(
        bind,
        "day_records",
        sa.Column("rate_cents", sa.Integer(), nullable=False, server_default="0"),
    )
    _add_column(
        bind,
        "day_records",
        sa.Column("valuation_rub", sa.Integer(), nullable=False, server_default="0"),
    )
    _add_column(
        bind,
        "day_records",
        sa.Column("share", sa.String(length=64), nullable=False, server_default="0"),
    )
    _add_column(
        bind,
        "day_records",
        sa.Column("vmax_rub", sa.Integer(), nullable=False, server_default="0"),
    )
    _add_column(
        bind,
        "day_records",
        sa.Column(
            "pending_share", sa.String(length=64), nullable=False, server_default="0"
        ),
    )
    _add_column(
        bind,
        "day_records",
        sa.Column("cap_unmet", sa.String(length=64), nullable=False, server_default="0"),
    )
    _add_column(
        bind,
        "adjustments",
        sa.Column("delta_share", sa.String(length=64), nullable=False, server_default="0"),
    )

    if "public_key" not in _columns(bind, "devices"):
        op.add_column(
            "devices",
            sa.Column(
                "public_key", sa.String(length=128), nullable=False, server_default=""
            ),
        )
    if "secret" in _columns(bind, "devices"):
        with op.batch_alter_table("devices") as batch:
            batch.drop_column("secret")


def downgrade() -> None:
    bind = op.get_bind()
    if "public_key" in _columns(bind, "devices"):
        with op.batch_alter_table("devices") as batch:
            batch.drop_column("public_key")
    if "secret" not in _columns(bind, "devices"):
        op.add_column(
            "devices",
            sa.Column("secret", sa.String(length=64), nullable=False, server_default=""),
        )
    with op.batch_alter_table("day_records") as batch:
        for name in (
            "rate_cents",
            "valuation_rub",
            "share",
            "vmax_rub",
            "pending_share",
            "cap_unmet",
        ):
            if name in _columns(bind, "day_records"):
                batch.drop_column(name)
    with op.batch_alter_table("adjustments") as batch:
        if "delta_share" in _columns(bind, "adjustments"):
            batch.drop_column("delta_share")
    tables = _tables(bind)
    if "equity_adjustments" in tables:
        op.drop_table("equity_adjustments")
    if "project_valuations" in tables:
        op.drop_table("project_valuations")
    if "participant_rates" in tables:
        op.drop_table("participant_rates")
    if "project_rates" in tables:
        op.drop_table("project_rates")
