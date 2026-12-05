# Ролевые кабинеты — Фаза 0–1: детальный план

> **Для агентов:** требуется `superpowers:executing-plans` (выбран inline-режим). Шаги идут в порядке RED→GREEN; каждый шаг проверяется командой из блока.
> Коммиты в этом плане не выполняются: пользователь не просил коммитить. Изменения остаются в рабочем дереве.

**Цель:** заложить рабочий контур входа (пользователи, cookie-сессии, приглашения, сброс пароля) и пустой ролевой кабинет `/app`, не трогая формулы расчета.

**Архитектура:** FastAPI + SQLAlchemy/Alembic + серверные страницы Jinja2. Cookie-сессии хранятся в БД (в БД — хеш токена), CSRF — double-submit + токен сессии, вход — почта/пароль, приглашения — одноразовый токен. Существующие Bearer-маршруты `/v1` и `/dashboard` не меняются.

**Стек:** Python 3.11, FastAPI, SQLAlchemy 2, Alembic, Jinja2, HTMX, Alpine.js, scrypt (stdlib), SQLite/PostgreSQL.

**Спека:** `docs/superpowers/plans/2026-12-01-role-dashboards.md` (мастер-план, §2, §5, §6.1, Фаза 0–1).

## Global Constraints

- Формулы времени, ставок, оценки и доли не меняются. Ни одной правки в `service.py`, `partner_cli/calc.py`, политиках.
- Все новые таблицы — одна миграция `0012_auth_users`.
- Пароли: `hashlib.scrypt` (salt 16 байт, n=2¹⁴, r=8, p=1), сравнение `hmac.compare_digest`.
- Cookie сессии: `partner_session`, `HttpOnly`, `SameSite=Lax`, `Secure` из `PARTNER_COOKIE_SECURE` (prod=1).
- CSRF: cookie `partner_csrf` + поле/заголовок `X-CSRF-Token`; для авторизованных мутаций токен сверяется ещё и с `user_sessions.csrf_token`.
- Rate limit входа: по ключам `ip` и `ip|email`, настраиваемый; после лимита — 429.
- Роли членства: `company_admin`, `director`, `developer`, `lawyer`, `accountant`. `superadmin` — флаг `users.is_superadmin`, а не членство.
- Email нормализуется (strip + lower) до записи и поиска.
- Никаких новых внешних сервисов: сброс пароля идёт через существующую очередь `notify` (журнал/SMTP).
- Старый `/dashboard` и `/v1` остаются без изменений и без cookie-аутентификации.
- UI только после API/миграции: экраны Фазы 0 фиксируются как контракты, но в этой фазе не реализуются.

## Review Focus

- Повторное использование/просрочка приглашения и reset-токена — должны давать отказ, не создавать пользователя и не менять пароль.
- Cookie без сессии, истёкшая сессия, отозванная сессия — `/app` ведёт на вход, `/auth/me` даёт 401, а не 500.
- Переключение компании без членства — 403 + запись аудита; сессия не должна менять tenant.
- CSRF: отсутствующий/чужой токен на login, logout, switch, accept, reset — 403; успешный вход ротирует токен.
- Email в другом регистре и пробелы — тот же пользователь; иначе дубликаты и «пользователь не найден».
- Rate limit не должен блокировать успешный вход после очистки окна и не должен падать при параллельных запросах.
- Reset/forgot не раскрывает существование почты: одинаковый ответ и отсутствие уведомления для неизвестного адреса.
- Пароль/токены не попадают в логи, аудит и HTML; в аудите только факт и email/идентификаторы.

---

## Фаза 0. Контракты 6 экранов (согласование, UI не реализуется сейчас)

Общие правила: ширина контента 1280 px, сетка 8 px, фон `#F4F6F4`, поверхность `#FFFFFF`, граница `#DCE3DC`, текст `#1D2A22`, вторичный `#627066`, акцент `#1F6F4A`, радиус 12–14 px. Один primary-action на экран. Все действия — с клавиатуры, ошибки — текстом, пустые состояния ведут к следующему шагу.

### 0.1 Директор → Проекты (`/app/projects`)

