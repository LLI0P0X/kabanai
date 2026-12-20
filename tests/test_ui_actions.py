"""KBN-85's proof shape: the five human actions, each at the door it belongs to.

The card's four acceptance items, and what proves each here (the filing's
pictures 1-9 are the measurements this file starts from; no JS test framework
is invented — the card says so, and the recorded build/typecheck carry the
forms):

* **drag-moves-with-the-board-rules** — the drag's `move` door in the shape the
  reason form produces (`{to, reason}`): the legal move lands, and the illegal
  one answers `ILLEGAL_MOVE` with its `legal` set unchanged — the same body the
  MCP door answers, so one validation stands below both doors (docs/06, Two
  doors one service layer). The over-cap reason is the service's `BUDGET`
  refusal with the measured count and the cap, never a client-side truncation
  (filing picture 1): a leg proves the form sends the whole text and the
  service refuses it.
* **claim-flag-split-mark-merged** — the claim (no body), the flag toggle (one
  direction per ask), the split editor (`create_subtask`, the narrow split
  reading — filing picture 2) and the mark-merged form (`{branch, state,
  head_sha}`) each call their door; the success bodies are the tools' own
  compact answers, and the service's refusal codes render unchanged (the
  level gate, the human-only clear, the level/branch guards).
* **frozen-row-refusal-surfaces** — the mark-merged form naming a `done`
  card's branch carries the frozen-row refusal (KBN-79): `ILLEGAL_MOVE` with
  the new-card correction named, the ledger row read back byte-identical.
* **the-board-updates-through-the-feed** — the real-server leg (KBN-82 shape,
  its own port): the action's own POST over real HTTP **is** the publish — it
  lands on the spawned server, its in-process bus publishes, and the open
  stream is the page's own subscription, which delivers the frame with its
  cursor. The invalidation half is pinned at the source: the feed invalidates
  the key the board queries under, so the frame re-reads the board and no
  second fetch path exists.

The source pins are the KBN-81/82/84 pattern: the action layer's five routes
pinned against the backend's own route table, the four ask builders' keys
pinned against the backend's ask models (`model_fields`, set equality — an
invented or dropped key fails the pin, never the door's `extra="forbid"`), the
feed chain's two halves, the pages holding no door of their own, and the
reason never truncated client-side.
"""

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from kabanai.core.db import readonly
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.mcp import Door
from kabanai.modules.cards.router import FlagAsk, MoveAsk, SubtaskAsk
from kabanai.modules.gitops.router import BranchAsk
from kabanai.modules.projects.service import resolve
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = REPO_ROOT / "frontend"

#: The feed test's own port — `tests/test_sse_outbox.py` holds 8199 and
#: `tests/test_ui_live_board.py` holds 8200, and the three never share a stream.
PORT = 8201
BASE = f"http://127.0.0.1:{PORT}"

#: The two shas the ledger legs carry: the reported one, and the disproving one
#: the frozen-row refusal must never let land (tests/test_request_merge.py).
FIRST_SHA = "deadbeef" * 5
SECOND_SHA = "cafebabe" * 5


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, as `tests/test_ui_write_doors.py`
    builds it: one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


# ---------------------------------------------------------------------------
# The board's verbs from a test, and the MCP wire (the KBN-83 helpers)
# ---------------------------------------------------------------------------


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


def _agent_token(call, name: str, level: int) -> str:
    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _flag_set(call, key: str, actor: str, name: str, value: str) -> None:
    code, _body, err = call(["card", "flag", key, "--actor", actor, "--set", f"{name}={value}"])
    assert code == 0, f"the board refused the flag {name}: {err}"


def _link(call, key: str, branch: str, actor: str) -> None:
    code, _body, err = call(["branch", "link", key, branch, "--base", "main", "--actor", actor])
    assert code == 0, f"the board refused the branch link: {err}"


def _mcp(token: str, tool: str, arguments: dict) -> dict:
    """One call over the MCP wire, through a door of its own: the body it answered
    (the `tests/test_request_merge.py` pattern). The refusal arrives as the
    structured `{error: ...}` body the handler rendered — the same dict the REST
    door renders at its 403, which is what the one-body leg compares."""

    from kabanai.core.config import resolve_system_settings

    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers=bearer(token),
    )

    async def run() -> dict:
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


