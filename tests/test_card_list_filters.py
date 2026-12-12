"""KBN-43: the card listing can be asked about labels and flags, at both doors.

The board has written labels onto cards since M0 (`card add --label`) and flags
through `flag_card` — `needs_human` among them, the flag docs/02 says only a
human may clear — and yet the only card listing either door answers filtered by
stage and domain alone. So the fact the board stores most carefully ("this card
is for a human", "this card belongs to that kind of work") was reachable only
through a store read the board itself forbids (docs/09: clients get verbs), and
an owner writing the queue list had to open JSON columns by hand to tell eight
ready cards apart.

One read path again, both doors forwarding to `cards.service.list_rows`
(→ `list_stage`), compared against each other rather than to hand-written
expectations throughout:

* **label filter** — returns exactly the cards carrying it, and combines with
  `--stage` and `--domain` without replacing them (acceptance
  `filter-by-label`);
* **flag filter** — `needs_human` answers only the human-only cards, and a
  defined flag no card carries answers the empty list, which docs/06 names a
  true fact about the board (acceptance `filter-by-flag`);
* **unknown-name refuses** — a filter naming a flag outside `FLAG_KEYS` or a
  label no card in the project carries answers `UNKNOWN_FLAG` /
  `UNKNOWN_LABEL` with the rejected value and the `known` list the caller can
  pick from, and **stdout carries no list** — an empty list is a claim about
  the board and a typo'd filter would make it false. The label resolves
  *before* the other filters, so a known label narrowed to nothing still
  answers the empty list while an unknown one is refused even behind a stage
  that would have emptied the answer anyway; `blocked_by` is refused as a
  filter even on a board where cards really carry that link, because a link
  is not a flag (06-conventions) (acceptance `unknown-name-refuses`);
* **filters narrow, never replace** — queue order decides first, the open
  `blocked_by` exclusion is unconditional under any filter, and `limit` cuts
  the same queue it cut before (docs/06's `list_cards` row, verbatim).

The compact row is unchanged: the same five fields, and this suite pins them so
a filter cannot smuggle descriptions into the listing.

KBN-53 extended this file with the half scoping left open: a listing that names
no project. The terminal's `--project` is required, so an ask that types none is
answered with argparse usage text on stderr and exit 2 — the same answer
`card next` already gives — and the rows one project answers are never another
project's at either door, the `known` vocabulary of a refused label included.
The unscoped read those doors used to reach is gone from the service layer, so a
caller cannot build it (acceptance A1-A4).

A test that drives the CLI stays synchronous — the CLI runs its own event loop,
so the wire work is reached through `asyncio.run` around a helper
(tests/test_mcp_tools.py).
"""

import asyncio
import inspect
import io
import json
from contextlib import redirect_stderr, redirect_stdout

import httpx2
import pytest
from kabanai.cli import main
from kabanai.core.config import resolve_system_settings
from kabanai.mcp import Door
from kabanai.modules.cards.models import FLAG_KEYS
from kabanai.modules.cards.repo import distinct_labels, list_cards
from kabanai.modules.cards.service import list_rows, list_stage
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The compact projection docs/06's `list_cards` row names — pinned here so a
#: filter cannot quietly widen the row the queue and `card list` depend on.
ROW = {"key", "title", "priority", "stage", "min_level"}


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


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _card(
    call,
    title: str,
    *,
    label: str | None = None,
    domain: str | None = None,
    priority: int | None = None,
) -> str:
    """One more card in `kaban`, created the way a human creates one: the CLI."""

    argv = ["card", "add", "--project", "kaban", "--actor", "llipox", "--title", title]
    if label is not None:
        argv += ["--label", label]
    if domain is not None:
        argv += ["--domain", domain]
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


def _door_list(token: str, **filters: object) -> dict:
    """`list_cards` through the MCP door; `limit` is required at that door."""

    return _call(token, "list_cards", {"project": "kaban", "limit": 50, **filters})


def _cli_list(call, **flags: str) -> tuple[int, dict[str, object], str]:
    """`card list` at the terminal, with one value per filter, not repeatable."""

    argv = ["card", "list", "--project", "kaban"]
    for name, value in flags.items():
        argv += [f"--{name.replace('_', '-')}", value]
    return call(argv)


