"""
Аутентификация и сессии для admin-panel.

Модель сессии:
 - **pre_session** (короткоживущая, 2 мин): после правильного пароля,
   до подтверждения TOTP. Не даёт доступ ни к чему кроме /login/2fa.
 - **full_session** (sliding, 30 мин): после успешного TOTP. Даёт доступ
   ко всем admin-эндпоинтам.

Куки разные (`SESSION_COOKIE` и `PRESESSION_COOKIE`), их нельзя
перепутать или использовать одна вместо другой.

CSRF: при выпуске full-session генерим csrf-токен, кладём и в cookie,
и в шаблоны как hidden-input. Любой POST/DELETE проверяет совпадение.

Lockout: после N подряд неудач пароля или TOTP — записываем `locked_until`
в БД. Пока залочен, на любом /login возвращаем 423 «Locked» с
понятным TTL.
"""
from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException, Request, status
from itsdangerous import BadSignature, TimestampSigner
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .models import Admin
from .security.passwords import hash_password, password_needs_rehash, verify_password


logger = logging.getLogger(__name__)

SESSION_COOKIE    = "nexus_admin_session"
PRESESSION_COOKIE = "nexus_admin_pre"

# samesite=lax — рабочий компромисс. С `strict` некоторые браузеры
# не отправляют cookie при 303-редиректе после POST, и юзер уходит в
# петлю «ввёл код → редирект → нет сессии → /login». Lax шлёт cookie
# на безопасные top-level навигации (включая GET после 303), и наша
# CSRF-защита в формах остаётся валидной (csrf_token в hidden-поле).
COOKIE_SAMESITE = "lax"

_signer = TimestampSigner(settings.ADMIN_SECRET_KEY)


def cookie_secure(request: Request) -> bool:
    """
    Возвращает значение secure-флага для cookie с учётом схемы запроса.
    `ADMIN_COOKIE_SECURE=auto` (дефолт) — сам определяет по HTTPS;
    `true`/`false` — принудительно. Подробности в config.py.
    """
    mode = (settings.ADMIN_COOKIE_SECURE or "auto").lower()
    if mode == "true":
        return True
    if mode == "false":
        return False
    # auto: HTTPS напрямую или через TLS-обёртку (X-Forwarded-Proto).
    if request.url.scheme == "https":
        return True
    if request.headers.get("x-forwarded-proto", "").lower() == "https":
        return True
    return False


# ─────────────────────────────────────────────────────────────────
# Сессии — кодирование/декодирование подписанных cookies
# ─────────────────────────────────────────────────────────────────
def _encode(payload: str) -> str:
    return _signer.sign(payload.encode()).decode()


def _decode(raw: str, max_age: int) -> Optional[str]:
    try:
        return _signer.unsign(raw.encode(), max_age=max_age).decode()
    except (BadSignature, Exception):
        return None


def issue_full_session(admin_id: str) -> tuple[str, str]:
    """Полная сессия после TOTP. Возвращаем (cookie, csrf)."""
    csrf = secrets.token_urlsafe(32)
    return _encode(f"full|{admin_id}|{csrf}"), csrf


def issue_pre_session(admin_id: str) -> str:
    """Короткая сессия после пароля, до TOTP."""
    return _encode(f"pre|{admin_id}|{secrets.token_urlsafe(16)}")


def read_full_session(request: Request) -> Optional[dict]:
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw:
        return None
    decoded = _decode(raw, max_age=settings.ADMIN_SESSION_MINUTES * 60)
    if not decoded:
        return None
    parts = decoded.split("|", 2)
    if len(parts) != 3 or parts[0] != "full":
        return None
    return {"id": parts[1], "csrf": parts[2]}


def read_pre_session(request: Request) -> Optional[str]:
    raw = request.cookies.get(PRESESSION_COOKIE)
    if not raw:
        return None
    decoded = _decode(raw, max_age=settings.ADMIN_PRESESSION_SECONDS)
    if not decoded:
        return None
    parts = decoded.split("|", 2)
    if len(parts) != 3 or parts[0] != "pre":
        return None
    return parts[1]  # admin_id


# ─────────────────────────────────────────────────────────────────
# Зависимости для роутеров
# ─────────────────────────────────────────────────────────────────
def require_admin(request: Request) -> dict:
    me = read_full_session(request)
    if not me:
        # 303 → /login с Location-хедером ловится exception-handler'ом
        # в main.py и превращается в RedirectResponse.
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/login"},
        )
    return me


def check_csrf(request: Request, posted_token: str) -> None:
    me = read_full_session(request)
    if not me:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not posted_token or not secrets.compare_digest(me["csrf"], posted_token):
        raise HTTPException(status_code=403, detail="CSRF token mismatch")


def client_ip(request: Request) -> str:
    """
    После TrustedProxyMiddleware request.client.host уже содержит
    реальный IP клиента. На случай отсутствия middleware — fallback.
    """
    if request.client:
        return request.client.host
    return "0.0.0.0"


# ─────────────────────────────────────────────────────────────────
# Account-уровень брутфорс-защиты
# ─────────────────────────────────────────────────────────────────
def is_locked(admin: Admin) -> Optional[int]:
    """Если аккаунт залочен — возвращаем сколько секунд осталось.
    Иначе None."""
    if not admin.locked_until:
        return None
    now = datetime.now(timezone.utc)
    remain = (admin.locked_until - now).total_seconds()
    if remain <= 0:
        return None
    return int(remain)


async def register_login_failure(db: AsyncSession, admin: Admin) -> None:
    """Инкрементим счётчик; если превысил порог — лочим аккаунт."""
    admin.failed_login_count = (admin.failed_login_count or 0) + 1
    if admin.failed_login_count >= settings.ADMIN_FAILS_BEFORE_LOCK:
        admin.locked_until = datetime.now(timezone.utc) + timedelta(
            minutes=settings.ADMIN_LOCK_MINUTES,
        )
        # Сбрасываем счётчик: следующий цикл начинает заново
        # после разблокировки.
        admin.failed_login_count = 0
    await db.commit()


async def register_login_success(db: AsyncSession, admin: Admin, ip: str) -> None:
    admin.failed_login_count = 0
    admin.locked_until = None
    admin.last_login_at = datetime.now(timezone.utc)
    admin.last_login_ip = ip
    await db.commit()


async def find_admin_by_username(db: AsyncSession, username: str) -> Optional[Admin]:
    res = await db.execute(
        select(Admin).where(Admin.username == username.strip().lower())
    )
    return res.scalar_one_or_none()
