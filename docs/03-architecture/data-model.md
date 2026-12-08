# Модель данных

| Поле | Значение |
|---|---|
| Версия | 3.5 |
| Дата | 2026-12-07 |
| Заменяет | 3.4 (добавлены платформенные таблицы Phase 6, расчетные таблицы не меняются) |
| Связанные | ADR-0027, ADR-0026, ADR-0029, ADR-0030, equity-model, apps/partner_server/models.py, accounting.py, platform_admin.py, migrations/versions/0010_project_equity.py, 0011_legal_documents.py, 0012_auth_users.py, 0013_projects_team.py, 0014_contracts.py, 0015_payouts.py, 0016_platform_admin.py |
| Статус | Реализовано: ORM + Alembic; SQLite (demo) и PostgreSQL (prod) |

## 1. Реализация и единицы

Схема реализована в `apps/partner_server/models.py` как ORM SQLAlchemy 2.0
с миграциями Alembic. Один и тот же код моделей работает на PostgreSQL
и SQLite. Прототипная схема `apps/partner_cli/schema.sql` сохранена для
CLI-режима.

Единицы хранения: время — секунды/ISO UTC в TEXT, деньги — копейки
INTEGER, доля — `Decimal` в TEXT (18 знаков; в отчетах — проценты),
оценка и `Vmax` — целые рубли. Никаких float.

## 2. Сущности

| Таблица | Назначение | Ключи |
|---|---|---|
| tenants | организации-клиенты | tenant_id |
| projects | проекты организации | project_id, FK tenant, name_key, archived_at |
| participants | люди в организации | participant_id, status, FK user (NULL) |
| project_members | команда проекта и роли в нем | member_id, FK project/participant, role, removed_at |
| identities | аккаунты платформ ↔ человек | identity_id, FK participant |
| policies | версии политик проекта | policy_id, FK project, policy_version, sha256 |
| project_rates | ставка проекта по умолчанию с датами | project_id, effective_from, value_cents |
| participant_rates | индивидуальная ставка участника с датами | project_id, participant_id, effective_from, value_cents |
| project_valuations | версии оценки проекта | project_id, effective_from, value_rub, adr_ref |
| rate_versions | устаревшая ставка политики (совместимость чтения) | policy_id, effective_from |
| valuation_versions | устаревшая оценка политики (совместимость чтения) | policy_id, effective_from |
| sessions | сессии работы | session_id, FK participant/project, task_ref |
| heartbeats | сырые события | event_id, FK session, seq, received_at_utc |
| intervals | классифицированные интервалы | interval_id, FK session, cls, start/end UTC |
| day_records | закрытые дни | day_id, project_id, participant_id, date |
| adjustments | компенсирующие записи дня | adjustment_id, FK day_record |
| equity_adjustments | корректировки лимита/порога (cap_unmet) | adjustment_id, project_id, participant_id |
| snapshots | месячные снапшоты | snapshot_id, month, sha256, git_ref |
| flags | флаги дня | FK day_record, code |
| audit_logs | аудит действий и инцидентов | audit_id, ts, actor, entity, action |
| disputes | споры дня | dispute_id, FK day_record, status |
| notifications | очередь доставки (email/agent_chat/webhook, PDF-вложение) | notification_id, kind, recipient, status, attachment_path |
| connector_events | вебхуки git-платформ | delivery_id, forge, project_id |
| repo_facts | факты веток/коммитов/PR | fact_id, project_id, kind |
| devices | устройства с публичным ключом Ed25519 | device_id, participant_id, public_key, status |
| legal_documents | сгенерированные PDF по утвержденным шаблонам | document_id, project_id, kind, template_version, sha256, contract_id (NULL) |
| contracts | договоры с участниками (Фаза 4) | contract_id, FK project/participant, kind, status, document_id, signed_file, signed_sha256 |
| contract_events | append-only журнал событий договора | event_id, FK contract, type, actor, payload_json |
| payouts | выплаты участнику за месяц (Фаза 5) | payout_id, FK project/participant, month, amount_cents, status |
| plans | тарифы платформы (Фаза 6) | plan_id, code (unique), price_cents, period, limits, features_json, status |
| subscriptions | подписка tenant на тариф | subscription_id, FK tenant/plan, status, period, seats, amount_cents |
| invoices | счета tenant за подписку | invoice_id, FK tenant/subscription, number (unique), amount_cents, status, due_at |
| payments | платформенные платежи tenant → вендор | payment_id, FK tenant/invoice (unique), amount_cents, status, paid_at |
| licenses | реестр выдачи лицензий | license_id, FK tenant, edition, key_fingerprint (unique), expires_at, status |
| users | вход в кабинеты по почте/паролю | user_id, email (unique), password_hash, is_superadmin |
| user_sessions | cookie-сессии кабинетов | session_id, token_hash (unique), csrf_token, expires_at |
| tenant_memberships | роль пользователя в компании | membership_id, user_id, tenant_id, role |
| invitations | одноразовые приглашения | invitation_id, token_hash (unique), email, role, status |

