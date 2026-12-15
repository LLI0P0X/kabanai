"""KBN-74: the child card, minted through the tool and read back through verbs.

`create_subtask` left the declared-boundary list with this card (the KBN-73
`record_review` move is the pattern): the tool answers with a card, and the
rules are `cards.service.create_subtask`'s — the door holds none. One test
group per acceptance item, every walk end to end through the wire and back
through the board's own reads:

* **child-card-minted** — the tool answers a new key in the parent's project
  at the stage docs/06's row names (a `refinement` parent → `ready`), the
  child carries a `parent` link to the parent, the `card.created` and
  `card.linked` rows are in the feed, and the answer is no longer
  `NOT_IMPLEMENTED`; an unknown parent is named `UNKNOWN_CARD`, because a
  built tool resolves the names a boundary never read;
* **caps-still-apply** — a child over `limits.title_chars`, over
  `limits.description_words` or over `limits.card_payload_tokens` (measured
  on the card as it would read, via one long `acceptance` item) is refused
  `BUDGET` naming the subject, writes no row and consumes no card number:
  the next accepted child gets the number the refused one did not earn
  (the KBN-48 rule, now on the new door); the badly shaped `acceptance`
  item answers the same body the terminal's `card add` answers;
* **eligibility-unchanged** — the `parent` link is not a blocking source:
  the child is claimable (a second claimant is `ALREADY_CLAIMED` naming the
  holder by name) and picked by `next_task`, while blocking stays derived
  from open `blocked_by` rows alone (02-rules);
* **the-level-gate-is-server-side** — an L1 caller is refused `LEVEL_REQUIRED`
  by the board's own level check, the door body and the service body being
  the same body, and the refusal writes nothing;
* the two recorded readings — a parent outside `refinement` shapes a
  `refinement` child (the rule KBN-74 added where docs/06 stated one
  example), and the child starts with **clean `labels`**: inheriting the
  parent's would hand it rules nobody asked for it (`risky`'s human review,
  `spike`'s branch exemption), so a parent wearing both mints a child
  wearing none.

The caps come from the settings model (`ProjectSettings()`), the pattern
tests/test_budget_caps.py names: a test that hard-coded 80 would report a
cap these tests could not reproduce. The CLI walk stays synchronous and
reaches the wire through `asyncio.run` around a helper (tests/test_mcp_tools.py
the pattern).
"""

import asyncio
import json

import httpx2
from kabanai.core.config import ProjectSettings, resolve_system_settings
from kabanai.core.db import transaction
from kabanai.core.errors import Rejected, refusal
from kabanai.core.limits import FALLBACK_CHARS_PER_TOKEN
from kabanai.mcp import Door
from kabanai.modules.actors.service import actor as actor_of
from kabanai.modules.cards.repo import links_of
from kabanai.modules.cards.service import create_subtask as mint_subtask
from kabanai.modules.cards.service import find_card
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The defaults every board starts from — the caps the refusals quote.
CAPS = ProjectSettings()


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


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _refiner(call) -> str:
    """The L2 token the row's level gate lets through: minting a child is refining."""

    return _agent(call, "refiner", CAPS.stage.refinement)


def _move(call, key: str, to: str) -> None:
    """One human stage move, the way the fixture walks move cards."""

    code, _body, err = call(
        ["card", "move", key, "--to", to, "--actor", "llipox", "--reason", "the walk needs it"]
    )
    assert code == 0, f"the board refused a legal move: {err}"


def _rows(call) -> list:
    """This project's cards, through the board's own read."""

    code, body, err = call(["card", "list", "--project", "kaban"])
    assert code == 0, f"the board refused its own card list: {err}"
    return list(body)


