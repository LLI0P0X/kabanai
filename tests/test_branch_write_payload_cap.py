"""KBN-62: the first branch write measures the payload line it lands.

`_payload_lines` renders a `BRANCH:` line (cards/service.py), `create` and
`update` measure that same render before writing, and `write_primary_branch`
— the first link wins — wrote the column measuring nothing: the live KBN-61
answered `BUDGET {measured: 1219, cap: 1200}` on a card no prose edit had
touched. The owner's ruling, applied here: the branch write joins the capped
write set, measured **as the card would read afterwards** against
`limits.card_payload_tokens`, refused `BUDGET` naming `measured` and `cap` at
both doors, writing nothing. docs/09's promise that no edit lands an
unrenderable payload was not narrowed — the branch write joined it (docs
commit: legitimacy 1, filling a hole the prose actually had).

What this file pins:

* **the refused first link** — a card held just under the cap by prose alone,
  where only the branch line this link would land crosses it, answers `BUDGET`
  at the terminal and at the door with **equal bodies**: `measured` exactly
  equal to `count_tokens` of the payload the link *would* have rendered (the
  card as it would read afterwards), `cap` the value
  `limits.card_payload_tokens` resolves to for this project through docs/09's
  deep-merge (`projects.service.resolve`, the same call the service makes) — no
  literal in the service and none here;
* **it writes nothing** — `branch show` and `get_branch` still answer the
  empty ledger, the compact row still says `branch: null`, the payload text is
  unchanged, and the feed gained no `branch.linked` row. `gitops.service.link`
  inserts the ledger row **before** the cards-module pointer write, so
  "nothing" here is the caller's one transaction rolling that insert back too:
  ledger row and pointer, one transaction or neither;
* **the report path cannot reach the pointer** — `report_branch_state` for a
  branch the card never linked answers the `CONFLICT` docs/06 names, saying
  `link_branch` records it first: it refuses before anything renders, and at
  this head nothing but `link` ever calls `write_primary_branch`, so there is
  no report-shaped road around the cap. One body at both doors, nothing lands;
* **the `done` gate stays open over an over-cap card** — a `merged` report on
  the branch that is already the card's pointer lands no rendered line, so it
  lands on a card whose payload view answers `BUDGET`, and the card still
  walks `in_review -> done`;
* **the route back stays findable** — for a card whose payload view answers
  `BUDGET` (planted as stored bytes, because after this fix no verb can
  produce that state), the compact `card show` and `get_card_raw` still answer
  while `card show --payload` and `get_card` refuse with the **same numbers**
  at both doors;
* **the guard sits ahead of the measure, and a pin holds that order** — a card
  that already carries a pointer and whose payload view answers `BUDGET` (the
  same planted state) still takes a **stacked** link at both doors: the first
  pointer stays the pointer, the payload ask refuses with the *same numbers it
  refused with before*, and the ledger gains the row. Under the cap the other
  stacked pin cannot tell the two orders apart; over it, a
  `require_tokens` asked ahead of the first-link-wins guard refuses a write that
  lands no rendered line and strands a card whose pointer can never move — and
  a card no ledger row reaches is a card the `done` gate cannot close;
* **the green direction** — a normal card takes its first link at either door,
  `BRANCH:` renders in the payload view at both doors, both doors answer one
  ledger, a stacked second link measures nothing and re-points nothing, and the
  card the cap just refused links normally after a shrinking `card update` —
  the named route back, proven on the same card.

Over-cap state is planted the way the damage files plant damage: one named
`sa.text` statement, never composed, keyed by the card `key` the board speaks.
Every read-back of board state is a board verb — `card show`,
`card show --payload`, `branch show`, `events show`, `get_card_raw`,
`get_card`, `get_branch` — never a SELECT. The two doors run through one board
and their bodies are compared **to each other**. Everything is synchronous:
the CLI verbs run their own event loop, so door calls are wrapped, not
awaited.
"""

import asyncio
import json

