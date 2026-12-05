# Ролевые кабинеты — Фаза 2: детальный план

> **Для агентов:** REQUIRED SUB-SKILL: `superpowers:executing-plans` (inline-режим) или `superpowers:subagent-driven-development`. Шаги идут в порядке RED→GREEN; каждый шаг проверяется командой из блока.
> **Коммиты не выполняются:** пользователь не просил коммитить. Изменения остаются в рабочем дереве, как и материалы Фазы 1 и руководств.

**Цель:** дать директору и администратору компании рабочий контур «проекты и люди»: создать проект из мастера, получить политику/ставку/оценку, собрать команду, пригласить человека и увидеть всё в кабинете.

**Архитектура:** FastAPI + SQLAlchemy/Alembic + серверные страницы Jinja2. Новые ролевые API `/v1/projects` и `/v1/people` используют cookie-сессию (`web.require_api_auth`), а не Bearer: Bearer-маршруты агента остаются без изменений. Домен — отдельные модули `people.py` и `projects.py`; HTTP-слой только валидирует, проверяет роли/CSRF и сериализует. Команда проекта хранится в `project_members` и ссылается на `participants`, а не на `users`: участник без логина — полноценный человек проекта.

**Стек:** Python 3.10+, FastAPI, SQLAlchemy 2, Alembic, Jinja2, HTMX 2.0.4, Alpine 3.14.9, SQLite/PostgreSQL, pytest.

**Спека:**
- `docs/superpowers/plans/2026-12-01-role-dashboards.md` — мастер-план, §4.3, §5, §6.2, Фаза 2.
- `docs/superpowers/plans/2026-12-01-role-dashboards-phase-1.md` — контракты 6 экранов §0.1–0.6.
- 6 контрактов подтверждены 2026-12-01 без изменений.

## Global Constraints

- Формулы времени, ставок, оценки и доли не меняются. Ни одной правки в `service.py`, `apps/partner_cli/calc.py`, политиках.
- Одна миграция Фазы 2 — `0013_projects_team`; `alembic check` без drift.
- Деньги: копейки в БД (`value_cents`), оценка — целые рубли (`value_rub`). `cash_share_pct` — проценты 0–100, `daily_cap_hours` — 1–16.
- Политика проекта хранит **плоский** набор ключей, который читает `service.load_policy`: `rate_rub_per_hour`, `valuation_rub`, `daily_cap_hours`, `cash_share_pct`, `currency`. Не переходить на вложенную схему `policy.schema.json` в этой фазе.
- Роли членства: `company_admin`, `director`, `developer`, `lawyer`, `accountant`; `superadmin` — флаг `users.is_superadmin`. Роли проекта: `director`, `developer`, `lawyer`, `accountant`.
- Изоляция tenant: каждый запрос фильтруется по активной компании. Чужой проект/человек для клиента — 404; в аудит — `access.denied`/`cross_tenant_denied`. Не раскрывать существование чужих ID.
- CSRF: все мутации требуют токен сессии. JSON API — заголовок `X-CSRF-Token`; HTML-формы — поле `csrf_token`. Отсутствие/несовпадение — 403.
- Приглашения: в БД только `sha256` токена; сырой токен возвращается один раз в ответе и показывается в UI; в аудит/логи не попадает. Email — через существующую очередь `notify`; ошибка SMTP не отменяет приглашение.
- Архив вместо удаления: `projects.archived_at`; удаления проектов и людей в Фазе 2 нет.
- Имя проекта уникально в компании без учёта регистра: `projects.name_key = name.strip().casefold()`, уникальный индекс `(tenant_id, name_key)`.
- Проект создают только `company_admin` и `director`. `superadmin`, `lawyer`, `accountant` к `/v1/projects` и `/v1/people` в этой фазе не допускаются. `developer` — только чтение своих проектов.
- UI использует существующие токены и классы `app.css`; новые зависимости не добавляются (Jinja2, HTMX, Alpine уже есть).
- Не трогать незакоммиченные `docs/09-delivery/`, `docs/11-manuals/`, `tools/build_manuals.py` — это отдельная работа.
- Коммиты не выполняются.

## Принятые решения (2026-12-01)

| Вопрос | Решение |
|---|---|
| Команда проекта | Таблица `project_members(project_id, participant_id, role)`; не выводить из сессий |
| Связь `users` ↔ `participants` | `participants.user_id` nullable; уникальность `(tenant_id, user_id)`; один participant на пользователя в компании |
| Архив проекта | `projects.archived_at` (ISO UTC, nullable); без `status` и без удаления |
| Уникальность имени | Да, в компании, без учёта регистра; дубликат → 409 |
| Обязательные поля мастера | Название, часовой пояс, ставка, оценка, дата старта |
| Дефолты | `Europe/Moscow`, `RUB`, дневной кап 16 ч, `cash_share_pct=0`; политика повторяет seed: 500 ₽/ч, 10 000 000 ₽ |
| Приглашение | Email через `notify` (если SMTP настроен) + одноразовая ссылка в UI/ответе API |
| Кто создаёт проект | `company_admin`, `director` |

### Допущения плана

1. **Дата старта** проекта может быть сегодня, в прошлом или будущем: это начальная версия ставки/оценки нового проекта, а не изменение уже действующей версии. Последующие изменения ставки/оценки идут через существующие `/v1/project-rates`, `/v1/project-valuations` и по-прежнему запрещают заднее число.
2. **Приглашение в проект** в Фазе 2 двухшаговое: приглашение в компанию (`/v1/people/invite`), после принятия человек появляется в «Людях» и добавляется в проект через `/v1/projects/{id}/members`. Мастер выбирает уже существующих людей и ссылается на страницу «Люди». Это сознательно не добавляет `invitations.project_id` и не создаёт «полу-участников».
3. **Человек без логина** (подрядчик) создаётся через `POST /v1/people`; он не связывается с будущим приглашением автоматически. Для людей, которым нужен вход, используется приглашение. Дедупликация «человек без логина ↔ приглашённый пользователь» — вне Фазы 2.
4. **Старый `/dashboard`** и Bearer `/v1` не меняются; редирект на `/app` — Фаза 8.
5. **Юрист/бухгалтер** получат проектные вкладки в своих фазах; в Фазе 2 их доступ к проектам закрыт.
6. **E2E Playwright** не добавляется; Фаза 2 проверяется pytest + ручной smoke. Полный e2e — Фаза 8.
7. **Индивидуальные ставки участников** и денежные показатели проекта (часы/начислено/доля) в UI — Фаза 3. В Фазе 2 команда управляет ролями, а ставка/оценка проекта задаются мастером; API индивидуальных ставок уже существует и не меняется.

## Review Focus

