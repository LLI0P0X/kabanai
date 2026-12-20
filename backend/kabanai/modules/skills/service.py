"""Rules for the skills library (docs/10 M4, docs/03 skills, docs/05 duty 2).

The library is the server-side counterpart the wrapper's sync duty pulls
through: `read` answers the shape the duty consumes (docs/06 `get_skills`,
KBN-78's double established it), and the writes are the versioned human doors
(docs/08 Skills — the editor's versioning). The server holds no sync logic:
the comparison, the layout and the ordering are the duty's (worker/), and a
row's `sha` is what they compare by.

The readings this module records (KBN-87, plus KBN-88's field-set bullet):

* **sha is sha256 of the UTF-8 content** — the family the repo's hashes keep
  (`core.tokens.hash_token`), and the wrapper's comparison key: a differently-
  hashed writer fails safe (the comparison never matches, the file is rewritten
  every sync, no skip is ever wrong — KBN-78 open point 7).
* **version increments on every accepted write** — a create lands version 1
  (docs/03's default), an update lands the stored version plus one; there is
  no content-diff logic in this card, so an update carrying identical content
  still increments (docs/08 names the editor's versioning).
* **Writes gate to maintainer/owner** — docs/08's Config tab names "owner/
  maintainer can edit" for the configuration writes, and the library changes
  agent behavior (docs/10 M4), so a skill write is a configuration act; an
  agent writes no skill (docs/06 names no skill write verb) and answers
  `ROLE_REQUIRED` the way the merge grant's role gate answers.
* **The door writes the project's own rows** — a workspace-level shared-skill
  editor stays an open question, not built (the card's narrower reading).
* **No cap key joins with this card** — `limits` names card.payload's subjects
  and the debrief/title caps, none names skill content; a new key owes a
  docs/09 row and a closed-model entry, outside this card's named scope
  (filing picture 8's reading, recorded in the card comment).

And the reading KBN-88 adds:

* **The field set is built once** — `public_fields` is the library's only
  caller-facing projection (docs/06's one-field-set rule, KBN-54); both the
  MCP tool and the REST read sibling forward it, so neither transport builds
  its own view and one library reads identically at both doors.
"""

from __future__ import annotations

import hashlib
from typing import Any

from ...core.errors import CONFLICT, ROLE_REQUIRED, reject
from ...events.bus import publish
from ..actors.service import role_of
from ..projects.service import find_project
from .events import MODULE
from .models import SkillRow
from .repo import find, insert_skill, rows_for
from .repo import write_content as land_content

#: The roles a skill write needs (docs/08 Skills/Config: "owner/maintainer can
#: edit"). The set the library's configuration act gates to — an agent's
#: membership role (`member`) is outside it, and so is a plain human's.
WRITE_ROLES = frozenset({"owner", "maintainer"})


def _content_sha(content: str) -> str:
    """The row's `sha`: sha256 of the UTF-8 content (docs/03, KBN-78's reading)."""

    return hashlib.sha256(content.encode("utf-8")).hexdigest()


async def _writer(conn, *, project_id: str, actor_id: str) -> None:
    """The role gate every write passes: maintainer or owner of the project."""

    role = await role_of(conn, project_id=project_id, actor_id=actor_id)
    if role not in WRITE_ROLES:
        raise reject(
            ROLE_REQUIRED,
            f"editing the skills library needs one of roles {sorted(WRITE_ROLES)} "
            f"on this project",
            legal=sorted(WRITE_ROLES),
            details={"role": role},
        )


async def read(conn, *, project_ref: str) -> list[SkillRow]:
    """The project's library rows: shared (`project_id` NULL) and its own.

    A project the board does not know answers `UNKNOWN_PROJECT` — the read
    names the project it could not find rather than answering an empty library
    for a typo (docs/06's id-naming codes).
    """

    project = await find_project(conn, project_ref)
    return await rows_for(conn, project_id=project.id)


def public_fields(row: SkillRow) -> dict[str, Any]:
    """One row's caller-facing field set — docs/06 `get_skills`' five keys.

    Built here, the place every transport calls, under the one-field-set rule
    docs/06's `get_attempts` row states ("the field set is named once; no
    transport builds its own view" — KBN-54, the `get_comments` pattern). The
    MCP tool wraps the list in `{"skills": [...]}` and the REST sibling (KBN-88)
    answers it bare, but both forward these same five keys: one library reads
    identically at both doors, and the wrapper's sync duty compares the row's
    `sha` — the value the Skills page displays (KBN-88's cross-reference leg).
    """

    return {
        "name": row.name,
        "version": row.version,
        "content": row.content,
        "sha": row.sha,
        "project_id": row.project_id,
    }


async def create(
    conn,
    *,
    project_ref: str,
    name: str,
    content: str,
    actor_id: str,
) -> SkillRow:
    """Add one skill to the project's library, at version 1.

    The duplicate is the `UNIQUE (project_id, name)` fact the caller can act
    on: `CONFLICT` naming the skill and the door that writes it (docs/06 —
    "duplicate name"), never a driver traceback. The guard reads inside the
    caller's `BEGIN IMMEDIATE` transaction, so two racing creates cannot both
    pass it (docs/09-enforcement).
    """

    project = await find_project(conn, project_ref)
    await _writer(conn, project_id=project.id, actor_id=actor_id)
    if await find(conn, project_id=project.id, name=name) is not None:
        raise reject(
            CONFLICT,
            f"skill {name} already exists in {project.name}'s library; "
            f"the update door writes it",
            details={"project": project.name, "name": name},
        )
    row = await insert_skill(
        conn,
        project_id=project.id,
        name=name,
        version=1,
        content=content,
        sha=_content_sha(content),
    )
    await publish(
        conn,
        module=MODULE,
        type="skill.added",
        project_id=project.id,
        actor_id=actor_id,
        payload={"name": name, "version": row.version},
    )
    return row


async def update(
    conn,
    *,
    project_ref: str,
    name: str,
    content: str,
    actor_id: str,
) -> SkillRow:
    """Write one skill's new content, incrementing its version.

    A name the project does not carry is `CONFLICT` naming the create door
    that records it first — the `report_branch_state` row's shape for a target
    the ledger never held (KBN-79), not a guessed id. The row comes back
    re-read, so the answer is what landed, not what was asked for.
    """

    project = await find_project(conn, project_ref)
    await _writer(conn, project_id=project.id, actor_id=actor_id)
    existing = await find(conn, project_id=project.id, name=name)
    if existing is None:
        raise reject(
            CONFLICT,
            f"skill {name} is not in {project.name}'s library; "
            f"the create door records it first",
            details={"project": project.name, "name": name},
        )
    version = existing.version + 1
    sha = _content_sha(content)
    await land_content(
        conn, project_id=project.id, name=name, version=version, content=content, sha=sha
    )
    await publish(
        conn,
        module=MODULE,
        type="skill.updated",
        project_id=project.id,
        actor_id=actor_id,
        payload={"name": name, "version": version},
    )
    landed = await find(conn, project_id=project.id, name=name)
    if landed is None:
        raise reject(CONFLICT, f"the library lost skill {name} mid-write")
    return landed