def _card_signature(client: TestClient, token: str, key: str) -> tuple[int, str]:
    """Everything a write could land as: the project's feed count and one card's
    exact `updated_at`. A refused ask must leave both alone (KBN-83's shape)."""

    events = client.get("/projects/kaban/events", headers=bearer(token)).json()
    card = client.get(f"/cards/{key}", headers=bearer(token)).json()
    return len(events), card["updated_at"]


async def _reason_cap() -> int:
    """The `limits.reason_chars` cap the resolved project settings carry — read,
    never a literal (docs/09's no-magic-numbers rule)."""

    async with readonly() as conn:
        settings = await resolve(conn, "kaban")
    return settings.limits.reason_chars


# ---------------------------------------------------------------------------
# drag-moves-with-the-board-rules: the move door in the form's shape
# ---------------------------------------------------------------------------


def test_the_drag_moves_the_card_through_the_human_door(played, call) -> None:
    """The drag between columns (docs/08 Board) at the human door, in the shape
    the reason form produces: `{to, reason}` exactly (`MoveAsk`). The legal move
    lands and the answer is the tool's own compact body."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    key = _card(call, "the card the drag moves")
    _move(call, key, "refinement")
    with served() as client:
        answer = client.post(
            f"/cards/{key}/move",
            json={"to": "ready", "reason": "shaped and ready"},
            headers=bearer(token),
        )
        assert answer.status_code == 200
        assert answer.json() == {"key": key, "stage": "ready"}
        card = client.get(f"/cards/{key}", headers=bearer(token)).json()
        assert card["stage"] == "ready"


def test_the_illegal_drag_refusal_renders_its_legal_set_unchanged(played, call) -> None:
    """The acceptance names it: the illegal move answers `ILLEGAL_MOVE` with its
    `legal` set unchanged. "Unchanged" is the service's own set — proven by
    sending the same ask through the MCP door and comparing the two bodies: one
    validation, not two, stands below both doors (docs/06, Two doors one service
    layer, KBN-83's equality made the drag's)."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    key = _card(call, "the card the illegal drag misses")
    _move(call, key, "refinement")
    ask = {"to": "done", "reason": "a shortcut the state machine does not have"}
    with served() as client:
        rest = client.post(f"/cards/{key}/move", json=ask, headers=bearer(token))
        assert rest.status_code == REFUSAL_STATUS
        over_mcp = _mcp(token, "move_stage", {"card_key": key, **ask})
    assert rest.json() == over_mcp, "the two doors validated differently"
    assert over_mcp["error"]["code"] == "ILLEGAL_MOVE"
    assert over_mcp["error"]["legal"] == ["ready"], over_mcp["error"]