1. Дубликат имени проекта с другим регистром/пробелами → 409, и ни одной частичной записи (policy/rate/valuation/member).
2. Кросс-tenant ID проекта или участника → клиенту 404, в аудите `cross_tenant_denied`/`access.denied`; никаких данных чужой компании.
3. Удаление последнего директора проекта → 409; у проекта всегда есть активный директор.
4. Сырой токен приглашения не попадает в БД, аудит, логи и историю; ссылка показывается один раз; недоставленный email не отменяет приглашение.
5. Архивный проект отсутствует в списке по умолчанию, но открывается по прямому ID; изменения архивного проекта → 409.
6. CSRF отсутствует/неверен на JSON и HTML-мутациях → 403, данные не меняются.
7. Разработчик видит только свои проекты и состав команды; ставка/оценка/настройки ему недоступны.
8. Создание проекта атомарно: проект, политика v1, ставка, оценка и участие директора создаются вместе или не создаются вовсе.
9. Название проекта с `<script>` выводится экранированным в HTML (Jinja autoescape), без `|safe`.
10. Приглашение существующего активного члена компании → 409, старая роль/пароль не меняются.

---

## Файловая структура

| Файл | Ответственность |
|---|---|
| `apps/partner_server/models.py` | поля `Project`, `Participant.user_id`, модель `ProjectMember` |
| `migrations/versions/0013_projects_team.py` | миграция полей/таблицы/индексов и backfill `name_key` |
| `apps/partner_server/people.py` | люди, участники, приглашения, ссылка приглашения |
| `apps/partner_server/projects.py` | проекты, политика/ставка/оценка, команда, архив |
| `apps/partner_server/cabinet_api.py` | JSON API `/v1/projects`, `/v1/people` |
| `apps/partner_server/app_routes.py` | страницы `/app/projects*`, `/app/people`, формы |
| `apps/partner_server/templates/projects.html` | список проектов |
| `apps/partner_server/templates/project_new.html` | мастер из 3 шагов + проверка |
| `apps/partner_server/templates/project.html` | карточка проекта и вкладки |
| `apps/partner_server/templates/people.html` | люди, приглашения, формы |
| `apps/partner_server/static/app.css` | таблицы, бейджи, вкладки, мастер, формы |
| `apps/partner_server/main.py` | подключение `cabinet_api.router` |
| `apps/partner_server/auth.py` | создание participant при принятии приглашения |
| `tools/openapi_digest.py` | теги `projects`, `people`, cookie+CSRF в разделе аутентификации |
| `tests/test_projects.py` | схема, домен, API, UI, изоляция, аудит |
| `docs/03-architecture/data-model.md` | новые поля/таблица/эндпоинты |
| `docs/03-architecture/overview.md` | поток «проект → люди → команда» |
| `docs/04-security/threat-model.md` | cookie-API, приглашения, tenant isolation, XSS |
| `docs/07-ops/installation.md` | smoke-сценарий Фазы 2 |
| `docs/03-architecture/api-reference.md` | генерируется `tools/openapi_digest.py` |

---

## Task 1: Схема БД и миграция

**Files:**
- Modify: `apps/partner_server/models.py`
- Create: `migrations/versions/0013_projects_team.py`
- Test: `tests/test_projects.py`

**Interfaces:**
- Produces: `Project.description: str`, `currency: str`, `name_key: str | None`, `archived_at: str | None`, `created_at: str | None`, `created_by: str | None`.
- Produces: `Participant.user_id: str | None` (FK `users.user_id`, nullable).
- Produces: `ProjectMember` с полями `member_id`, `project_id`, `participant_id`, `role`, `created_at`, `created_by`, `removed_at`; константы `PROJECT_ROLES`, `PROJECT_ROLE_LABELS`.
- Produces: индексы `uq_projects_tenant_name_key`, `ix_projects_tenant_archived`, `uq_participant_tenant_user`, `ix_project_members_participant`; ограничение `uq_project_member`, `ck_project_member_role`.

- [ ] **Step 1: Написать падающие тесты схемы.** В `tests/test_projects.py` завести локальные тестовые хелперы `PASSWORD`, `make_user`, `make_membership`, `csrf_from`, `login` (компактная копия из `tests/test_auth.py`; существующий `test_auth.py` не менять) и фикстуру `captured_email` (как в `test_auth.py`). Затем:

```python
def test_project_schema_defaults_and_unique_name_key(factory):
    with factory() as s:
        s.add(models.Tenant(tenant_id="t1", name="T1"))
        s.add(models.Project(project_id="p1", tenant_id="t1", name="Альфа", name_key="альфа"))
        s.commit()
        project = s.get(models.Project, "p1")
        assert project.description == ""
        assert project.currency == "RUB"
        assert project.archived_at is None

        s.add(models.Project(project_id="p2", tenant_id="t1", name="Альфа 2", name_key="альфа"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_participant_user_unique_per_tenant(factory):
    # два participant с одним user_id в одном tenant → IntegrityError;
    # тот же user_id в другом tenant → допустим
    ...


def test_project_member_unique_and_role_check(factory):
    # повтор (project_id, participant_id) → IntegrityError;
    # role='owner' → IntegrityError
    ...
```

- [ ] **Step 2: Запустить и увидеть FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: FAIL — `Project` не имеет `name_key`, `ProjectMember` не существует.

- [ ] **Step 3: Добавить модели.** В `Project` добавить поля и `__table_args__`:

```python
description: Mapped[str] = mapped_column(String(2000), default="")
currency: Mapped[str] = mapped_column(String(3), default="RUB")
name_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
archived_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
created_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
__table_args__ = (
    Index("uq_projects_tenant_name_key", "tenant_id", "name_key", unique=True),
    Index("ix_projects_tenant_archived", "tenant_id", "archived_at"),
)
```

В `Participant` добавить `user_id: Mapped[str | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)` и уникальный индекс `(tenant_id, user_id)`.
Добавить `PROJECT_ROLES = ("director", "developer", "lawyer", "accountant")`, `PROJECT_ROLE_LABELS` и модель `ProjectMember`:

```python
class ProjectMember(Base):
    __tablename__ = "project_members"
    __table_args__ = (
        UniqueConstraint("project_id", "participant_id", name="uq_project_member"),
        Index("ix_project_members_participant", "participant_id", "project_id"),
        CheckConstraint(
            "role IN ('director','developer','lawyer','accountant')",
            name="ck_project_member_role",
        ),
    )
    member_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), nullable=False)
    participant_id: Mapped[str] = mapped_column(ForeignKey("participants.participant_id"), nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    removed_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
```

- [ ] **Step 4: Написать миграцию `0013_projects_team`.**

- `revision = "0013_projects_team"`, `down_revision = "0012_auth_users"`.
- Добавить в `projects`: `description` (NOT NULL, server_default `""`), `currency` (NOT NULL, server_default `"RUB"`), `name_key` (NULL), `archived_at` (NULL), `created_at` (NULL), `created_by` (NULL).
- Backfill `name_key` в Python: `SELECT project_id, name FROM projects` → `UPDATE projects SET name_key=:key WHERE project_id=:id`, где `key = (name or "").strip().casefold()`. Если в БД уже есть дубликаты без учёта регистра — миграция падает на создании индекса; это ожидаемо, данные нужно почистить до выката.
- Создать индексы: `uq_projects_tenant_name_key` (unique), `ix_projects_tenant_archived`.
- Добавить `participants.user_id` (NULL) с FK `fk_participants_user` на `users.user_id` через `op.batch_alter_table` (SQLite) и уникальный индекс `uq_participant_tenant_user` на `(tenant_id, user_id)`.
- Создать `project_members` с FK на `projects`/`participants`, `uq_project_member`, `ck_project_member_role`, индекс `ix_project_members_participant`.
- Downgrade: удалить `project_members`, индексы, затем колонки через `op.batch_alter_table` (SQLite).

