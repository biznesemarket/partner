# API «Партнёра» — OpenAPI-выжимка

| Поле | Значение |
|---|---|
| Версия | 1.3.0 |
| Назначение | Справочник клиента по HTTP API; полная спецификация — `GET /openapi.json`, интерактивно — `GET /docs` |
| Источник | `python tools/openapi_digest.py` (генерируется из `app.openapi()`) |
| Статус | approved — синхронность с кодом проверяет `tests/test_openapi_digest.py` |

## 1. Аутентификация

- `Authorization: Bearer <PARTNER_API_TOKEN>` — глобальный административный токен;
- `Authorization: Bearer <PARTNER_METRICS_TOKEN>` — отдельный токен для `/v1/metrics`
  (если не задан, принимается `PARTNER_API_TOKEN`; при tenant-токенах без
  metrics-токена маршрут закрыт);
- tenant-токены из `PARTNER_TENANT_TOKENS` — роли `director`, `participant`, `lawyer`;
- вебхуки коннекторов аутентифицируются HMAC-подписью платформы, а не Bearer;
- `/v1/projects`, `/v1/people`, `/v1/contracts`, `/v1/me/*` и страницы
  `/app/*` используют cookie-сессию `partner_session`; мутации
  `/v1/projects*`, `/v1/people*`, `/v1/contracts*` и `/v1/me/documents*`
  требуют заголовка `X-CSRF-Token`;
- `/v1/me/projects`, `/v1/me/contributions` и `/v1/me/days` остаются
  read-only (без мутаций);
- без токена открыты `/healthz`, `/v1/healthz`, `/v1/license`.

`/dashboard` — статическая страница; данные она запрашивает у `/v1`
с токеном из `sessionStorage`.

## 2. Эндпоинты

### Система

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/healthz` | Проверка живости API и БД для healthcheck. |
| GET | `/v1/license` | M9.1: состояние лицензии подписки (ADR-0018) — без PII, открыто для мониторинга; используется дежурным и дашбордом установки. |
| GET | `/v1/metrics` | M8.4: эксплуатационные метрики в формате Prometheus text. |

### Аутентификация

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/auth/invitations/accept` | Accept Invitation |
| POST | `/auth/login` | Login |
| POST | `/auth/logout` | Logout |
| GET | `/auth/me` | Me |
| POST | `/auth/password/forgot` | Password Forgot |
| POST | `/auth/password/reset` | Password Reset |

### Сессии и события

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/v1/heartbeats` | Принять heartbeat: идемпотентно по event_id, с опциональной подписью устройства. |
| POST | `/v1/sessions` | Создать сессию участника; повтор с тем же session_id идемпотентен. |

### Устройства

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/devices` | Список устройств участника: публичные метаданные, без приватных ключей. |
| POST | `/v1/devices` | Регистрация устройства: сервер получает только публичный ключ Ed25519. |
| POST | `/v1/devices/{device_id}/revoke` | Отозвать устройство участника; последующие подписанные heartbeat отклоняются. |

### Дни

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/days/{date}` | День участника: часы, сумма, доля и флаги; до закрытия — preview. |
| POST | `/v1/days/{date}/close` | Закрыть день: неизменяемая запись, идемпотентно, поздние события — в adjustments. |
| GET | `/v1/days/{date}/explain` | Объяснение начисления: интервалы, union-секунды по классам, капы, версии. |

### Статусы и флаги

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/equity/{project_id}` | Проектная сводка долей: базовая/текущая доля, рубли, pending, cap_unmet. |
| GET | `/v1/flags` | Флаги закрытых дней для дашборда директора (tenant/project-scoped). |
| GET | `/v1/status/summary` | Сводка директора: суммы по участникам за месяц (по умолчанию текущий). |
| GET | `/v1/status/{participant_id}` | Месячный статус участника: закрытые дни, суммы, доля и флаги. |

### Дайджесты и уведомления

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/digest/day/{date}` | Дайджест закрытого дня: числа воспроизводимы из БД (DoD M6). |
| GET | `/v1/digest/month/{month}` | Месячный дайджест: часы, вклад, доли, остаток пула, pending. |
| GET | `/v1/notifications` | Журнал доставки дайджестов: канал, статус, attempts/last_error (M8.4). |

### Споры

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/v1/days/{date}/disputes` | Спор дня: разработчик помечает день (и опционально интервалы). |
| GET | `/v1/disputes` | Список споров (директор): фильтр по статусу, проекту и месяцу дня. |
| POST | `/v1/disputes/{dispute_id}/resolve` | Решение директора в окне 3 дней; approved → adjustment (append-only). |

### Политика

