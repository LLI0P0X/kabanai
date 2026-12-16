"""The wrapper's door to the board (docs/09: the worker never opens the board DB).

The git duty writes to the board only through the board's own verbs — it is an
MCP client, never a writer into server tables (docs/09 one-write-path, CLAUDE.md).
This protocol names the verbs the git duty calls; the concrete MCP client over the
board's HTTP door is the runner loop's concern (a later card), and the tests
inject an in-process implementation that drives the board through its own MCP door
(tests/test_wrapper_git.py).

Refusals are part of the contract (CLAUDE.md): when the board refuses a call it
answers a body carrying a named `code` and `details`. `unwrap` turns that body into
a `BoardRefusal` so the wrapper surfaces the code with its details — no silent
retry, no fallback, no false success. "A state it did not produce is never
reported" is the git duty's own refusal rule (docs/07, KBN-76).
"""

from __future__ import annotations

from typing import Any, Protocol


class BoardRefusal(Exception):
    """The board refused a wrapper call; carries the named code and its details.

    Surfacing the refusal is the point: the code names what went wrong
    (`CONFLICT`, `STALE_LEASE`, …) and the `details` let the caller act. A wrapper
    that swallowed this and reported a state anyway would be the false success
    docs/07 forbids.
    """

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"{code}: {message}")


def unwrap(response: dict[str, Any]) -> dict[str, Any]:
    """The body a verb answered, or a `BoardRefusal` naming the board's refusal.

    A success body carries its fields; a refusal body carries `error`. Anything
    else is a contract violation the wrapper surfaces rather than guesses at.
    """

    error = response.get("error")
    if isinstance(error, dict):
        details = error.get("details")
        raise BoardRefusal(
            str(error.get("code", "")),
            str(error.get("message", "")),
            details if isinstance(details, dict) else None,
        )
    if not response:
        raise BoardRefusal("", "the board answered an empty body", None)
    return response


class BoardClient(Protocol):
    """The board verbs the git duty calls (docs/06 `link_branch`, `report_branch_state`,
    `get_card_raw`). Each answers the tool's body; `unwrap` turns a refusal into a
    `BoardRefusal`. The wrapper never writes a server table directly.
    """

    async def get_card_raw(self, card_key: str) -> dict[str, Any]: ...

    async def link_branch(self, card_key: str, branch: str, base: str) -> dict[str, Any]: ...

    async def report_branch_state(
        self, card_key: str, branch: str, state: str, head_sha: str | None = None
    ) -> dict[str, Any]: ...