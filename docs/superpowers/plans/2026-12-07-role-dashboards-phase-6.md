# Phase 6: Суперадмин, тарифы и лицензии — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Дать владельцу платформы кабинет `/app/companies|plans|payments|licenses|usage|audit` и API `/v1/admin/*`: компании, тарифы, подписки, счета, платежи, выпуск/продление/отзыв лицензий, использование и аудит; ключ лицензии показывается один раз, в БД хранится только fingerprint.

**Architecture:** Новый доменный модуль `platform_admin.py` (модели, статусы, CRUD, лицензии, агрегаты) отделяет платформенные `payments` (tenant → вендор) от Phase 5 `payouts` (tenant → участники). Cookie-JSON API — `admin_api.py` (`/v1/admin/*`), HTML — `admin_routes.py` (`/app/companies*`, `/app/plans`, `/app/payments`, `/app/licenses`, `/app/usage`, `/app/audit`). Доступ — только `users.is_superadmin`, без членства в tenant; CSRF и аудит на всех мутациях. Runtime-гейт `licensing.ensure_can_close`/`service.close_day` не меняется: БД-реестр лицензий — учёт выдачи, а не замена env-ключу.

**Tech Stack:** Python 3.10+, FastAPI, SQLAlchemy 2, Alembic, Jinja2 + HTMX/Alpine, SQLite/PostgreSQL, pytest, ruff.

**Spec:** `docs/superpowers/plans/2026-12-01-role-dashboards.md` (§4.1, §5, §6, Phase 6), `docs/10-gtm/licensing-pricing.md`, `docs/03-architecture/data-model.md`, `apps/partner_server/licensing.py`, ADR-0018.

## Global Constraints

- Платформенные `payments` — деньги **tenant → вендор**; Phase 5 `payouts` — **tenant → участники**. Таблицы, роуты, UI и тесты не смешивать.
- Доступ к `/v1/admin/*` и админ-страницам — только `context.is_superadmin`; tenant-роли получают 403 + аудит `access.denied`; superadmin не требует `company_roles` и активного tenant.
- Все cookie-мутации — CSRF (`X-CSRF-Token` JSON, `csrf_token` формы). Все мутации — в `audit_logs` с actor `user:<id>`.
- `plans`: статусы `active|archived`; период `month|once`; суммы — копейки. Тарифы не хардкодятся в коде и не сидятся автоматически.
- `subscriptions`: статусы `active|past_due|cancelled`; смена тарифа отменяет прежнюю активную подписку и создаёт новую; `amount_cents` — снапшот цены на момент подписки.
- `invoices`: статусы `issued|paid|void`; «просрочен» — вычисляемое состояние (`issued` + `due_at < today`), не запись. Оплата создаёт `payments` и переводит счёт в `paid`; повторная оплата/void оплаченного — 409.
- `payments`: статусы `recorded|refunded`; в Phase 6 создаётся только `recorded`.
- `licenses`: issuance append-only; статус записи `active|revoked`; отображаемое состояние `active|grace|expired|revoked` вычисляется из `expires_at` + `grace_days`. Полный ключ и секрет возвращаются только в ответе на POST выпуска/продления; GET/UI после перезагрузки показывают только fingerprint.
- Ключ подписывается существующим `PARTNER_LICENSE_SECRET` через `licensing.issue_key`; секрет в БД не хранится. Если секрет пуст — 409 `license_secret_missing`.
- `tenants.status` ∈ `active|suspended|archived`; `tenants.plan_id` — текущий тариф (nullable), синхронизируется с активной подпиской.
- Tenant isolation: админ видит все tenant; обычные tenant-пользователи не видят `/v1/admin/*` и чужие компании.
- Миграция `0016` идемпотентна; `0001` создаёт актуальную ORM-схему на чистой БД; `alembic check` без drift.
- Не трогать manuals/README/CI/build-скрипты (`docs/09-delivery`, `docs/11-manuals`, `tools/build_manuals.py`, `tests/test_manuals.py`).
- Перед стартом: worktree `partner-phase-6`, ветка `feature/role-dashboards-phase-6`, базовый `pytest` зелёный.

## Review Focus

