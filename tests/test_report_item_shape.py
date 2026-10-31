"""KBN-38: an item of a reported verification result has to say how the command went.

docs/03 types `attempts.verification_results` as `[{cmd, ok, output_ref}]`, and the
`review_queue` entry gate asks every command the card declares for an ok verdict in
exactly that field (docs/02-rules). Nothing between a caller and the row read that
claim. The CLI checked the *entry it was handed* — three `|`-separated fields, or
refuse, which `tests/test_verification_report.py` pins — and the MCP door, which
carries the report as a list of dicts, checked nothing at all. So a door caller
could store `{"cmd": "uv run pytest -q"}`: an item that names a command and cannot
say which way it went. Nothing downstream caught it in a way the producer could act
on either — the KBN-33 coverage guard reads only `item.get("cmd")`, so a hollow item
*covered* the card and closed the attempt, and `cards.service.move` reads
`bool(item.get("ok"))` on it, which turns a missing verdict into `False` and an
`ok` holding the **string** `"false"` into `True`. The second of those is the one
that hurts: the card walked into `review_queue` on a report whose own stored record
says the command failed, charged to an attempt no verb amends.

What this file pins, in the order docs/06 now states it:

* **the service reads the item shape** — `MALFORMED_ARGUMENT` with `details.index`
  (which item), `details.item` (that item as sent) and `details.field` (which part
  of it fails), no `legal`: a missing `ok`, a string in the `ok` slot, an empty
  `cmd`, an empty `output_ref`, and the offending index reported for an item that
  is not the first;
* **before anything is stored** — the attempt row is read back after every refusal:
  still `leased`, still holding no report, so the same `attempt_id` can be re-sent
  with a well-formed item;
* **every outcome is asked** — a hollow item under `outcome: "failure"` refuses too,
  because docs/03 types the column whatever the verdict is;
* **both doors, one guard, one body** — the terminal's `--verification '|ok|ref'`
  and the door's `{"cmd": "", "ok": true, "output_ref": "ref"}` answer the **same
  body**, compared to each other and not to a literal written here, which is what
  makes "the guard is in `attempts.service.complete`, not in a transport" a shown
  fact rather than a claim;
* **the CLI still parses first** — a two-field entry and a non-verdict slot are
  still refused by the transport, with the `entry`/`expected` details and the
  verdict-word `legal` it has always carried, and no `index`/`item`/`field` pair,
  which is what distinguishes the transport's answer from the service's;
* **shape is not coverage** — an item that reports a command nobody declared is
  stored, not refused, and the card still reaches `review_queue` on the declared
  set;
* **an honest failure stays an honest failure** — `ok: false` is stored as `false`
  at both doors and keeps the card out of `review_queue`, which is the gate's job,
  not this guard's.

The door calls go through the in-process MCP door of `tests/test_list_column_shape.py`
(a real `Door`, a real streamable-HTTP client, a real token) so the ask is the one an
agent in a session sends; the terminal calls go through the same in-process CLI the
other board tests use.
"""

import asyncio
import json

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.mcp import Door
from kabanai.modules.attempts.service import find_attempt
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: Commands used as facts in this file: declared ones come off the card row, the
#: extra one is reported and never declared.
RUFF = "uv run ruff check ."
PYRIGHT = "uv run pyright"
DECLARED = [RUFF, PYRIGHT]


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


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the same shape the door renders."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _agent(call, name: str) -> str:
    """The board's one project, an agent working in it, and the token its door calls arrive with.

    Called once per test, which is also where the project opens: a second
    `project add` on the same board would be a `CONFLICT`, and the card helper
    below is called twice in one test.
    """

    code, _body, err = call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])
    assert code == 0, f"the board refused the project: {err}"
    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", "1"])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _live_attempt(call, actor: str, *verification: str) -> tuple[str, str]:
    """A card in `in_progress` under a live lease held by `actor`, declaring what it declares."""

    argv = [
        "card",
        "add",
        "--project",
        "kaban",
        "--actor",
        "llipox",
        "--title",
        "a reported verification item has to carry its verdict",
    ]
    for one in verification:
        argv += ["--verification", one]
    code, card, err = call(argv)
    assert code == 0, f"the board refused the card: {err}"
    key = str(card["key"])
    for stage in ("refinement", "ready"):
        code, _body, err = call(
            [
                "card",
                "move",
                key,
                "--to",
                stage,
                "--actor",
                "llipox",
                "--reason",
                "shaping the card",
            ]
        )
        assert code == 0, f"the board refused the move to {stage}: {err}"
    code, claimed, err = call(["attempt", "claim", key, "--actor", actor])
    assert code == 0, f"the board refused the claim: {err}"
    return key, str(claimed["attempt"])


