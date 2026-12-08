# Администратор клиента: установка и эксплуатация

| Поле | Значение |
|---|---|
| Версия | 1.0 |
| Дата | 2026-11-30 |
| Аудитория | администратор клиента (ИТ-специалист покупателя) |
| Статус | approved |
| Связанные | `docs/07-ops/installation.md`, `docs/07-ops/runbook.md`, `08-security-privacy.md`, `09-glossary-simple.md` |

## 1. Что понадобится

| Компонент | Минимум | Проверка |
|---|---|---|
| ОС | Linux x86-64 (Debian 12, Ubuntu 22.04+) | `uname -a` |
| Docker / Compose | Docker Engine 24+, Compose v2 | `docker compose version` |
| VM | 2 vCPU / 4 GB RAM / 40 GB SSD | `free -h`, `df -h` |
| Домен и TLS | DNS-запись, сертификат | `curl -I https://partner.example` |
| SMTP | хост, порт, логин, пароль | тестовое письмо |
| Git-платформа | GitHub, Forgejo или Gitea | доступ к репозиторию |
| Backup | локальный каталог и офсайт | `restore_check.sh` |
| Лицензия | ключ и секрет от вендора | `/v1/license` |

## 2. Что получится

После этой инструкции:

- сервер отвечает на `/healthz`;
- дашборд открывается по HTTPS;
- директор, разработчик и юрист получили свои токены;
- SMTP и коннекторы проверены;
- backup снимается ежедневно, restore проверен;
- обновление и откат отработаны на тестовом стенде.

## 3. Установка Docker Compose

### Шаг 1. Разложить поставку

```bash
sudo mkdir -p /opt/partner
sudo chown "$USER" /opt/partner
cd /opt/partner
# распакуйте сюда deploy/ из клиентского архива
ls deploy/docker-compose.yml deploy/.env.example
```

Ожидаемо: оба файла на месте.

### Шаг 2. Заполнить `.env`

```bash
cp deploy/.env.example deploy/.env
chmod 600 deploy/.env
$EDITOR deploy/.env
```

Обязательные значения:

| Переменная | Значение |
|---|---|
| `POSTGRES_PASSWORD` | длинный случайный пароль |
| `PARTNER_API_TOKEN` | глобальный admin-токен, только администратору |
| `PARTNER_METRICS_TOKEN` | отдельный токен для Prometheus |
| `PARTNER_LICENSE_KEY` | ключ от вендора |
| `PARTNER_LICENSE_SECRET` | секрет от вендора, другим каналом |
| `PARTNER_LICENSE_REQUIRED` | `1` для боевого контура |
| `PARTNER_BIND` | `127.0.0.1:8080` за reverse proxy |

> **Важно.** `.env` не коммитится в git. Не отправляйте его в чат и не
> храните в wiki. Пароль БД и токены должны быть разными.

### Шаг 3. Запустить

```bash
export PARTNER_IMAGE=partner:1.3.0
docker compose -f deploy/docker-compose.yml up -d
docker compose -f deploy/docker-compose.yml ps
```

Ожидаемо:

- `db` — `healthy`;
- `migrate` — `Exit 0`;
- `server` — `healthy`;
- `backup` — `running`.

Если `migrate` не `Exit 0`, сервер не стартует. Смотрите
`docker compose -f deploy/docker-compose.yml logs migrate`.

### Шаг 4. Проверить health и лицензию

```bash
curl -fsS http://127.0.0.1:8080/healthz
curl -fsS http://127.0.0.1:8080/v1/license
```

Ожидаемо: `{"status":"ok"}` и состояние `active` или `grace`.

### Шаг 5. Открыть дашборд

```text
https://partner.example/dashboard
```

Введите tenant-токен роли `director` или глобальный `PARTNER_API_TOKEN`.
Кнопка «Демо без токена» работает только если сервер запущен без
`PARTNER_API_TOKEN`; в боевом контуре она недоступна.

## 4. Первичная настройка: кто что делает

| Работа | Кто | Где |
|---|---|---|
| Создать tenant, проект, участников | суперадминистратор | внутренний скрипт/`partner-seed` |
| Выдать ключ и секрет лицензии | суперадминистратор | реестр лицензий |
| Поднять сервер, TLS, SMTP, backup | администратор клиента | этот документ |
| Пройти `partner init`, задать ставку и оценку | директор | `customer/03-director.md` |
| Зарегистрировать устройство и сессию | разработчик | `customer/04-developer.md` |
| Снять гейты и утвердить шаблоны | юрист | `customer/05-lawyer.md` |

> **Важно.** В v1.3 нет API/UI «Добавить участника». Заявка на нового
> человека идет суперадминистратору. Не создавайте участника прямым
> `INSERT` и не выдавайте ему глобальный токен.