1. **Ключ один раз:** POST выпуска возвращает `key`/`secret`; повторный GET карточки/списка не содержит ни ключа, ни секрета; в БД только sha256 fingerprints.
2. **Платёж ≠ выплата:** оплата счёта создаёт `platform payments`, не `payouts`; закрытые дни, начисления и выплаты Phase 5 не меняются.
3. **Права:** tenant-роли (company_admin/director/developer/lawyer/accountant) получают 403 на `/v1/admin/*` и админ-страницах; superadmin без tenant работает.
4. **Идемпотентность/конфликты:** повторная оплата счёта, void оплаченного, повторный revoke, повторный код тарифа — 409 без частичных записей.
5. **Лицензия и runtime:** записи лицензий не меняют `settings.license_key/secret`; существующий гейт `close_day` (demo/active/grace разрешают, invalid/expired блокируют) остаётся зелёным.

---

## File Structure

**Создать:**
- `apps/partner_server/platform_admin.py` — модели-статусы, планы, tenant, подписки, счета, платежи, лицензии, агрегаты, сериализация.
- `apps/partner_server/admin_api.py` — `/v1/admin/*` (cookie + CSRF + superadmin).
- `apps/partner_server/admin_routes.py` — HTML-страницы платформы и формы.
- `apps/partner_server/templates/companies.html` — список компаний и создание.
- `apps/partner_server/templates/company.html` — карточка компании: подписка, счета, лицензии, пользователи.
- `apps/partner_server/templates/plans.html` — тарифы: список, создание, архивация.
- `apps/partner_server/templates/admin_payments.html` — все счета и платежи.
- `apps/partner_server/templates/licenses.html` — реестр лицензий.
- `apps/partner_server/templates/usage.html` — использование по компаниям.
- `apps/partner_server/templates/audit.html` — аудит платформы.
- `migrations/versions/0016_platform_admin.py` — таблицы `plans/subscriptions/invoices/payments/licenses`, колонки `tenants.status/plan_id`.
- `tests/test_platform_admin.py` — домен/статусы/лицензии/агрегаты.
- `tests/test_admin_api.py` — API/права/CSRF/ключа один раз.
- `tests/test_admin_ui.py` — страницы/формы/ключ один раз/просрочка.
- `tests/test_migrations_phase6.py` — create/downgrade/recreate.

**Изменить:**
- `apps/partner_server/models.py` — `Plan`, `Subscription`, `Invoice`, `Payment`, `License`; `Tenant.status/plan_id`.
- `apps/partner_server/main.py` — include `admin_api_router`, `admin_router` до `app_router`.
- `apps/partner_server/app_routes.py` — `/app/payments` для superadmin делегирует в `admin_routes.payments_page`; обзор superadmin берёт `platform_admin.overview`.
- `apps/partner_server/auth.py` — без изменений навигации (пункты уже есть); при необходимости заголовки разделов.
- `apps/partner_server/config.py` — без новых env: используется `license_secret`.
- `tools/openapi_digest.py` — tag `admin`.
- `docs/03-architecture/adr/ADR-0030-platform-admin-licenses.md` — решение.
- `docs/03-architecture/adr/README.md`, `overview.md`, `data-model.md`, `api-reference.md` (generated), `docs/04-security/threat-model.md`, `docs/05-process/backlog.md`, `CHANGELOG.md`.

---

### Task 1: Схема Phase 6 и миграция `0016`

**Files:**
- Modify: `apps/partner_server/models.py`
- Create: `migrations/versions/0016_platform_admin.py`
- Test: `tests/test_platform_admin.py`, `tests/test_migrations_phase6.py`

**Interfaces:**
- Produces: `models.Plan`, `models.Subscription`, `models.Invoice`, `models.Payment`, `models.License`; `models.Tenant.status`, `models.Tenant.plan_id`.
- Produces: `platform_admin.PLAN_STATUSES`, `PLAN_PERIODS`, `SUBSCRIPTION_STATUSES`, `INVOICE_STATUSES`, `PAYMENT_STATUSES`, `LICENSE_STATUSES`, `LICENSE_EDITIONS`, `AdminError`, `invoice_display_status(invoice, today=None)`, `license_state(license, today=None)`.

- [ ] **Step 1: Написать падающие тесты моделей/статусов**

```python
from partner_server import models, platform_admin


def test_plan_defaults_and_constraints(factory):
    with factory() as s:
        plan = models.Plan(
            plan_id="plan-basic", code="basic", name="Базовый",
            price_cents=3_000_000, period="month", max_projects=1,
            max_people=10, features_json={"legal": True},
            status="active", created_at="2026-12-07T00:00:00+00:00",
        )
        s.add(plan); s.commit()
        assert s.get(models.Plan, "plan-basic").status == "active"


def test_license_state_is_computed():
    lic = models.License(
        license_id="lic-1", tenant_id="fonii", edition="pro",
        key_fingerprint="a" * 64, secret_fingerprint="b" * 64,
        issued_at="2026-01-01T00:00:00+00:00", expires_at="2026-12-31",
        grace_days=14, status="active", created_by="user:u1",
    )
    assert platform_admin.license_state(lic, today=date(2026, 12, 1))["state"] == "active"
    assert platform_admin.license_state(lic, today=date(2027, 1, 5))["state"] == "grace"
    assert platform_admin.license_state(lic, today=date(2027, 2, 1))["state"] == "expired"
    lic.status = "revoked"
    assert platform_admin.license_state(lic, today=date(2026, 12, 1))["state"] == "revoked"
```

