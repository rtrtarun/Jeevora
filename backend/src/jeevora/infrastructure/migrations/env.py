import os

from alembic import context
from sqlalchemy import create_engine

from jeevora.infrastructure.models import Base

config = context.config
target_metadata = Base.metadata


def run_migrations_online() -> None:
    # The application passes its own connection; the CLI falls back to JEEVORA_DATABASE_URL.
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    url = os.environ.get("JEEVORA_DATABASE_URL", "sqlite:///./jeevora-dev.db")
    engine = create_engine(url)
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Offline migrations are not supported; run against a database.")
run_migrations_online()
