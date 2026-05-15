from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete
from uuid import UUID
from datetime import datetime, timezone

from ..database import get_db
from ..models import Chat, ChatParticipant, User, Message
from ..auth import get_current_user
from ..schemas import ChatCreate
from .chat_common import _assert_participant, _build_chat_response, _get_participant
from .chat_requests import router as message_requests_router
from .chat_discovery import router as discovery_router
from .chat_members import router as members_router

router = APIRouter(prefix="/chats", tags=["chats"])
router.include_router(message_requests_router)
router.include_router(discovery_router)
router.include_router(members_router)


async def _find_personal_chat_with_peer(
    db: AsyncSession,
    current_user_id: UUID,
    peer_id: UUID,
) -> Chat | None:
    result = await db.execute(
        select(Chat)
        .join(ChatParticipant, ChatParticipant.chat_id == Chat.id)
        .where(
            Chat.type == "personal",
            Chat.deleted_at.is_(None),
            ChatParticipant.user_id == current_user_id,
        )
    )
    for chat in result.scalars().all():
        peer_part = await db.execute(
            select(ChatParticipant).where(
                ChatParticipant.chat_id == chat.id,
                ChatParticipant.user_id == peer_id,
            )
        )
        if peer_part.scalar_one_or_none():
            return chat
    return None


async def _restore_chat_for_current_user(
    db: AsyncSession,
    chat_id: UUID,
    current_user_id: UUID,
) -> None:
    await db.execute(
        update(ChatParticipant)
        .where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == current_user_id,
        )
        .values(deleted_for_user_at=None)
    )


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
            ChatParticipant.deleted_for_user_at.is_(None),
        )
        .order_by(Chat.last_message_at.desc().nullslast())
    )
    chats = result.scalars().all()
    return [
        await _build_chat_response(c, current_user.id, db) for c in chats
    ]


# ─────────────────────────────────────────────────────────────────
# ⭐ GET /chats/saved — личный чат "Сохранённое"
# ─────────────────────────────────────────────────────────────────

@router.get("/saved")
async def get_saved_chat(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Chat)
        .join(ChatParticipant, ChatParticipant.chat_id == Chat.id)
        .where(
            Chat.type == "personal",
            Chat.title == "Saved Messages",
            Chat.created_by == current_user.id,
            Chat.deleted_at.is_(None),
            ChatParticipant.user_id == current_user.id,
        )
        .limit(1)
    )
    chat = result.scalar_one_or_none()
    if chat is None:
        chat = Chat(
            type="personal",
            title="Saved Messages",
            created_by=current_user.id,
        )
        db.add(chat)
        await db.flush()
        db.add(
            ChatParticipant(
                chat_id=chat.id,
                user_id=current_user.id,
                role="member",
            )
        )
        await db.commit()
        await db.refresh(chat)
    return await _build_chat_response(chat, current_user.id, db)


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

        # Проверяем существующий чат. Если пользователь раньше удалил
        # диалог только у себя, повторное создание возвращает его в список.
        existing = await _find_personal_chat_with_peer(db, current_user.id, peer_id)
        if existing:
            await _restore_chat_for_current_user(db, existing.id, current_user.id)
            await db.commit()
            await db.refresh(existing)
            return await _build_chat_response(existing, current_user.id, db)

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

    # ── Канал ─────────────────────────────────────────────────
    elif body.type == "channel":
        if not body.title or not body.title.strip():
            raise HTTPException(
                status_code=400,
                detail="Channel requires a title",
            )
        desc = (body.description or "").strip() or None
        new_chat = Chat(
            type="channel",
            title=body.title.strip(),
            description=desc,
            created_by=current_user.id,
            is_public=body.is_public,
            requires_approval=body.requires_approval,
        )
        db.add(new_chat)
        await db.flush()
        db.add(ChatParticipant(chat_id=new_chat.id, user_id=current_user.id, role="owner"))

        # Начальные подписчики (если переданы при создании)
        seen_ids = {current_user.id}
        for pid in body.participant_ids:
            if pid in seen_ids:
                continue
            peer_result = await db.execute(
                select(User).where(User.id == pid, User.deleted_at.is_(None))
            )
            if peer_result.scalar_one_or_none():
                db.add(ChatParticipant(chat_id=new_chat.id, user_id=pid, role="member"))
                seen_ids.add(pid)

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

