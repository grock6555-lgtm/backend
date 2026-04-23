from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, or_
from uuid import UUID
from datetime import datetime, timezone
from ..database import get_db
from ..models import Message, ChatParticipant, User, Chat
from ..auth import get_current_user
from ..schemas import MessageSend, SenderInfo, ReplyInfo
from .ws import active_connections, deliver_or_queue, _get_chat_participants

router = APIRouter(prefix="/messages", tags=["messages"])


def _serialize_message(
    msg: Message,
    current_user_id: UUID,
    sender: User | None = None,
    reply_msg: Message | None = None,
) -> dict:
    reply_info = None
    if reply_msg:
        reply_info = {
            "id": str(reply_msg.id),
            "text": reply_msg.text,
            "sender_display_name": None,
        }

    return {
        "id": str(msg.id),
        "chat_id": str(msg.chat_id),
        "sender_id": str(msg.sender_id),
        "sender": {
            "id": str(sender.id),
            "username": sender.username,
            "display_name": sender.display_name,
            "avatar_url": sender.avatar_url,
        } if sender else None,
        "is_mine": msg.sender_id == current_user_id,
        "text": msg.text,
        "attachments": msg.attachments or [],
        "reply_to_message_id": str(msg.reply_to_message_id) if msg.reply_to_message_id else None,
        "reply_to": reply_info,
        "created_at": msg.created_at.isoformat(),
        "updated_at": msg.updated_at.isoformat() if msg.updated_at else None,
        "is_edited": msg.is_edited,
        "ttl_seconds": msg.ttl_seconds,
    }


# ─────────────────────────────────────────────────────────────────
# 📋 Общая логика загрузки сообщений
# ─────────────────────────────────────────────────────────────────

async def _fetch_messages(
    chat_id: UUID,
    limit: int,
    before: UUID | None,
    current_user: User,
    db: AsyncSession,
) -> list:
    part = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == current_user.id,
        )
    )
    if not part.scalar_one_or_none():
        raise HTTPException(status_code=403, detail="Not a participant")

    uid = str(current_user.id)

    # ✅ ИСПРАВЛЕНО: .any(uid) вместо .contains([uid])
    # .any() — правильный метод для PostgreSQL ARRAY,
    # проверяет что элемент uid НЕ содержится в массиве hidden_for
    query = (
        select(Message)
        .where(
            Message.chat_id == chat_id,
            Message.deleted_at.is_(None),
            or_(
                Message.hidden_for.is_(None),   # NULL → показываем
                ~Message.hidden_for.any(uid),   # uid не в массиве → показываем
            ),
        )
        .order_by(Message.created_at.desc())
        .limit(limit)
    )

    if before:
        before_result = await db.execute(
            select(Message).where(Message.id == before)
        )
        before_obj = before_result.scalar_one_or_none()
        if before_obj:
            query = query.where(Message.created_at < before_obj.created_at)

    result = await db.execute(query)
    messages = list(reversed(result.scalars().all()))

    sender_ids = list({msg.sender_id for msg in messages})
    senders_result = await db.execute(
        select(User).where(User.id.in_(sender_ids))
    )
    senders = {u.id: u for u in senders_result.scalars().all()}

    reply_ids = list({
        msg.reply_to_message_id
        for msg in messages
        if msg.reply_to_message_id
    })
    replies = {}
    if reply_ids:
        replies_result = await db.execute(
            select(Message).where(Message.id.in_(reply_ids))
        )
        replies = {m.id: m for m in replies_result.scalars().all()}

    return [
        _serialize_message(
            msg,
            current_user.id,
            senders.get(msg.sender_id),
            replies.get(msg.reply_to_message_id),
        )
        for msg in messages
    ]


# ─────────────────────────────────────────────────────────────────
# ✅ GET /messages/?chat_id=...
# ─────────────────────────────────────────────────────────────────

