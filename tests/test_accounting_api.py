"""Cookie-JSON API бухгалтерии `/v1/accounting/*`, `/v1/payouts` и `/v1/me/payments`.

Хелперы входа скопированы локально из `tests/test_contracts_api.py`, чтобы не
менять чужой тестовый модуль. Дневные записи и выплаты создаются напрямую через
`factory`, чтобы API-тесты не зависели от закрытия дня.
"""
from __future__ import annotations

import csv
from decimal import Decimal
from io import BytesIO, StringIO

from openpyxl import load_workbook
from sqlalchemy import func, select

from partner_server import accounting, auth, models

PASSWORD = "strong-pass-1"
MONTH = "2026-11"
DATE = "2026-11-12"


# ---------- хелперы входа (как в test_contracts_api.py) ----------


def make_user(
    factory,
    *,
    email: str,
    password: str = PASSWORD,
    name: str = "Пользователь",
    superadmin: bool = False,
    status: str = "active",
) -> models.User:
    user = models.User(
        user_id=f"usr-{auth.hash_token(email)[:12]}",
        email=auth.normalize_email(email),
        password_hash=auth.hash_password(password),
        name=name,
        status=status,
        is_superadmin=superadmin,
        created_at=auth.now_iso(),
    )
    with factory() as s:
        s.add(user)
        s.commit()
    return user


def make_membership(
    factory,
    user_id: str,
    tenant_id: str = "fonii",
    role: str = "director",
    status: str = "active",
) -> models.TenantMembership:
    membership = models.TenantMembership(
        membership_id=f"mem-{auth.hash_token(user_id + tenant_id)[:12]}",
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        status=status,
        created_at=auth.now_iso(),
        accepted_at=auth.now_iso(),
    )
    with factory() as s:
        s.add(membership)
        s.commit()
    return membership


def csrf_from(client, path: str = "/app/login") -> str:
    response = client.get(path)
    assert response.status_code == 200, response.text
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token, "CSRF-cookie не установлена"
    return token


def login(client, email: str, password: str = PASSWORD):
    token = csrf_from(client)
    return client.post(
        "/auth/login",
        data={
            "email": email,
            "password": password,
            "csrf_token": token,
            "next": "/app",
        },
        follow_redirects=True,
    )


def api_csrf(client) -> str:
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token, "CSRF-cookie не установлена"
    return token


# ---------- данные и роли ----------


def make_role(factory, role: str, *, email: str | None = None):
    email = email or f"{role}@example.com"
    user = make_user(factory, email=email, name=role)
    make_membership(factory, user.user_id, role=role)
    return user


def make_developer(
    factory,
    *,
    participant_id: str = "dev1",
    email: str | None = None,
    name: str = "Разработчик",
):
    """Пользователь-разработчик, связанный с participant и командой проекта."""
    email = email or f"{participant_id}@example.com"
    user = make_user(factory, email=email, name=name)
    make_membership(factory, user.user_id, role="developer")
    add_participant(
        factory, participant_id, display_name=name, user_id=user.user_id
    )
    return user


def add_participant(
    factory,
    participant_id: str,
    *,
    tenant_id: str = "fonii",
    display_name: str | None = None,
    user_id: str | None = None,
    project_id: str | None = "partner",
):
    with factory() as s:
        participant = s.get(models.Participant, participant_id)
        if participant is None:
            participant = models.Participant(
                participant_id=participant_id,
                tenant_id=tenant_id,
                display_name=display_name or participant_id,
            )
            s.add(participant)
        if display_name is not None:
            participant.display_name = display_name
        if user_id is not None:
            participant.user_id = user_id
        if (
            project_id is not None
            and tenant_id == "fonii"
            and s.get(models.ProjectMember, f"pm-{participant_id}") is None
        ):
            s.add(
                models.ProjectMember(
                    member_id=f"pm-{participant_id}",
                    project_id=project_id,
                    participant_id=participant_id,
                    role="developer",
                    created_at=auth.now_iso(),
                )
            )
        s.commit()


