"""MCP tool handlers: one function per docs/06 tool, one service call per handler.

What a handler adds to the service layer is exactly three things: it resolves the
names its arguments carry (`card_key`, `attempt_id`, `project`) to the ids the
services ask for, it asks `actors.service.authenticate` who the bearer is for the
project the call acts on — the same call REST makes — and it calls one service
function. Levels, roles, the state machine, the lease rules and the caps all live
in the services, so the door cannot skip a check the CLI would have made.

A refusal is rendered here, once: the SDK swallows an unhandled exception into
`Error executing tool <name>` and logs the original (*verified* against 2.3.0), so
letting `Rejected` escape would lose the code, the message and the `legal` set the
docs name as the contract.

`TOOLS` is the registry the door installs, in the order of the docs/06 table.
`request_merge` left the boundary list when M2 built the merge grant behind it
(KBN-79), and with it the list is empty: all 24 tools act, and none answers a
named refusal without reading the board. `record_review` left it when M2 built
the review service behind it (KBN-73), `create_subtask` when M2 built the child
mint behind it (KBN-74), and `split_card` when M2 built the split behind it
(KBN-75).
"""

from __future__ import annotations

import json
from collections.abc import Callable

from mcp.server.auth.middleware.auth_context import get_access_token

from ..core.db import readonly, transaction
from ..core.errors import UNKNOWN_PROJECT, Rejected, refusal, reject
from ..modules.actors.service import authenticate, present
from ..modules.attempts.service import (
    claim,
    complete,
    find_attempt,
    history_items,
)
from ..modules.attempts.service import heartbeat as touch_lease
from ..modules.attempts.service import next_task as pick_next
from ..modules.attempts.service import post_debrief as file_debrief
from ..modules.cards.service import (
    comment,
    comments,
    find_card,
    flag,
    list_rows,
    payload,
    raw,
    unlink,
)
from ..modules.cards.service import create_subtask as mint_subtask
from ..modules.cards.service import move as move_card
from ..modules.cards.service import split as split_parent
from ..modules.cards.service import update as write_fields_through
from ..modules.gitops.service import grant as grant_of
from ..modules.gitops.service import ledger as ledger_of
from ..modules.gitops.service import link as link_branch_of
from ..modules.gitops.service import report as report_of
from ..modules.projects.service import find_project
from ..modules.reviews.service import record
from ..modules.skills.service import public_fields
from ..modules.skills.service import read as skills_of


def _presented() -> str:
    """The raw bearer the door authenticated, or "" when the call came with none.

    The MCP stack authenticates before a handler runs (`AuthContextMiddleware`), so a
    handler reads the actor handle here rather than parsing a header again. With no
    bearer — the in-process client, or any call that never got auth — `authenticate`
    reports `UNKNOWN_TOKEN`, which is a refusal, not a crash.
    """

    token = get_access_token()
    return "" if token is None else token.token


async def _actor_on_card(conn, card_ref: str) -> str:
    """The bearer's actor id, checked against the project that card lives in.

    The card is looked up first because docs/06 scopes a tool to "the project a tool
    acts on": a name the board does not know answers `UNKNOWN_CARD`, a bearer that
    reaches the project opens the door and the service then owns every rule.
    """

    card = await find_card(conn, card_ref)
    return (await authenticate(conn, presentation=_presented(), project_id=card.project_id)).id


async def _actor_on_project(conn, project_ref: str) -> str:
    """Same question for a call that names a project rather than a card."""

    project = await find_project(conn, project_ref)
    return (await authenticate(conn, presentation=_presented(), project_id=project.id)).id


async def _actor_on_attempt(conn, attempt_ref: str) -> tuple[str, str]:
    """The bearer's actor id and the project an attempt's card lives in.

    A tool that acts on an attempt is scoped through that attempt's card — an attempt
    row names no project itself, and inventing one from the token's scopes would pick
    a TTL the attempt never had.
    """

    attempt = await find_attempt(conn, attempt_ref)
    card = await find_card(conn, attempt.card_id)
    who = await authenticate(conn, presentation=_presented(), project_id=card.project_id)
    return who.id, card.project_id


