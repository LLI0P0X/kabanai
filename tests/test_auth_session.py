"""KBN-96's proof shape: the login door, the session cookie and the password
verb, in the shape filing picture 7 names (this file is the one the acceptance
names).

The server-side legs, each one the card's acceptance asking for:

* the password verb stores a hash, never plaintext — read back through the
  module's own repo, the stamp self-describing under the named `auth.*`
  settings; no magic numbers, proven: the test moves the settings and the
  stamp moves;
* correct credentials mint the session cookie — its structural attributes
  pinned off the wire (`HttpOnly`, `Path=/`, `SameSite=lax`, no `Max-Age`) —
  and the cookie alone authenticates the page's doors, no bearer riding;
* every wrong credential answers `BAD_CREDENTIALS` with one message: no
  user-existence oracle, no leak of which half failed (the card's recorded
  reading); a cookie that presents nobody falls through to the bearer, and no
  credential at all is the bearer path's own refusal, unchanged;
* the cookie's reach is the memberships its actor holds (review round 1's
  finding, the owner's probe P9 walk): a member of one project's cookie is
  refused at the other project's doors, falls through to the bearer, and the
  bearer path's own answer — SCOPE_DENIED or the token's — rides;
* single-user mode runs exactly as today — no password set anywhere, the
  paste-bearer path untouched, the login door refusing the human who never
  set one;
* the MCP door answers a VALID session cookie as it answers any non-bearer —
  measured over the wire: the card's hard rule that a cookie never
  authenticates a board tool call;
* invitations: no verb and no route (the CLI's own verb table and the app's
  own OpenAPI paths — the route-pin precedent the UI cards use), the
  deferral named in the shaped docs;
* the auth keys are named settings — closed model, chain-wired, named in
  docs/09 — and the password write publishes its registered event, in the one
  transaction with the row, project-scoped, carrying neither hash nor plaintext.

The UI page leg follows KBN-81's pattern (tests/test_ui_skeleton.py): no JS
test framework is invented; the login page's vocabulary is pinned against the
backend's own — the route it calls exists in the app's OpenAPI, the ask's keys
are `LoginAsk`'s fields, the login fetch carries no bearer, and the paste path
KBN-81 recorded is still here. `npm --prefix frontend run build` (which runs
`tsc --noEmit`) is recorded as gate evidence in the debrief — the card's
VERIFICATION stays the four uv gates.
"""

import asyncio
import json
import re
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from kabanai.core.config import Auth, resolve_system_settings
from kabanai.core.db import readonly
from kabanai.core.passwords import verify_password
from kabanai.core.session import SESSION_COOKIE, session_cookie_value, verify_session
from kabanai.events.bus import feed
from kabanai.events.types import EVENT_OWNERS, EVENT_PAYLOADS
from kabanai.main import REFUSAL_STATUS, create_app
from kabanai.mcp import Door
from kabanai.modules.actors.repo import find_actor, find_human
from kabanai.modules.actors.router import LoginAsk
from kabanai.modules.projects.service import find_project
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = REPO_ROOT / "frontend"

#: The password the legs set and match — a test's own secret, never a board's.
SECRET = "correct horse battery staple"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def served() -> TestClient:
    """A TestClient over its own server instance, as `test_rest_transport` does:
    one test's door cannot be entered by another."""

    application, _door = create_app()
    return TestClient(application)


def code_only(text: str) -> str:
    """The source without comment lines: comments are where recorded readings
    live, and a pin must read code, not prose. The `tests/test_ui_skills.py`
    precedent."""

    return "\n".join(
        line for line in text.splitlines()
        if not line.strip().startswith(("//", "*", "/*"))
    )


@pytest.fixture
def fast_auth(monkeypatch) -> None:
    """The KDF at test speed: iterations are a named setting (docs/09), so the
    test moves the setting through the env layer the way an operator would —
    never a literal patched into the service."""

    monkeypatch.setenv("KABANAI_AUTH__HASH_ITERATIONS", "1000")


# ---------------------------------------------------------------------------
# The password verb: the row carries the hash only
# ---------------------------------------------------------------------------


