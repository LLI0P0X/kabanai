"""KBN-50: a card scan that consults a JSON column refuses as a whole, and names every damaged row.

The read path has answered `MALFORMED_COLUMN` for a single card since KBN-46, and
the two writes that consult one card's column joined it in KBN-49. What stayed
open was the shape docs/06 06-conventions left to this card: an ask that consults
one column **per row** over a set of rows. Three of those reads parse stored text
on the way to their answer — `cards.service.pickable` reads a `ready` card's
`flags` before it picks, `list_stage` consults `labels` and `flags` when it is
given a `label` or `flag` filter, and `repo.distinct_labels` reads every row's
`labels` to build the vocabulary an `UNKNOWN_LABEL` refusal offers. Before this
card each of them reached straight for `json.loads`, so one hand-typed column was
a `JSONDecodeError` out of a service: the one answer docs/06 forbids everywhere.

The shape the board settled (docs/06 `next_task`, `list_cards`, 06-conventions):

* **a scan refuses as a whole** — one unreadable row refuses the entire ask; no
  partial answer hands back the readable rows beside a list of the rows left out,
  no `skipped` field was added to any body, and no new code name was needed;
* **one refusal names every damaged row** — `details.malformed` is the sorted list
  of `{card, column}` pairs the read touched and `details.count` its length, so a
  caller holding a file fixes all of them in one pass instead of being fed one row
  per call (damaged `flags` has no door-side repair, KBN-49);
* **only a consult is affected** — the compact row parses no JSON column, so a
  listing that types neither filter still answers over the same damaged board;
* **three orders** — the closed-set `flag` check answers before any column is
  read, damaged `labels` outrank `UNKNOWN_LABEL` (whose `known` list is built out
  of exactly the unreadable rows), and damage outranks the `limit` cut;
* **a refused scan answers no empty answer** — neither `{"cards": []}` nor
  `NO_TASK`, both of which are claims about the board;
* **one project's scan** — damage in `kild` cannot shut `kaban`'s queue.

Both doors are compared against each other rather than against hand-written
expectations, because one service call answers both: the bodies are byte-identical
over one damaged board.

Damage is planted the way `tests/test_list_column_shape.py` plants it — one named
`sa.text` statement per column, never composed, and always **unparseable** text
rather than a well-formed value of the wrong JSON kind, which is KBN-56's
question and not this card's.

A test that drives the CLI stays synchronous; the MCP door is reached through
`asyncio.run` around a helper (tests/test_mcp_tools.py).
"""

import asyncio
import json
from typing import Any

import httpx2
import sqlalchemy as sa
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: One statement per column, named by column, exactly as `test_list_column_shape`
#: writes its damage: a scan's guard must be proven against the store, not against
#: a mocked row.
_DAMAGE = {
    "labels": sa.text("update cards set labels = :value where id = :card"),
    "flags": sa.text("update cards set flags = :value where id = :card"),
}

#: Unparseable text, never a wrong-but-valid JSON kind: `flags` holding `[]` is
#: docs/06's open shape question (KBN-56), and a test that planted one here would
#: be asserting this card owns a question it does not.
_BAD_TEXT = {"labels": "translation, infra", "flags": "{needs_human: true"}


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

    assert "error" in answer, f"the door answered success where a scan refusal was due: {answer}"
    return dict(answer["error"])


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it.

    Parsing is the assertion: a `JSONDecodeError` out of `json.loads` in a scan is
    not a refusal body, so the call that let one out fails here instead of
    comparing nothing.
    """

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err and "JSONDecodeError" not in err, (
        f"the terminal leaked a traceback over an unparseable column:\n{err}"
    )
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _raw(token: str, key: str) -> dict:
    """The exact row, read back before it is damaged: the scan guards need the id."""

    answer = _call(token, "get_card_raw", {"card_key": key})
    assert "error" not in answer, f"the door refused to read the card back: {answer}"
    return answer


def _poison(card_id: str, column: str) -> None:
    """Write unparseable text into one column of one card, past every verb."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(
                _DAMAGE[column], {"value": _BAD_TEXT[column], "card": card_id}
            )

    asyncio.run(write())


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and the token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _card(call, title: str, *, project: str = "kaban", label: str | None = None,
          priority: int | None = None) -> str:
    """One more card, created the way a human creates one: the terminal."""

    human = "llipox" if project == "kaban" else "pavel"
    argv = ["card", "add", "--project", project, "--actor", human, "--title", title]
    if label is not None:
        argv += ["--label", label]
    if priority is not None:
        argv += ["--priority", str(priority)]
    code, body, err = call(argv)
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _to_ready(call, key: str) -> None:
    """The two moves a `backlog` card needs before it joins the ready queue (docs/02)."""

    for stage in ("refinement", "ready"):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", f"walk: {stage}"]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"


