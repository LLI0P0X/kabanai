"""KBN-44: the terminal answers `whoami` with the service answer, not its own view.

docs/06 declares `whoami` as the one answer `actors.service.present` gives, and both
programmatic doors already called it — the MCP tool (`tests/test_mcp_door.py` compares
its wire body to the service call byte-for-byte) and REST's `GET /whoami`. The terminal
answered nothing of the kind: `attempt current` is a lease lookup, not an identity
lookup, so it cannot say the **level** a claim will be gated against, the **domains**
that narrow `next_task`, or the **role** that decides whether a `move_stage` is legal.
An actor holding only verbs had no way to ask which bearer it was, at the one door a
human actually types at.

The verb is `kabanai token whoami --token <bearer>`, and the proofs this file holds:

* **the CLI body equals the door body for the SAME bearer** — never compared to a
  literal here; the literal would let both transports drift together and stay green,
  while `test_mcp_door.py` already pins the door to the service, so transitivity does
  the work;
* **the CLI body is the service presentation itself** — the strongest form of the
  same-service claim: call `actors.service.present` directly on the board file and
  compare. A CLI that assembled its own view would differ somewhere;
* **the body carries exactly the fields docs/06's shape names** — `id, kind, name,
  scopes, projects[] {id, role, level, domains}, leases[] {attempt, card_id,
  lease_expires_at}` — no CLI-only field appears and none of the shape is dropped;
* **a live lease from a real claim** answers with its attempt id and expiry — that is
  the pain the card names, and a lookup shaped like `attempt current` would not have
  it;
* **a human bearer answers `level: null` at both doors**;
* **the read writes nothing** — the events feed is unchanged across the call;
* **refusals come from `authenticate` unchanged** — an unknown or expired bearer is
  `UNKNOWN_TOKEN` with exit 1, on stderr, with nothing on stdout; never an empty
  body, never a partial identity.

The presentation is **bearer-keyed, not name-keyed**: an actor can hold several
tokens with different scopes, so `scopes`, `projects[]` and `level` are facts about
the bearer that was typed, and no verb may pick a token or union scopes across them.

A test that drives the CLI stays synchronous — the CLI runs its own event loop, so the
wire work is reached through `asyncio.run` around a helper (tests/test_branch_ledger_read.py).
"""

import asyncio
import json

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.mcp import Door
from kabanai.modules.actors.service import present
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The top-level fields docs/06's `whoami` row names, exactly.
SHAPE = {"id", "kind", "name", "scopes", "projects", "leases"}
#: The per-project fields that row names, exactly.
PROJECT_FIELDS = {"id", "role", "level", "domains"}
#: The per-lease fields that row names, exactly.
LEASE_FIELDS = {"attempt", "card_id", "lease_expires_at"}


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


