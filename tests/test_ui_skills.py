"""KBN-88's proof shape: the Skills page, its read sibling and the sha leg.

The card's four acceptance items, and what proves each here (the filing's
pictures are the measurements this file starts from; no JS test framework is
invented — the card says so (filing picture 8), and the recorded build/typecheck
carry the forms):

* **the-page-lists-and-edits** — the skills view lists the project's skills
  (name, version, sha, scope) and the editor saves through the doors; a saved
  row re-reads with the version incremented and the sha of the new content.
  The data leg walks the two write doors (KBN-87's) over a real board and reads
  `GET /projects/{ref}/skills` — the page's read — asserting the field set, the
  scope derivation (`project_id` null = workspace-shared, appearing in every
  project's read; the own row appearing only in its project's) and the
  versioned re-read. The route leg pins the page's references against the
  backend's own OpenAPI route table (the KBN-85 picture); the source legs pin
  the listing's columns, the textarea editor and the after-save re-read.
* **the-nav-names-it** — the skills view is a client-side view like board and
  agents: `App`'s header carries the entry and the URL never changes (the
  KBN-85 recorded shape, filing picture 6), and no fetch path bypasses the
  established api.ts/actions.ts ones — the page module holds no door of its own.
* **refusals-render-unchanged** — the door refusal codes render through
  `describeRefusal` exactly like KBN-85's actions do. The door legs walk the
  refusals over real requests and read the parts back (code, message, `legal`
  set, `details`); the source legs pin `describeRefusal`'s shape and the page's
  use of it for both write catches.
* **the-sync-consumer-agrees** — the sha the page displays is the sha the
  wrapper's sync compares (docs/05 duty 2): the filing's two options combined,
  the recorded reading — the same library walked through the REAL
  `sync_project_skills` (DoorBoard over the MCP door, the KBN-87 pattern), the
  two doors' rows pinned equal (one library reads identically at both doors),
  and the written file hashing to the row sha the page displays.

The recorded readings the legs below rest on (each named in a card comment):

* **route shape** — the read sibling is `GET /projects/{ref}/skills` on the
  skills router (the registry precedent `GET /projects/{ref}/agents`), the
  bearer authenticating scoped by the project, no role gate on the read, an
  unknown project answering `UNKNOWN_PROJECT`.
* **body** — a bare list of the tool's field set `{name, version, content,
  sha, project_id}` (docs/06's amendment, KBN-88), the five keys built once in
  `skills.service.public_fields` (KBN-54's one-field-set rule) and forwarded by
  both doors — neither transport builds its own view.
* **editor** — the SKILL.md body edited as raw markdown text (a textarea; no
  rendering, no new dependency — filing picture 3): the frontend's deps stay
  react/react-dom and @tanstack/react-query.
* **re-read** — after a save the page invalidates its own query key
  (`["skills", project]`), so the incremented version and the landed sha arrive
  through the read; no feed subscription is built for the page (filing picture
  8).
* **sha leg** — the filing's two options combined (walked through the real
  `sync_project_skills`, both doors' rows pinned equal); the worker records
  which here.

The source pins read the code, not the prose: `code_only` strips comment lines
(the KBN-85 review probe's helper, lifted into the suite because comments are
where recorded readings live and a pin must not pass over a comment).
"""

import asyncio
import hashlib
import re
import sqlite3
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from kabanai.core.db import readonly
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.modules.projects.service import find_project
from kabanai.modules.skills.router import SkillCreateAsk, SkillUpdateAsk
from kabanai_worker.skills import sync_project_skills
from test_wrapper_git import DoorBoard

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = REPO_ROOT / "frontend"
BACKEND = REPO_ROOT / "backend" / "kabanai"

SHARED_NAME = "shared-style"
SHARED_CONTENT = "# shared style\nthe workspace's own conventions"
OWN_NAME = "deploy-check"
OWN_CONTENT = "# deploy check\nthe project's own steps"
UPDATED_CONTENT = "# deploy check\nthe steps after review"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, as `tests/test_ui_agents.py`
    builds it: one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


