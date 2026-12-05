# Ролевые кабинеты — Фаза 3: детальный план

> **Для агентов:** REQUIRED SUB-SKILL: `superpowers:executing-plans` (inline-режим) или `superpowers:subagent-driven-development`. Шаги идут в порядке RED→GREEN; каждый шаг проверяется командой из блока.
> **Коммиты не выполняются:** пользователь не просил коммитить. Изменения остаются в рабочем дереве; материалы руководств (`docs/09-delivery/`, `docs/11-manuals/`, `tools/build_manuals.py`, `tests/test_manuals.py`) не трогать.

**Цель:** довести кабинеты директора и разработчика до рабочего состояния: проектные метрики за месяц, вкладки «Время и флаги» и «Деньги», страница дня с `explain`, споры из UI, «Мои проекты», «Мой вклад» и «Мои дни» разработчика.

**Архитектура:** read-модели выносятся в новый `insights.py` и переиспользуют существующие `service.project_equity`, `service.get_day`, `service.day_intervals`, `digest.day_digest`, `disputes.*`, `legal.build_month_snapshot`. Формулы не переписываются. JSON API разработчика `/v1/me/*` использует cookie-сессию кабинета, как `/v1/projects` и `/v1/people`; страницы `/app/*` остаются серверными Jinja2 + HTMX/Alpine, без Node-сборки. День закрытого дня неизменяем; спор создаёт только append-only `adjustment`.

**Стек:** Python 3.11+, FastAPI, SQLAlchemy 2, Jinja2, HTMX 2.0.4, Alpine 3.14.9, SQLite/PostgreSQL, pytest.

**Спека:**
- `docs/superpowers/plans/2026-12-01-role-dashboards.md` — мастер-план, §4.3, §4.4, §6.2, Фаза 3.
- `docs/superpowers/plans/2026-12-01-role-dashboards-phase-1.md` — контракты экранов §0.2 и §0.5.
- `docs/superpowers/plans/2026-12-01-role-dashboards-phase-2.md` — фактические контракты проектов, команды и `/v1/projects`.

## Global Constraints

- Формулы времени, ставок, оценки, доли и лимита 100% не меняются. Ни одной правки в `service.py`, `apps/partner_cli/calc.py`, `apps/partner_cli/equity.py`, политиках.
- Миграций в Фазе 3 нет. `alembic upgrade head` и `alembic check` остаются без drift.
- Источник денег — `day_records` (закрытые дни) и append-only `adjustments`; источник текущей доли — `service.project_equity`. Read-модели только агрегируют, не пересчитывают.
- Закрытый день не редактируется. Изменение суммы — только `adjustment` через `disputes.resolve_dispute`; `delta_cents=0` для approved запрещён.
- Все страницы `/app/*` — cookie-сессия `partner_session`; мутации — CSRF из формы или `X-CSRF-Token`; отсутствие/несовпадение → 403.
- Все JSON-эндпоинты `/v1/me/*` — cookie-сессия, роль `developer`; аноним → 401, другая роль → 403 `role_denied`.
- Изоляция tenant: проект/участник чужой компании → 404, в аудит `cross_tenant_denied`/`access.denied`; не раскрывать существование чужих ID.
- Разработчик видит только свои проекты, свои дни, свои суммы и свою долю. Чужие суммы, ставки, оценки, email и настройки не отдаются ни в HTML, ни в JSON.
- Роли проекта: `company_admin` и `director` — полностью; `developer` — только свои данные. `lawyer`, `accountant`, `superadmin` к проектным данным Фазы 3 не допускаются.
- Месяц по умолчанию — текущий месяц в часовом поясе проекта (`ZoneInfo(project.timezone)`), не UTC. Некорректный `YYYY-MM` — 400 на странице и 422 в API.
- HTML экранируется Jinja2 autoescape. Никаких `|safe` для названий, описаний, причин спора и решений.
- UI использует существующие классы `app.css`; новые зависимости не добавляются. Новые стили — только для сеток/таблиц/действий.
- Старый `/dashboard` и Bearer `/v1` не меняются; редирект на `/app` — Фаза 8.
- Не трогать незакоммиченные `docs/09-delivery/`, `docs/11-manuals/`, `tools/build_manuals.py`, `tests/test_manuals.py`, а также правки README/CI/`build_docs_site.py`, относящиеся к руководствам.

## Принятые решения (2026-12-03)

| Вопрос | Решение |
|---|---|
| Вкладки проекта | `overview`, `team`, `time`, `money`, `settings`; «Договоры» и «Бухгалтерия» остаются disabled-заглушками до Фаз 4–5 |
| Где флаги и споры | Вкладка «Время и флаги»: дни, флаги, споры, ссылки на день, действия директора |
| Где снапшоты | Вкладка «Деньги»: текущая доля, pending/cap_unmet, таблица участников, снапшоты и закрепление месяца |
| Страница дня | `GET /app/projects/{project_id}/days/{date}?participant_id=...`; директор выбирает участника, разработчик всегда свои |
| Спор из UI | Уровень дня; выбор конкретных интервалов (`interval_ids`) остаётся в API и будет добавлен в UI позже |
| Снапшот из UI | Директор/company_admin закрепляет выбранный месяц на вкладке «Деньги»; повтор с тем же sha — duplicate, с другим — 409 |
| Деньги разработчика | Свои рубли/доля показываются; ставка, оценка, чужие суммы и настройки скрыты |
| Новый API | `GET /v1/me/projects`, `/v1/me/contributions`, `/v1/me/days`; без новых мутаций |
| Старый dashboard | Не меняется и не удаляется |
| Коммиты | Только после отдельного подтверждения пользователя |

### Допущения плана

1. **«Доля» на карточке проекта** — текущая доля команды/разработчика из `service.project_equity`, а «доля за месяц» — сумма долей дней выбранного месяца. Оба показателя подписаны в UI, чтобы не смешивать.
2. **«Начислено»** — эффективная сумма: `amount_cents + Σ adjustments.delta_cents`; исходная сумма и корректировка показываются отдельными колонками, как в старом dashboard.
3. **`pending`/`cap_unmet`** берутся из закрытых дней месяца (для месяца) и из `service.project_equity` (для текущей картины проекта).
4. **Разработчик без participant** (нет связи `participants.user_id`) получает пустые списки и нулевые суммы, а не 500.
5. **Архивные проекты** не попадают в «Мои проекты» и «Мой вклад» по умолчанию; прямой просмотр карточки архивного проекта остаётся доступен директору.
6. **Уведомление о решении спора** уже создаётся `disputes.resolve_dispute` (`kind=dispute_resolved`, recipient=participant). UI показывает статус спора и решение на странице дня/в списке дней; отдельный центр уведомлений — не Фаза 3.
7. **Снапшоты** используют существующий `legal.build_month_snapshot`, который коммитит сам; аудит пишется после успешного вызова, как в Bearer-API.
8. **E2E Playwright** не добавляется; проверка — pytest + ручной smoke. Полный e2e — Фаза 8.

## Review Focus