def _service_presentation(token: str) -> dict:
    """`actors.service.present` itself, against this test's board file."""

    async def read() -> dict:
        async with readonly() as conn:
            return await present(conn, presentation=token)

    return asyncio.run(read())


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before a claim is legal (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _terminal(call, token: str) -> dict:
    """`kabanai token whoami --token <bearer>`: exit 0 and its body, or a hard fail."""

    code, body, err = call(["token", "whoami", "--token", token])
    assert code == 0, f"the terminal refused its own whoami: {err}"
    return body


def test_the_terminal_and_the_door_answer_one_body_for_one_bearer(played, call) -> None:
    """The same bearer, the same body, at both doors — with a live lease underneath.

    The lease comes from a **real claim** through the MCP door, because the leases
    list is the half of the answer an identity lookup would fake: it has to carry the
    attempt id and the expiry of the lease that claim actually opened. Then the two
    door bodies are compared to each other, never to a literal written here, and the
    fields docs/06 names are checked in the CLI's own answer: id, kind, name, the
    scope strings, the per-project role, level and domains, and the lease.
    """

    _to_ready(call, "KBN-1")
    worker = _agent(call, "whoami-terminal", 2)
    lease = _call(worker, "claim_task", {"card_key": "KBN-1"})
    assert lease.get("stage") == "in_progress", f"the card could not be claimed: {lease}"

    door = _call(worker, "whoami", {})
    terminal = _terminal(call, worker)
    assert terminal == door, (
        "the terminal and the door do not answer one bearer alike, so they are not "
        f"one presentation: door={door} terminal={terminal}"
    )

    for field in SHAPE:
        assert field in terminal, f"docs/06's shape names {field}, the terminal dropped it"
    assert terminal["id"] and terminal["kind"] == "agent" and terminal["name"] == (
        "whoami-terminal"
    ), f"the identity half of the answer is not the actor the bearer maps to: {terminal}"
    assert terminal["scopes"] and all(
        str(scope).startswith("project:") for scope in terminal["scopes"]
    ), f"the bearer's own scope strings are missing: {terminal['scopes']}"

    kaban = [
        entry
        for entry in terminal["projects"]
        if f"project:{entry['id']}" in [str(scope) for scope in terminal["scopes"]]
    ]
    assert len(kaban) == 1 and set(kaban[0]) == PROJECT_FIELDS, (
        f"the per-project half is not one entry with docs/06's fields: {terminal['projects']}"
    )
    assert kaban[0]["level"] == 2, "the level a claim will be gated against is not the answer"
    assert kaban[0]["role"] == "member", "the role that gates a move_stage is not the answer"
    assert kaban[0]["domains"] == [], f"the agent's own domains went missing: {kaban[0]}"

    assert len(terminal["leases"]) == 1, (
        f"a live claim is a live lease, and the answer does not say so: {terminal['leases']}"
    )
    entry = terminal["leases"][0]
    assert set(entry) == LEASE_FIELDS, f"a lease entry is not docs/06's entry: {entry}"
    assert entry["attempt"] == lease["attempt"], (
        f"the lease shown is not the attempt the claim opened: {entry} vs {lease}"
    )
    assert entry["lease_expires_at"] == lease["lease_expires_at"], (
        f"the lease expiry the claim handed out is not the one answered back: {entry}"
    )
    assert entry["card_id"], "the lease entry lost the card it holds"


def test_the_terminal_answer_is_the_service_presentation_itself(played, call) -> None:
    """Same-service-answer: forward `present`, or fail — no hand-assembled view survives.

    The door comparison above pins CLI to MCP; this one pins CLI straight to
    `actors.service.present` called on the same board file with the same bearer, which
    is the service the docs row names. The MCP body was already pinned to this call by
    `test_mcp_door.py`, so byte-equality here is the CLI half of the transitive chain:
    door == service, terminal == service, therefore all three are one answer.
    """

    worker = _agent(call, "whoami-service", 1)
    over_service = _service_presentation(worker)
    terminal = _terminal(call, worker)
    assert terminal == over_service, (
        "the terminal assembled its own view of the actor instead of forwarding the "
        f"presentation: service={over_service} terminal={terminal}"
    )
    assert _call(worker, "whoami", {}) == terminal, "the service and the door drifted apart"


def test_the_answer_carries_exactly_the_fields_the_docs_shape_names(played, call) -> None:
    """No CLI-only field rides along, and nothing in the shape is silently dropped.

    Set equality against the docs shape, at every level the row spells out — top,
    `projects[]`, `leases[]` — with a live lease present so the nested lease shape is
    checked against a real row rather than an empty list. The CLI forwards `present`
    untouched, so `present` itself must sit inside the declared shape; if the service
    ever grows a field the docs do not name, this test makes that a docs decision and
    not a transport accident.
    """

    _to_ready(call, "KBN-1")
    worker = _agent(call, "whoami-shape", 1)
    lease = _call(worker, "claim_task", {"card_key": "KBN-1"})
    assert lease.get("stage") == "in_progress", f"the card could not be claimed: {lease}"

    answer = _terminal(call, worker)
    assert set(answer) == SHAPE, (
        f"the answer is not exactly the fields docs/06 declares: extra="
        f"{set(answer) - SHAPE} missing={SHAPE - set(answer)}"
    )
    for entry in answer["projects"]:
        assert set(entry) == PROJECT_FIELDS, f"a projects entry is not the declared entry: {entry}"
    for entry in answer["leases"]:
        assert set(entry) == LEASE_FIELDS, f"a leases entry is not the declared entry: {entry}"
    assert answer["leases"], "a live lease was dropped, so the leases shape went unchecked"


def test_a_human_bearer_answers_level_null_at_both_doors(played, call) -> None:
    """docs/06: `level` is null for a human — the terminal does not invent one.

    A human's `project_members.level` is NULL by the model (docs/05: levels gate
    agents, roles gate humans), and the presentation reads it through. The human token
    from the `played` fixture presents its owner at both doors: same body at both,
    `level: null` on the project entry at each, and the role — the half a human *does*
    carry — answered instead.
    """

    human = str(played["tokens"]["kaban"])
    door = _call(human, "whoami", {})
    terminal = _terminal(call, human)
    assert terminal == door, f"the doors answer the human differently: {door} vs {terminal}"
    assert terminal["kind"] == "human"
    assert len(terminal["projects"]) == 1, (
        f"the human token reaches exactly its issuing project: {terminal['projects']}"
    )
    for answer in (door, terminal):
        entry = answer["projects"][0]
        assert entry["level"] is None, (
            f"a human was presented with a level the model does not hold: {entry}"
        )
    assert terminal["projects"][0]["role"] == "owner", (
        f"the role the human does carry went missing: {terminal['projects'][0]}"
    )


def test_the_read_writes_nothing(played, call) -> None:
    """An identity read mutates no board state: the feed is one row, unchanged.

    Every mutation on this board writes an `events` row in its own transaction, so an
    unchanged feed across the call — CLI and door, each run twice — is the proof the
    verb is a read, not a side-effecting login. The feed is queried with no limit, and
    required to be non-empty first, so equality cannot be the vacuous equality of two
    empty lists.
    """

    worker = _agent(call, "whoami-reader", 1)
    before_code, before, err = call(["events", "show", "--project", "kaban"])
    assert before_code == 0 and before, f"the fixture board carries no feed to compare: {err}"
    for _ in range(2):
        _terminal(call, worker)
        _terminal(call, str(played["tokens"]["kaban"]))
        _call(worker, "whoami", {})
    after_code, after, err = call(["events", "show", "--project", "kaban"])
    assert after_code == 0, f"the feed query refused after the reads: {err}"
    assert after == before, (
        "a whoami wrote board state: "
        f"new rows={[row['id'] for row in after if row not in before]}"
    )


def test_a_bearer_the_service_cannot_use_refuses_at_the_terminal(
    played, call, refusal_code
) -> None:
    """`UNKNOWN_TOKEN`, exit 1, nothing on stdout — `authenticate`, unchanged.

    docs/06's row refuses an unknown, revoked or expired bearer by name; the terminal
    must not soften that into an empty identity. Unknown and expired are both driven
    here: a bearer the store has no row for, and one `authenticate` finds but will not
    use. Both print the refusal on stderr with the code the caller can act on, and the
    stdout stays empty — no partial identity, no empty success body.
    """

    code, body, err = call(["token", "whoami", "--token", "not-a-bearer-at-all"])
    assert code == 1, f"the terminal exited clean on a bearer nobody can use: {body}"
    assert refusal_code(err) == "UNKNOWN_TOKEN", f"the refusal carried another code: {err}"
    assert body == {}, f"the terminal printed a body beside the refusal: {body}"
    assert "not-a-bearer-at-all" not in json.dumps(body), "the stdout carried a partial answer"

    code, minted, err = call(
        ["token", "issue", "--project", "kaban", "--actor", "llipox", "--expires-min", "-5"]
    )
    assert code == 0, f"the board refused to mint the expired token: {err}"
    code, body, err = call(["token", "whoami", "--token", str(minted["token"])])
    assert code == 1, f"an expired bearer was presented anyway: {body}"
    assert refusal_code(err) == "UNKNOWN_TOKEN", f"the expired refusal carried another code: {err}"
    assert body == {}, f"the expired refusal printed a body on stdout: {body}"

    human = str(played["tokens"]["kaban"])
    assert _terminal(call, human), "the refusal above must not spill onto a usable bearer"
