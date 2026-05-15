from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import require_admin
from ..db import get_db
from ..models import Admin, AdminAuditLog, Chat, Message, User
from ..templating import templates


router = APIRouter()


@router.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    day_ago = now - timedelta(days=1)
    online_cutoff = now - timedelta(minutes=5)

    # Все запросы — это count(*), грузим за раз. Параллельно асинхронно
    # не выполняется одной сессией, но даже на сотнях тысяч записей это
    # доли секунды.
    total_users   = (await db.execute(select(func.count()).select_from(User))).scalar() or 0
    active_users  = (await db.execute(
        select(func.count()).select_from(User).where(User.deleted_at.is_(None))
    )).scalar() or 0
    banned_users  = total_users - active_users
    total_chats   = (await db.execute(
        select(func.count()).select_from(Chat).where(Chat.deleted_at.is_(None))
    )).scalar() or 0
    total_msgs    = (await db.execute(
        select(func.count()).select_from(Message).where(Message.deleted_at.is_(None))
    )).scalar() or 0
    online_users = (await db.execute(
        select(func.count()).select_from(User).where(
            User.deleted_at.is_(None),
            or_(User.is_online.is_(True), User.last_seen_at >= online_cutoff),
        )
    )).scalar() or 0
    new_users_24h = (await db.execute(
        select(func.count()).select_from(User).where(User.created_at >= day_ago)
    )).scalar() or 0
    messages_24h = (await db.execute(
        select(func.count()).select_from(Message).where(
            Message.deleted_at.is_(None),
            Message.created_at >= day_ago,
        )
    )).scalar() or 0
    active_admins = (await db.execute(
        select(func.count()).select_from(Admin).where(Admin.is_active.is_(True))
    )).scalar() or 0

    recent_users = (await db.execute(
        select(User).order_by(User.created_at.desc().nullslast()).limit(6)
    )).scalars().all()
    recent_chats = (await db.execute(
        select(Chat)
        .where(Chat.deleted_at.is_(None))
        .order_by(Chat.last_message_at.desc().nullslast(), Chat.created_at.desc())
        .limit(6)
    )).scalars().all()
    recent_audit = (await db.execute(
        select(AdminAuditLog)
        .order_by(AdminAuditLog.created_at.desc())
        .limit(8)
    )).scalars().all()

    admin_ids = {row.admin_id for row in recent_audit}
    admins_map = {}
    if admin_ids:
        admins = (await db.execute(
            select(Admin).where(Admin.id.in_(list(admin_ids)))
        )).scalars().all()
        admins_map = {admin.id: admin for admin in admins}

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request":       request,
            "me":            me,
            "total_users":   total_users,
            "active_users":  active_users,
            "banned_users":  banned_users,
            "total_chats":   total_chats,
            "total_msgs":    total_msgs,
            "online_users":  online_users,
            "new_users_24h": new_users_24h,
            "messages_24h":  messages_24h,
            "active_admins": active_admins,
            "recent_users":  recent_users,
            "recent_chats":  recent_chats,
            "recent_audit":  recent_audit,
            "admins":        admins_map,
        },
    )