1. Проект без закрытых дней: все метрики — нули, таблицы пустые, страница не падает и не показывает `None`/`NaN`.
2. Разработчик запрашивает чужой проект, чужого участника, чужой день или чужой спор → 404/403 без утечки имени, суммы и факта существования.
3. Закрытый день с расхождением пересчёта: страница показывает понятную ошибку целостности, а не «правильные» числа из пересчёта.
4. `approved` без ненулевой дельты, истёкшее окно спора, повторный открытый спор → понятный 4xx; закрытая запись не меняется.
5. Снапшот за месяц без дней, duplicate и conflict → разные сообщения; существующий снапшот не перезаписывается.
6. Отсутствующий/неверный CSRF на открытии спора, решении и снапшоте → 403, данных не меняется.
7. XSS в названии проекта, причине спора и решении выводится экранированным.
8. Месяц/день/дельта в неверном формате не дают 500; ошибка объясняется человеку.
9. Разработчик видит свои суммы, но не видит ставку/оценку проекта и чужие начисления.
10. Суммы на экране совпадают с `/v1/status/summary` и `digest.month_digest` на одном и том же наборе закрытых дней.

---

## Файловая структура

| Файл | Ответственность |
|---|---|
| `apps/partner_server/insights.py` | read-модели: месячные сводки проекта/участника, дни, флаги, споры, equity, день+explain |
| `apps/partner_server/cabinet_api.py` | cookie-JSON `/v1/me/projects`, `/v1/me/contributions`, `/v1/me/days` |
| `apps/partner_server/app_routes.py` | страницы проектов/дней/вклада, действия споров и снапшотов |
| `apps/partner_server/web.py` | фильтр `pct4` для процентов с 4 знаками |
| `apps/partner_server/templates/projects.html` | карточки/таблица проектов с месячными метриками |
| `apps/partner_server/templates/project.html` | каркас проекта, шапка, вкладки, include-партиалы |
| `apps/partner_server/templates/project/overview.html` | обзор проекта и таблица месяца |
| `apps/partner_server/templates/project/team.html` | существующая команда (перенос из `project.html`) |
| `apps/partner_server/templates/project/time.html` | дни, флаги, споры, действия |
| `apps/partner_server/templates/project/money.html` | equity, pending/cap_unmet, снапшоты |
| `apps/partner_server/templates/project/settings.html` | существующие настройки (перенос из `project.html`) |
| `apps/partner_server/templates/day.html` | день, breakdown, explain, флаги, корректировки, спор |
| `apps/partner_server/templates/contributions.html` | «Мой вклад» разработчика |
| `apps/partner_server/templates/days.html` | «Мои дни» разработчика |
| `apps/partner_server/templates/overview.html` | обзор `/app`: реальные метрики разработчика |
| `apps/partner_server/static/app.css` | сетка 5 карточек, числовые ячейки, inline-действия, день |
| `tools/openapi_digest.py` | тег `me`, cookie-аутентификация `/v1/me/*` |
| `docs/03-architecture/overview.md` | группы API, поток Фазы 3, история |
| `docs/03-architecture/api-reference.md` | генерируется из OpenAPI |
| `tests/test_insights.py` | read-модели и день/explain |
| `tests/test_phase3_api.py` | `/v1/me/*`, права, tenant isolation |
| `tests/test_phase3_ui.py` | страницы, вкладки, споры, снапшоты, XSS |

---

## Task 1: Read-модели проекта за месяц и вкладки «Время и флаги»

**Files:**
- Create: `apps/partner_server/insights.py`
- Test: `tests/test_insights.py`

**Interfaces:**
- Consumes: `models.DayRecord`, `models.Adjustment`, `models.Flag`, `models.Dispute`, `models.Project`, `service.parse_month`, `service.project_equity`.
- Produces: `resolve_month(month: str | None, project: models.Project) -> str`.
- Produces: `project_month(db: Session, project: models.Project, month: str, *, participant_id: str | None = None) -> dict`.
- Produces: `project_time(db: Session, project: models.Project, month: str, *, participant_id: str | None = None) -> dict`.

**Форма `project_month`:**
```python
{
  "month": "2026-11",
  "project_id": "partner",
  "participants": [
    {
      "participant_id": "dev1", "display_name": "Разработчик",
      "days": 1, "paid_seconds": 32400, "paid_hours": "9",
      "amount_cents": 450000, "amount_rub": "4500",
      "adjustments_delta_cents": 0, "effective_amount_cents": 450000,
      "effective_amount_rub": "4500", "share": "0.00045",
      "share_pct": "0.0450", "pending_share": "0", "pending_pct": "0.0000",
      "cap_unmet": "0", "last_activity": "2026-11-12",
    }
  ],
  "totals": { /* те же поля, сумма по участникам + "days" */ },
  "equity": { /* service.project_equity на конец месяца; None при фильтре participant_id */ },
}
```

**Форма `project_time`:**
```python
{
  "month": "2026-11", "project_id": "partner",
  "days": [{
    "date": "2026-11-12", "participant_id": "dev1", "display_name": "Разработчик",
    "paid_seconds": 32400, "paid_hours": "9",
    "amount_cents": 450000, "amount_rub": "4500",
    "effective_amount_cents": 450000, "effective_amount_rub": "4500",
    "share": "0.00045", "share_pct": "0.0450",
    "pending_share": "0", "pending_pct": "0.0000", "cap_unmet": "0",
    "flags": [{"code": "no_output", "detail": "…"}],
    "disputes": [{"dispute_id": "dsp-1", "status": "open"}],
  }],
  "flags": [{ "day_id", "date", "participant_id", "display_name", "code",
              "detail", "paid_hours", "amount_rub", "effective_amount_rub" }],
  "disputes": [{ "dispute_id", "day_id", "date", "participant_id", "display_name",
                 "status", "opened_by", "opened_at", "window_deadline",
                 "reason", "decided_by", "decided_at", "resolution" }],
}
```

- [ ] **Step 1: Написать падающие тесты read-моделей.** В `tests/test_insights.py` добавить локальный helper `day_record(...)` с обязательными полями `share`, `share_bp`, `rate_cents`, `valuation_rub`, `vmax_rub`, `rate_version`, `valuation_version`, `policy_version`, `sha256_input`; затем:

