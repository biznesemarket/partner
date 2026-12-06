# Phase 5: Бухгалтерия и выплаты — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Дать бухгалтеру/директору экран и API «начислено / выплачено / к выплате», вести выплаты со статусами `planned/approved/paid/cancelled`, экспортировать CSV/XLSX и сверять с месячным снапшотом, не меняя закрытые дни.

**Architecture:** Новый доменный модуль `accounting.py` считает денежные начисления из закрытых `day_records` + append-only `adjustments`, хранит `payouts` и делает экспорт. Cookie-API добавляется в `cabinet_api.py`, HTML — в `app_routes.py`; страницы `/app/accounting` (бухгалтер/директор) и `/app/payments` (разработчик, только свои). CSV/XLSX генерируются детерминированно; XLSX — через `openpyxl`.

**Tech Stack:** Python 3.10+, FastAPI, SQLAlchemy 2, Alembic, Jinja2 + HTMX, SQLite/PostgreSQL, pytest, ruff, openpyxl.

**Spec:** `docs/superpowers/plans/2026-12-01-role-dashboards.md` (§4.5, §5, §6.3–6.4, Phase 5), `docs/02-policy/equity-model.md`, `docs/03-architecture/data-model.md`.

## Global Constraints

- Статусы выплат строго `planned`, `approved`, `paid`, `cancelled`; переходы: `planned→approved|cancelled`, `approved→paid|cancelled`; `paid`/`cancelled` терминальны.
- Денежное начисление = `day.cash_cents` + денежная доля корректировки. Доля корректировки считается по коэффициенту дня `cash_cents / amount_cents` с `ROUND_HALF_UP`; при `amount_cents == 0` — 0. Общая сумма корректировки не меняется.
- «Начислено» = денежная часть; «Выплачено» = сумма `paid`; «К выплате» = начислено − выплачено; «Доступно для новой выплаты» = начислено − (`planned` + `approved` + `paid`). Переплата запрещена.
- Роли: `company_admin`/`director` — полный цикл; `accountant` — смотреть, создавать `planned`, отменять `planned`, экспортировать; `developer` — только свои начисления/выплаты, read-only; `lawyer` — нет доступа.
- Tenant isolation: чужой проект/участник/выплата — 404 + audit (`cross_tenant_denied`/`access.denied`).
- Все cookie-мутации — CSRF (`X-CSRF-Token` JSON, `csrf_token` формы). Экспорт — GET с проверкой роли и tenant.
- Выплаты и экспорт не меняют `day_records`, `adjustments`, `snapshots`, `equity` и закрытые дни.
- CSV/XLSX: UTF-8 BOM; защита от formula injection (текст, начинающийся с `=`, `+`, `-`, `@`, префиксуется `'`); числа — рубли с 2 знаками; детерминированный порядок (проект, участник).
- Не трогать manuals/README/CI/build-скрипты.
- Перед стартом: worktree `partner-phase-5`, ветка `feature/role-dashboards-phase-5`, базовый `pytest -q` зелёный.

## Review Focus

1. **Корректировки:** день 30% cash + adjustment +1000 ₽ → cash +300 ₽, equity +700 ₽, сумма не изменилась; half-up на 0,5 копейки.
2. **Переплата:** вторая выплата сверх «доступно» → 422, ничего не создано; `cancelled` освобождает сумму.
3. **Права:** accountant не может approve/paid; developer не видит чужие и не мутирует; lawyer 403; cross-tenant 404+audit.
4. **Экспорт:** CSV/XLSX суммы и доли совпадают с accruals; формула `=1+1` не исполняется; snapshot-дельта показана.
5. **Неизменность:** после create/approve/paid/cancel/export `day_records` и `adjustments` побайтно/по значениям не меняются.

---

## File Structure

**Создать:**
- `apps/partner_server/accounting.py` — статусы, начисления, выплаты, экспорт.
- `migrations/versions/0015_payouts.py` — таблица `payouts`.
- `apps/partner_server/templates/accounting.html` — кабинет бухгалтера/директора.
- `apps/partner_server/templates/payments.html` — выплаты разработчика.
- `tests/test_accounting.py` — домен/начисления/статусы.
- `tests/test_accounting_api.py` — API/права/экспорт.
- `tests/test_accounting_ui.py` — UI.

