"""The wrapper's door to the board (docs/09: the worker never opens the board DB).

The wrapper writes to the board only through the board's own verbs — it is an
MCP client, never a writer into server tables (docs/09 one-write-path, CLAUDE.md).
This protocol names the verbs the duties call — the git duty's since KBN-76, the
close and heartbeat duties' since KBN-77, the skills duty's since KBN-78; the
concrete MCP client over the board's HTTP door is the runner loop's concern (a
later card), and the tests inject an in-process implementation that drives the
board through its own MCP door (tests/test_wrapper_git.py,
tests/test_wrapper_close.py, tests/test_wrapper_driver.py).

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
    """The board verbs the wrapper's duties call (docs/06 `get_card_raw`,
    `link_branch`, `report_branch_state` for the git duty; `get_attempts`,
    `post_debrief` and `heartbeat` for the close and heartbeat duties, KBN-77;
    `get_skills` for the skills duty, KBN-78). Each answers the tool's body;
    `unwrap` turns a refusal into a `BoardRefusal`. The wrapper never writes a
    server table directly.

    `get_skills` is the one verb whose production implementation is **owed**
    (KBN-78 open point 1): docs/06's tool table names no skill verb today, and
    the server-side read lands with the skills library (docs/10 M4: "Skills
    library + runner sync"), which also claims the `skill.added` event's owner
    `skills`. Until it lands the wrapper has no production path to call the
    verb through — the tests answer it with a double over rows seeded as test
    scaffolding on the test board (tests/test_wrapper_driver.py).

    The merge executor (KBN-79, `git.GitDuty.execute_merge`) calls no new verb:
    it is **handed** the contract `{base, branch}` the board granted, reads the
    card title through `get_card_raw`, and reports through
    `report_branch_state`. There is no `request_merge` verb here — the
    production path by which the runner loop comes to hold a grant is owed the
    way `get_skills` is, and the loop's wiring is a later card (docs/09: the
    concrete MCP client is the runner loop's concern).
    """

    async def get_card_raw(self, card_key: str) -> dict[str, Any]: ...

    async def link_branch(self, card_key: str, branch: str, base: str) -> dict[str, Any]: ...

    async def report_branch_state(
        self, card_key: str, branch: str, state: str, head_sha: str | None = None
    ) -> dict[str, Any]: ...

    async def get_attempts(self, card_key: str, limit: int | None = None) -> dict[str, Any]: ...

    async def post_debrief(
        self,
        attempt_id: str,
        failure_class: str,
        summary: str,
        pointers: dict[str, Any],
        suggestion: str | None = None,
    ) -> dict[str, Any]: ...

    async def heartbeat(
        self, attempt_id: str | None = None, project: str | None = None
    ) -> dict[str, Any]: ...

    async def get_skills(self, project: str) -> dict[str, Any]: ...