### 2.1 Кабинеты: пользователи и доступы (Фаза 1)

- `users`: `email` уникален и нормализуется (lower/strip); пароль — только
  scrypt-хеш; `status` (`active/disabled`); `is_superadmin` — платформенный
  флаг, не членство.
- `user_sessions`: в БД sha256 cookie-токена, `csrf_token` для мутаций,
  `active_tenant_id` — выбранная компания, `expires_at`, `revoked_at`.
- `tenant_memberships`: уникальная пара `(user_id, tenant_id)`; роли
  `company_admin`, `director`, `developer`, `lawyer`, `accountant`.
- `invitations`: в БД sha256 токена; `status`
  (`pending/accepted/revoked/expired`); срок по умолчанию 7 дней.
  Приглашение одноразовое; повторная выдача отзывает прежнее pending.

### 2.2 DayRecord (ADR-0027)

| Поле | Тип | Смысл |
|---|---|---|
| paid_seconds | int | оплачиваемые секунды после капа |
| amount_cents | int | рубли дня |
| cash_cents | int | денежная часть |
| equity_cents | int | часть, идущая в долю |
| rate_cents | int | ставка дня, коп./ч |
| valuation_rub | int | оценка на дату закрытия |
| share | TEXT | зафиксированная доля дня (доля единицы) |
| share_bp | TEXT | доля дня в базисных пунктах (для отчетов) |
| vmax_rub | int | максимум оценки с даты дня |
| pending_share | TEXT | доля, не поместившаяся в лимит 100% |
| cap_unmet | TEXT | доля, не начисленная из-за лимита (корректировки) |
| rate_version | int | номер версии ставки |
| valuation_version | int | номер версии оценки |
| policy_version | int | версия политики |
| sha256_input | TEXT | отпечаток входа расчета |
| closed_at | TEXT | момент закрытия (ISO UTC) |

`share` и `pending_share` фиксируются при закрытии и не переписываются.
`cap_unmet` на дне хранит 0 при закрытии; нехватка из-за порога
фиксируется `equity_adjustments` при переоценке.

### 2.3 Ставки и оценки

`project_rates`:

```text
project_id, effective_from, value_cents, reason, approved_by, created_at
```

`participant_rates`:

```text
project_id, participant_id, effective_from, value_cents, reason,
approved_by, created_at
```

`project_valuations`:

```text
project_id, effective_from, value_rub, reason, approved_by, adr_ref,
created_at
```

Ставка участника приоритетнее ставки проекта. Обе действуют с даты и
только на новые дни. Заднее число запрещено (V-04).

### 2.4 Корректировки лимита

`equity_adjustments` — append-only записи при переоценке, когда порог
требует больше 100%:

```text
adjustment_id, project_id, participant_id, date, valuation_rub,
requested_share, allocated_share, unmet_share, reason, created_at
```

Уже принятые доли не меняются. Доля основателя — вычисляемый остаток
до 100%, отдельной колонки нет.

### 2.5 Проекты, команда и люди (Фаза 2)

`projects` дополняется полями карточки проекта:

| Поле | Тип | Смысл |
|---|---|---|
| description | TEXT (2000) | описание проекта, по умолчанию `""` |
| currency | TEXT (3) | валюта, по умолчанию `RUB` (три заглавные латинские буквы) |
| name_key | TEXT (255), NULL | нормализованное имя (`strip` + схлопывание пробелов + `casefold`) для поиска дублей |
| archived_at | TEXT (32), NULL | момент архивации (ISO UTC); NULL — активный проект |
| created_at | TEXT (32), NULL | момент создания (ISO UTC) |
| created_by | TEXT (64), NULL | `user_id` создателя |

