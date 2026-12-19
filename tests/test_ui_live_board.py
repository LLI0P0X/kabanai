"""KBN-82's proof shape: the live board's legs, each at the door it belongs to.

The card's four acceptance items, and what proves each here (the card records
the proof shape itself — pytest legs for the read and the feed wiring, the
recorded build and typecheck for the rendering; no JS test framework is
invented):

* **feed-subscribes** — the backend leg runs over the **existing** endpoint
  (`GET /projects/{ref}/events/stream`) on a real uvicorn, in the shape
  `tests/test_sse_outbox.py` records: an in-process ASGI client buffers a whole
  SSE body, so a stream waiting on the bus never returns to `TestClient`. The
  generator's subscribe-before-backlog contract — a row published in the
  interval between the subscribe and the backlog read lands in both halves and
  the cursor drops the duplicate — is pinned by that file's unit leg over
  `_outbox`; what this file adds is the endpoint's own contract over real HTTP:
  the backlog serves, a row published **through the server's own write door**
  while the stream is open arrives with its cursor, and a reconnect re-asking
  from the cursor is never re-served what it already saw. The publish goes
  through the MCP door on purpose: the bus is in-process (docs/09: the adapter
  comes later), so a row written by the test process would land in the store
  but never reach the spawned server's subscribers — the door is the server's
  own hand on the board.
* **lease-indicator-ticks**, **badges-compute**, **overlay-is-a-filter** — the
  data legs read the projection route the page reads (`GET /projects/{ref}/cards`,
  pinned by `tests/test_ui_skeleton.py`), over boards the CLI walked: the
  blocker count and its release at `done`, the live lease and its hand release,
  the staleness comparison in both directions, the translation badge per
  viewer, and the escalated view's data leg. The rendering legs are the
  recorded `npm --prefix frontend run build` (which runs `tsc --noEmit`, the
  typechecker that owns TypeScript) — the page's stream-route reference is
  pinned at the source in the shape KBN-81 pinned its projection route.

The readings this file pins are the ones the card owes, each recorded on the
card: the staleness comparison (the primary branch's `reported_at` against the
last attempt's `started_at`), the lease's data source (the live lease, not the
assignee mirror), the badge's language (the viewing human's `default_lang`),
the overlay's semantics (the `needs_human` flag, the board filtered, the one
projection read), and the EventSource constraint (the fetch-based reader in
`frontend/src/feed.ts`).

Review round 2 (owner) added the two pins the suite's human-token legs could
not carry: **R2-1** — an agent bearer's board read answers without refusal and
its translation falls to the schema default `DEFAULT_LANG`, imported from
`actors.models` and never a hardcoded `"en"`, so a drift of the constant away
from what the service falls to fails the pin (the owner's mutation
`DEFAULT_LANG → ""` proved the reading unpinned); and **R2-2** — the disclosed
consequence of `i18n` joining `COLUMN_SHAPES`: `get_card_raw` on a wrong-kind
column refuses `MALFORMED_COLUMN` instead of echoing, pinned through the door
in the shape `tests/test_attempt_column_refusal.py` records, with the damage
seeded the way that file seeds it.
"""

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.main import create_app
from kabanai.mcp import Door
from kabanai.modules.actors.models import DEFAULT_LANG
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.cards.models import CARDS
from kabanai.modules.cards.repo import find as find_card_row
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import update

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = REPO_ROOT / "frontend"

#: The feed tests' own port — `tests/test_sse_outbox.py` holds 8199, and the
#: two files never share a stream.
PORT = 8200
BASE = f"http://127.0.0.1:{PORT}"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, as `tests/test_ui_skeleton.py`
    builds it: one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


# ---------------------------------------------------------------------------
# The feed leg: a real server, the existing endpoint, real HTTP.


