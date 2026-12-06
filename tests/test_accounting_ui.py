"""UI Фазы 5, Task 6: кабинет бухгалтера/директора.

Хелперы входа скопированы из `tests/test_contracts_ui.py`, чтобы не менять
чужой тестовый модуль. Дневные записи и выплаты создаются напрямую через
`factory`, как в `tests/test_accounting_api.py`.
"""
from __future__ import annotations

import re
from decimal import Decimal

from sqlalchemy import select

from partner_server import accounting, auth, models

PASSWORD = "strong-pass-1"
MONTH = "2026-11"
DATE = "2026-11-12"
TZ = "Europe/Moscow"


# ---------- хелперы входа (как в test_contracts_ui.py) ----------


def make_user(
    factory,
    *,
    email: str = "boss@example.com",
    password: str = PASSWORD,
    name: str = "Босс",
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


def api_csrf(client) -> str:
    token = client.cookies.get(auth.CSRF_COOKIE)
    assert token, "CSRF-cookie не установлена"
    return token


def login(
    client,
    email: str = "boss@example.com",
    password: str = PASSWORD,
    *,
    follow: bool = True,
):
    token = csrf_from(client)
    return client.post(
        "/auth/login",
        data={
            "email": email,
            "password": password,
            "csrf_token": token,
            "next": "/app",
        },
        follow_redirects=follow,
    )


# ---------- данные и роли ----------


def make_role(factory, role: str, *, email: str | None = None):
    email = email or f"{role}@example.com"
    user = make_user(factory, email=email, name=role)
    make_membership(factory, user.user_id, role=role)
    return user


def add_participant(
    factory,
    participant_id: str,
    *,
    display_name: str | None = None,
    project_id: str = "partner",
    tenant_id: str = "fonii",
    member: bool = True,
    user_id: str | None = None,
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
        member_id = f"pm-{project_id}-{participant_id}"
        if member and s.get(models.ProjectMember, member_id) is None:
            s.add(
                models.ProjectMember(
                    member_id=member_id,
                    project_id=project_id,
                    participant_id=participant_id,
                    role="developer",
                    created_at=auth.now_iso(),
                )
            )
        s.commit()


def make_developer(
    factory,
    *,
    participant_id: str = "dev1",
    email: str | None = None,
    name: str = "Разработчик",
):
    email = email or f"{participant_id}@example.com"
    user = make_user(factory, email=email, name=name)
    make_membership(factory, user.user_id, role="developer")
    add_participant(
        factory, participant_id, display_name=name, user_id=user.user_id
    )
    return user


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
):
    with factory() as s:
        s.add(
            models.DayRecord(
                day_id=day_id,
                participant_id=participant_id,
                project_id=project_id,
                date=date,
                tz=TZ,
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
                closed=1,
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
                timezone=TZ,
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


def seed_archived_project(factory):
    with factory() as s:
        s.add(
            models.Project(
                project_id="old",
                tenant_id="fonii",
                name="Архивный",
                timezone=TZ,
                archived_at="2026-10-01T00:00:00+00:00",
            )
        )
        s.add(
            models.Participant(
                participant_id="old-dev",
                tenant_id="fonii",
                display_name="Архивный участник",
            )
        )
        s.add(
            models.ProjectMember(
                member_id="pm-old-old-dev",
                project_id="old",
                participant_id="old-dev",
                role="developer",
                created_at=auth.now_iso(),
            )
        )
        s.commit()
    seed_day(
        factory,
        "d-old",
        participant_id="old-dev",
        project_id="old",
        cash_cents=30_000,
    )


def payout_rows(factory):
    with factory() as s:
        return list(
            s.scalars(
                select(models.Payout).order_by(models.Payout.created_at)
            ).all()
        )


def payout_status(factory, payout_id: str) -> str:
    with factory() as s:
        return s.get(models.Payout, payout_id).status


def create_payout_form(
    client,
    csrf: str,
    *,
    project_id: str = "partner",
    participant_id: str = "dev1",
    month: str = MONTH,
    amount_rub: str = "100",
    note: str = "",
    follow: bool = False,
):
    return client.post(
        "/app/accounting/payouts",
        data={
            "csrf_token": csrf,
            "project_id": project_id,
            "participant_id": participant_id,
            "month": month,
            "amount_rub": amount_rub,
            "note": note,
        },
        follow_redirects=follow,
    )


def payout_action(
    client,
    csrf: str,
    payout_id: str,
    action: str,
    *,
    month: str = MONTH,
    project_id: str = "partner",
    reason: str = "причина отмены",
    follow: bool = False,
):
    return client.post(
        f"/app/accounting/payouts/{payout_id}/{action}",
        data={
            "csrf_token": csrf,
            "month": month,
            "project_id": project_id,
            "reason": reason,
        },
        follow_redirects=follow,
    )


# ---------- роли ----------


def test_accounting_roles_allow_and_deny(client, factory):
    seed_day(factory)
    for role in ("accountant", "director", "company_admin"):
        login(client, make_role(factory, role).email)
        page = client.get(
            f"/app/accounting?month={MONTH}&project_id=partner"
        )
        assert page.status_code == 200, page.text
        assert "Бухгалтерия" in page.text

    for role in ("developer", "lawyer"):
        login(client, make_role(factory, role).email)
        page = client.get(f"/app/accounting?month={MONTH}")
        assert page.status_code == 403, page.text
        assert page.json()["detail"]["code"] == "role_denied"


def test_month_defaults_via_accounting_default(
    client, factory, monkeypatch
):
    seed_day(factory)
    monkeypatch.setattr(
        accounting, "default_month", lambda db, project_id=None: MONTH
    )
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)
    page = client.get("/app/accounting?project_id=partner")
    assert page.status_code == 200, page.text
    assert f'value="{MONTH}" selected' in page.text
    assert "300 ₽" in page.text


def test_cross_tenant_project_filter_denied_and_audited(client, factory):
    seed_rival(factory)
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)
    page = client.get(
        f"/app/accounting?month={MONTH}&project_id=rival-project"
    )
    assert page.status_code == 404, page.text
    with factory() as s:
        actions = [
            entry.action for entry in s.scalars(select(models.AuditLog)).all()
        ]
    assert "incident.cross_tenant_denied" in actions


def test_cross_tenant_payout_action_denied_and_audited(client, factory):
    seed_rival(factory)
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)
    page = payout_action(
        client, api_csrf(client), "pay-rival", "approve"
    )
    assert page.status_code == 404, page.text
    with factory() as s:
        actions = [
            entry.action for entry in s.scalars(select(models.AuditLog)).all()
        ]
    assert "incident.cross_tenant_denied" in actions


