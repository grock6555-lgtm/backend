from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from jose import jwt
from uuid import UUID
import os
import asyncio
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import timedelta
from typing import Optional
from pydantic import BaseModel, EmailStr, Field

from ..database import get_db
from ..models import User
from ..config import settings
from ..utils.redis_client import redis_client
from ..services.kafka_logger import log_event
from ..auth import create_access_token, create_refresh_token
from ..security.verification_codes import (
    generate_numeric_code,
    hash_verification_code,
    verify_verification_code,
)
from ..security.token_hashing import secure_digest
from ..utils.rate_limit import check_rate_limit, client_ip as get_client_ip

router = APIRouter(tags=["authentication"])

# ========== Схемы ==========
class SendCodeRequest(BaseModel):
    email: EmailStr
    is_login: bool = False

class CodeVerifyRequest(BaseModel):
    email: EmailStr
    code: str

class SetProfileRequest(BaseModel):
    temp_token: str
    username: str = Field(
        ..., min_length=4, max_length=20, pattern=r'^[a-zA-Z0-9_]+$'
    )
    display_name: str = Field(..., min_length=1, max_length=100)
    avatar_url: Optional[str] = None

# ========== Redis ==========
async def store_code(email: str, code: str):
    await redis_client.setex(
        f"reg_code:{email}",
        settings.VERIFICATION_CODE_TTL_SECONDS,
        hash_verification_code(email, code),
    )

async def get_code_hash(email: str) -> str | None:
    return await redis_client.get(f"reg_code:{email}")

async def verify_stored_code(email: str, code: str) -> bool:
    stored_hash = await get_code_hash(email)
    return verify_verification_code(email, code, stored_hash)

async def delete_code(email: str):
    await redis_client.delete(f"reg_code:{email}")

def _rate_key(scope: str, value: str) -> str:
    digest = secure_digest(value, namespace=f"auth:{scope}")[:32]
    return f"auth:{scope}:{digest}"

async def _limit_send_code(email: str, request: Request) -> None:
    ip = get_client_ip(
        request.headers,
        request.client.host if request.client else "0.0.0.0",
    )
    window = settings.AUTH_CODE_SEND_WINDOW_SECONDS
    await check_rate_limit(
        _rate_key("send-email", email),
        limit=settings.AUTH_CODE_SEND_EMAIL_LIMIT,
        window=window,
    )
    await check_rate_limit(
        _rate_key("send-ip", ip),
        limit=settings.AUTH_CODE_SEND_IP_LIMIT,
        window=window,
    )

async def _limit_verify_code(email: str, request: Request) -> None:
    ip = get_client_ip(
        request.headers,
        request.client.host if request.client else "0.0.0.0",
    )
    window = settings.AUTH_CODE_VERIFY_WINDOW_SECONDS
    await check_rate_limit(
        _rate_key("verify-email", email),
        limit=settings.AUTH_CODE_VERIFY_EMAIL_LIMIT,
        window=window,
    )
    await check_rate_limit(
        _rate_key("verify-ip", ip),
        limit=settings.AUTH_CODE_VERIFY_IP_LIMIT,
        window=window,
    )

# ========== Email (стандартный smtplib через asyncio) ==========
def _send_email_sync(to_email: str, code: str):
    """Синхронная отправка — запускается в отдельном потоке."""
    smtp_host     = os.getenv("SMTP_HOST")
    smtp_port     = int(os.getenv("SMTP_PORT", 587))
    smtp_user     = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    email_from    = os.getenv("EMAIL_FROM")

    if not all([smtp_host, smtp_user, smtp_password, email_from]):
        print(f"[EMAIL] SMTP не настроен. Код для {to_email}: {code}")
        return

    msg = MIMEMultipart()
    msg["From"]    = email_from
    msg["To"]      = to_email
    msg["Subject"] = "Nexus Chat — код подтверждения"
    msg.attach(MIMEText(f"Ваш код: {code}\nДействует 5 минут.", "plain"))

    with smtplib.SMTP(smtp_host, smtp_port) as server:
        server.ehlo()
        server.starttls()
        server.login(smtp_user, smtp_password)
        server.sendmail(email_from, to_email, msg.as_string())

    print(f"[EMAIL] Отправлено на {to_email}")

