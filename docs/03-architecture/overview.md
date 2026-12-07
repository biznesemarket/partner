# Архитектура «Партнера» (C4 L1–L3)

| Поле | Значение |
|---|---|
| Версия | 3.6 |
| Дата | 2026-12-07 |
| Назначение | Полное описание архитектуры по модели C4: контекст, контейнеры, компоненты, ключевые потоки, API |
| Аудитория | разработчик клиента и продукта |
| Статус | approved — C4 L1–L3 сверен с кодом; добавлены Фазы 1–6 (кабинеты, проекты и люди, сводки, договоры, бухгалтерия, платформа) |
| Связанные | data-model.md, connectors.md, agent-kit.md, time-accounting.md, legal-module.md, ADR-0016, ADR-0017, ADR-0021, ADR-0029, ADR-0030, installation.md |
| Заменяет | overview.md 1.0 (сокращенный обзор) |

## 1. Назначение и принципы

1. **Гибридное хранилище (ADR-0016).** Поток событий времени → БД
   (истина для событий); принятые дневные итоги и месячные снапшоты →
   якорь в git (доказательная база для споров и юриста).
2. **Self-hosted, мультитенантность.** Tenant → проекты → участники;
   данные клиента не покидают его периметр. Изоляция tenant проверяется
   на каждом запросе и подтверждена тестами `tests/test_tenant.py`.
3. **Правила в репозитории клиента.** `policy.yaml` + `AGENTS.md` —
   источник правил; сервер читает и версионирует политику.
4. **Deny by default.** Bearer-токен на всех данных, tenant-токены
   `PARTNER_TENANT_TOKENS`, Ed25519 устройства и HMAC вебхуков; открыты
   только `/healthz`, `/v1/healthz`, `/v1/license`; `/v1/metrics` —
   по Bearer `PARTNER_METRICS_TOKEN` (или `PARTNER_API_TOKEN`).
   Роли tenant-токенов (T-06): `director` — агрегаты и управление,
   `participant` — только свои данные, `lawyer` — только legal/snapshots;
   отказы и выход за `participant_id` пишутся в аудит.
5. **Append-only.** Интервалы, закрытые `day_records`, корректировки
   `adjustments` и снапшоты не перезаписываются; правки — только
   компенсирующими записями (ADR-0021).
6. **Минимум сервисов в MVP.** Витрина — дайджест + CLI (ADR-0018);
   отдельный аналитический дашборд не строим до спроса. Ролевые кабинеты
   `/app` — это рабочие экраны участников по приглашению (вход, роли, CSRF),
   а не публичная витрина; их наличие ограничение ADR-0018 не отменяет.
7. **Роли Фаз 2–5.** Компания и проекты управляются ролями
   `company_admin`/`director`; `developer` видит только свои проекты,
   свою команду, свои суммы и долю через «Мой вклад»/«Мои дни»,
   `/v1/me/*` и read-only `/app/payments`, но не видит ставки, оценки,
   чужие суммы и настройки; `lawyer` работает с договорами и legal, а
   `accountant` — с начислениями, выплатами и экспортом в `/app/accounting`
   без права утверждать/оплачивать. `superadmin` — платформенный флаг без
   членства. Чужие ID в tenant-контексте дают 404, а не 403 (не раскрываем
   существование), с записью в аудит.

## 2. C4 L1 — контекст системы

```text
[Директор] ────────(1) политика, решения, сводки──────────────┐
[Разработчик] ─────(2) сессии и heartbeat через agent-kit─────┤
[ИИ-агент] ────────(3) MCP: старт, heartbeat, статус──────────┤
[Git-платформа] ───(4) вебхуки push / PR / issues─────────────┤
                                                               ▼
                                                         [ Партнер ]
                                                               │
        ┌──────────────────(5) дайджесты────────────────────────┤
        ▼                                                      │
[Почта / webhook / agent_chat]                                 │
                                                               │
[Юрист] ◀──────────(6) снапшоты и пакет документов────────────┤
                                                               │
[Git-репозиторий проекта] ◀──(7) git-якорь месячного снапшота──┘
```

| # | Откуда → куда | Что передается | Канал и защита |
|---|---|---|---|
| 1 | Директор → сервер | политика, версии ставки, решения по спорам, запросы сводок | HTTPS, Bearer |
| 2 | Разработчик → agent-kit → сервер | сессии, интервалы heartbeat, сигналы активности | HTTPS, Bearer + Ed25519 устройства |
| 3 | ИИ-агент → MCP-сервер agent-kit | вызовы инструментов `partner_*`, подтверждение человека | stdio JSON-RPC |
| 4 | Git-платформа → сервер | push, pull_request, issues: только метаданные | HTTPS, HMAC вебхука |
| 5 | Сервер → каналы | дневной и месячный дайджест, уведомления о спорах | SMTP / webhook / `agent_chat` push + журнал |
| 6 | Сервер → юрист | политика, снапшоты, гейты, вопросы, шаблоны | CLI-экспорт, ручная передача |
| 7 | Сервер → репозиторий | sha256 и git-якорь месячного снапшота | git CLI из процесса `legal.py` |

