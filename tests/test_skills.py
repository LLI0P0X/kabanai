"""KBN-87: the skills library — the module, the get_skills door, versioned writes.

The card's four acceptance items, each proven here (the filing's pictures 1-10
are the measurements this file starts from):

* **the-read-the-wrapper-calls** — `get_skills` answers at the MCP door with
  the project's shared and own rows in the shape the sync duty consumes (KBN-78's
  double established it: `{skills[] {name, version, content, sha, project_id}}`),
  and the wrapper's owed verb has its production server-side counterpart: the
  leg walks the real door's body into the wrapper's real `sync_project_skills`,
  so the duty writes the worktree from the production read and skips by sha on
  the second pass. The docs/06 row is registered — the door offers the tool.
* **versioned-writes-land** — a create and an update through the human door
  write the row with the version incremented (create at 1, update +1, and no
  content-diff logic: an update carrying identical content still increments)
  and the sha equal to sha256 of the content; the `UNIQUE (project_id, name)`
  violation answers `CONFLICT` — a named code with details — not a traceback,
  and nothing of the refused write lands.
* **the-events-name-the-family** — create emits `skill.added`, update emits
  `skill.updated` through the bus with the skills module claiming both
  (`events.py`'s `EMITS`, the registry's owner), the payloads the registered
  shapes validate, project-scoped and actor-attributed like every row.
* **scope-and-refusals** — the doors are project-scoped and role-gated like
  the KBN-83 write doors: an unauthenticated bearer (`UNKNOWN_TOKEN`), a
  wrong-project token (`SCOPE_DENIED`), an under-role caller (`ROLE_REQUIRED`
  — an agent, a plain human member), an unknown project (`UNKNOWN_PROJECT`)
  and an unknown ask key (the closed model's 422) are refused with the
  established codes, and nothing lands.

The proof shape: a walked board the test builds (conftest's `board` — a real
temp file at alembic head, AGENTS.md), REST legs through `TestClient` over its
own server instance (KBN-83's shape), MCP legs over the door's own wire
(test_mcp_tools's shape), and the wrapper's real sync duty over the real
door's body. The shared row is seeded as test scaffolding — direct SQL on the
test board, the shape test_wrapper_driver seeds with — because the door writes
the project's own rows only (the card's recorded reading: a workspace-level
shared-skill editor stays an open question, not built).
"""

import asyncio
import hashlib
import sqlite3
import uuid

import httpx2
import pytest
from fastapi.testclient import TestClient
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.events.bus import feed
from kabanai.events.types import EVENT_OWNERS, EVENT_PAYLOADS
from kabanai.main import create_app
from kabanai.mcp import Door
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.projects.service import find_project
from kabanai.modules.skills.events import EMITS, MODULE
from kabanai_worker.skills import sync_project_skills
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError
from test_wrapper_git import DoorBoard

SHARED_CONTENT = "# shared style\nthe workspace's own conventions"
OWN_CONTENT = "# deploy check\nthe project's own steps"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, as `tests/test_ui_write_doors.py`
    builds it: one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


def _sha(content: str) -> str:
    """The sha the row must carry: sha256 of the UTF-8 content (KBN-78's reading)."""

    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _walk(call) -> dict[str, str]:
    """The board this file drives: kaban (llipox the owner, nadia the
    maintainer, guest the plain member, wrapper-dev the agent) and kild
    (pavel the owner), with a token per bearer the refusals name."""

    for argv in (
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
        ["human", "add", "nadia", "--project", "kaban", "--role", "maintainer"],
        ["human", "add", "guest", "--project", "kaban", "--role", "member"],
        ["agent", "add", "wrapper-dev", "--project", "kaban", "--level", "1"],
        ["project", "add", "kild", "--prefix", "KLD", "--owner", "pavel"],
    ):
        code, _body, err = call(argv)
        assert code == 0, f"the board refused the fixture walk: {err}"
    tokens: dict[str, str] = {}
    for project, actor in (
        ("kaban", "llipox"),
        ("kaban", "nadia"),
        ("kaban", "guest"),
        ("kaban", "wrapper-dev"),
        ("kild", "pavel"),
    ):
        code, body, err = call(["token", "issue", "--project", project, "--actor", actor])
        assert code == 0, f"the board refused to mint a token: {err}"
        tokens[actor] = str(body["token"])
    return tokens


