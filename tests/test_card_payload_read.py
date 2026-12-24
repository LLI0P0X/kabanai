"""KBN-42: the payload read at the terminal is the door's read — whole, or refused.

docs/06 `get_card` promised the agent-facing payload at the MCP door — capped
by `limits.card_payload_tokens`, refused whole, never truncated — while the
terminal's only card read answered nine fields and no prose. A caller handed
`blocked_by` keys (docs/06 names every blocker by key "because the next move
the caller can take is to finish that card") had no verb to look at any of
them with. `kabanai card show <key> --payload` closes that, and this file
holds the verb to the docs' decision: the flag answers the door's body, the
default stays a cheap row, and the cap refusal travels with the read.

What is compared to what, and why:

* the terminal's `--payload` body, the door's `get_card` body and the service's
  own rendering are compared **to each other** — a hand-written payload literal
  here would paraphrase the contract instead of checking that the doors agree,
  which is the sentence `get_card`'s docstring used to claim unmeasured;
* the acceptance text the card was added with is visible in the answer: that
  is the whole reason the read exists, so the test asks for it by name;
* the compact default stays exactly the nine fields with no prose in them —
  the cheap rows `card list` and the queue depend on, and what eight call
  sites in the suite read `stage` out of (docs/06, KBN-42 decision);
* an over-cap card is refused whole at the terminal: `KABANAI_LIMITS__CARD_
  PAYLOAD_TOKENS` is moved one token under the card's own measured payload,
  the exit is 1, `BUDGET` names subject, unit, cap and measured count, and
  **stdout carries nothing** — there is no shortened card to read (docs/04
  rule 4). The cap is asked of the setting by moving it, never written as a
  width into this file (AGENTS.md: no magic numbers).
* a key no card answers is `UNKNOWN_CARD` naming the key, not an empty body.

CLI walks stay synchronous (the CLI owns the event loop); the door is reached
through `asyncio.run` around a wire helper, the pattern
tests/test_mcp_tools.py and tests/test_branch_ledger_read.py use.
"""

import asyncio
import json

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.core.db import readonly
from kabanai.core.limits import count_tokens
from kabanai.mcp import Door
from kabanai.modules.cards.service import payload as render_payload
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

#: The nine fields the default `card show` answer has carried since M0 — the
#: set the queue-cheap decision keeps, spelled out so a widened default fails
#: here rather than silently at a call site that reads `stage`.
COMPACT = {"key", "stage", "priority", "min_level", "domain", "title", "labels", "flags", "branch"}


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


async def _service_payload(card_ref: str) -> str:
    """The payload as the one renderer builds it, with the door's default window."""

    async with readonly() as conn:
        return await render_payload(conn, card_ref=card_ref)


def _prose_card(call, title: str) -> tuple[str, str, str]:
    """One card added the way a human adds one, with prose the compact row hides.

    Returns the key plus the two strings only the payload read can hand back:
    the acceptance item's text and the description.
    """

    acceptance = f"the payload read must name this very card's acceptance: {title}"
    description = "prose that lives behind the nine-field projection, one sentence long"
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
            "--description",
            description,
            "--acceptance",
            f"kbn42|{acceptance}|uv run pytest -q",
            "--docs-notes",
            "the two doors must answer one payload",
            "--pointer",
            "docs/06-mcp-api.md|the get_card row",
        ]
    )
    assert code == 0, f"the board refused the card: {err}"
    return str(body["key"]), acceptance, description