import httpx2
import sqlalchemy as sa
from kabanai.core.config import ProjectSettings, resolve_system_settings
from kabanai.core.db import readonly, transaction
from kabanai.core.limits import count_tokens
from kabanai.mcp import Door
from kabanai.modules.projects.service import find_project, resolve
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The project these tests build on: the one the `played` fixture owns.
_PROJECT = "kaban"

#: One filler word. `count_tokens` is `ceil(chars / 4)` with no tokenizer
#: injected, so `len(word) + 1` characters per word is the token budget the
#: fixture arithmetic below solves against the payload cap.
_WORD = "payloadwidth"

#: The branch-line suffix used where a first link must cross the cap on the
#: strength of the branch line alone: it has to cost more characters than the
#: widest prose fixture can leave as room (one filler word's width), and the
#: branch name is never truncated or clamped to fit.
_LONG_SLUG = "the-branch-line-is-part-of-the-render"

#: The `verification` command the `review_queue` gate asks about in the walk,
#: and the verdict the honest close reports for it (`cmd|ok|output_ref`).
_DECLARED = "capgate"
_REPORT = f"{_DECLARED}|ok|the over-cap walk ran"

#: The ledger columns that carry the fact the `done` gate reads. `reported_at`
#: is excluded from the cross-door comparison because the door renders it as
#: text and the terminal hands back a datetime; it is pinned present instead.
_LEDGER_FACTS = ("branch", "base", "state", "head_sha")


async def _project_settings_read() -> ProjectSettings:
    """The card project's resolved settings: docs/09's deep-merge, not a test literal.

    The cap lives on the **project** settings, exactly where
    `write_primary_branch` reads it (`projects.service.resolve`), so the number
    this file asserts is the number that board enforces rather than a copy of a
    default.
    """

    async with readonly() as conn:
        return await resolve(conn, (await find_project(conn, _PROJECT)).id)


def _settings() -> ProjectSettings:
    """The resolved project settings, from a synchronous test."""

    return asyncio.run(_project_settings_read())


def _cap() -> int:
    """`limits.card_payload_tokens`, resolved per ask: never typed as a literal here."""

    return int(_settings().limits.card_payload_tokens)


def _words() -> int:
    """`limits.description_words`, so this file's prose stays inside the prose cap."""

    return int(_settings().limits.description_words)


#: The one card column this file damages, spelled out rather than composed,
#: keyed by the card `key`: stored bytes past every verb, because after this
#: card's fix no verb can land a payload the cap cannot render — which is what
#: makes the pin about a state no write path can produce.
_PLANT_DESCRIPTION = sa.text(
    "update cards set description_en = :value where id = (select id from cards where key = :card)"
)


async def _wire(token: str, tool: str, arguments: dict) -> dict:
    """One tool call over the wire, through a door of its own: the body it answered."""

    origin = resolve_system_settings().serving.origin
    door = Door()
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=door.app),
        base_url=origin,
        headers={"Authorization": f"Bearer {token}"},
    )
    async with (
        door.manager.run(),
        Client(
            streamable_http_client(f"{origin}{door.path}", http_client=http),
            raise_exceptions=True,
        ) as client,
    ):
        answer = await client.call_tool(tool, arguments)
    assert answer.structured_content is not None, (
        f"the door answered `{tool}` with no body at all: is_error={answer.is_error}"
    )
    return dict(answer.structured_content)


def _call(token: str, tool: str, arguments: dict) -> dict:
    """The same call from a synchronous test, which owns no event loop of its own."""

    return asyncio.run(_wire(token, tool, arguments))


def _door_error(answer: dict) -> dict:
    """The `error` body a door call answered, and a loud fail if it answered success."""

    assert "error" in answer, f"the door answered success where a refusal was due: {answer}"
    return dict(answer["error"])


def _door_ok(answer: dict) -> dict:
    """The success body a door call answered, and a loud fail over any refusal."""

    if "error" in answer:
        raise AssertionError(f"the door refused an ask it should answer: {answer}")
    return dict(answer)