def test_the_label_filter_answers_the_cards_carrying_it_at_both_doors(played, call) -> None:
    """Acceptance `filter-by-label`, first half: exactly the cards carrying it.

    Four `kaban` cards: two carry `translation` and walk to `ready`, one carries
    it and stays in `backlog`, one carries nothing. The unfiltered listing shows
    all four exist in the same project, so the filtered answer cannot be the read
    losing rows. Then both doors are compared row-for-row — full dicts, not just
    keys — because a door that reimplemented the query would drift exactly where
    a key-only comparison is blind.
    """

    worker = _agent(call, "label-reader", 1)
    ready_a = _card(call, "translation queue card a", label="translation", priority=0)
    plain = _card(call, "a card with no label at all", priority=1)
    ready_docs = _card(
        call, "translation card of the docs domain", label="translation", domain="docs", priority=2
    )
    waiting = _card(call, "a translation card still in backlog", label="translation")
    for key in (ready_a, plain, ready_docs):
        _to_ready(call, key)

    unfiltered = _door_list(worker)["cards"]
    assert {row["key"] for row in unfiltered} == {"KBN-1", ready_a, plain, ready_docs, waiting}, (
        f"the unfiltered listing is not what the filtered one narrows: {unfiltered}"
    )

    door = _door_list(worker, label="translation")
    code, terminal, err = _cli_list(call, label="translation")
    assert code == 0, f"the terminal refused its own filter: {err}"
    assert terminal == door["cards"], (
        "the two doors do not answer the same filtered rows, so they are not one read path: "
        f"mcp={door['cards']} cli={terminal}"
    )
    # Queue order is the queue's own (priority, then stage, then key): the
    # priority-2 `backlog` carrier sorts before the priority-2 `ready` one.
    assert [row["key"] for row in door["cards"]] == [ready_a, waiting, ready_docs], (
        f"the label filter dropped a carrier or invented a row: {door['cards']}"
    )
    assert plain not in [row["key"] for row in door["cards"]], (
        "a card carrying no label joined the answer of the label that is not on it"
    )
    for row in door["cards"]:
        assert set(row) == ROW, f"the filter widened the compact row docs/06 fixes: {row}"


def test_the_label_filter_combines_with_stage_and_domain(played, call) -> None:
    """Acceptance `filter-by-label`, second half: combined, not replaced.

    The same `translation` label narrowed three ways: `stage=ready` drops the
    `backlog` carrier, `domain=docs` leaves the one docs-domain card, and both
    together leave exactly one row. A label that resolves but whose stage/domain
    intersection is empty answers the **empty list** at both doors — docs/06
    names that a true fact about the board — while the unfiltered queue still
    carries all four carriers somewhere, so the empty list cannot mean "the
    filter matched no such label".
    """

    worker = _agent(call, "label-combiner", 1)
    ready_a = _card(call, "translation queue card a", label="translation", priority=0)
    ready_docs = _card(
        call, "translation card of the docs domain", label="translation", domain="docs", priority=2
    )
    waiting = _card(call, "a translation card still in backlog", label="translation")
    for key in (ready_a, ready_docs):
        _to_ready(call, key)

    in_ready = _door_list(worker, stage="ready", label="translation")
    code, terminal, err = _cli_list(call, stage="ready", label="translation")
    assert code == 0, f"the terminal refused the combined filter: {err}"
    assert terminal == in_ready["cards"], (
        f"the doors disagree on stage+label: {in_ready} {terminal}"
    )
    assert [row["key"] for row in in_ready["cards"]] == [ready_a, ready_docs], (
        f"stage+label did not drop the backlog carrier: {in_ready['cards']}"
    )

    by_domain = _door_list(worker, stage="ready", domain="docs", label="translation")
    code, terminal, err = _cli_list(call, stage="ready", domain="docs", label="translation")
    assert code == 0, f"the terminal refused the three-filter ask: {err}"
    assert terminal == by_domain["cards"], f"the doors disagree on stage+domain+label: {by_domain}"
    assert [row["key"] for row in by_domain["cards"]] == [ready_docs], (
        f"domain did not narrow what stage+label answered: {by_domain['cards']}"
    )

    nothing = _door_list(worker, stage="in_review", label="translation")
    code, terminal, err = _cli_list(call, stage="in_review", label="translation")
    assert code == 0, f"a resolved label with nothing left was refused, not answered: {err}"
    assert nothing == {"cards": []}, f"the empty intersection answered something else: {nothing}"
    assert terminal == [], "the terminal printed a row for an intersection the board has none of"
    assert waiting in [row["key"] for row in _door_list(worker, label="translation")["cards"]], (
        "the label itself stopped resolving, so the empty list above proved nothing"
    )


