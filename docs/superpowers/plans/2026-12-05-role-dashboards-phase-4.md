# Phase 4: Юридические договоры — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Довести юридические договоры от черновика до подписанного PDF: реестр и карточка у директора/юриста, экран «Документы» у разработчика, статусная машина, файлы, аудит и уведомления.

**Architecture:** Новый доменный модуль `contracts.py` хранит статусную машину и операции с файлами; PDF рендерится существующим `legal.py`, у которого разделяются рендер и доставка письма. Cookie-JSON-API добавляется в `cabinet_api.py`, HTML-страницы — в `app_routes.py`; данные — таблицы `contracts`/`contract_events` и колонка `legal_documents.contract_id` (миграция `0014`). Файлы лежат только в `PARTNER_LEGAL_DOCS_DIR`, имена генерирует сервер.

**Tech Stack:** Python 3.11+, FastAPI, SQLAlchemy 2, Alembic, Jinja2 + HTMX, SQLite/PostgreSQL, pytest, ruff.

**Spec:** `docs/superpowers/plans/2026-12-01-role-dashboards.md` (§4.3–4.4, §5, §6.2, Phase 4), `docs/06-legal/legal-module.md`, `docs/02-policy/equity-model.md`, `docs/04-security/threat-model.md`.

## Global Constraints

- Статусы строго: `draft`, `sent`, `viewed`, `signed`, `declined`, `expired`. Типы Phase 4: `contract`, `amendment`.
- Разрешённые переходы: `draft→sent`; `sent→viewed|signed|declined|expired|sent` (повторная отправка); `viewed→signed|declined|expired`; `signed`, `declined`, `expired` — терминальные. Повторная отправка разрешена только из `sent`.
- Роли: `company_admin`, `director`, `lawyer` управляют договорами; `developer` видит и подписывает только свои; `accountant` — 403. `superadmin` без tenant — 403.
- Tenant isolation: чужой проект/участник/договор — 404, событие `cross_tenant_denied`/`access.denied` в аудит; существование чужих ID не раскрывается.
- Все cookie-мутации требуют CSRF (`X-CSRF-Token` для JSON, `csrf_token` для форм). Multipart-форма тоже передаёт `csrf_token`.
- Нельзя отправить договор без утверждённого шаблона и без email получателя; нельзя подписать без PDF-файла; нельзя перезаписать уже подписанный файл.
- Подписанный файл: только PDF (`%PDF-`), расширение `.pdf`, размер ≤ `PARTNER_CONTRACT_SIGNED_MAX_MB` (по умолчанию 10 МБ); имя файла генерирует сервер; запись атомарная; путь резолвится только внутри `PARTNER_LEGAL_DOCS_DIR`.
- `contract_events` — append-only; никаких удалений договоров и событий. Все мутации пишут аудит.
- Суммы/ставки не пересчитываются: договор ссылается на политику/данные, закрытые дни не меняются.
- Индивидуальные ставки участников: UI входит в Phase 4 (Task 9), API `/v1/participant-rates` уже существует.
- Не трогать незакоммиченные manuals (`docs/09-delivery`, `docs/11-manuals`, `build_manuals.py`, `test_manuals.py`, README/CI/`build_docs_site.py`).

## Review Focus

1. **Загрузка файла:** пустой, не-PDF, PDF-расширение с чужим содержимым, файл >10 МБ — отклоняются до записи; в каталоге не остаётся мусора.
2. **Доступ к файлу:** чужой tenant/участник/договор — 404 и аудит, путь к файлу не попадает в ответ; прямой путь с `..` невозможен.
3. **Терминальные статусы:** `signed`/`declined`/`expired` не отправляются, не напоминаются и не подписываются повторно; повторная отправка только из `sent`.
4. **Неполные данные:** нет утверждённого шаблона, нет email у участника, отсутствует поле шаблона — 422 без создания договора/письма и без «полуготового» файла.
5. **Повторная подпись:** второй upload не перезаписывает существующий подписанный файл и возвращает 409.

---

## File Structure

**Создать:**
- `apps/partner_server/contracts.py` — константы, статусная машина, доменные операции, файлы, сериализация.
- `migrations/versions/0014_contracts.py` — таблицы `contracts`, `contract_events`, колонка/индекс `legal_documents.contract_id`.
- `apps/partner_server/templates/project/contracts.html` — реестр проекта + форма создания.
- `apps/partner_server/templates/contract.html` — карточка и таймлайн договора.
- `apps/partner_server/templates/documents.html` — экран разработчика.
- `tests/test_contracts.py` — домен, статусы, файлы, сериализация.
- `tests/test_contracts_api.py` — `/v1/contracts*`, `/v1/me/documents*`, права.
- `tests/test_contracts_ui.py` — страницы директора/юриста/разработчика.
- `tests/test_rates_ui.py` — редактор индивидуальных ставок в «Команде».

**Изменить:**
- `apps/partner_server/models.py` — `Contract`, `ContractEvent`, `LegalDocument.contract_id`.
- `apps/partner_server/legal.py` — `render_document` + `deliver_document`, `generate_document` как обёртка; `contract_id` в `LegalDocument`.
- `apps/partner_server/config.py` — TTL, напоминание, лимит файла.
- `apps/partner_server/cabinet_api.py` — cookie-API договоров и `/v1/me/documents`.
- `apps/partner_server/app_routes.py` — вкладка «Договоры», карточка, скачивание, `/app/documents`.
- `apps/partner_server/templates/project.html` — активная вкладка «Договоры», скрытие вкладок у юриста.
- `apps/partner_server/templates/project/team.html` — текущая индивидуальная ставка и форма новой ставки.
- `apps/partner_server/projects.py`, `apps/partner_server/routes.py` — общий доменный помощник создания индивидуальной ставки.
- `apps/partner_server/static/app.css` — таймлайн, статусы, file input.
- `tests/conftest.py` — фикстура `legal_ready`.
- `docs/03-architecture/data-model.md`, `docs/03-architecture/overview.md`, `docs/03-architecture/api-reference.md`, `docs/04-security/threat-model.md`, `docs/06-legal/legal-module.md`, `CHANGELOG.md`.

**Перед стартом:** создать `feature/role-dashboards-phase-4` от `main` (не работать в `main`), выполнить `alembic upgrade head`, `pytest -q`, `ruff check .` и зафиксировать базовую линию.

---

### Task 1: Схема `contracts`/`contract_events` и статусная машина

**Files:**
- Modify: `apps/partner_server/models.py` (после `LegalDocument`, до `Dispute`)
- Create: `apps/partner_server/contracts.py`
- Create: `migrations/versions/0014_contracts.py`
- Test: `tests/test_contracts.py`

**Interfaces:**
- Produces: `models.Contract`, `models.ContractEvent`, `models.LegalDocument.contract_id: str | None`.
- Produces: `contracts.CONTRACT_STATUSES`, `CONTRACT_KINDS`, `STATUS_LABELS`, `KIND_LABELS`, `ContractError`, `can_transition(current: str, target: str) -> bool`.

- [ ] **Step 1: Написать падающий тест статусов и модели**

```python
# tests/test_contracts.py
import hashlib
import pathlib

import pytest
from sqlalchemy import select

from partner_server import auth, contracts, models
from partner_server.config import settings


def test_status_machine_allows_only_declared_transitions():
    assert contracts.can_transition("draft", "sent") is True
    assert contracts.can_transition("sent", "viewed") is True
    assert contracts.can_transition("sent", "signed") is True
    assert contracts.can_transition("sent", "sent") is True       # resend
    assert contracts.can_transition("viewed", "signed") is True
    assert contracts.can_transition("viewed", "expired") is True
    for terminal in ("signed", "declined", "expired"):
        assert contracts.can_transition(terminal, "sent") is False
        assert contracts.can_transition(terminal, "signed") is False
    assert contracts.can_transition("draft", "viewed") is False


def test_contract_defaults_and_event_shape(factory):
    with factory() as s:
        c = models.Contract(
            contract_id="cnt-1", tenant_id="fonii", project_id="partner",
            participant_id="dev1", kind="contract", status="draft",
            template_version="2.0", created_by="user:usr-1",
            created_at="2026-12-05T00:00:00+00:00",
            updated_at="2026-12-05T00:00:00+00:00",
        )
        s.add(c)
        s.add(models.ContractEvent(
            event_id="evt-1", contract_id="cnt-1", tenant_id="fonii",
            project_id="partner", type="created", actor="user:usr-1",
            payload_json={}, created_at="2026-12-05T00:00:00+00:00",
        ))
        s.commit()
        assert s.get(models.Contract, "cnt-1").status == "draft"
        assert s.get(models.ContractEvent, "evt-1").type == "created"
```