## 5. TLS и reverse proxy

Наружу публикуйте только HTTPS. PostgreSQL не должен быть доступен из
интернета: в compose у него нет опубликованного порта.

Пример nginx:

```nginx
server {
    listen 443 ssl;
    server_name partner.example;
    ssl_certificate     /etc/letsencrypt/live/partner.example/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/partner.example/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }
}
```

Проверка:

```bash
curl -fsS https://partner.example/healthz
curl -fsS https://partner.example/metrics -o /dev/null -w "%{http_code}\n"
```

Второй запрос без токена должен вернуть `401` или `503`, но не `200`.

## 6. Токены и роли

`PARTNER_TENANT_TOKENS` — JSON-карта. Пример без реальных значений:

```text
PARTNER_TENANT_TOKENS={"<director-token>":{"tenant_id":"fonii","role":"director"},"<dev1-token>":{"tenant_id":"fonii","role":"participant","participant_id":"dev1"},"<lawyer-token>":{"tenant_id":"fonii","role":"lawyer"}}
```

| Роль | Обязательные поля | Что может |
|---|---|---|
| `director` | `tenant_id` | сводка, флаги, споры, ставки, оценка, снапшоты |
| `participant` | `tenant_id`, `participant_id` | только свои сессии, дни, споры, уведомления |
| `lawyer` | `tenant_id` | юрмодуль, гейты, шаблоны, снапшоты |
| admin | глобальный токен | все tenant |

Проверка:

```bash
curl -fsS -H "Authorization: Bearer <director-token>" \
  "https://partner.example/v1/status/summary?project_id=partner"
curl -sS -o /dev/null -w "%{http_code}\n" \
  -H "Authorization: Bearer <dev1-token>" \
  "https://partner.example/v1/status/summary?project_id=partner"
```

Ожидаемо: director — `200`; participant — `403 role_denied`.

> **Важно.** Если заданы только tenant-токены, а `PARTNER_METRICS_TOKEN`
> пуст, `/v1/metrics` закрыт (`503`). Это защита от утечки агрегатов
> между tenant.

## 7. SMTP и webhook

Заполните в `.env`:

```text
PARTNER_SMTP_HOST=smtp.example.local
PARTNER_SMTP_PORT=587
PARTNER_SMTP_FROM=partner@example.local
PARTNER_SMTP_TO=director@example.local
PARTNER_SMTP_USER=<логин>
PARTNER_SMTP_PASSWORD=<пароль>
PARTNER_SMTP_STARTTLS=1
PARTNER_WEBHOOK_URL=
PARTNER_NOTIFY_TIMEOUT=10
```

Проверка после закрытия тестового дня:

```bash
curl -fsS -H "Authorization: Bearer $PARTNER_API_TOKEN" \
  "https://partner.example/v1/notifications?status=failed"
docker compose -f deploy/docker-compose.yml logs server | tail -50
```

Ожидаемо: `failed` пусто или содержит понятную ошибку SMTP. Доставка не
влияет на расчеты: дайджест — витрина.

## 8. Коннекторы GitHub / Forgejo / Gitea

1. Задайте общий секрет `PARTNER_CONNECTOR_SECRET` или карту
   `PARTNER_CONNECTOR_SECRETS` (JSON `project_id → secret`).
2. URL вебхука:
   - `https://partner.example/v1/connectors/github/webhook`
   - `https://partner.example/v1/connectors/forgejo/webhook`
   - `https://partner.example/v1/connectors/gitea/webhook`
3. Проверьте доставку в интерфейсе платформы и журнал:
   `GET /v1/connectors/events`.
4. Backfill: `POST /v1/connectors/{forge}/import`.

Без секрета вебхук возвращает `503` — это не ошибка установки.

## 9. Ежедневная эксплуатация

| Проверка | Команда | Норма |
|---|---|---|
| Сервер жив | `curl -fsS https://partner.example/healthz` | `{"status":"ok"}` |
| Метрики | `curl -H "Authorization: Bearer $PARTNER_METRICS_TOKEN" https://partner.example/v1/metrics` | см. ниже |
| Планировщик | `docker compose -f deploy/docker-compose.yml logs server | grep dayclose` | закрытие после 00:00 |
| Очередь | `partner_digest_pending`, `partner_digest_failed` | 0 после 10:00 |
| Backup | `ls -lt deploy/backups/` | дамп младше 26 ч |
| Диск | `df -h` | > 20% свободно |

Пороговые значения:

| Метрика | Алерт | Действие |
|---|---|---|
| `partner_heartbeats_last_hour` | 0 в рабочие часы > 30 мин | §11.2 |
| `partner_day_close_delay_seconds` | > 900 | §11.2 |
| `partner_days_open_overdue` | > 0 | §11.2 |
| `partner_digest_failed` | > 0 | §11.3 |
| `partner_digest_pending` | > 0 после 10:00 | §11.3 |

