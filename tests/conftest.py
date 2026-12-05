"""Общие фикстуры серверных тестов (M4/M5): SQLite-БД, seed tenant #1, TestClient."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from partner_server import models
from partner_server.db import Base, make_engine, make_sessionmaker
from partner_server.routes import get_db
from partner_server.main import app

TZ = "Europe/Moscow"  # UTC+3, переводов часов нет
BASE_DAY = datetime(2026, 11, 12, tzinfo=timezone.utc)


def moscow_local(hour: int, minute: int = 0, date_offset_days: int = 0) -> str:
    """Локальное время MSK на фиксированную дату 2026-11-12 → ISO UTC.

    hour >= 24 означает следующий день: 26 ч = 02:00 следующего дня.
    """
    day = BASE_DAY + timedelta(days=date_offset_days)
    day = day + timedelta(hours=hour)  # час может «зайти» на следующие сутки
    hour = hour % 24
    # Moscow = UTC+3: локальный H:00 соответствует (H-3):00 UTC
    return (
        datetime(
            day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc
        )
        - timedelta(hours=3)
    ).isoformat(timespec="seconds")


@pytest.fixture()
def factory(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path/'test.db'}")
    Base.metadata.create_all(engine)
    session_factory = make_sessionmaker(engine)

    with session_factory() as s:
        s.add(models.Tenant(tenant_id="fonii", name="ООО ФОНИИ"))
        s.add(
            models.Project(
                project_id="partner", tenant_id="fonii", name="Партнер",
                timezone=TZ, forge="github", repo="acme/partner",
            )
        )
        s.add(models.Participant(participant_id="dev1", tenant_id="fonii", display_name="Разработчик"))
        s.add(
            models.Session(
                session_id="s1", participant_id="dev1", project_id="partner",
                task_ref="T-1", branch="dev/dev1/main",
                started_at_utc=moscow_local(0),
            )
        )
        s.add(
            models.Policy(
                policy_id="p1", project_id="partner", policy_version=1,
                sha256="0" * 64, created_at="2026-11-01T00:00:00+00:00",
                params_json={
                    "rate_rub_per_hour": 500,
                    "valuation_rub": 10_000_000,
                    "daily_cap_hours": 16.0,
                    "cash_share_pct": 0.0,
                },
            )
        )
        s.add(
            models.ProjectRate(
                project_id="partner", effective_from="2026-10-01",
                value_cents=50_000, reason="старт", approved_by="директор",
                created_at="2026-10-01T00:00:00+00:00",
            )
        )
        s.add(
            models.ProjectValuation(
                project_id="partner", effective_from="2026-10-01",
                value_rub=10_000_000, reason="старт", approved_by="директор",
                adr_ref="ADR-0027", created_at="2026-10-01T00:00:00+00:00",
            )
        )
        s.add(
            models.RateVersion(
                policy_id="p1", effective_from="2026-10-01",
                value_cents=50_000, reason="старт", approved_by="директор",
            )
        )
        s.commit()
    return session_factory


@pytest.fixture()
def legal_ready(tmp_path):
    """Юрмодуль готов к генерации: состояние и PDF-каталог в tmp_path.

    Утверждает шаблоны версии 2.0 (G-09) и временно подменяет
    settings.legal_file/legal_docs_dir; в finally возвращает оба прежних
    значения через object.__setattr__ (settings — frozen dataclass).
    """
    from partner_server import legal
    from partner_server.config import settings

    old_file = settings.legal_file
    old_docs = settings.legal_docs_dir
    state_path = tmp_path / "legal.yaml"
    docs_dir = tmp_path / "legal-docs"
    object.__setattr__(settings, "legal_file", str(state_path))
    object.__setattr__(settings, "legal_docs_dir", str(docs_dir))
    try:
        legal.approve_templates(
            state_path,
            version="2.0",
            actor="юрист",
            pdf_enabled=True,
            evidence="шаблоны проверены для теста",
        )
        yield state_path
    finally:
        object.__setattr__(settings, "legal_file", old_file)
        object.__setattr__(settings, "legal_docs_dir", old_docs)


@pytest.fixture()
def client(factory, tmp_path):
    from partner_server.config import settings

    def override_get_db():
        s = factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    # Lifespan (catch-up/retry) не должен трогать локальную data/*.db:
    # направляем его на тестовую БД той же фикстуры.
    old_db_url = settings.db_url
    old_trust = settings.trust_client_received_at
    old_legal_docs = settings.legal_docs_dir
    object.__setattr__(settings, "db_url", str(factory.kw["bind"].url))
    # Тесты управляют временем приема через received_at_utc (детерминированные
    # даты 2026-11-12); production по умолчанию это поле игнорирует.
    object.__setattr__(settings, "trust_client_received_at", True)
    object.__setattr__(settings, "legal_docs_dir", str(tmp_path / "legal-docs"))
    try:
        with TestClient(app) as test_client:  # lifespan: catch-up
            yield test_client
    finally:
        object.__setattr__(settings, "db_url", old_db_url)
        object.__setattr__(settings, "trust_client_received_at", old_trust)
        object.__setattr__(settings, "legal_docs_dir", old_legal_docs)
        app.dependency_overrides.pop(get_db, None)