- [ ] **Step 2: Запустить тест и увидеть FAIL**

Run: `pytest tests/test_contracts.py -v`
Expected: FAIL — `ImportError`/`AttributeError` для `contracts`/`models.Contract`.

- [ ] **Step 3: Добавить модели**

`models.Contract`:
- `__tablename__ = "contracts"`.
- Поля: `contract_id` PK `String(64)`; `tenant_id` `String(64)`; `project_id` FK `projects.project_id`; `participant_id` FK `participants.participant_id`; `kind` `String(32)` default `contract`; `status` `String(16)` default `draft`; `template_version` `String(32)`; `document_id` FK `legal_documents.document_id` nullable; `recipient` `String(255)` nullable; `sent_at`, `viewed_at`, `signed_at`, `declined_at`, `expires_at`, `reminder_at` — `String(32)` nullable; `signed_file` `String(512)` nullable; `signed_sha256` `String(64)` nullable; `decline_reason` `String(2000)` nullable; `created_by` `String(128)`; `created_at`, `updated_at` `String(32)`.
- Ограничения: `CheckConstraint("status IN ('draft','sent','viewed','signed','declined','expired')", name="ck_contracts_status")`, `CheckConstraint("kind IN ('contract','amendment')", name="ck_contracts_kind")`.
- Индексы: `ix_contracts_tenant_status (tenant_id,status)`, `ix_contracts_project_status (project_id,status)`, `ix_contracts_participant_status (participant_id,status)`.

`models.ContractEvent`:
- `__tablename__ = "contract_events"`.
- Поля: `event_id` PK `String(64)`; `contract_id` FK `contracts.contract_id`; `tenant_id`, `project_id` `String(64)`; `type` `String(32)`; `actor` `String(128)`; `payload_json` `JSON` default `dict`; `created_at` `String(32)`.
- Индексы: `ix_contract_events_contract_created (contract_id,created_at)`, `ix_contract_events_tenant_project (tenant_id,project_id)`.

`models.LegalDocument`:
- Добавить `contract_id: Mapped[str | None] = mapped_column(String(64), nullable=True)`.
- В `__table_args__` добавить `Index("ix_legal_documents_contract", "contract_id")`.

- [ ] **Step 4: Создать `contracts.py` с константами и машиной**

```python
CONTRACT_STATUSES = ("draft", "sent", "viewed", "signed", "declined", "expired")
CONTRACT_KINDS = ("contract", "amendment")
STATUS_LABELS = {
    "draft": "Черновик", "sent": "Отправлен", "viewed": "Просмотрен",
    "signed": "Подписан", "declined": "Отклонён", "expired": "Истёк",
}
KIND_LABELS = {"contract": "Договор", "amendment": "Дополнение"}
_ALLOWED = {
    "draft": {"sent"},
    "sent": {"sent", "viewed", "signed", "declined", "expired"},
    "viewed": {"signed", "declined", "expired"},
    "signed": set(), "declined": set(), "expired": set(),
}


class ContractError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def can_transition(current: str, target: str) -> bool:
    return target in _ALLOWED.get(current, set())


def _require_transition(contract: models.Contract, target: str) -> None:
    if not can_transition(contract.status, target):
        raise ContractError(
            "contract_status_invalid",
            f"нельзя перевести договор из {contract.status} в {target}",
            409,
        )
```

`models`/`ContractError` доступны в модуле; при реализации Task 1 импортировать `models` из `.` (как в `legal.py`).

- [ ] **Step 5: Написать миграцию `0014_contracts.py`**

`revision = "0014_contracts"`, `down_revision = "0013_projects_team"`. Повторить идемпотентные помощники `_tables`, `_columns`, `_indexes` из `0013_projects_team.py`.

`upgrade()`:
- Если `"contracts" не в _tables(bind)` — `op.create_table("contracts", ...)` с колонками/CHECK/FK из модели; затем создать 3 индекса, если их нет.
- Если `"contract_events"` нет — `op.create_table(...)` + 2 индекса.
- Если `"contract_id"` нет в `legal_documents` — `op.add_column("legal_documents", sa.Column("contract_id", sa.String(length=64), nullable=True))`; создать `ix_legal_documents_contract`, если нет.

`downgrade()`: удалить индекс/колонку `legal_documents.contract_id` через `op.drop_index` + `batch_alter_table`, затем `contract_events`, затем `contracts` (только если существуют).

- [ ] **Step 6: Проверить миграцию и тесты**

Run:
```powershell
E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_contracts.py -q
E:\projects\partner\.venv\Scripts\python.exe -m alembic upgrade head
E:\projects\partner\.venv\Scripts\python.exe -m alembic check
```
Expected: тесты PASS; `alembic check` — `No new upgrade operations detected`.

- [ ] **Step 7: Commit**

```powershell
git add apps/partner_server/models.py apps/partner_server/contracts.py migrations/versions/0014_contracts.py tests/test_contracts.py
git commit -m "feat(contracts): add schema and state machine [agent]"
```

---

### Task 2: Разделить рендер PDF и доставку письма в `legal.py`

**Files:**
- Modify: `apps/partner_server/legal.py:840-948`
- Test: `tests/test_contracts.py`

**Interfaces:**
- Produces: `legal.render_document(sess, project, *, kind, recipient, data, actor, contract_id=None) -> dict` — создаёт PDF и `LegalDocument`, **не** ставит письмо.
- Produces: `legal.deliver_document(sess, document_id, *, recipient=None, text=None, kind="legal_document") -> dict` — ставит и доставляет email с вложением.
- Consumes: существующие `DOCUMENT_TEMPLATES`, `template_status`, `pdf.render_markdown_pdf`, `notify.queue`, `notify.deliver`.
- `legal.generate_document(...)` сохраняет прежнюю сигнатуру и результат (`status="generated"`, `notification_id`, `email_delivered`).

- [ ] **Step 1: Написать падающие тесты рендера без письма**

```python
def test_render_document_creates_pdf_without_notification(legal_ready, factory):
    from sqlalchemy import func, select
    from partner_server import legal

    with factory() as s:
        project = s.get(models.Project, "partner")
        before = s.scalar(select(func.count()).select_from(models.Notification))
        result = legal.render_document(
            s, project, kind="contract", recipient="dev@example.com",
            data={
                "organization": "ООО ФОНИИ", "legal_entity": "ООО",
                "jurisdiction": "РФ", "participant": "Разработчик",
                "project": "Партнер", "rate_rub_per_hour": "500",
                "cash_share_pct": "0", "payment_terms": "ежемесячно",
                "tax_terms": "НДФЛ", "fixation_terms": "по снапшоту",
                "appendix_ref": "A-1",
            },
            actor="user:usr-1", contract_id="cnt-1",
        )
        after = s.scalar(select(func.count()).select_from(models.Notification))
        doc = s.get(models.LegalDocument, result["document_id"])
        assert doc is not None and doc.contract_id == "cnt-1"
        assert before == after
        assert pathlib.Path(result["pdf_path"]).exists()
        assert result["sha256"] == hashlib.sha256(pathlib.Path(result["pdf_path"]).read_bytes()).hexdigest()


def test_deliver_document_queues_email_with_attachment(legal_ready, factory):
    from partner_server import legal

    with factory() as s:
        project = s.get(models.Project, "partner")
        result = legal.render_document(s, project, kind="contract", recipient="dev@example.com", data=MIN_CONTRACT_DATA, actor="user:usr-1")
        delivery = legal.deliver_document(s, result["document_id"], recipient="dev@example.com", text="Подпишите")
        n = s.get(models.Notification, delivery["notification_id"])
        assert n is not None
        assert n.kind == "legal_document"
        assert n.attachment_path == result["pdf_path"]
        assert n.recipient == "dev@example.com"
```

`MIN_CONTRACT_DATA` — словарь из теста выше, вынести в модуль-уровень `tests/test_contracts.py`.

- [ ] **Step 2: Запустить и увидеть FAIL**

