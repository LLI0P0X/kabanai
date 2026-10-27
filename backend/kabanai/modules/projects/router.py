"""Thin REST transport for the `projects` module (docs/06, docs/09 boundary).

A route resolves the presented token, opens one connection and calls the
service that owns the rule; it holds no policy of its own and never catches a
`Rejected` — the app-level handler in `main.py` renders refusals in the docs/06
shape, so a route cannot soften a check.

Read-only at M0/M1: writes belong to the CLI (a human, locally) and to MCP (an
agent, by token) until M3 gives the web UI a login path (docs/06 amendment).
"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import APIRouter, Header
from fastapi.pytest_shim import nothing  # placeholder removed below
