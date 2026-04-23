from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from uuid import UUID
from io import BytesIO
from fastapi.responses import StreamingResponse
import segno

from ..database import get_db
from ..models import User
from ..schemas import UserResponse, TOTPGenerateResponse, TOTPEnableRequest, UserUpdate
from ..auth import get_current_user, security
from ..services.totp_client import generate_totp_secret, verify_totp_code
from ..services.blacklist_client import revoke_token
from ..utils.redis_client import redis_client

router = APIRouter(prefix="/users", tags=["users"])


# ✅ /me и /me/qr ОБЯЗАТЕЛЬНО выше /{user_id}/...
@router.get("/me", response_model=UserResponse)
async def get_me(current_user: User = Depends(get_current_user)):
    return current_user


@router.patch("/me", response_model=UserResponse)
async def update_me(
    data: UserUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if data.username and data.username != current_user.username:
        existing = await db.execute(
            select(User).where(User.username == data.username)
        )
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Username already taken")
        current_user.username = data.username

    if data.display_name is not None:
        current_user.display_name = data.display_name
    if data.bio is not None:
        current_user.bio = data.bio
    if data.avatar_url is not None:
        current_user.avatar_url = data.avatar_url
    if data.status is not None:
        current_user.status = data.status

    await db.commit()
    await db.refresh(current_user)

    from .ws import active_connections
    update_payload = {
        "event": "user_updated",
        "user_id": str(current_user.id),
        "display_name": current_user.display_name,
        "username": current_user.username,
        "avatar_url": current_user.avatar_url,
        "status": current_user.status,
    }
    for uid, ws in list(active_connections.items()):
        if uid != str(current_user.id):
            try:
                await ws.send_json(update_payload)
            except Exception:
                pass

    return current_user


@router.get("/me/qr")
async def get_my_qr(current_user: User = Depends(get_current_user)):
    qr_data = f"nexus://user/{current_user.id}"
    qr = segno.make(qr_data, error='H')
    img_bytes = BytesIO()
    qr.save(img_bytes, kind='png', scale=8)
    img_bytes.seek(0)
    return StreamingResponse(img_bytes, media_type="image/png")


@router.get("/find")
async def find_user(
    identifier: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    search_term = identifier.lstrip('@')
    result = await db.execute(
        select(User).where(
            (User.username == search_term) | (User.email == search_term),
            User.deleted_at.is_(None),
            User.id != current_user.id,
        )
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return {
        "id": str(user.id),
        "username": user.username,
        "display_name": user.display_name,
        "email": user.email,
        "avatar_url": user.avatar_url,
        "bio": user.bio,
        "status": user.status,
    }


@router.post("/logout")
async def logout(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    current_user: User = Depends(get_current_user),
):
    await revoke_token(credentials.credentials)
    return {"status": "logged out"}


@router.post("/2fa/generate", response_model=TOTPGenerateResponse)
async def generate_2fa(current_user: User = Depends(get_current_user)):
    data = await generate_totp_secret(str(current_user.id))
    return data


@router.post("/2fa/enable")
async def enable_2fa(
    req: TOTPEnableRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not await verify_totp_code(str(current_user.id), req.secret, req.code):
        raise HTTPException(status_code=400, detail="Invalid TOTP code")
    current_user.totp_secret = req.secret
    await db.commit()
    return {"status": "enabled"}


# ✅ Динамические маршруты /{user_id} — ТОЛЬКО в самом конце
@router.get("/{user_id}/status")
async def get_user_status(
    user_id: UUID,
    current_user: User = Depends(get_current_user),
):
    is_online = await redis_client.exists(f"user_online:{user_id}")
    return {"user_id": str(user_id), "online": is_online == 1, "last_seen": None}


@router.get("/{user_id}", response_model=UserResponse)
async def get_user_by_id(
    user_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(User).where(
            User.id == user_id,
            User.deleted_at.is_(None),
        )
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user
