"""
Хелпер для записи действий админов. Вызывайте на каждое мутационное
действие (бан, удаление, разбан и т.п.). Без аудита нет accountability.
"""
from typing import Optional
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from .models import AdminAuditLog


async def log_action(
    db: AsyncSession,
    *,
    admin_id: str,
    action: str,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    extra: Optional[dict] = None,
    ip: Optional[str] = None,
) -> None:
    db.add(AdminAuditLog(
        admin_id    = UUID(admin_id),
        action      = action,
        target_type = target_type,
        target_id   = target_id,
        extra       = extra,
        ip_address  = ip,
    ))
    await db.commit()
