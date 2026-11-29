# Схема политики проекта (policy.yaml)

| Поле | Значение |
|---|---|
| Код | POLICY-SCHEMA |
| Версия | 2.0 |
| Дата | 2026-11-28 |
| Заменяет | 1.0 (пул, коэффициенты, кап автономии, track_only, вестинг) |
| Связанные | policy.example.yaml, policy.schema.json, policy_lint, onboarding-wizard, versioning, ADR-0027 |

## 1. Категории переменных

| Категория | Кто задает | Изменение |
|---|---|---|
| Обязательные при настройке | директор, мастер `partner init` | с момента ввода, через версии |
| Опциональные при настройке | директор или юрист | позже, в любой момент |
| Системные | дефолт продукта | через ADR продукта |
| Юридические | юрист после гейтов | через `legal.enabled` |

Мастер вопросов `partner init` генерируется из `x-wizard`-метаданных схемы.
Экономические версии (ставка, оценка) в `policy.yaml` задают стартовые
значения; дальнейшие изменения — отдельными версиями с датами в БД
(versioning.md).

## 2. Блок meta

| Поле | Тип | Дефолт | Описание |
|---|---|---|---|
| schema_version | string | 2.0 | Версия схемы политики |
| policy_version | int | 1 | Номер версии политики |
| tenant_id | string | — | Идентификатор организации |
| project_id | string | — | Идентификатор проекта |
| approved_by | string | — | Кто утвердил политику |
| effective_from | datetime | — | Момент вступления в силу |

## 3. Блок project

| Поле | Тип | Дефолт | Описание |
|---|---|---|---|
| name | string | — | Название проекта |
| forge | enum | github | github \| forgejo \| gitea |
| repo | string | — | owner/name репозитория |
| timezone | string | Europe/Moscow | Пояс закрытия дня |
| default_branch | string | main | Ветка по умолчанию |

## 4. Блок economics

| Поле | Тип | Дефолт | Описание |
|---|---|---|---|
| valuation_rub | int | 10000000 | Стартовая оценка проекта 100%; версионируется |
| rate_rub_per_hour | int | 500 | Ставка проекта по умолчанию, ₽/ч; версионируется |
| currency | string | RUB | Валюта |
| cash_share_pct | number | 0 | Денежная часть начисления, %; уменьшает долю |
| cash_payment_schedule | enum | monthly | Периодичность выплаты денежной части |
| revaluation_notice_days | int | 3 | Предупреждение о переоценке, дней |

Поля `pool_pct`, `founder_floor_pct`, `pool_info_pct`, `pool_warn_pct`
удалены: пула 30% и пола основателя 70% больше нет. Доля основателя —
вычисляемый остаток до 100% (ADR-0027 R4.6).

## 5. Блок time

| Поле | Тип | Дефолт | Описание |
|---|---|---|---|
| mode | enum | time_based | time_based (единственный поддерживаемый) |
| heartbeat_interval_sec | int | 30 | Частота событий активности |
| active_window_sec | int | 120 | Окно активного класса |
| presence_window_sec | int | 600 | Окно присутствия человека |
| idle_timeout_sec | int | 300 | Порог простоя |
| max_clock_skew_sec | int | 300 | Допустимое расхождение часов |
| daily_cap_hours | number | 16 | Дневной кап оплачиваемых часов (4–16) |
| require_task_link | bool | true | Сессия без задачи не оплачивается |

Удалены: `k_supervised`, `k_autonomous`, `autonomous_paid_cap_hours`,
`k_quality_default`, `manual_only_policy`. Ручная работа, работа с агентом
и автономный агент оплачиваются одной ставкой; простой и сессия без
задачи не оплачиваются.

## 6. Блок day

| Поле | Тип | Дефолт | Описание |
|---|---|---|---|
| close_at | string | 00:00 | Момент закрытия дня в поясе проекта |
| late_grace_hours | int | 24 | Грейс приема опоздавших событий |
| dispute_window_days | int | 3 | Окно оспаривания дня |
| digest_hour | int | 9 | Час утреннего дайджеста |
| digest_channels | list | [agent, email] | Каналы доставки дайджеста |