Уникальность имени: уникальный индекс `(tenant_id, name_key)`
(`uq_projects_tenant_name_key`). Дубликат имени без учета регистра →
409 `project_name_conflict`. У legacy-проектов `name_key` может быть NULL
(прямое создание `Project` в тестах); NULL не конфликтует с уникальным
индексом. Архивный проект скрыт из списка по умолчанию, но доступен по
прямому ID; мутации архивного проекта запрещены (`project_archived`).

`participants` получает `user_id` (NULL → `users.user_id`): карточка
человека может существовать без учетной записи и связывается с кабинетом
при принятии приглашения. Уникальность `(tenant_id, user_id)`
(`uq_participant_tenant_user`): один пользователь — один человек в компании.

`project_members` — команда проекта:

```text
member_id, project_id, participant_id, role, created_at, created_by, removed_at
```

- `role` ∈ `director`, `developer`, `lawyer`, `accountant`
  (`ck_project_member_role`); роли команды проекта не дают доступа к
  кабинету — только к проекту.
- Уникальность `(project_id, participant_id)` (`uq_project_member`):
  один участник — одна роль в проекте; индекс
  `(participant_id, project_id)` ускоряет выборку «мои проекты».
- Удаление — soft-remove: `removed_at` помечает историю, строка не
  удаляется; повторное добавление снимает `removed_at` и меняет роль.
- Последнего директора проекта нельзя понизить или удалить (`last_director`,
  409).

Правило предметной области: команда проекта — это `participants`
(карточки людей), а не `users` (аккаунты). Приглашение по почте создает
`invitations`; при принятии создается/находится `users`, членство
`tenant_memberships` и `participants` (через `ensure_participant_for_user`),
после чего человек появляется в «Людях» и может быть добавлен в команду
проекта.

### 2.6 Договоры (Фаза 4)

`contracts` — единица жизненного цикла договора:

```text
contract_id, tenant_id, project_id, participant_id, kind, status,
template_version, document_id, recipient, sent_at, viewed_at, signed_at,
declined_at, expires_at, reminder_at, signed_file, signed_sha256,
decline_reason, created_by, created_at, updated_at
```

- `kind` ∈ `contract`, `amendment` (`ck_contracts_kind`);
  `status` ∈ `draft`, `sent`, `viewed`, `signed`, `declined`, `expired`
  (`ck_contracts_status`). Разрешенные переходы: `draft → sent`;
  `sent → sent` (повторная отправка/resent), `sent → viewed|signed|
  declined|expired`; `viewed → signed|declined|expired`. `signed`,
  `declined`, `expired` — терминальные, исходящих переходов нет.
- `document_id` ссылается на `legal_documents` (PDF черновика по
  утвержденному шаблону); `legal_documents.contract_id` — логическая
  обратная связь без FK (документ может предшествовать договору).
- Отметки `sent_at`, `viewed_at`, `signed_at`, `declined_at`,
  `expires_at`, `reminder_at` — ISO UTC. `expires_at` и `reminder_at`
  выставляются при отправке (`PARTNER_CONTRACT_TTL_DAYS` 14 дней,
  `PARTNER_CONTRACT_REMIND_DAYS` 3 дня).
- Подписанный файл: `signed_file` — относительный путь
  `signed/<contract_id>-signed.pdf` внутри `PARTNER_LEGAL_DOCS_DIR`;
  `signed_sha256` — sha256 содержимого; загрузка только `sent/viewed`,
  повторная — 409. Имя файла генерирует сервер, пользовательское не
  используется.
- `decline_reason` — причина отказа 5…2000 символов.
- Индексы `(tenant_id, status)`, `(project_id, status)`,
  `(participant_id, status)` ускоряют реестр и фильтры.

`contract_events` — append-only журнал: `event_id`, `contract_id`,
`tenant_id`, `project_id`, `type` (`created`, `sent`, `resent`, `viewed`,
`signed`, `declined`, `expired`, `reminded`), `actor`, `payload_json`,
`created_at`. События не редактируются и не удаляются; индексы
`(contract_id, created_at)` и `(tenant_id, project_id)`.

### 2.7 Выплаты и начисления (Фаза 5)

`payouts` — выплата участнику за месяц:

