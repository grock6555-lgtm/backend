from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from jose import jwt
import random
import os
import hashlib
from datetime import datetime, timedelta
from ..database import get_db
from ..models import User
from ..config import settings
from ..utils.redis_client import redis_client
from ..services.kafka_logger import log_event
from ..auth import create_access_token, create_refresh_token
from pydantic import BaseModel, EmailStr
from typing import Optional
import aiosmtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

router = APIRouter(tags=["authentication"])

# ========== Схемы ==========
class SendCodeRequest(BaseModel):
    email: EmailStr

class CodeVerifyRequest(BaseModel):
    email: EmailStr
    code: str

class SetProfileRequest(BaseModel):
    temp_token: str
    username: str
    display_name: str
    avatar_url: Optional[str] = None

# ========== Redis ==========
async def store_code(email: str, code: str):
    await redis_client.setex(f"reg_code:{email}", 300, code)

async def get_code(email: str) -> str | None:
    return await redis_client.get(f"reg_code:{email}")

async def delete_code(email: str):
    await redis_client.delete(f"reg_code:{email}")

# ========== Email ==========
async def send_email(email: str, code: str):
    smtp_host = os.getenv("SMTP_HOST")
    smtp_port = int(os.getenv("SMTP_PORT", 587))
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    email_from = os.getenv("EMAIL_FROM")
    if not all([smtp_host, smtp_user, smtp_password, email_from]):
        print(f"[EMAIL] Missing SMTP config, printing code: {code} for {email}")
        return

    try:
        message = MIMEMultipart()
        message["From"] = email_from
        message["To"] = email
        message["Subject"] = "Nexus Chat verification code"
        body = f"Your code: {code}\nIt expires in 5 minutes."
        message.attach(MIMEText(body, "plain"))
        await aiosmtplib.send(message, hostname=smtp_host, port=smtp_port,
                              username=smtp_user, password=smtp_password, use_tls=True)
        print(f"Email sent to {email}")
    except Exception as e:
        print(f"Email error: {e}")
        print(f"[CODE] For {email}: {code}")

# ========== Эндпоинты ==========
@router.post("/send-code")
async def send_verification_code(req: SendCodeRequest):
    code = str(random.randint(100000, 999999))
    await store_code(req.email, code)
    await send_email(req.email, code)
    await log_event({"event": "code_sent", "email": req.email})
    return {"status": "code_sent", "ttl": 300, "debug_code": code}   # debug_code для тестов

@router.post("/verify-code")
async def verify_code(req: CodeVerifyRequest, db: AsyncSession = Depends(get_db)):
    stored = await get_code(req.email)
    if not stored or stored != req.code:
        raise HTTPException(status_code=400, detail="Invalid or expired code")
    await delete_code(req.email)

    result = await db.execute(select(User).where(User.email == req.email))
    user = result.scalar_one_or_none()
    if not user:
        # Создаём пользователя с временным display_name и пустым паролем
        fake_phone = f"email_{hashlib.md5(req.email.encode()).hexdigest()[:15]}"
        user = User(
            email=req.email,
            phone_number=fake_phone,
            is_verified=True,
            display_name=req.email.split('@')[0],
            password_hash='',
            avatar_url=None
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
    else:
        if user.deleted_at is not None:
            raise HTTPException(status_code=403, detail="Account banned")
        user.is_verified = True
        await db.commit()

    temp_token = create_access_token(
        {"sub": str(user.id), "temp": True},
        expires_delta=timedelta(minutes=5)
    )
    is_new = (user.username is None)
    return {"temp_token": temp_token, "user_id": str(user.id), "is_new": is_new}

@router.post("/set-profile")
async def set_profile(req: SetProfileRequest, db: AsyncSession = Depends(get_db)):
    try:
        payload = jwt.decode(req.temp_token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
        user_id = payload.get("sub")
        if not user_id or not payload.get("temp"):
            raise HTTPException(status_code=401, detail="Invalid token")
    except jwt.JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if req.username:
        existing = await db.execute(select(User).where(User.username == req.username, User.id != user.id))
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Username already taken")
        user.username = req.username
    user.display_name = req.display_name
    if req.avatar_url:
        user.avatar_url = req.avatar_url
    await db.commit()

    access_token = create_access_token({"sub": str(user.id)})
    refresh_token = create_refresh_token({"sub": str(user.id)})
    await log_event({"event": "user_registered", "user_id": str(user.id), "email": user.email})
    return {"access_token": access_token, "refresh_token": refresh_token, "user_id": str(user.id)}