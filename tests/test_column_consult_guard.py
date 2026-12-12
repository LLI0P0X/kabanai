"""KBN-49: a mutation that consults a card column answers `MALFORMED_COLUMN` too.

Two writes read a JSON column of the card they are about to decide on, and each
parsed it for itself with a bare `json.loads`:

* `cards.service.flag` read `flags` in order to rewrite it — a flag ask is a
  read-modify-write of that column, so it cannot avoid the read;
* the `done` gate inside `cards.service.move` read `labels` to ask its `spike`
  question, which is the only thing that lets a card with no branch row close.

Neither guarded what the column held. KBN-46 had already given the **reads** a
named refusal for exactly this state — stored text that does not parse into the
JSON docs/03 declares for that column — and left the writes alone, so a damaged
column raised out of the service instead: `JSONDecodeError` at the terminal
(stdout empty, exit 1 with no refusal body to read) and an SDK-level tool error
at the MCP door. A caller holding only verbs got no code, no `details` and
nothing to act on, which is what `flag` and `card show` already refused by name.

docs/06 now states why the ask class changes nothing (06-conventions, KBN-49):
the fact is a row the board cannot read, and an ask that **consults** a column
before deciding answers the same body a read answers. What this file pins:

* **the refusal is named and carries the pair** — `MALFORMED_COLUMN` with
  `details.card` (the key the caller typed, never the internal id) and
  `details.column`, and no traceback reaches either door;
* **both doors answer alike** — the door's body and the terminal's body for the
  same damaged column are compared to **each other**, never to a literal copied
  out of the docs: an equal pair is the evidence that one service call answered
  both asks and no transport holds a parse of its own;
* **`ILLEGAL_MOVE` is not the answer at `done`** — `in_review -> done` is a
  legal edge the caller chose rightly, so a refusal whose `legal` set names other
  stages would send it looking for a stage while the only broken thing is a
  column; and reading unreadable labels as *not a spike* would settle the card's
  fate on a value nobody could read, so it is refused in the same breath;
* **the ledger comes first** — the gate consults `labels` only when the ledger
  handed it nothing merged to read, so a card the ledger reports `merged` still
  reaches `done` over a `labels` column nobody can parse. Both directions are
  walked, because only one of them distinguishes "guarded" from "broken";
* **a refused consult writes nothing** — no flag, no `card.flagged` row, no
  stage change, no `card.moved` row, proven through the board's own reads
  (`events show`, `card show --payload`) rather than by querying the database;
* **the repair is open for `labels` and closed for `flags`** — `update_card` /
  `card update` writes the labels column, so a refused move becomes a legal one
  after one well-formed edit; no verb of this build writes `flags`, which the
  same doc paragraph now says out loud, and this file pins that too so the claim
  cannot rot into a fiction.

`tests/test_list_column_shape.py` stays exactly as KBN-46 merged it: the write
half that refuses incoming text (`MALFORMED_ARGUMENT`) and the read half that
refuses stored text are different questions, and this card touches only the
second one's reach.

The damage is planted as **stored text**, one `sa.text` statement per column,
inside the fixture's own transaction — the precedent KBN-46 set. No verb of this
build can store such text any more, and that is the point: the state a read or a
consult has to answer is the state the previous build left behind.

Both doors run through one board: the CLI caller the `call` fixture binds, and an
MCP door of its own per call (see `tests/test_list_column_shape.py` for the
wiring). Everything here is synchronous for the same reason that file is: the
CLI verbs run their own event loop, so the door calls are wrapped, not awaited.
"""

import asyncio
import json

import httpx2
import sqlalchemy as sa
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import transaction
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: docs/04's label, spelled here because it is the thing the `done` gate keys on.
SPIKE = "spike"
#: the branch namespace docs/07 gives this project's cards (`git.branch_prefix` + key).
BRANCH_SUFFIX = "-guard"

#: Damage written straight at a column, past every verb of this board (see the
#: module docstring): one statement per column, never a composed one. `flags`
#: holds an object per docs/03 and `labels` an array of strings; a bare word
#: parses as neither, and parsing as neither is the whole of the damage — the
#: wrong *kind* of JSON is a different question this card leaves open (docs/06
#: 06-conventions, KBN-49).
_DAMAGE = {
    "flags": sa.text("update cards set flags = :value where id = :card"),
    "labels": sa.text("update cards set labels = :value where id = :card"),
}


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