def test_the_flag_filter_shows_only_the_cards_carrying_it(played, call) -> None:
    """Acceptance `filter-by-flag`: `needs_human` answers the human-only cards.

    Three ready cards, one flagged `needs_human` through the door that writes
    flags (`flag_card`), one flagged `risk`, one clean. `--flag needs_human`
    answers exactly the first — the flag docs/02 says only a human may clear —
    and `--flag risk` exactly the second: the filter reads the `flags` column
    that already exists (docs/03), inventing no row and hiding none. Both doors,
    compared to each other, and the human-only card is missing from nothing
    else: it is in the unfiltered queue, because a flag does not drop a card
    from a listing — only an open `blocked_by` link does (02-rules).
    """

    worker = _agent(call, "flag-reader", 1)
    human_only = _card(call, "a card only a human may take", priority=0)
    risky = _card(call, "a card flagged risky", priority=1)
    clean = _card(call, "a card with no flag at all", priority=2)
    for key in (human_only, risky, clean):
        _to_ready(call, key)
    for key, flag in ((human_only, {"needs_human": True}), (risky, {"risk": "high"})):
        answer = _call(
            str(played["tokens"]["kaban"]), "flag_card", {"card_key": key, "set": flag}
        )
        assert answer.get("key") == key, f"the board refused its own flag write: {answer}"

    door = _door_list(worker, stage="ready", flag="needs_human")
    code, terminal, err = _cli_list(call, stage="ready", flag="needs_human")
    assert code == 0, f"the terminal refused its own flag filter: {err}"
    assert terminal == door["cards"], (
        f"the two doors answer different rows for one flag: mcp={door['cards']} cli={terminal}"
    )
    assert [row["key"] for row in door["cards"]] == [human_only], (
        f"the needs_human filter was not the human-only card alone: {door['cards']}"
    )

    risk_door = _door_list(worker, stage="ready", flag="risk")
    code, risk_cli, err = _cli_list(call, stage="ready", flag="risk")
    assert code == 0, f"the terminal refused the risk filter: {err}"
    assert risk_cli == risk_door["cards"], f"the doors disagree on the risk flag: {risk_door}"
    assert [row["key"] for row in risk_door["cards"]] == [risky], (
        f"the risk filter answered the other flags' cards: {risk_door['cards']}"
    )

    queue = [row["key"] for row in _door_list(worker, stage="ready")["cards"]]
    assert queue == [human_only, risky, clean], (
        f"the flags moved a card out of the unfiltered queue, so the filter above "
        f"hid a row that was never there: {queue}"
    )


def test_a_defined_flag_nobody_carries_answers_the_empty_list(played, call) -> None:
    """The other half of docs/06's flag row: defined, carried by nobody, empty — not refused.

    `suggest_split` is one of the flags this build defines; no card on this board
    carries it. That is a true fact, and an empty list is the only honest answer:
    refusing it would make the filter itself the suspect when the board is what
    came up short. The exit code is 0 and both doors answer the empty answer
    while the same queue is non-empty unfiltered.
    """

    worker = _agent(call, "flag-empty", 1)
    card = _card(call, "a card that carries no flag", priority=0)
    _to_ready(call, card)

    door = _door_list(worker, stage="ready", flag="suggest_split")
    assert door == {"cards": []}, f"a defined flag nobody carries was not answered empty: {door}"
    code, terminal, err = _cli_list(call, stage="ready", flag="suggest_split")
    assert code == 0, f"the terminal exited non-zero on a true empty answer: {err}"
    assert terminal == [], f"the terminal invented rows for an absent flag: {terminal}"
    assert [row["key"] for row in _door_list(worker, stage="ready")["cards"]] == [card], (
        "the queue itself was empty, so the empty flag answer above proved nothing"
    )


