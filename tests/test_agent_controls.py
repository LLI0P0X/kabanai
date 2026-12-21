"""KBN-91: agent controls — pause and token rotation at the Agents page.

The card's acceptance items 1-3, each proven here over a real board the test
builds (the filing's pictures 1-8 are the measurements this file starts from;
acceptance 4's verify names `tests/test_ui_agents.py` — the page pin and its
legs):

* **pause-excludes-from-pickup** — a paused agent's `next_task` answers the
  plain `NO_TASK` an empty queue answers (the capacity-filter shape, over the
  MCP door — the surface the runner loop polls), after resume the agent is
  offered cards again, and the registry shows the status (the existing read).
  The walk claims a card first (so the pause has no live lease to collide
  with), closes the attempt (the settle leaves the agent idle), and pauses
  through the owner door.
* **the-pause-refusals-name** — pausing an agent with a live lease answers
  `CONFLICT` naming the card the lease holds (the details the caller acts on),
  a non-human caller answers `ROLE_REQUIRED` (the request_merge human-only
  precedent — the KIND gate, pinned by its `details.kind`), a member human
  answers `ROLE_REQUIRED` with the legal set (the role gate), resuming a
  non-paused agent answers `ILLEGAL_MOVE` naming the current status (the
  move-shaped reading), and nothing of any refusal lands: no status event,
  the statuses unchanged. The no-op pause (already paused) is the writer's
  established semantics — it lands nothing and answers the unchanged status,
  not a refusal (the card names the refused callers; the no-op is none).
* **rotation-replaces-the-token** — the owner door revokes the agent's live
  tokens in the project and issues one new one in the same transaction: the
  old bearers answer `UNKNOWN_TOKEN` (the existing `authenticate` mechanism,
  read at the REST /whoami door — the MCP door's verifier answers the SDK's
  `401 invalid_token` for a bearer it cannot map, by design), the new bearer
  authenticates over the MCP door, the raw value is answered once in the
  established `token issue` shape, and `token.revoked` / `token.issued` land
  as events read back from the feed. A refused rotation (member, then
  maintainer — the owner power) lands nothing: every token still
  authenticates and no revocation event exists.

The recorded readings the legs rest on (each named in the card comment):

* **picture 3 — the claim_task surface**: the exclusion is `next_task`'s, the
  surface docs/08 names and the runner loop polls; `claim_task` (the manual
  variant) names its card and is not excluded — the narrower reading.
* **picture 4 — the event count**: one `token.revoked` per revoked live token
  (the shape `revoke` answers per call — the event row is the feed copy of
  each revocation fact), one `token.issued` for the new token. The leg holds
  two live tokens in the project and reads two revocations back.
* **picture 5 — the pause door's role surface**: the skills `WRITE_ROLES`
  precedent (owner/maintainer for an act that changes agent behavior) over
  the human-supervision reading — the narrower of the two; the KIND gate
  (human-only) runs first, so an agent registered with an owner membership
  role is still refused. The path family: one door per act (pause, resume,
  rotate-token), the KBN-83 shape, on the actors router — the module owns
  both tables the acts touch.
* **picture 6 — the codes**: the live-lease pause is `CONFLICT` (the write
  collides with state already recorded — the lease row; the details name the
  card), the non-paused resume is `ILLEGAL_MOVE` (the act's own precondition
  fails — the claim gate's shape; the details name the status). No new code:
  the registered set is complete, as the filing measured.
* **the revocation scope**: the agent's live tokens whose scopes carry
  `project:<id>` — the other-project token (minted in kild) survives the
  kaban rotation, and the new token carries the issuing project's scope only
  (no inheritance of extra scopes; the CLI's `token issue` stays the path
  for a scoped mint).
* **the target check**: the agents family addresses agents — a human target
  answers `UNKNOWN_ACTOR`, never a silent rotation of the human's own token.

Review round 1 (owner) added the leg the suite was blind to: the expiry half
of `live_tokens_for`'s liveness read. An expired token is not live — picture
4's recorded count says "one token.revoked per revoked **live** token", and
the read's own docstring says the same — so rotation must not revoke one and
must not stamp its `revoked_at`. The owner's mutation of that clause (leaving
`if hit.revoked_at is None`) kept the full suite green; the pin below goes
red under it.

The proof shape is `tests/test_skills.py`'s: a walked board the test builds
(conftest's `board` — a real temp file at alembic head), REST legs through
`TestClient` over its own server instance, MCP legs over the door's own wire
(the `_call` shape `tests/test_mcp_tools.py` established).
"""