def _seed_shared(board: str, name: str, content: str) -> None:
    """One workspace-shared row as test scaffolding (test_wrapper_driver's
    shape): the door writes the project's own rows only — the shared-skill
    editor is the open question the card records, not built."""

    con = sqlite3.connect(board)
    try:
        con.execute(
            "INSERT INTO skills (id, project_id, name, version, content, sha) "
            "VALUES (?, NULL, ?, 1, ?, ?)",
            (f"skill-{uuid.uuid4()}", name, content, _sha(content)),
        )
        con.commit()
    finally:
        con.close()


async def _wire(token: str, tool: str, arguments: dict) -> dict:
    """One tool call over the wire, through a door of its own: the body it answered
    (test_mcp_tools's shape)."""

    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers={"Authorization": f"Bearer {token}"},
    )
    async with door.manager.run(), Client(
        streamable_http_client(f"{origin}{door.path}", http_client=http),
        raise_exceptions=True,
    ) as client:
        answer = await client.call_tool(tool, arguments)
    assert answer.structured_content is not None, "a handler answer reaches the client structured"
    return dict(answer.structured_content)


# ---------------------------------------------------------------------------
# Acceptance 1: the read the wrapper calls
# ---------------------------------------------------------------------------


def test_the_read_answers_the_shape_the_sync_duty_consumes(board, call, tmp_path) -> None:
    # Synchronous on purpose (test_mcp_tools's pattern): the CLI runs its own
    # event loop, so the wire work is reached through asyncio.run around a
    # helper instead of an async body.
    tokens = _walk(call)
    _seed_shared(board, "shared-style", SHARED_CONTENT)
    with served() as client:
        created = client.post(
            "/projects/kaban/skills",
            json={"name": "deploy-check", "content": OWN_CONTENT},
            headers=bearer(tokens["llipox"]),
        )
        assert created.status_code == 200, created.text
        other = client.post(
            "/projects/kild/skills",
            json={"name": "kild-only", "content": "# kild\n"},
            headers=bearer(tokens["pavel"]),
        )
        assert other.status_code == 200, other.text

    body = asyncio.run(_wire(tokens["llipox"], "get_skills", {"project": "kaban"}))
    rows = body["skills"]
    # The shape KBN-78's double established: the five keys, nothing more.
    assert {row["name"] for row in rows} == {"shared-style", "deploy-check"}
    for row in rows:
        assert set(row) == {"name", "version", "content", "sha", "project_id"}
    by_name = {row["name"]: row for row in rows}
    assert by_name["shared-style"]["project_id"] is None
    assert by_name["shared-style"]["content"] == SHARED_CONTENT
    assert by_name["shared-style"]["sha"] == _sha(SHARED_CONTENT)
    assert by_name["shared-style"]["version"] == 1

    async def kaban_id() -> str:
        async with readonly() as conn:
            return (await find_project(conn, "kaban")).id

    assert by_name["deploy-check"]["project_id"] == asyncio.run(kaban_id())
    assert by_name["deploy-check"]["content"] == OWN_CONTENT
    assert by_name["deploy-check"]["sha"] == _sha(OWN_CONTENT)

    # The wrapper's owed verb has its production counterpart: the duty consumes
    # this body — writes the worktree from the production read, skips by sha on
    # the second pass (docs/05 duty 2). The client is test_wrapper_git's
    # DoorBoard (the pattern test_wrapper_driver imports too): the whole
    # protocol over the board's own door in-process, `get_skills` among it.
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    duty = DoorBoard(tokens["llipox"])
    first = asyncio.run(sync_project_skills(duty, "kaban", worktree))
    assert sorted(first.written) == ["deploy-check", "shared-style"]
    assert (worktree / ".claude/skills/deploy-check/SKILL.md").read_text(
        encoding="utf-8"
    ) == OWN_CONTENT
    assert (worktree / ".claude/skills/shared-style/SKILL.md").read_text(
        encoding="utf-8"
    ) == SHARED_CONTENT
    second = asyncio.run(sync_project_skills(duty, "kaban", worktree))
    assert sorted(second.skipped) == ["deploy-check", "shared-style"]
    assert not second.written

    # The docs/06 row is registered: the door offers the tool with its argument.
    async def offered_tools() -> dict[str, dict]:
        async with Client(Door().server, raise_exceptions=True) as client:
            tools = (await client.list_tools()).tools
        return {tool.name: tool.input_schema for tool in tools}

    offered = asyncio.run(offered_tools())
    assert "get_skills" in offered, "the door's registry and docs/06's table must agree"
    assert "project" in offered["get_skills"]["properties"]