async def whoami() -> dict[str, object]:
    """docs/06 `whoami`: actor id, level, project scopes, current live lease if any.

    Answered by `actors.service.present`, the same call REST's `GET /whoami` makes.
    """

    try:
        async with readonly() as conn:
            return await present(conn, presentation=_presented())
    except Rejected as exc:
        return refusal(exc)


async def next_task(project: str, domains: list[str] | None = None) -> dict[str, object]:
    """docs/06 `next_task`: the server picks and claims in one breath.

    The doc leaves `project` optional; a pick that names none would have to guess which
    project's levels, domains, TTLs and queue order to read, and the token's scopes can
    hold several — so the project is required here, and `domains` only narrows the
    actor's own domains.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_project(conn, project)
            card, attempt = await pick_next(
                conn,
                project_ref=project,
                actor_id=actor,
                domains=domains,
            )
            return {
                "key": card.key,
                "attempt": attempt.id,
                "stage": card.stage,
                "lease_expires_at": attempt.lease_expires_at,
            }
    except Rejected as exc:
        return refusal(exc)


async def claim_task(card_key: str) -> dict[str, object]:
    """docs/06 `claim_task`: the atomic claim; a lost race answers `ALREADY_CLAIMED`.

    Re-claiming while the bearer still holds the lease is idempotent per `attempt_id`
    (docs/06 conventions) — `attempts.service.claim` returns the same lease.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            card, attempt = await claim(conn, card_ref=card_key, actor_id=actor)
            return {
                "key": card.key,
                "attempt": attempt.id,
                "stage": card.stage,
                "lease_expires_at": attempt.lease_expires_at,
            }
    except Rejected as exc:
        return refusal(exc)


async def heartbeat(
    attempt_id: str | None = None,
    project: str | None = None,
) -> dict[str, object]:
    """docs/06 `heartbeat`: a lease refresh, so a quiet worker stays alive.

    docs/06 amendment (M1): this explicit call is the *only* refresh. docs/05's "any MCP
    call by the attempt refreshes automatically" belongs to the runner wrapper, which the
    runner-less MVP does not have; expiry stays the backstop, so a worker that goes quiet
    loses its lease and gets the `timeout` debrief rather than a silent renewal.

    With an `attempt_id` the project comes from that attempt's card; without one the
    caller names the project, because TTL and the stale window are read from that
    project's settings — naming neither would make the door invent a window. Either way
    the bearer is the caller, and only the actor that produced the attempt refreshes it.
    """

    try:
        async with transaction() as conn:
            if attempt_id is not None:
                actor, project_ref = await _actor_on_attempt(conn, attempt_id)
                target = attempt_id
            elif project is not None:
                actor = await _actor_on_project(conn, project)
                project_ref, target = project, None
            else:
                raise reject(
                    UNKNOWN_PROJECT,
                    "heartbeat needs the attempt to refresh or the project whose lease it holds",
                )
            row = await touch_lease(
                conn,
                project_ref=project_ref,
                actor_id=actor,
                attempt_ref=target,
            )
            return {
                "attempt": row.id,
                "heartbeat_at": row.heartbeat_at,
                "lease_expires_at": row.lease_expires_at,
            }
    except Rejected as exc:
        return refusal(exc)


async def get_card(card_key: str, include_debriefs: int | None = None) -> dict[str, object]:
    """docs/06 `get_card`: the agent-facing text payload, or `BUDGET`.

    Rendered and capped by `cards.service.payload` — and answered body for
    body at the other door that carries this text: `kabanai card show <key>
    --payload` (docs/06) goes through the same service call and answers the
    same `{key, payload}`, so the two doors read one card the same way and
    their bodies can be compared byte for byte. REST's `GET /cards/{key}`
    answers the card row's own fields, not this rendered text: it is a field
    view, like `get_card_raw`, not a payload view.
    """

    try:
        async with readonly() as conn:
            card = await find_card(conn, card_key)
            await authenticate(conn, presentation=_presented(), project_id=card.project_id)
            text = await payload(conn, card_ref=card.id, include_debriefs=include_debriefs)
            return {"key": card.key, "payload": text}
    except Rejected as exc:
        return refusal(exc)


