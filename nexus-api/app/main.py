import os
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

# Sentry поднимаем ДО создания FastAPI, чтобы он перехватил
# и события lifespan'а тоже. Если SENTRY_DSN не задан — просто
# не инициализируется, никаких сетевых вызовов.
_sentry_dsn = os.getenv("SENTRY_DSN", "").strip()
if _sentry_dsn:
    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    sentry_sdk.init(
        dsn=_sentry_dsn,
        environment=os.getenv("SENTRY_ENV", "production"),
        # 10% трасс хватит для observability без раздувания бюджета.
        traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE", "0.1")),
        send_default_pii=False,
        integrations=[
            FastApiIntegration(),
            StarletteIntegration(),
        ],
    )

from .database import engine, Base
from .utils.redis_client import ping_redis
from .api import (
    users, messages, chats, ws, auth,
    contacts, reactions, stickers, calls, invites, files, prekeys, search,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────
# 🚀 Lifespan: startup / shutdown
# ─────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── Startup ───────────────────────────────────────────────
    logger.info("Starting Nexus API...")

    # Создаём таблицы только если включён legacy-режим (для dev-сред,
    # когда не хочется руками применять Alembic). В проде запускайте
    # `alembic upgrade head` отдельным шагом перед стартом приложения.
    if os.getenv("LEGACY_AUTO_CREATE", "true").lower() in {"1", "true", "yes"}:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("Database tables ready (legacy create_all)")
    else:
        logger.info("Skipping create_all — ожидается alembic upgrade head")

    # Inline ALTER TABLE удалены — теперь живут в alembic/versions/.
    # См. alembic/versions/0002_runtime_alters.py.

    # Проверяем Redis
    redis_ok = await ping_redis()
    logger.info(f"Redis: {'OK' if redis_ok else 'UNAVAILABLE'}")

    # Папки для загрузок
    os.makedirs("/uploads/avatars", exist_ok=True)
    os.makedirs("/uploads/media", exist_ok=True)

    yield

    # ── Shutdown ──────────────────────────────────────────────
    logger.info("Shutting down Nexus API...")
    await engine.dispose()


# ─────────────────────────────────────────────────────────────────
# 🏗️ Приложение
# ─────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Nexus Chat API",
    version="1.0.0",
    description="Backend for Nexus Messenger",
    lifespan=lifespan,
)

# ── CORS ──────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],          # В проде заменить на конкретные домены через ALLOWED_ORIGINS
    allow_credentials=False,      # credentials=True несовместимо с allow_origins=["*"]
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Статика ───────────────────────────────────────────────────────
app.mount("/static", StaticFiles(directory="/uploads"), name="static")

# ── Роутеры ───────────────────────────────────────────────────────
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(chats.router)
app.include_router(messages.router)
app.include_router(contacts.router)
app.include_router(reactions.router)
app.include_router(stickers.router)
app.include_router(calls.router)
app.include_router(invites.router)
app.include_router(files.router)
app.include_router(prekeys.router)
app.include_router(search.router)
app.include_router(ws.router)     # ← WebSocket всегда последним


# ── Health check ──────────────────────────────────────────────────
@app.get("/health", tags=["system"])
async def health():
    redis_ok = await ping_redis()
    return {
        "status": "ok",
        "redis": "ok" if redis_ok else "unavailable",
    }
