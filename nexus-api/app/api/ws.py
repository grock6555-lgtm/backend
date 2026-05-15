import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete
from datetime import datetime, timezone
from ..database import get_db, AsyncSessionLocal
from ..auth import get_current_user_ws
from ..models import Message, Chat, ChatParticipant, User, MessageReaction
from ..services.kafka_logger import log_event
from ..utils.redis_client import redis_client
import uuid
import json
import logging

logger = logging.getLogger(__name__)
router = APIRouter(tags=["websocket"])

# ─────────────────────────────────────────────────────────────────
# 🗂️ Активные локальные подключения: user_id -> WebSocket
#
# Этот dict — только для процесса, в котором висит конкретный WS.
# Для горизонтального масштабирования fan-out идёт через Redis pubsub:
# любой worker может вызвать `deliver_or_queue(uid, payload)`, оно
# опубликуется в `ws:user:<uid>`, и тот воркер, который держит этот WS,
# поймает событие и доставит локально.
# ─────────────────────────────────────────────────────────────────
active_connections: dict[str, WebSocket] = {}


def _user_channel(user_id: str) -> str:
    return f"ws:user:{user_id}"


# ─────────────────────────────────────────────────────────────────
# 📦 Доставка: локальный WS → если нет, через Redis pubsub → если
# никто не подписан → оффлайн-очередь.
# ─────────────────────────────────────────────────────────────────
async def deliver_or_queue(to_user_id: str, payload: dict) -> bool:
    # Fast path: пользователь подключён к этому же воркеру.
    ws = active_connections.get(to_user_id)
    if ws:
        try:
            await ws.send_json(payload)
            logger.debug(f"✅ WS delivered to {to_user_id}: {payload.get('event')}")
            return True
        except Exception as e:
            logger.warning(f"⚠️ WS send failed for {to_user_id}: {e}")
            active_connections.pop(to_user_id, None)

    # Slow path: пробуем достучаться до другого воркера через pubsub.
    # PUBLISH возвращает число клиентов, которые получили сообщение.
    serialized = json.dumps(payload, default=str)
    try:
        subscribers = await redis_client.publish(
            _user_channel(to_user_id), serialized,
        )
    except Exception as e:
        logger.warning(f"⚠️ pubsub publish failed for {to_user_id}: {e}")
        subscribers = 0

    if subscribers and subscribers > 0:
        logger.debug(
            f"✅ pubsub delivered to {to_user_id} via {subscribers} sub(s)"
        )
        return True

    # Никто не онлайн нигде — кладём в оффлайн-очередь.
    key = f"offline_queue:{to_user_id}"
    try:
        await redis_client.rpush(key, serialized)
        await redis_client.expire(key, 604800)
        logger.debug(f"📦 Queued offline for {to_user_id}: {payload.get('event')}")
    except Exception as e:
        logger.warning(f"⚠️ offline queue failed for {to_user_id}: {e}")
    return False


# ─────────────────────────────────────────────────────────────────
# 🛰️ Pubsub-форвардер: подписан на `ws:user:<uid>` и просто шлёт всё
# полученное в локальный WS. Запускается на время жизни WS-сессии.
# ─────────────────────────────────────────────────────────────────
async def _pubsub_forwarder(user_id: str, websocket: WebSocket) -> None:
    pubsub = redis_client.pubsub()
    try:
        await pubsub.subscribe(_user_channel(user_id))
        async for message in pubsub.listen():
            if message["type"] != "message":
                continue
            try:
                payload = json.loads(message["data"])
                await websocket.send_json(payload)
            except Exception as e:
                logger.warning(
                    f"⚠️ pubsub forward to {user_id} failed: {e}"
                )
                # При ошибке отправки — выходим, основной хендлер
                # WebSocket поймёт что соединение мертво.
                return
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.warning(f"⚠️ pubsub_forwarder for {user_id}: {e}")
    finally:
        try:
            await pubsub.unsubscribe(_user_channel(user_id))
            await pubsub.close()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────
