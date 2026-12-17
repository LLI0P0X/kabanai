"""The runner wrapper's git duty (docs/05-runner duty 1, docs/07).

All git runs here, on the agent host, against the project's git host directly.
The board server never touches git (docs/07-layout): this is the agent host's
process, a separate package, and it reaches the board only through the verbs in
`board.py` — never a server table, never a probe. Every operational constant is
a named key in `config.py`; nothing here is a literal in a service.

The duty, in the order docs/05 names it: maintain the per-project clone, fetch
before the attempt, create the attempt worktree from the card branch, inject the
`prepare-commit-msg` hook, push the branch at attempt end, report the branch
state (status + head sha) the push actually produced to the ledger, and — since
KBN-79 — execute the merge when the board grants one (docs/05 duty 1,
docs/07-merging: `execute_merge`). "A state it did not produce is never
reported" (docs/07, KBN-76): a failed push or merge raises `GitError` before any
report, so the ledger keeps the `open` row `link_branch` recorded rather than
taking a `pushed` it did not earn.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .board import BoardClient, unwrap
from .config import WorkerSettings

#: A run of characters that is not a slug word collapses to one hyphen.
_NON_SLUG = re.compile(r"[^a-z0-9]+")

#: The most words a slug carries (docs/07 Branch policy: "≤ 4 words").
_SLUG_MAX_WORDS = 4

#: Characters of the attempt id the worktree directory carries (`<attempt6>`).
_ATTEMPT_ID_PREFIX = 6


class GitError(RuntimeError):
    """A git command failed, or the host cannot satisfy the duty.

    Carries the command and git's own output so the failure is surfaced, never
    swallowed into a false success. A push that fails raises here **before** the
    wrapper reports, which is how "a state it did not produce is never reported"
    holds.
    """


def _run(args: list[str], cwd: Path) -> str:
    """Run a git command in `cwd`; hand back its stdout, or raise `GitError`.

    The real stderr travels with the failure: a wrapper that hid it would turn a
    diagnosable refusal into a mystery, which docs/07's report-only model forbids.
    """

    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip()
        raise GitError(f"{' '.join(args)} failed ({proc.returncode}): {detail}")
    return proc.stdout


def _ref_exists(repo: Path, ref: str) -> bool:
    """Whether `ref` resolves in `repo` — a branch or a remote-tracking ref."""

    proc = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", ref],
        cwd=repo,
        capture_output=True,
    )
    return proc.returncode == 0


def slugify(title: str) -> str:
    """The slug docs/07's Branch policy states, derived (KBN-76 open point 4).

    From the card's **own** title: lowercased, every run of non-alphanumeric
    characters becomes one hyphen, leading and trailing hyphens are stripped, and
    at most the first `_SLUG_MAX_WORDS` hyphen-separated words are kept. No
    stop-word removal — the rule is "slug from title, ≤ 4 words, lowercase", and
    the first four words are what the docs' example shape implies. An empty
    result (a title with no alphanumerics) yields no slug, and the branch is then
    the bare `kaban/<KEY>` the namespace allows.
    """

    sanitized = _NON_SLUG.sub("-", title.lower()).strip("-")
    words = [word for word in sanitized.split("-") if word]
    return "-".join(words[:_SLUG_MAX_WORDS])


def branch_name(key: str, title: str, prefix: str) -> str:
    """`<prefix>/<KEY>-<slug>`, or the bare `<prefix>/<KEY>` when the slug is empty."""

    slug = slugify(title)
    return f"{prefix}/{key}" + (f"-{slug}" if slug else "")


def ensure_clone(project: str, remote_url: str, cache_dir: Path) -> Path:
    """The per-project clone `<cache_dir>/<project>.git`, cloned if it is absent.

    The clone is the host's cache of the project; `fetch` keeps it current before
    an attempt (docs/05 duty 1). A missing clone is cloned against the project's
    git host — the remote the host declared, never a board read.
    """

    clone = cache_dir / f"{project}.git"
    if not (clone / ".git").is_dir():
        cache_dir.mkdir(parents=True, exist_ok=True)
        _run(["git", "clone", remote_url, str(clone)], cwd=cache_dir)
    return clone


def fetch(clone: Path) -> None:
    """Bring the clone's remote refs up to date before the attempt."""

    _run(["git", "fetch", "--prune", "origin"], cwd=clone)