def code_only(text: str) -> str:
    """The source without comment lines: comments are where recorded readings
    live, and a pin must read code, not prose. The KBN-85 review probe's helper
    (`tmp/kbn85review/probe.py`), lifted into the suite for this file's source
    legs."""

    return "\n".join(
        line for line in text.splitlines()
        if not line.strip().startswith(("//", "*", "/*"))
    )


def _sha(content: str) -> str:
    """The sha the row must carry: sha256 of the UTF-8 content (KBN-78's
    reading, `tests/test_skills.py`' helper)."""

    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _seed_shared(board: str, name: str, content: str) -> None:
    """One workspace-shared row as test scaffolding (the `tests/test_skills.py`
    `_seed_shared` shape): the door writes the project's own rows only — the
    shared-skill editor is the open question the card records, not built."""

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


def _human(call, name: str, role: str) -> None:
    code, _body, err = call(["human", "add", name, "--project", "kaban", "--role", role])
    assert code == 0, f"the board refused the member walk: {err}"


def _token(call, actor: str) -> str:
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", actor])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _create(call_client, token: str, name: str, content: str):
    """One create through the page's write door (KBN-87's POST)."""

    return call_client.post(
        "/projects/kaban/skills",
        json={"name": name, "content": content},
        headers=bearer(token),
    )


def _update(call_client, token: str, name: str, content: str):
    """One update through the page's write door (KBN-87's PUT)."""

    return call_client.put(
        f"/projects/kaban/skills/{name}",
        json={"content": content},
        headers=bearer(token),
    )


def _read_page(call_client, token: str, ref: str = "kaban"):
    """The page's read: `GET /projects/{ref}/skills`, the REST sibling."""

    return call_client.get(f"/projects/{ref}/skills", headers=bearer(token))


def _project_id(ref: str) -> str:
    async def find() -> str:
        async with readonly() as conn:
            return (await find_project(conn, ref)).id

    return asyncio.run(find())


def _ask_literal_keys(source: str, fn: str) -> list[str]:
    """The keys one flat ask builder returns: the object literal it returns,
    read at the source (the `tests/test_ui_actions.py` `_ask_keys` shape,
    simplified to the flat literals the skills builders carry)."""

    pattern = (
        r"export function " + re.escape(fn) + r"\([^)]*\)\s*:\s*\w+\s*\{\s*return\s*\{([^}]*)\}"
    )
    match = re.search(pattern, source)
    assert match, f"frontend/src/actions.ts has no {fn} builder returning an object literal"
    keys = []
    for piece in match.group(1).split(","):
        piece = piece.strip()
        if not piece:
            continue
        key = re.match(r'"?([A-Za-z_]\w*)"?\s*(:|$)', piece)
        assert key, f"cannot read a key from the builder literal part {piece!r}"
        keys.append(key.group(1))
    return keys


# ---------------------------------------------------------------------------
# the-page-lists-and-edits: the data legs over a real board
# ---------------------------------------------------------------------------