def _spawn(board: str, token: str) -> subprocess.Popen:
    """A real uvicorn over the test's board, waited for the way the SSE test
    waits: poll a read the bearer answers until the server is up."""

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
    """The stream's client. The short read timeout is how "the stream went
    quiet" is said: the backlog flushes in milliseconds on localhost and a
    published row arrives the moment it is published, so silence past this is
    the wait the test was in for, not a slow server."""

    return httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=3.0))


async def _comment_via_door(token: str, key: str, text: str) -> None:
    """Publish one event through the server's own write door — the MCP door over
    real HTTP — while the test holds an open stream. The bus is in-process, so
    a row written by this test process would never reach the spawned server's
    subscribers; the door is the server's own hand on the board."""

    http = httpx2.AsyncClient(headers=bearer(token))
    try:
        async with Client(
            streamable_http_client(f"{BASE}/mcp", http_client=http),
            raise_exceptions=True,
        ) as client:
            result = await client.call_tool("add_comment", {"card_key": key, "text": text})
    finally:
        await http.aclose()
    body = result.structured_content
    assert body is not None and "error" not in body, f"the door refused the comment: {body}"


async def _feed_rows(token: str) -> list[dict]:
    async with httpx.AsyncClient() as probe:
        answer = await probe.get(f"{BASE}/projects/kaban/events", headers=bearer(token), timeout=10)
    assert answer.status_code == 200, answer.text[:200]
    return answer.json()


async def test_the_stream_serves_the_backlog_then_the_live_bus(played) -> None:
    """The endpoint's contract over real HTTP: the backlog serves from the
    start, a row published through the door while the stream is open arrives
    with the next cursor, and the ids never repeat or go backwards. The
    generator's duplicate-drop for the subscribe/backlog interval is the unit
    leg in `tests/test_sse_outbox.py`; this is the same contract at the door."""

    board: str = played["board"]  # type: ignore[literal-required]
    token: str = played["tokens"]["kaban"]  # type: ignore[literal-required]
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
                            # The backlog is complete: publish while the
                            # stream is still open — the live leg.
                            published = True
                            await _comment_via_door(token, "KBN-1", "the live row")
                    else:
                        live = row
                        break
            except httpx.ReadTimeout:
                pytest.fail(
                    "the stream went quiet: the backlog never completed or "
                    "the live row never arrived"
                )
        assert live is not None, f"the stream closed before the live row: {backlog[-3:]}"
        ids = [row["id"] for row in backlog]
        assert ids == sorted(ids), "the backlog is not in cursor order"
        assert len(set(ids)) == len(ids), f"the backlog repeated a cursor: {ids}"
        assert ids[-1] == last, "the backlog stopped before the board's last row"
        # The cursor is `events.id`, and ids are allocated across the whole
        # table (the bus is its only writer) while this stream is one project's
        # — so the live row's id is strictly after the backlog's, not its
        # neighbour: another project's row may sit between them.
        assert live["id"] > last, (
            f"the live row did not carry a cursor after the backlog's: "
            f"{live['id']} against {last}"
        )
        assert live["type"] == "comment.added", live
    finally:
        _stop(server)


