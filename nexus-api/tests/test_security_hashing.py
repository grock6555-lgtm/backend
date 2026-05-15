import bcrypt

from app.security.passwords import (
    HASH_PREFIX,
    hash_password,
    password_needs_rehash,
    verify_password,
)
from app.security.token_hashing import redis_cache_key, secure_digest
from app.security.verification_codes import (
    HASH_PREFIX as CODE_HASH_PREFIX,
    hash_verification_code,
    verify_verification_code,
)


def test_password_hash_roundtrip_uses_new_scheme():
    hashed = hash_password("correct horse battery staple")

    assert hashed.startswith(HASH_PREFIX)
    assert verify_password("correct horse battery staple", hashed)
    assert not verify_password("wrong", hashed)
    assert not password_needs_rehash(hashed)


def test_password_verifier_accepts_legacy_bcrypt():
    legacy = bcrypt.hashpw(b"legacy-password", bcrypt.gensalt(rounds=12)).decode()

    assert verify_password("legacy-password", legacy)
    assert not verify_password("wrong", legacy)
    assert password_needs_rehash(legacy)


def test_verification_code_hashing_is_email_bound_and_legacy_compatible():
    stored = hash_verification_code("User@Example.com", "123456")

    assert stored.startswith(CODE_HASH_PREFIX)
    assert verify_verification_code("user@example.com", "123456", stored)
    assert not verify_verification_code("other@example.com", "123456", stored)
    assert not verify_verification_code("user@example.com", "000000", stored)
    assert verify_verification_code("user@example.com", "123456", "123456")


def test_token_cache_key_is_hmac_namespaced():
    token = "jwt-like-token"

    assert redis_cache_key("blacklist", token).startswith("blacklist:")
    assert secure_digest(token, namespace="blacklist") != secure_digest(
        token,
        namespace="other",
    )

