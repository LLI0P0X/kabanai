"""Database plumbing: one async SQLite engine, explicit transactions.

Services receive a SQLAlchemy connect-state object. A transport (CLI, REST
router, MCP tool) opens exactly one transaction per operation, so a mutation
and its `events` rows commit together (docs/09-server-internals).

Two of SQLite's switches are per connection and off by default, so they belong
here, where the server opens connections — issued anywhere else they are
decoration (docs/09-enforcement):

* `PRAGMA foreign_keys` is applied to **every** connection, write and read
  alike, as the first thing that connection does. It has to precede `BEGIN`:
  once a transaction is open the pragma is inert, and the FK-violating insert
  lands.
* `BEGIN IMMEDIATE` opens a **committing** transaction by taking SQLite's write
  lock **at open**, not lazily at the first write. That is what makes "at most
  one live lease per card" hold across processes: the claim reads its live-lease
  guard inside a transaction that already holds the lock, so a second claimant
  blocks in front of its `BEGIN` instead of reading "no lease". Read connections
  do not demand that lock, and they must not: docs/09's `BEGIN IMMEDIATE` names
  the claim statement, while the board's read paths nest inside each other
  (a verifier opens its own connection inside a caller's), and a read
  connection holding the write lock refuses the next one before it can ask
  anything. `journal_mode = WAL` needs no repeat — it is durable in the file,
  set by the migration that built the schema.

The hooks are registered on `engine.sync_engine`: SQLAlchemy calls the
`connect` and `begin` hooks synchronously, so an `async` hook is never awaited.

A third thing lives here because it is a property of the connection too: the
**wait for the write lock** (`database.busy_timeout_ms`, docs/09-architecture),
handed to the driver as the connection opens rather than left at a driver default
nobody named. When that wait runs out the caller gets `BUSY` (docs/06) rather
than a driver traceback — see `_refuse_lock_timeouts`.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import event
from sqlalchemy import text as sa_text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from .config import resolve_system_settings
from .errors import BUSY, reject

DB_PATH_ENV = "KABANAI_DB"
DEFAULT_DB_PATH = "data/kabanai.sqlite"

#: SQLite's per-connection default is off; docs/03's FKs are decoration until
#: this is the first statement every connection runs (docs/09-enforcement).
FK_PRAGMA = "PRAGMA foreign_keys = ON"

#: Opens a write transaction with the write lock already taken, so the guard
#: query that follows it cannot be matched by another process's guard query.
BEGIN_IMMEDIATE = "BEGIN IMMEDIATE"

#: Asked bare, SQLite answers the connection's current setting rather than
#: changing it, which is what makes a test able to read the rule back.
FK_SETTING = "PRAGMA foreign_keys"

#: The driver wording that means "the store would not hand over its write lock
#: within the wait". The DBAPI exception carries no code for the condition, so
#: the text is what there is to match, and this list is the one place a store
#: migration adds the next driver's wording — the *refusal* does not change
#: (docs/09: the MVP store is SQLite, the deployment store is PostgreSQL).
LOCK_MARKERS: tuple[str, ...] = ("database is locked", "database is busy")


def busy_timeout_ms() -> int:
    """The configured wait for the store's write lock (docs/09-config)."""

    return resolve_system_settings().database.busy_timeout_ms


def db_path() -> str:
    return os.environ.get(DB_PATH_ENV, DEFAULT_DB_PATH)


def db_url() -> str:
    return f"sqlite+aiosqlite:///{db_path()}"


def ensure_db_dir() -> None:
    parent = os.path.dirname(db_path())
    if parent:
        os.makedirs(parent, exist_ok=True)


def _manual_isolation(dbapi_connection, connection_record) -> None:
    """Hand SQLite the transaction keywords SQLAlchemy sends in `begin`."""

    dbapi_connection.isolation_level = None


def _foreign_keys_on(dbapi_cursor) -> None:
    """FKs for the whole connection, before SQLAlchemy sends its own `BEGIN`."""

    dbapi_cursor.exec_driver_sql(FK_PRAGMA)