```text
payout_id, tenant_id, project_id, participant_id, month, amount_cents,
status, note, created_by, created_at, approved_by, approved_at,
paid_by, paid_at, cancelled_by, cancelled_at, cancel_reason
```

- `month` — `YYYY-MM`; `amount_cents` — положительные копейки
  (`ck_payouts_amount`); `note` — до 1000 символов; `tenant_id` — без FK,
  изоляция на API/UI.
- `status` ∈ `planned`, `approved`, `paid`, `cancelled`
  (`ck_payouts_status`). Разрешенные переходы:
  `planned → approved|cancelled`, `approved → paid|cancelled`;
  `paid`, `cancelled` — терминальные. Отдельного журнала событий нет:
  история — отметки времени и append-only `audit_logs`;
  update/delete-эндпоинтов нет.
- Индексы `(tenant_id, status)`, `(project_id, month)`,
  `(participant_id, month)` ускоряют реестр и фильтры.
- Переплата запрещена: при создании
  `due = cash_accrued − (planned + approved + paid)`; сумма сверх `due`
  → 422 `payout_exceeds_due` без записи. Проверка идет под блокировкой
  проекта (`FOR UPDATE` на PostgreSQL; SQLite игнорирует). Отмененная
  выплата освобождает сумму.

Агрегаты начисления (`accounting.month_accruals`, только чтение закрытых
`day_records` и `adjustments`):

- `cash_accrued` = Σ(`day.cash_cents` + `cash_delta`), где по ADR-0029
  `cash_delta = ROUND_HALF_UP(delta_cents * day.cash_cents / day.amount_cents)`
  (0 при `day.amount_cents == 0`); `equity_accrued` =
  `effective_amount − cash_accrued`, поэтому
  `cash_accrued + equity_accrued = effective_amount`.
- `effective_amount = day.amount_cents + Σ adjustments.delta_cents`.
- `committed = planned + approved + paid`; `unpaid = cash_accrued − paid`;
  `due = max(cash_accrued − committed, 0)`.
- Сверка со снапшотом: если в `snapshots` месяца есть участник, строка
  получает `snapshot_share_pct`, `snapshot_amount_cents` и
  `snapshot_share_delta_pct = live share_pct − snapshot share_pct`
  (4 знака). Снапшот и закрытые дни не перезаписываются.
- Экспорт (`export_table`) отдает 14 колонок без итоговой строки:
  «Месяц», «Проект», «Участник», «Дней», «Часов», «Начислено» (полное
  эффективное, cash + equity), «Денежная часть» (`cash_accrued`),
  «Доля, %», «Снапшот, %», «Δ доли, п.п.», «Запланировано»,
  «Утверждено», «Выплачено», «К выплате»
  (`unpaid = cash_accrued − paid`, не `due`). Итоги остаются в
  `/v1/accounting/summary|accruals`.

### 2.8 Платформенный кабинет (Фаза 6)

`tenants` дополняется `status` (`active|suspended|archived`,
`ck_tenants_status`) и `plan_id` (FK `plans`, NULL — тарифа нет).
`plan_id` синхронизируется с активной подпиской.

`plans`:

```text
plan_id, code (unique), name, price_cents, period (month|once),
max_projects (NULL = без лимита), max_people (NULL = без лимита),
features_json, status (active|archived), created_at, updated_at, created_by
```

`subscriptions`:

```text
subscription_id, tenant_id, plan_id, status (active|past_due|cancelled),
period_start, period_end, seats, amount_cents, created_at, updated_at,
created_by
```

Смена тарифа отменяет прежнюю активную подписку и создаёт новую;
`amount_cents` — снапшот цены тарифа. Неактивный tenant (`suspended`,
`archived`) не получает новую подписку.

`invoices`:

```text
invoice_id, tenant_id, subscription_id (NULL), number (unique),
amount_cents, status (issued|paid|void), issued_at, due_at, paid_at,
created_at, created_by
```

`payments` — платформенные платежи tenant → вендор, не путать с
Phase 5 `payouts`:

```text
payment_id, tenant_id, invoice_id (unique), amount_cents,
status (recorded|refunded), paid_at, method, reference, comment,
created_at, created_by
```

Оплата счёта создаёт один `recorded` платёж и переводит счёт в `paid`;
повторная оплата и void оплаченного — 409. «Просрочен» — вычисляемое
состояние счёта (`issued` + `due_at < today`), не запись в БД.