import asyncio

import httpx2
from fastapi.testclient import TestClient
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.events.bus import feed
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.mcp import Door
from kabanai.modules.actors.repo import find_token
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.projects.service import find_project
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, as `tests/test_skills.py`
    builds it: one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


# ---------------------------------------------------------------------------
# The board's verbs from a test, and the MCP wire (the KBN-83/85/87 helpers)
# ---------------------------------------------------------------------------


def _mint(call, project: str, actor: str) -> str:
    code, body, err = call(["token", "issue", "--project", project, "--actor", actor])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _walk(call) -> dict[str, str]:
    """The board this file drives: kaban (llipox the owner, nadia the
    maintainer, guest the plain member, worker and helper the agents) and
    kild — the rotation's scope leg mints the agent's other-project token
    there, the fixture the revocation scope reads."""

    for argv in (
        ["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"],
        ["human", "add", "nadia", "--project", "kaban", "--role", "maintainer"],
        ["human", "add", "guest", "--project", "kaban", "--role", "member"],
        ["agent", "add", "worker", "--project", "kaban", "--level", "1"],
        ["agent", "add", "helper", "--project", "kaban", "--level", "1"],
        ["project", "add", "kild", "--prefix", "KLD", "--owner", "pavel"],
    ):
        code, _body, err = call(argv)
        assert code == 0, f"the board refused the fixture walk: {err}"
    tokens: dict[str, str] = {}
    for project, actor in (
        ("kaban", "llipox"),
        ("kaban", "nadia"),
        ("kaban", "guest"),
        ("kaban", "worker"),
    ):
        tokens[actor] = _mint(call, project, actor)
    return tokens


def _card(call, title: str) -> str:
    code, body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _move(call, key: str, to: str, actor: str = "llipox") -> None:
    code, _body, err = call(
        ["card", "move", key, "--to", to, "--actor", actor, "--reason", f"walk-in: {key}"]
    )
    assert code == 0, f"the board refused the move into {to}: {err}"


def _to_ready(call, key: str) -> None:
    _move(call, key, "refinement")
    _move(call, key, "ready")


def _claim(call, key: str, actor: str) -> str:
    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim of {key} by {actor}: {err}"
    return str(body["attempt"])


def _actor_id(name: str) -> str:
    async def find() -> str:
        async with readonly() as conn:
            who = await actor_of(conn, name)
        return who.id

    return asyncio.run(find())


def _events(type_name: str, *, actor_id: str | None = None) -> list:
    """The project's feed rows of one type, oldest first — the read-back the
    events legs assert on (`tests/test_skills.py`'s feed shape)."""

    async def read() -> list:
        async with readonly() as conn:
            project = await find_project(conn, "kaban")
            rows = await feed(conn, project_id=project.id, type_in={type_name})
        if actor_id is not None:
            rows = [row for row in rows if row.actor_id == actor_id]
        return rows

    return asyncio.run(read())


def _call(token: str, tool: str, arguments: dict) -> dict:
    """One call over the MCP wire, through a door of its own: the body it
    answered (the `tests/test_mcp_tools.py` shape)."""

    async def run() -> dict:
        origin = resolve_system_settings().serving.origin
        door = Door()
        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=door.app),
            base_url=origin,
            headers=bearer(token),
        )
        async with door.manager.run(), Client(
            streamable_http_client(f"{origin}{door.path}", http_client=http),
            raise_exceptions=True,
        ) as client:
            answer = await client.call_tool(tool, arguments)
        assert (
            answer.structured_content is not None
        ), "a handler answer reaches the client structured"
        return dict(answer.structured_content)

    return asyncio.run(run())


