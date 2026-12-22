"""Thin REST transport for the `actors` module (docs/06, docs/09 boundary).

Two things are read here: who a token presents (docs/06 `whoami`) and the
agents one project's board carries (docs/08 Agents: Registry, KBN-86 — the
read-side extension through the service layer of the module that owns the
`agents` table). The module also owns the `api_tokens` table, so the Agents
page's three human acts ride this router too (KBN-91, docs/06's M4 amendment):
`POST .../pause`, `POST .../resume` and `POST .../rotate-token` — the write
doors docs/08's Agents section names. Registering humans/agents and minting
tokens stay CLI and MCP writes; the page's acts are REST-only human doors,
docs/06 names no MCP verb for them, and the role gates, the guards and the
transaction are `actors.service`'s — the doors hold no rule of their own.

Since KBN-96 the module also owns the login door (docs/08 Auth, the M5
amendment to docs/06): `POST /auth/login` — the module owns the `humans`
table the credential check reads — and the project's REST doors authenticate
through `actors.service.authenticate_ui`: the session cookie first, the pasted
bearer after, one rule for whichever credential the request carries. The
`Authorization` header is optional on those doors because the cookie can carry
the auth alone; `/whoami` is not a door of the page and stays bearer-only.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Header, Request, Response
from pydantic import BaseModel, ConfigDict

from ...core.db import readonly, transaction
from ...core.session import SESSION_COOKIE, set_session_cookie
from ...core.tokens import bearer_presentation
from ..actors.service import (
    authenticate_ui,
    login,
    pause_agent,
    present,
    registry,
    resume_agent,
    rotate_token,
)
from ..projects.service import project_id

router = APIRouter(tags=["actors"])


class LoginAsk(BaseModel):
    """The login door's ask (docs/08 Auth, KBN-96): the actor's name and the
    password. The outer kind only — the credential check, and the one code for
    every failure with no leak of which half failed, are
    `actors.service.login`'s."""

    model_config = ConfigDict(extra="forbid")

    name: str
    password: str


@router.get("/whoami")
async def whoami(authorization: str = Header(...)) -> dict[str, Any]:
    """The actor a presented token presents; scope and expiry are checked by the service.

    Answered by `actors.service.present` — the same call the MCP `whoami` tool makes, so
    the two doors cannot drift apart (docs/06: one place, not two guesses). Not a door
    of the page (KBN-96's recorded set is the routes the page calls), so it stays
    bearer-only.
    """

    async with readonly() as conn:
        return await present(conn, presentation=bearer_presentation(authorization))


@router.post("/auth/login")
async def login_route(ask: LoginAsk, response: Response) -> dict[str, Any]:
    """The login door (docs/08 Auth, KBN-96): `POST /auth/login`.

    The credential check is `actors.service.login`'s — one code
    (`BAD_CREDENTIALS`) for every failure, and no leak of which half failed —
    and the success answer is the session cookie, set here and signed by
    `core/session.py`; the door holds no rule of its own. The check writes no
    row: the door reads, and the cookie is the whole of the answer's state.
    The body is the actor the cookie carries: `{actor_id, name}`.
    """

    async with readonly() as conn:
        who = await login(conn, name=ask.name, password=ask.password)
    set_session_cookie(response, who.id)
    return {"actor_id": who.id, "name": who.name}


@router.get("/projects/{ref}/agents")
async def agent_registry(
    ref: str, request: Request, authorization: str = Header(default="")
) -> list[dict[str, Any]]:
    """The agents one project's board carries (docs/08 Agents: Registry).

    Answered by `actors.service.registry` — the read-side extension through
    the service layer of the module that owns the `agents` table (KBN-86).
    The request authenticates through `authenticate_ui` — the session cookie
    first, the pasted bearer after (docs/08 Auth, KBN-96) — scoped by the
    project (the KBN-83/85 pattern): a token that does not reach the project
    is refused `SCOPE_DENIED` unchanged, and the route holds no rule of its
    own — a refusal rides the app's 403 renderer.
    """

    async with readonly() as conn:
        scope = await project_id(conn, ref)
        await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=scope,
        )
        return await registry(conn, project_id=scope)


@router.post("/projects/{ref}/agents/{actor_id}/pause")
async def pause_agent_route(
    ref: str, actor_id: str, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    """The Agents page's pause (docs/08 Agents: "pause (excluded from
    `next_task`)", KBN-91).

    The request authenticates through `authenticate_ui` — the session cookie
    first, the pasted bearer after (docs/08 Auth, KBN-96) — scoped by the
    project; the act — the KIND and role gates, the live-lease guard, the
    status write composed on `set_status` with its registered event — is
    `actors.service.pause_agent`'s, in the one `transaction` this door opens
    (the skills doors' shape, KBN-87): nothing of a refused pause lands, and
    a refusal rides the app's 403 renderer with the service's own code. The
    answer is the addressed agent's landed status: `{actor_id, status}`.
    """

    async with transaction() as conn:
        scope = await project_id(conn, ref)
        caller = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=scope,
        )
        row = await pause_agent(
            conn, project_id=scope, caller_id=caller.id, actor_id=actor_id
        )
        return {"actor_id": row.actor_id, "status": row.status}


@router.post("/projects/{ref}/agents/{actor_id}/resume")
async def resume_agent_route(
    ref: str, actor_id: str, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    """The Agents page's resume — pause's inverse (the status returns to
    `idle`, KBN-91). The same shape as the pause door: the request
    authenticates through `authenticate_ui` — the session cookie first, the
    pasted bearer after (docs/08 Auth, KBN-96) — scoped by the project, the
    gates and the non-paused refusal are `actors.service.resume_agent`'s, the
    write is `set_status` in this door's one transaction, and the answer is
    `{actor_id, status}`.
    """

    async with transaction() as conn:
        scope = await project_id(conn, ref)
        caller = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=scope,
        )
        row = await resume_agent(
            conn, project_id=scope, caller_id=caller.id, actor_id=actor_id
        )
        return {"actor_id": row.actor_id, "status": row.status}


@router.post("/projects/{ref}/agents/{actor_id}/rotate-token")
async def rotate_token_route(
    ref: str, actor_id: str, request: Request, authorization: str = Header(default="")
) -> dict[str, Any]:
    """The Agents page's rotate token (docs/08 Agents, docs/09-security:
    agent tokens are "rotatable from the UI", KBN-91).

    The request authenticates through `authenticate_ui` — the session cookie
    first, the pasted bearer after (docs/08 Auth, KBN-96) — scoped by the
    project; the owner-power gate, the revocations and the new issue are
    `actors.service.rotate_token`'s, in the one transaction this door opens,
    so a refused rotation lands nothing and a landed one answers the raw value
    once — the established `token issue` shape `{token, id, scopes}`, the two
    doors of issuance cannot drift.
    """

    async with transaction() as conn:
        scope = await project_id(conn, ref)
        caller = await authenticate_ui(
            conn,
            session=request.cookies.get(SESSION_COOKIE),
            presentation=bearer_presentation(authorization),
            project_id=scope,
        )
        row, raw = await rotate_token(
            conn, project_id=scope, caller_id=caller.id, actor_id=actor_id
        )
        return {"token": raw, "id": row.id, "scopes": json.loads(row.project_scopes)}
