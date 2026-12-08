# Партнер

**Время работы с ИИ-агентом → деньги и доля в проекте.**
Self-hosted система ежедневного учета вклада разработчиков, которую можно продавать
любым организациям. Первый клиент — ООО «ФОНИИ» (tenant #1).

Продукт распространяется по закрытой подписке (ADR-0018). Код открыт только в
периметре клиента по лицензионному ключу.

## Что делает

- Директор один раз отвечает на вопросы мастера `partner init`: оценка проекта,
  ставка часа, дневной кап, часовой пояс. Юридические данные можно пропустить
  и заполнить позже.
- Правила ложатся в репозиторий проекта: `policy.yaml` + блок в `AGENTS.md`,
  который ИИ-агент читает первым.
- Разработчик работает с ИИ-агентом в своей ветке; агент-кит фиксирует сессии
  и активность (heartbeat раз в 30 секунд).
- В 00:00 по Москве (пояс — переменная политики) день закрывается автоматически:
  считаются оплачиваемые часы по классам времени, применяется дневной кап,
  начисляются рубли и проектная доля по ADR-0027.
- Утром разработчик получает дайджест: сколько получено за день и за весь период,
  в процентах и рублях, какие капы и флаги применены.
- Директор видит сводку, флаги аномалий и может скорректировать день
  в окне оспаривания (3 суток).

## Ключевые цифры (дефолты политики tenant #1)

| Параметр | Значение | Кто задает |
|---|---|---|
| Оценка проекта | 10 000 000 ₽ | директор при настройке |
| Ставка часа работы с ИИ | 500 ₽/ч | директор, версионируется |
| Дневной кап оплачиваемых часов | 16 ч | директор при настройке |
| Ставка ручной работы, с агентом и автономного агента | 500 ₽/ч (единая) | директор, версионируется |
| Лимит доли разработчиков в проекте | 100% | ADR-0027 |
| Закрытие дня | 00:00 Europe/Moscow | политика проекта |

## Компоненты

| Компонент | Назначение |
|---|---|
| `partner-server` | API, БД (PostgreSQL), планировщик, расчет дней, дайджесты |
| `partner-agent-kit` | плагин IDE + MCP-сервер: сессии, heartbeat, отчет агента |
| `partner-connector-*` | GitHub / Forgejo / Gitea: ветки, PR, вебхуки |
| `repo-pack` | ставится в репозиторий проекта клиента: AGENTS.md, policy.yaml, workflows |
| `partner-cli` | `init`, `status`, `day`, `explain`, `snapshot` |

## Документация

| Раздел | О чем |
|---|---|
| [00-start](docs/00-start/) | Быстрый старт, план итераций, карта переноса прежней версии |
| [01-product](docs/01-product/) | Видение, глоссарий |
| [02-policy](docs/02-policy/) | ★ Ядро: модель учета времени, экономика долей, схема политики |
| [03-architecture](docs/03-architecture/) | Архитектура, данные, мастер настройки, ADR |
| [04-security](docs/04-security/) | Модель угроз и антифрод (M5: детекты реализованы) |
| [06-legal](docs/06-legal/) | Опциональный юридический модуль |
| [07-ops](docs/07-ops/) | Установка и эксплуатация |
| [08-guides](docs/08-guides/) | Дайджест и CLI для директора и участника |
| [09-delivery](docs/09-delivery/) | Готовые инструкции DOCX/PDF для поставки клиенту и вендору |
| [11-manuals](docs/11-manuals/) | Руководства «Партнер кодер» по ролям (v1.3) |
| [repo-pack](repo-pack/) | Пакет, который ставится в репозиторий проекта клиента |

## Быстрый старт (скелет)

В репозитории лежит рабочий скелет CLI: мастер настройки `partner init`,
калькулятор дня со сценариями S-01…S-12 и P-01…P-08, ядро проектных долей и валидатор политики.

```bash
pip install --constraint constraints.txt -e ".[dev,server]"
pytest                       # весь набор: S-01..S-12, P-01..P-08 + сервер, антифрод, дайджесты
ruff check .                 # линтер кода (CI: Linux + Windows)
python tools/policy_lint.py docs/02-policy/policy.example.yaml
partner init --demo          # мастер настройки, демо-режим без вопросов
```

## Сквозной учет: agent-kit и коннекторы (v1.1)

```bash
# в среде разработчика: сессия + heartbeat 30 с + офлайн-буфер + подпись
partner-agent init --participant dev1 --task 42 --branch dev/dev1/42
partner-agent start --task 42 --branch dev/dev1/42
partner-agent run                       # или: partner-agent mcp (stdio для ИИ-агента)
partner-agent status

# на сервере: вебхуки GitHub/Forgejo/Gitea и backfill фактов
export PARTNER_CONNECTOR_SECRET="секрет-вебхука"
partner-connector sync-repo --repo acme/partner --project partner --forge github
```

Контракты: [agent-kit.md](docs/03-architecture/agent-kit.md),
[connectors.md](docs/03-architecture/connectors.md). Кит не отправляет код,
промпты и имена файлов — только счетчики активности.

## Запуск сервера (M4–M7)

FastAPI-сервер учета времени: идемпотентный heartbeat, сборка и закрытие
дня через golden-калькулятор, объяснение начислений, месячные сводки,
антифрод, дневной/месячный дайджесты, спор дня, юридический модуль
(снапшоты долей, гейты, экспорт юристу).

```bash
pip install --constraint constraints.txt -e .[server]
export PARTNER_DB_URL="sqlite:///./data/partner.db"   # или PostgreSQL-DSN
export PARTNER_SCHEDULER=1                            # закрытие дня 00:00 + дайджесты
# каналы доставки (M6.3): agent_chat встроен; опционально:
export PARTNER_WEBHOOK_URL="https://chat.example.local/hook"  # мессенджеры
export PARTNER_SMTP_HOST="smtp.example.local"                 # email-fallback
export PARTNER_DISPUTE_DAYS=3                          # окно спора дня
export PARTNER_LEGAL_FILE="legal.yaml"                 # состояние юрмодуля (M7)
# лицензия подписки (M9.1; в demo не требуется):
export PARTNER_LICENSE_KEY="PARTNER.fonii.basic.2027-11-13.<подпись>"
export PARTNER_LICENSE_SECRET="секрет-поставки"        # выдается вне канала ключа
export PARTNER_LICENSE_REQUIRED=1                      # боевой контур
# подпись устройств (threat-model §4, опционально):
export PARTNER_REQUIRE_DEVICE_SIGN=0
# коннекторы (v1.1): секрет вебхука обязателен для приема событий
export PARTNER_CONNECTOR_SECRET="секрет-вебхука"
# или per-project: PARTNER_CONNECTOR_SECRETS='{"partner":"секрет"}'
uvicorn apps.partner_server.main:app --port 8000      # OpenAPI: /docs
```

Эндпоинты: `POST /v1/sessions`, `POST /v1/heartbeats`,
`GET|POST /v1/days/{date}[/close|/explain|/disputes]`, `GET /v1/status/*`,
`GET /v1/digest/day/{date}`, `GET /v1/digest/month/{month}`,
`POST /v1/disputes/{id}/resolve`, `GET /v1/disputes`,
`GET /v1/notifications`, `POST /v1/policies`, `POST /v1/rate-versions`,
`GET /v1/audit`, `GET /v1/legal[/gates/{id}|/enable]`,
`POST /v1/snapshots/{month}`, `GET /v1/snapshots[/{id}]`,
`POST /v1/legal/export`, `GET /v1/metrics` (M8, Prometheus),
`GET /v1/license`, `POST /v1/devices` (M9),
`POST /v1/connectors/{forge}/webhook|import`, `GET /v1/connectors/facts|events`
(v1.1), `GET /healthz`.
Миграции: `alembic upgrade head`
(см. `alembic.ini`). Антифрод M5: night/synthetic/replay/clock_skew/late
детекты + изоляция tenants (403) + append-only аудит.

Спор дня (M6.4) из CLI — через сервер:

```bash
export PARTNER_SERVER_URL=http://localhost:8000
partner dispute 2026-11-12 --by dev1 --reason "агент был выключен" --interval e3
partner dispute-decide dsp-… --by директор --decision approved --delta-rub -100
partner digest day 2026-11-12 --participant dev1
```

Дайджест дня доставляется автоматически после закрытия дня
(agent_chat/email/webhook с повтором при недоставке); месячный — 1-го
числа за предыдущий месяц.

### Юридический модуль (M7, опциональный)

Продукт полностью работает при `legal.enabled: false` (legal-module.md §1):
учет, дайджесты и споры не создают юридических обещаний. Включение —
только после снятия юристом гейтов G-01…G-08:

```bash
export PARTNER_SERVER_URL=http://localhost:8000
partner legal-gates                                    # отчет по гейтам
cp docs/06-legal/legal.state.example.yaml legal.yaml   # чистое состояние
# … юрист снимает гейты (основание ≥5 символов) и включает модуль:
partner legal-gate G-01 --status done --evidence "договор №1 от 2026-11-13" --by юрист
partner legal-enable --by юрист

# месячный снапшот долей (иммутабелен, sha256 + git-якорь):
partner snapshot-close 2026-11 --by директор

# пакет юристу (legal-module.md §7):
partner export-legal --to lawyer/ --by директор
#   → policy.json/md, snapshots/<месяц>.md (подписываемые листы),
#     gates.md, questions-to-lawyer.md, templates/*.md (M7.4), MANIFEST.txt
```

## Поставка Docker Compose (M8)

```bash
cd deploy
cp .env.example .env && $EDITOR .env   # только секреты
docker compose up -d                   # db → migrate (alembic) → server + backup
curl -fsS http://localhost:8080/v1/metrics
# обновление: ../scripts/upgrade.sh <тег>; откат: ../scripts/rollback.sh <тег>
# бэкап: docker compose exec backup /srv/scripts/backup.sh once
# репетиция восстановления: docker compose exec backup /srv/scripts/restore_check.sh
```

Подробности — [docs/07-ops/installation.md](docs/07-ops/installation.md),
эксплуатация и алерты — [docs/07-ops/runbook.md](docs/07-ops/runbook.md),
политика бэкапов — [ADR-0020](docs/03-architecture/adr/ADR-0020-backup-policy.md).

## Статус · v1.3.0

Все итерации M0–M9 выполнены: CLI и калькулятор (M1–M3), сервер (M4),
антифрод и аудит (M5), дайджесты и спор дня (M6), юридический модуль (M7),
поставка и эксплуатация (M8), релиз — лицензирование подписки, подпись
устройств, docs-сайт, приемка (M9). v1.1 закрыл сквозной учет:
`partner-agent-kit` (сессии, heartbeat, офлайн-буфер, подпись, MCP,
VS Code), коннекторы GitHub/Forgejo/Gitea (вебхуки, `repo_facts`,
привязка сессий) и флаг `no_output`. v1.2 — эксплуатация и доверие:
tenant/RBAC с `PARTNER_TENANT_TOKENS` и `DayRecord.project_id` (#4),
PostgreSQL и Docker в CI (#5), поставка `partner-tracker` с release-
артефактами (#6), инвариант закрытого дня по ADR-0021 (#7). v1.3 —
дашборд директора (#10), fail-closed поставка wheel с манифестом,
транспорт `agent_chat` (B-03), RBAC-роли (T-06), блокировка `legal.yaml`
(T-04) и обезличенный демо-профиль (T-07).
**212 тестов**, CI Linux + Windows + postgres-smoke + package-smoke.
Акт приемки v1.0.0 — docs/05-process/release-acceptance.md.

**Что дальше.** Внешнее ревью юриста по `legal-module.md` (D7) и
организационные пункты пилота. Репозиторий публичный: `main` защищен
(PR + 5 проверок CI), а wheel ставится из публичного release с проверкой
`sha256` — токены клиентского репозитория не требуются. Порядок и
разрывы — в [docs/05-process/backlog.md](docs/05-process/backlog.md).

## Лицензия

Проприетарная, закрытая подписка. Все права защищены. См. [LICENSE](LICENSE).