def _stored(attempt: str) -> dict:
    """The attempt row as the board holds it: its life, verdict and stored report."""

    async def _read() -> dict:
        async with readonly() as conn:
            row = await find_attempt(conn, attempt)
        return {
            "status": str(row.status),
            "outcome": row.outcome,
            "reported": json.loads(row.verification_results),
        }

    return asyncio.run(_read())


def _complete_at_terminal(
    call, attempt: str, outcome: str = "success", *entries: str
) -> tuple[int, dict, str]:
    argv = ["attempt", "complete", attempt, "--outcome", outcome]
    for one in entries:
        argv += ["--verification", one]
    return call(argv)


def _move(call, key: str, actor: str, to_stage: str) -> tuple[int, dict, str]:
    """A stage move asked for by `actor`: the producer of the closed attempt owns the card."""

    return call(
        [
            "card",
            "move",
            key,
            "--to",
            to_stage,
            "--actor",
            actor,
            "--reason",
            "walking the card through the stage that proves the rule",
        ]
    )


def test_an_item_that_cannot_say_how_it_went_refuses_at_the_door(call) -> None:
    """`service-checks-the-item-shape`: the report is read, not trusted.

    Each ask below is a legal MCP value for a `list[dict]` argument, so it reaches
    the service, which is where docs/06 now says the item shape is read. Every one
    of them answers `MALFORMED_ARGUMENT` naming the item and the part of it that
    fails; the last two also show that `index` is the item's real position, and
    that `outcome: "failure"` is asked the same shape as `success`.
    """

    token = _agent(call, "shape-runner")
    _key, attempt = _live_attempt(call, "shape-runner", f"{RUFF}|lint must stay clean")
    before = _stored(attempt)
    assert before["status"] == "leased", "the fixture lease is not live to be refused against"

    #: each ask, the part of it the refusal has to name, and that item's position.
    asks = (
        # An item that names a command and carries no verdict at all.
        ([{"cmd": RUFF}], "ok", 0),
        # A verdict word where a boolean belongs: the CLI turns its own verdict
        # words into a bool before it calls the service, so this type is one no
        # door of this board produces.
        ([{"cmd": RUFF, "ok": "true", "output_ref": "logs/ruff.txt"}], "ok", 0),
        # The string that used to walk the card into review_queue: `bool("false")`.
        ([{"cmd": RUFF, "ok": "false", "output_ref": "logs/ruff.txt"}], "ok", 0),
        # An empty string is not a command and not a pointer to output.
        ([{"cmd": "", "ok": True, "output_ref": "logs/ruff.txt"}], "cmd", 0),
        ([{"cmd": RUFF, "ok": True, "output_ref": ""}], "output_ref", 0),
        # The offending item is not the first, so `index` has to be a position.
        (
            [{"cmd": RUFF, "ok": True, "output_ref": "logs/ruff.txt"}, {"cmd": PYRIGHT}],
            "ok",
            1,
        ),
    )
    for items, field, position in asks:
        error = _door_error(
            _call(
                token,
                "complete_attempt",
                {"attempt_id": attempt, "outcome": "success", "verification_results": items},
            )
        )
        assert error["code"] == "MALFORMED_ARGUMENT", f"the door refused without a name: {error}"
        assert error["details"] == {
            "index": position,
            "item": items[position],
            "field": field,
        }, f"the refusal does not name the item it refused: {error}"
        assert "legal" not in error, f"the verdict words leaked into a service refusal: {error}"

    # The same hollow item under an outcome that is never asked for coverage: the
    # *shape* is asked for every outcome, because docs/03 types the column
    # whatever the verdict is — an item with no `ok` does not report a failure
    # either. The lease is still live here, so this ask is refused against the
    # very row every ask above was refused against.
    failed = _door_error(
        _call(
            token,
            "complete_attempt",
            {
                "attempt_id": attempt,
                "outcome": "failure",
                "verification_results": [{"cmd": RUFF}],
            },
        )
    )
    assert failed["code"] == "MALFORMED_ARGUMENT", f"a failure stored a hollow item: {failed}"
    assert failed["details"]["field"] == "ok", failed

    # And every refusal stored nothing: the attempt is still the live lease it was,
    # holding no report, so the same `attempt_id` is still open to a well-formed ask.
    assert _stored(attempt) == before, "a refused report moved the attempt row"

    # The way out is the same call, well-formed: no second attempt is charged.
    closed = _call(
        token,
        "complete_attempt",
        {
            "attempt_id": attempt,
            "outcome": "success",
            "verification_results": [{"cmd": RUFF, "ok": True, "output_ref": "no lint errors"}],
        },
    )
    assert "error" not in closed, f"the well-formed report was refused: {closed}"
    assert _stored(attempt)["status"] == "completed"
    assert [item["cmd"] for item in _stored(attempt)["reported"]] == [RUFF]