def _resolve_base(clone: Path, base: str) -> str:
    """The ref a new branch is cut from: the local branch if present, else the
    fetched remote-tracking ref (a stacked blocker's branch may exist only there).
    """

    if _ref_exists(clone, base):
        return base
    remote = f"origin/{base}"
    if _ref_exists(clone, remote):
        return remote
    raise GitError(f"base {base!r} is not in the clone after fetch")


def ensure_branch(clone: Path, branch: str, base: str) -> None:
    """Cut the card branch from its base in the clone, if it does not exist yet.

    The base is the project default branch or a stacked blocker's branch
    (docs/07 Branch policy); `card_branches.base` records which, via `link_branch`.
    """

    if _ref_exists(clone, branch):
        return
    _run(["git", "branch", branch, _resolve_base(clone, base)], cwd=clone)


def create_worktree(clone: Path, worktree_path: Path, branch: str) -> Path:
    """`git worktree add <path> <branch>` from the clone (docs/07 execution layout).

    The per-attempt worktree is where the session works; it is from the card
    branch, and the wrapper owns its lifecycle (cleanup after the attempt).
    """

    worktree_path.parent.mkdir(parents=True, exist_ok=True)
    _run(["git", "worktree", "add", str(worktree_path), branch], cwd=clone)
    return worktree_path


def inject_hook(worktree: Path, attempt_id: str) -> None:
    """Inject the `prepare-commit-msg` hook that adds the `Kaban-Attempt:` trailer.

    docs/07 Commit conventions is the specific passage: the hook adds the trailer
    automatically so attribution survives a sloppy agent. The hook lives in the
    worktree's **git dir** (not the working tree, so it is never an untracked
    file), and `core.hooksPath` is set per-worktree (`extensions.worktreeConfig`)
    so it does not leak to the clone's other worktrees. The attempt id is baked
    in: each worktree is one attempt, so its trailer names that attempt.
    """

    git_dir = Path(_run(["git", "rev-parse", "--absolute-git-dir"], cwd=worktree).strip())
    hooks_dir = git_dir / "kaban-hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook = hooks_dir / "prepare-commit-msg"
    hook.write_text(
        "#!/bin/sh\n"
        'MSG="$1"\n'
        f'grep -q "^Kaban-Attempt:" "$MSG" || '
        f'printf "\\nKaban-Attempt: {attempt_id}\\n" >> "$MSG"\n',
        encoding="utf-8",
    )
    hook.chmod(0o755)
    _run(["git", "config", "extensions.worktreeConfig", "true"], cwd=worktree)
    _run(["git", "config", "--worktree", "core.hooksPath", str(hooks_dir)], cwd=worktree)


def push_branch(worktree: Path, branch: str) -> str:
    """Push the card branch at attempt end; return the head sha it produced.

    A push that fails raises `GitError` **before** the caller reports, so the
    ledger never takes a `pushed` the wrapper did not earn (docs/07, KBN-76 open
    point 6). The returned sha is read from the worktree after the push, the head
    the push actually carried.
    """

    _run(["git", "push", "origin", branch], cwd=worktree)
    return _run(["git", "rev-parse", "HEAD"], cwd=worktree).strip()


def cleanup_worktree(clone: Path, worktree: Path, card_key: str, attempt_id: str) -> str | None:
    """docs/07's cleanup rule, as implemented (KBN-76 open point 7 records the
    reading of its ambiguous sentence).

    If the worktree holds uncommitted work, `git stash` it — keeping the work —
    and hand back a pointer to the stash (its commit sha); the worktree is kept.
    If it holds none, the worktree is removed. The pointer's carrier is owed:
    docs/07's execution layout puts it into the debrief's `pointers.stash`, but
    the runner loop (KBN-80) orders the close — the debrief's filing — before
    this cleanup runs (close.py's own contract), so under that order the
    pointer has no filing to ride; carrying it is recorded as an open question
    in KBN-80, not invented here.
    """

    status = _run(["git", "status", "--porcelain"], cwd=worktree)
    if status.strip():
        _run(
            [
                "git",
                "stash",
                "push",
                "--include-untracked",
                "-m",
                f"kabanai {card_key} {attempt_id}",
            ],
            cwd=worktree,
        )
        return _run(["git", "rev-parse", "stash@{0}"], cwd=worktree).strip()
    _run(["git", "worktree", "remove", str(worktree)], cwd=clone)
    return None