`licenses` — append-only реестр выдачи:

```text
license_id, tenant_id, edition, key_fingerprint (unique),
secret_fingerprint, issued_at, expires_at, grace_days,
status (active|revoked), revoked_at, revoke_reason, created_by
```

Полный ключ и секрет не хранятся: в БД только sha256 fingerprints.
Состояние `active|grace|expired|revoked` вычисляется из `expires_at`,
`grace_days` и `status`. Продление создаёт новую запись; продлевать можно
только актуальную (последнюю) запись, новый срок должен быть в будущем и
позже текущего. Runtime-гейт `service.close_day` продолжает читать
env-ключ установки (ADR-0030).

## 3. HTTP API

| Эндпоинт | Метод | Назначение |
|---|---|---|
| /healthz | GET | healthcheck + проверка БД |
| /v1/sessions | POST | создание сессии |
| /v1/heartbeats | POST | прием пульса + интервала; подпись Ed25519 |
| /v1/days/{date} | GET | день: часы, рубли, доля, Vmax, pending, cap_unmet |
| /v1/days/{date}/close | POST | закрытие дня |
| /v1/days/{date}/explain | GET | объяснение начисления |
| /v1/status/{participant_id} | GET | месячный итог участника |
| /v1/status/summary | GET | сводка директора за месяц |
| /v1/equity/{project_id} | GET | проектная сводка: доли, рубли, Vmax, pending, cap_unmet, доля основателя |
| /v1/digest/day/{date} | GET | дневной дайджест |
| /v1/digest/month/{month} | GET | месячный дайджест |
| /v1/days/{date}/disputes | POST | спор дня |
| /v1/disputes/{id}/resolve | POST | решение директора |
| /v1/disputes | GET | список споров |
| /v1/notifications | GET | журнал доставки |
| /v1/policies | POST | новая версия политики |
| /v1/project-valuations | POST | новая оценка проекта |
| /v1/project-rates | POST | новая ставка проекта |
| /v1/participant-rates | POST | индивидуальная ставка участника |
| /v1/rate-versions | POST | устаревший endpoint ставки политики (совместимость) |
| /v1/audit | GET | журнал действий |
| /v1/legal, /v1/legal/gates/{id}, /v1/legal/enable, /v1/legal/export | GET/POST | юридический модуль |
| /v1/legal/templates/approve, /v1/legal/documents | POST/GET | утверждение шаблонов, PDF+email, журнал документов |
| /v1/snapshots/{month}, /v1/snapshots | POST/GET | месячные снапшоты |
| /v1/metrics | GET | метрики Prometheus |
| /v1/license | GET | состояние лицензии |
| /v1/devices, /v1/devices/{id}/revoke | POST/GET | устройства: регистрация публичного ключа, отзыв |
| /v1/connectors/{forge}/webhook | POST | вебхук git-платформы |
| /v1/connectors/{forge}/import | POST | backfill фактов |
| /v1/connectors/facts, /v1/connectors/events | GET | факты и журнал доставок |
| /auth/login, /auth/logout, /auth/me | POST/POST/GET | вход, выход, текущий пользователь |
| /auth/invitations/accept | POST | принять приглашение и задать пароль |
| /auth/password/forgot, /auth/password/reset | POST | ссылка сброса и новый пароль |
| /v1/projects | GET/POST | список проектов и создание проекта (cookie-сессия, CSRF на POST) |
| /v1/projects/{id} | GET/PATCH | карточка проекта: чтение и изменение (manager-роли) |
| /v1/projects/{id}/archive | POST | архивация проекта (идемпотентно) |
| /v1/projects/{id}/members, /v1/projects/{id}/members/{ref} | GET/POST/PATCH/DELETE | команда проекта: список, добавление, смена роли, soft-remove |
| /v1/people, /v1/people/invite | GET/POST | люди компании, карточка без аккаунта, приглашение |
| /v1/contracts | GET/POST | реестр договоров с фильтрами и создание черновика (cookie+CSRF); детальная карточка — HTML `/app/contracts/{contract_id}` |
| /v1/contracts/{contract_id}/send, /v1/contracts/{contract_id}/remind | POST | отправка/повторная отправка и напоминание |
| /v1/contracts/{contract_id}/signed, /v1/contracts/{contract_id}/file | POST/GET | загрузка подписанного PDF и выдача PDF черновика/подписанного (истечение перед выдачей) |
| /v1/accounting/summary, /v1/accounting/accruals | GET | сводка и строки начислений месяца с фильтрами проекта/участника (cookie, роли company_admin/director/accountant) |
| /v1/accounting/export?format=csv|xlsx | GET | выгрузка начислений и сверки со снапшотом; роль/tenant проверяются, экспорт в аудите |
| /v1/payouts, /v1/payouts/{payout_id}/approve, /v1/payouts/{payout_id}/paid, /v1/payouts/{payout_id}/cancel | GET/POST | реестр и жизненный цикл выплат; POST с CSRF и guard переплаты |
| /v1/me/payments | GET | свои начисления и выплаты разработчика (только собственный participant_id) |
| /v1/admin/overview, /v1/admin/usage, /v1/admin/audit | GET | платформенные агрегаты, использование и аудит (только superadmin) |
| /v1/admin/tenants, /v1/admin/tenants/{id} | GET/POST/PATCH | компании: список, создание, карточка, статус |
| /v1/admin/plans, /v1/admin/plans/{id}, /v1/admin/plans/{id}/archive | GET/POST/PATCH | тарифы: список, создание, изменение, архивация |
| /v1/admin/subscriptions, /v1/admin/subscriptions/{id}/cancel | GET/POST | подписки tenant и смена тарифа |
| /v1/admin/invoices, /v1/admin/invoices/{id}/pay, /v1/admin/invoices/{id}/void | GET/POST | счета, оплата (создаёт платформенный Payment) и аннулирование |
| /v1/admin/payments | GET | платформенные платежи tenant → вендор |
| /v1/admin/licenses, /v1/admin/licenses/{id}/renew, /v1/admin/licenses/{id}/revoke | GET/POST | реестр лицензий, выпуск/продление (ключ один раз) и отзыв |
| /v1/me/documents, /v1/me/documents/{contract_id}/file | GET | свои договоры разработчика и скачивание PDF (истечение, затем просмотр → viewed) |
| /v1/me/documents/{contract_id}/signed, /v1/me/documents/{contract_id}/decline | POST | загрузка подписанного PDF и отказ с причиной |
| /app/projects, /app/projects/new, /app/projects/{id} | GET/POST | страницы проектов: список, создание, карточка (обзор/команда/договоры/настройки) |
| /app/people | GET/POST | страница людей: список, создание карточки, приглашение |
| /app/accounting | GET/POST | бухгалтерия: начисления, выплаты, CSV/XLSX; создание/утверждение/оплата/отмена |
| /app/payments | GET | выплаты разработчика: только свои начисления и выплаты, read-only |
| /app/documents | GET | документы разработчика: свои договоры, скачивание, подпись, отказ |
| /app/companies, /app/companies/{id} | GET/POST | платформенные компании и карточка: подписка, счета, лицензии, пользователи (superadmin) |
| /app/plans, /app/payments, /app/licenses, /app/usage, /app/audit | GET/POST | платформенные тарифы, счета/платежи, лицензии, использование, аудит (superadmin) |
| /app, /app/{section} | GET | кабинеты ролей (Jinja2, cookie-сессия) |

