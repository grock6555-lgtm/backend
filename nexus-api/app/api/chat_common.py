from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from uuid import UUID

from ..models import Chat, ChatParticipant, User, Message
from ..utils.redis_client import redis_client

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

    # Непрочитанные сообщения для текущего пользователя
    part_result = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == chat.id,
            ChatParticipant.user_id == current_user_id,
        )
    )
    my_part = part_result.scalar_one_or_none()
    unread_count = (my_part.unread_count if my_part else 0) or 0
    is_muted = bool(my_part and my_part.notifications_enabled is False)

    return {
        "id": str(chat.id),
        "type": chat.type,
        "is_muted": is_muted,
        "isMuted":  is_muted,

        # ✅ Flutter читает "name"
        "name": chat_title,
        "title": chat_title,

        "description": chat.description,

        "avatar_url": chat_avatar,
        "avatarUrl": chat_avatar,

        "is_archived":       chat.is_archived,
        "is_public":         bool(getattr(chat, "is_public", False)),
        "isPublic":          bool(getattr(chat, "is_public", False)),
        "requires_approval": bool(getattr(chat, "requires_approval", False)),
        "requiresApproval":  bool(getattr(chat, "requires_approval", False)),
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

        # ✅ Счётчик непрочитанных из БД
        "unread_count": unread_count,
        "unreadCount": unread_count,

        # ✅ Роль текущего пользователя в этом чате
        "my_role": my_part.role if my_part else "member",
    }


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


async def _get_participant(
    chat_id: UUID, user_id: UUID, db: AsyncSession
) -> ChatParticipant | None:
    result = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()
