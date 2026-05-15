"""admins + admin_audit_log для admin-panel

Сами таблицы создаёт admin-panel.lifespan на старте (через Base.metadata
с фильтром по двум именам), но миграция — официальный путь и должна
существовать на случай, если admin-panel не успел стартануть до первой
работы alembic.

Revision ID: 0004_admin_tables
Revises: 0003_message_search_index
Create Date: 2026-04-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID, JSONB


revision: str = "0004_admin_tables"
down_revision: Union[str, None] = "0003_message_search_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "admins",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("username", sa.String(50), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
    )

    op.create_table(
        "admin_audit_log",
        sa.Column("id", UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("admin_id", UUID(as_uuid=True),
                  sa.ForeignKey("admins.id"), nullable=False),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("target_type", sa.String(20)),
        sa.Column("target_id", sa.String(64)),
        sa.Column("extra", JSONB),
        sa.Column("ip_address", sa.String(45)),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
    )
    op.create_index(
        "idx_admin_audit_created_at", "admin_audit_log", ["created_at"],
    )
    op.create_index(
        "idx_admin_audit_admin", "admin_audit_log", ["admin_id"],
    )


def downgrade() -> None:
    op.drop_index("idx_admin_audit_admin", table_name="admin_audit_log")
    op.drop_index("idx_admin_audit_created_at", table_name="admin_audit_log")
    op.drop_table("admin_audit_log")
    op.drop_table("admins")