def _feed(call) -> list:
    """This project's feed, through the board's own read."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    return list(rows)


def _next_key(rows: list) -> str:
    """The key the next accepted create of this project owes (docs/03 numbering)."""

    highest = max(int(str(row["key"]).rsplit("-", 1)[1]) for row in rows)
    return f"KBN-{highest + 1}"


def _child(token: str, parent: str = "KBN-1", **columns: object) -> dict:
    """One `create_subtask` call over the wire with the row's typed arguments."""

    arguments: dict = {
        "parent_key": parent,
        "title_en": "a child card the refiner shaped",
        "description_en": "prose the docs/06 row types, within every cap",
        "priority": 2,
        "domain": "code",
    }
    arguments.update(columns)
    return _call(token, "create_subtask", arguments)


def _raw(token: str, key: str) -> dict:
    """The exact row, JSON columns parsed — the door's `get_card_raw`, uncapped."""

    answer = _call(token, "get_card_raw", {"card_key": key})
    assert "error" not in answer, f"the door refused to read the card back: {answer}"
    return answer


def _service_error(
    parent: str,
    actor_name: str,
    *,
    title: str,
    description: str = "",
    priority: int = 2,
    domain: str = "code",
) -> dict:
    """The refusal body `cards.service.create_subtask` answers, rendered by the
    board's own renderer — the comparison that says the gate is the service's."""

    async def run() -> dict:
        async with transaction() as conn:
            who = (await actor_of(conn, actor_name)).id
            try:
                row = await mint_subtask(
                    conn,
                    parent_ref=parent,
                    actor_id=who,
                    title=title,
                    description=description,
                    priority=priority,
                    domain=domain,
                )
            except Rejected as exc:
                return dict(refusal(exc)["error"])
            raise AssertionError(f"the service minted the child: {row.key}")

    return asyncio.run(run())


