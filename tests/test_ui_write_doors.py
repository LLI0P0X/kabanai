"""KBN-83's proof shape: the five human write doors at REST, and what they must not do.

The card's acceptance items, and what proves each here (the filing's pictures
1-9 are the measurements this file starts from):

* **five-doors-answer** — each of the five verbs docs/08 names as a human
  action gains a REST write door calling the module's own service function in
  one transaction. The happy leg drives the door and reads the effect back
  through the board's own reads — the row, the feed, the ledger — so the ask
  demonstrably reached the service and wrote row, event and bump together. The
  one-invalid-ask leg sends the same refusal through the MCP wire and the REST
  door and compares the two bodies: one validation, not two, is the equality of
  those bodies (docs/06, Two doors one service layer, M3 amendment).
* **refusals-ride-403** — every refusal leg asserts HTTP 403 carrying the
  service's own code unchanged — the `legal` set and `details` the service
  built, never a transport's softening — and that nothing of the refused ask
  lands: the feed count beside the card's exact `updated_at` is the signature a
  refused ask must leave alone, the refused subtask mint must consume no card
  number, and the frozen-row leg (the mark-merged form naming a `done` card's
  branch, KBN-79's guard) reads the ledger row back byte-identical.
* **auth-is-the-same** — the bearer authenticates through the same
  `authenticate` the MCP door uses, scoped by the project the card lives in: a
  token that reaches neither the project, the board, nor the bearer scheme is
  refused the very codes the GET surface is refused with
  (`tests/test_rest_transport.py`). The single-user reading — the UI presents
  the human's own token minted with `kabanai token issue`, docs/08-auth — is
  the bearer every happy leg below carries; the card comment records it.

The shape is `tests/test_rest_transport.py`'s: a TestClient over its own
server instance. REST writes answer immediately, so the real-server shape the
SSE tests needed is not owed here (filing picture 9). The MCP wire legs use
the `tests/test_request_merge.py` pattern: one door of its own per call.

Review round 2 (owner) added the pin CLAUDE.md's closed-model rule owes —
`extra="forbid"` on every ask model, so an unknown key fails loudly instead
of being silently dropped — through every body-carrying door; the mutation
that proves the leg load-bearing (MoveAsk `forbid` → `ignore`) is recorded
on the leg itself.
"""

import asyncio
import json

import httpx2
from fastapi.testclient import TestClient
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.core.dtime import from_text, now_text, plus_days
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.mcp import Door
from kabanai.modules.projects.service import resolve
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The two shas the ledger legs carry: the reported one, and the disproving one
#: the frozen-row refusal must never let land.
FIRST_SHA = "deadbeef" * 5
SECOND_SHA = "cafebabe" * 5


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, as `tests/test_rest_transport.py`
    builds it: one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


# ---------------------------------------------------------------------------
# The board's verbs from a test, and the MCP wire
# ---------------------------------------------------------------------------


def _card(call, title: str) -> str:
    """One more card in `kaban`, created the way a human creates one: the CLI."""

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
    """The two legal moves that put a fresh card where a claim may reach it."""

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
    """One call over the MCP wire, through a door of its own: the body it answered.

    The pattern `tests/test_request_merge.py` records: a refusal arrives as the
    structured `{error: ...}` body the handler rendered — the same dict the
    REST door renders at its 403, which is what the one-body leg compares.
    """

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


async def _project_settings(ref: str):
    async with readonly() as conn:
        return await resolve(conn, ref)


def _card_signature(client: TestClient, token: str, key: str) -> tuple[int, str]:
    """Everything a write could land as: the project's feed count and one card's
    exact `updated_at`. A refused ask must leave both alone."""

    events = client.get("/projects/kaban/events", headers=bearer(token)).json()
    card = client.get(f"/cards/{key}", headers=bearer(token)).json()
    return len(events), card["updated_at"]


# ---------------------------------------------------------------------------
# five-doors-answer: the move door (the drag)
# ---------------------------------------------------------------------------


