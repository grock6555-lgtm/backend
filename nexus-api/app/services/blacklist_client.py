import logging

import httpx

from ..config import settings
from ..security.token_hashing import redis_cache_key
from ..utils.redis_client import redis_client

logger = logging.getLogger(__name__)

BLACKLIST_TTL = 60  # кэш в Redis на 60 секунд


def _cache_key(token: str) -> str:
    return redis_cache_key("blacklist", token)


async def is_token_blacklisted(token: str) -> bool:
    """
    Проверяет токен:
    1. Сначала в Redis-кэше (быстро)
    2. Если нет — запрашивает blacklist-service (HTTP)
    3. Результат кэшируется в Redis
    Если сервис недоступен — возвращает False (не блокируем пользователя).
    """
    cache_key = _cache_key(token)

    try:
        cached = await redis_client.get(cache_key)
        if cached is not None:
            return cached == "1"
    except Exception as e:
        logger.warning(f"[Blacklist] Redis check failed: {e}")

    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            resp = await client.get(
                f"{settings.BLACKLIST_SERVICE_URL}/check",
                params={"token": token},
            )
            is_blacklisted = resp.status_code == 200 and resp.json().get("blacklisted", False)

            # Кэшируем результат
            try:
                await redis_client.set(cache_key, "1" if is_blacklisted else "0", ex=BLACKLIST_TTL)
            except Exception:
                pass

            return is_blacklisted

    except Exception as e:
        logger.warning(f"[Blacklist] Service unavailable: {e}")
        return False  # fail-open: не блокируем при недоступности сервиса


async def revoke_token(token: str):
    """Добавить токен в blacklist через сервис + сразу в Redis-кэш."""
    cache_key = _cache_key(token)
    try:
        await redis_client.set(cache_key, "1", ex=BLACKLIST_TTL)
    except Exception:
        pass

    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(
                f"{settings.BLACKLIST_SERVICE_URL}/revoke",
                json={"token": token},
            )
    except Exception as e:
        logger.warning(f"[Blacklist] revoke failed: {e}")