@router.get("/by-user/{peer_id}")
async def get_personal_chat_by_user(
    peer_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if peer_id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot open chat with yourself")

    peer_res = await db.execute(
        select(User).where(User.id == peer_id, User.deleted_at.is_(None))
    )
    if not peer_res.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="User not found")

    chat = await _find_personal_chat_with_peer(db, current_user.id, peer_id)
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")

    await _restore_chat_for_current_user(db, chat.id, current_user.id)
    await db.commit()
    await db.refresh(chat)
    return await _build_chat_response(chat, current_user.id, db)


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

    # Для изменения информации группы/канала нужна роль owner/admin
    if any(k in body for k in ("title", "avatar_url")):
        my_part = await _get_participant(chat_id, current_user.id, db)
        chat_result = await db.execute(
            select(Chat).where(Chat.id == chat_id, Chat.deleted_at.is_(None))
        )
        chat_obj = chat_result.scalar_one_or_none()
        if chat_obj and chat_obj.type in ("group", "channel"):
            if not my_part or my_part.role not in ("owner", "admin"):
                raise HTTPException(status_code=403, detail="Only admins can edit group/channel info")

    update_data = {}
    if "is_archived" in body:
        update_data["is_archived"] = bool(body["is_archived"])
    if "title" in body and body["title"]:
        update_data["title"] = body["title"].strip()
    if "avatar_url" in body:
        update_data["avatar_url"] = body["avatar_url"] or None
    if "description" in body:
        desc = (body["description"] or "").strip() or None
        update_data["description"] = desc
    # Privacy-настройки канала — менять может только admin/owner (проверка выше).
    if "is_public" in body:
        update_data["is_public"] = bool(body["is_public"])
    if "requires_approval" in body:
        update_data["requires_approval"] = bool(body["requires_approval"])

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
    for_everyone: bool = Query(False, description="Personal: удалить и у собеседника. Group/channel: только для owner — удалить чат целиком."),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Удалить чат / выйти из группы или канала.

    Логика:
    • personal chat:
        – for_everyone=True  → soft-delete у обоих (Chat.deleted_at)
        – for_everyone=False → ChatParticipant.deleted_for_user_at, чат остаётся у собеседника
    • group / channel:
        – обычный участник → выходит из чата (ChatParticipant удаляется).
        – owner: если он один — soft-delete; иначе передаём владение самому
          старому участнику (по joined_at), затем удаляем себя.
        – admin: просто выходит. Если он был последним — чат soft-удаляется.
    """
    # ── Идемпотентность ───────────────────────────────────────
    # Если чата уже нет (soft-deleted) или текущий пользователь не участник —
    # значит чат уже считался удалённым у этого юзера. Возвращаем 200,
    # чтобы клиент мог почистить локальный кэш и не зависал на ошибках.
    chat_res = await db.execute(select(Chat).where(Chat.id == chat_id))
    chat = chat_res.scalar_one_or_none()
    if chat is None:
        return {"ok": True, "action": "already_deleted"}

    my_part = await _get_participant(chat_id, current_user.id, db)
    if my_part is None:
        return {"ok": True, "action": "already_deleted"}
    if chat.deleted_at is not None:
        return {"ok": True, "action": "already_deleted"}

    # ── Личный чат ─────────────────────────────────────────────
    if chat.type == "personal":
        if for_everyone:
            # Удалить у обоих — soft-delete всего чата.
            await db.execute(
                update(Chat)
                .where(Chat.id == chat_id)
                .values(deleted_at=datetime.now(timezone.utc))
            )
            await db.commit()
            return {"ok": True, "action": "deleted"}
        # Удалить только у себя — пометить участника, чат остаётся.
        await db.execute(
            update(ChatParticipant)
            .where(
                ChatParticipant.chat_id == chat_id,
                ChatParticipant.user_id == current_user.id,
            )
            .values(deleted_for_user_at=datetime.now(timezone.utc))
        )
        await db.commit()
        return {"ok": True, "action": "deleted_for_self"}

    # ── group / channel ────────────────────────────────────────

    # Owner может удалить группу/канал целиком — for_everyone=True.
    if for_everyone and my_part.role == "owner":
        await db.execute(
            delete(ChatParticipant).where(ChatParticipant.chat_id == chat_id)
        )
        await db.execute(
            update(Chat)
            .where(Chat.id == chat_id)
            .values(deleted_at=datetime.now(timezone.utc))
        )
        await db.commit()
        return {"ok": True, "action": "deleted"}
    if for_everyone and my_part.role != "owner":
        raise HTTPException(status_code=403, detail="Only owner can delete this chat for everyone")

    parts_res = await db.execute(
        select(ChatParticipant)
        .where(ChatParticipant.chat_id == chat_id)
        .order_by(ChatParticipant.joined_at.asc())
    )
    all_parts = parts_res.scalars().all()

    # Если уходящий — последний человек, чат удаляется.
    if len(all_parts) <= 1:
        await db.execute(
            delete(ChatParticipant).where(ChatParticipant.chat_id == chat_id)
        )
        await db.execute(
            update(Chat)
            .where(Chat.id == chat_id)
            .values(deleted_at=datetime.now(timezone.utc))
        )
        await db.commit()
        return {"ok": True, "action": "deleted"}

    # Если уходящий — owner, передаём владение.
    if my_part.role == "owner":
        # Самый старый участник, не считая текущего.
        successor = next(
            (p for p in all_parts if p.user_id != current_user.id),
            None,
        )
        if successor is None:
            # Должно быть невозможно — len > 1 уже отработали выше.
            await db.execute(
                update(Chat)
                .where(Chat.id == chat_id)
                .values(deleted_at=datetime.now(timezone.utc))
            )
            await db.commit()
            return {"ok": True, "action": "deleted"}
        await db.execute(
            update(ChatParticipant)
            .where(
                ChatParticipant.chat_id == chat_id,
                ChatParticipant.user_id == successor.user_id,
            )
            .values(role="owner")
        )

    # Удаляем уходящего из участников.
    await db.execute(
        delete(ChatParticipant).where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == current_user.id,
        )
    )
    await db.commit()
    return {"ok": True, "action": "left"}


# ─────────────────────────────────────────────────────────────────
# 🔕 PATCH /chats/{chat_id}/notifications — вкл/выкл уведомления (mute)
# ─────────────────────────────────────────────────────────────────

@router.patch("/{chat_id}/notifications")
async def set_chat_notifications(
    chat_id: UUID,
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Включить или выключить уведомления для текущего пользователя в чате.

    Body: {"enabled": bool} или {"muted": bool}.
    """
    await _assert_participant(chat_id, current_user.id, db)

    if "enabled" in body:
        enabled = bool(body["enabled"])
    elif "muted" in body:
        enabled = not bool(body["muted"])
    else:
        raise HTTPException(status_code=400, detail="Provide 'enabled' or 'muted'")

    await db.execute(
        update(ChatParticipant)
        .where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == current_user.id,
        )
        .values(notifications_enabled=enabled)
    )
    await db.commit()
    return {"ok": True, "enabled": enabled, "muted": not enabled}


