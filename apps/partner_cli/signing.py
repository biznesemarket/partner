"""Каноническая строка и Ed25519-подпись heartbeat (agent-kit ↔ сервер).

Контракт ADR-0026 вариант B / ADR-0027 §5: устройство генерирует пару
Ed25519, приватный ключ остается у агента, сервер получает только публичный.
Подпись — Ed25519 над строкой
``event_id|session_id|seq|start_utc|end_utc``.
HMAC-секрет устройства в БД не хранится; fallback на HMAC запрещен.
"""
from __future__ import annotations

import os
import pathlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)


def canonical_heartbeat_line(
    event_id: str,
    session_id: str,
    seq: int,
    start_utc: str,
    end_utc: str,
) -> str:
    """Строка подписи ровно в порядке контракта agent-kit §4."""
    return f"{event_id}|{session_id}|{seq}|{start_utc}|{end_utc}"


def generate_keypair() -> tuple[str, str]:
    """Новая пара Ed25519: (private_hex, public_hex)."""
    private = Ed25519PrivateKey.generate()
    private_hex = private.private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption()
    ).hex()
    public_hex = private.public_key().public_bytes(
        Encoding.Raw, PublicFormat.Raw
    ).hex()
    return private_hex, public_hex


def public_key_from_private(private_hex: str) -> str:
    private = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_hex))
    return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def sign_heartbeat(
    private_hex: str,
    event_id: str,
    session_id: str,
    seq: int,
    start_utc: str,
    end_utc: str,
) -> str:
    """hex Ed25519-подписи события; private_hex — 32-байтовый seed в hex."""
    line = canonical_heartbeat_line(event_id, session_id, seq, start_utc, end_utc)
    private = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(private_hex))
    return private.sign(line.encode("utf-8")).hex()


def verify_heartbeat(
    public_hex: str,
    signature_hex: str,
    event_id: str,
    session_id: str,
    seq: int,
    start_utc: str,
    end_utc: str,
) -> bool:
    """Проверить подпись публичным ключом; любая ошибка формата — False."""
    try:
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_hex))
        signature = bytes.fromhex(signature_hex)
        line = canonical_heartbeat_line(
            event_id, session_id, seq, start_utc, end_utc
        )
        public.verify(signature, line.encode("utf-8"))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def write_private_key(path: pathlib.Path, private_hex: str) -> pathlib.Path:
    """Записать приватный ключ агента в файл 0600 (best effort на Windows)."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(private_hex.strip() + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def read_private_key(path: pathlib.Path) -> str | None:
    try:
        value = path.expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None
