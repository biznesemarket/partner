"""Фаза 6, задача 1: миграция 0016_platform_admin.

На чистой БД 0001 создаёт таблицы из ORM, поэтому 0016 идёт по guard-ветке.
Здесь новые таблицы удаляются, версия откатывается до 0015_payouts, и
апгрейд обязан пройти по create-ветке; затем проверяются downgrade и
повторный upgrade.
"""
from __future__ import annotations

import pathlib

import alembic.command
import alembic.config
import sqlalchemy as sa

PLAN_COLUMNS = {
    "plan_id",
    "code",
    "name",
    "price_cents",
    "period",
    "max_projects",
    "max_people",
    "features_json",
    "status",
    "created_at",
    "updated_at",
    "created_by",
}
SUBSCRIPTION_COLUMNS = {
    "subscription_id",
    "tenant_id",
    "plan_id",
    "status",
    "period_start",
    "period_end",
    "seats",
    "amount_cents",
    "created_at",
    "updated_at",
    "created_by",
}
INVOICE_COLUMNS = {
    "invoice_id",
    "tenant_id",
    "subscription_id",
    "number",
    "amount_cents",
    "status",
    "issued_at",
    "due_at",
    "paid_at",
    "created_at",
    "created_by",
}
PAYMENT_COLUMNS = {
    "payment_id",
    "tenant_id",
    "invoice_id",
    "amount_cents",
    "status",
    "paid_at",
    "method",
    "reference",
    "comment",
    "created_at",
    "created_by",
}
LICENSE_COLUMNS = {
    "license_id",
    "tenant_id",
    "edition",
    "key_fingerprint",
    "secret_fingerprint",
    "issued_at",
    "expires_at",
    "grace_days",
    "status",
    "revoked_at",
    "revoke_reason",
    "created_by",
}
TABLES = {
    "plans": PLAN_COLUMNS,
    "subscriptions": SUBSCRIPTION_COLUMNS,
    "invoices": INVOICE_COLUMNS,
    "payments": PAYMENT_COLUMNS,
    "licenses": LICENSE_COLUMNS,
}
INDEXES = {
    "plans": {"ix_plans_status_code"},
    "subscriptions": {
        "ix_subscriptions_tenant_status",
        "ix_subscriptions_tenant_period_end",
    },
    "invoices": {"ix_invoices_tenant_status", "ix_invoices_status_due"},
    "payments": {"ix_payments_tenant_paid", "uq_payments_invoice"},
    "licenses": {"ix_licenses_tenant_issued", "ix_licenses_tenant_status"},
}
CHECKS = {
    "plans": {"ck_plans_price", "ck_plans_period", "ck_plans_status"},
    "subscriptions": {
        "ck_subscriptions_status",
        "ck_subscriptions_seats",
        "ck_subscriptions_amount",
    },
    "invoices": {"ck_invoices_amount", "ck_invoices_status"},
    "payments": {"ck_payments_amount", "ck_payments_status"},
    "licenses": {"ck_licenses_status"},
}
DROP_ORDER = ("payments", "invoices", "subscriptions", "plans", "licenses")


def _config(repo: pathlib.Path, url: str) -> alembic.config.Config:
    cfg = alembic.config.Config(str(repo / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _assert_schema(engine) -> None:
    inspector = sa.inspect(engine)
    tables = set(inspector.get_table_names())
    for table, expected_columns in TABLES.items():
        assert table in tables
        columns = {c["name"] for c in inspector.get_columns(table)}
        assert columns == expected_columns
        indexes = {i["name"] for i in inspector.get_indexes(table)}
        assert indexes == INDEXES[table]
        checks = {c["name"] for c in inspector.get_check_constraints(table)}
        assert CHECKS[table] <= checks

    payment_indexes = {
        index["name"]: index
        for index in inspector.get_indexes("payments")
    }
    assert payment_indexes["uq_payments_invoice"]["unique"]

    tenant_columns = {c["name"] for c in inspector.get_columns("tenants")}
    assert {"status", "plan_id"} <= tenant_columns
    tenant_checks = {
        c["name"] for c in inspector.get_check_constraints("tenants")
    }
    assert "ck_tenants_status" in tenant_checks
    tenant_fks = inspector.get_foreign_keys("tenants")
    assert any(
        fk["referred_table"] == "plans"
        and fk["constrained_columns"] == ["plan_id"]
        for fk in tenant_fks
    ), tenant_fks


def _assert_removed(engine) -> None:
    inspector = sa.inspect(engine)
    tables = set(inspector.get_table_names())
    assert not (set(TABLES) & tables)
    tenant_columns = {c["name"] for c in inspector.get_columns("tenants")}
    assert "status" not in tenant_columns
    assert "plan_id" not in tenant_columns


def test_tenant_plan_fk_added_when_column_exists(tmp_path, monkeypatch):
    """Column may already exist (partial migration); FK must still be added."""
    repo = pathlib.Path(__file__).resolve().parent.parent
    url = f"sqlite:///{(tmp_path / 'phase6_partial.db').as_posix()}"
    cfg = _config(repo, url)
    monkeypatch.setenv("PARTNER_DB_URL", url)

    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE alembic_version ("
                "version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
            )
            conn.exec_driver_sql(
                "INSERT INTO alembic_version (version_num) "
                "VALUES ('0015_payouts')"
            )
            conn.exec_driver_sql(
                "CREATE TABLE tenants ("
                "tenant_id VARCHAR(64) NOT NULL PRIMARY KEY, "
                "name VARCHAR(255) NOT NULL, "
                "status VARCHAR(16) NOT NULL DEFAULT 'active', "
                "plan_id VARCHAR(64))"
            )
    finally:
        engine.dispose()

    alembic.command.upgrade(cfg, "head")
    engine = sa.create_engine(url)
    try:
        inspector = sa.inspect(engine)
        fks = inspector.get_foreign_keys("tenants")
        assert any(
            fk["referred_table"] == "plans"
            and fk["constrained_columns"] == ["plan_id"]
            for fk in fks
        ), fks
    finally:
        engine.dispose()


def test_platform_admin_create_downgrade_and_recreate(tmp_path, monkeypatch):
    repo = pathlib.Path(__file__).resolve().parent.parent
    url = f"sqlite:///{(tmp_path / 'phase6.db').as_posix()}"
    cfg = _config(repo, url)
    monkeypatch.setenv("PARTNER_DB_URL", url)

    alembic.command.upgrade(cfg, "head")
    engine = sa.create_engine(url)
    try:
        _assert_schema(engine)

        # Откатываем состояние до 0015, удаляя новые таблицы: следующий
        # upgrade обязан пройти по create-ветке, а не по guard.
        with engine.begin() as conn:
            for table in DROP_ORDER:
                conn.exec_driver_sql(f"DROP TABLE {table}")
            conn.exec_driver_sql(
                "UPDATE alembic_version SET version_num = '0015_payouts'"
            )

        alembic.command.upgrade(cfg, "head")
        _assert_schema(engine)

        alembic.command.downgrade(cfg, "0015_payouts")
        _assert_removed(engine)

        alembic.command.upgrade(cfg, "head")
        _assert_schema(engine)
    finally:
        engine.dispose()