def _terminal_error(err: str) -> dict:
    """The refusal the terminal printed on stderr, in the shape the door renders it."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    assert "Traceback" not in err, f"the terminal leaked a traceback over a branch write:\n{err}"
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _plant(key: str, value: str) -> None:
    """Store over-cap prose in one card's `description_en`, past every verb."""

    async def write() -> None:
        async with transaction() as conn:
            await conn.execute(_PLANT_DESCRIPTION, {"value": value, "card": key})

    asyncio.run(write())


def _prose(words: int) -> str:
    """Ordinary prose of exactly `words` filler words."""

    return " ".join([_WORD] * words)


def _card(call, title: str, description: str, *, verification: bool = False) -> str:
    """One card, created the way a human creates one, at one stated description."""

    argv = [
        "card",
        "add",
        "--project",
        _PROJECT,
        "--actor",
        "llipox",
        "--title",
        title,
        "--description",
        description,
    ]
    if verification:
        argv += ["--verification", f"{_DECLARED}|the over-cap walk"]
    code, body, err = call(argv)
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"])


def _walk_to_in_review(call, key: str) -> None:
    """The whole docs/02 walk up to `in_review`, with no shortcut past any gate.

    Shaped, cleared for work, worked under a lease, closed honestly with the
    declared command reported `ok`, queued for review, and taken into review by
    a maintainer who did not produce the attempt.
    """

    for stage, reason in (("refinement", "shaped"), ("ready", "the spec is clear")):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", reason]
        )
        assert code == 0, f"the board refused the move into {stage}: {err}"

    code, body, err = call(["attempt", "claim", key, "--actor", "llipox"])
    assert code == 0, f"the board refused the claim that owns the ready -> in_progress entry: {err}"
    code, _body, err = call(
        [
            "attempt",
            "complete",
            str(body["attempt"]),
            "--outcome",
            "success",
            "--verification",
            _REPORT,
        ]
    )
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
            "the work is reported",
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
            "a maintainer who did not produce it read the work",
        ]
    )
    assert code == 0, f"the board refused a legal in_review: {err}"


def _payload(call, key: str) -> str:
    """The agent payload at the terminal, answered — a loud fail if it refuses."""

    code, body, err = call(["card", "show", key, "--payload"])
    assert code == 0, f"the payload view refused a card it should render: {err}"
    assert isinstance(body.get("payload"), str), f"no payload text came back: {body}"
    return str(body["payload"])


def _push_near_cap(call, key: str, description: str) -> str:
    """Widen one card's prose to the widest `card update` that still renders.

    The arithmetic is exact rather than a guess: `overhead` is what the render
    costs beyond the description, read off the payload the board itself
    answered, so a description of `4 * cap - overhead` characters renders at
    `cap` tokens — under the cap, which refuses only *over* it. The filler
    keeps the word count inside `limits.description_words`, so the only cap
    this fixture crowds is the payload one.
    """

    text = _payload(call, key)
    overhead = len(text) - len(description)
    room = 4 * _cap() - overhead
    words = (room + 1) // (len(_WORD) + 1)
    allowed = _words()
    assert 0 < words <= allowed, f"the fixture wants {words} words; settings give prose {allowed}"
    widened = _prose(words)
    code, _body, err = call(["card", "update", key, "--actor", "llipox", "--description", widened])
    assert code == 0, f"the board refused the prose that should sit at the cap: {err}"
    return widened


def _expected_after(text_before: str, branch: str) -> str:
    """The payload text a first link would land: the `BRANCH:` line above `BLOCKERS:`.

    Rebuilt from the text the board **answered**, not from a re-render this test
    writes: for a card that carries no pointer, no list columns and no
    debriefs, `BLOCKERS: none` is the last line and the branch line goes over
    it (`_payload_lines`).
    """

    lines = text_before.splitlines()
    assert lines[-1] == "BLOCKERS: none", f"unexpected payload tail: {lines[-1]}"
    return "\n".join([*lines[:-1], f"BRANCH: {branch}", lines[-1]])