| Метод | Путь | Назначение |
|---|---|---|
| POST | `/v1/participant-rates` | Индивидуальная ставка участника: приоритетнее ставки проекта. |
| POST | `/v1/policies` | Новая версия политики: иммутабельна, действует с даты (R-4, threat-model §3). |
| POST | `/v1/project-rates` | Ставка проекта по умолчанию с датой (коп./ч). |
| POST | `/v1/project-valuations` | Новая оценка проекта (ADR-0027): версия с датой, переоценка и cap_unmet. |
| POST | `/v1/rate-versions` | Новая версия ставки. Заднее число запрещено (V-04, R-2). |

### Аудит

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/audit` | Журнал действий и инцидентов (директор). Append-only. |

### Юридический модуль и снапшоты

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/legal` | Статус юридического модуля, гейты G-01…G-09 и готовность шаблонов. |
| GET | `/v1/legal/documents` | Журнал сгенерированных юридических документов проекта. |
| POST | `/v1/legal/documents` | Сгенерировать PDF по утвержденному шаблону и поставить email в очередь. |
| POST | `/v1/legal/enable` | Включение legal.enabled: true — только при снятых G-01…G-09 (M7.3). |
| POST | `/v1/legal/export` | Пакет юристу (M7.2): политика, снапшоты, гейты, вопросы, шаблоны M7.4. |
| POST | `/v1/legal/gates/{gate_id}` | Юрист снимает (done) или возвращает (open) гейт; done требует evidence. |
| POST | `/v1/legal/templates/approve` | Утвердить версию шаблонов; без этого PDF/email не генерируются. |
| GET | `/v1/snapshots` | Список месячных снапшотов (директор/юрист) в рамках tenant/project. |
| POST | `/v1/snapshots/{month}` | Месячный снапшот долей (M7.1): вклад ₽ и доли участников, sha256 + git-якорь. |
| GET | `/v1/snapshots/{snapshot_id}` | Снапшот с payload и подписываемым листом (render). |

### Коннекторы

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/connectors/events` | Журнал принятых доставок (без сырых payload) — диагностика коннектора. |
| GET | `/v1/connectors/facts` | Факты репозитория проекта: ветки, коммиты, PR, issues, приемка. |
| POST | `/v1/connectors/{forge}/import` | Импорт фактов из API платформы (backfill) — идемпотентно по delivery_id. |
| POST | `/v1/connectors/{forge}/webhook` | Прием вебхука GitHub/Forgejo/Gitea с проверкой HMAC-подписи. |

### Проекты

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/projects` | Проекты компании; разработчик принудительно видит только свои. |
| POST | `/v1/projects` | Создать проект: политика, ставка, оценка и директор в одной транзакции. |
| GET | `/v1/projects/{project_id}` | Карточка проекта; разработчику — свой проект без ставок и чужих сумм. |
| PATCH | `/v1/projects/{project_id}` | Изменить карточку проекта (только manager-роли). |
| POST | `/v1/projects/{project_id}/archive` | Архивировать проект; повторный вызов идемпотентен. |
| GET | `/v1/projects/{project_id}/members` | Команда проекта; разработчику не отдаются почты участников. |
| POST | `/v1/projects/{project_id}/members` | Добавить участника в команду проекта (только manager-роли). |
| PATCH | `/v1/projects/{project_id}/members/{member_ref}` | Изменить роль участника; `member_ref` — participant_id или user_id. |
| DELETE | `/v1/projects/{project_id}/members/{member_ref}` | Удалить участника; последний директор проекта удалить нельзя (409). |

### Люди

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/people` | Список людей компании и ожидающих приглашений. |
| POST | `/v1/people` | Создать карточку человека без учётной записи. |
| POST | `/v1/people/invite` | Пригласить человека: ссылка отдается один раз, почта — в фоне. |

### Договоры

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/contracts` | Реестр договоров компании с фильтрами по проекту, участнику и статусу. |
| POST | `/v1/contracts` | Создать черновик договора и связанный PDF. |
| GET | `/v1/contracts/{contract_id}/file` | PDF черновика или подписанного договора; файлы только из docs dir. |
| POST | `/v1/contracts/{contract_id}/remind` | Напомнить участнику о подписании (sent/viewed). |
| POST | `/v1/contracts/{contract_id}/send` | Отправить договор участнику; повторная отправка — resent. |
| POST | `/v1/contracts/{contract_id}/signed` | Загрузить подписанный PDF от имени менеджера/юриста. |
| GET | `/v1/me/documents` | Свои договоры разработчика; без карточки участника — пусто. |
| POST | `/v1/me/documents/{contract_id}/decline` | Отклонить свой договор с причиной. |
| GET | `/v1/me/documents/{contract_id}/file` | PDF своего договора; скачивание черновика sent → viewed. |
| POST | `/v1/me/documents/{contract_id}/signed` | Загрузить подписанный PDF своего договора. |