Границы доверия: коннектор читает только метаданные платформы; код,
промпты и содержимое файлов не покидают репозиторий клиента. Сервер не
вызывает внешние модели.

## 3. C4 L2 — контейнеры

```text
[VS Code / CLI / MCP-клиент]
        │ stdio или CLI
        ▼
[partner-agent-kit] ──HTTPS /v1/sessions, /v1/heartbeats──▶ [partner-server]
                                                                   │ SQL
[partner-cli] ─────────HTTPS /v1/...──────────────────────────────▶│
                                                                   ▼
[Git-платформа] ──вебхуки────────────────────────────────▶ [PostgreSQL 16]
[partner-connector] ──API платформы──▶ [Git-платформа]             ▲
[partner-connector] ──/v1/connectors/{forge}/import───────────────┘
[partner-server] ──SMTP / webhook──▶ [каналы уведомлений]
[repo-pack] ──policy.yaml, AGENTS.md, workflow──▶ [репозиторий клиента]
```

| Контейнер | Технология | Ответственность | Данные и связи |
|---|---|---|---|
| `partner-agent-kit` | Python CLI/daemon, MCP stdio, VS Code-обертка | сессии, heartbeat 30 с, классификация, офлайн-буфер, Ed25519 устройства | `~/.config/partner/agent.yaml`, `agent-buffer.jsonl`; HTTPS к серверу |
| `partner-server` | Python, FastAPI, планировщик в процессе | API, прием событий, расчет и закрытие дня, дайджесты, споры, юрмодуль, вебхуки | PostgreSQL (prod), SQLite (demo), `legal.yaml`; SMTP/webhook |
| PostgreSQL 16 | PostgreSQL | система записи: `tenants`, `projects`, `participants`, `sessions`, `heartbeats`, `intervals`, `day_records`, `adjustments`, `flags`, `disputes`, `snapshots`, `connector_events`, `repo_facts`, `audit_log` | только внутренняя сеть compose |
| `partner-cli` | Python, Typer | мастер `init`, локальные `day`/`explain`/`snapshot`, серверные `digest`, `dispute*`, `policy set`, `snapshot-close`, `legal-*`, `export-legal` | SQLite прототипа для demo; HTTPS к серверу |
| `partner-connector` | Python CLI | backfill веток, PR и issues из API платформы и импорт в сервер | без своей БД; API платформы + HTTPS к серверу |
| `repo-pack` | Markdown/YAML/workflow | устанавливаемые в репозиторий клиента правила, политика и CI-проверка | файлы в git клиента |
| Каналы уведомлений | SMTP, HTTP webhook, `agent_chat` (push в адаптер + журнал) | доставка дайджестов и уведомлений | внешние адресаты; `PARTNER_AGENT_CHAT_URL/TOKEN` (B-03) |

## 4. C4 L3 — компоненты сервера

```text
HTTP API: routes.py, connector_routes.py
   ├─ auth / tenant scope ──────────────────────────────┐
   ├─ sessions + heartbeat ─▶ service.ingest_heartbeat ─┼─▶ heartbeats, intervals
   ├─ day close ───────────▶ dayclose / service.close_day
   │                              └─▶ service.compute_day
   │                                    ├─ service.day_intervals
   │                                    ├─ antifraud.apply
   │                                    └─ partner_cli.calc.calc_day (golden)
   ├─ digests ─────────────▶ digest.py ──▶ day_records, adjustments, flags, repo_facts
   ├─ disputes ────────────▶ disputes.py ─▶ adjustments
   ├─ connectors ──────────▶ connectors.py ─▶ connector_events, repo_facts
   ├─ legal ───────────────▶ legal.py ──────▶ snapshots, gates, export
   ├─ contracts ───────────▶ contracts.py ──▶ contracts, contract_events, legal_documents
   └─ accounting ──────────▶ accounting.py ─▶ payouts, day_records + adjustments, export
```