- [ ] **Step 2: Run → FAIL**

`pytest tests/test_platform_admin.py -q` → `ImportError`/`AttributeError`.

- [ ] **Step 3: Добавить модели**

`models.Plan` (`plans`): `plan_id` PK; `code` unique; `name`; `price_cents` `Integer >=0` (`ck_plans_price`); `period` check `month|once` (`ck_plans_period`); `max_projects`/`max_people` nullable Integer; `features_json` JSON default dict; `status` check `active|archived` default `active` (`ck_plans_status`); `created_at`/`updated_at`/`created_by`. Индекс `(status, code)`.

`models.Subscription` (`subscriptions`): `subscription_id` PK; `tenant_id` FK `tenants`; `plan_id` FK `plans`; `status` check `active|past_due|cancelled` (`ck_subscriptions_status`); `period_start`/`period_end` `String(10)`; `seats` Integer `>=1` (`ck_subscriptions_seats`); `amount_cents` Integer `>=0` (`ck_subscriptions_amount`); `created_at`/`updated_at`/`created_by`; индексы `(tenant_id, status)`, `(tenant_id, period_end)`.

`models.Invoice` (`invoices`): `invoice_id` PK; `tenant_id` FK; `subscription_id` nullable FK; `number` unique; `amount_cents` Integer `>0` (`ck_invoices_amount`); `status` check `issued|paid|void` (`ck_invoices_status`); `issued_at`/`due_at` `String(10)`; `paid_at` nullable `String(32)`; `created_at`/`created_by`; индексы `(tenant_id, status)`, `(status, due_at)`.

`models.Payment` (`payments`): `payment_id` PK; `tenant_id` FK; `invoice_id` FK; `amount_cents` Integer `>0` (`ck_payments_amount`); `status` check `recorded|refunded` (`ck_payments_status`); `paid_at` `String(32)`; `method`/`reference` `String`; `comment` Text default ""; `created_at`/`created_by`; индексы `(tenant_id, paid_at)`, `(invoice_id)`.

`models.License` (`licenses`): `license_id` PK; `tenant_id` FK; `edition` `String(32)`; `key_fingerprint` unique `String(64)`; `secret_fingerprint` `String(64)`; `issued_at`/`expires_at`; `grace_days` Integer default 14; `status` check `active|revoked` (`ck_licenses_status`); `revoked_at`/`revoke_reason`; `created_by`; индексы `(tenant_id, issued_at)`, `(tenant_id, status)`.

`models.Tenant`: add `status` `String(16)` check `active|suspended|archived` default `active` (`ck_tenants_status`), `plan_id` nullable FK `plans`.

- [ ] **Step 4: `platform_admin.py` константы и чистые функции**

```python
PLAN_STATUSES = ("active", "archived")
PLAN_PERIODS = ("month", "once")
SUBSCRIPTION_STATUSES = ("active", "past_due", "cancelled")
INVOICE_STATUSES = ("issued", "paid", "void")
PAYMENT_STATUSES = ("recorded", "refunded")
LICENSE_STATUSES = ("active", "revoked")
LICENSE_EDITIONS = ("basic", "pro", "pilot")

class AdminError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status

def invoice_display_status(invoice, today=None) -> str: ...
def license_state(license, today=None) -> dict: ...
```

`invoice_display_status`: `paid|void` → as is; `issued` + `due_at < today` → `"overdue"`; иначе `"issued"`.
`license_state`: `revoked` → `{"state": "revoked", "days_left": None}`; иначе `days_left = (expires - today).days`; `>=0` active, `> -grace_days` grace, иначе expired.

- [ ] **Step 5: Миграция `0016_platform_admin`**

`revision="0016_platform_admin"`, `down_revision="0015_payouts"`. Идемпотентные helpers `_tables/_columns/_indexes`; создать 5 таблиц и индексы; добавить `tenants.status` (server_default `active`) и `tenants.plan_id`; для SQLite использовать `op.batch_alter_table("tenants")` при добавлении FK. Downgrade: удалить индексы/таблицы в обратном порядке; удалить колонки `tenants.status/plan_id` (batch).

