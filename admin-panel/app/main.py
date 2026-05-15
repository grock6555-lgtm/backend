"""
Nexus admin-panel — отдельное FastAPI-приложение для модерации.

Запуск (через docker-compose из корня проекта):
    docker compose up -d admin-panel nginx-admin

Завести админов (по одному на каждого человека):
    docker compose exec admin-panel \\
        python -m app.scripts.create_admin <username> <password>

Куда зайти:
    http://localhost:8090         — прямой (только loopback хоста)
    https://<wireguard_ip>:8443   — через nginx-admin (см. README)

Безопасность:
 - 2FA TOTP обязателен для всех админов.
 - Account-lock на 5 неудачных попыток / 30 мин.
 - IP-rate-limit на /login через Redis.
 - HTTPS-обёртка nginx-admin с self-signed/Let's Encrypt cert.
 - Все действия — в admin_audit_log с admin_id + IP.
"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .db import engine
from .middleware import (
    SecurityHeadersMiddleware,
    SlidingSessionMiddleware,
    TrustedProxyMiddleware,
)
from .redis_client import ping_redis
from .routers import audit, auth, chats, dashboard, setup_2fa, users
from .schema_guard import ensure_admin_schema
from .templating import templates


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Создаём свои таблицы + дополняем недостающие колонки в admins.
    # Это нужно когда поднимаем новую версию admin-panel над уже
    # существующей БД (после прошлого деплоя без 2FA-колонок).
    try:
        await ensure_admin_schema(engine)
    except Exception as e:
        # На пустой БД nexus-api может ещё не успеть подняться и
        # поставить расширения (gen_random_uuid). Логируем и идём
        # дальше — следующий рестарт долечит.
        logger.error("schema_guard failed: %s", e)

    redis_ok = await ping_redis()
    logger.info("admin-panel ready | redis=%s", "ok" if redis_ok else "UNAVAILABLE")
    yield
    await engine.dispose()


app = FastAPI(
    title="Nexus Admin Panel",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

# Порядок middleware важен: сначала trusted proxy (он подменяет
# request.client.host), потом security-headers (добавляет к ответу).
# Starlette применяет в reverse order (последний add — самый внешний
# на запросе), поэтому добавляем security первым.
app.add_middleware(SlidingSessionMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(TrustedProxyMiddleware, trusted_proxies=settings.trusted_proxies_list)

app.mount("/static", StaticFiles(directory="app/static"), name="static")

app.include_router(auth.router)
app.include_router(setup_2fa.router)
app.include_router(dashboard.router)
app.include_router(users.router)
app.include_router(chats.router)
app.include_router(audit.router)


@app.exception_handler(HTTPException)
async def http_exc_handler(request: Request, exc: HTTPException):
    # require_admin кидает 303 на /login — возвращаем как redirect.
    if exc.status_code == status.HTTP_303_SEE_OTHER and "Location" in (exc.headers or {}):
        return RedirectResponse(exc.headers["Location"], status_code=303)
    return HTMLResponse(
        templates.get_template("error.html").render(
            {"request": request, "status": exc.status_code, "detail": exc.detail},
        ),
        status_code=exc.status_code,
    )


@app.get("/health")
async def health():
    return {"status": "ok"}