# ---------- страница ----------


def test_summary_filter_table_and_project_link(client, factory):
    make_developer(factory, participant_id="dev1", name="Разработчик")
    seed_day(factory)
    director = make_role(factory, "director", email="dir@example.com")

    login(client, director.email)
    page = client.get(f"/app/accounting?month={MONTH}&project_id=partner")
    assert page.status_code == 200, page.text
    for label in (
        "Денежная часть",
        "Начислено всего",
        "Выплачено",
        "К выплате",
        "Доступно",
    ):
        assert label in page.text
    assert 'name="month"' in page.text
    assert 'name="project_id"' in page.text
    assert "Партнер" in page.text
    assert "Разработчик" in page.text
    card = re.search(
        r'<p class="stat__label">Денежная часть</p>\s*'
        r'<p class="stat__value">([^<]+)</p>',
        page.text,
    )
    assert card is not None
    assert card.group(1).strip() == "300 ₽"
    assert "1 000 ₽" not in card.group(0)

    project_page = client.get(f"/app/projects/partner?month={MONTH}")
    assert project_page.status_code == 200, project_page.text
    assert (
        "/app/accounting?project_id=partner&month=" + MONTH
        in project_page.text
    )


def test_accountant_page_has_no_project_links(client, factory):
    make_developer(factory, participant_id="dev1", name="Разработчик")
    seed_day(factory)
    accountant = make_role(factory, "accountant", email="acc@example.com")
    login(client, accountant.email)
    page = client.get(f"/app/accounting?month={MONTH}&project_id=partner")
    assert page.status_code == 200, page.text
    assert "/app/projects/" not in page.text