```python
def test_project_month_aggregates_closed_days_and_adjustments(factory):
    with factory() as s:
        s.add(models.Participant(participant_id="dev2", tenant_id="fonii", display_name="Второй"))
        s.add(day_record("partner|dev1|2026-11-12", "dev1", "2026-11-12",
                         paid_seconds=9 * 3600, amount_cents=450_000,
                         share="0.00045", share_bp="4.5000"))
        s.add(day_record("partner|dev2|2026-11-12", "dev2", "2026-11-12",
                         paid_seconds=4 * 3600, amount_cents=200_000,
                         share="0.0002", share_bp="2.0000"))
        s.add(models.Adjustment(adjustment_id="adj-1", day_id="partner|dev1|2026-11-12",
                                delta_cents=-50_000, delta_share="0",
                                reason="спор", approved_by="director",
                                created_at="2026-11-13T10:00:00+00:00"))
        s.add(day_record("partner|dev1|2026-10-12", "dev1", "2026-10-12",
                         paid_seconds=3600, amount_cents=50_000,
                         share="0.00005", share_bp="0.5000"))
        s.commit()
        project = s.get(models.Project, "partner")
        data = insights.project_month(s, project, "2026-11")
        assert data["totals"]["paid_hours"] == "13"
        assert data["totals"]["amount_cents"] == 650_000
        assert data["totals"]["adjustments_delta_cents"] == -50_000
        assert data["totals"]["effective_amount_rub"] == "6000"
        assert data["totals"]["share_pct"] == "0.0650"
        dev1 = next(row for row in data["participants"] if row["participant_id"] == "dev1")
        assert dev1["effective_amount_rub"] == "4000"
        assert dev1["share_pct"] == "0.0450"
        only = insights.project_month(s, project, "2026-11", participant_id="dev1")
        assert [row["participant_id"] for row in only["participants"]] == ["dev1"]
        assert only["equity"] is None
        empty = insights.project_month(s, project, "2026-10")
        assert empty["totals"]["paid_seconds"] == 0
        assert empty["participants"] == []
```

```python
def test_project_time_lists_days_flags_and_disputes(factory):
    # day + Flag(code="no_output", detail="4 ч без результата")
    # + Dispute(status="open", reason="проверка месяца")
    data = insights.project_time(s, project, "2026-11")
    assert data["days"][0]["effective_amount_rub"] == "1500"
    assert data["days"][0]["flags"] == [{"code": "no_output", "detail": "4 ч без результата"}]
    assert data["flags"][0]["effective_amount_rub"] == "1500"
    assert data["disputes"][0]["status"] == "open"
```

```python
def test_resolve_month_defaults_to_project_timezone_and_rejects_bad_month(factory):
    assert len(insights.resolve_month(None, project)) == 7
    with pytest.raises(service.DomainError) as err:
        insights.resolve_month("2026-13", project)
    assert err.value.code == "bad_month"
```

- [ ] **Step 2: Запустить и увидеть FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_insights.py -q`
Expected: FAIL — `ModuleNotFoundError: partner_server.insights` / функций нет.

- [ ] **Step 3: Реализовать `insights.py` (Task 1).**
  - `resolve_month`: `None` → `datetime.now(ZoneInfo(project.timezone)).date().isoformat()[:7]`; иначе `service.parse_month(month)`.
  - `_month_end(month)`: `calendar.monthrange(year, month_no)[1]` → `YYYY-MM-DD`.
  - `_share_dec(rec)`: `Decimal(rec.share)` если не пусто/`"0"`, иначе `Decimal(rec.share_bp) / 10000`; ошибки → `Decimal(0)`.
  - `_share_text(value)`: `format(value.normalize(), "f")`, ноль → `"0"`.
  - `_quantize_pct(value)`: `(value * 100).quantize(Decimal("0.0001"))` строкой.
  - `project_month`: один запрос `DayRecord + Participant.display_name` по `project_id`, `date.like(f"{month}%")`, `closed == 1`, с фильтром `participant_id`; один запрос `Adjustment` по `day_id in (...)`; агрегировать `delta_cents` и `delta_share` по дню; сумма долей — `_share_dec(rec) + delta_share`; `equity = service.project_equity(db, project, _month_end(month))` только без фильтра.
  - `project_time`: те же дни; батчем загрузить `Flag` и `Dispute` по `day_id in (...)`; не делать запросы в цикле; `effective_amount_cents = rec.amount_cents + delta_cents`; `share = _share_dec(rec) + delta_share`; `days` — по возрастанию даты, `flags`/`disputes` — по дате/участнику; пустые `day_ids` не передавать в `IN`.
  - Не менять `service.py`, `digest.py`, формулы.

- [ ] **Step 4: Прогнать тесты Task 1.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_insights.py -q`
Expected: PASS.

---

## Task 2: Read-модели разработчика и страница дня

**Files:**
- Modify: `apps/partner_server/insights.py`
- Test: `tests/test_insights.py`

**Interfaces:**
- Consumes: `projects.list_projects`, `service.project_equity`, `service.get_day`, `service.day_intervals`, `digest.day_digest`.
- Produces: `participant_equity(db: Session, project: models.Project, participant_id: str, *, as_of: str | None = None) -> dict`.
- Produces: `participant_contributions(db: Session, tenant_id: str, participant_id: str, month: str) -> dict`.
- Produces: `participant_days(db: Session, tenant_id: str, participant_id: str, month: str, *, project_id: str | None = None) -> dict`.
- Produces: `day_view(db: Session, project: models.Project, participant_id: str, date_iso: str) -> dict`.

**Форма `participant_equity`:**
```python
{"project_id": "partner", "as_of": "2026-11-30", "valuation_rub": 10_000_000,
 "current_share": "0.00045", "current_pct": "0.0450", "current_rub": "4500.00",
 "pending_share": "0", "pending_pct": "0.0000",
 "cap_unmet": "0", "cap_unmet_pct": "0.0000"}
```
Если участника нет в `project_equity["participants"]` — нули.

**Форма `participant_contributions`:**
```python
{
  "month": "2026-11", "participant_id": "dev1",
  "totals": {"projects_count": 1, "days": 1, "paid_hours": "9",
             "amount_cents": 450000, "amount_rub": "4500",
             "adjustments_delta_cents": 0, "effective_amount_cents": 450000,
             "effective_amount_rub": "4500", "share": "0.00045",
             "share_pct": "0.0450", "pending_share": "0", "pending_pct": "0.0000",
             "cap_unmet": "0"},
  "projects": [{
    "project_id": "partner", "name": "Партнер", "archived_at": None,
    "days": 1, "paid_seconds": 32400, "paid_hours": "9",
    "amount_cents": 450000, "amount_rub": "4500",
    "effective_amount_cents": 450000, "effective_amount_rub": "4500",
    "share": "0.00045", "share_pct": "0.0450",
    "pending_share": "0", "pending_pct": "0.0000", "cap_unmet": "0",
    "last_activity": "2026-11-12",
    "current_share": "0.00045", "current_pct": "0.0450", "current_rub": "4500.00",
  }],
}
```
`participant_days` возвращает `{"month", "participant_id", "project_id", "days"}`; каждый день — как в `project_time`, плюс `project_name`; сортировка по дате desc, затем project_name.

**Форма `day_view`:**
```python
{
  "day": {... service.get_day ...},
  "pieces": [{"start_s": 36000, "end_s": 50400, "cls": "active_human",
               "seconds": 14400, "start_hm": "10:00", "end_hm": "14:00"}],
  "breakdown": {"active_human": "4", "supervised_agent": "2", "autonomous_agent": "3"},
  "digest": {... digest.day_digest ...} | None,
  "error": None | "day_mismatch: …",
}
```
Для незакрытого дня `digest=None`; `breakdown` берётся из `service.get_day` (`computed["breakdown"]`). Для закрытого — из `digest.day_digest`; `DigestError` перехватить и положить в `error`, не теряя `day`.

