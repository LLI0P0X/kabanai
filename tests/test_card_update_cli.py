"""KBN-45: the terminal repairs a card row through the doors own service call.

docs/06 declared `update_card` from the start, and `cards.service.update` has been
the single function every refiner-field edit went through. The terminal answered
nothing of the kind: `card add` mints a row and `card move` moves its stage, so an
actor standing at the one door a human actually types at could not fix a typo'd
title, widen `acceptance`, record the branch refinement chose, or lower a
`min_level` — it had to open a bearer and go through the MCP door to do work that
is not a level decision at all.

The verb is `kabanai card update <key> --actor <name>`, and its flags map onto the
fields the docs/06 row names one for one, keeping the `card add` shapes
(docs/09 states that map, because the CLI grammar has no table anywhere). What this
file pins:

* **one edit, one body at both doors** — the terminal answer and the MCP answer for
  the same edit by the same actor are compared to **each other**, never to a
  literal, including the `canonical_hash` the service adds to the dict in place;
* **one guard, not two** — an L1 agent that types a spec field is refused
  `LEVEL_REQUIRED` at the terminal with the offending fields in `details.fields`
  and the L1 set in `legal`, and the door's refusal body is the **same body**;
  the same agent may still edit `labels`, and an L2 edit of the same field lands;
* **`min_level`** — an agent lowering it is refused `ILLEGAL_MOVE` at both doors
  with the same body, while a human lowering it lands and the `card.escalated`
  audit row rides along in the feed;
* **a key no card answers** — `UNKNOWN_CARD` naming the key, identical bodies,
  nothing written;
* **the field set was not widened** — `--domain` is not in the terminal grammar at
  all (argparse rejects it), the door refuses `domain` with `ILLEGAL_MOVE` whose
  `legal` is the editable set, and the terminal's flags cover **exactly** that set,
  read out of the door's own refusal rather than out of a list written here;
* **a list flag replaces the column** it names, exactly as the door's field does —
  naming two `--label` flags sets the labels to exactly those two, and a later
  single flag leaves exactly one;
* **one transaction** — a landing edit moves the row, the `card.updated` feed copy
  and `cards.updated_at` together (compared to each other before and after, never
  to a fixed stamp), and the negative half: an over-cap edit refused `BUDGET`
  changes none of the three;
* **the widened refusal** — a call that names no field is refused
  `MALFORMED_ARGUMENT` with the editable set in `legal` at **both** doors, with the
  same body, and the refusal writes nothing. That `legal` is the same set the
  illegal-field refusal carries, which is the proof both refusals read one set.

The asymmetry the docs record instead of closing is proven from the door side:
`fields {"labels": "[]"}` clears the column — as **text**, the encoding docs/06
picked and the only one the service accepts (KBN-46) — while the terminal cannot
type a list that is given but empty, so no `--clear` flag exists and none is
invented.

A test that drives the CLI stays synchronous: the CLI runs its own event loop, so
the wire work is reached through `asyncio.run` around a helper
(tests/test_whoami_cli.py, tests/test_branch_ledger_read.py). Every board read goes
through a board verb — `card show`, the `events show` feed, and the door's
`get_card_raw` — and every query is scoped to one project.
"""

import asyncio
import json

import httpx2
import pytest
from kabanai.core.config import resolve_system_settings
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The two fields docs/06 lets an L1 agent edit, spelled as that row spells them.
LEVEL_ONE_FIELDS = ["context_pointers", "labels"]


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
    """The refusal the terminal printed on stderr, in the same shape the door renders."""

    assert err.strip(), "the terminal refused without printing a refusal body"
    body = json.loads(err)
    assert "error" in body, f"the terminal's stderr is not a refusal body: {err}"
    return dict(body["error"])


def _agent(call, name: str, level: int) -> str:
    """An agent of this test's board and a token that reaches the project."""

    code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
    assert code == 0, f"the board refused the agent: {err}"
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", name])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _feed(call) -> list:
    """This project's feed, through the board's own read, never an empty comparison."""

    code, rows, err = call(["events", "show", "--project", "kaban"])
    assert code == 0, f"the board refused its own feed: {err}"
    assert rows, "the fixture board carries no feed to compare"
    return list(rows)


