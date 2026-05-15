import base64
import hashlib
import hmac
import json
import os
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from uuid import UUID, uuid4
from datetime import datetime, timezone, timedelta
from ..database import get_db, AsyncSessionLocal
from ..auth import get_current_user, get_current_user_ws
from ..models import Chat, ChatParticipant, Message, User, UserSession
from ..schemas import CallStartRequest
from .ws import deliver_or_queue
from ..utils.redis_client import redis_client

router = APIRouter(prefix="/calls", tags=["calls"])

CALL_RING_TTL_SECONDS = 75
CALL_HISTORY_LIMIT = 100


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _call_key(call_id: str) -> str:
    return f"call:{call_id}"


def _signal_queue_key(user_id: str) -> str:
    return f"call_signal_queue:{user_id}"


def _history_key(user_id: str) -> str:
    return f"calls:history:{user_id}"


def _iso_to_ts(value: str | None) -> float:
    if not value:
        return _now().timestamp()
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return _now().timestamp()


async def _trim_history(user_id: str) -> None:
    key = _history_key(user_id)
    try:
        count = await redis_client.zcard(key)
        if count and count > CALL_HISTORY_LIMIT:
            await redis_client.zremrangebyrank(key, 0, count - CALL_HISTORY_LIMIT - 1)
    except Exception:
        pass


async def _save_call_record(record: dict[str, str]) -> None:
    call_id = record["call_id"]
    started_at = record.get("started_at") or _now().isoformat()
    mapping = {k: ("" if v is None else str(v)) for k, v in record.items()}
    await redis_client.hset(_call_key(call_id), mapping=mapping)
    await redis_client.expire(_call_key(call_id), 60 * 60 * 24 * 30)

    score = _iso_to_ts(started_at)
    await redis_client.zadd(_history_key(record["from_user_id"]), {call_id: score})
    if record.get("to_user_id"):
        await redis_client.zadd(_history_key(record["to_user_id"]), {call_id: score})
    await _trim_history(record["from_user_id"])
    if record.get("to_user_id"):
        await _trim_history(record["to_user_id"])


async def _load_call_record(call_id: str | None) -> dict[str, str]:
    if not call_id:
        return {}
    return await redis_client.hgetall(_call_key(call_id))


async def _update_call_from_signal(data: dict, from_user_id: str) -> None:
    call_id = data.get("call_id")
    if not call_id:
        return

    record = await _load_call_record(str(call_id))
    if not record:
        return

    event = str(data.get("event") or "")
    now_iso = _now().isoformat()

    if event == "answer":
        if not record.get("accepted_at"):
            record["accepted_at"] = now_iso
        record["status"] = "active"
    elif event == "reject":
        record["status"] = "declined"
        record["ended_at"] = now_iso
        record["duration_seconds"] = "0"
    elif event == "hangup":
        accepted_at = record.get("accepted_at")
        if accepted_at:
            record["status"] = "completed"
            try:
                started = datetime.fromisoformat(accepted_at)
                duration = max(0, int((_now() - started).total_seconds()))
            except ValueError:
                duration = 0
            record["duration_seconds"] = str(duration)
        else:
            record["status"] = (
                "canceled" if from_user_id == record.get("from_user_id") else "missed"
            )
            record["duration_seconds"] = "0"
        record["ended_at"] = now_iso
    else:
        return

    await _save_call_chat_message(record, from_user_id)
    await _save_call_record(record)


async def _find_or_create_personal_chat(
    first_user_id: str,
    second_user_id: str,
) -> Chat | None:
    async with AsyncSessionLocal() as db:
        first = UUID(first_user_id)
        second = UUID(second_user_id)
        existing = await db.execute(
            select(Chat)
            .join(ChatParticipant, ChatParticipant.chat_id == Chat.id)
            .where(
                Chat.type == "personal",
                Chat.deleted_at.is_(None),
                ChatParticipant.user_id == first,
            )
        )
        for chat in existing.scalars().all():
            other = await db.execute(
                select(ChatParticipant).where(
                    ChatParticipant.chat_id == chat.id,
                    ChatParticipant.user_id == second,
                )
            )
            if other.scalar_one_or_none():
                return chat

        chat = Chat(type="personal", title=None, created_by=first)
        db.add(chat)
        await db.flush()
        db.add(ChatParticipant(chat_id=chat.id, user_id=first, role="member"))
        db.add(ChatParticipant(chat_id=chat.id, user_id=second, role="member"))
        await db.commit()
        await db.refresh(chat)
        return chat