def test_the_page_read_lists_the_library_with_the_fields_and_the_scope(
    played, call, board
) -> None:
    """the-page-lists-and-edits, the listing half: the page's read answers the
    library the editor and the duty read — the tool's field set on every row,
    the sha of the content, version 1 on a created row, and the scope derived
    from `project_id`: the workspace-shared row (seeded past the doors, the
    scaffolding the card records) appears in EVERY project's read with
    `project_id` null, the project's own row only in its own project's."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _seed_shared(board, SHARED_NAME, SHARED_CONTENT)

    with served() as client:
        created = _create(client, token, OWN_NAME, OWN_CONTENT)
        assert created.status_code == 200, created.text[:200]
        assert created.json() == {
            "name": OWN_NAME,
            "version": 1,
            "sha": _sha(OWN_CONTENT),
        }, created.json()

        answer = _read_page(client, token)
        assert answer.status_code == 200, answer.text[:200]
        rows = answer.json()

    # A bare list (the registry precedent's shape), the two rows by name.
    assert isinstance(rows, list) and {row["name"] for row in rows} == {
        SHARED_NAME,
        OWN_NAME,
    }, rows
    by_name = {row["name"]: row for row in rows}
    # The tool's field set on every row — the five keys, nothing more (the
    # one-field-set rule: both doors answer it, KBN-54).
    for row in rows:
        assert set(row) == {"name", "version", "content", "sha", "project_id"}, row
    # The scope derivation, from the read's own values (docs/03).
    assert by_name[SHARED_NAME]["project_id"] is None, by_name[SHARED_NAME]
    assert by_name[OWN_NAME]["project_id"] == _project_id("kaban"), by_name[OWN_NAME]
    # The content and the sha it hashes to, version 1 on the created row.
    assert by_name[SHARED_NAME]["content"] == SHARED_CONTENT, by_name[SHARED_NAME]
    assert by_name[SHARED_NAME]["sha"] == _sha(SHARED_CONTENT), by_name[SHARED_NAME]
    assert by_name[OWN_NAME]["content"] == OWN_CONTENT, by_name[OWN_NAME]
    assert by_name[OWN_NAME]["sha"] == _sha(OWN_CONTENT), by_name[OWN_NAME]
    assert by_name[OWN_NAME]["version"] == 1, by_name[OWN_NAME]

    # The shared row is the workspace's: it appears in the other project's
    # read too; the own row does not follow the project out.
    kild_token: str = played["tokens"]["kild"]  # type: ignore[index]
    with served() as client:
        other = _read_page(client, kild_token, ref="kild")
    assert other.status_code == 200, other.text[:200]
    other_rows = {row["name"]: row for row in other.json()}
    assert other_rows[SHARED_NAME]["project_id"] is None, other_rows
    assert OWN_NAME not in other_rows, other_rows


def test_the_editor_save_lands_the_version_and_the_row_rereads_it(played, call) -> None:
    """the-page-lists-and-edits, the editing half: the editor's save lands
    through the update door — version incremented on every accepted write
    (KBN-87's recorded reading, no content-diff) — and the row re-reads through
    the page's read with the new content and the sha of it. The re-read IS the
    GET: the page's invalidation wiring is pinned at the source below."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    with served() as client:
        created = _create(client, token, OWN_NAME, OWN_CONTENT)
        assert created.status_code == 200, created.text[:200]

        saved = _update(client, token, OWN_NAME, UPDATED_CONTENT)
        assert saved.status_code == 200, saved.text[:200]
        # The landed body: the door's compact answer, version 2, the sha of the
        # NEW content — what landed, not what was asked for.
        assert saved.json() == {
            "name": OWN_NAME,
            "version": 2,
            "sha": _sha(UPDATED_CONTENT),
        }, saved.json()

        reread = _read_page(client, token)
    assert reread.status_code == 200, reread.text[:200]
    row = next(r for r in reread.json() if r["name"] == OWN_NAME)
    assert row["version"] == 2, row
    assert row["content"] == UPDATED_CONTENT, row
    assert row["sha"] == _sha(UPDATED_CONTENT), row


# ---------------------------------------------------------------------------
# The bearer: the same authenticate scoped by the project, no role gate
# ---------------------------------------------------------------------------


def test_the_read_sibling_authenticates_scoped_and_gates_no_role(played, call) -> None:
    """The auth leg (the registry precedent, `tests/test_ui_agents.py`' bearer
    leg): a token that reaches neither the project, the board, nor the bearer
    scheme is refused the very codes the rest of the GET surface is refused
    with — `SCOPE_DENIED` for another project's token, `UNKNOWN_TOKEN` for one
    that presents nothing — and an unknown project answers `UNKNOWN_PROJECT`
    naming the project, never an empty library for a typo. The read carries no
    role gate (the registry and board reads carry none, and docs/06's row has
    agents reading the library): a plain member and an agent both read."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    other = played["tokens"]["kild"]  # type: ignore[index]
    _human(call, "guest", "member")
    member_token = _token(call, "guest")
    code, _body, err = call(
        ["agent", "add", "library-reader", "--project", "kaban", "--level", "1"]
    )
    assert code == 0, f"the board refused the agent: {err}"
    agent_token = _token(call, "library-reader")

    with served() as client:
        wrong_project = _read_page(client, other)
        assert wrong_project.status_code == REFUSAL_STATUS, wrong_project.text[:200]
        assert wrong_project.json()["error"]["code"] == "SCOPE_DENIED", wrong_project.json()

        unknown = client.get("/projects/kaban/skills", headers=bearer("not-a-token"))
        assert unknown.status_code == REFUSAL_STATUS, unknown.text[:200]
        assert unknown.json()["error"]["code"] == "UNKNOWN_TOKEN", unknown.json()

        no_project = client.get("/projects/no-such-project/skills", headers=bearer(token))
        assert no_project.status_code == REFUSAL_STATUS, no_project.text[:200]
        assert no_project.json()["error"]["code"] == "UNKNOWN_PROJECT", no_project.json()

        # No role gate on the read: a plain member and an agent both read.
        member = _read_page(client, member_token)
        assert member.status_code == 200, member.text[:200]
        agent = _read_page(client, agent_token)
        assert agent.status_code == 200, agent.text[:200]


# ---------------------------------------------------------------------------
# the-sync-consumer-agrees: the sha the page displays is the sha the duty
# compares (the filing's two options combined — the recorded reading)
# ---------------------------------------------------------------------------


def test_the_sha_the_page_displays_is_the_sha_the_duty_compares(played, call, tmp_path) -> None:
    """Acceptance 4's leg: save through the page's doors → read through the
    page's read → the row sha equals sha256 of the content equals the sha the
    duty compares. The walk feeds the SAME library through the real
    `sync_project_skills` (DoorBoard over the MCP door — the KBN-87 pattern),
    pins the two doors' rows equal (one library reads identically at both
    doors, the KBN-54 rule the body choice rests on), and hashes the written
    file: the comparison key the duty uses IS the sha the page displays."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]

    with served() as client:
        created = _create(client, token, OWN_NAME, OWN_CONTENT)
        assert created.status_code == 200, created.text[:200]
        saved = _update(client, token, OWN_NAME, UPDATED_CONTENT)
        assert saved.status_code == 200, saved.text[:200]
        answer = _read_page(client, token)
    assert answer.status_code == 200, answer.text[:200]
    rows_page = answer.json()
    row = next(r for r in rows_page if r["name"] == OWN_NAME)

    # The page's sha is the sha of the content that landed.
    assert row["sha"] == _sha(UPDATED_CONTENT), row
    assert row["content"] == UPDATED_CONTENT, row

    # The MCP door answers the same library, row for row (the tool wraps the
    # rows in `{"skills": [...]}`; the sibling answers them bare).
    rows_mcp = asyncio.run(DoorBoard(token).get_skills("kaban"))["skills"]
    assert rows_mcp == rows_page, (rows_mcp, rows_page)

    # The real duty over the real door: writes the worktree from the rows, and
    # the written file hashes to the row sha — the comparison key IS the sha
    # the page displays. The second pass skips: the comparison matches.
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    duty = DoorBoard(token)
    first = asyncio.run(sync_project_skills(duty, "kaban", worktree))
    assert sorted(first.written) == [OWN_NAME], first
    written = worktree / ".claude" / "skills" / OWN_NAME / "SKILL.md"
    assert written.read_text(encoding="utf-8") == UPDATED_CONTENT
    assert hashlib.sha256(written.read_bytes()).hexdigest() == row["sha"], (
        f"the duty's comparison key is not the sha the page displays: "
        f"file {hashlib.sha256(written.read_bytes()).hexdigest()} != row {row['sha']}"
    )
    second = asyncio.run(sync_project_skills(duty, "kaban", worktree))
    assert sorted(second.skipped) == [OWN_NAME], second
    assert not second.written, second