def _cli_list(call, **flags: str) -> tuple[int, Any, str]:
    """`card list` at the terminal, one value per filter, not repeatable."""

    argv = ["card", "list", "--project", "kaban"]
    for name, value in flags.items():
        argv += [f"--{name.replace('_', '-')}", value]
    return call(argv)


def _printed(payload: Any) -> list[dict[str, Any]]:
    """The rows the terminal printed.

    `card list` prints a **bare JSON array** of the compact rows while the door
    answers `{"cards": [...]}` (tests/test_card_list_filters.py), so the two shapes
    are not interchangeable and this says which one the terminal owes.
    """

    assert isinstance(payload, list), f"`card list` printed {payload!r}, not a row array"
    return [dict(row) for row in payload]


def _door_list(token: str, **filters: Any) -> dict:
    """`list_cards` through the MCP door; `limit` is required at that door."""

    return _call(token, "list_cards", {"project": "kaban", "limit": 50, **filters})


def test_the_queue_refuses_over_one_unreadable_flags_row_at_both_doors(played, call) -> None:
    """Acceptance `scan-refuses-as-a-whole`, queue half.

    Two `ready` cards, one of them holding text in `flags`: the pick cannot answer
    with the card it *could* read, and cannot answer `NO_TASK` either — that would
    be a claim of an empty queue made by a scan that refused to read the queue.
    The refusal names the damaged card and column, and the two doors agree body for
    body.
    """

    human = str(played["tokens"]["kaban"])
    bot = _agent(call, "pickbot", 2)
    readable = _card(call, "a ready card the board can read")
    _to_ready(call, readable)
    damaged = _card(call, "a ready card whose flags will not parse")
    _to_ready(call, damaged)
    _poison(str(_raw(human, damaged)["id"]), "flags")

    code, payload, err = call(["card", "next", "--project", "kaban", "--actor", "pickbot"])
    assert code != 0, f"the queue answered a pick over an unreadable row: {payload}"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the queue refused without the scan's name: {at_terminal}"
    )
    assert payload == {}, f"a refused queue answered a payload anyway: {payload}"
    at_door = _door_error(_call(bot, "next_task", {"project": "kaban"}))
    assert at_door == at_terminal, (
        f"the two doors answered one damaged row differently:\n{at_door}\n{at_terminal}"
    )
    assert at_door["details"] == {
        "malformed": [{"card": damaged, "column": "flags"}],
        "count": 1,
    }, f"the queue refusal did not name the row it could not read: {at_door}"


def test_one_scan_refusal_names_every_damaged_row_it_read(played, call) -> None:
    """Acceptance `one-refusal-names-all`, the rule that makes the repair one pass.

    One `ready` card damaged in `labels`, another in `flags`, and a single filtered
    listing that consults both columns: the board answers **one** refusal carrying
    both pairs, sorted by key then column, because a damaged `flags` column is
    repaired by hand at the file and nobody holding a file belongs in a retry loop
    that uncovers one damaged row per call (docs/06 06-conventions, KBN-50).
    """

    human = str(played["tokens"]["kaban"])
    first = _card(call, "labels the board cannot read", label="translation")
    _to_ready(call, first)
    # Carrying the asked label is what keeps this row in the scan: a row the
    # `label` filter has already dropped never reaches the `flag` consult, so its
    # damage would be damage the scan never read.
    second = _card(call, "flags the board cannot read", label="translation")
    _to_ready(call, second)
    _card(call, "a card the board can read", label="translation")
    _poison(str(_raw(human, first)["id"]), "labels")
    _poison(str(_raw(human, second)["id"]), "flags")

    code, payload, err = _cli_list(call, stage="ready", label="translation", flag="needs_human")
    assert code != 0, f"the listing answered over two unreadable rows: {payload}"
    at_terminal = _terminal_error(err)
    assert at_terminal["details"] == {
        "malformed": [
            {"card": first, "column": "labels"},
            {"card": second, "column": "flags"},
        ],
        "count": 2,
    }, f"one refusal did not name both damaged rows: {at_terminal}"
    at_door = _door_error(
        _door_list(human, stage="ready", label="translation", flag="needs_human")
    )
    assert at_door == at_terminal, (
        f"the two doors named different damaged rows:\n{at_door}\n{at_terminal}"
    )