@router.get("/")
async def get_messages(
    chat_id: UUID = Query(...),
    limit: int = Query(50, ge=1, le=200),
    before: UUID = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _fetch_messages(chat_id, limit, before, current_user, db)


# ─────────────────────────────────────────────────────────────────
# ✅ GET /messages/{chat_id}
# ─────────────────────────────────────────────────────────────────

@router.get("/{chat_id}")
async def get_messages_by_path(
    chat_id: UUID,
    limit: int = Query(50, ge=1, le=200),
    before: UUID = Query(None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _fetch_messages(chat_id, limit, before, current_user, db)


# ─────────────────────────────────────────────────────────────────
# 📨 POST /messages/ — отправить сообщение + WS-рассылка
# ─────────────────────────────────────────────────────────────────

@router.post("/")
async def send_message(
    body: MessageSend,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    part = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == body.chat_id,
            ChatParticipant.user_id == current_user.id,
        )
    )
    if not part.scalar_one_or_none():
        raise HTTPException(status_code=403, detail="Not a participant")

    if not body.text and not body.attachments:
        raise HTTPException(status_code=400, detail="text or attachments required")

    msg = Message(
        chat_id=body.chat_id,
        sender_id=current_user.id,
        text=body.text.strip() if body.text else None,
        attachments=body.attachments,
        reply_to_message_id=body.reply_to,
        ttl_seconds=body.ttl_seconds,
    )
    db.add(msg)
    await db.flush()

    await db.execute(
        update(Chat)
        .where(Chat.id == body.chat_id)
        .values(
            last_message_id=msg.id,
            last_message_at=msg.created_at,
            last_message_snippet=(body.text[:50] if body.text else "[media]"),
            last_message_sender_id=current_user.id,
        )
    )
    await db.commit()
    await db.refresh(msg)

    chat_id_str = str(body.chat_id)
    user_id_str = str(current_user.id)

    ws_payload_others = {
        "event": "message",
        "id": str(msg.id),
        "chat_id": chat_id_str,
        "sender_id": user_id_str,
        "sender": {
            "id": user_id_str,
            "username": current_user.username,
            "display_name": current_user.display_name,
            "avatar_url": current_user.avatar_url,
        },
        "text": msg.text,
        "attachments": msg.attachments or [],
        "reply_to_message_id": (
            str(msg.reply_to_message_id) if msg.reply_to_message_id else None
        ),
        "created_at": msg.created_at.isoformat(),
        "updated_at": None,
        "is_edited": msg.is_edited,
        "is_mine": False,
        "ttl_seconds": msg.ttl_seconds,
    }

    participants = await _get_chat_participants(chat_id_str, user_id_str)
    for pid in participants:
        await deliver_or_queue(pid, ws_payload_others)

    return _serialize_message(msg, current_user.id, current_user)


# ─────────────────────────────────────────────────────────────────
# ✏️ PATCH /messages/{message_id} — редактировать + WS-рассылка
# ─────────────────────────────────────────────────────────────────

@router.patch("/{message_id}")
async def edit_message(
    message_id: UUID,
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Message).where(
            Message.id == message_id,
            Message.deleted_at.is_(None),
        )
    )
    msg = result.scalar_one_or_none()
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")

    if msg.sender_id != current_user.id:
        raise HTTPException(status_code=403, detail="Cannot edit someone else's message")

    new_text = (body.get("text") or "").strip()
    if not new_text:
        raise HTTPException(status_code=400, detail="text required")

    await db.execute(
        update(Message)
        .where(Message.id == message_id)
        .values(
            text=new_text,
            is_edited=True,
            updated_at=datetime.now(timezone.utc),
        )
    )
    await db.commit()
    await db.refresh(msg)

    chat_id_str = str(msg.chat_id)
    user_id_str = str(current_user.id)
    ws_payload = {
        "event": "message_edited",
        "id": str(msg.id),
        "chat_id": chat_id_str,
        "sender_id": user_id_str,
        "text": new_text,
        "is_edited": True,
        "is_mine": False,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    participants = await _get_chat_participants(chat_id_str, user_id_str)
    for pid in participants:
        await deliver_or_queue(pid, ws_payload)

    return _serialize_message(msg, current_user.id, current_user)


# ─────────────────────────────────────────────────────────────────
# 🗑️ DELETE /messages/{message_id} — удалить + WS-рассылка
# ─────────────────────────────────────────────────────────────────

@router.delete("/{message_id}")
async def delete_message(
    message_id: UUID,
    for_everyone: bool = Query(False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Message).where(
            Message.id == message_id,
            Message.deleted_at.is_(None),
        )
    )
    msg = result.scalar_one_or_none()
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")

    chat_id_str = str(msg.chat_id)
    user_id_str = str(current_user.id)

    if for_everyone:
        if msg.sender_id != current_user.id:
            raise HTTPException(
                status_code=403,
                detail="Cannot delete someone else's message for everyone",
            )
        await db.execute(
            update(Message)
            .where(Message.id == message_id)
            .values(deleted_at=datetime.now(timezone.utc))
        )
        await db.commit()

        ws_payload = {
            "event": "message_deleted",
            "message_id": str(message_id),
            "chat_id": chat_id_str,
            "for": "all",
        }
        participants = await _get_chat_participants(chat_id_str, user_id_str)
        for pid in participants:
            await deliver_or_queue(pid, ws_payload)

    else:
        # ✅ Скрываем только для текущего пользователя
        hidden = list(msg.hidden_for or [])
        if user_id_str not in hidden:
            hidden.append(user_id_str)
        await db.execute(
            update(Message)
            .where(Message.id == message_id)
            .values(hidden_for=hidden)
        )
        await db.commit()

    return {"ok": True}