**Изменить:**
- `apps/partner_server/models.py` — `Payout`.
- `apps/partner_server/cabinet_api.py` — `/v1/accounting/*`, `/v1/payouts*`, `/v1/me/payments`.
- `apps/partner_server/app_routes.py` — `/app/accounting`, `/app/payments`, ссылка «Бухгалтерия» в проекте.
- `apps/partner_server/auth.py` — пункт «Выплаты» у developer.
- `apps/partner_server/templates/project.html` — активная ссылка «Бухгалтерия».
- `pyproject.toml` — `openpyxl>=3.1` в `server`.
- `docs/03-architecture/overview.md`, `data-model.md`, `api-reference.md`, `docs/05-process/backlog.md`, `CHANGELOG.md`.

---

### Task 1: Схема `payouts`, статусы и зависимость XLSX

**Files:**
- Modify: `apps/partner_server/models.py`
- Create: `apps/partner_server/accounting.py`
- Create: `migrations/versions/0015_payouts.py`
- Modify: `pyproject.toml`
- Test: `tests/test_accounting.py`

**Interfaces:**
- Produces: `models.Payout`; `accounting.PAYOUT_STATUSES`, `PAYOUT_STATUS_LABELS`, `AccountingError`, `can_transition(current, target)`.

- [ ] **Step 1: Написать падающий тест модели/статусов**

```python
import pytest
from partner_server import accounting, models


def test_payout_state_machine():
    assert accounting.can_transition("planned", "approved") is True
    assert accounting.can_transition("planned", "cancelled") is True
    assert accounting.can_transition("approved", "paid") is True
    assert accounting.can_transition("approved", "cancelled") is True
    assert accounting.can_transition("paid", "cancelled") is False
    assert accounting.can_transition("cancelled", "paid") is False
    assert accounting.can_transition("planned", "paid") is False


def test_payout_defaults(factory):
    with factory() as s:
        p = models.Payout(
            payout_id="pay-1", tenant_id="fonii", project_id="partner",
            participant_id="dev1", month="2026-11", amount_cents=100_00,
            status="planned", note="", created_by="user:usr-1",
            created_at="2026-12-06T00:00:00+00:00",
        )
        s.add(p)
        s.commit()
        assert s.get(models.Payout, "pay-1").status == "planned"
```

- [ ] **Step 2: Run and see FAIL**

`pytest tests/test_accounting.py -q` → `AttributeError`/`ImportError`.

- [ ] **Step 3: Добавить модель**

`models.Payout` (`payouts`):
- `payout_id` PK `String(64)`; `tenant_id` `String(64)`; `project_id` FK `projects.project_id`; `participant_id` FK `participants.participant_id`; `month` `String(7)`; `amount_cents` `Integer` `CheckConstraint("amount_cents > 0")`; `status` `String(16)` default `planned` with `CheckConstraint("status IN ('planned','approved','paid','cancelled')")`; `note` `Text` default ""; `created_by` `String(128)`; `created_at` `String(32)`; `approved_by`/`approved_at` nullable; `paid_by`/`paid_at` nullable; `cancelled_by`/`cancelled_at`/`cancel_reason` nullable.
- Индексы: `(tenant_id,status)`, `(project_id,month)`, `(participant_id,month)`.

- [ ] **Step 4: `accounting.py` константы**

```python
PAYOUT_STATUSES = ("planned", "approved", "paid", "cancelled")
PAYOUT_STATUS_LABELS = {
    "planned": "Запланирована", "approved": "Утверждена",
    "paid": "Выплачена", "cancelled": "Отменена",
}
_ALLOWED = {
    "planned": {"approved", "cancelled"},
    "approved": {"paid", "cancelled"},
    "paid": set(), "cancelled": set(),
}

class AccountingError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status

def can_transition(current: str, target: str) -> bool:
    return target in _ALLOWED.get(current, set())
```

- [ ] **Step 5: Миграция `0015_payouts`**

`revision="0015_payouts"`, `down_revision="0014_contracts"`. Идемпотентно (проверка `payouts` в `inspect(bind).get_table_names()`); создать таблицу/индексы; downgrade удаляет индексы/таблицу.