# ---------------------------------------------------------------------------
# Acceptance 2: versioned writes land
# ---------------------------------------------------------------------------


def test_versioned_writes_land_with_the_sha_and_the_conflict(board, call) -> None:
    tokens = _walk(call)
    second_content = "# deploy check\nsecond"
    with served() as client:
        created = client.post(
            "/projects/kaban/skills",
            json={"name": "deploy-check", "content": OWN_CONTENT},
            headers=bearer(tokens["llipox"]),
        )
        assert created.status_code == 200, created.text
        # A create lands version 1 (docs/03's default) and the sha of its content.
        assert created.json() == {
            "name": "deploy-check",
            "version": 1,
            "sha": _sha(OWN_CONTENT),
        }

        # The maintainer writes too (docs/08: owner/maintainer can edit).
        updated = client.put(
            "/projects/kaban/skills/deploy-check",
            json={"content": second_content},
            headers=bearer(tokens["nadia"]),
        )
        assert updated.status_code == 200, updated.text
        assert updated.json() == {
            "name": "deploy-check",
            "version": 2,
            "sha": _sha(second_content),
        }

        # Version increments on every accepted write — no content-diff logic:
        # an update carrying identical content still increments.
        again = client.put(
            "/projects/kaban/skills/deploy-check",
            json={"content": second_content},
            headers=bearer(tokens["llipox"]),
        )
        assert again.status_code == 200, again.text
        assert again.json()["version"] == 3

        # The UNIQUE (project_id, name) violation: a named refusal with details
        # the caller can act on, never a traceback.
        clash = client.post(
            "/projects/kaban/skills",
            json={"name": "deploy-check", "content": "third"},
            headers=bearer(tokens["llipox"]),
        )
        assert clash.status_code == 403, clash.text
        error = clash.json()["error"]
        assert error["code"] == "CONFLICT"
        assert error["details"] == {"project": "kaban", "name": "deploy-check"}

        # A name the library does not carry is the create door's fact, too —
        # the report_branch_state row's shape for a target never held (KBN-79).
        missing = client.put(
            "/projects/kaban/skills/no-such-skill",
            json={"content": "x"},
            headers=bearer(tokens["llipox"]),
        )
        assert missing.status_code == 403, missing.text
        assert missing.json()["error"]["code"] == "CONFLICT"

    # Nothing of the refused writes landed: the row stands at version 3 with
    # the second content and its sha, read back through the read door.
    body = asyncio.run(_wire(tokens["llipox"], "get_skills", {"project": "kaban"}))
    row = {item["name"]: item for item in body["skills"]}["deploy-check"]
    assert row["version"] == 3
    assert row["content"] == second_content
    assert row["sha"] == _sha(second_content)


# ---------------------------------------------------------------------------
# Acceptance 3: the events name the family
# ---------------------------------------------------------------------------


def test_the_events_name_the_family(board, call) -> None:
    tokens = _walk(call)
    with served() as client:
        created = client.post(
            "/projects/kaban/skills",
            json={"name": "deploy-check", "content": "v1"},
            headers=bearer(tokens["llipox"]),
        )
        assert created.status_code == 200, created.text
        updated = client.put(
            "/projects/kaban/skills/deploy-check",
            json={"content": "v2"},
            headers=bearer(tokens["llipox"]),
        )
        assert updated.status_code == 200, updated.text

    async def readback():
        async with readonly() as conn:
            project = await find_project(conn, "kaban")
            writer = await actor_of(conn, "llipox")
            added = await feed(conn, project_id=project.id, type_in={"skill.added"})
            changed = await feed(conn, project_id=project.id, type_in={"skill.updated"})
            return added, changed, project.id, writer.id

    added, changed, project_id, actor_id = asyncio.run(readback())
    assert len(added) == 1, "one create, one audit row"
    assert len(changed) == 1, "one update, one audit row"
    row = added[0]
    assert row.type == "skill.added"
    assert row.project_id == project_id, "every event row is project-scoped (docs/03)"
    assert row.actor_id == actor_id, "every write is attributed"
    assert row.card_id is None and row.attempt_id is None
    assert row.payload == {"name": "deploy-check", "version": 1}
    up = changed[0]
    assert up.type == "skill.updated"
    assert up.project_id == project_id and up.actor_id == actor_id
    assert up.payload == {"name": "deploy-check", "version": 2}

    # The skills module claims both, the registry owns both, and the registered
    # shape is what the bus validated the payloads against.
    assert MODULE == "skills"
    assert frozenset({"skill.added", "skill.updated"}) == EMITS
    assert EVENT_OWNERS["skill.added"] == "skills"
    assert EVENT_OWNERS["skill.updated"] == "skills"
    with pytest.raises(ValidationError):
        EVENT_PAYLOADS["skill.updated"].model_validate({"name": "deploy-check"})