| Компонент | Модуль | Ответственность и инварианты |
|---|---|---|
| API и доступ | `routes.py`, `connector_routes.py` | Bearer-токен; `PARTNER_TENANT_TOKENS` привязывает токен к tenant; `X-Partner-Tenant` сужает область admin/demo; проект — из `project_id` или первый проект tenant. Ошибки — JSON `{code, detail}` |
| Прием heartbeat | `service.ingest_heartbeat` | `event_id` — ключ идемпотентности; повтор → `duplicate` без записи; `(session_id, seq)` уникален; класс из белого списка; `end_utc > start_utc`; интервал append-only |
| Сборка дня | `service.day_intervals`, `local_pieces` | окно дня по поясу проекта; разрез по локальной полуночи (S-05); сессия без `task_ref` → `idle` + `no_task_link`; сессия без агента оплачивается по единой ставке; heartbeat присоединяется по `interval_id` |
| Антифрод | `antifraud.py` | флаги `night_autonomous_spike`, `synthetic_input`, `idle_no_signal`, `clock_skew`, `late_rejected`; флаги не блокируют выплату; `late_rejected` исключает событие из расчета, `idle` не оплачивается |
| Policy engine и golden-калькулятор | `service.load_policy`, `partner_cli.calc`, `partner_cli.equity` | версии политики, ставки и оценки; union пересечений (S-04); разрез по полуночи; дневной кап 16 ч; единая ставка; доля проекта, Vmax, порог и лимит 100%; числа совпадают с S-01…S-12 и P-01…P-08 |
| Закрытие дня | `dayclose.py`, `service.close_day` | планировщик в 00:00 пояса проекта + догоняющий прогон при старте; запись `day_record` неизменяема; повтор с тем же расчетом → `duplicate`; изменившийся расчет → `adjustment` (ADR-0021); лицензия `invalid/expired` → 402, чтение данных остается доступным |
| Дайджесты и уведомления | `digest.py`, `notify.py` | только закрытые дни; числа из `day_records` + `adjustments`; текст детерминирован; месячная сводка проекта — доля разработчиков, доля основателя, pending и cap_unmet; каналы с повтором (`PARTNER_NOTIFY_ATTEMPTS`) и статусами `pending/sent/failed` |
| Споры | `disputes.py` | спор только по закрытому дню; один открытый спор на день; окно `PARTNER_DISPUTE_DAYS` (3 суток); `approved` → `adjustment`, `rejected`/`expired` — без изменения суммы; всё в аудите |
| Коннекторы | `connectors.py`, `connector_routes.py`, `partner_connectors` | HMAC вебхука, дедупликация доставки, факты только из метаданных; заполнение пустых `task_ref`/`branch` сессий; `no_output` по фактам и `tool_calls`; backfill через API |
| Юридический модуль | `legal.py` | по умолчанию выключен; гейты G-01…G-08; снапшот месяца иммутабелен: sha256 + git-якорь; пакет юристу без персональных данных. Документ `legal-module.md` ожидает ревью юриста (D7) |
| Аудит, метрики, лицензия | `audit.py`, `ops.py`, `licensing.py` | append-only журнал действий и инцидентов; `/v1/metrics`; состояния лицензии `demo/active/grace/invalid/expired` |
| Витрина директора | `dashboard.html` | `/dashboard` — самодостаточная HTML-страница без данных; сводка/флаги/споры/снапшоты/экспорт через `/v1` с Bearer-токеном; токен только в `sessionStorage` |
| Кабинеты ролей | `auth.py`, `web.py`, `auth_routes.py`, `app_routes.py`, `templates/` | `/app` — Jinja2 + HTMX + Alpine; cookie-сессия httpOnly (в БД sha256), CSRF, роли company_admin/director/developer/lawyer/accountant и флаг superadmin; `/auth/*` — вход, выход, приглашения, сброс; Bearer `/v1` не меняется |
| Проекты и люди | `projects.py`, `people.py`, `cabinet_api.py`, `app_routes.py`, `templates/` | `/v1/projects*` и `/v1/people*` — cookie-сессия + CSRF; создание проекта одной транзакцией (политика v1, ставка, оценка, директор); команда `project_members`; приглашения; страницы `/app/projects*`, `/app/people` |
| Сводки и мои данные (Фаза 3) | `insights.py`, `cabinet_api.py`, `app_routes.py`, `templates/` | read-модели только агрегируют закрытые `day_records` и append-only `adjustments`, формулы/ставки/долю не пересчитывают; месячные метрики проекта, вкладки «Время и флаги» и «Деньги», страница дня с explain и спорами, «Мой вклад»/«Мои дни», `/v1/me/*` для роли `developer` |
| Договоры (Фаза 4) | `contracts.py`, `cabinet_api.py`, `app_routes.py`, `templates/` | `/v1/contracts*` и `/v1/me/documents*` — cookie-сессия, мутации с CSRF; статусы `draft→sent→viewed→signed/declined/expired`, повторная отправка `sent→sent` и подпись напрямую из `sent`; PDF черновика и подписанный файл только из `PARTNER_LEGAL_DOCS_DIR`; история `contract_events` append-only и аудит; вкладка «Договоры» у manager/lawyer, карточка договора, `/app/documents` разработчика |
| Индивидуальные ставки (Фаза 4) | `projects.py`, `app_routes.py`, `templates/` | редактор в «Команде»: текущая ставка участника, создание новой с даты, запрет заднего числа и дубликата, права manager и аудит; Bearer `/v1/participant-rates` не меняется |
| Бухгалтерия (Фаза 5) | `accounting.py`, `cabinet_api.py`, `app_routes.py`, `templates/` | `/v1/accounting/*` и `/v1/payouts*` — cookie-сессия; чтение/экспорт GET, мутации POST с CSRF. Начисления — агрегат закрытых `day_records` и append-only `adjustments`; денежная доля корректировки по ADR-0029. Выплаты `planned→approved→paid`/`cancelled` с guard переплаты под блокировкой проекта (PostgreSQL; SQLite игнорирует); статусы и audit. CSV/XLSX с формульной защитой. `/app/accounting` бухгалтера/директора, read-only `/app/payments` разработчика |
| Платформа (Фаза 6) | `platform_admin.py`, `admin_api.py`, `admin_routes.py`, `templates/`, `licensing.py` | `/v1/admin/*` и `/app/companies*`, `/app/plans`, `/app/payments`, `/app/licenses`, `/app/usage`, `/app/audit` — только `users.is_superadmin` (без tenant), CSRF и аудит. Тарифы, подписки, счета, платформенные `payments` (tenant → вендор, не `payouts`), append-only реестр `licenses` с fingerprint; полный ключ/секрет — только в ответе на выпуск/продление. Runtime-гейт `close_day` не меняется (ADR-0030) |

