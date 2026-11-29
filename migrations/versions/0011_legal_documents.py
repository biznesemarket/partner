"""Legal PDF: вложения уведомлений и журнал юридических документов.

Revision ID: 0011_legal_documents
Revises: 0010_project_equity
Create Date: 2026-11-29

- notifications.attachment_path / attachment_name — PDF-вложение письма;
- legal_documents — сгенерированные документы (sha256, версия шаблона,
  получатель, связь с уведомлением). Генерация разрешена только после
  approved_by_lawyer/pdf_enabled (legal-module.md §8).
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_legal_documents"
down_revision = "0010_project_equity"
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


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)
    if "attachment_path" not in _columns(bind, "notifications"):
        op.add_column(
            "notifications",
            sa.Column("attachment_path", sa.String(length=512), nullable=True),
        )
    if "attachment_name" not in _columns(bind, "notifications"):
        op.add_column(
            "notifications",
            sa.Column("attachment_name", sa.String(length=128), nullable=True),
        )
    if "legal_documents" not in tables:
        op.create_table(
            "legal_documents",
            sa.Column("document_id", sa.String(length=64), primary_key=True),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("project_id", sa.String(length=64), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("template_version", sa.String(length=32), nullable=False),
            sa.Column("recipient", sa.String(length=128), nullable=False),
            sa.Column("data_json", sa.JSON(), nullable=False),
            sa.Column("pdf_path", sa.String(length=512), nullable=False),
            sa.Column("sha256", sa.String(length=64), nullable=False),
            sa.Column("notification_id", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.ForeignKeyConstraint(["project_id"], ["projects.project_id"]),
        )
        op.create_index(
            "ix_legal_documents_project_created",
            "legal_documents",
            ["project_id", "created_at"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "legal_documents" in _tables(bind):
        op.drop_table("legal_documents")
    for name in ("attachment_name", "attachment_path"):
        if name in _columns(bind, "notifications"):
            with op.batch_alter_table("notifications") as batch:
                batch.drop_column(name)
