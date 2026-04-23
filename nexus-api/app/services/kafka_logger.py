import json
import asyncio
import logging
from ..config import settings

logger = logging.getLogger(__name__)

_producer = None


def _get_producer():
    global _producer
    if _producer is None:
        try:
            from kafka import KafkaProducer
            _producer = KafkaProducer(
                bootstrap_servers=settings.KAFKA_HOST,
                value_serializer=lambda v: json.dumps(v).encode("utf-8"),
                retries=3,
                acks="all",
            )
        except Exception as e:
            logger.warning(f"[Kafka] Producer init failed: {e}")
            _producer = None
    return _producer


async def log_event(event: dict):
    """
    Асинхронно отправляет событие в Kafka.
    Если Kafka недоступна — просто логирует в stdout, не падает.
    """
    try:
        producer = _get_producer()
        if producer is None:
            logger.info(f"[Kafka fallback] {event}")
            return
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(
            None,
            lambda: producer.send("security-logs", event).get(timeout=5),
        )
    except Exception as e:
        logger.warning(f"[Kafka] log_event failed: {e} | event={event}")