def test_one_edit_answers_one_body_at_both_doors(played, call) -> None:
    """The same edit, the same actor, the same body — and the row really moved.

    The terminal answer is compared to the door answer, not to a literal: the
    literal would let the two transports drift together and stay green. The
    `fields` list the two bodies carry is the caller's own names plus the
    `canonical_hash` the service recomputes **in place** on the dict it was handed,
    which is why both doors report it and neither invents a field the caller did
    not name.
    """

    worker = _agent(call, "update-both-doors", 2)
    typed = {
        "title_en": "the title the terminal typed",
        "description_en": "the description the terminal typed",
        "docs_notes": "docs/06 names the flags, docs/09 maps them",
        "priority": 1,
        "branch": "kaban/KBN-45-card-update-cli",
    }
    code, terminal, err = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "update-both-doors",
            "--title",
            str(typed["title_en"]),
            "--description",
            str(typed["description_en"]),
            "--docs-notes",
            str(typed["docs_notes"]),
            "--priority",
            "1",
            "--branch",
            str(typed["branch"]),
        ]
    )
    assert code == 0, f"the terminal refused its own update: {err}"

    at_door = _call(worker, "update_card", {"card_key": "KBN-1", "fields": dict(typed)})
    assert "error" not in at_door, f"the door refused the same edit: {at_door}"
    assert terminal == at_door, (
        "the terminal and the door do not answer one edit alike, so they are not "
        f"one write path: door={at_door} terminal={terminal}"
    )
    assert terminal["key"] == "KBN-1", f"the answer names another card: {terminal}"
    assert terminal["fields"] == sorted({*typed, "canonical_hash"}), (
        "the answer lists fields other than the ones the caller named (the service "
        f"recomputes the hash in place, and invents nothing else): {terminal['fields']}"
    )

    shown_code, shown, err = call(["card", "show", "KBN-1"])
    assert shown_code == 0, f"the terminal could not read its own edit back: {err}"
    assert shown["title"] == typed["title_en"], f"the row kept the old title: {shown}"

    row = _raw(worker, "KBN-1")
    for column, value in typed.items():
        assert row[column] == value, f"the column {column} did not take the typed value: {row}"
    assert row["canonical_hash"], "the title edit left the row without a canonical hash"


def test_the_level_guard_is_one_guard_and_not_two(played, call) -> None:
    """docs/06's level rules live in the service, so both doors refuse alike.

    The terminal carries **no** level check of its own, and this is the proof: the
    L1 refusal at the terminal is the door's refusal body, code, `legal` and
    `details` included, with the offending field named where the caller can act on
    it. The same agent can still write the two fields the L1 row allows, an L2
    agent writing the refused field lands, and the refused edit left the row alone.
    """

    helper = _agent(call, "update-l1", 1)
    before_code, before, err = call(["card", "show", "KBN-1"])
    assert before_code == 0, f"the fixture row could not be read: {err}"
    title = "an L1 agent must not rewrite the title"

    code, body, err = call(["card", "update", "KBN-1", "--actor", "update-l1", "--title", title])
    assert code == 1, f"an L1 agent edited a spec field at the terminal: {body}"
    assert body == {}, f"the refusal printed a body on stdout: {body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(
        _call(helper, "update_card", {"card_key": "KBN-1", "fields": {"title_en": title}})
    )
    assert at_terminal == at_door, (
        f"the two doors refused one call differently: door={at_door} terminal={at_terminal}"
    )
    assert at_terminal["code"] == "LEVEL_REQUIRED", (
        f"the guard answered another code: {at_terminal}"
    )
    assert at_terminal["details"]["fields"] == ["title_en"], (
        f"the refusal does not name the field it refused: {at_terminal}"
    )
    assert sorted(at_terminal["legal"]) == LEVEL_ONE_FIELDS, (
        f"the legal set is not the set docs/06 lets an L1 edit: {at_terminal['legal']}"
    )

    after_code, after, err = call(["card", "show", "KBN-1"])
    assert after_code == 0 and after == before, (
        f"a refused edit changed the row: before={before} after={after}"
    )

    code, _body, err = call(
        ["card", "update", "KBN-1", "--actor", "update-l1", "--label", "l1-can-label"]
    )
    assert code == 0, f"the guard refused the fields the L1 row allows: {err}"
    assert _raw(helper, "KBN-1")["labels"] == ["l1-can-label"], "the L1 write did not land"

    stronger = _agent(call, "update-l2", 2)
    code, _body, err = call(["card", "update", "KBN-1", "--actor", "update-l2", "--title", title])
    assert code == 0, f"the same edit by an L2 agent was refused: {err}"
    assert _raw(stronger, "KBN-1")["title_en"] == title, "the L2 edit did not reach the row"