def test_the_password_verb_stores_a_hash_and_never_the_plaintext(
    played, call, fast_auth
) -> None:
    """Picture 7's first server leg: the verb hashes before the write, and the
    row carries the hash only — read back through the module's own repo. The
    stamp is self-describing, so verification reads the parameters the hash was
    written with; the verb's answer names the actor and never the hash."""

    code, answer, err = call(
        ["human", "password", "nadia", "--project", "kaban", "--password", SECRET]
    )
    assert code == 0, err
    assert set(answer) == {"actor", "name"}, (
        "the verb's answer names the actor and the name it was given — never the hash"
    )
    assert answer["name"] == "nadia"
    assert SECRET not in json.dumps(answer), "the plaintext rode the answer"

    async def read_back() -> tuple[str, str | None]:
        async with readonly() as conn:
            actor = await find_actor(conn, "nadia")
            assert actor is not None, "the fixture walk did not create nadia"
            human = await find_human(conn, actor.id)
            assert human is not None, "nadia has no humans row"
            return actor.id, human.auth_hash

    actor_id, stored = asyncio.run(read_back())
    assert actor_id == str(answer["actor"])
    assert stored is not None and stored != "", "the humans row was not written"
    assert stored != SECRET and SECRET not in stored, (
        "the plaintext (or a part of it) is stored — the server holds no plaintext at any point"
    )
    family, algorithm, iterations, salt_hex, digest_hex = stored.split("$")
    assert (family, algorithm, iterations) == ("pbkdf2", "sha256", "1000"), (
        "the stamp does not carry the family, algorithm and iterations it was written with"
    )
    assert len(bytes.fromhex(salt_hex)) == 16, "the salt is not `auth.salt_bytes` wide"
    assert len(bytes.fromhex(digest_hex)) == 32, "the digest is not sha256 wide"
    assert verify_password(SECRET, stored), "the right password does not verify"
    assert not verify_password(SECRET + "!", stored), "a wrong password verifies"


def test_the_stamp_carries_the_configured_parameters(played, call, monkeypatch) -> None:
    """No magic numbers, proven: the stamp's iteration count and salt width are
    the settings' values, read at the call. Move the settings the way the docs/09
    chain moves them and the stamp moves with them."""

    monkeypatch.setenv("KABANAI_AUTH__HASH_ITERATIONS", "7")
    monkeypatch.setenv("KABANAI_AUTH__SALT_BYTES", "8")
    code, _answer, err = call(
        ["human", "password", "nadia", "--project", "kaban", "--password", SECRET]
    )
    assert code == 0, err

    async def stored_hash() -> str | None:
        async with readonly() as conn:
            actor = await find_actor(conn, "nadia")
            assert actor is not None, "the fixture walk did not create nadia"
            human = await find_human(conn, actor.id)
            assert human is not None, "nadia has no humans row"
            return human.auth_hash

    stored = asyncio.run(stored_hash())
    assert stored is not None
    parts = stored.split("$")
    assert parts[2] == "7", "the stamp's iterations are not `auth.hash_iterations`"
    assert len(bytes.fromhex(parts[3])) == 8, "the salt is not `auth.salt_bytes` wide"
    assert verify_password(SECRET, stored), (
        "a hash written under moved settings does not verify under them"
    )


# ---------------------------------------------------------------------------
# The login door: the cookie mints, the UI authenticates, the refusal never leaks
# ---------------------------------------------------------------------------


def test_correct_credentials_mint_the_cookie_and_it_authenticates_the_ui(
    played, call, fast_auth
) -> None:
    """The door's success answer is the session cookie — its structural
    attributes pinned off the wire — and the cookie alone (no `Authorization`
    header riding) authenticates the page's doors: the board read and the
    audit feed, two of the routes the page calls (docs/08 Auth, KBN-96)."""

    code, answer, err = call(
        ["human", "password", "nadia", "--project", "kaban", "--password", SECRET]
    )
    assert code == 0, err
    actor_id = str(answer["actor"])

    with served() as client:
        login = client.post("/auth/login", json={"name": "nadia", "password": SECRET})
        assert login.status_code == 200
        assert login.json() == {"actor_id": actor_id, "name": "nadia"}, (
            "the answer is the actor the cookie carries — and nothing else"
        )

        header = login.headers["set-cookie"]
        name_value, *attributes = [part.strip() for part in header.split(";")]
        assert name_value.startswith(f"{SESSION_COOKIE}=")
        # The structural attributes, docs/08 Auth as shaped by KBN-96.
        assert "HttpOnly" in attributes, "the page's scripts must never read the cookie"
        assert "Path=/" in attributes, "the cookie must ride every route"
        assert "SameSite=lax" in attributes, "a cross-site POST must carry no cookie"
        assert not any(part.lower().startswith("max-age") for part in attributes), (
            "a session cookie dies with the browser: no Max-Age"
        )

        # The jar now carries the cookie and nothing else — no Authorization
        # header rides these requests; the cookie alone authenticates.
        cards = client.get("/projects/kaban/cards")
        assert cards.status_code == 200
        assert [row["key"] for row in cards.json()] == ["KBN-1"]
        events = client.get("/projects/kaban/events")
        assert events.status_code == 200