### Бухгалтерия

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/accounting/accruals` | Строки и итоги начислений месяца с фильтрами проекта/участника. |
| GET | `/v1/accounting/export` | Выгрузка начислений CSV/XLSX; GET не мутирует, поэтому без CSRF. |
| GET | `/v1/accounting/summary` | Сводные начисления месяца; чужой проект — 404 и инцидент. |

### Выплаты

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/payouts` | Реестр выплат компании с фильтрами месяца, проекта и участника. |
| POST | `/v1/payouts` | Создать запланированную выплату в пределах доступного начисления. |
| POST | `/v1/payouts/{payout_id}/approve` | Утвердить плановую выплату (только company_admin/director). |
| POST | `/v1/payouts/{payout_id}/cancel` | Отменить выплату; бухгалтер может отменять только плановую. |
| POST | `/v1/payouts/{payout_id}/paid` | Отметить утверждённую выплату выплаченной (только manager-роли). |

### Платформа (суперадмин)

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/admin/audit` | Audit Api |
| GET | `/v1/admin/invoices` | List Invoices Api |
| POST | `/v1/admin/invoices` | Create Invoice Api |
| POST | `/v1/admin/invoices/{invoice_id}/pay` | Pay Invoice Api |
| POST | `/v1/admin/invoices/{invoice_id}/void` | Void Invoice Api |
| GET | `/v1/admin/licenses` | List Licenses Api |
| POST | `/v1/admin/licenses` | Issue License Api |
| POST | `/v1/admin/licenses/{license_id}/renew` | Renew License Api |
| POST | `/v1/admin/licenses/{license_id}/revoke` | Revoke License Api |
| GET | `/v1/admin/overview` | Get Overview |
| GET | `/v1/admin/payments` | List Payments Api |
| GET | `/v1/admin/plans` | List Plans Api |
| POST | `/v1/admin/plans` | Create Plan Api |
| PATCH | `/v1/admin/plans/{plan_id}` | Update Plan Api |
| POST | `/v1/admin/plans/{plan_id}/archive` | Archive Plan Api |
| GET | `/v1/admin/subscriptions` | List Subscriptions Api |
| POST | `/v1/admin/subscriptions` | Set Subscription Api |
| POST | `/v1/admin/subscriptions/{subscription_id}/cancel` | Cancel Subscription Api |
| GET | `/v1/admin/tenants` | List Tenants Api |
| POST | `/v1/admin/tenants` | Create Tenant Api |
| GET | `/v1/admin/tenants/{tenant_id}` | Get Tenant Api |
| PATCH | `/v1/admin/tenants/{tenant_id}` | Update Tenant Api |
| GET | `/v1/admin/usage` | Usage Api |

### Мои данные

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/v1/me/contributions` | Вклад разработчика за месяц: только свои проекты и суммы. |
| GET | `/v1/me/days` | Свои дни разработчика за месяц; чужой проект — 404 без раскрытия. |
| GET | `/v1/me/payments` | Свои начисления и выплаты разработчика; без карточки — пусто. |
| GET | `/v1/me/projects` | Свои проекты разработчика с месячными метриками и текущей долей. |

### Прочее

| Метод | Путь | Назначение |
|---|---|---|
| GET | `/` | Служебный ответ: имя сервиса, версия и ссылка на интерактивный OpenAPI. |

## 3. Схемы запросов