def test_an_over_cap_drag_reason_answers_budget_and_is_never_truncated(played, call) -> None:
    """Filing picture 1's narrow reading: an over-cap reason is the service's
    `BUDGET` refusal with the measured count and the cap — never a client-side
    truncation. The form sends the whole text (the source pins below prove no
    maxlength and no slice); the service refuses it and lands nothing."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    key = _card(call, "the card the over-cap reason misses")
    _move(call, key, "refinement")
    cap = asyncio.run(_reason_cap())
    reason = "x" * (cap + 1)
    with served() as client:
        before = _card_signature(client, token, key)
        answer = client.post(
            f"/cards/{key}/move", json={"to": "ready", "reason": reason}, headers=bearer(token)
        )
        assert answer.status_code == REFUSAL_STATUS
        body = answer.json()
        assert body["error"]["code"] == "BUDGET", body
        details = body["error"]["details"]
        assert details["cap"] == cap and details["measured"] == cap + 1, details
        # The refusal lands nothing: the card keeps its stage, its feed count and
        # its `updated_at` — the form never cut the reason, the service refused it.
        assert _card_signature(client, token, key) == before
        assert client.get(f"/cards/{key}", headers=bearer(token)).json()["stage"] == "refinement"


# ---------------------------------------------------------------------------
# claim-flag-split-mark-merged: the four detail actions, each at its door
# ---------------------------------------------------------------------------


def test_the_claim_door_gives_the_human_lease_in_the_forms_shape(played, call) -> None:
    """The human claim (docs/08 Card detail): no body — the form's ask is the
    path and the bearer. The human (level None) takes the lease and passes the
    `needs_human` guard (agent-only); an agent meets the door as typed and is
    refused, and a second claimant loses the race with `ALREADY_CLAIMED`."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    key = _card(call, "the card the human claims")
    _to_ready(call, key)
    _flag_set(call, key, "llipox", "needs_human", "true")
    agent_token = _agent_token(call, "watcher", 1)
    with served() as client:
        before = _card_signature(client, token, key)
        # The agent is refused the escalated card: the service's own refusal,
        # the flag it read named in `details`, and nothing of the claim lands.
        refused = client.post(f"/cards/{key}/claim", headers=bearer(agent_token))
        assert refused.status_code == REFUSAL_STATUS
        assert refused.json()["error"]["code"] == "ILLEGAL_MOVE"
        assert refused.json()["error"]["details"]["flag"] == "needs_human"
        assert _card_signature(client, token, key) == before

        # The human claim passes the guard as typed: the body is the tool's own
        # `{key, attempt, stage, lease_expires_at}`.
        answer = client.post(f"/cards/{key}/claim", headers=bearer(token))
        assert answer.status_code == 200
        body = answer.json()
        assert body["key"] == key and body["stage"] == "in_progress"
        assert body["attempt"], "the attempt id the feed names"
        assert body["lease_expires_at"], "the lease stamp the indicator counts down"

        # The lease guard runs ahead of every other consult: a second claimant —
        # even the agent the guard above stopped — is answered `ALREADY_CLAIMED`.
        again = client.post(f"/cards/{key}/claim", headers=bearer(agent_token))
        assert again.status_code == REFUSAL_STATUS
        assert again.json()["error"]["code"] == "ALREADY_CLAIMED"


def test_the_flag_toggle_lands_both_directions_and_the_human_only_clear(played, call) -> None:
    """The flag/unflag toggle (docs/08 Card detail): one direction per ask —
    `set` when raising `needs_human`, `clear` when lowering it (the form's
    `FlagAsk` body, the field not carried `null`). Clearing is human-only — the
    service's rule, its `ILLEGAL_MOVE` rendered unchanged when the bearer is an
    agent; the human's clear lands."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    key = _card(call, "the card the toggle flags")
    agent_token = _agent_token(call, "watcher", 1)
    with served() as client:
        # Raise: the form's set direction.
        raised = client.post(
            f"/cards/{key}/flag",
            json={"set": {"needs_human": True}, "clear": None},
            headers=bearer(token),
        )
        assert raised.status_code == 200
        assert raised.json() == {"key": key, "flags": {"needs_human": True}}

        # An agent may not clear what a human raised: the service's refusal,
        # its `legal` set naming the flags an agent may clear, the column left
        # exactly as the set left it.
        agent_clear = client.post(
            f"/cards/{key}/flag",
            json={"set": None, "clear": ["needs_human"]},
            headers=bearer(agent_token),
        )
        assert agent_clear.status_code == REFUSAL_STATUS
        body = agent_clear.json()
        assert body["error"]["code"] == "ILLEGAL_MOVE"
        assert "needs_human" not in body["error"]["legal"]

        # The human clears it — the escalation is a human's decision (docs/02).
        cleared = client.post(
            f"/cards/{key}/flag",
            json={"set": None, "clear": ["needs_human"]},
            headers=bearer(token),
        )
        assert cleared.status_code == 200
        assert cleared.json() == {"key": key, "flags": {}}


def test_the_split_editor_mints_a_child_through_create_subtask(played, call) -> None:
    """The split editor (docs/08 Card detail) calls `create_subtask` through
    `/subtasks` — the narrow split reading (filing picture 2): the only
    split-shaped verb with a human door; `split_card`'s keep semantics stay at
    its own doors. The editor's ask is `SubtaskAsk`'s five fields, acceptance
    `null` when the editor carries no lines. The level gate is the service's —
    an agent below `stage.refinement` is refused `LEVEL_REQUIRED`, a refused
    mint consumes no card number."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    parent = _card(call, "the parent the editor splits")
    _move(call, parent, "refinement")
    agent_token = _agent_token(call, "junior", 1)
    ask = {
        "title_en": "the child the editor minted",
        "description_en": "a description the caps measure",
        "priority": 2,
        "domain": "code",
        "acceptance": None,
    }
    with served() as client:
        before = _card_signature(client, token, parent)
        refused = client.post(f"/cards/{parent}/subtasks", json=ask, headers=bearer(agent_token))
        assert refused.status_code == REFUSAL_STATUS
        assert refused.json()["error"]["code"] == "LEVEL_REQUIRED"
        assert _card_signature(client, token, parent) == before

        answer = client.post(f"/cards/{parent}/subtasks", json=ask, headers=bearer(token))
        assert answer.status_code == 200
        body = answer.json()
        # A `refinement` parent shapes a `ready` child (KBN-74's recorded rule).
        assert body["stage"] == "ready", body
        child = client.get(f"/cards/{body['key']}", headers=bearer(token)).json()
        assert child["title_en"] == ask["title_en"]
        assert child["priority"] == 2 and child["domain"] == "code"