def test_only_a_human_lowers_min_level_and_the_escalation_rides_along(
    played, call
) -> None:
    """An agent raises `min_level` and may not lower it; a human may, audited.

    docs/06 spells the raise-only rule into the `update_card` row, and docs/02
    audits the human half as `card.escalated`. Both halves are driven here through
    the terminal, with the door refusing the agent in the same body: first an agent
    raises the level, then the same agent asking for the lowering is refused at
    both doors with the row unchanged, then the project owner lowers it and the
    feed gains the escalation row carrying the from and to levels.
    """

    worker = _agent(call, "update-minlevel", 2)
    code, _body, err = call(
        ["card", "update", "KBN-1", "--actor", "update-minlevel", "--min-level", "3"]
    )
    assert code == 0, f"an agent raising min_level was refused: {err}"
    assert _raw(worker, "KBN-1")["min_level"] == 3, "the raise did not reach the row"

    code, body, err = call(
        ["card", "update", "KBN-1", "--actor", "update-minlevel", "--min-level", "1"]
    )
    assert code == 1, f"an agent lowered min_level at the terminal: {body}"
    terminal_refusal = _terminal_error(err)
    door_refusal = _door_error(
        _call(worker, "update_card", {"card_key": "KBN-1", "fields": {"min_level": 1}})
    )
    assert terminal_refusal == door_refusal, (
        f"the doors refuse an agent's lowering differently: {door_refusal} vs {terminal_refusal}"
    )
    assert terminal_refusal["code"] == "ILLEGAL_MOVE", f"another code answered: {terminal_refusal}"
    assert _raw(worker, "KBN-1")["min_level"] == 3, "the refused lowering moved the column"

    human = str(played["tokens"]["kaban"])
    feed_before = _feed(call)
    code, lowered, err = call(
        ["card", "update", "KBN-1", "--actor", "llipox", "--min-level", "2"]
    )
    assert code == 0, f"the board refused a human's lowering: {err}"
    assert lowered["fields"] == ["min_level"], (
        f"a min_level edit answered with other fields: {lowered}"
    )
    assert _raw(human, "KBN-1")["min_level"] == 2, "the human lowering did not reach the row"

    feed_after = _feed(call)
    fresh = [row for row in feed_after if row["id"] not in {one["id"] for one in feed_before}]
    escalated = [row for row in fresh if row["type"] == "card.escalated"]
    assert len(escalated) == 1, (
        f"a human lowering min_level wrote no single card.escalated row: {fresh}"
    )
    assert escalated[0]["payload"] == {
        "from_level": 3,
        "to_level": 2,
        "failures": 0,
    }, f"the escalation row does not say which move it audited: {escalated[0]}"