async def _save_call_chat_message(record: dict[str, str], actor_id: str) -> None:
    if record.get("history_message_saved") == "1":
        return
    status = record.get("status") or ""
    if status not in {"missed", "canceled", "declined", "completed"}:
        return
    from_user_id = record.get("from_user_id")
    to_user_id = record.get("to_user_id")
    if not from_user_id or not to_user_id:
        return

    chat = await _find_or_create_personal_chat(from_user_id, to_user_id)
    if chat is None:
        return

    call_type = record.get("call_type") or "audio"
    icon = "📹" if call_type == "video" else "📞"
    if status == "completed":
        duration = record.get("duration_seconds") or "0"
        text = f"{icon} Звонок завершён · {duration} сек."
    elif status == "declined":
        text = f"{icon} Звонок отклонён"
    elif status == "canceled":
        text = f"{icon} Звонок отменён"
    else:
        text = f"{icon} Пропущенный звонок"

    async with AsyncSessionLocal() as db:
        msg = Message(
            chat_id=chat.id,
            sender_id=UUID(actor_id),
            text=text,
            attachments=[
                {
                    "type": "call",
                    "call_id": record.get("call_id"),
                    "call_type": call_type,
                    "status": status,
                    "duration_seconds": record.get("duration_seconds") or "0",
                }
            ],
        )
        db.add(msg)
        await db.flush()
        await db.execute(
            update(Chat)
            .where(Chat.id == chat.id)
            .values(
                last_message_id=msg.id,
                last_message_at=msg.created_at,
                last_message_snippet=text[:50],
                last_message_sender_id=msg.sender_id,
            )
        )
        await db.execute(
            update(ChatParticipant)
            .where(
                ChatParticipant.chat_id == chat.id,
                ChatParticipant.user_id != UUID(actor_id),
            )
            .values(unread_count=ChatParticipant.unread_count + 1)
        )
        await db.commit()
    record["history_message_saved"] = "1"


async def _queue_signal(to_user_id: str, payload: dict) -> None:
    serialized = json.dumps(payload, default=str)
    key = _signal_queue_key(to_user_id)
    await redis_client.rpush(key, serialized)
    await redis_client.expire(key, CALL_RING_TTL_SECONDS)


async def _publish_call_push(
    db: AsyncSession,
    *,
    to_user_id: UUID,
    payload: dict,
) -> None:
    """Send high-priority FCM task for an incoming call."""
    tokens_res = await db.execute(
        select(UserSession.push_token).where(
            UserSession.user_id == to_user_id,
            UserSession.push_token.is_not(None),
            UserSession.revoked_at.is_(None),
        )
    )
    tokens = [t for (t,) in tokens_res.all() if t]
    if not tokens:
        return

    caller_name = payload.get("from_display_name") or "Nexus"
    call_type = payload.get("call_type") or "audio"
    body = "Видеозвонок" if call_type == "video" else "Аудиозвонок"
    data = {
        "event": "incoming_call",
        "type": "incoming_call",
        "call_id": payload.get("call_id"),
        "from": payload.get("from"),
        "from_display_name": payload.get("from_display_name") or "",
        "from_avatar_url": payload.get("from_avatar_url") or "",
        "call_type": call_type,
        "started_at": payload.get("started_at") or "",
        "expires_at": payload.get("expires_at") or "",
        "click_action": "FLUTTER_NOTIFICATION_CLICK",
    }
    await redis_client.publish(
        "push:tasks",
        json.dumps(
            {
                "tokens": tokens,
                "title": caller_name,
                "body": body,
                "data": data,
                "android": {
                    "priority": "high",
                    "channel_id": "nexus_calls",
                    "click_action": "FLUTTER_NOTIFICATION_CLICK",
                    "ttl_seconds": CALL_RING_TTL_SECONDS,
                    "notification_priority": "max",
                },
            },
            default=str,
        ),
    )


