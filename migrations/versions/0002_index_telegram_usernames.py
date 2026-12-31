"""Хранить последний известный username для поиска получателя приглашения."""

from alembic import op
from sqlalchemy import Column, String

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("telegram_users", Column("telegram_username", String(32)))
    op.create_index("ix_telegram_users_telegram_username", "telegram_users", ["telegram_username"])


def downgrade() -> None:
    op.drop_index("ix_telegram_users_telegram_username", table_name="telegram_users")
    op.drop_column("telegram_users", "telegram_username")