async def test_a_reconnect_with_the_cursor_drops_what_it_has_seen(played) -> None:
    """The reconnect half of the cursor contract, over the same endpoint: a
    stream re-opened with `after=<the last id it saw>` is never re-served what
    it already saw — the endpoint's `after` filter is the drop — and the row
    published while it waits arrives exactly as the live leg. (The generator's
    own duplicate-drop for the subscribe/backlog interval is the unit leg in
    `tests/test_sse_outbox.py`; the two halves are the whole promise.)"""

    board: str = played["board"]  # type: ignore[literal-required]
    token: str = played["tokens"]["kaban"]  # type: ignore[literal-required]
    server = _spawn(board, token)
    try:
        await _comment_via_door(token, "KBN-1", "the first row")
        first = next(
            int(row["id"])
            for row in await _feed_rows(token)
            if row["type"] == "comment.added" and row["payload"].get("text") == "the first row"
        )

        # The first stream sees the row from the backlog; the page closes it.
        async with _sse_client() as client, client.stream(
            "GET", f"{BASE}/projects/kaban/events/stream", headers=bearer(token)
        ) as response:
            seen: list[dict] = []
            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    row = json.loads(line.removeprefix("data:").strip())
                    seen.append(row)
                    if row["id"] == first:
                        break
            assert any(row["id"] == first for row in seen), (
                f"the first stream never served the row: {seen[-3:]}"
            )

        # The reconnect re-asks from the cursor. The row it saw is dropped, and
        # the row published while it waits is the first thing it serves.
        async with _sse_client() as client, client.stream(
            "GET",
            f"{BASE}/projects/kaban/events/stream?after={first}",
            headers=bearer(token),
        ) as response:
            frames: list[dict] = []
            try:
                # Published while the stream waits: whether its commit lands
                # before the backlog read (the backlog serves it) or after (the
                # bus serves it), it is the first — and only — row this stream
                # may serve, and the row it saw is behind the cursor either way.
                await _comment_via_door(token, "KBN-1", "the second row")
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        frames.append(json.loads(line.removeprefix("data:").strip()))
                        break
            except httpx.ReadTimeout:
                pytest.fail(
                    "the reconnecting stream never served the row published while it waited"
                )
        assert frames[0]["id"] > first, (
            f"the reconnect re-served what the cursor had seen: {frames[0]} against {first}"
        )
        assert frames[0]["type"] == "comment.added", frames[0]
    finally:
        _stop(server)


# ---------------------------------------------------------------------------
# The read-side legs: the projection route over CLI-walked boards.


def _rows(client: TestClient, token: str) -> dict[str, dict]:
    found = client.get("/projects/kaban/cards", headers=bearer(token))
    assert found.status_code == 200, found.text[:200]
    return {row["key"]: row for row in found.json()}


def _add(call, title: str) -> str:
    code, body, err = call(
        ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    )
    assert code == 0, f"the CLI refused the fixture card: {err}"
    return str(body["key"])


def _move(call, key: str, to: str, actor: str = "llipox") -> None:
    code, _body, err = call(
        ["card", "move", key, "--to", to, "--actor", actor, "--reason", "the live-board walk"]
    )
    assert code == 0, f"the move of {key} to {to} was refused: {err}"


def _claim(call, key: str, actor: str = "llipox") -> str:
    code, body, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the claim of {key} was refused: {err}"
    return str(body["attempt"])


def _actor_id(name: str) -> str:
    async def find() -> str:
        async with readonly() as conn:
            who = await actor_of(conn, name)
        return who.id

    return asyncio.run(find())


def _canonical_hash(key: str) -> str:
    """The card's `canonical_hash` off its row — the hash the badge compares
    the entry's `src_hash` against (docs/03:103)."""

    async def find() -> str:
        async with readonly() as conn:
            card = await find_card_row(conn, key)
        assert card is not None and card.canonical_hash is not None, (
            f"{key} carries no canonical_hash to compare against"
        )
        return card.canonical_hash

    return asyncio.run(find())