def test_the_move_door_moves_the_card_and_the_feed_carries_it(played, call) -> None:
    """The drag between columns (docs/08 Board) at the human door: the ask
    reaches `cards.service.move` in one transaction, so the row, the
    `card.moved` event and the `updated_at` bump land together — and the
    answer is the tool's own compact body."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    token = tokens["kaban"]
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
        events = client.get("/projects/kaban/events", headers=bearer(token)).json()
        # The walk-in move is a `card.moved` row too; the door's is the one
        # carrying this move's own payload, and it landed exactly once.
        moved = [
            row
            for row in events
            if row["type"] == "card.moved"
            and row["card_id"] == card["id"]
            and row["payload"]
            == {"from_stage": "refinement", "to_stage": "ready", "reason": "shaped and ready"}
        ]
        assert len(moved) == 1, moved


def test_one_invalid_move_answers_one_body_at_both_doors(played, call) -> None:
    """No second rule at the transport: the same illegal ask through the MCP
    wire and the REST door answers the same `{error: ...}` body — the service's
    own code, `legal` set and all. The equality of the two bodies is the proof
    that one validation, not two, stands below both doors."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    token = tokens["kaban"]
    key = _card(call, "the card both doors refuse alike")
    _move(call, key, "refinement")
    ask = {"to": "done", "reason": "a shortcut the state machine does not have"}
    with served() as client:
        rest = client.post(f"/cards/{key}/move", json=ask, headers=bearer(token))
        assert rest.status_code == REFUSAL_STATUS
        over_mcp = _mcp(token, "move_stage", {"card_key": key, **ask})
    assert rest.json() == over_mcp, "the two doors validated differently"
    assert over_mcp["error"]["code"] == "ILLEGAL_MOVE"
    assert over_mcp["error"]["legal"] == ["ready"], over_mcp["error"]


# ---------------------------------------------------------------------------
# refusals-ride-403: the move door's refusal lands nothing
# ---------------------------------------------------------------------------


def test_a_refused_move_rides_403_and_lands_nothing(played, call) -> None:
    """The refused ask leaves the board byte-identical: no stage change, no
    `card.moved` row, no `updated_at` bump — the one-transaction rule read as
    a refusal (docs/09, docs/06 `move_stage`)."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    token = tokens["kaban"]
    key = _card(call, "the card the illegal move misses")
    _move(call, key, "refinement")
    with served() as client:
        before = _card_signature(client, token, key)
        answer = client.post(
            f"/cards/{key}/move",
            json={"to": "done", "reason": "shortcut"},
            headers=bearer(token),
        )
        assert answer.status_code == REFUSAL_STATUS
        body = answer.json()
        assert set(body) == {"error"}
        assert body["error"]["code"] == "ILLEGAL_MOVE"
        assert body["error"]["legal"] == ["ready"]
        assert _card_signature(client, token, key) == before


# ---------------------------------------------------------------------------
# five-doors-answer: the flag door
# ---------------------------------------------------------------------------


def test_the_flag_door_flags_and_the_human_clears(played, call) -> None:
    """The flag ask at the human door (docs/08 Card detail): the service owns
    every guard — the empty ask, the closed set, the human-only clearing of
    `needs_human` — and the answer is the tool's own `{key, flags}`, so the
    column reads back what the body answered."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    token = tokens["kaban"]
    key = _card(call, "the card the flag ask touches")
    agent_token = _agent_token(call, "watcher", 1)
    with served() as client:
        before = _card_signature(client, token, key)
        # The empty ask is the service's `MALFORMED_ARGUMENT` (KBN-71): the
        # door types the outer kind and holds no check of its own.
        empty = client.post(f"/cards/{key}/flag", json={}, headers=bearer(token))
        assert empty.status_code == REFUSAL_STATUS
        assert empty.json()["error"]["code"] == "MALFORMED_ARGUMENT"
        assert _card_signature(client, token, key) == before

        set_answer = client.post(
            f"/cards/{key}/flag", json={"set": {"needs_human": True}}, headers=bearer(token)
        )
        assert set_answer.status_code == 200
        assert set_answer.json() == {"key": key, "flags": {"needs_human": True}}
        after_set = _card_signature(client, token, key)
        assert after_set != before, "the set landed nothing to compare against"

        # An agent may not clear what a human raised: the service's refusal,
        # its `legal` set naming the flags an agent may clear, and the column
        # left exactly as the set left it.
        agent_clear = client.post(
            f"/cards/{key}/flag", json={"clear": ["needs_human"]}, headers=bearer(agent_token)
        )
        assert agent_clear.status_code == REFUSAL_STATUS
        body = agent_clear.json()
        assert body["error"]["code"] == "ILLEGAL_MOVE"
        assert "needs_human" not in body["error"]["legal"]
        assert _card_signature(client, token, key) == after_set

        # The human clears it — the escalation is a human's decision (docs/02).
        cleared = client.post(
            f"/cards/{key}/flag", json={"clear": ["needs_human"]}, headers=bearer(token)
        )
        assert cleared.status_code == 200
        assert cleared.json() == {"key": key, "flags": {}}
        column = client.get(f"/cards/{key}", headers=bearer(token)).json()["flags"]
        assert json.loads(column) == {}