async def get_card_raw(card_key: str) -> dict[str, object]:
    """docs/06 `get_card_raw`: the whole card, JSON columns as JSON, links included.

    Uncapped on purpose — `get_card` is the cheap view, this is the exact one, and a
    card too wide for the payload cap is still readable field by field.
    """

    try:
        async with readonly() as conn:
            card = await find_card(conn, card_key)
            await authenticate(conn, presentation=_presented(), project_id=card.project_id)
            return await raw(conn, card_ref=card.id)
    except Rejected as exc:
        return refusal(exc)


async def list_cards(
    project: str,
    limit: int,
    stage: str | None = None,
    domain: str | None = None,
    label: str | None = None,
    flag: str | None = None,
) -> dict[str, object]:
    """docs/06 `list_cards`: compact rows, never descriptions.

    `limit` is required (docs/06 lists it with no `?`) so a scan has an end the caller
    chose; blocked cards are already dropped from the live stages, which is why the doc
    states `unblocked_only=true` as behavior rather than as a knob to turn off.
    `label` and `flag` narrow the same queue the row describes (one value each), and
    an unresolved name is refused `UNKNOWN_LABEL` / `UNKNOWN_FLAG` by the service —
    this handler forwards, it builds neither rows nor rules.
    """

    try:
        async with readonly() as conn:
            await _actor_on_project(conn, project)
            return {
                "cards": await list_rows(
                    conn,
                    project_ref=project,
                    stage=stage,
                    domain=domain,
                    label=label,
                    flag=flag,
                    limit=limit,
                )
            }
    except Rejected as exc:
        return refusal(exc)


async def get_attempts(card_key: str, limit: int | None = None) -> dict[str, object]:
    """docs/06 `get_attempts`: the debrief history, newest first.

    An agent reads it before it retries: the summaries say what already failed. The entry
    is the one caller-facing item docs/06's row names — `attempt`, `actor`, `status`,
    `outcome`, `failure_class`, `summary`, `verification_results`, `pointers`, `usage` —
    built in `attempts.service.history_items`, the place every transport calls (KBN-54):
    this door answers the same body the terminal's `attempt history` and the REST sibling
    `GET /cards/{key}/attempts` answer, `summary` among them, so one attempt cannot mean
    two things depending on which door read it.

    What the item copies is the service's rule, not this handler's: the stored text goes
    through `reported_items` and `reported_object` — an item answers the keys it was
    stored with, a stored verdict is not re-judged to agree with the outcome, stored
    order is kept, and an object that reported nothing answers the `{}` docs/03 declares
    as that column's default.

    A card whose history holds text this board cannot parse is refused **as a whole**, at
    this door and at the terminal, by the scan `attempts.service.history` runs before any
    `limit` cut: `MALFORMED_COLUMN`, `details.malformed` naming every damaged attempt of
    the card the caller named (docs/06-conventions, KBN-60, its radius widened to the
    three columns this read hands over by KBN-63). No entry arrives beside that refusal,
    and a small `limit` hides none of the damage.
    """

    try:
        async with readonly() as conn:
            await _actor_on_card(conn, card_key)
            return {"attempts": await history_items(conn, card_ref=card_key, limit=limit)}
    except Rejected as exc:
        return refusal(exc)