def _ledger(call, key: str) -> list[dict]:
    """The terminal's ledger rows for one card (`branch show`), as plain rows."""

    code, rows, err = call(["branch", "show", key])
    assert code == 0, f"the board refused its own ledger: {err}"
    assert isinstance(rows, list), f"`branch show` printed {rows!r}, not a row array"
    return [dict(row) for row in rows]


def _door_ledger(token: str, key: str) -> list[dict]:
    """The door's ledger rows (`get_branch`), answered."""

    body = _door_ok(_call(token, "get_branch", {"card_key": key}))
    return [dict(row) for row in body["branches"]]


def _same_ledger(at_terminal: list[dict], at_door: list[dict]) -> None:
    """Both doors answer one ledger: the same rows, in the same order, equally stamped.

    `reported_at` is compared by *presence*, not by value: the terminal hands back
    the timestamp the column holds and the door renders the same fact as text, and
    a row nobody reported yet answers no timestamp at **either** door. The columns
    the `done` gate judges are compared by value.
    """

    assert len(at_terminal) == len(at_door), (
        f"the two ledgers hold different row counts:\n{at_terminal}\n{at_door}"
    )
    for at_term, at_dor in zip(at_terminal, at_door, strict=True):
        assert {k: at_term[k] for k in _LEDGER_FACTS} == {
            k: at_dor[k] for k in _LEDGER_FACTS
        }, f"the two ledgers disagree over one row:\n{at_term}\n{at_dor}"
        assert bool(at_term["reported_at"]) == bool(at_dor["reported_at"]), (
            f"the two doors disagree about whether this row was reported:\n{at_term}\n{at_dor}"
        )


def _feed(call) -> list:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", _PROJECT])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


def _compact(call, key: str) -> dict:
    """The compact `card show`, answered — the view docs/06 keeps cheap on purpose."""

    code, body, err = call(["card", "show", key])
    assert code == 0, f"the compact projection refused: {err}"
    return dict(body)