def seed_day(
    factory,
    day_id: str = "d1",
    *,
    participant_id: str = "dev1",
    project_id: str = "partner",
    date: str = DATE,
    amount_cents: int = 100_000,
    cash_cents: int = 30_000,
    share: str = "0.001",
    paid_seconds: int = 3600,
    closed: int = 1,
):
    with factory() as s:
        s.add(
            models.DayRecord(
                day_id=day_id,
                participant_id=participant_id,
                project_id=project_id,
                date=date,
                tz="Europe/Moscow",
                paid_seconds=paid_seconds,
                amount_cents=amount_cents,
                cash_cents=cash_cents,
                equity_cents=amount_cents - cash_cents,
                rate_cents=50_000,
                valuation_rub=10_000_000,
                share=share,
                share_bp=str(Decimal(share) * 10000),
                vmax_rub=10_000_000,
                pending_share="0",
                cap_unmet="0",
                rate_version=1,
                valuation_version=1,
                policy_version=1,
                sha256_input="0" * 64,
                closed=closed,
            )
        )
        s.commit()


def seed_adjustment(
    factory,
    day_id: str = "d1",
    *,
    delta_cents: int = 10_000,
    adjustment_id: str = "adj-1",
):
    with factory() as s:
        s.add(
            models.Adjustment(
                adjustment_id=adjustment_id,
                day_id=day_id,
                delta_cents=delta_cents,
                delta_share="0",
                reason="корректировка",
                approved_by="директор",
                created_at="2026-12-01T00:00:00+00:00",
            )
        )
        s.commit()


def seed_payout(
    factory,
    payout_id: str,
    amount_cents: int,
    status: str = "planned",
    *,
    tenant_id: str = "fonii",
    project_id: str = "partner",
    participant_id: str = "dev1",
    month: str = MONTH,
):
    with factory() as s:
        s.add(
            models.Payout(
                payout_id=payout_id,
                tenant_id=tenant_id,
                project_id=project_id,
                participant_id=participant_id,
                month=month,
                amount_cents=amount_cents,
                status=status,
                note="",
                created_by="user:seed",
                created_at="2026-12-01T00:00:00+00:00",
            )
        )
        s.commit()


def seed_rival(factory):
    with factory() as s:
        s.add(models.Tenant(tenant_id="rival", name="Чужая компания"))
        s.add(
            models.Project(
                project_id="rival-project",
                tenant_id="rival",
                name="Чужой проект",
                timezone="Europe/Moscow",
            )
        )
        s.add(
            models.Participant(
                participant_id="rival-dev",
                tenant_id="rival",
                display_name="Чужой участник",
            )
        )
        s.add(
            models.Payout(
                payout_id="pay-rival",
                tenant_id="rival",
                project_id="rival-project",
                participant_id="rival-dev",
                month=MONTH,
                amount_cents=1000,
                status="planned",
                note="",
                created_by="user:rival",
                created_at="2026-12-01T00:00:00+00:00",
            )
        )
        s.commit()


def audit_entries(factory):
    with factory() as s:
        return list(
            s.scalars(select(models.AuditLog).order_by(models.AuditLog.ts)).all()
        )


def create_payout(
    client,
    csrf: str,
    *,
    project_id: str = "partner",
    participant_id: str = "dev1",
    month: str = MONTH,
    amount_cents: int = 10_000,
    note: str | None = None,
    headers: bool = True,
):
    payload = {
        "project_id": project_id,
        "participant_id": participant_id,
        "month": month,
        "amount_cents": amount_cents,
    }
    if note is not None:
        payload["note"] = note
    return client.post(
        "/v1/payouts",
        json=payload,
        headers={"X-CSRF-Token": csrf} if headers else {},
    )


def payout_action(
    client, csrf: str, payout_id: str, action: str, *, headers: bool = True, **kwargs
):
    return client.post(
        f"/v1/payouts/{payout_id}/{action}",
        headers={"X-CSRF-Token": csrf} if headers else {},
        **kwargs,
    )


# ---------- роли ----------