- [ ] **Step 6: Зависимость**

`pyproject.toml` в `[project.optional-dependencies].server` добавить `"openpyxl>=3.1"`. Установить локально: `E:\projects\partner\.venv\Scripts\python.exe -m pip install "openpyxl>=3.1"`.

- [ ] **Step 7: Проверки**

`pytest tests/test_accounting.py -q`, `alembic upgrade head`, `alembic check`, `ruff check .`.

- [ ] **Step 8: Commit**

`feat(accounting): payouts schema and state machine [agent]`

---

### Task 2: Начисления и сверка со снапшотом

**Files:**
- Modify: `apps/partner_server/accounting.py`
- Test: `tests/test_accounting.py`

**Interfaces:**
- Produces:
  - `accounting.default_month(db, project_id=None) -> str`
  - `accounting.month_accruals(db, *, tenant_id, month, project_id=None, participant_id=None) -> dict`
  - `accounting._cash_delta(day, delta_cents) -> int` (внутренняя)

`month_accruals` возвращает:
```python
{
 "month": "2026-11",
 "rows": [{
   "project_id","project_name","participant_id","participant_name",
   "days","paid_seconds","paid_hours",
   "amount_cents","adjustments_delta_cents","effective_amount_cents",
   "cash_accrued_cents","equity_accrued_cents","share","share_pct",
   "snapshot_share_pct","snapshot_amount_cents","snapshot_share_delta_pct",
   "planned_cents","approved_cents","paid_cents","committed_cents",
   "due_cents","unpaid_cents",
   "has_cash_share": bool,
 }],
 "totals": {те же суммы + "cash_accrued_cents","paid_cents","due_cents"},
}
```

- [ ] **Step 1: Падающие тесты начислений**

```python
def test_cash_accrual_includes_adjustment_share(factory):
    # day: amount=100_000, cash=30_000, equity=70_000; adjustment +10_000
    # cash_accrued == 33_000; equity_accrued == 77_000;
    # effective == 110_000; сумма cash+equity == effective


def test_cash_accrual_rounds_half_up(factory):
    # amount=333, cash=167, adjustment +1 → cash_delta = round(0.5015)=1


def test_month_accruals_filters_and_snapshot_delta(factory):
    # два проекта/участника; snapshot с share_pct 0.5; проверить фильтры и delta
```

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `default_month`: если `project_id` — месяц в TZ проекта; иначе `datetime.now(timezone.utc).strftime("%Y-%m")`.
- `month_accruals`: запрос `DayRecord` + `Participant` по tenant/project/month/closed; `Adjustment` по day_id; агрегация.
- Для каждого дня: `delta = sum(adj.delta_cents)`; `cash_delta = (Decimal(delta) * Decimal(day.cash_cents) / Decimal(day.amount_cents)).quantize(Decimal(1), ROUND_HALF_UP)` если `amount_cents` иначе 0; `cash = day.cash_cents + cash_delta`; `effective = day.amount_cents + delta`; `equity = effective - cash`.
- `share` — как в `insights` (`rec.share` или `share_bp/10000`), сумма Decimal.
- Snapshot: `sess.get(models.Snapshot, f"snap-{project_id}-{month}")`; из `payload_json["participants"]` взять `share_pct`, `amount_cents`; `snapshot_share_delta_pct = live_share_pct - snapshot_share_pct`.
- Payout sums: `select(Payout).where(...)` по tenant/project/participant/month; суммировать по статусам; `committed = planned+approved+paid`; `due = max(cash_accrued - committed, 0)`; `unpaid = cash_accrued - paid`.
- Имена project/participant; сортировка `(project_name, participant_name, participant_id)`.
- Totals — суммы по rows.

- [ ] **Step 4: Проверить и commit**

`pytest tests/test_accounting.py -q`, `ruff check .`; commit `feat(accounting): cash accruals and snapshot reconciliation [agent]`.

---

### Task 3: Домен выплат

**Files:**
- Modify: `apps/partner_server/accounting.py`
- Test: `tests/test_accounting.py`

