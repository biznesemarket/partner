"""Платформенная админка (Фаза 6): тарифы, подписки, счета, платежи, лицензии.

Revision ID: 0016_platform_admin
Revises: 0015_payouts
Create Date: 2026-12-07

- plans — тарифы платформы (active|archived, месяц|разово), цены в копейках;
- subscriptions — подписка tenant на тариф (active|past_due|cancelled);
- invoices — счёт платформы (issued|paid|void), просрочка вычисляется;
- payments — платёж tenant → вендор (recorded|refunded), не payouts;
- licenses — выданные лицензии, в БД только sha256 fingerprints;
- tenants.status (active|suspended|archived) и tenants.plan_id.

Шаги идемпотентны: на чистой БД 0001 создает таблицы из ORM, поэтому
миграция проверяет наличие таблиц/колонок/индексов перед изменением.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016_platform_admin"
down_revision = "0015_payouts"
branch_labels = None
depends_on = None

_TENANTS_STATUS_CHECK = "status IN ('active','suspended','archived')"


def _tables(bind) -> set[str]:
    try:
        return set(sa.inspect(bind).get_table_names())
    except sa.exc.NoInspectionAvailable:
        return set()


def _columns(bind, table: str) -> set[str]:
    try:
        if table not in _tables(bind):
            return set()
        return {c["name"] for c in sa.inspect(bind).get_columns(table)}
    except sa.exc.NoInspectionAvailable:
        return set()


def _indexes(bind, table: str) -> set[str]:
    try:
        if table not in _tables(bind):
            return set()
        return {i["name"] for i in sa.inspect(bind).get_indexes(table)}
    except sa.exc.NoInspectionAvailable:
        return set()


def _check_constraint_names(bind, table: str) -> set[str | None]:
    try:
        if table not in _tables(bind):
            return set()
        return {
            check.get("name")
            for check in sa.inspect(bind).get_check_constraints(table)
        }
    except sa.exc.NoInspectionAvailable:
        return set()


def _tenant_plan_fk_exists(bind) -> bool:
    try:
        if "tenants" not in _tables(bind):
            return False
        return any(
            fk.get("referred_table") == "plans"
            and fk.get("constrained_columns") == ["plan_id"]
            for fk in sa.inspect(bind).get_foreign_keys("tenants")
        )
    except sa.exc.NoInspectionAvailable:
        return False


def _create_plans(bind) -> None:
    if "plans" in _tables(bind):
        return
    op.create_table(
        "plans",
        sa.Column("plan_id", sa.String(length=64), primary_key=True),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("price_cents", sa.Integer(), nullable=False),
        sa.Column("period", sa.String(length=16), nullable=False),
        sa.Column("max_projects", sa.Integer(), nullable=True),
        sa.Column("max_people", sa.Integer(), nullable=True),
        sa.Column("features_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("updated_at", sa.String(length=32), nullable=True),
        sa.Column("created_by", sa.String(length=128), nullable=True),
        sa.UniqueConstraint("code", name="uq_plans_code"),
        sa.CheckConstraint("price_cents >= 0", name="ck_plans_price"),
        sa.CheckConstraint("period IN ('month','once')", name="ck_plans_period"),
        sa.CheckConstraint(
            "status IN ('active','archived')", name="ck_plans_status"
        ),
    )


def _create_subscriptions(bind) -> None:
    if "subscriptions" in _tables(bind):
        return
    op.create_table(
        "subscriptions",
        sa.Column("subscription_id", sa.String(length=64), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("plan_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("period_start", sa.String(length=10), nullable=False),
        sa.Column("period_end", sa.String(length=10), nullable=False),
        sa.Column("seats", sa.Integer(), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("updated_at", sa.String(length=32), nullable=True),
        sa.Column("created_by", sa.String(length=128), nullable=True),
        sa.CheckConstraint(
            "status IN ('active','past_due','cancelled')",
            name="ck_subscriptions_status",
        ),
        sa.CheckConstraint("seats >= 1", name="ck_subscriptions_seats"),
        sa.CheckConstraint(
            "amount_cents >= 0", name="ck_subscriptions_amount"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"]),
        sa.ForeignKeyConstraint(["plan_id"], ["plans.plan_id"]),
    )


def _create_invoices(bind) -> None:
    if "invoices" in _tables(bind):
        return
    op.create_table(
        "invoices",
        sa.Column("invoice_id", sa.String(length=64), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("subscription_id", sa.String(length=64), nullable=True),
        sa.Column("number", sa.String(length=64), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("issued_at", sa.String(length=10), nullable=False),
        sa.Column("due_at", sa.String(length=10), nullable=False),
        sa.Column("paid_at", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=True),
        sa.UniqueConstraint("number", name="uq_invoices_number"),
        sa.CheckConstraint("amount_cents > 0", name="ck_invoices_amount"),
        sa.CheckConstraint(
            "status IN ('issued','paid','void')", name="ck_invoices_status"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"]),
        sa.ForeignKeyConstraint(
            ["subscription_id"], ["subscriptions.subscription_id"]
        ),
    )


def _create_payments(bind) -> None:
    if "payments" in _tables(bind):
        return
    op.create_table(
        "payments",
        sa.Column("payment_id", sa.String(length=64), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("paid_at", sa.String(length=32), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False),
        sa.Column("reference", sa.String(length=128), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("created_at", sa.String(length=32), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=True),
        sa.CheckConstraint("amount_cents > 0", name="ck_payments_amount"),
        sa.CheckConstraint(
            "status IN ('recorded','refunded')", name="ck_payments_status"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"]),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.invoice_id"]),
    )


def _create_licenses(bind) -> None:
    if "licenses" in _tables(bind):
        return
    op.create_table(
        "licenses",
        sa.Column("license_id", sa.String(length=64), primary_key=True),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("edition", sa.String(length=32), nullable=False),
        sa.Column("key_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("secret_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("issued_at", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.String(length=10), nullable=False),
        sa.Column("grace_days", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("revoked_at", sa.String(length=32), nullable=True),
        sa.Column("revoke_reason", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=128), nullable=True),
        sa.UniqueConstraint(
            "key_fingerprint", name="uq_licenses_key_fingerprint"
        ),
        sa.CheckConstraint(
            "status IN ('active','revoked')", name="ck_licenses_status"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"]),
    )


def _add_tenant_columns(bind) -> None:
    columns = _columns(bind, "tenants")
    checks = _check_constraint_names(bind, "tenants")
    needs_status = "status" not in columns
    needs_plan = "plan_id" not in columns
    needs_check = "ck_tenants_status" not in checks
    needs_fk = not _tenant_plan_fk_exists(bind)
    if not any((needs_status, needs_plan, needs_check, needs_fk)):
        return
    with op.batch_alter_table("tenants") as batch:
        if needs_status:
            batch.add_column(
                sa.Column(
                    "status",
                    sa.String(length=16),
                    nullable=False,
                    server_default="active",
                )
            )
        if needs_check:
            batch.create_check_constraint(
                "ck_tenants_status", _TENANTS_STATUS_CHECK
            )
        if needs_plan:
            batch.add_column(
                sa.Column("plan_id", sa.String(length=64), nullable=True)
            )
        if needs_fk:
            batch.create_foreign_key(
                "fk_tenants_plan", "plans", ["plan_id"], ["plan_id"]
            )


_INDEXES = {
    "plans": {
        "ix_plans_status_code": (["status", "code"], False),
    },
    "subscriptions": {
        "ix_subscriptions_tenant_status": (["tenant_id", "status"], False),
        "ix_subscriptions_tenant_period_end": (
            ["tenant_id", "period_end"],
            False,
        ),
    },
    "invoices": {
        "ix_invoices_tenant_status": (["tenant_id", "status"], False),
        "ix_invoices_status_due": (["status", "due_at"], False),
    },
    "payments": {
        "ix_payments_tenant_paid": (["tenant_id", "paid_at"], False),
        "uq_payments_invoice": (["invoice_id"], True),
    },
    "licenses": {
        "ix_licenses_tenant_issued": (["tenant_id", "issued_at"], False),
        "ix_licenses_tenant_status": (["tenant_id", "status"], False),
    },
}

# До уникального индекса здесь был обычный; убираем его при апгрейде.
_LEGACY_INDEXES = {"payments": {"ix_payments_invoice"}}


def _ensure_indexes(bind) -> None:
    for table, names in _LEGACY_INDEXES.items():
        existing = _indexes(bind, table)
        for name in names & existing:
            op.drop_index(name, table_name=table)
    for table, indexes in _INDEXES.items():
        existing = _indexes(bind, table)
        for name, (columns, unique) in indexes.items():
            if name not in existing:
                op.create_index(name, table, columns, unique=unique)


def upgrade() -> None:
    bind = op.get_bind()

    _create_plans(bind)
    _add_tenant_columns(bind)
    _create_subscriptions(bind)
    _create_invoices(bind)
    _create_payments(bind)
    _create_licenses(bind)
    _ensure_indexes(bind)


def downgrade() -> None:
    bind = op.get_bind()

    columns = _columns(bind, "tenants")
    if "status" in columns or "plan_id" in columns:
        checks = _check_constraint_names(bind, "tenants")
        with op.batch_alter_table("tenants") as batch:
            if "ck_tenants_status" in checks:
                batch.drop_constraint("ck_tenants_status", type_="check")
            if "plan_id" in columns:
                batch.drop_column("plan_id")
            if "status" in columns:
                batch.drop_column("status")

    for table in ("licenses", "payments", "invoices", "subscriptions", "plans"):
        if table not in _tables(bind):
            continue
        for name in _INDEXES[table]:
            if name in _indexes(bind, table):
                op.drop_index(name, table_name=table)
        op.drop_table(table)