def test_a_key_no_card_answers_refuses_at_both_doors(played, call) -> None:
    """`UNKNOWN_CARD` naming the key, at either door, and nothing written.

    The key is the actionable fact, so it is in `details` (docs/06-conventions),
    and a refusal that answered an empty edit or a `stage` would send the caller
    off believing the row exists. The feed is compared before and after: a refusal
    opens no transaction that commits anything.
    """

    worker = _agent(call, "update-unknown", 2)
    feed_before = _feed(call)
    code, body, err = call(
        ["card", "update", "KBN-900", "--actor", "update-unknown", "--title", "a title"]
    )
    assert code == 1, f"a key no card answers was accepted: {body}"
    assert body == {}, f"the refusal printed a body on stdout: {body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(
        _call(worker, "update_card", {"card_key": "KBN-900", "fields": {"title_en": "a title"}})
    )
    assert at_terminal == at_door, f"the doors refuse an unknown key alike? {at_door}"
    assert at_terminal["code"] == "UNKNOWN_CARD", f"another code answered: {at_terminal}"
    assert at_terminal["details"] == {"card": "KBN-900"}, (
        f"the refusal does not name the key the caller typed: {at_terminal}"
    )
    assert _feed(call) == feed_before, "a refused update wrote to the feed"


def test_the_verb_names_no_domain_flag_and_covers_exactly_the_editable_set(
    played, call
) -> None:
    """The widened grammar did not smuggle a field in: one flag per editable name.

    Two halves, both read from the door rather than from a list written here. The
    negative: `--domain` is not in the terminal grammar, so argparse refuses it
    before any board is opened, and the door refuses `domain` as a field outside
    the editable set, with that set in `legal` — the row's `domain` unchanged by
    either. The positive: one terminal call that types every flag answers exactly
    the `legal` set the refusal carried, plus the recomputed hash — so the ten
    fields docs/06 allows are the ten the terminal can write, no more and no less.
    """

    human = str(played["tokens"]["kaban"])
    before = _raw(human, "KBN-1")

    with pytest.raises(SystemExit) as stop:
        call(["card", "update", "KBN-1", "--actor", "llipox", "--domain", "code"])
    assert stop.value.code == 2, f"argparse did not reject the flag it does not declare: {stop}"
    assert _raw(human, "KBN-1")["domain"] == before["domain"], "a refused flag changed the column"

    refused = _door_error(
        _call(human, "update_card", {"card_key": "KBN-1", "fields": {"domain": "docs"}})
    )
    assert refused["code"] == "ILLEGAL_MOVE", f"another code answered the domain edit: {refused}"
    assert "domain" not in refused["legal"], f"the editable set carries domain: {refused['legal']}"
    assert _raw(human, "KBN-1")["domain"] == before["domain"], "the refused field reached the row"

    code, body, err = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "llipox",
            "--title",
            "every editable field at once",
            "--description",
            "one call that types every flag the verb declares",
            "--acceptance",
            "a|the terminal edits the row|uv run pytest -q",
            "--verification",
            "uv run ruff check .|the lint gate",
            "--pointer",
            "backend/kabanai/cli.py|the transport",
            "--label",
            "covers-the-set",
            "--docs-notes",
            "the flags and the columns, named once in docs/09",
            "--priority",
            "2",
            "--min-level",
            str(before["min_level"]),
            "--branch",
            "kaban/KBN-45-card-update-cli",
        ]
    )
    assert code == 0, f"the verb refused one of its own fields: {err}"
    named = sorted(set(body["fields"]) - {"canonical_hash"})
    assert named == sorted(refused["legal"]), (
        "the terminal's flags and the editable set are not the same set: "
        f"flags={named} legal={sorted(refused['legal'])}"
    )
    row = _raw(human, "KBN-1")
    assert row["domain"] == before["domain"], "the all-flags edit moved the domain anyway"


