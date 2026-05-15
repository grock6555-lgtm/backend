"""
Self-healing схемы для таблиц, которыми владеет admin-panel.

Зачем: `Base.metadata.create_all()` создаёт таблицу ТОЛЬКО если её нет.
Существующую таблицу он не трогает — даже если в модели появились новые
колонки. Это и ломало `create_admin` после апгрейда: код пытался писать
в `totp_secret`, а колонки в БД не было.

Решение: на каждом старте (и в начале create_admin) гоним идемпотентные
ALTER TABLE ... ADD COLUMN IF NOT EXISTS. Альтернатива — Alembic, но он
требует ручного `alembic upgrade head` и легко забывается.

Когда полностью перейдёте на Alembic — этот файл можно удалить.
"""
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


logger = logging.getLogger(__name__)


# Полный список колонок admins, которых могло не быть в старой БД.
# Каждая запись: (column_name, SQL-фрагмент после ADD COLUMN IF NOT EXISTS).
_ADMIN_COLS: list[tuple[str, str]] = [
    ("totp_secret",        "VARCHAR(64)"),
    ("totp_confirmed",     "BOOLEAN NOT NULL DEFAULT FALSE"),
    ("failed_login_count", "INTEGER NOT NULL DEFAULT 0"),
    ("locked_until",       "TIMESTAMPTZ"),
    ("last_login_ip",      "VARCHAR(45)"),
    ("last_login_at",      "TIMESTAMPTZ"),
]


async def ensure_admin_schema(engine: AsyncEngine) -> None:
    """
    Гарантирует, что таблицы admins/admin_audit_log существуют и в admins
    есть все актуальные колонки. Без этого create_admin / login падают
    на legacy-БД от прошлой версии.
    """
    async with engine.begin() as conn:
        # 1. Базовые таблицы — если их нет вообще (свежая БД).
        await conn.execute(text(_CREATE_ADMINS_SQL))
        await conn.execute(text(_CREATE_AUDIT_SQL))
        await conn.execute(text(_AUDIT_INDEX_SQL_1))
        await conn.execute(text(_AUDIT_INDEX_SQL_2))

        # 2. Доливаем колонки в admins, если их нет.
        for col_name, col_def in _ADMIN_COLS:
            sql = (
                f"ALTER TABLE admins "
                f"ADD COLUMN IF NOT EXISTS {col_name} {col_def}"
            )
            try:
                await conn.execute(text(sql))
            except Exception as e:
                # IF NOT EXISTS обычно не бросает, но на всякий случай
                # ловим и идём дальше — следующий старт может починить.
                logger.warning("schema_guard: %s — %s", col_name, e)


# Базовые DDL — повторяет 0004 миграцию, но идемпотентно.
# Используем gen_random_uuid() из pgcrypto/uuid-ossp (есть в init-db).
_CREATE_ADMINS_SQL = """
CREATE TABLE IF NOT EXISTS admins (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username        VARCHAR(50) NOT NULL UNIQUE,
    password_hash   VARCHAR(255) NOT NULL,
    display_name    VARCHAR(100) NOT NULL,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

_CREATE_AUDIT_SQL = """
CREATE TABLE IF NOT EXISTS admin_audit_log (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    admin_id     UUID NOT NULL REFERENCES admins(id),
    action       VARCHAR(50) NOT NULL,
    target_type  VARCHAR(20),
    target_id    VARCHAR(64),
    extra        JSONB,
    ip_address   VARCHAR(45),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

_AUDIT_INDEX_SQL_1 = (
    "CREATE INDEX IF NOT EXISTS idx_admin_audit_created_at "
    "ON admin_audit_log (created_at)"
)
_AUDIT_INDEX_SQL_2 = (
    "CREATE INDEX IF NOT EXISTS idx_admin_audit_admin "
    "ON admin_audit_log (admin_id)"
)