def test_every_wrong_credential_answers_one_code_and_names_no_half(
    played, call, fast_auth
) -> None:
    """The card's recorded reading: one code for every failure and no leak of
    which half failed — a refusal that differed per failure (or per name) would
    be a user-existence oracle. Beside it: a cookie that presents nobody falls
    through to the bearer, and no credential at all is the bearer path's own
    refusal, unchanged."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    code, _answer, err = call(
        ["human", "password", "nadia", "--project", "kaban", "--password", SECRET]
    )
    assert code == 0, err
    code, _answer, err = call(["agent", "add", "worker", "--project", "kaban", "--level", "1"])
    assert code == 0, err

    with served() as client:
        answers = []
        for name, password in (
            ("nadia", SECRET + "x"),  # a real human, the wrong password
            ("nosuchname", SECRET),  # no such actor at all
            ("worker", SECRET),  # an agent: agents carry no login
            ("llipox", SECRET),  # a human with no password set
        ):
            refused = client.post("/auth/login", json={"name": name, "password": password})
            assert refused.status_code == REFUSAL_STATUS
            assert refused.headers.get("set-cookie") is None, (
                "a refused login minted a cookie"
            )
            body = refused.json()
            assert set(body) == {"error"}
            answers.append(body["error"])
        assert {error["code"] for error in answers} == {"BAD_CREDENTIALS"}, (
            "docs/06 names one code for the login door's refusal"
        )
        assert len({error["message"] for error in answers}) == 1, (
            "a refusal that differed per failure would say which half failed — or which names exist"
        )

        # No credential at all is the bearer path's own refusal: the header is
        # optional on the page's doors because the cookie can carry the auth,
        # not because a bare request is answered.
        empty = client.get("/projects/kaban/cards")
        assert empty.status_code == REFUSAL_STATUS
        assert empty.json()["error"]["code"] == "UNKNOWN_TOKEN"

        # A cookie that presents nobody falls through to the bearer: the paste
        # path keeps working beside a bad cookie (docs/08 Auth, KBN-96).
        fall = client.get(
            "/projects/kaban/cards",
            headers={
                "Cookie": f"{SESSION_COOKIE}=garbage.value",
                **bearer(tokens["kaban"]),
            },
        )
        assert fall.status_code == 200


def test_single_user_mode_runs_exactly_as_today(played) -> None:
    """The card's hard rule: a deployment with no password set runs exactly as
    it did — the paste-bearer path untouched on the page's doors, and the
    login door refusing the human who never set one (no password exists to
    match). Nothing here hashes: the refusal reads the row and stops."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    with served() as client:
        cards = client.get("/projects/kaban/cards", headers=bearer(tokens["kaban"]))
        assert cards.status_code == 200
        agents = client.get("/projects/kaban/agents", headers=bearer(tokens["kaban"]))
        assert agents.status_code == 200

        refused = client.post("/auth/login", json={"name": "nadia", "password": "anything"})
        assert refused.status_code == REFUSAL_STATUS
        assert refused.json()["error"]["code"] == "BAD_CREDENTIALS"
        assert refused.headers.get("set-cookie") is None