- [ ] **Step 6: Тест миграции**

`tests/test_migrations_phase6.py`: на чистой БД upgrade head → таблицы есть; удалить новые таблицы, откатить `alembic_version` до `0015_payouts`, upgrade → create-ветка; проверить колонки/индексы/checks; downgrade до `0015_payouts` → таблиц/колонок нет; повторный upgrade.

- [ ] **Step 7: Проверки и commit**

`pytest tests/test_platform_admin.py tests/test_migrations_phase6.py -q`, `alembic upgrade head`, `alembic check`, `ruff check .`; commit `feat(admin): platform schema and license state [agent]`.

---

### Task 2: Тарифы, компании и подписки

**Files:**
- Modify: `apps/partner_server/platform_admin.py`
- Test: `tests/test_platform_admin.py`

**Interfaces:**
- Produces:
  - `create_plan(db, *, code, name, price_cents, period, max_projects, max_people, features, actor) -> models.Plan`
  - `update_plan(db, plan, *, name=None, price_cents=None, period=None, max_projects=None, max_people=None, features=None, actor) -> models.Plan`
  - `archive_plan(db, plan, *, actor) -> models.Plan`
  - `list_plans(db, *, include_archived=False) -> list[models.Plan]`
  - `create_tenant(db, *, tenant_id, name, status="active", actor) -> models.Tenant`
  - `update_tenant(db, tenant, *, name=None, status=None, actor) -> models.Tenant`
  - `list_tenants(db, *, status=None, q="") -> list[models.Tenant]`
  - `set_subscription(db, *, tenant_id, plan_id, period_start, period_end, seats, actor) -> models.Subscription`
  - `cancel_subscription(db, subscription, *, actor) -> models.Subscription`
  - `list_subscriptions(db, *, tenant_id=None, status=None) -> list[models.Subscription]`
  - `serialize_plan(plan) -> dict`, `serialize_tenant(db, tenant) -> dict`, `serialize_subscription(db, subscription) -> dict`

- [ ] **Step 1: Падающие тесты**

```python
def test_plan_crud_and_archive(factory):
    # create basic; duplicate code -> AdminError plan_code_conflict 409
    # update price/name; archive; create subscription on archived -> 409


def test_tenant_crud_and_status(factory):
    # create tenant "acme"; duplicate -> 409; update name/status; q filter; status filter


def test_subscription_replaces_active_and_syncs_tenant(factory):
    # plan A -> subscription active, tenant.plan_id=A
    # plan B -> old cancelled, new active, tenant.plan_id=B, history 2 rows
    # cancel -> tenant.plan_id cleared
```

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `create_plan`: validate `code` `^[a-z0-9][a-z0-9_-]{1,31}$`, unique; `price_cents >= 0`; `period`; `max_*` nullable non-negative; `features` dict; status active; audit `admin.plan.created`; commit.
- `update_plan`: only provided fields; audit `admin.plan.updated` old/new; commit.
- `archive_plan`: active → archived; audit; commit. Не запрещать архивацию с активными подписками (они живут до конца периода), но новые подписки на archived — 409 `plan_archived`.
- `create_tenant`: validate tenant_id `^[a-z0-9][a-z0-9_-]{1,63}$`, unique; status; audit `admin.tenant.created`; commit.
- `update_tenant`: name/status; audit `admin.tenant.updated`; commit.
- `list_tenants`: order `name, tenant_id`; `q` case-insensitive substring по name/tenant_id.
- `set_subscription`: tenant/plan exist; plan active; dates `YYYY-MM-DD`, `period_end >= period_start`; seats >=1; cancel current active subscriptions (`status="cancelled"`), create new active with `amount_cents=plan.price_cents`; `tenant.plan_id=plan.plan_id`; audit `admin.subscription.saved`; commit.
- `cancel_subscription`: active → cancelled; if tenant.plan_id matches plan, clear; audit; commit.
- `serialize_tenant`: id/name/status/plan_id, active subscription, counts (projects/people), license state; no money leakage beyond plan price.
- `serialize_subscription`: id/tenant/plan/status/period/seats/amount.

- [ ] **Step 4: Проверки и commit**

`pytest tests/test_platform_admin.py -q`, `ruff check .`; commit `feat(admin): plans, companies and subscriptions [agent]`.

---

### Task 3: Счета и платежи

**Files:**
- Modify: `apps/partner_server/platform_admin.py`
- Test: `tests/test_platform_admin.py`