def test_the_blocker_count_counts_open_edges_and_releases_them_at_done(played, call) -> None:
    """badges-compute, the blocker half: the count docs/08 names rides the
    projection, and its semantics are the board's own — an edge counts while
    its target is not `done` (docs/06:39, docs/04:54; filing picture 6), read
    through `blocking_open`, the same answer `pickable` and the claim guard
    sit on. The release at `done` is walked the cheap way: a `spike` card with
    no branch rows is exempt from the merged-branch half of the `done` gate
    (docs/02), so the walk is the label, the moves, one honest claim and close,
    and the review by a second actor — the state machine's one road."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    held = _add(call, "a card held by a link")
    code, _body, err = call(
        ["card", "flag", held, "--actor", "llipox", "--set", "blocked_by=KBN-1"]
    )
    assert code == 0, f"the blocked_by link was refused: {err}"

    with served() as client:
        rows = _rows(client, token)
    assert rows[held]["blocker_count"] == 1, rows[held]
    assert rows["KBN-1"]["blocker_count"] == 0, rows["KBN-1"]

    code, _body, err = call(["card", "update", "KBN-1", "--actor", "llipox", "--label", "spike"])
    assert code == 0, f"the spike label was refused: {err}"
    _move(call, "KBN-1", "refinement")
    _move(call, "KBN-1", "ready")
    attempt = _claim(call, "KBN-1")
    code, closed, err = call(["attempt", "complete", attempt, "--outcome", "success"])
    assert code == 0, f"the honest close was refused: {err}"
    assert closed["status"] == "completed" and closed["outcome"] == "success"
    _move(call, "KBN-1", "review_queue")
    _move(call, "KBN-1", "in_review", actor="nadia")
    _move(call, "KBN-1", "done", actor="nadia")

    with served() as client:
        rows = _rows(client, token)
    assert rows[held]["blocker_count"] == 0, (
        f"the done blocker still holds the count: {rows[held]}"
    )


def test_the_lease_indicator_reads_the_live_lease(played, call) -> None:
    """lease-indicator-ticks, the data half: who works and the TTL come from
    the card's **live lease** — `status='leased' AND lease_expires_at > now`
    (docs/03-notes) — not the `assignee_actor_id` mirror (docs/03:104: "UI
    convenience only", and it carries no TTL), through the attempts repo's own
    liveness read. The hand release ends the indicator the same way."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _move(call, "KBN-1", "refinement")
    _move(call, "KBN-1", "ready")
    attempt = _claim(call, "KBN-1")
    holder = _actor_id("llipox")

    with served() as client:
        lease = _rows(client, token)["KBN-1"]["lease"]
    assert lease is not None, "the claimed card carries no lease indicator"
    assert lease["actor_id"] == holder, lease
    assert lease["actor_name"] == "llipox", lease
    expires = datetime.fromisoformat(lease["lease_expires_at"])
    assert expires.tzinfo is not None and expires > datetime.now(UTC), (
        f"the lease TTL is not a live stamp: {lease['lease_expires_at']}"
    )

    code, _body, err = call(
        ["attempt", "release", attempt, "--actor", "llipox", "--reason", "the proof is over"]
    )
    assert code == 0, f"the hand release was refused: {err}"
    with served() as client:
        assert _rows(client, token)["KBN-1"]["lease"] is None


def test_branch_staleness_compares_the_report_against_the_last_attempt(played, call) -> None:
    """badges-compute, the staleness half, in both directions and both empty
    cases — the recorded readings (filing picture 4): the state compared is
    the ledger row of the card's **primary** branch, and the attempt timing
    compared is the last attempt's `started_at` (the timing every row carries;
    a report older than the attempt's start cannot reflect its work). A card
    with no branch, a branch never reported, or no attempt at all carries no
    badge."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    reported_first = _add(call, "the card reported before its attempt")
    _move(call, reported_first, "refinement")
    _move(call, reported_first, "ready")
    code, _body, err = call(
        ["branch", "link", reported_first, f"kaban/{reported_first}", "--actor", "llipox"]
    )
    assert code == 0, err
    code, _body, err = call(
        [
            "branch", "report", reported_first, f"kaban/{reported_first}",
            "pushed", "dead1234", "--actor", "llipox",
        ]
    )
    assert code == 0, err
    _claim(call, reported_first)  # started after the report: the report is older

    fresh = _add(call, "the card reported after its attempt")
    _move(call, fresh, "refinement")
    _move(call, fresh, "ready")
    _claim(call, fresh)  # started before the report: the report is newer
    code, _body, err = call(["branch", "link", fresh, f"kaban/{fresh}", "--actor", "llipox"])
    assert code == 0, err
    code, _body, err = call(
        [
            "branch", "report", fresh, f"kaban/{fresh}",
            "pushed", "beef5678", "--actor", "llipox",
        ]
    )
    assert code == 0, err

    never_reported = _add(call, "the card whose branch was linked, never reported")
    code, _body, err = call(
        ["branch", "link", never_reported, f"kaban/{never_reported}", "--actor", "llipox"]
    )
    assert code == 0, err
    branchless = _add(call, "the card with no branch at all")

    with served() as client:
        rows = _rows(client, token)
    assert rows[reported_first]["branch_stale"] is True, rows[reported_first]
    assert rows[fresh]["branch_stale"] is False, rows[fresh]
    assert rows[never_reported]["branch_stale"] is False, rows[never_reported]
    assert rows[branchless]["branch_stale"] is False, rows[branchless]


def test_the_translation_badge_reads_the_viewers_language(played, call) -> None:
    """badges-compute, the translation half — display-only, `translation.mode=off`
    staying fine (docs/10 M3): up-to-date when `i18n[lang].src_hash ==
    canonical_hash` (docs/03:97,103), then the entry's title is what renders;
    an entry that exists but cannot be verified reads stale; an entry that does
    not exist at all is **not** stale (the narrow reading of docs/08:12-13,
    recorded on the card). The recorded reading on whose language (filing
    picture 5): the **viewing human's** `default_lang` — the same card reads
    differently for a viewer whose language it was never translated into."""

    board: str = played["board"]  # type: ignore[literal-required]
    token: str = played["tokens"]["kaban"]  # type: ignore[index]

    hash_en = _canonical_hash("KBN-1")
    stale = _add(call, "a card whose translation went stale")
    hash_stale = _canonical_hash(stale)
    plain = _add(call, "a card that was never translated")

    # The stored write the translation job (M5) would make: no verb of this
    # build writes `i18n`, so the fixture stores it the way
    # `tests/test_attempt_column_refusal.py` stores damage — past every verb.
    _seed_i18n(
        board,
        "KBN-1",
        json.dumps(
            {
                "en": {
                    "title": "карта одна",
                    "description": "описание",
                    "src_hash": hash_en,
                    "translated_at": "2026-12-19T00:00:00.000000+00:00",
                }
            },
            ensure_ascii=False,
        ),
    )
    _seed_i18n(
        board,
        stale,
        json.dumps(
            {
                "en": {
                    "title": "старый заголовок",
                    "description": "",
                    "src_hash": "0" * 64,  # not the canonical hash: the English moved on
                    "translated_at": "2026-12-18T00:00:00.000000+00:00",
                }
            },
            ensure_ascii=False,
        ),
    )
    assert hash_stale != "0" * 64

    with served() as client:
        rows = _rows(client, token)
    assert rows["KBN-1"]["translation"] == {"stale": False, "title": "карта одна"}, rows["KBN-1"]
    assert rows[stale]["translation"] == {"stale": True, "title": None}, rows[stale]
    assert rows[plain]["translation"] == {"stale": False, "title": None}, rows[plain]

    # Whose language: the viewing human's. A second human whose `default_lang`
    # is Russian reads the same board — the up-to-date English translation is
    # not hers, and a card with no Russian entry is not stale for her either.
    code, _body, err = call(
        ["human", "add", "rustam", "--project", "kaban", "--lang", "ru", "--role", "member"]
    )
    assert code == 0, err
    code, issued, err = call(["token", "issue", "--project", "kaban", "--actor", "rustam"])
    assert code == 0, err
    rustam = str(issued["token"])
    with served() as client:
        hers = _rows(client, rustam)
    assert hers["KBN-1"]["translation"] == {"stale": False, "title": None}, hers["KBN-1"]


def test_an_agent_bearer_reads_the_board_at_the_schema_default_language(played, call) -> None:
    """R2-1 (review round 2, owner): the recorded reading pinned — a bearer
    that carries no humans row (an agent) has no viewing language, and the
    answer is the schema default the humans column itself declares
    (`actors.models.DEFAULT_LANG`), not a refusal and not an invented literal.
    The constant is **imported, never a hardcoded "en"**, and the seeded entry
    sits under it and nowhere else — so a drift of the constant away from what
    the service falls to leaves this leg with no entry to read.

    The mutation the owner proved: the fallback drifting to `""`. The suite's
    human-token legs stay green under it — every one of them reads as a human
    — while the agent's translation falls to a language no entry can ever be
    in (`{"stale": false, "title": null}` where the schema-default reading
    owes the up-to-date entry's title). This leg goes red with it."""

    board: str = played["board"]  # type: ignore[literal-required]
    code, _body, err = call(["agent", "add", "runner", "--project", "kaban", "--level", "1"])
    assert code == 0, f"the agent could not be registered: {err}"
    code, issued, err = call(["token", "issue", "--project", "kaban", "--actor", "runner"])
    assert code == 0, f"the token could not be minted: {err}"
    agent = str(issued["token"])

    # Seeded the way the translation leg seeds: an up-to-date entry under the
    # imported constant — never a hardcoded "en".
    _seed_i18n(
        board,
        "KBN-1",
        json.dumps(
            {
                DEFAULT_LANG: {
                    "title": "карта одна",
                    "description": "описание",
                    "src_hash": _canonical_hash("KBN-1"),
                    "translated_at": "2026-12-19T00:00:00.000000+00:00",
                }
            },
            ensure_ascii=False,
        ),
    )

    with served() as client:
        found = client.get("/projects/kaban/cards", headers=bearer(agent))
    assert found.status_code == 200, (
        f"the agent bearer's board read was refused: {found.status_code} {found.text[:200]}"
    )
    row = {item["key"]: item for item in found.json()}["KBN-1"]
    assert row["translation"] == {"stale": False, "title": "карта одна"}, (
        "the agent bearer fell to a language no entry can ever be in — the "
        f"schema-default ({DEFAULT_LANG!r}) reading owes the seeded entry's "
        f"title: {row['translation']}"
    )


def _seed_i18n(board: str, key: str, text: str) -> None:
    """One stored write into one card's `i18n`, past every verb — the
    `test_attempt_column_refusal._store` precedent: the column's writer is the
    translation job (M5, docs/10), no verb of this build writes it, and the
    display-only badge needs the state that job would leave."""

    async def seed() -> None:
        async with transaction() as conn:
            await conn.execute(
                update(CARDS).where(CARDS.c.key == key).values(i18n=text)
            )

    asyncio.run(seed())


def test_a_damaged_i18n_column_refuses_the_whole_board_read(played, call) -> None:
    """The `i18n` consult makes the board read a **scan** in the docs/06
    06-conventions sense (KBN-50): one row whose column will not parse refuses
    the whole listing, naming every damaged row — never a partial board, and
    never "no translation" standing in for rows the board could not read. The
    wrong kind joins at KBN-82: docs/03 declares `i18n` an object of objects,
    and the shape table is where that is declared once."""

    board: str = played["board"]  # type: ignore[literal-required]
    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _seed_i18n(board, "KBN-1", '["an", "array", "is", "not", "a", "lang", "map"]')

    with served() as client:
        found = client.get("/projects/kaban/cards", headers=bearer(token))
    assert found.status_code == 403, found.text[:200]
    error = found.json()["error"]
    assert error["code"] == "MALFORMED_COLUMN", error
    assert error["details"] == {
        "malformed": [{"card": "KBN-1", "column": "i18n"}],
        "count": 1,
    }, error


async def _wire(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None]:
    """One tool call over the wire, through a door of its own — the shape
    `tests/test_attempt_column_refusal.py` records: both halves of the answer
    come back untouched, because a crash reaches the client as a call with no
    body at all, and a helper that read structured content before the test
    could look would hide the difference between a refusal and a bodyless
    crash."""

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
    content = None if answer.structured_content is None else dict(answer.structured_content)
    return bool(answer.is_error), content


def _ask(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None]:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


def test_get_card_raw_refuses_a_wrong_kind_i18n_instead_of_echoing(played) -> None:
    """R2-2 (review round 2, owner): the disclosed consequence, pinned. KBN-82
    joined `i18n` to `COLUMN_SHAPES`, and the raw read (`get_card_raw` →
    `cards.service.raw`) parses the column through `parse_column` —
    `JSON_COLUMNS` holds `i18n` — so a wrong-kind column now answers
    `MALFORMED_COLUMN` instead of the echo the pre-KBN-82 build gave. The
    consequence is a state unreachable through any service (no writer of
    `i18n` exists until the M5 translation job), and the fixture damages it the
    way `tests/test_attempt_column_refusal.py` damages: a stored write past
    every verb. The mutation the owner proved — dropping `"i18n"` from
    `JSON_COLUMNS` — makes the raw read stop consulting the guard, and this pin
    goes red over the echo."""

    board: str = played["board"]  # type: ignore[literal-required]
    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _seed_i18n(board, "KBN-1", '["an", "array", "is", "not", "a", "lang", "map"]')

    is_error, content = _ask(token, "get_card_raw", {"card_key": "KBN-1"})
    assert content is not None, (
        f"the door answered get_card_raw with no body at all: is_error={is_error}"
    )
    assert "error" in content, (
        f"the raw view echoed a wrong-kind i18n instead of refusing: {content}"
    )
    error = dict(content["error"])
    assert error["code"] == "MALFORMED_COLUMN", error
    assert error["details"] == {"card": "KBN-1", "column": "i18n"}, error


def test_the_overlay_data_leg_serves_the_escalated_view(played, call) -> None:
    """overlay-is-a-filter, the data half: the needs-human overlay is a
    persistent filter chip — a separate view of escalated cards, not an eighth
    column (docs/08:20-21) — and the recorded reading (filing picture 7):
    "escalated" is the `needs_human` flag (docs/04:52; clearing it is a human
    move), the view is the board filtered, and its data leg is the one
    projection read — it answers every card's flag, in every stage and blocked
    or not, so the chip filters client-side and no second read exists."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    code, _body, err = call(
        ["card", "flag", "KBN-1", "--actor", "llipox", "--set", "needs_human=true"]
    )
    assert code == 0, err
    ready_escalated = _add(call, "an escalated card in a live stage")
    _move(call, ready_escalated, "refinement")
    _move(call, ready_escalated, "ready")
    code, _body, err = call(
        ["card", "flag", ready_escalated, "--actor", "llipox", "--set", "needs_human=true"]
    )
    assert code == 0, err
    blocked_escalated = _add(call, "an escalated card an open link holds")
    code, _body, err = call(
        [
            "card", "flag", blocked_escalated, "--actor", "llipox",
            "--set", "blocked_by=KBN-1", "--set", "needs_human=true",
        ]
    )
    assert code == 0, err

    with served() as client:
        rows = _rows(client, token)
    # Every escalated card is in the read, with its flag — the chip's view is
    # this one read filtered, across stages and across the blocked edge.
    for key in ("KBN-1", ready_escalated, blocked_escalated):
        assert json.loads(rows[key]["flags"]).get("needs_human") is True, rows[key]
    assert len(rows) == 3, f"the read carried cards the walk never made: {sorted(rows)}"


def test_the_page_reads_the_stream_route() -> None:
    """The consumption half of feed-subscribes, pinned at the source in the
    shape KBN-81 pinned its projection route: the page's feed module reads the
    stream route `/projects/{ref}/events/stream` — the one the backend declares
    and the real-server legs above drive — and not some other shape. pytest
    cannot run the React page, so this is the fact it can carry; the build gate
    carries the rest (`tsc --noEmit` checks the module the route lives in)."""

    source = (FRONTEND / "src" / "feed.ts").read_text(encoding="utf-8")
    assert re.search(r"/projects/\$\{[^}]+\}/events/stream", source), (
        "frontend/src/feed.ts no longer reads the stream route "
        "`/projects/{ref}/events/stream` (docs/08 Live updates)"
    )