import os
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from .database import engine, Base
from .utils.redis_client import ping_redis
from .api import (
    users, messages, chats, ws, auth,
    contacts, reactions, stickers, calls, invites, files, prekeys,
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

    # Создаём таблицы (если не существуют)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Добавляем недостающие колонки в уже существующих БД (idempotent)
    migrations = [
        "ALTER TABLE chats ADD COLUMN IF NOT EXISTS is_archived BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE e2ee_prekeys ADD COLUMN IF NOT EXISTS signature TEXT",
    ]
    async with engine.begin() as conn:
        for sql in migrations:
            try:
                await conn.execute(text(sql))
            except Exception as e:
                logger.warning(f"Migration skipped: {e}")

    logger.info("Database tables ready")

    # Проверяем Redis
    redis_ok = await ping_redis()
    logger.info(f"Redis: {'OK' if redis_ok else 'UNAVAILABLE'}")

    # Папка для загрузок
    os.makedirs("/uploads/avatars", exist_ok=True)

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
app.include_router(ws.router)     # ← WebSocket всегда последним


# ── Health check ──────────────────────────────────────────────────
@app.get("/health", tags=["system"])
async def health():
    redis_ok = await ping_redis()
    return {
        "status": "ok",
        "redis": "ok" if redis_ok else "unavailable",
    }