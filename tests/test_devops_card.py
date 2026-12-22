"""KBN-95: the devops execution contract — the repoless walk, the risk gate, the artifact.

docs/09's Security stance shaped what opening devops execution means, and the
board-side machinery it names already exists — measured, and walked here on a
**repoless** devops card: a `devops`-domain card whose `context_pointers` name
host paths, with no repository, branch or worktree anywhere (docs/07 Devops
tasks: such cards may have no repo; the board learns nothing of a host it does
not touch). The four acceptance items, each proven here:

* **a-devops-card-walks-repoless** — claim -> the declared verification ->
  `complete_attempt` naming every declared command (the coverage gate reads
  this card's own declared set: a gappy success report is refused
  `INCOMPLETE_VERIFICATION` before the row closes) -> `review_queue` entry,
  with the ledger still empty at every step. The acceptance's "close" is the
  board's own attempt-lifecycle word (CLAUDE.md "claim -> work -> close"):
  the work itself happens on the host, invisible to the board.
* **risk-high-needs-a-human** — the built gate, walked: an agent's
  `record_review` of a `risk=high` card is refused `ROLE_REQUIRED` carrying
  `details.risk`, and the filing writes nothing. The human review passes that
  gate — the refusal it meets is the `done` gate's ledger rule, not the role
  rule — and a repoless card has no branch to merge, so the pass filing stops
  at the ledger gate and rolls back whole. That stop is the done-gate hole
  the shaping names (docs/07 Devops tasks) and the debrief records: the gate
  is walked as built, never widened (the acceptance names no such move).
* **the-allowlist-never-blanket** — the shipped template
  (`deploy/devops-allowlist/settings.json`, the KBN-92/KBN-94 artifact
  pattern: outside `backend/`, read by tests, never executed by the server)
  names specific commands in the agent CLI's own permission vocabulary, and
  no blanket-root line ships in it: no bare `sudo`, no wildcarded `sudo`
  arguments, no root-shell escape in the head position (`su`, `-i`, `-s`,
  `bash`, `sh` — with or without the `sudo` prefix), no bare wildcard,
  nothing but the CLI's trailing `:*` prefix marker. The setup notes carry
  no blanket sudoers line either. The artifact is read here, never executed
  — no sudo, no host mutation, no subprocess.
* **the-docs-shape-it** — docs/09's stance, docs/07's Devops section and
  docs/10's open question #2 are shaped/answered; the doc-drift checker stays
  exit 0 (the README of `deploy/devops-allowlist/` carries the install notes,
  the KBN-94 pattern).

Recorded readings (the narrower ones this card chose, each in the debrief):
the done-gate hole for a repoless card is named in the shaped docs and
recorded, never silently widened; the container question is decided —
verification runs on the host as declared, container-by-default a recorded
candidate; the artifact path is `deploy/devops-allowlist/`.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import httpx2
from kabanai.core.config import resolve_system_settings
from kabanai.mcp import Door
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

REPO_ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_DIR = REPO_ROOT / "deploy" / "devops-allowlist"
ALLOWLIST = ARTIFACT_DIR / "settings.json"
SETUP_NOTES = ARTIFACT_DIR / "README.md"

#: The card's declared verification commands — the two docs/07 Devops names as
#: the definition of done (`nginx -t`, `curl -sf localhost/healthz`), typed as
#: the host runs them. The declared set is read off the card row, never retyped
#: into an assertion.
NGINX_TEST = "sudo nginx -t"
HEALTHZ = "curl -sf localhost/healthz"
DECLARED = [NGINX_TEST, HEALTHZ]

#: Host paths the card's `context_pointers` name — the work lives on the box,
#: not in a repository (docs/04: context pointers are the context-economy
#: lever; docs/07 Devops: they reference host paths / systemd units).
HOST_POINTERS = [
    "/etc/nginx/nginx.conf|the file the card tunes",
    "/etc/systemd/system/kaban-ops.service|the unit the card installs",
]

#: The one acceptance item every walked card carries (docs/02-reviews: the
#: verdict is filed per item).
ITEM = {"id": "a1", "pass": True}

# ------------------------------------------------------------- the wire


async def _wire(token: str, tool: str, arguments: dict) -> dict:
    """One call over the wire, through a door of its own: the body it answered.

    The helper tests/test_reviews_module.py and tests/test_boundary_tools.py
    use: a door per call, the bearer presented as the MCP stack presents it,
    the structured body read back as the client reads it. The board side of
    the walk is the CLI; the review filing has no CLI verb, so it goes the
    way an agent files it.
    """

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


def _review(token: str, key: str, attempt: str, items: list, verdict: str) -> dict:
    """`record_review` over the wire: the filing every risk leg starts from."""

    arguments = {"card_key": key, "attempt_id": attempt, "items": items, "verdict": verdict}
    return asyncio.run(_wire(token, "record_review", arguments))


# ------------------------------------------------------- the board's verbs


def _project(call, *agents: tuple[str, int]) -> None:
    """The one project, its owner and the agents the pools name (docs/05)."""

    code, _body, err = call(["project", "add", "kaban", "--prefix", "KBN", "--owner", "llipox"])
    assert code == 0, f"the board refused the project: {err}"
    for name, level in agents:
        code, _body, err = call(["agent", "add", name, "--project", "kaban", "--level", str(level)])
        assert code == 0, f"the board refused the agent: {err}"


def _token(call, actor: str) -> str:
    code, body, err = call(["token", "issue", "--project", "kaban", "--actor", actor])
    assert code == 0, f"the board refused to mint a token: {err}"
    return str(body["token"])


def _show(call, key: str) -> dict:
    code, body, err = call(["card", "show", key])
    assert code == 0, f"the board refused the read: {err}"
    return dict(body)


def _ledger(call, key: str) -> list:
    """The branch ledger as the `done` gate sees it — `[]` for a repoless card."""

    code, body, err = call(["branch", "show", key])
    assert code == 0, f"the board refused the ledger read: {err}"
    return body if isinstance(body, list) else []


def _counted(call, key: str, name: str) -> list:
    """The feed rows of one type — the audit half of every walk."""

    code, body, err = call(["events", "show", "--card", key])
    assert code == 0, f"the board refused the feed read: {err}"
    rows = body if isinstance(body, list) else []
    return [row for row in rows if row["type"] == name]


def _devops_card(call, title: str = "a devops card with host paths and no repository") -> str:
    """A repoless devops card, shaped to `ready`: host pointers, declared verification."""

    argv = [
        "card",
        "add",
        "--project",
        "kaban",
        "--actor",
        "llipox",
        "--title",
        title,
        "--domain",
        "devops",
        "--acceptance",
        "a1|the unit is installed and the health check answers|manual",
    ]
    for one in HOST_POINTERS:
        argv += ["--pointer", one]
    argv += ["--verification", f"{NGINX_TEST}|must pass on the host"]
    argv += ["--verification", f"{HEALTHZ}|must answer 200"]
    code, body, err = call(argv)
    assert code == 0, f"the board refused the card: {err}"
    key = str(body["key"])
    for stage, reason in (("refinement", "shaped"), ("ready", "ready for the ops pool")):
        code, _body, err = call(
            ["card", "move", key, "--to", stage, "--actor", "llipox", "--reason", reason]
        )
        assert code == 0, f"the board refused the move to {stage}: {err}"
    return key


def _walk(call, key: str, producer: str, refusal_code) -> str:
    """claim -> the coverage gate -> the close -> `review_queue`, repoless throughout.

    Returns the attempt id. The gap leg first: a success report naming one of
    the two declared commands is refused `INCOMPLETE_VERIFICATION` before the
    row closes (docs/06), so "the coverage gate passes" below is a gate that
    could have refused — the same economy tests/test_report_coverage.py pins,
    read on this card's own host-command set.
    """

    code, claimed, err = call(["attempt", "claim", key, "--actor", producer])
    assert code == 0, f"the board refused the claim: {err}"
    attempt = str(claimed["attempt"])

    code, _body, err = call(
        [
            "attempt",
            "complete",
            attempt,
            "--outcome",
            "success",
            "--verification",
            f"{NGINX_TEST}|ok|syntax ok",
        ]
    )
    assert code == 1, "a success report with a gap was accepted"
    assert refusal_code(err) == "INCOMPLETE_VERIFICATION", err
    body = json.loads(err)["error"]
    assert body["details"] == {"missing": [HEALTHZ], "declared": DECLARED}, body

    code, _body, err = call(
        [
            "attempt",
            "complete",
            attempt,
            "--outcome",
            "success",
            "--verification",
            f"{NGINX_TEST}|ok|syntax ok",
            "--verification",
            f"{HEALTHZ}|ok|200",
        ]
    )
    assert code == 0, f"the full report was refused: {err}"

    code, moved, err = call(
        [
            "card",
            "move",
            key,
            "--to",
            "review_queue",
            "--actor",
            producer,
            "--reason",
            "verified on the host",
        ]
    )
    assert code == 0, f"the covered report did not carry the card into review_queue: {err}"
    assert moved["stage"] == "review_queue"
    return attempt


# ------------------------------------------------- the acceptance's walks


def test_the_repoless_devops_card_walks_to_review_queue(call, refusal_code) -> None:
    """Acceptance 1: the whole walk, with no repository anywhere.

    Repoless is asserted as the board's own facts: the card row carries no
    branch pointer, the ledger holds no rows before the walk and none after
    it — the board learned nothing of a host, a repository or a worktree,
    because none was ever reported (docs/07: git state arrives only as
    reports, and this card reports nothing).
    """

    _project(call, ("ops", 1))
    key = _devops_card(call)

    row = _show(call, key)
    assert row["domain"] == "devops"
    assert row["branch"] is None, "the card carries a branch pointer — it is not repoless"
    assert _ledger(call, key) == [], "the ledger holds a row before any branch was linked"

    _walk(call, key, "ops", refusal_code)

    row = _show(call, key)
    assert row["stage"] == "review_queue"
    assert row["branch"] is None, "the walk grew a branch pointer"
    assert _ledger(call, key) == [], "the walk grew a ledger row"
    # The audit rows are the walk's, and only the walk's: no review was filed
    # and no branch was ever reported.
    assert not _counted(call, key, "review.done")
    assert not _counted(call, key, "branch.linked")


def test_risk_high_refuses_the_agent_and_the_human_passes_the_gate(call, refusal_code) -> None:
    """Acceptance 2: the built gate, walked on the repoless card.

    The agent's `record_review` is refused `ROLE_REQUIRED` with
    `details.risk` and writes nothing. The human review passes that gate: the
    refusal it meets is the `done` gate's ledger rule (`ILLEGAL_MOVE`, "no
    merged branch"), not the role rule — the codes are the proof of which
    gate answered. A repoless card has no branch to merge, so the pass filing
    stops at the ledger gate and rolls back whole: that stop is the done-gate
    hole the shaping names (docs/07) and the debrief records. The gate is
    walked as built; the acceptance names no widening, and none happened.
    """

    _project(call, ("ops", 1), ("reviewer", 2))
    code, _body, err = call(["human", "add", "nadia", "--project", "kaban", "--role", "maintainer"])
    assert code == 0, f"the board refused the human: {err}"

    key = _devops_card(call, "a risky devops card")
    attempt = _walk(call, key, "ops", refusal_code)

    code, _body, err = call(["card", "flag", key, "--actor", "llipox", "--set", "risk=high"])
    assert code == 0, f"the board refused the risk flag: {err}"
    assert _show(call, key)["flags"].get("risk") == "high"

    code, _body, err = call(
        ["card", "move", key, "--to", "in_review", "--actor", "reviewer", "--reason", "reviewing"]
    )
    assert code == 0, f"the board refused the in_review move: {err}"

    # The agent leg: the built gate refuses, naming the risk.
    answer = _review(_token(call, "reviewer"), key, attempt, [ITEM], "pass")
    assert answer["error"]["code"] == "ROLE_REQUIRED", answer
    assert answer["error"]["details"] == {"risk": "high"}, answer
    assert _show(call, key)["stage"] == "in_review", "the refused review moved the card"
    assert not _counted(call, key, "review.done"), "the refused review wrote the event"

    # The human leg: the same filing passes the gate that refused the agent.
    answer = _review(_token(call, "nadia"), key, attempt, [ITEM], "pass")
    assert answer["error"]["code"] != "ROLE_REQUIRED", (
        "the human review was refused by the risk gate — the gate the acceptance "
        f"names as the human's alone answered against the human: {answer}"
    )
    # What the human filing meets instead is the done gate's ledger rule: the
    # repoless hole, walked as built. The whole filing rolls back with it.
    assert answer["error"]["code"] == "ILLEGAL_MOVE", answer
    assert "no merged branch" in answer["error"]["message"], answer
    assert answer["error"]["details"] == {"card_branch": None, "recorded": []}, answer
    assert _show(call, key)["stage"] == "in_review", "the refused pass review moved the card"
    assert not _counted(call, key, "review.done"), "the rolled-back filing wrote the event"


# ------------------------------------------------ the artifact's grep legs

#: One CLI permission rule: `Bash(<command>)`, the vocabulary docs/09's
#: stance and docs/05's permission model name.
_RULE = re.compile(r"^Bash\((?P<cmd>.+)\)$")

#: A root-shell escape is blanket root in everything but spelling: the HEAD
#: of the command — with OR without a `sudo` prefix — names root (su, sudo's
#: own shell switches) or a shell (bash, sh), and no argument list makes it
#: targeted. Anchored, so `ssh`/`shasum` heads are not this rule's.
_SHELL_ESCAPE = re.compile(r"^(?:sudo\s+)?(?:su|-i|-s|bash|sh)\b")

#: Blanket-root shapes in the template text: a wildcarded sudo, a bare
#: `Bash(` wildcard, or sudoers vocabulary that has no place in the CLI's
#: settings file at all.
_TEMPLATE_BLANKET = (
    re.compile(r"sudo\s*:\s*\*"),
    re.compile(r"sudo\s+\*"),
    re.compile(r"Bash\(\s*\*"),
    re.compile(r"\bALL\b"),
    re.compile(r"NOPASSWD"),
)

#: The blanket sudoers shapes the setup notes must not instruct.
_NOTES_BLANKET = (
    re.compile(r"NOPASSWD:\s*ALL\b"),
    re.compile(r"ALL=\(ALL"),
    re.compile(r"\(ALL:ALL\)\s+ALL\b"),
    re.compile(r"sudo\s+ALL\b"),
)


def test_the_allowlist_template_names_specific_commands_and_never_blanket_root() -> None:
    """Acceptance 3: the grep leg — specific commands, no blanket root anywhere.

    The artifact is read here, never executed: no sudo, no host mutation, no
    subprocess (docs/07: where the work happens is the operator's choice; the
    board and its tests touch no host). Every leg reads the shipped template
    as the CLI reads a settings file — strict JSON, `Bash(...)` rules.
    """

    text = ALLOWLIST.read_text(encoding="utf-8")
    assert text.endswith("\n"), "the template lost its EOF newline"
    template = json.loads(text)  # strict JSON: the CLI's own settings format
    allow = template["permissions"]["allow"]
    assert isinstance(allow, list) and allow, "the template ships an empty allow list"

    for entry in allow:
        assert isinstance(entry, str), f"the entry is not a string rule: {entry!r}"
        match = _RULE.match(entry)
        assert match is not None, f"the entry is not a Bash(...) rule: {entry!r}"
        cmd = match.group("cmd")
        # The CLI's prefix marker is one trailing ":*"; nothing else wildcards.
        core = cmd[: -len(":*")] if cmd.endswith(":*") else cmd
        assert "*" not in core, f"the entry wildcards beyond the trailing ':*' marker: {entry!r}"
        # The escape rule reads the HEAD, with or without a `sudo` prefix, and
        # runs before the token counts: whatever the arguments say, an entry
        # whose head is a root shell or a root switch is not a targeted command.
        assert not _SHELL_ESCAPE.match(core), f"the entry is a root-shell escape: {entry!r}"
        tokens = core.split()
        assert len(tokens) >= 2, f"the entry names a binary with no argument: {entry!r}"
        if tokens[0] == "sudo":
            # Targeted sudo: the entry names what it does beyond the binary —
            # `sudo systemctl` with wildcarded arguments is not targeted.
            assert len(tokens) >= 3, f"the sudo entry is not targeted: {entry!r}"

    for pattern in _TEMPLATE_BLANKET:
        assert not pattern.search(text), (
            f"the template carries a blanket-root line matching {pattern.pattern!r}"
        )

    # Traceability: the template names the commands the docs name — the two
    # verification examples (docs/07 Devops) and the systemd unit work the
    # M5 done-when names (docs/10).
    joined = "\n".join(allow)
    assert "nginx -t" in joined, "the template drops the nginx example docs/07 names"
    assert "localhost/healthz" in joined, "the template drops the health-check example"
    assert "systemctl" in joined and ".service" in joined, (
        "the template drops the systemd unit work the M5 done-when names"
    )


def test_the_setup_notes_carry_no_blanket_sudoers() -> None:
    """The notes half of the artifact: present, and never a blanket grant.

    The setup notes are the unprivileged-user install half (docs/09:
    "dedicated unprivileged user"); they ship sudoers fragments, so the
    blanket shapes are refused here too — the acceptance's "never blanket
    root" reads across the whole artifact, not only the JSON.
    """

    text = SETUP_NOTES.read_text(encoding="utf-8")
    assert text.strip(), "the setup notes are empty"
    assert text.endswith("\n"), "the setup notes lost their EOF newline"
    for pattern in _NOTES_BLANKET:
        assert not pattern.search(text), (
            f"the notes instruct a blanket sudoers line: {pattern.pattern!r}"
        )


def test_the_server_stays_out_of_the_artifact() -> None:
    """The board holds none of it: the artifact is host-side, the server never reads it.

    docs/09's hard rules (the server process never touches a host, holds no
    credentials) and docs/07 ("kabanai builds no session dispatch of its
    own"): the allowlist is consumed by the agent CLI on the host, never by
    the board. The path itself is a recorded reading — `deploy/`, the
    KBN-92/KBN-94 artifact pattern, outside `backend/`.
    """

    assert ARTIFACT_DIR == REPO_ROOT / "deploy" / "devops-allowlist"
    assert "backend" not in ARTIFACT_DIR.parts, "the artifact moved inside backend/"
    hits = [
        path
        for path in (REPO_ROOT / "backend").rglob("*")
        if path.is_file()
        and "devops-allowlist" in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert hits == [], f"the board references the host-side artifact: {hits}"