- [ ] **Step 1: Написать падающие тесты.** Продолжить `tests/test_insights.py`:

```python
def test_participant_contributions_only_member_projects_and_totals(factory):
    # p1=partner (dev1 member), p2 — член, p3 — не член; в каждом день dev1.
    # В p1 есть adjustment -50_000 коп. (как в Task 1), поэтому effective totals 6000 ₽.
    data = insights.participant_contributions(s, "fonii", "dev1", "2026-11")
    assert [row["project_id"] for row in data["projects"]] == ["partner", "p2"]
    assert data["totals"]["projects_count"] == 2
    assert data["totals"]["paid_hours"] == "13"
    assert data["totals"]["effective_amount_rub"] == "6000"
```

```python
def test_participant_days_filters_project_and_month(factory):
    data = insights.participant_days(s, "fonii", "dev1", "2026-11", project_id="p2")
    assert len(data["days"]) == 1
    assert data["days"][0]["project_name"] == "Второй"
    assert insights.participant_days(s, "fonii", "dev1", "2026-10")["days"] == []
```

```python
def test_day_view_closed_s01_has_digest_and_pieces(client, factory):
    # 4 ч active + 2 ч supervised + 3 ч autonomous + 1 ч idle через /v1/heartbeats,
    # затем POST /v1/days/2026-11-12/close
    with factory() as s:
        project = s.get(models.Project, "partner")
        data = insights.day_view(s, project, "dev1", "2026-11-12")
    assert data["day"]["paid_hours"] == "9"
    assert data["day"]["share_pct"] == "0.0450"
    assert data["breakdown"]["active_human"] == "4"
    assert data["breakdown"]["supervised_agent"] == "2"
    assert data["breakdown"]["autonomous_agent"] == "3"
    assert "9" in data["digest"]["text"]
    assert data["error"] is None
```

```python
def test_day_view_preview_for_unclosed_day(client, factory):
    # один heartbeat без close
    with factory() as s:
        data = insights.day_view(s, project, "dev1", "2026-11-12")
    assert data["day"]["closed"] is False
    assert data["digest"] is None
    assert data["breakdown"]["active_human"] == "4"
    assert data["pieces"][0]["start_hm"] == "10:00"
```

- [ ] **Step 2: Запустить и увидеть FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_insights.py -q`
Expected: FAIL — новых функций нет.

- [ ] **Step 3: Реализовать.**
  - `participant_equity`: вызвать `service.project_equity(db, project, as_of)`, найти строку по `participant_id`, вернуть только её + `project_id`/`as_of`/`valuation_rub`; отсутствие → нули.
  - `participant_contributions`: `projects.list_projects(db, tenant_id, include_archived=False, participant_id=participant_id)`; для каждого проекта `project_month(..., participant_id=participant_id)` + `participant_equity`; для проекта без дней — строка с нулями; `totals` суммировать; `projects_count` — число проектов.
  - `participant_days`: те же проекты; `project_time(..., participant_id=participant_id)`; добавить `project_name`; merge и сортировка. Если `project_id` задан, оставить только его (валидацию членства делает вызывающий слой).
  - `day_view`: `service.get_day`; `service.day_intervals`; для закрытого — `digest.day_digest`; `DigestError` → `error`; `pieces` формировать с `start_hm`/`end_hm` из секунд; `breakdown` — `digest["hours_by_class"]` или `day.get("breakdown", {})`.
  - Никаких запросов к чужим tenant: список проектов уже фильтруется `participant_id` и tenant.

- [ ] **Step 4: Прогнать тесты Task 2.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_insights.py -q`
Expected: PASS.

---

## Task 3: JSON API `/v1/me/*`

**Files:**
- Modify: `apps/partner_server/cabinet_api.py`
- Test: `tests/test_phase3_api.py`

**Interfaces:**
- Consumes: `insights.participant_contributions`, `insights.participant_days`, `insights.participant_equity`, `projects.list_projects`, `projects.serialize_project`, `company_roles("developer")`, `_viewer_participant_id`.
- Produces:
  - `GET /v1/me/projects?month=YYYY-MM` → `{"month": str, "participant_id": str, "projects": [serialize_project + month_hours/month_amount_cents/month_share/current_share_pct/current_rub]}`.
  - `GET /v1/me/contributions?month=YYYY-MM` → `participant_contributions` + `"participant_id"`.
  - `GET /v1/me/days?month=YYYY-MM&project_id=...` → `participant_days`.
- Все три — `tags=["me"]`, cookie-сессия, только `developer`.

- [ ] **Step 1: Написать падающие тесты.** В `tests/test_phase3_api.py` локально скопировать `make_user`, `make_membership`, `login`, `api_csrf` из `tests/test_projects.py` (файл не менять); helper `link_participant`:

```python
def test_me_api_requires_developer_and_own_data(client, factory):
    assert client.get("/v1/me/projects").status_code == 401
    director = ...; make_membership(factory, director.user_id, role="director")
    login(client, director.email)
    assert client.get("/v1/me/projects").status_code == 403
    dev = ...
    # participant dev1.user_id = dev.user_id; ProjectMember(partner, dev1)
    login(client, dev.email)
    projects = client.get("/v1/me/projects", params={"month": "2026-11"}).json()
    assert projects["month"] == "2026-11"
    assert [p["project_id"] for p in projects["projects"]] == ["partner"]
    assert projects["projects"][0]["month_hours"] == "9"
    assert projects["projects"][0]["policy"] is None
    assert projects["projects"][0]["current_share_pct"] == "0.0450"
    contrib = client.get("/v1/me/contributions", params={"month": "2026-11"}).json()
    assert contrib["totals"]["effective_amount_rub"] == "4500"
    days = client.get("/v1/me/days", params={"month": "2026-11"}).json()
    assert len(days["days"]) == 1
    assert days["days"][0]["project_id"] == "partner"


def test_me_days_rejects_foreign_project_and_bad_month(client, factory):
    # developer member partner; project foreign в другом tenant
    assert client.get("/v1/me/days", params={"project_id": "foreign"}).status_code == 404
    assert client.get("/v1/me/days", params={"month": "2026-13"}).status_code == 422
```