## 5. Ключевые потоки

### 5.1 Прием heartbeat

1. `partner-agent start` вызывает `POST /v1/sessions`; повтор `session_id`
   идемпотентен.
2. Каждые 30 секунд агент отправляет `POST /v1/heartbeats` с `event_id`,
   монотонным `seq`, классом, интервалом `[start_utc, end_utc)` и сигналами.
3. Сервер проверяет токен, tenant, при необходимости Ed25519 устройства, и
   отклоняет replay (`event_id`) и повтор `seq`.
4. Heartbeat и интервал пишутся в БД; на этом шаге деньги не считаются.
5. При офлайне события лежат в буфере и отправляются в порядке `seq`;
   события старше `grace_hours` получают `late_rejected`.

### 5.2 Закрытие дня

1. Планировщик в 00:00 пояса проекта (или `POST /v1/days/{date}/close`)
   выбирает незакрытые дни с интервалами; при старте выполняется
   догоняющий прогон `close_catch_up`.
2. `compute_day` загружает активную политику и ставку на дату, собирает
   фрагменты дня, применяет антифрод и golden-калькулятор.
3. Если записи нет — создается `day_record` (`closed=1`, `closed_at`) и
   флаги дня.
4. Если запись есть и расчет совпал — ответ `duplicate`; если расчет
   изменился — создается компенсирующий `adjustment` на дельту, сама
   запись не меняется (ADR-0021).
5. После закрытия доступны дайджест и уведомления; повторный запуск
   идемпотентен.

### 5.3 Поздние события и корректировки

1. Событие в пределах `grace_hours` (по умолчанию 24 ч) принимается и
   учитывается при следующем закрытии/пересчете дня.
2. Событие за грейсом отклоняется (`late_rejected`) и не оплачивается.
3. Закрытая сумма не перезаписывается: эффективная сумма дня =
   `day_record.amount_cents + Σ adjustments.delta_cents`.
4. Ручная корректировка проходит только через спор дня и решение
   директора; каждая корректировка append-only и попадает в аудит.

### 5.4 Спор дня

1. Разработчик открывает спор по закрытому дню с причиной и, опционально,
   списком `interval_id`.
2. Сервер проверяет принадлежность интервалов участнику и проекту;
   второй открытый спор по тому же дню запрещен.
3. Дедлайн — `opened_at + PARTNER_DISPUTE_DAYS` (3 суток); после дедлайна
   спор истекает и решение невозможно.
4. Директор принимает `approved` с дельтой или `rejected`; при `approved`
   создается `adjustment`, закрытый `day_record` не меняется.
5. Дайджест и `GET /v1/days/{date}` показывают эффективную сумму; событие
   фиксируется в аудите и очереди уведомлений.

### 5.5 Коннекторы

1. Платформа вызывает `POST /v1/connectors/{forge}/webhook`; сервер
   проверяет HMAC по сырому телу, находит проект по `owner/name`.
2. `delivery_id` дедуплицирует повторные доставки; неподдерживаемые
   события журналируются без фактов.
3. Из события извлекаются только метаданные: ветки, коммиты, PR, issues,
   метки, счетчики.
4. Коннектор заполняет пустые `task_ref`/`branch` сессий по соглашению
   `dev/<логин>/<тема>`; факты используются флагом `no_output`.
5. Backfill `partner-connector sync-repo` собирает ветки/PR/issues через
   API платформы и отправляет идемпотентный пакет импорта.

### 5.6 Дайджест и доставка

1. Дневной дайджест строится только по закрытому дню; часы по классам
   пересобираются из интервалов БД через golden-калькулятор.
