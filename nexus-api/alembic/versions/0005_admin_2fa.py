"""добавляем 2FA / lockout колонки в admins

Раньше у admin был только password_hash. Теперь — TOTP secret и его
подтверждение, плюс счётчики неудачных логинов и `locked_until`.

Revision ID: 0005_admin_2fa
Revises: 0004_admin_tables
Create Date: 2026-04-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0005_admin_2fa"
down_revision: Union[str, None] = "0004_admin_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("admins", sa.Column("totp_secret", sa.String(64), nullable=True))
    op.add_column(
        "admins",
        sa.Column(
            "totp_confirmed", sa.Boolean,
            nullable=False, server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "admins",
        sa.Column(
            "failed_login_count", sa.Integer,
            nullable=False, server_default=sa.text("0"),
        ),
    )
    op.add_column("admins", sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("admins", sa.Column("last_login_ip", sa.String(45), nullable=True))


def downgrade() -> None:
    op.drop_column("admins", "last_login_ip")
    op.drop_column("admins", "locked_until")
    op.drop_column("admins", "failed_login_count")
    op.drop_column("admins", "totp_confirmed")
    op.drop_column("admins", "totp_secret")
