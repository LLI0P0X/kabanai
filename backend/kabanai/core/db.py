"""Database plumbing: one async SQLite engine, explicit transactions.

Services receive a SQLAlchemy connect-state object. A transport (CLI, REST
router, MCP tool) opens exactly one transaction per operation, so a mutation
and its `events` rows commit together (docs/09-server-internals).
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import create_async_engine

DB_PATH_ENV = "KABANAI_DB"
DEFAULT_DB_PATH = "data/kabanai.sqlite"


def db_path() -> str:
    return os.environ.get(DB_PATH_ENV, DEFAULT_DB_PATH)


def db_url() -> str:
    return f"sqlite+aiosqlite:///{db_path()}"


def ensure_db_dir() -> None:
    parent = os.path.dirname(db_path())
    if parent:
        os.makedirs(parent, exist_ok=True)


@asynccontextmanager
async def transaction() -> AsyncIterator:
    """Open one committing transaction; yield the connect-state object."""

    ensure_db_dir()
    engine = create_async_engine(db_url())
    try:
        async with engine.begin() as conn:
            yield conn
    finally:
        await engine.dispose()


@asynccontextmanager
async def readonly() -> AsyncIterator:
    """Connect-state for queries that mutate nothing."""

    ensure_db_dir()
    engine = create_async_engine(db_url())
    try:
        async with engine.connect() as conn:
            yield conn
    finally:
        await engine.dispose()


async def snapshot_board(destination: str) -> None:
    """SQLite `VACUUM INTO` compaction snapshot (docs/09-backups)."""

    ensure_db_dir()
    engine = create_async_engine(db_url())
    try:
        async with engine.connect() as conn:
            await conn.execute(sa_text("VACUUM INTO :dest").bindparams(dest=destination))
    finally:
        await engine.dispose()