2. Месячный дайджест суммирует закрытые дни проекта, корректировки,
   доля основателя, pending/cap_unmet и пункты внимания (открытые споры, незакрытые дни).
3. Текст рендерится детерминированно и попадает в уведомление и CLI.
4. Недоставленные уведомления повторяются при закрытии дня и старте
   сервера; статусы видны в `GET /v1/notifications`.

### 5.7 Дашборд директора

1. `/dashboard` отдает статическую страницу без встроенных данных; токен
   вводится в браузере и хранится только в `sessionStorage`.
2. Сводка — `GET /v1/status/summary`: исходные суммы и эффективные с
   учетом append-only `adjustments`.
3. Флаги — `GET /v1/flags`: антифрод/кап-флаги месяца, tenant/project-scoped.
4. Споры и снапшоты — существующие `/v1/disputes` и `/v1/snapshots`;
   решение спора и закрепление месяца идут через те же API.
5. Экспорт CSV/JSON формируется в браузере из уже загруженных ответов;
   сервер не хранит файлы экспорта.

### 5.8 Вход в кабинет и роли

1. `GET /app/login` выставляет CSRF-cookie и показывает форму; `POST /auth/login`
   проверяет лимит попыток, пароль (scrypt) и создает `user_sessions`.
2. Cookie `partner_session` — httpOnly/SameSite=Lax; в БД только sha256 токена.
   Активная компания хранится в сессии и проверяется по членству при каждом
   запросе; чужая компания → 403 + аудит.
3. `/app` и разделы строятся серверно по роли; `superadmin` — платформенный
   флаг без членства. Приглашения — одноразовые токены (в БД sha256);
   токены сброса пароля хешируются scrypt.
4. Старый `/dashboard` с Bearer-токеном остается параллельным входом.

### 5.9 Создание проекта, команда и приглашение (Фаза 2)

1. Директор (`company_admin`/`director`) открывает `/app/projects/new` и
   создает проект: название, часовой пояс, ставка, оценка, дата старта
   (опционально описание, валюта, репозиторий). `POST /v1/projects` (или
   форма `/app/projects/new`) пишет проект, политику v1, ставку, оценку и
   участие директора одной транзакцией; дубликат имени без учета регистра →
   409 `project_name_conflict`, частичных записей нет.
2. После создания карточка проекта показывает политику v1, ставку и оценку.
   Директор добавляет в команду существующих людей (`participants`) через
   `POST /v1/projects/{id}/members`; роль в проекте — `director`,
   `developer`, `lawyer`, `accountant`. Последнего директора нельзя
   понизить/удалить (`last_director`), удаление — soft-remove.
3. Человека без аккаунта заводят карточкой (`POST /v1/people`) или
   приглашают по почте (`POST /v1/people/invite`). Приглашение — одноразовый
   токен (в БД sha256), ссылка показывается один раз; почта ставится в
   очередь `notify` и уходит в фоне. Ошибка email не отменяет приглашение.
4. Принятие приглашения (`/auth/invitations/accept`) создает/находит
   `users`, членство `tenant_memberships` и `participants`
   (`ensure_participant_for_user`). После этого человек виден в «Людях» и
   может быть добавлен в проект.
5. `developer` видит только проекты, где он в команде, состав команды и
   свои суммы/долю за месяц, но не ставки, оценки, чужие начисления,
   почты и настройки; чужие проекты/люди недоступны (404 + аудит).
   Архив (`POST /v1/projects/{id}/archive`) скрывает проект из списка по
   умолчанию; прямой просмотр и аудит работают, мутации запрещены.

### 5.10 Договоры (Фаза 4)

1. Manager/lawyer создает договор из карточки проекта; участник должен
   входить в команду. По утвержденному шаблону рендерится PDF-черновик и
   пишется `legal_documents` (связь `contract_id`); договор — `draft`.
2. `POST /v1/contracts/{contract_id}/send` отправляет письмо, ставит статус `sent`,
   `expires_at = now + PARTNER_CONTRACT_TTL_DAYS` (14) и
   `reminder_at = now + PARTNER_CONTRACT_REMIND_DAYS` (3); повторная
   отправка `sent → sent` пишет событие `resent`.
3. Разработчик открывает `/app/documents`; скачивание черновика в статусе
   `sent` переводит договор в `viewed` (побочный эффект просмотра) с
   событием и записью в аудит.
4. Напоминание допустимо только для `sent/viewed` и повторяет письмо со
   ссылкой на `/app/documents`.
5. Разработчик загружает подписанный PDF: расширение `.pdf`, magic
   `%PDF-`, размер ≤ `PARTNER_CONTRACT_SIGNED_MAX_MB` (10 МБ); сервер сам
   называет файл `signed/<contract_id>-signed.pdf` в каталоге документов и
   хранит `signed_sha256`. Статус → `signed`; повторная загрузка → 409.
