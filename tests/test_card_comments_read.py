"""KBN-68: the comments read at all three doors, and the guard that protects it.

docs/06 names no read of the feed at any door, so the terminal's verb is a
capability the door spec never describes. The card takes the narrower reading:
a comments read (``get_comments``) naming its field set, order, limit and
scoping, plus documenting the terminal's existing ``events show`` feed read.

What this file pins, one acceptance item per test:

* **the-ruling-is-readable** — a caller holding only the door it works at can
  read a named card's comments back in one stated order (newest first), each
  entry naming its actor and the moment it was written. The terminal and the
  MCP door answer from the same service call, so their bodies are compared
  verbatim.
* **the-ruling-predates-the-commit** — an acceptance item may ask that a ruling
  comment predate a branch's first commit, and a reviewer can answer that with
  verbs alone, never by reading the database. The comment's ``created_at`` is
  compared with the branch ledger's ``reported_at``.
* **the-read-is-scoped-and-guarded** — the read is scoped by project like every
  other read, and a comment payload it cannot parse answers the named code from
  docs/06 (``MALFORMED_COLUMN``) rather than a shortened list. The damage is
  planted as stored text, past every verb of this board.

The damage is planted as **stored text**, one ``sa.text`` statement, inside the
fixture's own transaction — the precedent ``tests/test_column_consult_guard.py``
set. A test that drives the CLI stays synchronous: the CLI runs its own event
loop, so the wire work is reached through ``asyncio.run`` around a helper.
Every board read goes through a board verb — ``card comments``, the MCP
``get_comments``, and the ``events show`` feed — and every query is scoped to
one project.
"""

import asyncio
import json

import httpx2
import sqlalchemy as sa
from fastapi.testclient import TestClient
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.main import create_app
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: Damage written straight at a comment's payload column, past every verb of
#: this board (the precedent tests/test_column_consult_guard.py set): a bare
#: word parses as neither the JSON docs/03 declares for a comment.added payload
#: nor anything else, and parsing as neither is the whole of the damage.
_DAMAGE_PAYLOAD = sa.text(
    "update events set payload = :value where id = :event_id and type = 'comment.added'"
)