def test_both_doors_answer_one_guard_with_one_body(call) -> None:
    """One guard, both doors: the two refusals are compared to **each other**.

    The terminal types a verdict entry as `cmd|ok|output_ref`, so the asks it can
    hand to the service are the empty ones the transport does not refuse: `'|ok|ref'`
    parses into `{"cmd": "", "ok": true, "output_ref": "ref"}`. That is byte for byte
    the ask the door carries as a dict. An equal pair of bodies is the proof that one
    `attempts.service.complete` read the shape for both, and that neither door holds a
    check of its own; a pair that differs is a guard that moved into a transport.
    """

    token = _agent(call, "shape-both")
    _key, attempt = _live_attempt(call, "shape-both", f"{RUFF}|lint must stay clean")
    before = _stored(attempt)

    pairs = (
        ("|ok|logs/ruff.txt", {"cmd": "", "ok": True, "output_ref": "logs/ruff.txt"}, "cmd"),
        (
            f"{RUFF}|ok|",
            {"cmd": RUFF, "ok": True, "output_ref": ""},
            "output_ref",
        ),
    )
    for typed, sent, field in pairs:
        code, _body, err = _complete_at_terminal(call, attempt, "success", typed)
        assert code == 1, f"the terminal accepted a hollow verification entry: {typed}"
        at_terminal = _terminal_error(err)
        at_door = _door_error(
            _call(
                token,
                "complete_attempt",
                {
                    "attempt_id": attempt,
                    "outcome": "success",
                    "verification_results": [sent],
                },
            )
        )
        assert at_terminal == at_door, (
            f"the two doors refuse the same ask differently:\n{at_door}\n{at_terminal}"
        )
        assert at_door["code"] == "MALFORMED_ARGUMENT"
        assert at_door["details"] == {"index": 0, "item": sent, "field": field}, at_door

    assert _stored(attempt) == before, "a refused report moved the attempt row"


def test_the_terminal_still_refuses_its_own_grammar_before_the_service_sees_it(
    call, refusal_code
) -> None:
    """`the-cli-still-parses-first`: the transport keeps its check and its shape.

    A two-field entry (`cmd|note`, the *declaration* grammar typed into the verdict
    slot) and a slot holding a word from neither verdict list are both refused by the
    CLI, exactly as `tests/test_verification_report.py` pins them — and the service
    guard never ran, which the body shows: the transport's `details` are
    `entry`/`expected` (plus `slot`) and its `legal` is the closed set of verdict
    words, while the service's are `index`/`item`/`field` and carry no `legal`.
    """

    _token = _agent(call, "shape-cli")
    _key, attempt = _live_attempt(call, "shape-cli", f"{RUFF}|lint must stay clean")
    before = _stored(attempt)

    for entry, extra in (
        (f"{RUFF}|no lint errors", {"entry", "expected"}),
        (f"{RUFF}|maybe|no lint errors", {"entry", "expected", "slot"}),
    ):
        code, _body, err = _complete_at_terminal(call, attempt, "success", entry)
        assert code == 1, f"the terminal accepted {entry!r}"
        assert refusal_code(err) == "MALFORMED_ARGUMENT", err
        error = _terminal_error(err)
        assert set(error["details"]) == extra, f"the service answered this one: {error}"
        assert "index" not in error["details"] and "item" not in error["details"], error
        assert error["legal"], "the verdict words belong in the transport's answer"

    assert _stored(attempt) == before, "a refused entry reached the row anyway"


def test_a_reported_command_nobody_declared_is_stored_and_not_refused(call) -> None:
    """Shape is one job, coverage the other: over-coverage is a stored fact.

    The card declares one command; the report names it and one more. Nothing here is
    a refusal — under-coverage already has `INCOMPLETE_VERIFICATION` and
    over-coverage has no code, and moving the gate's question into the shape guard
    would refuse an honest report. The extra item lands in the row, and the
    `review_queue` door still answers on the declared set alone.
    """

    producer = "shape-extra"
    token = _agent(call, producer)
    key, attempt = _live_attempt(call, producer, f"{RUFF}|lint must stay clean")

    answer = _call(
        token,
        "complete_attempt",
        {
            "attempt_id": attempt,
            "outcome": "success",
            "verification_results": [
                {"cmd": RUFF, "ok": True, "output_ref": "no lint errors"},
                {"cmd": PYRIGHT, "ok": True, "output_ref": "types checked too"},
            ],
        },
    )
    assert "error" not in answer, f"the door refused an honest over-report: {answer}"
    reported = _stored(attempt)["reported"]
    assert [item["cmd"] for item in reported] == [RUFF, PYRIGHT], reported
    assert reported[1]["output_ref"] == "types checked too", reported

    code, moved, err = _move(call, key, producer, "review_queue")
    assert code == 0, f"the undeclared item stranded the card at the gate: {err}"
    assert moved["stage"] == "review_queue"


