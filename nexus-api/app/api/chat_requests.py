from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from uuid import UUID
from datetime import datetime, timezone

from ..database import get_db
from ..models import (
    Chat, ChatParticipant, User, Message, MessageRequest,
    UserBlocked,
)
from ..auth import get_current_user
from .chat_common import _build_chat_response

router = APIRouter()

# 📥 Заявки на личные сообщения
# ─────────────────────────────────────────────────────────────────

def _request_payload(req: MessageRequest, other: User, incoming: bool) -> dict:
    return {
        "id": str(req.id),
        "status": req.status,
        "incoming": incoming,
        "first_message_text": req.first_message_text,
        "chat_id": str(req.chat_id) if req.chat_id else None,
        "created_at": req.created_at.isoformat() if req.created_at else None,
        "decided_at": req.decided_at.isoformat() if req.decided_at else None,
        "user": {
            "id": str(other.id),
            "username": other.username,
            "display_name": other.display_name,
            "avatar_url": other.avatar_url,
        },
    }


async def _find_personal_chat(
    db: AsyncSession,
    first_user_id: UUID,
    second_user_id: UUID,
) -> Chat | None:
    result = await db.execute(
        select(Chat)
        .join(ChatParticipant, ChatParticipant.chat_id == Chat.id)
        .where(
            Chat.type == "personal",
            Chat.deleted_at.is_(None),
            ChatParticipant.user_id == first_user_id,
        )
    )
    for chat in result.scalars().all():
        other = await db.execute(
            select(ChatParticipant).where(
                ChatParticipant.chat_id == chat.id,
                ChatParticipant.user_id == second_user_id,
            )
        )
        if other.scalar_one_or_none():
            return chat
    return None


async def _create_personal_chat(
    db: AsyncSession,
    first_user_id: UUID,
    second_user_id: UUID,
) -> Chat:
    existing = await _find_personal_chat(db, first_user_id, second_user_id)
    if existing:
        return existing
    chat = Chat(type="personal", title=None, created_by=first_user_id)
    db.add(chat)
    await db.flush()
    db.add(ChatParticipant(chat_id=chat.id, user_id=first_user_id, role="member"))
    db.add(ChatParticipant(chat_id=chat.id, user_id=second_user_id, role="member"))
    return chat


@router.get("/message-requests")
async def list_message_requests(
    box: str = Query("incoming", pattern="^(incoming|outgoing)$"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    incoming = box == "incoming"
    query = (
        select(MessageRequest, User)
        .join(
            User,
            User.id == (
                MessageRequest.from_user_id
                if incoming
                else MessageRequest.to_user_id
            ),
        )
        .where(
            MessageRequest.to_user_id == current_user.id
            if incoming
            else MessageRequest.from_user_id == current_user.id,
            MessageRequest.status == "pending",
        )
        .order_by(MessageRequest.created_at.desc())
    )
    result = await db.execute(query)
    return [_request_payload(req, user, incoming) for req, user in result.all()]


@router.post("/message-requests", status_code=201)
async def create_message_request(
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        to_user_id = UUID(str(body.get("to_user_id", "")))
    except (ValueError, AttributeError):
        raise HTTPException(status_code=400, detail="Invalid to_user_id")
    if to_user_id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot request yourself")

    peer_res = await db.execute(
        select(User).where(User.id == to_user_id, User.deleted_at.is_(None))
    )
    peer = peer_res.scalar_one_or_none()
    if not peer:
        raise HTTPException(status_code=404, detail="User not found")

    blocked_res = await db.execute(
        select(UserBlocked).where(
            UserBlocked.user_id == to_user_id,
            UserBlocked.blocked_user_id == current_user.id,
        )
    )
    if blocked_res.scalar_one_or_none():
        raise HTTPException(status_code=403, detail="User is unavailable")

    existing_chat = await _find_personal_chat(db, current_user.id, to_user_id)
    if existing_chat:
        return {
            "status": "accepted",
            "chat": await _build_chat_response(existing_chat, current_user.id, db),
        }

    text = (body.get("text") or "").strip()[:1000] or None
    existing_req = await db.execute(
        select(MessageRequest).where(
            MessageRequest.from_user_id == current_user.id,
            MessageRequest.to_user_id == to_user_id,
            MessageRequest.status == "pending",
        )
    )
    req = existing_req.scalar_one_or_none()
    if req is None:
        req = MessageRequest(
            from_user_id=current_user.id,
            to_user_id=to_user_id,
            first_message_text=text,
        )
        db.add(req)
    elif text:
        req.first_message_text = text

    await db.commit()
    await db.refresh(req)
    return {"status": "pending", "request": _request_payload(req, peer, False)}


@router.post("/message-requests/{request_id}")
async def decide_message_request(
    request_id: UUID,
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    action = str(body.get("action") or "").lower()
    if action not in {"accept", "reject", "block", "report"}:
        raise HTTPException(status_code=400, detail="Invalid action")

    result = await db.execute(
        select(MessageRequest, User).join(
            User,
            User.id == MessageRequest.from_user_id,
        ).where(
            MessageRequest.id == request_id,
            MessageRequest.to_user_id == current_user.id,
            MessageRequest.status == "pending",
        )
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=404, detail="Pending request not found")
    req, sender = row

    now = datetime.now(timezone.utc)
    if action == "accept":
        chat = await _create_personal_chat(db, req.from_user_id, req.to_user_id)
        req.status = "accepted"
        req.chat_id = chat.id
        req.decided_at = now

        if req.first_message_text:
            msg = Message(
                chat_id=chat.id,
                sender_id=req.from_user_id,
                text=req.first_message_text,
            )
            db.add(msg)
            await db.flush()
            chat.last_message_id = msg.id
            chat.last_message_at = msg.created_at
            chat.last_message_snippet = msg.text[:50]
            chat.last_message_sender_id = msg.sender_id

        await db.commit()
        await db.refresh(chat)
        return {
            "status": "accepted",
            "chat": await _build_chat_response(chat, current_user.id, db),
        }

    req.status = "reported" if action == "report" else "rejected"
    req.decided_at = now
    if action == "report":
        req.report_reason = str(body.get("reason") or "")[:1000] or "reported"
    if action == "block":
        existing = await db.execute(
            select(UserBlocked).where(
                UserBlocked.user_id == current_user.id,
                UserBlocked.blocked_user_id == req.from_user_id,
            )
        )
        if not existing.scalar_one_or_none():
            db.add(
                UserBlocked(
                    user_id=current_user.id,
                    blocked_user_id=req.from_user_id,
                )
            )
    await db.commit()
    return {"status": req.status, "user_id": str(sender.id)}


# ─────────────────────────────────────────────────────────────────
