from __future__ import annotations

import hashlib
import hmac

from ..config import settings


def _key() -> bytes:
    secret = getattr(settings, "SECURITY_HASH_PEPPER", "") or settings.JWT_SECRET
    return secret.encode("utf-8")


def secure_digest(value: str, *, namespace: str) -> str:
    msg = f"{namespace}\0{value}".encode("utf-8")
    return hmac.new(_key(), msg, hashlib.sha256).hexdigest()


def redis_cache_key(prefix: str, value: str) -> str:
    return f"{prefix}:{secure_digest(value, namespace=prefix)}"

