"""Alembic environment: async, and pointed at the same board file as everything else.

`KABANAI_DB` (kabanai.core.db) selects the SQLite file, so a test suite can move
a whole board into a temp directory without teaching the migrations about paths.
Revisions restate the docs/03 DDL by hand — no autogenerate, because docs/03,
not the models, is the authority.
"""

import asyncio
from logging.config import fileConfig

from alembic import context
from kabanai.core.db import db_url, ensure_db_dir
from kabanai.core.schema import schema_metadata
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

ensure_db_dir()
target_metadata = schema_metadata()


def run_migrations_offline() -> None:
    """Emit the revision's SQL without opening a DB (docs/03 review aid)."""

    context.configure(
        url=db_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = create_async_engine(db_url(), poolclass=pool.NullPool)
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """Run the revisions against the SQLite WAL file."""

    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