def test_a_list_flag_replaces_the_column_it_names(played, call) -> None:
    """Two `--label` flags set the labels to exactly those two; a later one to one.

    The column is a list the door's field replaces, so the terminal flag replaces
    it too — anything else (appending, merging) would make the two doors write
    different rows for one intent. The stored shape is the same JSON text
    `card add` writes, which is why `get_card_raw` parses it back as a list. The
    asymmetry is proven from the door side: `{"labels": "[]"}` clears the column
    there, and no terminal flag can name a list that is given but empty — the
    board records that gap rather than inventing a `--clear` to hide it.
    """

    helper = _agent(call, "update-lists", 1)
    code, _body, err = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "update-lists",
            "--label",
            "alpha",
            "--label",
            "beta",
        ]
    )
    assert code == 0, f"the verb refused two labels: {err}"
    assert _raw(helper, "KBN-1")["labels"] == ["alpha", "beta"], "the labels did not land as typed"

    code, _body, err = call(
        ["card", "update", "KBN-1", "--actor", "update-lists", "--label", "gamma"]
    )
    assert code == 0, f"the verb refused one label: {err}"
    row = _raw(helper, "KBN-1")
    assert row["labels"] == ["gamma"], (
        f"the flag appended to the column instead of replacing it: {row['labels']}"
    )

    code, _body, err = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "update-lists",
            "--pointer",
            "docs/06-mcp-api.md|the tool row",
            "--pointer",
            "docs/09-architecture.md|the flag map",
        ]
    )
    assert code == 0, f"the verb refused two pointers: {err}"
    row = _raw(helper, "KBN-1")
    assert row["context_pointers"] == [
        {"path": "docs/06-mcp-api.md", "note": "the tool row"},
        {"path": "docs/09-architecture.md", "note": "the flag map"},
    ], f"the pointer shape is not the card add shape: {row['context_pointers']}"
    code, _body, err = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "update-lists",
            "--pointer",
            "docs/09-architecture.md|only one",
        ]
    )
    assert code == 0, f"the verb refused one pointer: {err}"
    assert _raw(helper, "KBN-1")["context_pointers"] == [
        {"path": "docs/09-architecture.md", "note": "only one"}
    ], "the pointer column was not replaced"

    spec = _agent(call, "update-lists-2", 2)
    code, _body, err = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "update-lists-2",
            "--acceptance",
            "a|first criterion|uv run pytest -q",
            "--acceptance",
            "b|second criterion|uv run ruff check .",
            "--verification",
            "uv run pyright|the type gate",
        ]
    )
    assert code == 0, f"the verb refused acceptance and verification: {err}"
    row = _raw(spec, "KBN-1")
    assert row["acceptance"] == [
        {"id": "a", "text": "first criterion", "verify": "uv run pytest -q"},
        {"id": "b", "text": "second criterion", "verify": "uv run ruff check ."},
    ], f"the acceptance shape is not the card add shape: {row['acceptance']}"
    assert row["verification"] == [{"cmd": "uv run pyright", "note": "the type gate"}], (
        f"the verification column did not land: {row['verification']}"
    )

    cleared = _call(spec, "update_card", {"card_key": "KBN-1", "fields": {"labels": "[]"}})
    assert "error" not in cleared, f"the door refused to clear the labels: {cleared}"
    assert _raw(spec, "KBN-1")["labels"] == [], (
        "the door can no longer clear a list column, so the asymmetry the docs "
        "recorded is not the one the code has"
    )
    with pytest.raises(SystemExit) as stop:
        call(["card", "update", "KBN-1", "--actor", "update-lists", "--label"])
    assert stop.value.code == 2, "the terminal grew a way to name an empty list"