**Interfaces:**
- Produces:
  - `create_invoice(db, *, tenant_id, subscription_id=None, amount_cents=None, due_at, actor) -> models.Invoice`
  - `mark_invoice_paid(db, invoice, *, method, reference, comment, actor) -> tuple[models.Invoice, models.Payment]`
  - `void_invoice(db, invoice, *, reason, actor) -> models.Invoice`
  - `list_invoices(db, *, tenant_id=None, status=None) -> list[models.Invoice]`
  - `list_payments(db, *, tenant_id=None) -> list[models.Payment]`
  - `serialize_invoice(db, invoice) -> dict`, `serialize_payment(db, payment) -> dict`

- [ ] **Step 1: Падающие тесты**

```python
def test_invoice_create_and_number(factory):
    # create invoice 30000_00 due today+7; number starts "INV-"; issued; audit


def test_mark_paid_creates_platform_payment_and_audit(factory):
    # pay -> invoice paid, paid_at, one Payment recorded, amount equal
    # second pay -> 409 invoice_not_payable; no second payment


def test_void_rules_and_overdue_display(factory):
    # void issued -> void; void paid -> 409
    # issued due yesterday -> display "overdue"
```

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `create_invoice`: tenant exists; if subscription_id — belongs to tenant; amount default subscription.amount_cents; `amount > 0`; `due_at` date; number `INV-{YYYYMM}-{uuid4().hex[:6].upper()}` unique; status issued; audit `admin.invoice.created`; commit.
- `mark_invoice_paid`: only `issued`; create Payment `amount_cents=invoice.amount_cents`, status recorded, `paid_at=now_iso()`; invoice.status paid/paid_at; audit `admin.invoice.paid` + `admin.payment.recorded`; commit; return both.
- `void_invoice`: only `issued`; reason 5..1000; status void; audit; commit.
- `list_invoices`: order `issued_at desc, invoice_id desc`; filter; attach display_status in serializer.
- `list_payments`: order `paid_at desc`; filter.
- `serialize_invoice`: number/amount/status/display_status/issued/due/paid, tenant name, subscription/plan names.
- `serialize_payment`: amount/status/paid_at/method/reference/comment, invoice number, tenant name.

- [ ] **Step 4: Проверки и commit**

`pytest tests/test_platform_admin.py -q`, `ruff check .`; commit `feat(admin): invoices and platform payments [agent]`.

---

### Task 4: Лицензии: выпуск, продление, отзыв

**Files:**
- Modify: `apps/partner_server/platform_admin.py`
- Test: `tests/test_platform_admin.py`

**Interfaces:**
- Produces:
  - `issue_license(db, *, tenant_id, edition, expires_at, actor) -> tuple[models.License, str, str]` (license, key, secret)
  - `renew_license(db, license, *, expires_at, actor) -> tuple[models.License, str, str]`
  - `revoke_license(db, license, *, reason, actor) -> models.License`
  - `list_licenses(db, *, tenant_id=None, state=None) -> list[models.License]`
  - `current_license(db, tenant_id) -> models.License | None`
  - `serialize_license(db, license) -> dict` — без `key`/`secret`, только fingerprint.

- [ ] **Step 1: Падающие тесты**

```python
def test_issue_license_returns_key_once_and_stores_fingerprints(factory, monkeypatch):
    # settings.license_secret = "test-secret"
    # issue -> key starts PARTNER.<tenant>.pro., secret 64 hex
    # DB license.key_fingerprint == sha256(key); no plaintext columns
    # licensing.current_state(Settings(key, secret)) -> active/tenant/edition


def test_renew_and_revoke(factory):
    # renew with +365d -> new row, old kept, key different, same secret
    # renew revoked -> 409; renew earlier/equal -> 422
    # revoke -> status revoked, state revoked; second revoke -> 409


def test_license_secret_missing(factory):
    # settings.license_secret="" -> AdminError license_secret_missing 409, no row
```

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `_license_secret()`: `settings.license_secret.strip()`; empty → `AdminError("license_secret_missing", "PARTNER_LICENSE_SECRET не задан", 409)`.
- `issue_license`: tenant exists; edition in `LICENSE_EDITIONS`; `expires_at >= today`; `key = licensing.issue_key(secret, tenant_id, edition, expires_at)`; row with sha256 fingerprints; audit `admin.license.issued` (tenant/edition/expires, fingerprint prefix only); commit; return key/secret **только вызывающему**.
- `renew_license`: license not revoked; `expires_at > license.expires_at`; create new License (same tenant/edition, new key/fingerprint, grace_days from old); audit `admin.license.renewed`; commit; return new key/secret.
- `revoke_license`: only `active`; reason 5..1000; status revoked/revoked_at/revoke_reason; audit `admin.license.revoked`; commit.
- `list_licenses`: order `issued_at desc`; `state` filter computed with `license_state`; current = latest by `issued_at, license_id`.
- `serialize_license`: id/tenant/edition/status/state/days_left/issued/expires/grace/fingerprint (first 12 + `…`), `revoked_at/reason`; never key/secret.