def test_accounting_roles_allow_and_deny(client, factory):
    seed_day(factory)
    for role in ("accountant", "director", "company_admin"):
        login(client, make_role(factory, role).email)
        summary = client.get(
            "/v1/accounting/summary", params={"month": MONTH}
        )
        assert summary.status_code == 200, summary.text
        body = summary.json()
        assert body["month"] == MONTH
        assert body["totals"]["cash_accrued_cents"] == 30_000
        assert body["totals"]["amount_cents"] == 100_000

        accruals = client.get(
            "/v1/accounting/accruals",
            params={"month": MONTH, "project_id": "partner"},
        )
        assert accruals.status_code == 200, accruals.text
        assert accruals.json()["rows"][0]["participant_id"] == "dev1"

        exported = client.get(
            "/v1/accounting/export", params={"month": MONTH, "format": "csv"}
        )
        assert exported.status_code == 200, exported.text

        listed = client.get("/v1/payouts", params={"month": MONTH})
        assert listed.status_code == 200, listed.text
        assert listed.json() == {"payouts": []}

    for role in ("lawyer", "developer"):
        login(client, make_role(factory, role).email)
        for path, params in (
            ("/v1/accounting/summary", {"month": MONTH}),
            ("/v1/accounting/accruals", {"month": MONTH}),
            ("/v1/accounting/export", {"month": MONTH, "format": "csv"}),
            ("/v1/payouts", {"month": MONTH}),
        ):
            denied = client.get(path, params=params)
            assert denied.status_code == 403, (path, denied.text)
            assert denied.json()["detail"]["code"] == "role_denied"


# ---------- выплаты ----------