Run: `pytest tests/test_contracts.py::test_render_document_creates_pdf_without_notification -v`
Expected: FAIL — `AttributeError: module ... has no attribute render_document`.

- [ ] **Step 3: Реализовать `render_document`**

Перенести из `generate_document` шаги: проверка `template_status`, выбор `DOCUMENT_TEMPLATES`, `render_template`, создание `document_id`, запись PDF, `sha256`, `LegalDocument(... contract_id=contract_id ...)`, `sess.commit()`. Вернуть словарь без `notification_id`/`email_delivered`:
`{"document_id","kind","template_version","pdf_path","attachment_name","sha256","recipient","actor"}`.

- [ ] **Step 4: Реализовать `deliver_document`**

Загрузить `LegalDocument` по `document_id` (404 `document_not_found` при отсутствии). `recipient = recipient or document.recipient`. Вызвать `notify.queue(..., kind=kind, recipient=recipient, payload={"document_id":..., "kind":..., "template_version":..., "sha256":..., "pdf_path":...}, text=text or f"Документ «{DOCUMENT_TITLES.get(document.kind, document.kind)}» ...", tenant_id=document.tenant_id, project_id=document.project_id, attachment_path=document.pdf_path, attachment_name=f"{document.kind}-{document.project_id}.pdf")`. Записать `document.notification_id`, `sess.commit()`, вызвать `notify.deliver(..., channels=("email",))`. Вернуть `{"notification_id","email_delivered","recipient"}`.

- [ ] **Step 5: Переписать `generate_document` как обёртку**

```python
def generate_document(sess, project, *, kind, recipient, data, actor):
    rendered = render_document(sess, project, kind=kind, recipient=recipient, data=data, actor=actor)
    delivery = deliver_document(sess, rendered["document_id"], recipient=recipient)
    return {**rendered, **delivery, "status": "generated"}
```

- [ ] **Step 6: Проверить старые и новые тесты**

Run: `pytest tests/test_contracts.py tests/test_legal.py -q`
Expected: PASS; существующие `test_legal.py` не меняют поведение.

- [ ] **Step 7: Commit**

```powershell
git add apps/partner_server/legal.py tests/test_contracts.py
git commit -m "refactor(legal): split document rendering from delivery [agent]"
```

---

### Task 3: Создание черновика и реестр договоров

**Files:**
- Modify: `apps/partner_server/contracts.py`
- Test: `tests/test_contracts.py`

**Interfaces:**
- Consumes: `Task 1` (`models.Contract`, `models.ContractEvent`, `ContractError`), `Task 2` (`legal.render_document`), `projects.project_policy`, `projects.is_project_member`.
- Produces:
  - `contracts.create_contract(db, project, *, participant_id: str, kind: str, data: dict, actor: str) -> models.Contract`
  - `contracts.list_contracts(db, *, tenant_id: str, project_id: str | None = None, participant_id: str | None = None, status: str | None = None) -> list[models.Contract]`
  - `contracts.serialize(db, contract: models.Contract) -> dict`
  - `contracts.draft_document(db, contract) -> models.LegalDocument | None`
  - `contracts._participant_email(db, participant) -> str | None` (внутренняя, но используется Task 4)

- [ ] **Step 1: Написать падающие тесты создания/списка**

```python
def test_create_contract_renders_draft_and_links_document(legal_ready, factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
        s.add(models.ProjectMember(member_id="pm-dev1", project_id="partner", participant_id="dev1", role="developer", created_at="2026-12-01T00:00:00+00:00"))
        s.commit()
        contract = contracts.create_contract(
            s, project, participant_id="dev1", kind="contract",
            data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
        )
        assert contract.status == "draft"
        assert contract.template_version == "2.0"
        doc = contracts.draft_document(s, contract)
        assert doc is not None and doc.contract_id == contract.contract_id
        events = s.scalars(
            select(models.ContractEvent)
            .where(models.ContractEvent.contract_id == contract.contract_id)
            .order_by(models.ContractEvent.created_at)
        ).all()
        assert [e.type for e in events] == ["created"]


def test_create_contract_rejects_non_member_and_unknown_kind(legal_ready, factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
        with pytest.raises(contracts.ContractError) as err:
            contracts.create_contract(s, project, participant_id="dev1", kind="contract", data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1")
        assert err.value.code == "participant_not_in_project"
        with pytest.raises(contracts.ContractError) as err:
            contracts.create_contract(s, project, participant_id="dev1", kind="lease", data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1")
        assert err.value.code == "contract_kind_invalid"


def test_list_contracts_filters_and_serializes(legal_ready, factory):
    # создать два договора у dev1 и dev2, проверить фильтры project/participant/status
    # serialize: project_name == "Партнер", participant_name == "Разработчик",
    # status_label == "Черновик", has_signed_file is False
```

`MIN_CONTRACT_DATA_EDITABLE = {"organization": "ООО ФОНИИ", "legal_entity": "ООО", "jurisdiction": "РФ", "payment_terms": "ежемесячно", "tax_terms": "НДФЛ", "fixation_terms": "по снапшоту", "appendix_ref": "A-1"}` — все остальные поля сервис заполняет из проекта/политики.

- [ ] **Step 2: Запустить и увидеть FAIL**

Run: `pytest tests/test_contracts.py -k "create_contract or list_contracts" -v`
Expected: FAIL — `AttributeError` для `create_contract`.

- [ ] **Step 3: Реализовать `create_contract`**

Порядок:
1. `kind in CONTRACT_KINDS`, иначе `ContractError("contract_kind_invalid", ..., 422)`.
2. `participant = db.get(models.Participant, participant_id)`; `participant is None or participant.tenant_id != project.tenant_id` → `ContractError("participant_not_found", ..., 404)`.
3. `projects.is_project_member(db, project, participant_id)` ложно → `ContractError("participant_not_in_project", ..., 422)`.
4. `payload = dict(data)`; `payload.setdefault("participant", participant.display_name)`, `setdefault("project", project.name)`, `setdefault("rate_rub_per_hour", ...)` и `setdefault("cash_share_pct", ...)` из `projects.project_policy(db, project)["params"]`.
5. `contract_id = f"cnt-{uuid.uuid4().hex[:12]}"`.
6. `document = legal.render_document(db, project, kind=kind, recipient=(_participant_email(...) or participant.display_name)[:128], data=payload, actor=actor, contract_id=contract_id)`.
7. Создать `models.Contract(...)`, `models.ContractEvent(type="created", payload_json={"template_version": document["template_version"]})`; `sess.commit()`; вернуть контракт. При исключении: `sess.rollback()`, затем удалить созданный `LegalDocument` отдельным `delete`+`commit` (если он ещё существует) и best-effort удалить PDF (`Path(document["pdf_path"]).unlink(missing_ok=True)`).

- [ ] **Step 4: Реализовать `list_contracts`, `serialize`, `draft_document`**

`list_contracts`: `select(models.Contract).where(tenant_id==...)`, фильтры, `order_by(created_at.desc())`; вызвать `expire_due` (Task 4; до неё — заглушка, которая ничего не делает) и вернуть.

`serialize`: поля `contract_id`, `project_id`, `project_name` (`db.get(models.Project)`), `participant_id`, `participant_name`, `kind`, `kind_label`, `status`, `status_label`, `template_version`, `document_id`, `recipient`, все timestamps, `created_by`, `has_signed_file = bool(signed_file)`.

`draft_document`: `db.get(models.LegalDocument, contract.document_id)`.

- [ ] **Step 5: Проверить тесты**

Run: `pytest tests/test_contracts.py -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add apps/partner_server/contracts.py tests/test_contracts.py
git commit -m "feat(contracts): create drafts and registry [agent]"
```

---

### Task 4: Отправка, напоминание, просмотр, истечение

**Files:**
- Modify: `apps/partner_server/contracts.py`
- Modify: `apps/partner_server/config.py` (поля `contract_ttl_days`, `contract_remind_days`)
- Test: `tests/test_contracts.py`

**Interfaces:**
- Consumes: Task 3.
- Produces:
  - `contracts.send_contract(db, contract, *, actor: str, ttl_days: int | None = None, remind_days: int | None = None) -> models.Contract`
  - `contracts.remind_contract(db, contract, *, actor: str) -> models.Contract`
  - `contracts.mark_viewed(db, contract, *, actor: str) -> models.Contract`
  - `contracts.expire_due(db, rows: list[models.Contract]) -> list[models.Contract]`