def test_the_mark_merged_form_reports_and_the_branch_guards_refuse(played, call) -> None:
    """The mark-merged form (docs/08 Card detail, 07-merging) at the human door:
    the ledger takes the reported state, in the form's `{branch, state, head_sha}`
    shape, and the branch guards refuse as typed — an unlinked branch is the
    `CONFLICT` naming `link_branch` — with no row landing beside the refusal."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    key = _card(call, "the card the form reports on")
    branch = f"kaban/{key}-mark-merged"
    _link(call, key, branch, "llipox")
    with served() as client:
        merged = client.post(
            f"/cards/{key}/branches",
            json={"branch": branch, "state": "merged", "head_sha": FIRST_SHA},
            headers=bearer(token),
        )
        assert merged.status_code == 200
        assert merged.json() == {"branch": branch, "status": "merged", "head_sha": FIRST_SHA}
        rows = client.get(f"/cards/{key}/branches", headers=bearer(token)).json()
        assert [row["status"] for row in rows] == ["merged"]

        # An unlinked branch is the CONFLICT naming the verb that records one.
        unlinked = client.post(
            f"/cards/{key}/branches",
            json={"branch": f"kaban/{key}-never-linked", "state": "merged", "head_sha": None},
            headers=bearer(token),
        )
        assert unlinked.status_code == REFUSAL_STATUS
        assert unlinked.json()["error"]["code"] == "CONFLICT"
        # Nothing of the refusal landed: the ledger reads back as the merged
        # report left it.
        assert [
            (row["branch"], row["status"], row["head_sha"])
            for row in client.get(f"/cards/{key}/branches", headers=bearer(token)).json()
        ] == [(branch, "merged", FIRST_SHA)]


# ---------------------------------------------------------------------------
# frozen-row-refusal-surfaces: KBN-79's guard met at the UI door
# ---------------------------------------------------------------------------


def test_the_frozen_row_refusal_rides_the_mark_merged_form(played, call) -> None:
    """The acceptance names it: the mark-merged form naming a `done` card's
    branch carries the frozen-row refusal (KBN-79, docs/02-rules — `done` is
    final, a branch report is not rewritten once the card it justified is
    closed). The card is walked to `done` the production way; the form naming
    the done card's branch is refused `ILLEGAL_MOVE` carrying the new-card
    correction, and the ledger row reads back byte-identical."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    key = _card(call, "the card walked to done")
    _to_ready(call, key)
    code, _body, err = call(["agent", "add", "producer", "--project", "kaban", "--level", "1"])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["attempt", "claim", key, "--actor", "producer"])
    assert code == 0, f"the board refused the claim: {err}"
    attempt = str(body["attempt"])
    branch = f"kaban/{key}-frozen"
    _link(call, key, branch, "producer")
    code, _body, err = call(
        ["branch", "report", key, branch, "merged", FIRST_SHA, "--actor", "producer"]
    )
    assert code == 0, f"the board refused the merged report: {err}"
    code, _body, err = call(["attempt", "complete", attempt, "--outcome", "success"])
    assert code == 0, f"the board refused the close: {err}"
    _move(call, key, "review_queue", actor="producer")
    _move(call, key, "in_review")
    # The pass: `record_review`'s door stays MCP (the card's scope records it),
    # and its all-pass move carries the card to `done` through the ledger gate.
    answer = _mcp(
        token,
        "record_review",
        {
            "card_key": key,
            "attempt_id": attempt,
            "items": [{"id": "a1", "pass": True}],
            "verdict": "pass",
        },
    )
    assert answer == {"key": key, "verdict": "pass", "stage": "done"}, answer

    with served() as client:
        frozen = client.get(f"/cards/{key}/branches", headers=bearer(token)).json()
        assert [(row["branch"], row["status"], row["head_sha"]) for row in frozen] == [
            (branch, "merged", FIRST_SHA)
        ]
        # The disproving second report through the form's shape: refused, and
        # the row is not rewritten.
        refused = client.post(
            f"/cards/{key}/branches",
            json={"branch": branch, "state": "merged", "head_sha": SECOND_SHA},
            headers=bearer(token),
        )
        assert refused.status_code == REFUSAL_STATUS
        body = refused.json()
        assert body["error"]["code"] == "ILLEGAL_MOVE"
        assert "new card" in body["error"]["message"], body["error"]["message"]
        assert body["error"]["details"] == {"card": key, "branch": branch, "stage": "done"}
        assert client.get(f"/cards/{key}/branches", headers=bearer(token)).json() == frozen, (
            "the ledger row was rewritten after the fact"
        )


