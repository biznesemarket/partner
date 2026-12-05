"""Доставка уведомлений (M6.3): очередь + каналы + повтор при недоставке.

Каналы (development-plan.md §6.3, порядок фиксирован):
- agent_chat — основной: доставка в чат агента; в embedded-режиме текст
  попадает в журнал уведомлений и печатается CLI-командой `partner digest`;
- email — fallback: SMTP; включается, только если задан PARTNER_SMTP_HOST;
- webhook — мессенджеры: HTTP POST JSON на PARTNER_WEBHOOK_URL.

Канал считается «не настроенным» (пропускается), а не «отказавшим»:
недоставка — это ошибка активной попытки. После notify_max_attempts
неудачных попыток уведомление переводится в failed и попадает в метрику
ошибок доставки (M8.4).

Хук on_day_closed вызывается из service.close_day — дайджест дня
ставится в очередь сразу после закрытия (development-plan.md §6.1).
"""
from __future__ import annotations

import json
import logging
import pathlib
import smtplib
import urllib.request
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .config import settings

log = logging.getLogger("partner.notify")

SENT = "sent"
PENDING = "pending"
FAILED = "failed"

# Одноразовые ссылки (приглашение, сброс пароля) не должны попадать в
# agent_chat/webhook или в журнал: только email, а при повторной доставке
# такие уведомления считаются истекшими и обезвреживаются.
SECRET_KINDS = frozenset({"auth_invitation", "auth_password_reset"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def queue(
    sess: Session,
    *,
    kind: str,
    recipient: str,
    payload: dict,
    text: str | None = None,
    tenant_id: str | None = None,
    project_id: str | None = None,
    attachment_path: str | None = None,
    attachment_name: str | None = None,
) -> str:
    """Поставить уведомление в очередь (status=pending). Возвращает id."""
    notification_id = f"ntf-{uuid.uuid4().hex[:12]}"
    sess.add(
        models.Notification(
            notification_id=notification_id,
            tenant_id=tenant_id,
            project_id=project_id,
            kind=kind,
            recipient=recipient,
            status=PENDING,
            payload_json=payload,
            text=text,
            attachment_path=attachment_path,
            attachment_name=attachment_name,
            created_at=_now(),
        )
    )
    sess.commit()
    return notification_id


# ---------- каналы ----------


def _send_agent_chat(sess: Session, n: models.Notification) -> None:
    """Основной канал: чат агента.

    Всегда пишет в журнал сервера. Если задан PARTNER_AGENT_CHAT_URL,
    дополнительно отправляет JSON в адаптер чата (мост IDE/мессенджера);
    ошибка адаптера — ошибка активной попытки, включается fallback.
    """
    log.info("дайджест [%s] для %s:\n%s", n.kind, n.recipient, n.text or "")
    if not settings.agent_chat_url:
        return
    body = json.dumps(
        {
            "notification_id": n.notification_id,
            "kind": n.kind,
            "recipient": n.recipient,
            "text": n.text,
            "payload": n.payload_json,
            "tenant_id": n.tenant_id,
            "project_id": n.project_id,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if settings.agent_chat_token:
        headers["Authorization"] = f"Bearer {settings.agent_chat_token}"
    req = urllib.request.Request(
        settings.agent_chat_url,
        data=body,
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=settings.notify_timeout) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"agent_chat вернул {resp.status}")


def _send_email(sess: Session, n: models.Notification) -> None:
    if not settings.smtp_host:
        raise RuntimeError("SMTP не настроен (PARTNER_SMTP_HOST пуст)")
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = settings.smtp_to or n.recipient
    msg["Subject"] = f"Партнер: {n.kind} для {n.recipient}"
    msg.set_content(n.text or json.dumps(n.payload_json, ensure_ascii=False))
    if n.attachment_path:
        try:
            data = pathlib.Path(n.attachment_path).read_bytes()
        except OSError as err:
            raise RuntimeError(f"вложение недоступно: {err}") from err
        name = n.attachment_name or pathlib.Path(n.attachment_path).name
        msg.add_attachment(
            data, maintype="application", subtype="pdf", filename=name
        )
    with smtplib.SMTP(
        settings.smtp_host, settings.smtp_port, timeout=settings.notify_timeout
    ) as smtp:
        if settings.smtp_starttls:
            smtp.starttls()
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(msg)


def _send_webhook(sess: Session, n: models.Notification) -> None:
    if not settings.webhook_url:
        raise RuntimeError("webhook не настроен (PARTNER_WEBHOOK_URL пуст)")
    body = json.dumps(
        {
            "kind": n.kind,
            "recipient": n.recipient,
            "text": n.text,
            "payload": n.payload_json,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        settings.webhook_url,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=settings.notify_timeout) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"webhook вернул {resp.status}")


_SENDERS = {
    "agent_chat": _send_agent_chat,
    "email": _send_email,
    "webhook": _send_webhook,
}


def _channel_configured(channel: str) -> bool:
    if channel == "agent_chat":
        return True  # журнал сервера доступен всегда; URL — опциональный push
    if channel == "email":
        return bool(settings.smtp_host)
    if channel == "webhook":
        return bool(settings.webhook_url)
    return False


def deliver(
    sess: Session,
    n: models.Notification,
    *,
    channels: tuple[str, ...] | None = None,
) -> bool:
    """Одна попытка доставки по цепочке каналов. True — доставлено.

    Не настроенный канал пропускается; ошибка активного канала учитывается
    в attempts/last_error. Исчерпание попыток → failed.
    `channels` позволяет принудительно выбрать канал (например, email
    для юридического PDF, минуя agent_chat).
    """
    if n.kind in SECRET_KINDS:
        # Сырой одноразовый токен уходит только почтой: никогда в журнал
        # agent_chat и не во внешний webhook.
        channels = ("email",)
    n.attempts = (n.attempts or 0) + 1
    error: str | None = None
    for channel in channels or settings.notify_channels:
        if not _channel_configured(channel):
            continue
        try:
            _SENDERS[channel](sess, n)
            n.status = SENT
            n.channel = channel
            n.sent_at = _now()
            n.last_error = None
            sess.commit()
            return True
        except Exception as err:  # noqa: BLE001 — ошибка канала не роняет прием
            error = f"{channel}: {err}"
            log.warning("канал %s не доставил %s: %s", channel, n.notification_id, err)
    n.last_error = error or "нет настроенных каналов доставки"
    if n.attempts >= settings.notify_max_attempts:
        n.status = FAILED
    sess.commit()
    return False


def retry_pending(
    sess: Session,
    *,
    tenant_id: str | None = None,
    project_id: str | None = None,
) -> dict:
    """Повтор недоставленных уведомлений (вызывается планировщиком и при старте).

    tenant_id/project_id сужают область: планировщик вызывает функцию для
    каждого проекта, и без фильтра одно и то же уведомление получало бы
    notify_max_attempts неудачных попыток за один цикл по всем проектам.
    """
    stmt = select(models.Notification).where(models.Notification.status == PENDING)
    if tenant_id:
        stmt = stmt.where(models.Notification.tenant_id == tenant_id)
    if project_id:
        stmt = stmt.where(models.Notification.project_id == project_id)
    rows = sess.scalars(stmt.order_by(models.Notification.created_at)).all()
    sent = 0
    for n in rows:
        if n.kind in SECRET_KINDS:
            # Токен уже мог попасть в БД до падения процесса. Повторная
            # доставка недопустима (утечка в журнал/вебхук): помечаем
            # уведомление истекшим и стираем сырой текст. Приглашение
            # остается pending — администратор может пригласить заново.
            n.status = FAILED
            n.text = None
            n.payload_json = {"delivered": False, "expired": True}
            n.last_error = "secret notification expired before delivery"
            continue
        if deliver(sess, n):
            sent += 1
    sess.commit()
    return {"pending": len(rows), "sent": sent}


def on_day_closed(
    sess: Session, project: models.Project, participant_id: str, date_iso: str, text: str, payload: dict
) -> str:
    """Хук после закрытия дня: дайджест дня только в очередь (M6.1).

    SMTP/webhook не вызываются в пути закрытия дня: сетевой канал не должен
    задерживать фиксацию начисления. Доставку выполняет retry_pending —
    фоновой задачей API, планировщиком или при старте сервера.
    """
    return queue(
        sess,
        kind="day_digest",
        recipient=participant_id,
        payload=payload,
        text=text,
        tenant_id=project.tenant_id,
        project_id=project.project_id,
    )


def dispatch_monthly(sess: Session, project: models.Project, month: str) -> list[str]:
    """Месячные дайджесты всем участникам с закрытыми днями месяца (M6.2)."""
    from . import digest  # локальный импорт

    ids: list[str] = []
    participant_ids = sorted(
        {
            pid
            for (pid,) in sess.execute(
                select(models.DayRecord.participant_id).where(
                    models.DayRecord.date.like(f"{month}%"),
                    models.DayRecord.project_id == project.project_id,
                )
            )
        }
    )
    existing = {
        (n.recipient, (n.payload_json or {}).get("month"))
        for n in sess.scalars(
            select(models.Notification)
            .where(models.Notification.kind == "month_digest")
            .where(models.Notification.project_id == project.project_id)
        ).all()
    }
    for pid in participant_ids:
        # Планировщик может проснуться несколько раз 1-го числа (несколько
        # проектов/поясов, рестарт): месячный дайджест за месяц — один раз.
        if (pid, month) in existing:
            continue
        try:
            md = digest.month_digest(sess, project, pid, month)
        except digest.DigestError:
            continue
        notification_id = queue(
            sess,
            kind="month_digest",
            recipient=pid,
            payload=md,
            text=digest.render_month_digest(md),
            tenant_id=project.tenant_id,
            project_id=project.project_id,
        )
        deliver(sess, sess.get(models.Notification, notification_id))
        ids.append(notification_id)
    return ids