def test_an_unknown_label_refuses_by_name_and_prints_no_list(played, call, refusal_code) -> None:
    """Acceptance `unknown-name-refuses`, first half: `UNKNOWN_LABEL`.

    A typo'd filter must never answer the empty list — the empty list is a claim
    about the board and the typo would make it false — so the refusal names the
    rejected value and carries the `known` list the caller can pick from, in
    `details` and as `legal`. At the terminal the refusal is all there is:
    stdout carries no list at all. And the label resolves **before** the other
    filters apply: behind a stage whose answer would be empty anyway, an unknown
    label is still refused while a known one is still answered empty.
    """

    worker = _agent(call, "label-refuser", 1)
    carried = _card(call, "a card carrying the only label here", label="translation")
    plain = _card(call, "a card with no label", priority=1)
    _to_ready(call, carried)
    _to_ready(call, plain)

    ghost = "translaton"
    door = _door_list(worker, label=ghost)
    assert door.get("error", {}).get("code") == "UNKNOWN_LABEL", (
        f"an unknown label was not refused by name: {door}"
    )
    assert "cards" not in door, (
        f"the door answered a list for a filter that resolves to nothing: {door}"
    )
    assert door["error"]["details"]["label"] == ghost, (
        f"the refusal did not name the label its caller wrote: {door['error']}"
    )
    assert door["error"]["details"]["known"] == ["translation"], (
        f"the refusal did not carry the labels this project carries: {door['error']}"
    )
    assert door["error"]["legal"] == door["error"]["details"]["known"], (
        f"the refusal's `legal` is not the known list the caller can pick from: {door['error']}"
    )
    assert ghost in door["error"]["message"], "the refusal message hid the label it refused"

    code, body, err = _cli_list(call, label=ghost)
    assert code == 1, f"the terminal exited clean on a label no card carries: {body}"
    assert refusal_code(err) == "UNKNOWN_LABEL", f"the terminal refused with another code: {err}"
    refused = json.loads(err)["error"]
    assert refused["details"] == door["error"]["details"], (
        f"the doors name different facts about one refused label: mcp={door['error']} cli={refused}"
    )
    assert body == {}, f"the terminal printed a list beside its refusal: {body}"

    # Resolves before the other filters: a known label narrowed to nothing is an
    # empty answer; an unknown one behind that same impossible stage is refused.
    empty_known = _door_list(worker, stage="in_review", label="translation")
    assert empty_known == {"cards": []}, (
        f"a known label with nothing at that stage was not answered empty: {empty_known}"
    )
    behind_stage = _door_list(worker, stage="in_review", label=ghost)
    assert behind_stage.get("error", {}).get("code") == "UNKNOWN_LABEL", (
        f"the label resolved only after the stage emptied the queue: {behind_stage}"
    )

    # The registry is the project's: the label exists in `kaban` and `kaban`
    # alone, so the same word refuses at the other project with *its* known set.
    other = _call(str(played["tokens"]["kild"]), "list_cards", {"project": "kild", "limit": 50})
    assert [row["key"] for row in other["cards"]] == ["KLD-1"], (
        f"the other project does not answer its own unfiltered listing: {other}"
    )
    scoped = _call(
        str(played["tokens"]["kild"]),
        "list_cards",
        {"project": "kild", "limit": 50, "label": "translation"},
    )
    assert scoped.get("error", {}).get("code") == "UNKNOWN_LABEL", (
        f"a label carried only by `kaban` was not unknown to `kild`: {scoped}"
    )
    assert "translation" not in json.dumps(scoped["error"]["details"]["known"]), (
        f"the known list leaked another project's labels into the refusal: {scoped['error']}"
    )


def test_an_unknown_flag_refuses_and_blocked_by_stays_a_link(played, call, refusal_code) -> None:
    """Acceptance `unknown-name-refuses`, second half: `UNKNOWN_FLAG`.

    `blocked_by` is refused as a filter **on a board where a card really carries
    that link** — a flag filter could only be confused with a link filter by an
    implementation that never learned they are different rows (06-conventions:
    *a link, not a flag*), and the exclusion this listing already performs
    unconditionally is where the link fact decides. The `known` list is compared
    to `FLAG_KEYS` itself, not to a literal, so a flag added to the registry
    joins the answer instead of breaking this file. `legal` repeats it.
    """

    worker = _agent(call, "flag-refuser", 1)
    blocker = _card(call, "the card that blocks", priority=0)
    blocked = _card(call, "the card carrying the link", priority=1)
    _to_ready(call, blocker)
    _to_ready(call, blocked)
    link = _call(
        worker, "flag_card", {"card_key": blocked, "set": {"blocked_by": blocker}}
    )
    assert link.get("key") == blocked, f"the board refused its own link write: {link}"

    for name in ("blocked_by", "nosuchflag"):
        door = _door_list(worker, flag=name)
        assert door.get("error", {}).get("code") == "UNKNOWN_FLAG", (
            f"the filter {name!r} was not refused as an unknown flag: {door}"
        )
        assert "cards" not in door, f"the door answered a list for an unknown flag: {door}"
        assert door["error"]["details"]["flag"] == name, (
            f"the refusal did not name the flag its caller wrote: {door['error']}"
        )
        assert door["error"]["details"]["known"] == sorted(FLAG_KEYS), (
            f"the known list is not the flag registry this build writes: {door['error']}"
        )
        assert door["error"]["legal"] == sorted(FLAG_KEYS), (
            f"the refusal's `legal` is not the flag set the caller can pick from: {door['error']}"
        )
        code, body, err = _cli_list(call, flag=name)
        assert code == 1, f"the terminal exited clean on the flag {name!r}: {body}"
        assert refusal_code(err) == "UNKNOWN_FLAG", f"the terminal refused with another code: {err}"
        assert json.loads(err)["error"]["details"] == door["error"]["details"], (
            f"the doors name different facts about the refused flag {name!r}: {door['error']}"
        )
        assert body == {}, f"the terminal printed a list beside its refusal: {body}"

    queue = [row["key"] for row in _door_list(worker, stage="ready")["cards"]]
    assert queue == [blocker], (
        f"the open link did not drop the blocked card from the queue this refusal "
        f"is beside: {queue}"
    )


