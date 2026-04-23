import os
import uuid
import asyncio
from fastapi import APIRouter, Depends, UploadFile, File, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ..database import get_db
from ..models import User
from ..auth import get_current_user
from .ws import active_connections

# ✅ prefix="/files" — больше нет конфликта с users.py
router = APIRouter(prefix="/files", tags=["files"])

UPLOAD_DIR = "/uploads/avatars"
ALLOWED_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp"}
MAX_SIZE = 5 * 1024 * 1024  # 5 MB


# ─────────────────────────────────────────────────────────────────
# 📤 POST /files/avatar — загрузить аватар
# ─────────────────────────────────────────────────────────────────
@router.post("/avatar")
async def upload_avatar(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if file.content_type not in ALLOWED_TYPES:
        raise HTTPException(status_code=400, detail="Only JPEG, PNG, WEBP allowed")

    content = await file.read()

    if len(content) > MAX_SIZE:
        raise HTTPException(status_code=400, detail="File too large (max 5MB)")

    os.makedirs(UPLOAD_DIR, exist_ok=True)
    ext = file.filename.rsplit(".", 1)[-1] if "." in file.filename else "jpg"
    filename = f"{uuid.uuid4()}.{ext}"
    filepath = os.path.join(UPLOAD_DIR, filename)

    def _write():
        with open(filepath, "wb") as f:
            f.write(content)

    await asyncio.to_thread(_write)

    avatar_url = f"/static/avatars/{filename}"

    # Обновляем в БД
    current_user.avatar_url = avatar_url
    await db.commit()
    await db.refresh(current_user)

    # Уведомляем всех онлайн-пользователей
    update_payload = {
        "event": "user_updated",
        "user_id": str(current_user.id),
        "display_name": current_user.display_name,
        "username": current_user.username,
        "avatar_url": avatar_url,
        "status": current_user.status,
    }
    for uid, ws in list(active_connections.items()):
        if uid != str(current_user.id):
            try:
                await ws.send_json(update_payload)
            except Exception:
                pass

    return {"avatar_url": avatar_url}
