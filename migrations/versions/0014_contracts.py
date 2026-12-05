"""Договоры (Фаза 4): contracts, contract_events, legal_documents.contract_id.

Revision ID: 0014_contracts
Revises: 0013_projects_team
Create Date: 2026-12-05

- contracts — договор с участником: вид, статус, шаблон, документ,
  отметки жизненного цикла, подписанный файл и его sha256;
- contract_events — append-only журнал событий договора;
- legal_documents.contract_id — логическая связь без FK (nullable).

Шаги идемпотентны: на чистой БД 0001 создает таблицы из ORM, поэтому
миграция проверяет наличие таблиц/колонок/индексов перед изменением.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_contracts"
down_revision = "0013_projects_team"
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    try:
        return set(sa.inspect(bind).get_table_names())
    except sa.exc.NoInspectionAvailable:
        return set()


def _columns(bind, table: str) -> set[str]:
    try:
        inspector = sa.inspect(bind)
        if table not in inspector.get_table_names():
            return set()
        return {c["name"] for c in inspector.get_columns(table)}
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
    tables = _tables(bind)

    if "contracts" not in tables:
        contract_args = [
            sa.Column("contract_id", sa.String(length=64), primary_key=True),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("project_id", sa.String(length=64), nullable=False),
            sa.Column("participant_id", sa.String(length=64), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("template_version", sa.String(length=32), nullable=False),
            sa.Column("document_id", sa.String(length=64), nullable=True),
            sa.Column("recipient", sa.String(length=255), nullable=True),
            sa.Column("sent_at", sa.String(length=32), nullable=True),
            sa.Column("viewed_at", sa.String(length=32), nullable=True),
            sa.Column("signed_at", sa.String(length=32), nullable=True),
            sa.Column("declined_at", sa.String(length=32), nullable=True),
            sa.Column("expires_at", sa.String(length=32), nullable=True),
            sa.Column("reminder_at", sa.String(length=32), nullable=True),
            sa.Column("signed_file", sa.String(length=512), nullable=True),
            sa.Column("signed_sha256", sa.String(length=64), nullable=True),
            sa.Column("decline_reason", sa.String(length=2000), nullable=True),
            sa.Column("created_by", sa.String(length=128), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("updated_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(["project_id"], ["projects.project_id"]),
            sa.ForeignKeyConstraint(
                ["participant_id"], ["participants.participant_id"]
            ),
        ]
        # На искусственной legacy-БД (0012→head) legal_documents может
        # отсутствовать; PostgreSQL отверг бы FK на несуществующую таблицу.
        if "legal_documents" in tables:
            contract_args.append(
                sa.ForeignKeyConstraint(
                    ["document_id"], ["legal_documents.document_id"]
                )
            )
        contract_args.extend(
            [
                sa.CheckConstraint(
                    "status IN "
                    "('draft','sent','viewed','signed','declined','expired')",
                    name="ck_contracts_status",
                ),
                sa.CheckConstraint(
                    "kind IN ('contract','amendment')",
                    name="ck_contracts_kind",
                ),
            ]
        )
        op.create_table("contracts", *contract_args)

    contract_indexes = {
        "ix_contracts_tenant_status": ["tenant_id", "status"],
        "ix_contracts_project_status": ["project_id", "status"],
        "ix_contracts_participant_status": ["participant_id", "status"],
    }
    existing = _indexes(bind, "contracts")
    for name, columns in contract_indexes.items():
        if name not in existing:
            op.create_index(name, "contracts", columns, unique=False)

    if "contract_events" not in _tables(bind):
        op.create_table(
            "contract_events",
            sa.Column("event_id", sa.String(length=64), primary_key=True),
            sa.Column("contract_id", sa.String(length=64), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("project_id", sa.String(length=64), nullable=False),
            sa.Column("type", sa.String(length=32), nullable=False),
            sa.Column("actor", sa.String(length=128), nullable=False),
            sa.Column("payload_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(
                ["contract_id"], ["contracts.contract_id"]
            ),
        )

    event_indexes = {
        "ix_contract_events_contract_created": ["contract_id", "created_at"],
        "ix_contract_events_tenant_project": ["tenant_id", "project_id"],
    }
    existing = _indexes(bind, "contract_events")
    for name, columns in event_indexes.items():
        if name not in existing:
            op.create_index(name, "contract_events", columns, unique=False)

    # На исторических БД (0012→head напрямую) legal_documents могла не
    # появиться, если 0011 была пропущена штампом версии; тогда не трогаем.
    if "legal_documents" in _tables(bind):
        if "contract_id" not in _columns(bind, "legal_documents"):
            op.add_column(
                "legal_documents",
                sa.Column("contract_id", sa.String(length=64), nullable=True),
            )
        if "ix_legal_documents_contract" not in _indexes(
            bind, "legal_documents"
        ):
            op.create_index(
                "ix_legal_documents_contract",
                "legal_documents",
                ["contract_id"],
                unique=False,
            )


def downgrade() -> None:
    bind = op.get_bind()

    if "ix_legal_documents_contract" in _indexes(bind, "legal_documents"):
        op.drop_index(
            "ix_legal_documents_contract", table_name="legal_documents"
        )
    if "contract_id" in _columns(bind, "legal_documents"):
        with op.batch_alter_table("legal_documents") as batch:
            batch.drop_column("contract_id")

    if "contract_events" in _tables(bind):
        for name in (
            "ix_contract_events_contract_created",
            "ix_contract_events_tenant_project",
        ):
            if name in _indexes(bind, "contract_events"):
                op.drop_index(name, table_name="contract_events")
        op.drop_table("contract_events")

    if "contracts" in _tables(bind):
        for name in (
            "ix_contracts_tenant_status",
            "ix_contracts_project_status",
            "ix_contracts_participant_status",
        ):
            if name in _indexes(bind, "contracts"):
                op.drop_index(name, table_name="contracts")
        op.drop_table("contracts")