- [ ] **Step 1: Написать падающие тесты жизненного цикла**

Локальные хелперы в `tests/test_contracts.py`:
```python
def make_user(s, *, email="dev1@example.com"):
    user = models.User(
        user_id=f"usr-{auth.hash_token(email)[:12]}",
        email=email, password_hash=auth.hash_password("strong-pass-1"),
        name="Разработчик", status="active", created_at=auth.now_iso(),
    )
    s.add(user)
    s.commit()
    return user


def make_draft(s, project, participant_id="dev1"):
    if s.get(models.ProjectMember, f"pm-{participant_id}") is None:
        s.add(models.ProjectMember(
            member_id=f"pm-{participant_id}", project_id=project.project_id,
            participant_id=participant_id, role="developer",
            created_at="2026-12-01T00:00:00+00:00",
        ))
        s.commit()
    return contracts.create_contract(
        s, project, participant_id=participant_id, kind="contract",
        data=MIN_CONTRACT_DATA_EDITABLE, actor="user:usr-1",
    )


def sent_contract(s):
    project = s.get(models.Project, "partner")
    contract = make_draft(s, project)
    s.get(models.Participant, "dev1").user_id = make_user(s).user_id
    s.commit()
    return contracts.send_contract(s, contract, actor="user:usr-1")


def contract_event_types(s, contract):
    return [e.type for e in s.scalars(
        select(models.ContractEvent)
        .where(models.ContractEvent.contract_id == contract.contract_id)
        .order_by(models.ContractEvent.created_at, models.ContractEvent.event_id)
    ).all()]
```

```python
def test_send_requires_email_and_queues_notification(legal_ready, factory):
    with factory() as s:
        project = s.get(models.Project, "partner")
        contract = make_draft(s, project)  # dev1 без user_id
        with pytest.raises(contracts.ContractError) as err:
            contracts.send_contract(s, contract, actor="user:usr-1")
        assert err.value.code == "recipient_email_missing"

        user = make_user(s, email="dev1@example.com")
        s.get(models.Participant, "dev1").user_id = user.user_id
        s.commit()
        sent = contracts.send_contract(s, contract, actor="user:usr-1")
        assert sent.status == "sent"
        assert sent.sent_at and sent.expires_at and sent.reminder_at
        notification = s.scalars(
            select(models.Notification).where(
                models.Notification.project_id == "partner",
                models.Notification.kind == "contract_sent",
            )
        ).one()
        assert notification.recipient == "dev1@example.com"
        assert notification.attachment_path == contracts.draft_document(s, sent).pdf_path
        assert contract_event_types(s, contract) == ["created", "sent"]


def test_resend_only_from_sent_and_keeps_one_contract(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)  # helper: draft + user + send
        first_id = contract.contract_id
        contracts.send_contract(s, contract, actor="user:usr-1")
        assert s.get(models.Contract, first_id).contract_id == first_id
        assert contract_event_types(s, contract) == ["created", "sent", "resent"]
        contracts.mark_viewed(s, contract, actor="user:usr-dev")
        with pytest.raises(contracts.ContractError) as err:
            contracts.send_contract(s, contract, actor="user:usr-1")
        assert err.value.code == "contract_status_invalid"
        assert err.value.status == 409


def test_remind_sent_and_viewed_only(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        contracts.remind_contract(s, contract, actor="user:usr-1")
        assert contract.status == "sent"
        assert contract_event_types(s, contract) == ["created", "sent", "reminded"]
        assert s.scalars(
            select(models.Notification).where(models.Notification.kind == "contract_reminder")
        ).one() is not None
        contracts.mark_viewed(s, contract, actor="user:usr-dev")
        contracts.remind_contract(s, contract, actor="user:usr-1")
        assert contract.status == "viewed"


def test_view_is_idempotent_and_expire_due(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        contracts.mark_viewed(s, contract, actor="user:usr-dev")
        contracts.mark_viewed(s, contract, actor="user:usr-dev")
        assert contract.status == "viewed"
        assert contract_event_types(s, contract) == ["created", "sent", "viewed"]
        contract.expires_at = "2020-01-01T00:00:00+00:00"
        s.commit()
        changed = contracts.expire_due(s, [contract])
        assert changed == [contract]
        assert contract.status == "expired"
        assert contract_event_types(s, contract)[-1] == "expired"
```

- [ ] **Step 2: Запустить и увидеть FAIL**

Run: `pytest tests/test_contracts.py -k "send or remind or viewed or expire" -v`
Expected: FAIL — `AttributeError`.

- [ ] **Step 3: Добавить настройки**

`config.py`:
- `contract_ttl_days: int = 14`; в `from_env`: `int(os.getenv("PARTNER_CONTRACT_TTL_DAYS", "14"))`.
- `contract_remind_days: int = 3`; `int(os.getenv("PARTNER_CONTRACT_REMIND_DAYS", "3"))`.
- `contract_signed_max_mb: int = 10`; `int(os.getenv("PARTNER_CONTRACT_SIGNED_MAX_MB", "10"))`.
Добавить эти переменные в `deploy/.env.example` рядом с `PARTNER_LEGAL_DOCS_DIR`.

- [ ] **Step 4: Реализовать `send_contract`**

`expire_due([contract])`; `_require_transition(contract, "sent")`; `document = draft_document`; нет документа → 422 `contract_document_missing`; email участника через `_participant_email`; нет email → 422 `recipient_email_missing`. `legal.deliver_document(db, contract.document_id, recipient=email, text=f"Договор ... отправлен. Подпишите и загрузите PDF: {public_base}/app/documents")`. Обновить `status`, `recipient`, `sent_at=now_iso()`, `expires_at=_iso_after(days=ttl)`, `reminder_at=_iso_after(days=remind)`, `updated_at`; добавить событие `"sent"`, если старый статус `draft`, иначе `"resent"`; commit.

- [ ] **Step 5: Реализовать `remind_contract`, `mark_viewed`, `expire_due`**

`remind_contract`: `expire_due([contract])`; статус только `sent`/`viewed`, иначе 409; email; `legal.deliver_document(..., text="Напоминание: ...")`; `reminder_at=now+remind_days`; событие `"reminded"`; commit.
`mark_viewed`: `expire_due([contract])`; статус `sent` → `viewed`, `viewed_at=now`, событие `"viewed"`, commit; `viewed` — no-op; иначе 409.
`expire_due`: для каждого `status in ("sent","viewed")` и `expires_at <= now_iso()` → `status="expired"`, `updated_at=now`, событие `"expired"` с `actor="system"`; commit один раз; вернуть изменённые.

- [ ] **Step 6: Проверить тесты**

Run: `pytest tests/test_contracts.py -q`
Expected: PASS, включая `test_list_contracts_filters_and_serializes` (истёкшие строки теперь меняют статус).

- [ ] **Step 7: Commit**

```powershell
git add apps/partner_server/contracts.py apps/partner_server/config.py deploy/.env.example tests/test_contracts.py
git commit -m "feat(contracts): send, remind, view and expire lifecycle [agent]"
```

---

### Task 5: Подписанный PDF и отказ

**Files:**
- Modify: `apps/partner_server/contracts.py`
- Test: `tests/test_contracts.py`

**Interfaces:**
- Consumes: Task 4.
- Produces:
  - `contracts.upload_signed(db, contract, *, content: bytes, filename: str, actor: str) -> models.Contract`
  - `contracts.decline_contract(db, contract, *, reason: str, actor: str) -> models.Contract`
  - `contracts.max_signed_bytes() -> int` — `settings.contract_signed_max_mb * 1024 * 1024`.
  - `contracts.draft_path(contract, document: models.LegalDocument | None) -> pathlib.Path` (404 если файла нет)
  - `contracts.signed_path(contract) -> pathlib.Path` (404 если файла нет; путь только внутри `settings.legal_docs_dir`)
- Константа `contracts.SIGNED_MAX_BYTES` вычисляется из `settings.contract_signed_max_mb * 1024 * 1024` при вызове, не на импорте.

- [ ] **Step 1: Написать падающие тесты файла и отказа**