def test_filters_narrow_the_queue_without_replacing_its_order_or_its_cut(
    played, call
) -> None:
    """docs/06's combination rule, stated as data: order first, exclusion always, `limit` last.

    Six ready cards inside the board's own priority band (0..3, so two ties
    force the queue's key tie-break to decide as well), all labeled `queue` but
    one, plus an open blocker whose target the link holds out. The unfiltered
    queue proves the order the row fixes and the exclusion it fixes; the
    labeled listing is compared to it as a **subsequence** — filters remove rows
    from the queue's decision, they never reorder it or smuggle the blocked card
    back — and `--limit 2` of the filtered queue is the head of the filtered
    queue uncut: the same cut the unfiltered listing suffers, applied to what
    survives the filters. The two doors are compared at every step.
    """

    worker = _agent(call, "queue-shaper", 1)
    blocker = _card(call, "the open blocker", priority=1)
    first = _card(call, "first in queue order", label="queue", priority=0)
    blocked = _card(call, "labeled but held by an open link", label="queue", priority=1)
    third = _card(call, "third in queue order", label="queue", priority=2)
    unlabeled = _card(call, "in the queue but not labeled", priority=2)
    labeled_last = _card(call, "labeled and last", label="queue", priority=3)
    for key in (blocker, first, blocked, third, unlabeled, labeled_last):
        _to_ready(call, key)
    assert _call(
        worker, "flag_card", {"card_key": blocked, "set": {"blocked_by": blocker}}
    ).get("key") == blocked, "the board refused the link that should hold a card out"

    full = _door_list(worker, stage="ready")["cards"]
    assert [row["key"] for row in full] == [first, blocker, third, unlabeled, labeled_last], (
        f"the queue order or the blocked exclusion changed before any filter did: {full}"
    )
    code, full_cli, err = _cli_list(call, stage="ready")
    assert code == 0, f"the unfiltered listing refused: {err}"
    assert full_cli == full, f"the doors disagree on the queue itself: mcp={full} cli={full_cli}"

    filtered = _door_list(worker, stage="ready", label="queue")
    assert [row["key"] for row in filtered["cards"]] == [first, third, labeled_last], (
        f"the label filter reordered rows or let the blocked card back: {filtered['cards']}"
    )
    code, filtered_cli, err = _cli_list(call, stage="ready", label="queue")
    assert code == 0, f"the labeled listing refused: {err}"
    assert filtered_cli == filtered["cards"], (
        f"the doors disagree on the labeled queue: mcp={filtered['cards']} cli={filtered_cli}"
    )
    full_keys = [row["key"] for row in full]
    kept = [row["key"] for row in filtered["cards"]]
    assert [k for k in full_keys if k in kept] == kept, (
        f"the filtered rows are not a subsequence of the queue's own order: "
        f"queue={full_keys} kept={kept}"
    )
    assert blocked not in kept, "a filter let a card an open link holds back into the answer"

    cut = _door_list(worker, stage="ready", label="queue", limit=2)
    assert cut["cards"] == filtered["cards"][:2], (
        f"limit no longer cuts the same queue the filters survived: cut={cut['cards']} "
        f"full={filtered['cards']}"
    )
    uncut_cut = _door_list(worker, stage="ready", limit=2)
    assert uncut_cut["cards"] == full[:2], (
        f"the unfiltered cut moved off the queue head: {uncut_cut['cards']}"
    )
    code, cut_cli, err = _cli_list(call, stage="ready", label="queue", limit="2")
    assert code == 0, f"the terminal refused a limit beside a filter: {err}"
    assert cut_cli == cut["cards"], f"the doors disagree on the same cut: mcp={cut} cli={cut_cli}"


def _grammar_ask(board: str, argv: list[str]) -> tuple[int | str | None, str, str]:
    """A terminal ask whose argparse answer is readable rather than swallowed.

    conftest's `cli` returns (code, stdout, stderr) only when the call *returned*: a
    parser error raises SystemExit out of its redirects, and the usage text — which is
    the whole answer KBN-53 pins — leaves with the buffer. So this test owns its own
    redirects around `kabanai.cli.main` and hands the SystemExit's own code back (the
    same way tests/test_card_update_cli.py reads it), which the caller compares to 2.
    """

    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err), pytest.raises(SystemExit) as stop:
        main(["--db", board, *argv])
    return stop.value.code, out.getvalue(), err.getvalue()