- [ ] **Step 5: Прогнать тесты схемы.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: PASS.

- [ ] **Step 6: Проверить миграцию на чистой БД.**

```powershell
$env:PARTNER_DB_URL = "sqlite:///./data/phase2_check.db"
E:\projects\partner\.venv\Scripts\python.exe -m alembic upgrade head
E:\projects\partner\.venv\Scripts\python.exe -m alembic check
Remove-Item .\data\phase2_check.db
Remove-Item Env:PARTNER_DB_URL
```

Expected: `No new upgrade operations detected`.

---

## Task 2: Люди и связывание приглашений

**Files:**
- Create: `apps/partner_server/people.py`
- Modify: `apps/partner_server/auth.py`
- Test: `tests/test_projects.py`

**Interfaces:**
- Produces: `PeopleError(code, message, status)`.
- Produces: `new_participant_id() -> str`.
- Produces: `participant_for_user(db, tenant_id, user_id) -> models.Participant | None`.
- Produces: `ensure_participant_for_user(db, tenant_id, user) -> models.Participant`.
- Produces: `create_person(db, *, tenant_id, display_name, actor) -> models.Participant`.
- Produces: `PeopleRow` (dataclass: `participant`, `user`, `membership`, `project_count`); `list_people(db, tenant_id, *, q=None) -> list[PeopleRow]`.
- Produces: `list_pending_invitations(db, tenant_id) -> list[models.Invitation]`.
- Produces: `invite_person(db, *, tenant_id, email, role, name, invited_by) -> tuple[models.Invitation, str]`.
- Produces: `invitation_link(raw_token: str) -> str`.
- Consumes: `auth.normalize_email`, `auth.valid_email`, `auth.create_invitation`, `models.MEMBERSHIP_ROLES`.
- Изменение `auth.accept_invitation`: после создания/находа пользователя и членства вызывает `people.ensure_participant_for_user(db, invitation.tenant_id, user)` в той же транзакции.

- [ ] **Step 1: Написать падающие тесты.**

```python
def test_create_person_and_list(factory):
    person = people.create_person(db, tenant_id="fonii", display_name="  Иван  ", actor="user:u1")
    assert person.display_name == "Иван"
    rows = people.list_people(db, "fonii")
    assert [row.participant.participant_id for row in rows] == [person.participant_id]
    assert rows[0].user is None and rows[0].project_count == 0


def test_ensure_participant_for_user_is_idempotent(factory):
    first = people.ensure_participant_for_user(db, "fonii", user)
    second = people.ensure_participant_for_user(db, "fonii", user)
    assert first.participant_id == second.participant_id
    assert first.user_id == user.user_id


def test_invitation_acceptance_creates_participant(client, factory):
    # auth.create_invitation → POST /auth/invitations/accept
    # после принятия participant(tenant, user_id) существует, display_name = имя
    ...


def test_invite_person_rejects_existing_member(factory):
    # активный member с email → PeopleError(status=409, code="already_member")
    # нового Invitation нет
    ...
```

- [ ] **Step 2: FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: FAIL — `people` не существует.

- [ ] **Step 3: Реализовать `people.py`.**

- `create_person`: `display_name = " ".join(display_name.split())`; пустое/длиннее 255 → `PeopleError("person_name_invalid", ..., 422)`; создать `Participant(participant_id=new_participant_id(), tenant_id=..., display_name=..., status="active")`; `audit.record(action="person.create", entity="participants", entity_id=..., tenant_id=..., new_value={"display_name": ...})`.
- `ensure_participant_for_user`: найти `Participant` по `(tenant_id, user_id)`; если нет — создать `display_name=user.name`; при `IntegrityError` откатить и перечитать; вернуть.
- `list_people`: join `Participant` + `User` (по `user_id`) + `TenantMembership` (по `user_id`/`tenant_id`) + count активных `ProjectMember`, у которых проект не архивирован (`JOIN projects ON archived_at IS NULL`); фильтр `q` в Python по `display_name.casefold()`/`email.casefold()`; сортировка по `display_name`.
- `invite_person`: нормализовать email, проверить `valid_email`; роль в `MEMBERSHIP_ROLES`; если у email есть активный `TenantMembership` в этом tenant → `PeopleError("already_member", ..., 409)`; вызвать `auth.create_invitation(...)`; `audit.record(action="person.invite", entity="invitations", entity_id=invitation.invitation_id, tenant_id=..., new_value={"email": ..., "role": ...})`; вернуть `(invitation, raw_token)`.
- `invitation_link`: `path = f"/app/invitations/{quote(raw_token, safe='')}"`; `base = settings.public_base_url.rstrip("/")`; `return f"{base}{path}" if base else path`.
- `list_pending_invitations`: `Invitation.status == "pending"` и `expires_at > now`, сортировка по `created_at`.

- [ ] **Step 4: Подключить участника к принятию приглашения.** В `auth.accept_invitation` перед `db.commit()`:

```python
from . import people  # локальный импорт не нужен: people не импортирует auth
...
people.ensure_participant_for_user(db, invitation.tenant_id, user)
```

Проверить, что `people.py` импортирует только `models`, `audit`, `config`, `auth`-функции не импортирует (избежать цикла). `invite_person` может импортировать `auth` внутри функции, если нужен `create_invitation`; `auth` импортирует `people` — локальный импорт в `invite_person` разрывает цикл. Предпочтительно: `auth.py` импортирует `people` на уровне модуля, `people.py` импортирует `auth` только внутри `invite_person`.

- [ ] **Step 5: PASS.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: PASS.

---

## Task 3: Домен проектов

**Files:**
- Create: `apps/partner_server/projects.py`
- Test: `tests/test_projects.py`

