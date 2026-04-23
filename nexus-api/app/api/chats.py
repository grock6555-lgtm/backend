from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from uuid import UUID
from datetime import datetime, timezone

from ..database import get_db
from ..models import Chat, ChatParticipant, User, Message
from ..auth import get_current_user
from ..schemas import ChatCreate
from ..utils.redis_client import redis_client

router = APIRouter(prefix="/chats", tags=["chats"])


# ─────────────────────────────────────────────────────────────────
# 🔧 Вспомогательная функция: сборка ответа чата
# ─────────────────────────────────────────────────────────────────

async def _build_chat_response(
    chat: Chat,
    current_user_id: UUID,
    db: AsyncSession,
) -> dict:
    # Участники чата
    result = await db.execute(
        select(User)
        .join(ChatParticipant, ChatParticipant.user_id == User.id)
        .where(ChatParticipant.chat_id == chat.id)
    )
    participants = result.scalars().all()

    # Для личного чата — собеседник
    other_user = None
    if chat.type == "personal":
        other_user = next(
            (u for u in participants if u.id != current_user_id), None
        )

    # Онлайн-статус собеседника
    is_online = False
    if other_user:
        is_online = await redis_client.exists(f"user_online:{other_user.id}") == 1

    # Последнее сообщение
    last_msg = None
    if chat.last_message_id:
        msg_result = await db.execute(
            select(Message).where(Message.id == chat.last_message_id)
        )
        last_msg = msg_result.scalar_one_or_none()

    # Имя и аватар чата
    chat_title = chat.title
    chat_avatar = chat.avatar_url
    if chat.type == "personal" and other_user:
        chat_title = other_user.display_name or other_user.username
        chat_avatar = other_user.avatar_url

    # Онлайн-статусы всех участников
    participants_data = []
    for u in participants:
        online = await redis_client.exists(f"user_online:{u.id}") == 1
        participants_data.append({
            "id": str(u.id),
            "username": u.username,
            "display_name": u.display_name,
            "avatar_url": u.avatar_url,
            "is_online": online,
        })

    # Плоский список ID участников (нужен Flutter для _getPeerId())
    participant_ids = [str(u.id) for u in participants]

    return {
        "id": str(chat.id),
        "type": chat.type,

        # ✅ Flutter читает "name"
        "name": chat_title,
        "title": chat_title,

        "avatar_url": chat_avatar,
        "avatarUrl": chat_avatar,

        "is_archived": chat.is_archived,
        "is_online": is_online,

        # ✅ Flutter использует participantIds для поиска собеседника
        "participant_ids": participant_ids,
        "participantIds": participant_ids,

        # ✅ Flutter читает плоские поля lastMessage и lastMessageTime
        "lastMessage": last_msg.text if last_msg else None,
        "lastMessageTime": last_msg.created_at.isoformat() if last_msg else None,

        # Вложенный объект — для совместимости
        "last_message": {
            "id": str(last_msg.id),
            "text": last_msg.text,
            "created_at": last_msg.created_at.isoformat(),
            "sender_id": str(last_msg.sender_id),
            "is_mine": last_msg.sender_id == current_user_id,
        } if last_msg else None,

        "participants": participants_data,

        # ✅ Счётчик непрочитанных
        "unread_count": 0,
        "unreadCount": 0,
    }


# ─────────────────────────────────────────────────────────────────
# 📋 GET /chats/ — список чатов текущего пользователя
# ─────────────────────────────────────────────────────────────────

@router.get("/")
async def get_chats(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Chat)
        .join(ChatParticipant, ChatParticipant.chat_id == Chat.id)
        .where(
            ChatParticipant.user_id == current_user.id,
            Chat.deleted_at.is_(None),
        )
        .order_by(Chat.last_message_at.desc().nullslast())
    )
    chats = result.scalars().all()
    return [
        await _build_chat_response(c, current_user.id, db) for c in chats
    ]


# ─────────────────────────────────────────────────────────────────
# ➕ POST /chats/ — создать чат
# ─────────────────────────────────────────────────────────────────

