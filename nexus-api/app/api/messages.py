from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, or_, cast, Text
from uuid import UUID
from datetime import datetime, timezone
from ..database import get_db
from ..models import Message, ChatParticipant, User, Chat, MessageReaction
from ..auth import get_current_user
from ..schemas import MessageSend, SenderInfo, ReplyInfo
from ..utils.rate_limit import check_rate_limit
from ..utils.redis_client import redis_client
from .ws import active_connections, deliver_or_queue, _get_chat_participants

router = APIRouter(prefix="/messages", tags=["messages"])


async def _get_all_chat_participants(db: AsyncSession, chat_id: UUID) -> list[str]:
    result = await db.execute(
        select(ChatParticipant.user_id).where(ChatParticipant.chat_id == chat_id)
    )
    return [str(uid) for uid in result.scalars().all()]


async def _require_participant(
    db: AsyncSession,
    chat_id: UUID,
    user_id: UUID,
) -> ChatParticipant:
    result = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == user_id,
        )
    )
    participant = result.scalar_one_or_none()
    if not participant:
        raise HTTPException(status_code=403, detail="Not a participant")
    return participant


def _serialize_message(
    msg: Message,
    current_user_id: UUID,
    sender: User | None = None,
    reply_msg: Message | None = None,
    max_read_at_other: datetime | None = None,
    reactions: list | None = None,
) -> dict:
    reply_info = None
    if reply_msg:
        reply_info = {
            "id": str(reply_msg.id),
            "text": reply_msg.text,
            "sender_display_name": None,
        }

    is_mine = msg.sender_id == current_user_id
    # Считаем статус «прочитано» только для своих сообщений и только
    # если кто-то из других участников отметил это (или более позднее)
    # сообщение прочитанным.
    status: str | None = None
    if is_mine:
        if (
            max_read_at_other is not None
            and msg.created_at is not None
            and msg.created_at <= max_read_at_other
        ):
            status = "read"
        else:
            status = "sent"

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
        "is_mine": is_mine,
        "text": msg.text,
        "attachments": msg.attachments or [],
        "reply_to_message_id": str(msg.reply_to_message_id) if msg.reply_to_message_id else None,
        "reply_to": reply_info,
        "created_at": msg.created_at.isoformat(),
        "updated_at": msg.updated_at.isoformat() if msg.updated_at else None,
        "read_at": msg.read_at.isoformat() if is_mine and msg.read_at else None,
        "is_edited": msg.is_edited,
        "is_pinned": bool(getattr(msg, "is_pinned", False)),
        "is_forwarded": bool(getattr(msg, "forward_info", None)),
        "forward": getattr(msg, "forward_info", None),
        "ttl_seconds": msg.ttl_seconds,
        "status": status,
        "reactions": reactions or [],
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

    # Для статуса «прочитано» — самое позднее last_read_message_id
    # среди ДРУГИХ участников (не текущего пользователя). Сравниваем
    # по created_at этого сообщения.
    others_parts_res = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id != current_user.id,
        )
    )
    others_last_read_ids = [
        p.last_read_message_id
        for p in others_parts_res.scalars().all()
        if p.last_read_message_id is not None
    ]
    max_read_at_other: datetime | None = None
    if others_last_read_ids:
        last_msgs_res = await db.execute(
            select(Message.created_at).where(
                Message.id.in_(others_last_read_ids)
            )
        )
        for (created_at,) in last_msgs_res.all():
            if created_at is None:
                continue
            if max_read_at_other is None or created_at > max_read_at_other:
                max_read_at_other = created_at

    # Реакции для всех загружаемых сообщений: одним запросом, потом
    # схлопываем в bucket'ы по эмодзи (как ws.py при toggle'e).
    reactions_by_msg: dict = {}
    if messages:
        msg_ids = [m.id for m in messages]
        reacts_res = await db.execute(
            select(MessageReaction).where(
                MessageReaction.message_id.in_(msg_ids),
            )
        )
        for r in reacts_res.scalars().all():
            buckets = reactions_by_msg.setdefault(r.message_id, {})
            buckets.setdefault(r.reaction, []).append(str(r.user_id))

    def _build_reactions(msg_id) -> list:
        buckets = reactions_by_msg.get(msg_id)
        if not buckets:
            return []
        return [
            {"emoji": e, "count": len(uids), "user_ids": uids}
            for e, uids in buckets.items()
        ]

    return [
        _serialize_message(
            msg,
            current_user.id,
            senders.get(msg.sender_id),
            replies.get(msg.reply_to_message_id),
            max_read_at_other=max_read_at_other,
            reactions=_build_reactions(msg.id),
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
# 🔍 GET /messages/search?chat_id=...&q=...
#
# Полнотекстовый поиск внутри одного чата. Используется ILIKE по text;
# pg_trgm индекс на messages(text) (если настроен) делает это
# приемлемо быстрым на чатах до сотен тысяч сообщений. Для миллионов —
# выносить в Elasticsearch (он уже есть в стеке).
# ─────────────────────────────────────────────────────────────────

@router.get("/search")
async def search_messages(
    chat_id: UUID = Query(...),
    q: str = Query(..., min_length=1, max_length=200),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    part = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == current_user.id,
        )
    )
    if not part.scalar_one_or_none():
        raise HTTPException(status_code=403, detail="Not a participant")

    uid = str(current_user.id)
    pattern = f"%{q.strip()}%"

    query = (
        select(Message)
        .join(User, User.id == Message.sender_id)
        .where(
            Message.chat_id == chat_id,
            Message.deleted_at.is_(None),
            or_(
                Message.text.ilike(pattern),
                User.display_name.ilike(pattern),
                User.username.ilike(pattern),
                cast(Message.attachments, Text).ilike(pattern),
            ),
            or_(
                Message.hidden_for.is_(None),
                ~Message.hidden_for.any(uid),
            ),
        )
        .order_by(Message.created_at.desc())
        .limit(limit)
    )
    result = await db.execute(query)
    messages = list(result.scalars().all())

    sender_ids = list({m.sender_id for m in messages})
    senders = {}
    if sender_ids:
        sres = await db.execute(select(User).where(User.id.in_(sender_ids)))
        senders = {u.id: u for u in sres.scalars().all()}

    return [
        _serialize_message(
            msg,
            current_user.id,
            senders.get(msg.sender_id),
        )
        for msg in messages
    ]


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
    # 30 сообщений в минуту на пользователя — отсекает простой спам,
    # обычный человек редко превышает 5–10/мин даже в активной переписке.
    await check_rate_limit(
        f"msg:user:{current_user.id}", limit=30, window=60,
    )

    part_result = await db.execute(
        select(ChatParticipant).where(
            ChatParticipant.chat_id == body.chat_id,
            ChatParticipant.user_id == current_user.id,
        )
    )
    participant = part_result.scalar_one_or_none()
    if not participant:
        raise HTTPException(status_code=403, detail="Not a participant")

    # В каналах только owner/admin могут писать
    if participant.role == "member":
        chat_check = await db.execute(
            select(Chat).where(Chat.id == body.chat_id)
        )
        chat_obj = chat_check.scalar_one_or_none()
        if chat_obj and chat_obj.type == "channel":
            raise HTTPException(
                status_code=403,
                detail="Only admins can post in channels",
            )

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

    # Инкрементируем unread_count для всех участников кроме отправителя
    await db.execute(
        update(ChatParticipant)
        .where(
            ChatParticipant.chat_id == body.chat_id,
            ChatParticipant.user_id != current_user.id,
        )
        .values(unread_count=ChatParticipant.unread_count + 1)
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
        "is_pinned": bool(getattr(msg, "is_pinned", False)),
        "is_forwarded": bool(getattr(msg, "forward_info", None)),
        "forward": getattr(msg, "forward_info", None),
        "is_mine": False,
        "ttl_seconds": msg.ttl_seconds,
    }

    participants = await _get_chat_participants(chat_id_str, user_id_str)
    offline_uids: list[str] = []
    for pid in participants:
        delivered = await deliver_or_queue(pid, ws_payload_others)
        if not delivered:
            offline_uids.append(pid)

    # Push-уведомления только тем, для кого WS-доставка не сработала.
    # Получатели в активном WS видят сообщение мгновенно — двойное
    # уведомление (push + WS) только мешает.
    if offline_uids:
        import json as _json
        from ..models import UserSession

        tokens_res = await db.execute(
            select(UserSession.push_token).where(
                UserSession.user_id.in_([UUID(u) for u in offline_uids]),
                UserSession.push_token.is_not(None),
                UserSession.revoked_at.is_(None),
            )
        )
        tokens = [t for (t,) in tokens_res.all() if t]
        if tokens:
            preview = (msg.text or "[media]")
            if len(preview) > 100:
                preview = preview[:97] + "..."
            await redis_client.publish(
                "push:tasks",
                _json.dumps({
                    "tokens": tokens,
                    "title":  current_user.display_name or "Nexus",
                    "body":   preview,
                    "data": {
                        "chat_id":    chat_id_str,
                        "message_id": str(msg.id),
                        "sender_id":  user_id_str,
                    },
                }),
            )

    return _serialize_message(msg, current_user.id, current_user)


# ─────────────────────────────────────────────────────────────────
# ↪️ POST /messages/{message_id}/forward — переслать в другой чат
# ─────────────────────────────────────────────────────────────────

@router.post("/{message_id}/forward")
async def forward_message(
    message_id: UUID,
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    to_chat_id_raw = body.get("to_chat_id") or body.get("chat_id")
    if not to_chat_id_raw:
        raise HTTPException(status_code=400, detail="to_chat_id required")
    try:
        to_chat_id = UUID(str(to_chat_id_raw))
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid to_chat_id")

    result = await db.execute(
        select(Message).where(
            Message.id == message_id,
            Message.deleted_at.is_(None),
        )
    )
    source = result.scalar_one_or_none()
    if not source:
        raise HTTPException(status_code=404, detail="Message not found")

    await _require_participant(db, source.chat_id, current_user.id)
    target_participant = await _require_participant(db, to_chat_id, current_user.id)

    target_chat_result = await db.execute(select(Chat).where(Chat.id == to_chat_id))
    target_chat = target_chat_result.scalar_one_or_none()
    if not target_chat:
        raise HTTPException(status_code=404, detail="Target chat not found")
    if target_chat.type == "channel" and target_participant.role == "member":
        raise HTTPException(status_code=403, detail="Only admins can post in channels")

    forward_info = getattr(source, "forward_info", None)
    if not forward_info:
        sender_result = await db.execute(select(User).where(User.id == source.sender_id))
        original_sender = sender_result.scalar_one_or_none()
        original_sender_name = "Unknown"
        if original_sender:
            original_sender_name = (
                original_sender.display_name
                or original_sender.username
                or "Unknown"
            )
        forward_info = {
            "from_user_id": str(source.sender_id),
            "from_user_name": original_sender_name,
            "original_date": source.created_at.isoformat(),
        }

    forwarded = Message(
        chat_id=to_chat_id,
        sender_id=current_user.id,
        text=source.text,
        attachments=source.attachments,
        ttl_seconds=source.ttl_seconds,
        forward_info=forward_info,
    )
    db.add(forwarded)
    await db.flush()

    snippet = source.text[:50] if source.text else "[media]"
    await db.execute(
        update(Chat)
        .where(Chat.id == to_chat_id)
        .values(
            last_message_id=forwarded.id,
            last_message_at=forwarded.created_at,
            last_message_snippet=snippet,
            last_message_sender_id=current_user.id,
        )
    )
    await db.execute(
        update(ChatParticipant)
        .where(
            ChatParticipant.chat_id == to_chat_id,
            ChatParticipant.user_id != current_user.id,
        )
        .values(unread_count=ChatParticipant.unread_count + 1)
    )

    await db.commit()
    await db.refresh(forwarded)

    payload = _serialize_message(forwarded, current_user.id, current_user)
    payload_for_others = {**payload, "event": "message", "is_mine": False}
    participants = await _get_chat_participants(str(to_chat_id), str(current_user.id))
    for pid in participants:
        await deliver_or_queue(pid, payload_for_others)

    return payload


# ─────────────────────────────────────────────────────────────────
# 📌 POST/DELETE /messages/{message_id}/pin — закрепить/открепить
# ─────────────────────────────────────────────────────────────────

@router.post("/{message_id}/pin")
async def pin_message(
    message_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _set_message_pin(message_id, True, current_user, db)


@router.delete("/{message_id}/pin")
async def unpin_message(
    message_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await _set_message_pin(message_id, False, current_user, db)


async def _set_message_pin(
    message_id: UUID,
    pinned: bool,
    current_user: User,
    db: AsyncSession,
) -> dict:
    result = await db.execute(
        select(Message).where(
            Message.id == message_id,
            Message.deleted_at.is_(None),
        )
    )
    msg = result.scalar_one_or_none()
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")

    await _require_participant(db, msg.chat_id, current_user.id)
    await db.execute(
        update(Message)
        .where(Message.id == message_id)
        .values(is_pinned=pinned, updated_at=datetime.now(timezone.utc))
    )
    await db.commit()
    await db.refresh(msg)

    sender_result = await db.execute(select(User).where(User.id == msg.sender_id))
    sender = sender_result.scalar_one_or_none()
    payload = _serialize_message(msg, current_user.id, sender)
    ws_payload = {
        **payload,
        "event": "message_pinned" if pinned else "message_unpinned",
        "message_id": str(msg.id),
        "is_pinned": pinned,
    }
    participants = await _get_all_chat_participants(db, msg.chat_id)
    for pid in participants:
        if pid != str(current_user.id):
            await deliver_or_queue(pid, {**ws_payload, "is_mine": False})

    return payload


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