async def update_card(card_key: str, fields: dict) -> dict[str, object]:
    """docs/06 `update_card`: field edits through the whitelist and level rules.

    `cards.service.update` decides what the level may touch and refuses an edit that
    would push the rendered card past the payload cap; the handler only says which card.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            card = await write_fields_through(
                conn,
                card_ref=card_key,
                actor_id=actor,
                fields=fields,
            )
            return {"key": card.key, "stage": card.stage, "fields": sorted(fields)}
    except Rejected as exc:
        return refusal(exc)


async def move_stage(card_key: str, to: str, reason: str) -> dict[str, object]:
    """docs/06 `move_stage`: the state machine answers; an illegal move names the legal set.

    The reason is stored in the event payload — a stage move with no stated reason is
    unanswerable later, which is why docs/06 requires it.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            card = await move_card(
                conn,
                card_ref=card_key,
                actor_id=actor,
                to_stage=to,
                reason=reason,
            )
            return {"key": card.key, "stage": card.stage}
    except Rejected as exc:
        return refusal(exc)


async def complete_attempt(
    attempt_id: str,
    outcome: str,
    verification_results: list[dict] | None = None,
    pointers: dict | None = None,
    usage: dict | None = None,
) -> dict[str, object]:
    """docs/06 `complete_attempt`: closes the row's life as `completed`.

    Idempotent per `attempt_id` (docs/06 conventions): a retry after a lost network
    response re-answers the same row instead of closing it and auditing it twice. The
    bearer is handed to the service as the caller, so an agent naming someone else's
    attempt answers `NOT_LEASE_HOLDER`. An `outcome=success` report that leaves a
    command this card declares out of it answers `INCOMPLETE_VERIFICATION` from
    the service before the row closes (docs/06), so the attempt stays live and
    the same call can be re-sent with the full report; the demand that each
    declared command *passed* stays gated where `cards.service.move` asks.

    `pointers` and `usage` are this door's since 2026-11-02 (KBN-63) — the terminal
    already had `--pointers-json` and `--usage-json`, and this tool took `pointers` but
    silently **dropped** `usage`, so the same report meant two things depending on which
    door filed it. Both arguments are handed to the same service call the terminal makes,
    which is where their rules live: each must be an object (outer kind only,
    `MALFORMED_ARGUMENT`) and each is measured against `limits.card_payload_tokens` as
    its own subject (`BUDGET`, nothing truncated), both refused before the row closes and
    before any part of the report is stored, so the attempt stays leased and the same
    `attempt_id` closes with a report that fits (docs/06 `complete_attempt`). This handler
    holds no check of its own beyond the typed argument the SDK enforces for it.
    """

    try:
        async with transaction() as conn:
            actor, _scope = await _actor_on_attempt(conn, attempt_id)
            row = await complete(
                conn,
                attempt_ref=attempt_id,
                actor_id=actor,
                outcome=outcome,
                verification_results=verification_results,
                pointers=pointers,
                usage=usage,
            )
            return {"attempt": row.id, "status": row.status, "outcome": row.outcome}
    except Rejected as exc:
        return refusal(exc)


async def post_debrief(
    attempt_id: str,
    failure_class: str,
    summary: str,
    pointers: dict,
    suggestion: str | None = None,
) -> dict[str, object]:
    """docs/06 `post_debrief`: closes as failure and applies the docs/02 routing.

    The summary is measured against `limits.debrief_summary_tokens` before anything is
    written, and since 2026-11-02 (KBN-65) so is `pointers`: the service asks that
    argument's **outer kind** and measures it as the cap subject `attempt.pointers`
    before any part of the routing is written, so a report refused for its pointers
    closes nothing and the same `attempt_id` files again. The card's destination comes
    from the routing table, not from the caller. `pointers` is required **here** because
    docs/06 lists it without a `?` — an agent that cannot name a pointer yet passes `{}`
    — while the terminal's `--pointers-json` is optional; that divergence in
    requiredness is recorded in docs/06 and belongs to KBN-54's family of door/terminal
    parity, not to a card about one column's width and kind. This door types the
    argument as `complete_attempt` types its two blobs, so a non-object never reaches
    the service guard from here — it answers schema validation, with no structured
    body. The bearer is the caller the service checks: an agent may only debrief the
    attempt it produced.
    """

    try:
        async with transaction() as conn:
            actor, _scope = await _actor_on_attempt(conn, attempt_id)
            row = await file_debrief(
                conn,
                attempt_ref=attempt_id,
                actor_id=actor,
                failure_class=failure_class,
                summary=summary,
                pointers=pointers,
                suggestion=suggestion,
            )
            return {
                "attempt": row.id,
                "status": row.status,
                "outcome": row.outcome,
                "failure_class": row.failure_class,
            }
    except Rejected as exc:
        return refusal(exc)