def test_the_terminal_answers_the_payload_the_door_answers(played, call) -> None:
    """`card show --payload` and `get_card` compared body for body, acceptance visible.

    The card is added at the terminal with real acceptance text, asked for at
    the terminal by flag, and asked of the door by token; the two answers and
    the service's own rendering must agree exactly — three call paths, one
    payload, no fourth shape and no restatement by a transport (docs/06:
    shaping belongs to `cards.service.payload`).
    """

    token = str(played["tokens"]["kaban"])
    key, acceptance, _description = _prose_card(call, "acceptance must reach the terminal")

    code, terminal, terr = call(["card", "show", key, "--payload"])
    assert code == 0, f"the terminal refused the payload: {terr}"
    door = _call(token, "get_card", {"card_key": key})
    assert terminal == door, "the two doors answered different bodies for one card"
    assert terminal["key"] == key, "the payload body names the card it rendered"

    text = str(terminal["payload"])
    assert "ACCEPTANCE:" in text, "the payload carries the acceptance section (04-payload)"
    assert acceptance in text, "the acceptance text is the reason this read exists"
    assert asyncio.run(_service_payload(key)) == text, (
        "the terminal restated the payload instead of forwarding the service's"
    )


def test_the_default_answer_stays_the_compact_projection(played, call) -> None:
    """No flag, no prose: the nine fields stay, and this is item four's other half.

    tests/test_card_projection.py keeps the *service* rows cheap; this keeps
    the *terminal's default* cheap, because it is the default `card show` body
    the eight call-site readers (`stage` after a refused move) actually consume.
    """

    key, acceptance, description = _prose_card(call, "the cheap row stays cheap")
    code, body, err = call(["card", "show", key])
    assert code == 0, f"the board refused the compact read: {err}"
    assert set(body) == COMPACT, "the default answer widened past its nine fields"
    assert body["stage"] == "backlog", "and the field the call sites read is still there"
    dumped = json.dumps(body, ensure_ascii=False)
    assert acceptance not in dumped, "the acceptance text leaked into the default answer"
    assert description not in dumped, "the description leaked into the default answer"
    assert "ACCEPTANCE" not in dumped, "no payload section label belongs in a compact row"


def test_an_over_cap_payload_is_refused_whole_at_the_terminal(
    board, call, monkeypatch, refusal_code
) -> None:
    """The flag carries the door's refusal unchanged: BUDGET, its numbers, no body.

    The cap is the setting `limits.card_payload_tokens` moved by env one token
    under this card's own measured payload — never a width typed here. The
    terminal exits 1, stderr names subject, unit, cap and measured count, and
    stdout holds nothing at all: a shortened card would be the silent
    truncation docs/04 rule 4 forbids. The compact read is untouched by the
    lowered cap, because it renders no payload.
    """

    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    key, _acceptance, _description = _prose_card(call, "a card too wide for the payload cap")
    text = asyncio.run(_service_payload(key))
    measured = count_tokens(text)
    cap = measured - 1
    monkeypatch.setenv("KABANAI_LIMITS__CARD_PAYLOAD_TOKENS", str(cap))

    code, stdout_body, err = call(["card", "show", key, "--payload"])
    assert code == 1, "an over-cap payload must be refused, not printed short"
    assert refusal_code(err) == "BUDGET"
    assert json.loads(err)["error"]["details"] == {
        "subject": "card.payload",
        "unit": "tokens",
        "cap": cap,
        "measured": measured,
    }, "the refusal quotes the count of the text it refused, not of a truncated one"
    assert stdout_body == {}, "no payload of any width reached stdout"

    code, compact, _err = call(["card", "show", key])
    assert code == 0 and compact["key"] == key, (
        "the refusal belongs to the payload read, not to the verb"
    )


def test_a_key_no_card_answers_is_refused_naming_it(board, call, refusal_code) -> None:
    """`UNKNOWN_CARD` at either door — the payload branch refuses like the compact one."""

    assert call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])[0] == 0
    for flag in ([], ["--payload"]):
        code, stdout_body, err = call(["card", "show", "KBN-404", *flag])
        assert code == 1, f"an unverified key sailed through the {flag or 'compact'} read"
        assert refusal_code(err) == "UNKNOWN_CARD"
        assert json.loads(err)["error"]["details"] == {"card": "KBN-404"}, (
            "the refusal must carry the key the caller wrote wrong (docs/06-conventions)"
        )
        assert stdout_body == {}, "a refusal answers no body on stdout"