def test_a_cookie_is_refused_at_a_project_its_actor_does_not_belong_to(
    played, call, fast_auth
) -> None:
    """Review round 1's finding, pinned (the owner's probe P9 walk): the
    bearer path answers SCOPE_DENIED for a token that does not reach the
    project (docs/06), so the cookie's reach is the memberships its actor
    holds — a cookie wider than any bearer the board can mint contradicts the
    model (docs/05 per-project membership). Nadia is a member of kaban only:
    her valid cookie is refused at kild's doors, the fall-through rule is
    unchanged (cookie first, bearer after), and the same cookie still
    authenticates her own project."""

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    code, _answer, err = call(
        ["human", "password", "nadia", "--project", "kaban", "--password", SECRET]
    )
    assert code == 0, err

    with served() as client:
        login = client.post("/auth/login", json={"name": "nadia", "password": SECRET})
        assert login.status_code == 200

        # Her own project: the cookie authenticates, reads and all.
        own = client.get("/projects/kaban/cards")
        assert own.status_code == 200

        # The other project's doors — every one the probe walked: refused.
        # No bearer rode these requests, so the bearer path's own refusal for
        # no credential answers (the cookie presented nobody for kild).
        for path in (
            "/projects/kild/cards",
            "/projects/kild/events",
            "/projects/kild/agents",
            "/projects/kild/costs",
        ):
            refused = client.get(path)
            assert refused.status_code == REFUSAL_STATUS, (
                f"{path} answered the cross-project cookie — the cookie's reach "
                "is wider than any bearer the board can mint"
            )
            assert refused.json()["error"]["code"] == "UNKNOWN_TOKEN"

        # A write door too: the review measured the flag landing on another
        # project's card. It is refused now, and the card is untouched.
        before = client.get("/cards/KLD-1", headers=bearer(tokens["kild"])).json()
        flag = client.post("/cards/KLD-1/flag", json={"set": {"needs_human": True}})
        assert flag.status_code == REFUSAL_STATUS, (
            "the cross-project flag write landed — the review's measured write"
        )
        after = client.get("/cards/KLD-1", headers=bearer(tokens["kild"])).json()
        assert after == before, "the refused flag write changed the card"

        # The fall-through rule unchanged: a cookie that presents nobody for
        # this project leaves the bearer its own answer — pavel's kild token
        # authenticates beside nadia's kaban cookie.
        mixed = client.get("/projects/kild/cards", headers=bearer(tokens["kild"]))
        assert mixed.status_code == 200

        # And the bearer path's own cross-project refusal, unchanged: a kaban
        # token at kild's door is SCOPE_DENIED whether or not a cookie rides.
        denied = client.get("/projects/kild/cards", headers=bearer(tokens["kaban"]))
        assert denied.status_code == REFUSAL_STATUS
        assert denied.json()["error"]["code"] == "SCOPE_DENIED"


# ---------------------------------------------------------------------------
# The MCP door: measured unchanged, over the wire
# ---------------------------------------------------------------------------


async def test_the_door_answers_a_valid_session_cookie_as_it_answers_any_non_bearer(
    played,
) -> None:
    """The card's hard rule measured over the wire: a session cookie NEVER
    authenticates a board tool call. The cookie here is valid — it verifies to
    a real actor — and the door still answers it as a non-bearer, because the
    verifier reads the `Authorization` header and nothing else (docs/06 M5
    amendment: the MCP door stays bearer-only)."""

    async with readonly() as conn:
        who = await find_actor(conn, "llipox")
    assert who is not None, "the fixture walk did not create llipox"
    cookie = session_cookie_value(who.id)
    assert verify_session(cookie) == who.id, (
        "the probe cookie must be valid for this leg to mean anything"
    )

    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        cookies={SESSION_COOKIE: cookie},
    )
    async with door.manager.run():
        # The door's own answer, before any JSON-RPC body is parsed: a cookie
        # is not a bearer, so this is the same 401 an invalid bearer draws.
        answer = await http.post(
            f"{origin}{door.path}",
            json={"jsonrpc": "2.0", "id": "probe-1", "method": "probe"},
            headers={"Accept": "application/json"},
        )
        assert answer.status_code == 401, (
            "the door answered a session cookie with something other than 401"
        )
        assert "invalid_token" in answer.text, "the door invented its own refusal body"

        # And what a real client makes of that 401: an MCPError nested in its
        # own TaskGroups (recipe §4), so `except*` is what reads it — and no
        # tool body, so the whoami handler never ran.
        reached: list[object] = []
        try:
            async with Client(
                streamable_http_client(f"{origin}{door.path}", http_client=http),
                raise_exceptions=True,
            ) as client:
                reached = [(await client.call_tool("whoami", {})).structured_content]
        except* MCPError:
            pass
        assert reached == [], "a session cookie reached the whoami handler"