**Interfaces:**
- Produces: `ProjectError(code, message, status)`.
- Produces: константы `DEFAULT_PROJECT_TIMEZONE = "Europe/Moscow"`, `DEFAULT_PROJECT_CURRENCY = "RUB"`, `DEFAULT_DAILY_CAP_HOURS = 16.0`, `DEFAULT_CASH_SHARE_PCT = 0.0`, `DEFAULT_RATE_CENTS_PER_HOUR = 50_000`, `DEFAULT_VALUATION_RUB = 10_000_000`.
- Produces: `normalize_project_name(name) -> str` (strip + collapse whitespace), `project_name_key(name) -> str` (casefold), `new_project_id()`, `new_project_member_id()`.
- Produces: `find_project(db, tenant_id, project_id) -> models.Project | None`, `require_project(db, tenant_id, project_id) -> models.Project` (404).
- Produces: `project_policy(db, project) -> dict` (последняя политика: `policy_version`, `params`).
- Produces: `list_projects(db, tenant_id, *, include_archived=False, q=None, participant_id=None) -> list[models.Project]`; `q` фильтруется в Python по `name.casefold()`.
- Produces: `create_project(db, *, tenant, actor_user, name, description="", timezone=..., currency=..., repo=None, forge="github", rate_cents_per_hour, valuation_rub, start_date, daily_cap_hours=16.0, cash_share_pct=0.0, member_participant_ids=()) -> models.Project`.
- Produces: `update_project(db, project, *, actor, name=None, description=None, repo=None, forge=None) -> models.Project`. Часовой пояс и валюта после создания не меняются в Фазе 2: это защищает границы суток и денежные данные.
- Produces: `archive_project(db, project, *, actor) -> models.Project`.
- Produces: `list_project_members(db, project) -> list[MemberRow]` (`MemberRow`: `member`, `participant`, `user`).
- Produces: `is_project_member(db, project, participant_id) -> bool`.
- Produces: `resolve_member_ref(db, project, ref) -> models.ProjectMember` (ref = participant_id или user_id; 404).
- Produces: `add_project_member(db, project, *, participant_id, role, actor) -> models.ProjectMember`.
- Produces: `update_project_member(db, project, *, participant_id, role, actor) -> models.ProjectMember`.
- Produces: `remove_project_member(db, project, *, participant_id, actor) -> None`.
- Produces: `serialize_project(db, project, *, include_money: bool, viewer_participant_id: str | None = None) -> dict`. Форма ответа:
  ```python
  {
      "project_id": ..., "name": ..., "description": ..., "timezone": ...,
      "currency": ..., "repo": ..., "forge": ..., "archived_at": ...,
      "created_at": ..., "members_count": int,
      "viewer_role": "director" | "developer" | ... | None,
      "policy": {  # только include_money=True
          "policy_version": int,
          "rate_cents_per_hour": int,
          "valuation_rub": int,
          "daily_cap_hours": float,
          "cash_share_pct": float,
          "currency": str,
          "effective_from": str,
      } | None,
      "month_hours": None, "month_amount_cents": None, "month_share": None,
  }
  ```
  `effective_from` — дата начальной `ProjectRate` (или `start_date`); для UI. `rate_cents_per_hour` берётся из `ProjectRate` на дату (или `params.rate_rub_per_hour * 100`).
- Consumes: `people.ensure_participant_for_user`, `audit.record`.

- [ ] **Step 1: Написать падающие тесты домена.**

```python
def test_create_project_bootstraps_policy_rate_valuation_and_director(factory):
    project = projects.create_project(
        db, tenant=tenant, actor_user=user,
        name="  Альфа  ", rate_cents_per_hour=50_000, valuation_rub=10_000_000,
        start_date="2026-12-01", daily_cap_hours=16.0, cash_share_pct=0.0,
    )
    assert project.name == "Альфа"
    assert project.name_key == "альфа"
    policy = db.scalars(select(models.Policy).where(models.Policy.project_id == project.project_id)).one()
    assert policy.policy_version == 1
    assert policy.params_json == {
        "rate_rub_per_hour": 500,
        "valuation_rub": 10_000_000,
        "daily_cap_hours": 16.0,
        "cash_share_pct": 0.0,
        "currency": "RUB",
    }
    assert db.get(models.ProjectRate, (project.project_id, "2026-12-01")).value_cents == 50_000
    assert db.get(models.ProjectValuation, (project.project_id, "2026-12-01")).value_rub == 10_000_000
    member = db.scalars(select(models.ProjectMember).where(models.ProjectMember.project_id == project.project_id)).one()
    assert member.role == "director"
    # audit project.create
    ...


def test_create_project_duplicate_name_case_insensitive(factory):
    projects.create_project(db, ..., name="Альфа")
    with pytest.raises(projects.ProjectError) as err:
        projects.create_project(db, ..., name="  альфа  ")
    assert err.value.code == "project_name_conflict" and err.value.status == 409
    assert db.scalar(select(func.count()).select_from(models.Project)) == 1


def test_create_project_validation_rolls_back(factory):
    for kwargs, code in [
        ({"name": ""}, "project_name_invalid"),
        ({"timezone": "Mars/Olympus"}, "project_timezone_invalid"),
        ({"rate_cents_per_hour": 0}, "project_rate_invalid"),
        ({"valuation_rub": 0}, "project_valuation_invalid"),
        ({"daily_cap_hours": 17}, "project_cap_invalid"),
        ({"cash_share_pct": 101}, "project_cash_invalid"),
    ]:
        with pytest.raises(projects.ProjectError) as err:
            projects.create_project(db, ..., **base, **kwargs)
        assert err.value.code == code
    assert db.scalar(select(func.count()).select_from(models.Project)) == 0


def test_update_archive_and_archived_guard(factory):
    project = make_project()
    projects.update_project(db, project, actor="user:u1", name="Бета", description="Новое")
    assert project.name == "Бета" and project.name_key == "бета"
    projects.archive_project(db, project, actor="user:u1")
    assert project.archived_at is not None
    with pytest.raises(projects.ProjectError) as err:
        projects.update_project(db, project, actor="user:u1", name="Гамма")
    assert err.value.code == "project_archived"
    assert projects.list_projects(db, "fonii") == []
    assert projects.list_projects(db, "fonii", include_archived=True) == [project]


def test_project_members_and_last_director_guard(factory):
    # add developer; update role; remove; повторное удаление → 404
    # удалить последнего director → ProjectError("last_director", 409)
    # participant из другого tenant → ProjectError 404
    ...
```

- [ ] **Step 2: FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: FAIL — `projects` не существует.

- [ ] **Step 3: Реализовать `projects.py`.**

- `create_project`:
  - `name = normalize_project_name(name)`; пустое/длиннее 255 или `name_key` длиннее 255 после casefold → 422 `project_name_invalid`.
  - `ZoneInfo(timezone)` (поймать `ZoneInfoNotFoundError`, `ValueError`) → 422 `project_timezone_invalid`.
  - `currency` — 3 заглавные буквы → 422 `project_currency_invalid`.
  - `rate_cents_per_hour > 0` и `rate_cents_per_hour % 100 == 0` (ставка в целых рублях, чтобы flat-политика не теряла копейки); `valuation_rub > 0`; `1 <= daily_cap_hours <= 16`; `0 <= cash_share_pct <= 100`; `date.fromisoformat(start_date)` → соответствующие 422-коды.
  - Проверить дубликат `name_key` в tenant → 409 `project_name_conflict`.
  - Создать `Project(project_id=new_project_id(), tenant_id=tenant.tenant_id, name=name, name_key=key, description=..., currency=..., timezone=..., repo=..., forge=..., created_at=now_iso(), created_by=actor_user.user_id)`.
  - Создать `Policy(policy_id=f"pol-{project.project_id}-v1", project_id=..., policy_version=1, sha256=sha256(json.dumps(params, sort_keys=True, ensure_ascii=False)), created_at=now_iso(), params_json=params)`, где `params` — плоский набор из Global Constraints; `rate_rub_per_hour = rate_cents_per_hour // 100`.
  - Создать `ProjectRate(project_id, effective_from=start_date, value_cents=rate_cents_per_hour, reason="создание проекта", approved_by=actor_user.name[:128], created_at=now_iso())`.
  - Создать `ProjectValuation(project_id, effective_from=start_date, value_rub=valuation_rub, reason="создание проекта", approved_by=actor_user.name[:128], adr_ref="ADR-0027", created_at=now_iso())`.
  - `actor_participant = people.ensure_participant_for_user(db, tenant.tenant_id, actor_user)`; добавить `ProjectMember(role="director")`.
  - Для каждого `member_participant_id`: найти participant в tenant и статусе `active`; иначе 404 `participant_not_found`; добавить `ProjectMember(role="developer")`; дубликаты ID пропустить.
  - `db.add_all`, `db.commit`; `IntegrityError` → rollback + 409 `project_name_conflict`.
  - `audit.record(action="project.create", entity="projects", entity_id=project.project_id, tenant_id=..., project_id=..., new_value={...})`.
