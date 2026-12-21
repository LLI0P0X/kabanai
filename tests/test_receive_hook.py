"""KBN-92: the git-host receive hook — kaban/* as a boundary, on a real bare repo.

docs/07 names the git-host ACL ("the git-host ACL is enforced at the host
(receive hook: agent accounts push only `kaban/*` …) and mirrors the board's
permission matrix") and docs/09's Security stance says it again ("agent git
accounts push only `kaban/*` … `main` accepts pushes only from merge-capable
accounts"). The board server runs no git (docs/07 execution layout), so the
deliverable is a repository-side artifact: a `pre-receive` template under
`deploy/receive-hook/` and the account mapping it reads. This file walks that
artifact against a **real** throwaway bare repository — the KBN-76 /
`demo/repo.sh` shape (real git, no network, no credential) — which is what the
acceptance asks for ("installed on a throwaway bare repository").

The four acceptance items, each proven here:

* **the-hook-enforces-the-matrix** — an agent account pushing a ref outside
  `kaban/*` is refused with a named message, `kaban/*` is accepted, and a
  merge-capable account pushing `main` is accepted;
* **the-mapping-is-config** — the account list is a named config file the hook
  reads; the script carries no hardcoded accounts (the grep leg), and the same
  account's capability flips with the config (the behavioural leg);
* **the-server-stays-out** — nothing under `backend/` executes the hook or
  spawns git (the 07-layout rule, pinned by grep, and the structural guard in
  `tests/test_no_git.py` stays green: this card adds nothing under `backend/`);
* **the-docs-shape-it** — the docs name the contract, the config and the install
  (docs/07); verified by `doc_drift`, which stays exit 0.

Recorded readings (the narrower ones this card chose):

* **Account identity** — a `pre-receive` hook is NOT handed the pushing account
  by git; it arrives from the host's authentication (SSH key / HTTP credential).
  The hook reads it from `KABANAI_GIT_ACCOUNT`, the variable the git-host admin
  wires the host to export. On a local `file://` push the pushing process's
  environment reaches the hook through git → receive-pack, so the test simulates
  the account by exporting it around a real `git push` (filing picture 5,
  mechanism (a)). The bare origin and the installed hook are real; only the
  account identity is simulated.
* **Config format** — `accounts.conf`, one `<account>=<capability>` per line,
  `#` comments and blank lines ignored; the capability is `agent` or `merge`.
  The script names no account of its own.
* **Artifact path** — `deploy/receive-hook/` (the filing's suggestion): "deploy"
  marks it a git-host-side artifact, outside `backend/` and distinct from the
  repository's own hooks.
* **The refusal message** names the account, the ref and the rule it broke
  (filing picture 5); git surfaces it to the pusher as `remote: …`.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from test_no_git import guard_findings

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK_SRC = REPO_ROOT / "deploy" / "receive-hook" / "pre-receive"
CONFIG_TEMPLATE = REPO_ROOT / "deploy" / "receive-hook" / "accounts.conf"

#: The config the tests install: one agent account and one merge-capable account.
CONFIG = """# the account mapping under test
kaban-agent=agent
kaban-maintainer=merge
"""

AGENT = "kaban-agent"
MERGE = "kaban-maintainer"


@dataclass
class World:
    """One test's git world: a real bare origin, the installed hook, a clone."""

    tmp: Path
    origin: Path
    work: Path
    config: Path


@pytest.fixture
def world(tmp_path: Path) -> World:
    origin = _make_origin(tmp_path)
    config = _install(origin, CONFIG)
    work = _clone(tmp_path, origin)
    return World(tmp=tmp_path, origin=origin, work=work, config=config)


# --- real git helpers (the KBN-76 / demo/repo.sh shape) ----------------------


def _git(args: list[str], cwd: Path) -> str:
    """Run a git command in `cwd`; the test fails loudly if it does not succeed."""

    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8"
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout


def _make_origin(tmp_path: Path) -> Path:
    """A real throwaway bare origin with a `main` to base on — the shape
    `demo/repo.sh` builds: real git, no network, no credential."""

    repo = tmp_path / "host"
    repo.mkdir()
    seed = repo / "seed"
    seed.mkdir()
    _git(["init", "-q", "-b", "main", str(seed)], cwd=repo)
    _git(["config", "user.email", "hook@kabanai.local"], cwd=seed)
    _git(["config", "user.name", "kabanai hook test"], cwd=seed)
    (seed / "README.md").write_text("# the project the hook guards\n", encoding="utf-8")
    _git(["add", "README.md"], cwd=seed)
    _git(["commit", "-q", "-m", "base: the project the hook guards"], cwd=seed)
    origin = repo / "origin.git"
    _git(["init", "-q", "--bare", "-b", "main", str(origin)], cwd=repo)
    _git(["remote", "add", "origin", str(origin)], cwd=seed)
    _git(["push", "-q", "origin", "main"], cwd=seed)
    return origin