def _write_lock_at_open(dbapi_cursor) -> None:
    """Take the write lock when the transaction opens (docs/09-enforcement)."""

    dbapi_cursor.exec_driver_sql(BEGIN_IMMEDIATE)


def _engine(*, write_lock: bool = False) -> AsyncEngine:
    """One engine, built at the configured path, with both pragmas wired in.

    `write_lock` is the difference between a transaction that commits (the one a
    transport opens, where the guard query must not be matchable by another
    process) and a read-only connection (which must not hold the write lock, or
    the board's nested reads refuse one another). Both get the FK pragma: the
    `begin` hook runs before SQLAlchemy's own transaction keyword, so FKs are
    already on when the transaction starts.
    """

    engine = create_async_engine(
        db_url(),
        # The lock wait is per connection as well, so it is set where the
        # connection opens (docs/09). sqlite3's own default happens to be 5 s —
        # the same number as the default setting — which is the point: the
        # behavior is unchanged, it is now a named, configurable choice a test
        # can drive and a deployment can raise.
        connect_args={"timeout": busy_timeout_ms() / 1000},
    )
    event.listen(engine.sync_engine, "connect", _manual_isolation)
    event.listen(engine.sync_engine, "begin", _foreign_keys_on)
    if write_lock:
        event.listen(engine.sync_engine, "begin", _write_lock_at_open)
    return engine


@asynccontextmanager
async def _refuse_lock_timeouts() -> AsyncIterator[None]:
    """Turn an expired lock wait into the refusal docs/06 names: `BUSY`.

    A store that will not hand over its write lock is a refusal of the *store*,
    not of the board: this service read no card state at all, so it can name
    nothing about the card except the timeout that ran out. That is why the
    refusal carries `busy_timeout_ms` and no `legal` set, and why nothing here
    retries on the caller's behalf — a second writer holding the lock is board
    state this service has not read, so retrying would be guessing at it
    (docs/09-enforcement).

    Registered around the connection (not around each statement) so the wait
    that expires *opening* a `BEGIN IMMEDIATE` is refused the same way as one
    that expires mid-transaction; both mean the same thing to the caller.
    """

    try:
        yield
    except OperationalError as exc:
        measured = str(exc.orig if exc.orig is not None else exc).lower()
        if not any(marker in measured for marker in LOCK_MARKERS):
            raise
        timeout = busy_timeout_ms()
        raise reject(
            BUSY,
            "the store did not hand over its write lock in time: nothing was read"
            " or written, so run the same call again",
            details={"busy_timeout_ms": timeout},
        ) from exc


@asynccontextmanager
async def transaction() -> AsyncIterator:
    """Open one committing transaction; yield the connect-state object.

    The `begin` hook registered on the engine sends `BEGIN IMMEDIATE` before
    SQLAlchemy's own transaction keyword, so SQLite's write lock belongs to
    this transaction from the moment it opens: a service that reads a guard
    after this point cannot be matched by another process's guard read.
    """

    ensure_db_dir()
    engine = _engine(write_lock=True)
    try:
        async with _refuse_lock_timeouts(), engine.begin() as conn:
            yield conn
    finally:
        await engine.dispose()


@asynccontextmanager
async def readonly() -> AsyncIterator:
    """Connect-state for queries that mutate nothing.

    The FK pragma comes from the engine's `begin` hook, so a reference docs/03
    forbids is refused on the way in, not only on the way out — and a read
    connection never becomes a silent write.
    """

    ensure_db_dir()
    engine = _engine()
    try:
        async with _refuse_lock_timeouts(), engine.connect() as conn:
            yield conn
    finally:
        await engine.dispose()


async def snapshot_board(destination: str) -> None:
    """SQLite `VACUUM INTO` compaction snapshot (docs/09-backups)."""

    ensure_db_dir()
    engine = _engine()
    try:
        async with _refuse_lock_timeouts(), engine.connect() as conn:
            await conn.execute(sa_text("VACUUM INTO :dest").bindparams(dest=destination))
    finally:
        await engine.dispose()