**Interfaces:**
- Produces:
  - `create_payout(db, *, tenant_id, project_id, participant_id, month, amount_cents, note, actor) -> models.Payout`
  - `approve_payout(db, payout, *, actor) -> models.Payout`
  - `mark_paid(db, payout, *, actor) -> models.Payout`
  - `cancel_payout(db, payout, *, reason, actor) -> models.Payout`
  - `list_payouts(db, *, tenant_id, month=None, project_id=None, participant_id=None, status=None) -> list[models.Payout]`
  - `serialize_payout(db, payout) -> dict`

- [ ] **Step 1: Падающие тесты**

```python
def test_create_payout_uses_due_and_guards_overpay(factory):
    # accrual cash 30_000; create 10_000 → planned; second 25_000 → 422 payout_exceeds_due
    # cancel first → due again 30_000; create 30_000 ok


def test_payout_status_transitions(factory):
    # planned → approved → paid; повторный approve/paid → 409
    # planned → cancelled (reason 5+); paid → cancel → 409


def test_payout_rejects_non_member_and_zero_cash(factory):
    # participant not in project → participant_not_in_project
    # cash_share_pct=0 project → no_cash_accrued
```

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `create_payout`: validate month, amount >0, note ≤1000; project tenant; participant tenant/active/member; `month_accruals(participant_id=...)`; найти row; если `cash_accrued_cents == 0` → `no_cash_accrued` 422; если `amount_cents > row["due_cents"]` → `payout_exceeds_due` 422; создать `Payout(status="planned")`, commit.
- `_require_transition`; `approve_payout` (planned→approved, `approved_by/at`); `mark_paid` (approved→paid, `paid_by/at`); `cancel_payout` (planned/approved→cancelled, reason stripped 5..1000, `cancelled_by/at/cancel_reason`); commit.
- `list_payouts`: tenant + filters + order `created_at desc, payout_id desc`; `serialize_payout` с project/participant names, label, timestamps, note.
- `serialize_payout` не включает чужие суммы; вызывающий фильтрует.

- [ ] **Step 4: Проверить и commit**

`pytest tests/test_accounting.py -q`, `ruff check .`; commit `feat(accounting): payout lifecycle and due guard [agent]`.

---

### Task 4: Экспорт CSV/XLSX

**Files:**
- Modify: `apps/partner_server/accounting.py`
- Test: `tests/test_accounting.py`

**Interfaces:**
- Produces:
  - `accounting.export_table(accruals: dict) -> list[list[object]]`
  - `accounting.csv_bytes(rows: list[list[object]]) -> bytes`
  - `accounting.xlsx_bytes(rows: list[list[object]]) -> bytes`
  - `accounting.EXPORT_HEADERS: list[str]`

- [ ] **Step 1: Падающие тесты**

```python
def test_export_table_totals_and_snapshot_columns(...):
    # заголовки; строка содержит cash, paid, due, snapshot delta
    # сумма строк == totals


def test_csv_is_bom_semicolon_and_formula_safe(...):
    # starts with \ufeff; '=1+1' → "'=1+1"; parse with csv.reader(delimiter=";")


def test_xlsx_cells_numeric_and_formula_safe(...):
    # openpyxl.load_workbook(BytesIO); amount cell is number; text '=1+1' starts with "'"
```

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `EXPORT_HEADERS = ["Месяц","Проект","Участник","Дней","Часов","Начислено, ₽","Денежная часть, ₽","Доля, %","Снапшот, %","Δ доли, п.п.","Запланировано, ₽","Утверждено, ₽","Выплачено, ₽","К выплате, ₽"]`.
- `export_table`: строка на row; рубли `_rub(cents)` (Decimal с 2 знаками); часы; проценты; защита текста.
- `_safe_text(value)`: если str начинается с `=`, `+`, `-`, `@` → `"'" + value`.
- `csv_bytes`: `io.StringIO(newline="")`, `csv.writer(delimiter=";")`, write BOM + rows, encode utf-8.
- `xlsx_bytes`: `openpyxl.Workbook`, ws title "Выплаты", append headers/rows, column widths; `ws.freeze_panes="A2"`; числа — float/Decimal? openpyxl accepts int/float; write amounts as float(rub); text safe. Save to BytesIO.