# 📬 Оффлайн-очередь: сброс при подключении
# ─────────────────────────────────────────────────────────────────
async def flush_offline_queue(user_id: str, websocket: WebSocket):
    key = f"offline_queue:{user_id}"
    delivered_acks = []
    failed_items = []

    while True:
        item = await redis_client.lpop(key)
        if item is None:
            break
        try:
            payload = json.loads(item)
            await websocket.send_json(payload)
            if payload.get("event") == "message":
                delivered_acks.append({
                    "message_id": payload.get("id"),
                    "chat_id":    payload.get("chat_id"),
                    "sender_id":  payload.get("sender_id"),
                })
        except json.JSONDecodeError as e:
            # Битый JSON — просто пропускаем, не блокируем очередь
            logger.error(f"❌ flush_offline_queue: bad JSON for {user_id}: {e}")
        except Exception as e:
            # WS упал — возвращаем обратно и останавливаемся
            logger.warning(f"⚠️ flush_offline_queue: WS error for {user_id}: {e}")
            failed_items.append(item)
            break

    # Возвращаем недоставленные в начало очереди
    for item in reversed(failed_items):
        await redis_client.lpush(key, item)

    # Уведомляем отправителей о доставке оффлайн-сообщений
    for ack in delivered_acks:
        sender_ws = active_connections.get(ack["sender_id"])
        if sender_ws:
            try:
                await sender_ws.send_json({
                    "event":      "message_delivered",
                    "message_id": ack["message_id"],
                    "chat_id":    ack["chat_id"],
                })
            except Exception:
                pass


# ─────────────────────────────────────────────────────────────────
# 🔧 Вспомогательные функции БД
# ─────────────────────────────────────────────────────────────────
async def _get_user_by_id(user_id: str) -> User | None:
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(User).where(User.id == uuid.UUID(user_id))
        )
        return result.scalar_one_or_none()


async def _get_message_by_id(message_id: str) -> Message | None:
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Message).where(
                Message.id == uuid.UUID(message_id),
                Message.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()


async def _save_message(
    chat_id: str, sender_id: str, text: str, reply_to: str = None
) -> Message:
    async with AsyncSessionLocal() as db:
        msg = Message(
            chat_id=uuid.UUID(chat_id),
            sender_id=uuid.UUID(sender_id),
            text=text.strip(),
            reply_to_message_id=uuid.UUID(reply_to) if reply_to else None,
        )
        db.add(msg)
        await db.flush()
        await db.execute(
            update(Chat)
            .where(Chat.id == uuid.UUID(chat_id))
            .values(
                last_message_id=msg.id,
                last_message_at=msg.created_at,
                last_message_snippet=(text[:50] if text else "[media]"),
                last_message_sender_id=uuid.UUID(sender_id),
            )
        )
        await db.commit()
        await db.refresh(msg)
        return msg


async def _get_chat_participants(chat_id: str, exclude_user_id: str) -> list[str]:
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(ChatParticipant.user_id).where(
                ChatParticipant.chat_id == uuid.UUID(chat_id),
                ChatParticipant.user_id != uuid.UUID(exclude_user_id),
            )
        )
        return [str(row) for row in result.scalars().all()]


async def _is_chat_participant(chat_id: str, user_id: str) -> bool:
    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(ChatParticipant).where(
                ChatParticipant.chat_id == uuid.UUID(chat_id),
                ChatParticipant.user_id == uuid.UUID(user_id),
            )
        )
        return result.scalar_one_or_none() is not None


# ─────────────────────────────────────────────────────────────────
# 📦 Единый формат payload
# ─────────────────────────────────────────────────────────────────
def _build_message_payload(
    msg: Message, sender: User | None, is_mine: bool, event: str = "message"
) -> dict:
    return {
        "event":      event,
        "id":         str(msg.id),
        "chat_id":    str(msg.chat_id),
        "sender_id":  str(msg.sender_id),
        "sender": {
            "id":           str(sender.id) if sender else str(msg.sender_id),
            "username":     sender.username if sender else None,
            "display_name": sender.display_name if sender else "Unknown",
            "avatar_url":   sender.avatar_url if sender else None,
        },
        "text":                msg.text,
        "attachments":         msg.attachments or [],
        "reply_to_message_id": str(msg.reply_to_message_id) if msg.reply_to_message_id else None,
        "created_at":          msg.created_at.isoformat(),
        "updated_at":          msg.updated_at.isoformat() if msg.updated_at else None,
        "read_at":             msg.read_at.isoformat() if is_mine and msg.read_at else None,
        "is_edited":           msg.is_edited,
        "is_pinned":           bool(getattr(msg, "is_pinned", False)),
        "is_forwarded":        bool(getattr(msg, "forward_info", None)),
        "forward":             getattr(msg, "forward_info", None),
        "is_mine":             is_mine,
        "ttl_seconds":         msg.ttl_seconds,
    }