```python
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"


def test_upload_signed_stores_generated_name_and_hash(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        signed = contracts.upload_signed(
            s, contract, content=PDF, filename="../../evil.pdf",
            actor="user:usr-dev",
        )
        assert signed.status == "signed"
        assert signed.signed_file.startswith("signed/")
        assert signed.signed_file.endswith("-signed.pdf")
        assert signed.signed_sha256 == hashlib.sha256(PDF).hexdigest()
        path = contracts.signed_path(signed)
        assert path.exists() and path.read_bytes() == PDF
        assert "evil" not in signed.signed_file
        assert contract_event_types(s, signed)[-1] == "signed"


def test_upload_signed_rejects_bad_files(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        cases = [
            (b"", "signed.pdf", "contract_file_empty", 422),
            (b"not a pdf", "signed.pdf", "contract_file_not_pdf", 422),
            (PDF, "signed.txt", "contract_file_type", 422),
            (b"%PDF-" + b"0" * (contracts.max_signed_bytes() + 1),
             "signed.pdf", "contract_file_too_large", 413),
        ]
        for content, name, code, status in cases:
            with pytest.raises(contracts.ContractError) as err:
                contracts.upload_signed(
                    s, contract, content=content, filename=name, actor="user:usr-dev"
                )
            assert (err.value.code, err.value.status) == (code, status)
        assert not list((pathlib.Path(settings.legal_docs_dir) / "signed").glob("*"))


def test_upload_signed_conflict_and_terminal_statuses(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        contracts.upload_signed(
            s, contract, content=PDF, filename="signed.pdf", actor="user:usr-dev"
        )
        with pytest.raises(contracts.ContractError) as err:
            contracts.upload_signed(
                s, contract, content=PDF, filename="signed.pdf", actor="user:usr-dev"
            )
        assert (err.value.code, err.value.status) == ("contract_already_signed", 409)
        signed_bytes = contracts.signed_path(contract).read_bytes()
        assert signed_bytes == PDF
        for terminal in ("declined", "expired"):
            contract.status = terminal
            s.commit()
            with pytest.raises(contracts.ContractError) as err:
                contracts.upload_signed(
                    s, contract, content=PDF, filename="signed.pdf",
                    actor="user:usr-dev",
                )
            assert err.value.status == 409


def test_decline_requires_reason_and_is_terminal(legal_ready, factory):
    with factory() as s:
        contract = sent_contract(s)
        for bad in ("", "   ", "no"):
            with pytest.raises(contracts.ContractError) as err:
                contracts.decline_contract(
                    s, contract, reason=bad, actor="user:usr-dev"
                )
            assert err.value.code == "contract_reason_invalid"
        contracts.decline_contract(
            s, contract, reason="не согласен с условиями", actor="user:usr-dev"
        )
        assert contract.status == "declined"
        assert contract_event_types(s, contract)[-1] == "declined"
        for operation in (
            lambda: contracts.send_contract(s, contract, actor="user:usr-1"),
            lambda: contracts.remind_contract(s, contract, actor="user:usr-1"),
        ):
            with pytest.raises(contracts.ContractError) as err:
                operation()
            assert err.value.status == 409
```

- [ ] **Step 2: Запустить и увидеть FAIL**

Run: `pytest tests/test_contracts.py -k "signed or decline" -v`
Expected: FAIL.

- [ ] **Step 3: Реализовать загрузку**

Сначала `expire_due([contract])`; если `contract.status == "signed"` — сразу `ContractError("contract_already_signed", "Договор уже подписан", 409)`. Затем `_require_transition(contract, "signed")`.

Валидация: `content` непустой; `filename.lower().endswith(".pdf")`; `content.startswith(b"%PDF-")`; `len(content) <= max_signed_bytes()`. Ошибки `ContractError` с кодами `contract_file_empty` (422), `contract_file_type` (422), `contract_file_not_pdf` (422), `contract_file_too_large` (413).

Путь: `docs_dir = Path(settings.legal_docs_dir).expanduser(); target_dir = docs_dir/"signed"; target_dir.mkdir(parents=True, exist_ok=True); target = target_dir/f"{contract.contract_id}-signed.pdf"`. Писать во временный `target.with_suffix(".pdf.tmp")`, затем `os.replace`. `signed_file = f"signed/{target.name}"`. Установить `signed_sha256`, `signed_at`, `status="signed"`, `updated_at`, событие `"signed"` с `{"sha256":..., "size": len(content)}`, commit. При ошибке commit — удалить файл.

`draft_path`: `Path(document.pdf_path)`; `resolve()` и проверка `is_relative_to(docs_dir.resolve())`; если файла нет — 404 `contract_file_missing`.
`signed_path`: если `signed_file` пуст — 404; путь `docs_dir/signed_file`; та же проверка.

- [ ] **Step 4: Реализовать отказ**

`expire_due([contract])`; `_require_transition(contract, "declined")`; `reason = (reason or "").strip()`; `5 <= len(reason) <= 2000`, иначе 422 `contract_reason_invalid`; `status="declined"`, `declined_at=now`, `decline_reason=reason`, событие `"declined"`, commit.

- [ ] **Step 5: Проверить**

Run: `pytest tests/test_contracts.py -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add apps/partner_server/contracts.py tests/test_contracts.py
git commit -m "feat(contracts): signed pdf upload and decline [agent]"
```

---

### Task 6: Cookie-JSON-API `/v1/contracts` и `/v1/me/documents`

**Files:**
- Modify: `apps/partner_server/cabinet_api.py`
- Modify: `tests/conftest.py` (фикстура `legal_ready`)
- Test: `tests/test_contracts_api.py`

**Interfaces:**
- Consumes: Tasks 3–5.
- Produces:
  - `GET /v1/contracts?project_id=&participant_id=&status=`
  - `POST /v1/contracts` (`ContractCreateIn`)
  - `POST /v1/contracts/{contract_id}/send`
  - `POST /v1/contracts/{contract_id}/remind`
  - `POST /v1/contracts/{contract_id}/signed` (`UploadFile`)
  - `GET /v1/contracts/{contract_id}/file?variant=draft|signed`
  - `GET /v1/me/documents`
  - `GET /v1/me/documents/{contract_id}/file?variant=draft|signed`
  - `POST /v1/me/documents/{contract_id}/signed`
  - `POST /v1/me/documents/{contract_id}/decline`
- Ошибки домена → `HTTPException(err.status, {"code": err.code, "detail": err.message})`.
- `GET` файла отдаёт `FileResponse` с `media_type="application/pdf"`, `filename=f"{contract.kind}-{contract.contract_id}.pdf"` и `headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}`.

- [ ] **Step 1: Добавить фикстуру `legal_ready` в `tests/conftest.py`**

```python
@pytest.fixture()
def legal_ready(tmp_path, factory):
    from partner_server import legal
    from partner_server.config import settings

    old = settings.legal_file
    old_docs = settings.legal_docs_dir
    path = tmp_path / "legal.yaml"
    object.__setattr__(settings, "legal_file", str(path))
    object.__setattr__(settings, "legal_docs_dir", str(tmp_path / "legal-docs"))
    legal.approve_templates(path, version="2.0", actor="lawyer")
    try:
        yield path
    finally:
        object.__setattr__(settings, "legal_file", old)
        object.__setattr__(settings, "legal_docs_dir", old_docs)
```

- [ ] **Step 2: Написать падающие API-тесты**

`tests/test_contracts_api.py` использует локальные хелперы из `tests/test_phase3_api.py` (скопировать `make_user`, `make_membership`, `csrf_from`, `login`, `api_csrf`) и дополнительно:
- `make_director(factory)`; `make_developer(factory)` создаёт user + membership `developer` + `Participant(user_id=...)` + `ProjectMember`.
- `create_contract(client, csrf, **overrides)` — POST JSON.

Тесты (каждый — отдельная функция):
- `test_contract_api_requires_csrf_and_roles`: director без `X-CSRF-Token` → 403; accountant → 403; lawyer list → 200.
- `test_contract_api_create_list_send_remind`: director создаёт draft (201), список содержит его; send → sent + Notification `contract_sent`; remind → `contract_reminder`; повторный send → event `resent`.
- `test_contract_api_tenant_isolation`: чужой project_id/contract_id → 404; в `audit_logs` есть `cross_tenant_denied`; чужой договор не попадает в список.
- `test_contract_api_audit_actions`: после create/send/signed в `audit_logs` есть `contract.create`, `contract.send`, `contract.signed` с `tenant_id`/`project_id` и актором `user:<id>`.
- `test_contract_api_upload_signed_and_download`: multipart PDF с CSRF → signed; `GET /v1/contracts/{id}/file?variant=signed` → 200, `content-type: application/pdf`; не-PDF → 422; повторный upload → 409.
- `test_me_documents_only_own_and_marks_viewed`: developer видит только свой; чужой contract_id → 404; `GET /v1/me/documents/{id}/file?variant=draft` переводит `sent→viewed` и добавляет событие; `POST /v1/me/documents/{id}/signed` работает; `decline` с reason работает.
- `test_me_documents_forbidden_for_manager`: director на `/v1/me/documents` → 403.

