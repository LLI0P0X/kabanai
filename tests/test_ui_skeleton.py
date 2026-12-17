"""KBN-81's proof shape: pytest legs plus recorded build/typecheck runs.

The card's acceptance has three items; this file carries the two the server can
prove without a JS runtime — no JS test framework is invented, the card says
so. The chosen readings, recorded on the card:

* **mount-serves** — the composition root serves the built frontend at `/`.
  `frontend/dist` is a build artifact and is not committed, so the served leg
  is proven against a fixture dist directory the test owns (proof-shape option
  (b)): the wiring — the page, the assets it names, and the paths no asset owns
  keeping the parent's own answers — is proven here, and the real
  `npm --prefix frontend run build` is recorded gate evidence.
* **board-reads** — the board page consumes the existing REST projection. The
  page is React and cannot render inside pytest, so what is proven here is its
  two contracts: the projection route answers, over a real board, every field
  docs/08 names that the projection carries (key, title, priority, `min_level`,
  flags, the special labels, the `domain` the swimlane toggle groups by); and
  the page's vocabulary — the seven stage columns, the projection route it
  reads — is pinned against the backend's own, so neither side can drift
  unnoticed.

The scaffold itself is proven by the build gate: `npm --prefix frontend run
build` runs `tsc --noEmit`, the typechecker that owns TypeScript (pyright
excludes `frontend/` by the decision recorded on the card and named in its
commit body).
"""

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from kabanai.main import create_app
from kabanai.modules.cards.models import STAGES
from kabanai.modules.cards.service import STAGE_ORDER

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = REPO_ROOT / "frontend"

#: The app shell the fixture dist carries: the mount point and the module
#: script the build references — the two markers "the served page carries the
#: app" is read as.
SHELL = (
    '<!doctype html><html lang="en"><head><title>kabanai board</title></head>'
    '<body><div id="root"></div>'
    '<script type="module" src="/assets/app.js"></script></body></html>'
)
APP_JS = "console.log('kabanai board');\n"


def served() -> TestClient:
    """A TestClient over its own server instance, as `test_rest_transport` does:
    one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


@pytest.fixture
def fixture_dist(tmp_path, monkeypatch) -> Path:
    """A built frontend the test owns, picked by `serving.static_dir`."""

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(SHELL, encoding="utf-8")
    (dist / "assets" / "app.js").write_text(APP_JS, encoding="utf-8")
    monkeypatch.setenv("KABANAI_SERVING__STATIC_DIR", str(dist))
    return dist


def test_the_served_page_carries_the_app(fixture_dist) -> None:
    """mount-serves: `/` answers the built page, and the asset the page names
    answers with its own bytes (docs/09 Stack: built to static assets, mounted
    by the backend at `/`)."""

    with served() as client:
        page = client.get("/")
        assert page.status_code == 200
        assert str(page.headers.get("content-type", "")).startswith("text/html")
        assert 'id="root"' in page.text
        assert "/assets/app.js" in page.text

        asset = client.get("/assets/app.js")
        assert asset.status_code == 200
        assert asset.text == APP_JS

        # The gate claims the page for HEAD as well as GET — the docstring and
        # docs/09 both name the two methods — so a HEAD probe is told the truth
        # rather than handed the parent's not-found.
        head = client.head("/")
        assert head.status_code == 200, (
            f"HEAD / stopped answering the page: {head.status_code} {head.text[:120]!r}"
        )


def test_a_path_no_asset_owns_keeps_the_parents_answer(fixture_dist, tmp_path) -> None:
    """The skeleton builds no history fallback (recorded reading, KBN-81): the
    board page is one screen with no deep links, so a path no asset owns keeps
    the parent's own not-found — and a path that escapes the served directory is
    no asset's, whatever shape the client sends it."""

    secret = tmp_path / "secret.txt"
    secret.write_text("outside the served directory\n", encoding="utf-8")
    with served() as client:
        missing = client.get("/nope")
        assert missing.status_code == 404
        assert missing.text != SHELL

        # A directory of the build is not an asset — "a real file under
        # `serving.static_dir`", the gate's `S_ISREG` half — so a directory path
        # is no asset's and the parent's not-found answers: not a listing, not
        # a 500.
        directory = client.get("/assets")
        assert directory.status_code == 404, (
            f"GET on a directory of the build answered {directory.status_code}, "
            f"not the parent's 404: {directory.text[:120]!r}"
        )

        for attempt in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt"):
            escaped = client.get(attempt)
            assert escaped.status_code == 404, (
                f"{attempt} was answered out of the served directory "
                f"({escaped.status_code}): {escaped.text[:120]!r}"
            )
            assert "outside the served directory" not in escaped.text


