"""Ролевые кабинеты, Фаза 1: пользователи, сессии, членства, приглашения.

Revision ID: 0012_auth_users
Revises: 0011_legal_documents
Create Date: 2026-12-01

- users — вход по почте/паролю (scrypt-хеш), флаг superadmin, reset-токен;
- user_sessions — cookie-сессии (в БД sha256 токена), CSRF и активный tenant;
- tenant_memberships — роль пользователя в компании (company_admin, director,
  developer, lawyer, accountant);
- invitations — одноразовые приглашения (в БД sha256 токена).

Пароль и токены в этих таблицах хранятся только как хеши. Сырой
reset-токен существует лишь в исходящем уведомлении и удаляется после
попытки доставки.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_auth_users"
down_revision = "0011_legal_documents"
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    try:
        return set(sa.inspect(bind).get_table_names())
    except sa.exc.NoInspectionAvailable:
        return set()


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)

    if "users" not in tables:
        op.create_table(
            "users",
            sa.Column("user_id", sa.String(length=64), primary_key=True),
            sa.Column("email", sa.String(length=255), nullable=False),
            sa.Column("password_hash", sa.String(length=255), nullable=False),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("locale", sa.String(length=16), nullable=False),
            sa.Column("timezone", sa.String(length=64), nullable=False),
            sa.Column("is_superadmin", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("last_login_at", sa.String(length=32), nullable=True),
            sa.Column("reset_token_hash", sa.String(length=64), nullable=True),
            sa.Column("reset_expires_at", sa.String(length=32), nullable=True),
            sa.UniqueConstraint("email", name="uq_users_email"),
            sa.CheckConstraint(
                "status IN ('active','disabled')", name="ck_users_status"
            ),
        )

    if "user_sessions" not in tables:
        op.create_table(
            "user_sessions",
            sa.Column("session_id", sa.String(length=64), primary_key=True),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("csrf_token", sa.String(length=64), nullable=False),
            sa.Column("active_tenant_id", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("expires_at", sa.String(length=32), nullable=False),
            sa.Column("last_seen_at", sa.String(length=32), nullable=False),
            sa.Column("ip", sa.String(length=64), nullable=True),
            sa.Column("user_agent", sa.String(length=512), nullable=True),
            sa.Column("revoked_at", sa.String(length=32), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.user_id"]),
            sa.ForeignKeyConstraint(
                ["active_tenant_id"], ["tenants.tenant_id"]
            ),
            sa.UniqueConstraint("token_hash", name="uq_user_sessions_token"),
        )
        op.create_index(
            "ix_user_sessions_user", "user_sessions", ["user_id"], unique=False
        )
        op.create_index(
            "ix_user_sessions_expires",
            "user_sessions",
            ["expires_at"],
            unique=False,
        )

    if "tenant_memberships" not in tables:
        op.create_table(
            "tenant_memberships",
            sa.Column("membership_id", sa.String(length=64), primary_key=True),
            sa.Column("user_id", sa.String(length=64), nullable=False),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("role", sa.String(length=24), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("accepted_at", sa.String(length=32), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.user_id"]),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"]),
            sa.UniqueConstraint(
                "user_id", "tenant_id", name="uq_membership_user_tenant"
            ),
            sa.CheckConstraint(
                "role IN ('company_admin','director','developer','lawyer','accountant')",
                name="ck_membership_role",
            ),
            sa.CheckConstraint(
                "status IN ('active','suspended')", name="ck_membership_status"
            ),
        )
        op.create_index(
            "ix_membership_tenant_status",
            "tenant_memberships",
            ["tenant_id", "status"],
            unique=False,
        )

    if "invitations" not in tables:
        op.create_table(
            "invitations",
            sa.Column("invitation_id", sa.String(length=64), primary_key=True),
            sa.Column("tenant_id", sa.String(length=64), nullable=False),
            sa.Column("email", sa.String(length=255), nullable=False),
            sa.Column("role", sa.String(length=24), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.String(length=32), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("invited_by", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("accepted_at", sa.String(length=32), nullable=True),
            sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"]),
            sa.UniqueConstraint("token_hash", name="uq_invitations_token"),
            sa.CheckConstraint(
                "role IN ('company_admin','director','developer','lawyer','accountant')",
                name="ck_invitations_role",
            ),
            sa.CheckConstraint(
                "status IN ('pending','accepted','revoked','expired')",
                name="ck_invitations_status",
            ),
        )
        op.create_index(
            "ix_invitations_tenant_email_status",
            "invitations",
            ["tenant_id", "email", "status"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)
    for table in ("invitations", "tenant_memberships", "user_sessions", "users"):
        if table in tables:
            op.drop_table(table)