- [ ] **Step 2: Запустить и увидеть FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_api.py -q`
Expected: FAIL — 404 на `/v1/me/*`.

- [ ] **Step 3: Реализовать в `cabinet_api.py`.**
  - Добавить `from . import insights`.
  - `_developer_participant(context, db)` → `people.participant_for_user`; если None — для `/me/projects` вернуть `projects: []`, для contributions — нулевые totals, для days — пустой список; не 500.
  - `month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$")`; `month = insights.resolve_month(month, project)` для contributions/days; для projects нужен проект? Если проектов нет — текущий месяц UTC; используйте первый проект или `datetime.now(timezone.utc)`. Проще: `month = month or current_month_from_first_project`; для `/me/projects` без проектов — `datetime.now(timezone.utc).isoformat()[:7]`.
  - `GET /v1/me/projects`: `projects.list_projects(db, tenant_id, participant_id=pid)`; для каждого `payload = projects.serialize_project(..., include_money=False, viewer_participant_id=pid)`; `own = next(row in participant_contributions["projects"] if project_id)`, заполнить `month_hours`, `month_amount_cents`, `month_share`, `current_share_pct`, `current_rub`. Не отдавать `policy`.
  - `GET /v1/me/contributions`: `insights.participant_contributions`.
  - `GET /v1/me/days`: если `project_id`, проверить `_project_for_context(db, context, project_id, allow_member=True)`; затем `insights.participant_days`.
  - Все ответы — только свои данные; не добавлять email/чужие суммы.
  - `@router.get(..., tags=["me"])`.

- [ ] **Step 4: Прогнать тесты Task 3.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_api.py -q`
Expected: PASS.

---

## Task 4: Карточки проектов и обзор проекта

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Modify: `apps/partner_server/web.py`
- Modify: `apps/partner_server/templates/projects.html`
- Modify: `apps/partner_server/templates/project.html`
- Create: `apps/partner_server/templates/project/overview.html`
- Create: `apps/partner_server/templates/project/team.html` (перенос текущей разметки)
- Create: `apps/partner_server/templates/project/settings.html` (перенос текущей разметки)
- Create: `apps/partner_server/templates/project/time.html` (заглушка до Task 5)
- Create: `apps/partner_server/templates/project/money.html` (заглушка до Task 6)
- Modify: `apps/partner_server/static/app.css`
- Test: `tests/test_phase3_ui.py`

**Interfaces:**
- Consumes: `insights.project_month`, `insights.participant_equity`, `insights.resolve_month`.
- Produces: `PROJECT_TABS = ("overview", "team", "time", "money", "settings")`.
- Produces: `_project_page_context(..., month: str | None = None)` с полями `month`, `summary`, `own_equity`, `month_options` (6 месяцев: выбранный и 5 предыдущих).
- Produces: `GET /app/projects?month=YYYY-MM` и `GET /app/projects/{id}?tab=overview&month=YYYY-MM`.
- Карточка проекта в шаблоне получает `metrics` (месячные totals) и `current` (equity/own_equity).

- [ ] **Step 1: Написать падающие UI-тесты.** В `tests/test_phase3_ui.py` локально скопировать helpers (`PASSWORD`, `make_user`, `make_membership`, `login`, `csrf_from`, `tenant_obj`, `ensure_member_participant`, `add_project_member_seed`) и helper `seed_day_for(...)` (модель `DayRecord` с S-01 значениями). Тесты:

```python
def test_project_list_and_overview_show_month_metrics(client, factory):
    director = make_user(factory, email="p3-dir@example.com")
    make_membership(factory, director.user_id, role="director")
    project = create_project_for(db, tenant, director, name="Альфа")
    seed_day_for(factory, project.project_id, "dev1", paid_seconds=9*3600,
                 amount_cents=450_000, share="0.00045", share_bp="4.5000")
    login(client, director.email)
    page = client.get("/app/projects?month=2026-11")
    assert "4 500" in page.text and "0,0450" in page.text
    detail = client.get(f"/app/projects/{project.project_id}?month=2026-11")
    assert detail.status_code == 200
    assert "9" in detail.text and "4 500" in detail.text
    assert "Время и флаги" in detail.text and "Деньги" in detail.text
    assert "Настройки" in detail.text
```

```python
def test_developer_overview_shows_only_own_money(client, factory):
    # dev1 и dev2 в проекте (ProjectMember для обоих);
    # dev-пользователь связан с participant dev1
    login(client, developer.email)
    page = client.get(f"/app/projects/{project_id}?month=2026-11")
    assert page.status_code == 200
    assert "4 500" in page.text          # своя сумма
    assert "2 000" not in page.text      # чужая сумма
    assert "Ставка" not in page.text
    assert "Оценка" not in page.text
    assert "Настройки" not in page.text
    assert client.get(f"/app/projects/{project_id}?tab=money", follow_redirects=False).status_code == 303
```

```python
def test_project_page_rejects_bad_month_and_unknown_tab(client, factory):
    login(client, director.email)
    assert client.get(f"/app/projects/{project_id}?month=2026-13").status_code == 400
    assert client.get(f"/app/projects/{project_id}?tab=unknown").status_code == 200
    assert "Обзор" in client.get(f"/app/projects/{project_id}?tab=unknown").text
```

- [ ] **Step 2: Запустить и увидеть FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_ui.py -q`
Expected: FAIL — вкладок `Время и флаги`/`Деньги` с данными и метрик нет.

- [ ] **Step 3: Реализовать маршруты.**
  - В `app_routes.py` добавить `month` в `projects_page` и `project_page`; `resolve_month` в try/except `service.DomainError` → `HTTPException(400, {"code": "bad_month", ...})`.
  - `projects_page`: для каждого проекта собрать `metrics = insights.project_month(..., participant_id=pid if developer else None)["totals"]`; для developer `current = insights.participant_equity(...)`; для manager `current = summary["equity"]`. Передать `month`.
  - `_project_page_context`: принять `month`; `summary = insights.project_month(...)`; для developer — `participant_id` из `people.participant_for_user` (если None — пустой summary/нули); `own_equity = insights.participant_equity(...)`; `month_options` — 6 месяцев (выбранный + 5 предыдущих) для `<select>`.
  - `project_page` пропускает `month`; developer на `tab=settings` и `tab=money` → 303 на `?tab=overview&month=...`.
  - `PROJECT_TABS` расширить; `project.html` заменить текущие блоки `if tab == ...` на include-партиалы. Вынести team/settings без изменения поведения.
  - `projects.html`: добавить колонки «Часы за месяц», «Начислено», «Доля» для manager; для developer — «Мои часы», «Мой вклад», «Моя доля». Использовать `metrics.paid_hours|num`, `metrics.effective_amount_cents|rub_cents`, `current.developer_pct|pct4`/`current.current_pct|pct4`; пустые — `0`.
  - `project/overview.html`: 5 stat-карточек (часы, начислено, доля команды/своя, pending, cap_unmet), таблица участников месяца (manager) или личная карточка (developer), описание проекта. Без ставки/оценки у developer.
  - `app.css`: `.stats--five` (5 колонок), `.table .num`, `.table .actions`, `.month-filter`; на `max-width: 900px` — 2 колонки, на `max-width: 560px` — 1.
  - `web.py`: добавить `pct4` (Decimal, 4 знака, запятая) и зарегистрировать фильтр.

- [ ] **Step 4: Прогнать тесты Task 4.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_ui.py -q`
Expected: PASS.

---

## Task 5: Вкладка «Время и флаги», страница дня и споры

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Modify: `apps/partner_server/templates/project/time.html`
- Create: `apps/partner_server/templates/day.html`
- Modify: `apps/partner_server/static/app.css`
- Test: `tests/test_phase3_ui.py`

**Interfaces:**
- Consumes: `insights.project_time`, `insights.day_view`, `disputes.open_dispute`, `disputes.resolve_dispute`, `projects.is_project_member`, `people.participant_for_user`.
- Produces: `GET /app/projects/{project_id}?tab=time&month=YYYY-MM`.
- Produces: `GET /app/projects/{project_id}/days/{date}` (`participant_id` — query для manager; developer игнорирует и берёт свой).
- Produces: `POST /app/projects/{project_id}/days/{date}/disputes` (form: `participant_id?`, `reason`, `csrf_token`).
- Produces: `POST /app/projects/{project_id}/disputes/{dispute_id}/resolve` (form: `decision`, `delta_rub?`, `resolution`, `csrf_token`).

**Правила доступа:**
- Manager: проект своего tenant; `participant_id` обязателен для дня/спора, участник — активный член проекта; иначе 404.
- Developer: проект только свой; participant всегда `people.participant_for_user`; переданный чужой `participant_id` игнорируется (не IDOR).
- Resolve — только manager; developer → 403.
- День: `service.parse_date`; неверная дата → 400; день без записи — preview (нули/интервалы); спор только по закрытому дню.
- `delta_rub` парсить через `_decimal`; рубли → копейки `int(Decimal * 100)`; для approved ноль/пусто → 422; ошибки домена маппить:
  - `day_not_closed`, `no_dispute`, `no_project`, `dispute_other_project` → 404;
  - `dispute_already_open`, `dispute_not_open`, `dispute_window_expired` → 409;
  - `delta_required`, `bad_decision`, `unknown_intervals` → 422.

- [ ] **Step 1: Написать падающие тесты.**

```python
def test_time_tab_and_day_page_explain_s01(client, factory):
    # seed S-01 через /v1/heartbeats + close; ProjectMember(partner, dev1) обязателен
    login(client, director.email)
    time_tab = client.get(f"/app/projects/{project_id}?tab=time&month=2026-11")
    assert "9" in time_tab.text and "4 500" in time_tab.text
    day = client.get(
        f"/app/projects/{project_id}/days/2026-11-12",
        params={"participant_id": "dev1"},
    )
    assert day.status_code == 200
    assert "0,0450" in day.text
    assert "active_human" in day.text and "supervised_agent" in day.text
    assert "10:00" in day.text and "14:00" in day.text
```

```python
def test_developer_opens_dispute_and_director_resolves(client, factory):
    # dev связан с dev1, ProjectMember(partner, dev1), день закрыт
    login(client, developer.email)
    csrf = csrf_from(client, f"/app/projects/{project_id}/days/2026-11-12")
    opened = client.post(
        f"/app/projects/{project_id}/days/2026-11-12/disputes",
        data={"csrf_token": csrf, "reason": "не учтён интервал"},
        follow_redirects=False,
    )
    assert opened.status_code == 303
    with factory() as s:
        dispute = s.scalars(select(models.Dispute)).one()
        assert dispute.status == "open"
        assert s.scalars(select(models.Notification).where(
            models.Notification.kind == "dispute_opened")).one()
    login(client, director.email)
    resolve = client.post(
        f"/app/projects/{project_id}/disputes/{dispute.dispute_id}/resolve",
        data={"csrf_token": api_csrf(client), "decision": "approved",
              "delta_rub": "500", "resolution": "подтверждено"},
        follow_redirects=False,
    )
    assert resolve.status_code == 303
    with factory() as s:
        assert s.get(models.Adjustment, s.scalars(select(models.Adjustment.adjustment_id)).one())
        assert s.scalars(select(models.Notification).where(
            models.Notification.kind == "dispute_resolved")).one()
```

```python
def test_developer_cannot_touch_foreign_day_or_resolve(client, factory):
    # foreign_project_id — проект другого tenant, создан в setup теста.
    login(client, developer.email)
    # Чужой participant_id игнорируется: разработчик видит свой день, не dev2.
    own_day = client.get(
        f"/app/projects/{project_id}/days/2026-11-12",
        params={"participant_id": "dev2"},
    )
    assert own_day.status_code == 200
    assert "dev2" not in own_day.text
    # Чужой проект — 404.
    assert client.get(f"/app/projects/{foreign_project_id}").status_code == 404
    assert client.post(
        f"/app/projects/{project_id}/disputes/dsp-x/resolve",
        data={"csrf_token": api_csrf(client), "decision": "rejected"},
    ).status_code == 403


def test_dispute_requires_csrf_and_escapes_reason(client, factory):
    login(client, developer.email)
    assert client.post(
        f"/app/projects/{project_id}/days/2026-11-12/disputes",
        data={"reason": "<script>alert(1)</script>"},
    ).status_code == 403
    # с CSRF: причина с <script> сохранена, в HTML — &lt;script&gt;
```

- [ ] **Step 2: Запустить и увидеть FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_ui.py -q`
Expected: FAIL — маршрутов дня/споров и вкладки времени нет.

- [ ] **Step 3: Реализовать.**
  - `project_page` при `tab == "time"`: `time_data = insights.project_time(db, project, month, participant_id=viewer if developer else None)`; передать `time_data`.
  - Добавить `_resolve_day_participant(db, context, project, participant_id)`.
  - `day_page`: `_page_roles(PROJECT_PAGE_ROLES)`, `_project_for_page(..., allow_member=True)`, participant resolve, `insights.day_view`; для manager back-link на time tab; для developer — на `/app/days`.
  - `open_dispute_route`: CSRF; `_project_for_page`; participant resolve; `disputes.open_dispute(..., opened_by=_actor(context), reason=reason)`; `DisputeError` → `_render_day` с `error`/status; success → 303 на day page `?opened=1`.
  - `resolve_dispute_route`: CSRF; manager; `_project_for_page`; `disputes.resolve_dispute`; `delta_cents` из `_to_int(delta_rub, scale=100)`; success → 303 на `?tab=time&month=...&resolved=1` (или на day page, если передан `next=day`; в Фазе 3 достаточно time tab).
  - `_dispute_status(code)` — по таблице выше.
  - `project/time.html`: month filter; дни (дата, участник, часы, сумма, эффективно, флаги, статус спора, «Открыть день»); флаги (код, деталь, часы, суммы); споры (причина, дедлайн, статус, действия «Одобрить»/«Отклонить» с формой `delta_rub` и `resolution`).
  - `day.html`: карточки дня; breakdown по классам; таблица интервалов (start_hm–end_hm, класс, часы); explain (policy/rate/valuation/Vmax/версии/sha256); флаги; корректировки; споры; форма открытия спора для developer (закрытый день, нет open); сообщения `opened`/`resolved`/`error`.
  - CSS: `.day-grid`, `.inline-form`, `.table .actions`, `.badge--warn` (если нет).

- [ ] **Step 4: Прогнать тесты Task 5.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_ui.py -q`
Expected: PASS.

---

## Task 6: Вкладка «Деньги» и снапшоты

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Modify: `apps/partner_server/templates/project/money.html`
- Modify: `apps/partner_server/insights.py` (если нужен `project_snapshots`)
- Test: `tests/test_phase3_ui.py`

**Interfaces:**
- Consumes: `insights.project_month(... )["equity"]`, `models.Snapshot`, `legal.build_month_snapshot`, `audit.record`.
- Produces: `GET /app/projects/{project_id}?tab=money&month=YYYY-MM` (manager only).
- Produces: `POST /app/projects/{project_id}/snapshots` (form: `month`, `csrf_token`).
- Produces: `project_snapshots(db: Session, project: models.Project, limit: int = 24) -> list[dict]` in `insights.py` (id, month, sha256, git_ref, created_at).

**Правила:**
- `money` скрыт для developer; прямой GET → 303 на overview; POST снапшота → 403.
- Ошибки `LegalError`: `bad_month` → 400; `no_days` → 404; `snapshot_conflict` → 409; остальные → 422; рендерить money tab с `error`, не 500.
- После успеха/duplicate — 303 на `?tab=money&month=...&snapshot=created|duplicate`; аудит `snapshot.created`/`snapshot.duplicate` с `tenant_id/project_id`.

- [ ] **Step 1: Написать падающие тесты.**

```python
def test_money_tab_shows_equity_p01_and_snapshots(client, factory):
    # seed day: 100 ч, amount 5_000_000 коп. (50 000 ₽), share="0.005"
    login(client, director.email)
    page = client.get(f"/app/projects/{project_id}?tab=money&month=2026-11")
    assert page.status_code == 200
    assert "0,5000" in page.text and "99,5000" in page.text
    assert "Снапшоты" in page.text


def test_snapshot_create_duplicate_conflict_and_no_days(client, factory):
    # 1) месяц без дней -> 404/ошибка "нет закрытых дней"
    # 2) с днём -> 303, Snapshot в БД, audit snapshot.created
    # 3) повтор -> 303, audit snapshot.duplicate, sha не изменился
    # 4) изменить день (adjustment) -> POST -> 409, старый snapshot сохранён
```

```python
def test_developer_cannot_open_money_or_create_snapshot(client, factory):
    login(client, developer.email)
    assert client.get(f"/app/projects/{project_id}?tab=money", follow_redirects=False).status_code == 303
    assert client.post(
        f"/app/projects/{project_id}/snapshots",
        data={"csrf_token": api_csrf(client), "month": "2026-11"},
    ).status_code == 403
```

- [ ] **Step 2: Запустить и увидеть FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_ui.py -q`
Expected: FAIL — вкладки money/маршрута снапшота нет.

- [ ] **Step 3: Реализовать.**
  - `_project_page_context` при `tab == "money"` добавляет `equity = summary["equity"]`, `snapshots = insights.project_snapshots(db, project)`, `month`.
  - `snapshot_create`: manager, CSRF, `_project_for_page`, `legal.build_month_snapshot(db, project, month, actor=_actor(context))`; audit как в `routes.snapshot_month`; catch `legal.LegalError` → `_render_project(tab="money", error=..., status_code=...)`.
  - `project/money.html`: карточки «Оценка», «Доля разработчиков», «Доля основателя», «Свободно», «pending», «cap_unmet»; таблица участников из `equity.participants` (имя, доля, рубли, pending, cap_unmet); таблица снапшотов; форма закрепления месяца с `month` и CSRF; сообщения `snapshot`.
  - `insights.project_snapshots`: `select(models.Snapshot).where(month? project?)` — у Snapshot нет project_id, проект хранится в payload_json; фильтровать по `payload_json["project_id"]` в Python или по `snapshot_id` prefix `snap-{project_id}-`. Использовать `models.Snapshot.snapshot_id.like(f"snap-{project.project_id}-%")`, это соответствует `legal.build_month_snapshot`.
  - `ondelete`/immutability не менять; дубликат/конфликт обрабатывает `legal`.

- [ ] **Step 4: Прогнать тесты Task 6.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_ui.py -q`
Expected: PASS.

---

## Task 7: Кабинет разработчика и реальный обзор `/app`

**Files:**
- Modify: `apps/partner_server/app_routes.py`
- Create: `apps/partner_server/templates/contributions.html`
- Create: `apps/partner_server/templates/days.html`
- Modify: `apps/partner_server/templates/overview.html`
- Modify: `apps/partner_server/templates/projects.html`
- Test: `tests/test_phase3_ui.py`

**Interfaces:**
- Consumes: `insights.participant_contributions`, `insights.participant_days`, `insights.project_time`, `people.participant_for_user`.
- Produces: `GET /app/contributions?month=YYYY-MM` (developer only).
- Produces: `GET /app/days?month=YYYY-MM&project_id=...` (developer only).
- Produces: `_overview_for_company` для developer: реальные totals текущего месяца, а не нули.

**Правила:**
- `/app/contributions` и `/app/days` — только developer; director/company_admin → 403, lawyer/accountant/superadmin → 403.
- `/app/contributions`: totals (часы, начислено, эффективно, доля за месяц, pending, проекты), таблица проектов; ссылка на проект.
- `/app/days`: месячный фильтр и фильтр проекта; таблица дней (дата, проект, часы, сумма, доля, флаги, статус спора); ссылка на day page; пустое состояние.
- `/app` developer: stats «Мои проекты», «Мои дни», «Мой вклад», «Pending»; empty state с ссылкой на `/app/projects`; если данных нет — нули и текст.
- `/app/projects` developer: карточки/таблица с своими метриками; manager — с общими.
- Не показывать разработчику чужие суммы/ставки/оценки; в таблице дней только его строки.

- [ ] **Step 1: Написать падающие тесты.**

```python
def test_contributions_page_shows_own_totals_and_roles(client, factory):
    login(client, developer.email)
    page = client.get("/app/contributions?month=2026-11")
    assert page.status_code == 200
    assert "4 500" in page.text and "0,0450" in page.text
    assert "Мой вклад" in page.text
    login(client, director.email)
    assert client.get("/app/contributions").status_code == 403


def test_days_page_lists_only_own_days_and_filters_project(client, factory):
    login(client, developer.email)
    page = client.get("/app/days?month=2026-11")
    assert page.status_code == 200
    assert "2026-11-12" in page.text
    assert "dev2" not in page.text
    filtered = client.get("/app/days", params={"month": "2026-11", "project_id": project2_id})
    assert "2026-11-12" in filtered.text
    assert "2026-11-13" not in filtered.text  # день другого проекта
    assert client.get("/app/days", params={"month": "2026-13"}).status_code == 400


def test_developer_overview_uses_real_month_stats(client, factory):
    login(client, developer.email)
    page = client.get("/app")
    assert page.status_code == 200
    assert "4 500" in page.text
    assert "Мой вклад" in page.text
```

- [ ] **Step 2: Запустить и увидеть FAIL.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_ui.py -q`
Expected: FAIL — `/app/contributions` и `/app/days` отдают заглушку, обзор разработчика — нули.

- [ ] **Step 3: Реализовать.**
  - В `app_routes.py` добавить маршруты **до** generic `/app/{section}`:
    - `contributions_page` — `_page_roles(...,"developer")`, participant resolve, `resolve_month`, `insights.participant_contributions`, `render("contributions.html", ...)`.
    - `days_page` — `_page_roles(...,"developer")`, participant resolve, `resolve_month`, project_id validation (if provided, `_project_for_page(..., allow_member=True)`), `insights.participant_days`, список проектов для фильтра (member projects).
  - `_overview_for_company` developer: `contrib = insights.participant_contributions(...)`; stats: проекты (projects_count), дни (days), вклад (effective_amount_rub), pending (pending_pct). Empty state — если `projects_count == 0`.
  - `projects_page`: для developer `metrics` — own row; `current` — `insights.participant_equity`; карточки уже обновлены в Task 4.
  - `contributions.html`: month filter, stat cards, таблица проектов с ссылками.
  - `days.html`: month/project filter, таблица дней, бейджи флагов/споров, ссылки на day page.
  - `overview.html`: не менять разметку manager/lawyer/accountant; только developer-ветку.
  - Ссылки: `/app/projects/{project_id}/days/{date}?participant_id={pid}`; для developer participant_id можно не добавлять, но добавить для единообразия.
  - CSS: reuse `.stats`, `.table`, `.badge`, `.toolbar`; при необходимости `.table .badge + .badge { margin-left: 4px; }`.

- [ ] **Step 4: Прогнать тесты Task 7.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_phase3_ui.py -q`
Expected: PASS.

---

## Task 8: Документация, OpenAPI и финальная проверка

**Files:**
- Modify: `tools/openapi_digest.py`
- Modify: `docs/03-architecture/api-reference.md` (генерируется)
- Modify: `docs/03-architecture/overview.md`
- Test: `tests/test_openapi_digest.py` (существующий)

**Interfaces:**
- `TAG_TITLES["me"] = "Мои данные"`; тег в `TAG_ORDER` после `people`.
- В блоке аутентификации добавить `/v1/me/*` к cookie-эндпоинтам:
  `"/v1/projects, /v1/people и /v1/me используют cookie-сессию..."`.
- `overview.md`:
  - в таблицу компонентов добавить строку про `insights.py` и страницы Фазы 3;
  - в §6 добавить группу «Мои данные»: `GET /v1/me/projects`, `/v1/me/contributions`, `/v1/me/days`;
  - обновить абзац про cookie-эндпоинты: `/v1/projects*`, `/v1/people*`, `/v1/me/*`;
  - история: `3.3 | 2026-12-03 | Фаза 3: месячные метрики, вкладки «Время и флаги»/«Деньги», день и explain, споры из UI, «Мой вклад»/«Мои дни», `/v1/me/*``.
- `api-reference.md` не редактировать вручную: `python tools/openapi_digest.py`.

- [ ] **Step 1: Обновить `tools/openapi_digest.py` и `overview.md`.**

- [ ] **Step 2: Сгенерировать API-справочник.**

Run: `E:\projects\partner\.venv\Scripts\python.exe tools\openapi_digest.py`
Expected: файл обновлён, в нём есть `/v1/me/projects`, `/v1/me/contributions`, `/v1/me/days`.

- [ ] **Step 3: Проверить синхронность.**

Run: `E:\projects\partner\.venv\Scripts\python.exe -m pytest tests/test_openapi_digest.py -q`
Expected: `3 passed`.

- [ ] **Step 4: Полная проверка.**

```powershell
E:\projects\partner\.venv\Scripts\python.exe -m pytest -q
E:\projects\partner\.venv\Scripts\python.exe -m ruff check .
E:\projects\partner\.venv\Scripts\python.exe -m alembic upgrade head
E:\projects\partner\.venv\Scripts\python.exe -m alembic check
E:\projects\partner\.venv\Scripts\python.exe tools\policy_lint.py docs\02-policy\policy.example.yaml
```

Expected: все тесты PASS (ориентир — 368 + новые), ruff OK, `No new upgrade operations detected`, policy lint OK.

- [ ] **Step 5: Ручной smoke.**
  1. Директор входит, открывает `/app/projects`, видит месячные часы/начислено/долю; открывает проект, вкладки «Время и флаги» и «Деньги».
  2. Открывает день, видит 9 ч / 4 500 ₽ / 0,0450 %, интервалы и explain.
  3. Разработчик входит, видит «Мои проекты», «Мой вклад», «Мои дни», открывает день, создаёт спор.
  4. Директор одобряет спор с дельтой; разработчик видит статус «решён»; в БД появляется `adjustment` и `notification`.
  5. Директор закрепляет месяц на вкладке «Деньги»; повтор даёт duplicate, изменение месяца — conflict.
  6. Проверить, что manuals-файлы не изменены и не попали в рабочее дерево как часть Фазы 3.

- [ ] **Step 6: Коммит — только если пользователь отдельно попросит.**
  Предлагаемое сообщение (не выполнять без подтверждения):
  ```text
  feat: director and developer dashboards phase 3 [agent]

  - project month metrics, time/flags and money tabs
  - day page with explain, disputes and resolution notifications
  - developer contributions, days and /v1/me API
  - snapshots from project money tab; tests and docs
  ```
  Trailer: `Co-authored-by: Kilo Code <kilo@kilo.ai>`.

---

## Проверка покрытия спеки

| Требование мастер-плана | Задача |
|---|---|
| Перенести сводку, флаги, споры, снапшоты из dashboard | Task 4, 5, 6 |
| Обзор проекта: часы, рубли, доля, pending, cap_unmet | Task 1, 4 |
| Страница дня и explain без терминала | Task 2, 5 |
| «Мои проекты», «Мой вклад», «Мои дни» | Task 2, 3, 7 |
| Спор из интерфейса | Task 5 |
| Уведомления о решении | Task 5 (существующий `notify` + статус в UI) |
| Тесты: цифры совпадают с API/старым dashboard | Task 1, 4, 5 |
| Права разработчика | Task 3, 4, 5, 7 |
| S-01: 9 ч → 4 500 ₽ → 0,0450 % | Task 2, 4, 5 |
| P-01: 100 ч → 50 000 ₽ → 0,5 % | Task 6 |
| Cookie + CSRF для новых мутаций | Task 5, 6 |
| Tenant isolation | Task 3, 4, 5 |
| Без миграций и изменения формул | Global Constraints |

## Самопроверка плана

- [x] У каждой задачи есть файлы, интерфейсы, RED-тест и проверка GREEN.
- [x] Типы/имена (`month`, `participant_id`, `project_month`, `project_time`, `participant_equity`, `participant_contributions`, `participant_days`, `day_view`) согласованы между задачами.
- [x] Нет задачи, которая меняет формулы или схему БД.
- [x] Все новые мутации требуют CSRF; все чтения — cookie-сессию и tenant scope.
- [x] Разработчик не получает чужие деньги/ставки/оценки.
- [x] Для каждого Review Focus есть задача с тестом.
- [x] Коммит не входит в обязательные шаги.