async def add_comment(card_key: str, text: str) -> dict[str, object]:
    """docs/06 `add_comment`: prose for the card, audited as `comment.added`.

    A comment changes no state — the state machine, the flags and the branches are
    moved by the tools that name them.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            card = await comment(conn, card_ref=card_key, actor_id=actor, text=text)
            return {"key": card.key, "comment": "added"}
    except Rejected as exc:
        return refusal(exc)


async def get_comments(card_key: str, limit: int | None = None) -> dict[str, object]:
    """docs/06 `get_comments`: this card's comments, newest first.

    Each entry names the actor (``actor_id``), the comment text (``text``) and
    the moment it was written (``created_at``). The terminal sibling is
    ``kabanai card comments <key>`` and the REST sibling is
    ``GET /cards/{key}/comments``; both answer from the same service call
    (``cards.service.comments``), and neither transport builds its own view.

    A comment payload that does not parse answers ``MALFORMED_COLUMN`` as a
    scan that refuses the whole read before any ``limit`` cut (06-conventions).
    """

    try:
        async with readonly() as conn:
            await _actor_on_card(conn, card_key)
            return {
                "comments": await comments(conn, card_ref=card_key, limit=limit)
            }
    except Rejected as exc:
        return refusal(exc)


async def flag_card(
    card_key: str,
    set: dict | None = None,
    clear: list[str] | None = None,
) -> dict[str, object]:
    """docs/06 `flag_card`: the flags, with `blocked_by` routed to a link.

    `cards.service.flag` refuses an agent clearing `needs_human` — the escalation is a
    human's decision — and sends `set: {blocked_by: key}` to `link`, because blocked is
    a link in docs/02, not a flag.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            card = await flag(conn, card_ref=card_key, actor_id=actor, set=set, clear=clear)
            return {"key": card.key, "flags": json.loads(card.flags)}
    except Rejected as exc:
        return refusal(exc)


async def unlink_card(
    card_key: str,
    type: str,
    to_card_key: str,
    reason: str,
) -> dict[str, object]:
    """docs/06 `unlink_card`: undo one `card_links` row, and nothing else.

    The undo exists in M1 for one reason the docs name twice: the `env` failure class
    writes a `blocked_by` link to an `infra-fix` card without asking anyone, so a link
    nobody can remove parks a card forever. `cards.service.unlink` owns the checks and
    the delete; this handler only names the caller, because docs/06's level row is
    "1 (a link the bearer itself created); human for any" and the author is an audit
    fact the service reads, not something the caller may claim.

    The tool's `type` is required rather than defaulted, and `reason` too: docs/06 marks
    optional arguments with `?`, and neither carries one here — an undo whose reason the
    caller did not state is a row the feed cannot explain later. The argument is passed
    through untouched: docs/06 types it `blocked_by`, and `cards.service.unlink` refuses
    anything outside that signature, so the tool advertises four names rather than four
    kinds of link.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            removed = await unlink(
                conn,
                from_ref=card_key,
                to_ref=to_card_key,
                type=type,
                actor_id=actor,
                reason=reason,
            )
            source = await find_card(conn, card_key)
            target = await find_card(conn, to_card_key)
            return {
                "key": source.key,
                "unlinked": {"type": removed.type, "to_key": target.key},
            }
    except Rejected as exc:
        return refusal(exc)


async def link_branch(card_key: str, branch: str, base: str) -> dict[str, object]:
    """docs/06 `link_branch`: the ledger learns where this card is worked on.

    The service owns the branch namespace and stacked bases (docs/07); nothing here
    touches a repository.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            row = await link_branch_of(
                conn,
                card_ref=card_key,
                branch=branch,
                base=base,
                actor_id=actor,
            )
            return {"branch": row.branch, "base": row.base, "status": row.status}
    except Rejected as exc:
        return refusal(exc)