@router.post("/", status_code=201)
async def create_chat(
    body: ChatCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # ── Личный чат ────────────────────────────────────────────
    if body.type == "personal":
        if len(body.participant_ids) != 1:
            raise HTTPException(
                status_code=400,
                detail="Personal chat requires exactly 1 participant",
            )

        peer_id = body.participant_ids[0]
        if peer_id == current_user.id:
            raise HTTPException(
                status_code=400,
                detail="Cannot create chat with yourself",
            )

        # Проверяем существование собеседника
        peer_result = await db.execute(
            select(User).where(User.id == peer_id, User.deleted_at.is_(None))
        )
        peer = peer_result.scalar_one_or_none()
        if not peer:
            raise HTTPException(status_code=404, detail="User not found")

        # Проверяем существующий чат
        existing_result = await db.execute(
            select(Chat)
            .join(ChatParticipant, ChatParticipant.chat_id == Chat.id)
            .where(
                Chat.type == "personal",
                Chat.deleted_at.is_(None),
                ChatParticipant.user_id == current_user.id,
            )
        )
        for chat in existing_result.scalars().all():
            check = await db.execute(
                select(ChatParticipant).where(
                    ChatParticipant.chat_id == chat.id,
                    ChatParticipant.user_id == peer_id,
                )
            )
            if check.scalar_one_or_none():
                return await _build_chat_response(chat, current_user.id, db)

        # Создаём новый личный чат
        new_chat = Chat(type="personal", title=None, created_by=current_user.id)
        db.add(new_chat)
        await db.flush()

        db.add(ChatParticipant(chat_id=new_chat.id, user_id=current_user.id, role="member"))
        db.add(ChatParticipant(chat_id=new_chat.id, user_id=peer_id, role="member"))
        await db.commit()
        await db.refresh(new_chat)
        return await _build_chat_response(new_chat, current_user.id, db)

    # ── Групповой чат ─────────────────────────────────────────
    elif body.type == "group":
        if not body.title or not body.title.strip():
            raise HTTPException(
                status_code=400,
                detail="Group chat requires a title",
            )

        new_chat = Chat(
            type="group",
            title=body.title.strip(),
            created_by=current_user.id,
        )
        db.add(new_chat)
        await db.flush()

        db.add(ChatParticipant(chat_id=new_chat.id, user_id=current_user.id, role="owner"))

        for pid in body.participant_ids:
            if pid == current_user.id:
                continue
            peer_result = await db.execute(
                select(User).where(User.id == pid, User.deleted_at.is_(None))
            )
            if peer_result.scalar_one_or_none():
                db.add(ChatParticipant(chat_id=new_chat.id, user_id=pid, role="member"))

        await db.commit()
        await db.refresh(new_chat)
        return await _build_chat_response(new_chat, current_user.id, db)

    else:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported chat type: {body.type}",
        )


# ─────────────────────────────────────────────────────────────────
# 🔍 GET /chats/{chat_id} — получить один чат
# ─────────────────────────────────────────────────────────────────

@router.get("/{chat_id}")
async def get_chat(
    chat_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _assert_participant(chat_id, current_user.id, db)

    result = await db.execute(
        select(Chat).where(Chat.id == chat_id, Chat.deleted_at.is_(None))
    )
    chat = result.scalar_one_or_none()
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    return await _build_chat_response(chat, current_user.id, db)


# ─────────────────────────────────────────────────────────────────
# 📦 PATCH /chats/{chat_id} — архивировать / переименовать
# ─────────────────────────────────────────────────────────────────

@router.patch("/{chat_id}")
async def patch_chat(
    chat_id: UUID,
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _assert_participant(chat_id, current_user.id, db)

    update_data = {}
    if "is_archived" in body:
        update_data["is_archived"] = bool(body["is_archived"])
    if "title" in body and body["title"]:
        update_data["title"] = body["title"].strip()

    if not update_data:
        raise HTTPException(status_code=400, detail="Nothing to update")

    await db.execute(
        update(Chat).where(Chat.id == chat_id).values(**update_data)
    )
    await db.commit()
    return {"ok": True}


# ─────────────────────────────────────────────────────────────────
# 🗄️ DELETE /chats/{chat_id}/history/me — очистить историю у себя
# ─────────────────────────────────────────────────────────────────

@router.delete("/{chat_id}/history/me")
async def clear_history_for_me(
    chat_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _assert_participant(chat_id, current_user.id, db)

    result = await db.execute(
        select(Message).where(
            Message.chat_id == chat_id,
            Message.deleted_at.is_(None),
        )
    )
    messages = result.scalars().all()
    uid = str(current_user.id)

    for msg in messages:
        if msg.sender_id == current_user.id:
            await db.execute(
                update(Message)
                .where(Message.id == msg.id)
                .values(deleted_at=datetime.now(timezone.utc))
            )
        else:
            hidden = list(msg.hidden_for or [])
            if uid not in hidden:
                hidden.append(uid)
            await db.execute(
                update(Message)
                .where(Message.id == msg.id)
                .values(hidden_for=hidden)
            )

    await db.commit()
    return {"ok": True}


# ─────────────────────────────────────────────────────────────────
# 🗑️ DELETE /chats/{chat_id}/history/all — очистить историю у всех
# ─────────────────────────────────────────────────────────────────

@router.delete("/{chat_id}/history/all")
async def clear_history_for_everyone(
    chat_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    part_result = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == current_user.id,
        )
    )
    participant = part_result.scalar_one_or_none()
    if not participant:
        raise HTTPException(status_code=403, detail="Not a participant")
    if participant.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can clear history for everyone")

    await db.execute(
        update(Message)
        .where(
            Message.chat_id == chat_id,
            Message.deleted_at.is_(None),
        )
        .values(deleted_at=datetime.now(timezone.utc))
    )
    await db.commit()
    return {"ok": True}


# ─────────────────────────────────────────────────────────────────
# 🗑️ DELETE /chats/{chat_id} — удалить чат (soft delete)
# ─────────────────────────────────────────────────────────────────

@router.delete("/{chat_id}")
async def delete_chat(
    chat_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _assert_participant(chat_id, current_user.id, db)

    await db.execute(
        update(Chat)
        .where(Chat.id == chat_id)
        .values(deleted_at=datetime.now(timezone.utc))
    )
    await db.commit()
    return {"ok": True}


# ─────────────────────────────────────────────────────────────────
# 🔧 Внутренняя проверка участника
# ─────────────────────────────────────────────────────────────────

async def _assert_participant(chat_id: UUID, user_id: UUID, db: AsyncSession):
    result = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == user_id,
        )
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=403, detail="Not a participant")
