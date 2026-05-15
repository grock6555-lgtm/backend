from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit import log_action
from ..auth import check_csrf, client_ip, require_admin
from ..db import get_db
from ..models import Chat, ChatParticipant, Message, User, UserSession
from ..templating import templates


router = APIRouter(prefix="/users")


_ALLOWED_SORTS = {
    "created_at": User.created_at,
    "last_seen_at": User.last_seen_at,
    "username": User.username,
}


@router.get("", response_class=HTMLResponse)
async def list_users(
    request: Request,
    q: str = Query("", max_length=100),
    page: int = Query(1, ge=1),
    sort: str = Query("created_at"),
    direction: str = Query("desc"),
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    per_page = 50

    sort_col = _ALLOWED_SORTS.get(sort, User.created_at)
    order = sort_col.desc() if direction == "desc" else sort_col.asc()
    # nullslast чтобы юзеры без last_seen падали в конец, а не в начало.
    try:
        order = order.nullslast()
    except AttributeError:
        pass

    base = select(User)
    if q:
        like = f"%{q.lower()}%"
        # Точечный поиск по UUID — удобно админу вставить id из тикета.
        try:
            base = base.where(User.id == UUID(q))
        except (ValueError, TypeError):
            base = base.where(or_(
                User.username.ilike(like),
                User.email.ilike(like),
                User.display_name.ilike(like),
                User.bio.ilike(like),
            ))

    rows = (await db.execute(
        base.order_by(order).limit(per_page).offset((page - 1) * per_page)
    )).scalars().all()

    user_ids = [u.id for u in rows]

    msg_counts: dict = {}
    chat_counts: dict = {}
    if user_ids:
        m_res = await db.execute(
            select(Message.sender_id, func.count())
            .where(Message.sender_id.in_(user_ids), Message.deleted_at.is_(None))
            .group_by(Message.sender_id)
        )
        msg_counts = {uid: cnt for uid, cnt in m_res.all()}

        c_res = await db.execute(
            select(ChatParticipant.user_id, func.count())
            .where(ChatParticipant.user_id.in_(user_ids))
            .group_by(ChatParticipant.user_id)
        )
        chat_counts = {uid: cnt for uid, cnt in c_res.all()}

    return templates.TemplateResponse(
        "users_list.html",
        {
            "request":     request,
            "me":          me,
            "users":       rows,
            "msg_counts":  msg_counts,
            "chat_counts": chat_counts,
            "q":           q,
            "page":        page,
            "sort":        sort,
            "direction":   direction,
            "has_next":    len(rows) == per_page,
        },
    )


@router.get("/{user_id}", response_class=HTMLResponse)
async def user_detail(
    user_id: UUID,
    request: Request,
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user:
        raise HTTPException(404, "Пользователь не найден")

    # Stats
    total_messages = (await db.execute(
        select(func.count()).select_from(Message)
        .where(Message.sender_id == user_id, Message.deleted_at.is_(None))
    )).scalar() or 0

    last_msg_at = (await db.execute(
        select(func.max(Message.created_at))
        .where(Message.sender_id == user_id, Message.deleted_at.is_(None))
    )).scalar()

    # Сессии / устройства.
    sessions = (await db.execute(
        select(UserSession)
        .where(UserSession.user_id == user_id)
        .order_by(UserSession.last_active_at.desc().nullslast())
        .limit(20)
    )).scalars().all()

    # Чаты, в которых юзер.
    chats_rows = (await db.execute(
        select(ChatParticipant, Chat)
        .join(Chat, Chat.id == ChatParticipant.chat_id)
        .where(ChatParticipant.user_id == user_id, Chat.deleted_at.is_(None))
        .order_by(Chat.last_message_at.desc().nullslast())
        .limit(50)
    )).all()
    chats = [
        {"chat": chat, "role": part.role, "joined_at": part.joined_at}
        for part, chat in chats_rows
    ]

    # Последние 30 сообщений.
    recent_msgs = (await db.execute(
        select(Message)
        .where(Message.sender_id == user_id, Message.deleted_at.is_(None))
        .order_by(Message.created_at.desc())
        .limit(30)
    )).scalars().all()

    chat_titles: dict = {}
    if recent_msgs:
        chat_ids = list({m.chat_id for m in recent_msgs})
        ct_rows = await db.execute(
            select(Chat.id, Chat.title, Chat.type).where(Chat.id.in_(chat_ids))
        )
        chat_titles = {row[0]: {"title": row[1], "type": row[2]} for row in ct_rows.all()}

    return templates.TemplateResponse(
        "user_detail.html",
        {
            "request":        request,
            "me":             me,
            "user":           user,
            "total_messages": total_messages,
            "total_chats":    len(chats),
            "last_msg_at":    last_msg_at,
            "sessions":       sessions,
            "chats":          chats,
            "recent_msgs":    recent_msgs,
            "chat_titles":    chat_titles,
        },
    )


@router.post("/{user_id}/ban")
async def ban_user(
    user_id: UUID,
    request: Request,
    csrf_token: str = Form(...),
    reason: str = Form("", max_length=500),
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    check_csrf(request, csrf_token)
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user:
        raise HTTPException(404)
    user.deleted_at = datetime.now(timezone.utc)
    await db.commit()
    await log_action(
        db,
        admin_id=me["id"],
        action="ban_user",
        target_type="user",
        target_id=str(user_id),
        extra={"reason": reason} if reason else None,
        ip=client_ip(request),
    )
    return RedirectResponse(f"/users/{user_id}", status_code=303)


@router.post("/{user_id}/unban")
async def unban_user(
    user_id: UUID,
    request: Request,
    csrf_token: str = Form(...),
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    check_csrf(request, csrf_token)
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user:
        raise HTTPException(404)
    user.deleted_at = None
    await db.commit()
    await log_action(
        db,
        admin_id=me["id"],
        action="unban_user",
        target_type="user",
        target_id=str(user_id),
        ip=client_ip(request),
    )
    return RedirectResponse(f"/users/{user_id}", status_code=303)


@router.post("/{user_id}/wipe-messages")
async def wipe_user_messages(
    user_id: UUID,
    request: Request,
    csrf_token: str = Form(...),
    reason: str = Form("", max_length=500),
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Soft-delete всех сообщений юзера. Жёсткое удаление не делаем —
    юзер вернётся на бэкенд через WS и хочется чтобы они исчезли у всех."""
    check_csrf(request, csrf_token)
    now = datetime.now(timezone.utc)
    res = await db.execute(
        update(Message)
        .where(Message.sender_id == user_id, Message.deleted_at.is_(None))
        .values(deleted_at=now)
    )
    await db.commit()
    await log_action(
        db,
        admin_id=me["id"],
        action="wipe_user_messages",
        target_type="user",
        target_id=str(user_id),
        extra={"reason": reason or None, "rowcount": res.rowcount},
        ip=client_ip(request),
    )
    return RedirectResponse(f"/users/{user_id}", status_code=303)


@router.post("/{user_id}/sessions/{session_id}/revoke")
async def revoke_session(
    user_id: UUID,
    session_id: UUID,
    request: Request,
    csrf_token: str = Form(...),
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    check_csrf(request, csrf_token)
    sess = (await db.execute(
        select(UserSession).where(
            UserSession.id == session_id,
            UserSession.user_id == user_id,
        )
    )).scalar_one_or_none()
    if not sess:
        raise HTTPException(404)
    sess.revoked_at = datetime.now(timezone.utc)
    await db.commit()
    await log_action(
        db,
        admin_id=me["id"],
        action="revoke_session",
        target_type="user_session",
        target_id=str(session_id),
        extra={"user_id": str(user_id)},
        ip=client_ip(request),
    )
    return RedirectResponse(f"/users/{user_id}", status_code=303)