- [ ] **Step 3: Запустить и увидеть FAIL**

Run: `pytest tests/test_contracts_api.py -q`
Expected: FAIL — 404 на новые маршруты.

- [ ] **Step 4: Реализовать API в `cabinet_api.py`**

Добавить Pydantic-модели:
```python
class ContractCreateIn(BaseModel):
    project_id: str = Field(min_length=1, max_length=64)
    participant_id: str = Field(min_length=1, max_length=64)
    kind: str = Field(pattern=r"^(contract|amendment)$")
    data: dict = Field(default_factory=dict)

class ContractDeclineIn(BaseModel):
    reason: str = Field(min_length=5, max_length=2000)
```

Добавить константу `CONTRACT_ROLES = ("company_admin", "director", "lawyer")` и хелперы:
- `_contract_or_404(db, context, contract_id)`: договор по ID; `contract.tenant_id != context.tenant.tenant_id` → audit `cross_tenant_denied` + 404.
- `_participant_contract_or_404(db, context, contract_id)`: договор + `participant.user_id == context.user.user_id`; иначе audit `access.denied` + 404.
- `_file_response(contract, variant)`: variant `draft` → `contracts.draft_path(contract, contracts.draft_document(db, contract))`; `signed` → `contracts.signed_path(contract)`; `FileResponse`.

Маршруты:
- `GET /contracts` — `Depends(company_roles(*CONTRACT_ROLES))`; `project_id` опционален; если задан — `_project_for_context`; `contracts.list_contracts`; вернуть `{"contracts": [serialize...]}`.
- `POST /contracts` — `_csrf`; `_project_for_context`; `_ensure_members_in_tenant`; `contracts.create_contract`; `audit.record(action="contract.create", new_value={"status":"draft","kind":...})`; 201.
- `POST /contracts/{id}/send` — `_csrf`; `_contract_or_404`; `contracts.send_contract`; audit `contract.send`/`contract.resent`; вернуть serialize.
- `POST /contracts/{id}/remind` — `_csrf`; `_contract_or_404`; `contracts.remind_contract`; audit `contract.remind`.
- `POST /contracts/{id}/signed` — `_csrf`; `_contract_or_404`; `async def`, `file: UploadFile = File(...)`; `content = await file.read()`; `contracts.upload_signed`; audit `contract.signed`.
- `GET /contracts/{id}/file` — `company_roles(*CONTRACT_ROLES)`; `_contract_or_404`; `_file_response`.
- `GET /me/documents` — `Depends(web.require_api_auth)`; роль только `developer`, иначе 403; participant по user; `contracts.list_contracts(participant_id=...)`.
- `GET /me/documents/{id}/file` — developer; `_participant_contract_or_404`; если `variant=="draft"` и статус `sent` → `contracts.mark_viewed` + audit `contract.viewed`; `_file_response`.
- `POST /me/documents/{id}/signed` — `async def`; developer; `_participant_contract_or_404`; `UploadFile`; upload; audit `contract.signed`.
- `POST /me/documents/{id}/decline` — developer; `_participant_contract_or_404`; `_csrf`; `decline_contract`; audit `contract.declined`.

Добавить `File`, `UploadFile`, `FileResponse` в импорты `cabinet_api.py`; новым маршрутам дать `tags=["contracts"]`.

- [ ] **Step 5: Проверить API-тесты**

