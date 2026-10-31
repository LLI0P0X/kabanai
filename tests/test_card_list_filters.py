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

A test that drives the CLI stays synchronous — the CLI runs its own event loop,
so the wire work is reached through `asyncio.run` around a helper
(tests/test_mcp_tools.py).
"""

import asyncio
import json

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.mcp import Door
from kabanai.modules.cards.models import FLAG_KEYS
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
