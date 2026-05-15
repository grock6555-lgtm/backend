from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Text, case, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import get_current_user
from ..database import get_db
from ..models import Chat, ChatParticipant, Message, User

router = APIRouter(prefix="/search", tags=["search"])


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _attachment_text() -> Text:
    return cast(Message.attachments, Text)


def _message_preview(msg: Message) -> str:
    text = (msg.text or "").strip()
    if text:
        return text
    attachments = msg.attachments or []
    if attachments:
        first = attachments[0] if isinstance(attachments[0], dict) else {}
        name = str(first.get("name") or "").strip()
        if name:
            return name
        return str(first.get("type") or "file")
    return ""


@router.get("")
async def global_search(
    q: str = Query("", max_length=200),
    type: str = Query("all", pattern="^(all|messages|files|media|links|users|groups|channels)$"),
    from_user_id: UUID | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    only_files: bool = False,
    only_links: bool = False,
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = q.strip()
    pattern = f"%{query}%"
    prefix = f"{query}%"
    want_all = type == "all"
    result: dict[str, list[dict]] = {
        "messages": [],
        "users": [],
        "groups": [],
        "channels": [],
    }

    if not query and not only_files and not only_links and not from_user_id and not date_from and not date_to:
        return result

    if want_all or type in {"messages", "files", "media", "links"} or only_files or only_links:
        conditions = [
            ChatParticipant.user_id == current_user.id,
            Message.deleted_at.is_(None),
            or_(Message.hidden_for.is_(None), ~Message.hidden_for.any(str(current_user.id))),
        ]
        if query:
            conditions.append(
                or_(
                    Message.text.ilike(pattern),
                    User.display_name.ilike(pattern),
                    User.username.ilike(pattern),
                    _attachment_text().ilike(pattern),
                    Chat.title.ilike(pattern),
                )
            )
        if from_user_id:
            conditions.append(Message.sender_id == from_user_id)
        start = _parse_dt(date_from)
        end = _parse_dt(date_to)
        if start:
            conditions.append(Message.created_at >= start)
        if end:
            conditions.append(Message.created_at <= end)
        if only_files or type == "files":
            conditions.append(_attachment_text().notin_(["null", "[]"]))
        if only_links or type == "links":
            conditions.append(or_(Message.text.ilike("%http://%"), Message.text.ilike("%https://%")))
        if type == "media":
            conditions.append(
                or_(
                    _attachment_text().ilike("%image%"),
                    _attachment_text().ilike("%video%"),
                    _attachment_text().ilike("%voice%"),
                    _attachment_text().ilike("%audio%"),
                )
            )

        rows = await db.execute(
            select(Message, User, Chat)
            .join(ChatParticipant, ChatParticipant.chat_id == Message.chat_id)
            .join(User, User.id == Message.sender_id)
            .join(Chat, Chat.id == Message.chat_id)
            .where(*conditions)
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
        for msg, sender, chat in rows.all():
            result["messages"].append(
                {
                    "id": str(msg.id),
                    "chat_id": str(msg.chat_id),
                    "chat_title": chat.title,
                    "chat_type": chat.type,
                    "sender_id": str(sender.id),
                    "sender_display_name": sender.display_name,
                    "sender_avatar_url": sender.avatar_url,
                    "text": msg.text or "",
                    "preview": _message_preview(msg),
                    "attachments": msg.attachments or [],
                    "created_at": msg.created_at.isoformat() if msg.created_at else None,
                    "kind": "link"
                    if "http://" in (msg.text or "") or "https://" in (msg.text or "")
                    else ("file" if msg.attachments else "message"),
                }
            )

    if (want_all or type == "users") and query:
        rows = await db.execute(
            select(User)
            .where(
                User.deleted_at.is_(None),
                User.id != current_user.id,
                or_(
                    User.display_name.ilike(pattern),
                    User.username.ilike(pattern),
                    User.email.ilike(pattern),
                ),
            )
            .order_by(User.display_name.asc())
            .limit(limit)
        )
        result["users"] = [
            {
                "id": str(user.id),
                "username": user.username,
                "display_name": user.display_name,
                "avatar_url": user.avatar_url,
            }
            for user in rows.scalars().all()
        ]

    if (want_all or type in {"groups", "channels"}) and query:
        rows = await db.execute(
            select(Chat)
            .where(
                Chat.deleted_at.is_(None),
                Chat.type.in_(["group", "channel"]),
                or_(Chat.is_public.is_(True), Chat.created_by == current_user.id),
                or_(
                    Chat.title.ilike(pattern),
                    Chat.description.ilike(pattern),
                ),
            )
            .order_by(
                case((Chat.title.ilike(prefix), 0), else_=1),
                Chat.last_message_at.desc().nullslast(),
            )
            .limit(limit)
        )
        for chat in rows.scalars().all():
            bucket = "channels" if chat.type == "channel" else "groups"
            result[bucket].append(
                {
                    "id": str(chat.id),
                    "type": chat.type,
                    "title": chat.title,
                    "description": chat.description,
                    "avatar_url": chat.avatar_url,
                    "is_public": bool(chat.is_public),
                    "requires_approval": bool(chat.requires_approval),
                }
            )

    return result
