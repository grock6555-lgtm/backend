"""добавляем закрепы и метаданные пересылки сообщений

Revision ID: 0006_message_pin_forward
Revises: 0005_admin_2fa
Create Date: 2026-05-12
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0006_message_pin_forward"
down_revision: Union[str, None] = "0005_admin_2fa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_FORWARD = [
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS is_pinned BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS forward_info JSONB",
]


def upgrade() -> None:
    for sql in _FORWARD:
        op.execute(sql)


def downgrade() -> None:
    op.execute("ALTER TABLE messages DROP COLUMN IF EXISTS forward_info")
    op.execute("ALTER TABLE messages DROP COLUMN IF EXISTS is_pinned")