- **Блоки:** PageHeader («Проекты», период, primary «Добавить проект»); фильтры (активные/архив, мой проект, есть споры, договоры к подписанию); таблица/карточки: название, статус, команда (аватары-инициалы), часы за месяц, начислено ₽, доля %, последняя активность.
- **Состояния:** пусто — «Создайте первый проект» + кнопка; загрузка — 3 скелетон-строки; ошибка — alert с причиной и «Повторить».
- **Действия:** открыть проект (drawer или страница), добавить проект (Wizard), архивировать (ConfirmDialog).
- **Права:** `company_admin`, `director`. `developer` видит только «Мои проекты».
- **Данные:** `/v1/projects` (Фаза 2), сейчас — пустое состояние.
- **Приемка:** директор создаёт проект из UI; после создания видны ставка, оценка, политика; чужие проекты недоступны.

### 0.2 Проект (`/app/projects/{id}`)

- **Блоки:** шапка (название, статус, руководитель, primary по контексту); метрики (часы, начислено, доля, pending/cap_unmet); вкладки: Обзор · Команда · Время и флаги · Деньги · Договоры · Бухгалтерия · Настройки.
- **Обзор:** динамика за период, последние события (Timeline), предупреждения.
- **Команда:** люди, роли, индивидуальные ставки, приглашения.
- **Время и флаги:** дни, часы, аномалии, ручное закрытие/пересчёт.
- **Деньги:** ставка, оценка, доля, pending, cap_unmet, корректировки (append-only).
- **Права:** `company_admin`, `director` — полностью; участник — только свои данные; юрист/бухгалтер — только свои вкладки.
- **Приемка:** S-01 показывает 9 ч → 4 500 ₽ → 0,0450 %; закрытые дни не редактируются.

### 0.3 Юридическая вкладка (`/app/legal` и вкладка проекта)

- **Блоки:** сводка (draft/sent/signed/overdue); таблица договоров: разработчик, проект, тип, статус, отправлен, подписан, напоминание; фильтры; primary «Отправить договор».
- **Карточка договора:** статусная машина `draft → sent → viewed → signed | declined | expired`, история (Timeline), файлы.
- **Действия:** отправить, напомнить, загрузить подписанный PDF (FileDrop, только PDF, лимит), открыть историю.
- **Права:** `company_admin`, `director`, `lawyer`; разработчик — только свои документы.
- **Приемка:** нельзя отметить «подписан» без файла; нельзя отправить без шаблона; все действия в аудите.

### 0.4 Бухгалтерия (`/app/accounting`)

- **Блоки:** сводка «начислено / выплачено / к выплате» за период; таблица по проектам и людям: часы, рубли, %, cash, статус выплаты; экспорт CSV/XLSX; primary «Сформировать выплату».
- **Статусы выплат:** `planned → approved → paid | cancelled`; выплата — учётная запись, не банковский перевод.
- **Права:** `company_admin`, `director`, `accountant`; разработчик — только свои начисления.
- **Приемка:** суммы совпадают с `equity`; выплаты не меняют закрытые дни; экспорт воспроизводим.

### 0.5 Разработчик (`/app` + `/app/projects`, `/app/contributions`, `/app/days`, `/app/documents`, `/app/profile`)

- **Блоки:** «Мои проекты» (карточки, моя доля, вклад ₽); «Мой вклад» (месяцы, график, разбивка); «Мои дни» (день, часы, сумма, флаги, статус); «Документы» (договоры, скачать/загрузить); «Профиль».
- **Права:** только свои проекты, суммы, дни и документы. Чужие данные — 403.
- **Приемка:** разработчик входит, видит свой вклад в ₽/% и открывает день/спор; админских разделов нет.

### 0.6 Суперадминистратор (`/app`, `/app/companies`, `/app/plans`, `/app/payments`, `/app/licenses`, `/app/usage`, `/app/audit`, `/app/settings`)

- **Обзор:** компании, активные, MRR, просрочки, лицензии к истечению, использование.
- **Компании:** таблица (компания, тариф, статус, проекты, люди, следующая оплата, лицензия), primary «Создать компанию».
- **Карточка компании:** обзор, оплата, лицензия (ключ показывается один раз), пользователи.
- **Тарифы/Платежи:** CRUD тарифов, счета, отметка оплаты, экспорт. **Лицензии:** выпуск/продление/отзыв, fingerprint.
- **Права:** только `is_superadmin`. Чужие компании для company-ролей недоступны.
- **Приемка:** владелец видит компании, оплаты и ключи; ключ нельзя получить повторно; платёж в аудите.