Run: `pytest tests/test_contracts_api.py -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```powershell
git add apps/partner_server/cabinet_api.py tests/conftest.py tests/test_contracts_api.py
git commit -m "feat(contracts): cookie JSON API for managers and developers [agent]"
```

---

### Task 7: UI директора/юриста — вкладка «Договоры» и карточка

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Modify: `apps/partner_server/templates/project.html`
- Create: `apps/partner_server/templates/project/contracts.html`
- Create: `apps/partner_server/templates/contract.html`
- Modify: `apps/partner_server/static/app.css`
- Test: `tests/test_contracts_ui.py`

**Interfaces:**
- Consumes: Tasks 3–6.
- Produces routes:
  - `GET /app/projects/{project_id}?tab=contracts` (manager/lawyer)
  - `POST /app/projects/{project_id}/contracts`
  - `POST /app/contracts/{contract_id}/send`
  - `POST /app/contracts/{contract_id}/remind`
  - `POST /app/contracts/{contract_id}/signed` (multipart)
  - `GET /app/contracts/{contract_id}` — карточка
  - `GET /app/contracts/{contract_id}/file?variant=draft|signed`

- [ ] **Step 1: Написать падающие UI-тесты**

`tests/test_contracts_ui.py` (хелперы логина как в `tests/test_phase3_ui.py`):
- `test_project_contracts_tab_renders_registry_and_create_form(legal_ready)`: director заходит в проект → `?tab=contracts` → 200, есть «Договоры», select участников, форма.
- `test_director_creates_sends_and_opens_contract_card`: POST создания → 303; строка со статусом «Черновик»; POST send → 303; карточка содержит «Отправлен», «История», событие `sent`; download draft → `application/pdf`.
- `test_lawyer_sees_only_contracts_tab`: lawyer на `?tab=team` → 303 на `?tab=contracts`; на `?tab=contracts` → 200; в HTML нет «Время и флаги»/«Деньги».
- `test_contract_ui_upload_signed_and_xss`: upload signed PDF через форму → 303, статус «Подписан»; участник с именем `<script>alert(1)</script>` экранируется (`&lt;script&gt;`).
- `test_developer_cannot_open_project_contracts_tab`: developer `?tab=contracts` → 303 на `?tab=overview` (или 404, но не данные).

- [ ] **Step 2: Запустить и увидеть FAIL**

Run: `pytest tests/test_contracts_ui.py -q`
Expected: FAIL — 404/нет вкладки.

- [ ] **Step 3: Расширить контекст проекта в `app_routes.py`**

- `PROJECT_TABS = (..., "contracts")`; `CONTRACT_ROLES = ("company_admin", "director", "lawyer")`.
- `PROJECT_PAGE_ROLES` добавить `"lawyer"`.
- `project_page`: если роль `lawyer` и `tab != "contracts"` → 303 на `?tab=contracts&month=...`; если `tab == "contracts"` и роль не в `CONTRACT_ROLES` → 303 на `?tab=overview`.
- `_project_page_context`: `contracts_visible = context.role in CONTRACT_ROLES`; загружать `available` участников, если `money_visible or contracts_visible`; если `tab == "contracts"` — `contract_rows = contracts.list_contracts(db, tenant_id=..., project_id=..., status=status_filter, participant_id=participant_filter)`; `contract_events` не нужны в реестре.
- Контекст: `contracts_visible`, `contracts_rows`, `contracts_statuses=contracts.STATUS_LABELS`, `contracts_kinds=contracts.KIND_LABELS`, `contract_status`/`contract_participant` фильтры, `month`.
- `_render_project`/`_project_page_context` не должны вызывать `insights.project_month` для lawyer? Он вызывается всегда; для lawyer это раскрытие сумм в контексте, но не в шаблоне. Безопаснее: при `contracts_only` не вычислять `summary`/`time_data`; вернуть нулевые/None. В шаблоне lawyer видит только contracts. Реализовать: `contracts_only = context.role == "lawyer"`; если true — `summary=None`, `time_data=None`, `own_equity=None`, `money_visible=False`, `equity=None`, `snapshots=[]`; `_serialized_project(include_money=False)`.

- [ ] **Step 4: Добавить HTML-маршруты**

- `POST /app/projects/{project_id}/contracts`: `_page_roles(db, context, *CONTRACT_ROLES)`; CSRF; `_project_for_page`; поля формы `participant_id`, `kind`, `organization`, `legal_entity`, `jurisdiction`, `payment_terms`, `tax_terms`, `fixation_terms`, `appendix_ref`, `month`; собрать `data`; `contracts.create_contract`; audit `contract.create`; 303 на `?tab=contracts&month=...&created=1`. Ошибка `ContractError` → re-render tab contracts с `error` и статусом.
- `POST /app/contracts/{contract_id}/send|remind`: `_page_roles`; CSRF; загрузить договор через локальный `_contract_for_page` (tenant check + audit); вызвать домен; audit; 303 на карточку/реестр с `saved=1`/`error`.
- `POST /app/contracts/{contract_id}/signed`: multipart; `UploadFile`; те же проверки; audit; 303 на карточку.
- `GET /app/contracts/{contract_id}`: manager/lawyer или owner developer; `contracts.contract_events`; `serialize`; `draft_path`/`signed_path` наличие; render `contract.html`.
- `GET /app/contracts/{contract_id}/file`: те же права; variant; `FileResponse`; для developer-owner и draft при `sent` — `mark_viewed` + audit.

`_contract_for_page(db, context, contract_id, *, owner_only=False)`:
- `db.get(models.Contract, id)`; нет/чужой tenant → audit incident + 404.
- `owner_only`: participant.user_id != context.user.user_id → audit access.denied + 404.
- иначе роль в `CONTRACT_ROLES`, иначе 403.

- [ ] **Step 5: Обновить `project.html` и создать шаблоны**

`project.html`:
- Вкладка «Договоры» — ссылка `?tab=contracts&month=...`; активна при `tab == 'contracts'`.
- «Бухгалтерия» остаётся disabled.
- Для `contracts_only` (lawyer) скрыть «Обзор», «Команда», «Время и флаги», «Деньги», «Настройки»; оставить «Договоры».
- Include `project/contracts.html` при `tab == 'contracts' and contracts_visible`.

`project/contracts.html`:
- Заголовок, фильтры `status`/`participant_id` (GET), форма создания (select участников, kind, текстовые поля, hidden `csrf_token`/`month`), таблица: участник, тип, статус (`badge`), отправлен, подписан, напоминание, действия (карточка, send/remind/upload).
- Пустое состояние «Договоров пока нет».

`contract.html`:
- `{% extends "shell.html" %}`; header: project/participant/kind/status badge; действия send/remind/upload/back; метаданные; блок файлов (draft/signed download); таймлайн `contract_events` (type, actor, created_at); ошибки/успех.
- В контекст карточки добавить `can_manage_contract = context.role in CONTRACT_ROLES`; для developer-owner показывать только скачивание и ссылку «Мои документы», без manager-кнопок.

`app.css`: `.timeline`, `.timeline__item`, `.file-row`, `.status-dot`; статусные badge-классы через существующие `.badge--ok/muted/warn` + новые `.badge--info`, `.badge--danger`.

- [ ] **Step 6: Проверить UI и прежние тесты**

Run: `pytest tests/test_contracts_ui.py tests/test_phase3_ui.py -q`
Expected: PASS; Phase 3 UI не сломан.

- [ ] **Step 7: Commit**

```powershell
git add apps/partner_server/app_routes.py apps/partner_server/templates/project.html apps/partner_server/templates/project/contracts.html apps/partner_server/templates/contract.html apps/partner_server/static/app.css tests/test_contracts_ui.py
git commit -m "feat(contracts): manager registry and contract card UI [agent]"
```

---

### Task 8: UI разработчика — `/app/documents`

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Create: `apps/partner_server/templates/documents.html`
- Test: `tests/test_contracts_ui.py`

**Interfaces:**
- Consumes: Tasks 3–6.
- Produces routes:
  - `GET /app/documents` (developer)
  - `GET /app/documents/{contract_id}/file?variant=draft|signed`
  - `POST /app/documents/{contract_id}/signed`
  - `POST /app/documents/{contract_id}/decline`

- [ ] **Step 1: Написать падающие тесты**

- `test_developer_documents_lists_only_own(legal_ready)`: developer `/app/documents` → 200, видит свой договор, не видит чужой; нет «Ставка», «Оценка», «Vmax», чужих сумм.
- `test_developer_download_marks_viewed_and_upload_signed`: GET draft → 200 `application/pdf`, статус в БД `viewed`, событие `viewed`; POST signed multipart → 303, статус `signed`, файл существует.
- `test_developer_declines_and_cannot_touch_foreign`: decline reason → 303, статус `declined`; чужой contract_id → 404; manager на `/app/documents` → 403.
- `test_documents_empty_state`: без договоров — «Документов пока нет».

- [ ] **Step 2: Запустить и увидеть FAIL**

Run: `pytest tests/test_contracts_ui.py -k documents -v`
Expected: FAIL — generic section page без данных.

- [ ] **Step 3: Реализовать маршрут страницы**

`GET /app/documents`:
- `_page_roles(db, context, "developer")`; tenant; participant по user (нет — пустой список).
- `rows = contracts.list_contracts(db, tenant_id=..., participant_id=participant_id)`; `serialize`; render `documents.html` с `active_section="documents"`, `contracts_rows`, `status_labels`, `kinds`.

- [ ] **Step 4: Реализовать файлы/подпись/отказ**

- `GET /app/documents/{contract_id}/file`: `_page_roles(..., "developer")`; `_contract_for_page(owner_only=True)`; variant; draft при `sent` → `mark_viewed` + audit; FileResponse.

Маршрут `/app/documents` объявить **до** catch-all `/app/{section}`, иначе его перехватит `section_page`.
- `POST /app/documents/{contract_id}/signed`: CSRF; owner; `UploadFile`; `upload_signed`; audit; 303 `/app/documents?saved=1`.
- `POST /app/documents/{contract_id}/decline`: CSRF; owner; `reason` Form; `decline_contract`; audit; 303 `/app/documents?saved=1`.

- [ ] **Step 5: Создать `documents.html`**

`{% extends "shell.html" %}`; header «Документы» + описание «Договоры и дополнения по вашим проектам»; flash `saved`/`error`; таблица: проект, тип, статус, отправлен, подписан, действия.
Действия:
- «Скачать черновик» при наличии `document_id`.
- «Скачать подписанный» при `has_signed_file`.
- При `status in ('sent','viewed')` — форма upload (`enctype="multipart/form-data"`, `file`, hidden `csrf_token`) и форма decline (`reason`, hidden `csrf_token`).
- Пустое состояние.

- [ ] **Step 6: Проверить**

Run: `pytest tests/test_contracts_ui.py -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```powershell
git add apps/partner_server/app_routes.py apps/partner_server/templates/documents.html tests/test_contracts_ui.py
git commit -m "feat(contracts): developer documents screen [agent]"
```

---

### Task 9: UI индивидуальных ставок в «Команде»

**Files:**
- Modify: `apps/partner_server/projects.py`
- Modify: `apps/partner_server/routes.py:1618-1668`
- Modify: `apps/partner_server/app_routes.py`
- Modify: `apps/partner_server/templates/project/team.html`
- Test: `tests/test_rates_ui.py`
- Test: `tests/test_projects.py` (регрессия Bearer API)

**Interfaces:**
- Produces: `projects.create_participant_rate(db, project, *, participant_id: str, effective_from: str, value_cents: int, reason: str, approved_by: str) -> models.ParticipantRate | None` — `None` означает duplicate; проверяет дату (`effective_from >= сегодня по поясу проекта`) и уникальность `(project_id, participant_id, effective_from)`.
- Produces: `POST /app/projects/{project_id}/rates` (form: `participant_id`, `rate_rub`, `effective_from`, `reason`, `month`, `csrf_token`).
- Consumes: `service.project_rate_for(db, project_id, participant_id, date_iso) -> tuple[int, int]` и `projects.is_project_member`.

- [ ] **Step 1: Написать падающие тесты**