- `update_project`: архивный → 409 `project_archived`; изменить только `name`, `description`, `repo`, `forge`; имя → normalize/key + проверка дубликата; `audit.record(action="project.update", old_value=..., new_value=...)`.
- `archive_project`: если `archived_at` уже есть — вернуть как есть; иначе `now_iso()` и аудит `project.archive`.
- `resolve_member_ref`: сначала `ProjectMember` по `(project_id, participant_id=ref)`; иначе `Participant` по `(tenant_id, user_id=ref)`, затем member; иначе 404.
- `add_project_member`: participant в tenant, иначе 404; role в `PROJECT_ROLES`, иначе 422; существующий активный member → 409 `member_exists`; существующий удалённый → `removed_at=None`, `role=role`; иначе новый; аудит `project_member.add`.
- `update_project_member`: активный member; role валиден; если member — последний активный director и новая роль не `director` → 409 `last_director`; аудит `project_member.update`.
- `remove_project_member`: активный member; если последний активный director → 409 `last_director`; `removed_at=now_iso()`; аудит `project_member.remove`.
- `serialize_project`: базовые поля; `policy` и `money` только при `include_money`; `members_count`; `viewer_role` (роль viewer в проекте или null); `month_hours`/`month_amount_cents`/`month_share` — `None` до Фазы 3 (UI покажет «—»).

- [ ] **Step 4: PASS.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: PASS.

---

## Task 4: JSON API `/v1/projects` и `/v1/people`

**Files:**
- Create: `apps/partner_server/cabinet_api.py`
- Modify: `apps/partner_server/main.py`
- Modify: `tools/openapi_digest.py`
- Test: `tests/test_projects.py`

**Interfaces:**
- Produces: `router = APIRouter(prefix="/v1")`.
- Produces request-модели: `ProjectCreateIn`, `ProjectUpdateIn`, `ProjectMemberIn`, `ProjectMemberUpdateIn`, `PersonIn`, `InviteIn`.
- Produces: `company_roles(*roles)` — FastAPI dependency: `web.require_api_auth` + `get_db`; при `is_superadmin`, `tenant is None` или роли вне списка — `audit.record(action="access.denied")` и 403 `role_denied`.
- Produces routes:
  - `GET /v1/projects` — `company_admin`, `director`, `developer`; query `include_archived: bool = False`, `q: str | None = None`, `mine: bool = False`; developer принудительно `mine=True` и фильтр по своему participant_id.
  - `POST /v1/projects` — `company_admin`, `director`; CSRF; 201 `{"project": ...}`.
  - `GET /v1/projects/{project_id}` — `company_admin`, `director`, `developer` (только свой); 404 для чужого/не-участника.
  - `PATCH /v1/projects/{project_id}` — `company_admin`, `director`; CSRF.
  - `POST /v1/projects/{project_id}/archive` — `company_admin`, `director`; CSRF.
  - `GET /v1/projects/{project_id}/members` — `company_admin`, `director`, `developer` (свой); без email для developer.
  - `POST /v1/projects/{project_id}/members` — `company_admin`, `director`; CSRF; body `{participant_id, role}`.
  - `PATCH /v1/projects/{project_id}/members/{member_ref}` — `company_admin`, `director`; CSRF; body `{role}`; `member_ref` = participant_id или user_id.
  - `DELETE /v1/projects/{project_id}/members/{member_ref}` — `company_admin`, `director`; CSRF.
  - `GET /v1/people` — `company_admin`, `director`; возвращает `{"people": [...], "invitations": [...]}`.
  - `POST /v1/people` — `company_admin`, `director`; CSRF; body `{display_name}`; 201.
  - `POST /v1/people/invite` — `company_admin`, `director`; CSRF; body `{email, role, name?}`; 201 `{"invitation": {...}, "invitation_url": "...", "email_queued": true|false}`; очередь `notify` + `BackgroundTasks`; после попытки доставки `notification.text=None`, `payload_json={"delivered": ...}`.
- Produces: `_project_for_context(db, context, project_id, *, allow_member=False) -> models.Project`; чужой tenant → `audit.incident(code="cross_tenant_denied")` + 404; developer не участник → `audit.record(action="access.denied")` + 404.
- Consumes: `projects.*`, `people.*`, `web.require_api_auth`, `web.require_csrf`, `notify.queue`, `notify.deliver`.

- [ ] **Step 1: Написать падающие API-тесты.**

```python
def test_projects_api_requires_auth_and_roles(client, factory):
    assert client.get("/v1/projects").status_code == 401
    # lawyer/accountant → 403 role_denied
    # superadmin → 403
    # developer → 200, только свои проекты


def test_create_project_api_and_audit(client, factory):
    # login director; csrf = client.cookies[auth.CSRF_COOKIE]
    response = client.post("/v1/projects", json={
        "name": "Альфа", "rate_cents_per_hour": 50000, "valuation_rub": 10000000,
        "start_date": "2026-12-01", "daily_cap_hours": 16, "cash_share_pct": 0,
    }, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 201
    project = response.json()["project"]
    assert project["name"] == "Альфа"
    assert project["policy"]["rate_cents_per_hour"] == 50000
    # audit project.create exists


def test_create_project_api_duplicate_csrf_and_validation(client, factory):
    # duplicate "альфа" → 409 project_name_conflict
    # no X-CSRF-Token → 403
    # rate 0 / missing start_date → 422


def test_project_api_tenant_isolation(client, factory):
    # director tenant "fonii" GET/PATCH/archive/members чужого проекта → 404
    # audit cross_tenant_denied
    # participant чужого tenant в POST members → 404


def test_project_members_api_and_developer_read_only(client, factory):
    # add developer → 201; PATCH role → 200; DELETE → 200
    # последний director → 409 last_director
    # developer GET members → 200; POST members → 403
    # developer GET чужого проекта → 404


def test_people_api_and_invite_once(client, factory, captured_email):
    # GET /v1/people → 200
    # POST /v1/people → 201
    # POST /v1/people/invite → 201; invitation_url содержит /app/invitations/
    # raw token отсутствует в БД/аудите; email отправлен; notification.text очищен
    # повторный invite активного члена → 409 already_member
```

`captured_email` — локальная фикстура в `tests/test_projects.py` (как в `tests/test_auth.py`): подменить `notify._SENDERS["email"]`, выставить `settings.smtp_host`.