def test_a_first_link_that_would_cross_the_cap_refuses_at_both_doors_writing_nothing(
    played, call
) -> None:
    """The branch line is measured like an edit, and the refusal lands nothing.

    The card is pushed to a render that fits — prose alone, one `card update`
    the board answers — and only the `BRANCH:` line this link would land
    crosses the cap; the test asserts exactly that of its own arithmetic before
    it asks. The refusal is the body `update` already answers for the same
    subject: `BUDGET`, `subject: card.payload`, `measured` the token count of
    the render the link **would** have produced, `cap` from settings. And it
    writes nothing — including the ledger row `gitops.service.link` inserts
    **before** the pointer write, because both sit in the caller's one
    transaction: no ledger row without a pointer, no pointer without a row.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "a card at the cap whose branch line is what crosses it", "short prose")
    _push_near_cap(call, key, "short prose")

    text_before = _payload(call, key)
    branch = f"kaban/{key}-{_LONG_SLUG}"
    expected = count_tokens(_expected_after(text_before, branch))
    before = count_tokens(text_before)
    assert before <= _cap(), f"the fixture's own prose went over the cap: {before} > {_cap()}"
    assert expected > _cap(), (
        f"not a first-link refusal: the branch line alone would not cross the cap "
        f"(cap {_cap()}, measured {expected})"
    )

    feed = _feed(call)
    code, body, err = call(["branch", "link", key, branch, "--actor", "llipox"])
    assert code != 0, f"the first link wrote a line the cap cannot render: {body}"
    assert body == {}, f"a refused link answered a payload anyway: {body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(
        _call(human, "link_branch", {"card_key": key, "branch": branch, "base": "main"})
    )
    assert at_door == at_terminal, (
        f"the two doors answered one over-cap link differently:\n{at_terminal}\n{at_door}"
    )
    assert at_terminal["code"] == "BUDGET", at_terminal
    assert at_terminal["details"] == {
        "subject": "card.payload",
        "unit": "tokens",
        "cap": _cap(),
        "measured": expected,
    }, f"the refusal named neither the render it measured nor the cap from settings: {at_terminal}"

    # Nothing half-landed. The ledger row that shares the transaction with the
    # pointer refused with it; the card carries no pointer; the rendered text
    # and the feed are exactly what they were.
    at_terminal_rows = _ledger(call, key)
    assert at_terminal_rows == [], f"the refused link left a ledger row behind: {at_terminal_rows}"
    at_door_rows = _door_ledger(human, key)
    assert at_door_rows == [], f"the door's ledger saw the refused row: {at_door_rows}"
    assert _compact(call, key)["branch"] is None, "the refused link moved the pointer"
    assert _payload(call, key) == text_before, "the refused link changed the rendered text"
    assert _feed(call) == feed, "the refused link touched the feed"

    # The route back the docs name, on the same card: a shrinking `card update`
    # always lands, and the link the cap refused now lands at the door.
    code, _body, err = call(
        ["card", "update", key, "--actor", "llipox", "--description", "now it fits"]
    )
    assert code == 0, f"the shrinking update the docs promise was refused: {err}"
    landed = _door_ok(
        _call(human, "link_branch", {"card_key": key, "branch": branch, "base": "main"})
    )
    assert landed == {"branch": branch, "base": "main", "status": "open"}, landed
    assert f"BRANCH: {branch}" in _payload(call, key), "the link landed without its payload line"
    assert _compact(call, key)["branch"] == branch, "the pointer did not answer the compact row"
    _same_ledger(_ledger(call, key), _door_ledger(human, key))


def test_a_state_report_for_a_never_linked_branch_refuses_before_anything_lands(
    played, call
) -> None:
    """The report path cannot reach the pointer, so it cannot reach the cap sideways.

    `report_branch_state` for a branch the card never linked answers the
    `CONFLICT` docs/06 names, saying `link_branch` records the branch first —
    and at this head nothing but `link` calls `write_primary_branch`, so no
    report can land a `BRANCH:` line past the cap by any road. On a card
    already pushed to the cap's edge the refusal still comes first and lands
    nothing: no ledger row, no pointer, no feed row, one body at both doors.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "a near-cap card whose never-linked branch is reported", "short prose")
    _push_near_cap(call, key, "short prose")
    branch = f"kaban/{key}-reported-but-never-linked"
    feed = _feed(call)

    code, body, err = call(
        ["branch", "report", key, branch, "merged", "1a2b3c4", "--actor", "llipox"]
    )
    assert code != 0, f"an unlinked report answered over the cap's edge: {body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(
        _call(
            human,
            "report_branch_state",
            {"card_key": key, "branch": branch, "state": "merged", "head_sha": "1a2b3c4"},
        )
    )
    assert at_door == at_terminal, (
        f"the two doors answered one unlinked report differently:\n{at_terminal}\n{at_door}"
    )
    assert at_terminal["code"] == "CONFLICT", at_terminal
    assert "link_branch records it first" in str(at_terminal["message"]), at_terminal

    at_terminal_rows = _ledger(call, key)
    assert at_terminal_rows == [], f"the refused report left a ledger row: {at_terminal_rows}"
    assert _door_ledger(human, key) == [], "the door's ledger saw the refused row"
    assert _compact(call, key)["branch"] is None, "the refused report wrote the pointer"
    assert _feed(call) == feed, "the refused report touched the feed"