`tests/test_rates_ui.py` (хелперы логина как в `tests/test_contracts_ui.py`):
```python
def test_team_shows_current_rate_and_create_form(legal_ready):
    # director открывает ?tab=team: есть колонка «Ставка», форма
    # action="/app/projects/partner/rates", поле rate_rub, effective_from


def test_director_sets_individual_rate_and_sees_it(legal_ready):
    # POST rate_rub=750, effective_from=сегодня, reason="повышение"
    # → 303; в БД ParticipantRate(value_cents=75_000); audit participant_rate.create;
    # повторный GET team показывает 750 ₽/ч


def test_rate_rejects_backdate_duplicate_and_non_member(legal_ready):
    # effective_from=2020-01-01 → 400/422 с "заднее число";
    # повтор той же даты → ошибка "уже задана", вторая строка не создана;
    # participant_id чужого tenant/не член проекта → 404/422 + audit access.denied


def test_rate_forbidden_for_developer_and_lawyer(legal_ready):
    # developer POST → 403; lawyer POST → 403; accountant → 403
```

Доменный тест в `tests/test_projects.py`:
```python
def test_create_participant_rate_helper_rejects_backdate_and_duplicate(factory):
    # projects.create_participant_rate(... "2020-01-01" ...) → ProjectError("version_backdated")
    # первая валидная ставка → строка; повтор → None
```

- [ ] **Step 2: Запустить и увидеть FAIL**

Run: `pytest tests/test_rates_ui.py -q`
Expected: FAIL — нет формы/маршрута.

- [ ] **Step 3: Вынести доменный помощник**

В `projects.py`:
```python
def create_participant_rate(
    db: Session, project: models.Project, *,
    participant_id: str, effective_from: str, value_cents: int,
    reason: str, approved_by: str,
) -> models.ParticipantRate | None:
    today = _local_today(project.timezone)
    if effective_from < today:
        raise ProjectError(
            "version_backdated",
            f"effective_from {effective_from} раньше сегодня ({today}): "
            "заднее число запрещено (V-04)",
            422,
        )
    existing = db.get(
        models.ParticipantRate,
        (project.project_id, participant_id, effective_from),
    )
    if existing is not None:
        return None
    row = models.ParticipantRate(
        project_id=project.project_id, participant_id=participant_id,
        effective_from=effective_from, value_cents=value_cents,
        reason=reason, approved_by=approved_by, created_at=now_iso(),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    return row
```
`now_iso` — существующий helper в `projects.py` или `service`; использовать тот, что уже импортирован (иначе `datetime.now(timezone.utc).isoformat(timespec="seconds")`).

В `routes.create_participant_rate` заменить проверки/вставку на вызов `projects.create_participant_rate`; duplicate → JSON `{"status":"duplicate", ...}`; audit оставить в маршруте. Существующее поведение Bearer API не меняется.

- [ ] **Step 4: Добавить контекст ставок в `_project_page_context`**

Только для `money_visible` (company_admin/director):
```python
member_rates = {}
if money_visible:
    today = projects._local_today(project.timezone)
    for row in members:
        cents, version = service.project_rate_for(
            db, project.project_id, row.participant.participant_id, today
        )
        member_rates[row.participant.participant_id] = {
            "cents": cents, "version": version,
        }
```
Добавить `member_rates` и `rate_today=today` в контекст; для остальных ролей — `{}`.

- [ ] **Step 5: Обновить `project/team.html`**

- Добавить колонку «Ставка» в таблицу: `{{ member_rates[row.participant.participant_id].cents|rub_cents }}/ч` (если ставки нет — «—»).
- В строке участника (при `can_manage` и проекте не в архиве) добавить компактную форму:
  `action="/app/projects/{{ project.project_id }}/rates"`, hidden `csrf_token`/`month`/`participant_id`,
  input `rate_rub` (значение — текущая ставка в рублях), input `effective_from` (default `rate_today`), input `reason` (placeholder «причина»), кнопка «Ставка».
- В шапке таблицы добавить `<th class="num">Ставка</th>`.

- [ ] **Step 6: Добавить маршрут**

`POST /app/projects/{project_id}/rates`:
- `_page_roles(db, context, *MANAGER_ROLES)`; CSRF; `project = _project_for_page`; `project.archived_at` → 409/400 «архив».
- `participant_id` — активный член проекта: `projects.is_project_member`; иначе audit `access.denied` + 404.
- `rate_cents = _to_int(rate_rub, scale=100)`; `rate_cents <= 0` → re-render team с ошибкой.
- `effective_from` — `service.parse_date` (400 `bad_date`); `reason.strip()` 5..2000.
- `projects.create_participant_rate(...)`; `None` → re-render team с ошибкой «Ставка на эту дату уже задана» (409).
- audit `participant_rates` / `participant_rate.create`; 303 на `?tab=team&month=...&saved=1`.

- [ ] **Step 7: Проверить**

Run:
```powershell
pytest tests/test_rates_ui.py tests/test_projects.py -q
pytest -q
ruff check .
```
Expected: PASS; Bearer API ставок не сломан.

- [ ] **Step 8: Commit**

```powershell
git add apps/partner_server/projects.py apps/partner_server/routes.py apps/partner_server/app_routes.py apps/partner_server/templates/project/team.html tests/test_rates_ui.py tests/test_projects.py
git commit -m "feat(projects): individual participant rate editor [agent]"
```

---

### Task 10: Документация, OpenAPI и финальная проверка

**Files:**
- Modify: `docs/03-architecture/overview.md`
- Modify: `docs/03-architecture/data-model.md`
- Modify: `docs/03-architecture/api-reference.md` (генерируется)
- Modify: `docs/04-security/threat-model.md`
- Modify: `docs/06-legal/legal-module.md`
- Modify: `CHANGELOG.md`

- [ ] **Step 1: Обновить документы**

- `overview.md`: строка компонента «Договоры (Фаза 4)» — `contracts.py`, `cabinet_api.py`, `app_routes.py`, `templates/`; `/v1/contracts*` и `/v1/me/documents*`; статусы, файлы, аудит.
- `data-model.md`: таблицы `contracts`, `contract_events`, `legal_documents.contract_id`; правила статусов и файлов.
- `threat-model.md`: загрузка PDF — magic/размер/имя, выдача только после проверки tenant/owner, `nosniff`, вне static.
- `legal-module.md`: жизненный цикл договора и отличие от генерации PDF.
- `CHANGELOG.md` (Unreleased): краткий блок Phase 4.

- [ ] **Step 2: Перегенерировать API-справочник**

Run: `E:\projects\partner\.venv\Scripts\python.exe tools\openapi_digest.py`
Expected: `docs/03-architecture/api-reference.md` обновлён, тег/эндпоинты договоров отражены.

- [ ] **Step 3: Полный прогон**

```powershell
E:\projects\partner\.venv\Scripts\python.exe -m pytest -q
E:\projects\partner\.venv\Scripts\python.exe -m ruff check .
E:\projects\partner\.venv\Scripts\python.exe -m alembic upgrade head
E:\projects\partner\.venv\Scripts\python.exe -m alembic check
E:\projects\partner\.venv\Scripts\python.exe tools\openapi_digest.py --check
E:\projects\partner\.venv\Scripts\python.exe tools\policy_lint.py docs\02-policy\policy.example.yaml
```
Expected: pytest зелёный (минимум `402 + новые`), ruff OK, alembic без drift, digest актуален, policy lint OK.

- [ ] **Step 4: Commit**

```powershell
git add docs/03-architecture/overview.md docs/03-architecture/data-model.md docs/03-architecture/api-reference.md docs/04-security/threat-model.md docs/06-legal/legal-module.md CHANGELOG.md
git commit -m "docs(contracts): phase 4 lifecycle, files and API [agent]"
```

---

## Self-Review (выполнить перед сдачей плана)

- [ ] Каждый пункт мастер-плана Phase 4 покрыт: миграция, реестр/фильтры/карточка/история, отправка/напоминание/подписанный PDF, статусы, экран разработчика, тесты state machine/прав/файла/повторной отправки/аудита.
- [ ] Сигнатуры Task 3–6 совпадают между задачами: `create_contract`, `send_contract`, `remind_contract`, `mark_viewed`, `upload_signed`, `decline_contract`, `expire_due`, `list_contracts`, `serialize`, `draft_path`, `signed_path`.
- [ ] Review Focus покрыт тестами: bad/oversized upload (Task 5), foreign file (Task 6/8), terminal statuses (Task 4/5), missing template/email (Task 3/4), duplicate signed upload (Task 5).
- [ ] UI индивидуальных ставок покрыт Task 9: текущая ставка, создание, дубликат, заднее число, права, аудит; Bearer API ставок остаётся зелёным.
- [ ] План не дублирует код реализации: только сигнатуры, ключевые значения и тесты.
