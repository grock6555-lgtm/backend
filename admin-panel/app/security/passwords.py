from __future__ import annotations

import base64
import hashlib
import hmac
import logging

import bcrypt

from ..config import settings

logger = logging.getLogger(__name__)

HASH_PREFIX = "bcrypt-sha256$"
MIN_BCRYPT_ROUNDS = 12
MAX_BCRYPT_ROUNDS = 16


def _rounds() -> int:
    configured = int(getattr(settings, "ADMIN_PASSWORD_BCRYPT_ROUNDS", 13))
    return max(MIN_BCRYPT_ROUNDS, min(configured, MAX_BCRYPT_ROUNDS))


def _pepper() -> bytes:
    pepper = (
        getattr(settings, "ADMIN_PASSWORD_HASH_PEPPER", "")
        or settings.ADMIN_SECRET_KEY
    )
    return pepper.encode("utf-8")


def _bcrypt_input(password: str) -> bytes:
    digest = hmac.new(
        _pepper(),
        password.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest)


def hash_password(plain: str) -> str:
    if not plain:
        raise ValueError("Password must not be empty")
    hashed = bcrypt.hashpw(_bcrypt_input(plain), bcrypt.gensalt(rounds=_rounds()))
    return f"{HASH_PREFIX}{hashed.decode('utf-8')}"


def verify_password(plain: str, hashed: str) -> bool:
    if not plain or not hashed:
        return False
    try:
        if hashed.startswith(HASH_PREFIX):
            bcrypt_hash = hashed[len(HASH_PREFIX):].encode("utf-8")
            return bcrypt.checkpw(_bcrypt_input(plain), bcrypt_hash)

        # Existing admin accounts have raw bcrypt hashes.
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception as exc:
        logger.warning("Admin password hash verification failed: %s", exc)
        return False


def password_needs_rehash(hashed: str) -> bool:
    if not hashed or not hashed.startswith(HASH_PREFIX):
        return True
    bcrypt_hash = hashed[len(HASH_PREFIX):]
    parts = bcrypt_hash.split("$")
    try:
        current_rounds = int(parts[2])
    except (IndexError, ValueError):
        return True
    return current_rounds < _rounds()