# ---------------------------------------------------------------------------
# Acceptance 4: scope and refusals
# ---------------------------------------------------------------------------


def test_scope_and_refusals_leave_nothing_landing(board, call) -> None:
    tokens = _walk(call)
    with served() as client:
        # Unauthenticated: a bearer the board cannot map.
        garbage = client.post(
            "/projects/kaban/skills",
            json={"name": "x", "content": "y"},
            headers=bearer("not-a-token"),
        )
        assert garbage.status_code == 403, garbage.text
        assert garbage.json()["error"]["code"] == "UNKNOWN_TOKEN"

        # Wrong project: a valid token that does not reach this project.
        foreign = client.post(
            "/projects/kaban/skills",
            json={"name": "x", "content": "y"},
            headers=bearer(tokens["pavel"]),
        )
        assert foreign.status_code == 403, foreign.text
        assert foreign.json()["error"]["code"] == "SCOPE_DENIED"

        # Under role: the agent (agents write no skill) and a plain member.
        agent = client.post(
            "/projects/kaban/skills",
            json={"name": "x", "content": "y"},
            headers=bearer(tokens["wrapper-dev"]),
        )
        assert agent.status_code == 403, agent.text
        error = agent.json()["error"]
        assert error["code"] == "ROLE_REQUIRED"
        assert error["legal"] == ["maintainer", "owner"]
        assert error["details"]["role"] == "member"

        member = client.put(
            "/projects/kaban/skills/any-name",
            json={"content": "y"},
            headers=bearer(tokens["guest"]),
        )
        assert member.status_code == 403, member.text
        assert member.json()["error"]["code"] == "ROLE_REQUIRED"

        # An unknown project names itself, never a silent empty write.
        unknown = client.post(
            "/projects/no-such-project/skills",
            json={"name": "x", "content": "y"},
            headers=bearer(tokens["llipox"]),
        )
        assert unknown.status_code == 403, unknown.text
        assert unknown.json()["error"]["code"] == "UNKNOWN_PROJECT"

        # The closed model (KBN-86's pinned rule): an unknown ask key fails
        # loudly at the transport, never dropped on the way to a write.
        bogus_create = client.post(
            "/projects/kaban/skills",
            json={"name": "x", "content": "y", "bogus": 1},
            headers=bearer(tokens["llipox"]),
        )
        assert bogus_create.status_code == 422, bogus_create.text
        bogus_update = client.put(
            "/projects/kaban/skills/any-name",
            json={"content": "y", "bogus": 1},
            headers=bearer(tokens["llipox"]),
        )
        assert bogus_update.status_code == 422, bogus_update.text

    # The read door carries the same scoping: a project the bearer does not
    # reach is SCOPE_DENIED, and a project nobody knows names itself.
    denied = asyncio.run(_wire(tokens["llipox"], "get_skills", {"project": "kild"}))
    assert denied["error"]["code"] == "SCOPE_DENIED"
    unknown_read = asyncio.run(_wire(tokens["llipox"], "get_skills", {"project": "nope"}))
    assert unknown_read["error"]["code"] == "UNKNOWN_PROJECT"

    # Nothing landed: the library is still empty and no skill event exists.
    body = asyncio.run(_wire(tokens["llipox"], "get_skills", {"project": "kaban"}))
    assert body["skills"] == []

    async def skill_events() -> int:
        async with readonly() as conn:
            project = await find_project(conn, "kaban")
            rows = await feed(conn, project_id=project.id, type_in={"skill.added", "skill.updated"})
            return len(rows)

    assert asyncio.run(skill_events()) == 0