# ─────────────────────────────────────────────────────────────────
# 🔌 WebSocket endpoint
# ─────────────────────────────────────────────────────────────────
@router.websocket("/ws")
async def websocket_endpoint(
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
    logger.info(f"🔌 WS connected: {user_id} ({user.display_name})")

    # Кикаем старое соединение
    old_ws = active_connections.get(user_id)
    if old_ws and old_ws is not websocket:
        try:
            await old_ws.send_json({"event": "kicked"})
            await old_ws.close(code=4001)
        except Exception:
            pass

    active_connections[user_id] = websocket
    await redis_client.set(f"user_online:{user_id}", "1", ex=86400)
    await log_event({"event": "ws_connected", "user_id": user_id})

    # Запускаем pubsub-форвардер на время жизни этого WS — другие
    # воркеры будут публиковать сюда сообщения для этого пользователя.
    forwarder_task = asyncio.create_task(_pubsub_forwarder(user_id, websocket))

    # Сброс оффлайн-очереди
    await flush_offline_queue(user_id, websocket)

    await websocket.send_json({
        "event":        "connected",
        "user_id":      user_id,
        "display_name": user.display_name,
    })

    try:
        while True:
            data = await websocket.receive_json()
            event = data.get("event")
            logger.debug(f"📩 WS event '{event}' from {user_id}")

            # ──────────────────────────────────────────────────
            # 📨 Отправка сообщения
            # ──────────────────────────────────────────────────
            if event == "message":
                chat_id  = data.get("chat_id")
                text     = (data.get("text") or "").strip()
                reply_to = data.get("reply_to")

                if not chat_id or not text:
                    await websocket.send_json({"event": "error", "detail": "chat_id and text required"})
                    continue

                if not await _is_chat_participant(chat_id, user_id):
                    await websocket.send_json({"event": "error", "detail": "Not a participant"})
                    continue

                msg    = await _save_message(chat_id, user_id, text, reply_to)
                sender = await _get_user_by_id(user_id)

                payload_others = _build_message_payload(msg, sender, is_mine=False, event="message")
                payload_sender = _build_message_payload(msg, sender, is_mine=True,  event="message_sent")

                # Доставляем участникам
                participants = await _get_chat_participants(chat_id, user_id)
                logger.info(f"📤 Delivering to {len(participants)} participants in chat {chat_id}")

                for pid in participants:
                    delivered = await deliver_or_queue(pid, payload_others)
                    if delivered:
                        await websocket.send_json({
                            "event":      "message_delivered",
                            "message_id": str(msg.id),
                            "chat_id":    chat_id,
                        })

                # Подтверждение отправителю
                await websocket.send_json(payload_sender)
                await log_event({
                    "event":      "message_sent",
                    "message_id": str(msg.id),
                    "chat_id":    chat_id,
                    "sender_id":  user_id,
                })

            # ──────────────────────────────────────────────────
            # ✏️ Редактирование
            # ──────────────────────────────────────────────────
            elif event == "message_edit":
                message_id = data.get("message_id")
                new_text   = (data.get("text") or "").strip()

                if not message_id or not new_text:
                    await websocket.send_json({"event": "error", "detail": "message_id and text required"})
                    continue

                msg = await _get_message_by_id(message_id)
                if not msg:
                    await websocket.send_json({"event": "error", "detail": "Message not found"})
                    continue
                if str(msg.sender_id) != user_id:
                    await websocket.send_json({"event": "error", "detail": "Cannot edit someone else's message"})
                    continue

                async with AsyncSessionLocal() as db_edit:
                    await db_edit.execute(
                        update(Message)
                        .where(Message.id == uuid.UUID(message_id))
                        .values(text=new_text, is_edited=True, updated_at=datetime.now(timezone.utc))
                    )
                    await db_edit.commit()

                msg    = await _get_message_by_id(message_id)
                sender = await _get_user_by_id(user_id)
                payload = _build_message_payload(msg, sender, is_mine=False, event="message_edited")

                participants = await _get_chat_participants(str(msg.chat_id), user_id)
                for pid in participants:
                    await deliver_or_queue(pid, payload)
                await websocket.send_json({**payload, "is_mine": True})

            # ──────────────────────────────────────────────────
            # 🗑️ Удаление
            # ──────────────────────────────────────────────────
            elif event == "message_delete":
                message_id  = data.get("message_id")
                delete_for  = data.get("for", "me")

                if not message_id:
                    await websocket.send_json({"event": "error", "detail": "message_id required"})
                    continue

                msg = await _get_message_by_id(message_id)
                if not msg:
                    await websocket.send_json({"event": "error", "detail": "Message not found"})
                    continue

                if delete_for == "all":
                    if str(msg.sender_id) != user_id:
                        await websocket.send_json({"event": "error", "detail": "Cannot delete someone else's message"})
                        continue
                    async with AsyncSessionLocal() as db_del:
                        await db_del.execute(
                            update(Message)
                            .where(Message.id == uuid.UUID(message_id))
                            .values(deleted_at=datetime.now(timezone.utc))
                        )
                        await db_del.commit()

                    delete_payload = {
                        "event":      "message_deleted",
                        "message_id": message_id,
                        "chat_id":    str(msg.chat_id),
                        "for":        "all",
                    }
                    participants = await _get_chat_participants(str(msg.chat_id), user_id)
                    for pid in participants:
                        await deliver_or_queue(pid, delete_payload)
                    await websocket.send_json(delete_payload)

                else:
                    async with AsyncSessionLocal() as db_del:
                        result = await db_del.execute(
                            select(Message).where(Message.id == uuid.UUID(message_id))
                        )
                        fresh_msg = result.scalar_one_or_none()
                        if fresh_msg:
                            hidden = list(fresh_msg.hidden_for or [])
                            if user_id not in hidden:
                                hidden.append(user_id)
                            await db_del.execute(
                                update(Message)
                                .where(Message.id == uuid.UUID(message_id))
                                .values(hidden_for=hidden)
                            )
                            await db_del.commit()
                    await websocket.send_json({
                        "event":      "message_deleted",
                        "message_id": message_id,
                        "chat_id":    str(msg.chat_id),
                        "for":        "me",
                    })

            # ──────────────────────────────────────────────────
            # ✏️ Typing
            # ──────────────────────────────────────────────────
            elif event == "typing":
                chat_id    = data.get("chat_id")
                is_typing  = data.get("is_typing", True)
                if not chat_id:
                    continue
                payload      = {"event": "typing", "chat_id": chat_id, "user_id": user_id, "is_typing": is_typing}
                participants = await _get_chat_participants(chat_id, user_id)
                for pid in participants:
                    ws = active_connections.get(pid)
                    if ws:
                        try:
                            await ws.send_json(payload)
                        except Exception:
                            active_connections.pop(pid, None)

            # ──────────────────────────────────────────────────
            # ✅ Read
            # ──────────────────────────────────────────────────
            elif event == "read":
                chat_id    = data.get("chat_id")
                message_id = data.get("message_id")
                if not chat_id or not message_id:
                    continue

                read_msg = await _get_message_by_id(message_id)
                if read_msg:
                    read_at = datetime.now(timezone.utc)
                    async with AsyncSessionLocal() as db_read:
                        await db_read.execute(
                            update(ChatParticipant)
                            .where(
                                ChatParticipant.chat_id == uuid.UUID(chat_id),
                                ChatParticipant.user_id == uuid.UUID(user_id),
                            )
                            .values(last_read_message_id=uuid.UUID(message_id))
                        )
                        await db_read.execute(
                            update(Message)
                            .where(
                                Message.chat_id == uuid.UUID(chat_id),
                                Message.sender_id != uuid.UUID(user_id),
                                Message.created_at <= read_msg.created_at,
                                Message.read_at.is_(None),
                            )
                            .values(read_at=read_at)
                        )
                        await db_read.commit()

                    payload      = {"event": "read", "chat_id": chat_id, "user_id": user_id, "message_id": message_id, "read_at": read_at.isoformat()}
                    participants = await _get_chat_participants(chat_id, user_id)
                    for pid in participants:
                        ws = active_connections.get(pid)
                        if ws:
                            try:
                                await ws.send_json(payload)
                            except Exception:
                                active_connections.pop(pid, None)

            # ──────────────────────────────────────────────────
            # 😀 Реакции (toggle)
            # ──────────────────────────────────────────────────
            elif event == "reaction":
                chat_id    = data.get("chat_id")
                message_id = data.get("message_id")
                emoji      = (data.get("emoji") or "").strip()
                remove     = bool(data.get("remove"))
                if not chat_id or not message_id or not emoji:
                    continue
                if not await _is_chat_participant(chat_id, user_id):
                    await websocket.send_json({"event": "error", "detail": "Not a participant"})
                    continue

                try:
                    msg_uuid  = uuid.UUID(message_id)
                    user_uuid = uuid.UUID(user_id)
                except ValueError:
                    continue

                async with AsyncSessionLocal() as db_r:
                    # У пользователя в одном сообщении может быть только одна реакция —
                    # удаляем старую и, если не remove, добавляем новую.
                    await db_r.execute(
                        delete(MessageReaction).where(
                            MessageReaction.message_id == msg_uuid,
                            MessageReaction.user_id    == user_uuid,
                        )
                    )
                    if not remove:
                        db_r.add(MessageReaction(
                            message_id=msg_uuid,
                            user_id=user_uuid,
                            reaction=emoji,
                        ))
                    await db_r.commit()

                    # Собираем актуальный список реакций для сообщения
                    res = await db_r.execute(
                        select(MessageReaction).where(
                            MessageReaction.message_id == msg_uuid
                        )
                    )
                    rows = res.scalars().all()

                buckets: dict[str, list[str]] = {}
                for r in rows:
                    buckets.setdefault(r.reaction, []).append(str(r.user_id))
                reactions_payload = [
                    {
                        "emoji":    e,
                        "count":    len(uids),
                        "user_ids": uids,
                    }
                    for e, uids in buckets.items()
                ]

                payload = {
                    "event":      "reaction_update",
                    "chat_id":    chat_id,
                    "message_id": message_id,
                    "reactions":  reactions_payload,
                }
                # Бродкастим всем участникам чата ВКЛЮЧАЯ автора реакции —
                # чтобы у инициатора UI тоже синхронизировался с сервером.
                async with AsyncSessionLocal() as db_p:
                    res_p = await db_p.execute(
                        select(ChatParticipant.user_id).where(
                            ChatParticipant.chat_id == uuid.UUID(chat_id),
                        )
                    )
                    all_participants = [str(row) for row in res_p.scalars().all()]
                for pid in all_participants:
                    ws_p = active_connections.get(pid)
                    if ws_p:
                        try:
                            await ws_p.send_json(payload)
                        except Exception:
                            active_connections.pop(pid, None)

            # ──────────────────────────────────────────────────
            # 🟢 Online статус
            # ──────────────────────────────────────────────────
            elif event == "get_online_status":
                target_id = data.get("user_id")
                if target_id:
                    is_online      = await redis_client.exists(f"user_online:{target_id}")
                    last_seen_raw  = await redis_client.get(f"user_last_seen:{target_id}")
                    await websocket.send_json({
                        "event":     "online_status",
                        "user_id":   target_id,
                        "is_online": bool(is_online),
                        "last_seen": last_seen_raw if last_seen_raw else None,
                    })

            # ──────────────────────────────────────────────────
            # 🏓 Ping
            # ──────────────────────────────────────────────────
            elif event == "ping":
                await websocket.send_json({"event": "pong"})
                await redis_client.set(f"user_online:{user_id}", "1", ex=86400)

            else:
                await websocket.send_json({"event": "error", "detail": f"Unknown event: {event}"})

    except WebSocketDisconnect:
        logger.info(f"🔌 WS disconnected: {user_id}")
    except Exception as e:
        logger.error(f"❌ [WS] Error for user {user_id}: {e}", exc_info=True)
    finally:
        active_connections.pop(user_id, None)
        # Гасим pubsub-форвардер этого WS — иначе он продолжит висеть
        # на закрытом соединении и копить ошибки.
        forwarder_task.cancel()
        try:
            await forwarder_task
        except (asyncio.CancelledError, Exception):
            pass
        try:
            now_iso = datetime.now(timezone.utc).isoformat()
            await redis_client.set(f"user_last_seen:{user_id}", now_iso, ex=2592000)
            await redis_client.delete(f"user_online:{user_id}")
        except Exception as e:
            logger.warning(f"⚠️ Redis cleanup failed for {user_id}: {e}")
        await log_event({"event": "ws_disconnected", "user_id": user_id})