def test_the_mount_leaves_the_parents_refusals_alone(fixture_dist, board) -> None:
    """A catch-all `Mount` at `/` answers `Match.FULL` for every path before the
    Router consults its remembered partial match, and reshapes the parent's own
    refusals (docs/09, *verified*). The static route claims only what the build
    holds, so the 405 still names the route's real method, the missing slash
    still redirects, and the door still answers its own path in front of any
    asset."""

    with served() as client:
        wrong_method = client.post("/projects")
        assert wrong_method.status_code == 405, (
            "a POST to a GET-only route stopped being the parent's 405 with the "
            f"static mount in the queue: {wrong_method.status_code} {wrong_method.text[:120]!r}"
        )
        # The parent's 405 names the route's real method; StaticFiles' own 405
        # would answer "GET, HEAD" for any path at all.
        assert wrong_method.headers.get("allow") == "GET"

        missing_slash = client.get("/projects/", follow_redirects=False)
        assert missing_slash.status_code == 307, (
            "a trailing slash stopped being the parent's redirect with the static "
            f"mount in the queue: {missing_slash.status_code} {missing_slash.text[:120]!r}"
        )
        assert missing_slash.headers.get("location", "").endswith("/projects")

        # The method gate is what keeps a write method from reaching StaticFiles'
        # own 405 (allow "GET, HEAD"): a POST to a path the build owns belongs to
        # no route of the app, so the parent's not-found is the answer.
        write_to_owned = client.post("/assets/app.js")
        assert write_to_owned.status_code == 404, (
            "a POST to a path the build owns stopped being the parent's 404: "
            f"{write_to_owned.status_code} "
            f"allow={write_to_owned.headers.get('allow')!r} {write_to_owned.text[:120]!r}"
        )

        door = client.get("/mcp")
        assert door.status_code != 200 and 'id="root"' not in door.text, (
            "the static mount answered the door's own path instead of the door: "
            f"{door.status_code} {door.text[:120]!r}"
        )


def test_a_missing_build_directory_owns_nothing(tmp_path, monkeypatch) -> None:
    """The backend-only state of a checkout before the first build: the app
    still composes (the module-level app is built on every import), and `/`
    keeps the parent's not-found rather than refusing to start."""

    monkeypatch.setenv("KABANAI_SERVING__STATIC_DIR", str(tmp_path / "not-built"))
    with served() as client:
        assert client.get("/").status_code == 404
        assert client.get("/index.html").status_code == 404


def test_a_rebuild_under_a_running_server_is_picked_up(tmp_path, monkeypatch) -> None:
    """The ownership gate is a stat per request, not a check at build time: a
    build landing under a running dev server is served without a restart."""

    dist = tmp_path / "dist"
    dist.mkdir()
    monkeypatch.setenv("KABANAI_SERVING__STATIC_DIR", str(dist))
    with served() as client:
        assert client.get("/").status_code == 404
        (dist / "index.html").write_text(SHELL, encoding="utf-8")
        page = client.get("/")
        assert page.status_code == 200
        assert 'id="root"' in page.text


