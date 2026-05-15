"""
Простой Redis-based rate limiter (fixed-window).

Закрывает:
 - Спам OTP-кодов на /send-code (по email и по IP).
 - Спам сообщений на POST /messages (по user_id).

Использование:
    await check_rate_limit("otp:email:user@example.com", limit=3, window=300)

При превышении бросает HTTPException 429 с понятным TTL.
"""
from fastapi import HTTPException

from .redis_client import redis_client


async def check_rate_limit(key: str, limit: int, window: int) -> int:
    """
    Инкрементит счётчик [key]; если > [limit] за [window] секунд — 429.
    Возвращает текущее значение счётчика (после инкремента).
    """
    full_key = f"rl:{key}"
    pipe = redis_client.pipeline()
    pipe.incr(full_key)
    pipe.expire(full_key, window)
    current, _ = await pipe.execute()
    current = int(current)
    if current > limit:
        ttl = await redis_client.ttl(full_key)
        raise HTTPException(
            status_code=429,
            detail=f"Слишком много запросов. Попробуйте через {max(ttl, 1)} сек.",
        )
    return current


def client_ip(headers, fallback: str = "0.0.0.0") -> str:
    """
    Достаёт IP клиента, уважая X-Forwarded-For (за nginx). Без него
    rate-limit по IP легко обойти, выставляя любой адрес в прокси.
    """
    xff = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For")
    if xff:
        return xff.split(",")[0].strip()
    real = headers.get("x-real-ip") or headers.get("X-Real-IP")
    return real or fallback
