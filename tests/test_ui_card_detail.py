"""KBN-84's proof shape: the card detail page's four tabs, each at the read it
consumes.

The card's acceptance has four items; this file carries the leg each one owes
the server can prove without a JS runtime — no JS test framework is invented,
the card says so. The page is React and cannot render inside pytest, so what is
proven here is (a) the reads the tabs consume, over real boards the CLI walked,
and (b) the page's vocabulary and route references, pinned at the source in the
KBN-81/82 pattern so neither side can drift unnoticed. The rendering itself is
carried by the recorded build gate (`npm --prefix frontend run build` runs
`tsc --noEmit`, the typechecker that owns TypeScript; pyright excludes
`frontend/` by the decision recorded on KBN-81).

The recorded readings the legs below rest on (each named in a card comment):

* **actor names** — docs/08's tab enumerations name no actor name, so the
  Attempts and Activity legs render the actor **id** the read carries and the
  page grows no read for a name (filing picture 2).
* **navigation** — client-side view state: the URL never changes, so KBN-81's
  no-fallback static mount is never exercised by this page (filing picture 6).
* **Spec freshness** — the page neither replicates the `src_hash` comparison
  client-side (the viewer's `default_lang` is a server fact no read it makes
  carries) nor grows the detail read a server-side translation state (that would
  move the pin `tests/test_rest_transport.py` sets on the detail row): the Spec
  tab's side-by-side leans on the board projection's per-viewer `translation`
  state, the computation `cards.service.board_rows` already makes (filing
  picture 5).
* **Activity/feed** — the tab reads the existing project feed on demand and
  filters to the card client-side; the board's SSE feed is not reused (it
  invalidates the board query, not this one) (filing picture 7).
* **Config** — display-only: no write door behind it on this card; the editing,
  the min_level lowering and the translation-refresh request are deferred and
  named in the card's comment, not dropped silently.
"""

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient
from kabanai.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = REPO_ROOT / "frontend"


def served() -> TestClient:
    """A TestClient over its own server instance, as `test_ui_skeleton` does: one
    test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# four-tabs-render — the reads the four tabs consume, over a real board.
# ---------------------------------------------------------------------------


def test_the_detail_read_carries_what_the_four_tabs_render(played, call) -> None:
    """four-tabs-render, the data half: the detail page renders docs/08's four
    tabs from the existing reads. What pytest can carry is those reads. Over a
    real board, `GET /cards/{key}` answers the Spec tab's canonical EN column and
    acceptance checklist, the Config tab's fields, and the card id the Activity
    tab filters the feed by; and the board projection answers the per-viewer
    translation state the Spec tab's side-by-side leans on (the recorded reading
    above). The JSON columns arrive as the raw text docs/03 declares — the page
    parses them at the read (the KBN-81 precedent), and so does this leg."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    code, _body, err = call(
        [
            "card", "add", "--project", "kaban", "--actor", "llipox",
            "--title", "a card the detail page reads",
            "--description", "the spec the Spec tab renders side by side",
            "--acceptance", "a1|it renders|test",
            "--label", "ui",
            "--priority", "1", "--min-level", "2", "--domain", "code",
        ]
    )
    assert code == 0, f"the board refused the fixture card: {err}"

    with served() as client:
        detail = client.get("/cards/KBN-2", headers=bearer(tokens["kaban"])).json()
        board = client.get("/projects/kaban/cards", headers=bearer(tokens["kaban"])).json()

    # The Spec tab: canonical EN + the acceptance checklist, parsed at the read.
    assert detail["title_en"] == "a card the detail page reads"
    assert detail["description_en"] == "the spec the Spec tab renders side by side"
    assert json.loads(detail["acceptance"]) == [
        {"id": "a1", "text": "it renders", "verify": "test"}
    ]
    # The Config tab: the fields an owner/maintainer would edit.
    assert detail["priority"] == 1
    assert detail["min_level"] == 2
    assert detail["domain"] == "code"
    assert json.loads(detail["labels"]) == ["ui"]
    # The Activity tab: the card id it filters the project feed by.
    assert detail["id"]

    # The Spec tab's translation side-by-side leans on the board projection's
    # per-viewer state — the recorded reading, not a client-side replication.
    row = next(r for r in board if r["key"] == "KBN-2")
    assert set(row["translation"]) == {"stale", "title"}, row["translation"]


# ---------------------------------------------------------------------------
# attempts-timeline — the debrief timeline docs/08 names.
# ---------------------------------------------------------------------------

_BRANCH = "kaban/KBN-2-detail-tabs"
_TRANSCRIPT_FIRST = "runs/2026-12-19/KBN-2-first.jsonl"
_TRANSCRIPT_SECOND = "runs/2026-12-19/KBN-2-second.jsonl"
_POINTERS_FIRST = {"branch": _BRANCH, "commits": ["abc1234"], "transcript": _TRANSCRIPT_FIRST}
_POINTERS_SECOND = {"branch": _BRANCH, "commits": ["def5678"], "transcript": _TRANSCRIPT_SECOND}
_USAGE = {"input_tokens": 100, "output_tokens": 200, "cost_usd": 0.05, "seconds": 42}