# ---------------------------------------------------------------------------
# Acceptance 1: pause excludes from pickup; resume offers again
# ---------------------------------------------------------------------------


def test_a_paused_agent_is_not_offered_a_card_and_resume_offers_it_again(
    board, call
) -> None:
    """pause-excludes-from-pickup, the walk: the agent is offered a card
    before the pause, the pause lands through the owner door, the paused
    agent's `next_task` answers the plain `NO_TASK` an empty queue answers
    while a ready card waits, the registry shows the status, and after resume
    the agent is offered cards again."""

    tokens = _walk(call)
    worker_id = _actor_id("worker")

    # The agent is offered a card before the pause — and takes it.
    key_a = _card(call, "the card the picker takes")
    _to_ready(call, key_a)
    first = _call(tokens["worker"], "next_task", {"project": "kaban"})
    assert first["key"] == key_a, first
    # The attempt closes: the settle leaves the agent idle and the lease dead,
    # so the pause has no live-lease collision (the guard's own refusal is
    # acceptance 2's leg).
    code, _body, err = call(["attempt", "complete", first["attempt"], "--outcome", "success"])
    assert code == 0, f"the board refused the close: {err}"

    # A ready card waits while the agent is paused.
    key_b = _card(call, "the card waiting for the resumed picker")
    _to_ready(call, key_b)

    before = len(_events("agent.status_changed", actor_id=worker_id))
    with served() as client:
        paused = client.post(
            f"/projects/kaban/agents/{worker_id}/pause", headers=bearer(tokens["llipox"])
        )
    assert paused.status_code == 200, paused.text
    assert paused.json() == {"actor_id": worker_id, "status": "paused"}, paused.json()

    # The registry shows the status (the existing read).
    with served() as client:
        rows = client.get("/projects/kaban/agents", headers=bearer(tokens["llipox"])).json()
    worker_row = next(row for row in rows if row["name"] == "worker")
    assert worker_row["status"] == "paused", worker_row

    # The paused agent's next_task answers the plain NO_TASK an empty queue
    # answers — the capacity-filter shape, never a refusal of the queue
    # caller (picture 3's recorded reading: the exclusion is next_task's).
    held = _call(tokens["worker"], "next_task", {"project": "kaban"})
    assert held.get("error", {}).get("code") == "NO_TASK", (
        f"a paused agent is not offered a card: next_task answered {held}"
    )
    assert held["error"]["details"]["project"] == "kaban", held

    # A second pause is the writer's no-op: it lands nothing and answers the
    # unchanged status — not a refusal (the card names the refused callers).
    with served() as client:
        again = client.post(
            f"/projects/kaban/agents/{worker_id}/pause", headers=bearer(tokens["llipox"])
        )
    assert again.status_code == 200, again.text
    assert again.json()["status"] == "paused", again.json()
    assert len(_events("agent.status_changed", actor_id=worker_id)) == before + 1, (
        "the no-op pause wrote no second event (set_status's no-op semantics)"
    )

    # Resume: the status returns to idle and the agent is offered cards again.
    with served() as client:
        resumed = client.post(
            f"/projects/kaban/agents/{worker_id}/resume", headers=bearer(tokens["llipox"])
        )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json() == {"actor_id": worker_id, "status": "idle"}, resumed.json()
    assert len(_events("agent.status_changed", actor_id=worker_id)) == before + 2, (
        "the resume wrote its own event (paused → idle)"
    )
    picked = _call(tokens["worker"], "next_task", {"project": "kaban"})
    assert picked["key"] == key_b, picked
    # The pick's own claim sets the status `working` — the third event of the
    # walk (claim → working, close's settle → idle, pause, resume, claim).
    assert len(_events("agent.status_changed", actor_id=worker_id)) == before + 3


# ---------------------------------------------------------------------------
# Acceptance 2: the refusals name what the caller can act on; nothing lands
# ---------------------------------------------------------------------------