# ---------- жизненный цикл выплаты ----------


def test_payout_lifecycle_and_role_buttons(client, factory):
    make_developer(factory, participant_id="dev1", name="Разработчик")
    seed_day(factory)
    accountant = make_role(factory, "accountant", email="acc@example.com")
    director = make_role(factory, "director", email="dir@example.com")

    login(client, accountant.email)
    created = create_payout_form(client, api_csrf(client))
    assert created.status_code == 303, created.text
    rows = payout_rows(factory)
    assert len(rows) == 1 and rows[0].status == "planned"
    payout_id = rows[0].payout_id

    page = client.get(f"/app/accounting?month={MONTH}&project_id=partner")
    assert "Запланирована" in page.text
    assert (
        f'action="/app/accounting/payouts/{payout_id}/approve"'
        not in page.text
    )
    assert (
        f'action="/app/accounting/payouts/{payout_id}/paid"'
        not in page.text
    )
    assert (
        f'action="/app/accounting/payouts/{payout_id}/cancel"'
        in page.text
    )

    login(client, director.email)
    csrf = api_csrf(client)
    approved = payout_action(client, csrf, payout_id, "approve")
    assert approved.status_code == 303, approved.text
    assert payout_status(factory, payout_id) == "approved"
    page = client.get(f"/app/accounting?month={MONTH}&project_id=partner")
    assert "Утверждена" in page.text

    paid = payout_action(client, csrf, payout_id, "paid")
    assert paid.status_code == 303, paid.text
    assert payout_status(factory, payout_id) == "paid"
    page = client.get(f"/app/accounting?month={MONTH}&project_id=partner")
    assert "Выплачена" in page.text


# ---------- отмена ----------


def test_cancel_rules(client, factory):
    make_developer(factory, participant_id="dev1", name="Разработчик")
    seed_day(factory)
    accountant = make_role(factory, "accountant", email="acc@example.com")
    director = make_role(factory, "director", email="dir@example.com")

    login(client, accountant.email)
    csrf = api_csrf(client)
    assert create_payout_form(client, csrf).status_code == 303
    planned = payout_rows(factory)[0].payout_id
    cancelled = payout_action(client, csrf, planned, "cancel")
    assert cancelled.status_code == 303, cancelled.text
    assert payout_status(factory, planned) == "cancelled"

    assert create_payout_form(client, csrf).status_code == 303
    approved_id = payout_rows(factory)[-1].payout_id
    login(client, director.email)
    director_csrf = api_csrf(client)
    assert (
        payout_action(client, director_csrf, approved_id, "approve").status_code
        == 303
    )

    login(client, accountant.email)
    denied = payout_action(client, api_csrf(client), approved_id, "cancel")
    assert denied.status_code == 403, denied.text
    assert "только запланированные" in denied.text
    assert payout_status(factory, approved_id) == "approved"

    login(client, director.email)
    manager_cancel = payout_action(
        client, api_csrf(client), approved_id, "cancel"
    )
    assert manager_cancel.status_code == 303, manager_cancel.text
    assert payout_status(factory, approved_id) == "cancelled"


# ---------- ошибки создания ----------


def test_create_errors_render_status_and_message(client, factory):
    make_developer(factory, participant_id="dev1", name="Разработчик")
    seed_day(factory, "d1", cash_cents=30_000)
    make_developer(
        factory, participant_id="dev2", email="dev2@example.com", name="Второй"
    )
    seed_day(
        factory,
        "d2",
        participant_id="dev2",
        cash_cents=0,
        amount_cents=100_000,
    )
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)
    csrf = api_csrf(client)

    overpay = create_payout_form(client, csrf, amount_rub="1000")
    assert overpay.status_code == 422, overpay.text
    assert "превышает доступное" in overpay.text

    zero = create_payout_form(
        client,
        csrf,
        participant_id="dev2",
        amount_rub="1",
    )
    assert zero.status_code == 422, zero.text
    assert "нет денежных начислений" in zero.text

    huge = create_payout_form(client, csrf, amount_rub="9e28")
    assert huge.status_code == 422, huge.text
    assert "Сумма выплаты" in huge.text
    assert payout_rows(factory) == []

    huge_exp = create_payout_form(client, csrf, amount_rub="9e999999")
    assert huge_exp.status_code == 422, huge_exp.text
    assert "Сумма выплаты" in huge_exp.text
    assert payout_rows(factory) == []