6. Отказ (`declined`) требует причину 5…2000 символов. Просроченные
   `sent/viewed` лениво переводятся в `expired` системным событием при
   чтении реестра/карточки, отправке, напоминании и скачивании PDF; при
   скачивании истечение применяется до отметки просмотра. Терминальные
   статусы неизменяемы.
7. Все переходы проверяются сервером, пишутся в `contract_events`
   (append-only) и в аудит; PDF отдается с `nosniff` и `no-store` и
   никогда не из `static`.

### 5.11 Индивидуальные ставки (Фаза 4)

1. На вкладке «Команда» manager видит текущую ставку участника и создает
   новую с даты (`effective_from`); ставка действует только на новые дни.
2. Заднее число и дубликат отклоняются; изменение проходит серверную
   проверку роли, пишется в аудит, прежние начисления не меняются.
3. Bearer-эндпоинт `/v1/participant-rates` остается без изменений.

### 5.12 Бухгалтерия и выплаты (Фаза 5)

1. `/app/accounting` доступен `company_admin`/`director`/`accountant`;
   сводка и начисления месяца (`/v1/accounting/summary|accruals`) строятся
   только по закрытым `day_records` tenant и append-only `adjustments`.
   Формулы, ставки и доля не пересчитываются.
2. Денежная часть корректировки делится по ADR-0029:
   `cash_delta = ROUND_HALF_UP(delta_cents * day.cash_cents / day.amount_cents)`
   (0 при `amount_cents == 0`); `equity` получает остаток, общая сумма дня
   не меняется.
3. Новая выплата `planned` создается в пределах
   `due = max(cash_accrued − (planned + approved + paid), 0)`; проверка
   идет под блокировкой проекта (`FOR UPDATE` действует на PostgreSQL;
   SQLite игнорирует блокировку), превышение → 422 `payout_exceeds_due`,
   запись не создается. Отмена освобождает сумму.
4. Переходы `planned→approved|cancelled`, `approved→paid|cancelled`;
   `paid`/`cancelled` терминальны. `approve`/`paid` — только
   `company_admin`/`director`; `accountant` создает и отменяет `planned`.
   В аудит пишутся успешные `create/approve/paid/cancel`, экспорт,
   роль/tenant-отказы и попытка бухгалтера отменить не-`planned`;
   доменные отказы валидации (переплата, недопустимый переход, неверная
   причина отмены) возвращаются до `audit.record` и отдельной записи не
   создают. Закрытые дни не меняются.
5. Экспорт `GET /v1/accounting/export?format=csv|xlsx` отдает строки
   начислений без итоговой строки (итоги — в API-сводке); CSV — UTF-8 BOM
   и `;`, XLSX — `openpyxl`; текст с ведущими `= + - @` экранируется
   апострофом, ответ `no-store`/`nosniff`, экспорт фиксируется в аудите.
   14 колонок: «Месяц», «Проект», «Участник», «Дней», «Часов»,
   «Начислено» (полное эффективное, cash + equity), «Денежная часть»
   (cash accrued), «Доля, %», «Снапшот, %», «Δ доли, п.п.»,
   «Запланировано», «Утверждено», «Выплачено», «К выплате»
   (`cash accrued − paid`, а не `due`). Сверка со снапшотом показывает
   `snapshot_share_pct` и `snapshot_share_delta_pct` без перезаписи
   снапшота.
6. Разработчик видит только свои начисления и выплаты через
   `/app/payments` и `/v1/me/payments`; ставки, чужие суммы, утверждение
   и экспорт ему недоступны.

### 5.13 Платформа: компании, тарифы, платежи и лицензии (Фаза 6)

1. Владелец платформы входит как `users.is_superadmin`; членство в
   компании и активный tenant ему не нужны. `/v1/admin/*` и
   `/app/companies*`, `/app/plans`, `/app/payments`, `/app/licenses`,
   `/app/usage`, `/app/audit` проверяют флаг, а не `company_roles`.
   Tenant-роли получают 403 и запись `access.denied` в аудите.
2. Компания (`tenants`) получает `status` и текущий `plan_id`. Тариф
   задаётся в `/app/plans`: цена в копейках, период `month|once`, лимиты
   проектов/людей, `features_json`; архивация не удаляет историю.
3. Подписка хранит снапшот цены и период. Смена тарифа отменяет прежнюю
   активную подписку и создаёт новую; `tenants.plan_id` синхронизируется.
   Неактивный tenant новую подписку не получает.
4. Счёт (`invoices`) выставляется вручную; оплата создаёт платформенный
   `payments` (tenant → вендор) и переводит счёт в `paid`. Это не Phase 5
   `payouts`: закрытые дни, начисления и выплаты участникам не меняются.
   Повторная оплата/void оплаченного — 409; на счёт не более одного
   платежа.