def test_payout_create_approve_paid_and_cancel_rules(client, factory):
    make_developer(factory, participant_id="dev1")
    seed_day(factory)
    director = make_role(factory, "director", email="dir@example.com")
    accountant = make_role(factory, "accountant", email="acc@example.com")

    login(client, director.email)
    csrf = api_csrf(client)

    created = create_payout(client, csrf, amount_cents=10_000)
    assert created.status_code == 201, created.text
    planned_id = created.json()["payout"]["payout_id"]
    assert created.json()["payout"]["status"] == "planned"

    login(client, accountant.email)
    accountant_csrf = api_csrf(client)
    denied = payout_action(client, accountant_csrf, planned_id, "approve")
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["code"] == "role_denied"
    assert (
        payout_action(client, accountant_csrf, planned_id, "paid").status_code
        == 403
    )
    cancelled = payout_action(
        client,
        accountant_csrf,
        planned_id,
        "cancel",
        json={"reason": "отмена бухгалтером"},
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["payout"]["status"] == "cancelled"

    login(client, director.email)
    csrf = api_csrf(client)
    approved_payout = create_payout(client, csrf, amount_cents=10_000).json()[
        "payout"
    ]
    approved = payout_action(
        client, csrf, approved_payout["payout_id"], "approve"
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["payout"]["status"] == "approved"
    paid = payout_action(client, csrf, approved_payout["payout_id"], "paid")
    assert paid.status_code == 200, paid.text
    assert paid.json()["payout"]["status"] == "paid"

    second = create_payout(client, csrf, amount_cents=5_000).json()["payout"]
    assert (
        payout_action(client, csrf, second["payout_id"], "approve").status_code
        == 200
    )

    login(client, accountant.email)
    accountant_csrf = api_csrf(client)
    denied_cancel = payout_action(
        client,
        accountant_csrf,
        second["payout_id"],
        "cancel",
        json={"reason": "нельзя отменить утверждённую"},
    )
    assert denied_cancel.status_code == 403, denied_cancel.text
    assert denied_cancel.json()["detail"]["code"] == "role_denied"

    login(client, director.email)
    csrf = api_csrf(client)
    manager_cancel = payout_action(
        client,
        csrf,
        second["payout_id"],
        "cancel",
        json={"reason": "директор отменил утверждённую"},
    )
    assert manager_cancel.status_code == 200, manager_cancel.text
    assert manager_cancel.json()["payout"]["status"] == "cancelled"

    actions = {entry.action for entry in audit_entries(factory)}
    assert {
        "payout.create",
        "payout.approve",
        "payout.paid",
        "payout.cancel",
    } <= actions


def test_payout_validation_csrf_and_overpay(client, factory):
    make_developer(factory, participant_id="dev1")
    seed_day(factory)
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)
    csrf = api_csrf(client)

    missing = create_payout(client, csrf, headers=False)
    assert missing.status_code == 403, missing.text
    assert missing.json()["detail"]["code"] == "csrf_missing"

    for action in ("approve", "paid", "cancel"):
        body = {"json": {"reason": "нет csrf"}} if action == "cancel" else {}
        denied = payout_action(
            client, csrf, "pay-any", action, headers=False, **body
        )
        assert denied.status_code == 403, (action, denied.text)
        assert denied.json()["detail"]["code"] == "csrf_missing"

    overpay = create_payout(client, csrf, amount_cents=40_000)
    assert overpay.status_code == 422, overpay.text
    assert overpay.json()["detail"]["code"] == "payout_exceeds_due"

    bad_month = create_payout(client, csrf, month="2026-13")
    assert bad_month.status_code == 422, bad_month.text
    assert bad_month.json()["detail"]["code"] == "bad_month"

    zero = create_payout(client, csrf, amount_cents=0)
    assert zero.status_code == 422, zero.text

    bad_status = client.get(
        "/v1/payouts", params={"month": MONTH, "status": "bogus"}
    )
    assert bad_status.status_code == 422, bad_status.text

    bad_format = client.get(
        "/v1/accounting/export", params={"month": MONTH, "format": "pdf"}
    )
    assert bad_format.status_code == 422, bad_format.text

    bad_accrual_month = client.get(
        "/v1/accounting/accruals", params={"month": "2026-13"}
    )
    assert bad_accrual_month.status_code == 422, bad_accrual_month.text


# ---------- изоляция tenant ----------


def test_tenant_isolation_and_audit(client, factory):
    make_developer(factory, participant_id="dev1")
    seed_day(factory)
    seed_rival(factory)
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)
    csrf = api_csrf(client)

    for path, params in (
        ("/v1/accounting/summary", {"project_id": "rival-project"}),
        ("/v1/accounting/accruals", {"project_id": "rival-project"}),
        (
            "/v1/accounting/export",
            {"project_id": "rival-project", "format": "csv"},
        ),
        ("/v1/payouts", {"project_id": "rival-project"}),
    ):
        foreign_project = client.get(path, params=params)
        assert foreign_project.status_code == 404, (path, foreign_project.text)

    foreign_participant = client.get(
        "/v1/accounting/accruals",
        params={"month": MONTH, "participant_id": "rival-dev"},
    )
    assert foreign_participant.status_code == 404, foreign_participant.text
    assert (
        foreign_participant.json()["detail"]["code"] == "participant_not_found"
    )

    foreign_payout = payout_action(client, csrf, "pay-rival", "approve")
    assert foreign_payout.status_code == 404, foreign_payout.text
    assert foreign_payout.json()["detail"]["code"] == "payout_not_found"

    foreign_create_project = create_payout(
        client, csrf, project_id="rival-project"
    )
    assert foreign_create_project.status_code == 404, foreign_create_project.text
    foreign_create_participant = create_payout(
        client, csrf, participant_id="rival-dev"
    )
    assert (
        foreign_create_participant.status_code == 404
    ), foreign_create_participant.text

    incidents = [
        entry
        for entry in audit_entries(factory)
        if entry.action == "incident.cross_tenant_denied"
    ]
    assert {entry.entity for entry in incidents} >= {"projects", "payouts"}
    denied = [
        entry
        for entry in audit_entries(factory)
        if entry.action == "access.denied"
    ]
    assert any(entry.entity == "people" for entry in denied)


