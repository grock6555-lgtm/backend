"""runtime alters — колонки, которые раньше создавались inline в main.py

Раньше эти ALTER TABLE ... IF NOT EXISTS выполнялись на каждом старте
сервиса в main.lifespan. Это работало, но не оставляло истории и
ломалось бы при первом релизе с настоящим миграционным процессом.

Перенесено сюда; на существующей БД миграция идемпотентна (IF NOT EXISTS).

Revision ID: 0002_runtime_alters
Revises: 0001_baseline
Create Date: 2026-04-29
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "0002_runtime_alters"
down_revision: Union[str, None] = "0001_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_FORWARD = [
    "ALTER TABLE chats ADD COLUMN IF NOT EXISTS is_archived BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE chats ADD COLUMN IF NOT EXISTS description TEXT",
    "ALTER TABLE chats ADD COLUMN IF NOT EXISTS is_public BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE chats ADD COLUMN IF NOT EXISTS requires_approval BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE chat_invites ADD COLUMN IF NOT EXISTS revoked_at TIMESTAMPTZ",
    "ALTER TABLE e2ee_prekeys ADD COLUMN IF NOT EXISTS signature TEXT",
    "ALTER TABLE chat_participants ADD COLUMN IF NOT EXISTS unread_count INT NOT NULL DEFAULT 0",
    "ALTER TABLE chat_participants ADD COLUMN IF NOT EXISTS custom_title VARCHAR(50)",
    "ALTER TABLE chat_participants ADD COLUMN IF NOT EXISTS permissions JSONB",
    "ALTER TABLE chat_participants ADD COLUMN IF NOT EXISTS deleted_for_user_at TIMESTAMPTZ",
]

# Откат не делаем: данные в этих колонках могли уже использоваться,
# и DROP COLUMN их потеряет. Если действительно нужно откатить —
# напишите миграцию-revert с осознанным DROP.
_BACKWARD: list[str] = []


def upgrade() -> None:
    for sql in _FORWARD:
        op.execute(sql)


def downgrade() -> None:
    for sql in _BACKWARD:
        op.execute(sql)
