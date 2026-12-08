# Суперадминистратор: лицензии, релизы, внедрение и поддержка

| Поле | Значение |
|---|---|
| Версия | 1.0 |
| Дата | 2026-11-30 |
| Аудитория | суперадминистратор вендора |
| Статус | approved |
| Связанные | `docs/10-gtm/licensing-pricing.md`, `docs/07-ops/installation.md`, `docs/07-ops/runbook.md`, `docs/05-process/release-acceptance.md` |
| Поставка | только вендор; в клиентский архив не входит |

## Перед началом

| Что понадобится | Что получится |
|---|---|
| договор, tenant_id, список участников, тариф | созданный контур клиента |
| секрет поставки и реестр лицензий | ключ `active` с понятным сроком |
| Docker-хост клиента, домен, TLS, SMTP | работающий `/healthz` и дашборд |
| доступ к GitHub Release и CI | проверенный релиз с `MANIFEST` |
| контакты администратора и директора | принятый чек-лист передачи |

## 1. Границы роли

Суперадминистратор отвечает за:

1. выдачу, продление, проверку и отзыв лицензий;
2. сборку и публикацию релизов;
3. первичную настройку клиента: tenant, проект, участники, стартовая
   политика;
4. поддержку, прием инцидентов и эскалацию;
5. восстановление после аварии и проверку backup;
6. безопасность поставки: секреты, зависимости, отсутствие PII в git.

Суперадминистратор **не**:

- ведет ежедневный учет клиента;
- меняет ставки, оценку и доли клиента без решения директора;
- подписывает юридические документы;
- считает налоги клиента;
- выдает клиенту глобальный `PARTNER_API_TOKEN` «для удобства».

## 2. Что входит в пакет «Партнер кодер»

| Компонент | Где | Назначение |
|---|---|---|
| wheel `partner_tracker-1.3.0-py3-none-any.whl` | GitHub Release | CLI, agent kit, коннекторы, сервер |
| sdist | GitHub Release | исходники для аудита |
| `deploy/` | репозиторий | Docker Compose, `.env.example`, скрипты backup/upgrade/rollback |
| `docs/` | репозиторий | политика, архитектура, эксплуатация, руководства |
| `repo-pack/` | репозиторий | политика и workflow для репозитория клиента |
| Лицензия | выдается отдельно | ключ + секрет поставки |
| Поддержка | по договору | прием инцидентов и обновления |

В клиентский архив не входят:

- `docs/11-manuals/vendor/`;
- `tools/license_issue.py` и `license-registry.json`;
- внутренние заметки, тестовые ключи, реальные данные других клиентов.

## 3. Лицензии

### 3.1 Формат и состояния

Ключ:

```text
PARTNER.<tenant_id>.<edition>.<YYYY-MM-DD>.<подпись HMAC-SHA256>
```

`edition`: `basic`, `pro`, `pilot`. Подпись считается от строки
`<tenant>|<edition>|<expires>` секретом поставки.

| Состояние | Что значит | Поведение системы |
|---|---|---|
| `active` | срок не истек | работает штатно |
| `grace` | срок истек, идет грейс | работает с предупреждением |
| `expired` | грейс закончился | закрытие дня блокируется, чтение работает |
| `invalid` | подпись/формат не сходятся | закрытие дня блокируется, чтение работает |

Грейс по умолчанию — `PARTNER_LICENSE_GRACE_DAYS=14`. В боевом контуре
`PARTNER_LICENSE_REQUIRED=1`.

### 3.2 Выдача ключа

```bash
python tools/license_issue.py issue \
  --tenant fonii --edition basic --expires 2027-11-30 \
  --issuer "вендор" --note "договор №1, пилот"
```

Ожидаемый результат: в stdout напечатан ключ, в `license-registry.json`
появилась запись. Реестр создается с правами 0600.

Продление того же tenant использует тот же секрет:

```bash
python tools/license_issue.py issue \
  --tenant fonii --edition basic --expires 2028-11-30 \
  --issuer "вендор" --note "продление"
```

Передать клиенту нужно **два значения разными каналами**:

1. ключ — в личном кабинете/письме;
2. секрет — отдельным каналом (телефон, защищенный мессенджер).

> **Важно.** Если ключ и секрет ушли одним письмом, секрет считается
> скомпрометированным. Перевыпустите пару.

### 3.3 Проверка и сверка

```bash
python tools/license_issue.py list
python tools/license_issue.py list --tenant fonii
python tools/license_issue.py verify --key "PARTNER.fonii.basic.2027-11-30.…"
python tools/license_issue.py secret --tenant fonii
```