async def report_branch_state(
    card_key: str,
    branch: str,
    state: str,
    head_sha: str | None = None,
) -> dict[str, object]:
    """docs/06 `report_branch_state`: the agent's own report of branch state.

    Never probed (docs/07): the server stores what the caller says it did, and `done`
    later checks that ledger.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            row = await report_of(
                conn,
                card_ref=card_key,
                branch=branch,
                state=state,
                head_sha=head_sha,
                actor_id=actor,
            )
            return {"branch": row.branch, "status": row.status, "head_sha": row.head_sha}
    except Rejected as exc:
        return refusal(exc)


async def get_branch(card_key: str) -> dict[str, object]:
    """docs/06 `get_branch`: what the ledger says about this card's branches.

    The rows the `done` gate will judge, read back by the actor about to be
    judged by them (docs/02): `gitops.service.ledger`, the call the REST door
    and the gate's own reading sit on — one query path, no second SQL. A card
    with stacked branches (docs/07) answers every row, in branch-name order; a
    card that never linked one answers the empty list, because that is a true
    fact about that card. A key no card answers is `UNKNOWN_CARD` naming the
    key — `find_card` refuses before any ledger read — never an empty answer,
    which is already the answer for "no branches". Nothing here probes a
    repository: the state on a row is what `report_branch_state` was told.
    """

    try:
        async with readonly() as conn:
            await _actor_on_card(conn, card_key)
            return {
                "branches": [
                    {
                        "branch": row.branch,
                        "base": row.base,
                        "state": row.status,
                        "head_sha": row.head_sha,
                        "reported_at": row.reported_at,
                    }
                    for row in await ledger_of(conn, card_ref=card_key)
                ]
            }
    except Rejected as exc:
        return refusal(exc)


async def get_skills(project: str) -> dict[str, object]:
    """docs/06 `get_skills`: the project's skills-library rows.

    Shared (`project_id` null) and the project's own, in the body the wrapper's
    sync duty consumes (docs/05 duty 2, KBN-78): each row names `name`,
    `version`, `content`, `sha` and `project_id`, and the duty orders them —
    the project's own winning a name collision (last-wins). `skills.service.
    read` is the one query path and `skills.service.public_fields` the one
    field-set builder (KBN-54's rule, KBN-88): the handler wraps the body and
    builds no rule — the REST sibling `GET /projects/{ref}/skills` forwards the
    same five keys bare, so one library reads identically at both doors. A
    project the board does not know answers `UNKNOWN_PROJECT` naming it, never
    an empty library for a typo. The library is written at the human REST doors
    only (docs/08 Skills, KBN-87); docs/06 names no skill write verb — an agent
    reads the library, a maintainer or owner edits it.
    """

    try:
        async with readonly() as conn:
            await _actor_on_project(conn, project)
            return {
                "skills": [
                    public_fields(row) for row in await skills_of(conn, project_ref=project)
                ]
            }
    except Rejected as exc:
        return refusal(exc)


async def create_subtask(
    parent_key: str,
    title_en: str,
    description_en: str,
    priority: int,
    domain: str,
    acceptance: list[dict] | None = None,
) -> dict[str, object]:
    """docs/06 `create_subtask`: the child card, minted in the parent's project.

    Every rule is `cards.service.create_subtask`'s — the level gate the service
    enforces, the stage inheritance the row records (a `refinement` parent
    shapes a `ready` child, any other parent a `refinement` one), the caps and
    the pre-mint list guard exactly as any create answers, and the `parent`
    link in the same transaction as the `card.created` row — so a refused
    child writes nothing and consumes no card number. This handler holds no
    check of its own: it resolves the bearer against the parent's project like
    every card-scoped tool, says which parent and who is calling, and forwards
    the row's typed arguments untouched.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, parent_key)
            row = await mint_subtask(
                conn,
                parent_ref=parent_key,
                actor_id=actor,
                title=title_en,
                description=description_en,
                acceptance=acceptance,
                priority=priority,
                domain=domain,
            )
            return {"key": row.key, "stage": row.stage}
    except Rejected as exc:
        return refusal(exc)


async def split_card(
    card_key: str,
    children: list[dict],
    keep: str,
) -> dict[str, object]:
    """docs/06 `split_card`: the coarse card becomes its siblings in one transaction.

    Every rule is `cards.service.split`'s — the level gate, the stage and
    ownership rules, the per-child caps and the pre-mint list guard, the
    `split_from` links and the parent's marking per `keep` — all in the one
    transaction this handler opens, so a refused child costs the parent nothing
    and consumes no card number. This handler holds no check of its own: it
    resolves the bearer against the card's project like every card-scoped tool,
    says which parent and who is calling, and forwards the row's typed arguments
    untouched.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            return await split_parent(
                conn,
                card_ref=card_key,
                actor_id=actor,
                children=children,
                keep=keep,
            )
    except Rejected as exc:
        return refusal(exc)


async def record_review(
    card_key: str,
    attempt_id: str,
    items: list[dict],
    verdict: str,
) -> dict[str, object]:
    """docs/06 `record_review`: the reviewer's verdicts, recorded — nothing executed.

    The re-run of the card's `verification` commands (07-gate) is the reviewer's
    own terminal act: the commands are on the card so reviewers never improvise,
    and this door takes what the reviewer judged. Every rule is
    `reviews.service.record`'s — the ask's grammar, the reviewer gates (not the
    producer of the reviewed attempt, level 2 for an agent or maintainer+ for a
    human, `risk=high` a human), the fail routing (the card to `ready`, the
    per-item notes as comments, the budget charge with no second attempt row)
    and the all-pass move through the ledger gate — in the one transaction this
    handler opens. The bearer is resolved against the card's project like every
    card-scoped tool, and the handler holds no check of its own.
    """

    try:
        async with transaction() as conn:
            actor = await _actor_on_card(conn, card_key)
            return await record(
                conn,
                card_ref=card_key,
                attempt_ref=attempt_id,
                items=items,
                verdict=verdict,
                actor_id=actor,
            )
    except Rejected as exc:
        return refusal(exc)


async def request_merge(card_key: str) -> dict[str, object]:
    """docs/06 `request_merge`: the merge grant (07-merging).

    Every rule is `gitops.service.grant`'s — the review-passed event read, the
    merge-capable gates, the stacked-graph order and the contract `{base, branch}`
    it hands back — in the caller's read, and the handler holds no check of its
    own. The grant writes nothing and publishes no event: the merge itself is
    executed elsewhere (the wrapper at M2, the agent's own terminal at M1) and
    reported back through `report_branch_state`.
    """

    try:
        async with readonly() as conn:
            actor = await _actor_on_card(conn, card_key)
            return await grant_of(conn, card_ref=card_key, actor_id=actor)
    except Rejected as exc:
        return refusal(exc)


#: docs/06's table, all 24 rows in the doc's order — every row acts now: the
#: last declared boundary left the list when M2 built the merge grant behind it
#: (KBN-79), the way KBN-73/74/75 left theirs, and `get_skills` joined at the
#: end with M4's first card (KBN-87), the way every row since has: appended in
#: the order the docs' table grew.
TOOLS: list[Callable[..., object]] = [
    whoami,
    next_task,
    claim_task,
    heartbeat,
    get_card,
    get_card_raw,
    list_cards,
    get_attempts,
    update_card,
    move_stage,
    complete_attempt,
    post_debrief,
    add_comment,
    get_comments,
    flag_card,
    unlink_card,
    create_subtask,
    split_card,
    link_branch,
    record_review,
    request_merge,
    report_branch_state,
    get_branch,
    get_skills,
]
