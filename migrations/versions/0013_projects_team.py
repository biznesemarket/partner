"""Фаза 2 ролевых кабинетов: проекты, команда проекта, привязка участника.

Revision ID: 0013_projects_team
Revises: 0012_auth_users
Create Date: 2026-12-01

- projects: description, currency, name_key (backfill через casefold),
  archived_at, created_at, created_by; уникальный (tenant_id, name_key)
  и индекс (tenant_id, archived_at);
- participants: user_id (NULL) → users.user_id, уникальный
  (tenant_id, user_id);
- project_members: роль участника в проекте, уникальная пара
  (project_id, participant_id), CheckConstraint ролей.

Шаги идемпотентны: на чистой БД 0001 создает таблицы из ORM, поэтому
миграция проверяет наличие колонок/индексов/таблиц перед изменением.
Дубликаты имен без учета регистра не чинятся автоматически: создание
уникального индекса упадет, данные нужно почистить до выката.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_projects_team"
down_revision = "0012_auth_users"
branch_labels = None
depends_on = None

_PARTICIPANTS_STATUS_CHECK = (
    "status IN ('active','paused','good_leaver','bad_leaver')"
)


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


def _indexes(bind, table: str) -> set[str]:
    try:
        return {i["name"] for i in sa.inspect(bind).get_indexes(table)}
    except sa.exc.NoInspectionAvailable:
        return set()


def _check_constraint_names(bind, table: str) -> set[str | None]:
    try:
        return {
            check.get("name")
            for check in sa.inspect(bind).get_check_constraints(table)
        }
    except sa.exc.NoInspectionAvailable:
        return set()


def _add_column(bind, table: str, column: sa.Column) -> None:
    if column.name not in _columns(bind, table):
        op.add_column(table, column)


def upgrade() -> None:
    bind = op.get_bind()

    _add_column(
        bind,
        "projects",
        sa.Column(
            "description", sa.String(length=2000), nullable=False, server_default=""
        ),
    )
    _add_column(
        bind,
        "projects",
        sa.Column(
            "currency", sa.String(length=3), nullable=False, server_default="RUB"
        ),
    )
    _add_column(
        bind, "projects", sa.Column("name_key", sa.String(length=255), nullable=True)
    )
    _add_column(
        bind, "projects", sa.Column("archived_at", sa.String(length=32), nullable=True)
    )
    _add_column(
        bind, "projects", sa.Column("created_at", sa.String(length=32), nullable=True)
    )
    _add_column(
        bind, "projects", sa.Column("created_by", sa.String(length=64), nullable=True)
    )

    rows = bind.execute(sa.text("SELECT project_id, name FROM projects")).fetchall()
    for project_id, name in rows:
        key = " ".join((name or "").split()).casefold()
        bind.execute(
            sa.text("UPDATE projects SET name_key=:key WHERE project_id=:id"),
            {"key": key, "id": project_id},
        )

    if "uq_projects_tenant_name_key" not in _indexes(bind, "projects"):
        op.create_index(
            "uq_projects_tenant_name_key",
            "projects",
            ["tenant_id", "name_key"],
            unique=True,
        )
    if "ix_projects_tenant_archived" not in _indexes(bind, "projects"):
        op.create_index(
            "ix_projects_tenant_archived",
            "projects",
            ["tenant_id", "archived_at"],
            unique=False,
        )

    if "user_id" not in _columns(bind, "participants"):
        # SQLite пересоздает таблицу и опускает безымянный CHECK, поэтому
        # ограничение статуса задается явно и получает имя в models.py.
        existing_checks = _check_constraint_names(bind, "participants")
        with op.batch_alter_table("participants") as batch:
            batch.add_column(
                sa.Column("user_id", sa.String(length=64), nullable=True)
            )
            batch.create_foreign_key(
                "fk_participants_user", "users", ["user_id"], ["user_id"]
            )
            if "ck_participants_status" not in existing_checks:
                batch.create_check_constraint(
                    "ck_participants_status", _PARTICIPANTS_STATUS_CHECK
                )
    if "uq_participant_tenant_user" not in _indexes(bind, "participants"):
        op.create_index(
            "uq_participant_tenant_user",
            "participants",
            ["tenant_id", "user_id"],
            unique=True,
        )

    if "project_members" not in _tables(bind):
        op.create_table(
            "project_members",
            sa.Column("member_id", sa.String(length=64), primary_key=True),
            sa.Column("project_id", sa.String(length=64), nullable=False),
            sa.Column("participant_id", sa.String(length=64), nullable=False),
            sa.Column("role", sa.String(length=24), nullable=False),
            sa.Column("created_at", sa.String(length=32), nullable=False),
            sa.Column("created_by", sa.String(length=64), nullable=True),
            sa.Column("removed_at", sa.String(length=32), nullable=True),
            sa.ForeignKeyConstraint(["project_id"], ["projects.project_id"]),
            sa.ForeignKeyConstraint(
                ["participant_id"], ["participants.participant_id"]
            ),
            sa.UniqueConstraint(
                "project_id", "participant_id", name="uq_project_member"
            ),
            sa.CheckConstraint(
                "role IN ('director','developer','lawyer','accountant')",
                name="ck_project_member_role",
            ),
        )
        op.create_index(
            "ix_project_members_participant",
            "project_members",
            ["participant_id", "project_id"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()

    if "project_members" in _tables(bind):
        if "ix_project_members_participant" in _indexes(bind, "project_members"):
            op.drop_index("ix_project_members_participant", table_name="project_members")
        op.drop_table("project_members")

    if "uq_participant_tenant_user" in _indexes(bind, "participants"):
        op.drop_index("uq_participant_tenant_user", table_name="participants")
    if "user_id" in _columns(bind, "participants"):
        # Пересоздание таблицы на SQLite снова требует явного CHECK статуса.
        existing_checks = _check_constraint_names(bind, "participants")
        with op.batch_alter_table("participants") as batch:
            if "ck_participants_status" not in existing_checks:
                batch.create_check_constraint(
                    "ck_participants_status", _PARTICIPANTS_STATUS_CHECK
                )
            batch.drop_column("user_id")

    if "uq_projects_tenant_name_key" in _indexes(bind, "projects"):
        op.drop_index("uq_projects_tenant_name_key", table_name="projects")
    if "ix_projects_tenant_archived" in _indexes(bind, "projects"):
        op.drop_index("ix_projects_tenant_archived", table_name="projects")
    project_columns = ("description", "currency", "name_key", "archived_at",
                       "created_at", "created_by")
    if any(name in _columns(bind, "projects") for name in project_columns):
        with op.batch_alter_table("projects") as batch:
            for name in project_columns:
                if name in _columns(bind, "projects"):
                    batch.drop_column(name)