def _raw(token: str, key: str) -> dict:
    """The exact row, JSON columns parsed — the door's `get_card_raw`, uncapped."""

    answer = _call(token, "get_card_raw", {"card_key": key})
    assert "error" not in answer, f"the door refused to read the card back: {answer}"
    return answer


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the same shape the door renders.

    Parsing is the assertion here: a traceback is not a JSON body, so the call
    that let one out of the service fails loudly instead of quietly comparing
    nothing.
    """

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err and "JSONDecodeError" not in err, (
        f"the terminal leaked a traceback over an unparseable column:\n{err}"
    )
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _feed(call) -> list:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


def _payload(call, key: str) -> str:
    """The agent payload, through the terminal — a read that never parses the two
    columns this file damages, which is what makes it the read to ask about a
    card whose compact projection refuses."""

    code, body, err = call(["card", "show", key, "--payload"])
    assert code == 0, f"the payload view refused a column it never renders: {err}"
    assert isinstance(body.get("payload"), str), f"no payload text came back: {body}"
    return str(body["payload"])


def _stage(call, key: str) -> str:
    """The stage of a card whose compact `card show` refuses, read off the payload's
    own first line (`CARD <key> [<stage>] …`, docs/04) instead of the database."""

    first = _payload(call, key).splitlines()[0]
    assert first.startswith(f"CARD {key} ["), f"the payload does not open with the card: {first}"
    return first.split("[", 1)[1].split("]", 1)[0]


def _poison(card_id: str, column: str, value: str) -> None:
    """Write damaged text into one column, past every verb of this board."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_DAMAGE[column], {"value": value, "card": card_id})

    asyncio.run(write())


def _walk_to_review(call, key: str) -> None:
    """The card one legal move from `done`, which is where the gate is asked about it.

    The whole docs/02 walk, with no shortcut: shaped, cleared, worked under a lease,
    closed honestly, queued for review, and taken into review by a maintainer who did
    not produce the attempt. A card parked anywhere earlier would let the stage
    machine, not the column, be the thing that refused.
    """

    code, _body, err = call(
        ["card", "move", key, "--to", "refinement", "--actor", "llipox", "--reason", "shaped"]
    )
    assert code == 0, f"the board refused a legal move: {err}"
    code, _body, err = call(
        ["card", "move", key, "--to", "ready", "--actor", "llipox", "--reason", "the spec is clear"]
    )
    assert code == 0, f"the board refused a legal move to ready: {err}"

    code, body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, f"the board refused the claim that owns the ready -> in_progress entry: {err}"
    attempt = str(body["attempt"])
    code, _body, err = call(["attempt", "complete", attempt, "--outcome", "success"])
    assert code == 0, f"the board refused the honest close: {err}"

    code, _body, err = call(
        [
            "card",
            "move",
            key,
            "--to",
            "review_queue",
            "--actor",
            "llipox",
            "--reason",
            "the research is written up",
        ]
    )
    assert code == 0, f"the board refused review_queue after a closed success: {err}"
    code, _body, err = call(
        [
            "card",
            "move",
            key,
            "--to",
            "in_review",
            "--actor",
            "nadia",
            "--reason",
            "a maintainer who did not produce it read the research",
        ]
    )
    assert code == 0, f"the board refused a legal in_review: {err}"


def _add_spike(call, title: str) -> str:
    """A labelled research card, straight from `card add` (docs/04's label)."""

    code, body, err = call(
        [
            "card",
            "add",
            "--project",
            "kaban",
            "--actor",
            "llipox",
            "--title",
            title,
            "--label",
            SPIKE,
        ]
    )
    assert code == 0, f"the board refused the spike card: {err}"
    return str(body["key"])