def test_a_scan_names_the_columns_it_consulted_and_no_others(played, call) -> None:
    """`details.malformed` is bounded by the read, not by the board (docs/06, KBN-50).

    One card damaged in **both** columns, asked twice. `--flag` consults `flags`
    alone, so it names `{card, flags}`; `--label` consults `labels` alone — the
    project vocabulary read and the filter — so it names `{card, labels}`. A scan
    that named a column it never read would be reporting damage it had not seen,
    and a row a filter has already dropped is never read by the next filter: the
    list is every pair *the scan reached*, which is what a caller can verify.
    """

    human = str(played["tokens"]["kaban"])
    damaged = _card(call, "unreadable in both columns")
    _to_ready(call, damaged)
    card_id = str(_raw(human, damaged)["id"])
    _poison(card_id, "labels")
    _poison(card_id, "flags")

    code, payload, err = _cli_list(call, stage="ready", flag="needs_human")
    assert code != 0, f"the listing answered over unreadable flags: {payload}"
    by_flag = _terminal_error(err)
    assert by_flag["details"] == {
        "malformed": [{"card": damaged, "column": "flags"}],
        "count": 1,
    }, f"`--flag` named a column it does not read: {by_flag}"

    code, payload, err = _cli_list(call, stage="ready", label="translation")
    assert code != 0, f"the listing answered over unreadable labels: {payload}"
    by_label = _terminal_error(err)
    assert by_label["details"] == {
        "malformed": [{"card": damaged, "column": "labels"}],
        "count": 1,
    }, f"`--label` named a column it does not read: {by_label}"

    at_door = _door_error(_door_list(human, stage="ready", label="translation"))
    assert at_door == by_label, (
        f"the two doors named different columns of one row:\n{at_door}\n{by_label}"
    )


def test_an_unfiltered_listing_still_answers_over_the_same_damaged_board(played, call) -> None:
    """Acceptance `consult-only`, the half that keeps the listing usable.

    The compact row is `key, title, priority, stage, min_level` and parses no JSON
    column, so the same board that refuses a filtered listing answers an
    unfiltered one — damaged rows included, since a listing is not a judgement
    about a column. The refusal is the cost of the filter, not of the listing.
    """

    human = str(played["tokens"]["kaban"])
    damaged = _card(call, "a ready card whose flags will not parse")
    _to_ready(call, damaged)
    readable = _card(call, "a ready card the board can read")
    _to_ready(call, readable)
    _poison(str(_raw(human, damaged)["id"]), "flags")

    code, payload, err = _cli_list(call, stage="ready")
    assert code == 0, f"an unfiltered listing refused over a column it never reads: {err}"
    keys = {str(row["key"]) for row in _printed(payload)}
    assert {damaged, readable} <= keys, f"the unfiltered listing lost a row: {keys}"
    at_door = _door_list(human, stage="ready")
    assert "error" not in at_door, f"the door refused an unfiltered listing: {at_door}"
    assert [row["key"] for row in at_door["cards"]] == [
        str(row["key"]) for row in _printed(payload)
    ], "the two doors answered the same unfiltered listing with different rows"