# ---------------------------------------------------------------------------
# The deferral and the settings: invitations absent, keys named
# ---------------------------------------------------------------------------


def test_invitations_are_absent_and_the_deferral_stands() -> None:
    """docs/10's M5 defers invitations until needed: no verb, no route — the
    route-pin precedent the UI cards use (the CLI's own verb table, the app's
    own OpenAPI paths), and the shaped docs naming the deferral."""

    from kabanai import cli as cli_module

    assert not any("invit" in group.lower() for group in cli_module.GROUPS)
    assert not any("invit" in verb.lower() for _group, verb in cli_module.VERBS)
    source = (REPO_ROOT / "backend" / "kabanai" / "cli.py").read_text(encoding="utf-8")
    assert "invit" not in source.lower(), (
        "an invitation trace grew into the CLI — the deferral is docs/10's, not a card's"
    )

    application, _door = create_app()
    paths = application.openapi()["paths"]
    assert not any("invit" in path for path in paths), (
        "an invitation route exists — invitations stay deferred (docs/10 M5)"
    )

    shaped = (REPO_ROOT / "docs" / "08-web-ui.md").read_text(encoding="utf-8")
    assert "invit" in shaped.lower(), (
        "the shaped Auth section must name the deferral (picture 8)"
    )


def test_the_auth_keys_are_named_settings_and_docs09_names_them(tmp_path, monkeypatch) -> None:
    """No magic numbers: the KDF's parameters and the signing key are named
    settings in the closed model (docs/09 server-scoped), they ride the chain,
    and docs/09 names every one. The defaults leg hashes nothing — it reads the
    model, with the file layer pointed at a path that does not exist, so the
    assertions are the defaults themselves."""

    absent = str(tmp_path / "absent.toml")
    defaults = resolve_system_settings(path=absent).auth
    assert defaults.hash_algorithm == "sha256"
    assert defaults.hash_iterations == 600000
    assert defaults.salt_bytes == 16
    assert defaults.session_secret is None, "unset is the generated-at-startup reading"

    # The model is closed: an unknown auth key fails loudly, never ignored.
    with pytest.raises(ValidationError):
        Auth.model_validate({"hash_iterations": 1, "iterations": 2})

    # The env layer of the chain (docs/09) moves the values.
    monkeypatch.setenv("KABANAI_AUTH__HASH_ITERATIONS", "42")
    assert resolve_system_settings(path=absent).auth.hash_iterations == 42

    doc = (REPO_ROOT / "docs" / "09-architecture.md").read_text(encoding="utf-8")
    for key in (
        "auth.hash_algorithm",
        "auth.hash_iterations",
        "auth.salt_bytes",
        "auth.session_secret",
    ):
        assert key in doc, f"docs/09 no longer names {key}"


# ---------------------------------------------------------------------------
# One write path: the event is the feed copy of the fact
# ---------------------------------------------------------------------------


def test_the_password_write_publishes_its_registered_event(played, call, fast_auth) -> None:
    """One write path, one transaction: the row (pinned above) and the feed
    copy land together. The type is registered first — owner `actors`, the
    payload shape carrying neither the hash nor the plaintext — and every event
    row is project-scoped (docs/03-notes: the humans row is global, the act
    happened inside a project)."""

    assert EVENT_OWNERS["actor.password_set"] == "actors"
    assert "actor.password_set" in EVENT_PAYLOADS

    code, answer, err = call(
        ["human", "password", "nadia", "--project", "kaban", "--password", SECRET]
    )
    assert code == 0, err

    async def rows() -> tuple[str, list]:
        async with readonly() as conn:
            project = await find_project(conn, "kaban")
            return project.id, await feed(
                conn, project_id=project.id, type_in={"actor.password_set"}
            )

    project_id, events = asyncio.run(rows())
    assert len(events) == 1, "one password write, one feed row"
    row = events[0]
    assert row.type == "actor.password_set"
    assert row.project_id == project_id
    assert row.actor_id == str(answer["actor"])
    assert set(row.payload) == {"actor_id"}, (
        "the payload carries the actor only — never the hash, never the plaintext"
    )
    assert SECRET not in json.dumps(row.payload)


