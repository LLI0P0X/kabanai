"""The runner wrapper's guaranteed close and transcript (docs/05 duties 4-5).

A session must never end without an attempt closure. When the session ends and
no debrief was posted, the wrapper posts one itself: the exit code, the changed
files against the base branch, the usage parsed from the agent's JSON output,
class `other` or `timeout`. The agent was allowed to file its own richer
debrief first; first debrief wins, and the board's closed-attempt semantics are
what enforce it (05-runner, as amended by KBN-77): the wrapper posts only while
the attempt still reads `leased` in the history, and an agent's debrief that
already exists is never replaced and never appended to — the board carries no
append path (06-conventions: a second filing on a closed attempt writes nothing
for the same `failure_class`, `ILLEGAL_MOVE` otherwise).

The transcript (duty 5) is saved on every close, win or no win: the raw session
output lands at `<runs_dir>/<date>/<card>-<attempt>.jsonl` on the agent host —
`<date>` the ISO day the close ran (host-local), `<attempt>` the full attempt id
as docs/05's path names it (docs/07's `<attempt6>` fragment is the worktree
directory's, not this one's) — and the path rides in the filing's `pointers`.
The text never goes near the board: never inside the board DB, never inline
(docs/09). Empty output saves no file and carries no pointer: there is no raw
output to save.

A refusal is part of the contract (CLAUDE.md, and the card's recorded answer):
when the board refuses the wrapper's own close — a wide auto report answers
`BUDGET`, a column the routing reads answers `MALFORMED_COLUMN` — the refusal
surfaces with its named code and details, nothing is retried wrapper-side and
nothing is truncated. The refused debrief stores nothing and leaves the attempt
`leased` (06-conventions, KBN-59), so the same `attempt_id` files again once the
cause reads — a later act of the caller, never a loop in here.

The narrow summary shape (KBN-77 open point 8): a fixed skeleton — exit code,
the timed-out fact, the changed-file count against the base, and the parsed
usage as `key=value` pairs — so an auto debrief stays inside
`limits.debrief_summary_tokens` by construction; the file names themselves ride
in `pointers.files`, where docs/04's debrief schema puts them, and a list wide
enough to breach `attempt.pointers` is refused `BUDGET` and surfaces like any
other refusal. `post_debrief`'s typed arguments carry no `usage` field (open
point 5), so the parsed usage renders into the summary text and the attempt's
`usage` column keeps docs/03's `{}` default for an attempt the wrapper closed —
the wrapper writes through the board's verbs and the verbs are what they carry.

The changed-files computation (open point 6) runs **before** cleanup: the
runner loop (owed and unscheduled; KBN-78 open point 2 records it) orders the
close before KBN-76's cleanup removes or stashes the worktree, so this function
contracts the worktree as it stands, the branch and the base it was cut from.
Two git reads, in this order: the committed
changes (`git diff --name-only <base>...HEAD` — the branch's own changes since
the merge base, so a base that moved on adds no noise) and the uncommitted ones
(`git status --porcelain -z` — modified, staged, deleted and untracked paths).
`-z` is the exact-byte form: no quoting, NUL-separated; a rename or copy
contributes both of its paths. The base resolves local-first, remote-second
(`git._resolve_base`), because a stacked base may exist only as
`origin/<branch>`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .board import BoardClient, unwrap
from .config import WorkerSettings
from .git import _resolve_base, _run


class CloseError(RuntimeError):
    """The close duty could not satisfy itself on the board's own answers.

    Raised when the history read does not name the attempt the wrapper holds:
    the close cannot tell whether a debrief was posted, and guessing would be
    the silent fallback the contract forbids. A board **refusal** is not this —
    it surfaces as `BoardRefusal` from `unwrap`, with its code and details.
    """


@dataclass(frozen=True)
class SessionResult:
    """What the session driver answered when the session ended.

    docs/05's session-driver section names the outputs — result JSON (usage,
    cost), transcript, exit status — and this is the close's input contract for
    them. The driver spawn is KBN-78's; the usage arrives **parsed** from the
    agent's JSON output, the parsing being the driver layer's interface
    translation (05-session-driver: a shim "may only adapt interfaces — config
    emission, usage translation, stream framing"). `timed_out` is the fact that
    picks the failure class: `timeout` when the session ran into its time
    budget, `other` otherwise (duty 4: "class `other` or `timeout`").
    `transcript` is the raw session output duty 5 saves.
    """

    exit_code: int
    usage: dict[str, Any] | None = None
    timed_out: bool = False
    transcript: str = ""


@dataclass(frozen=True)
class CloseResult:
    """What `guaranteed_close` did.

    `posted` says whether the wrapper filed its own debrief; `failure_class`
    names it when it did and is `None` when the first debrief already won.
    `transcript_path` is where duty 5 saved the raw output (`None` when the
    session produced none), saved win or no win. `changed_files` is what the
    close computed against the base — empty when it posted nothing, because a
    filing that was not made needed no list.
    """

    posted: bool
    attempt_id: str
    card_key: str
    failure_class: str | None
    transcript_path: Path | None
    changed_files: list[str]


def changed_files(worktree: Path, base: str) -> list[str]:
    """The files the session changed against the base branch (docs/05 duty 4).

    The module docstring names the two reads and why; the base resolves through
    `git._resolve_base`, and a base that resolves nowhere raises `GitError`
    before anything is posted — the close never guesses a diff.
    """

    resolved = _resolve_base(worktree, base)
    committed = _run(["git", "diff", "--name-only", "-z", f"{resolved}...HEAD"], cwd=worktree)
    status = _run(["git", "status", "--porcelain", "-z"], cwd=worktree)
    paths: list[str] = [name for name in committed.split("\0") if name]
    fields = status.split("\0")
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if not entry:
            continue
        # Porcelain -z: two status characters, a space, then the exact path;
        # a rename or copy carries its second path as the next NUL field.
        paths.append(entry[3:])
        if entry[0] in ("R", "C") and index < len(fields):
            paths.append(fields[index])
            index += 1
    seen: set[str] = set()
    unique: list[str] = []
    for path in paths:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def _auto_summary(result: SessionResult, changed: list[str], base: str) -> str:
    """The narrow auto-debrief summary (KBN-77 open point 8).

    A fixed skeleton inside `limits.debrief_summary_tokens`: exit code, the
    timed-out fact, the changed-file count against the base, and the parsed
    usage as sorted `key=value` pairs. The file names themselves are not here —
    they ride in `pointers.files` where docs/04's schema puts them. A usage
    wide enough to breach the cap is refused `BUDGET` by the board and surfaces;
    nothing is trimmed to fit (CLAUDE.md: no silent fallback).
    """

    parts = [f"session exited {result.exit_code}"]
    if result.timed_out:
        parts.append("timed out")
    parts.append(f"changed files against {base}: {len(changed)}")
    if result.usage:
        rendered = " ".join(f"{key}={value}" for key, value in sorted(result.usage.items()))
        parts.append(f"usage {rendered}")
    return "; ".join(parts)


def _save_transcript(
    settings: WorkerSettings, card_key: str, attempt_id: str, raw: str
) -> Path | None:
    """Duty 5: save the raw session output, hand back where it landed.

    `<runs_dir>/<date>/<card>-<attempt>.jsonl` — the ISO day the close ran, the
    full attempt id. Empty output saves nothing and hands back `None`, so the
    filing carries no transcript pointer. The path is a pointer only: the text
    itself never goes near the board (docs/09).
    """

    if not raw:
        return None
    path = (
        Path(settings.runs_dir).expanduser()
        / date.today().isoformat()
        / f"{card_key}-{attempt_id}.jsonl"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw, encoding="utf-8")
    return path


async def guaranteed_close(
    board: BoardClient,
    settings: WorkerSettings,
    *,
    card_key: str,
    attempt_id: str,
    worktree: Path,
    branch: str,
    base: str,
    result: SessionResult,
) -> CloseResult:
    """Duties 4 and 5 of docs/05's runner contract, in one call.

    The order is the contract's: the transcript is saved first (duty 5 is
    unconditional — the session happened whether or not the board takes a
    filing), then the history read asks the one question duty 4 is conditional
    on — was a debrief posted? Still `leased`: the wrapper computes the changed
    files against the base, builds the auto debrief and files it **once**.
    Already closed: the first debrief wins and the wrapper posts nothing — the
    agent's richer debrief is never replaced, and the board carries no append
    path to append to it.

    A refusal from the filing surfaces as `BoardRefusal` with the board's code
    and details: no wrapper-side retry, no truncation, no false success. The
    refused debrief stores nothing and leaves the attempt `leased`, so the same
    `attempt_id` files again once the cause reads — the caller's next act, not
    a loop in here (the card's recorded answer, 06-conventions KBN-59).
    """

    transcript_path = _save_transcript(settings, card_key, attempt_id, result.transcript)

    history = unwrap(await board.get_attempts(card_key))["attempts"]
    entry = next((item for item in history if item.get("attempt") == attempt_id), None)
    if entry is None:
        raise CloseError(
            f"the history of {card_key} does not name attempt {attempt_id}; "
            "the close cannot tell whether a debrief was posted"
        )
    if entry["status"] != "leased":
        # First debrief wins (docs/05, as amended by KBN-77): the attempt is
        # closed — the agent's own richer debrief, or someone's close — and a
        # closed attempt takes no second filing. The wrapper posts nothing.
        return CloseResult(
            posted=False,
            attempt_id=attempt_id,
            card_key=card_key,
            failure_class=None,
            transcript_path=transcript_path,
            changed_files=[],
        )

    changed = changed_files(worktree, base)
    failure_class = "timeout" if result.timed_out else "other"
    pointers: dict[str, Any] = {"branch": branch, "files": changed}
    if transcript_path is not None:
        pointers["transcript"] = str(transcript_path)
    # The `{"auto": true}` marker docs/05's amended sentence names: it rides on
    # the wrapper's own filing, so a reader can tell a wrapper close from an
    # agent's debrief. The inner keys of `pointers` are not a grammar this
    # build enforces (06-conventions, KBN-64).
    pointers["auto"] = True
    unwrap(
        await board.post_debrief(
            attempt_id=attempt_id,
            failure_class=failure_class,
            summary=_auto_summary(result, changed, base),
            pointers=pointers,
        )
    )
    return CloseResult(
        posted=True,
        attempt_id=attempt_id,
        card_key=card_key,
        failure_class=failure_class,
        transcript_path=transcript_path,
        changed_files=changed,
    )