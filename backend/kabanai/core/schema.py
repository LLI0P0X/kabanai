"""One SQLAlchemy metadata shared by every module's `models.py` (docs/03).

FKs are written as deferred name references -- `ForeignKey("projects.id")` -- so
module files stay independent of each other: a module never imports another
module's tables, only names them. Tables are declared once, at import; Alembic
revisions restate the same DDL explicitly (docs/03 is the authority).
"""

from __future__ import annotations

from sqlalchemy import MetaData

_SCHEMA = MetaData()


def schema_metadata() -> MetaData:
    """The single schema namespace for the board."""

    return _SCHEMA
