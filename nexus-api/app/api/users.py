from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func as sql_func, case
from uuid import UUID
from io import BytesIO
from fastapi.responses import StreamingResponse
import segno

from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..database import get_db
from ..models import User, UserSession
from ..schemas import UserResponse, TOTPGenerateResponse, TOTPEnableRequest, UserUpdate
from ..auth import get_current_user, security
from ..services.totp_client import generate_totp_secret, verify_totp_code
from ..services.blacklist_client import revoke_token
from ..utils.redis_client import redis_client

router = APIRouter(prefix="/users", tags=["users"])


# ─────────────────────────────────────────────────────────────────
# 🔔 Push-токен (FCM/APNs)
#
# Клиент после логина регистрирует push-токен; push-notifier его
# читает из user_sessions при отправке нотификации. Один пользователь —
# несколько устройств: храним по (user_id, device_name).
# ─────────────────────────────────────────────────────────────────
class PushTokenRequest(BaseModel):
    token:        str    = Field(..., min_length=10, max_length=512)
    device_name:  str    = Field(..., min_length=1, max_length=100)
    device_type:  str    = Field("mobile", max_length=20)


@router.post("/me/push-token")
async def register_push_token(
    body: PushTokenRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # UPSERT по (user_id, device_name) — новый токен после переустановки/нового
    # билда вытесняет старый, чтобы не слать пуши на мёртвую инсталляцию.
    stmt = pg_insert(UserSession).values(
        user_id=current_user.id,
        device_name=body.device_name,
        device_type=body.device_type,
        push_token=body.token,
    ).on_conflict_do_update(
        constraint="uq_user_device",
        set_={
            "push_token":     body.token,
            "device_type":    body.device_type,
            "revoked_at":     None,
            "last_active_at": sql_func.now(),
        },
    )
    await db.execute(stmt)
    await db.commit()
    return {"status": "ok"}


@router.delete("/me/push-token")
async def unregister_push_token(
    device_name: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await db.execute(
        UserSession.__table__.update()
        .where(UserSession.user_id == current_user.id)
        .where(UserSession.device_name == device_name)
        .values(revoked_at=sql_func.now())
    )
    await db.commit()
    return {"status": "ok"}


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
    # Приводим к нижнему регистру и убираем пробелы / @ — чтобы поиск
    # был case-insensitive и устойчив к разному вводу.
    search_term = identifier.strip().lstrip('@').lower()
    if not search_term:
        raise HTTPException(status_code=400, detail="Empty identifier")
    result = await db.execute(
        select(User).where(
            (sql_func.lower(User.username) == search_term)
            | (sql_func.lower(User.email) == search_term),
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


@router.get("/search")
async def search_users(
    q: str = Query(..., min_length=2, max_length=32),
    limit: int = Query(20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    search_term = q.strip().lstrip('@').lower()
    if len(search_term) < 2:
        return []

    username_lc = sql_func.lower(sql_func.coalesce(User.username, ""))
    display_name_lc = sql_func.lower(sql_func.coalesce(User.display_name, ""))
    email_lc = sql_func.lower(sql_func.coalesce(User.email, ""))
    result = await db.execute(
        select(User)
        .where(
            (
                username_lc.like(f"%{search_term}%")
                | display_name_lc.like(f"%{search_term}%")
                | email_lc.like(f"%{search_term}%")
            ),
            User.deleted_at.is_(None),
            User.id != current_user.id,
        )
        .order_by(
            case(
                (username_lc == search_term, 0),
                (display_name_lc == search_term, 1),
                (username_lc.like(f"{search_term}%"), 2),
                (display_name_lc.like(f"{search_term}%"), 3),
                else_=4,
            ),
            sql_func.length(sql_func.coalesce(User.username, User.display_name, "")),
            username_lc,
            display_name_lc,
        )
        .limit(limit)
    )
    users = result.scalars().all()
    return [
        {
            "id": str(user.id),
            "username": user.username,
            "display_name": user.display_name,
            "email": user.email,
            "avatar_url": user.avatar_url,
            "bio": user.bio,
            "status": user.status,
        }
        for user in users
    ]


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