- [ ] **Step 4: Проверки и commit**

`pytest tests/test_platform_admin.py -q`, `ruff check .`; commit `feat(admin): license issuance, renewal and revocation [agent]`.

---

### Task 5: Обзор, использование, аудит и сериализация

**Files:**
- Modify: `apps/partner_server/platform_admin.py`
- Test: `tests/test_platform_admin.py`

**Interfaces:**
- Produces:
  - `overview(db, today=None) -> dict`
  - `usage_summary(db, *, month=None) -> list[dict]`
  - `list_audit(db, *, entity=None, action=None, tenant_id=None, limit=100) -> list[models.AuditLog]`
  - `serialize_audit(entry) -> dict`

- [ ] **Step 1: Падающие тесты**

```python
def test_overview_counts_mrr_overdue_and_expiring(factory):
    # 2 tenants, 1 active monthly sub, 1 once sub, overdue invoice,
    # license expiring in 10 days and expired -> correct counters


def test_usage_summary_counts_tenant_objects(factory):
    # counts projects/participants/project_members/day_records per tenant


def test_audit_filters(factory):
    # add 3 audit rows; filter entity/action/tenant; limit; order desc
```

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `overview`: `tenants_total`, `tenants_active`, `users`, `active_subscriptions`, `mrr_cents` (active subs with plan.period == `month`), `overdue_invoices`, `overdue_amount_cents`, `licenses_expiring_30d`, `licenses_expired`, `licenses_revoked`. Подпись/период не считать.
- `usage_summary`: per tenant: `projects`, `participants`, `members`, `closed_days` (optional month filter `DayRecord.date LIKE "YYYY-MM%"`), `users` (distinct memberships active). Order by tenant name.
- `list_audit`: select AuditLog order `ts desc, audit_id desc`; filters; limit 1..500. `serialize_audit` returns ts/actor/entity/entity_id/action/tenant/meta.
- `serialize_tenant` uses overview-ish counts.

- [ ] **Step 4: Проверки и commit**

`pytest tests/test_platform_admin.py -q`, `ruff check .`; commit `feat(admin): platform overview, usage and audit [agent]`.

---

### Task 6: Cookie API `/v1/admin/*`

**Files:**
- Create: `apps/partner_server/admin_api.py`
- Modify: `apps/partner_server/main.py`
- Test: `tests/test_admin_api.py`

**Interfaces:**
- `GET /v1/admin/overview`
- `GET/POST /v1/admin/tenants`
- `GET/PATCH /v1/admin/tenants/{tenant_id}`
- `GET/POST /v1/admin/plans`
- `PATCH /v1/admin/plans/{plan_id}`
- `POST /v1/admin/plans/{plan_id}/archive`
- `GET/POST /v1/admin/subscriptions`
- `POST /v1/admin/subscriptions/{subscription_id}/cancel`
- `GET/POST /v1/admin/invoices`
- `POST /v1/admin/invoices/{invoice_id}/pay`
- `POST /v1/admin/invoices/{invoice_id}/void`
- `GET /v1/admin/payments`
- `GET/POST /v1/admin/licenses`
- `POST /v1/admin/licenses/{license_id}/renew`
- `POST /v1/admin/licenses/{license_id}/revoke`
- `GET /v1/admin/usage?month=`
- `GET /v1/admin/audit?entity=&action=&tenant_id=&limit=`

- [ ] **Step 1: Падающие тесты**