5. Лицензия выпускается из карточки компании: ключ
   `PARTNER.<tenant>.<edition>.<дата>.<HMAC>` подписывается
   `PARTNER_LICENSE_SECRET`. Полный ключ и секрет показываются один раз,
   в БД остаются только sha256 fingerprints. Продление создаёт новую
   запись; состояние `active|grace|expired|revoked` вычисляется из дат.
6. Runtime-гейт закрытия дня продолжает читать env-ключ установки;
   реестр лицензий — учёт выдачи (ADR-0030). Отзыв в реестре требует
   замены/снятия ключа на клиенте, а не скрытого изменения `close_day`.

## 6. API v1.3

Краткая выжимка для клиента — [`api-reference.md`](api-reference.md)
(генерируется из `app.openapi()`); полная спецификация — `/docs`
(OpenAPI FastAPI). Группы:

| Группа | Эндпоинты |
|---|---|
| Система | `GET /healthz`, `GET /v1/healthz`, `GET /v1/metrics`, `GET /v1/license` |
| Сессии и события | `POST /v1/sessions`, `POST /v1/heartbeats` |
| Устройства | `POST /v1/devices`, `POST /v1/devices/{device_id}/revoke`, `GET /v1/devices` |
| Дни | `GET /v1/days/{date}`, `POST /v1/days/{date}/close`, `GET /v1/days/{date}/explain` (параметр `participant_id` во всех) |
| Статусы | `GET /v1/status/summary?month=YYYY-MM`, `GET /v1/status/{participant_id}`, `GET /v1/flags?month=YYYY-MM` (флаги для дашборда) |
| Дайджесты | `GET /v1/digest/day/{date}`, `GET /v1/digest/month/{month}` (параметр `participant_id`) |
| Споры | `POST /v1/days/{date}/disputes`, `POST /v1/disputes/{dispute_id}/resolve`, `GET /v1/disputes` (status, month) |
| Уведомления | `GET /v1/notifications` |
| Политика | `POST /v1/policies`, `POST /v1/rate-versions` |
| Аудит | `GET /v1/audit` |
| Юрмодуль | `GET /v1/legal`, `POST /v1/legal/gates/{gate_id}`, `POST /v1/legal/enable`, `POST /v1/legal/export` |
| Снапшоты | `POST /v1/snapshots/{month}`, `GET /v1/snapshots`, `GET /v1/snapshots/{snapshot_id}` |
| Коннекторы | `POST /v1/connectors/{forge}/webhook`, `POST /v1/connectors/{forge}/import`, `GET /v1/connectors/facts`, `GET /v1/connectors/events` |
| Проекты | `GET/POST /v1/projects`, `GET/PATCH /v1/projects/{id}`, `POST /v1/projects/{id}/archive`, `GET/POST /v1/projects/{id}/members`, `PATCH/DELETE /v1/projects/{id}/members/{ref}` |
| Люди | `GET/POST /v1/people`, `POST /v1/people/invite` |
| Договоры | `GET/POST /v1/contracts`, `POST /v1/contracts/{contract_id}/send`, `POST /v1/contracts/{contract_id}/remind`, `POST /v1/contracts/{contract_id}/signed`, `GET /v1/contracts/{contract_id}/file` |
| Бухгалтерия | `GET /v1/accounting/summary`, `GET /v1/accounting/accruals`, `GET /v1/accounting/export?format=csv|xlsx` |
| Выплаты | `GET/POST /v1/payouts`, `POST /v1/payouts/{payout_id}/approve`, `POST /v1/payouts/{payout_id}/paid`, `POST /v1/payouts/{payout_id}/cancel` |
| Мои данные | `GET /v1/me/projects`, `GET /v1/me/contributions`, `GET /v1/me/days`, `GET /v1/me/payments`, `GET /v1/me/documents`, `POST /v1/me/documents/{contract_id}/signed`, `POST /v1/me/documents/{contract_id}/decline`, `GET /v1/me/documents/{contract_id}/file` |
| Платформа | `GET /v1/admin/overview`, `GET/POST/PATCH /v1/admin/tenants*`, `GET/POST/PATCH /v1/admin/plans*`, `GET/POST /v1/admin/subscriptions*`, `GET/POST /v1/admin/invoices*`, `GET /v1/admin/payments`, `GET/POST /v1/admin/licenses*`, `GET /v1/admin/usage`, `GET /v1/admin/audit` |