def test_the_board_read_carries_what_the_page_renders(played, call) -> None:
    """board-reads, the data half: over a real board, the route the page reads
    (`src/api.ts`) answers every field docs/08 names that the projection
    carries, on cards carrying the flags and the special labels the page turns
    into chips, in more than one stage."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    for argv in (
        [
            "card", "add", "--project", "kaban", "--actor", "llipox",
            "--title", "a card with the special labels",
            "--label", "risky", "--label", "spike",
            "--priority", "1", "--min-level", "2", "--domain", "docs",
        ],
        [
            "card", "flag", "KBN-2", "--actor", "llipox",
            "--set", "needs_human=true", "--set", "risk=high", "--set", "suggest_split=true",
        ],
        [
            "card", "move", "KBN-2", "--to", "refinement", "--actor", "llipox",
            "--reason", "the board page reads one card per column",
        ],
    ):
        code, _body, err = call(argv)
        assert code == 0, f"CLI refused the fixture walk: {err}"

    with served() as client:
        found = client.get(
            "/projects/kaban/cards", headers={"Authorization": f"Bearer {tokens['kaban']}"}
        )
    assert found.status_code == 200, found.text[:200]
    rows = found.json()

    by_key = {row["key"]: row for row in rows}
    assert {"KBN-1", "KBN-2"} <= set(by_key)
    for row in rows:
        # Every field docs/08 names that the projection carries is on every row,
        # and every row's stage is one of the seven columns the page renders.
        fields = ("key", "stage", "priority", "min_level", "domain", "labels", "flags", "title_en")
        for field in fields:
            assert field in row, f"{row['key']} does not carry {field}"
        assert row["stage"] in STAGE_ORDER

    plain = by_key["KBN-1"]
    assert plain["title_en"] == "a card for the transport tests"
    assert plain["stage"] == "backlog"

    shaped = by_key["KBN-2"]
    assert shaped["stage"] == "refinement"
    assert shaped["title_en"] == "a card with the special labels"
    assert shaped["priority"] == 1
    assert shaped["min_level"] == 2
    assert shaped["domain"] == "docs"
    assert set(json.loads(shaped["labels"])) == {"risky", "spike"}
    flags = json.loads(shaped["flags"])
    assert flags["needs_human"] is True
    assert flags["risk"] == "high"
    assert flags["suggest_split"] is True


def test_the_pages_column_vocabulary_is_the_boards_own() -> None:
    """The seven columns the page renders are the board's seven stages, in the
    order docs/02's table names them — pinned against the backend's own
    `STAGE_ORDER` and `STAGES`, so a rename on either side fails here rather
    than rendering a column no card can ever land in."""

    source = (FRONTEND / "src" / "stages.ts").read_text(encoding="utf-8")
    table = re.search(r"STAGE_ORDER\s*=\s*\[(.*?)\]", source, re.DOTALL)
    assert table, f"frontend/src/stages.ts names no STAGE_ORDER table: {source[:120]!r}"
    page_order = re.findall(r'"([^"]+)"', table.group(1))
    assert page_order == list(STAGE_ORDER), (
        f"the page's columns {page_order} are not the board's stage order "
        f"{list(STAGE_ORDER)}"
    )
    assert set(page_order) == set(STAGES)


def test_the_page_reads_the_projection_route() -> None:
    """The consumption half of board-reads, pinned at the source: the page's API
    module reads the projection route — `/projects/{ref}/cards` — and not some
    other shape. pytest cannot run the React page, so this is the fact it can
    carry; the build gate carries the rest (`tsc --noEmit` checks the module
    the route lives in)."""

    source = (FRONTEND / "src" / "api.ts").read_text(encoding="utf-8")
    assert re.search(r"/projects/\$\{[^}]+\}/cards", source), (
        "frontend/src/api.ts no longer reads the projection route "
        "`/projects/{ref}/cards` (docs/06 `list_cards`' human-side sibling)"
    )