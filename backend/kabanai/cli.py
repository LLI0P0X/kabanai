"""The human-side CLI (docs/10 M0): board verbs a person types by hand.

This is a transport, not a policy: a verb resolves names to ids, opens exactly
one transaction and calls the module service that owns the rules. Levels, roles,
the state machine and the caps are enforced inside those services, so a CLI call
cannot skip a check an MCP call would have made.

A human working the board by hand acts as the actor they name (`--owner`,
`--actor`); tokens belong to agents (docs/05 — a human is authenticated by the
UI/login path, and login lands at M5, so the CLI names the actor explicitly).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .core.db import DB_PATH_ENV, DEFAULT_DB_PATH, readonly, snapshot_board, transaction
from .core.errors import MALFORMED_ARGUMENT, Rejected, reject
from .events.bus import feed
from .modules.actors.service import (
    actor as actor_of,
)
from .modules.actors.service import (
    add_agent,
    add_human,
    issue_token,
    present,
)
from .modules.attempts.service import (
    claim as claim_attempt,
)
from .modules.attempts.service import (
    complete as complete_attempt,
)
from .modules.attempts.service import (
    heartbeat,
    history,
    lease_of,
    next_task,
    post_debrief,
    reported_items,
    reported_object,
)
from .modules.attempts.service import release as release_lease
from .modules.cards.service import (
    comment,
    comments,
    find_card,
    list_rows,
    parse_column,
    payload,
)
from .modules.cards.service import (
    create as create_card,
)
from .modules.cards.service import (
    flag as flag_card,
)
from .modules.cards.service import (
    move as move_card,
)
from .modules.cards.service import (
    update as update_card,
)
from .modules.gitops.service import ledger as branch_ledger
from .modules.gitops.service import link as link_branch
from .modules.gitops.service import report as report_branch
from .modules.projects.service import create_project, find_project

ITEM_SEP = "|"
DEFAULT_LANG = "en"
#: board groups that take a verb; `backup` has none, it owns its own engine.
GROUPS = ("project", "human", "agent", "token", "card", "attempt", "branch", "events")
#: verbs that change nothing: served from a read-only connection.
READ_ONLY = frozenset(
    {
        ("token", "whoami"),
        ("card", "show"),
        ("card", "list"),
        ("card", "comments"),
        ("attempt", "current"),
        ("attempt", "history"),
        ("branch", "show"),
        ("events", "show"),
    }
)
#: what a human types for the reported `ok` of a verification result (docs/03
#: `[{cmd,ok,output_ref}]`): a slot holding neither these nor `FALSE_WORDS` is
#: not a report of anything, so it refuses (docs/06 `MALFORMED_ARGUMENT`) rather
#: than reading as a failed report. Spelled exactly: the refusal names this set,
#: which is a better answer than guessing what `OK` meant.
TRUE_WORDS = frozenset({"ok", "true", "yes", "pass", "passed", "1"})
#: the negative half of the same verdict slot.
FALSE_WORDS = frozenset({"false", "no", "fail", "failed", "0"})
#: the fields docs/03 `attempts.verification_results` keeps, in the order a
#: reported result must be typed in: a short entry has no verdict slot at all.
VERDICT_FIELDS = ("cmd", "ok", "output_ref")
VERDICT_ORDER = ITEM_SEP.join(VERDICT_FIELDS)


#: the character that protects a delimited entry from its own separator
#: (03-notes, 06-conventions): `\|` is a literal separator, `\\` a literal
#: backslash. A backslash that starts neither of these is not an escape.
ITEM_ESC = "\\"
#: what each declared escape becomes, and the only two the grammar declares, so
#: `legal` on the refusal can name them instead of describing them.
ITEM_ESCAPES: dict[str, str] = {ITEM_SEP: ITEM_SEP, ITEM_ESC: ITEM_ESC}


def _unescape(field: str) -> str:
    """The declared escapes of a field before the last present one; every other backslash stays."""

    out: list[str] = []
    at = 0
    while at < len(field):
        nxt = field[at + 1 : at + 2]
        if field[at] == ITEM_ESC and nxt in ITEM_ESCAPES:
            out.append(ITEM_ESCAPES[nxt])
            at += 2
            continue
        out.append(field[at])
        at += 1
    return "".join(out)


def _cut(option: str, order: Sequence[str]) -> list[str]:
    r"""Cut one delimited entry into its declared fields, escapes honoured (03-notes).

    A boundary is a separator that is not part of an escape sequence: the first
    `len(order) - 1` of them set the boundaries and everything after the last one
    is the last field, which is why a last field carrying a quoted alternation —
    `a1|a text|grep -nE "left|right" notes.md` — is one well-formed entry and not
    three. The cut stays positional from the left, so an entry that declares no
    escape is cut exactly as it has always been and nothing stored correctly
    today changes shape.

    The declared escapes resolve in every field **before** the last present one,
    and never in that last field itself — not even when the tail is missing,
    because a `verify` or `output_ref` typed whole is full of `\|` written by a
    regex author who meant a literal pipe, and resolving it there would quietly
    change what the stored command matches. So the entry that escapes a separator
    in a field before the last has said it knows this grammar, and for that entry
    the declared order is exact: carrying more unescaped separators than
    `len(order) - 1` is a string the caller mis-typed, and choosing which of them
    was meant for the last field would store a boundary this transport invented.
    That refuses, naming the offset the surplus separator sits at, so the caller
    fixes the string instead of guessing at it (06-conventions, the transport case
    of `MALFORMED_ARGUMENT`).
    """

    last = len(order) - 1
    fields: list[str] = []
    escapes_in: list[int] = []
    start = 0
    surplus: int | None = None
    at = 0
    while at < len(option):
        char = option[at]
        nxt = option[at + 1 : at + 2]
        if char == ITEM_ESC and nxt in ITEM_ESCAPES:
            escapes_in.append(len(fields))
            at += 2
            continue
        if char == ITEM_SEP:
            if len(fields) < last:
                fields.append(option[start:at])
                start = at + 1
            elif surplus is None:
                surplus = at
        at += 1
    fields.append(option[start:])
    # An escape is only honoured in a field that is not the last present one, and
    # it is such a field that declares the entry knows this grammar.
    resolved = len(fields) - 1
    if surplus is not None and any(where < resolved for where in escapes_in):
        expected = ITEM_SEP.join(order)
        raise reject(
            MALFORMED_ARGUMENT,
            f"a delimited entry is {expected}; {option!r} escapes a separator and "
            f"still carries one that is not escaped, at offset {surplus} past the "
            f"{last} boundaries of its {len(order)} fields",
            legal=sorted(ITEM_ESC + key for key in ITEM_ESCAPES),
            details={"entry": option, "expected": expected, "position": surplus},
        )
    return [_unescape(one) for one in fields[:resolved]] + fields[resolved:]


def _item(option: str, names: Sequence[str]) -> Mapping:
    """`a|b|c` -> {name: value}; a missing tail part stays absent, never invented."""

    return dict(zip(names, _cut(option, names), strict=False))


def _acceptance(items: Sequence[str] | None) -> list[dict] | None:
    if items is None:
        return None
    return [{**_item(one, ("id", "text", "verify"))} for one in items]


def _verification(items: Sequence[str] | None) -> list[dict] | None:
    if items is None:
        return None
    return [{**_item(one, ("cmd", "note"))} for one in items]


def _pointers(items: Sequence[str] | None) -> list[dict] | None:
    if items is None:
        return None
    return [{**_item(one, ("path", "note"))} for one in items]


def _results(items: Sequence[str] | None) -> list[dict] | None:
    """`cmd|ok|output_ref` -> {cmd, ok, output_ref}: `ok` is a reported verdict.

    A report that cannot say which way it went is refused, never stored: a short
    entry (`cmd|note`, the *declaration* shape typed into the verdict slot) has
    no verdict field at all, and a verdict slot holding a word from neither list
    reports nothing. Guessing `ok: false` there would invent a failed verdict no
    caller reported, and the `review_queue` gate reads exactly that field, so the
    card would strand on a report its producer believed was green (docs/06
    `MALFORMED_ARGUMENT`). The declaration parsers above keep allowing a missing
    tail — this grammar is the one that carries a verdict.
    """

    if items is None:
        return None
    reported = []
    for one in items:
        fields = dict(_item(one, VERDICT_FIELDS))
        if len(fields) != len(VERDICT_FIELDS):
            raise reject(
                MALFORMED_ARGUMENT,
                f"a reported verification result is {VERDICT_ORDER}; {one!r} fills "
                f"{len(fields)} of its {len(VERDICT_FIELDS)} fields",
                legal=sorted(TRUE_WORDS | FALSE_WORDS),
                details={"entry": one, "expected": VERDICT_ORDER},
            )
        verdict = str(fields["ok"])
        if verdict not in TRUE_WORDS and verdict not in FALSE_WORDS:
            raise reject(
                MALFORMED_ARGUMENT,
                f"the ok slot of {one!r} is {verdict!r}, neither a verdict nor its "
                f"negative; expected {VERDICT_ORDER}",
                legal=sorted(TRUE_WORDS | FALSE_WORDS),
                details={"entry": one, "expected": VERDICT_ORDER, "slot": "ok"},
            )
        fields["ok"] = verdict in TRUE_WORDS
        reported.append(fields)
    return reported


def _json_object(text: str) -> dict:
    """A `--*-json` argument: argparse reports a bad payload, the CLI never guesses."""

    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    if not isinstance(loaded, dict):
        raise argparse.ArgumentTypeError("the value must be a JSON object")
    return loaded


def _flag_entry(text: str) -> tuple[str, object]:
    """Cut one `--set NAME=VALUE` entry into the pair the service receives (docs/04).

    The split is grammar, not rule: an entry with no `=` is not an ask the
    service can receive — the verb builds its `set` dict out of these pairs —
    so argparse answers it with usage text on stderr and exit 2, the same
    answer `card next` gives for a missing `--project`, and never a code of
    docs/06. Everything past the first `=` is the value, and the terminal
    converts spelling only: `true` and `false` become booleans, every other
    value travels as text. An unknown key, a non-boolean, a `risk` outside the
    three levels therefore reaches `cards.service.flag` exactly as the caller
    typed it and is refused by the service, whose body is the answer — this
    function holds no key list and checks nothing.
    """

    name, sep, value = text.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError(f"the value must be NAME=VALUE, not {text!r}")
    if value == "true":
        return name, True
    if value == "false":
        return name, False
    return name, value


class _Parser:
    def __init__(self) -> None:
        self.top = argparse.ArgumentParser(
            prog="kabanai",
            description="the kabanai board, from a terminal",
        )
        self.top.add_argument(
            "--db",
            help=f"board file (default: {DEFAULT_DB_PATH}; see {DB_PATH_ENV})",
        )
        subs = self.top.add_subparsers(dest="group", required=True)
        self.groups = {
            name: subs.add_parser(name).add_subparsers(dest="verb", required=True)
            for name in GROUPS
        }
        subs.add_parser("backup").add_argument("dest")

    def group(self, name: str) -> Any:
        return self.groups[name]

    def build(self) -> None:
        add = self.group("project").add_parser("add")
        add.add_argument("name")
        add.add_argument("--prefix", required=True, help="card key prefix, e.g. KBN")
        add.add_argument("--owner", help="human who becomes the project owner")
        add.add_argument("--workspace", help="workspace name (default: default)")
        add.add_argument("--lang", default=DEFAULT_LANG)

        add = self.group("human").add_parser("add")
        add.add_argument("name")
        add.add_argument("--project", required=True)
        add.add_argument("--email")
        add.add_argument("--lang", default=DEFAULT_LANG)
        add.add_argument("--role", default="member")

        add = self.group("agent").add_parser("add")
        add.add_argument("name")
        add.add_argument("--project", required=True)
        add.add_argument("--level", type=int, required=True)
        add.add_argument("--model")
        add.add_argument("--driver", help="'claude-code' or 'custom:<path>' (docs/05)")
        add.add_argument("--role", default="member")
        add.add_argument("--domain", action="append", help="restrict the agent to these domains")

        add = self.group("token").add_parser("issue")
        add.add_argument("--project", required=True)
        add.add_argument("--actor", required=True)
        add.add_argument("--scope", action="append", help="extra scope, e.g. jobs:translate")
        add.add_argument("--expires-min", type=int)

        who = self.group("token").add_parser("whoami")
        who.add_argument(
            "--token",
            required=True,
            help="the bearer to present (docs/06 `whoami`; no header carries it, so type it)",
        )

        add = self.group("card").add_parser("add")
        add.add_argument("--project", required=True)
        add.add_argument("--actor", required=True)
        add.add_argument("--title", required=True)
        add.add_argument("--description", default="")
        add.add_argument("--acceptance", action="append", help="id|text|verify")
        add.add_argument("--verification", action="append", help="cmd|note")
        add.add_argument("--pointer", action="append", help="path|note")
        add.add_argument("--label", action="append")
        add.add_argument("--docs-notes")
        add.add_argument("--priority", type=int)
        add.add_argument("--min-level", type=int)
        add.add_argument("--domain")
        upd = self.group("card").add_parser("update")
        upd.add_argument("key")
        upd.add_argument("--actor", required=True)
        upd.add_argument("--title", help="edits title_en (same cap as card add)")
        upd.add_argument("--description", help="edits description_en (same cap as card add)")
        upd.add_argument(
            "--acceptance", action="append", help="id|text|verify; the list replaces the column"
        )
        upd.add_argument(
            "--verification", action="append", help="cmd|note; the list replaces the column"
        )
        upd.add_argument(
            "--pointer", action="append", help="path|note; the list replaces the column"
        )
        upd.add_argument("--label", action="append", help="replaces the card's labels")
        upd.add_argument("--docs-notes")
        upd.add_argument("--priority", type=int)
        upd.add_argument("--min-level", type=int, help="agents raise it; lowering is a human move")
        upd.add_argument("--branch", help="the branch refinement recorded for this card")
        show = self.group("card").add_parser("show")
        show.add_argument("key")
        show.add_argument(
            "--payload",
            action="store_true",
            help="answer the agent-facing payload (docs/06 `get_card`) instead of the compact row",
        )
        mv = self.group("card").add_parser("move")
        mv.add_argument("key")
        mv.add_argument("--to", required=True)
        mv.add_argument("--actor", required=True)
        mv.add_argument("--reason", required=True)
        lst = self.group("card").add_parser("list")
        lst.add_argument("--project", required=True)
        lst.add_argument("--stage")
        lst.add_argument("--limit", type=int)
        lst.add_argument("--domain")
        lst.add_argument("--label", help="only cards carrying this label (docs/06 list_cards)")
        lst.add_argument("--flag", help="only cards carrying this flag (docs/06 list_cards)")
        say = self.group("card").add_parser("comment")
        say.add_argument("key")
        say.add_argument("--actor", required=True)
        say.add_argument("--text", required=True)
        read_comments = self.group("card").add_parser("comments")
        read_comments.add_argument("key")
        read_comments.add_argument("--limit", type=int)
        flg = self.group("card").add_parser("flag")
        flg.add_argument("key")
        flg.add_argument("--actor", required=True)
        flg.add_argument(
            "--set",
            action="append",
            metavar="NAME=VALUE",
            type=_flag_entry,
            help="set one flag; true/false become booleans, every other value travels as text",
        )
        flg.add_argument(
            "--clear",
            action="append",
            metavar="NAME",
            help="clear one flag; clearing needs_human is a human move, the service refuses",
        )
        nxt = self.group("card").add_parser("next")
        nxt.add_argument("--project", required=True)
        nxt.add_argument("--actor", required=True)

        claim = self.group("attempt").add_parser("claim")
        claim.add_argument("key")
        claim.add_argument("--actor", required=True)
        done = self.group("attempt").add_parser("complete")
        done.add_argument("id")
        done.add_argument("--outcome", required=True)
        done.add_argument("--verification", action="append", help="cmd|ok|output_ref")
        done.add_argument("--usage-json", type=_json_object)
        done.add_argument("--pointers-json", type=_json_object, help="branch,commits,transcript")
        debrief = self.group("attempt").add_parser("debrief")
        debrief.add_argument("id")
        debrief.add_argument("--class", required=True, dest="class_", help="docs/02 failure_class")
        debrief.add_argument("--summary", required=True)
        debrief.add_argument("--suggestion")
        debrief.add_argument("--pointers-json", type=_json_object)
        beat = self.group("attempt").add_parser("heartbeat")
        beat.add_argument("--project", required=True)
        beat.add_argument("--actor", required=True)
        beat.add_argument("--attempt")
        let = self.group("attempt").add_parser("release")
        let.add_argument("id")
        let.add_argument("--actor", required=True)
        let.add_argument("--reason", required=True)
        current = self.group("attempt").add_parser("current")
        current.add_argument("--project", required=True)
        current.add_argument("--actor", required=True)
        past = self.group("attempt").add_parser("history")
        past.add_argument("--card", required=True)
        past.add_argument("--limit", type=int)

        lnk = self.group("branch").add_parser("link")
        lnk.add_argument("key")
        lnk.add_argument("name")
        lnk.add_argument("--base")
        lnk.add_argument("--actor", required=True)
        rep = self.group("branch").add_parser("report")
        rep.add_argument("key")
        rep.add_argument("name")
        rep.add_argument("state")
        rep.add_argument("sha", nargs="?")
        rep.add_argument("--actor", required=True)
        shown = self.group("branch").add_parser("show")
        shown.add_argument("key")

        show = self.group("events").add_parser("show")
        show.add_argument("--project")
        show.add_argument("--card")
        show.add_argument("--limit", type=int)
        show.add_argument("--after", type=int, default=0)


async def _project_add(conn, args: argparse.Namespace) -> object:
    """Project first, then its owner in the same transaction (docs/03 FK order)."""

    project = await create_project(
        conn, name=args.name, prefix=args.prefix, workspace=args.workspace
    )
    if args.owner:
        await add_human(
            conn,
            project_id=project.id,
            name=args.owner,
            email=None,
            default_lang=args.lang,
            role="owner",
        )
    return {"id": project.id, "name": project.name, "prefix": project.prefix}


async def _human_add(conn, args: argparse.Namespace) -> object:
    _, member = await add_human(
        conn,
        project_id=(await find_project(conn, args.project)).id,
        name=args.name,
        email=args.email,
        default_lang=args.lang,
        role=args.role,
    )
    return {"actor": member.actor_id, "role": member.role}


async def _agent_add(conn, args: argparse.Namespace) -> object:
    agent, _ = await add_agent(
        conn,
        project_id=(await find_project(conn, args.project)).id,
        name=args.name,
        level=args.level,
        model=args.model,
        driver=args.driver or "claude-code",
        config={},
        role=args.role,
        domains=args.domain,
    )
    return {"actor": agent.actor_id, "level": agent.level, "driver": agent.driver}


async def _token_issue(conn, args: argparse.Namespace) -> object:
    row, raw = await issue_token(
        conn,
        project_id=(await find_project(conn, args.project)).id,
        actor_ref=args.actor,
        scopes=args.scope or [],
        expires_minutes=args.expires_min,
    )
    return {"token": raw, "id": row.id, "scopes": json.loads(row.project_scopes)}


async def _token_whoami(conn, args: argparse.Namespace) -> object:
    """The presentation of a typed bearer, forwarded untouched (docs/06 `whoami`).

    Same service call as the MCP `whoami` tool and REST's `GET /whoami`
    (`actors.service.present`) — the transport assembles no view of the actor of
    its own, so the terminal answer and the door answer are the same body for one
    bearer and can be compared verbatim. The call is **bearer-keyed**, not
    name-keyed: `authenticate` runs first, so an unknown, revoked or expired
    bearer answers `UNKNOWN_TOKEN` with its `details` and exit 1, and no partial
    identity is printed; and because an actor can hold several tokens with
    different scopes, the verb presents the bearer it was given rather than
    picking one. There is no header to carry the bearer here, so the caller types
    it and the same absence is why the verb takes no project: the door calls
    `present` with none, so the terminal does not either.
    """

    return await present(conn, presentation=args.token)


async def _card_add(conn, args: argparse.Namespace) -> object:
    row = await create_card(
        conn,
        project_ref=args.project,
        actor_id=(await actor_of(conn, args.actor)).id,
        title=args.title,
        description=args.description,
        acceptance=_acceptance(args.acceptance),
        verification=_verification(args.verification),
        context_pointers=_pointers(args.pointer),
        labels=args.label,
        docs_notes=args.docs_notes,
        priority=args.priority,
        min_level=args.min_level,
        domain=args.domain,
    )
    return {"key": row.key, "stage": row.stage, "min_level": row.min_level}


def _update_fields(args: argparse.Namespace) -> dict:
    """The field dict the typed flags name, built and nothing else (docs/09).

    Only a flag the caller actually typed contributes a field, so an absent flag
    edits nothing and a call that typed none contributes an empty dict — which
    the service refuses `MALFORMED_ARGUMENT` with the editable set in `legal`
    (docs/06 `MALFORMED_ARGUMENT`, service case), not a success the transport
    could invent. The repeatable flags build the same lists `card add` builds and
    store them the way `create` stores them: as JSON **text**, because that is how
    docs/03 keeps `acceptance`, `verification`, `context_pointers` and `labels`,
    and how `get_card_raw` and the payload render read them back. A list flag
    **replaces** the column it names, exactly as the door's field does; no flag is
    invented to name an empty list, so clearing a list column stays the door's.
    """

    fields: dict = {}
    if args.title is not None:
        fields["title_en"] = args.title
    if args.description is not None:
        fields["description_en"] = args.description
    if (criteria := _acceptance(args.acceptance)) is not None:
        fields["acceptance"] = json.dumps(criteria, ensure_ascii=False)
    if (checks := _verification(args.verification)) is not None:
        fields["verification"] = json.dumps(checks, ensure_ascii=False)
    if (spots := _pointers(args.pointer)) is not None:
        fields["context_pointers"] = json.dumps(spots, ensure_ascii=False)
    if args.label is not None:
        fields["labels"] = json.dumps(list(args.label), ensure_ascii=False)
    if args.docs_notes is not None:
        fields["docs_notes"] = args.docs_notes
    if args.priority is not None:
        fields["priority"] = args.priority
    if args.min_level is not None:
        fields["min_level"] = args.min_level
    if args.branch is not None:
        fields["branch"] = args.branch
    return fields


async def _card_update(conn, args: argparse.Namespace) -> object:
    """The terminal sibling of `card add`: it repairs a card row through the
    service the MCP `update_card` door already calls (docs/06 `update_card`).

    One write path, and this is the fact the card exists to prove: the verb
    resolves the actor, builds the field dict from the typed flags and calls
    `cards.service.update` exactly once — the whitelist, the docs/06 level rules,
    the raise-only `min_level` for agents, the title/description/payload caps and
    the `canonical_hash` recompute all live in that one call, so this transport
    carries **no level check of its own** and two guards cannot disagree. There is
    no `--domain` flag and no `--reason`: a card's domain is fixed at creation
    (docs/09), and an edit is not a stage move. The answer is the body the door
    answers for the same edit — `{key, stage, fields}` — built the same way, from
    the same dict the service annotated in place, so the two bodies can be
    compared verbatim; a refusal reaches stderr with the same code, the same
    `legal` and the same `details` the door renders.
    """

    fields = _update_fields(args)
    card = await update_card(
        conn,
        card_ref=args.key,
        actor_id=(await actor_of(conn, args.actor)).id,
        fields=fields,
    )
    return {"key": card.key, "stage": card.stage, "fields": sorted(fields)}


async def _card_show(conn, args: argparse.Namespace) -> object:
    """One card at the terminal, at one of two widths (docs/06 `get_card`).

    The default is the compact nine-field projection: `card list` and the
    queue depend on cheap rows, and many call sites read `stage` out of this
    answer to see what a refused move left on the row. `--payload` is the
    explicit ask (docs/06, KBN-42), and its answer is exactly the body MCP
    `get_card` answers — `{"key": ..., "payload": <text>}` — rendered by
    `cards.service.payload`, the one renderer, under the one cap
    (`limits.card_payload_tokens`) and its whole-payload refusal: the
    `BUDGET` that call raises reaches this transport with its measured count
    and its cap, and nothing truncated is ever printed (docs/04 rule 4). The
    transport shapes nothing here; it asks the service and forwards.
    """

    row = await find_card(conn, args.key)
    if args.payload:
        return {"key": row.key, "payload": await payload(conn, card_ref=row.id)}
    return {
        "key": row.key,
        "stage": row.stage,
        "priority": row.priority,
        "min_level": row.min_level,
        "domain": row.domain,
        "title": row.title_en,
        # The two JSON columns this projection carries are parsed by the service
        # parse, not by the transport: stored text that will not parse answers
        # `MALFORMED_COLUMN` naming the card and the column, at this door as at
        # the MCP one, and never a traceback out of the terminal (docs/06
        # 06-conventions, KBN-46).
        "labels": parse_column("labels", row.labels, card_key=row.key),
        "flags": parse_column("flags", row.flags, card_key=row.key),
        "branch": row.branch,
    }


async def _card_move(conn, args: argparse.Namespace) -> object:
    row = await move_card(
        conn,
        card_ref=args.key,
        actor_id=(await actor_of(conn, args.actor)).id,
        to_stage=args.to,
        reason=args.reason,
    )
    return {"key": row.key, "stage": row.stage}


async def _card_comment(conn, args: argparse.Namespace) -> object:
    row = await comment(
        conn,
        card_ref=args.key,
        actor_id=(await actor_of(conn, args.actor)).id,
        text=args.text,
    )
    return {"key": row.key, "comment": "added"}


async def _card_comments(conn, args: argparse.Namespace) -> object:
    """The terminal sibling of `get_comments` (docs/06): one service call, one body.

    The verb calls `cards.service.comments` exactly once — the guard, the
    projection and the scan order all live in that one call, so this transport
    holds no rule of its own. The answer is the door's body — a list of
    ``{actor_id, text, created_at}`` entries, newest first — so the two doors
    can be compared verbatim; a refusal reaches stderr with the same code and
    the same `details` the door renders.
    """

    return await comments(conn, card_ref=args.key, limit=args.limit)


async def _card_flag(conn, args: argparse.Namespace) -> object:
    """The terminal sibling of `flag_card` (docs/06): one service call, one body.

    The verb resolves the actor, converts the typed spellings and nothing else
    (docs/04 *Flags*), and calls `cards.service.flag` exactly once — the key
    vocabulary, the boolean and `risk` checks, the human-only clearing of
    `needs_human`, the damaged-column guard and the `blocked_by` routing to the
    link writer all live in that one call, so this transport holds **no rule of
    its own** and cannot grow a second guard for one column. The answer is the
    door's body — `{key, flags}`, built the same way from the same row — so the
    two doors can be compared verbatim; a refusal reaches stderr with the same
    code, the same `legal` and the same `details` the door renders.
    """

    card = await flag_card(
        conn,
        card_ref=args.key,
        actor_id=(await actor_of(conn, args.actor)).id,
        set=dict(args.set or []),
        clear=list(args.clear or []),
    )
    return {"key": card.key, "flags": json.loads(card.flags)}


async def _card_list(conn, args: argparse.Namespace) -> object:
    return await list_rows(
        conn,
        project_ref=args.project,
        stage=args.stage,
        domain=args.domain,
        label=args.label,
        flag=args.flag,
        limit=args.limit,
    )


async def _card_next(conn, args: argparse.Namespace) -> object:
    card, attempt = await next_task(
        conn, project_ref=args.project, actor_id=(await actor_of(conn, args.actor)).id
    )
    return {"key": card.key, "attempt": attempt.id, "lease_expires_at": attempt.lease_expires_at}


async def _attempt_claim(conn, args: argparse.Namespace) -> object:
    card, attempt = await claim_attempt(
        conn, card_ref=args.key, actor_id=(await actor_of(conn, args.actor)).id
    )
    return {
        "key": card.key,
        "attempt": attempt.id,
        "stage": card.stage,
        "lease_expires_at": attempt.lease_expires_at,
    }


async def _attempt_complete(conn, args: argparse.Namespace) -> object:
    row = await complete_attempt(
        conn,
        attempt_ref=args.id,
        outcome=args.outcome,
        verification_results=_results(args.verification),
        pointers=args.pointers_json,
        usage=args.usage_json,
    )
    return {"attempt": row.id, "status": row.status, "outcome": row.outcome}


async def _attempt_debrief(conn, args: argparse.Namespace) -> object:
    row = await post_debrief(
        conn,
        attempt_ref=args.id,
        failure_class=args.class_,
        summary=args.summary,
        pointers=args.pointers_json,
        suggestion=args.suggestion,
    )
    return {
        "attempt": row.id,
        "status": row.status,
        "outcome": row.outcome,
        "failure_class": row.failure_class,
    }


async def _attempt_heartbeat(conn, args: argparse.Namespace) -> object:
    row = await heartbeat(
        conn,
        project_ref=args.project,
        actor_id=(await actor_of(conn, args.actor)).id,
        attempt_ref=args.attempt,
    )
    return {
        "attempt": row.id,
        "heartbeat_at": row.heartbeat_at,
        "lease_expires_at": row.lease_expires_at,
    }


async def _attempt_release(conn, args: argparse.Namespace) -> object:
    row = await release_lease(
        conn,
        attempt_ref=args.id,
        actor_id=(await actor_of(conn, args.actor)).id,
        reason=args.reason,
    )
    return {"attempt": row.id, "status": row.status}


async def _attempt_current(conn, args: argparse.Namespace) -> object:
    row = await lease_of(
        conn,
        project_id=(await find_project(conn, args.project)).id,
        actor_id=(await actor_of(conn, args.actor)).id,
    )
    if row is None:
        return {"lease": None}
    return {"attempt": row.id, "card_id": row.card_id, "lease_expires_at": row.lease_expires_at}


async def _attempt_history(conn, args: argparse.Namespace) -> object:
    # docs/06 `get_attempts`: the terminal's rows are the door's rows. `reported_items`
    # and `reported_object` are the parses both doors run, so an attempt cannot mean two
    # things depending on which one a client read it through (KBN-52, and KBN-63 for
    # `pointers` and `usage`). Each value is a copy of its column: an item with no
    # `output_ref` answers no such key, a reported verdict is not re-judged to agree with
    # the attempt's `outcome`, and an object answers the keys it was stored with — an
    # attempt that reported neither pointer object answers the `{}` docs/03 declares as
    # that column's default, never `""` and never `null`.
    #
    # The terminal's field set is its own and stays its own (KBN-54): this projection
    # carries no debrief `summary`, which only the MCP door answers.
    #
    # `history` is where the damage refusal lives, so it runs before this projection:
    # one attempt of this card holding text that will not parse in any of the three
    # columns this read hands over refuses the whole history with `MALFORMED_COLUMN`
    # naming every damaged attempt, and the terminal prints that refusal instead of a
    # traceback (docs/06-conventions, KBN-60, widened to three columns by KBN-63).
    rows = await history(conn, card_ref=args.card, limit=args.limit)
    return [
        {
            "attempt": row.id,
            "actor": row.actor_id,
            "status": row.status,
            "outcome": row.outcome,
            "failure_class": row.failure_class,
            "verification_results": reported_items(
                row.verification_results,
                card_key=args.card,
                attempt_id=row.id,
            ),
            "pointers": reported_object(
                "pointers",
                row.pointers,
                card_key=args.card,
                attempt_id=row.id,
            ),
            "usage": reported_object(
                "usage",
                row.usage,
                card_key=args.card,
                attempt_id=row.id,
            ),
        }
        for row in rows
    ]


async def _branch_link(conn, args: argparse.Namespace) -> object:
    row = await link_branch(
        conn,
        card_ref=args.key,
        branch=args.name,
        base=args.base,
        actor_id=(await actor_of(conn, args.actor)).id,
    )
    return {"branch": row.branch, "base": row.base, "status": row.status}


async def _branch_report(conn, args: argparse.Namespace) -> object:
    row = await report_branch(
        conn,
        card_ref=args.key,
        branch=args.name,
        state=args.state,
        head_sha=args.sha,
        actor_id=(await actor_of(conn, args.actor)).id,
    )
    return {"branch": row.branch, "status": row.status, "head_sha": row.head_sha}


async def _branch_show(conn, args: argparse.Namespace) -> object:
    """The ledger as the `done` gate sees it: one entry per linked branch.

    Same service call as the gate and as MCP `get_branch` (docs/09: one write
    path, one read path). A card that linked no branch answers `[]` — a true
    fact about that card; a key no card answers is refused `UNKNOWN_CARD` by
    `find_card`, with the key in `details`, never an empty list.
    """

    return [
        {
            "branch": row.branch,
            "base": row.base,
            "state": row.status,
            "head_sha": row.head_sha,
            "reported_at": row.reported_at,
        }
        for row in await branch_ledger(conn, card_ref=args.key)
    ]


async def _events_show(conn, args: argparse.Namespace) -> object:
    rows = await feed(
        conn,
        project_id=(await find_project(conn, args.project)).id if args.project else None,
        card_id=(await find_card(conn, args.card)).id if args.card else None,
        after=args.after,
        limit=args.limit,
    )
    return [
        {
            "id": row.id,
            "type": row.type,
            "project_id": row.project_id,
            "card_id": row.card_id,
            "attempt_id": row.attempt_id,
            "actor_id": row.actor_id,
            "payload": row.payload,
            "created_at": row.created_at,
        }
        for row in rows
    ]


VERBS: dict[tuple[str, str], Callable] = {
    ("project", "add"): _project_add,
    ("human", "add"): _human_add,
    ("agent", "add"): _agent_add,
    ("token", "issue"): _token_issue,
    ("token", "whoami"): _token_whoami,
    ("card", "add"): _card_add,
    ("card", "update"): _card_update,
    ("card", "show"): _card_show,
    ("card", "move"): _card_move,
    ("card", "comment"): _card_comment,
    ("card", "comments"): _card_comments,
    ("card", "flag"): _card_flag,
    ("card", "list"): _card_list,
    ("card", "next"): _card_next,
    ("attempt", "claim"): _attempt_claim,
    ("attempt", "complete"): _attempt_complete,
    ("attempt", "debrief"): _attempt_debrief,
    ("attempt", "heartbeat"): _attempt_heartbeat,
    ("attempt", "release"): _attempt_release,
    ("attempt", "current"): _attempt_current,
    ("attempt", "history"): _attempt_history,
    ("branch", "link"): _branch_link,
    ("branch", "report"): _branch_report,
    ("branch", "show"): _branch_show,
    ("events", "show"): _events_show,
}


async def _dispatch(args: argparse.Namespace) -> object:
    """One transaction per mutating verb; a read-only connection for queries."""

    key = (args.group, args.verb)
    handler = VERBS[key]
    if key in READ_ONLY:
        async with readonly() as conn:
            return await handler(conn, args)
    async with transaction() as conn:
        return await handler(conn, args)


def _render(result: object) -> None:
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))


def _refusal(exc: Rejected) -> int:
    """docs/06 error shape: {error: {code, message, legal?, details?}}."""

    payload = {"error": exc.data.model_dump(exclude_none=True)}
    print(json.dumps(payload, indent=2, ensure_ascii=False), file=sys.stderr)
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _Parser()
    parser.build()
    args = parser.top.parse_args(argv)
    if args.db:
        os.environ[DB_PATH_ENV] = args.db
    # The backup verb opens the board too, so it sits inside the same refusal
    # handling: a path that names no board answers NOT_A_BOARD (docs/06) here
    # as well, never a traceback from the snapshot.
    try:
        if args.group == "backup":
            asyncio.run(snapshot_board(args.dest))
        else:
            _render(asyncio.run(_dispatch(args)))
    except Rejected as exc:
        return _refusal(exc)
    return 0