def test_a_merged_report_on_the_primary_branch_closes_the_over_cap_card(played, call) -> None:
    """The report path stays open over an over-cap card: the `done` gate still closes it.

    The branch is already the card's pointer, so first-link-wins sits ahead of
    the measure and the report writes a ledger `status` and **no rendered
    line**. That is the proof the cap does not seal a card out of its own
    close: a card that went over the cap by other means (planted stored bytes,
    here, because no verb lands that state any more) still takes the `merged`
    report the gate reads and still walks `in_review -> done`, at both doors,
    with equal success bodies.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(
        call,
        "the over-cap card the done gate still closes",
        "walked under the cap, widened after review",
        verification=True,
    )
    branch = f"kaban/{key}-walked-under-the-cap"
    code, _body, err = call(["branch", "link", key, branch, "--actor", "llipox"])
    assert code == 0, f"the board refused the link that keeps this walk green: {err}"
    _walk_to_in_review(call, key)

    _plant(key, _prose(_words() + 300))
    over = _terminal_error(call(["card", "show", key, "--payload"])[2])
    assert over["code"] == "BUDGET", (
        f"the planted state did not put this card's payload view over the cap: {over}"
    )

    code, body, err = call(
        ["branch", "report", key, branch, "merged", "1a2b3c4", "--actor", "llipox"]
    )
    assert code == 0, f"the merged report the done gate needs was refused: {err}"
    at_terminal_body = dict(body)
    at_door_body = _door_ok(
        _call(
            human,
            "report_branch_state",
            {"card_key": key, "branch": branch, "state": "merged", "head_sha": "1a2b3c4"},
        )
    )
    assert at_door_body == at_terminal_body, (
        f"the two doors answered one merged report differently:\n{at_terminal_body}\n{at_door_body}"
    )
    assert at_terminal_body == {
        "branch": branch,
        "status": "merged",
        "head_sha": "1a2b3c4",
    }, at_terminal_body

    code, _body, err = call(
        ["card", "move", key, "--to", "done", "--actor", "nadia", "--reason", "merged"]
    )
    assert code == 0, f"the done gate refused the card its ledger calls merged: {err}"
    assert _compact(call, key)["stage"] == "done", "the card did not answer done"
    at_terminal_rows = _ledger(call, key)
    at_door_rows = _door_ledger(human, key)
    assert [row["state"] for row in at_door_rows] == ["merged"], at_door_rows
    _same_ledger(at_terminal_rows, at_door_rows)
    assert all(row["reported_at"] for row in (*at_terminal_rows, *at_door_rows)), (
        f"a merged row answered no report timestamp:\n{at_terminal_rows}\n{at_door_rows}"
    )
    assert _terminal_error(call(["card", "show", key, "--payload"])[2])["code"] == "BUDGET", (
        "closing the card changed the payload fact"
    )


def test_the_over_cap_card_still_answers_the_views_a_shrink_needs(played, call) -> None:
    """The route back stays findable: cheap row and exact view answer, payload refuses.

    An over-cap card is visible as a fact, not as a shortened card. The compact
    `card show` projects its row, `get_card_raw` answers the exact fields a
    producer compresses into a shrinking `card update`, and the payload ask
    answers `BUDGET` — the same body and the same numbers at both doors, `cap`
    the value settings resolve and `measured` over it.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "a card planted past the cap", "short prose")
    planted = _prose(_words() + 300)
    _plant(key, planted)

    row = _compact(call, key)
    assert row["key"] == key and row["branch"] is None, row
    exact = _door_ok(_call(human, "get_card_raw", {"card_key": key}))
    assert exact["description_en"] == planted, "the exact view stopped answering the prose to cut"
    assert exact["branch"] is None, exact

    code, body, err = call(["card", "show", key, "--payload"])
    assert code != 0, f"the payload view rendered an over-cap card: {body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(_call(human, "get_card", {"card_key": key}))
    assert at_door == at_terminal, (
        f"the payload view answered the two doors with different numbers:\n{at_terminal}\n{at_door}"
    )
    assert at_terminal["code"] == "BUDGET", at_terminal
    details = at_terminal["details"]
    assert details["subject"] == "card.payload" and details["unit"] == "tokens", at_terminal
    assert details["cap"] == _cap(), f"the refusal named a cap settings do not resolve: {details}"
    assert details["measured"] > _cap(), at_terminal


