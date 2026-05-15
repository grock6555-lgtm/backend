from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import case, or_, select
from uuid import UUID
from datetime import datetime, timezone, timedelta
import secrets

from ..database import get_db
from ..models import Chat, ChatParticipant, User, ChatInvite, ChatJoinRequest
from ..auth import get_current_user
from .chat_common import _build_chat_response, _get_participant

router = APIRouter()

INVITE_TTL = timedelta(hours=24)


def _generate_invite_code() -> str:
    # 12 символов URL-safe — ≈72 бит энтропии, достаточно против перебора.
    return secrets.token_urlsafe(9)[:12]

# 🔍 GET /chats/search/channels?q=...  — публичный поиск каналов
# ─────────────────────────────────────────────────────────────────

@router.get("/search/channels")
async def search_channels(
    q: str = "",
    limit: int = 20,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = q.strip().lstrip("@#")
    if not query:
        return []
    if limit <= 0 or limit > 50:
        limit = 20

    # Все ID каналов, в которых текущий пользователь уже состоит —
    # отдаём результат, помечая is_member, чтобы клиент мог скрыть
    # кнопку «Подписаться».
    my_part = await db.execute(
        select(ChatParticipant.chat_id).where(
            ChatParticipant.user_id == current_user.id,
        )
    )
    my_chat_ids = {row[0] for row in my_part.all()}

    pattern = f"%{query}%"
    prefix = f"{query}%"
    result = await db.execute(
        select(Chat)
        .where(
            Chat.type == "channel",
            Chat.deleted_at.is_(None),
            Chat.is_public.is_(True),  # приватные каналы в поиск не попадают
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
    channels = result.scalars().all()

    out = []
    for ch in channels:
        # Считаем подписчиков
        cnt_res = await db.execute(
            select(ChatParticipant).where(ChatParticipant.chat_id == ch.id)
        )
        subs = len(cnt_res.scalars().all())
        out.append({
            "id":                str(ch.id),
            "type":              "channel",
            "title":             ch.title,
            "name":              ch.title,
            "description":       ch.description,
            "avatar_url":        ch.avatar_url,
            "avatarUrl":         ch.avatar_url,
            "subscribers":       subs,
            "is_member":         ch.id in my_chat_ids,
            "isMember":          ch.id in my_chat_ids,
            "is_public":         True,
            "isPublic":          True,
            "requires_approval": bool(ch.requires_approval),
            "requiresApproval":  bool(ch.requires_approval),
        })
    return out


# ─────────────────────────────────────────────────────────────────
# 🔍 GET /chats/search/groups?q=... — поиск публичных групп
# ─────────────────────────────────────────────────────────────────

@router.get("/search/groups")
async def search_groups(
    q: str = "",
    limit: int = 20,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = q.strip().lstrip("@#")
    if not query:
        return []
    if limit <= 0 or limit > 50:
        limit = 20

    my_part = await db.execute(
        select(ChatParticipant.chat_id).where(
            ChatParticipant.user_id == current_user.id,
        )
    )
    my_chat_ids = {row[0] for row in my_part.all()}

    pattern = f"%{query}%"
    prefix = f"{query}%"
    result = await db.execute(
        select(Chat)
        .where(
            Chat.type == "group",
            Chat.deleted_at.is_(None),
            Chat.is_public.is_(True),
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
    groups = result.scalars().all()

    out = []
    for g in groups:
        cnt_res = await db.execute(
            select(ChatParticipant).where(ChatParticipant.chat_id == g.id)
        )
        members_count = len(cnt_res.scalars().all())
        out.append({
            "id":                str(g.id),
            "type":              "group",
            "title":             g.title,
            "name":              g.title,
            "description":       g.description,
            "avatar_url":        g.avatar_url,
            "avatarUrl":         g.avatar_url,
            "subscribers":       members_count,  # generic: членство
            "members":           members_count,
            "is_member":         g.id in my_chat_ids,
            "isMember":          g.id in my_chat_ids,
            "is_public":         True,
            "isPublic":          True,
            "requires_approval": bool(g.requires_approval),
            "requiresApproval":  bool(g.requires_approval),
        })
    return out


# ─────────────────────────────────────────────────────────────────
# 🔔 POST /chats/{chat_id}/join — публичное присоединение к каналу/группе
# ─────────────────────────────────────────────────────────────────

@router.post("/{chat_id}/join", status_code=200)
async def join_chat(
    chat_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    chat_res = await db.execute(
        select(Chat).where(Chat.id == chat_id, Chat.deleted_at.is_(None))
    )
    chat = chat_res.scalar_one_or_none()
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")
    if chat.type not in ("channel", "group"):
        raise HTTPException(
            status_code=403,
            detail="Only channels and groups can be joined publicly",
        )
    if not chat.is_public:
        raise HTTPException(
            status_code=403,
            detail="This chat is private. Join by invite code.",
        )

    existing = await _get_participant(chat_id, current_user.id, db)
    if existing:
        return await _build_chat_response(chat, current_user.id, db)

    if chat.requires_approval:
        # Создаём заявку (или возвращаем уже существующую pending)
        pending_res = await db.execute(
            select(ChatJoinRequest).where(
                ChatJoinRequest.chat_id == chat_id,
                ChatJoinRequest.user_id == current_user.id,
                ChatJoinRequest.status == "pending",
            )
        )
        pending = pending_res.scalar_one_or_none()
        if not pending:
            db.add(ChatJoinRequest(
                chat_id=chat_id,
                user_id=current_user.id,
                status="pending",
            ))
            await db.commit()
        return {
            "status":  "pending",
            "chat_id": str(chat_id),
            "detail":  "Заявка отправлена. Ожидайте одобрения администратора.",
        }

    db.add(ChatParticipant(chat_id=chat_id, user_id=current_user.id, role="member"))
    await db.commit()
    await db.refresh(chat)
    return await _build_chat_response(chat, current_user.id, db)


# ─────────────────────────────────────────────────────────────────
# 🎟  Invite-коды и присоединение по коду
# ─────────────────────────────────────────────────────────────────

def _invite_url(code: str) -> str:
    return f"nexus://join/{code}"


def _serialize_invite(inv: ChatInvite) -> dict:
    return {
        "code":       inv.token,
        "chat_id":    str(inv.chat_id),
        "created_at": inv.created_at.isoformat() if inv.created_at else None,
        "expires_at": inv.expires_at.isoformat() if inv.expires_at else None,
        "revoked":    inv.revoked_at is not None,
        "url":        _invite_url(inv.token),
    }


@router.post("/{chat_id}/invites", status_code=201)
async def create_invite(
    chat_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    chat_res = await db.execute(
        select(Chat).where(Chat.id == chat_id, Chat.deleted_at.is_(None))
    )
    chat = chat_res.scalar_one_or_none()
    if not chat:
        raise HTTPException(status_code=404, detail="Chat not found")
    if chat.type not in ("channel", "group"):
        raise HTTPException(status_code=400, detail="Invites are for channels and groups only")

    my_part = await _get_participant(chat_id, current_user.id, db)
    if not my_part or my_part.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can create invites")

    # Генерируем уникальный код (12 символов, коллизии маловероятны)
    code = None
    for _ in range(5):
        candidate = _generate_invite_code()
        check = await db.execute(select(ChatInvite).where(ChatInvite.token == candidate))
        if not check.scalar_one_or_none():
            code = candidate
            break
    if not code:
        raise HTTPException(status_code=500, detail="Failed to generate invite code")

    now = datetime.now(timezone.utc)
    invite = ChatInvite(
        chat_id=chat_id,
        created_by=current_user.id,
        token=code,
        expires_at=now + INVITE_TTL,
        max_uses=999999,  # фактически без ограничения по числу использований
        uses=0,
    )
    db.add(invite)
    await db.commit()
    await db.refresh(invite)
    return _serialize_invite(invite)


@router.get("/{chat_id}/invites")
async def list_invites(
    chat_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    my_part = await _get_participant(chat_id, current_user.id, db)
    if not my_part or my_part.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can list invites")

    res = await db.execute(
        select(ChatInvite)
        .where(ChatInvite.chat_id == chat_id)
        .order_by(ChatInvite.created_at.desc())
        .limit(50)
    )
    return [_serialize_invite(i) for i in res.scalars().all()]


@router.delete("/{chat_id}/invites/{code}", status_code=204)
async def revoke_invite(
    chat_id: UUID,
    code: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    my_part = await _get_participant(chat_id, current_user.id, db)
    if not my_part or my_part.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can revoke invites")

    res = await db.execute(
        select(ChatInvite).where(
            ChatInvite.token == code,
            ChatInvite.chat_id == chat_id,
        )
    )
    inv = res.scalar_one_or_none()
    if not inv:
        raise HTTPException(status_code=404, detail="Invite not found")

    if inv.revoked_at is None:
        inv.revoked_at = datetime.now(timezone.utc)
        await db.commit()
    return None


@router.post("/join-by-code", status_code=200)
async def join_by_code(
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    code = (body.get("code") or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="Code is required")

    res = await db.execute(select(ChatInvite).where(ChatInvite.token == code))
    inv = res.scalar_one_or_none()
    if not inv:
        raise HTTPException(status_code=404, detail="Неверный код приглашения")
    if inv.revoked_at is not None:
        raise HTTPException(status_code=410, detail="Приглашение отозвано")
    now = datetime.now(timezone.utc)
    expires_at = inv.expires_at
    if expires_at and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at and expires_at < now:
        raise HTTPException(status_code=410, detail="Срок действия приглашения истёк")

    chat_res = await db.execute(
        select(Chat).where(Chat.id == inv.chat_id, Chat.deleted_at.is_(None))
    )
    chat = chat_res.scalar_one_or_none()
    if not chat:
        raise HTTPException(status_code=404, detail="Чат недоступен")

    existing = await _get_participant(chat.id, current_user.id, db)
    if existing:
        return await _build_chat_response(chat, current_user.id, db)

    if chat.requires_approval:
        pending_res = await db.execute(
            select(ChatJoinRequest).where(
                ChatJoinRequest.chat_id == chat.id,
                ChatJoinRequest.user_id == current_user.id,
                ChatJoinRequest.status == "pending",
            )
        )
        pending = pending_res.scalar_one_or_none()
        if not pending:
            db.add(ChatJoinRequest(
                chat_id=chat.id,
                user_id=current_user.id,
                invite_code=code,
                status="pending",
            ))
            await db.commit()
        return {
            "status":  "pending",
            "chat_id": str(chat.id),
            "detail":  "Заявка отправлена. Ожидайте одобрения администратора.",
        }

    db.add(ChatParticipant(chat_id=chat.id, user_id=current_user.id, role="member"))
    inv.uses = (inv.uses or 0) + 1
    await db.commit()
    await db.refresh(chat)
    return await _build_chat_response(chat, current_user.id, db)


# ─────────────────────────────────────────────────────────────────
# 📥 Заявки на вступление (для админов канала)
# ─────────────────────────────────────────────────────────────────

@router.get("/{chat_id}/join-requests")
async def list_join_requests(
    chat_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    my_part = await _get_participant(chat_id, current_user.id, db)
    if not my_part or my_part.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can view requests")

    res = await db.execute(
        select(ChatJoinRequest, User)
        .join(User, User.id == ChatJoinRequest.user_id)
        .where(
            ChatJoinRequest.chat_id == chat_id,
            ChatJoinRequest.status == "pending",
        )
        .order_by(ChatJoinRequest.created_at.desc())
    )
    out = []
    for req, user in res.all():
        out.append({
            "user_id":      str(user.id),
            "username":     user.username,
            "display_name": user.display_name,
            "avatar_url":   user.avatar_url,
            "created_at":   req.created_at.isoformat() if req.created_at else None,
            "invite_code":  req.invite_code,
        })
    return out


@router.post("/{chat_id}/join-requests/{user_id}", status_code=200)
async def decide_join_request(
    chat_id: UUID,
    user_id: UUID,
    body: dict,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    action = (body.get("action") or "").strip().lower()
    if action not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="action must be 'approve' or 'reject'")

    my_part = await _get_participant(chat_id, current_user.id, db)
    if not my_part or my_part.role not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only admins can decide requests")

    res = await db.execute(
        select(ChatJoinRequest).where(
            ChatJoinRequest.chat_id == chat_id,
            ChatJoinRequest.user_id == user_id,
            ChatJoinRequest.status == "pending",
        )
    )
    req = res.scalar_one_or_none()
    if not req:
        raise HTTPException(status_code=404, detail="Pending request not found")

    now = datetime.now(timezone.utc)
    req.decided_at = now
    req.decided_by = current_user.id

    if action == "approve":
        existing = await _get_participant(chat_id, user_id, db)
        if not existing:
            db.add(ChatParticipant(chat_id=chat_id, user_id=user_id, role="member"))
        req.status = "approved"
    else:
        req.status = "rejected"

    await db.commit()
    return {"status": req.status, "user_id": str(user_id)}


# ─────────────────────────────────────────────────────────────────