def test_the_pause_refusals_name_what_the_caller_can_act_on(board, call) -> None:
    """the-pause-refusals-name: every refusal carries a named code with
    details the caller acts on (picture 6's recorded readings), and nothing
    of a refused pause lands — no status event, the statuses unchanged."""

    tokens = _walk(call)
    worker_id = _actor_id("worker")
    helper_id = _actor_id("helper")

    # The live-lease holder: a card claimed, the status `working`.
    key = _card(call, "the card the live-lease holder works")
    _to_ready(call, key)
    _claim(call, key, "worker")

    with served() as client:
        # The live-lease pause: CONFLICT — the write collides with state
        # already recorded (the lease row), the details name the card.
        conflict = client.post(
            f"/projects/kaban/agents/{worker_id}/pause", headers=bearer(tokens["llipox"])
        )
        assert conflict.status_code == REFUSAL_STATUS, conflict.text
        body = conflict.json()["error"]
        assert body["code"] == "CONFLICT", body
        assert body["details"]["leases"][0]["card"] == key, body
        assert body["details"]["leases"][0]["lease_expires_at"], body
        assert key in body["message"], body

        # The non-human caller: ROLE_REQUIRED — the KIND gate (the
        # request_merge human-only precedent), pinned by its details.kind.
        agent_call = client.post(
            f"/projects/kaban/agents/{worker_id}/pause", headers=bearer(tokens["worker"])
        )
        assert agent_call.status_code == REFUSAL_STATUS, agent_call.text
        body = agent_call.json()["error"]
        assert body["code"] == "ROLE_REQUIRED", body
        assert body["details"] == {"kind": "agent"}, body

        # The member caller: ROLE_REQUIRED with the legal set — the role
        # gate (picture 5's recorded reading: the skills WRITE_ROLES precedent).
        member_call = client.post(
            f"/projects/kaban/agents/{worker_id}/pause", headers=bearer(tokens["guest"])
        )
        assert member_call.status_code == REFUSAL_STATUS, member_call.text
        body = member_call.json()["error"]
        assert body["code"] == "ROLE_REQUIRED", body
        assert body["legal"] == ["maintainer", "owner"], body
        assert body["details"] == {"role": "member"}, body

        # The non-paused resume: ILLEGAL_MOVE naming the status — the
        # move-shaped reading (the claim gate's shape). Working, then idle.
        working_resume = client.post(
            f"/projects/kaban/agents/{worker_id}/resume", headers=bearer(tokens["llipox"])
        )
        assert working_resume.status_code == REFUSAL_STATUS, working_resume.text
        body = working_resume.json()["error"]
        assert body["code"] == "ILLEGAL_MOVE", body
        assert body["details"] == {"status": "working"}, body
        idle_resume = client.post(
            f"/projects/kaban/agents/{helper_id}/resume", headers=bearer(tokens["llipox"])
        )
        assert idle_resume.status_code == REFUSAL_STATUS, idle_resume.text
        body = idle_resume.json()["error"]
        assert body["code"] == "ILLEGAL_MOVE", body
        assert body["details"] == {"status": "idle"}, body

    # Nothing of the refusals landed: the statuses are unchanged and the
    # only status event is the claim's own (idle → working).
    with served() as client:
        rows = client.get("/projects/kaban/agents", headers=bearer(tokens["llipox"])).json()
    statuses = {row["name"]: row["status"] for row in rows}
    assert statuses["worker"] == "working", statuses
    assert statuses["helper"] == "idle", statuses
    worker_events = _events("agent.status_changed", actor_id=worker_id)
    assert len(worker_events) == 1, f"the refusals landed events: {worker_events}"
    assert worker_events[0].payload == {
        "name": "worker",
        "from_status": "idle",
        "to_status": "working",
    }
    assert _events("agent.status_changed", actor_id=helper_id) == []

    # The no-op pause: helper idle → paused lands one event; the second
    # pause lands nothing and answers the unchanged status.
    with served() as client:
        first = client.post(
            f"/projects/kaban/agents/{helper_id}/pause", headers=bearer(tokens["llipox"])
        )
        assert first.status_code == 200, first.text
        second = client.post(
            f"/projects/kaban/agents/{helper_id}/pause", headers=bearer(tokens["llipox"])
        )
        assert second.status_code == 200, second.text
        assert second.json()["status"] == "paused", second.json()
    helper_events = _events("agent.status_changed", actor_id=helper_id)
    assert len(helper_events) == 1, f"the no-op pause wrote a second event: {helper_events}"
    assert helper_events[0].payload["to_status"] == "paused"


