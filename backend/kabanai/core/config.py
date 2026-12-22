"""Every operational constant is a named setting key (docs/09-config).

Resolution chain, deep-merged right to left:

    projects.settings (DB JSON, per project)  ->  system config (kabanai.toml
    + KABANAI_* env)  ->  built-in defaults in this module.

A literal number in a service module is a defect: read the value from here
instead. Unknown keys are rejected so config typos fail loudly.
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import Mapping, MutableMapping
from typing import Any

from pydantic import BaseModel, ConfigDict

CLOSED: ConfigDict = {"extra": "forbid"}

DEFAULT_SYSTEM_CONFIG_PATH = "kabanai.toml"
SYSTEM_CONFIG_PATH_ENV = "KABANAI_CONFIG"
ENV_PREFIX = "KABANAI_"
ENV_NESTED_DELIMITER = "__"


class Limits(BaseModel):
    """Payload and text budgets (docs/09-config, docs/04-card-spec)."""

    model_config = CLOSED
    card_payload_tokens: int = 1200
    debrief_summary_tokens: int = 500
    debriefs_in_payload: int = 3
    description_words: int = 400
    title_chars: int = 80
    # docs/06: the `reason` a caller states on `move_stage` / `unlink_card` is prose
    # like any other, so it has a cap. Deliberately the widest one here: the cap stops
    # a runaway dump reaching the feed, it does not shorten a real explanation.
    reason_chars: int = 2000


class Lease(BaseModel):
    model_config = CLOSED
    agent_ttl_min: int = 45
    human_ttl_days: int = 7
    stale_factor: int = 3


class Escalation(BaseModel):
    model_config = CLOSED
    attempt_budget_per_level: int = 2
    infra_fix_min_level: int = 2


class Git(BaseModel):
    """Branch namespace and merge target (docs/07-branch-policy, docs/09 table)."""

    model_config = CLOSED
    branch_prefix: str = "kaban"
    default_branch: str = "main"


class Levels(BaseModel):
    model_config = CLOSED
    max_agent_level: int = 3


class StageMinLevel(BaseModel):
    """Default minimum level required to enter each stage (docs/02 table)."""

    model_config = CLOSED
    backlog: int = 1
    refinement: int = 2
    ready: int = 1
    in_progress: int = 1
    review_queue: int = 1
    in_review: int = 2
    done: int = 2


class StageModels(BaseModel):
    """Per-stage model override for spawned sessions; unset = model default."""

    model_config = CLOSED
    refinement: str | None = None
    in_progress: str | None = None
    in_review: str | None = None


class Translation(BaseModel):
    model_config = CLOSED
    mode: str = "off"
    model: str | None = None
    endpoint: str | None = None
    max_attempts: int = 3


class Execution(BaseModel):
    model_config = CLOSED
    targets: list[str] = []


class Domain(BaseModel):
    model_config = CLOSED
    default: str = "code"


class Guidance(BaseModel):
    """Prompt guidance text lives in settings, never inline in services.

    docs/10 open question 1 (subtask sizing) is unresolved: the text is a
    setting, empty until calibration runs fill it. docs/02 names two rows of
    text the server writes on its own (the auto infra-fix card, the auto
    timeout debrief); both are keys here so no service holds a literal string.
    """

    model_config = CLOSED
    subtask_sizing: str = ""
    infra_fix_title: str = "Infra fix: environment is blocking work"
    timeout_debrief: str = "Lease expired with no heartbeat; no debrief was filed."


class ProjectSettings(BaseModel):
    """Project-overridable settings surface (docs/09-config)."""

    model_config = CLOSED
    limits: Limits = Limits()
    lease: Lease = Lease()
    escalation: Escalation = Escalation()
    git: Git = Git()
    levels: Levels = Levels()
    stage: StageMinLevel = StageMinLevel()
    models: StageModels = StageModels()
    translation: Translation = Translation()
    execution: Execution = Execution()
    domain: Domain = Domain()
    guidance: Guidance = Guidance()
    risk_default: str = "low"


class Housekeeping(BaseModel):
    """Server-scoped: lease housekeeping must work in the runner-less MVP."""

    model_config = CLOSED
    tick_s: int = 30


class Worker(BaseModel):
    """Worker-side constants; only read once the runner wrapper exists (M2)."""

    model_config = CLOSED
    idle_backoff_s: int = 300
    heartbeat_min: int = 10
    max_concurrent_attempts: int = 1


class Serving(BaseModel):
    """Where the doors answer and where the served page is read from
    (docs/06 `POST /mcp`, docs/09 server-scoped keys).

    `origin` is the audience the bearer is presented to: the MCP stack needs an
    issuer and a resource URL to be configured at all, so the pair is a named key
    rather than a URL literal in the composition root. `static_dir` is the built
    frontend the composition root serves at `/` (docs/09 Stack: "built to static
    assets and mounted by the backend at `/`") — relative to the process's working
    directory, like `kabanai.toml` itself, and read once when the app is built,
    because a served directory is structural, not a per-request value. A directory
    that does not exist owns nothing and serves nothing — the parent's not-found
    stands — which is the state of a checkout before the first
    `npm --prefix frontend run build`.
    """

    model_config = CLOSED
    mcp_path: str = "/mcp"
    origin: str = "http://board.local"
    static_dir: str = "frontend/dist"


class Auth(BaseModel):
    """Server-scoped: the human login's named settings (docs/08 Auth, KBN-96).

    How a password is hashed before it lands in `humans.auth_hash` — the stdlib
    KDF is PBKDF2 (`hashlib.pbkdf2_hmac`), `hash_algorithm` the digest name it
    runs with, `hash_iterations` its work factor, `salt_bytes` the width of the
    per-password salt — and `session_secret`, the key the session cookie is
    signed with (docs/08 Auth: unset, the server generates one at startup and
    holds it in process memory, so a restart ends every session and a
    multi-process deployment names the key). A stored hash carries its own
    algorithm, iterations and salt, so moving a key re-hashes only new writes
    and never locks an existing hash out. The humans table is global (docs/03:
    no project column), so these are server-scoped like the housekeeping and
    serving keys, not project keys.
    """

    model_config = CLOSED
    hash_algorithm: str = "sha256"
    hash_iterations: int = 600000
    salt_bytes: int = 16
    session_secret: str | None = None


class DocDrift(BaseModel):
    """The repository-side doc-drift checker (docs/09-external-work-services, KBN-12).

    Read by `python -m kabanai.tools.doc_drift` and by nothing else: the checker
    holds no database and edits nothing, so it sees only the system layer of the
    chain (`kabanai.toml` + `KABANAI_*` env) plus these defaults — the
    `projects.settings` layer belongs to the board, which cannot see the
    repository at all (07-git-integration). The group therefore sits on
    `SystemSettings`: a key whose only reader runs outside the server has no
    per-project override to pretend at, and a per-project value the checker
    could never read would be a silent fallback.

    `card_*` are the parts of the `kabanai card add` invocation the checker
    prints — the wiring docs/09 names as the user's job. `card_command` is how
    that verb is reached from a shell here (this repo installs the entry point
    into a uv environment, so the runner is part of the invocation, not a fact
    the tool may assume). `card_project` and `card_actor` are refs the printed
    command has to carry to be runnable at all (`card add` requires both); they
    name board identities, so they are settings, never literals in the tool.
    `card_description` is the text the machinery puts on the card it opens,
    which is why it is a setting with `{items}`/`{manifest}`/`{checker}`
    placeholders rather than a string in a module (same reasoning as
    `guidance.infra_fix_title`).

    `card_title` is the same argument applied to the title, which the checker
    used to build in code: `{label}`/`{manifest}`/`{count}`/`{items}` are filled
    in, and the **default** names the ledger rather than the drifted files
    because a title that enumerates paths grows past `limits.title_chars`
    however many files drift. That bound is a property of the default's shape,
    and an operator who picks a wider shape gets a refusal, never a cut title —
    the board itself answers `BUDGET` for an over-cap title (`cards.service.create`
    calls `require_chars("card.title", …)`), so a longer one would be a printed
    command that cannot run. The cap is read as
    `ProjectSettings().limits.title_chars`, never as a key of this group: it is the
    board's own number, and a second cap key here would be a second authority over
    one width. Having no project row to merge, this reader sees that model's default
    and not whatever a project's own `projects.settings` JSON holds; a project that
    narrows the cap further can still answer `BUDGET` to a printed title, and the
    operator who meets that edits `doc_drift.card_title`, which is the point of the
    key.
    """

    model_config = CLOSED
    manifest_path: str = "docs/ru/TRANSLATION.md"
    card_command: str = "uv run kabanai card add"
    card_project: str = "kabanai"
    card_actor: str = "lliopox"
    card_label: str = "docs-ru-sync"
    card_min_level: int = 1
    card_domain: str = "docs"
    card_priority: int = 2
    card_title: str = "{label}: {manifest}"
    card_description: str = (
        "{items} — read against {manifest} by the doc-drift checker; "
        "re-check with {checker}."
    )


class Database(BaseModel):
    """Server-scoped: which store answers, and how long one may wait on it.

    `busy_timeout_ms` is how long the driver waits for the store's write lock
    before the service stops waiting and answers `BUSY` (docs/06-conventions)
    carrying this number. It is a setting because the wait is an operational
    choice, not a driver default nobody named: one writer at a time is normal
    here (the CLI and a server process touch the same file, and two claimants
    racing for one card is a tested scenario), so the number has to be big
    enough that a real handoff waits instead of erroring, and small enough that
    a wedged writer surfaces as a refusal inside one tool call. Server-scoped
    rather than project-scoped because which store is behind a query is a fact
    about the deployment, not about a project (docs/09-architecture: the MVP
    store is SQLite, the deployment store is PostgreSQL).
    """

    model_config = CLOSED
    busy_timeout_ms: int = 5000


class SystemSettings(BaseModel):
    model_config = CLOSED
    housekeeping: Housekeeping = Housekeeping()
    worker: Worker = Worker()
    serving: Serving = Serving()
    database: Database = Database()
    auth: Auth = Auth()
    doc_drift: DocDrift = DocDrift()


def project_defaults() -> Mapping[str, Any]:
    return ProjectSettings().model_dump(mode="json")


def system_defaults() -> Mapping[str, Any]:
    return SystemSettings().model_dump(mode="json")


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> Any:
    """Recursive mapping merge; override wins at the leaves."""

    if not isinstance(base, dict) or not isinstance(override, dict):
        return _copy(override)
    merged: MutableMapping[str, Any] = dict(base)
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = _copy(value)
    return merged


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy(item) for item in value]
    return value


def _env_overlay() -> Mapping[str, Any]:
    """KABANAI_GROUP__KEY env overrides (nested via a double underscore)."""

    overlay: dict[str, Any] = {}
    for name, raw in os.environ.items():
        if not name.startswith(ENV_PREFIX) or ENV_NESTED_DELIMITER not in name:
            continue
        dotted = name.removeprefix(ENV_PREFIX).lower().replace(ENV_NESTED_DELIMITER, ".")
        node = overlay
        parts = dotted.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = _scalar(raw)
    return overlay


def _scalar(raw: str) -> Any:
    if raw.lower() in ("true", "false"):
        return raw.lower() == "true"
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    if raw.startswith("["):
        return json.loads(raw)
    return raw


def system_mapping(path: str | None = None) -> Mapping[str, Any]:
    """System config: kabanai.toml (docs/09) plus KABANAI_* env overrides."""

    resolved = path or os.environ.get(SYSTEM_CONFIG_PATH_ENV, DEFAULT_SYSTEM_CONFIG_PATH)
    merged: dict[str, Any] = {}
    if os.path.isfile(resolved):
        with open(resolved, "rb") as handle:
            merged = deep_merge(merged, tomllib.load(handle))
    return deep_merge(merged, _env_overlay())


#: One `KABANAI_*` namespace feeds two models, so each read keeps only the layer
#: its own role owns (docs/09's chain is one layer deep per role): the system read
#: takes `SYSTEM_GROUPS` alone, so a project-scoped key is not an extra input
#: there; the project read drops the same groups, so a server-scoped key is not
#: an extra input there either — `KABANAI_HOUSEKEEPING__TICK_S` names the sweep's
#: own tick, and every project read would otherwise fail against the closed
#: `ProjectSettings`. A group neither model declares still fails loudly.
SYSTEM_GROUPS = frozenset(SystemSettings.model_fields)


def resolve_system_settings(path: str | None = None) -> SystemSettings:
    """System-scoped settings (docs/09 "Server-scoped constants"): file + env over defaults."""

    server_layer = {
        group: value for group, value in system_mapping(path).items() if group in SYSTEM_GROUPS
    }
    return SystemSettings.model_validate(deep_merge(system_defaults(), server_layer))


def resolve_project_settings(project_json: Mapping[str, Any] | None = None) -> ProjectSettings:
    """The board's own layer of the chain: system config over a project's JSON.

    The server-scoped groups are read at the other end (`resolve_system_settings`),
    so they are cut before the closed model validates — one env namespace carries
    both roles, and a server key reaching this read would fail every project.
    """

    board_layer = {
        group: value for group, value in system_mapping().items() if group not in SYSTEM_GROUPS
    }
    merged = deep_merge(board_layer, project_json or {})
    merged = deep_merge(project_defaults(), merged)
    return ProjectSettings.model_validate(merged)
