"""SQL for actors, memberships and tokens (docs/09: repo.py owns the SQL)."""

from __future__ import annotations

import json

from sqlalchemy import insert, select, update

from ...core.dtime import expired, now_text
from ...core.tokens import hash_token
from ...core.ulid import new_ulid
from .models import (
    ACTORS,
    AGENTS,
    API_TOKENS,
    HUMANS,
    PROJECT_MEMBERS,
    ActorRow,
    AgentRow,
    HumanRow,
    MemberRow,
    TokenRow,
)


async def find_actor(conn, ref: str) -> ActorRow | None:
    found = await conn.execute(select(ACTORS).where((ACTORS.c.id == ref) | (ACTORS.c.name == ref)))
    hit = found.first()
    if hit is None:
        return None
    return ActorRow(**hit._asdict())


async def list_actors(conn) -> list[ActorRow]:
    found = await conn.execute(select(ACTORS).order_by(ACTORS.c.name))
    return [ActorRow(**hit._asdict()) for hit in found]


async def find_human(conn, actor_id: str) -> HumanRow | None:
    """The actor's humans row, or None when the actor is not a human (docs/03 graph).

    The board read side asks it for the viewing language (KBN-82): an agent
    bearer carries no humans row, and the answer to that fact is the schema
    default the caller falls to — not a second guess about who is watching.
    """

    found = await conn.execute(select(HUMANS).where(HUMANS.c.actor_id == actor_id))
    hit = found.first()
    if hit is None:
        return None
    return HumanRow(**hit._asdict())


async def insert_actor(conn, *, kind: str, name: str) -> ActorRow:
    row = ActorRow(id=new_ulid(), kind=kind, name=name)
    await conn.execute(insert(ACTORS).values(id=row.id, kind=row.kind, name=row.name))
    return row


async def insert_human(conn, *, actor_id: str, email: str | None, default_lang: str) -> HumanRow:
    row = HumanRow(actor_id=actor_id, email=email, auth_hash=None, default_lang=default_lang)
    await conn.execute(
        insert(HUMANS).values(
            actor_id=row.actor_id,
            email=row.email,
            auth_hash=row.auth_hash,
            default_lang=row.default_lang,
        )
    )
    return row


async def update_auth_hash(conn, *, actor_id: str, auth_hash: str) -> None:
    """The password write: `humans.auth_hash` is the only column it touches.

    The hash is computed by the caller (`core/passwords.py`, the verb hashes
    before the write), so this is the SQL half of the write path and nothing
    else — the plaintext never reaches here (docs/08 Auth, KBN-96).
    """

    await conn.execute(
        update(HUMANS).where(HUMANS.c.actor_id == actor_id).values(auth_hash=auth_hash)
    )


async def insert_agent(
    conn,
    *,
    actor_id: str,
    level: int,
    model: str | None,
    driver: str,
    config: dict,
) -> AgentRow:
    row = AgentRow(
        actor_id=actor_id,
        level=level,
        model=model,
        driver=driver,
        config=json.dumps(config, ensure_ascii=False, sort_keys=True),
        status="idle",
        last_seen_at=None,
    )
    await conn.execute(
        insert(AGENTS).values(
            actor_id=row.actor_id,
            level=row.level,
            model=row.model,
            driver=row.driver,
            config=row.config,
            status=row.status,
            last_seen_at=row.last_seen_at,
        )
    )
    return row


async def find_agent(conn, actor_id: str) -> AgentRow | None:
    found = await conn.execute(select(AGENTS).where(AGENTS.c.actor_id == actor_id))
    hit = found.first()
    if hit is None:
        return None
    return AgentRow(**hit._asdict())


async def touch_agent(conn, actor_id: str, status: str) -> None:
    await conn.execute(
        update(AGENTS)
        .where(AGENTS.c.actor_id == actor_id)
        .values(status=status, last_seen_at=now_text())
    )