def test_a_normal_card_takes_its_first_link_at_either_door(played, call) -> None:
    """The green direction, without which every refusal above could be a refusal of links.

    A door's `link_branch` lands and the terminal's payload view renders the
    `BRANCH:` line it promises; the terminal's `branch link` lands and the
    door's payload view renders it back; both doors answer one ledger. The cap
    refuses the write that would cross it and nothing else.
    """

    human = str(played["tokens"][_PROJECT])
    at_door_card = _card(call, "a card whose first link arrives at the door", "short prose")
    branch_a = f"kaban/{at_door_card}-door-first"
    landed = _door_ok(
        _call(human, "link_branch", {"card_key": at_door_card, "branch": branch_a, "base": "main"})
    )
    assert landed == {"branch": branch_a, "base": "main", "status": "open"}, landed
    assert f"BRANCH: {branch_a}" in _payload(call, at_door_card), "the render lost the line"
    assert _compact(call, at_door_card)["branch"] == branch_a
    _same_ledger(_ledger(call, at_door_card), _door_ledger(human, at_door_card))

    at_terminal_card = _card(call, "a card whose first link arrives at the terminal", "short prose")
    branch_b = f"kaban/{at_terminal_card}-terminal-first"
    code, body, err = call(
        ["branch", "link", at_terminal_card, branch_b, "--base", "main", "--actor", "llipox"]
    )
    assert code == 0, f"the terminal's first link was refused: {err}"
    assert body == {"branch": branch_b, "base": "main", "status": "open"}, body
    at_door_payload = _door_ok(_call(human, "get_card", {"card_key": at_terminal_card}))
    assert f"BRANCH: {branch_b}" in str(at_door_payload["payload"]), (
        f"the door's payload view lost the line: {at_door_payload}"
    )
    assert _compact(call, at_terminal_card)["branch"] == branch_b
    _same_ledger(_ledger(call, at_terminal_card), _door_ledger(human, at_terminal_card))