Аутентификация: Bearer при заданном `PARTNER_API_TOKEN`; tenant-токены
`PARTNER_TENANT_TOKENS`; demo-режим без токена — только local.
Кабинеты `/app` используют httpOnly cookie-сессию (в БД sha256 токена),
CSRF double-submit и серверные проверки ролей. Те же cookie-сессия и
CSRF-заголовок `X-CSRF-Token` действуют для ролевых JSON-эндпоинтов
`/v1/projects*`, `/v1/people*`, `/v1/contracts*`, `/v1/payouts*` и
мутаций `/v1/me/documents*`; в `/v1/payouts*` CSRF обязателен только для
POST, а GET-эндпоинты `/v1/accounting/*` (сводка, начисления, экспорт)
только читают и CSRF не требуют. Экспорт дополнительно проверяет
роль/tenant и пишется в аудит. Bearer-токены и `/dashboard` остаются без
изменений.
Подпись heartbeat — Ed25519: устройство хранит приватный ключ, сервер —
публичный. HMAC-секрет устройства в БД не хранится.

## 4. ERD (текстовый)

```text
tenants 1──n projects 1──n policies
                       ├── n project_rates
                       ├── n participant_rates
                       ├── n project_valuations
                       ├── n sessions 1──n heartbeats
                       │      └── 1──n intervals
                       ├── n connector_events 1──n repo_facts
                       └── n day_records n──1 participants
                              ├── n adjustments
                              ├── n flags
                              ├── n disputes
                              └── n equity_adjustments
participants 1──n identities
participants 1──n devices (public_key, status)
projects 1──n project_members n──1 participants
projects 1──n contracts n──1 participants
contracts 1──n contract_events
contracts 1──0..1 legal_documents (document_id FK; обратный contract_id — логический)
projects 1──n payouts n──1 participants
payouts (tenant_id логический; месяц YYYY-MM)
participants 0──1 users (user_id, NULL без аккаунта)
users 1──n user_sessions
users 1──n tenant_memberships n──1 tenants
tenants 1──n invitations
snapshots (агрегация месяца)
notifications (tenant/project)
audit_logs (tenant/project)
```

