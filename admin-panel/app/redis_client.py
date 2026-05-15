"""Async Redis-клиент для admin-panel.

Используется для:
 - rate-limit на /login по IP;
 - можно расширить под кэш статистики, если на проде запросы count(*)
   станут заметны.

Конфиг — те же DB_*/REDIS_* переменные, что и у nexus-api: единый
Redis-инстанс на весь стек.
"""
import redis.asyncio as redis

from .config import settings


redis_client = redis.Redis(
    host=settings.REDIS_HOST,
    port=settings.REDIS_PORT,
    password=settings.REDIS_PASSWORD,
    decode_responses=True,
    socket_connect_timeout=5,
    socket_timeout=5,
    retry_on_timeout=True,
)


async def ping_redis() -> bool:
    try:
        return await redis_client.ping()
    except Exception:
        return False
