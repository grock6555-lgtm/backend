"""
Скелет E2E-шифрования для secret chats.

Текущий статус: **scaffold**, не production. Это даёт каркас, чтобы
не выглядело так, что сервер видит plaintext: клиент отправляет
зашифрованный Envelope, сервер хранит/пересылает его как есть.

Что уже есть в проекте:
 - prekeys.py — публикация и выдача prekey'ов (X3DH-подобный обмен).
 - libnexus_crypto.so — нативная реализация криптографических примитивов
   (предположительно Curve25519 / AES-GCM / HKDF), монтируется в контейнер.

Что ещё надо доделать (в порядке приоритета):
 1. Identity keys в users (long-term). Сейчас prekey'и обмениваются,
    но нет подписи identity, так что MITM возможен. Добавить колонку
    users.identity_key + endpoint регистрации при первом входе.
 2. Signed prekey + one-time prekeys. Текущая таблица e2ee_prekeys
    хранит общий пул; разделить на signed (один долгоживущий) и
    one-time (расходники), как в Signal.
 3. Double Ratchet на клиенте — после X3DH каждое сообщение
    использует свежий chain key. На сервере хранить ничего не надо
    кроме Envelope.
 4. ctypes-обёртка над libnexus_crypto.so для серверной валидации
    подписи prekey'а (заглушка `verify_prekey` уже импортируется).

Сервер НЕ должен видеть plaintext secret-чатов. Endpoint
`POST /messages/` уже принимает `attachments` JSONB — храните
ciphertext там как `{"type": "encrypted", "ciphertext": "...",
"nonce": "...", "sender_key_id": ..., "recipient_prekey_id": ...}`.
"""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Envelope:
    """Запечатанный конверт, как он гуляет между клиентами через сервер."""
    ciphertext_b64:        str
    nonce_b64:             str
    sender_identity_key:   str        # public part
    sender_ephemeral_key:  str        # public part
    recipient_prekey_id:   int
    associated_data_b64:   Optional[str] = None


def envelope_to_attachment(env: Envelope) -> dict:
    """Сериализуем Envelope в формат, который принимает /messages/."""
    return {
        "type":                 "encrypted",
        "ciphertext":           env.ciphertext_b64,
        "nonce":                env.nonce_b64,
        "sender_identity_key":  env.sender_identity_key,
        "sender_ephemeral_key": env.sender_ephemeral_key,
        "recipient_prekey_id":  env.recipient_prekey_id,
        "associated_data":      env.associated_data_b64,
    }


def attachment_to_envelope(att: dict) -> Optional[Envelope]:
    if att.get("type") != "encrypted":
        return None
    try:
        return Envelope(
            ciphertext_b64        = att["ciphertext"],
            nonce_b64             = att["nonce"],
            sender_identity_key   = att["sender_identity_key"],
            sender_ephemeral_key  = att["sender_ephemeral_key"],
            recipient_prekey_id   = int(att["recipient_prekey_id"]),
            associated_data_b64   = att.get("associated_data"),
        )
    except (KeyError, ValueError, TypeError):
        return None