# ---------------------------------------------------------------------------
# Acceptance 3: rotation replaces the token, answers the raw once, and lands
# the events — a refused rotation lands nothing
# ---------------------------------------------------------------------------


def test_rotation_replaces_the_token_and_answers_the_raw_once(board, call) -> None:
    """rotation-replaces-the-token: the owner door revokes the agent's live
    tokens in the project (the old bearers answer UNKNOWN_TOKEN), issues one
    new one whose raw value is answered once (the new bearer authenticates),
    and the revocations and the issue land as events read back from the feed
    (picture 4's recorded count: one revocation event per revoked token)."""

    tokens = _walk(call)
    worker_id = _actor_id("worker")
    kaban_id = asyncio.run(
        _async_project_id("kaban")
    )
    # The agent's tokens: the walk's kaban token, a second live kaban token
    # (the count leg), and a kild-scoped one (the scope leg — the other
    # project's token is not this project's to revoke).
    old = tokens["worker"]
    second = _mint(call, "kaban", "worker")
    other_project = _mint(call, "kild", "worker")

    with served() as client:
        # The owner power: a member, then a maintainer — both refused, and
        # nothing lands (every token still authenticates below, and no
        # revocation event exists).
        for bearer_token, role in ((tokens["guest"], "member"), (tokens["nadia"], "maintainer")):
            refused = client.post(
                f"/projects/kaban/agents/{worker_id}/rotate-token",
                headers=bearer(bearer_token),
            )
            assert refused.status_code == REFUSAL_STATUS, refused.text
            body = refused.json()["error"]
            assert body["code"] == "ROLE_REQUIRED", body
            assert body["legal"] == ["owner"], body
            assert body["details"] == {"role": role}, body
        # The target check: the agents family addresses agents — a human
        # target is refused, never a silent rotation of the human's own token.
        human_target = client.post(
            f"/projects/kaban/agents/{_actor_id('llipox')}/rotate-token",
            headers=bearer(tokens["llipox"]),
        )
        assert human_target.status_code == REFUSAL_STATUS, human_target.text
        assert human_target.json()["error"]["code"] == "UNKNOWN_ACTOR"

    # Nothing of the refused rotations landed.
    assert _call(old, "whoami", {})["name"] == "worker"
    assert _call(second, "whoami", {})["name"] == "worker"
    assert _events("token.revoked", actor_id=worker_id) == []

    # The owner rotates: the raw value is answered once, in the established
    # `token issue` shape, carrying the issuing project's scope only.
    with served() as client:
        rotated = client.post(
            f"/projects/kaban/agents/{worker_id}/rotate-token",
            headers=bearer(tokens["llipox"]),
        )
    assert rotated.status_code == 200, rotated.text
    body = rotated.json()
    new_raw = str(body["token"])
    assert body["id"], body
    assert body["scopes"] == [f"project:{kaban_id}"], body

    # The old bearers answer UNKNOWN_TOKEN — the existing authenticate
    # mechanism — at the REST /whoami door (the MCP door's verifier answers
    # the SDK's 401 invalid_token for a bearer it cannot map, by design).
    with served() as client:
        for dead in (old, second):
            refused = client.get("/whoami", headers=bearer(dead))
            assert refused.status_code == REFUSAL_STATUS, refused.text
            payload = refused.json()["error"]
            assert payload["code"] == "UNKNOWN_TOKEN", payload
            assert "revoked" in payload["message"], payload
    # The new bearer authenticates over the MCP door — the agent's own door.
    assert _call(new_raw, "whoami", {})["name"] == "worker"
    # The other-project token survives: rotation revokes the project's own.
    assert _call(other_project, "whoami", {})["name"] == "worker"

    # The events: one token.revoked per revoked live token (two — picture
    # 4's recorded count), one token.issued for the new one. The kaban feed
    # carries the two kaban mints plus the rotation's issue; the kild mint's
    # issue is kild's row, and the revocations are kaban's.
    revoked = _events("token.revoked", actor_id=worker_id)
    assert len(revoked) == 2, f"one revocation event per revoked token: {revoked}"
    assert all(row.payload == {"actor_id": worker_id} for row in revoked), revoked
    issued = _events("token.issued", actor_id=worker_id)
    assert len(issued) == 3, f"two kaban mints plus the rotation's issue: {issued}"
    assert issued[-1].payload["scopes"] == [f"project:{kaban_id}"], issued[-1]
    assert issued[-1].payload["expires_at"] is None, issued[-1]


