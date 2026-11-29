# Репетиция восстановления PostgreSQL — 2026-11-29

| Поле | Значение |
|---|---|
| Статус | Пройдена |
| СУБД | PostgreSQL 16.16 (Docker `postgres:16-alpine`) |
| Схема | Alembic `0011_legal_documents` |
| RPO проверки | дамп снят после записи canary-дня |
| RTO проверки | восстановление в отдельную БД, без простоя основной |

## 1. Сценарий

1. Чистый контейнер `partner-pg-drill` (порт 55432, БД `partner`).
2. `alembic upgrade head` — все миграции 0001…0011, `alembic check` — без
   расхождений.
3. `partner_server.seed` — tenant/project/participant/policy/rate/valuation.
4. Записаны canary-данные:
   - `DayRecord partner|dev1|2026-11-28`: 10 ч, 500 000 коп., доля `0.005`,
     `vmax_rub=10000000`;
   - `Snapshot snap-drill-2026-11`: payload `{"canary":"restore-drill"}`;
   - `ParticipantRate` dev1 с 2026-11-28: 60 000 коп./ч;
   - `ProjectValuation` 10 млн ₽.
5. `pg_dump -Fc` → `/tmp/partner.drill.dump`.
6. `createdb partner_restored`; `pg_restore` в новую БД.
7. Проверка восстановленных данных и `alembic check` на `partner_restored`.

## 2. Результат

```text
pg_restore: ok
day_records: 1
alembic_version: 0011_legal_documents
restored canary OK: partner|dev1|2026-11-28 500000 0.005 snapshot eeeeeeee
alembic check: No new upgrade operations detected.
```

## 3. Что подтверждено

- Дамп снимается с боевой схемы и восстанавливается в отдельную БД.
- Деньги, доли, `Vmax`, ставки и снапшоты сохраняются побитово
  (по значениям полей).
- `alembic_version` и схема совпадают с ORM после восстановления.
- `legal_documents` и вложения уведомлений входят в схему (0011);
  PDF-файлы лежат вне БД (`PARTNER_LEGAL_DOCS_DIR`) и должны попадать
  в файловый backup вместе с `legal.yaml`.

## 4. Ограничения репетиции

- Проверено на Docker PostgreSQL 16, не на managed-кластере клиента.
- Файловый backup PDF/`legal.yaml` в этой репетиции не проверялся;
  процедура — installation.md §5 и runbook §5.1.
- Для боевого восстановления использовать `restore_check.sh` и
  `--no-owner --exit-on-error` (runbook §4.6).
