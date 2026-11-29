"""Тесты Ed25519-подписи устройств (ADR-0026 вариант B, ADR-0027 §5).

Сценарии:
- D-01  регистрация: сервер получает публичный ключ, секрет не хранится
- D-02  heartbeat с корректной подписью Ed25519 — принимается
- D-03  неверная подпись → 403 device_signature_invalid + инцидент в аудит
- D-04  неизвестное/отозванное устройство → 403 device_invalid
- D-05  PARTNER_REQUIRE_DEVICE_SIGN=1: неподписанный heartbeat → 422
- D-06  подпись без устройства (только X-Partner-Sign) → 422
- D-07  в БД нет HMAC-секрета; битый публичный ключ → 422
"""
from __future__ import annotations

from partner_cli.signing import generate_keypair, sign_heartbeat
from partner_server import models
from partner_server.config import settings
from conftest import moscow_local


def _payload(seq=0):
    return {
        "event_id": f"e{seq}",
        "session_id": "s1",
        "seq": seq,
        "cls": "active_human",
        "start_utc": moscow_local(0),
        "end_utc": moscow_local(2),
        "received_at_utc": moscow_local(2),
    }


def _sign(private_hex: str, p: dict) -> str:
    return sign_heartbeat(
        private_hex,
        p["event_id"],
        p["session_id"],
        p["seq"],
        p["start_utc"],
        p["end_utc"],
    )


def _register(client, label="ноутбук dev1"):
    private_hex, public_hex = generate_keypair()
    r = client.post(
        "/v1/devices",
        json={"participant_id": "dev1", "public_key": public_hex, "label": label},
    )
    assert r.status_code == 201, r.text
    return r.json(), private_hex, public_hex


# --- D-01 ----------------------------------------------------------------


def test_register_device_stores_only_public_key(client, factory):
    device, _private, public_hex = _register(client)
    assert "secret" not in device
    assert device["participant_id"] == "dev1"
    lst = client.get("/v1/devices", params={"participant_id": "dev1"}).json()
    assert len(lst) == 1
    assert "secret" not in lst[0]
    assert lst[0]["status"] == "active"
    with factory() as s:
        row = s.get(models.Device, device["device_id"])
        assert row.public_key == public_hex
        assert "secret" not in {c.name for c in models.Device.__table__.columns}


# --- D-02 ----------------------------------------------------------------


def test_signed_heartbeat_accepted(client):
    device, private_hex, _public = _register(client)
    p = _payload()
    r = client.post(
        "/v1/heartbeats",
        json=p,
        headers={
            "X-Partner-Device": device["device_id"],
            "X-Partner-Sign": _sign(private_hex, p),
        },
    )
    assert r.status_code == 200, r.text


# --- D-03 ----------------------------------------------------------------


def test_wrong_signature_rejected(client, factory):
    device, _private, _public = _register(client)
    other_private, _other_public = generate_keypair()
    p = _payload()
    r = client.post(
        "/v1/heartbeats",
        json=p,
        headers={
            "X-Partner-Device": device["device_id"],
            "X-Partner-Sign": _sign(other_private, p),
        },
    )
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "device_signature_invalid"
    with factory() as s:
        codes = [row.action for row in s.query(models.AuditLog).all()]
        assert "incident.device_signature_invalid" in codes


# --- D-04 ----------------------------------------------------------------


def test_unknown_and_revoked_device(client, factory):
    p = _payload()
    r = client.post(
        "/v1/heartbeats",
        json=p,
        headers={"X-Partner-Device": "dev-nope", "X-Partner-Sign": "1" * 128},
    )
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "device_invalid"

    device, private_hex, _public = _register(client)
    assert client.post(f"/v1/devices/{device['device_id']}/revoke").status_code == 200
    r = client.post(
        "/v1/heartbeats",
        json=_payload(seq=1),
        headers={
            "X-Partner-Device": device["device_id"],
            "X-Partner-Sign": _sign(private_hex, _payload(seq=1)),
        },
    )
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "device_invalid"


# --- D-05 ----------------------------------------------------------------


def test_required_sign_mode_rejects_unsigned(client, factory):
    saved = settings.require_device_sign
    object.__setattr__(settings, "require_device_sign", True)
    try:
        r = client.post("/v1/heartbeats", json=_payload())
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "device_signature_required"
    finally:
        object.__setattr__(settings, "require_device_sign", saved)


# --- D-06 ----------------------------------------------------------------


def test_sign_without_device_id_rejected(client):
    r = client.post("/v1/heartbeats", json=_payload(), headers={"X-Partner-Sign": "a" * 128})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "device_signature_required"


# --- D-07 ----------------------------------------------------------------


def test_invalid_public_key_rejected(client):
    r = client.post(
        "/v1/devices",
        json={"participant_id": "dev1", "public_key": "z" * 64, "label": "x"},
    )
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "bad_public_key"