# ---------------------------------------------------------------------------
# Review round 1 (owner, finding 2): the expiry half of the liveness read
# ---------------------------------------------------------------------------


def test_rotation_never_revokes_an_expired_token(board, call) -> None:
    """The expiry half of `live_tokens_for`'s liveness read, pinned: an
    EXPIRED token is not live, so rotation neither revokes it nor stamps its
    `revoked_at` — picture 4's recorded count ("one token.revoked per revoked
    LIVE token") and the read's own docstring both say it. The owner's
    mutation (dropping the expiry guard, leaving `if hit.revoked_at is None`)
    left the suite green; this leg goes red under it — the revocation delta
    becomes 2 and the expired row gets stamped.

    The leg mints an expired token beside the live one (`--expires-min -1`:
    `issue_token` computes `plus_minutes(now, -1)`, so the row is born
    expired), rotates through the owner door, and reads back three ways: the
    event count (exactly ONE `token.revoked`), the column fact (the expired
    row's `revoked_at` still NULL, read through the module's own `find_token`
    — the raw keys the row by hash), and the door (the expired bearer answers
    `UNKNOWN_TOKEN` "expired at", never "was revoked" — `authenticate`
    checks revocation BEFORE expiry, so the message is the proof the row was
    never stamped; REST /whoami carries the service's code, the MCP door's
    verifier would answer the SDK's 401 for the unmappable bearer)."""

    tokens = _walk(call)
    worker_id = _actor_id("worker")
    live = tokens["worker"]
    code, body, err = call(
        ["token", "issue", "--project", "kaban", "--actor", "worker", "--expires-min", "-1"]
    )
    assert code == 0, f"the board refused to mint the expired token: {err}"
    expired_raw = str(body["token"])

    with served() as client:
        rotated = client.post(
            f"/projects/kaban/agents/{worker_id}/rotate-token",
            headers=bearer(tokens["llipox"]),
        )
    assert rotated.status_code == 200, rotated.text
    new_raw = str(rotated.json()["token"])

    # Exactly ONE revocation: the live token. The expired one is not live.
    revoked = _events("token.revoked", actor_id=worker_id)
    assert len(revoked) == 1, f"the expired token was revoked too: {revoked}"

    # The live bearer is dead and the new one authenticates.
    with served() as client:
        dead = client.get("/whoami", headers=bearer(live))
    assert dead.json()["error"]["code"] == "UNKNOWN_TOKEN", dead.text
    assert _call(new_raw, "whoami", {})["name"] == "worker"

    # The expired token's `revoked_at` stays NULL — the column fact.
    async def stamped() -> str | None:
        async with readonly() as conn:
            row = await find_token(conn, expired_raw)
        assert row is not None, "the expired token's row vanished"
        return row.revoked_at

    assert asyncio.run(stamped()) is None, "rotation stamped the expired token"

    # And at the door: "expired at", never "was revoked" — the revoked
    # check runs first in `authenticate`, so the message proves the row was
    # never stamped.
    with served() as client:
        refused = client.get("/whoami", headers=bearer(expired_raw))
    assert refused.status_code == REFUSAL_STATUS, refused.text
    payload = refused.json()["error"]
    assert payload["code"] == "UNKNOWN_TOKEN", payload
    assert "expired at" in payload["message"], payload


async def _async_project_id(name: str) -> str:
    async with readonly() as conn:
        project = await find_project(conn, name)
    return project.id