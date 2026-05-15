"""
Alembic env.py для async SQLAlchemy.

Берёт DATABASE_URL из app.database (она же берёт из app.config / .env),
поэтому в alembic.ini sqlalchemy.url пустой — нет дублирования кредов.

Для autogenerate подтягиваем все модели из app.models, чтобы
target_metadata знал актуальную схему.
"""
import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import async_engine_from_config
from sqlalchemy import pool

from app.database import Base, DATABASE_URL
# noqa: F401 — импорт нужен ради регистрации моделей в Base.metadata.
from app import models  # type: ignore

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Подменяем url на реальный из приложения.
config.set_main_option("sqlalchemy.url", DATABASE_URL)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