def _rows_of(answer: dict | list) -> list[dict]:
    """The rows of a listing answer, whichever door printed it.

    The MCP door answers `{"cards": [...]}`, while the terminal prints the row array as
    its whole body — and `_cli_list` keeps the pre-existing annotation that calls that
    body a dict. A test that wants one field of one row has to say which shape it holds,
    so it says it once here instead of re-typing a helper the rest of the suite leans on.
    """

    rows = answer["cards"] if isinstance(answer, dict) else answer
    assert isinstance(rows, list), f"a listing answered no row array: {answer}"
    found = [row for row in rows if isinstance(row, dict)]
    assert len(found) == len(rows), f"a listing row was not an object: {rows}"
    return found


def _keys_of(answer: dict | list) -> list[str]:
    """The card keys a listing answered, in the order it answered them."""

    return [str(row["key"]) for row in _rows_of(answer)]


async def _wire_ask(token: str, tool: str, arguments: dict) -> tuple[bool, dict | None]:
    """One wire ask that may be answered with an error instead of content.

    `_call` insists the door returned structured content, which is the right pin for an
    ask the door accepted. An ask that names no project has to be read for the rows it
    does **not** answer, so this variant hands both halves of the answer back untouched.
    """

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
    """The same call from a synchronous test (see `_call`)."""

    return asyncio.run(_wire_ask(token, tool, arguments))


def _card_in(
    call,
    project: str,
    actor: str,
    title: str,
    *,
    label: str | None = None,
) -> str:
    """A card in a named project, the way that project's human creates one."""

    argv = ["card", "add", "--project", project, "--actor", actor, "--title", title]
    if label is not None:
        argv += ["--label", label]
    code, body, err = call(argv)
    assert code == 0, f"the board refused the {project} card: {err}"
    return str(body["key"])


def test_a_listing_that_names_no_project_is_a_grammar_error(played, board) -> None:
    """Acceptance A1, first half: the terminal asks for a project or prints usage.

    docs/06 types `list_cards` with `project` given, and the terminal was the one door
    that let it be dropped — the card's own repro is `card list --stage backlog`
    answering `PKB-1` beside the `KBN` rows. The answer it gives is argparse's: usage
    text on stderr, exit 2, no rows on stdout. It is compared to `card next`, whose
    `--project` was always required, because the card owes "the same answer `card next`
    already gives" and forbids inventing a refusal code for an omitted flag. The usage
    line itself is part of the pin: `--project` is printed unbracketed there, which is
    how the grammar says the flag is not optional.
    """

    required = "the following arguments are required: --project"

    code, out, err = _grammar_ask(board, ["card", "list", "--stage", "backlog"])
    assert code == 2, f"an unscoped listing answered something else: code={code} stdout={out}"
    assert required in err, f"the answer did not name the missing flag: {err}"
    usage = err.split("error:")[0]
    assert "--project" in usage and "[--project" not in usage, (
        f"the usage line still shows --project as optional: {usage}"
    )
    assert out == "", f"the terminal printed rows beside its grammar error: {out}"

    next_code, next_out, next_err = _grammar_ask(board, ["card", "next", "--actor", "llipox"])
    assert next_code == 2, f"`card next` no longer answers its own grammar error: {next_err}"
    assert required in next_err, f"`card next` names the same omission differently: {next_err}"
    assert required in err.split("error:")[1], (
        f"the two verbs do not end on the same sentence: list={err!r} next={next_err!r}"
    )
    assert out == next_out == "", "a verb printed rows for a flag it was never given"


def test_each_project_answers_only_its_own_rows_at_both_doors(played, call) -> None:
    """Acceptance A1, second half, and A4's row: a listing is one project's listing.

    The fixture board carries one card in each project. `card list --project kaban` and
    the MCP `list_cards` for `kaban` answer the same rows, and `--project kild` with the
    `kild` token answers the same *other* rows — each door pair compared to itself, the
    two projects compared to each other, and the two key sets disjoint. The rows keep
    exactly the five fields docs/06 names, no `project` among them: the scope is what
    answers "which project is this row in", not a new key (ruling 4). The MCP door's own
    half — an ask with no `project` at all — is read here as behavior, not only as the
    schema pin in tests/test_mcp_tools.py.
    """

    kaban_token = str(played["tokens"]["kaban"])
    kild_token = str(played["tokens"]["kild"])

    kaban_mcp = _door_list(kaban_token)["cards"]
    kild_mcp = _call(kild_token, "list_cards", {"project": "kild", "limit": 50})["cards"]
    code, kaban_cli, err = _cli_list(call)
    assert code == 0, f"the scoped terminal listing refused: {err}"
    kild_code, kild_cli, kild_err = call(["card", "list", "--project", "kild"])
    assert kild_code == 0, f"the terminal refused the other project's listing: {kild_err}"

    assert kaban_cli == kaban_mcp, f"the doors disagree on `kaban`: cli={kaban_cli} mcp={kaban_mcp}"
    assert kild_cli == kild_mcp, f"the doors disagree on `kild`: cli={kild_cli} mcp={kild_mcp}"
    assert _keys_of(kaban_cli) == ["KBN-1"], (
        f"the terminal did not answer exactly `kaban`s own card: {kaban_cli}"
    )
    assert _keys_of(kild_cli) == ["KLD-1"], (
        f"the terminal did not answer exactly `kild`s own card: {kild_cli}"
    )
    assert _keys_of(kaban_mcp) == ["KBN-1"], (
        f"the door did not answer exactly `kaban`s own card: {kaban_mcp}"
    )
    assert _keys_of(kild_mcp) == ["KLD-1"], (
        f"the door did not answer exactly `kild`s own card: {kild_mcp}"
    )
    kaban_keys = set(_keys_of(kaban_cli))
    kild_keys = set(_keys_of(kild_cli))
    assert not kaban_keys & kild_keys, (
        f"the two projects answer a row in common: {kaban_keys} {kild_keys}"
    )
    for row in [*_rows_of(kaban_cli), *_rows_of(kild_cli)]:
        assert set(row) == ROW, f"the listing widened the row docs/06 fixes: {row}"
        assert "project" not in row, f"a row had to say which project it is in: {row}"

    refused, content = _ask(kaban_token, "list_cards", {"limit": 50})
    assert refused, f"the door answered an ask that named no project: {content}"
    assert content is None or "cards" not in content, (
        f"the door answered rows for a project-less ask: {content}"
    )