# ---------------------------------------------------------------------------
# refusals-render-unchanged: the doors' refusals carry the parts
# describeRefusal renders, unchanged
# ---------------------------------------------------------------------------


def test_the_write_refusals_carry_the_parts_describe_refusal_renders(played, call) -> None:
    """Acceptance 3's door half: the codes the Skills page's writes can be
    refused with ride the 403 body with the parts `describeRefusal` renders —
    the named code, the message the caller can act on, the `legal` set when the
    refusal carries one, and the `details` that let the caller act — unchanged
    (docs/06). The page renders them through `describeRefusal` (the source leg
    below); this leg proves the bodies carry what it renders."""

    token: str = played["tokens"]["kaban"]  # type: ignore[index]
    _human(call, "guest", "member")
    member_token = _token(call, "guest")

    with served() as client:
        created = _create(client, token, OWN_NAME, OWN_CONTENT)
        assert created.status_code == 200, created.text[:200]

        # The duplicate create: CONFLICT naming the skill and the project, the
        # details the caller acts on.
        duplicate = _create(client, token, OWN_NAME, OWN_CONTENT)
        assert duplicate.status_code == REFUSAL_STATUS, duplicate.text[:200]
        body = duplicate.json()["error"]
        assert body["code"] == "CONFLICT", body
        assert body["message"], body
        assert body["details"] == {"project": "kaban", "name": OWN_NAME}, body

        # The update of a name the library does not carry: CONFLICT naming the
        # create door that records it first.
        missing = _update(client, token, "ghost", "# ghost\n")
        assert missing.status_code == REFUSAL_STATUS, missing.text[:200]
        body = missing.json()["error"]
        assert body["code"] == "CONFLICT", body
        assert body["details"] == {"project": "kaban", "name": "ghost"}, body

        # The role gate: a member's write refuses ROLE_REQUIRED with the legal
        # set — the parts `describeRefusal` renders as "code — message · legal".
        refused = _create(client, member_token, "the-member-skill", "# member\n")
        assert refused.status_code == REFUSAL_STATUS, refused.text[:200]
        body = refused.json()["error"]
        assert body["code"] == "ROLE_REQUIRED", body
        assert body["legal"] == ["maintainer", "owner"], body
        assert body["details"]["role"] == "member", body