def test_the_attempts_tab_is_the_debrief_timeline(played, call) -> None:
    """attempts-timeline: the Attempts tab is the debrief timeline docs/08 names —
    outcome, failure class, usage, links to transcript files and commits/branch.
    The walk files one debriefed attempt (failure class + pointers) and one
    completed attempt (usage + pointers) on the same card, and the read the tab
    consumes (`GET /cards/{key}/attempts`, `attempts.service.history_items`)
    answers both. Transcripts stay files with pointers (docs/05 duty 5): the item
    carries the transcript **path**, a string pointing at `runs/`, never content,
    and the tab builds no tailer (M3+, not this card)."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    for argv in (
        [
            "card", "add", "--project", "kaban", "--actor", "llipox",
            "--title", "a card the Attempts tab walks",
        ],
        ["card", "move", "KBN-2", "--to", "refinement", "--actor", "llipox", "--reason", "walk"],
        ["card", "move", "KBN-2", "--to", "ready", "--actor", "llipox", "--reason", "walk"],
    ):
        code, _body, err = call(argv)
        assert code == 0, f"the board refused the fixture walk: {err}"

    # Attempt one: claim, debrief as too_hard with pointers. too_hard routes the
    # card to `ready` (docs/02), so the second claim is legal.
    code, body, err = call(["attempt", "claim", "KBN-2", "--actor", "llipox"])
    assert code == 0, f"the board refused the first claim: {err}"
    first = str(body["attempt"])
    code, _body, err = call(
        [
            "attempt", "debrief", first, "--class", "too_hard",
            "--summary", "the retry wrapper fights the streaming path",
            "--pointers-json",
            json.dumps(_POINTERS_FIRST),
        ]
    )
    assert code == 0, f"the board refused the debrief: {err}"

    # Attempt two: claim again, complete with usage + pointers. The card declares
    # no verification command, so a success report covers the declared set
    # vacuously (docs/06 `INCOMPLETE_VERIFICATION`).
    code, body, err = call(["attempt", "claim", "KBN-2", "--actor", "llipox"])
    assert code == 0, f"the board refused the second claim: {err}"
    second = str(body["attempt"])
    code, _body, err = call(
        [
            "attempt", "complete", second, "--outcome", "success",
            "--usage-json",
            json.dumps(_USAGE),
            "--pointers-json",
            json.dumps(_POINTERS_SECOND),
        ]
    )
    assert code == 0, f"the board refused the close: {err}"

    with served() as client:
        items = client.get("/cards/KBN-2/attempts", headers=bearer(tokens["kaban"])).json()

    assert len(items) == 2, items
    by_id = {item["attempt"]: item for item in items}
    debriefed, completed = by_id[first], by_id[second]

    # outcome + failure class (docs/08's timeline).
    assert debriefed["outcome"] == "failure"
    assert debriefed["failure_class"] == "too_hard"
    assert completed["outcome"] == "success"
    # usage (docs/08).
    assert completed["usage"]["input_tokens"] == 100
    assert completed["usage"]["output_tokens"] == 200
    assert completed["usage"]["cost_usd"] == 0.05
    # links to transcript files and commits/branch (docs/08).
    assert debriefed["pointers"]["branch"] == _BRANCH
    assert debriefed["pointers"]["commits"] == ["abc1234"]
    assert completed["pointers"]["commits"] == ["def5678"]
    # Transcripts stay files with pointers (docs/05 duty 5): the transcript is a
    # file PATH, never content, and the tab links to it and builds no tailer.
    assert debriefed["pointers"]["transcript"] == _TRANSCRIPT_FIRST
    assert completed["pointers"]["transcript"] == _TRANSCRIPT_SECOND
    for item in (debriefed, completed):
        transcript = item["pointers"]["transcript"]
        assert isinstance(transcript, str), transcript
        assert transcript.startswith("runs/") and transcript.endswith(".jsonl"), transcript


# ---------------------------------------------------------------------------
# activity-is-the-feed — the card's event feed from the existing project read.
# ---------------------------------------------------------------------------


def test_the_activity_tab_serves_the_card_feed_from_the_project_read(played, call) -> None:
    """activity-is-the-feed: the Activity tab serves the card's event feed from
    the existing project feed read — oldest first with the events.id cursor. The
    route is project-scoped and carries no card scoping (filing picture 1), so
    the tab filters by `card_id` client-side; this leg walks a card through three
    mutations, reads the project feed, and proves the filter yields the card's
    rows oldest first and the cursor pages forward from an events.id."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    for argv in (
        ["card", "move", "KBN-1", "--to", "refinement", "--actor", "llipox", "--reason", "walk"],
        ["card", "flag", "KBN-1", "--actor", "llipox", "--set", "needs_human=true"],
        ["card", "comment", "KBN-1", "--actor", "llipox", "--text", "a ruling"],
    ):
        code, _body, err = call(argv)
        assert code == 0, f"the board refused the fixture walk: {err}"

    with served() as client:
        detail = client.get("/cards/KBN-1", headers=bearer(tokens["kaban"])).json()
        card_id = detail["id"]
        feed = client.get("/projects/kaban/events", headers=bearer(tokens["kaban"])).json()
        after = feed[0]["id"]
        paged = client.get(
            "/projects/kaban/events", params={"after": after}, headers=bearer(tokens["kaban"])
        ).json()

    # Oldest first: the feed answers rows in events.id order.
    ids = [row["id"] for row in feed]
    assert ids == sorted(ids), "the project feed is not oldest first"
    # The card's feed: the project feed filtered by card_id, client-side.
    mine = [row for row in feed if row["card_id"] == card_id]
    assert len(mine) >= 3, mine
    assert [row["id"] for row in mine] == sorted(row["id"] for row in mine), (
        "the card's filtered feed is not oldest first"
    )
    # The walk's mutations are in the card's feed.
    types = {row["type"] for row in mine}
    assert {"card.moved", "card.flagged", "comment.added"} <= types, types
    # The cursor pages forward from an events.id (docs/03 indexes).
    assert paged and all(row["id"] > after for row in paged)