def test_the_tool_mints_the_child_the_row_names(played, call) -> None:
    """`child-card-minted`: a key in the parent's project, at the stage the row names.

    The parent stands in `refinement`, so docs/06's stated case is the one
    walked: the child answers `ready`, carries a `parent` link from itself to
    the parent, and the feed holds the `card.created` and `card.linked` rows
    of the one transaction. The answer is a key — the `NOT_IMPLEMENTED` the
    boundary gave is spent.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    _move(call, "KBN-1", "refinement")
    refiner = _refiner(call)
    owed = _next_key(_rows(call))

    answer = _child(refiner, acceptance=[{"id": "a1", "text": "it renders", "verify": "test"}])
    assert "error" not in answer, f"the built tool still answers a refusal: {answer}"
    assert answer == {"key": owed, "stage": "ready"}, f"the child is not the row's answer: {answer}"

    child, parent = _raw(refiner, owed), _raw(tokens["kaban"], "KBN-1")
    assert child["stage"] == "ready", child["stage"]
    assert child["project_id"] == parent["project_id"], "the child left the parent's project"
    parent_link = {"from_card": child["id"], "to_card": parent["id"], "type": "parent"}
    assert parent_link in child["links"], (
        f"the child carries no parent link to the parent: {child['links']}"
    )
    assert child["acceptance"] == [{"id": "a1", "text": "it renders", "verify": "test"}]

    feed = _feed(call)
    created = [
        row for row in feed if row["type"] == "card.created" and row["card_id"] == child["id"]
    ]
    linked = [
        row
        for row in feed
        if row["type"] == "card.linked"
        and row["card_id"] == child["id"]
        and row["payload"].get("type") == "parent"
    ]
    assert len(created) == 1 and created[0]["payload"]["key"] == owed, "no `card.created` row"
    assert len(linked) == 1 and linked[0]["payload"]["to_card"] == parent["id"], (
        "no `card.linked` row of type parent"
    )
    assert owed in [row["key"] for row in _rows(call)], "the child is not in the project's list"


def test_an_unknown_parent_is_named_not_guessed(played, call) -> None:
    """A built tool resolves the names a boundary never read.

    `UNKNOWN_CARD` naming the key is docs/06's answer for a key no card
    answers, and the refusal writes nothing: the mint never happened.
    """

    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]
    before_rows, before_feed = _rows(call), _feed(call)
    refused = _door_error(_child(str(tokens["kaban"]), parent="KBN-404"))
    assert refused["code"] == "UNKNOWN_CARD", refused
    assert refused["details"] == {"card": "KBN-404"}, refused
    assert _rows(call) == before_rows and _feed(call) == before_feed, "the refusal wrote something"


def test_an_over_cap_child_is_refused_and_consumes_no_number(played, call) -> None:
    """`caps-still-apply`: BUDGET naming the subject, no row, no consumed number.

    The three caps of any create, on the new door: the title over
    `limits.title_chars`, the description over `limits.description_words`, and
    the rendered card over `limits.card_payload_tokens` — the last measured on
    the card as it would read, which one long `acceptance` item pushes past
    while the description stays inside its own cap. Each refusal leaves the
    board exactly as it was, and the accepted child after them takes the
    number the refused ones did not earn (KBN-48, the rule this card extends).
    """

    refiner = _refiner(call)
    before_rows, before_feed = _rows(call), _feed(call)
    owed = _next_key(before_rows)

    wide_title = _door_error(_child(refiner, title_en="x" * (CAPS.limits.title_chars + 1)))
    assert wide_title["code"] == "BUDGET", wide_title
    assert wide_title["details"]["subject"] == "card.title", wide_title
    assert wide_title["details"]["cap"] == CAPS.limits.title_chars, wide_title

    long_description = " ".join(["word"] * (CAPS.limits.description_words + 1))
    wide_description = _door_error(_child(refiner, description_en=long_description))
    assert wide_description["code"] == "BUDGET", wide_description
    assert wide_description["details"]["subject"] == "card.description", wide_description
    assert wide_description["details"]["cap"] == CAPS.limits.description_words

    wide_payload = _door_error(
        _child(
            refiner,
            acceptance=[
                {
                    "id": "a1",
                    "text": "x" * (CAPS.limits.card_payload_tokens * FALLBACK_CHARS_PER_TOKEN + 1),
                }
            ],
        )
    )
    assert wide_payload["code"] == "BUDGET", wide_payload
    assert wide_payload["details"]["subject"] == "card.payload", wide_payload
    assert wide_payload["details"]["cap"] == CAPS.limits.card_payload_tokens
    assert wide_payload["details"]["measured"] > CAPS.limits.card_payload_tokens

    assert _rows(call) == before_rows, "a refused child wrote a row"
    assert _feed(call) == before_feed, "a refused child reached the feed"

    answer = _child(refiner)
    assert "error" not in answer, f"the accepted child was refused too: {answer}"
    assert answer["key"] == owed, (
        f"a refused child consumed the number: the next card got {answer['key']}, "
        f"not the {owed} it was owed"
    )


def test_the_child_reads_the_same_list_guard_the_terminal_reads(played, call) -> None:
    """KBN-48's rule on the new door: one badly shaped item, one body, two doors.

    The ask is the item with an `id` and no `text` — the very key docs/04's
    payload render indexes — sent through `create_subtask` over the wire and
    through `card add` at the terminal. The bodies are compared to **each
    other**: the same `require_list_shape` reads the rendered text on both
    create paths, and neither transport holds a check of its own.
    """

    refiner = _refiner(call)
    before_rows, before_feed = _rows(call), _feed(call)

    at_the_door = _door_error(_child(refiner, acceptance=[{"id": "lonely-id"}]))
    code, _body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            "the same ask at the terminal",
            "--acceptance",
            "lonely-id",
        ]
    )
    assert code == 1, "the terminal stored the badly shaped item"
    at_the_terminal = dict(json.loads(err)["error"])

    assert at_the_door == at_the_terminal, (
        f"the same ask refuses differently on the two create doors:"
        f"\n{at_the_door}\n{at_the_terminal}"
    )
    assert at_the_door["code"] == "MALFORMED_ARGUMENT"
    assert at_the_door["details"]["field"] == "acceptance"
    assert _rows(call) == before_rows and _feed(call) == before_feed, "the refusal wrote something"


def test_a_parent_link_does_not_make_its_child_unclaimable(played, call) -> None:
    """`eligibility-unchanged`: pickable and claimable, blocking stays `blocked_by`-only.

    docs/02 derives blocking from open `blocked_by` rows alone, and the docs
    were silent on what a `parent` link means for eligibility — the narrower
    reading this card records keeps eligibility exactly as it is, and this
    walk proves it through the verbs: a child of a `refinement` parent is
    claimed by an L1 agent (a second claimant is `ALREADY_CLAIMED` naming the
    holder by name), and a second child of the same parent — a second `parent`
    link, no `CONFLICT` — is the one the queue offers to an agent that named
    no card. The link rows are untouched by both.
    """

    _move(call, "KBN-1", "refinement")
    refiner = _refiner(call)
    first = _child(refiner)
    assert "error" not in first, first
    claimer = _agent(call, "claimer", 1)

    claimed = _call(claimer, "claim_task", {"card_key": first["key"]})
    assert "error" not in claimed, f"the child was not claimable: {claimed}"
    assert claimed["key"] == first["key"] and claimed["stage"] == "in_progress", claimed

    second_claimant = _agent(call, "second-claimant", 1)
    refused = _door_error(_call(second_claimant, "claim_task", {"card_key": first["key"]}))
    assert refused["code"] == "ALREADY_CLAIMED", refused
    assert refused["details"]["assignee"] == "claimer", (
        "the lease names the holder by name, not by id (docs/06)"
    )

    sibling = _child(refiner)
    assert "error" not in sibling and sibling["key"] != first["key"], sibling
    assert sibling["stage"] == "ready", sibling

    picker = _agent(call, "picker", 1)
    picked = _call(picker, "next_task", {"project": "kaban"})
    assert "error" not in picked, f"the queue offered nothing: {picked}"
    assert picked["key"] == sibling["key"], (
        f"the queue did not offer the child with the parent link: {picked}"
    )

    parent_id = _raw(refiner, "KBN-1")["id"]
    for key in (first["key"], sibling["key"]):
        links = _raw(refiner, key)["links"]
        assert {"from_card": _raw(refiner, key)["id"], "to_card": parent_id, "type": "parent"} in (
            links
        ), f"{key} lost its parent link: {links}"


def test_the_level_gate_is_the_board_own(played, call) -> None:
    """`the-level-gate-is-server-side`: the service refuses, and the door says the same.

    An L1 agent calling the built tool is refused `LEVEL_REQUIRED` — the
    boundary answer is spent, and the gate the row declares is the board's
    own check in `cards.service.create_subtask`, proven by calling the service
    directly and comparing the rendered bodies verbatim. The refusal writes
    nothing: no row, no feed entry, no consumed number.
    """

    _move(call, "KBN-1", "refinement")
    junior = _agent(call, "junior", 1)
    before_rows, before_feed = _rows(call), _feed(call)

    arguments = {
        "parent_key": "KBN-1",
        "title_en": "a child an L1 agent is not level to mint",
        "description_en": "prose within every cap",
        "priority": 2,
        "domain": "code",
    }
    at_the_door = _door_error(_call(junior, "create_subtask", arguments))
    assert at_the_door["code"] == "LEVEL_REQUIRED", at_the_door
    assert at_the_door["details"] == {
        "required": CAPS.stage.refinement,
        "actual": 1,
    }, at_the_door

    at_the_service = _service_error(
        "KBN-1",
        "junior",
        title=arguments["title_en"],
        description=arguments["description_en"],
        priority=arguments["priority"],
        domain=arguments["domain"],
    )
    assert at_the_service == at_the_door, (
        f"the door and the service refuse with different bodies:"
        f"\n{at_the_door}\n{at_the_service}"
    )
    assert _rows(call) == before_rows and _feed(call) == before_feed, "the refusal wrote something"


def test_a_parent_outside_refinement_shapes_a_child_for_refinement(played, call) -> None:
    """The stage rule KBN-74 recorded where docs/06 stated one example.

    A `refinement` parent shapes a `ready` child — the row's stated case,
    walked in the minting test above. This pins the recorded answer for the
    parents the row does not state: a `backlog` parent (an idea the board has
    not shaped) and a parent it has already moved past (`ready`) each shape a
    `refinement` child, the stage docs/02 names for decomposing and shaping —
    mirroring is not available there, because a just-minted row cannot pass
    the entry gates of the stages past `refinement`.
    """

    refiner = _refiner(call)
    from_backlog = _child(refiner)
    assert "error" not in from_backlog, from_backlog
    assert from_backlog["stage"] == "refinement", (
        f"a backlog parent's child landed where the recorded rule does not put it: {from_backlog}"
    )

    _move(call, "KBN-1", "refinement")
    _move(call, "KBN-1", "ready")
    from_ready = _child(refiner)
    assert "error" not in from_ready, from_ready
    assert from_ready["stage"] == "refinement", (
        f"a parent past refinement shaped a child the rule does not name: {from_ready}"
    )


def test_the_child_starts_with_clean_labels(played, call) -> None:
    """The second recorded reading: labels are the child's own, never inherited.

    docs/04 types `labels` as free-form with special labels named, and the
    narrower reading this card records is a clean start: a parent wearing
    `risky` and `spike` mints a child wearing none, because inheriting would
    hand the child rules nobody asked for it — `risky`'s human review,
    `spike`'s branch exemption. The parent keeps what it wore.
    """

    code, _body, err = call(
        ["card", "update", "KBN-1", "--actor", "llipox", "--label", "risky", "--label", "spike"]
    )
    assert code == 0, f"the board refused to label the parent: {err}"
    refiner = _refiner(call)
    tokens: dict[str, str] = played["tokens"]  # type: ignore[assignment]

    answer = _child(refiner)
    assert "error" not in answer, answer
    child = _raw(refiner, answer["key"])
    assert child["labels"] == [], f"the child inherited labels: {child['labels']}"
    assert _raw(tokens["kaban"], "KBN-1")["labels"] == ["risky", "spike"], "the parent lost its own"


def test_a_service_mint_without_a_door_still_answers_one_body(played, call) -> None:
    """The rule lives in the service, so a call that skips the door meets it there.

    The same child the tool mints, minted through `cards.service.create_subtask`
    directly by a human caller — who carries no level (docs/05) and meets no
    role the row does not name: the stage, the link and the clean labels are
    the service's answer, not the handler's, which is what lets every transport
    share one rule (docs/09: thin transports over one service layer).
    """

    _move(call, "KBN-1", "refinement")

    async def run() -> dict:
        async with transaction() as conn:
            who = (await actor_of(conn, "llipox")).id
            parent = await find_card(conn, "KBN-1")
            row = await mint_subtask(
                conn,
                parent_ref="KBN-1",
                actor_id=who,
                title="the same child without the door",
                description="prose within every cap",
                acceptance=[{"id": "a1", "text": "it renders"}],
                priority=2,
                domain="code",
            )
            links = await links_of(conn, card_id=row.id)
            return {
                "key": row.key,
                "stage": row.stage,
                "labels": json.loads(row.labels),
                "links": [
                    {"type": link.type, "to_card": link.to_card}
                    for link in links
                ],
                "parent_id": parent.id,
            }

    answer = asyncio.run(run())
    parent_id = answer.pop("parent_id")
    assert answer["stage"] == "ready", answer
    assert answer["labels"] == [], answer
    assert {"type": "parent", "to_card": parent_id} in answer["links"], answer