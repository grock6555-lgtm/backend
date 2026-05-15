"""add chat read timestamp column

Revision ID: 0008_chat_read_at
Revises: 0007_requests_read_time
Create Date: 2026-05-14
"""

from alembic import op


revision = "0008_chat_read_at"
down_revision = "0007_requests_read_time"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE chats ADD COLUMN IF NOT EXISTS read_at TIMESTAMPTZ")


def downgrade() -> None:
    op.execute("ALTER TABLE chats DROP COLUMN IF EXISTS read_at")