# ---------------------------------------------------------------------------
# config-tab-is-display — the owner fields, rendered with no write door.
# ---------------------------------------------------------------------------


def test_the_config_tab_renders_the_owner_fields_without_a_write_door(played, call) -> None:
    """config-tab-is-display: the Config tab renders the fields an owner/maintainer
    would edit — priority, min_level, domain, labels — without a write door behind
    it. The data leg proves the detail read carries the four; the source leg
    proves the page's read module issues no write verb. The editing, the min_level
    lowering and the translation-refresh request are deferred and named in the
    card's comment, not dropped silently (docs/10 M3; docs/08 names them as
    actions, which are KBN-85 / the M5 translation service)."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    with served() as client:
        detail = client.get("/cards/KBN-1", headers=bearer(tokens["kaban"])).json()

    # The four fields docs/08's Config tab names, carried by the detail read.
    assert {"priority", "min_level", "domain", "labels"} <= set(detail)
    assert json.loads(detail["labels"]) == [], "KBN-1 carries no labels"

    # No write door behind it: neither the detail page nor the read module it
    # calls specifies a write HTTP method — every fetch the page makes is a GET.
    write_door = re.compile(r'method:\s*["\']?(POST|PUT|PATCH|DELETE)')
    for name in ("CardDetail.tsx", "api.ts"):
        source = (FRONTEND / "src" / name).read_text(encoding="utf-8")
        assert not write_door.search(source), (
            f"frontend/src/{name} grew a write door behind the display-only Config tab"
        )


# ---------------------------------------------------------------------------
# Source pins (the KBN-81/82 pattern): the page's routes and tab vocabulary.
# ---------------------------------------------------------------------------


def test_the_page_reads_the_card_detail_routes() -> None:
    """The consumption half of four-tabs-render, pinned at the source: the page's
    API module reads the three routes the detail tabs consume — the card detail
    (`/cards/{key}`), the attempt history (`/cards/{key}/attempts`) and the
    project feed (`/projects/{ref}/events`) — and not some other shape. pytest
    cannot run the React page, so this is the fact it can carry; the build gate
    carries the rest (`tsc --noEmit` checks the module the routes live in)."""

    source = (FRONTEND / "src" / "api.ts").read_text(encoding="utf-8")
    assert re.search(r"/cards/\$\{[^}]+\}`", source), (
        "frontend/src/api.ts no longer reads the card detail route `/cards/{key}`"
    )
    assert re.search(r"/cards/\$\{[^}]+\}/attempts", source), (
        "frontend/src/api.ts no longer reads the attempt history route "
        "`/cards/{key}/attempts`"
    )
    assert re.search(r"/projects/\$\{[^}]+\}/events", source), (
        "frontend/src/api.ts no longer reads the project feed route "
        "`/projects/{ref}/events`"
    )


def test_the_tabs_are_the_four_docs08_names() -> None:
    """The four tabs docs/08 names, in the order it names them — pinned at the
    source against the doc's vocabulary, so the page cannot grow a fifth tab or
    rename one without this failing (the KBN-81 STAGE_ORDER pattern: the page's
    vocabulary pinned against the authority that names it). docs/08 "Card
    detail": Spec, Attempts, Activity, Config."""

    source = (FRONTEND / "src" / "CardDetail.tsx").read_text(encoding="utf-8")
    table = re.search(r"TABS\s*=\s*\[(.*?)\]", source, re.DOTALL)
    assert table, f"frontend/src/CardDetail.tsx names no TABS table: {source[:120]!r}"
    tabs = re.findall(r'"([^"]+)"', table.group(1))
    assert tabs == ["Spec", "Attempts", "Activity", "Config"], (
        f"the page's tabs {tabs} are not docs/08's four, in the order it names them"
    )