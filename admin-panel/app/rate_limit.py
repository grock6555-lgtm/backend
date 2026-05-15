"""
Redis-based rate limiter (fixed-window). Используется на /login.

Поведение при недоступности Redis: **fail-open** — пропускаем запрос
с warning'ом в лог. Альтернатива (fail-closed) полностью отрубила бы
вход в админку при любом сбое Redis, что плохо для recovery в инциденте.
Account-уровневый lockout (5 неудачных попыток / 30 мин) у нас работает
независимо от Redis — это и есть защитный пояс при отвалившемся лимитере.
"""
import logging

from fastapi import HTTPException, status

from .redis_client import redis_client


logger = logging.getLogger(__name__)


async def check_rate_limit(scope: str, key: str, *, limit: int, window: int) -> int:
    full_key = f"rl_admin:{scope}:{key}"
    try:
        pipe = redis_client.pipeline()
        pipe.incr(full_key)
        pipe.expire(full_key, window)
        current, _ = await pipe.execute()
    except Exception as e:
        # Redis отвалился — пропускаем (fail-open). Account lockout
        # по-прежнему ловит брутфорс на уровне БД.
        logger.warning("rate_limit fail-open (%s): %s", scope, e)
        return 0

    current = int(current)
    if current > limit:
        try:
            ttl = await redis_client.ttl(full_key)
        except Exception:
            ttl = window
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Слишком много попыток. Попробуйте через {max(ttl, 1)} сек."
            ),
        )
    return current


async def reset_rate_limit(scope: str, key: str) -> None:
    """Сбросить счётчик (например, на успешный логин)."""
    try:
        await redis_client.delete(f"rl_admin:{scope}:{key}")
    except Exception as e:
        logger.warning("rate_limit reset failed (%s): %s", scope, e)