def _poison_comment_payload(event_id: int) -> None:
    """Write damaged text into a comment's payload, past every verb of this board."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE_PAYLOAD, {"value": "not-json", "event_id": event_id})

    asyncio.run(write())


async def _wire(token: str, tool: str, arguments: dict) -> dict:
    """One tool call over the wire, through a door of its own: the body it answered."""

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


def _call(token: str, tool: str, arguments: dict) -> dict:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


def _door_error(answer: dict) -> dict:
    """The `error` body a door call answered, and a loud fail if it answered success."""

    assert "error" in answer, f"the door answered success where a refusal was due: {answer}"
    return dict(answer["error"])


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the same shape the door renders."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _event_id_for_comment(call, card_key: str, text: str) -> int:
    """The event id of a comment, read through the feed (never the database)."""

    code, rows, err = call(["events", "show", "--card", card_key])
    assert code == 0, f"the board refused its own feed: {err}"
    for row in rows:
        if row.get("type") == "comment.added":
            payload = row.get("payload", {})
            if isinstance(payload, dict) and payload.get("text") == text:
                return int(row["id"])
    raise AssertionError(f"no comment.added event with text {text!r} found for {card_key}")


def test_the_ruling_is_readable_at_both_doors(played, call) -> None:
    """Acceptance `the-ruling-is-readable`: the comments, newest first, actor and moment.

    A caller holding only the door it works at can read a named card's comments
    back in one stated order. The terminal and the MCP door answer from the same
    service call (``cards.service.comments``), so their bodies are compared
    verbatim — the evidence that one read path answers both doors.
    """

    worker = _agent(call, "comment-reader", 1)

    # Write two comments through the terminal.
    code, _body, err = call(
        ["card", "comment", "KBN-1", "--actor", "llipox", "--text", "first ruling"]
    )
    assert code == 0, f"the terminal refused the first comment: {err}"
    code, _body, err = call(
        ["card", "comment", "KBN-1", "--actor", "comment-reader", "--text", "second ruling"]
    )
    assert code == 0, f"the terminal refused the second comment: {err}"

    # Read them back through the terminal.
    code, terminal_comments, err = call(["card", "comments", "KBN-1"])
    assert code == 0, f"the terminal refused its own read: {err}"
    assert len(terminal_comments) == 2, f"expected 2 comments, got {len(terminal_comments)}"
    # Newest first: the second ruling should be first.
    assert terminal_comments[0]["text"] == "second ruling", (
        f"the order is not newest first: {terminal_comments}"
    )
    assert terminal_comments[1]["text"] == "first ruling", (
        f"the order is not newest first: {terminal_comments}"
    )
    # Each entry names the actor and the moment.
    for entry in terminal_comments:
        assert "actor_id" in entry, f"the entry does not name the actor: {entry}"
        assert "text" in entry, f"the entry does not name the text: {entry}"
        assert "created_at" in entry, f"the entry does not name the moment: {entry}"

    # Read them back through the MCP door.
    at_door = _call(worker, "get_comments", {"card_key": "KBN-1"})
    assert "error" not in at_door, f"the door refused the same ask: {at_door}"
    door_comments = at_door["comments"]
    assert len(door_comments) == 2, f"the door answered {len(door_comments)} comments"

    # Compare the bodies between doors: the terminal and the door should agree.
    assert terminal_comments == door_comments, (
        f"the two doors do not answer one ask alike:\n"
        f"terminal={terminal_comments}\n"
        f"door={door_comments}"
    )


def test_the_ruling_predates_the_branch_report(played, call) -> None:
    """Acceptance `the-ruling-predates-the-commit`: verbs alone, never the database.

    An acceptance item may ask that a ruling comment predate a branch's first
    commit, and a reviewer can answer that with verbs alone. The comment's
    ``created_at`` is compared with the branch ledger's ``reported_at``, both
    read through board verbs — ``card comments`` and ``branch show``.
    """

    # Write a ruling comment.
    code, _body, err = call(
        [
            "card",
            "comment",
            "KBN-1",
            "--actor",
            "llipox",
            "--text",
            "the ruling that shapes the work",
        ]
    )
    assert code == 0, f"the terminal refused the ruling: {err}"

    # Link a branch and report its state (this writes the ledger row with reported_at).
    branch = "kaban/KBN-1-comments-read"
    code, _body, err = call(["branch", "link", "KBN-1", branch, "--actor", "llipox"])
    assert code == 0, f"the board refused the branch link: {err}"
    code, _body, err = call(
        ["branch", "report", "KBN-1", branch, "pushed", "abc123", "--actor", "llipox"]
    )
    assert code == 0, f"the board refused the branch report: {err}"

    # Read the comments through the terminal.
    code, comments, err = call(["card", "comments", "KBN-1"])
    assert code == 0, f"the terminal refused the comments read: {err}"
    assert len(comments) == 1, f"expected 1 comment, got {len(comments)}"
    ruling_moment = comments[0]["created_at"]

    # Read the branch ledger through the terminal.
    code, ledger, err = call(["branch", "show", "KBN-1"])
    assert code == 0, f"the terminal refused the branch read: {err}"
    assert len(ledger) == 1, f"expected 1 branch, got {len(ledger)}"
    branch_moment = ledger[0]["reported_at"]
    assert branch_moment is not None, "the branch report did not set reported_at"

    # The ruling should predate the branch report.
    assert ruling_moment < branch_moment, (
        f"the ruling ({ruling_moment}) does not predate the branch report "
        f"({branch_moment})"
    )


def test_the_read_is_scoped_and_guarded(played, call) -> None:
    """Acceptance `the-read-is-scoped-and-guarded`: project scoping and the named refusal.

    The read is scoped by project like every other read: a comment on one
    project's card is not visible from another project's card. And a comment
    payload the read cannot parse answers ``MALFORMED_COLUMN`` naming the card
    and the column, as a scan that refuses the whole read before any ``limit``
    cut — never a shortened list and never a traceback.

    The damage is planted as stored text, past every verb of this board (the
    precedent tests/test_column_consult_guard.py set).
    """

    human = str(played["tokens"]["kaban"])

    # Write two comments on KBN-1 (project kaban). The older one will be damaged.
    code, _body, err = call(
        ["card", "comment", "KBN-1", "--actor", "llipox", "--text", "older ruling"]
    )
    assert code == 0, f"the terminal refused the first comment: {err}"
    code, _body, err = call(
        ["card", "comment", "KBN-1", "--actor", "llipox", "--text", "newer ruling"]
    )
    assert code == 0, f"the terminal refused the second comment: {err}"

    # Scoping: KBN-2 is in a different project (kild), so it should have no comments.
    # But first, let's add a card to the kild project to test scoping.
    # Actually, the played fixture already has a card in kild, but we need its key.
    # Let's just test that reading comments from a card in another project doesn't
    # see KBN-1's comments. We'll use the MCP door with a token from the kild project.
    kild_token = str(played["tokens"]["kild"])
    # The kild project has a card, but we don't know its key. Let's add one.
    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            "kild",
            "--actor",
            "pavel",
            "--title",
            "a card for scoping test",
        ]
    )
    assert code == 0, f"the board refused the kild card: {err}"
    kild_key = str(body["key"])

    # Try to read comments from the kild card with the kild token.
    # This should succeed (empty list) and not see KBN-1's comments.
    at_door = _call(kild_token, "get_comments", {"card_key": kild_key})
    assert "error" not in at_door, f"the door refused the scoping read: {at_door}"
    assert at_door["comments"] == [], (
        f"the read leaked comments from another project: {at_door}"
    )

    # Now plant damage in the OLDER comment's payload. This pins the guard-before-cut
    # clause: with --limit 1, the cut would keep only the newer (undamaged) comment,
    # but the guard must run over every row before the cut, so it still refuses.
    event_id = _event_id_for_comment(call, "KBN-1", "older ruling")
    _poison_comment_payload(event_id)

    # Read the comments through the terminal — should refuse with MALFORMED_COLUMN.
    code, _body, err = call(["card", "comments", "KBN-1"])
    assert code == 1, "the terminal accepted an ask over an unparseable payload"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the damage answered another code: {at_terminal}"
    )
    # The scan refusal uses the malformed list format (like the attempts history scan).
    assert at_terminal["details"]["count"] == 1, (
        f"the scan did not count one damaged payload: {at_terminal}"
    )
    assert at_terminal["details"]["malformed"] == [
        {"card": "KBN-1", "column": "payload"}
    ], f"the refusal does not name the card and the column: {at_terminal}"

    # Read the comments through the MCP door — should refuse the same way.
    at_door = _call(human, "get_comments", {"card_key": "KBN-1"})
    at_door_error = _door_error(at_door)
    assert at_door_error == at_terminal, (
        f"the two doors refused the damage differently:\n{at_door_error}\n{at_terminal}"
    )

    # The limit should not hide the damage: even with --limit 1, the guard runs first.
    # This is the pin for the guard-before-cut clause: the cut would keep only the
    # newer (undamaged) comment, but the guard runs over every row before the cut.
    code, _body, err = call(["card", "comments", "KBN-1", "--limit", "1"])
    assert code == 1, "the limit hid the damage"
    limited_error = _terminal_error(err)
    assert limited_error == at_terminal, (
        f"the limit changed the refusal:\n{limited_error}\n{at_terminal}"
    )


def _rest_served() -> TestClient:
    """A TestClient over its own server instance, so its door is its own too."""

    application, _door = create_app()
    return TestClient(application)


def _rest_bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_the_rest_door_answers_the_same_body_and_refuses_alike(played, call) -> None:
    """Acceptance `the-ruling-is-readable` at the third door: REST.

    The terminal and the MCP door are pinned above. This test walks the REST
    surface route by route: read a comment through REST, compare the body
    verbatim with the terminal's, and prove the refusal at this door too
    (a token scoped to another project answers SCOPE_DENIED, never a leak).
    """

    human_token = str(played["tokens"]["kaban"])
    kild_token = str(played["tokens"]["kild"])

    # Write a comment through the terminal.
    code, _body, err = call(
        ["card", "comment", "KBN-1", "--actor", "llipox", "--text", "a ruling for REST"]
    )
    assert code == 0, f"the terminal refused the comment: {err}"

    # Read the comments through the terminal.
    code, terminal_comments, err = call(["card", "comments", "KBN-1"])
    assert code == 0, f"the terminal refused the read: {err}"

    # Read the comments through REST.
    with _rest_served() as client:
        rest_response = client.get(
            "/cards/KBN-1/comments", headers=_rest_bearer(human_token)
        )
        assert rest_response.status_code == 200, (
            f"REST refused the read: {rest_response.status_code} {rest_response.text}"
        )
        rest_comments = rest_response.json()

    # Compare the bodies verbatim: the terminal and REST should agree.
    assert terminal_comments == rest_comments, (
        f"the two doors do not answer one ask alike:\n"
        f"terminal={terminal_comments}\n"
        f"rest={rest_comments}"
    )

    # Prove the refusal at the REST door: a token scoped to another project
    # should answer SCOPE_DENIED, never a leak.
    with _rest_served() as client:
        scoped_response = client.get(
            "/cards/KBN-1/comments", headers=_rest_bearer(kild_token)
        )
        assert scoped_response.status_code == 403, (
            f"REST did not refuse the scoped token: {scoped_response.status_code}"
        )
        scoped_body = scoped_response.json()
        assert "error" in scoped_body, f"the refusal is not a body: {scoped_body}"
        assert scoped_body["error"]["code"] == "SCOPE_DENIED", (
            f"the refusal is not SCOPE_DENIED: {scoped_body}"
        )