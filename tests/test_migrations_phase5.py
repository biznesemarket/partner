"""Important 1: реальные create/downgrade ветки миграции 0015_payouts.

На чистой БД 0001 создает все таблицы из ORM, поэтому 0015 обычно идет по
guard-ветке. Здесь таблица payouts удаляется, версия откатывается до
0014_contracts, и апгрейд обязан создать её заново; затем проверяются
downgrade и повторный upgrade.
"""
from __future__ import annotations

import pathlib

import alembic.command
import alembic.config
import sqlalchemy as sa

PAYOUT_COLUMNS = {
    "payout_id",
    "tenant_id",
    "project_id",
    "participant_id",
    "month",
    "amount_cents",
    "status",
    "note",
    "created_by",
    "created_at",
    "approved_by",
    "approved_at",
    "paid_by",
    "paid_at",
    "cancelled_by",
    "cancelled_at",
    "cancel_reason",
}
PAYOUT_INDEXES = {
    "ix_payouts_tenant_status",
    "ix_payouts_project_month",
    "ix_payouts_participant_month",
}


def _config(repo: pathlib.Path, url: str) -> alembic.config.Config:
    cfg = alembic.config.Config(str(repo / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def test_payouts_create_downgrade_and_recreate(tmp_path, monkeypatch):
    repo = pathlib.Path(__file__).resolve().parent.parent
    url = f"sqlite:///{(tmp_path / 'phase5.db').as_posix()}"
    cfg = _config(repo, url)
    monkeypatch.setenv("PARTNER_DB_URL", url)

    alembic.command.upgrade(cfg, "head")
    engine = sa.create_engine(url)
    try:
        assert "payouts" in sa.inspect(engine).get_table_names()

        # Откатываем состояние до 0015, удаляя таблицу: следующий upgrade
        # обязан пройти по create-ветке, а не по guard.
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE payouts")
            conn.exec_driver_sql(
                "UPDATE alembic_version SET version_num = '0014_contracts'"
            )
        assert "payouts" not in sa.inspect(engine).get_table_names()

        alembic.command.upgrade(cfg, "head")
        inspector = sa.inspect(engine)
        assert "payouts" in inspector.get_table_names()
        columns = {c["name"] for c in inspector.get_columns("payouts")}
        assert columns == PAYOUT_COLUMNS
        indexes = {i["name"] for i in inspector.get_indexes("payouts")}
        assert indexes == PAYOUT_INDEXES
        checks = {
            c["name"] for c in inspector.get_check_constraints("payouts")
        }
        assert {"ck_payouts_amount", "ck_payouts_status"} <= checks

        alembic.command.downgrade(cfg, "0014_contracts")
        assert "payouts" not in sa.inspect(engine).get_table_names()

        alembic.command.upgrade(cfg, "head")
        assert "payouts" in sa.inspect(engine).get_table_names()
    finally:
        engine.dispose()