def test_paused_participant_read_filter_allowed_and_not_denied(client, factory):
    make_developer(factory, participant_id="dev1")
    add_participant(factory, "dev-paused", display_name="Пауза")
    with factory() as s:
        s.get(models.Participant, "dev-paused").status = "paused"
        s.commit()
    seed_day(
        factory, "d-paused", participant_id="dev-paused", cash_cents=10_000
    )
    seed_payout(factory, "pay-paused", 1_000, participant_id="dev-paused")
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)

    accruals = client.get(
        "/v1/accounting/accruals",
        params={"month": MONTH, "participant_id": "dev-paused"},
    )
    assert accruals.status_code == 200, accruals.text
    assert [row["participant_id"] for row in accruals.json()["rows"]] == [
        "dev-paused"
    ]

    payouts = client.get(
        "/v1/payouts",
        params={"month": MONTH, "participant_id": "dev-paused"},
    )
    assert payouts.status_code == 200, payouts.text
    assert [row["payout_id"] for row in payouts.json()["payouts"]] == [
        "pay-paused"
    ]

    denied = [
        entry
        for entry in audit_entries(factory)
        if entry.action == "access.denied"
        and entry.entity == "people"
        and entry.entity_id == "dev-paused"
    ]
    assert denied == []


def test_me_payments_paused_developer_reads_own(client, factory):
    developer = make_developer(
        factory, participant_id="dev-paused", name="Пауза"
    )
    with factory() as s:
        s.get(models.Participant, "dev-paused").status = "paused"
        s.commit()
    seed_day(
        factory, "d-paused", participant_id="dev-paused", cash_cents=10_000
    )
    login(client, developer.email)

    payments = client.get("/v1/me/payments", params={"month": MONTH})
    assert payments.status_code == 200, payments.text
    assert payments.json()["participant_id"] == "dev-paused"
    assert payments.json()["rows"][0]["participant_id"] == "dev-paused"


# ---------- экспорт ----------


def test_export_csv_and_xlsx(client, factory):
    add_participant(factory, "dev1", display_name="=BAD()", user_id=None)
    add_participant(factory, "dev2", display_name="Яков")
    seed_day(factory, "d1", participant_id="dev1", cash_cents=30_000)
    seed_day(factory, "d2", participant_id="dev2", cash_cents=10_000)
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)

    exported = client.get(
        "/v1/accounting/export", params={"month": MONTH, "format": "csv"}
    )
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    assert exported.headers["cache-control"] == "no-store"
    assert (
        'filename="accounting-2026-11.csv"'
        in exported.headers["content-disposition"]
    )
    assert exported.content.startswith(b"\xef\xbb\xbf")

    text = exported.content.decode("utf-8-sig")
    rows = list(csv.reader(StringIO(text), delimiter=";"))
    assert rows[0] == accounting.EXPORT_HEADERS
    assert "'=BAD()" in {row[2] for row in rows[1:]}

    xlsx = client.get(
        "/v1/accounting/export", params={"month": MONTH, "format": "xlsx"}
    )
    assert xlsx.status_code == 200, xlsx.text
    assert xlsx.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert xlsx.headers["cache-control"] == "no-store"
    assert (
        'filename="accounting-2026-11.xlsx"'
        in xlsx.headers["content-disposition"]
    )
    workbook = load_workbook(BytesIO(xlsx.content))
    sheet = workbook.active
    assert sheet.title == "Выплаты"
    assert [cell.value for cell in sheet[1]] == accounting.EXPORT_HEADERS
    names = {sheet.cell(row=index, column=3).value for index in range(2, 4)}
    assert "'=BAD()" in names
    assert any(
        isinstance(sheet.cell(row=index, column=6).value, (int, float))
        for index in range(2, sheet.max_row + 1)
    )
    workbook.close()

    assert any(
        entry.action == "accounting.export" for entry in audit_entries(factory)
    )


# ---------- /v1/me/payments ----------