# ---------- XSS и архив ----------


def test_participant_name_escaped_and_archived_form_disabled(
    client, factory
):
    script = "<script>alert(1)</script>"
    make_developer(factory, participant_id="dev1", name=script)
    seed_day(factory)
    seed_archived_project(factory)
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)

    page = client.get(f"/app/accounting?month={MONTH}&project_id=partner")
    assert page.status_code == 200, page.text
    assert script not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text

    archived = client.get(f"/app/accounting?month={MONTH}&project_id=old")
    assert archived.status_code == 200, archived.text
    assert "Проект в архиве" in archived.text
    assert "disabled" in archived.text
    assert "Архивный участник" in archived.text
    assert "Архивный (архив)" in archived.text
    assert 'value="old" selected' in archived.text

    before = len(payout_rows(factory))
    blocked = create_payout_form(
        client,
        api_csrf(client),
        project_id="old",
        participant_id="old-dev",
    )
    assert blocked.status_code == 409, blocked.text
    assert "Проект в архиве" in blocked.text
    assert len(payout_rows(factory)) == before


def test_to_cents_rounds_half_up():
    from partner_server.app_routes import _to_cents

    assert _to_cents("0.999") == 100
    assert _to_cents("0.001") == 0
    assert _to_cents("9e28") == 0
    assert _to_cents("9e999999") == 0


# ---------- экспорт ----------


def test_export_links_present(client, factory):
    seed_day(factory)
    director = make_role(factory, "director", email="dir@example.com")
    login(client, director.email)
    page = client.get(f"/app/accounting?month={MONTH}&project_id=partner")
    assert page.status_code == 200, page.text
    assert "format=csv" in page.text
    assert "format=xlsx" in page.text
    assert f"month={MONTH}" in page.text
    assert "project_id=partner" in page.text


# ---------- выплаты разработчика (Task 7) ----------


def seed_payout(
    factory,
    payout_id: str,
    *,
    participant_id: str = "dev1",
    project_id: str = "partner",
    tenant_id: str = "fonii",
    month: str = MONTH,
    amount_cents: int = 10_000,
    status: str = "planned",
    note: str = "",
    created_at: str = "2026-11-20T10:00:00+00:00",
    paid_at: str | None = None,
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
                note=note,
                created_by="user:test",
                created_at=created_at,
                paid_at=paid_at,
                paid_by="user:test" if paid_at else None,
            )
        )
        s.commit()


def test_developer_payments_nav_and_page(client, factory):
    developer = make_developer(
        factory, participant_id="dev1", name="Разработчик"
    )
    seed_day(factory)
    seed_payout(
        factory,
        "pay-own",
        amount_cents=12_000,
        status="paid",
        note="за ноябрь",
        paid_at="2026-11-25T12:00:00+00:00",
    )
    login(client, developer.email)
    page = client.get(f"/app/payments?month={MONTH}")
    assert page.status_code == 200, page.text
    assert 'href="/app/payments"' in page.text
    assert ">Выплаты</a>" in page.text
    assert "300 ₽" in page.text
    assert "120 ₽" in page.text
    assert "180 ₽" in page.text
    assert "Выплачена" in page.text
    assert "за ноябрь" in page.text
    assert 'name="month"' in page.text
    assert f'value="{MONTH}" selected' in page.text