## 5. Ключевые ограничения целостности

| Правило | Реализация |
|---|---|
| Дневная запись после закрытия не обновляется | UPDATE запрещен; правка только через adjustments |
| Уникальность event_id | PK heartbeats = event_id |
| seq монотонный в сессии | уникальный индекс (session_id, seq) |
| Версии ставки/оценки не задним числом | проверка в коде + V-04 |
| Сессия без task_ref | флаг no_task_link, класс idle |
| День в поясе проекта | date + tz; разрез по 00:00 пояса |
| День принадлежит проекту | project_id обязателен; day_id = `project\|participant\|date` |
| Один открытый спор на день | проверка в disputes.open_dispute |
| Решение по спору — в окне 3 дней | window_deadline |
| Корректировка не меняет день | append-only; эффективная сумма и доля = запись + Σ дельт |
| Лимит 100% | base share sum ≤ 1; сверх — pending/cap_unmet |
| Доля основателя | вычисляется: 1 − сумма текущих долей |
| Уникальная почта пользователя | unique `users.email` (нормализованный lower/strip) |
| Одно членство на компанию | unique `(user_id, tenant_id)` |
| Одноразовое приглашение | unique `invitations.token_hash` + статусная проверка |
| Одна активная cookie-сессия на токен | unique `user_sessions.token_hash` |
| Уникальное имя проекта в компании | unique `(tenant_id, name_key)`; дубликат без учета регистра → 409 |
| Один участник на пользователя в компании | unique `(tenant_id, user_id)` в `participants` |
| Один участник — одна роль в проекте | unique `(project_id, participant_id)`; soft-remove через `removed_at` |
| Последний директор проекта | нельзя понизить/удалить (`last_director`, 409) |
| Архив вместо удаления проекта | `archived_at`; список скрывает, прямой просмотр и аудит работают |
| Статус договора из белого списка | `ck_contracts_status` + проверка переходов в `contracts.can_transition` |
| Вид договора из белого списка | `ck_contracts_kind` (`contract`/`amendment`) |
| Терминальные статусы договора | `signed`/`declined`/`expired` без исходящих переходов |
| История договора неизменяема | `contract_events` append-only, без UPDATE/DELETE |
| Подписанный файл только из docs dir | путь резолвится и проверяется на вложенность в `PARTNER_LEGAL_DOCS_DIR` |
| Сумма выплаты положительна | `ck_payouts_amount` + валидация API (`payout_amount_invalid`, 422) |
| Статус выплаты из белого списка | `ck_payouts_status` + `accounting.can_transition` |
| Терминальные выплаты | `paid`/`cancelled` без исходящих переходов |
| Переплата запрещена | `create_payout` проверяет `due` под блокировкой проекта (`FOR UPDATE` на PostgreSQL; SQLite игнорирует) |
| Выплаты не меняют начисления | `accounting` только читает `day_records`/`adjustments`; create/approve/paid/cancel их не пишут |
| Экспорт без чужих данных | роль и tenant проверяются в API; формульная защита; экспорт в аудите |

## 6. Миграция