# ---------------------------------------------------------------------------
# Source pins (the KBN-81/82/84/85/86 pattern): routes, nav, no door, the
# field set built once, the ask builders
# ---------------------------------------------------------------------------


def test_the_page_reads_the_skills_route_and_the_backend_owns_it() -> None:
    """The consumption half, pinned at the source (the KBN-85 picture): the
    page's read module reads the sibling route (`/projects/{ref}/skills`), the
    action layer reads the two write doors (the create POST and the update
    PUT), and the backend's own OpenAPI route table — the working authority —
    owns exactly those three. pytest cannot run the React page, so this is the
    fact it can carry; the build gate carries the rest."""

    api = (FRONTEND / "src" / "api.ts").read_text(encoding="utf-8")
    assert re.search(r"/projects/\$\{[^}]+\}/skills`", code_only(api)), (
        "frontend/src/api.ts no longer reads the skills route "
        "`/projects/{ref}/skills` (docs/06 `get_skills`' REST sibling, KBN-88)"
    )
    actions = (FRONTEND / "src" / "actions.ts").read_text(encoding="utf-8")
    actions_code = code_only(actions)
    assert re.search(r"/projects/\$\{[^}]+\}/skills`", actions_code), (
        "frontend/src/actions.ts no longer reads the create door "
        "`POST /projects/{ref}/skills` (KBN-87)"
    )
    assert re.search(r"/projects/\$\{[^}]+\}/skills/\$\{[^}]+\}`", actions_code), (
        "frontend/src/actions.ts no longer reads the update door "
        "`PUT /projects/{ref}/skills/{name}` (KBN-87)"
    )
    application, _door = create_app()
    schema = application.openapi()
    get_paths = {path for path, ops in schema["paths"].items() if "get" in ops}
    post_paths = {path for path, ops in schema["paths"].items() if "post" in ops}
    put_paths = {path for path, ops in schema["paths"].items() if "put" in ops}
    assert "/projects/{ref}/skills" in get_paths, (
        "the backend has no GET /projects/{ref}/skills for the page to read"
    )
    assert "/projects/{ref}/skills" in post_paths, (
        "the backend has no POST /projects/{ref}/skills for the create form"
    )
    assert "/projects/{ref}/skills/{name}" in put_paths, (
        "the backend has no PUT /projects/{ref}/skills/{name} for the editor"
    )