`tests/test_admin_api.py` (хелперы входа как в `test_accounting_api.py`):
- superadmin: overview 200; plans create/list/patch/archive; tenants create/list/patch; subscription set/cancel; invoice create/pay/void; license issue/renew/revoke; usage; audit.
- tenant roles (company_admin/director/developer/lawyer/accountant): `/v1/admin/overview` 403 + audit; no data leakage.
- no session → 401; missing CSRF on POST/PATCH → 403; GET license after issue has no `key`/`secret`.
- issue response has `key`, `secret`, `license`; repeat issue creates a new license; renew returns different key; revoke 200 then 409.
- payment creates `models.Payment`, not `models.Payout`; closed days unchanged (count/sum).
- invalid dates/amounts/statuses → 422; unknown ids → 404.

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `router = APIRouter(prefix="/v1/admin")`.
- `superadmin_api` dependency: `web.require_api_auth`; if not superadmin → audit `access.denied`, 403 `role_denied`.
- `_csrf(request, context)` for POST/PATCH.
- Pydantic models: `PlanIn/PlanPatchIn/TenantIn/TenantPatchIn/SubscriptionIn/InvoiceIn/InvoicePayIn/InvoiceVoidIn/LicenseIn/LicenseRenewIn/LicenseRevokeIn`; patterns `^\d{4}-\d{2}-\d{2}$`, `^[a-z0-9][a-z0-9_-]{1,63}$`.
- Map `AdminError` → `HTTPException(status, {"code": ..., "detail": ...})`.
- All responses JSON dicts: `{"plan": ...}`, `{"tenant": ...}`, `{"subscription": ...}`, `{"invoice": ..., "payment": ...}`, `{"license": ..., "key": ..., "secret": ...}`; GETs `{"items": [...], "total": n}`.
- Tags: `admin`; descriptions in Russian.

- [ ] **Step 4: Проверки и commit**

`pytest tests/test_admin_api.py -q`, `ruff check .`; commit `feat(admin): cookie API for platform management [agent]`.

---

### Task 7: Страницы «Компании» и карточка компании

**Files:**
- Create: `apps/partner_server/admin_routes.py`
- Create: `apps/partner_server/templates/companies.html`, `company.html`
- Modify: `apps/partner_server/main.py`
- Test: `tests/test_admin_ui.py`

**Interfaces:**
- Produces: `admin_routes.router`; `GET /app/companies`, `POST /app/companies`, `GET /app/companies/{tenant_id}`.
- Produces: `POST /app/companies/{tenant_id}/profile`, `/subscription`, `/invoices`, `/invoices/{invoice_id}/pay`, `/invoices/{invoice_id}/void`, `/licenses`, `/licenses/{license_id}/renew`, `/licenses/{license_id}/revoke`.

- [ ] **Step 1: Падающие тесты**

- superadmin `/app/companies` 200, tenant roles 403; company create form; list shows plan/status/license.
- company card shows subscription, invoices, licenses, users; set subscription; create invoice; mark paid; issue license shows key once; GET after does not show key; expired license badge; revoke.
- XSS: tenant name `<script>` escaped; invalid form re-renders with error and values.
- CSRF missing → 403; unknown tenant → 404.

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `require_admin_page(request, db)`: `web.require_page`; if not superadmin → audit + 403.
- `admin_routes.router = APIRouter()`; include before `app_router` in `main.py`.
- Companies page: table (company, plan, status, projects/people, next invoice, license state), filters, create form.
- Company card: header, profile form (name/status), subscription form (plan select, dates, seats), invoices table + create form + pay/void actions, licenses table + issue form + renew/revoke actions, users list (memberships).
- Issue POST renders `company.html` with `issued_license={"key":..., "secret":..., "license":...}`; on reload GET no key. Use readonly inputs + «показывается один раз».
- `_company_context` builds all data; error re-render with `status_code=400/409`.
- Keep buttons role-conditional; superadmin only.

- [ ] **Step 4: Проверки и commit**

`pytest tests/test_admin_ui.py -q`, `ruff check .`; commit `feat(admin): companies and company card UI [agent]`.

---

### Task 8: Тарифы, платежи, лицензии, использование, аудит

**Files:**
- Modify: `apps/partner_server/admin_routes.py`
- Create: `templates/plans.html`, `admin_payments.html`, `licenses.html`, `usage.html`, `audit.html`
- Modify: `apps/partner_server/app_routes.py`, `apps/partner_server/main.py`
- Test: `tests/test_admin_ui.py`

**Interfaces:**
- `GET /app/plans`, `POST /app/plans`, `POST /app/plans/{plan_id}`, `POST /app/plans/{plan_id}/archive`
- `GET /app/payments` (superadmin; developer route remains in app_routes and delegates)
- `GET /app/licenses`
- `GET /app/usage`
- `GET /app/audit`
- `app_routes.developer_payments_page`: if `context.is_superadmin` → `admin_routes.payments_page(...)`.

- [ ] **Step 1: Падающие тесты**

