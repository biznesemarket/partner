# Модель данных

| Поле | Значение |
|---|---|
| Версия | 3.0 |
| Дата | 2026-11-28 |
| Заменяет | 2.2 (пул, коэффициенты, HMAC-секрет устройства) |
| Связанные | ADR-0027, ADR-0026, equity-model, apps/partner_server/models.py, migrations/versions/0010_project_equity.py |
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
| projects | проекты организации | project_id, FK tenant |
| participants | люди в организации | participant_id, status |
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
| legal_documents | сгенерированные PDF по утвержденным шаблонам | document_id, project_id, kind, template_version, sha256 |

### 2.1 DayRecord (ADR-0027)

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

### 2.2 Ставки и оценки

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

### 2.3 Корректировки лимита

`equity_adjustments` — append-only записи при переоценке, когда порог
требует больше 100%:

```text
adjustment_id, project_id, participant_id, date, valuation_rub,
requested_share, allocated_share, unmet_share, reason, created_at
```

Уже принятые доли не меняются. Доля основателя — вычисляемый остаток
до 100%, отдельной колонки нет.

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

Аутентификация: Bearer при заданном `PARTNER_API_TOKEN`; tenant-токены
`PARTNER_TENANT_TOKENS`; demo-режим без токена — только local.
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

## 6. Миграция

`0010_project_equity.py` создает `project_rates`, `participant_rates`,
`project_valuations`, `equity_adjustments`, добавляет поля DayRecord
(`rate_cents`, `valuation_rub`, `share`, `vmax_rub`, `pending_share`,
`cap_unmet`), `adjustments.delta_share` и заменяет `devices.secret`
на `devices.public_key`. `0011_legal_documents.py` добавляет
`notifications.attachment_path/name` и журнал `legal_documents`.
Старые данные не мигрируются: в эксплуатации нет старых устройств
и начислений (ADR-0027 §1).

## 7. Приватность

Хранятся только метаданные активности: счетчики ввода, фокус, вызовы
инструментов, коммиты. Не хранятся: содержимое файлов, переписка,
скриншоты, код. Сырые события удаляются через `raw_events_retention_days`
(90); интервалы и дневные записи — бессрочно как доказательная база.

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
| 2.2 | 2026-11-14 | v1.2 tenant/RBAC: tenant-токены, DayRecord.project_id, project-scoped day_id |
| 2.1 | 2026-11-13 | M6: disputes и notifications, миграция 0002_m6 |
| 2.0 | 2026-11-13 | M4: ORM + Alembic, HTTP API, union на сервисном слое |
| 3.0 | 2026-11-28 | ADR-0027: проектные ставки/оценки, share/Vmax/pending/cap_unmet, Ed25519, миграция 0010 |