`list` перепроверяет подпись каждой записи и показывает дни до истечения.
`verify` без `--secret` берет секрет из реестра по tenant из ключа.

### 3.4 Отзыв

Отзыв — это новое состояние у клиента: заменить ключ на просроченный или
выдать новый с коротким сроком, затем уведомить администратора клиента.
Реестр хранит историю; не удаляйте старые записи.

## 4. Первичная настройка клиента

### 4.1 Что должно быть до начала

- VM с Linux, Docker Engine 24+ и Compose v2;
- домен и TLS-сертификат;
- SMTP-доступ или webhook;
- место для backup и офсайт-копии;
- договор, tenant_id, список участников;
- решение директора: оценка, ставка, пояс, кап.

### 4.2 Создание tenant, проекта и участника

В v1.3 нет API/UI создания tenant/project/participant. Это ограничение
продукта, а не ошибка установки.

Для демо и пилота используется `partner-seed`:

```bash
export PARTNER_DB_URL="postgresql+psycopg://partner:...@db:5432/partner"
alembic upgrade head
partner-seed --tenant fonii --project partner --participant dev1 --session s1
```

Для боевого клиента вендор применяет внутренний скрипт на тех же моделях
(`partner_server.models`), потому что `partner-seed` создает демонстрационные
имена (`Tenant fonii`, `Project partner`, `Participant dev1`, `acme/partner`).
После создания проверьте:

```bash
curl -fsS -H "Authorization: Bearer $PARTNER_API_TOKEN" \
  "https://partner.example/v1/status/summary?project_id=partner"
```

Ожидаемо: `200` и пустая сводка месяца.

> **Важно.** Не выдавайте `partner-seed` за штатный клиентский способ
> добавления людей. Если клиент должен добавлять участников сам, нужна
> отдельная задача на admin API/CLI.

### 4.3 Стартовая политика и ставки

Директор проходит `partner init` (8 обязательных вопросов) или вы
готовите `policy.yaml` вместе с ним. Затем создаются версии:

```bash
partner rate 500 --effective 2026-12-01 --reason "Стартовая ставка" \
  --by director --project partner
partner valuation 10000000 --effective 2026-12-01 \
  --reason "Стартовая оценка" --by director --project partner
```

Проверка: `partner equity --project partner`.

### 4.4 Токены и роли

В `deploy/.env`:

```text
PARTNER_API_TOKEN=<глобальный admin, только администратор>
PARTNER_METRICS_TOKEN=<токен Prometheus>
PARTNER_TENANT_TOKENS={"tok-director":{"tenant_id":"fonii","role":"director"},"tok-dev1":{"tenant_id":"fonii","role":"participant","participant_id":"dev1"},"tok-lawyer":{"tenant_id":"fonii","role":"lawyer"}}
```

Проверить каждый токен на своем ресурсе. Participant без
`participant_id` должен получать отказ.

### 4.5 SMTP, webhook, коннекторы

- SMTP: `PARTNER_SMTP_HOST`, `PORT`, `FROM`, `TO`, `USER`, `PASSWORD`,
  `STARTTLS=1`.
- Webhook: `PARTNER_WEBHOOK_URL`.
- GitHub/Forgejo/Gitea: `PARTNER_CONNECTOR_SECRET` или
  `PARTNER_CONNECTOR_SECRETS` (JSON `project_id → secret`).
- Без секрета вебхук возвращает 503 — это ожидаемое поведение.

### 4.6 Backup и restore-drill

```bash
docker compose exec backup /srv/scripts/backup.sh once
docker compose exec backup /srv/scripts/restore_check.sh
```

Ожидаемо: дамп проверен, репетиция восстановления пройдена. Офсайт-копия
настраивается в тот же день.

## 5. Релизы

### 5.1 Перед сборкой

1. Все изменения в `main`, CI зеленый: `test` (Linux/Windows),
   `postgres-smoke`, `package-smoke`, `docker-build`.
2. `pytest -q` и `ruff check .` локально.
3. `python tools/policy_lint.py docs/02-policy/policy.example.yaml`.
4. `alembic upgrade head && alembic check`.
5. `python tools/release_check.py`.

### 5.2 Сборка и публикация

```bash
python -m build
python tools/partner_dist.py manifest --dist dist --tag v1.3.0 \
  --out dist-manifest.json
```

Публикация — тег `v*`; workflow `partner-release.yml` собирает wheel/sdist,
проверяет установку в чистом окружении, создает GitHub Release и
загружает `dist-manifest.json`.