| Схема | Обязательные поля | Все поля |
|---|---|---|
| `ActorIn` | `actor` | `actor` |
| `Body_accept_invitation_auth_invitations_accept_post` | — | `token`, `name`, `password`, `password_confirm`, `csrf_token` |
| `Body_login_auth_login_post` | — | `email`, `password`, `csrf_token`, `next` |
| `Body_logout_auth_logout_post` | — | `csrf_token` |
| `Body_me_upload_signed_api_v1_me_documents__contract_id__signed_post` | `file` | `file` |
| `Body_password_forgot_auth_password_forgot_post` | — | `email`, `csrf_token` |
| `Body_password_reset_auth_password_reset_post` | — | `token`, `password`, `password_confirm`, `csrf_token` |
| `Body_upload_signed_api_v1_contracts__contract_id__signed_post` | `file` | `file` |
| `ContractCreateIn` | `project_id`, `participant_id`, `kind` | `project_id`, `participant_id`, `kind`, `data` |
| `ContractDeclineIn` | `reason` | `reason` |
| `DeviceIn` | `participant_id`, `public_key` | `participant_id`, `public_key`, `label` |
| `DisputeIn` | `participant_id`, `opened_by`, `reason` | `participant_id`, `opened_by`, `reason`, `interval_ids` |
| `DisputeResolveIn` | `decided_by`, `decision` | `decided_by`, `decision`, `delta_cents`, `resolution` |
| `GateIn` | `status`, `actor` | `status`, `evidence`, `actor` |
| `HeartbeatIn` | `event_id`, `session_id`, `seq`, `cls`, `start_utc`, `end_utc` | `event_id`, `session_id`, `seq`, `cls`, `start_utc`, `end_utc`, `signals`, `received_at_utc` |
| `ImportIn` | `project_id`, `repo` | `project_id`, `repo`, `forge`, `source`, `delivery_id`, `items` |
| `InviteIn` | `email`, `role` | `email`, `role`, `name` |
| `InvoiceIn` | `tenant_id`, `due_at` | `tenant_id`, `subscription_id`, `amount_cents`, `due_at` |
| `InvoicePayIn` | — | `method`, `reference`, `comment` |
| `InvoiceVoidIn` | `reason` | `reason` |
| `LegalDocumentIn` | `project_id`, `kind`, `recipient`, `actor` | `project_id`, `kind`, `recipient`, `data`, `actor` |
| `LicenseIn` | `tenant_id`, `edition`, `expires_at` | `tenant_id`, `edition`, `expires_at` |
| `LicenseRenewIn` | `expires_at` | `expires_at` |
| `LicenseRevokeIn` | `reason` | `reason` |
| `ParticipantRateIn` | `project_id`, `effective_from`, `value_cents`, `reason`, `approved_by`, `participant_id` | `project_id`, `effective_from`, `value_cents`, `reason`, `approved_by`, `participant_id` |
| `PayoutCancelIn` | `reason` | `reason` |
| `PayoutCreateIn` | `project_id`, `participant_id`, `month`, `amount_cents` | `project_id`, `participant_id`, `month`, `amount_cents`, `note` |
| `PersonIn` | `display_name` | `display_name` |
| `PlanIn` | `code`, `name`, `price_cents`, `period` | `code`, `name`, `price_cents`, `period`, `max_projects`, `max_people`, `features` |
| `PlanPatchIn` | — | `name`, `price_cents`, `period`, `max_projects`, `max_people`, `features` |
| `PolicyIn` | `project_id`, `params_json`, `approved_by` | `project_id`, `params_json`, `approved_by`, `reason` |
| `ProjectCreateIn` | `name`, `rate_cents_per_hour`, `valuation_rub`, `start_date` | `name`, `description`, `timezone`, `currency`, `repo`, `forge`, `rate_cents_per_hour`, `valuation_rub`, `start_date`, `daily_cap_hours`, `cash_share_pct`, `member_participant_ids` |
| `ProjectMemberIn` | `participant_id`, `role` | `participant_id`, `role` |
| `ProjectMemberUpdateIn` | `role` | `role` |
| `ProjectRateIn` | `project_id`, `effective_from`, `value_cents`, `reason`, `approved_by` | `project_id`, `effective_from`, `value_cents`, `reason`, `approved_by` |
| `ProjectUpdateIn` | — | `name`, `description`, `repo`, `forge` |
| `ProjectValuationIn` | `project_id`, `effective_from`, `value_rub`, `reason`, `approved_by` | `project_id`, `effective_from`, `value_rub`, `reason`, `approved_by`, `adr_ref` |
| `RateVersionIn` | `policy_id`, `effective_from`, `value_cents`, `reason`, `approved_by` | `policy_id`, `effective_from`, `value_cents`, `reason`, `approved_by` |
| `SessionIn` | `session_id`, `participant_id`, `project_id`, `started_at_utc` | `session_id`, `participant_id`, `project_id`, `task_ref`, `branch`, `agent_attached`, `started_at_utc` |
| `SubscriptionIn` | `tenant_id`, `plan_id`, `period_start`, `period_end`, `seats` | `tenant_id`, `plan_id`, `period_start`, `period_end`, `seats` |
| `TemplateApprovalIn` | `version`, `actor` | `version`, `actor`, `pdf_enabled`, `evidence` |
| `TenantIn` | `tenant_id`, `name` | `tenant_id`, `name`, `status` |
| `TenantPatchIn` | — | `name`, `status` |

## 4. Ошибки

Ошибки возвращаются как `{ "detail": { "code": "...", "detail": "..." } }`.
Основные коды: `no_session`, `no_policy`, `day_other_project`,
`cross_tenant_denied`, `participant_scope_denied`, `day_project_conflict`,
`legal_state_busy`, `version_backdated`, `cap_pending`,
`device_signature_required`, `license_invalid`, `license_expired`,
`role_denied`, `csrf_missing`, `project_not_found`,
`project_name_conflict`, `project_archived`,
`participant_not_found`, `member_not_found`, `last_director`,
`already_member`, `role_forbidden`.

Коды и HTTP-статусы совпадают с `docs/03-architecture/overview.md` §6
и `docs/07-ops/installation.md`.
