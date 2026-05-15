"""
Smoke-тест rate-limiter'а: тот же ключ за окном даёт 429.

Запуск (из nexus-api/):
    REDIS_HOST=localhost REDIS_PASSWORD=... pytest tests/

Тест опирается на реальный Redis — мы используем тот же
[redis_client], что и прод. Без Redis тест skip'нется.
"""
import asyncio
import os
import uuid

import pytest

from app.utils.rate_limit import check_rate_limit
from app.utils.redis_client import redis_client
from fastapi import HTTPException

pytestmark = pytest.mark.asyncio(loop_scope="session")

async def test_rate_limit_blocks_after_limit():
    if not await _redis_alive():
        pytest.skip("Redis недоступен — пропускаем")

    key = f"test:{uuid.uuid4()}"
    # Лимит 3 — четвёртый должен упасть.
    for _ in range(3):
        await check_rate_limit(key, limit=3, window=10)

    with pytest.raises(HTTPException) as exc_info:
        await check_rate_limit(key, limit=3, window=10)
    assert exc_info.value.status_code == 429


async def test_rate_limit_separate_keys_independent():
    if not await _redis_alive():
        pytest.skip("Redis недоступен — пропускаем")

    a = f"test:{uuid.uuid4()}"
    b = f"test:{uuid.uuid4()}"
    # Истратили лимит на a — b всё ещё свободен.
    for _ in range(3):
        await check_rate_limit(a, limit=3, window=10)
    # b независим — должно пройти.
    await check_rate_limit(b, limit=3, window=10)


async def _redis_alive() -> bool:
    try:
        return bool(await redis_client.ping())
    except Exception:
        return False
