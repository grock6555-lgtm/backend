import bcrypt
from uuid import UUID
from datetime import datetime, timedelta, timezone
from jose import JWTError, jwt
from fastapi import HTTPException, Depends, WebSocket
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from .config import settings
from .database import get_db
from .models import User
from .services.blacklist_client import is_token_blacklisted

security = HTTPBearer()


# ─────────────────────────────────────────────────────────────────
# 🔐 Хэширование паролей
# ─────────────────────────────────────────────────────────────────

def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))


# ─────────────────────────────────────────────────────────────────
# 🎟️ JWT токены
# ─────────────────────────────────────────────────────────────────

def create_access_token(data: dict, expires_delta: timedelta = None) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + (
        expires_delta or timedelta(minutes=settings.JWT_EXPIRE_MINUTES)
    )
    to_encode.update({"exp": expire, "type": "access"})
    return jwt.encode(to_encode, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def create_refresh_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(days=settings.JWT_REFRESH_EXPIRE_DAYS)
    to_encode.update({"exp": expire, "type": "refresh"})
    return jwt.encode(to_encode, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    """Декодирует токен. Бросает JWTError при невалидном токене."""
    return jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])


# ─────────────────────────────────────────────────────────────────
# 👤 Получение текущего пользователя (HTTP)
# ─────────────────────────────────────────────────────────────────

async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> User:
    token = credentials.credentials
    return await _resolve_user_from_token(token, db)


# ─────────────────────────────────────────────────────────────────
# 👤 Получение текущего пользователя (WebSocket)
# ─────────────────────────────────────────────────────────────────

async def get_current_user_ws(
    websocket: WebSocket,
    token: str,
    db: AsyncSession,
) -> User | None:
    """
    Проверяет токен для WebSocket.
    Возвращает User или None при любой ошибке.
    НЕ вызывает websocket.close() — это делает вызывающий код.
    """
    try:
        return await _resolve_user_from_token(token, db)
    except HTTPException:
        return None


# ─────────────────────────────────────────────────────────────────
# 🔧 Внутренняя логика
# ─────────────────────────────────────────────────────────────────

async def _resolve_user_from_token(token: str, db: AsyncSession) -> User:
    """Общая логика валидации токена и получения пользователя."""

    # 1. Проверка blacklist
    if await is_token_blacklisted(token):
        raise HTTPException(status_code=401, detail="Token revoked")

    # 2. Декодирование JWT
    try:
        payload = decode_token(token)
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

    # 3. Проверка полей
    user_id: str = payload.get("sub")
    if not user_id or payload.get("type") != "access":
        raise HTTPException(status_code=401, detail="Invalid token payload")

    # 4. Парсинг UUID
    try:
        uuid_id = UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid user id format")

    # 5. Поиск пользователя в БД
    result = await db.execute(
        select(User).where(
            User.id == uuid_id,
            User.deleted_at.is_(None),
        )
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=401, detail="User not found")

    return user