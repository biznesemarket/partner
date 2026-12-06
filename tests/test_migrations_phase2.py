"""Important 1: SQLite-апгрейд 0012 → head сохраняет CHECK и индексы.

Схема 0012 моделируется «как в старой БД»: participants без user_id и с
безымянным CHECK статуса. Именно такой апгрейд идет через batch-пересоздание
таблицы, где Alembic опускает безымянный CHECK, если его не задать явно.
"""
from __future__ import annotations

import pathlib

import alembic.command
import alembic.config
import sqlalchemy as sa


def _build_legacy_0012(path: pathlib.Path) -> str:
    url = f"sqlite:///{path.as_posix()}"
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE alembic_version ("
            "version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        )
        conn.exec_driver_sql(
            "INSERT INTO alembic_version (version_num) "
            "VALUES ('0012_auth_users')"
        )
        conn.exec_driver_sql(
            "CREATE TABLE tenants ("
            "tenant_id VARCHAR(64) NOT NULL PRIMARY KEY, "
            "name VARCHAR(255) NOT NULL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE users (user_id VARCHAR(64) NOT NULL PRIMARY KEY)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE projects ("
            "project_id VARCHAR(64) NOT NULL PRIMARY KEY, "
            "tenant_id VARCHAR(64) NOT NULL, "
            "name VARCHAR(255) NOT NULL)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE participants ("
            "participant_id VARCHAR(64) NOT NULL PRIMARY KEY, "
            "tenant_id VARCHAR(64) NOT NULL, "
            "display_name VARCHAR(255) NOT NULL, "
            "status VARCHAR(16), "
            "CHECK (status IN "
            "('active','paused','good_leaver','bad_leaver')))"
        )
        conn.exec_driver_sql(
            "INSERT INTO tenants VALUES ('fonii', 'ООО ФОНИИ')"
        )
        conn.exec_driver_sql(
            "INSERT INTO projects (project_id, tenant_id, name) "
            "VALUES ('p1', 'fonii', '  Альфа   Бета ')"
        )
        conn.exec_driver_sql(
            "INSERT INTO participants "
            "(participant_id, tenant_id, display_name, status) "
            "VALUES ('dev1', 'fonii', 'Разработчик', 'active')"
        )
    engine.dispose()
    return url


def test_sqlite_upgrade_from_0012_keeps_constraints(tmp_path, monkeypatch):
    repo = pathlib.Path(__file__).resolve().parent.parent
    url = _build_legacy_0012(tmp_path / "legacy.db")

    cfg = alembic.config.Config(str(repo / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    monkeypatch.setenv("PARTNER_DB_URL", url)
    alembic.command.upgrade(cfg, "head")

    engine = sa.create_engine(url)
    try:
        inspector = sa.inspect(engine)
        checks = inspector.get_check_constraints("participants")
        assert any(
            check["name"] == "ck_participants_status" for check in checks
        ), checks

        participant_indexes = {
            index["name"] for index in inspector.get_indexes("participants")
        }
        assert "uq_participant_tenant_user" in participant_indexes

        project_indexes = {
            index["name"] for index in inspector.get_indexes("projects")
        }
        assert "uq_projects_tenant_name_key" in project_indexes

        participant_columns = {
            column["name"]
            for column in inspector.get_columns("participants")
        }
        assert "user_id" in participant_columns

        # Искусственная legacy-БД без legal_documents: contracts создается,
        # но без FK на отсутствующую таблицу (иначе PostgreSQL отвергнет).
        assert "contracts" in inspector.get_table_names()
        contract_fks = {
            fk["referred_table"]
            for fk in inspector.get_foreign_keys("contracts")
        }
        assert "legal_documents" not in contract_fks

        with engine.connect() as conn:
            name_key = conn.execute(
                sa.text(
                    "SELECT name_key FROM projects WHERE project_id = 'p1'"
                )
            ).scalar_one()
        assert name_key == "альфа бета"
    finally:
        engine.dispose()