def test_the_nav_names_the_skills_view() -> None:
    """the-nav-names-it: the skills view is a client-side view like board and
    agents (the KBN-85 recorded shape, filing picture 6) — the header's view
    union names it, the nav entry sets it, the view switch renders the page,
    and the URL never changes for it (no history call rides the entry: the
    recorded shape's pins are the union, the nav and the switch)."""

    app = code_only((FRONTEND / "src" / "App.tsx").read_text(encoding="utf-8"))
    # The union tracks the recorded view shape (KBN-85); KBN-90 added the
    # fourth view ("costs") to it, so the pin names all four — the skills
    # view it exists for is still named by the union.
    assert re.search(r'useState<"board" \| "agents" \| "skills" \| "costs">', app), (
        "frontend/src/App.tsx's view union no longer names the skills view"
    )
    assert re.search(r"setView\(\"skills\"\)", app), (
        "frontend/src/App.tsx's nav no longer sets the skills view"
    )
    assert re.search(r"<Skills project=\{project\} token=\{token\} />", app), (
        "frontend/src/App.tsx no longer renders the skills page from the view"
    )
    assert re.search(r'import \{ Skills \} from "\./Skills";', app), (
        "frontend/src/App.tsx no longer imports the skills page"
    )


def test_the_skills_page_holds_no_door_of_its_own() -> None:
    """the-nav-names-it's provable half + the-page-lists-and-edits's source
    half: the page module holds no `fetch` of its own (every read rides
    api.ts's fetchSkills, every write rides actions.ts — the KBN-85 no-door
    pattern), the listing carries docs/08's columns (name, version, sha,
    scope), the editor is a textarea (raw markdown text, filing picture 3 —
    no rendering, no new dependency), the scope is derived from the read's own
    `project_id`, and after a save the page re-reads through its own query key
    (no feed subscription — filing picture 8)."""

    page = code_only((FRONTEND / "src" / "Skills.tsx").read_text(encoding="utf-8"))
    assert "fetch(" not in page, (
        "frontend/src/Skills.tsx grew a fetch of its own — the page calls the "
        "doors through the layer modules, it holds no door of its own"
    )
    assert re.search(r'import \{[^}]*fetchSkills[^}]*\} from "\./api";', page), (
        "frontend/src/Skills.tsx no longer reads through api.ts's fetchSkills"
    )
    assert re.search(r'import \{[^}]*createSkill[^}]*\} from "\./actions";', page) or re.search(
        r'import \{[^}]*updateSkill[^}]*\} from "\./actions";', page
    ), (
        "frontend/src/Skills.tsx no longer writes through actions.ts — the "
        "only write-issuing module"
    )
    # The listing's columns (docs/08 Skills: name, version, sha + the scope).
    for column in ("name", "version", "sha", "scope"):
        assert re.search(r"<th>" + column + r"</th>", page), (
            f"frontend/src/Skills.tsx no longer lists the {column} column"
        )
    # The scope derived from the read's own value (docs/03: NULL = shared).
    assert re.search(r'project_id === null \? "workspace shared" : "project"', page), (
        "frontend/src/Skills.tsx no longer derives the scope from project_id"
    )
    # The editor is raw markdown text: a textarea, no rendering, no new dep.
    assert re.search(r"<textarea", page), (
        "frontend/src/Skills.tsx no longer edits the SKILL.md body as text — "
        "the editor is a textarea (filing picture 3: no new dependency)"
    )
    # The editor and the create form reach their doors.
    assert re.search(r"await updateSkill\(project, selected, draft, token\)", page), (
        "frontend/src/Skills.tsx no longer saves through the update door"
    )
    assert re.search(r"await createSkill\(project, newName, newContent, token\)", page), (
        "frontend/src/Skills.tsx no longer creates through the create door"
    )
    # After a save the row re-reads: the page's own query key, invalidated —
    # no second fetch path, no feed subscription (filing picture 8).
    assert re.search(r'queryKey: \["skills", project\]', page), (
        "frontend/src/Skills.tsx no longer queries under [\"skills\", project]"
    )
    assert re.search(r'invalidateQueries\(\{ queryKey: \["skills", project\] \}\)', page), (
        "frontend/src/Skills.tsx no longer re-reads after its own save"
    )