async def _flush_signal_queue(user_id: str, websocket: WebSocket) -> None:
    key = _signal_queue_key(user_id)
    while True:
        raw = await redis_client.lpop(key)
        if raw is None:
            break
        try:
            payload = json.loads(raw)
            await websocket.send_json(payload)
        except Exception:
            await redis_client.lpush(key, raw)
            await redis_client.expire(key, CALL_RING_TTL_SECONDS)
            break


def _history_item(record: dict[str, str], current_user_id: str) -> dict:
    outgoing = record.get("from_user_id") == current_user_id
    peer_prefix = "to" if outgoing else "from"
    status = record.get("status") or "initiated"
    if not outgoing and status == "canceled":
        status = "missed"

    duration_raw = record.get("duration_seconds")
    try:
        duration = int(duration_raw) if duration_raw else None
    except ValueError:
        duration = None

    return {
        "call_id": record.get("call_id"),
        "from_user_id": record.get("from_user_id"),
        "from_display_name": record.get("from_display_name") or "Unknown",
        "from_avatar_url": record.get("from_avatar_url") or None,
        "to_user_id": record.get("to_user_id"),
        "to_display_name": record.get("to_display_name") or "Unknown",
        "to_avatar_url": record.get("to_avatar_url") or None,
        "peer_id": record.get(f"{peer_prefix}_user_id"),
        "peer_display_name": record.get(f"{peer_prefix}_display_name") or "Unknown",
        "peer_avatar_url": record.get(f"{peer_prefix}_avatar_url") or None,
        "call_type": record.get("call_type") or "audio",
        "direction": "outgoing" if outgoing else "incoming",
        "status": status,
        "started_at": record.get("started_at"),
        "ended_at": record.get("ended_at") or None,
        "duration_seconds": duration,
    }


# ─────────────────────────────────────────────────────────────────
# 🧊 ICE servers — STUN + временные TURN credentials
#
# coturn запущен с `--use-auth-secret`, поэтому каждому клиенту мы
# выдаём пару (username, password), где:
#   username = "<expiry_unix>:<user_id>"
#   password = base64(HMAC-SHA1(TURN_SECRET, username))
# coturn проверяет подпись и не пускает после истечения. Сам секрет
# с клиентом НЕ делится — это и закрывает «секреты в client bundle».
# ─────────────────────────────────────────────────────────────────
@router.get("/ice-servers")
async def ice_servers(current_user: User = Depends(get_current_user)):
    secret = os.getenv("TURN_SECRET")
    turn_host = os.getenv("TURN_PUBLIC_IP") or os.getenv("TURN_HOST")
    if not secret or not turn_host:
        # TURN не настроен — отдаём только публичные STUN. Звонки
        # пройдут через cone-NAT, но за симметричным NAT отвалятся.
        return {
            "iceServers": [
                {"urls": "stun:stun.l.google.com:19302"},
                {"urls": "stun:stun1.l.google.com:19302"},
            ],
            "ttl": 3600,
        }

    ttl = 3600  # 1 час — достаточно для длинного звонка.
    expiry = int(time.time()) + ttl
    username = f"{expiry}:{current_user.id}"
    digest = hmac.new(
        secret.encode(), username.encode(), hashlib.sha1
    ).digest()
    password = base64.b64encode(digest).decode()

    return {
        "iceServers": [
            {"urls": f"stun:{turn_host}:3478"},
            {
                "urls": [
                    f"turn:{turn_host}:3478?transport=udp",
                    f"turn:{turn_host}:3478?transport=tcp",
                ],
                "username": username,
                "credential": password,
            },
        ],
        "ttl": ttl,
    }

# Активные signaling-подключения: user_id -> WebSocket
active_calls: dict[str, WebSocket] = {}