- [ ] **Step 2: FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: FAIL — `cabinet_api` не существует / 404.

- [ ] **Step 3: Реализовать `cabinet_api.py`.**

- Pydantic-модели с ограничениями из Task 3; `start_date` — regex `^\d{4}-\d{2}-\d{2}$`; `role` — regex ролей; `rate_cents_per_hour` — `Field(gt=0)` + проверка кратности 100 в домене; `ProjectUpdateIn` содержит только `name`, `description`, `repo`, `forge`.
- `company_roles` dependency возвращает `web.AuthContext`; аудит при отказе.
- `_csrf(request, context)` → `web.require_csrf(request, None, context.session)`.
- `_project_for_context`:
  - `project = db.get(models.Project, project_id)`; `None` → 404.
  - `project.tenant_id != context.tenant.tenant_id` → `audit.incident(code="cross_tenant_denied", entity="projects", entity_id=project_id, meta={"tenant": context.tenant.tenant_id}, tenant_id=context.tenant.tenant_id)`; 404.
  - `allow_member` и `context.role == "developer"`: participant = `people.participant_for_user`; если нет или `not projects.is_project_member` → `audit.record(action="access.denied", ...)`; 404.
- `GET /v1/projects`: `participant_id = None`; если developer — participant_id своего participant (если нет → пустой список); `projects.list_projects(...)`; сериализация с `include_money = context.role in ("company_admin","director")`.
- `POST /v1/projects`: `projects.create_project(...)`; 201.
- `GET/PATCH/archive`: как выше; `PATCH` только разрешённые поля; `archive` идемпотентен.
- Members: `allow_member=True` для GET; `projects.list_project_members`; для developer не отдавать `email`; POST/PATCH/DELETE — только manager-роли.
- People: `people.list_people` + `people.list_pending_invitations`; `POST /v1/people`; `POST /v1/people/invite`:
  - `invitation, raw = people.invite_person(...)`.
  - `link = people.invitation_link(raw)`.
  - `notification_id = notify.queue(db, kind="auth_invitation", recipient=invitation.email, payload={"invitation_id": ..., "tenant_id": ...}, text=..., tenant_id=tenant_id)`.
  - `background_tasks.add_task(_deliver_invitation_email, db.get_bind(), notification_id)`.
  - Вернуть `email_queued = bool(settings.smtp_host)`; `invitation_url = link`.
- `_deliver_invitation_email` — копия `_deliver_reset_email`: `notify.deliver(sess, notification, channels=("email",))`, затем `notification.text=None`, `payload_json={"delivered": delivered}`, `status=failed` при неудаче.
- В `main.py`: `from .cabinet_api import router as cabinet_api_router`; `app.include_router(cabinet_api_router)` **до** `app.include_router(router)`? Порядок не важен: пути `/v1/projects` не пересекаются с существующими. Включить после `app_router`.
- В `tools/openapi_digest.py`: добавить `"projects": "Проекты"`, `"people": "Люди"` в `TAG_TITLES`/`TAG_ORDER`; в раздел аутентификации добавить строку про cookie `partner_session` и `X-CSRF-Token` для `/v1/projects`, `/v1/people`, `/app/*`.

- [ ] **Step 4: PASS.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: PASS.

- [ ] **Step 5: Обновить OpenAPI-выжимку.**

Run: `E:\projects\partner\.venv\Scripts\python.exe tools\openapi_digest.py`
Expected: файл обновлён; `pytest tests/test_openapi_digest.py -q` PASS.

---

## Task 5: UI — проекты: список, мастер, карточка

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Create: `apps/partner_server/templates/projects.html`
- Create: `apps/partner_server/templates/project_new.html`
- Create: `apps/partner_server/templates/project.html`
- Modify: `apps/partner_server/static/app.css`
- Test: `tests/test_projects.py`

**Interfaces:**
- Produces: `_page_roles(db, context, *roles) -> None` — 403 + аудит `access.denied`.
- Produces: `_tenant(context) -> models.Tenant` — 403 `no_active_company`, если компании нет.
- Produces: `_project_for_page(db, context, project_id, *, allow_member=False) -> models.Project` — как API-версия: чужой tenant → 404 + `cross_tenant_denied`; developer не участник → 404 + `access.denied`.
- Produces routes:
  - `GET /app/projects` — `company_admin`, `director`, `developer`; query `archived: int = 0`, `q: str = ""`; контекст: `projects`, `archived`, `q`, `can_manage`, `money_visible`, `is_developer`.
  - `GET /app/projects/new` — `company_admin`, `director`; контекст дефолтов и списка людей.
  - `POST /app/projects/new` — `company_admin`, `director`; поля формы (`Form`-параметры, `participant_ids: list[str] = Form(default=[])`); `rate_rub` → `rate_cents_per_hour = rate_rub * 100`; при `ProjectError` — рендер с `error`, `values`, статус ошибки; успех — 303 `/app/projects/{id}?created=1`.
  - `GET /app/projects/{project_id}` — `company_admin`, `director`, `developer` (только свой); query `tab` ∈ `overview|team|settings`; для developer `tab=settings` → 303 `?tab=overview`; контекст: `project`, `policy`, `members`, `can_manage`, `money_visible`, `is_developer`, `participants_available`, `project_role_labels`, `created`, `error`.
  - `POST /app/projects/{project_id}` — `company_admin`, `director`; обновление только name/description/repo/forge; 303 `?tab=settings&saved=1`.
  - `POST /app/projects/{project_id}/archive` — `company_admin`, `director`; 303 `/app/projects?archived=1`.
  - `POST /app/projects/{project_id}/members` — `company_admin`, `director`; поля `participant_id`, `role`; 303 `?tab=team`.
  - `POST /app/projects/{project_id}/members/{participant_id}/update` — `company_admin`, `director`; поле `role`; 303 `?tab=team`.
  - `POST /app/projects/{project_id}/members/{participant_id}/remove` — `company_admin`, `director`; 303 `?tab=team`.
- Все POST вызывают `web.require_csrf(request, csrf_token, context.session)`.
- Все страницы рендерятся через `web.render(..., auth_context=context)`.

**Порядок маршрутов:** `/app/projects/new` объявить **до** `/app/projects/{project_id}`; все `/app/projects*` — **до** `@router.get("/app/{section}")`, чтобы catch-all не перехватывал.

- [ ] **Step 1: Написать падающие UI-тесты.**

```python
def test_projects_page_roles_and_empty_state(client, factory):
    # director → 200, "Проекты", "Добавить проект"
    # developer → 200, "Мои проекты", без "Добавить проект"
    # lawyer → 403
    # пустая компания → пустое состояние "Создайте первый проект"


def test_project_wizard_creates_project(client, factory):
    # GET /app/projects/new → 200, 3 шага
    # POST с csrf и полями → 303 /app/projects/<id>
    # в БД project, policy, rate, valuation, director member
    # повторное имя "альфа" → 409 и alert, проекта не появилось


def test_project_detail_members_and_archive(client, factory):
    # GET проекта → 200; вкладки Обзор/Команда/Настройки
    # POST members → 303; POST update role → 303; POST remove → 303
    # POST archive → 303; список без архива; прямой GET архивного → 200
    # POST без csrf → 403


def test_developer_project_page_hides_money_and_settings(client, factory):
    # developer видит свой проект; нет "Ставка", "Оценка", "Настройки"
    # GET /app/projects/new → 403; чужой проект → 404


def test_project_name_is_escaped(client, factory):
    # проект с name="<script>alert(1)</script>"
    # GET /app/projects → содержит "&lt;script&gt;", не содержит "<script>alert(1)</script>"
```