- [ ] **Step 4: Проверить и commit**

`feat(accounting): csv and xlsx export [agent]`.

---

### Task 5: Cookie-API

**Files:**
- Modify: `apps/partner_server/cabinet_api.py`
- Test: `tests/test_accounting_api.py`

**Interfaces:**
- `GET /v1/accounting/summary?month=&project_id=`
- `GET /v1/accounting/accruals?month=&project_id=&participant_id=`
- `GET /v1/accounting/export?format=csv|xlsx&month=&project_id=`
- `GET /v1/payouts?month=&project_id=&participant_id=&status=`
- `POST /v1/payouts` `{project_id,participant_id,month,amount_cents,note}`
- `POST /v1/payouts/{payout_id}/approve`
- `POST /v1/payouts/{payout_id}/paid`
- `POST /v1/payouts/{payout_id}/cancel` `{reason}`
- `GET /v1/me/payments?month=`

Права: `ACCOUNTING_ROLES=("company_admin","director","accountant")`; approve/paid — только `company_admin`/`director`; cancel: accountant только `planned`; developer — `/v1/me/payments` read-only.

- [ ] **Step 1: Падающие тесты**

`tests/test_accounting_api.py` (хелперы из `test_contracts_api.py`):
- accruals/summary 200 для трёх ролей; lawyer/developer 403.
- create planned 201; accountant approve/paid 403; director approve/paid 200; cancel planned accountant 200; cancel approved accountant 403.
- overpay 422; foreign project/participant/payout 404 + audit.
- export CSV: BOM/`;`/formula-safe; XLSX openpyxl parse; content-type/filename.
- `/v1/me/payments` developer own only; foreign no data; manager 403.
- CSRF missing → 403.
- after mutations `day_records` unchanged (compare count/sum).

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- Pydantic `PayoutCreateIn` (project_id, participant_id, month pattern, amount_cents >0, note ≤1000), `PayoutCancelIn` (reason 5..1000).
- `_accounting_context` role dependency; `_payout_or_404` tenant; audit.
- Accruals/summary call `accounting.month_accruals`; `default_month`.
- Export: `Response(content=..., media_type=..., headers={"Content-Disposition": ...})`; `csv`/`xlsx`; audit `accounting.export`.
- Payout create/approve/paid/cancel; audit `payout.*`; errors map.
- `/v1/me/payments`: participant by user; `month_accruals(participant_id=...)` + `list_payouts(participant_id=...)`; no export.
- Tags `accounting`, `payouts`.

- [ ] **Step 4: Проверить и commit**

`feat(accounting): cookie API for accruals and payouts [agent]`.

---

### Task 6: UI бухгалтера/директора

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Create: `apps/partner_server/templates/accounting.html`
- Modify: `apps/partner_server/templates/project.html`
- Test: `tests/test_accounting_ui.py`

- [ ] **Step 1: Падающие тесты**

- `/app/accounting` 200 для accountant/director/company_admin; developer/lawyer 403.
- summary cards «Начислено/Выплачено/К выплате», month/project filter, table.
- create payout as accountant → row «Запланирована»; director approve → «Утверждена»; paid → «Выплачена»; accountant buttons approve/paid absent.
- export links/media type; project «Бухгалтерия» links to `/app/accounting?project_id=...`.
- XSS participant name escaped; archived project form disabled.

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `ACCOUNTING_ROLES = ("company_admin","director","accountant")`.
- `GET /app/accounting`: `_page_roles`; month default via `accounting.default_month`; project list for filter; accruals + payouts; summary; render.
- `POST /app/accounting/payouts`: create; CSRF; audit; 303.
- `POST /app/accounting/payouts/{id}/approve|paid|cancel`: manager-only for approve/paid; accountant cancel planned; audit; 303.
- `accounting.html`: cards, filters (GET), table with accrued/paid/due/snapshot, payout list/status, forms, export links; role-conditional buttons.
- `project.html`: replace disabled «Бухгалтерия» with link when `accounting_visible` (`context.role in ACCOUNTING_ROLES`); `_project_page_context` adds `accounting_visible`.
- Add `accounting_visible` context.
- CSS reuse.