async def send_email(email: str, code: str):
    """Запускаем синхронный SMTP в thread pool, чтобы не блокировать event loop."""
    try:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, _send_email_sync, email, code)
    except Exception as e:
        print(f"[EMAIL] Ошибка: {e}")
        print(f"[CODE] Для {email}: {code}")

# ========== Эндпоинты ==========

@router.post("/send-code")
async def send_verification_code(
    req: SendCodeRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    email = req.email.lower().strip()
    await _limit_send_code(email, request)

    result = await db.execute(select(User).where(User.email == email))
    existing_user = result.scalar_one_or_none()

    if req.is_login:
        # Вход: пользователь ДОЛЖЕН существовать
        if not existing_user:
            raise HTTPException(status_code=404, detail="Пользователь с таким email не найден")
        if existing_user.deleted_at is not None:
            raise HTTPException(status_code=403, detail="Аккаунт заблокирован")
    else:
        # Регистрация: если уже есть username — аккаунт завершён
        if existing_user and existing_user.username is not None:
            raise HTTPException(status_code=409, detail="Email уже зарегистрирован")

    code = generate_numeric_code()
    await store_code(email, code)
    await send_email(email, code)
    await log_event({"event": "code_sent", "email": email, "is_login": req.is_login})

    return {"status": "code_sent", "ttl": settings.VERIFICATION_CODE_TTL_SECONDS}


@router.post("/verify-code")
async def verify_code(
    req: CodeVerifyRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    email  = req.email.lower().strip()
    await _limit_verify_code(email, request)

    if not await verify_stored_code(email, req.code):
        raise HTTPException(status_code=400, detail="Неверный или истекший код")

    await delete_code(email)

    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()

    if not user:
        user = User(
            email=email,
            is_verified=True,
            display_name=email.split("@")[0],
            avatar_url=None,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
    else:
        if user.deleted_at is not None:
            raise HTTPException(status_code=403, detail="Аккаунт заблокирован")
        user.is_verified = True
        await db.commit()

    is_new = user.username is None

    if is_new:
        # Профиль не завершён — даём временный токен только для /set-profile
        token = create_access_token(
            {"sub": str(user.id), "temp": True},
            expires_delta=timedelta(minutes=10),
        )
        return {
            "temp_token": token,
            "user_id": str(user.id),
            "is_new": True,
        }
    else:
        # Существующий пользователь — полноценные токены
        access_token  = create_access_token({"sub": str(user.id)})
        refresh_token = create_refresh_token({"sub": str(user.id)})
        await log_event({"event": "user_login", "user_id": str(user.id)})
        return {
            "temp_token":    access_token,   # обратная совместимость с Flutter
            "access_token":  access_token,
            "refresh_token": refresh_token,
            "user_id":       str(user.id),
            "is_new":        False,
        }


@router.post("/set-profile")
async def set_profile(
    req: SetProfileRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        payload = jwt.decode(
            req.temp_token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
        )
        user_id_str = payload.get("sub")
        if not user_id_str or not payload.get("temp"):
            raise HTTPException(status_code=401, detail="Недействительный токен")
        user_id = UUID(user_id_str)
    except (jwt.JWTError, ValueError):
        raise HTTPException(status_code=401, detail="Недействительный токен")

    result = await db.execute(select(User).where(User.id == user_id, User.deleted_at.is_(None)))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="Пользователь не найден")

    username = req.username.strip().lower()
    existing = await db.execute(
        select(User).where(User.username == username, User.id != user.id)
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="Username уже занят")

    user.username     = username
    user.display_name = req.display_name.strip()
    if req.avatar_url:
        user.avatar_url = req.avatar_url

    await db.commit()

    access_token  = create_access_token({"sub": str(user.id)})
    refresh_token = create_refresh_token({"sub": str(user.id)})

    await log_event({
        "event":   "user_registered",
        "user_id": str(user.id),
        "email":   user.email,
    })

    return {
        "access_token":  access_token,
        "refresh_token": refresh_token,
        "user_id":       str(user.id),
    }
