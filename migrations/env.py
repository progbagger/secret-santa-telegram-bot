from os import environ

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from secret_santa_telegram_bot.repositories.postgres.connection import database_url_from_environment
from secret_santa_telegram_bot.repositories.postgres.tables import metadata

database_url = database_url_from_environment(environ)

if context.is_offline_mode():
    context.configure(dialect_name=database_url.get_backend_name(), target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(database_url, poolclass=NullPool, hide_parameters=True)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=metadata)
        with context.begin_transaction():
            context.run_migrations()