async def find_member(conn, *, project_id: str, actor_id: str) -> MemberRow | None:
    found = await conn.execute(
        select(PROJECT_MEMBERS).where(
            (PROJECT_MEMBERS.c.project_id == project_id) & (PROJECT_MEMBERS.c.actor_id == actor_id)
        )
    )
    hit = found.first()
    if hit is None:
        return None
    return MemberRow(**hit._asdict())


async def list_members(conn, *, project_id: str) -> list[MemberRow]:
    """Every membership one project carries (docs/03 `project_members`).

    The registry read side asks it for the project's row set (KBN-86): the
    registry lists the agents the project carries, and the membership is what
    says an actor belongs to this project — humans included, which the service
    filters out (the registry lists agents, not humans). The project is
    required like every read on this board (docs/09: keep scoping every query
    by project). Ordered by actor_id — the registration order, stable across
    reads; the service renders the registry in name order beside it.
    """

    found = await conn.execute(
        select(PROJECT_MEMBERS)
        .where(PROJECT_MEMBERS.c.project_id == project_id)
        .order_by(PROJECT_MEMBERS.c.actor_id)
    )
    return [MemberRow(**hit._asdict()) for hit in found]


async def insert_member(
    conn,
    *,
    project_id: str,
    actor_id: str,
    role: str,
    level: int | None,
    domains: list[str],
) -> MemberRow:
    row = MemberRow(
        project_id=project_id,
        actor_id=actor_id,
        role=role,
        level=level,
        domains=json.dumps(domains, ensure_ascii=False),
    )
    await conn.execute(
        insert(PROJECT_MEMBERS).values(
            project_id=row.project_id,
            actor_id=row.actor_id,
            role=row.role,
            level=row.level,
            domains=row.domains,
        )
    )
    return row


async def find_token(conn, presentation: str) -> TokenRow | None:
    found = await conn.execute(
        select(API_TOKENS).where(API_TOKENS.c.token_hash == hash_token(presentation))
    )
    hit = found.first()
    if hit is None:
        return None
    return TokenRow(**hit._asdict())


async def insert_token(
    conn,
    *,
    actor_id: str,
    presentation: str,
    scopes: list[str],
    expires_at: str | None,
) -> TokenRow:
    row = TokenRow(
        id=new_ulid(),
        actor_id=actor_id,
        token_hash=hash_token(presentation),
        project_scopes=json.dumps(scopes, ensure_ascii=False),
        created_at=now_text(),
        expires_at=expires_at,
        revoked_at=None,
    )
    await conn.execute(
        insert(API_TOKENS).values(
            id=row.id,
            actor_id=row.actor_id,
            token_hash=row.token_hash,
            project_scopes=row.project_scopes,
            created_at=row.created_at,
            expires_at=row.expires_at,
            revoked_at=row.revoked_at,
        )
    )
    return row


async def revoke_token(conn, token_id: str) -> None:
    await conn.execute(
        update(API_TOKENS).where(API_TOKENS.c.id == token_id).values(revoked_at=now_text())
    )


async def live_tokens_for(conn, *, actor_id: str) -> list[TokenRow]:
    """The actor's live tokens: not revoked, not expired (KBN-91's rotation read).

    The `live_for` shape beside it: the row selection is SQL, the liveness half
    is Python (`revoked_at IS NULL`, and an expiry stamp the board's own
    `expired` reader has not passed — the one expiry reader the board keeps,
    `authenticate` and `live_for` beside it). Revoking MARKS a row and never
    deletes it (docs/03), so "live" is this read's answer, not an absence.

    The project half of "the agent's live tokens **in the project**" is the
    service's rule, not this read's: `project_scopes` is a JSON TEXT column and
    membership of `project:<id>` is parsed in Python the way `authenticate`
    parses it — a driver-specific JSON query would be a store fact the
    PostgreSQL deployment does not carry (docs/09 Stack).
    """

    found = await conn.execute(select(API_TOKENS).where(API_TOKENS.c.actor_id == actor_id))
    return [
        TokenRow(**hit._asdict())
        for hit in found
        if hit.revoked_at is None and not (hit.expires_at is not None and expired(hit.expires_at))
    ]