# ---------------------------------------------------------------------------
# the-board-updates-through-the-feed: the real-server leg (KBN-82 shape)
# ---------------------------------------------------------------------------


def _spawn(board: str, token: str) -> subprocess.Popen:
    """A real uvicorn over the test's board, waited for the way the SSE tests
    wait: poll a read the bearer answers until the server is up
    (tests/test_ui_live_board.py)."""

    env = {**os.environ, "KABANAI_DB": board, "PYTHONPATH": f"{REPO_ROOT}/backend"}
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "kabanai.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
            "--log-level",
            "warning",
        ],
        env=env,
        cwd=REPO_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    for _ in range(60):
        try:
            opened = httpx.get(f"{BASE}/projects", headers=bearer(token), timeout=1)
            if opened.status_code == 200:
                return server
        except (httpx.ConnectError, httpx.ConnectTimeout):
            time.sleep(0.1)
    server.send_signal(signal.SIGTERM)
    server.wait(timeout=10)
    pytest.fail("the server never started")


def _stop(server: subprocess.Popen) -> None:
    server.send_signal(signal.SIGTERM)
    server.wait(timeout=10)
    assert server.stderr is not None, "the server was spawned with a pipe to read"
    log = server.stderr.read()
    assert "Traceback" not in log, f"the server crashed while streaming: {log}"


def _sse_client() -> httpx.AsyncClient:
    """The stream's client; the short read timeout is how "the stream went quiet"
    is said (tests/test_ui_live_board.py)."""

    return httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=3.0))


async def _feed_rows(token: str) -> list[dict]:
    async with httpx.AsyncClient() as probe:
        answer = await probe.get(f"{BASE}/projects/kaban/events", headers=bearer(token), timeout=10)
    assert answer.status_code == 200, answer.text[:200]
    return answer.json()


@pytest.fixture
def feed_leg_card(played, call) -> str:
    """The feed leg's card, walked to `refinement` in a **sync** fixture: the
    CLI's in-process `main` owns an `asyncio.run` of its own, which an async
    test body cannot call (the running loop would refuse it), so the walk lives
    in the fixture and the async body only reads the key — the KBN-82 shape,
    whose async legs publish over HTTP rather than through the CLI."""

    key = _card(call, "the card the feed leg moves")
    _move(call, key, "refinement")
    return key