def test_a_landing_edit_moves_the_row_the_feed_and_the_stamp_together(
    played, call, monkeypatch
) -> None:
    """One transaction (docs/09): column, audit row and `updated_at` in one commit.

    Each half is read before and after through the board's own verbs, and compared
    to itself rather than to a fixed stamp: `cards.updated_at` carries
    microseconds, so a landing edit moves it and nothing else does. The feed copy
    lists exactly the fields the answer listed, on the right card and project.
    Then the negative half, which is what makes the first half mean anything: the
    same edit asked over `limits.card_payload_tokens` is refused `BUDGET` with the
    cap and the measured count, and none of the three moves.
    """

    human = str(played["tokens"]["kaban"])
    before_row = _raw(human, "KBN-1")
    before_feed = _feed(call)

    code, body, err = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "llipox",
            "--docs-notes",
            "a note the terminal wrote",
        ]
    )
    assert code == 0, f"the verb refused a plain note: {err}"
    after_row = _raw(human, "KBN-1")
    after_feed = _feed(call)

    assert after_row["docs_notes"] == "a note the terminal wrote", "the column did not move"
    assert after_row["updated_at"] > before_row["updated_at"], (
        f"the row stamp did not move with the column: {before_row['updated_at']} -> "
        f"{after_row['updated_at']}"
    )
    fresh = [row for row in after_feed if row["id"] not in {one["id"] for one in before_feed}]
    assert len(fresh) == 1 and fresh[0]["type"] == "card.updated", (
        f"a landing edit wrote other than one card.updated row: {fresh}"
    )
    assert fresh[0]["payload"] == {"fields": body["fields"]}, (
        "the feed copy lists fields other than the answer does: "
        f"feed={fresh[0]['payload']} answer={body['fields']}"
    )
    assert fresh[0]["card_id"] == before_row["id"], f"the audit row names another card: {fresh[0]}"
    assert fresh[0]["project_id"] == before_row["project_id"], (
        f"the audit row names another project: {fresh[0]}"
    )

    cap = "8"
    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", cap)
    row_before_refusal = _raw(human, "KBN-1")
    feed_before_refusal = _feed(call)
    code, stdout, err = call(
        [
            "card",
            "update",
            "KBN-1",
            "--actor",
            "llipox",
            "--docs-notes",
            " ".join(["a note wide enough to leave no reading that fits the cap"] * 8),
        ]
    )
    assert code == 1, f"an over-cap edit was accepted: {stdout}"
    refused = _terminal_error(err)
    assert refused["code"] == "BUDGET", f"another code answered the cap: {refused}"
    assert refused["details"]["cap"] == int(cap), f"the refusal hides the cap: {refused}"
    assert refused["details"]["measured"] > refused["details"]["cap"], (
        f"the refusal reports no over-cap measurement: {refused['details']}"
    )
    assert _raw(human, "KBN-1") == row_before_refusal, (
        "an over-cap refusal changed the row, or truncated the note"
    )
    assert _feed(call) == feed_before_refusal, "an over-cap refusal wrote an audit row"


def test_an_edit_that_names_no_field_refuses_at_both_doors(played, call) -> None:
    """The widened refusal: `MALFORMED_ARGUMENT`, the editable set in `legal`, nothing written.

    A call that types no flag and a call whose `fields` is empty are one ask seen at
    two doors, so the two bodies must be equal — and the answer is a refusal, not a
    success that would leave a `card.updated` row listing no fields and an
    `updated_at` bump beside it. `legal` is the same set the illegal-field refusal
    carries, read from that refusal rather than written here: one editable set
    serves both refusals. The row and the feed are compared across both refusals.
    """

    worker = _agent(call, "update-empty", 2)
    before_row = _raw(worker, "KBN-1")
    before_feed = _feed(call)

    code, body, err = call(["card", "update", "KBN-1", "--actor", "update-empty"])
    assert code == 1, f"an edit naming no field answered success: {body}"
    assert body == {}, f"the refusal printed a body on stdout: {body}"
    at_terminal = _terminal_error(err)
    at_door = _door_error(_call(worker, "update_card", {"card_key": "KBN-1", "fields": {}}))
    assert at_terminal == at_door, (
        f"the doors refuse an empty edit differently: door={at_door} terminal={at_terminal}"
    )
    assert at_terminal["code"] == "MALFORMED_ARGUMENT", f"another code answered: {at_terminal}"
    assert at_terminal["legal"], "the refusal carries no editable set to act on"

    illegal = _door_error(
        _call(worker, "update_card", {"card_key": "KBN-1", "fields": {"stage": "done"}})
    )
    assert illegal["code"] == "ILLEGAL_MOVE", f"a stage edit answered another code: {illegal}"
    assert illegal["legal"] == at_terminal["legal"], (
        "the empty edit and the illegal field name different editable sets, so the "
        f"guard is two sets: empty={at_terminal['legal']} illegal={illegal['legal']}"
    )

    assert _raw(worker, "KBN-1") == before_row, "a refused empty edit changed the row"
    assert _feed(call) == before_feed, "a refused empty edit wrote to the feed"
