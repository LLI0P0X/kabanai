"""The runner wrapper's skills sync duty (docs/05 duty 2, docs/03 skills).

Pull the project's `skills` rows — shared (`project_id` NULL) and the
project's own — write them to the worktree's `.claude/skills/`, and compare by
`sha`: an unchanged skill is not rewritten. The table is docs/03's
(`UNIQUE (project_id, name)`, the `sha` column "workers sync by it"); the read
this duty pulls through landed with the skills library (KBN-87, docs/06
`get_skills`), and the wrapper's production MCP-client path to call it is
still owed (open point 1).

The readings this module records (KBN-78's open points):

* **The skills read path (open point 1).** The wrapper is an MCP client and
  never opens the board DB, so the duty pulls the rows through a `BoardClient`
  verb (`get_skills`, named in `board.py`). The server-side read landed with
  the skills library (KBN-87: docs/06's `get_skills` row, `skills.service.
  read`, the `skills` module claiming the `skill.*` event family — docs/09:
  a type no module claims is a defect). The wrapper's production MCP-client
  path is still **owed** the way every verb's is. The sync algorithm stays
  wrapper-side (KBN-78's acceptance item 3, "no skills read enters backend/"):
  tests/test_skills.py walks the duty over the production door's body, and
  tests/test_wrapper_driver.py answers the verb with a double over rows
  seeded as test scaffolding, running the SQL the production read runs.
* **The sha comparison (open point 7).** The comparison key is the row's own
  `sha` column against the sha256 of the file in the worktree. No host-side
  state file remembers what was written last: the worktree is per-attempt
  (the git duty removes or stashes it) and the file's hash is the ground
  truth — a state file would say "unchanged" about a file the fresh worktree
  does not hold. docs/03 names the column a "content hash" without naming the
  algorithm; the wrapper reads sha256 of the UTF-8 content (the repo's
  family: `token_hash` is sha256), and a writer that hashed differently fails
  safe: the comparison never matches, the file is rewritten every sync, and
  no skip is ever wrong.
* **The layout.** `.claude/skills/<name>/SKILL.md` holding the row's content:
  docs/05 duty 2 names the directory, docs/03's comment names the file ("the
  SKILL.md body"), and the per-name directory is the shape Claude Code's own
  skills carry. A name that is not a single safe path segment is refused
  `SkillsError`, never silently sanitized, and the refusal lands before any
  write — a malformed row aborts the whole sync, never a partial one.
* **Shared and project rows with one name.** `UNIQUE (project_id, name)`
  allows a shared skill and the project's own to carry one name (a NULL
  project id does not collide with itself); the project's own wins — it is
  written last and the write is last-wins. The read's body carries each row's
  `project_id` so the duty can order them.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .board import BoardClient, unwrap

#: The directory docs/05 duty 2 names in the worktree.
SKILLS_DIR = ".claude/skills"

#: The file docs/03's `content` comment names ("SKILL.md body").
SKILL_FILE = "SKILL.md"


class SkillsError(RuntimeError):
    """The skills duty could not satisfy itself on the rows it pulled.

    A malformed row or a name that is not a safe path segment surfaces here —
    never silently sanitized, never a partial write. A board **refusal** is
    not this: it surfaces as `BoardRefusal` from `unwrap`, with its code and
    details.
    """


@dataclass(frozen=True)
class SyncResult:
    """What one sync did: the skills it wrote and the skills it skipped.

    `skipped` is the acceptance's proof shape (docs/05 duty 2): an unchanged
    skill — the worktree's file already hashing to the row's `sha` — is not
    rewritten, and the duty says so by name rather than by a file's silence.
    """

    written: list[str]
    skipped: list[str]


def _fields(row: Any) -> tuple[str, str, str, str | None]:
    """One row's `(name, content, sha, project_id)`, or a `SkillsError`.

    The read's body carries each row; a row missing a field the duty needs,
    or a name that is not a single safe path segment, is refused by name —
    the duty never guesses what a malformed row meant.
    """

    if not isinstance(row, Mapping):
        raise SkillsError(f"the skills read answered a row that is not an object: {row!r}")
    name = row.get("name")
    content = row.get("content")
    sha = row.get("sha")
    if not isinstance(name, str) or not isinstance(content, str) or not isinstance(sha, str):
        raise SkillsError(f"the skills read answered a row missing name/content/sha: {row!r}")
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise SkillsError(f"skill name {name!r} is not a single safe path segment")
    project_id = row.get("project_id")
    if project_id is not None and not isinstance(project_id, str):
        raise SkillsError(f"the skills read answered a row whose project_id is not text: {row!r}")
    return name, content, sha, project_id


def sync_skills(worktree: Path, rows: Iterable[Any]) -> SyncResult:
    """Write the pulled rows into the worktree, comparing by `sha` (duty 2).

    Shared rows (project_id NULL) are written first and the project's own
    last, so a name both carry resolves to the project's own (last write
    wins). A file already hashing to the row's sha is not rewritten; every
    other file is written from the row's content.
    """

    entries = [_fields(row) for row in rows]
    entries.sort(key=lambda entry: entry[3] is not None)  # stable: shared first
    written: list[str] = []
    skipped: list[str] = []
    for name, content, sha, _project_id in entries:
        path = worktree / SKILLS_DIR / name / SKILL_FILE
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha:
            skipped.append(name)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
        written.append(name)
    return SyncResult(written=written, skipped=skipped)


async def sync_project_skills(board: BoardClient, project: str, worktree: Path) -> SyncResult:
    """Duty 2's whole leg: pull the project's rows through the board, sync.

    The verb the duty calls (`get_skills`) names the read docs/05 duty 2
    implies: the shared and the project's own rows — docs/06 carries it and
    the server-side read is built (KBN-87). The wrapper's production
    MCP-client path is still owed (the module docstring, open point 1); until
    it lands the wrapper has no production path to call it through, and the
    tests answer it with a double over seeded rows.
    """

    body = unwrap(await board.get_skills(project))
    rows = body.get("skills")
    if not isinstance(rows, list):
        raise SkillsError(f"the skills read answered a body without a skills list: {body!r}")
    return sync_skills(worktree, rows)