# ─────────────────────────────────────────────────────────────────
# 📡 WebSocket сигнальный сервер (WebRTC)
# ─────────────────────────────────────────────────────────────────
@router.websocket("/signal")
async def call_signal(
    websocket: WebSocket,
    token: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    await websocket.accept()
    user = await get_current_user_ws(websocket, token, db)
    if user is None:
        await websocket.send_json({"event": "error", "detail": "Unauthorized"})
        await websocket.close(code=4001, reason="Unauthorized")
        return

    user_id = str(user.id)
    active_calls[user_id] = websocket
    await _flush_signal_queue(user_id, websocket)

    try:
        while True:
            data = await websocket.receive_json()
            to_user = data.get("to")
            payload = {
                **data,
                "from": user_id,
            }

            await _update_call_from_signal(data, user_id)

            if to_user and to_user in active_calls:
                try:
                    await active_calls[to_user].send_json(payload)
                except Exception:
                    active_calls.pop(to_user, None)
                    await _queue_signal(str(to_user), payload)
            elif to_user and to_user not in active_calls:
                await _queue_signal(str(to_user), payload)

    except WebSocketDisconnect:
        if active_calls.get(user_id) is websocket:
            active_calls.pop(user_id, None)


# ─────────────────────────────────────────────────────────────────
# 📞 POST /calls/start — инициировать звонок
# ─────────────────────────────────────────────────────────────────
@router.post("/start")
async def start_call(
    req: CallStartRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # Проверяем что собеседник существует
    result = await db.execute(
        select(User).where(
            User.id == req.to_user_id,
            User.deleted_at.is_(None),
        )
    )
    peer = result.scalar_one_or_none()
    if not peer:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="User not found")

    call_id = uuid4()
    started_at = _now()
    expires_at = started_at + timedelta(seconds=CALL_RING_TTL_SECONDS)
    record = {
        "call_id": str(call_id),
        "from_user_id": str(current_user.id),
        "from_display_name": current_user.display_name or "",
        "from_avatar_url": current_user.avatar_url or "",
        "to_user_id": str(peer.id),
        "to_display_name": peer.display_name or "",
        "to_avatar_url": peer.avatar_url or "",
        "call_type": req.call_type,
        "status": "initiated",
        "started_at": started_at.isoformat(),
        "accepted_at": "",
        "ended_at": "",
        "duration_seconds": "",
    }
    await _save_call_record(record)

    payload = {
        "event":             "incoming_call",
        "call_id":           str(call_id),
        "from":              str(current_user.id),
        "from_display_name": current_user.display_name,
        "from_avatar_url":   current_user.avatar_url,
        "call_type":         req.call_type,
        "started_at":        started_at.isoformat(),
        "expires_at":        expires_at.isoformat(),
    }

    # Сначала пробуем дублировать через signaling-сокет (если уже открыт),
    # затем гарантированно — через основной WS / Redis-очередь, чтобы
    # получатель увидел звонок и без активного /calls/signal.
    peer_ws = active_calls.get(str(req.to_user_id))
    if peer_ws:
        try:
            await peer_ws.send_json(payload)
        except Exception:
            active_calls.pop(str(req.to_user_id), None)
    await deliver_or_queue(str(req.to_user_id), payload)
    await _publish_call_push(db, to_user_id=req.to_user_id, payload=payload)

    return {
        "call_id": str(call_id),
        "to_user_id": str(req.to_user_id),
        "call_type": req.call_type,
        "status": "initiated",
        "started_at": started_at.isoformat(),
    }


# ─────────────────────────────────────────────────────────────────
# 📋 GET /calls/history — история звонков
# ─────────────────────────────────────────────────────────────────
@router.get("/history")
async def get_call_history(
    limit: int = 50,
    current_user: User = Depends(get_current_user),
):
    safe_limit = max(1, min(limit, CALL_HISTORY_LIMIT))
    ids = await redis_client.zrevrange(
        _history_key(str(current_user.id)),
        0,
        safe_limit - 1,
    )
    items = []
    for call_id in ids:
        record = await _load_call_record(str(call_id))
        if record:
            items.append(_history_item(record, str(current_user.id)))
    return items