def test_a_second_link_onto_a_pointer_card_measures_nothing_and_re_points_nothing(
    played, call
) -> None:
    """First link wins, so only the write that lands a line is ever measured.

    The card keeps its first pointer; a stacked (secondary) link writes a
    ledger fact and no rendered line, so nothing refuses it — even beside a
    pointer that is already in place — and both doors answer the same two-row
    ledger for it, while the compact row and the payload view still name the
    **first** branch only.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "a card that takes a second stacked branch", "short prose")
    first = f"kaban/{key}-first-pointer"
    second = f"kaban/{key}-stacked-on-top"
    code, _body, err = call(["branch", "link", key, first, "--actor", "llipox"])
    assert code == 0, f"the first link was refused: {err}"
    code, body, err = call(["branch", "link", key, second, "--base", first, "--actor", "llipox"])
    assert code == 0, f"the stacked link was refused by a measure that should not ask it: {err}"
    assert body == {"branch": second, "base": first, "status": "open"}, body
    assert _compact(call, key)["branch"] == first, "the stacked link re-pointed the card"
    payload = _payload(call, key)
    assert f"BRANCH: {first}" in payload, payload
    assert f"BRANCH: {second}" not in payload, f"the stacked link landed a second line: {payload}"
    at_terminal_rows = _ledger(call, key)
    assert sorted(row["branch"] for row in at_terminal_rows) == sorted([first, second])
    _same_ledger(at_terminal_rows, _door_ledger(human, key))


def test_an_over_cap_pointer_card_still_takes_a_stacked_link_at_both_doors(played, call) -> None:
    """The first-link guard sits **ahead of** the measure, and this pin holds that order.

    The card takes its pointer under the cap, then its prose is planted over the
    cap as stored bytes — the state no verb can land any more, and the state the
    pointer write *should* be refused for. A stacked second link onto that card
    lands no rendered line, so the cap has nothing to measure: a stacked link must
    land at each door, the compact row and the exact view must still name the **first**
    branch, and the payload ask must refuse with **the same numbers it refused with
    before**. Those numbers are the only read of the render that survives the cap,
    and they are what proves the claim: a stacked link that changed what the cap
    measures would move them, and a measure asked *ahead of* the guard would refuse
    a write that lands no line — which strands a card whose pointer can never be
    re-pointed, and a card no ledger row can reach cannot be closed.

    `test_a_second_link_onto_a_pointer_card_measures_nothing_and_re_points_nothing`
    builds its card **under** the cap, so it cannot tell the two orders apart: with
    `require_tokens` moved above the guard, that card's second link still lands.
    Over the cap it does not. This is the sentence in `write_primary_branch`'s
    docstring and in docs/06's `link_branch` row turned into a pin.
    """

    human = str(played["tokens"][_PROJECT])
    key = _card(call, "an over-cap card that still takes a stacked branch", "short prose")
    first = f"kaban/{key}-pointer-under-the-cap"
    code, _body, err = call(["branch", "link", key, first, "--actor", "llipox"])
    assert code == 0, f"the first link, asked under the cap, was refused: {err}"
    assert _compact(call, key)["branch"] == first, "the first link left no pointer"

    _plant(key, _prose(_words() + 300))
    over_before = _terminal_error(call(["card", "show", key, "--payload"])[2])
    assert over_before["code"] == "BUDGET", (
        f"the planted state did not put this card's payload view over the cap: {over_before}"
    )
    assert over_before["details"]["cap"] == _cap(), over_before
    assert over_before["details"]["measured"] > _cap(), over_before

    # One stacked link per door, over the same over-cap card. Two *names* because
    # the board refuses a duplicate link with `CONFLICT`: asking the same branch
    # twice would test the duplicate guard, not the cap, at the second door.
    at_terminal_stacked = f"kaban/{key}-stacked-at-the-terminal"
    code, body, err = call(
        ["branch", "link", key, at_terminal_stacked, "--base", first, "--actor", "llipox"]
    )
    assert code == 0, f"a stacked link was refused by a measure the guard should ask after: {err}"
    assert body == {"branch": at_terminal_stacked, "base": first, "status": "open"}, body
    at_door_stacked = f"kaban/{key}-stacked-at-the-door"
    at_door_body = _door_ok(
        _call(human, "link_branch", {"card_key": key, "branch": at_door_stacked, "base": first})
    )
    assert at_door_body == {"branch": at_door_stacked, "base": first, "status": "open"}, (
        f"the door refused a stacked link the cap should not touch, or answered it wrongly: "
        f"{at_door_body}"
    )

    # The pointer is still the first branch, at both doors: a stacked link is a
    # ledger fact and never a re-pointing, whatever the card's payload is.
    assert _compact(call, key)["branch"] == first, "a stacked link re-pointed the card"
    exact = _door_ok(_call(human, "get_card_raw", {"card_key": key}))
    assert exact["branch"] == first, f"the door's pointer moved: {exact}"

    # Same payload fact, same refusal, same numbers: a stacked link writes no
    # rendered line, so the cap measures exactly what it measured before.
    over_after = _terminal_error(call(["card", "show", key, "--payload"])[2])
    assert over_after == over_before, (
        f"a stacked link changed what the payload cap measures:\n{over_before}\n{over_after}"
    )
    at_door_refusal = _door_error(_call(human, "get_card", {"card_key": key}))
    assert at_door_refusal == over_after, (
        f"the payload ask refused the two doors differently:\n{over_after}\n{at_door_refusal}"
    )

    at_terminal_rows = _ledger(call, key)
    assert sorted(row["branch"] for row in at_terminal_rows) == sorted(
        [first, at_terminal_stacked, at_door_stacked]
    ), f"the stacked links did not land in the terminal's ledger: {at_terminal_rows}"
    _same_ledger(at_terminal_rows, _door_ledger(human, key))
