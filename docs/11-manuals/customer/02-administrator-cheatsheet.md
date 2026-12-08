# Администратор: шпаргалка

| Поле | Значение |
|---|---|
| Версия | 1.0 |
| Дата | 2026-11-30 |
| Аудитория | администратор клиента |
| Статус | approved |
| Формат | одна страница A4 |

## 5 команд

| Задача | Команда |
|---|---|
| Запустить | `docker compose -f deploy/docker-compose.yml up -d` |
| Статус | `docker compose -f deploy/docker-compose.yml ps` |
| Health | `curl -fsS https://partner.example/healthz` |
| Backup сейчас | `docker compose -f deploy/docker-compose.yml exec backup /srv/scripts/backup.sh once` |
| Обновить | `deploy/scripts/upgrade.sh 1.3.1` |

## 5 проверок

| Проверка | Ожидание |
|---|---|
| `curl /v1/license` | `active` или `grace` |
| `restore_check.sh` | «РЕПЕТИЦИЯ ВОССТАНОВЛЕНИЯ ПРОЙДЕНА» |
| `partner_days_open_overdue` | `0` |
| `partner_digest_failed` | `0` |
| дамп в `deploy/backups/` | младше 26 ч |

## 5 цифр

| Параметр | Значение |
|---|---|
| Версия | 1.3.0 |
| Порт сервера | `8080` внутри, `127.0.0.1:8080` снаружи |
| Грейс событий | 24 ч |
| Окно спора | 3 суток |
| Грейс лицензии | 14 дней |

## 5 ошибок

1. Опубликовать PostgreSQL в интернет.
2. Оставить `PARTNER_API_TOKEN` пустым в боевом контуре.
3. Выдать разработчику глобальный admin-токен.
4. Запустить `upgrade.sh` без backup.
5. Забыть `PARTNER_METRICS_TOKEN` при tenant-токенах.

## Контакты

| Вопрос | Кому |
|---|---|
| Сервер, TLS, backup | администратор клиента |
| Лицензия, релиз | поддержка вендора |
| Ставка, оценка, спор | директор |
| Юридический вопрос | юрист клиента |

> **Важно.** `.env`, токены и `legal.yaml` не коммитятся. Наружу — только
> HTTPS. Закрытые дни не правятся руками.