- [ ] **Step 4: Проверить и commit**

`feat(accounting): accountant and director cabinet [agent]`.

---

### Task 7: UI выплат разработчика

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Modify: `apps/partner_server/auth.py`
- Create: `apps/partner_server/templates/payments.html`
- Test: `tests/test_accounting_ui.py`

- [ ] **Step 1: Падающие тесты**

- developer nav «Выплаты» → `/app/payments`; page shows own accrued cash, paid, due and payout statuses.
- no other participants/projects; no rate/valuation; manager/lawyer 403.
- empty state.
- XSS escaped.

- [ ] **Step 2: Run → FAIL**

- [ ] **Step 3: Реализовать**

- `GET /app/payments`: `_page_roles(db, context, "developer")`; participant by user; `month_accruals(participant_id=...)` + `list_payouts`; render `payments.html` with `active_section="payments"`.
- `auth.py` developer nav add `NavItem("payments","Выплаты","/app/payments")` before `profile`.
- `payments.html`: cards (начислено/выплачено/к выплате), table payout statuses/dates/notes; read-only; empty state; no manager actions.

- [ ] **Step 4: Проверить и commit**

`feat(accounting): developer payouts screen [agent]`.

---

### Task 8: Документация, OpenAPI, финальная проверка

**Files:**
- Modify: `docs/03-architecture/overview.md`, `data-model.md`, `api-reference.md` (generated), `docs/05-process/backlog.md`, `CHANGELOG.md`.

- [ ] **Step 1: Docs**
  - overview: компонент «Бухгалтерия (Фаза 5)», `/v1/accounting/*`, `/v1/payouts*`, `/v1/me/payments`, страницы.
  - data-model: `payouts` поля/статусы, правило cash-доли корректировки, snapshot reconciliation.
  - backlog: отметить «Отчеты для клиента и экспорт в бухгалтерию» выполненным (или частично).
  - CHANGELOG: Phase 5.
  - threat-model: formula injection, tenant/ownership, export authorization.

- [ ] **Step 2: OpenAPI**
  `tools/openapi_digest.py` — добавить title тегов `accounting`/`payouts`; regenerate; `--check`.

- [ ] **Step 3: Full verification**

```powershell
$env:PYTHONPATH="E:\projects\partner\partner-phase-5\apps"; E:\projects\partner\.venv\Scripts\python.exe -m pytest -q
$env:PYTHONPATH="E:\projects\partner\partner-phase-5\apps"; E:\projects\partner\.venv\Scripts\python.exe -m ruff check .
$env:PYTHONPATH="E:\projects\partner\partner-phase-5\apps"; E:\projects\partner\.venv\Scripts\python.exe -m alembic upgrade head
$env:PYTHONPATH="E:\projects\partner\partner-phase-5\apps"; E:\projects\partner\.venv\Scripts\python.exe -m alembic check
$env:PYTHONPATH="E:\projects\partner\partner-phase-5\apps"; E:\projects\partner\.venv\Scripts\python.exe tools\openapi_digest.py --check
$env:PYTHONPATH="E:\projects\partner\partner-phase-5\apps"; E:\projects\partner\.venv\Scripts\python.exe tools\policy_lint.py docs\02-policy\policy.example.yaml
```

- [ ] **Step 4: Commit**

`docs(accounting): phase 5 accruals, payouts and export [agent]`.

---

## Self-Review

- [ ] Покрыты все пункты мастер-плана Phase 5: API начислений/выплат, сводка, статусы, экспорт CSV/XLSX, сверка со снапшотом, кабинет бухгалтера, тесты сумм/округления/корректировок/прав/экспорта.
- [ ] Пять Review Focus пунктов покрыты Task 2 (корректировки), Task 3 (переплата), Task 5 (права), Task 4 (экспорт/formula injection), Task 3+5 (неизменность дней).
- [ ] Сигнатуры `month_accruals`, `create_payout`, `approve_payout`, `mark_paid`, `cancel_payout`, `list_payouts`, `serialize_payout`, `export_table`, `csv_bytes`, `xlsx_bytes` совпадают между задачами.
- [ ] План не дублирует код: только сигнатуры, ключевые значения и тесты.