async def test_the_actions_own_post_is_the_publish_the_feed_delivers(played, feed_leg_card) -> None:
    """The acceptance: an action's landing updates the board through the SSE
    feed rather than a second fetch path. The bus is in-process (docs/09), so
    the action's own POST over real HTTP **is** the publish — it lands on the
    spawned server, the server's bus publishes, and the open stream below is the
    page's own subscription, which delivers the frame with its cursor. The
    invalidation half (the frame re-reads the board, no second fetch) is pinned
    at the source by `test_the_feed_invalidates_the_key_the_board_queries_under`."""

    board: str = played["board"]  # type: ignore[literal-required]
    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    key = feed_leg_card
    server = _spawn(board, token)
    try:
        rows = await _feed_rows(token)
        last = max(int(row["id"]) for row in rows)

        async with _sse_client() as client, client.stream(
            "GET", f"{BASE}/projects/kaban/events/stream", headers=bearer(token)
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            backlog: list[dict] = []
            live: dict | None = None
            published = False
            try:
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    row = json.loads(line.removeprefix("data:").strip())
                    if not published:
                        backlog.append(row)
                        if row["id"] == last:
                            # The backlog is complete: the action's own POST over
                            # real HTTP is the publish — it lands on this server,
                            # its bus publishes, the stream below is the page's
                            # own subscription.
                            published = True
                            async with httpx.AsyncClient(timeout=10.0) as http:
                                moved = await http.post(
                                    f"{BASE}/cards/{key}/move",
                                    json={"to": "ready", "reason": "the feed leg"},
                                    headers=bearer(token),
                                )
                            assert moved.status_code == 200, moved.text[:200]
                    else:
                        live = row
                        break
            except httpx.ReadTimeout:
                pytest.fail(
                    "the stream went quiet: the action's frame never reached "
                    "the page's own subscription"
                )
        assert live is not None, f"the stream closed before the action's frame: {backlog[-3:]}"
        assert live["id"] > last, (
            f"the frame did not carry a cursor after the backlog's: "
            f"{live['id']} against {last}"
        )
        assert live["type"] == "card.moved", live
    finally:
        _stop(server)


# ---------------------------------------------------------------------------
# Source pins (the KBN-81/82/84 pattern)
# ---------------------------------------------------------------------------


def _literal_keys(literal: str) -> list[str]:
    """The top-level keys of one object literal, brace/bracket-aware so a
    nested `{ needs_human: true }` or `["needs_human"]` never reads as a key."""

    parts: list[str] = []
    depth = 0
    part = ""
    for ch in literal:
        if ch in "{[(":
            depth += 1
        elif ch in "}])":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(part)
            part = ""
        else:
            part += ch
    if part.strip():
        parts.append(part)
    keys = []
    for piece in parts:
        piece = piece.strip()
        if not piece:
            continue
        match = re.match(r'"?([A-Za-z_]\w*)"?\s*(:|$)', piece)
        assert match, f"cannot read a key from the builder literal part {piece!r}"
        keys.append(match.group(1))
    return keys


def _ask_keys(source: str, fn: str) -> list[str]:
    """The keys one ask builder returns: the object literal it returns, read at
    the source. Each builder returns one literal, so the pin compares exactly
    what the form sends."""

    pattern = r"export function " + re.escape(fn) + r"\([^)]*\)\s*:\s*\w+\s*\{\s*return\s*"
    match = re.search(pattern, source)
    assert match, f"frontend/src/actions.ts has no {fn} builder returning an object literal"
    start = match.end()
    assert source[start] == "{", f"{fn} does not return an object literal where the pin reads"
    depth = 0
    for index in range(start, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return _literal_keys(source[start + 1 : index])
    raise AssertionError(f"{fn}'s object literal is never closed")


def test_the_action_layer_reads_the_five_doors_and_the_backend_owns_them(board) -> None:
    """The action layer's five routes, pinned against the backend's own route
    table (the KBN-81 pattern): `actions.ts` references the five
    `/cards/{key}/<door>` templates and not some other shape, and the backend
    owns exactly those five POST doors. pytest cannot run the React page, so
    this is the fact it can carry; the build gate carries the rest."""

    source = (FRONTEND / "src" / "actions.ts").read_text(encoding="utf-8")
    for door in ("move", "claim", "flag", "subtasks", "branches"):
        pattern = r"/cards/\$\{[^}]+\}/" + door + r"\b"
        assert re.search(pattern, source), (
            f"frontend/src/actions.ts no longer reads the /cards/{{key}}/{door} door"
        )
    application, _door = create_app()
    schema = application.openapi()
    post_paths = {path for path, ops in schema["paths"].items() if "post" in ops}
    for door in ("move", "claim", "flag", "subtasks", "branches"):
        assert f"/cards/{{key}}/{door}" in post_paths, (
            f"the backend has no POST /cards/{{key}}/{door} door for the action layer to read"
        )


def test_the_ask_builders_carry_exactly_the_models_fields() -> None:
    """The forms produce the doors' ask bodies exactly (filing picture 1): each
    builder's keys are the backend ask model's fields — set equality, so an
    invented key or a dropped one fails the pin, never the door's
    `extra="forbid"`. The models are the closed ones KBN-83 pinned."""

    source = (FRONTEND / "src" / "actions.ts").read_text(encoding="utf-8")
    pairs = (
        ("moveAsk", MoveAsk),
        ("flagAsk", FlagAsk),
        ("subtaskAsk", SubtaskAsk),
        ("branchAsk", BranchAsk),
    )
    for fn, model in pairs:
        keys = _ask_keys(source, fn)
        fields = list(model.model_fields)
        assert sorted(keys) == sorted(fields), (
            f"{fn} carries {sorted(keys)}, the model {model.__name__} declares {sorted(fields)}"
        )


def test_the_feed_invalidates_the_key_the_board_queries_under() -> None:
    """The invalidation half of the-board-updates-through-the-feed, pinned at
    the source: `useBoardFeed` invalidates `["cards", ref]` and `Board` queries
    under `["cards", project]` — the same query, so a frame the feed delivers
    re-reads the board and no second fetch path exists (filing picture 3). The
    two halves are coupled deliberately (the KBN-82 recorded shape); a key
    either side renamed would invalidate nothing, and this pin goes red."""

    feed = (FRONTEND / "src" / "useBoardFeed.ts").read_text(encoding="utf-8")
    board = (FRONTEND / "src" / "Board.tsx").read_text(encoding="utf-8")
    assert re.search(
        r'invalidateQueries\(\{\s*queryKey:\s*\[\s*"cards",\s*ref\s*\]\s*\}\)', feed
    ), 'frontend/src/useBoardFeed.ts no longer invalidates ["cards", ref] on a frame'
    assert re.search(
        r'queryKey:\s*\[\s*"cards",\s*project\s*\]', board
    ), 'frontend/src/Board.tsx no longer queries under ["cards", project]'


def test_the_pages_hold_no_door_of_their_own() -> None:
    """The UI calls the doors; it holds no rule of its own (docs/09 boundary):
    no page module issues a `fetch` of its own — every read and every write
    rides `api.ts`, `actions.ts` or `feed.ts`. The drag's move and the four
    detail actions call the action layer; the page holds no door."""

    for name in ("App.tsx", "Board.tsx", "CardDetail.tsx"):
        source = (FRONTEND / "src" / name).read_text(encoding="utf-8")
        assert "fetch(" not in source, (
            f"frontend/src/{name} grew a fetch of its own — the page calls the "
            "doors through the layer modules, it holds no door of its own"
        )


def test_the_reason_is_never_truncated_client_side() -> None:
    """Filing picture 1's other half: the form never truncates. The reason
    textarea carries no client-side cap (the service's `BUDGET` is the cap),
    and the action layer never cuts the text it sends."""

    board = (FRONTEND / "src" / "Board.tsx").read_text(encoding="utf-8")
    actions = (FRONTEND / "src" / "actions.ts").read_text(encoding="utf-8")
    assert "maxLength" not in board, (
        "the reason form grew a client-side cap — the service's BUDGET refusal "
        "is the cap, never a client-side truncation (filing picture 1)"
    )
    assert not re.search(r"\.slice\(|\.substring\(|\.substr\(", actions), (
        "frontend/src/actions.ts truncates the text it sends — never truncate"
    )