"""baseline — точка отсчёта для существующих БД

Это пустой baseline: схема в `init-db/01-init.sql` уже создана и считается
ревизией №1. На существующей БД сделайте:

    alembic stamp 0001_baseline

чтобы пометить текущее состояние без повторного применения SQL.
На свежей БД сначала запустите init-db/01-init.sql (через Postgres
docker-entrypoint), затем `alembic stamp 0001_baseline`, и только после
этого `alembic upgrade head` для последующих миграций.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-04-29
"""
from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = "0001_baseline"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