Все данные-эндпоинты требуют Bearer, кроме перечисленных открытых и
ролевых cookie-эндпоинтов `/v1/projects*`, `/v1/people*`,
`/v1/contracts*`, `/v1/accounting/*`, `/v1/payouts*`, `/v1/me/*`
(см. ниже); вебхук коннектора аутентифицируется HMAC-подписью платформы,
а не Bearer. `/auth/*` и страницы `/app/*` используют cookie-сессию
кабинета и CSRF; ролевые JSON-эндпоинты `/v1/projects*`, `/v1/people*`,
`/v1/contracts*`, `/v1/accounting/*`, `/v1/payouts*` и
`/v1/me/documents*` также используют cookie-сессию; мутации
`/v1/projects*`, `/v1/people*`, `/v1/contracts*`, `/v1/payouts*` и
`/v1/me/documents*` требуют `X-CSRF-Token`; остальной `/v1` продолжает
требовать Bearer и не принимает cookie. Экспорт начислений — GET: он не
мутирует, проверяет роль/tenant и пишется в аудит.
Статическая страница `/dashboard` не содержит данных: она запрашивает их
у `/v1` с токеном из `sessionStorage`.
`project_id` в query сужает запрос до проекта tenant; без него берется
первый проект tenant. Для `/v1/accounting/*` и `/v1/payouts*` без
`project_id` выборка охватывает все проекты tenant, а месяц по умолчанию
— текущий по UTC; при заданном `project_id` месяц берется по поясу
проекта. Ошибки возвращаются как `{ "detail": { "code": "...",
"detail": "..." } }`; коды домена (`day_not_closed`, `cross_tenant_denied`,
`version_backdated` и т. п.) совпадают с текстом документа.

## 7. Развертывание

`deploy/docker-compose.yml` поднимает:

| Сервис | Роль |
|---|---|
| `db` | PostgreSQL 16, внутренняя сеть, healthcheck |
| `migrate` | разово `alembic upgrade head` перед стартом сервера |
| `server` | FastAPI + планировщик (`PARTNER_SCHEDULER=1`), наружу только `server:8080` |
| `dayclose` | ручной догоняющий прогон, профиль `tools` |
| `backup` | ежедневный дамп БД по `PARTNER_BACKUP_AT` |

Планировщик живет в процессе сервера: поставка рассчитана на один
экземпляр `server`. Горизонтальное масштабирование потребует вынести
закрытие дня и рассылку в отдельный воркер с блокировкой.

## 8. Эволюция и риски

| Риск | Мера |
|---|---|
| Накрутка времени | классы, капы, `no_output`, антифрод-флаги, споры |
| Потеря БД | бэкапы compose + git-якоря итогов (ADR-0020) |
| Смешение tenant/проектов | `PARTNER_TENANT_TOKENS`, фильтры и тесты изоляции |
| Повторное закрытие дня | ADR-0021: неизменяемая запись + append-only компенсации |
| Смена git-платформы | коннекторный контракт и `repo_facts`, метки как машиночитаемый контракт |
| Спор о расчете | `explain`, sha256 дня, снапшоты и аудит |
| Единственный экземпляр планировщика | вынос в отдельный воркер до горизонтального масштабирования |
| Юридические формулировки | `legal-module.md` проходит ревью юриста (D7), код работает при `legal.enabled: false` |

## История изменений

| Версия | Дата | Изменение |
|---|---|---|
| 1.0 | 2026-11-13 | Новая архитектура: сервер + БД + agent-kit + repo-pack |
| 1.1 | 2026-11-14 | Коннекторы GitHub/Forgejo/Gitea реализованы (вебхуки, факты) |
| 2.0 | 2026-11-14 | Полный C4 L1–L3 по коду v1.2: контейнеры, компоненты, потоки, фактический API, deployment |
| 3.0 | 2026-11-14 | v1.3: дашборд `/dashboard`, `/v1/flags`, RBAC-роли, agent_chat push, legal lock |
| 3.1 | 2026-12-01 | Фаза 1 кабинетов: `/app`, `/auth`, cookie-сессии, CSRF, приглашения, роли company_admin/developer/accountant, superadmin |
| 3.2 | 2026-12-01 | Фаза 2: проекты и люди (`/v1/projects*`, `/v1/people*`, `/app/projects*`, `/app/people`), команда проекта, приглашение → принятие → participant |
| 3.3 | 2026-12-03 | Фаза 3: месячные метрики, вкладки «Время и флаги»/«Деньги», день и explain, споры из UI, «Мой вклад»/«Мои дни», `/v1/me/*` |
| 3.4 | 2026-12-05 | Фаза 4: договоры (`/v1/contracts*`, `/v1/me/documents*`), статусы и подписанный PDF, вкладка «Договоры», `/app/documents`, редактор индивидуальных ставок |
| 3.5 | 2026-12-06 | Фаза 5: начисления (`/v1/accounting/*`), выплаты (`/v1/payouts*`), `/v1/me/payments`, CSV/XLSX, сверка со снапшотом, `/app/accounting` и `/app/payments`, ADR-0029 |
| 3.6 | 2026-12-07 | Фаза 6: `/v1/admin/*`, компании, тарифы, подписки, счета и платформенные платежи, реестр лицензий с fingerprint, `/app/companies*|plans|payments|licenses|usage|audit`, ADR-0030 |