> Эти контракты — вход в Фазу 0. Реализация экранов идёт после Фаз 1–2 и не входит в текущую поставку.

---

## Фаза 1. Задачи

### Task 1: Зависимости и схема БД

**Files:**
- Modify: `pyproject.toml` (server extras, package-data)
- Modify: `constraints.txt`
- Modify: `apps/partner_server/models.py`
- Create: `migrations/versions/0012_auth_users.py`
- Test: `tests/test_auth.py`

**Interfaces:**
- Produces: модели `User`, `UserSession`, `TenantMembership`, `Invitation`; константы `MEMBERSHIP_ROLES`, `MEMBERSHIP_ROLE_LABELS`.

- [ ] **Step 1: Добавить зависимости.** `server` extras: `jinja2>=3.1`, `python-multipart>=0.0.9`. Package-data: `templates/*.html`, `static/*`. В `constraints.txt` — точные версии после установки.
- [ ] **Step 2: Написать падающий тест схемы.** Создать `tests/test_auth.py` с тестом: `users` уникален по email (повторный insert → `IntegrityError`), `TenantMembership` уникален по `(user_id, tenant_id)`, `Invitation.token_hash` уникален.
- [ ] **Step 3: Запустить и увидеть FAIL** (`ImportError`/`AttributeError` моделей).
- [ ] **Step 4: Добавить модели** с полями из мастер-плана §5 плюс `users.is_superadmin`, `users.reset_token_hash`, `users.reset_expires_at`, `user_sessions.csrf_token`, `user_sessions.active_tenant_id`. Все даты — ISO UTC в `String(32)`.
- [ ] **Step 5: Написать миграцию `0012_auth_users`** (идемпотентные guard-функции как в 0011), индексы/уникальные ограничения с теми же именами, что в моделях.
- [ ] **Step 6: Проверить:** `pytest tests/test_auth.py -q` PASS; `alembic upgrade head && alembic check` — «No new upgrade operations detected».

### Task 2: Ядро аутентификации

**Files:**
- Create: `apps/partner_server/auth.py`
- Test: `tests/test_auth.py`

**Interfaces:**
- Produces: `normalize_email`, `valid_email`, `hash_password`, `verify_password`, `new_token`, `hash_token`; `create_session`, `resolve_session`, `revoke_session`, `revoke_user_sessions`; `active_memberships`, `membership_for`, `create_invitation`, `find_invitation`, `accept_invitation`; `create_password_reset`, `consume_password_reset`; `login_blocked`, `record_login_failure`, `clear_login_failures`; `bootstrap_superadmin`; `NAV`, `SECTION_TITLES`, `navigation`, `allowed_sections`, `ROLE_LABELS`.

- [ ] **Step 1: Тесты пароля/токена.** Верный пароль — True, неверный — False, хеш не содержит пароль; `hash_token` стабилен; `normalize_email(" A@B.C ") == "a@b.c"`.
- [ ] **Step 2: FAIL.**
- [ ] **Step 3: Реализовать** scrypt-хеш формата `scrypt$16384$8$1$<salt_hex>$<hash_hex>`, `secrets.token_urlsafe(32)`, sha256-хеш токена. Никаких новых зависимостей.
- [ ] **Step 4: Тесты сессий.** Создать пользователя → сессию: raw-токен не хранится в БД; `resolve_session` возвращает сессию; истёкшая/отозванная/заблокированный пользователь → None; `revoke_user_sessions` отзывает все.
- [ ] **Step 5: FAIL → реализовать** `create_session` (TTL из `settings.session_ttl_hours`), `resolve_session`, `revoke_session`, `revoke_user_sessions`.
- [ ] **Step 6: Тесты приглашений.** Одноразовость, просрочка, повторный accept → `AuthError`; новый пользователь получает membership; существующий — membership без смены пароля и без перезаписи роли (другая роль → 409, suspended → 403).
- [ ] **Step 7: FAIL → реализовать** `create_invitation`/`find_invitation`/`accept_invitation` с `AuthError(code, message)`.
- [ ] **Step 8: Тесты reset.** Токен одноразовый, просроченный/неверный → None; успешный reset меняет хеш и отзывает сессии.
- [ ] **Step 9: FAIL → реализовать** `create_password_reset`/`consume_password_reset`.
- [ ] **Step 10: Тест rate limit.** 2 неудачи → `login_blocked` True; `clear_login_failures` снимает блок.
- [ ] **Step 11: FAIL → реализовать** потокобезопасный in-memory лимитер (ключи `ip` и `ip|email`, окно из настроек).
- [ ] **Step 12: Тест bootstrap.** Два вызова создают одного супер-админа; пароль проверяется.
- [ ] **Step 13: FAIL → реализовать** `bootstrap_superadmin` (использует env-настройки, не логирует пароль).

