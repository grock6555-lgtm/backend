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
MEDIA_DIR  = "/uploads/media"
ALLOWED_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp"}
ALLOWED_MEDIA = {
    "image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif",
    "audio/mp4", "audio/m4a", "audio/mpeg", "audio/ogg", "audio/webm",
    "video/mp4", "video/webm", "video/quicktime",
}
# Документы / архивы / прочие файлы — отдельный whitelist.
ALLOWED_DOCS = {
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/zip", "application/x-zip-compressed",
    "application/vnd.rar", "application/x-rar-compressed",
    "application/x-7z-compressed",
    "application/x-tar", "application/gzip",
    "application/json", "application/xml",
    "application/octet-stream",
    "application/vnd.android.package-archive",
    "text/plain", "text/csv", "text/html", "text/markdown",
}
MAX_SIZE     = 50  * 1024 * 1024  # 50 MB для медиа
MAX_FILE_SIZE = 100 * 1024 * 1024  # 100 MB для документов / прочих файлов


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


# ─────────────────────────────────────────────────────────────────
# 📤 POST /files/upload — загрузить медиафайл (изображение/голос/видео)
# ─────────────────────────────────────────────────────────────────
@router.post("/upload")
async def upload_media(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
):
    content_type = (file.content_type or "").strip()
    # Нормализуем audio/m4a → audio/mp4
    if content_type == "audio/m4a":
        content_type = "audio/mp4"

    is_media = content_type in ALLOWED_MEDIA
    is_doc   = content_type in ALLOWED_DOCS
    # Если клиент прислал что-то странное (или ничего) — пробуем как документ.
    if not is_media and not is_doc:
        # Если контент-тайп пуст или octet-stream — разрешаем как файл.
        if not content_type or content_type == "application/octet-stream":
            is_doc = True
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type: {content_type}",
            )

    content = await file.read()
    limit = MAX_SIZE if is_media else MAX_FILE_SIZE
    if len(content) > limit:
        raise HTTPException(
            status_code=400,
            detail=f"File too large (max {limit // (1024 * 1024)}MB)",
        )

    os.makedirs(MEDIA_DIR, exist_ok=True)
    original_name = file.filename or "file"
    ext = original_name.rsplit(".", 1)[-1] if "." in original_name else "bin"
    filename = f"{uuid.uuid4()}.{ext}"
    filepath = os.path.join(MEDIA_DIR, filename)

    def _write():
        with open(filepath, "wb") as f:
            f.write(content)

    await asyncio.to_thread(_write)

    url = f"/static/media/{filename}"

    # Определяем тип для Flutter
    if content_type.startswith("image/"):
        file_type = "image"
    elif content_type.startswith("video/"):
        file_type = "video"
    elif content_type.startswith("audio/"):
        file_type = "voice"
    else:
        file_type = "file"

    return {
        "url":  url,
        "type": file_type,
        "name": original_name,
        "size": len(content),
        "mime": content_type or "application/octet-stream",
    }
