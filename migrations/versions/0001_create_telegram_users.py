"""Создать таблицу связей пользователей Telegram."""

from alembic import op
from sqlalchemy import BigInteger, Column, UniqueConstraint

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telegram_users",
        Column("telegram_user_id", BigInteger, primary_key=True, autoincrement=False),
        Column("backend_user_id", BigInteger, nullable=False),
        Column("private_chat_id", BigInteger),
        UniqueConstraint("backend_user_id", name="uq_telegram_users_backend_user_id"),
    )


def downgrade() -> None:
    op.drop_table("telegram_users")