def test_an_honest_failure_is_stored_as_a_failure_at_both_doors(call) -> None:
    """`a-legal-failure-is-still-a-failure`: a real `false` is evidence, not a refusal.

    The guard asks for a boolean, never for a green one. An item reported `ok: false`
    closes the attempt, is stored as `false` (not as a word, not as a missing key),
    and the card stays out of `review_queue` because the gate asks each declared
    command for a passed verdict — the rule KBN-33 promised not to weaken. The CLI's
    verdict word `failed` is the same ask typed at the other door, and it lands as the
    same boolean.
    """

    producer = "shape-honest"
    token = _agent(call, producer)
    key, attempt = _live_attempt(
        call, producer, f"{RUFF}|lint must stay clean", f"{PYRIGHT}|types must stay clean"
    )

    answer = _call(
        token,
        "complete_attempt",
        {
            "attempt_id": attempt,
            "outcome": "success",
            "verification_results": [
                {"cmd": RUFF, "ok": True, "output_ref": "no lint errors"},
                {"cmd": PYRIGHT, "ok": False, "output_ref": "2 type errors"},
            ],
        },
    )
    assert "error" not in answer, f"an honest failed verdict was refused: {answer}"
    row = _stored(attempt)
    assert row["status"] == "completed" and row["outcome"] == "success"
    assert row["reported"][1] == {"cmd": PYRIGHT, "ok": False, "output_ref": "2 type errors"}
    assert row["reported"][1]["ok"] is False, "the stored verdict is not a boolean false"

    code, _body, err = _move(call, key, producer, "review_queue")
    assert code == 1, "the review_queue door let a failing verdict through"
    error = _terminal_error(err)
    assert error["code"] == "ILLEGAL_MOVE", error
    assert "did not pass as reported" in error["message"], error
    assert error["details"] == {"declared": DECLARED, "not_ok": [PYRIGHT]}, error
    assert _stored(attempt) == row, "the refused move rewrote the stored verdict"

    # The same verdict typed at the terminal: the CLI turns its word into a bool,
    # so the two doors store one shape and not two.
    key2, attempt2 = _live_attempt(call, producer, f"{RUFF}|lint must stay clean")
    code, _body, err = _complete_at_terminal(
        call, attempt2, "success", f"{RUFF}|failed|2 lint errors"
    )
    assert code == 0, f"the terminal refused an honest failure: {err}"
    assert _stored(attempt2)["reported"] == [
        {"cmd": RUFF, "ok": False, "output_ref": "2 lint errors"}
    ]
    code, _body, err = _move(call, key2, producer, "review_queue")
    assert code == 1, "the review_queue door let a terminal-typed failure through"
    assert _terminal_error(err)["details"]["not_ok"] == [RUFF]


def test_a_closed_attempt_is_never_refused_retroactively_for_its_shape(call) -> None:
    """Idempotency outranks shape: the guard sits after the early return.

    A completed attempt is an audit record. Re-sending it with a hollow item
    re-answers the same row instead of turning a retry after a lost response into a
    refusal against a record that no verb amends — and the stored report is still the
    one the closing call wrote.
    """

    token = _agent(call, "shape-idem")
    _key, attempt = _live_attempt(call, "shape-idem", f"{RUFF}|lint must stay clean")
    closed = _call(
        token,
        "complete_attempt",
        {
            "attempt_id": attempt,
            "outcome": "success",
            "verification_results": [{"cmd": RUFF, "ok": True, "output_ref": "no lint errors"}],
        },
    )
    assert "error" not in closed, f"the well-formed report was refused: {closed}"

    again = _call(
        token,
        "complete_attempt",
        {"attempt_id": attempt, "outcome": "success", "verification_results": [{"cmd": RUFF}]},
    )
    assert "error" not in again, f"a retry against a closed attempt was refused: {again}"
    assert again["status"] == "completed"
    assert [item["cmd"] for item in _stored(attempt)["reported"]] == [RUFF]
