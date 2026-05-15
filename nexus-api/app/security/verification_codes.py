from __future__ import annotations

import hmac

from .token_hashing import secure_digest

HASH_PREFIX = "hmac-sha256:"


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _normalize_code(code: str) -> str:
    return code.strip()


def hash_verification_code(email: str, code: str) -> str:
    payload = f"{_normalize_email(email)}:{_normalize_code(code)}"
    return f"{HASH_PREFIX}{secure_digest(payload, namespace='verification-code')}"


def verify_verification_code(email: str, code: str, stored: str | None) -> bool:
    if not stored:
        return False

    stored_clean = stored.strip()
    if stored_clean.startswith(HASH_PREFIX):
        expected = hash_verification_code(email, code)
        return hmac.compare_digest(stored_clean, expected)

    # Legacy Redis values were plain codes. Keep verification during rollout so
    # users do not lose a code generated before deploy.
    legacy = _normalize_code(code)
    return hmac.compare_digest(stored_clean, legacy)


def generate_numeric_code(length: int = 6) -> str:
    import secrets

    if length < 4:
        raise ValueError("Code length must be at least 4")
    start = 10 ** (length - 1)
    span = 9 * start
    return str(start + secrets.randbelow(span))