def test_a_flag_onto_an_unreadable_flags_column_refuses_by_name(played, call) -> None:
    """`flag-refuses-by-name`: the ask that rewrites the column reads it guarded.

    `flag_card` is a read-modify-write of `flags`: it must open the column to add
    to it, so there is no version of this ask that skips the read. Two answers
    were open to the build and both are refused by docs/06: a traceback out of
    `cards.service.flag`, and treating unreadable text as *no flags set* — which
    would have stored the asked flag over a value the board could not read, the
    one fallback this doc forbids everywhere else.

    The card's own acceptance names this ask at two doors, and KBN-55 gave the
    terminal its flag sibling (`kabanai card flag`; 04-flags names its grammar,
    and `tests/test_card_flag_verb.py` pins that door's refusal of this same
    damage). What is compared here is unchanged and stands on its own: the
    door's flag refusal against the terminal's refusal of **the same damaged
    column** through the board's own read — the compact `card show` parses
    `flags` through the same `parse_column` the guard uses. Equal bodies are
    the evidence that the guard sits in `cards.service` and that a door this
    board grows answers the same body without writing a line.
    """

    human = str(played["tokens"]["kaban"])
    card_id = str(_raw(human, "KBN-1")["id"])
    _poison(card_id, "flags", "needs_human")
    feed = _feed(call)

    at_door = _door_error(
        _call(human, "flag_card", {"card_key": "KBN-1", "set": {"risk": "high"}})
    )
    assert at_door["code"] == "MALFORMED_COLUMN", f"the flag ask refused without a name: {at_door}"
    assert at_door["details"] == {"card": "KBN-1", "column": "flags"}, (
        f"the refusal did not name the card and the column the caller must re-type: {at_door}"
    )

    # The same damaged column at the terminal door, read by the compact
    # projection: one `parse_column`, one body, whichever ask reached it.
    code, _body, err = call(["card", "show", "KBN-1"])
    assert code == 1, "the terminal accepted an ask over an unparseable column"
    at_terminal = _terminal_error(err)
    assert at_terminal == at_door, (
        f"the two doors answer the damage differently:\n{at_door}\n{at_terminal}"
    )

    # And the refused consult wrote nothing of its own (docs/06, 06-conventions):
    # no `card.flagged` row reached the feed...
    assert _feed(call) == feed, "a refused flag touched the feed"

    # ... and the damaged text is still the text that is stored, so no partial
    # write replaced it either. A refusal that had written would have made this
    # read answer something other than the column it started on.
    after = _terminal_error(call(["card", "show", "KBN-1"])[2])
    assert after == at_door, f"the refused flag ask changed the row it refused: {after}"

    # The gap the docs now name: `flags` has no door-side repair at this
    # milestone. The column is not editable through `update_card` — whose own
    # refusal names `flag` as the route — and `flag_card` reads the column before
    # it can rewrite it, so the ask that could repair the damage is the ask the
    # damage refuses. Pinned here because docs/06 now claims it: if a later card
    # gives a door that writes `flags`, this is the assertion that says so.
    unreachable = _door_error(
        _call(human, "update_card", {"card_key": "KBN-1", "fields": {"flags": "{}"}})
    )
    assert unreachable["code"] == "ILLEGAL_MOVE", (
        f"`flags` became editable without the docs noticing: {unreachable}"
    )
    assert "flags" in str(unreachable["message"]), unreachable
    assert "flags" not in json.dumps(unreachable.get("legal", [])), (
        f"the refusal offered the column the caller needs: {unreachable}"
    )


def test_the_done_gate_refuses_an_unreadable_labels_column_by_name(played, call) -> None:
    """`done-gate-refuses-by-name`: a column, not an illegal move.

    The card is a `spike` with no branch row, walked all the way to `in_review`:
    the ledger hands the gate nothing merged, so the `spike` exemption is the only
    road to `done` and it genuinely needs the `labels` column. That column holds
    text nobody can parse, so the gate cannot ask its question — and the two
    answers that used to follow are both refused here: a `JSONDecodeError` out of
    the service, and `ILLEGAL_MOVE`, whose `legal` set from `in_review` is
    `["done"]` alone and would send a caller that chose the right edge to look for
    a stage that does not exist.

    The third answer the build did not take is the quiet one: reading unreadable
    labels as *not a spike* would have refused the move for the ledger's reason
    ("no merged branch"), which is false about this card, and would have settled a
    card's fate on a value the board could not read.
    """

    human = str(played["tokens"]["kaban"])
    key = _add_spike(call, "can a consult answer a named refusal")
    _walk_to_review(call, key)
    card_id = str(_raw(human, key)["id"])
    _poison(card_id, "labels", SPIKE)
    feed = _feed(call)

    done_code, _done_body, err = call(
        ["card", "move", key, "--to", "done", "--actor", "nadia", "--reason", "finished"]
    )
    assert done_code != 0, "a card closed over a labels column the board could not read"
    at_terminal = _terminal_error(err)
    assert at_terminal["code"] == "MALFORMED_COLUMN", (
        f"the done gate answered the damage without a name: {at_terminal}"
    )
    assert at_terminal["details"] == {"card": key, "column": "labels"}, at_terminal
    assert "legal" not in at_terminal, (
        f"the refusal named stages, which is the answer this card forbids: {at_terminal}"
    )

    at_door = _door_error(
        _call(human, "move_stage", {"card_key": key, "to": "done", "reason": "finished"})
    )
    assert at_door == at_terminal, (
        f"the two doors answer the damage differently:\n{at_door}\n{at_terminal}"
    )

    # Nothing of the refused move landed, read through the board's own verbs: the
    # card is still standing in the stage it stood in...
    assert _stage(call, key) == "in_review", "the refused move moved the card"
    # ... and the feed gained no row at all, which is the same read saying there is
    # no `card.moved` row for a move that was refused.
    assert _feed(call) == feed, "a refused stage move wrote a feed row"

    # The repair the docs promise for a column a door can write: `labels` is
    # editable, a replacement writes no reading of the value it overwrites, and
    # one well-formed edit turns the same move from a refusal into a close. That
    # is the regression side as well — a well-formed card still reaches `done`.
    code, body, err = call(["card", "update", key, "--actor", "llipox", "--label", SPIKE])
    assert code == 0, f"the repair of the damaged column was refused: {err}"
    assert body["fields"] == ["labels"], body

    code, _body, err = call(
        ["card", "move", key, "--to", "done", "--actor", "nadia", "--reason", "finished"]
    )
    assert code == 0, f"the repaired card could not be closed: {err}"
    assert _stage(call, key) == "done", "the card answered done without moving"


