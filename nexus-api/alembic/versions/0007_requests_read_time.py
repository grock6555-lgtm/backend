"""message requests and read timestamps

Revision ID: 0007_requests_read_time
Revises: 0006_message_pin_forward
Create Date: 2026-05-13
"""

from alembic import op


revision = "0007_requests_read_time"
down_revision = "0006_message_pin_forward"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE messages ADD COLUMN IF NOT EXISTS read_at TIMESTAMPTZ")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS message_requests (
            id UUID NOT NULL,
            from_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            to_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            chat_id UUID NULL REFERENCES chats(id) ON DELETE SET NULL,
            first_message_text TEXT NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'pending',
            report_reason TEXT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            decided_at TIMESTAMPTZ NULL,
            PRIMARY KEY (id)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_msg_requests_to_status "
        "ON message_requests (to_user_id, status)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_msg_requests_from_status "
        "ON message_requests (from_user_id, status)"
    )
    op.execute(
        "ALTER TABLE message_requests "
        "DROP CONSTRAINT IF EXISTS uq_msg_requests_pair_status"
    )
    op.execute("DROP INDEX IF EXISTS uq_msg_requests_pair_status")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_msg_requests_pending_pair "
        "ON message_requests (from_user_id, to_user_id, status) "
        "WHERE status = 'pending'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_msg_requests_pending_pair")
    op.execute("DROP INDEX IF EXISTS idx_msg_requests_from_status")
    op.execute("DROP INDEX IF EXISTS idx_msg_requests_to_status")
    op.execute("DROP TABLE IF EXISTS message_requests")
    op.execute("ALTER TABLE messages DROP COLUMN IF EXISTS read_at")
