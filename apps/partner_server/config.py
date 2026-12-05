"""Конфигурация сервера через переменные окружения (07-ops/installation.md §переменные).

Все секреты — только через env; дефолты пригодны для локального запуска и тестов.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    db_url: str = "sqlite:///./data/partner_server.db"
    # Пустой токен = demo-режим без авторизации (только для local); в prod задавать обязательно
    api_token: str = ""
    # Отдельный Bearer-токен для /v1/metrics (least privilege для Prometheus).
    # Пусто — принимается PARTNER_API_TOKEN; если заданы только tenant-токены,
    # метрики закрыты до настройки PARTNER_METRICS_TOKEN.
    metrics_token: str = ""
    # Планировщик закрытия дня 00:00 (ADR-0017): 1 — включен при старте uvicorn
    scheduler_enabled: bool = False
    # Грейс приема опоздавших событий в часах (time-accounting.md §7, T-08/T-09)
    grace_hours: float = 24.0
    # Только для тестовых стендов: доверять received_at_utc из запроса.
    # В production время приема — серверное (time-accounting §3, threat-model T-4):
    # иначе клиент подставляет «свежее» время и обходит late_rejected.
    trust_client_received_at: bool = False
    # Часовой пояс закрытия дня по умолчанию (переопределяется политикой проекта)
    close_tz: str = "Europe/Moscow"
    # M6.3 каналы доставки дайджестов. Порядок: агент-чат (основной),
    # email (fallback), webhook (мессенджеры). Канал включается, только
    # если задан его адрес; agent_chat всегда доступен через журнал/CLI.
    notify_channels: tuple[str, ...] = ("agent_chat", "email", "webhook")
    # B-03: транспорт agent_chat. Пусто — встроенный журнал/CLI; URL —
    # HTTP POST в адаптер чата агента (мост IDE/мессенджера).
    agent_chat_url: str = ""
    agent_chat_token: str = ""
    webhook_url: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_from: str = "partner@example.local"
    smtp_to: str = ""
    # SMTP AUTH и STARTTLS: user/password пусты — сервер без аутентификации
    # (только для локального relay); в production задавайте оба.
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    # Таймаут HTTP/SMTP-доставки, секунд: не блокировать close_day дольше
    notify_timeout: float = 10.0
    # Число попыток доставки до перевода в failed
    notify_max_attempts: int = 3
    # M6.4 окно спора дня в календарных днях (time-accounting.md §спор)
    dispute_window_days: int = 3
    # M7 юридический модуль: файл состояния (legal.enabled + гейты G-01…G-09).
    # Редактируется юристом; в git клиента НЕ попадает (legal-module.md §6).
    legal_file: str = "legal.yaml"
    # Куда складывать сгенерированные PDF (не в git; входит в backup)
    legal_docs_dir: str = "data/legal-docs"
    # Фаза 4: срок действия отправленного договора и интервал напоминания, дней
    contract_ttl_days: int = 14
    contract_remind_days: int = 3
    # Максимальный размер загружаемого подписанного PDF, МБ
    contract_signed_max_mb: int = 10
    # M9.1 лицензирование закрытой подписки (ADR-0018). Ключ и секрет выдаются
    # при оформлении подписки; REQUIRED=1 для боевых установок (поставляется
    # в deploy/.env с REQUIRED=1). Пустой ключ при REQUIRED=0 — demo-режим.
    license_key: str = ""
    license_secret: str = ""
    license_required: bool = False
    # Грейс-период после истечения срока ключа, дней (работа с предупреждением)
    license_grace_days: int = 14
    # M9 (threat-model §4): требовать подпись устройства на каждом heartbeat.
    # 0 — подпись проверяется, если передана; 1 — неподписанные батчи отклоняются.
    require_device_sign: bool = False
    # v1.1 коннекторы: общий секрет вебхука и карта project_id → secret в JSON.
    # Секрет обязателен (connectors.md §5); пустой → webhook 503.
    connector_secret: str = ""
    connector_secrets_json: str = ""
    # v1.2 tenant/RBAC: карта токен → tenant (строка) или
    # {"tenant_id": ..., "role": ...}. Пусто — legacy-режим одного
    # PARTNER_API_TOKEN (глобальный admin).
    tenant_tokens_json: str = ""
    # Ролевые кабинеты (Фаза 1): cookie-сессии, CSRF, приглашения.
    # TTL сессии — 30 дней; Secure=1 обязателен за HTTPS (production).
    session_ttl_hours: int = 720
    cookie_secure: bool = False
    # Доверять X-Forwarded-For: включать только за доверенным reverse-proxy.
    trust_proxy_headers: bool = False
    # Публичный адрес для ссылок в письмах/уведомлениях (сброс пароля).
    # Пусто — ссылка в уведомлении относительная (/app/password/reset?...).
    public_base_url: str = ""
    invitation_ttl_days: int = 7
    reset_ttl_minutes: int = 60
    auth_password_min_length: int = 8
    # Лимит неудачных входов: после N попыток за окно — 429 до истечения окна.
    auth_login_attempts: int = 10
    auth_login_window_seconds: int = 300
    # Первый суперадмин: создается при старте, если пользователя еще нет.
    # Пустые значения — bootstrap выключен (обычный режим).
    bootstrap_email: str = ""
    bootstrap_password: str = ""
    bootstrap_name: str = "Владелец"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_url=os.getenv("PARTNER_DB_URL", cls.db_url),
            api_token=os.getenv("PARTNER_API_TOKEN", ""),
            metrics_token=os.getenv("PARTNER_METRICS_TOKEN", ""),
            scheduler_enabled=os.getenv("PARTNER_SCHEDULER", "0") == "1",
            grace_hours=float(os.getenv("PARTNER_GRACE_HOURS", "24")),
            trust_client_received_at=os.getenv("PARTNER_TRUST_CLIENT_RECEIVED_AT", "0")
            == "1",
            close_tz=os.getenv("PARTNER_CLOSE_TZ", cls.close_tz),
            agent_chat_url=os.getenv("PARTNER_AGENT_CHAT_URL", ""),
            agent_chat_token=os.getenv("PARTNER_AGENT_CHAT_TOKEN", ""),
            webhook_url=os.getenv("PARTNER_WEBHOOK_URL", ""),
            smtp_host=os.getenv("PARTNER_SMTP_HOST", ""),
            smtp_port=int(os.getenv("PARTNER_SMTP_PORT", "587")),
            smtp_from=os.getenv("PARTNER_SMTP_FROM", cls.smtp_from),
            smtp_to=os.getenv("PARTNER_SMTP_TO", ""),
            smtp_user=os.getenv("PARTNER_SMTP_USER", ""),
            smtp_password=os.getenv("PARTNER_SMTP_PASSWORD", ""),
            smtp_starttls=os.getenv("PARTNER_SMTP_STARTTLS", "1") == "1",
            notify_timeout=float(os.getenv("PARTNER_NOTIFY_TIMEOUT", "10")),
            notify_max_attempts=int(os.getenv("PARTNER_NOTIFY_ATTEMPTS", "3")),
            dispute_window_days=int(os.getenv("PARTNER_DISPUTE_DAYS", "3")),
            legal_file=os.getenv("PARTNER_LEGAL_FILE", cls.legal_file),
            legal_docs_dir=os.getenv("PARTNER_LEGAL_DOCS_DIR", cls.legal_docs_dir),
            contract_ttl_days=int(os.getenv("PARTNER_CONTRACT_TTL_DAYS", "14")),
            contract_remind_days=int(os.getenv("PARTNER_CONTRACT_REMIND_DAYS", "3")),
            contract_signed_max_mb=int(
                os.getenv("PARTNER_CONTRACT_SIGNED_MAX_MB", "10")
            ),
            license_key=os.getenv("PARTNER_LICENSE_KEY", ""),
            license_secret=os.getenv("PARTNER_LICENSE_SECRET", ""),
            license_required=os.getenv("PARTNER_LICENSE_REQUIRED", "0") == "1",
            license_grace_days=int(os.getenv("PARTNER_LICENSE_GRACE_DAYS", "14")),
            require_device_sign=os.getenv("PARTNER_REQUIRE_DEVICE_SIGN", "0") == "1",
            connector_secret=os.getenv("PARTNER_CONNECTOR_SECRET", ""),
            connector_secrets_json=os.getenv("PARTNER_CONNECTOR_SECRETS", ""),
            tenant_tokens_json=os.getenv("PARTNER_TENANT_TOKENS", ""),
            session_ttl_hours=int(os.getenv("PARTNER_SESSION_TTL_HOURS", "720")),
            cookie_secure=os.getenv("PARTNER_COOKIE_SECURE", "0") == "1",
            trust_proxy_headers=os.getenv("PARTNER_TRUST_PROXY", "0") == "1",
            public_base_url=os.getenv("PARTNER_PUBLIC_BASE_URL", ""),
            invitation_ttl_days=int(os.getenv("PARTNER_INVITATION_TTL_DAYS", "7")),
            reset_ttl_minutes=int(os.getenv("PARTNER_RESET_TTL_MINUTES", "60")),
            auth_password_min_length=int(
                os.getenv("PARTNER_AUTH_PASSWORD_MIN_LENGTH", "8")
            ),
            auth_login_attempts=int(os.getenv("PARTNER_AUTH_LOGIN_ATTEMPTS", "10")),
            auth_login_window_seconds=int(
                os.getenv("PARTNER_AUTH_LOGIN_WINDOW_SECONDS", "300")
            ),
            bootstrap_email=os.getenv("PARTNER_BOOTSTRAP_EMAIL", ""),
            bootstrap_password=os.getenv("PARTNER_BOOTSTRAP_PASSWORD", ""),
            bootstrap_name=os.getenv("PARTNER_BOOTSTRAP_NAME", "Владелец"),
        )


settings = Settings.from_env()