def test_the_page_renders_refusals_through_the_actions_shape() -> None:
    """Acceptance 3's source half: the page renders its write refusals through
    `describeRefusal` — the KBN-85 shape (`code — message · legal`) — exactly
    like the detail page's actions do, and `describeRefusal` itself still
    renders the named code, the message and the legal set unchanged (docs/06).
    The refusal rides `.board-error`, never a generic failure."""

    actions = code_only((FRONTEND / "src" / "actions.ts").read_text(encoding="utf-8"))
    assert re.search(r"describeRefusal", actions), (
        "frontend/src/actions.ts no longer renders describeRefusal"
    )
    assert re.search(r"\$\{error\.code\} — \$\{error\.message\}", actions), (
        "frontend/src/actions.ts's describeRefusal no longer renders "
        "code — message (the KBN-85 shape)"
    )
    assert re.search(r"legal: \$\{error\.legal\.join", actions), (
        "frontend/src/actions.ts's describeRefusal no longer renders the legal set"
    )
    page = code_only((FRONTEND / "src" / "Skills.tsx").read_text(encoding="utf-8"))
    assert re.search(r'import \{[^}]*describeRefusal[^}]*\} from "\./actions";', page), (
        "frontend/src/Skills.tsx no longer renders refusals through "
        "actions.ts's describeRefusal (acceptance 3)"
    )
    assert page.count("describeRefusal(writeError)") >= 2, (
        "frontend/src/Skills.tsx no longer renders both write catches "
        "through describeRefusal (acceptance 3)"
    )
    assert re.search(r'className="board-error"', page), (
        "frontend/src/Skills.tsx no longer renders the refusal on the "
        "board's error chrome"
    )


def test_the_field_set_is_built_once_in_the_service() -> None:
    """The body's recorded reading (docs/06's KBN-88 amendment): the five keys
    are built once — `skills.service.public_fields`, KBN-54's one-field-set
    rule — and both doors forward it: the MCP tool wraps the list in
    `{"skills": [...]}`, the REST sibling answers it bare, and neither
    transport builds its own view. A door that grew its own projection would
    fail this pin before it could drift the two bodies apart (the data legs
    pin the equality at runtime)."""

    service = (BACKEND / "modules" / "skills" / "service.py").read_text(encoding="utf-8")
    assert re.search(r"def public_fields\(row: SkillRow\) -> dict\[str, Any\]:", service), (
        "backend/kabanai/modules/skills/service.py no longer builds the field "
        "set once (public_fields)"
    )
    router = (BACKEND / "modules" / "skills" / "router.py").read_text(encoding="utf-8")
    assert "public_fields(row)" in router, (
        "the REST sibling no longer forwards the service's field set"
    )
    tools = (BACKEND / "mcp" / "tools.py").read_text(encoding="utf-8")
    assert "public_fields(row)" in tools, (
        "the MCP tool no longer forwards the service's field set"
    )


def test_the_skill_ask_builders_carry_exactly_the_models_fields() -> None:
    """The ask builders carry the doors' ask bodies exactly (the KBN-83/85
    pattern `tests/test_ui_actions.py` states): each builder's keys are the
    backend ask model's fields — set equality, so an invented key or a dropped
    one fails the pin, never the door's `extra="forbid"`."""

    actions = (FRONTEND / "src" / "actions.ts").read_text(encoding="utf-8")
    pairs = (
        ("skillCreateAsk", SkillCreateAsk),
        ("skillUpdateAsk", SkillUpdateAsk),
    )
    for fn, model in pairs:
        keys = _ask_literal_keys(actions, fn)
        fields = list(model.model_fields)
        assert sorted(keys) == sorted(fields), (
            f"{fn} carries {sorted(keys)}, the model {model.__name__} declares "
            f"{sorted(fields)}"
        )