def test_a_named_project_that_does_not_resolve_is_refused_at_both_doors(
    played, call, refusal_code
) -> None:
    """The other half of naming a project: a name that resolves to nothing.

    With the resolution unconditional, `UNKNOWN_PROJECT` is now on the path both doors
    take, and it stays the code docs/06 gives a project that is named but does not
    resolve — not an empty list, and not the whole store.
    """

    code, body, err = call(["card", "list", "--project", "nosuchproject"])
    assert code == 1, f"an unresolvable project answered normally: code={code} body={body}"
    assert refusal_code(err) == "UNKNOWN_PROJECT", f"another code answered it: {err}"
    assert body == {}, f"the terminal printed rows beside the refusal: {body}"

    door = _call(str(played["tokens"]["kaban"]), "list_cards", {"project": "nosuch", "limit": 50})
    assert door.get("error", {}).get("code") == "UNKNOWN_PROJECT", (
        f"the MCP door answered an unresolvable project with something else: {door}"
    )
    assert "cards" not in door, f"the door answered rows for a project that is not there: {door}"


def test_a_refused_label_names_only_the_named_projects_vocabulary_at_both_doors(
    played, call, refusal_code
) -> None:
    """Acceptance A3: whose vocabulary a refusal offers, in both directions.

    One label per project (`translation` in `kaban`, `porting` in `kild`), and each
    project asked for the other's word. Each refusal carries **its own** known list — the
    doors compared to each other, the projects compared to each other — and each label
    does resolve in the project that carries it, so the refusal cannot be read as "no such
    label anywhere". Before KBN-53 the resolution read every project the store holds, so
    `kaban` answered a caller with `porting`: the vocabulary of a project the caller was
    never granted.
    """

    kaban_token = str(played["tokens"]["kaban"])
    kild_token = str(played["tokens"]["kild"])
    kaban_card = _card(call, "a card carrying a kaban-only label", label="translation")
    kild_card = _card_in(
        call, "kild", "pavel", "a card carrying a kild-only label", label="porting"
    )

    # Each word resolves at home, so the crossing below is about the border, not the word.
    home = _call(
        kaban_token,
        "list_cards",
        {"project": "kaban", "limit": 50, "label": "translation"},
    )
    assert "error" not in home, f"`kaban` refuses its own label: {home}"
    assert [row["key"] for row in home["cards"]] == [kaban_card], (
        f"the label filter no longer answers its own carrier: {home}"
    )
    away_home = _call(
        kild_token,
        "list_cards",
        {"project": "kild", "limit": 50, "label": "porting"},
    )
    assert "error" not in away_home, f"`kild` refuses its own label: {away_home}"
    assert [row["key"] for row in away_home["cards"]] == [kild_card], (
        f"the other project's filter no longer answers its carrier: {away_home}"
    )

    crossed = _call(
        kaban_token,
        "list_cards",
        {"project": "kaban", "limit": 50, "label": "porting"},
    )
    assert crossed.get("error", {}).get("code") == "UNKNOWN_LABEL", (
        f"a label carried only by `kild` resolved in `kaban`: {crossed}"
    )
    assert crossed["error"]["details"]["known"] == ["translation"], (
        f"`kaban`s refusal did not offer exactly `kaban`s labels: {crossed['error']}"
    )
    assert crossed["error"]["legal"] == crossed["error"]["details"]["known"], (
        f"`legal` is not the known list the caller can pick from: {crossed['error']}"
    )
    assert "kaban" in crossed["error"]["message"], (
        f"the refusal did not say which project it scanned: {crossed['error']}"
    )
    code, body, err = _cli_list(call, label="porting")
    assert code == 1, f"the terminal resolved the other project's label: code={code} body={body}"
    assert refusal_code(err) == "UNKNOWN_LABEL", f"another code answered it: {err}"
    assert json.loads(err)["error"]["details"] == crossed["error"]["details"], (
        f"the doors offer different label vocabularies for one project: "
        f"mcp={crossed['error']['details']} cli={json.loads(err)['error']['details']}"
    )
    assert body == {}, f"the terminal printed rows beside the refusal: {body}"

    back = _call(
        kild_token,
        "list_cards",
        {"project": "kild", "limit": 50, "label": "translation"},
    )
    assert back.get("error", {}).get("code") == "UNKNOWN_LABEL", (
        f"a label carried only by `kaban` resolved in `kild`: {back}"
    )
    assert back["error"]["details"]["known"] == ["porting"], (
        f"`kild`s refusal did not offer exactly `kild`s labels: {back['error']}"
    )
    code, body, err = call(["card", "list", "--project", "kild", "--label", "translation"])
    assert code == 1, f"the terminal resolved a foreign label at the other project: {body}"
    assert refusal_code(err) == "UNKNOWN_LABEL", f"another code answered it: {err}"
    assert json.loads(err)["error"]["details"] == back["error"]["details"], (
        f"the doors offer different vocabularies for `kild`: "
        f"mcp={back['error']['details']} cli={json.loads(err)['error']['details']}"
    )
    assert "translation" not in json.dumps(back["error"]["details"]["known"]), (
        f"the known list leaked `kaban`s label into `kild`s refusal: {back['error']}"
    )
    assert json.dumps(back["error"]["details"]) != json.dumps(crossed["error"]["details"]), (
        "both projects answered the same known list, which is the leak this test names"
    )