- [ ] **Step 2: FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: FAIL — страницы/шаблоны отсутствуют.

- [ ] **Step 3: Реализовать маршруты в `app_routes.py`.**

- `_page_roles`: `if context.is_superadmin or context.tenant is None or context.role not in roles: audit.record(...); raise HTTPException(403, {"code": "role_denied", ...})`.
- `_tenant`: `if context.tenant is None: raise HTTPException(403, {"code": "no_active_company", ...})`.
- `GET /app/projects`: если developer — participant = `people.participant_for_user`; если None — пустой список; `projects.list_projects(...)`.
- `GET /app/projects/new`: `people.list_people` (только active participants, без participant текущего пользователя), дефолты; `timezones` — datalist распространённых зон (Москва, Калининград, Екатеринбург, Новосибирск, Владивосток) + текущее значение.
- `POST /app/projects/new`: принять `participant_ids: list[str] = Form(default=[])`, конвертировать `rate_rub` (Decimal → int*100), вызвать `projects.create_project`; `values` сохранить для повторного рендера; `ProjectError` → `web.render` с `error`, `status_code=err.status`.
- `GET /app/projects/{id}`: `_project_for_page(db, context, project_id, allow_member=True)`. `members = projects.list_project_members`; `participants_available` — active participants, не входящие в активные члены; `policy = projects.project_policy`.
- Member/update/archive/update-project: вызвать домен, поймать `ProjectError` → рендер страницы с `error` (или redirect с `?error=`? Лучше рендер с ошибкой, чтобы сохранить контекст). Для простоты: `ProjectError` → `web.render("project.html", ..., status_code=err.status)`.

- [ ] **Step 4: Реализовать шаблоны.**

`projects.html`:
- `{% extends "shell.html" %}`; `active_section="projects"`.
- PageHeader: `{{ 'Мои проекты' if is_developer else 'Проекты' }}`; primary `Добавить проект` только `can_manage`.
- Фильтры: форма GET с `q` и переключателем `archived` (активные/архив).
- Таблица: название (ссылка), статус-бейдж, команда (число), ставка/оценка (только `money_visible`), создан, действия.
- Пустое состояние: «Создайте первый проект» + кнопка; для developer — «Вас ещё не добавили в проект».
- Часы/начислено/доля — `—` с `title="Появится в Фазе 3"`.

`project_new.html`:
- `x-data="{ step: 1 }"`; 3 шага: «Основное», «Деньги», «Команда» + «Проверка».
- Шаг 1: name, description, timezone (`input` + `datalist` распространённых зон), currency (select RUB/USD/EUR), repo.
- Шаг 2: rate_rub (`type="number" step="1" min="1"`), valuation_rub, daily_cap_hours, cash_share_pct, start_date.
- Шаг 3: чекбоксы `participant_ids` из `people`; участник текущего пользователя исключён и показан строкой «Вы — директор проекта»; если список пуст — текст «Сначала пригласите людей» + ссылка `/app/people`.
- Проверка: `x-text` для введённых значений; кнопка «Создать проект».
- Прогресс: 4 маркера, `aria-current="step"`; кнопки «Назад/Далее»; `prefers-reduced-motion` не анимировать.
- Ошибка: alert сверху; форма сохраняет введённые значения через `value="{{ values.name }}"`.

`project.html`:
- Header: название, бейдж `active/archived`, дата создания, primary «Добавить участника» (вкладка team) или «Архивировать». Для архивного проекта мутационные кнопки скрыты, показан текст «Проект в архиве».
- Stats: ставка, оценка, дневной кап, cash share, команда (для `money_visible`); для developer — только команда и статус.
- Вкладки: `Обзор`, `Команда`, `Настройки` (только manager); `Время и флаги`, `Деньги`, `Договоры`, `Бухгалтерия` — `aria-disabled="true"` с подписью «следующая фаза».
- Обзор: описание, repo, политика v1, ставка/оценка; для developer — без денег.
- Команда: таблица `Имя`, `Роль`, `Логин` (только manager), действия (только manager); форма добавления (select participant + role); для developer — только чтение, без email и действий.
- Настройки: форма name/description/repo; блок архива с `onsubmit="return confirm('Архивировать проект?')"`.
- Ошибка/успех: alert.

- [ ] **Step 5: Добавить CSS.**

В `app.css` добавить:
- `.table-wrap { overflow-x: auto; }`, `.table { width: 100%; border-collapse: collapse; }`, `.table th/td { padding; border-bottom; text-align: left; }`, `.table th { font-size: 12px; color: var(--muted); text-transform: uppercase; }`.
- `.badge`, `.badge--ok`, `.badge--muted`, `.badge--danger`.
- `.tabs`, `.tab`, `.tab--active`, `.tab[aria-disabled="true"]`.
- `.wizard`, `.wizard__steps`, `.wizard__step`, `.wizard__step--active`, `.wizard__nav`.
- `.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }`; на мобильном — 1 колонка.
- `.field select, .field textarea` — те же стили, что `.field input`.
- `.toolbar` — flex с gap.
- Мобильные правила в существующих media queries; таблицы скроллятся, не ломают экран.

- [ ] **Step 6: PASS.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: PASS.

- [ ] **Step 7: PASS.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: PASS.

---

## Task 6: UI — люди и приглашения

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Create: `apps/partner_server/templates/people.html`
- Modify: `apps/partner_server/static/app.css`
- Test: `tests/test_projects.py`

**Interfaces:**
- Produces routes:
  - `GET /app/people` — `company_admin`, `director`; контекст: `people`, `invitations`, `roles` (только `models.MEMBERSHIP_ROLES`, без `superadmin`), `created`, `invite_result`, `error`, `values`.
  - `POST /app/people` — `company_admin`, `director`; поле `display_name`; успех — 303 `/app/people?created=1`; ошибка — рендер с `error`.
  - `POST /app/people/invite` — `company_admin`, `director`; поля `email`, `role`, `name`; при успехе **рендер** `people.html` 200 с `invite_result={email, role, url, email_queued}` (ссылка показывается один раз, без redirect); при `PeopleError` — рендер с ошибкой/значениями.
- Все POST вызывают `web.require_csrf(request, csrf_token, context.session)`.
- Все страницы рендерятся через `web.render(..., auth_context=context)`.
- `POST /app/people/invite` использует `people.invite_person`, `notify.queue` и `BackgroundTasks`; фоновая доставка — `_deliver_invitation_email` из `cabinet_api.py` (не дублировать), `email_queued = bool(settings.smtp_host)`.

**Порядок маршрутов:** `/app/people*` объявить **до** `@router.get("/app/{section}")`.