## 7. Вестинг

Блок `vesting` удален из расчета (ADR-0028). Система не считает активные
месяцы, cliff и vested/unvested. Если стороны согласовали вестинг, он
оформляется отдельным приложением к договору (06-legal/legal-module.md)
и не меняет расчетную долю.

## 8. Блок versions (ставка и оценка)

```yaml
versions:
  rate:
    - effective_from: "2026-11-28"
      value: 500
      reason: "Стартовая ставка проекта"
      approved_by: founder
  valuation:
    - effective_from: "2026-11-28"
      value: 10000000
      reason: "Стартовая оценка проекта"
      approved_by: founder
      adr_ref: ADR-0027
```

Правила применения и проверки V-01…V-08 — versioning.md.
Индивидуальные ставки участников задаются отдельными записями
`participant_rates` с датой; они перекрывают ставку проекта для новых
дней этого участника.

## 9. Блок identity

| Поле | Тип | Дефолт | Описание |
|---|---|---|---|
| max_accounts_per_forge | int | 1 | Один аккаунт на платформу по умолчанию |
| require_proof | bool | true | Верификация владения аккаунтом |
| exception_approvers | list | [founder] | Кто разрешает исключения |
| exception_min_reason_len | int | 20 | Минимальная длина обоснования |
| wip_scope | enum | person | Агрегация параллельных сессий в проекте |

## 10. Блок storage

| Поле | Тип | Дефолт | Описание |
|---|---|---|---|
| raw_events_retention_days | int | 90 | Хранение сырых событий |
| git_anchor | enum | monthly | daily \| monthly — якорь итогов в git |
| anchor_repo_path | string | ledger/ | Каталог якорей в репозитории |

## 11. Блок legal

| Поле | Тип | Дефолт | Описание |
|---|---|---|---|
| enabled | bool | false | Юридический модуль включен |
| jurisdiction | string | null | Юрисдикция |
| entity_name | string | null | Наименование юрлица |
| entity_ids | object | null | ИНН/ОГРН и прочие реквизиты |
| contract_template_ref | string | null | Ссылка на шаблон договора |
| template_version | string | null | Версия утвержденного шаблона |
| approved_by_lawyer | bool | false | Шаблон утвержден юристом |
| pdf_enabled | bool | false | Генерация PDF разрешена |
| weekly_email_day | enum | monday | День недели еженедельного письма |
| pd_consent_required | bool | true | Согласие на обработку ПДн |

Без `approved_by_lawyer: true` документы не генерируются
(legal-module.md §4). PDF + email; подпись вне системы.

## 12. Блок security

| Поле | Тип | Дефолт | Описание |
|---|---|---|---|
| require_signed_events | bool | true | Подпись heartbeat Ed25519 |
| no_output_flag_hours | number | 3 | Порог флага no_output |
| night_autonomous_flag_hours | number | 6 | Порог флага night_autonomous_spike |
| synthetic_input_detection | bool | true | Детект синтетического ввода |
| overlap_flag_enabled | bool | true | Флаг пересечения сессий между проектами |

HMAC-секрет устройства не хранится: устройство хранит приватный ключ
Ed25519, сервер — публичный (ADR-0026 вариант B, ADR-0027 §5).

## 13. Что нельзя менять задним числом

- записи в `versions.rate` и `versions.valuation`;
- индивидуальные ставки с прошедшей датой;
- закрытые дневные записи (только компенсирующие записи);
- `policy_version` коммита (только forward-изменения).

## 14. Порядок применения политики

1. Валидация схемы и кросс-полевых проверок (`policy_lint`).
2. Проверка версий V-01…V-08.
3. Фиксация `policy_version` и SHA-256 файла в дневные записи дня.
4. Только после этого политика считается действующей.

## История изменений

| Версия | Дата | Изменение |
|---|---|---|
| 1.0 | 2026-11-13 | Полная схема переменных, x-wizard-разметка, категории |
| 2.0 | 2026-11-28 | ADR-0027: единая ставка, кап 16, проектные ставки/оценки, лимит 100%, Ed25519, юридические шаблоны |