def test_a_merged_report_closes_the_card_with_an_unreadable_labels_column(played, call) -> None:
    """The gate reads the ledger first, and the column only when it must.

    The other half of the pair, and the one that keeps this card honest: with a
    `merged` report on the branch the card points at, the ledger settles the gate
    on its own, so the `spike` question is never asked and a `labels` column
    nobody can parse stands in nobody's way. The parse is deliberately left inside
    that condition rather than hoisted above it — hoisting it would refuse this
    card, which is a card the ledger already calls closed work, and would make the
    guard cost more than the bug it replaces.

    So the two directions together are the proof: nothing merged plus damaged
    labels refuses (the test above), merged plus damaged labels closes (this one).
    """

    human = str(played["tokens"]["kaban"])
    key = _add_spike(call, "does the gate need the label when the ledger answered")
    branch = f"kaban/{key}{BRANCH_SUFFIX}"

    _walk_to_review(call, key)
    code, _body, err = call(["branch", "link", key, branch, "--actor", "llipox"])
    assert code == 0, f"the board refused the link: {err}"
    code, _body, err = call(
        ["branch", "report", key, branch, "merged", "1a2b3c4", "--actor", "llipox"]
    )
    assert code == 0, f"the board refused the report: {err}"

    card_id = str(_raw(human, key)["id"])
    _poison(card_id, "labels", SPIKE)
    feed = _feed(call)

    done_code, _done_body, err = call(
        ["card", "move", key, "--to", "done", "--actor", "nadia", "--reason", "merged"]
    )
    assert done_code == 0, (
        "the gate asked its label question although the ledger already answered: "
        f"{err or done_code}"
    )
    assert _stage(call, key) == "done", "the card answered done without moving"
    assert _feed(call) != feed, "the move the board made wrote no feed row"


def test_a_well_formed_card_is_still_flagged_and_reads_back(played, call) -> None:
    """The guard refuses damaged text, not the flag ask itself.

    Without this direction the previous test proves nothing on its own: an ask
    that refused every `flag_card` call would pass it too. A card whose `flags`
    column holds what docs/03 declares still flags, still writes one
    `card.flagged` row, and still reads back at the terminal carrying exactly the
    flag that was set.
    """

    human = str(played["tokens"]["kaban"])
    feed = _feed(call)

    answer = _call(human, "flag_card", {"card_key": "KBN-1", "set": {"risk": "high"}})
    assert "error" not in answer, f"a well-formed flag ask was refused: {answer}"
    assert answer["key"] == "KBN-1", answer

    code, body, err = call(["card", "show", "KBN-1"])
    assert code == 0, f"the compact projection refused a well-formed column: {err}"
    assert body["flags"] == {"risk": "high"}, body

    after = _feed(call)
    assert len(after) == len(feed) + 1, "the accepted flag wrote more than its one feed row"
    assert any(str(entry.get("type")) == "card.flagged" for entry in after), after
