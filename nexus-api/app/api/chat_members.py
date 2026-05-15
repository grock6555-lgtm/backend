from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete
from uuid import UUID

from ..database import get_db
from ..models import ChatParticipant, User
from ..auth import get_current_user
from ..utils.redis_client import redis_client
from .chat_common import _assert_participant, _get_participant

router = APIRouter()

# 👥 GET /chats/{chat_id}/members — участники с ролями
# ─────────────────────────────────────────────────────────────────

@router.get("/{chat_id}/members")
async def get_members(
    chat_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _assert_participant(chat_id, current_user.id, db)

    result = await db.execute(
        select(ChatParticipant, User)
        .join(User, User.id == ChatParticipant.user_id)
        .where(ChatParticipant.chat_id == chat_id)
    )
    rows = result.all()

    role_order = {"owner": 0, "admin": 1, "member": 2}
    rows = sorted(rows, key=lambda r: role_order.get(r[0].role, 2))

    members = []
    for part, user in rows:
        is_online = await redis_client.exists(f"user_online:{user.id}") == 1
        members.append({
            "user_id":      str(user.id),
            "username":     user.username,
            "display_name": user.display_name,
            "avatar_url":   user.avatar_url,
            "is_online":    is_online,
            "role":         part.role,
            "custom_title": part.custom_title,
            "permissions":  part.permissions,
            "joined_at":    part.joined_at.isoformat() if part.joined_at else None,
        })
    return members


# ─────────────────────────────────────────────────────────────────
# ➕ POST /chats/{chat_id}/members — добавить участника
# ─────────────────────────────────────────────────────────────────

@router.post("/{chat_id}/members", status_code=201)
async def add_member(
    chat_id: UUID,
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    my_part = await _get_participant(chat_id, current_user.id, db)
    if not my_part or my_part.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can add members")

    try:
        user_id = UUID(str(body.get("user_id", "")))
    except (ValueError, AttributeError):
        raise HTTPException(status_code=400, detail="Invalid user_id")

    user_result = await db.execute(
        select(User).where(User.id == user_id, User.deleted_at.is_(None))
    )
    if not user_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="User not found")

    existing = await _get_participant(chat_id, user_id, db)
    if existing:
        raise HTTPException(status_code=409, detail="Already a member")

    db.add(ChatParticipant(chat_id=chat_id, user_id=user_id, role="member"))
    await db.commit()
    return {"ok": True}


# ─────────────────────────────────────────────────────────────────
# ✏️ PATCH /chats/{chat_id}/members/{user_id} — изменить роль/права
# ─────────────────────────────────────────────────────────────────

@router.patch("/{chat_id}/members/{user_id}")
async def update_member(
    chat_id: UUID,
    user_id: UUID,
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    my_part = await _get_participant(chat_id, current_user.id, db)
    if not my_part or my_part.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can manage members")

    target = await _get_participant(chat_id, user_id, db)
    if not target:
        raise HTTPException(status_code=404, detail="Member not found")
    if target.role == "owner":
        raise HTTPException(status_code=403, detail="Cannot change owner's role")
    if my_part.role == "admin" and target.role == "admin":
        raise HTTPException(status_code=403, detail="Admins cannot edit other admins")

    update_data = {}

    if "role" in body:
        new_role = body["role"]
        if new_role not in ("owner", "admin", "member"):
            raise HTTPException(status_code=400, detail="Invalid role")
        if new_role in ("owner", "admin") and my_part.role != "owner":
            raise HTTPException(status_code=403, detail="Only owner can promote admins")
        if new_role == "owner":
            # Transfer ownership: demote current owner
            await db.execute(
                update(ChatParticipant)
                .where(
                    ChatParticipant.chat_id == chat_id,
                    ChatParticipant.user_id == current_user.id,
                )
                .values(role="admin")
            )
        update_data["role"] = new_role

    if "custom_title" in body:
        if my_part.role != "owner":
            raise HTTPException(status_code=403, detail="Only owner can set custom titles")
        update_data["custom_title"] = body["custom_title"] or None

    if "permissions" in body:
        if my_part.role != "owner":
            raise HTTPException(status_code=403, detail="Only owner can set permissions")
        update_data["permissions"] = body["permissions"]

    if not update_data:
        raise HTTPException(status_code=400, detail="Nothing to update")

    await db.execute(
        update(ChatParticipant)
        .where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == user_id,
        )
        .values(**update_data)
    )
    await db.commit()
    return {"ok": True}


# ─────────────────────────────────────────────────────────────────
# 🚫 DELETE /chats/{chat_id}/members/{user_id} — исключить участника
# ─────────────────────────────────────────────────────────────────

@router.delete("/{chat_id}/members/{user_id}")
async def kick_member(
    chat_id: UUID,
    user_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    my_part = await _get_participant(chat_id, current_user.id, db)
    if not my_part or my_part.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can kick members")

    target = await _get_participant(chat_id, user_id, db)
    if not target:
        raise HTTPException(status_code=404, detail="Member not found")
    if target.role == "owner":
        raise HTTPException(status_code=403, detail="Cannot kick the owner")
    if my_part.role == "admin" and target.role == "admin":
        raise HTTPException(status_code=403, detail="Admins cannot kick other admins")

    await db.execute(
        delete(ChatParticipant).where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == user_id,
        )
    )
    await db.commit()
    return {"ok": True}


# ─────────────────────────────────────────────────────────────────