- superadmin pages 200; tenant roles 403; nav active states.
- plans create/update/archive; archived plan not selectable for new subscription.
- payments page shows invoices/payments, filters by tenant/status; mark paid from company card visible.
- licenses page shows state badges (active/grace/expired/revoked) and fingerprint, no key.
- usage counts; audit filters entity/action/tenant; limit.
- superadmin `/app/payments` uses admin page; developer still sees own payments page.

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- Admin pages with `active_section` matching nav keys; tables + forms; empty states.
- `plans.html`: create form (code/name/price/period/limits/features JSON), edit/archive actions.
- `admin_payments.html`: invoices and payments, filter tenant/status, links to company card.
- `licenses.html`: all licenses, state badges, expiry, fingerprint, links to company card.
- `usage.html`: per-tenant counts, month filter.
- `audit.html`: entries with filters; no secrets/PII beyond audit payload.
- `app_routes`: replace superadmin branch with local import delegation; keep developer branch.
- `main.py`: include `admin_router` before `app_router`.

- [ ] **Step 4: Проверки и commit**

`pytest tests/test_admin_ui.py -q`, `ruff check .`; commit `feat(admin): plans, payments, licenses, usage and audit UI [agent]`.

---

### Task 9: Документация, ADR, OpenAPI и финальная проверка

**Files:**
- Create: `docs/03-architecture/adr/ADR-0030-platform-admin-licenses.md`
- Modify: `docs/03-architecture/adr/README.md`, `docs/03-architecture/overview.md`, `docs/03-architecture/data-model.md`, `docs/04-security/threat-model.md`, `docs/05-process/backlog.md`, `CHANGELOG.md`, `tools/openapi_digest.py`, `docs/03-architecture/api-reference.md` (generated).

- [ ] **Step 1: ADR-0030**

Зафиксировать: платформенные `payments` отдельно от `payouts`; superadmin — флаг, не членство; `/v1/admin/*`; licenses append-only, fingerprint, ключ/секрет один раз; подпись `PARTNER_LICENSE_SECRET`; runtime-гейт не меняется; `tenants.status/plan_id`; статусы и переходы.

- [ ] **Step 2: Docs**

- `overview.md`: компонент «Платформа (Фаза 6)», страницы и API.
- `data-model.md`: таблицы/поля/статусы, правило «ключ один раз», связь `tenant.plan_id`.
- `threat-model.md`: superadmin без tenant, CSRF, key leakage, аудит, платформенные платежи.
- `backlog.md`: отметить Phase 6.
- `CHANGELOG.md`: Phase 6.
- `adr/README.md`: ADR-0030 в реестр и историю.

- [ ] **Step 3: OpenAPI**

`tools/openapi_digest.py`: добавить `"admin": "Платформа (суперадмин)"`; regenerate; `--check`.

- [ ] **Step 4: Full verification**

```powershell
$env:PYTHONPATH="E:\projects\partner\partner-phase-6\apps"; E:\projects\partner\.venv\Scripts\python.exe -m pytest -q
$env:PYTHONPATH="E:\projects\partner\partner-phase-6\apps"; E:\projects\partner\.venv\Scripts\python.exe -m ruff check .
$env:PYTHONPATH="E:\projects\partner\partner-phase-6\apps"; E:\projects\partner\.venv\Scripts\python.exe -m alembic upgrade head
$env:PYTHONPATH="E:\projects\partner\partner-phase-6\apps"; E:\projects\partner\.venv\Scripts\python.exe -m alembic check
$env:PYTHONPATH="E:\projects\partner\partner-phase-6\apps"; E:\projects\partner\.venv\Scripts\python.exe tools\openapi_digest.py --check
$env:PYTHONPATH="E:\projects\partner\partner-phase-6\apps"; E:\projects\partner\.venv\Scripts\python.exe tools\policy_lint.py docs\02-policy\policy.example.yaml
```

- [ ] **Step 5: Commit**

`docs(admin): phase 6 platform cabinet, plans and licenses [agent]`.

---

## Self-Review

- [ ] Покрыты все пункты мастер-плана Phase 6: миграции, API, экран компаний/карточка, тарифы, платежи, лицензии, использование, аудит, ключ один раз, права, tenant isolation.
- [ ] Пять Review Focus покрыты Task 4 (ключ один раз), Task 3+6 (payments ≠ payouts), Task 6 (права), Task 2+3+4 (конфликты), Task 4+9 (runtime-гейт).
- [ ] Сигнатуры `issue_license`, `renew_license`, `mark_invoice_paid`, `set_subscription`, `overview`, `usage_summary`, `list_audit` совпадают между задачами.
- [ ] План не дублирует код: только сигнатуры, ключевые значения и тесты.
