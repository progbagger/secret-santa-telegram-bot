from sqlalchemy import BigInteger, Column, MetaData, String, Table, UniqueConstraint

metadata = MetaData()
backend_user_id_constraint = "uq_telegram_users_backend_user_id"
telegram_users = Table(
    "telegram_users",
    metadata,
    Column("telegram_user_id", BigInteger, primary_key=True, autoincrement=False),
    Column("backend_user_id", BigInteger, nullable=False),
    Column("private_chat_id", BigInteger),
    Column("telegram_username", String(32), index=True),
    UniqueConstraint("backend_user_id", name=backend_user_id_constraint),
)