# ---------------------------------------------------------------------------
# five-doors-answer: the subtask door
# ---------------------------------------------------------------------------


def test_the_subtask_door_mints_and_the_level_gate_refuses(played, call) -> None:
    """The subtask mint at the human door (docs/08 Card detail): the level gate
    is the service's (an agent below `stage.refinement` is refused
    `LEVEL_REQUIRED`), the stage inheritance is the row's recorded rule (a
    `refinement` parent shapes a `ready` child, any other parent a `refinement`
    one, KBN-74), and a refused mint consumes no card number."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    token = tokens["kaban"]
    parent = _card(call, "the parent that shapes a child")
    _move(call, parent, "refinement")
    agent_token = _agent_token(call, "junior", 1)
    settings = asyncio.run(_project_settings("kaban"))
    ask = {
        "title_en": "the child the door minted",
        "description_en": "a description the caps measure",
        "priority": 2,
        "domain": "code",
    }
    with served() as client:
        before = _card_signature(client, token, parent)
        refused = client.post(f"/cards/{parent}/subtasks", json=ask, headers=bearer(agent_token))
        assert refused.status_code == REFUSAL_STATUS
        body = refused.json()
        assert body["error"]["code"] == "LEVEL_REQUIRED"
        assert body["error"]["details"] == {
            "required": settings.stage.refinement,
            "actual": 1,
        }
        assert _card_signature(client, token, parent) == before

        answer = client.post(f"/cards/{parent}/subtasks", json=ask, headers=bearer(token))
        assert answer.status_code == 200
        body = answer.json()
        assert body["stage"] == "ready", body
        # The refused mint consumed no card number: the child is the parent's
        # very next key (docs/06 `create_subtask`, the KBN-48 number fact).
        assert int(body["key"].split("-")[1]) == int(parent.split("-")[1]) + 1
        child = client.get(f"/cards/{body['key']}", headers=bearer(token)).json()
        assert child["title_en"] == ask["title_en"]
        assert child["priority"] == 2 and child["domain"] == "code"

        # A parent the board has not shaped mints a `refinement` child: the
        # KBN-74 reading at the human door too.
        other = _card(call, "the parent the board has not shaped")
        unshaped = client.post(f"/cards/{other}/subtasks", json=ask, headers=bearer(token))
        assert unshaped.status_code == 200
        assert unshaped.json()["stage"] == "refinement"


# ---------------------------------------------------------------------------
# five-doors-answer + the human-claim reading: the claim door
# ---------------------------------------------------------------------------


def test_the_claim_door_gives_the_human_lease_and_the_guards_as_typed(played, call) -> None:
    """The human claim (docs/08 Card detail) passes the guards as typed — the
    filing's picture 4, measured and recorded: a human (level None) takes the
    `lease.human_ttl_days` window, not the agent TTL, and the `needs_human`
    guard fires only for an agent, so the escalated card is the human's to
    claim. The agent meets the same door as typed: the guard refuses it, and a
    second claimant loses the race with `ALREADY_CLAIMED` naming the holder."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    token = tokens["kaban"]
    key = _card(call, "the card the human claims")
    _to_ready(call, key)
    _flag_set(call, key, "llipox", "needs_human", "true")
    agent_token = _agent_token(call, "watcher", 1)
    settings = asyncio.run(_project_settings("kaban"))
    with served() as client:
        before = _card_signature(client, token, key)
        # The agent is refused the escalated card: the service's own refusal,
        # the flag it read named in `details`, and nothing of the claim lands.
        refused = client.post(f"/cards/{key}/claim", headers=bearer(agent_token))
        assert refused.status_code == REFUSAL_STATUS
        body = refused.json()
        assert body["error"]["code"] == "ILLEGAL_MOVE"
        assert body["error"]["details"]["flag"] == "needs_human"
        assert _card_signature(client, token, key) == before

        # The human claim passes the guard as typed, and the lease is the
        # human's window — read from the setting, never a literal.
        answer = client.post(f"/cards/{key}/claim", headers=bearer(token))
        assert answer.status_code == 200
        body = answer.json()
        assert body["key"] == key and body["stage"] == "in_progress"
        assert body["attempt"], "the attempt id the feed names"
        drift = abs(
            from_text(body["lease_expires_at"])
            - from_text(plus_days(now_text(), settings.lease.human_ttl_days))
        ).total_seconds()
        # Harness bound, not a board rule: the claim's TTL stamp and this read
        # are two `now()` calls microseconds apart in one process.
        assert drift < 60, body["lease_expires_at"]

        # The lease guard runs ahead of every other consult: a second
        # claimant — even the agent the guard above stopped — is answered
        # `ALREADY_CLAIMED` naming the holder by name (docs/06 `claim_task`).
        again = client.post(f"/cards/{key}/claim", headers=bearer(agent_token))
        assert again.status_code == REFUSAL_STATUS
        body = again.json()
        assert body["error"]["code"] == "ALREADY_CLAIMED"
        assert body["error"]["details"]["assignee"] == "llipox"