- [ ] **Step 1: Написать падающий UI-тест.**

```python
def test_people_page_and_invite_link(client, factory, captured_email):
    # GET /app/people → 200, таблицы людей и приглашений
    # POST /app/people → 303
    # POST /app/people/invite → 200, invite_result.url содержит /app/invitations/
    # ссылка видна в HTML; invitation pending; email отправлен; raw token не в БД/аудите
```

- [ ] **Step 2: FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: FAIL — страница/маршрут отсутствует.

- [ ] **Step 3: Реализовать маршруты.** `GET /app/people`: `people.list_people`, `people.list_pending_invitations`, `auth.ROLE_LABELS`; `POST /app/people`: `people.create_person`; `POST /app/people/invite`: `people.invite_person` → `notify.queue(kind="auth_invitation", recipient=invitation.email, payload={"invitation_id": ...}, text=..., tenant_id=context.tenant.tenant_id)` → `background_tasks.add_task(_deliver_invitation_email, db.get_bind(), notification_id)` → рендер с `invite_result`.

- [ ] **Step 4: Реализовать `people.html`.**

- PageHeader «Люди», primary «Пригласить».
- Таблица людей: имя, email, роль в компании, проектов, статус.
- Таблица приглашений: email, роль, истекает, статус.
- Две формы: «Добавить человека» (`display_name`) и «Пригласить по почте» (`email`, `role`, `name`).
- `invite_result`: alert с `readonly` input `value="{{ invite_result.url }}"` и текстом «Ссылка показывается один раз. Скопируйте её сейчас.»; `email_queued` — «Письмо поставлено в очередь» / «SMTP не настроен — передайте ссылку вручную».
- Ошибки — alert, значения формы сохраняются.

- [ ] **Step 5: Добавить CSS.**

`.invite-link input` — monospace, readonly; остальные таблицы/бейджи/формы уже добавлены в Task 5.

- [ ] **Step 6: PASS.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_projects.py -q`
Expected: PASS.

- [ ] **Step 7: Ручной smoke (Playwright MCP или браузер).**

```powershell
$env:PARTNER_DB_URL = "sqlite:///./data/partner_server.db"
$env:PARTNER_BOOTSTRAP_EMAIL = "owner@example.com"
$env:PARTNER_BOOTSTRAP_PASSWORD = "change-me-strong"
$env:PARTNER_BOOTSTRAP_NAME = "Владелец"
E:\projects\partner\.venv\Scripts\python.exe -m uvicorn partner_server.main:app --host 127.0.0.1 --port 8080
```

Проверить: вход → «Проекты» → «Добавить проект» → 3 шага → создан проект со ставкой/оценкой → «Люди» → приглашение (ссылка видна) → принятие приглашения в другом окне → добавление человека в команду → архив. Desktop 1440 и mobile 375; 0 ошибок в консоли.

---

## Task 7: Документация и финальная проверка

**Files:**
- Modify: `docs/03-architecture/data-model.md`
- Modify: `docs/03-architecture/overview.md`
- Modify: `docs/04-security/threat-model.md`
- Modify: `docs/07-ops/installation.md`
- Generated: `docs/03-architecture/api-reference.md`

- [ ] **Step 1: `data-model.md`.**

Добавить:
- `projects`: `description`, `currency`, `name_key`, `archived_at`, `created_at`, `created_by`; правило уникальности имени.
- `participants.user_id` и уникальность `(tenant_id, user_id)`.
- `project_members`: поля, роли, уникальность `(project_id, participant_id)`, soft-remove.
- Эндпоинты `/v1/projects*`, `/v1/people*`, страницы `/app/projects*`, `/app/people`.
- Правило: команда проекта — participants; приглашение создаёт participant при принятии.

- [ ] **Step 2: `overview.md`.**

Добавить поток: «директор создаёт проект → политика/ставка/оценка → команда → приглашение → принятие → добавление в проект». Указать роли и ограничения (superadmin/lawyer/accountant — позже).

- [ ] **Step 3: `threat-model.md`.**

Добавить:
- cookie-сессии для ролевых `/v1/*` + CSRF-заголовок;
- tenant isolation и 404 вместо 403 для чужих ID;
- приглашения: одноразовый токен, ссылка один раз, email-failure не отменяет;
- XSS в названиях проектов — Jinja autoescape;
- последний директор и архив вместо удаления.

- [ ] **Step 4: `installation.md`.**

Добавить smoke-сценарий Фазы 2 (bootstrap → вход → проект → приглашение → команда). Новых env-переменных нет; использовать существующие `PARTNER_PUBLIC_BASE_URL`, `PARTNER_SMTP_*`.

- [ ] **Step 5: Сгенерировать API-справочник.**

```powershell
E:\projects\partner\.venv\Scripts\python.exe tools\openapi_digest.py
E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_openapi_digest.py -q
```

Expected: PASS.

- [ ] **Step 6: Полная проверка.**

```powershell
cd E:\projects\partner\partner
E:\projects\partner\.venv\Scripts\python.exe -m pytest -q
E:\projects\partner\.venv\Scripts\python.exe -m ruff check .
E:\projects\partner\.venv\Scripts\python.exe -m alembic upgrade head
E:\projects\partner\.venv\Scripts\python.exe -m alembic check
E:\projects\partner\.venv\Scripts\python.exe tools\build_docs_site.py --out docs-site
```

Expected: все тесты PASS (325 + новые), ruff OK, alembic без drift, docs-site собирается.

- [ ] **Step 7: Проверить, что старые тесты не сломаны.**

Особое внимание:
- `tests/test_auth.py` — принятие приглашения теперь создаёт participant; существующие проверки membership/user не должны меняться.
- `tests/test_dashboard.py`, `tests/test_tenant.py` — прямое создание `Project` без `name_key` допустимо (NULL), уникальный индекс не конфликтует.
- `tests/test_connectors.py`, `tests/test_audit_fixes.py` — несколько проектов в одном tenant с `name_key=NULL` допустимы.
- `tests/test_openapi_digest.py` — обновлённый файл совпадает.

---

## Финальные критерии приемки Фазы 2

1. Директор создаёт проект из UI: название, часовой пояс, ставка, оценка, дата старта; после создания видны политика v1, ставка и оценка.
2. Проект автоматически получает участие директора; команда добавляется из существующих людей.
3. Человека можно пригласить по почте; ссылка показывается один раз; после принятия он появляется в «Людях» и может быть добавлен в проект.
4. Дубликат имени проекта без учёта регистра → 409; частичных записей нет.
5. Чужие проекты/люди недоступны (404 + аудит); разработчик видит только свои проекты и состав команды, без денег и настроек.
6. Архив скрывает проект из списка по умолчанию, но прямой просмотр и аудит работают; изменения архивного проекта запрещены.
7. Все мутации требуют CSRF; отсутствие токена → 403.
8. `alembic check` без drift; `ruff` чист; полный `pytest` зелёный; docs-site собирается.
9. Ручной smoke на desktop и mobile без ошибок консоли.
10. Незакоммиченные материалы руководств (`docs/09-delivery/`, `docs/11-manuals/`, `tools/build_manuals.py`) не тронуты.
