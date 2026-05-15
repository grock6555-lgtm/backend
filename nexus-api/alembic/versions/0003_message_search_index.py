"""GIN-индекс на messages.text для поиска внутри чата

ILIKE '%foo%' без индекса делает seq-scan по messages — на 100k записей
это уже ощутимо. pg_trgm + gin_trgm_ops даёт ~ms даже на миллионах.

Revision ID: 0003_message_search_index
Revises: 0002_runtime_alters
Create Date: 2026-04-29
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0003_message_search_index"
down_revision: Union[str, None] = "0002_runtime_alters"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # CONCURRENTLY чтобы не блокировать вставки сообщений на боевой БД.
    # Требует выполнения вне транзакции — поэтому autocommit_block.
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
            "idx_messages_text_trgm ON messages "
            "USING gin (text gin_trgm_ops)"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_messages_text_trgm")