### Task 3: Настройки и страницы входа

**Files:**
- Modify: `apps/partner_server/config.py`
- Create: `apps/partner_server/web.py`
- Create: `apps/partner_server/auth_routes.py`
- Create: `apps/partner_server/templates/base.html`, `login.html`, `invitation_accept.html`, `password_forgot.html`, `password_reset.html`
- Create: `apps/partner_server/static/app.css`
- Test: `tests/test_auth.py`

**Interfaces:**
- Produces: `AuthContext`, `get_auth`, `require_page`, `require_api_auth`, `issue_csrf`, `require_csrf`, `render`, `templates`.
- Routes: `GET /app/login`, `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`, `GET /app/invitations/{token}`, `POST /auth/invitations/accept`, `GET /app/password/forgot`, `POST /auth/password/forgot`, `GET /app/password/reset`, `POST /auth/password/reset`.

- [ ] **Step 1: Настройки.** Добавить `session_ttl_hours=720`, `cookie_secure=False`, `public_base_url=""`, `invitation_ttl_days=7`, `reset_ttl_minutes=60`, `auth_password_min_length=8`, `auth_login_attempts=10`, `auth_login_window_seconds=300`, `bootstrap_email/password/name`, чтение из env.
- [ ] **Step 2: Тест входа.** GET `/app/login` → 200 + cookie `partner_csrf`; POST `/auth/login` с csrf → 303 `/app`; cookie сессии HttpOnly; `/auth/me` → email/роль; аудит `login.success`.
- [ ] **Step 3: FAIL → реализовать** `web.py` (Jinja, контекст, CSRF, редирект на вход), `auth_routes.py` login/logout/me, шаблоны и CSS-токены. Cookie: `HttpOnly`, `SameSite=Lax`, `Path=/`, `Max-Age`.
- [ ] **Step 4: Тесты отказа.** Неверный пароль → 401 и `login.failed`; неизвестная почта → тот же 401; отсутствующий/чужой CSRF → 403; logout без CSRF → 403.
- [ ] **Step 5: FAIL → закрыть** все ветки; сообщение «Неверная почта или пароль» без раскрытия.
- [ ] **Step 6: Тест истечения/отзыва.** Сессия с истёкшим `expires_at` → `/app` 303 на вход, `/auth/me` 401; заблокированный `status=disabled` — аналогично.
- [ ] **Step 7: FAIL → реализовать** проверки в `get_auth`.
- [ ] **Step 8: Тест приглашения.** GET страницы → 200 (tenant/email/роль); POST accept → 303 `/app`, membership active, invitation accepted; повторный accept → 410.
- [ ] **Step 9: FAIL → реализовать** страницы и POST accept, авто-вход после принятия.
- [ ] **Step 10: Тест сброса.** POST forgot → 303; для существующего email создаётся `Notification` kind `auth_password_reset`, ссылка уходит в email; после попытки `text` очищен; reset по токену меняет пароль и отзывает сессии; старый пароль не работает, новый работает; для неизвестного email — тот же ответ и ни одного уведомления; forgot лимитируется.
- [ ] **Step 11: FAIL → реализовать** forgot/reset: `notify.queue` + фоновая email-доставка, сырой токен удаляется после попытки; ссылка от `settings.public_base_url` (пусто → относительный путь).

### Task 4: AppShell, `/app` и переключатель компании

**Files:**
- Create: `apps/partner_server/app_routes.py`
- Create: `apps/partner_server/templates/shell.html`, `overview.html`, `section.html`, `no_access.html`
- Modify: `apps/partner_server/static/app.css`
- Test: `tests/test_auth.py`

**Interfaces:**
- Consumes: `web.require_page`, `auth.navigation`, `auth.allowed_sections`.
- Produces: `GET /app`, `GET /app/{section}`, `POST /app/company`.

