"""Host-side settings for the translation service (docs/09-external-work).

The service is the board's external job-claiming service: its own deployment,
stateless with N replicas, shaped exactly like the agent runners (docs/09). It
never opens the board DB — the jobs REST routes only (the wrapper precedent:
"MCP + HTTPS only") — so the operational constants live here, host-side, as a
closed model, the way `worker/kabanai_worker/config.py` keeps them for the
wrapper. The docs name no config door for the service either (docs/09's config
philosophy is the server's settings model), so the host-side reading is the
one KBN-76 open point 2 records for the wrapper, read across.

No magic numbers (CLAUDE.md): every constant is a named key with a default
here, never a literal in a service. The model is closed (`extra="forbid"`) so
an unknown key fails loudly instead of being ignored.

The per-project translation settings (`translation.mode` / `model` /
`endpoint`) are NOT mirrored here: the claim answer carries the project's
resolved values (docs/06-jobs, KBN-94's recorded reading), so the board's
deep-merge chain stays the single source of truth and no host-side copy can
drift into the wrong provider — the wrapper's `branch_prefix` mirror is kept
honest by `link_branch`'s refusal, and nothing on the board checks a service's
mode mirror, so the mirror is not shipped at all.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

CLOSED: ConfigDict = {"extra": "forbid"}

#: Where the host declares its translation-service settings, when it does so at all.
DEFAULT_CONFIG_PATH = "~/.kabanai/translation.toml"
CONFIG_PATH_ENV = "KABANAI_TRANSLATION_CONFIG"


class BoardSettings(BaseModel):
    """The board door the service points at (docs/06-jobs).

    `base_url` is the board's REST origin — where the `/jobs/translations`
    routes answer. `token` is the service's bearer: a token minted with the
    `jobs:translate` scope and at least one `project:` scope (docs/06-jobs — a
    claim scans the queue of the project(s) the token's scopes name). Both
    default empty and the composition refuses a service that names neither — a
    config pointing nowhere is the silent fallback the contract forbids, so the
    refusal is the host's to fix, not the service's to guess (the wrapper's
    BoardSettings precedent, read across).
    """

    model_config = CLOSED
    base_url: str = ""
    token: str = ""


class ServiceSettings(BaseModel):
    """The translation service's host-side settings surface.

    Distinct from the server's settings: this is the service host's own config,
    read by the service process, which holds no database.

    `poll_interval_s` is how long the loop waits after `NO_JOB` — the ordinary
    empty queue (docs/06-jobs) — before asking again. `request_timeout_s` paces
    the board door's HTTP calls; `provider_timeout_s` paces the provider call
    (the model round-trip, which is slower than a board call).
    """

    model_config = CLOSED
    board: BoardSettings = BoardSettings()
    poll_interval_s: int = 30
    request_timeout_s: float = 30.0
    provider_timeout_s: float = 60.0


def load_settings(path: str | None = None) -> ServiceSettings:
    """Resolve the host config file over the built-in defaults.

    The path is the argument, else `KABANAI_TRANSLATION_CONFIG`, else
    `DEFAULT_CONFIG_PATH`. A file that does not exist yields the defaults — the
    host may declare nothing and still run. The file is TOML whose top-level
    keys are the model's groups (`[board]`) and its scalars
    (`poll_interval_s` — TOML places a scalar before any table, and a scalar
    set inside a table is refused by the closed model), validated against the
    closed model so a typo or a misplaced key fails loudly.
    """

    resolved = path or os.environ.get(CONFIG_PATH_ENV) or DEFAULT_CONFIG_PATH
    file_layer: dict[str, Any] = {}
    candidate = Path(resolved).expanduser()
    if candidate.is_file():
        with candidate.open("rb") as handle:
            file_layer = tomllib.load(handle)
    return ServiceSettings.model_validate(file_layer)