# ---------------------------------------------------------------------------
# The UI page leg: KBN-81's pattern, the vocabulary pinned against the backend
# ---------------------------------------------------------------------------


def test_the_login_pages_vocabulary_is_the_backends_own() -> None:
    """No JS test framework is invented (KBN-81's pattern): the login page's
    vocabulary is pinned against the backend's own — the route it calls exists
    in the app's OpenAPI, the ask's keys are `LoginAsk`'s fields, the login
    fetch carries no bearer (it is the door that mints the cookie) and a
    refusal rides `refusalFrom` unchanged — and the paste path KBN-81 recorded
    is still here, the single-user mode's way in untouched."""

    actions = (FRONTEND / "src" / "actions.ts").read_text(encoding="utf-8")
    app_source = code_only((FRONTEND / "src" / "App.tsx").read_text(encoding="utf-8"))
    api = (FRONTEND / "src" / "api.ts").read_text(encoding="utf-8")
    feed_module = (FRONTEND / "src" / "feed.ts").read_text(encoding="utf-8")

    application, _door = create_app()
    paths = application.openapi()["paths"]
    assert "/auth/login" in paths, "the login door the page calls is not the app's route"
    assert re.search(r'fetch\("/auth/login"', actions), (
        "actions.ts no longer calls the login door"
    )

    # The ask's shape is the backend's own: LoginAskBody's keys are LoginAsk's
    # fields, and the body is built `satisfies` them.
    block = re.search(r"export interface LoginAskBody \{(.*?)\}", actions, re.DOTALL)
    assert block is not None, "actions.ts no longer declares LoginAskBody"
    keys = set(re.findall(r"^\s*(\w+):", block.group(1), re.MULTILINE))
    assert keys == set(LoginAsk.model_fields), (
        "the page's ask drifted from the backend's LoginAsk"
    )
    assert re.search(
        r"body: JSON\.stringify\(\{ name, password \} satisfies LoginAskBody\)", actions
    ), "the login body is no longer the ask's shape"

    # The login fetch carries no Authorization header — it is the door that
    # mints the cookie — and a wrong answer is the refusal, never a generic failure.
    login_fn = re.search(r"export async function login\(.*?\n\}", actions, re.DOTALL)
    assert login_fn is not None, "actions.ts no longer exports login()"
    assert "Authorization" not in login_fn.group(0), (
        "the login fetch grew an Authorization header — the door mints the cookie"
    )
    assert re.search(r"throw await refusalFrom\(response\)", login_fn.group(0)), (
        "a refused login must ride the refusal through, code and all"
    )

    # The prompt screen carries both ways in: the gate opens on session or
    # token, the login form goes through the action layer (the page holds no
    # door of its own), and the refusal shows the service's named code.
    assert re.search(r'token === "" && !session', app_source), (
        "the gate no longer opens on a session or a pasted token"
    )
    assert re.search(r'import \{ describeRefusal, login \} from "\./actions";', app_source)
    assert re.search(r"await login\(name\.trim\(\), password\)", app_source), (
        "the login form no longer calls the action layer's login"
    )
    assert re.search(r"describeRefusal\(err\)", app_source), (
        "a refused login must show the service's named code"
    )
    # The paste path KBN-81 recorded is untouched: the bearer stays in this
    # browser's storage under the same key.
    assert re.search(r"localStorage\.getItem\(TOKEN_KEY\)", app_source)
    assert re.search(r"localStorage\.setItem\(TOKEN_KEY, value\)", app_source)
    assert re.search(r"onToken\(tokenValue\.trim\(\)\)", app_source), (
        "the paste form no longer hands the token to the board"
    )

    # Session mode sends no bearer: the header helper omits it for an empty
    # token, and the feed rides it like every other read.
    assert re.search(r"export function authHeaders\(token: string\)", api)
    assert re.search(
        r"token === \"\" \? \{\} : \{ Authorization: `Bearer \$\{token\}` \}", api
    ), "authHeaders no longer omits the header for an empty token"
    assert re.search(r"authHeaders\(options\.token\)", feed_module), (
        "the feed no longer rides the header helper — session mode would send a stale bearer"
    )