### 5.3 Проверка поставки

```bash
python tools/partner_dist.py resolve --version v1.3.0 --download dist-check
```

Сверьте `sha256` wheel с `dist-manifest.json`. После публикации проверьте
docs-сайт: он собирается только из approved-документов.

## 6. Поддержка

### 6.1 Прием обращения

Зафиксируйте:

- tenant, проект, участник;
- дату и время инцидента с часовым поясом;
- что ожидалось и что произошло;
- `docker compose logs server` за период;
- метрики `/v1/metrics`;
- состояние лицензии `/v1/license`;
- последние изменения: релиз, токены, SMTP, политика.

### 6.2 Категории

| Категория | Пример | Первые действия |
|---|---|---|
| P1 | сервер не работает, потеря данных | поднять сервер, restore, уведомить клиента |
| P2 | не закрываются дни, нет дайджестов | dayclose, SMTP, метрики |
| P3 | вопросы по цифрам, обучение | explain, руководство, директор |

Точные сроки реакции — в договоре поддержки; в руководстве не обещайте
их больше, чем записано в договоре.

### 6.3 Типовые инциденты

- **Нет heartbeat** — токен, сеть, устройство, `PARTNER_REQUIRE_DEVICE_SIGN`.
- **День не закрылся** — `docker compose run --rm dayclose`, затем
  `--date <дата>`.
- **Нет писем** — SMTP, очередь `GET /v1/notifications?status=failed`.
- **License expired** — продлить ключ, заменить `.env`, перезапустить.
- **Подозрение на накрутку** — флаги, `explain`, спор, корректировка.

## 7. Восстановление

1. Остановить запись: `docker compose stop server`.
2. Взять самый свежий дамп из двух площадок (локально и офсайт).
3. Восстановить БД:
   `gunzip -c <дамп> | docker compose exec -T db pg_restore -d partner --no-owner --exit-on-error`.
4. Восстановить `deploy/legal/legal.yaml` из архива, если он есть.
5. Проверить `restore_check.sh`.
6. Запустить `server`; догоняющее закрытие восстановит дни из heartbeat.
7. Сверить снапшоты и `legal_documents` с git-якорями.

Ориентир: RPO ≤ 24 ч, RTO ≤ 30 мин. Репетиция на PostgreSQL 16 пройдена
(`docs/07-ops/restore-drill-2026-11-29.md`), но у клиента ее нужно
повторить на его стенде.

## 8. Безопасность поставки

- Секреты — только в менеджере секретов, не в git и не в тикетах.
- Реестр лицензий — 0600, вне клиентской поставки.
- Проверяйте зависимости: `pip-audit` (если установлен), Dependabot,
  CodeQL, secret scanning в GitHub.
- Не кладите в релиз тестовые ключи, демо-БД, реальные ФИО.
- Перед передачей клиенту проверьте, что в клиентском архиве нет
  `docs/11-manuals/vendor/` и `license-registry.json`.

## 9. Чек-лист передачи клиента

- [ ] Tenant, проект и участники созданы; имена не демонстрационные.
- [ ] Лицензия `active`; ключ и секрет переданы разными каналами.
- [ ] `PARTNER_API_TOKEN`, tenant-токены и роли проверены.
- [ ] TLS работает; наружу открыт только нужный порт.
- [ ] SMTP/webhook проверены тестовым письмом.
- [ ] Backup снят, `restore_check.sh` пройден, офсайт-копия настроена.
- [ ] `policy.yaml` и `AGENTS.md` в репозитории клиента.
- [ ] Директор прошел `partner init` и видит дашборд.
- [ ] Разработчик зарегистрировал устройство и отправил heartbeat.
- [ ] `legal.enabled: false` или гейты сняты и шаблоны утверждены.
- [ ] Клиентский архив не содержит вендорских файлов.
- [ ] Акт приемки подписан; контакты поддержки переданы.

## 10. Контакты и эскалация

| Ситуация | Кто | Канал |
|---|---|---|
| Лицензия, релиз | суперадминистратор | внутренний канал вендора |
| Сервер, TLS, backup | администратор клиента | по договору |
| Ставка, оценка, спор | директор клиента | по договору |
| Юридический вопрос | юрист клиента | по договору |
| Потеря данных | суперадминистратор + администратор | аварийный канал |

## История изменений

| Версия | Дата | Изменение |
|---|---|---|
| 1.0 | 2026-11-30 | Полный цикл суперадминистратора для v1.3/ADR-0027 |