- [ ] **Step 1: Тест навигации по ролям.** director видит «Проекты/Люди/Юридическое/Бухгалтерия» и не видит «Компании»; developer видит «Мои проекты» и не видит «Компании»; superadmin видит «Компании».
- [ ] **Step 2: FAIL → реализовать** `NAV`, `SECTION_TITLES`, `navigation`, `allowed_sections`, shell-шаблон, `/app` с карточками-счётчиками.
- [ ] **Step 3: Тест запрета разделов.** GET `/app/companies` developer → 403; GET `/app/legal` accountant → 403; GET `/app/legal` lawyer → 200; неизвестный раздел → 404.
- [ ] **Step 4: FAIL → реализовать** проверку секций и шаблон «раздел в разработке».
- [ ] **Step 5: Тест переключателя.** director с членством в `fonii` POST `/app/company` c `other` → 403 и аудит `access.denied`, `active_tenant_id` не меняется; superadmin → 303 и tenant меняется.
- [ ] **Step 6: FAIL → реализовать** `/app/company` с проверкой членства/суперадмина и CSRF.
- [ ] **Step 7: Тест пустого кабинета.** Новый пользователь без членства видит страницу «Нет активной компании» (200), а не 500.
- [ ] **Step 8: FAIL → реализовать** `no_access.html`.

### Task 5: Подключение, бутстрап, пакет

**Files:**
- Modify: `apps/partner_server/main.py`
- Modify: `pyproject.toml`
- Test: `tests/test_auth.py`

- [ ] **Step 1: Тест бутстрапа при старте.** С env-настройками создать TestClient → пользователь-супер-админ существует; повторный старт не дублирует.
- [ ] **Step 2: FAIL → добавить** в lifespan `auth.bootstrap_superadmin`, `app.include_router(auth_routes.router)`, `app.include_router(app_routes.router)`, `app.mount("/static", StaticFiles(...))`.
- [ ] **Step 3: Тест статики** `GET /static/app.css` → 200 `text/css`; шаблоны находятся при запуске.
- [ ] **Step 4: FAIL → поправить** пути и package-data.

### Task 6: Документация и OpenAPI

**Files:**
- Modify: `docs/03-architecture/data-model.md`
- Modify: `docs/03-architecture/api-reference.md` (генерируется)
- Modify: `docs/07-ops/installation.md`
- Modify: `docs/04-security/threat-model.md`
- Modify: `deploy/.env.example`
- Modify: `tools/openapi_digest.py` (tag `auth`)

- [ ] **Step 1:** Добавить в data-model таблицы `users`, `user_sessions`, `tenant_memberships`, `invitations`, роли и правило «superadmin — флаг».
- [ ] **Step 2:** В installation — `/app`, bootstrap-переменные, cookie/CSRF/rate-limit, `PARTNER_PUBLIC_BASE_URL`, `PARTNER_COOKIE_SECURE=1`.
- [ ] **Step 3:** В threat-model — раздел про cookie-сессии, scrypt, CSRF, лимит, аудит и отзыв сессий.
- [ ] **Step 4:** `deploy/.env.example` — новые переменные с комментариями.
- [ ] **Step 5:** `python tools/openapi_digest.py`; `pytest tests/test_openapi_digest.py -q` PASS.

### Task 7: Финальная проверка

- [ ] `pytest -q` — все тесты (было 290 + 3 исправленных time-bomb; ожидается 290+ новых).
- [ ] `ruff check .` — OK.
- [ ] `alembic upgrade head && alembic check` — OK, без drift.
- [ ] `python tools/build_docs_site.py --out docs-site` — OK.
- [ ] Ручной smoke: `uvicorn`, bootstrap-суперадмин, вход, `/app`, выход.

## Открытые решения (зафиксированы в этой реализации)

| Вопрос | Решение | Почему |
|---|---|---|
| Хранение пароля | stdlib scrypt | нет новой крипто-зависимости, параметры в одном месте |
| Суперадмин | `users.is_superadmin` | не смешивается с членством в компаниях |
| Приглашения без админки | сервисная функция + одна миграция | API приглашения людей — Фаза 2 (`/v1/people/invite`) |
| Сброс пароля | очередь `notify` + фоновая email-доставка | не добавляет почтовый сервис; сырой токен удаляется после попытки |
| CSRF | double-submit + токен сессии | работает до входа и после, без сторонних библиотек |
| Bootstrap | env `PARTNER_BOOTSTRAP_*` | позволяет создать первого суперадмина без seed-скрипта |