# ─────────────────────────────────────────────────────────────────
# ✅ POST /chats/{chat_id}/read — отметить как прочитанные
# ─────────────────────────────────────────────────────────────────

@router.post("/{chat_id}/read")
async def mark_as_read(
    chat_id: UUID,
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    message_id = body.get("message_id")
    read_at = datetime.now(timezone.utc)
    read_msg = None

    values = {"unread_count": 0}
    if message_id:
        try:
            values["last_read_message_id"] = UUID(str(message_id))
            read_res = await db.execute(
                select(Message).where(Message.id == values["last_read_message_id"])
            )
            read_msg = read_res.scalar_one_or_none()
        except (ValueError, AttributeError):
            pass

    await db.execute(
        update(ChatParticipant)
        .where(
            ChatParticipant.chat_id == chat_id,
            ChatParticipant.user_id == current_user.id,
        )
        .values(**values)
    )
    if read_msg is not None:
        await db.execute(
            update(Message)
            .where(
                Message.chat_id == chat_id,
                Message.sender_id != current_user.id,
                Message.created_at <= read_msg.created_at,
                Message.read_at.is_(None),
            )
            .values(read_at=read_at)
        )
    await db.commit()

    # Дублируем уведомление по WS — иначе если WS-канал у читателя
    # был оборван и read пришёл только по HTTP, отправитель никогда
    # не получит «двойную галочку».
    if message_id:
        try:
            from .ws import active_connections, _get_chat_participants
            payload = {
                "event":      "read",
                "chat_id":    str(chat_id),
                "user_id":    str(current_user.id),
                "message_id": str(message_id),
                "read_at":    read_at.isoformat(),
            }
            participants = await _get_chat_participants(
                str(chat_id), str(current_user.id),
            )
            for pid in participants:
                ws = active_connections.get(pid)
                if ws is None:
                    continue
                try:
                    await ws.send_json(payload)
                except Exception:
                    active_connections.pop(pid, None)
        except Exception:
            # WS-нотификация лучшая попытка; при сбое HTTP-логика
            # всё равно вернёт ok.
            pass

    return {"ok": True}


# ─────────────────────────────────────────────────────────────────