def test_developer_payments_only_own_rows(client, factory):
    developer = make_developer(
        factory, participant_id="dev1", name="Разработчик"
    )
    make_developer(
        factory,
        participant_id="dev2",
        email="dev2@example.com",
        name="Другой",
    )
    seed_day(factory, "d-own", cash_cents=30_000)
    seed_day(
        factory,
        "d-other",
        participant_id="dev2",
        cash_cents=70_000,
        amount_cents=200_000,
    )
    seed_payout(factory, "pay-own", amount_cents=10_000, note="своя")
    seed_payout(
        factory,
        "pay-other",
        participant_id="dev2",
        amount_cents=90_000,
        note="чужая",
    )
    seed_rival(factory)
    login(client, developer.email)
    page = client.get(f"/app/payments?month={MONTH}")
    assert page.status_code == 200, page.text
    assert "300 ₽" in page.text
    assert "100 ₽" in page.text
    assert "700 ₽" not in page.text
    assert "900 ₽" not in page.text
    assert "своя" in page.text
    assert "чужая" not in page.text
    assert "Другой" not in page.text
    assert "Чужой участник" not in page.text


def test_developer_payments_role_denied(client, factory):
    seed_day(factory)
    for role in ("company_admin", "director", "lawyer", "accountant"):
        login(client, make_role(factory, role).email)
        page = client.get(f"/app/payments?month={MONTH}")
        assert page.status_code == 403, page.text
        assert page.json()["detail"]["code"] == "role_denied"


def test_superadmin_payments_section_preserved(client, factory):
    superadmin = make_user(
        factory,
        email="root@example.com",
        name="Платформа",
        superadmin=True,
    )
    login(client, superadmin.email)
    page = client.get("/app/payments")
    assert page.status_code == 200, page.text
    assert "Платежи" in page.text


def test_developer_payments_empty_state(client, factory):
    developer = make_developer(
        factory, participant_id="dev1", name="Разработчик"
    )
    login(client, developer.email)
    page = client.get(f"/app/payments?month={MONTH}")
    assert page.status_code == 200, page.text
    assert "нет начислений" in page.text
    assert "Выплат" in page.text

    participantless = make_user(
        factory, email="no-part@example.com", name="Без участника"
    )
    make_membership(factory, participantless.user_id, role="developer")
    login(client, participantless.email)
    page = client.get(f"/app/payments?month={MONTH}")
    assert page.status_code == 200, page.text
    assert "нет начислений" in page.text


def test_developer_payments_month_filter_and_bad_month(client, factory):
    developer = make_developer(
        factory, participant_id="dev1", name="Разработчик"
    )
    seed_day(factory)
    login(client, developer.email)

    other_month = client.get("/app/payments?month=2026-10")
    assert other_month.status_code == 200, other_month.text
    assert 'value="2026-10" selected' in other_month.text
    assert "300 ₽" not in other_month.text

    bad = client.get("/app/payments?month=2026-13")
    assert bad.status_code == 400, bad.text
    assert bad.json()["detail"]["code"] == "bad_month"


def test_developer_payments_month_defaults_via_accounting(
    client, factory, monkeypatch
):
    developer = make_developer(
        factory, participant_id="dev1", name="Разработчик"
    )
    seed_day(factory)
    monkeypatch.setattr(
        accounting, "default_month", lambda db, project_id=None: MONTH
    )
    login(client, developer.email)
    page = client.get("/app/payments")
    assert page.status_code == 200, page.text
    assert f'value="{MONTH}" selected' in page.text
    assert "300 ₽" in page.text


def test_developer_payments_hide_rate_valuation_vmax(client, factory):
    developer = make_developer(
        factory, participant_id="dev1", name="Разработчик"
    )
    seed_day(factory)
    seed_payout(factory, "pay-own", amount_cents=10_000)
    login(client, developer.email)
    page = client.get(f"/app/payments?month={MONTH}")
    assert page.status_code == 200, page.text
    for forbidden in ("Ставка", "Оценка", "Vmax"):
        assert forbidden not in page.text
    assert "/v1/accounting/export" not in page.text
    assert "/app/accounting/payouts" not in page.text


def test_developer_payments_xss_escaped(client, factory):
    script = "<script>alert(1)</script>"
    developer = make_developer(
        factory, participant_id="dev1", name=script
    )
    with factory() as s:
        s.get(models.Project, "partner").name = script
        s.commit()
    seed_day(factory)
    seed_payout(factory, "pay-xss", note=script)
    login(client, developer.email)
    page = client.get(f"/app/payments?month={MONTH}")
    assert page.status_code == 200, page.text
    assert script not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
