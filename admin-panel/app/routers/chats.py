from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit import log_action
from ..auth import check_csrf, client_ip, require_admin
from ..db import get_db
from ..models import Chat, ChatParticipant, Message, User
from ..templating import templates


router = APIRouter(prefix="/chats")


@router.get("", response_class=HTMLResponse)
async def list_chats(
    request: Request,
    q: str = Query("", max_length=100),
    page: int = Query(1, ge=1),
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    per_page = 50
    query = select(Chat).where(Chat.deleted_at.is_(None)).order_by(
        Chat.last_message_at.desc().nullslast(),
        Chat.created_at.desc(),
    )
    if q:
        like = f"%{q.lower()}%"
        query = query.where(or_(
            Chat.title.ilike(like),
            Chat.description.ilike(like),
        ))
    rows = (await db.execute(query.limit(per_page).offset((page - 1) * per_page))).scalars().all()

    return templates.TemplateResponse(
        "chats_list.html",
        {
            "request":  request,
            "me":       me,
            "chats":    rows,
            "q":        q,
            "page":     page,
            "has_next": len(rows) == per_page,
        },
    )


@router.get("/{chat_id}", response_class=HTMLResponse)
async def chat_detail(
    chat_id: UUID,
    request: Request,
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    chat = (await db.execute(select(Chat).where(Chat.id == chat_id))).scalar_one_or_none()
    if not chat:
        raise HTTPException(404, "Чат не найден")

    # Последние 100 сообщений + участники.
    msgs = (await db.execute(
        select(Message)
        .where(Message.chat_id == chat_id, Message.deleted_at.is_(None))
        .order_by(Message.created_at.desc())
        .limit(100)
    )).scalars().all()

    sender_ids = {m.sender_id for m in msgs}
    senders_map: dict[UUID, User] = {}
    if sender_ids:
        senders = (await db.execute(
            select(User).where(User.id.in_(list(sender_ids)))
        )).scalars().all()
        senders_map = {u.id: u for u in senders}

    participants_rows = (await db.execute(
        select(ChatParticipant, User)
        .join(User, User.id == ChatParticipant.user_id)
        .where(ChatParticipant.chat_id == chat_id)
    )).all()
    participants = [
        {"user": user, "role": part.role, "joined_at": part.joined_at}
        for part, user in participants_rows
    ]

    return templates.TemplateResponse(
        "chat_detail.html",
        {
            "request":      request,
            "me":           me,
            "chat":         chat,
            "messages":     list(reversed(msgs)),  # старые → новые
            "senders":      senders_map,
            "participants": participants,
        },
    )


@router.post("/{chat_id}/delete")
async def delete_chat(
    chat_id: UUID,
    request: Request,
    csrf_token: str = Form(...),
    reason: str = Form("", max_length=500),
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    check_csrf(request, csrf_token)
    chat = (await db.execute(select(Chat).where(Chat.id == chat_id))).scalar_one_or_none()
    if not chat:
        raise HTTPException(404)
    chat.deleted_at = datetime.now(timezone.utc)
    await db.commit()
    await log_action(
        db,
        admin_id=me["id"],
        action="delete_chat",
        target_type="chat",
        target_id=str(chat_id),
        extra={"reason": reason} if reason else None,
        ip=client_ip(request),
    )
    return RedirectResponse("/chats", status_code=303)


@router.post("/{chat_id}/messages/{message_id}/delete")
async def delete_message(
    chat_id: UUID,
    message_id: UUID,
    request: Request,
    csrf_token: str = Form(...),
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    check_csrf(request, csrf_token)
    msg = (await db.execute(
        select(Message).where(Message.id == message_id, Message.chat_id == chat_id)
    )).scalar_one_or_none()
    if not msg:
        raise HTTPException(404)
    msg.deleted_at = datetime.now(timezone.utc)
    await db.commit()
    await log_action(
        db,
        admin_id=me["id"],
        action="delete_message",
        target_type="message",
        target_id=str(message_id),
        extra={"chat_id": str(chat_id)},
        ip=client_ip(request),
    )
    return RedirectResponse(f"/chats/{chat_id}", status_code=303)