def test_me_payments_developer_own_only(client, factory):
    developer = make_developer(factory, participant_id="dev1", name="Первый")
    make_developer(
        factory, participant_id="dev2", email="dev2@example.com", name="Второй"
    )
    seed_day(factory, "d1", participant_id="dev1", cash_cents=30_000)
    seed_day(factory, "d2", participant_id="dev2", cash_cents=20_000)
    seed_payout(factory, "pay-dev1", 10_000, participant_id="dev1")
    seed_payout(factory, "pay-dev2", 5_000, participant_id="dev2")

    login(client, developer.email)
    payments = client.get("/v1/me/payments", params={"month": MONTH})
    assert payments.status_code == 200, payments.text
    body = payments.json()
    assert body["month"] == MONTH
    assert body["participant_id"] == "dev1"
    assert {row["participant_id"] for row in body["rows"]} == {"dev1"}
    assert body["totals"]["cash_accrued_cents"] == 30_000
    assert {row["payout_id"] for row in body["payouts"]} == {"pay-dev1"}
    payout = body["payouts"][0]
    assert set(payout) == {
        "payout_id",
        "project_name",
        "participant_name",
        "month",
        "amount_cents",
        "amount_rub",
        "status",
        "status_label",
        "note",
        "created_at",
        "approved_at",
        "paid_at",
        "cancelled_at",
    }
    for forbidden in ("tenant_id", "created_by", "cancel_reason"):
        assert forbidden not in payout

    lonely = make_role(factory, "developer", email="lonely@example.com")
    login(client, lonely.email)
    empty = client.get("/v1/me/payments", params={"month": MONTH})
    assert empty.status_code == 200, empty.text
    assert empty.json()["participant_id"] is None
    assert empty.json()["rows"] == []
    assert empty.json()["payouts"] == []

    bad_month = client.get("/v1/me/payments", params={"month": "2026-13"})
    assert bad_month.status_code == 422, bad_month.text
    assert bad_month.json()["detail"]["code"] == "bad_month"

    for role in ("director", "lawyer"):
        login(client, make_role(factory, role, email=f"{role}2@example.com").email)
        denied = client.get("/v1/me/payments", params={"month": MONTH})
        assert denied.status_code == 403, (role, denied.text)
        assert denied.json()["detail"]["code"] == "role_denied"


# ---------- неизменность дней ----------


def test_payout_and_export_do_not_touch_day_records(client, factory):
    make_developer(factory, participant_id="dev1")
    seed_day(factory, "d1", participant_id="dev1", cash_cents=30_000)
    seed_day(factory, "d2", participant_id="dev1", cash_cents=10_000)
    seed_adjustment(factory, "d1", delta_cents=10_000)
    director = make_role(factory, "director", email="dir@example.com")
    accountant = make_role(factory, "accountant", email="acc@example.com")

    def snapshot():
        with factory() as s:
            return (
                s.scalar(select(func.count()).select_from(models.DayRecord)),
                s.scalar(select(func.sum(models.DayRecord.amount_cents))),
                s.scalar(select(func.sum(models.DayRecord.cash_cents))),
                s.scalar(select(func.sum(models.DayRecord.paid_seconds))),
                s.scalar(select(func.count()).select_from(models.Adjustment)),
                s.scalar(select(func.sum(models.Adjustment.delta_cents))),
            )

    before = snapshot()

    login(client, director.email)
    csrf = api_csrf(client)
    payout_id = create_payout(client, csrf, amount_cents=10_000).json()["payout"][
        "payout_id"
    ]
    assert payout_action(client, csrf, payout_id, "approve").status_code == 200
    assert payout_action(client, csrf, payout_id, "paid").status_code == 200
    assert (
        client.get(
            "/v1/accounting/export", params={"month": MONTH, "format": "xlsx"}
        ).status_code
        == 200
    )

    login(client, accountant.email)
    csrf = api_csrf(client)
    planned = create_payout(client, csrf, amount_cents=5_000).json()["payout"]
    assert (
        payout_action(
            client,
            csrf,
            planned["payout_id"],
            "cancel",
            json={"reason": "плановая отмена бухгалтером"},
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/v1/accounting/export", params={"month": MONTH, "format": "csv"}
        ).status_code
        == 200
    )

    assert snapshot() == before
