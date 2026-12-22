"""The `translation_jobs` queue table and its row shape (docs/03).

The queue the external translation service claims from (09-external-work),
shaped like `attempts` — the docs' own words — because claiming reuses the
same atomic lease machinery (06-jobs). The idempotency key is
`(card_id, lang, src_hash)`: at most one row per card, language and canonical
hash, so enqueuing the same fact twice changes nothing (docs/09). The table
carries no holder column — unlike `attempts` — so a claim records no bearer
and `result`/`fail` ask the row's status and never read the lease stamp (the
recorded reading, KBN-93). The DDL lives in the migration; this table is the
query shape the module's `repo.py` reads and writes.
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import Column, ForeignKey, Integer, Table, Text

from ...core.schema import schema_metadata

TRANSLATION_JOBS = Table(
    "translation_jobs",
    schema_metadata(),
    Column("id", Text, primary_key=True),
    Column("card_id", Text, ForeignKey("cards.id", ondelete="CASCADE"), nullable=False),
    Column("lang", Text, nullable=False),
    Column("src_hash", Text, nullable=False),
    Column("status", Text, nullable=False, server_default="queued"),
    Column("lease_expires_at", Text),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("error", Text),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)


class JobRow(BaseModel):
    id: str
    card_id: str
    lang: str
    src_hash: str
    status: str = "queued"
    lease_expires_at: str | None = None
    attempts: int = 0
    error: str | None = None
    created_at: str
    updated_at: str