# ---------------------------------------------------------------------------
# five-doors-answer: the report door (the mark-merged form)
# ---------------------------------------------------------------------------


def test_the_mark_merged_form_reports_and_the_guards_refuse(played, call) -> None:
    """The mark-merged form (docs/08 Card detail, 07-merging) at the human
    door: the ledger takes the reported state, and every guard refuses as
    typed — an unlinked branch is the `CONFLICT` naming `link_branch`, a state
    outside the closed set and a branch outside the namespace are
    `ILLEGAL_MOVE` — with no row landing beside the refusal."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    token = tokens["kaban"]
    key = _card(call, "the card the form reports on")
    branch = f"kaban/{key}-mark-merged"
    _link(call, key, branch, "llipox")
    with served() as client:
        pushed = client.post(
            f"/cards/{key}/branches",
            json={"branch": branch, "state": "pushed"},
            headers=bearer(token),
        )
        assert pushed.status_code == 200
        assert pushed.json() == {"branch": branch, "status": "pushed", "head_sha": None}
        merged = client.post(
            f"/cards/{key}/branches",
            json={"branch": branch, "state": "merged", "head_sha": FIRST_SHA},
            headers=bearer(token),
        )
        assert merged.status_code == 200
        assert merged.json() == {"branch": branch, "status": "merged", "head_sha": FIRST_SHA}
        rows = client.get(f"/cards/{key}/branches", headers=bearer(token)).json()
        assert [row["status"] for row in rows] == ["merged"]
        assert rows[0]["head_sha"] == FIRST_SHA

        unlinked = client.post(
            f"/cards/{key}/branches",
            json={"branch": f"kaban/{key}-never-linked", "state": "pushed"},
            headers=bearer(token),
        )
        assert unlinked.status_code == REFUSAL_STATUS
        assert unlinked.json()["error"]["code"] == "CONFLICT"
        bad_state = client.post(
            f"/cards/{key}/branches",
            json={"branch": branch, "state": "rebuilt"},
            headers=bearer(token),
        )
        assert bad_state.status_code == REFUSAL_STATUS
        assert bad_state.json()["error"]["code"] == "ILLEGAL_MOVE"
        outside = client.post(
            f"/cards/{key}/branches",
            json={"branch": "other/repository", "state": "pushed"},
            headers=bearer(token),
        )
        assert outside.status_code == REFUSAL_STATUS
        assert outside.json()["error"]["code"] == "ILLEGAL_MOVE"
        # Nothing of the three refusals landed: the ledger reads back as the
        # merged report left it.
        assert [
            (row["branch"], row["status"], row["head_sha"])
            for row in client.get(f"/cards/{key}/branches", headers=bearer(token)).json()
        ] == [(branch, "merged", FIRST_SHA)]


def test_the_frozen_row_refusal_rides_the_mark_merged_form(played, call) -> None:
    """The acceptance names it: the frozen-row refusal (KBN-79, docs/02-rules —
    `done` is final, a branch report is not rewritten once the card it
    justified is closed) meets the mark-merged form as typed. The card is
    walked to `done` the production way (the filing's picture 5); the form
    naming the done card's branch is refused `ILLEGAL_MOVE` carrying the
    new-card correction, and the ledger row reads back byte-identical."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    token = tokens["kaban"]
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
        # The disproving second report through the human door: refused, and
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
        assert (
            client.get(f"/cards/{key}/branches", headers=bearer(token)).json() == frozen
        ), "the ledger row was rewritten after the fact"


# ---------------------------------------------------------------------------
# auth-is-the-same
# ---------------------------------------------------------------------------


def test_auth_is_the_same_authenticate_scoped_by_the_project(played, call) -> None:
    """The bearer authenticates through the same `authenticate` the MCP door
    uses, scoped by the project the card lives in — the filing's picture 2:
    the write doors mirror the MCP handler's resolution, not a new one. A token
    that reaches neither the project, the board, nor the bearer scheme is
    refused the very codes the GET surface is refused with
    (`tests/test_rest_transport.py`), at every one of the five doors."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    other = tokens["kild"]
    key = _card(call, "the card the wrong bearer must not write")
    doors = (
        ("move", {"to": "refinement", "reason": "x"}),
        ("flag", {"set": {"needs_human": True}}),
        ("subtasks", {"title_en": "t", "description_en": "d", "priority": 2, "domain": "code"}),
        ("claim", None),
        ("branches", {"branch": f"kaban/{key}-x", "state": "pushed"}),
    )
    with served() as client:
        for door, ask in doors:
            headers = bearer(other)
            found = (
                client.post(f"/cards/{key}/{door}", json=ask, headers=headers)
                if ask is not None
                else client.post(f"/cards/{key}/{door}", headers=headers)
            )
            assert found.status_code == REFUSAL_STATUS, door
            # The kild token reaches neither kaban's project nor its cards:
            # the scope denial is `authenticate`'s own, unchanged.
            assert found.json()["error"]["code"] == "SCOPE_DENIED", door

        for door, ask in doors:
            found = (
                client.post(f"/cards/{key}/{door}", json=ask, headers=bearer("not-a-token"))
                if ask is not None
                else client.post(f"/cards/{key}/{door}", headers=bearer("not-a-token"))
            )
            assert found.status_code == REFUSAL_STATUS, door
            assert found.json()["error"]["code"] == "UNKNOWN_TOKEN", door

        # A header that is not bearer-shaped presents nothing, and the same
        # code answers — the GET surface's rule (test_rest_transport) at the
        # write doors too.
        not_bearer = client.post(
            f"/cards/{key}/move",
            json={"to": "refinement", "reason": "x"},
            headers={"Authorization": "Basic abc"},
        )
        assert not_bearer.status_code == REFUSAL_STATUS
        assert not_bearer.json()["error"]["code"] == "UNKNOWN_TOKEN"

        # A key no card answers is `UNKNOWN_CARD` before any ask is read.
        unknown = client.post(
            "/cards/NOPE/move",
            json={"to": "refinement", "reason": "x"},
            headers=bearer(tokens["kaban"]),
        )
        assert unknown.status_code == REFUSAL_STATUS
        assert unknown.json()["error"]["code"] == "UNKNOWN_CARD"


# ---------------------------------------------------------------------------
# Review round 2 (owner): CLAUDE.md's closed-model rule, pinned
# ---------------------------------------------------------------------------


def test_an_unknown_key_answers_422_and_lands_nothing(played, call) -> None:
    """The closed-model rule pinned: every ask model is closed
    (`extra="forbid"`), so a key the verb does not carry fails loudly —
    FastAPI's validation, not the board's 403, because the ask never reached
    the service — instead of being silently dropped, and nothing of the ask
    lands. `/claim` carries no body and is not in the loop.

    Load-bearing, proven by the owner's mutation (REVIEW ROUND 2): MoveAsk's
    `extra="forbid"` → `"ignore"` left the full suite green while the move
    LANDED with the bogus key (status 200, stage ready) — the door swallowing
    the caller's intent, the exact regression CLAUDE.md's rule exists to
    prevent. Under that mutation this leg is the one witness: the `/move`
    iteration answers 200 instead of 422 and the run stops there
    (tmp/KBN-83/r2-1-failure.txt). The shape is the refusal legs' card
    signature: the feed count and the card's `updated_at` untouched, the
    ledger read back as it stood.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    token = tokens["kaban"]
    key = _card(call, "the card the unknown key must not move")
    _move(call, key, "refinement")
    branch = f"kaban/{key}-closed"
    _link(call, key, branch, "llipox")
    asks = (
        ("move", {"to": "ready", "reason": "a reason", "bogus_key": 1}),
        ("flag", {"set": {"needs_human": True}, "bogus_key": 1}),
        (
            "subtasks",
            {
                "title_en": "t",
                "description_en": "d",
                "priority": 2,
                "domain": "code",
                "bogus_key": 1,
            },
        ),
        ("branches", {"branch": branch, "state": "pushed", "bogus_key": 1}),
    )
    with served() as client:
        before = _card_signature(client, token, key)
        ledger_before = client.get(f"/cards/{key}/branches", headers=bearer(token)).json()
        for door, ask in asks:
            found = client.post(f"/cards/{key}/{door}", json=ask, headers=bearer(token))
            # The closed model answers the framework's validation, not the
            # service's refusal: the ask died where it was read.
            assert found.status_code == 422, f"{door}: {found.status_code}"
        # Nothing landed: the card's signature and the ledger are untouched —
        # the unknown key was refused, never dropped on the way to a write.
        assert _card_signature(client, token, key) == before
        assert client.get(f"/cards/{key}/branches", headers=bearer(token)).json() == ledger_before
