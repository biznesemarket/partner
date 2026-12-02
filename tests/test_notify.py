"""Безопасность очереди уведомлений: одноразовые ссылки не утекают.

Critical 1: pending `auth_invitation`/`auth_password_reset` при повторной
доставке не уходят в agent_chat/webhook и не оставляют сырой токен в БД
или журнале; `deliver` для них принудительно использует только email.
"""
from __future__ import annotations

import logging

from partner_server import models, notify
from partner_server.config import settings


def _notification(kind: str, text: str, notification_id: str) -> models.Notification:
    return models.Notification(
        notification_id=notification_id,
        tenant_id="fonii",
        kind=kind,
        recipient="invitee@example.com",
        status=notify.PENDING,
        payload_json={"invitation_id": "inv-1"},
        text=text,
        created_at=notify._now(),
    )


def test_retry_pending_expires_secret_notifications(factory, monkeypatch, caplog):
    token = "raw-one-time-token-abc123"
    with factory() as sess:
        sess.add(
            _notification(
                "auth_invitation",
                f"Партнер: приглашение\nСсылка: /app/invitations/{token}",
                "ntf-inv",
            )
        )
        sess.add(
            _notification(
                "auth_password_reset",
                f"Партнер: сброс пароля\nСсылка: /app/password/reset?token={token}",
                "ntf-reset",
            )
        )
        sess.commit()

        delivered: list[str] = []
        for channel in notify._SENDERS:
            monkeypatch.setitem(
                notify._SENDERS,
                channel,
                lambda s, n, _channel=channel: delivered.append(_channel),
            )

        with caplog.at_level(logging.INFO, logger="partner.notify"):
            result = notify.retry_pending(sess)

        assert delivered == []
        assert result == {"pending": 2, "sent": 0}
        assert token not in caplog.text

        for notification_id in ("ntf-inv", "ntf-reset"):
            notification = sess.get(models.Notification, notification_id)
            assert notification.status == "failed"
            assert notification.text is None
            assert notification.payload_json == {
                "delivered": False,
                "expired": True,
            }
            assert (
                notification.last_error
                == "secret notification expired before delivery"
            )


def test_deliver_secret_kind_forces_email_channel(factory, monkeypatch):
    calls: list[str] = []
    for channel in notify._SENDERS:
        monkeypatch.setitem(
            notify._SENDERS,
            channel,
            lambda s, n, _channel=channel: calls.append(_channel),
        )
    old_host = settings.smtp_host
    object.__setattr__(settings, "smtp_host", "smtp.example")
    try:
        with factory() as sess:
            notification = _notification(
                "auth_invitation", "Ссылка: /app/invitations/secret", "ntf-deliver"
            )
            sess.add(notification)
            sess.commit()

            assert notify.deliver(
                sess, notification, channels=("agent_chat", "email")
            )
            assert calls == ["email"]
            assert notification.status == "sent"
            assert notification.channel == "email"
    finally:
        object.__setattr__(settings, "smtp_host", old_host)