@dataclass(frozen=True)
class PrepareResult:
    """What `GitDuty.prepare` produced: where the work happens and on which branch."""

    clone: Path
    worktree: Path
    branch: str
    base: str


@dataclass(frozen=True)
class FinishResult:
    """What `GitDuty.finish` produced: the head it pushed and any stash pointer."""

    head_sha: str
    stash_pointer: str | None


@dataclass(frozen=True)
class MergeResult:
    """What `GitDuty.execute_merge` produced: the head the report carries and the
    merge commit the base now holds."""

    head_sha: str
    merge_sha: str


class GitDuty:
    """The git duty's orchestration: clone → fetch → branch → worktree → hook,
    then push → report → cleanup, and — handed the contract the board granted —
    the merge sequence (KBN-79). It is the agent host's process; the board is
    reached only through the injected `BoardClient` (an MCP client in production,
    an in-process door in the tests). The project name and its git host come from
    the host side (KBN-76 open point 2), never a board read.
    """

    def __init__(self, settings: WorkerSettings, board: BoardClient, project: str) -> None:
        self.settings = settings
        self.board = board
        self.project = project

    def _cache_dir(self) -> Path:
        return Path(self.settings.git.repo_cache_dir).expanduser()

    def _clone_path(self) -> Path:
        return self._cache_dir() / f"{self.project}.git"

    def _worktree_path(self, key: str, attempt_id: str) -> Path:
        return (
            self._cache_dir()
            / self.settings.git.worktree_dir
            / f"{key}-{attempt_id[:_ATTEMPT_ID_PREFIX]}"
        )

    def _git_host(self) -> str:
        url = self.settings.git.git_hosts.get(self.project)
        if not url:
            raise GitError(
                f"no git host configured for project {self.project!r} "
                "(worker settings `git.git_hosts`); the board stores no git-host field"
            )
        return url

    async def _stacked_base(self, card: dict[str, Any]) -> str:
        """The base docs/07's Branch policy states: the project default branch,
        unless an unresolved `blocked_by` card carries its own branch — then that
        branch (stacked). The first such blocker in link order wins; `done` is
        resolved and skipped.
        """

        default = self.settings.git.default_branch
        links = card.get("links")
        if not isinstance(links, list):
            return default
        for link in links:
            if not isinstance(link, dict) or link.get("type") != "blocked_by":
                continue
            target_id = link.get("to_card")
            if not target_id:
                continue
            target = unwrap(await self.board.get_card_raw(str(target_id)))
            if target.get("stage") == "done":
                continue
            target_branch = target.get("branch")
            if target_branch:
                return str(target_branch)
        return default

    async def _plan_branch(self, card: dict[str, Any]) -> tuple[str, str]:
        base = await self._stacked_base(card)
        name = branch_name(
            str(card["key"]), str(card.get("title_en", "")), self.settings.git.branch_prefix
        )
        return name, base

    async def prepare(self, card_key: str, attempt_id: str) -> PrepareResult:
        """Everything before the session works: clone, fetch, branch, worktree, hook.

        The branch is created here when the card carries none (KBN-76 open point
        3: at attempt start), named per docs/07 and registered via `link_branch`
        so `card_branches.base` records the base. A card that already carries a
        branch is worked on it as it stands — no second link, no second name.
        """

        card = unwrap(await self.board.get_card_raw(card_key))
        remote_url = self._git_host()
        clone = ensure_clone(self.project, remote_url, self._cache_dir())
        fetch(clone)
        existing = card.get("branch")
        if existing:
            branch = str(existing)
            base = self.settings.git.default_branch
        else:
            branch, base = await self._plan_branch(card)
            ensure_branch(clone, branch, base)
            unwrap(await self.board.link_branch(card_key, branch, base))
        worktree_path = self._worktree_path(str(card["key"]), attempt_id)
        create_worktree(clone, worktree_path, branch)
        inject_hook(worktree_path, attempt_id)
        return PrepareResult(clone=clone, worktree=worktree_path, branch=branch, base=base)

    async def finish(self, prepared: PrepareResult, card_key: str, attempt_id: str) -> FinishResult:
        """Everything after the session works: push, report, cleanup.

        The push produces the head sha; the report carries the state and sha the
        push **actually** produced. A failed push raises before the report, so the
        ledger keeps its `open` row rather than taking a state the wrapper did not
        earn (KBN-76 open point 6).
        """

        head_sha = push_branch(prepared.worktree, prepared.branch)
        unwrap(
            await self.board.report_branch_state(
                card_key, prepared.branch, "pushed", head_sha
            )
        )
        pointer = cleanup_worktree(prepared.clone, prepared.worktree, card_key, attempt_id)
        return FinishResult(head_sha=head_sha, stash_pointer=pointer)

    async def execute_merge(self, card_key: str, contract: dict[str, Any]) -> MergeResult:
        """The git duty's merge half (docs/05 duty 1: "execute merges when the
        board grants one"), the sequence docs/07-merging states, verbatim:
        fetch → merge (no-ff, message "merge: <KEY> <title>") → push the base →
        delete the branch → report merged + the head sha. **No squash** — the
        attempt-attributed commits are the audit trail, and the no-ff merge
        commit is what keeps them visible as one grant's work.

        The contract `{base, branch}` is **handed** to the executor — the card
        says the wrapper "executes the contract it is handed" — and how the
        runner loop comes to hold it (a `request_merge` call over the board's
        door) is recorded by the loop (KBN-80, `loop.py`) as outside the cycle
        — owed, not built (KBN-80 picture 7): `BoardClient` still gains no
        grant verb, the production path owed the way `get_skills` is (KBN-78
        open point 1). The merge runs in the per-project clone on the agent host; the
        server stays a ledger (docs/07-layout) and hears of the merge only as
        the report this sends through `report_branch_state` — which is also where
        the board's own ledger work hangs off (the dead-edge removal, KBN-79).

        A step that fails raises `GitError` **before** the report, so the ledger
        never takes a `merged` the sequence did not produce (the KBN-76 rule).
        The base is brought current before the merge lands on it — the clone's
        copy of the default branch may sit behind the fetch, and a push of a
        stale base is the rejection the sequence must not produce. "Delete
        branch" covers the branch in the clone and on the origin: docs/07's
        branch policy puts deletion right after the merge push, and a remote
        branch left standing is the branch *age* the policy exists to control.
        """

        base = str(contract["base"])
        branch = str(contract["branch"])
        clone = ensure_clone(self.project, self._git_host(), self._cache_dir())
        fetch(clone)
        card = unwrap(await self.board.get_card_raw(card_key))
        title = str(card.get("title_en", ""))
        # The head the branch pointed at when the merge was performed — the sha
        # the report carries: the row is the branch's row, its head_sha has been
        # the branch's head through open → pushed, and merged completes that
        # fact. The merge commit is the base's head, not the branch's.
        head = _run(["git", "rev-parse", f"origin/{branch}"], cwd=clone).strip()
        _run(["git", "checkout", base], cwd=clone)
        _run(["git", "merge", "--ff-only", f"origin/{base}"], cwd=clone)
        _run(
            [
                "git",
                "merge",
                "--no-ff",
                f"origin/{branch}",
                "-m",
                f"merge: {card_key} {title}",
            ],
            cwd=clone,
        )
        merge_sha = _run(["git", "rev-parse", "HEAD"], cwd=clone).strip()
        _run(["git", "push", "origin", base], cwd=clone)
        if _ref_exists(clone, branch):
            _run(["git", "branch", "-d", branch], cwd=clone)
        _run(["git", "push", "origin", "--delete", branch], cwd=clone)
        unwrap(await self.board.report_branch_state(card_key, branch, "merged", head))
        return MergeResult(head_sha=head, merge_sha=merge_sha)