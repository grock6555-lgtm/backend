"""
Push-notifier: подписан на Redis канал `push:tasks` и отправляет
сообщения через Firebase Cloud Messaging (FCM HTTP v1).

Формат таски (JSON в канале):
    {
        "tokens": ["device_token_1", ...],
        "title":  "От кого",
        "body":   "Превью текста",
        "data":   {"chat_id": "...", "message_id": "..."}
    }

Для запуска нужно задать FIREBASE_CREDENTIALS — путь к JSON-файлу
сервис-аккаунта (Firebase Admin SDK). Без него worker идёт в режим
«log-only» — пишет таски в stdout, ничего не отправляя. Это удобно для
dev: сервис не падает на старте без креденшелов.
"""
import asyncio
import json
import logging
import os
from datetime import timedelta
from typing import Optional

from .redis_client import redis_client

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


_fcm_app: Optional[object] = None
_messaging = None


def _init_fcm() -> bool:
    """Ленивая инициализация FCM. Возвращает False если не настроен."""
    global _fcm_app, _messaging
    if _fcm_app is not None:
        return True
    creds_path = os.getenv("FIREBASE_CREDENTIALS")
    if not creds_path or not os.path.exists(creds_path):
        logger.warning(
            "FCM не настроен (FIREBASE_CREDENTIALS=%s); "
            "перехожу в log-only режим", creds_path,
        )
        return False
    try:
        import firebase_admin
        from firebase_admin import credentials, messaging
        cred = credentials.Certificate(creds_path)
        _fcm_app = firebase_admin.initialize_app(cred)
        _messaging = messaging
        logger.info("FCM initialized")
        return True
    except Exception as e:
        logger.exception("FCM init failed: %s", e)
        return False


async def _send_via_fcm(task: dict) -> None:
    if not _init_fcm():
        logger.info("Push (log-only): %s", task)
        return
    tokens = task.get("tokens") or []
    if not tokens:
        return
    title = task.get("title", "Nexus")
    body  = task.get("body", "")
    data  = {k: str(v) for k, v in (task.get("data") or {}).items()}
    android = task.get("android") or {}
    android_config = None
    if android:
        ttl_raw = android.get("ttl_seconds")
        try:
            ttl = timedelta(seconds=max(1, int(ttl_raw))) if ttl_raw else None
        except (TypeError, ValueError):
            ttl = None
        android_notification = _messaging.AndroidNotification(  # type: ignore[union-attr]
            channel_id=android.get("channel_id"),
            click_action=android.get("click_action"),
            sound=android.get("sound", "default"),
            tag=data.get("call_id") or data.get("message_id"),
            priority=android.get("notification_priority"),
        )
        android_config = _messaging.AndroidConfig(  # type: ignore[union-attr]
            priority=android.get("priority", "high"),
            ttl=ttl,
            notification=android_notification,
        )

    # firebase-admin синхронный — гоним в thread pool, чтобы не
    # блокировать event loop pubsub'а.
    loop = asyncio.get_running_loop()
    try:
        msg = _messaging.MulticastMessage(  # type: ignore[union-attr]
            tokens=tokens,
            notification=_messaging.Notification(  # type: ignore[union-attr]
                title=title,
                body=body,
            ),
            data=data,
            android=android_config,
        )
        resp = await loop.run_in_executor(
            None,
            _messaging.send_multicast,  # type: ignore[union-attr]
            msg,
        )
        logger.info(
            "FCM sent: success=%d failure=%d",
            resp.success_count, resp.failure_count,
        )
        # TODO: на NotRegistered/InvalidArgument — пометить токен в БД
        # как revoked, чтобы не слать снова. Делается отдельным
        # эндпоинтом /users/me/push-token DELETE с device_name.
    except Exception as e:
        logger.exception("FCM send failed: %s", e)


async def listen() -> None:
    pubsub = redis_client.pubsub()
    await pubsub.subscribe("push:tasks")
    logger.info("Listening on push:tasks")
    async for message in pubsub.listen():
        if message["type"] != "message":
            continue
        try:
            task = json.loads(message["data"])
        except Exception:
            logger.exception("Bad push task")
            continue
        # fire-and-forget — следующая таска не ждёт.
        asyncio.create_task(_send_via_fcm(task))


if __name__ == "__main__":
    asyncio.run(listen())