`0010_project_equity.py` создает `project_rates`, `participant_rates`,
`project_valuations`, `equity_adjustments`, добавляет поля DayRecord
(`rate_cents`, `valuation_rub`, `share`, `vmax_rub`, `pending_share`,
`cap_unmet`), `adjustments.delta_share` и заменяет `devices.secret`
на `devices.public_key`. `0011_legal_documents.py` добавляет
`notifications.attachment_path/name` и журнал `legal_documents`.
`0012_auth_users.py` добавляет `users`, `user_sessions`,
`tenant_memberships`, `invitations` (Фаза 1 кабинетов); расчетные
таблицы не меняются.
`0013_projects_team.py` добавляет к `projects` поля `description`,
`currency`, `name_key`, `archived_at`, `created_at`, `created_by` с backfill
`name_key` через `casefold`, уникальный индекс `(tenant_id, name_key)` и
индекс `(tenant_id, archived_at)`; к `participants` — `user_id` и
уникальность `(tenant_id, user_id)`; создает `project_members`. Шаги
идемпотентны (проверка наличия колонок/индексов/таблиц). Дубликаты имен без
учета регистра автоматически не чинятся: до выката данные нужно почистить,
иначе создание уникального индекса упадет. Расчетные таблицы не меняются.
`0014_contracts.py` создает `contracts` и `contract_events` с CHECK-статусами
и индексами, добавляет `legal_documents.contract_id` и индекс
`ix_legal_documents_contract`; шаги идемпотентны, на исторических БД без
`legal_documents` связь не добавляется. Расчетные таблицы не меняются.
`0015_payouts.py` создает `payouts` с CHECK суммы/статуса, FK на проект и
участника и индексами `(tenant_id, status)`, `(project_id, month)`,
`(participant_id, month)`; шаги идемпотентны (проверка таблицы/индексов),
расчетные таблицы не меняются.
Старые данные не мигрируются: в эксплуатации нет старых устройств
и начислений (ADR-0027 §1).

## 7. Приватность

Хранятся только метаданные активности: счетчики ввода, фокус, вызовы
инструментов, коммиты. Не хранятся: содержимое файлов, переписка,
скриншоты, код. Сырые события удаляются через `raw_events_retention_days`
(90); интервалы и дневные записи — бессрочно как доказательная база.

Кабинеты: пароль хранится только как scrypt-хеш; cookie-сессии и приглашения
хранятся как sha256, reset-токены — как scrypt-хеш с фиксированной солью в
`users`/`invitations`/`user_sessions`. Сырой reset-токен существует в
исходящем уведомлении до попытки доставки и затем удаляется; в cookie —
только cookie-сессия.

## 8. Примеры строк

```text
day_records: 2026-11-12, participant=dev1, project=partner,
             paid_seconds=32400 (9 ч), amount_cents=450000,
             rate_cents=50000, valuation_rub=10000000,
             share=0.00045, vmax_rub=10000000,
             pending_share=0, cap_unmet=0
project_valuations: partner, 2026-11-12, 10000000, ADR-0027
participant_rates: partner|dev1|2027-02-01, 70000, "индивидуальная"
devices: dev-…, participant=dev1, public_key=ed25519:…, status=active
```

## История изменений

| Версия | Дата | Изменение |
|---|---|---|
| 2.0 | 2026-11-13 | M4: ORM + Alembic, HTTP API, union на сервисном слое |
| 2.1 | 2026-11-13 | M6: disputes и notifications, миграция 0002_m6 |
| 2.2 | 2026-11-14 | v1.2 tenant/RBAC: tenant-токены, DayRecord.project_id, project-scoped day_id |
| 3.0 | 2026-11-28 | ADR-0027: проектные ставки/оценки, share/Vmax/pending/cap_unmet, Ed25519, миграция 0010 |
| 3.1 | 2026-12-01 | Фаза 1 кабинетов: users, user_sessions, tenant_memberships, invitations (/app, /auth, cookie+CSRF), миграция 0012 |
| 3.2 | 2026-12-01 | Фаза 2: projects (name_key, archived_at, created_*), participants.user_id, project_members, эндпоинты /v1/projects и /v1/people, миграция 0013 |
| 3.3 | 2026-12-05 | Фаза 4: contracts, contract_events, legal_documents.contract_id, статусы и подписанный файл, миграция 0014 |
| 3.4 | 2026-12-06 | Фаза 5: payouts (статусы, due/committed/unpaid), денежная доля корректировки ADR-0029, сверка со снапшотом, миграция 0015 |
