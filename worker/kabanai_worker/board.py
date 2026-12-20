"""The wrapper's door to the board (docs/09: the worker never opens the board DB).

The wrapper writes to the board only through the board's own verbs — it is an
MCP client, never a writer into server tables (docs/09 one-write-path, CLAUDE.md).
This protocol names the verbs the duties call — the git duty's since KBN-76, the
close and heartbeat duties' since KBN-77, the skills duty's since KBN-78, the
loop's own `next_task` and `get_card` since KBN-80; the concrete MCP client over
the board's HTTP door is still owed (KBN-80 picture 3's reading: the loop is a
function entry that takes the client injected), and the tests inject an
in-process implementation that drives the board through its own MCP door
(tests/test_wrapper_git.py, tests/test_wrapper_close.py,
tests/test_wrapper_driver.py, tests/test_wrapper_loop.py).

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


#: The code docs/06's `next_task` row names for the ordinary empty queue (and
#: the cap-filtered queue): the answer the runner loop backs off on, never a
#: refusal (KBN-80 picture 2's reading).
NO_TASK = "NO_TASK"


def unwrap_pick(response: dict[str, Any]) -> dict[str, Any] | None:
    """The `next_task` body: the claim, or `None` — the ordinary empty queue.

    NO_TASK is not a refusal here: docs/06 names it the answer an empty queue
    gives ("Returns `NO_TASK` otherwise"), so it converts to `None` and the
    loop backs off `worker.idle_backoff_s`. Every other error body reaches
    `unwrap` and surfaces as `BoardRefusal` — `MALFORMED_COLUMN` among them: a
    pick the board could not read is never an empty queue it could (docs/06
    `next_task` row, KBN-50). The conversion is shipped here so every
    implementation of the protocol — the production MCP client when it lands,
    the test doubles today — answers the same way (KBN-80 picture 2's
    reading: the protocol method returns the claim or `None`, and this helper
    is what checks the code).
    """

    error = response.get("error")
    if isinstance(error, dict) and str(error.get("code", "")) == NO_TASK:
        return None
    return unwrap(response)


class BoardClient(Protocol):
    """The board verbs the wrapper's duties call (docs/06 `get_card_raw`,
    `link_branch`, `report_branch_state` for the git duty; `get_attempts`,
    `post_debrief` and `heartbeat` for the close and heartbeat duties, KBN-77;
    `get_skills` for the skills duty, KBN-78; `next_task` and `get_card` for
    the runner loop, KBN-80). Each answers the tool's body; `unwrap` turns a
    refusal into a `BoardRefusal` — `unwrap_pick` the one exception, turning
    `NO_TASK` into `None`, the ordinary empty queue. The wrapper never writes a
    server table directly.

    `get_skills`'s server-side read landed with the skills library (KBN-87:
    docs/06's `get_skills` row, `skills.service.read`, and the `skills`
    module claiming the `skill.*` event family). The production MCP-client
    path is still **owed** the way every verb's is (KBN-78 open point 1's
    other half): until it lands the wrapper has no production path to call
    the verb through — the tests answer it with a double over rows seeded as
    test scaffolding on the test board (tests/test_wrapper_driver.py), and
    tests/test_skills.py walks the production door's body into the same duty.

    `next_task` and `get_card` are the loop's own (KBN-80, picture 3): the
    atomic claim + lease (docs/06 `next_task` row — the success body
    `{key, attempt, stage, lease_expires_at}`, the attempt id feeding prepare,
    the heartbeat and the close) and the rendered 04 payload that is duty 3's
    initial prompt. Both door tools exist; their production MCP-client path
    stays owed the way `get_skills` is — the loop takes the client injected.

    The merge executor (KBN-79, `git.GitDuty.execute_merge`) calls no new verb:
    it is **handed** the contract `{base, branch}` the board granted, reads the
    card title through `get_card_raw`, and reports through
    `report_branch_state`. There is no `request_merge` verb here, and the
    production path by which the runner loop comes to hold a grant is owed the
    way `get_skills` is: the loop (KBN-80, `loop.py`) records grant acquisition
    as outside the cycle — owed, not built (KBN-80 picture 7). What docs/09
    actually says of the client is the Worker runner passage's boundary — the
    worker "never opens the board DB — MCP + HTTPS only" — and naming the
    concrete client the loop's concern is this card's reading, not the doc's
    sentence (KBN-80 picture 6 corrects the citation that claimed otherwise).
    """

    async def next_task(
        self, project: str, domains: list[str] | None = None
    ) -> dict[str, Any] | None: ...

    async def get_card(self, card_key: str) -> dict[str, Any]: ...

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