> **Важно.** `backup.sh` копирует PostgreSQL и `legal.yaml`, но не PDF
> юрмодуля. Задайте `PARTNER_LEGAL_DOCS_DIR=/srv/legal-docs`, смонтируйте
> каталог в `server` и включите его в файловый backup. Иначе PDF останутся
> внутри контейнера и пропадут при пересоздании.

## 10. Обновление и откат

### Обновление

```bash
cd /opt/partner
deploy/scripts/upgrade.sh 1.3.1
```

Скрипт выполняет: backup → `alembic upgrade` → перезапуск → `/v1/healthz`.
Если миграция не прошла, сервер не перезапускается.

### Откат

```bash
cd /opt/partner
deploy/scripts/rollback.sh 1.3.0
```

Схема откатывается только по явному решению. Закрытые дни неизменны;
откат данных — это восстановление из дампа, а не «ручной UPDATE».

> **Важно.** Не выполняйте `docker compose pull && up -d` без backup.
> Сначала `upgrade.sh`, потом проверка `partner_days_open_overdue=0`.

## 11. Диагностика

### 11.1 Сервер не поднимается

1. `docker compose -f deploy/docker-compose.yml ps` — `db` здоров?
2. `docker compose -f deploy/docker-compose.yml logs migrate` — миграции?
3. `docker compose -f deploy/docker-compose.yml logs server` — БД/порт?
4. Если миграция сломалась — `rollback.sh`, не перезапускайте по кругу.

### 11.2 Нет heartbeat или дни не закрываются

1. `/healthz` — если не ok, §11.1.
2. Токен разработчика: 401 в логах? Ротирован?
3. Сеть до сервера, часовой пояс, устройство.
4. Ручное закрытие: `docker compose -f deploy/docker-compose.yml run --rm dayclose`
   (идемпотентно); точечно — `--date 2026-11-12`.
5. `partner_days_open_overdue > 0` — повторить закрытие.

### 11.3 Нет писем

1. `GET /v1/notifications?status=failed` — канал и `last_error`.
2. SMTP: хост, порт, логин/пароль, `STARTTLS`.
3. Webhook: доступность URL с хоста.
4. Перезапуск `server` запускает `retry_pending`.
5. Доставка не влияет на расчеты.

### 11.4 Backup failed

1. `deploy/backups/backup.log` — причина.
2. `pg_dump`/`pg_restore --list` — права, место, диск.
3. `docker compose -f deploy/docker-compose.yml exec backup /srv/scripts/backup.sh once`.
4. Не считать backup успешным без `gzip -t` и `pg_restore --list`.

### 11.5 Лицензия expired / invalid

1. `curl -fsS https://partner.example/v1/license`.
2. Запросить у суперадминистратора новый ключ.
3. Заменить `PARTNER_LICENSE_KEY`/`PARTNER_LICENSE_SECRET` в `.env`.
4. `docker compose -f deploy/docker-compose.yml up -d server`.
5. Чтение данных работает и без лицензии; закрытие дня — нет.

### 11.6 Диск или БД

1. `df -h`, `docker system df`.
2. Не удаляйте `db-data` и `deploy/backups` вручную.
3. При потере VM — `docs/07-ops/runbook.md` §4.6 и restore.

## 12. Чек-лист администратора

- [ ] `.env` заполнен, права 600, секреты не в git.
- [ ] `migrate` = Exit 0, `server` = healthy.
- [ ] `/healthz` и `/v1/license` отвечают.
- [ ] TLS работает, наружу открыт только HTTPS.
- [ ] Tenant-токены и роли проверены; participant без `participant_id` закрыт.
- [ ] SMTP/webhook проверены.
- [ ] Коннектор подключен, вебхук не 503.
- [ ] Backup снят, `restore_check.sh` пройден, офсайт-копия есть.
- [ ] `upgrade.sh` и `rollback.sh` отработаны на тестовом стенде.
- [ ] Метрики и алерты настроены.
- [ ] Вендорские файлы не попали в клиентский архив.

## 13. Кому позвонить

| Ситуация | Кому |
|---|---|
| Сервер, TLS, токены, backup | администратор клиента (вы) |
| Лицензия, релиз, авария | поддержка вендора |
| Ставка, оценка, спор | директор |
| Юридический вопрос | юрист клиента |
| Сверка начислений | бухгалтер клиента |

## История изменений

| Версия | Дата | Изменение |
|---|---|---|
| 1.0 | 2026-11-30 | Установка, TLS, токены, SMTP, backup, обновления, диагностика для v1.3 |