def _install(bare: Path, config_text: str = CONFIG) -> Path:
    """Install the hook template at `<bare>/hooks/pre-receive` and write the
    accounts config beside it; return the config path. The pair in `hooks/` is
    the shape an admin installs, and the hook finds the config there by default.
    """

    hooks = bare / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "pre-receive"
    hook.write_text(HOOK_SRC.read_text(encoding="utf-8"), encoding="utf-8")
    hook.chmod(0o755)
    config = hooks / "accounts.conf"
    config.write_text(config_text, encoding="utf-8")
    return config


def _clone(tmp_path: Path, origin: Path) -> Path:
    work = tmp_path / "work"
    _git(["clone", "-q", str(origin), str(work)], cwd=tmp_path)
    _git(["config", "user.email", "hook@kabanai.local"], cwd=work)
    _git(["config", "user.name", "kabanai hook test"], cwd=work)
    return work


def _commit(work: Path, name: str, body: str) -> None:
    (work / name).write_text(body, encoding="utf-8")
    _git(["add", name], cwd=work)
    _git(["commit", "-q", "-m", f"test: {name}"], cwd=work)


def _run_push_refs(
    work: Path, refs: list[str], account: str | None, config: Path | None
) -> tuple[int, str]:
    """Push `refs` — one or more — as `account` (`None` = no account in the
    environment); return `(returncode, combined output)`. The account reaches the
    hook through the environment; the config path is passed explicitly so the test
    names the file the hook reads (`None` leaves the hook to find accounts.conf
    beside itself, the default install shape). A multi-ref push is ONE `git push`
    carrying every ref, so the hook sees them all on stdin at once — the
    all-or-nothing shape docs/07 names."""

    env = dict(os.environ)
    if account is None:
        env.pop("KABANAI_GIT_ACCOUNT", None)
    else:
        env["KABANAI_GIT_ACCOUNT"] = account
    if config is not None:
        env["KABANAI_ACCOUNTS_CONF"] = str(config)
    proc = subprocess.run(
        ["git", "push", "origin", *refs],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.returncode, proc.stdout + proc.stderr


def _run_push(
    work: Path, branch: str, account: str | None, config: Path | None
) -> tuple[int, str]:
    """Push a single `branch` — the one-ref shape of `_run_push_refs`."""

    return _run_push_refs(work, [branch], account, config)


def _push_branch(
    work: Path, branch: str, account: str | None, config: Path | None
) -> tuple[int, str]:
    """Cut `branch` from main, commit one change, push it as `account`."""

    _git(["checkout", "-q", "-b", branch, "main"], cwd=work)
    _commit(work, f"{branch.replace('/', '_')}.md", f"work on {branch}\n")
    return _run_push(work, branch, account, config)


def _push_main(work: Path, account: str | None, config: Path | None) -> tuple[int, str]:
    """Commit one change on main and push it as `account`."""

    _git(["checkout", "-q", "main"], cwd=work)
    _commit(work, "CHANGE.md", "a change on main\n")
    return _run_push(work, "main", account, config)


# --- acceptance 1: the hook enforces the matrix ------------------------------


def test_an_agent_pushing_a_kaban_ref_is_accepted(world: World) -> None:
    """docs/07: an agent account pushes `kaban/*` — the push is accepted and the
    branch really lands on the origin."""

    rc, out = _push_branch(world.work, "kaban/KBN-92-receive-hook", AGENT, world.config)
    assert rc == 0, out
    remote = _git(["ls-remote", "origin", "kaban/KBN-92-receive-hook"], cwd=world.work)
    assert remote.strip(), f"the kaban branch did not land on the origin: {remote!r}"


def test_an_agent_pushing_a_ref_outside_kaban_is_refused(world: World) -> None:
    """A ref outside `kaban/*` is refused with a named message (acceptance 1)."""

    rc, out = _push_branch(world.work, "feature/outside-kaban", AGENT, world.config)
    assert rc != 0, f"the agent pushed a ref outside kaban/* and it was accepted: {out}"
    # The named message carries the account, the ref and the rule it broke.
    assert AGENT in out, out
    assert "feature/outside-kaban" in out, out
    assert "kaban/" in out, out


def test_an_agent_pushing_main_is_refused(world: World) -> None:
    """`main` lies outside `kaban/*`, so an agent pushing it is refused."""

    rc, out = _push_main(world.work, AGENT, world.config)
    assert rc != 0, f"the agent pushed main and it was accepted: {out}"
    assert AGENT in out, out
    assert "main" in out, out


def test_a_merge_capable_account_pushing_main_is_accepted(world: World) -> None:
    """docs/09: `main` accepts pushes only from merge-capable accounts — one is
    accepted, and the push really lands on the origin."""

    rc, out = _push_main(world.work, MERGE, world.config)
    assert rc == 0, out
    head = _git(["rev-parse", "main"], cwd=world.work).strip()
    remote = _git(["ls-remote", "origin", "main"], cwd=world.work)
    assert head in remote, f"origin/main did not take the merge-capable push: {remote!r}"


def test_a_merge_capable_account_pushing_kaban_is_accepted(world: World) -> None:
    """docs/07 section + the hook's comment: a merge-capable account is
    unrestricted — it may push main, kaban/* and any other ref. The suite walked
    merge→main; this walks merge→kaban/* and asserts acceptance. (Owner review
    round 1, finding 3.)"""

    rc, out = _push_branch(world.work, "kaban/KBN-92-merge-branch", MERGE, world.config)
    assert rc == 0, f"the merge-capable account's kaban/* push was refused: {out}"
    remote = _git(["ls-remote", "origin", "kaban/KBN-92-merge-branch"], cwd=world.work)
    assert remote.strip(), f"the merge account's kaban branch did not land: {remote!r}"


def test_a_multi_ref_push_is_refused_whole_when_any_ref_breaks_a_rule(world: World) -> None:
    """docs/07 section + the hook's comment: "a push is refused if ANY ref breaks
    a rule". An agent smuggling a good kaban/* ref alongside an outside ref must
    have the WHOLE push refused — the all-or-nothing ACL is what stops an agent
    escaping kaban/* by pairing a bad ref with a good one. Every other leg here
    pushes one ref at a time, so this is the one that proves it. (Owner review
    round 1, finding 2 — the most security-relevant of the three.)"""

    # Two branches: one under kaban/* (accepted alone), one outside (refused).
    _git(["checkout", "-q", "-b", "kaban/KBN-92-good", "main"], cwd=world.work)
    _commit(world.work, "kaban_KBN-92_good.md", "a good kaban ref\n")
    _git(["checkout", "-q", "-b", "feature/smuggled", "main"], cwd=world.work)
    _commit(world.work, "feature_smuggled.md", "an outside ref\n")
    # ONE push carrying BOTH refs as the agent: the outside one breaks the rule,
    # so pre-receive refuses the whole push, not just the offending ref.
    rc, out = _run_push_refs(
        world.work, ["kaban/KBN-92-good", "feature/smuggled"], AGENT, world.config
    )
    assert rc != 0, (
        f"the multi-ref push was accepted; the all-or-nothing ACL is not enforced: {out}"
    )
    # The refusal is whole: the message names the offending ref, and the good
    # kaban/* ref did not land either.
    assert "feature/smuggled" in out, out
    remote = _git(["ls-remote", "origin", "kaban/KBN-92-good"], cwd=world.work)
    assert not remote.strip(), f"the good ref landed despite the whole-push refusal: {remote!r}"


# --- acceptance 2: the mapping is config, not code ---------------------------


def test_the_script_reads_a_named_config_and_names_no_accounts() -> None:
    """The account list is a named config file the hook reads; the script carries
    no hardcoded accounts (the grep leg)."""

    script = HOOK_SRC.read_text(encoding="utf-8")
    # The script names the config it reads ...
    assert "accounts.conf" in script
    assert "ACCOUNTS_CONF" in script
    # ... and holds no `<account>=<capability>` mapping of its own. Its only
    # bare assignments are the two policy constants (main, kaban/), never an
    # account; a hardcoded mapping would be a `word=agent` / `word=merge` line.
    mappings = re.findall(r"^\s*[A-Za-z0-9_.-]+\s*=\s*(?:agent|merge)\s*$", script, re.MULTILINE)
    assert mappings == [], f"the script hardcodes an account mapping: {mappings}"


def test_the_capability_comes_from_the_config_not_the_script(world: World) -> None:
    """The behavioural leg: the SAME account, mapped to `agent` then to `merge`,
    flips the main push from refused to accepted — the capability (and hence the
    account list) is data the hook reads, never code it carries."""

    _git(["checkout", "-q", "main"], cwd=world.work)
    _commit(world.work, "CHANGE.md", "a change on main\n")
    # Mapped to `agent`: main is refused.
    world.config.write_text("the-account=agent\n", encoding="utf-8")
    rc, out = _run_push(world.work, "main", "the-account", world.config)
    assert rc != 0, out
    # The same account, now mapped to `merge`: main is accepted.
    world.config.write_text("the-account=merge\n", encoding="utf-8")
    rc, out = _run_push(world.work, "main", "the-account", world.config)
    assert rc == 0, out


def test_a_spaced_config_entry_is_trimmed_and_accepted(world: World) -> None:
    """accounts.conf ("whitespace around the '=' is trimmed") and the hook's own
    comment document that a spaced `<account> = <capability>` entry maps the
    account. Every other config here is clean, so this is the leg that proves the
    trimming in capability() — remove it and the spaced key stops matching
    ("account ... is not mapped ... refusing") and this goes red. (Owner review
    round 1, finding 1.)"""

    # A config with spaces around the '=' — the trimming must normalise it.
    world.config.write_text("kaban-agent = agent\n", encoding="utf-8")
    rc, out = _push_branch(world.work, "kaban/KBN-92-trimmed", AGENT, world.config)
    assert rc == 0, f"the spaced config entry was not trimmed; the push was refused: {out}"
    remote = _git(["ls-remote", "origin", "kaban/KBN-92-trimmed"], cwd=world.work)
    assert remote.strip(), f"the trimmed-config push did not land: {remote!r}"


# --- acceptance 3: the server stays out --------------------------------------


def test_the_hook_is_a_host_side_artifact_outside_backend() -> None:
    """The hook is a git-host-side artifact under `deploy/`, never server code
    (docs/07 execution layout; the no-git rule reads `backend/kabanai/` only)."""

    assert HOOK_SRC == REPO_ROOT / "deploy" / "receive-hook" / "pre-receive"
    assert "backend" not in HOOK_SRC.parts
    assert CONFIG_TEMPLATE == REPO_ROOT / "deploy" / "receive-hook" / "accounts.conf"
    assert "backend" not in CONFIG_TEMPLATE.parts


def test_nothing_under_backend_executes_the_hook_or_spawns_git() -> None:
    """The 07-layout rule, pinned by grep: no shipped server module references
    the hook or its contract, and the structural no-git guard stays green (this
    card adds nothing under `backend/`; the hook is a shell artifact the guard
    never reads)."""

    tokens = (
        "pre-receive",
        "receive-hook",
        "accounts.conf",
        "KABANAI_GIT_ACCOUNT",
        "KABANAI_ACCOUNTS_CONF",
    )
    offenders: list[str] = []
    for path in sorted((REPO_ROOT / "backend" / "kabanai").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for token in tokens:
            if token in text:
                offenders.append(f"{path.relative_to(REPO_ROOT)}: {token}")
    assert offenders == [], f"backend references the receive hook: {offenders}"
    # The server package reaches no process or repository — the same structural
    # reading tests/test_no_git.py enforces, re-asserted here so this acceptance
    # is self-contained under its own verify command.
    assert guard_findings() == []


# --- refusals are part of the contract: no silent fallback -------------------


def test_an_unknown_account_is_refused(world: World) -> None:
    """An account the config does not map is refused, never silently allowed —
    even when the ref it pushes is under `kaban/*`."""

    rc, out = _push_branch(world.work, "kaban/KBN-92-x", "stranger", world.config)
    assert rc != 0, f"an unmapped account was allowed to push: {out}"
    assert "stranger" in out, out


def test_a_missing_account_is_refused(world: World) -> None:
    """With no `KABANAI_GIT_ACCOUNT` the hook cannot know who is pushing, so it
    refuses rather than guessing."""

    _git(["checkout", "-q", "-b", "kaban/KBN-92-x", "main"], cwd=world.work)
    _commit(world.work, "kaban_KBN-92_x.md", "work\n")
    rc, out = _run_push(world.work, "kaban/KBN-92-x", None, world.config)
    assert rc != 0, f"a push with no account was allowed: {out}"
    assert "KABANAI_GIT_ACCOUNT" in out, out


def test_the_config_beside_the_hook_is_found_by_default(world: World) -> None:
    """The hook finds `accounts.conf` next to itself by default (the pair copied
    into `hooks/` is the shape an admin installs), so `KABANAI_ACCOUNTS_CONF` is
    optional — the default resolution is walked here, the explicit path above."""

    rc, out = _push_branch(world.work, "kaban/KBN-92-default", AGENT, None)
    assert rc == 0, out