def test_no_listing_signature_carries_an_unscoped_default(board) -> None:
    """Acceptance A2: the defaults that let an unscoped scan be built are gone.

    The gate that enforces this is `uv run pyright`: with no default on the project
    parameter, any call that omits it is a type error, and the suite's own calls all
    name one. This test is the belt under that gate — the signatures the
    `09-server-internals` bullet of docs/09 names, read from `inspect`, so a default
    restored later is caught by the pytest gate too, and the wide scan is not
    reachable again quietly.

    The belt covered three of the bullet's four functions until KBN-57: the fourth,
    `cards.repo.list_cards`, is pinned here with the same two assertions. pyright
    cannot cover that omission on its own — a default is what makes an argument
    omittable, so restoring one leaves every call site type-correct and the checker
    silent, which is exactly what the belt exists for.

    How the belt names its targets is KBN-57's recorded decision (its A2): the four
    names are listed by hand, beside the docs/09 sentence they pin. The alternative —
    the belt reading the names out of the docs/09 bullet itself, so a doc that later
    adds a fifth scan read cannot leave it behind by omission — was weighed and not
    built, as the wider reading: it would couple a pytest check to the bullet's
    prose, where a rewording breaks the test for the wrong reason, and a rewording
    that hides a name from whatever reads the bullet recreates the omission it was
    meant to prevent. A fifth scan read named in the docs is a docs change with its
    own card, and extending this list by hand is the visible half of that card. A
    repository-wide signature scanner is further still and was never what was owed.
    """

    for fn in (list_rows, list_stage):
        parameter = inspect.signature(fn).parameters["project_ref"]
        assert parameter.default is inspect.Parameter.empty, (
            f"`{fn.__name__}` grew a project default back: {parameter.default!r}"
        )
        assert parameter.annotation in (str, "str"), (
            f"`{fn.__name__}` takes something that may be no project at all: "
            f"{parameter.annotation!r}"
        )
    labels = inspect.signature(distinct_labels).parameters["project_id"]
    assert labels.default is inspect.Parameter.empty, (
        f"`distinct_labels` can be asked unscoped again: {labels.default!r}"
    )
    assert labels.annotation in (str, "str"), (
        f"`distinct_labels` takes something that may be no project at all: {labels.annotation!r}"
    )
    listing = inspect.signature(list_cards).parameters["project_id"]
    assert listing.default is inspect.Parameter.empty, (
        f"`list_cards` can be asked unscoped again: {listing.default!r}"
    )
    assert listing.annotation in (str, "str"), (
        f"`list_cards` takes something that may be no project at all: {listing.annotation!r}"
    )