def test_the_orders_inside_a_scan_are_decided_not_incidental(played, call) -> None:
    """Acceptance `check-order`, all three rulings in one damaged board.

    (a) a `flag` outside the closed set is refused `UNKNOWN_FLAG` **before** any
    column is read — the flag set is a registry, and an ask already wrong by its
    argument does not pay for a scan to learn so; (b) damaged `labels` outrank
    `UNKNOWN_LABEL`, because that refusal's `legal` and `details.known` are built
    out of exactly the rows the board cannot read, so answering it would ship a
    vocabulary the board made up; (c) damage outranks the `limit` cut — the
    damaged card sits last in queue order behind a readable match, and `--limit 1`
    hides nothing.
    """

    human = str(played["tokens"]["kaban"])
    bad_labels = _card(call, "labels the board cannot read", priority=3)
    _to_ready(call, bad_labels)
    bad_flags = _card(call, "flags the board cannot read", priority=2)
    _to_ready(call, bad_flags)
    match = _card(call, "a ready human-waiting card the board can read", priority=0)
    _to_ready(call, match)
    answer = _call(human, "flag_card", {"card_key": match, "set": {"needs_human": True}})
    assert "error" not in answer, f"the board refused to set the flag: {answer}"
    _poison(str(_raw(human, bad_labels)["id"]), "labels")
    _poison(str(_raw(human, bad_flags)["id"]), "flags")

    code, payload, err = _cli_list(call, stage="ready", flag="nosuchflag")
    assert code != 0 and payload == {}, f"an unknown flag answered a listing: {payload}"
    unknown = _terminal_error(err)
    assert unknown["code"] == "UNKNOWN_FLAG", (
        f"a closed-set check did not answer before the columns were read: {unknown}"
    )
    assert "malformed" not in unknown.get("details", {}), (
        f"an ask already wrong by its argument still scanned the board: {unknown}"
    )

    code, payload, err = _cli_list(call, stage="ready", label="nosuchlabel")
    assert code != 0 and payload == {}, f"an unknown label answered a listing: {payload}"
    damaged_first = _terminal_error(err)
    assert damaged_first["code"] == "MALFORMED_COLUMN", (
        f"`UNKNOWN_LABEL` was answered from a vocabulary the board could not read: {damaged_first}"
    )
    assert damaged_first["details"] == {
        "malformed": [{"card": bad_labels, "column": "labels"}],
        "count": 1,
    }, damaged_first

    code, payload, err = _cli_list(call, stage="ready", flag="needs_human", limit="1")
    assert code != 0 and payload == {}, (
        f"a `limit` cut hid a damaged row behind the readable match: {payload}"
    )
    cut = _terminal_error(err)
    assert cut["code"] == "MALFORMED_COLUMN", f"the `limit` cut outranked the damage: {cut}"
    assert [pair["card"] for pair in cut["details"]["malformed"]] == [bad_flags], cut


def test_a_scan_scans_one_project_and_no_other(played, call) -> None:
    """Damage in one project cannot shut another project's scan (docs/06 `list_cards`).

    The `kild` card holds unreadable `labels`; `kaban`'s label-filtered listing and
    ready queue still answer, and `kild`'s own label listing refuses. A scan is one
    project's scan, and its refusal cannot travel between projects.
    """

    kild = str(played["tokens"]["kild"])
    kaban = str(played["tokens"]["kaban"])
    ready = _card(call, "a readable labeled card", label="translation")
    _to_ready(call, ready)
    _card(call, "a kild card whose labels will not parse", project="kild")
    _poison(str(_call(kild, "get_card_raw", {"card_key": "KLD-1"})["id"]), "labels")

    code, payload, err = _cli_list(call, label="translation")
    assert code == 0, f"another project's damaged row shut this project's listing: {err}"
    assert _printed(payload), "the scan answered an empty list where a labeled card is due"
    assert "error" not in _door_list(kaban, label="translation")

    _agent(call, "pickbot", 2)
    code, _payload, err = call(["card", "next", "--project", "kaban", "--actor", "pickbot"])
    assert code == 0, f"another project's damaged row shut this project's queue: {err}"

    answer = _call(kild, "list_cards", {"project": "kild", "limit": 50, "label": "translation"})
    at_door = _door_error(answer)
    assert at_door["code"] == "MALFORMED_COLUMN", f"kild's own scan did not refuse: {at_door}"
    assert at_door["details"]["malformed"] == [{"card": "KLD-1", "column": "labels"}], at_door  # type: ignore[index]
